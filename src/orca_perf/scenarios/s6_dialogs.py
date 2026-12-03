"""S6 UI 高频对话框首帧可交互响应场景（方案 5.7）。

四要素（yaml S6）：
- start: control_invoked（派发 WM_COMMAND(wID) / 快捷键瞬间，不含顶栏菜单定位耗时）
- end: dialog_first_frame_interactive（新弹出对话框窗口可见且 IsWindowEnabled == True）
- evidence: dialog_handle_state
- timeout_s: 30
"""
from __future__ import annotations

import statistics
import time
from pathlib import Path

from orca_perf.core.storage import TimingEvent
from orca_perf.driver import app as dapp
from orca_perf.scenarios.base import Scenario, ScenarioContext, ScenarioResult
from orca_perf.stats.metrics import summarize

DEFAULT_DIALOGS = ["preferences", "about", "calib_temp", "calib_pa"]


def _parse_dialog_list(raw) -> list[str]:
    if not raw:
        return list(DEFAULT_DIALOGS)
    if isinstance(raw, str):
        return [x.strip() for x in raw.split(",") if x.strip()]
    return [str(x).strip() for x in raw if str(x).strip()]


class S6Dialogs(Scenario):
    scenario_id = "S6"

    def execute(self, ctx: ScenarioContext) -> ScenarioResult:
        store, fe = ctx.store, ctx.four_elements
        s = ctx.settings
        dialogs = _parse_dialog_list(ctx.params.get("dialogs"))
        repeat = int(ctx.params.get("repeat", 10))
        via = str(ctx.params.get("via", "menu"))
        per_timeout = min(float(fe.timeout_s), float(ctx.params.get("dialog_timeout_s", 15.0)))

        owned_pid: int | None = None
        pid_raw = ctx.params.get("pid")
        if pid_raw is None:
            lr = dapp.launch(s.exe_path, s.process_names)
            pid = lr.pid
            owned_pid = pid
        else:
            pid = int(pid_raw)

        items: dict[str, dict] = {}
        failures: list[dict] = []
        all_medians: list[float] = []
        try:
            model_arg = ctx.params.get("model")
            if model_arg and owned_pid is not None:
                from orca_perf.core.samples import sample_or_path
                p = sample_or_path(str(model_arg)) if not Path(str(model_arg)).exists() else Path(str(model_arg))
                dapp.load_model(pid, p, via="import")
            dapp.goto_prepare_tab(pid)

            for dlg_key in dialogs:
                vals: list[float] = []
                for idx in range(repeat):
                    try:
                        r = dapp.measure_dialog(pid, dlg_key, timeout_s=per_timeout, via=via)
                        store.append_event(TimingEvent(f"s6:{dlg_key}#{idx}", r["t_start"], time.time(),
                                                       detail=f"dur={r['duration_ms']}ms cls={r.get('class_name', '')}"))
                        vals.append(float(r["duration_ms"]))
                    except Exception as e:
                        failures.append({"dialog": dlg_key, "repeat_index": idx, "error": str(e)})
                if vals:
                    st = summarize(vals)
                    med = round(st.median, 2)
                    all_medians.append(med)
                    items[dlg_key] = {
                        "n": st.n,
                        "median_ms": med,
                        "p90_ms": round(st.p90, 2),
                        "cv_pct": round(st.cv_pct, 2),
                        "raw_ms": [round(x, 2) for x in st.raw],
                    }

            metrics = {
                "repeat": repeat,
                "via": via,
                "dialogs": dialogs,
                "items": items,
                "failures": failures,
                "evidence": "win32_dialog_visible_enabled",
            }
            if not items or failures:
                err_msg = failures[0]["error"] if failures else "未采集到任何对话框响应数据"
                return ScenarioResult(ok=False, failure=f"S6 对话框测量未全通过: {err_msg}", metrics=metrics)
            overall = round(statistics.median(all_medians), 2) if all_medians else None
            return ScenarioResult(ok=True, duration_ms=overall, metrics=metrics)
        except Exception as e:
            return ScenarioResult(ok=False, failure=str(e), metrics={"items": items, "failures": failures})
        finally:
            if owned_pid is not None:
                try:
                    dapp.quit_orca(owned_pid, graceful_s=30)
                except Exception:
                    pass
