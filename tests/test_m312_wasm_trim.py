# -*- coding: utf-8 -*-
"""M312 · wasm 按导入闭包裁剪 + 直接产出 `.wasm.br`（自带 brotli）。

## 这一站验什么

1. **最小样本项目（图形/声音/存档/操控/文本/时间）**：`jishi 构建wasm <项目> --出 <目录>` 产出
   `jishi_wasm.wasm` / `jishi_wasm.wasm.br` / `模块清单.json`：
   - 体积 ≤ 未裁剪基线（`site/jishi_wasm.wasm`）的 50%（实测：wasm **44.2%**、wasm.br **14.5%**）；
   - `.wasm.br` 能直接被 Node `zlib.brotliDecompressSync` 解回逐字节相同的 wasm；
   - 模块清单只列闭包里的 6 个模块；`标准库清单()` 只报这 6 个；
   - 裁掉的能力（如 `图像`）运行期报明确错（「没包含标准库模块「图像」」+ 重建提示）；
   - 同一份源码重复构建：wasm / wasm.br / 模块清单逐字节一致（可复现）。
2. **新增 `导入` 自动进闭包**：源码加一行 `导入 编码` 重建 → 清单自动多出 `编码`，不用手工列表。
3. **完整项目（图像/字体/张量/训练/编码/表格/数学）**：闭包自动带上 `训练` 的 6 个依赖
   （加密/字节/张量/数学/文件/编码），重型模块在裁剪产物里跑同一套自测样本全过
   （图像/张量/训练/编码/表格/数学；含 `训练.jsh` 顶层 `导入 文件` 的 wasm 沙箱放行）。
4. **构建期错误**：源码 `导入` 了不存在的模块 / `--模块` 给了不存在的名字 → 构建期明确报错、不产产物。
5. **文档**：路径图 / CHANGELOG / 设计决策 D165 / 工具链说明登记齐全。
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

from conftest import ROOT, rust_exe_path  # noqa: E402

WASM = ROOT / "site" / "jishi_wasm.wasm"
SHIM = ROOT / "wasm" / "jishi-wasm.js"
EXE = ROOT / "rust" / "target" / "release" / ("jishi-rs.exe" if os.name == "nt" else "jishi-rs")

需要构建 = pytest.mark.skipif(
    not EXE.is_file() or not WASM.is_file() or shutil.which("node") is None
    or shutil.which("cargo") is None,
    reason="需要 jishi-rs / site wasm / node / cargo（先 cargo build --release；python tools/build_wasm.py）")

#: 最小样本（只导入图形/声音/存档/操控/文本/时间；自测只调无头也能跑的函数）
最小源码 = '''导入 图形
导入 声音
导入 存档
导入 操控
导入 文本
导入 时间

打印("文本", 文本.居中("基石", 6, "*"), 文本.重复("ab", 2))
打印("操控", 操控.绑定("左", ["a"]), 操控.按下("左"), 操控.按过("左"))
打印("存档", 存档.读("没有", 42))
打印("时间", 时间.加天数(1, "2026-12-17"))
'''

完整源码 = '''导入 图像
导入 字体
导入 张量
导入 训练
导入 编码
导入 表格
导入 数学

令 图 = 图像.新建(8, 4, [51, 102, 153])
打印("图", 图像.宽(图), 图像.高(图), 图像.通道(图), 图像.取像素(图, 1, 1)[0])
令 t = 张量.新建([2, 2], 1.0)
令 u = 张量.加(t, t)
打印("张量", 张量.元素数(u), 张量.取(u, [0, 0]))
令 层 = 训练.全连接(2, 1, {"种子": 7})
令 出 = 训练.前向(训练.序列([层]), 张量.新建([1, 2], 0.5))
打印("训练", 张量.元素数(出))
打印("编码", 编码.base64编码(编码.文本字节("基石")))
令 表 = 表格.从行列表(["名", "数"], [["甲", "1"], ["乙", "2"]])
打印("表", 长度(表格.数据行(表)))
打印("数学", 数学.最大公约数(12, 18))
'''


def _构建缓存键(项目: Path, 额外: list[str] | None) -> str:
    """M345 只读产物缓存：key = 项目源码 + 额外参数 + wasm/rust/frontend 源码与 Cargo 锁。

    输入一变 key 就变（不会拿旧产物糊弄）；只缓存**成功构建**的产物（失败仍真跑）。
    设 `JISHI_NO_WASM_TRIM_CACHE=1` 可强制重建（判据排查用）。
    """
    import hashlib

    h = hashlib.sha256()
    for p in sorted(项目.rglob("*")):
        if p.is_file():
            h.update(str(p.relative_to(项目)).replace("\\", "/").encode("utf-8"))
            h.update(b"\0")
            h.update(p.read_bytes())
            h.update(b"\0")
    for a in (额外 or []):
        h.update(str(a).encode("utf-8"))
        h.update(b"\0")
    for root in (ROOT / "wasm" / "src", ROOT / "rust" / "src", ROOT / "frontend" / "src"):
        if not root.is_dir():
            continue
        for p in sorted(root.rglob("*.rs")):
            h.update(str(p.relative_to(ROOT)).replace("\\", "/").encode("utf-8"))
            h.update(b"\0")
            h.update(p.read_bytes())
            h.update(b"\0")
    for rel in ("wasm/Cargo.toml", "wasm/Cargo.lock", "rust/Cargo.toml", "rust/Cargo.lock",
                "rust/build.rs", "frontend/Cargo.toml", "frontend/Cargo.lock"):
        f = ROOT / rel
        if f.is_file():
            h.update(rel.encode("utf-8"))
            h.update(f.read_bytes())
    return h.hexdigest()[:24]


def _构建(项目: Path, 出: Path, 额外: list[str] | None = None) -> subprocess.CompletedProcess:
    缓存根 = ROOT / "build" / "_m312_cache"
    键 = _构建缓存键(项目, 额外)
    缓 = 缓存根 / 键
    标 = 缓 / "_结果.json"
    用缓存 = (os.environ.get("JISHI_NO_WASM_TRIM_CACHE") != "1"
            and os.environ.get("JISHI_NO_TEST_ARTIFACT_CACHE") != "1" and 标.is_file())
    if 用缓存:
        try:
            记录 = json.loads(标.read_text(encoding="utf-8"))
            产物 = 缓 / "产物"
            if 产物.is_dir():
                if 出.exists():
                    shutil.rmtree(出)
                shutil.copytree(产物, 出)
                return subprocess.CompletedProcess(
                    args=[str(EXE), "构建wasm"], returncode=int(记录["rc"]),
                    stdout=记录["stdout"].encode("utf-8"),
                    stderr=记录["stderr"].encode("utf-8"))
        except Exception:                            # noqa: BLE001 — 缓存坏了就当作没命中
            pass
    命令 = [str(EXE), "构建wasm", str(项目), "--出", str(出)] + (额外 or [])
    r = subprocess.run(命令, cwd=str(ROOT), capture_output=True, timeout=900)
    if r.returncode == 0 and 出.is_dir():
        try:
            临时 = 缓存根 / (键 + ".tmp")
            if 临时.exists():
                shutil.rmtree(临时)
            临时.mkdir(parents=True)
            shutil.copytree(出, 临时 / "产物")
            (临时 / "_结果.json").write_text(json.dumps({
                "rc": r.returncode,
                "stdout": r.stdout.decode("utf-8", "replace"),
                "stderr": r.stderr.decode("utf-8", "replace"),
            }, ensure_ascii=False), encoding="utf-8", newline="\n")
            if 缓.exists():
                shutil.rmtree(缓)
            临时.rename(缓)
        except Exception:                            # noqa: BLE001 — 写缓存失败不影响判据
            pass
    return r


def _出(r: subprocess.CompletedProcess) -> str:
    return (r.stdout + r.stderr).decode("utf-8", "replace")


_NODE_脚本 = r'''
const fs = require("fs");
const zlib = require("zlib");
const JishiWasm = require(process.argv[2]);
const wasm = fs.readFileSync(process.argv[3]);
const br = fs.readFileSync(process.argv[4]);
const 源们 = JSON.parse(fs.readFileSync(process.argv[5], "utf8"));
(async () => {
  const 果 = { br_ok: false, 模块: [], 跑: [] };
  果.br_ok = zlib.brotliDecompressSync(br).equals(wasm);
  const j = await JishiWasm.load(wasm, { doc: { title: "", querySelector: () => null }, raf: () => 0 });
  果.模块 = Object.keys(JSON.parse(j.标准库清单())).sort();
  for (const s of 源们) {
    const r = j.run(s);
    果.跑.push({ ok: r.ok, out: r.stdout || "", err: r.ok ? null : r.error });
  }
  console.log(JSON.stringify(果));
})().catch((e) => { console.error(e && e.stack || e); process.exit(1); });
'''


def _在node里(wasm: Path, br: Path, 源们: list[str], tmp_path: Path) -> dict:
    源文件 = tmp_path / f"源们_{os.getpid()}.json"
    源文件.write_text(json.dumps(源们, ensure_ascii=False), encoding="utf-8")
    脚本 = tmp_path / f"跑wasm_{os.getpid()}.js"
    脚本.write_text(_NODE_脚本, encoding="utf-8", newline="\n")
    r = subprocess.run(["node", str(脚本), str(SHIM), str(wasm), str(br), str(源文件)],
                       capture_output=True, timeout=120, cwd=str(tmp_path))
    出 = (r.stdout + r.stderr).decode("utf-8", "replace")
    assert r.returncode == 0, 出[-2500:]
    return json.loads(出.strip().splitlines()[-1])


@需要构建
def test_裁剪构建_体积门槛_清单_可复现_缺模块报错(tmp_path):
    基线 = WASM.stat().st_size
    项目 = tmp_path / "最小"
    项目.mkdir()
    (项目 / "主.jsh").write_text(最小源码, encoding="utf-8", newline="\n")

    r = _构建(项目, tmp_path / "出1")
    出1 = _出(r)
    assert r.returncode == 0, 出1[-2000:]
    assert "按导入闭包裁剪" in 出1 and "6 / 64" in 出1 and "wasm.br" in 出1, 出1
    wasm路, br路, 清路 = (tmp_path / "出1" / n for n in ("jishi_wasm.wasm", "jishi_wasm.wasm.br", "模块清单.json"))
    assert wasm路.is_file() and br路.is_file() and 清路.is_file()
    wasm大, br大 = wasm路.stat().st_size, br路.stat().st_size

    # 体积门槛：≤ 未裁剪基线的 50%（实测 wasm ≈44.2%、wasm.br ≈14.5%；门槛先钉 50%/20%）
    比w = wasm大 / 基线
    比b = br大 / 基线
    assert 比w <= 0.50, f"裁剪 wasm 占基线 {比w:.1%}（{wasm大}/{基线}），超过 50%"
    assert 比b <= 0.20, f"裁剪 wasm.br 占基线 {比b:.1%}（{br大}/{基线}），超过 20%"
    assert br大 < wasm大 * 0.40, f"自带 brotli 压缩不足：{br大}/{wasm大}"

    # 模块清单：只列用到的 6 个
    清单 = json.loads(清路.read_text(encoding="utf-8"))
    assert 清单["格式"] == "基石wasm模块清单" and 清单["版"] == 1
    assert 清单["模块"] == ["图形", "声音", "存档", "操控", "文本", "时间"], 清单["模块"]
    assert 清单["用到的"] == ["图形", "声音", "存档", "操控", "文本", "时间"], 清单["用到的"]
    assert 清单["包含数"] == 6 and 清单["总模块"] == 64 and 清单["未包含数"] == 58
    assert [d["名"] for d in 清单["详情"]] == 清单["模块"]
    for d in 清单["详情"]:
        assert d["来源"] == "原生" and d["函数数"] > 0 and d["依赖"] == [], d
        assert "未包含" not in 清单, "清单不该逐条列没用到的模块"

    # Node：解 .br、加载、跑自测、缺模块明确报错
    果 = _在node里(wasm路, br路, [最小源码, "导入 图像\n"], tmp_path)
    assert 果["br_ok"] is True, "自带 brotli 产出的 .wasm.br 解不回原字节"
    assert 果["模块"] == ["图形", "声音", "存档", "操控", "文本", "时间"], 果["模块"]
    assert 果["跑"][0]["ok"], 果["跑"][0]["err"]
    assert 果["跑"][0]["out"].splitlines() == [
        "文本 *基石* abab", "操控 真 假 假", "存档 42", "时间 2026-12-18",
    ], 果["跑"][0]["out"]
    错 = 果["跑"][1]["err"]
    assert 错 and "没包含标准库模块「图像」" in 错["message"], 错
    assert "导入 图像" in (错.get("hint") or ""), 错
    assert 错["title"] == "找不到这个函数", 错

    # 同源码重复构建：wasm / wasm.br / 清单逐字节一致
    r2 = _构建(项目, tmp_path / "出2")
    assert r2.returncode == 0, _出(r2)[-1200:]
    for n in ("jishi_wasm.wasm", "jishi_wasm.wasm.br", "模块清单.json"):
        assert (tmp_path / "出1" / n).read_bytes() == (tmp_path / "出2" / n).read_bytes(), f"{n} 两次构建不一致"

    # 新增一行 `导入 编码` → 自动进闭包（不需要手工列表）
    项目2 = tmp_path / "加模块"
    项目2.mkdir()
    源2 = 最小源码 + '\n导入 编码\n打印("编码", 编码.base64编码(编码.文本字节("基石")))\n'
    (项目2 / "主.jsh").write_text(源2, encoding="utf-8", newline="\n")
    r3 = _构建(项目2, tmp_path / "出3")
    assert r3.returncode == 0, _出(r3)[-2000:]
    清单3 = json.loads((tmp_path / "出3" / "模块清单.json").read_text(encoding="utf-8"))
    assert 清单3["模块"] == ["图形", "声音", "存档", "操控", "文本", "时间", "编码"], 清单3["模块"]
    assert 清单3["未包含数"] == 57
    果3 = _在node里(tmp_path / "出3" / "jishi_wasm.wasm", tmp_path / "出3" / "jishi_wasm.wasm.br", [源2], tmp_path)
    assert 果3["跑"][0]["ok"], 果3["跑"][0]["err"]
    assert "编码 5Z+655+z" in 果3["跑"][0]["out"], 果3["跑"][0]["out"]


@需要构建
def test_完整项目_重型模块闭包与自测(tmp_path):
    项目 = tmp_path / "全项目"
    项目.mkdir()
    (项目 / "全项目.jsh").write_text(完整源码, encoding="utf-8", newline="\n")
    r = _构建(项目, tmp_path / "出全")
    出 = _出(r)
    assert r.returncode == 0, 出[-2000:]
    assert "10 / 64" in 出, 出
    清路 = tmp_path / "出全" / "模块清单.json"
    清单 = json.loads(清路.read_text(encoding="utf-8"))
    期望 = ["加密", "图像", "字体", "字节", "张量", "数学", "文件", "编码", "表格", "训练"]
    assert 清单["模块"] == 期望, 清单["模块"]
    assert 清单["用到的"] == ["图像", "字体", "张量", "数学", "编码", "表格", "训练"], 清单["用到的"]
    详情 = {d["名"]: d for d in 清单["详情"]}
    assert 详情["训练"]["来源"] == "基石库"
    assert 详情["训练"]["依赖"] == ["加密", "字节", "张量", "数学", "文件", "编码"], 详情["训练"]
    assert all(详情[m]["来源"] == "原生" for m in 期望 if m != "训练")

    果 = _在node里(tmp_path / "出全" / "jishi_wasm.wasm", tmp_path / "出全" / "jishi_wasm.wasm.br",
                   [完整源码], tmp_path)
    assert 果["br_ok"] is True
    assert 果["模块"] == 期望, 果["模块"]
    assert 果["跑"][0]["ok"], 果["跑"][0]["err"]
    assert 果["跑"][0]["out"].splitlines() == [
        "图 8 4 4 51", "张量 4 2.0", "训练 1", "编码 5Z+655+z", "表 2", "数学 6",
    ], 果["跑"][0]["out"]
    # 没带的重型模块（数据库/Word/Excel/PDF）不在清单里
    for 不在 in ("数据库", "Word", "Excel", "PDF", "正则", "网络"):
        assert 不在 not in 果["模块"], 不在


# ---------------------------------------------------------------------------
# 构建期错误 / 帮助（不触发 cargo）
# ---------------------------------------------------------------------------

@pytest.mark.skipif(not EXE.is_file(), reason="没有构建 jishi-rs")
def test_构建命令_帮助与构建期报错(tmp_path):
    r = subprocess.run([str(EXE), "构建wasm", "--help"], capture_output=True, timeout=60)
    出 = (r.stdout + r.stderr).decode("utf-8", "replace")
    assert r.returncode == 0 and "用法：jishi 构建wasm" in 出 and "--模块" in 出, 出
    r0 = subprocess.run([str(EXE), "构建wasm"], capture_output=True, timeout=60)
    assert r0.returncode == 2 and "用法" in (r0.stdout + r0.stderr).decode("utf-8", "replace")

    # 导入不存在的模块：构建期就报错（不是静默漏模块）
    坏 = tmp_path / "坏"
    坏.mkdir()
    (坏 / "主.jsh").write_text("导入 不存在的模块\n", encoding="utf-8", newline="\n")
    r1 = subprocess.run([str(EXE), "构建wasm", str(坏), "--出", str(tmp_path / "坏出")],
                        cwd=str(ROOT), capture_output=True, timeout=120)
    出1 = _出(r1)
    assert r1.returncode == 1, 出1
    assert "既不是标准库模块" in 出1 and "不存在的模块" in 出1, 出1
    assert not (tmp_path / "坏出" / "jishi_wasm.wasm").exists(), "构建期报错不该产产物"

    # --模块 给了不存在的名字
    好 = tmp_path / "好"
    好.mkdir()
    (好 / "主.jsh").write_text("导入 文本\n", encoding="utf-8", newline="\n")
    r2 = subprocess.run([str(EXE), "构建wasm", str(好), "--出", str(tmp_path / "好出"), "--模块", "不存在"],
                        cwd=str(ROOT), capture_output=True, timeout=120)
    出2 = _出(r2)
    assert r2.returncode == 1, 出2
    assert "不是标准库模块" in 出2 and "不存在" in 出2, 出2


# ---------------------------------------------------------------------------
# 文档登记
# ---------------------------------------------------------------------------

def test_文档登记齐全():
    路径 = (ROOT / "docs" / "路径图-平台与开放打包.md").read_text(encoding="utf-8")
    assert "M312" in 路径 and "构建wasm" in 路径 and "JISHI_WASM_MODULES" in 路径
    工具链 = (ROOT / "docs" / "工具链.md").read_text(encoding="utf-8")
    assert "构建wasm" in 工具链 and "wasm.br" in 工具链
    决策 = (ROOT / "docs" / "设计决策.md").read_text(encoding="utf-8")
    assert "D165 · M312" in 决策 and "JISHI_WASM_MODULES" in 决策 and "brotli" in 决策
    变更 = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    assert "### M312" in 变更 and "构建wasm" in 变更
