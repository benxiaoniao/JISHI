# -*- coding: utf-8 -*-
"""M251 · 嵌入层：把 Rust VM 包成能给「别人的程序」用的 C ABI。

## 这一站的判断（为什么押 Rust 不押 C）

| 文件 | 行数 | 是什么 |
|---|---|---|
| （已删）`cvm/src/jsvm.c` | 2906 | C VM 的字节码引擎 —— **M287 随 C VM 删除** |
| （已删）`oracle/jishi/cvm_bind.py` | 2173 | C VM 的宿主桥接 —— **M287 删除** |
| `rust/src/lib.rs` | 8960 | **语义自含**的完整 VM |

`jsvm.h` 里 `JsHost` 的 11 个回调是 `binop`/`compare`/`getattr`/`call` ——
**不是 I/O 钩子，是语义本身**。所以当年 C VM 的「零依赖」是**编译期**的假象：
运行时它把整个语义外包给了宿主。想在 Godot 里用它 = 要在 C 里重写 2173 行语义。

## 这条判据盯的五件事

1. **`jishi-ffi` 的 crate-type 只有 `rlib`** —— 防止有人又往里塞 `cdylib`：
   本机路径是中文，gnu 编 `cdylib` 会链接失败 ⇒ **日常构建当场坏掉**。
2. **`rust-embed` 能编出动态库**（没工具链就 skip）。
3. **9 个符号全在**（`nm` / `objdump` 查）。
4. **C 示例能编能跑**（最强证据 —— 不是「应该能」）。
5. **输出接管真的生效**（脚本的 `打印` 落进宿主回调，不进 stdout）。
"""

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
PY = sys.executable

# 🔴 **整条文件进串行节**（`计时` 那是历史标记名，真意是「别放并行」）。
#
# 理由：这个模块要跑 `cargo build --release`（十几秒纯 CPU）+ 两三次 gcc。
# 放在并行节里会把负载抬起来 —— 实测全量第 1 节从 **490 秒涨到 735 秒**，
# 然后 `test_m111` / `test_m138` 这类对负载敏感的判据开始偶发红
# （单独跑都是绿的）。AGENTS §1 第 3 条说的「CPU 太重会拖垮并行」就是这件事。
pytestmark = pytest.mark.重活   # M346：整条文件是 cargo/gcc 重活（不断言墙上时间）⇒ 第 3 节「重活节」
CRATE = ROOT / "rust-embed"
示例 = ROOT / "examples" / "embed" / "c"

#: 头文件里声明的全部入口 —— 少一个就是 ABI 破了
应导出 = [
    "jishi_embed_new",
    "jishi_embed_free",
    "jishi_embed_set_io",
    "jishi_embed_run_source",
    "jishi_embed_run_bytecode",
    "jishi_embed_compile",
    "jishi_embed_take_output",
    "jishi_embed_last_error",
    "jishi_embed_free_string",
    "jishi_embed_version",
]


def _能编() -> bool:
    """这台机器能不能编嵌入层（要有 cargo + 链接器 + dlltool）。"""
    if shutil.which("cargo") is None:
        return False
    if os.name == "nt" and shutil.which("dlltool") is None:
        return False  # gnu 工具链编 cdylib 需要它
    return True


def _能编c() -> bool:
    for c in ("gcc", "cc", "clang"):
        if shutil.which(c):
            return True
    return False


@pytest.fixture(scope="module")
def 动态库(tmp_path_factory):
    """编一次，整个模块共用（编一次十几秒）。"""
    if not _能编():
        pytest.skip("没有 cargo / dlltool —— 编不了嵌入层（发版时必须有）")
    r = subprocess.run([PY, str(ROOT / "tools" / "build_embed.py")],
                       capture_output=True, text=True, encoding="utf-8",
                       timeout=1200)
    assert r.returncode == 0, f"build_embed.py 失败：\n{r.stdout[-1500:]}\n{r.stderr[-1500:]}"
    目录 = ROOT / "dist" / "embed"
    库 = next((p for p in (目录 / "jishi_embed.dll",
                          目录 / "libjishi_embed.so",
                          目录 / "libjishi_embed.dylib") if p.is_file()), None)
    assert 库 is not None, f"dist/embed/ 里没有动态库：{list(目录.glob('*'))}"
    return 库


