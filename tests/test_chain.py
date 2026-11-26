# -*- coding: utf-8 -*-
"""门控链路集成测试：S2→S3→S4 全链真实启动（默认跳过）。

启用：ORCA_PERF_LAUNCH_IT=1 python -m pytest tests/test_chain.py -q
"""
from __future__ import annotations

import json
import os
import shutil
from pathlib import Path

import pytest

from orca_perf.constants import CacheMode
from orca_perf.core.engine import Engine
from orca_perf.driver import app as dapp

pytestmark = pytest.mark.skipif(
    os.environ.get("ORCA_PERF_LAUNCH_IT") != "1",
    reason="真实拉起被测程序：设 ORCA_PERF_LAUNCH_IT=1 启用")


def test_chain_s2_s3_s4(tmp_path):
    """立方体快速链：导入 → 切片 → 导出，断言各步成功与产物存在。"""
    from orca_perf.config import get_settings
    s = get_settings()
    cube = Path(__file__).resolve().parents[1] / "cases/models/M1/M1_cube_wirecheck.stl"
    out_dir = tmp_path / "products"
    eng = Engine(device_id="chain-it", operator="pytest", data_root=tmp_path)

    lr = dapp.launch(s.exe_path, s.process_names)
    try:
        base = {"pid": lr.pid, "min_free_mem_gb": 3.0}
        o = eng.run_scenario("S2", CacheMode.HOT,
                             params={**base, "model": str(cube), "sample": "cube", "via": "import"})
        assert o.ok, o.failure
        o = eng.run_scenario("S3", CacheMode.HOT, params={**base, "sample": "cube"})
        assert o.ok, o.failure
        o = eng.run_scenario("S4", CacheMode.HOT,
                             params={**base, "sample": "cube", "out_dir": str(out_dir)})
        assert o.ok, o.failure
        res = json.loads((tmp_path / "runs" / o.run_id / "result.json")
                         .read_text(encoding="utf-8"))
        product = Path(res["metrics"]["out_path"])
        assert product.exists() and product.stat().st_size > 1024
        # 三场景的 events 均含 start/end（终点可复核）
        for rid in [d.name for d in (tmp_path / "runs").iterdir()]:
            ev = (tmp_path / "runs" / rid / "events.jsonl").read_text(encoding="utf-8")
            names = {json.loads(l)["name"] for l in ev.splitlines()}
            assert {"start", "end"} <= names
    finally:
        try:
            dapp.quit_orca(lr.pid, graceful_s=30)
        except Exception:
            pass
        shutil.rmtree(out_dir, ignore_errors=True)
