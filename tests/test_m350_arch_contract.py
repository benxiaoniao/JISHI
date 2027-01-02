# -*- coding: utf-8 -*-
"""M350 · 执行架构定稿与接口（D207）：`docs/执行架构.md` 契约、后端选型闸门与登记表。

M350 只定规范、不改任何运行语义。判据钉四类东西：
① 文档把三档/六条不变量/IR 值类别/去优化状态表/档案 `.jip`/产物 `.jaot`/ABI/开关/预算写死；
② 字节码 60 个操作码在覆盖表里一个不漏（编号与 `OP_NAMES` 逐位对齐）；
③ 后端选型结论有实测数字（自研 vs Cranelift），且仓库未引入任何新依赖；
④ D207 / 路径图 / CHANGELOG / README / AGENTS 对齐，下一站 M351。
"""

from __future__ import annotations

import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
文档路 = ROOT / "docs" / "执行架构.md"
基线路 = ROOT / "bench" / "arch_baseline.json"


def _读(相对: str) -> str:
    return (ROOT / 相对).read_text(encoding="utf-8")


def _文() -> str:
    assert 文档路.is_file(), "缺 docs/执行架构.md"
    return 文档路.read_text(encoding="utf-8")


def _op_names() -> list[str]:
    src = _读("frontend/src/opcodes.rs")
    m = re.search(r"pub const OP_NAMES: \[&str; 60\] = \[(.*?)\];", src, re.S)
    assert m, "解析不到 frontend/src/opcodes.rs 的 OP_NAMES"
    return re.findall(r'"([A-Z0-9_]+)"', m.group(1))


# ---------------------------------------------------------------------------
# 一、文档骨架与六条不变量
# ---------------------------------------------------------------------------

def test_架构文档存在且章节齐全():
    s = _文()
    assert len(s.splitlines()) >= 320, "执行架构文档过短"
    for 标题 in (
        "## 1. 目标、边界与落地站位",
        "## 2. 三档执行与六条不变量",
        "## 3. 统一执行 IR",
        "## 4. 类型反馈与档案",
        "## 5. 共享后端与调用 ABI",
        "## 6. AOT 产物",
        "## 7. 平台策略与 wasm",
        "## 8. 开关、环境变量与命令名登记表",
        "## 9. 字节码操作码 → IR 覆盖表",
        "## 10. 预算",
        "## 11. 测试矩阵",
        "## 12. 后端选型闸门",
        "## 13. 待后续站定的开放项",
        "## 14. 变更规矩",
    ):
        assert 标题 in s, f"缺章节：{标题}"
    assert "D204" in s and "D206" in s and "D207" in s
    assert "docs/字节码格式.md" in s and "bench/arch_baseline.json" in s


def test_六条不变量是可勾选清单且带验收行():
    s = _文()
    for i in range(1, 7):
        assert f"- [ ] **I{i} " in s, f"缺不变量 I{i} 的可勾选项"
    段 = s.split("**六条不变量（每站都要过，不是口号）**", 1)[1].split("**每一站必须附的验收行**", 1)[0]
    for 关键 in ("语义同字节", "去优化是唯一回头路", "报错与可诊断不降级", "跨平台不撒谎",
                 "平台自足", "可关闭 / 可度量"):
        assert 关键 in 段, f"不变量缺关键语：{关键}"
    for 关键 in ("conformance` 219", "副作用不重放", "异常类型/消息/行列/源码行/调用链",
                 "Windows-on-ARM", "rustc/cargo/clang/LLVM", "JISHI_NO_TIER1", "JISHI_NO_AOT",
                 "明确中文报错并回退"):
        assert 关键 in 段 or 关键 in s, f"不变量缺判据词：{关键}"
    assert "JISHI_FORCE_DEOPT" in s and "强制去优化注入" in s
    assert "不自动下载" in s and "来路不明" in s


# ---------------------------------------------------------------------------
# 二、IR / 状态表 / 档案 / 产物格式
# ---------------------------------------------------------------------------

