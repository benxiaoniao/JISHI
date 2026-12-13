# -*- coding: utf-8 -*-
"""批跑对拍用的**故意会红**的用例（M293）。

⚠️ 文件名故意**不叫 `test_*.py`**：主套件（`python -m pytest tests/`）不收集它，
只有 `tools/批跑.py` / `tools/批跑.jsh` 用 `--只这些 <这个文件>` 显式点名时才跑。
好处是「批跑能不能把红的原样报出来」这条判据不用往主套件里塞一条永远红的用例。

它同时钉住三件**换协议时容易看走眼**的事：

1. `FAILED` 与 `ERROR`（夹具炸了）是两种行，两版都要认；
2. `xfail` 记「跳过」、`xpass` 记「通过」—— 这是 junit 时代的口径，换文本协议不改；
3. 参数化用例的节点名带方括号，别被 `--durations` 那一段切歪。
"""

import pytest


def test_甲_会过():
    assert 1 + 1 == 2


def test_乙_会红():
    assert 1 == 2, "这条是故意红的：批跑要能把它原样报出来"


@pytest.mark.parametrize("甲", [1, 2])
def test_参数化(甲):
    assert 甲 > 0


@pytest.fixture
def 坏夹具():
    raise RuntimeError("夹具故意炸：这条要记成「错误」而不是「失败」")


def test_丙_夹具会炸(坏夹具):
    pass


@pytest.mark.skip(reason="故意跳过：看两版「跳过」计数一不一致")
def test_丁_跳过():
    pass


@pytest.mark.xfail(reason="故意 xfail：两版都要记成「跳过」")
def test_戊_xfail():
    assert 0


@pytest.mark.xfail(reason="故意 xpass：两版都要记成「通过」")
def test_己_xpass():
    assert 1
