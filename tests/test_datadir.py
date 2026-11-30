"""core/datadir.py 离线单测（不启动 Orca）。"""
from __future__ import annotations

import hashlib
import json

import pytest

from orca_perf.core import datadir as dd


def test_golden_conf_separates_noise_from_path_keys():
    conf = dd.golden_conf()
    assert conf["firstguide"]["finish"] is True
    assert conf["app"]["language"] == "zh_CN"
    assert conf["presets"]["machine"] == "Snapmaker U1 (0.4 nozzle)"
    for k, v in dd.NOISE_APP_KEYS.items():
        assert conf["app"][k] == v
    # 会改变被测路径的开关必须交给 Orca 默认值
    for k in dd.PATH_KEYS_LEFT_DEFAULT:
        assert k not in conf["app"]


def test_write_conf_md5_footer(tmp_path):
    path = dd.write_conf(tmp_path, {"app": {"x": 1}})
    raw = path.read_text(encoding="utf-8")
    body, footer = raw.rsplit("\n# MD5 checksum ", 1)
    assert footer.strip() == hashlib.md5(body.encode("utf-8")).hexdigest().upper()
    assert dd.read_conf(tmp_path) == {"app": {"x": 1}}


def test_prepare_run_copy_and_prune(tmp_path, monkeypatch):
    golden = tmp_path / "golden"
    dd.write_conf(golden, dd.golden_conf())
    (golden / "golden.json").write_text("{}", encoding="utf-8")
    (golden / "system").mkdir()
    (golden / "system" / "Snapmaker.json").write_text("{}", encoding="utf-8")
    runs = tmp_path / "runs"
    copies = []
    for i in range(dd.KEEP_RUN_COPIES + 2):
        c = dd.prepare_run_copy(golden, runs)
        copies.append(c)
        assert (c / "Snapmaker_Orca.conf").is_file() and (c / "system" / "Snapmaker.json").is_file()
        assert not (c / "golden.json").exists()
    remaining = sorted(p for p in runs.iterdir() if p.is_dir())
    assert len(remaining) == dd.KEEP_RUN_COPIES
    assert copies[-1] in remaining


def test_prepare_run_copy_missing_golden(tmp_path):
    with pytest.raises(RuntimeError, match="golden"):
        dd.prepare_run_copy(tmp_path / "nope", tmp_path / "runs")


def test_arm_and_clear(tmp_path):
    dd.clear()
    assert dd.current() is None
    dd.arm(tmp_path)
    assert dd.current() == tmp_path
    dd.clear()
    assert dd.current() is None
