# -*- coding: utf-8 -*-
"""xdist `--dist loadfile` 的**按历史耗时排活**插件（M347）。

## 为什么

`--dist loadfile` 的默认排序（`--loadscope-reorder`）是**按文件里的用例条数降序**，
而不是按耗时：`test_m293_batch_parity.py` 只有 12 条却要 ~100 秒、`test_m335_localpkg_state.py`
12 条 ~75 秒、`test_m58_frontend_contract.py` 13 条 ~60 秒 —— 条数少 ⇒ 被排到**后面**，
成了尾部长尾（实测 10 路墙钟 399.7 秒，而用例耗时和 / 10 只要 ~350 秒）。

这里在 `LoadFileScheduling.schedule()` 首次分发后，把**还没派出去的工作队列**
按 `build/批跑_耗时.json`（与 `批跑.py` / `批跑.jsh` 共用的耗时台账）里的历史耗时**降序**重排，
让重文件先上、轻文件补位，尾部就平了。

## 两条保险

1. **没有台账就不动**（CI 干净检出 / 首次跑）：`读台账()` 为空 ⇒ 保持 xdist 默认排序
   （不会在冷缓存上一开始就把所有重活一起放出来，M345 踩过的那次 worker 饿死不会重演）。
2. `JISHI_NO_TEST_ORDER=1` 可显式关掉（排查调度问题用）。
"""

from __future__ import annotations

import os
from collections import OrderedDict

import pytest

try:
    from 耗时台账 import 读台账, 台账默认路径
except Exception:                                          # noqa: BLE001
    def 读台账(路径=None):
        return {}
    台账默认路径 = None


def 重排(队列, 台账):
    """按台账耗时降序重排工作队列（纯函数，便于判据；台账为空原样返回）。"""
    if not 台账 or not 队列:
        return 队列

    def 权重(项):
        范围 = str(项[0]).replace("\\", "/")
        return -float(台账.get(范围, 0.0))

    return OrderedDict(sorted(list(队列.items()), key=权重))


def _建类():
    from xdist.scheduler.loadfile import LoadFileScheduling

    class _耗时排(LoadFileScheduling):
        def schedule(self):
            super().schedule()
            if os.environ.get("JISHI_NO_TEST_ORDER") == "1":
                return
            if self.collection is None or not getattr(self, "workqueue", None):
                return
            台账 = 读台账(台账默认路径) if 台账默认路径 is not None else {}
            if not 台账:
                return
            self.workqueue = 重排(self.workqueue, 台账)

    return _耗时排


_类 = None


def _取类():
    global _类
    if _类 is None:
        _类 = _建类()
    return _类


@pytest.hookimpl(tryfirst=True)
def pytest_xdist_make_scheduler(config, log):
    dist = config.getvalue("dist") if hasattr(config, "getvalue") else None
    if dist != "loadfile":
        return None
    if os.environ.get("JISHI_NO_TEST_ORDER") == "1":
        return None
    return _取类()(config, log)