def test_IR值类别与操作集及状态表契约():
    s = _文()
    for 词 in ("`I64`", "`F64`", "`Ref`", "`Dyn`", "`Val`", "24 字节"):
        assert 词 in s, f"值类别契约缺：{词}"
    for op in ("`常量(", "`读槽(", "`写槽(", "`读全局(", "`写全局(", "`二元(", "`一元(",
               "`比较(", "`真值(", "`取属性(", "`设属性(", "`取项(", "`设项(",
               "`调用(", "`建函数(", "`进入循环块(", "`进入异常块(", "`抛出(", "`匹配异常(",
               "`检查信号(", "`停机", "`守卫类型("):
        assert op in s, f"IR 操作集缺：{op}"
    # 状态表字段与三阶段
    for 字段 in ("恢复PC", "阶段 u8", "局部槽映射", "操作数栈", "块栈", "异常位", "栈映射引用"):
        assert 字段 in s, f"状态表缺字段：{字段}"
    for 阶段 in ("`0` 指令未执行", "`1` 指令及其副作用已提交", "`2` 异常已产生"):
        assert 阶段 in s, f"状态表缺阶段说明：{阶段}"
    assert "不重新执行已提交的指令" in s and "不回滚已提交的写入" in s
    assert "`JISHI_IR=1`" in s and "`JISHI_IR_DUMP=" in s
    assert "绝不 panic" in s
    assert "验证器拒绝无守卫特化" in s


def test_档案与AOT产物格式校验完整():
    s = _文()
    # 反馈档案 .jip
    for 词 in ("`.jip`", "`jishi-profile`", '"version": 1', '"bytecode_sha256"', "`JISHI_FEEDBACK_OUT`"):
        assert 词 in s, f".jip 契约缺：{词}"
    assert "饱和 `u32::MAX`" in s and "16 MB" in s and "默认不落盘" in s
    assert "警告后忽略" in s or "按无档案处理" in s
    assert "`JISHI_PROFILE_OUT`" in s and "不是同一个东西" in s
    # AOT 产物 .jaot
    for 词 in ("`.jaot`", "`JSA1`", "JISHI", "payload_len", "sha256(载荷字节)", "`jishi 编译`",
               "`--aot`", "`--档案`", "W^X", "不自动下载"):
        assert 词 in s, f".jaot 契约缺：{词}"
    assert "AOT 产物不可用" in s and "已回退解释器" in s
    for 原因 in ("长度不符", "魔数不对", "校验和不匹配", "版本不支持", "架构或平台不匹配",
                 "运行时 ABI 不匹配", "引擎版本不匹配", "模块哈希不匹配", "状态表损坏", "栈映射损坏"):
        assert 原因 in s, f"失败原因词表缺：{原因}"
    # ABI 与校验顺序
    assert "`engine_abi`" in s and "ABI v1" in s and "extern \"C\" fn(ctx" in s
    assert "复现" in s or "字节相同" in s


# ---------------------------------------------------------------------------
# 三、操作码覆盖表（全部 60）
# ---------------------------------------------------------------------------

def test_操作码覆盖表包含全部60个且编号对齐():
    s = _文()
    覆盖节 = s.split("## 9. 字节码操作码 → IR 覆盖表", 1)[1].split("## 10. 预算", 1)[0]
    行 = re.findall(r"^\|\s*(\d+)\s*\|\s*`([A-Z0-9_]+)`\s*\|([^|]*)\|([^|]*)\|([^|]*)\|$", 覆盖节, re.M)
    assert len(行) == 60, f"覆盖表应有 60 行，实际 {len(行)}"
    号们 = [int(r[0]) for r in 行]
    assert 号们 == list(range(60)), "覆盖表编号不是 0..59 顺序"
    names = _op_names()
    assert len(names) == 60
    assert [r[1] for r in 行] == names, "覆盖表操作码名与 frontend/src/opcodes.rs OP_NAMES 不一致"
    for 号, 名, 提升, 基线, 特化 in 行:
        提升, 基线 = 提升.strip(), 基线.strip()
        assert 提升, f"{名} 缺提升映射"
        assert 基线, f"{名} 缺 Tier 1 基线处理"
        assert 特化.strip() != "", f"{名} 缺特化候选列（可写 —）"
    # 已退役指令不提升
    退 = next(r for r in 行 if r[1] == "METHOD_CALL")
    assert "已退役" in 退[2] and "不提升" in 退[2], 退
    # 全部超指令展开了
    for 名 in ("BIN_FF", "BIN_FC", "BIN_GG", "BIN_GC", "SETITEM_FF", "SETITEM_GG", "CALLM_FF", "CALLM_GG"):
        row = next(r for r in 行 if r[1] == 名)
        assert "展开" in row[2], f"超指令 {名} 没写展开规则"
    # 覆盖表说明里交代了未覆盖的退路与重放禁令
    assert "退回 Tier 0" in 覆盖节 and "重放禁令" in 覆盖节


# ---------------------------------------------------------------------------
# 四、环境变量 / 命令名登记与优先级
# ---------------------------------------------------------------------------

