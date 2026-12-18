# -*- coding: utf-8 -*-
"""版本号单一来源。

版本号只在 `pyproject.toml` 里维护一份（`[project] version`），
这里通过 importlib.metadata 读取，供 CLI、构建脚本、发布说明共用，
杜绝「cli.py 硬编码 0.1.0、pyproject 写 0.1.0」这类多处不一致（M16.1 / D21）。

打包成 PyInstaller 单文件后（无包元数据），回退到内置常量 __FALLBACK__。
"""

from __future__ import annotations

#: 兜底版本：仅当 importlib.metadata 查不到（PyInstaller 单文件 / 源码直跑）时用
__FALLBACK__ = "0.4.0"


def _read_version() -> str:
    """读已装包的版本号。

    M317 冷启动：先直接扫 `sys.path` 里的 `.dist-info` / `.egg-info` 元数据
    （`importlib.metadata` 首次导入在本机要 ~55ms，而这里只 listdir + 读一个
    小文件）。语义与 `importlib.metadata.version("jishi")` 一致：按 `sys.path`
    顺序取第一个规范化名字为 `jishi` 的发行元数据；扫不到 / 解析失败再回退
    官方实现（打包成单文件无元数据时同样回落到 `__FALLBACK__`）。
    """
    try:
        import os
        import sys

        for 目录 in sys.path:
            根 = 目录 or os.getcwd()
            try:
                项们 = os.listdir(根)
            except OSError:
                continue
            for 项 in 项们:
                低 = 项.lower()
                if not 低.startswith("jishi"):
                    continue
                if 低.endswith(".dist-info"):
                    路径 = os.path.join(根, 项, "METADATA")
                elif 低.endswith(".egg-info"):
                    路径 = os.path.join(根, 项, "PKG-INFO")
                    if not os.path.isfile(路径):
                        路径 = os.path.join(根, 项)
                else:
                    continue
                try:
                    with open(路径, "r", encoding="utf-8", errors="replace") as f:
                        原文 = f.read(8192)
                except OSError:
                    continue
                名 = None
                版本 = None
                for 行 in 原文.splitlines():
                    if 行.startswith("Name:") and 名 is None:
                        名 = 行.split(":", 1)[1].strip()
                    elif 行.startswith("Version:") and 版本 is None:
                        版本 = 行.split(":", 1)[1].strip()
                    if 名 is not None and 版本 is not None:
                        break
                if 名 is None or 版本 is None:
                    continue
                if 名.lower().replace("_", "-").replace(".", "-") == "jishi":
                    return 版本
    except Exception:  # noqa: BLE001 —— 扫描出任何意外都走官方实现
        pass
    try:
        from importlib.metadata import version as _pkg_version
        return _pkg_version("jishi")
    except Exception:  # noqa: BLE001 —— 打包后无元数据 / 未安装
        return __FALLBACK__


VERSION = _read_version()
