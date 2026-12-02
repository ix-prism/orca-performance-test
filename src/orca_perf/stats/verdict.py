"""黄线 / 观察区 / 红线判定 —— 方案 7.2 阈值表（含开发评审修正后语义）。

规则要点：
- 耗时类：中位数劣化 >10% 为红线；P90 劣化 >15% 在小样本下不单独触线，
  触发交替复测（RETEST）后按复测中位数判定；
- CPU/GPU 与 FPS：5%–20% 为观察区（诊断信号），>20% 还须耗时/产物劣化佐证
  才判回归——更快完成的更高并行度不算退化；
- CV >10%：触发交替复测取证，而非直接作废（仅新版出现的偶发卡顿可能正是证据）。
"""
from __future__ import annotations

from dataclasses import dataclass, field

from orca_perf.constants import VerdictLevel
from orca_perf.stats.metrics import Summary


@dataclass
class Comparison:
    """候选 vs 基线的一次指标对比（同机、同方法）。"""

    metric: str                 # time / memory / cpu_gpu / fps
    baseline: Summary
    candidate: Summary


@dataclass
class Verdict:
    level: VerdictLevel
    reasons: list[str] = field(default_factory=list)

    def __str__(self) -> str:  # pragma: no cover
        return f"{self.level.value}: {'; '.join(self.reasons) if self.reasons else '无命中'}"


def _worsen_pct(base: float, cand: float) -> float:
    """劣化百分比（正=劣化）。耗时/内存取上升；帧率取下降。"""
    if base == 0:
        return 0.0
    return (cand - base) / base * 100


def _improve_pct(base: float, cand: float) -> float:
    return -_worsen_pct(base, cand)


def judge(cmp: Comparison, thresholds: dict, n_small: int = 5) -> Verdict:
    """按指标类别判定。thresholds 来自 settings.yaml 的 thresholds 节。"""
    c = cmp
    reasons: list[str] = []

    if c.metric == "time":
        t = thresholds["time"]
        med_w = _worsen_pct(c.baseline.median, c.candidate.median)
        if med_w > t["red_pct"]:
            return Verdict(VerdictLevel.REGRESSION,
                           [f"中位数劣化 {med_w:.1f}% > 红线 {t['red_pct']}%"])
        if med_w > t["yellow_pct"]:
            return Verdict(VerdictLevel.OBSERVE,
                           [f"中位数劣化 {med_w:.1f}% 落入黄线 {t['yellow_pct']}–{t['red_pct']}%"])
        # P90：小样本不单独触线 → RETEST；大样本（n > n_small）直接判 REGRESSION
        p90_w = _worsen_pct(c.baseline.p90, c.candidate.p90)
        if p90_w > t["p90_retest_pct"]:
            if c.candidate.n <= n_small or c.baseline.n <= n_small:
                return Verdict(VerdictLevel.RETEST,
                               [f"P90 劣化 {p90_w:.1f}% > {t['p90_retest_pct']}%（小样本等同最慢单次，触发交替复测）"])
            return Verdict(VerdictLevel.REGRESSION,
                           [f"P90 劣化 {p90_w:.1f}% > 红线 {t['p90_retest_pct']}%（大样本尾延迟回归）"])
        if c.candidate.unstable(thresholds.get("cv_retest", 0.10)):
            reasons.append(f"候选组 CV {c.candidate.cv_pct:.1f}% > 10%，需交替复测取证")
            return Verdict(VerdictLevel.RETEST, reasons)
        return Verdict(VerdictLevel.PASS)

    if c.metric == "memory":
        t = thresholds["memory"]
        w = _worsen_pct(c.baseline.median, c.candidate.median)
        if w > t["red_pct"]:
            return Verdict(VerdictLevel.REGRESSION, [f"内存中位数增长 {w:.1f}% > 红线 {t['red_pct']}%"])
        if w > t["yellow_pct"]:
            return Verdict(VerdictLevel.OBSERVE, [f"内存中位数增长 {w:.1f}% 落入黄线"])
        return Verdict(VerdictLevel.PASS)

    if c.metric in ("cpu_gpu", "fps"):
        t = thresholds["cpu_gpu" if c.metric == "cpu_gpu" else "fps"]
        w = (_improve_pct if c.metric == "fps" else _worsen_pct)(
            c.baseline.median, c.candidate.median)
        if w <= t["observe_from_pct"]:
            return Verdict(VerdictLevel.PASS)
        if w <= t["red_pct"]:
            return Verdict(VerdictLevel.OBSERVE, [
                f"{'下降' if c.metric=='fps' else '升高'} {w:.1f}% 落入观察区"
                f"（诊断信号，须结合耗时与产物判定；更快完成的更高并行度不算退化）"])
        # > red：仍需佐证才能定回归——先给 RETEST+提示，由报告层结合耗时/产物终判
        return Verdict(VerdictLevel.RETEST, [
            f"{'下降' if c.metric=='fps' else '升高'} {w:.1f}% > {t['red_pct']}%，"
            "需结合完成耗时与产物变化佐证后终判（附交替复测）"])

    raise ValueError(f"未知指标类别: {c.metric}")


