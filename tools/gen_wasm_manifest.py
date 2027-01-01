# -*- coding: utf-8 -*-
"""生成 wasm 运行时清单（`wasm/jishi-wasm.json`）与校验三方一致（M376 / 新官网 G10）。

## 为什么要有它

wasm 胶水（`wasm/jishi-wasm.js`）以前只写死一行 `var ABI_VERSION = 4`，站点靠
`data/语言规格.json` 间接推语言版本；新官网 G10 期望发行包里有**机器可读清单**：
ABI 版本、语言版本、导出接口哈希，站点据此标版本并做加载校验。

## 单一来源

- `wasm/src/lib.rs` 的 `const ABI_VERSION` 与 `pub extern "C" fn jishi_*` 是事实源；
- 语言版本取 `oracle.jishi.version.VERSION`（与 `--version` / `jishi --lang-spec` 同源）；
- `wasm/jishi-wasm.json` 由本脚本生成（签入）；
- `jishi --wasm-info`（Rust `include_str!`）与 Python `--wasm-info` 打印同一份文件；
- `tools/build_wasm.py` 把它拷到 `site/`，`tools/build_release.py` 拷进发行包 `bin/`；
- `wasm/jishi-wasm.js` 的 `ABI_VERSION` 由本脚本的 `--检查` 核对（与清单/source 对不上就红）。

用法：
    python tools/gen_wasm_manifest.py            # 重新生成 wasm/jishi-wasm.json
    python tools/gen_wasm_manifest.py --check    # 只校验（CI / 判据用）
"""
from __future__ import annotations

import hashlib
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

WASM_LIB = ROOT / "wasm" / "src" / "lib.rs"
MANIFEST = ROOT / "wasm" / "jishi-wasm.json"
SHIM = ROOT / "wasm" / "jishi-wasm.js"

格式 = "jishi-wasm-manifest"
格式版本 = 1

_ABI_RE = re.compile(r"const\s+ABI_VERSION\s*:\s*i32\s*=\s*(\d+)\s*;")
_EXPORT_RE = re.compile(
    r'pub\s+extern\s+"C"\s+fn\s+(jishi_[A-Za-z0-9_]+)\s*\(([^)]*)\)\s*(?:->\s*([^{]+?))?\s*\{',
    re.S,
)
_SHIM_ABI_RE = re.compile(r"var\s+ABI_VERSION\s*=\s*(\d+)\s*;")


def _归一签名(名字: str, 参数: str, 返回: str | None) -> str:
    """把一段 Rust 签名归一成与空白/参数名无关的稳定串（进接口哈希）。

    只保留参数**类型**（去掉 `名字:`），空白压成一个，`&`/`*` 后不加空格：
    参数改名不该改变接口哈希，类型或数量变化必须改变。
    """
    类型们 = []
    for 片 in 参数.split(","):
        片 = 片.strip()
        if not 片:
            continue
        if ":" in 片:
            片 = 片.split(":", 1)[1].strip()
        片 = re.sub(r"\s+", " ", 片)
        片 = 片.replace(" *", "*").replace("& ", "&")
        类型们.append(片)
    返 = re.sub(r"\s+", " ", (返回 or "()").strip()).replace(" *", "*").replace("& ", "&")
    return f"{名字}({', '.join(类型们)}) -> {返}"


def 读源() -> tuple[int, list[tuple[str, str]]]:
    """从 `wasm/src/lib.rs` 读 (ABI 版本, [(导出名, 归一签名)])。"""
    文本 = WASM_LIB.read_text(encoding="utf-8")
    m = _ABI_RE.search(文本)
    if not m:
        raise SystemExit("❌ 在 wasm/src/lib.rs 里找不到 `const ABI_VERSION: i32 = N;`")
    abi = int(m.group(1))
    导出 = []
    for mm in _EXPORT_RE.finditer(文本):
        名 = mm.group(1)
        导出.append((名, _归一签名(名, mm.group(2), mm.group(3))))
    导出.sort(key=lambda x: x[0])
    if not 导出:
        raise SystemExit("❌ 在 wasm/src/lib.rs 里一个 `jishi_*` 导出都没扫到")
    return abi, 导出


def 导出接口哈希(导出: list[tuple[str, str]]) -> str:
    正文 = "\n".join(签名 for _, 签名 in 导出)
    return "sha256:" + hashlib.sha256(正文.encode("utf-8")).hexdigest()


def 生成() -> dict:
    from oracle.jishi.version import VERSION

    abi, 导出 = 读源()
    return {
        "格式": 格式,
        "格式版本": 格式版本,
        "abi版本": abi,
        "语言版本": VERSION,
        "导出接口": [名 for 名, _ in 导出],
        "导出接口哈希": 导出接口哈希(导出),
        "说明": "wasm 运行时清单（tools/gen_wasm_manifest.py 生成，别手改）；"
                "字段：abi版本 / 语言版本 / 导出接口 / 导出接口哈希",
    }


def 文本() -> str:
    return json.dumps(生成(), ensure_ascii=False, indent=2) + "\n"


def 检查() -> int:
    """三方一致：`wasm/jishi-wasm.json` 与源码、胶水 ABI、语言版本。"""
    if not MANIFEST.is_file():
        print(f"❌ 缺少 {MANIFEST.relative_to(ROOT)}；先跑 python tools/gen_wasm_manifest.py",
              file=sys.stderr)
        return 1
    旧 = MANIFEST.read_text(encoding="utf-8")
    新 = 文本()
    if 旧 != 新:
        print(f"❌ {MANIFEST.relative_to(ROOT)} 与源码不一致；重跑 python tools/gen_wasm_manifest.py",
              file=sys.stderr)
        return 1
    清单 = json.loads(旧)
    abi, _ = 读源()
    if 清单.get("abi版本") != abi:
        print(f"❌ 清单 abi版本={清单.get('abi版本')} 与 wasm/src/lib.rs 的 {abi} 不一致",
              file=sys.stderr)
        return 1
    胶水 = SHIM.read_text(encoding="utf-8")
    m = _SHIM_ABI_RE.search(胶水)
    if not m:
        print("❌ 在 wasm/jishi-wasm.js 里找不到 `var ABI_VERSION = N;`", file=sys.stderr)
        return 1
    if int(m.group(1)) != abi:
        print(f"❌ wasm/jishi-wasm.js 的 ABI_VERSION={m.group(1)} 与清单/源码的 {abi} 不一致",
              file=sys.stderr)
        return 1
    print(f"✓ wasm 清单一致（ABI {abi} · 语言 {清单['语言版本']} · "
          f"{len(清单['导出接口'])} 个导出 · {清单['导出接口哈希'][:19]}…）")
    return 0


def main(argv: list[str]) -> int:
    if "--check" in argv or "--检查" in argv:
        return 检查()
    MANIFEST.write_text(文本(), encoding="utf-8", newline="\n")
    清单 = json.loads(MANIFEST.read_text(encoding="utf-8"))
    print(f"✓ 写出 {MANIFEST.relative_to(ROOT)}（ABI {清单['abi版本']} · 语言 {清单['语言版本']} · "
          f"{len(清单['导出接口'])} 个导出）")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