# ---------------------------------------------------------------------------
# 一、结构：别把 cdylib 塞回 jishi-ffi
# ---------------------------------------------------------------------------

def test_主crate的crate_type只有rlib():
    """🔴 这条是**护栏**，不是形式主义。

    本机项目路径是 `D:\\code\\基石`（中文）。gnu 工具链编 `cdylib` 时，
    rustc 生成的 `list.def` / `symbols.o` 路径带中文 ⇒ gcc 读不了 ⇒ 链接失败。
    而 `cargo build` 会**顺带编所有 crate-type** ⇒ 一旦把 `cdylib` 写进
    `rust/Cargo.toml`，**本机日常构建当场坏掉**（CI 是 ASCII 路径，看不出来）。
    """
    文 = (ROOT / "rust" / "Cargo.toml").read_text(encoding="utf-8")
    lib段 = 文.split("[lib]", 1)[1].split("\n[", 1)[0]
    # ⚠️ **只看生效的行**（去掉注释）—— 那里写着「为什么不用 cdylib」，
    #    注释里出现 `cdylib` 是正常的，不能当成违规。
    行们 = [ln.strip() for ln in lib段.splitlines()
            if ln.strip() and not ln.strip().startswith("#")]
    生效 = [ln for ln in 行们 if ln.startswith("crate-type")]
    assert not 生效 or 生效[0].replace(" ", "") == 'crate-type=["rlib"]', (
        f"`rust/Cargo.toml` 的 `[lib]` 里不该有 cdylib/staticlib（现在是 {生效}）—— "
        "它们是 `rust-embed/` 的事（中文路径会编不过）")


def test_嵌入crate依赖的是jishi_ffi而不是重写一份():
    文 = (CRATE / "Cargo.toml").read_text(encoding="utf-8")
    assert "jishi-ffi" in 文, "嵌入层必须复用主 crate，不能另写一份语义"
    assert "default-features = false" in 文, (
        "必须关默认特性 —— 否则会把 wry/tao/gtk 拉进来（嵌入场景不需要窗口）")


def test_头文件在且声明了全部入口():
    h = 示例 / "jishi_embed.h"
    assert h.is_file()
    文 = h.read_text(encoding="utf-8")
    for 名 in 应导出:
        assert 名 in 文, f"头文件里没有 {名}"


# ---------------------------------------------------------------------------
# 二、符号表：真的导出出来了
# ---------------------------------------------------------------------------

def test_动态库导出了十个符号(动态库):
    工具 = shutil.which("objdump") or shutil.which("nm")
    assert 工具, "没有 objdump / nm —— 查不了符号"
    if "objdump" in 工具:
        r = subprocess.run([工具, "-p", str(动态库)], capture_output=True,
                           text=True, encoding="utf-8", errors="replace")
        文 = r.stdout
    else:
        r = subprocess.run([工具, "-D", "--defined-only", str(动态库)],
                           capture_output=True, text=True, encoding="utf-8",
                           errors="replace")
        文 = r.stdout
    缺 = [名 for 名 in 应导出 if 名 not in 文]
    assert not 缺, f"这些符号没导出：{缺}"


# ---------------------------------------------------------------------------
# 三、C 示例：**真编真跑**（这一条才是「能嵌入」的证据）
# ---------------------------------------------------------------------------