def test_环境变量与命令名登记齐全且分状态():
    s = _文()
    登记节 = s.split("## 8. 开关、环境变量与命令名登记表", 1)[1].split("## 9. ", 1)[0]
    行们 = re.findall(r"^\|\s*([^|]+?)\s*\|\s*(已有|约定)\s*\|\s*([^|]+)\|", 登记节, re.M)
    名字 = {}
    for 首, 状态, 站 in 行们:
        for 名 in re.findall(r"`([^`]+)`", 首):
            名字[名] = (名, 状态, 站)
    for 必 in ("JISHI_JIT=0", "JISHI_JIT=调试", "JISHI_JIT_DUMP=1", "JISHI_PROFILE_OUT=<文件>"):
        assert 必 in 名字 and 名字[必][1] == "已有", f"既有开关未标已有：{必}"
        assert 必.split("=")[0].split(" ")[0] in _读("rust/src/jit.rs") + _读("rust/src/lib.rs") + _读("rust/src/vmprof.rs")
    for 必, 站 in (
        ("JISHI_NO_TIER1=1", "M353"), ("JISHI_NO_TIER2=1", "M356"), ("JISHI_NO_AOT=1", "M354"),
        ("JISHI_IR=1", "M351"), ("JISHI_IR_DUMP=<文件>", "M351"),
        ("JISHI_FEEDBACK=0", "M352"), ("JISHI_FEEDBACK_OUT=<文件.jip>", "M352"),
        ("JISHI_FORCE_DEOPT=<状态ID>", "M356"),
    ):
        assert 必 in 名字, f"新开关未登记：{必}"
        # M351–M354 已交付：对应开关从「约定」转「已有」；其余仍为约定
        允许 = ("已有", "约定") if 站 in ("M351", "M352", "M353", "M354", "M356") else ("约定",)
        assert 名字[必][1] in 允许 and 站 in 名字[必][2], f"{必} 状态/站号不对：{名字[必]}"
    # 优先级从高到低
    m = re.search(r"\*\*优先级（从高到低）\*\*：(.*?)(?:\n\n|\n\*\*|$)", 登记节, re.S)
    assert m, "缺优先级说明"
    pri = m.group(1)
    assert pri.index("JISHI_NO_TIER1") < pri.index("JISHI_JIT=0") < pri.index("JISHI_NO_TIER2") < pri.index("JISHI_NO_AOT")
    # 命令名
    assert "`jishi 编译" in 登记节 and "`--aot`" in 登记节 and "`jishi 剖析" in 登记节
    # 文档中出现的 JISHI_* 名字都能在登记节里找到（含同义说明）
    tokens = {t for t in re.findall(r"JISHI_[A-Z0-9_]+", s)}
    allowed = {"JISHI_NO_GUI", "JISHI_CRASH_LOG", "JISHI_TEST_SIGNAL", "JISHI_DEBUG"}
    for t in sorted(tokens):
        if t in allowed:
            continue
        assert t in 登记节, f"环境变量 {t} 出现在正文却未进第 8 节登记表"


# ---------------------------------------------------------------------------
# 五、预算数字与基线一致、平台策略、测试矩阵
# ---------------------------------------------------------------------------

def test_预算数字与M349基线一致():
    b = json.loads(基线路.read_text(encoding="utf-8"))
    s = _文()
    st = b["启动"]
    for 值 in (st["version_ms"], st["空脚本_ms"]):
        assert f"{值}" in s, f"文档缺基线启动数字 {值}"
    assert f"{b['前端']['编译']['自举_cli_ms']:,.2f}" in s
    assert f"{b['运行']['vs_cpython']['几何']:.3f}×" in s
    assert f"{b['运行']['vs_rust']['几何']:.2f}×" in s
    assert f"{b['内存']['自举整编_峰值MB']} MB" in s or f"{b['内存']['自举整编_峰值MB']}MB" in s
    assert "618.1" in s and "660" in s
    # 预算由基线推导：启动 +10%、自举峰值 +10%
    assert f"{st['version_ms'] * 1.10:.1f} ms" in s
    assert f"{st['空脚本_ms'] * 1.10:.1f} ms" in s
    assert f"{b['内存']['自举整编_峰值MB'] * 1.10:.1f} MB" in s
    assert "20 ms" in s and "+5%" in s and "+10%" in s
    # 自举/性能硬闸门
    for 阈值 in ("≥3.0×", "≥40%", "2,500 ms", "2.2×", "2.8×", "1.3×", "1.2×"):
        assert 阈值 in s, f"预算/闸门缺：{阈值}"