# ---------------------------------------------------------------------------
# 佐证终判（P1-6）：CPU/GPU/FPS 超红线时，必须结合耗时/产物证据才能定回归。

@dataclass
class FinalVerdict:
    level: VerdictLevel
    reasons: list[str] = field(default_factory=list)


def finalize(time_verdict: Verdict, resource_verdict: Verdict) -> FinalVerdict:
    """组合终判：资源类信号（CPU/GPU/FPS）的 OBSERVE/RETEST 需要耗时佐证。

    规则（方案 7.2 语义）：
    - 耗时已判 REGRESSION 且资源超线（RETEST）→ REGRESSION（资源作佐证）；
    - 资源超线但耗时 PASS/OBSERVE → OBSERVE（更快完成的更高并行度不算退化）；
    - 两者都 PASS → PASS；其余取更严重级别并合并理由。
    """
    tv, rv = time_verdict, resource_verdict
    if tv.level == VerdictLevel.REGRESSION and rv.level == VerdictLevel.RETEST:
        return FinalVerdict(VerdictLevel.REGRESSION,
                            tv.reasons + rv.reasons + ["资源劣化与耗时回归互为佐证"])
    if rv.level == VerdictLevel.RETEST and tv.level in (VerdictLevel.PASS, VerdictLevel.OBSERVE):
        return FinalVerdict(
            VerdictLevel.OBSERVE,
            rv.reasons + ["耗时未回归——更快完成的更高并行度不算退化，观察处理"])
    levels = [tv.level, rv.level]
    severity = {VerdictLevel.PASS: 0, VerdictLevel.OBSERVE: 1,
                VerdictLevel.RETEST: 2, VerdictLevel.REGRESSION: 3}
    worst = max(levels, key=lambda l: severity[l])
    return FinalVerdict(worst, tv.reasons + rv.reasons)


def check_l1_regression(
    base: Summary,
    cand: Summary,
    threshold_pct: float = 8.0,
    require_2x_spread: bool = False,
) -> Verdict:
    """规范判退规则（snapmaker-orca-performance.html）：
    - 相对基线中位数变慢超过 threshold_pct（默认 8%）视为回退；
    - 切片项额外要求：绝对增量还须超过基线极差的 2 倍（防极差小的稳态误判）。
    """
    worsen_pct = _worsen_pct(base.median, cand.median)
    delta = cand.median - base.median
    if worsen_pct > threshold_pct:
        if require_2x_spread and delta <= 2.0 * base.spread:
            return Verdict(
                VerdictLevel.PASS,
                [f"中位数变化 +{worsen_pct:.1f}%，但增量 {delta:.1f} <= 2×基线极差 {2*base.spread:.1f}，未触退化"],
            )
        return Verdict(
            VerdictLevel.REGRESSION,
            [f"中位数劣化 {worsen_pct:.1f}% > 红线 {threshold_pct:.1f}%（增量 {delta:.1f}）"],
        )
    return Verdict(VerdictLevel.PASS)
