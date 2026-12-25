# -*- coding: utf-8 -*-
"""`tools/test_speed.py` 用的 pytest 插件（M345）—— 记录每条用例的耗时与起止时间。

⚠️ **只在真正跑用例的进程里记录**（xdist worker 或非 xdist 的主进程）；
xdist 的 controller 不记（它只收报告，记了会重复）。

每个进程在 session 结束时把自己的记录写成一份 JSON：
`$JISHI_SPEED_DIR/speed_<worker>.json`（没设环境变量就不写，零影响）。

字段（每条用例）：
- `nodeid`：pytest 节点名（`tests/test_x.py::test_y`）；
- `start` / `end`：墙钟（epoch 秒，浮点）—— 用来画 worker 时间线、算文件在 worker 上的占位时长；
- `setup` / `call` / `teardown`：三阶段耗时（秒）；`seconds` = 三者之和；
- `outcome`：`passed` / `skipped` / `failed` / `xfailed` 等；
- `skip`：跳过原因（只在 skipped 时有）。
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path

_ACTIVE = False
_START: dict[str, float] = {}
_REC: dict[str, dict] = {}
_OUT: list[dict] = []
_SESSION: dict = {}


def pytest_configure(config):
    global _ACTIVE
    # xdist worker 有 `workerinput`；单进程跑时没有 `numprocesses`。
    # controller 两个都不满足 ⇒ 不记（不然每条用例记两遍）。
    _ACTIVE = hasattr(config, "workerinput") or not getattr(config.option, "numprocesses", None)


def pytest_sessionstart(session):
    if _ACTIVE:
        _SESSION["start"] = time.time()
        _SESSION["worker"] = os.environ.get("PYTEST_XDIST_WORKER", "main")


def pytest_runtest_logstart(nodeid, location):
    if _ACTIVE:
        _START[nodeid] = time.time()


def pytest_runtest_logreport(report):
    if not _ACTIVE:
        return
    r = _REC.setdefault(report.nodeid, {
        "setup": 0.0, "call": 0.0, "teardown": 0.0,
        "outcome": "passed", "skip": "",
    })
    if report.when in ("setup", "call", "teardown"):
        r[report.when] += float(report.duration or 0.0)
    if report.when == "call":
        r["outcome"] = report.outcome
    elif report.when == "setup":
        if report.skipped:
            r["outcome"] = "skipped"
            try:
                r["skip"] = str(report.longrepr[2]) if isinstance(report.longrepr, tuple) else str(report.longrepr)
            except Exception:                        # noqa: BLE001
                r["skip"] = ""
        elif report.failed:
            r["outcome"] = "failed"
    elif report.when == "teardown" and report.failed:
        r["outcome"] = "failed"


def pytest_runtest_logfinish(nodeid, location):
    if not _ACTIVE:
        return
    r = _REC.pop(nodeid, None)
    if r is None:
        return
    start = _START.pop(nodeid, time.time())
    end = time.time()
    r["nodeid"] = nodeid
    r["start"] = start
    r["end"] = end
    r["seconds"] = r["setup"] + r["call"] + r["teardown"]
    _OUT.append(r)


def pytest_sessionfinish(session, exitstatus):
    if not _ACTIVE:
        return
    d = os.environ.get("JISHI_SPEED_DIR", "").strip()
    if not d:
        return
    try:
        p = Path(d)
        p.mkdir(parents=True, exist_ok=True)
        worker = _SESSION.get("worker", "main")
        payload = {
            "worker": worker,
            "session_start": _SESSION.get("start", time.time()),
            "session_end": time.time(),
            "exitstatus": int(exitstatus),
            "tests": _OUT,
        }
        (p / f"speed_{worker}.json").write_text(
            json.dumps(payload, ensure_ascii=False), encoding="utf-8", newline="\n")
    except Exception:                                # noqa: BLE001
        # 测速是旁路：写不进去不能弄挂测试本身
        pass