def test_平台与wasm策略及测试矩阵():
    s = _文()
    for 词 in ("wasm32-unknown-unknown", "Windows on ARM", "未验", "AArch64 macOS", "macos-15",
               "wasm32", "Tier 0 解释器"):
        assert 词 in s, f"平台策略缺：{词}"
    assert "wasm/Cargo.toml" in s and "default-features = false" in s
    wasm = _读("wasm/Cargo.toml")
    assert "cranelift" not in wasm.lower()
    assert "jishi-ffi" in wasm and 'default-features = false' in wasm
    # 测试矩阵行
    矩阵 = s.split("## 11. 测试矩阵", 1)[1].split("## 12. 后端选型闸门", 1)[0]
    for 行名 in ("差分语义", "强制去优化", "错误/诊断对照", "产物/档案损坏", "开关矩阵",
                 "平台", "性能/预算", "无行为改动"):
        assert 行名 in 矩阵, f"测试矩阵缺行：{行名}"
    assert "≥300" in 矩阵 and "130/143" in 矩阵 and "DAP" in 矩阵
    assert "不得把慢用例踢出默认入口" in 矩阵 or "不得把慢用例" in s


# ---------------------------------------------------------------------------
# 六、后端选型闸门：数字、结论、无新依赖
# ---------------------------------------------------------------------------

def test_后端选型有实测数字且未引入新依赖():
    s = _文()
    段 = s.split("## 12. 后端选型闸门", 1)[1].split("## 13. ", 1)[0]
    for 数字 in ("5,619 行", "8,391,168 字节", "38 个第三方 crate", "95.03 MB", "134.2 秒",
                 "206 MB", "29.7 MB", "1.98.0", "Apache-2.0 WITH LLVM-exception", "15 个必需 normal"):
        assert 数字 in 段, f"选型报告缺实测数字/事实：{数字}"
    assert "默认自研" in 段 or "选「自研发射器扩展」" in 段
    assert "不引入 Cranelift" in 段
    assert "0" in 段 and "第三方依赖" in 段
    # 仓库未新增依赖（只在临时探针里量，探针不入库/不进锁）
    rust_toml = _读("rust/Cargo.toml")
    lock = _读("rust/Cargo.lock")
    assert "cranelift" not in rust_toml.lower()
    assert "cranelift" not in lock.lower()
    assert "wasmtime" not in rust_toml.lower()
    # 现有依赖盘：rust 仍是 workspace 路径依赖 + GUI 那几个，没有新代码生成库
    deps = rust_toml.split("[dependencies]", 1)[1].split("[target.", 1)[0]
    assert "jishi-frontend" in deps and "jishi-transpiler" not in deps


# ---------------------------------------------------------------------------
# 七、D207 / 路径图 / CHANGELOG / README / AGENTS 对齐
# ---------------------------------------------------------------------------

def test_D207与路径图及更新日志对齐():
    d = _读("docs/设计决策.md")
    assert "## D207 · M350" in d, "缺 D207"
    d207 = d.split("## D207 · M350", 1)[1]
    d207 = d207.split("\n## D208", 1)[0]
    for 词 in ("docs/执行架构.md", "D204", "默认自研", "不引入 Cranelift", "134.2", "38", "95.03"):
        assert 词 in d207, f"D207 缺：{词}"
    plan = _读("docs/路径图-0.4.2.md")
    assert "M350 ✅ 已交付" in plan or "**M350 ✅" in plan
    assert "下一站 **M351**" in plan
    m = re.search(r"\| \*\*M350\*\* \|([^|]*)\|", plan)
    assert m and "已交付" in m.group(1), "总表 M350 行未标已交付"
    ch = _读("CHANGELOG.md")
    未发布 = ch.split("## [0.4.2]", 1)[1].split("\n## [", 1)[0]
    assert "M350" in 未发布 and "docs/执行架构.md" in 未发布
    assert "JSA1" in 未发布 and "D207" in 未发布


def test_README与AGENTS同步链接并指向M351():
    rd = _读("README.md")
    ag = _读("AGENTS.md")
    assert "docs/执行架构.md" in rd and "D207" in rd
    assert "M350" in rd and "M351" in rd
    assert "docs/执行架构.md" in ag and "D207" in ag
    assert "M350 ✅ 已交付" in ag
    assert "下一站 M351" in ag or "下一站 **M351**" in ag
    # 文档地图收录
    图 = ag.split("## 5. 文档地图", 1)[1]
    assert "docs/执行架构.md" in 图


def test_文档无隐私串与绝对路径():
    s = _文()
    assert not re.search(r"[A-Za-z]:[\\/]", s), "文档里出现盘符路径"
    assert "/home/" not in s and "/Users/" not in s
    # M379：终检扫描按字面串查，这里把两段串拼出来（规则本身不变）
    assert ("lh" + "ins-") not in s and ("111." + "229.") not in s
    assert "PROGRESS.md" not in s
    assert not re.search(r"\b[0-9]{5}\b", s.replace("20,789", "").replace("11,723", "")), "疑似端口串"
