# -*- coding: utf-8 -*-
"""M253 · 单文件应用：把一个 `.jsh` 打进 `jishi.exe` 的副本，双击就跑。

## 交付形态

```bash
jishi 单文件 你好.jsh -o 你好.exe      # → 一个 exe
./你好.exe                             # 直接跑（不需要基石、不需要旁边的 .jsh）
./你好.exe --解包                       # 把源码拿回来（用户丢了源码时的救命口）
```

## 载荷格式

```text
[ jishi.exe ][ 字节码 JSON ][ 源码 ][ 码起u64 码长u64 源起u64 源长u64 ][ JISHIAPP ]
```

尾部 40 字节索引 + 8 字节魔数。**从末尾倒着认**，不在文件里搜 —— 用户程序里
随便一段字符串都可能是类魔数的字节（这条来自 `packstub` 的教训）。

## 这一站的两个关键决定（判据盯着）

1. **字节码和源码都存**：只存字节码的话，用户丢了源码就永远拿不回来（那是他的
   程序，不是我们的）。多几 KB 换「不会把人坑死」。
2. **二次打包要剥掉旧载荷**：不然会越滚越大，而且**上一个程序的源码会留在里面**
   —— 那是隐私问题，不只是体积问题。
"""

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
RUST = ROOT / "rust" / "target" / "release" / ("jishi-rs.exe" if os.name == "nt" else "jishi-rs")

pytestmark = pytest.mark.skipif(not RUST.is_file(), reason="没有 Rust 宿主")


def _跑(args, cwd, timeout=120):
    return subprocess.run([str(RUST)] + args, cwd=str(cwd), capture_output=True,
                          text=True, encoding="utf-8", errors="replace",
                          timeout=timeout)


def test_生成单文件并跑出正确结果(tmp_path):
    """端到端：写脚本 → 打包 → **跑 exe** → 看输出。

    这条是这一站的**唯一硬证据** —— 不是「生成成功」，是「跑出来对」。
    """
    源 = tmp_path / "你好.jsh"
    源.write_text('导入 文本 为 文本库\n令 名 = "世界"\n打印("你好，" + 名)\n'
                  '令 总 = 0\n遍历 i 在 范围(1, 101)：\n    总 = 总 + i\n'
                  '打印("和 = " + 文本(总))\n', encoding="utf-8")
    出 = tmp_path / ("你好.exe" if os.name == "nt" else "你好")
    r = _跑(["单文件", str(源), "-o", str(出)], tmp_path)
    assert r.returncode == 0, (r.stdout + r.stderr)[:800]
    assert 出.is_file(), "没生成 exe"

    # 跑它（**不带任何参数** —— 那是双击的行为）
    r2 = subprocess.run([str(出)], cwd=str(tmp_path), capture_output=True,
                        text=True, encoding="utf-8", errors="replace", timeout=120)
    文 = r2.stdout + r2.stderr
    assert r2.returncode == 0, f"跑挂了：\n{文[:800]}"
    assert "你好，世界" in 文, f"输出不对：\n{文[:800]}"
    assert "和 = 5050" in 文, f"输出不对：\n{文[:800]}"


def test_解包能把源码拿回来(tmp_path):
    """🔴 这条是「不会把人坑死」的判据。

    用户拿到了 exe、源码丢了 —— 只要 `--解包` 还能拿回来，就还有救。
    只存字节码的话这条路根本不存在。
    """
    源 = tmp_path / "a.jsh"
    原文 = '打印("只有这一行")\n'
    源.write_text(原文, encoding="utf-8")
    出 = tmp_path / ("a.exe" if os.name == "nt" else "a")
    assert _跑(["单文件", str(源), "-o", str(出)], tmp_path).returncode == 0

    r = subprocess.run([str(出), "--解包"], cwd=str(tmp_path), capture_output=True,
                       text=True, encoding="utf-8", errors="replace", timeout=120)
    assert r.returncode == 0, (r.stdout + r.stderr)[:500]
    assert '打印("只有这一行")' in r.stdout, f"解包没出来：{r.stdout[:400]}"
    # 解出来的应当**逐字等于**原文（含末尾换行）
    assert r.stdout.replace("\r\n", "\n").rstrip("\n") == 原文.rstrip("\n")


