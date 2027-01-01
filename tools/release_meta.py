# -*- coding: utf-8 -*-
"""生成/校验**发布元数据 JSON**（M376 / 新官网 G9）。

每版一份稳定 JSON：`docs/发布元数据/<版本>.json`，供文档站消费，并把
「文档 — 示例 — CHANGELOG」的一致性变成可脚本校验的事实。

## 字段（格式版本 1）

| 字段 | 含义 |
|---|---|
| `格式` / `格式版本` | 固定 `"jishi-release-meta"` / `1` |
| `版本` | 语义化版本（如 `0.4.1`） |
| `日期` | 取 `CHANGELOG.md` 该版标题里的 `YYYY-MM-DD` |
| `一句话` | 该版标题括号里的「主菜：…」（去掉 markdown 粗体）；没有则取正文首段 |
| `变更摘要` | 该版正文里的 `###` 小节标题列表（按出现顺序） |
| `示例清单` | 自检工具 `tools/docs_examples.py` 收集的全部可运行单元：`来源` / `名称` / `类型` / `哈希` |
| `示例数` | `len(示例清单)` |
| `契约哈希` | `"sha256:" + sha256(紧凑有序 JSON({"语言规格": 规格去 content_hash, "示例清单": [来源,名称,哈希]}))` |

契约哈希的独立复算口径写死在上面 —— 任何语言 API（标准库/方法/关键字…）
或示例内容的改动都会让它变，文档站 / 发布检查可用它判断「这份元数据对应哪一版契约」。

用法：
    python tools/release_meta.py                 # 生成最新已发布版本（CHANGELOG 最高正式版）
    python tools/release_meta.py --版本 0.4.1    # 指定版本
    python tools/release_meta.py --check         # 校验 docs/发布元数据/ 下所有文件与现源码一致
"""
from __future__ import annotations

import hashlib
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(ROOT / "tools") not in sys.path:
    sys.path.insert(0, str(ROOT / "tools"))

CHANGELOG = ROOT / "CHANGELOG.md"
OUT_DIR = ROOT / "docs" / "发布元数据"
格式 = "jishi-release-meta"
格式版本 = 1

_版本段 = re.compile(
    r"^## \[([^\]]+)\] - (\d{4}-\d{2}-\d{2})(?:（(.*?)）)?\s*\n(.*?)(?=^## \[|\Z)",
    re.S | re.M,
)


def 读版本表() -> dict[str, dict]:
    """解析 CHANGELOG 里所有带日期的正式版段 → `{版本: {"日期", "一句话", "变更摘要"}}`。"""
    text = CHANGELOG.read_text(encoding="utf-8")
    out: dict[str, dict] = {}
    for m in _版本段.finditer(text):
        版本 = m.group(1).strip()
        if not re.fullmatch(r"\d+\.\d+\.\d+", 版本):
            continue
        日期 = m.group(2)
        主菜 = (m.group(3) or "").strip()
        正文 = m.group(4)
        if 主菜:
            一句话 = 主菜
            if 一句话.startswith("主菜："):
                一句话 = 一句话[len("主菜："):]
            一句话 = 一句话.replace("**", "").strip()
        else:
            段 = []
            for ln in 正文.splitlines():
                t = ln.strip()
                if not t:
                    if 段:
                        break
                    continue
                if t.startswith("#"):
                    break
                段.append(t)
            一句话 = " ".join(段).replace("**", "").replace("`", "").strip()
        摘要 = [h.strip() for h in re.findall(r"^### (.+)$", 正文, re.M)]
        out[版本] = {"日期": 日期, "一句话": 一句话, "变更摘要": 摘要}
    return out


def 版本键(v: str) -> tuple[int, int, int]:
    a, b, c = v.split(".")
    return int(a), int(b), int(c)