@pytest.mark.skipif(not _能编c(), reason="没有 C 编译器")
def test_c示例能编能跑_并且输出被宿主接管(动态库, tmp_path):
    """把 `examples/embed/c/main.c` 编起来跑，检查：

    ① 它退出码 0（没崩）；
    ② 脚本的 `打印` **落进了宿主的缓冲区**（不是宿主的 stdout）；
    ③ 报错的文本**带源码行**（不是空框 —— 嵌入场景下磁盘上没有那个文件）；
    """
    for f in ("main.c", "jishi_embed.h"):
        shutil.copy2(示例 / f, tmp_path / f)
    shutil.copy2(动态库, tmp_path / 动态库.name)
    cc = next(c for c in ("gcc", "cc", "clang") if shutil.which(c))
    lib = 动态库.stem.replace("lib", "").replace("jishi_embed", "jishi_embed")
    r = subprocess.run([cc, "main.c", "-L.", f"-l{lib}", "-o", "demo"],
                       cwd=str(tmp_path), capture_output=True, text=True,
                       encoding="utf-8", errors="replace", timeout=300)
    assert r.returncode == 0, f"编 C 示例失败：\n{r.stderr[-1500:]}"

    exe = tmp_path / ("demo.exe" if os.name == "nt" else "demo")
    r2 = subprocess.run([str(exe)], cwd=str(tmp_path), capture_output=True,
                        text=True, encoding="utf-8", errors="replace", timeout=300)
    出 = r2.stdout + r2.stderr
    assert r2.returncode == 0, f"示例跑挂了：\n{出[-1500:]}"

    # ② 宿主接管的证据：示例里那个缓冲区打了标记
    assert "---------- 脚本输出 ----------" in 出
    assert "总分 259" in 出 and "平均 86.3" in 出, f"脚本输出不对：\n{出[-800:]}"
    # ③ 报错带源码行（`3 │ 打印(甲 / 乙)` 那一行 + `^`）
    assert "不能除以零" in 出
    assert "3 │" in 出 and "^" in 出, f"错误文本里没有源码行/指针：\n{出[-800:]}"
    # 预编译那步也走过
    assert "预编译出" in 出


def test_示例用的是别名导入_不是裸导入文本():
    """`导入 文本` 会把内建 `文本(值)` 遮掉（语言卡坑段第 2 条）。

    这个示例两个都要用（`文本(总)` + `文本库.小数位`）⇒ 必须别名。
    🔴 第一版就是这么错的 —— 示例本身跑挂了，是「示例必须能跑」这条规矩抓到的。
    """
    文 = (示例 / "main.c").read_text(encoding="utf-8")
    assert "导入 文本 为 文本库" in 文, "示例应该用别名导入"
    assert "文本库.小数位" in 文


@pytest.mark.skipif(not _能编c(), reason="没有 C 编译器")
def test_take_output_不设io时能取到输出(动态库, tmp_path):
    """`take_output` 是真 API，不能只验「符号在」。

    🔴 这条盯的是我改过的一个**行为**：第一版「没设 I/O 就写 stdout」，
    结果 `take_output` 永远拿到空（输出已经被送走了）。C 示例设了 I/O，
    所以那个例子**看不出**这个 bug —— 必须有一条**不设 I/O** 的判据。
    """
    (tmp_path / "t.c").write_text(r"""
#include <stdio.h>
#include <string.h>
#include "jishi_embed.h"

int main(void) {
    JishiVm *vm = jishi_embed_new();
    /* 故意**不** set_io */
    if (jishi_embed_run_source(vm, "打印(\"甲\")\n打印(\"乙\")\n", "a.jsh") != 0) {
        printf("跑挂了\n");
        return 1;
    }
    char *out = jishi_embed_take_output(vm);
    printf("[%s]", out ? out : "(空)");
    /* 取走之后必须清空 —— 第二次该是 NULL */
    char *again = jishi_embed_take_output(vm);
    printf("|%s|", again == NULL ? "NULL" : again);
    jishi_embed_free_string(out);
    jishi_embed_free_string(again);
    jishi_embed_free(vm);
    return 0;
}
""", encoding="utf-8")
    shutil.copy2(示例 / "jishi_embed.h", tmp_path / "jishi_embed.h")
    shutil.copy2(动态库, tmp_path / 动态库.name)
    cc = next(c for c in ("gcc", "cc", "clang") if shutil.which(c))
    r = subprocess.run([cc, "t.c", "-L.", "-ljishi_embed", "-o", "t"],
                       cwd=str(tmp_path), capture_output=True, text=True,
                       encoding="utf-8", errors="replace", timeout=300)
    assert r.returncode == 0, f"编失败：\n{r.stderr[-1000:]}"
    exe = tmp_path / ("t.exe" if os.name == "nt" else "t")
    r2 = subprocess.run([str(exe)], cwd=str(tmp_path), capture_output=True,
                        text=True, encoding="utf-8", errors="replace", timeout=300)
    出 = (r2.stdout + r2.stderr).strip()
    assert r2.returncode == 0, f"跑失败：{出[-600:]}"
    # 输出里应当有甲和乙（顺序：output 在前）
    assert "甲" in 出 and "乙" in 出, f"take_output 没拿到输出：{出[:400]}"
    # 取走之后必须清空
    assert "|NULL|" in 出, f"第二次 take_output 不该还有东西：{出[:400]}"