def test_二次打包不会把旧程序留在里面(tmp_path):
    """**隐私判据**（不只是体积）。

    拿一个已经是单文件应用的 exe 再打一次包，如果把旧载荷留着，
    旧程序的源码就会跟着新程序发出去 —— 那是**数据泄漏**，不是「文件大了点」。
    """
    甲 = tmp_path / "甲.jsh"
    甲.write_text('打印("我是甲")\n', encoding="utf-8")
    甲exe = tmp_path / ("甲.exe" if os.name == "nt" else "甲")
    assert _跑(["单文件", str(甲), "-o", str(甲exe)], tmp_path).returncode == 0

    # 用**甲exe 自己**当「jishi」去打包乙 —— 模拟「拿一个单文件应用当宿主」
    乙 = tmp_path / "乙.jsh"
    乙.write_text('打印("我是乙")\n', encoding="utf-8")
    乙exe = tmp_path / ("乙.exe" if os.name == "nt" else "乙")

    # ⚠️ 这里不能真拿甲exe 当宿主（它是内置程序，不认 `单文件` 参数）。
    #    改成：拷一份 jishi 二进制 → 用它打甲 → 再用**那个甲exe** 打乙
    #    （甲exe 有参数时走 CLI，`单文件` 子命令还在）。
    副本 = tmp_path / ("宿主.exe" if os.name == "nt" else "宿主")
    shutil.copy2(RUST, 副本)
    r = subprocess.run([str(副本), "单文件", str(甲), "-o", str(甲exe), "--覆盖"],
                       cwd=str(tmp_path), capture_output=True, text=True,
                       encoding="utf-8", errors="replace", timeout=120)
    assert r.returncode == 0, (r.stdout + r.stderr)[:500]
    # 现在「甲exe」本身就是一个单文件应用；用它当宿主打乙
    r2 = subprocess.run([str(甲exe), "单文件", str(乙), "-o", str(乙exe)],
                        cwd=str(tmp_path), capture_output=True, text=True,
                        encoding="utf-8", errors="replace", timeout=120)
    assert r2.returncode == 0, (r2.stdout + r2.stderr)[:600]

    # 关键：乙exe 里**不该**还能解出「我是甲」
    r3 = subprocess.run([str(乙exe), "--解包"], cwd=str(tmp_path), capture_output=True,
                        text=True, encoding="utf-8", errors="replace", timeout=120)
    文 = r3.stdout
    assert "我是乙" in 文, f"乙的源码没解出来：{文[:400]}"
    assert "我是甲" not in 文, (
        f"🔴 乙.exe 里还留着甲的程序源码 —— 那是数据泄漏，不只是体积：\n{文[:400]}")


def test_不是单文件应用时解包给明确的话(tmp_path):
    """拿普通 `jishi.exe` 去 `--解包`，要给**能照做**的话，不是含糊报错。"""
    副本 = tmp_path / ("plain.exe" if os.name == "nt" else "plain")
    shutil.copy2(RUST, 副本)
    r = subprocess.run([str(副本), "--解包"], cwd=str(tmp_path), capture_output=True,
                       text=True, encoding="utf-8", errors="replace", timeout=120)
    assert r.returncode != 0
    assert "不是基石的单文件应用" in (r.stdout + r.stderr), (r.stdout + r.stderr)[:400]


def test_内置程序报错时也能看懂(tmp_path):
    """单文件应用里报错，要和平时一样**有错误码 + 源码行**。

    用户拿着一个 exe 去问人，如果只看到「出错了」，没人帮得了他。
    """
    源 = tmp_path / "坏.jsh"
    源.write_text("令 甲 = 1\n打印(甲 / 0)\n", encoding="utf-8")
    出 = tmp_path / ("坏.exe" if os.name == "nt" else "坏")
    assert _跑(["单文件", str(源), "-o", str(出)], tmp_path).returncode == 0
    r = subprocess.run([str(出)], cwd=str(tmp_path), capture_output=True,
                       text=True, encoding="utf-8", errors="replace", timeout=120)
    文 = r.stdout + r.stderr
    assert r.returncode != 0, "除零应当失败"
    assert "不能除以零" in 文, f"错误码没出来：{文[:600]}"
    # 源码行来自**载荷里的源码**（不是磁盘上的文件 —— 那个可能已经删了）
    assert "打印(甲 / 0)" in 文, f"错误文本里没有源码行：{文[:600]}"

    # 🔴 **再删掉源文件跑一次** —— 这才是单文件应用的真实场景
    #    （用户机器上压根没有那个 .jsh）。
    #    源码行如果靠磁盘读，这一步就会「第 2 行」后面空空如也。
    源.unlink()
    r2 = subprocess.run([str(出)], cwd=str(tmp_path), capture_output=True,
                        text=True, encoding="utf-8", errors="replace", timeout=120)
    文2 = r2.stdout + r2.stderr
    assert "不能除以零" in 文2, f"源码删掉后错误码也没了：{文2[:600]}"
    assert "打印(甲 / 0)" in 文2, (
        f"🔴 源文件删掉后**看不到那行源码** —— 源码行是从磁盘读的，"
        f"而单文件应用的源码本来就不该在磁盘上：\n{文2[:600]}")


