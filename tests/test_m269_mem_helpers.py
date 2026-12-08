# -*- coding: utf-8 -*-
"""M269 · 内存侧两件：`压缩.压缩字节/解压字节` · `表格.从行列表`。

来源：`营造框架` 清单里两处「只能先落文件」。

## ① 压缩字节 / 解压字节

`压缩文件`/`解压文件` 是**文件对文件**。想把一段数据压一下**存进数据库 /
塞进响应 / 发给别的进程**，以前只能先写临时文件再读回来 ——
临时文件要清理、会被并发踩、失败时留垃圾，三件都不该由用户操心。

🔴 **`解压字节` 返回字节、不是文本**（与 `解压文件` 刻意不同）：
内存版的主要用途就是二进制（图片 / wasm / 压缩包套压缩包）。

## ② 表格.从行列表

以前只能「先 `写表格` 到 CSV、再 `读表格` 读回来」。多余的文件往返 ——
而内存里明明已经有 `[[表头...], [行...]]`（从 JSON 解出来的、从接口拿到的）。

口径与 `读表格` 一致：**不给表头时第一行就是表头**。
"""

import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
RUST = ROOT / "rust" / "target" / "release" / ("jishi-rs.exe" if sys.platform == "win32" else "jishi-rs")

pytestmark = pytest.mark.skipif(not RUST.is_file(), reason="没有 Rust 宿主")


def _两边(源: str, tmp_path):
    p = tmp_path / "t.jsh"
    p.write_text(源, encoding="utf-8")
    宿 = subprocess.run([str(RUST), str(p)], capture_output=True, text=True,
                        encoding="utf-8", errors="replace", timeout=120, cwd=str(tmp_path))
    树 = subprocess.run([sys.executable, "-m", "oracle.jishi.cli", str(p)],
                        capture_output=True, text=True, encoding="utf-8",
                        errors="replace", timeout=120, cwd=str(ROOT))
    return 宿, 树


# ---------------------------------------------------------------------------
# ① 压缩字节 / 解压字节
# ---------------------------------------------------------------------------

_压缩脚本 = '''\
导入 压缩
导入 编码

令 原 = 编码.文本字节("你好基石" + "重复内容" * 200)
令 压 = 压缩.压缩字节(原)
令 解 = 压缩.解压字节(压)
打印("往返:", 编码.字节文本(解) == 编码.字节文本(原))
# gzip 套 gzip（二进制进、二进制出 —— 这正是「解压字节返回字节」的意义）
令 解2 = 压缩.解压字节(压缩.压缩字节(压))
打印("双层:", 解2 == 压)
'''


def test_压缩字节往返(tmp_path):
    宿, _ = _两边(_压缩脚本, tmp_path)
    assert 宿.returncode == 0, (宿.stdout + 宿.stderr)[:600]
    assert "往返: 真" in 宿.stdout, 宿.stdout[:400]
    # ⚠️ **不断言「变小」** —— Rust 侧的 `gzip_stored` 是**手写的 stored 块**
    #    （BTYPE=00，只打包不压缩），因为项目坚持**零第三方依赖**（没有 flate2）。
    #    `压缩文件` 从 M171 起就是这样，不是 M269 引入的。
    #    ⇒ 这条判据只钉「往返正确」；「压不压得下去」记在 CHANGELOG 的已知限制里。
    #    真正要压缩率的地方得自己上（Python 侧用的是 CPython 的 gzip，会真压）。
    assert "双层: 真" in 宿.stdout, f"gzip 套 gzip 失败：{宿.stdout[:400]}"


def test_压缩字节两侧都能用(tmp_path):
    """树遍历也要有（Python 侧一份实现）。"""
    树, _ = _两边(_压缩脚本, tmp_path)
    assert 树.returncode == 0, (树.stdout + 树.stderr)[:600]
    assert "往返: 真" in 树.stdout, 树.stdout[:400]


def test_解压字节要字节不要文本(tmp_path):
    """🔴 给文本要明确报错 —— 不静默（那是 M264 刚立的口径）。"""
    r = subprocess.run(
        [sys.executable, "-c",
         "import sys; sys.path.insert(0,'.')\n"
         "from oracle.jishi.stdlib.压缩 import 解压字节\n"
         "解压字节('这是文本')\n"],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        timeout=60, cwd=str(ROOT))
    assert r.returncode != 0, f"给文本居然没报错：{(r.stdout + r.stderr)[:400]}"


# ---------------------------------------------------------------------------
# ② 表格.从行列表
# ---------------------------------------------------------------------------

_表脚本 = '''\
导入 表格

令 a = 表格.从行列表([["姓名", "分数"], ["甲", 90], ["乙", 85]])
打印("头:", 表格.表头(a))
打印("行:", 长度(表格.数据行(a)))

令 b = 表格.从行列表([["甲", 90]], ["姓名", "分数"])
打印("头2:", 表格.表头(b))
打印("行2:", 长度(表格.数据行(b)))

尝试：
    表格.从行列表([])
    打印("空没报错")
捕获 异常 为 e：
    打印("空错:", e.类型)
'''


def test_从行列表不给表头就把首行当表头(tmp_path):
    宿, _ = _两边(_表脚本, tmp_path)
    assert 宿.returncode == 0, (宿.stdout + 宿.stderr)[:600]
    出 = 宿.stdout
    assert "头: ['姓名', '分数']" in 出, 出[:400]
    assert "行: 2" in 出, f"首行被当表头后应剩 2 行：{出[:400]}"


def test_从行列表给了表头就全是数据(tmp_path):
    宿, _ = _两边(_表脚本, tmp_path)
    assert "行2: 1" in 宿.stdout, f"给了表头时首行也是数据：{宿.stdout[:400]}"


def test_从行列表空列表要报错且两侧同类型(tmp_path):
    """🔴 两侧**错误类型**要一样 —— Python 侧第一版忘了导入 `RunValueError`，
    结果 `NameError` 被包装成「运行期错误」，Rust 是「值错误」。
    """
    宿, 树 = _两边(_表脚本, tmp_path)
    assert "空错: 值错误" in 宿.stdout, 宿.stdout[:300]
    树出 = "\n".join(x for x in 树.stdout.splitlines() if not x.startswith("提示："))
    assert "空错: 值错误" in 树出, f"树遍历的错误类型不对：{树出[:300]}"