def _契约哈希(规格: dict, 示例清单: list[dict]) -> str:
    规格去哈希 = {k: v for k, v in 规格.items() if k != "content_hash"}
    对象 = {
        "语言规格": 规格去哈希,
        "示例清单": [
            {"来源": x["来源"], "名称": x["名称"], "哈希": x["哈希"]}
            for x in 示例清单
        ],
    }
    正文 = json.dumps(对象, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return "sha256:" + hashlib.sha256(正文.encode("utf-8")).hexdigest()


def 生成(版本: str | None = None) -> dict:
    from oracle.jishi.ai import build_lang_spec
    import docs_examples as de

    表 = 读版本表()
    if 版本 is None:
        版本 = max(表, key=版本键)
    if 版本 not in 表:
        raise SystemExit(f"❌ CHANGELOG.md 里没有版本 {版本}（带日期的 `## [x.y.z] - YYYY-MM-DD`）")
    信息 = 表[版本]
    单元 = de.收集全部()["单元"]
    示例清单 = [
        {"来源": u["来源"], "名称": u["名称"], "类型": u["类别"], "哈希": de.代码哈希(u["代码"])}
        for u in 单元
    ]
    规格 = build_lang_spec()
    return {
        "格式": 格式,
        "格式版本": 格式版本,
        "版本": 版本,
        "日期": 信息["日期"],
        "一句话": 信息["一句话"],
        "变更摘要": 信息["变更摘要"],
        "示例清单": 示例清单,
        "示例数": len(示例清单),
        "契约哈希": _契约哈希(规格, 示例清单),
    }


def 文本(元数据: dict) -> str:
    return json.dumps(元数据, ensure_ascii=False, indent=2) + "\n"


def 检查() -> int:
    表 = 读版本表()
    if not 表:
        print("❌ CHANGELOG.md 里没解析到任何正式版", file=sys.stderr)
        return 1
    最新 = max(表, key=版本键)
    if not OUT_DIR.is_dir():
        print(f"❌ 缺少 {OUT_DIR.relative_to(ROOT)}；先跑 python tools/release_meta.py", file=sys.stderr)
        return 1
    文件们 = sorted(OUT_DIR.glob("*.json"))
    if not 文件们:
        print("❌ docs/发布元数据/ 下没有 JSON；先跑 python tools/release_meta.py", file=sys.stderr)
        return 1
    if not (OUT_DIR / f"{最新}.json").is_file():
        print(f"❌ 最新正式版 {最新} 没有元数据文件 docs/发布元数据/{最新}.json", file=sys.stderr)
        return 1
    for p in 文件们:
        版本 = p.stem
        if 版本 not in 表:
            print(f"❌ {p.relative_to(ROOT)} 对应的版本 {版本} 不在 CHANGELOG 里", file=sys.stderr)
            return 1
        新 = 文本(生成(版本))
        if p.read_text(encoding="utf-8") != 新:
            print(f"❌ {p.relative_to(ROOT)} 过期；重跑 python tools/release_meta.py --版本 {版本}",
                  file=sys.stderr)
            return 1
    print(f"✓ 发布元数据一致（{len(文件们)} 份，最新 {最新}）")
    return 0


def main(argv: list[str]) -> int:
    if "--check" in argv or "--检查" in argv:
        return 检查()
    版本 = None
    if "--版本" in argv:
        i = argv.index("--版本")
        if i + 1 >= len(argv):
            print("用法：python tools/release_meta.py [--版本 x.y.z] [--check]", file=sys.stderr)
            return 2
        版本 = argv[i + 1]
    元数据 = 生成(版本)
    # 示例清单先写进去，再算契约哈希（_契约哈希 只取 来源/名称/哈希 三键，不依赖类型）
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    出 = OUT_DIR / f"{元数据['版本']}.json"
    出.write_text(文本(元数据), encoding="utf-8", newline="\n")
    print(f"✓ 写出 {出.relative_to(ROOT)}（版本 {元数据['版本']} · {元数据['日期']} · "
          f"{元数据['示例数']} 个示例 · 契约 {元数据['契约哈希'][:19]}…）")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
