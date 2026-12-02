"""黄金 datadir：每次启动 Orca 都从只读黄金配置复制一份全新的 --datadir。

为什么：直接用 %APPDATA%/Snapmaker_Orca 会受用户机状态左右（首启向导拦住导入、上一轮
强杀留下的恢复框、用户自己改过的设置），数据不可复现。

黄金配置的三类键（写进 golden.json 留档）：
- REQUIRED：进入可测状态必需——首启向导已完成、Snapmaker U1 机型/预设、zh_CN 界面
  （UI 驱动按中文标题定位）。
- NOISE：只屏蔽不确定性来源、不改变被测路径——启动时的网络同步/更新检查。
- 故意不写（PATH_KEYS_LEFT_DEFAULT）：会改变被测路径的开关交给 Orca 默认值——启动画面、
  每日提示、操作提示、自动备份、STEP 网格化参数框、单实例。关掉它们会让启动/导入变快，
  测出来的就不是用户路径。

每份运行副本都是全新的，不存在上一轮的备份，因此不会出现「恢复」框。
冷启动（S1 cold）由 engine 在 RAMMap 清缓存之前准备副本，避免复制动作把文件预热进缓存。
"""
from __future__ import annotations

import hashlib
import json
import shutil
import time
import uuid
from pathlib import Path

REQUIRED_CONF: dict = {
    "app": {
        "language": "zh_CN",
        "region": "China",
        "version": "01.10.01.50",
        "privacy_policy_isagree": False,
        "privacy_version": "00.00.00.00",
        # 规范：启动锚点 "main frame firstly shown" / "finished post_init" 是 info 级日志
        "log_severity_level": "info",
    },
    "firstguide": {"finish": True},
    "header": "Snapmaker Orca 2.4.2",
    "models": [{"model": "Snapmaker U1", "nozzle_diameter": "0.2;0.4;0.6;0.8", "vendor": "Snapmaker"}],
    "filaments": [
        "Generic PLA @U1 0.2 nozzle",
        "Generic PLA @U1 0.4 nozzle",
        "Generic PLA @U1 0.6 nozzle",
        "Generic PLA @U1 0.8 nozzle",
    ],
    "orca_presets": [{
        "curr_bed_type": "4",
        "filament": "Generic PLA @U1 0.4 nozzle",
        "filament_01": "Generic PLA @U1 0.4 nozzle",
        "filament_02": "Generic PLA @U1 0.4 nozzle",
        "filament_03": "Generic PLA @U1 0.4 nozzle",
        "filament_colors": "#FF8000,#00AE42,#0078D7,#E53935",
        "filament_colour_mode": "0,0,0,0",
        "filament_multi_colors": "#FF8000,#00AE42,#0078D7,#E53935",
        "machine": "Snapmaker U1 (0.4 nozzle)",
        "process": "0.20mm Standard @Snapmaker U1 (0.4 nozzle)",
    }],
    "presets": {"filaments": None, "machine": "Snapmaker U1 (0.4 nozzle)"},
}

NOISE_APP_KEYS: dict = {
    "sync_system_preset": False,       # 启动时联网同步系统预设
    "sync_user_preset": False,         # 用户预设云同步
    "auto_check_update": False,        # 启动时检查更新
    "show_memory_usage_warning": False,  # 禁止高面数模型如 M4 切片期间弹出阻断性内存预警框
}

PATH_KEYS_LEFT_DEFAULT = [
    "show_splash_screen", "show_daily_tips", "show_hints",
    "backup_switch", "backup_interval", "enable_step_mesh_setting", "single_instance",
]

KEEP_RUN_COPIES = 5

_current: Path | None = None


def golden_conf() -> dict:
    conf = json.loads(json.dumps(REQUIRED_CONF))
    conf["app"].update(NOISE_APP_KEYS)
    for k in PATH_KEYS_LEFT_DEFAULT:
        assert k not in conf["app"], k
    return conf