def test_停顿只在这些档位生效(tmp_path):
    """「双击跑完窗口闪一下就关」这条要能**验**，不能停在「应该会停」。

    🔴 为什么需要这条：判据自己跑在**管道**里，`is_terminal()` 恒为 false ——
    「自动档」在这里永远测不到。所以给了 `--停顿` / `--不停` 两个强制档：
      · `--停顿`：**必须**等输入（判据喂一行进去，它才退出）；
      · `--不停`：**必须**不等（管道里有残留输入也不能读）。
    自动档的正确性靠「Windows 双击控制台程序会新开控制台 ⇒ is_terminal=true」
    这条推理，真终端由用户双击验。
    """
    源 = tmp_path / "p.jsh"
    源.write_text('打印("跑完了")\n', encoding="utf-8")
    出 = tmp_path / ("p.exe" if os.name == "nt" else "p")
    assert _跑(["单文件", str(源), "-o", str(出)], tmp_path).returncode == 0

    # ① `--停顿`：喂一行输入，它应当**读到**那行才退出（并且打出提示语）
    r = subprocess.run([str(出), "--停顿"], input="\n", capture_output=True,
                       text=True, encoding="utf-8", errors="replace", timeout=60)
    文 = r.stdout + r.stderr
    assert r.returncode == 0, f"--停顿 跑挂了：{文[:400]}"
    assert "按回车键关闭" in 文, f"--停顿 没打提示语：{文[:400]}"

    # ② `--不停`：同样喂输入，但**不该**打出提示语（也不该等）
    r2 = subprocess.run([str(出), "--不停"], input="\n", capture_output=True,
                        text=True, encoding="utf-8", errors="replace", timeout=60)
    文2 = r2.stdout + r2.stderr
    assert r2.returncode == 0
    assert "按回车键关闭" not in 文2, f"--不停 不该打提示语：{文2[:400]}"

    # ③ 默认档（管道里）：**不停** —— 这是「重定向到文件不会卡住」的保证
    r3 = subprocess.run([str(出)], capture_output=True, text=True,
                        encoding="utf-8", errors="replace", timeout=60)
    文3 = r3.stdout + r3.stderr
    assert r3.returncode == 0
    assert "按回车键关闭" not in 文3, f"默认档在管道里不该停：{文3[:400]}"


def test_查看能报出元信息而且是语言版本(tmp_path):
    """`--查看` 要能说清「这是谁的程序、多大」。

    🔴 盯一个**具体的错**：第一版用了 `env!("CARGO_PKG_VERSION")` ——
    那是 `rust/Cargo.toml` 里 **crate 自己**的版本（0.1.0），
    不是**语言版本**（0.3.8）。`--查看` 打出来是「引擎版本：0.1.0」，
    用户以为装错了。正确来源是 `langdata::LANG_VERSION`。
    """
    源 = tmp_path / "v.jsh"
    源.write_text('打印("x")\n', encoding="utf-8")
    出 = tmp_path / ("v.exe" if os.name == "nt" else "v")
    assert _跑(["单文件", str(源), "-o", str(出)], tmp_path).returncode == 0

    r = subprocess.run([str(出), "--查看"], cwd=str(tmp_path), capture_output=True,
                       text=True, encoding="utf-8", errors="replace", timeout=60)
    文 = r.stdout + r.stderr
    assert r.returncode == 0, f"--查看 跑挂了：{文[:400]}"
    assert "单文件应用" in 文, f"没说清是什么：{文[:400]}"
    assert "字节码：" in 文 and "源码：" in 文, f"没报大小：{文[:400]}"
    # 版本必须是**语言版本**（从 pyproject 读，与 langdata.rs 同步）
    pyproject = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    语版 = next(ln.split('"')[1] for ln in pyproject.splitlines()
               if ln.startswith("version"))
    assert f"引擎版本：{语版}" in 文, (
        f"版本不对（应当是语言版本 {语版}，不是 crate 的 0.1.0）：{文[:400]}")


# ---------------------------------------------------------------------------
# M254：图标
# ---------------------------------------------------------------------------

ICO = ROOT / "assets" / "基石.ico"


def _objdump():
    for 名 in ("objdump", "x86_64-w64-mingw32-objdump"):
        p = shutil.which(名)
        if p:
            return p
    return None


