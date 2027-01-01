# -*- coding: utf-8 -*-
"""wasm 运行时清单读取与校验（M376 / 新官网 G10）。

清单的唯一来源是 `tools/gen_wasm_manifest.py` 从 `wasm/src/lib.rs` +
`oracle/jishi/version.py` 生成的 `wasm/jishi-wasm.json`；Rust 侧用
`include_str!` 把同一份文件编进二进制（`jishi --wasm-info`），本模块给
Python 侧 `--wasm-info` 读同一份文件 —— 两边打印逐字节相同。
"""
from __future__ import annotations

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
MANIFEST_PATH = ROOT / "wasm" / "jishi-wasm.json"
格式 = "jishi-wasm-manifest"
格式版本 = 1


def 校验清单(清单) -> dict:
    """检查清单字段；缺 / 写错就抛中文 ValueError（JS 胶水同一套校验口径）。"""
    if not isinstance(清单, dict):
        raise ValueError("wasm 清单格式不对：要一个 JSON 对象")
    if 清单.get("格式") != 格式:
        raise ValueError(f"wasm 清单格式不对：格式应为「{格式}」，拿到「{清单.get('格式')}」")
    if 清单.get("格式版本") != 格式版本:
        raise ValueError(f"wasm 清单版本不支持：要 {格式版本}，拿到 {清单.get('格式版本')}")
    abi = 清单.get("abi版本")
    if isinstance(abi, bool) or not isinstance(abi, int) or abi <= 0:
        raise ValueError("wasm 清单缺少或写错了「abi版本」")
    语言 = 清单.get("语言版本")
    if not isinstance(语言, str) or not 语言.strip():
        raise ValueError("wasm 清单缺少「语言版本」")
    导出 = 清单.get("导出接口")
    if (not isinstance(导出, list) or not 导出
            or any(not isinstance(x, str) for x in 导出)):
        raise ValueError("wasm 清单缺少或写错了「导出接口」（要非空文本列表）")
    哈希 = 清单.get("导出接口哈希")
    if not isinstance(哈希, str) or not 哈希.startswith("sha256:") or len(哈希) != 7 + 64:
        raise ValueError("wasm 清单缺少或写错了「导出接口哈希」")
    return 清单


def wasm_info_text() -> str:
    """`jishi --wasm-info` 的原样输出（缺清单 / 坏清单都给明确中文错误）。"""
    if not MANIFEST_PATH.is_file():
        raise ValueError(
            f"找不到 wasm 清单（{MANIFEST_PATH}）；先跑 `python tools/gen_wasm_manifest.py`")
    文本 = MANIFEST_PATH.read_text(encoding="utf-8")
    try:
        清单 = json.loads(文本)
    except json.JSONDecodeError as e:
        raise ValueError(f"wasm 清单不是有效的 JSON：{e}") from None
    校验清单(清单)
    return 文本