def write_conf(datadir: Path, conf: dict) -> Path:
    """Snapmaker_Orca.conf：JSON + 换行 + '# MD5 checksum <MD5>'（AppConfig::load 校验格式）。"""
    datadir.mkdir(parents=True, exist_ok=True)
    body = json.dumps(conf, indent=4)
    md5 = hashlib.md5(body.encode("utf-8")).hexdigest().upper()
    path = datadir / "Snapmaker_Orca.conf"
    path.write_text(f"{body}\n# MD5 checksum {md5}\n", encoding="utf-8")
    return path


def read_conf(datadir: Path) -> dict:
    raw = (datadir / "Snapmaker_Orca.conf").read_text(encoding="utf-8")
    return json.loads(raw[: raw.rfind("}") + 1])


def build_golden(golden_dir: Path, exe_path: str, process_names: list[str], warm: bool = True) -> dict:
    """写黄金配置；warm=True 时用它启动一次 Orca 再优雅退出，让系统预设等首启产物落盘。"""
    golden_dir = Path(golden_dir)
    if golden_dir.exists():
        shutil.rmtree(golden_dir)
    write_conf(golden_dir, golden_conf())
    warm_info = None
    if warm:
        from orca_perf.driver import app as dapp
        from orca_perf.driver import win32gui as g
        t0 = time.perf_counter()
        lr = dapp.launch(exe_path, process_names, args=["--datadir", str(golden_dir)], use_golden=False)
        try:
            conn = dapp._connect(lr.pid, backend="win32", timeout=5)
            g.ensure_maximized(g.find_main_window(conn))
        except Exception:
            pass
        time.sleep(2.0)
        dapp.quit_orca(lr.pid, graceful_s=30)
        warm_info = {"startup_dialogs": lr.startup_dialogs or [], "seconds": round(time.perf_counter() - t0, 1)}
    conf = read_conf(golden_dir)
    problems = []
    if not conf.get("firstguide", {}).get("finish"):
        problems.append("首启向导未标记完成")
    if conf.get("presets", {}).get("machine") != "Snapmaker U1 (0.4 nozzle)":
        problems.append(f"机型被改成 {conf.get('presets', {}).get('machine')}")
    if conf.get("app", {}).get("language") != "zh_CN":
        problems.append(f"界面语言是 {conf.get('app', {}).get('language')}")
    for name in ("Snapmaker_Orca.conf.bak",):
        (golden_dir / name).unlink(missing_ok=True)
    for sub in ("log", "log_upload_spool"):        # 运行期产物不进黄金
        shutil.rmtree(golden_dir / sub, ignore_errors=True)
    manifest = {
        "created_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "exe": str(exe_path),
        "warm": warm_info,
        "required_keys": sorted(REQUIRED_CONF),
        "noise_app_keys": NOISE_APP_KEYS,
        "path_keys_left_default": PATH_KEYS_LEFT_DEFAULT,
        "problems": problems,
    }
    (golden_dir / "golden.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    if problems:
        raise RuntimeError("黄金 datadir 校验失败：" + "；".join(problems))
    return manifest


def prepare_run_copy(golden_dir: Path, runs_root: Path) -> Path:
    golden_dir, runs_root = Path(golden_dir), Path(runs_root)
    if not (golden_dir / "Snapmaker_Orca.conf").is_file():
        raise RuntimeError(f"黄金 datadir 不存在：{golden_dir}。先执行 `run.bat golden` 生成。")
    runs_root.mkdir(parents=True, exist_ok=True)
    dst = runs_root / f"{time.strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:6]}"
    shutil.copytree(golden_dir, dst, ignore=shutil.ignore_patterns("golden.json"))
    # 同一秒内创建的副本名只差随机后缀，按名字排序不代表新旧：按 mtime 排旧副本，本次副本固定排最后
    others = sorted((p for p in runs_root.iterdir() if p.is_dir() and p != dst),
                    key=lambda p: (p.stat().st_mtime_ns, p.name))
    for old in (others + [dst])[:-KEEP_RUN_COPIES]:
        shutil.rmtree(old, ignore_errors=True)
    return dst


def arm(path: Path) -> Path:
    global _current
    _current = Path(path)
    return _current


def current() -> Path | None:
    return _current


def clear() -> None:
    global _current
    _current = None