@pytest.mark.skipif(os.name != "nt", reason="图标目前只在 Windows 上做")
@pytest.mark.skipif(not ICO.is_file(), reason="仓库里没有 assets/基石.ico")
def test_带图标的exe还能跑_而且资源里真有图标(tmp_path):
    """M254 的核心判据：**加了图标之后程序还能跑**，且资源段里真有图标。

    🔴 这条盯的是我踩的两个坑：

    ① **顺序**：第一版是「装载荷 → 写文件 → 塞图标」，结果 `UpdateResource`
       重写了整个 PE，尾部索引和载荷全没了 ⇒ 打出来的 exe **不进内置程序、进 REPL**
       （而且图标那步还报成功，很隐蔽）。
    ② **偏移**：改成「先塞图标、再 append 载荷」之后，索引里的偏移仍然从 0 算起
       ⇒ 读到的是 PE 头 ⇒ 「内置程序损坏（字节码不是 UTF-8）」。
       加了「基址 = 文件真实长度」才对。

    ⚠️ 资源检查用 `objdump`（PE 资源目录自己解析容易错 —— 我手写的那版就读偏了），
    没有 objdump 就跳过那一半（但仍验「能跑」）。
    """
    源 = tmp_path / "i.jsh"
    源.write_text('打印("有图标也能跑")\n', encoding="utf-8")
    出 = tmp_path / ("i.exe" if os.name == "nt" else "i")
    r = _跑(["单文件", str(源), "-o", str(出), "--图标", str(ICO)], tmp_path)
    assert r.returncode == 0, (r.stdout + r.stderr)[:800]

    # ① 程序还能跑（这是「不破坏二进制」的证据）
    r2 = subprocess.run([str(出)], cwd=str(tmp_path), capture_output=True,
                        text=True, encoding="utf-8", errors="replace", timeout=60)
    assert r2.returncode == 0, f"加图标后跑挂了：{(r2.stdout + r2.stderr)[:600]}"
    assert "有图标也能跑" in r2.stdout, f"输出不对：{r2.stdout[:400]}"
    # `--查看` 也还得好使（载荷没坏）
    r3 = subprocess.run([str(出), "--查看"], cwd=str(tmp_path), capture_output=True,
                        text=True, encoding="utf-8", errors="replace", timeout=60)
    assert r3.returncode == 0 and "单文件应用" in (r3.stdout + r3.stderr)

    # ② 资源段里真有图标组（RT_GROUP_ICON = 14）
    od = _objdump()
    if not od:
        pytest.skip("没有 objdump —— 跳过资源检查（但「能跑」已经验过）")
    r4 = subprocess.run([od, "-p", str(出)], capture_output=True, text=True,
                        encoding="utf-8", errors="replace", timeout=120)
    文 = r4.stdout
    # ⚠️ **这一步依赖 objdump 的具体措辞** —— 而不同发行版（GNU binutils / LLVM）
    #    的输出格式不一样：Windows CI 上就是 `.rsrc Resource Directory section:`
    #    这段根本没有（第一次跑 CI 时红在这）。
    # ⇒ 认不出格式就 **skip 这一步**（本机 GNU objdump 验过）；
    #    「能跑 + 体积变大」那两条是**不依赖工具**的，它们永远生效。
    if ".rsrc" not in 文:
        pytest.skip(f"这台机器的 objdump 输出格式认不出资源段（{od}）—— 跳过资源检查，"
                    "但「能跑」已经验过")
    段 = 文.split(".rsrc Resource Directory section:", 1)
    if len(段) != 2:
        pytest.skip("objdump 没给资源目录细节（格式不同）")
    细节 = 段[1][:2000].lower()
    assert "0x00000e" in 细节 or "0x000003" in 细节, (
        f"资源目录里没有图标类型（RT_ICON=3 / RT_GROUP_ICON=14）：{细节[:600]}")


@pytest.mark.skipif(os.name != "nt", reason="只在 Windows 上做")
def test_没有图标时exe更小(tmp_path):
    """带图标的应当比不带的大（图标数据真写进去了）。

    ⚠️ 这条只是**弱证据**（体积变大也可能是别的原因），真正的证据是上面那条
    查资源目录。写在这里是因为它**零依赖、快**，能当第一道筛子。
    """
    if not ICO.is_file():
        pytest.skip("仓库里没有 assets/基石.ico")
    源 = tmp_path / "s.jsh"
    源.write_text('打印(1)\n', encoding="utf-8")
    无 = tmp_path / ("a.exe" if os.name == "nt" else "a")
    有 = tmp_path / ("b.exe" if os.name == "nt" else "b")
    assert _跑(["单文件", str(源), "-o", str(无)], tmp_path).returncode == 0
    assert _跑(["单文件", str(源), "-o", str(有), "--图标", str(ICO)], tmp_path).returncode == 0
    assert 有.stat().st_size > 无.stat().st_size, "带图标的没变大 —— 图标数据没写进去？"
