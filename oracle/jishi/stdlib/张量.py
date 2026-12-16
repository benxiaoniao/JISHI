# -*- coding: utf-8 -*-
"""基石标准库：张量（M301）。AI 训练的地基 —— 构造、逐元素（广播）、矩阵乘、归约、激活、随机。

## 为什么要有它（路径图 §8.2 的实测，不是猜测）

同一台机器、同一个口径：

| 做法 | 吞吐 | 一个 epoch（MLP 1024→128→146，1168 条） |
|---|---|---|
| `矩阵.乘`（Rust **原生**） | **248 MFLOP/s** | ≈ 4.2 秒 |
| 手写下标循环（基石） | **4.7 M 乘加/s** | ≈ 112 秒（慢 26 倍） |

⇒ **热点算子放在宿主里，训练逻辑写在基石里**（M303 的 `训练.jsh`）。
这个模块只做算子，一个字的模型代码都没有。

## 三条刻意的决定

1. 🔴 **引用语义**（像 `字节缓冲`，但**不用关闭**）：`令 乙 = 甲` 拿到的是
   **同一个**张量，`置` / `加自` / `减自` 就地改它。想要独立一份用 `张量.复制`。
   理由：训练里每步都要更新权重（1168×1024 的浮点 = 9.5 MB），
   值语义的 `权重 = 权重 - 梯度 * 学习率` 每步都拷一遍再丢。
   ⚠️ **与 `图像` 正相反**（那个是不可变值类型，能当字典键）——
   一个是「数据」，一个是「工作区」。这也正是 `字节` 与 `字节缓冲` 的分工。
2. 🔴 **自带 PRNG**（xorshift64*）：**两宿主同一序列**。不用各宿主的 `random` ——
   那玩意儿三平台各说各话，「同种子可复现」就成了空话（M303 的权重初始化靠它，
   判据要拿同一条序列比权重）。
3. 🔴 **广播只按一条规矩**：从右往左比，每一维**要么相等、要么其中一个是 1**
   （与 NumPy 同一条）。不做「自动插轴」那种猜 —— 猜错时是静默算错。

## 数值口径：两宿主**逐字节相同**

所有运算都是 `f64`，且**两侧的运算顺序逐条镜像**（连 `矩阵乘` 的三重循环次序都一样）。
`矩阵乘` 用 i-k-j（内层顺着乙的行扫，缓存友好）；`+=` 的累加次序两侧相同 ⇒ 结果位相同。
`exp` / `ln` / `tanh` 走平台 libm（两侧都调同一个），同机上逐位一致。

## 用法

```python
导入 张量

令 权 = 张量.随机([4, 3], {"分布": "正态", "种子": 42})   # 4×3 的权重
令 入 = 张量.从列表([[1.0, 2.0, 3.0, 4.0]])              # 1×4 的输入
令 出 = 张量.矩阵乘(入, 权)                               # 1×4 × 4×3 → 1×3
打印(张量.形状(出))                                       # [1, 3]

# 训练一步：权重就地更新（不复制）
令 梯度 = 张量.新建([4, 3], 0.1)
张量.减自(权, 梯度)
```

⚠️ **`加自` / `减自` 是就地**（改的是那个对象，返回值是 `空`）；
   其余 `加` / `减` / `乘` / `除` / `激活` / `切片` / `洗牌` 都**返回新张量**。

⚠️ **`除` 遇到 0 会报错**（与语言里的 `1.0 / 0` 同一条：不能除以零），
   而不是给你一个 `inf` —— 训练里出现 `inf` 时要追的根因比报错难找得多。
"""

from __future__ import annotations

# libm 的四条（两侧都调平台 libm；同机上逐位一致）
from math import exp as _exp, log as _log, sqrt as _sqrt, tanh as _tanh

from ..errors import RunTypeError, RunValueError
from ..runtime import jishi_repr, type_name

__all__ = [
    "新建", "从列表", "到列表", "形状", "元素数", "复制", "取", "置",
    "加", "减", "乘", "除", "开方", "加自", "减自",
    "矩阵乘", "归约", "激活", "随机", "洗牌", "切片",
]

#: xorshift64* 的乘数（与 Rust 侧同一个常数）
_乘数 = 0x2545F4914F6CDD1D
#: 种子为 0 时换这个（0 是 xorshift 的死点，状态永远停在 0）
_零种子替代 = 0x9E3779B97F4A7C15
_掩码64 = 0xFFFFFFFFFFFFFFFF
#: `2^53`：`f64` 能精确表示的最大连续整数，`[0,1)` 的均匀数就按它归一
_二53 = 9007199254740992.0


class 张量:
    """引用语义的数值容器：形状（列表）+ 行优先的 `f64` 缓冲。

    ⚠️ **它是句柄**：`令 乙 = 甲` 是同一个张量；`置` / `加自` / `减自` 就地改。
       想要两份就 `张量.复制`。
    """

    __slots__ = ("形状", "数据")

    #: `类型()` 读它（与 Rust 侧 `NativeObj.type_name` 同口径）
    _jishi_type_name = "张量"

    def __init__(self, 形状: list, 数据: list):
        self.形状 = 形状
        self.数据 = 数据

    def __repr__(self):            # 与 Rust 的 `<{} 对象>` 逐字一致
        return "<张量 对象>"


# ---------------------------------------------------------------------------
# 小助手（报错文案与 Rust 侧逐字一致）
# ---------------------------------------------------------------------------

def _形状文本(s) -> str:
    return "x".join(str(d) for d in s)


def _显示(v) -> str:
    return jishi_repr(v, top=True)


def _取张(名: str, args, i: int) -> 张量:
    if i >= len(args):
        raise RunTypeError(f"「{名}」要一个张量，但没给")
    v = args[i]
    if isinstance(v, 张量):
        return v
    if getattr(v, "_jishi_type_name", None) is not None:
        raise RunTypeError(
            f"「{名}」要一个张量，但收到「{_显示(v)}」（{v._jishi_type_name}）")
    raise RunTypeError(
        f"「{名}」要一个张量，但收到「{_显示(v)}」（{type_name(v)}）")


def _要数(名: str, v) -> float:
    if isinstance(v, bool):
        return 1.0 if v else 0.0
    if isinstance(v, (int, float)):
        return float(v)
    raise RunTypeError(
        f"「{名}」要一个数字，但收到「{_显示(v)}」（{type_name(v)}）")


def _要整数(名: str, v, 什么: str) -> int:
    if isinstance(v, bool) or not isinstance(v, int):
        raise RunTypeError(f"「{名}」的「{什么}」要整数，但收到「{_显示(v)}」")
    return v


def _取形状(名: str, v) -> list:
    if not isinstance(v, (list, tuple)):
        raise RunTypeError(
            f"「{名}」的「形状」要一个整数列表（如 [2, 3]），但收到「{_显示(v)}」（{type_name(v)}）")
    if not v:
        raise RunValueError(f"「{名}」的「形状」至少要有一维")
    出 = []
    for i, d in enumerate(v):
        if isinstance(d, bool) or not isinstance(d, int):
            raise RunTypeError(
                f"「{名}」的「形状」第 {i + 1} 维不是整数（收到「{_显示(d)}」）")
        if d <= 0:
            raise RunValueError(
                f"「{名}」的「形状」每一维都要大于 0（第 {i + 1} 维是 {d}）")
        if d > 100_000_000:
            raise RunValueError(f"「{名}」的「形状」第 {i + 1} 维太大了（{d}）")
        出.append(d)
    总 = 1
    for d in 出:
        总 *= d
    if 总 > 200_000_000:
        raise RunValueError(f"「{名}」要 {总} 个元素，太多了（上限 2 亿）")
    return 出


def _广播形状(名: str, a, b) -> list:
    n = max(len(a), len(b))
    出 = [0] * n
    for i in range(n):
        da = 1 if i + len(a) < n else a[i + len(a) - n]
        db = 1 if i + len(b) < n else b[i + len(b) - n]
        if da == db:
            出[i] = da
        elif da == 1:
            出[i] = db
        elif db == 1:
            出[i] = da
        else:
            raise RunValueError(
                f"「{名}」的两个张量形状对不上：{_形状文本(a)} 与 {_形状文本(b)}"
                "（从右往左比，每一维要么相等、要么其中一个是 1）")
    return 出


def _广播步长(s, 出) -> list:
    n = len(出)
    m = len(s)
    st = [0] * n
    stride = 1
    for k in range(m - 1, -1, -1):
        st[n - m + k] = 0 if s[k] == 1 else stride
        stride *= s[k]
    return st


def _逐元素(a, sa, b, sb, 出形状, f):
    """广播逐元素。与 Rust 的 `逐元素` 同一条「里程表」进位 ⇒ 两侧同序。"""
    总 = 1
    for d in 出形状:
        总 *= d
    n = len(出形状)
    sta = _广播步长(sa, 出形状)
    stb = _广播步长(sb, 出形状)
    出 = [0.0] * 总
    多 = [0] * n
    ia = 0
    ib = 0
    for 平 in range(总):
        出[平] = f(a[ia], b[ib], 平)
        k = n
        while k > 0:
            k -= 1
            多[k] += 1
            ia += sta[k]
            ib += stb[k]
            if 多[k] < 出形状[k]:
                break
            多[k] = 0
            ia -= sta[k] * 出形状[k]
            ib -= stb[k] * 出形状[k]
    return 出


def _二元(名: str, args, f) -> 张量:
    x, y = args[0], args[1]
    if isinstance(x, 张量) and isinstance(y, 张量):
        出形状 = _广播形状(名, x.形状, y.形状)
        return 张量(出形状, _逐元素(x.数据, x.形状, y.数据, y.形状, 出形状, f))
    if isinstance(x, 张量):
        k = _要数(名, y)
        return 张量(list(x.形状), _逐元素(x.数据, x.形状, [k], [1], x.形状, f))
    if isinstance(y, 张量):
        k = _要数(名, x)
        return 张量(list(y.形状), _逐元素([k], [1], y.数据, y.形状, y.形状, f))
    raise RunTypeError(
        f"「{名}」至少要有一边是张量，但收到「{_显示(x)}」和「{_显示(y)}」")


def _就地循环(t: 张量, b, sb, f):
    sa = t.形状
    n = len(sa)
    stb = _广播步长(sb, sa)
    数据 = t.数据
    ib = 0
    多 = [0] * n
    for 平 in range(len(数据)):
        数据[平] = f(数据[平], b[ib])
        k = n
        while k > 0:
            k -= 1
            多[k] += 1
            ib += stb[k]
            if 多[k] < sa[k]:
                break
            多[k] = 0
            ib -= stb[k] * sa[k]


def _就地(名: str, args, f) -> None:
    t = _取张(名, args, 0)
    y = args[1]
    if isinstance(y, 张量):
        # ⚠️ `加自(甲, 甲)` 合法 —— 先把右边拷下来再就地改（同一个对象不能被
        #    一边读一边写）。与 Rust 侧同一条处理。
        b = list(y.数据)
        sb = list(y.形状)
        出形状 = _广播形状(名, t.形状, sb)
        if 出形状 != t.形状:
            raise RunValueError(
                f"「{名}」就地改的形状不能变：自己是 {_形状文本(t.形状)}，右边是 {_形状文本(sb)}")
        _就地循环(t, b, sb, f)
        return
    _就地循环(t, [_要数(名, y)], [1], f)
    return None


# ---------------------------------------------------------------------------
# 构造 / 查看
# ---------------------------------------------------------------------------

def 新建(形状, 初值=0.0):
    """`新建([2, 3], 0.0)`：按形状造一个全 `初值` 的张量（行优先）。"""
    args = [形状, 初值]
    形 = _取形状("新建", 形状)
    if isinstance(初值, bool):
        初值 = 1.0 if 初值 else 0.0
    elif isinstance(初值, (int, float)):
        初值 = float(初值)
    else:
        raise RunTypeError(f"「新建」的「初值」要一个数字，但收到「{_显示(初值)}」")
    总 = 1
    for d in 形:
        总 *= d
    return 张量(形, [初值] * 总)


def 从列表(嵌套):
    """`从列表([[1, 2], [3, 4]])`：嵌套数字列表 → 张量（形状自动推）。

    各层长度必须一致（不规则就报错并说明第几层差多少）—— 静默补 0 会让
    「数据本身有问题」变成「模型效果不好」。
    """
    形: list = []
    数据: list = []

    def 走(v, 层):
        if isinstance(v, (list, tuple)):
            if 层 == len(形):
                形.append(len(v))
            elif 形[层] != len(v):
                raise RunValueError(
                    f"「从列表」的嵌套列表每层长度要一致：第 {层} 层有 {len(v)} 个，"
                    f"前面是 {形[层]} 个")
            for x in v:
                走(x, 层 + 1)
            return
        if 层 != len(形):
            raise RunValueError("「从列表」的嵌套列表深度要一致（不能一层是数、一层还是列表）")
        if isinstance(v, bool):
            数据.append(1.0 if v else 0.0)
        elif isinstance(v, (int, float)):
            数据.append(float(v))
        else:
            raise RunTypeError(
                f"「从列表」里有元素不是数字：「{_显示(v)}」（{type_name(v)}）")

    走(嵌套, 0)
    if not 形:
        raise RunValueError("「从列表」要一个（可以嵌套的）数字列表")
    return 张量(形, 数据)


def 到列表(t):
    """`到列表(张)`：张量 → 嵌套列表（元素一律是小数）。

    ⚠️ **会复制**：之后改张量不会改这份列表（训练里要看权重就这样看一眼）。
    """
    t = _取张("到列表", [t], 0)

    形, 数据 = t.形状, t.数据

    def 递归(起: int, 层: int):
        n = 形[层]
        块 = 1
        for d in 形[层 + 1:]:
            块 *= d
        if 层 + 1 == len(形):
            return 数据[起:起 + n]
        return [递归(起 + i * 块, 层 + 1) for i in range(n)]

    return 递归(0, 0)


def 形状(t):
    """`形状(张)`：返回每一维的长度（列表）。"""
    return list(_取张("形状", [t], 0).形状)


def 元素数(t):
    """`元素数(张)`：一共多少个格子（各维相乘）。"""
    return len(_取张("元素数", [t], 0).数据)


def 复制(t):
    """`复制(张)`：独立的一份（改新的不影响旧的）。"""
    t = _取张("复制", [t], 0)
    return 张量(list(t.形状), list(t.数据))


# ---------------------------------------------------------------------------
# 取 / 置
# ---------------------------------------------------------------------------

def _算平下标(名: str, 形, 下标) -> int:
    if len(下标) != len(形):
        raise RunValueError(
            f"「{名}」要 {len(形)} 个下标（这是 {_形状文本(形)} 维的），给了 {len(下标)} 个")
    平 = 0
    for i, (d, k) in enumerate(zip(形, 下标)):
        if k < 0:
            k += d
        if k < 0 or k >= d:
            raise RunValueError(
                f"「{名}」的下标越界：第 {i + 1} 维是 {d}，给了 {下标[i]}")
        平 = 平 * d + k
    return 平


def 取(t, 下标们):
    """`取(张, [i, j])`：取一格（小数）。下标可以负数（从末尾数）。"""
    t = _取张("取", [t, 下标们], 0)
    if not isinstance(下标们, (list, tuple)):
        raise RunTypeError(
            f"「取」的「下标」要一个整数列表（几维就写几个），但收到「{_显示(下标们)}」")
    下标 = []
    for x in 下标们:
        if isinstance(x, bool) or not isinstance(x, int):
            raise RunTypeError(f"「取」的「下标」里有个不是整数：「{_显示(x)}」")
        下标.append(x)
    return t.数据[_算平下标("取", t.形状, 下标)]


def 置(t, 下标们, 值):
    """`置(张, [i, j], 1.0)`：改一格（**就地**，返回 `空`）。"""
    t = _取张("置", [t, 下标们, 值], 0)
    if not isinstance(下标们, (list, tuple)):
        raise RunTypeError(
            f"「置」的「下标」要一个整数列表（几维就写几个），但收到「{_显示(下标们)}」")
    下标 = []
    for x in 下标们:
        if isinstance(x, bool) or not isinstance(x, int):
            raise RunTypeError(f"「置」的「下标」里有个不是整数：「{_显示(x)}」")
        下标.append(x)
    t.数据[_算平下标("置", t.形状, 下标)] = _要数("置", 值)
    return None


# ---------------------------------------------------------------------------
# 逐元素（广播）
# ---------------------------------------------------------------------------

def 加(甲, 乙):
    """`加(甲, 乙)`：逐元素相加（**广播**：标量 / 行 / 列都行），返回新张量。"""
    return _二元("加", [甲, 乙], lambda a, b, _i: a + b)


def 减(甲, 乙):
    """`减(甲, 乙)`：逐元素相减（广播同上），返回新张量。"""
    return _二元("减", [甲, 乙], lambda a, b, _i: a - b)


def 乘(甲, 乙):
    """`乘(甲, 乙)`：逐元素相乘（广播同上）—— **不是**矩阵乘，那个叫 `矩阵乘`。"""
    return _二元("乘", [甲, 乙], lambda a, b, _i: a * b)


def 除(甲, 乙):
    """`除(甲, 乙)`：逐元素相除（广播同上）。🔴 遇到 0 报错，不给 `inf`。"""
    def f(a, b, 平):
        if b == 0.0:
            raise RunValueError(f"「除」的第 {平 + 1} 个元素要除以 0 —— 不能除以零")
        return a / b

    return _二元("除", [甲, 乙], f)


def 开方(t):
    """`开方(张)`：逐元素开平方（返回新张量；Adam 的 `sqrt(v̂)` 靠它）。

    负数**明确报错**（不说 `nan`）—— 与两宿主同一条，不会一边 `nan` 一边异常。
    """
    t = _取张("开方", [t], 0)
    出 = []
    for i, x in enumerate(t.数据):
        if x < 0.0:
            raise RunValueError(
                f"「开方」的第 {i + 1} 个元素是负数 —— 负数不能开平方")
        出.append(_sqrt(x))
    return 张量(list(t.形状), 出)


def 加自(甲, 乙):
    """`加自(甲, 乙)`：**就地**加（改的是 `甲` 这个对象，返回 `空`）。

    训练里 `张量.加自(偏置, 梯度)` 用它 —— 80 万参数的偏置每步拷一遍太亏。
    ⚠️ 就地所以形状不能变大：`甲` 是 3×4、`乙` 是 1×4 可以（广播），
       `乙` 是 5×4 就报错（结果放不回 `甲`）。
    """
    _就地("加自", [甲, 乙], lambda a, b: a + b)
    return None


def 减自(甲, 乙):
    """`减自(甲, 乙)`：**就地**减（同 `加自` 的形状规矩）。"""
    _就地("减自", [甲, 乙], lambda a, b: a - b)
    return None


# ---------------------------------------------------------------------------
# 矩阵乘（这一条是「原生核」的意义所在）
# ---------------------------------------------------------------------------

def 矩阵乘(甲, 乙):
    """`矩阵乘(甲, 乙)`：2 维 × 2 维（`m×k` 乘 `k×n` → `m×n`）。

    🔴 **i-k-j 的循环次序与 Rust 侧**逐行一致 —— 浮点加法不满足结合律，
    换个次序结果最后一位就不同，「两宿主逐字节相同」立刻破。
    ⚠️ Python 侧是**参考实现**（纯循环，约 5 MFLOP/s）；248 MFLOP/s 那个数是
       Rust 原生核的。训练要快就跑 `jishi-rs`。
    """
    a = _取张("矩阵乘", [甲, 乙], 0)
    b = _取张("矩阵乘", [甲, 乙], 1)
    if len(a.形状) != 2 or len(b.形状) != 2:
        raise RunValueError(
            f"「矩阵乘」要两个二维张量：甲是 {_形状文本(a.形状)}（{len(a.形状)} 维），"
            f"乙是 {_形状文本(b.形状)}（{len(b.形状)} 维）")
    m, k1 = a.形状
    k2, n = b.形状
    if k1 != k2:
        raise RunValueError(
            f"「矩阵乘」的中间维对不上：甲是 {_形状文本(a.形状)}，乙是 {_形状文本(b.形状)}"
            "（甲的列数要等于乙的行数）")
    A, B = a.数据, b.数据
    c = [0.0] * (m * n)
    for i in range(m):
        基 = i * k1
        出基 = i * n
        for p in range(k1):
            x = A[基 + p]
            行 = p * n
            for j in range(n):
                c[出基 + j] += x * B[行 + j]
    return 张量([m, n], c)


# ---------------------------------------------------------------------------
# 归约 / 激活
# ---------------------------------------------------------------------------

def _沿轴(名: str, 形, 轴):
    n = len(形)
    原 = 轴
    if 轴 < 0:
        轴 += n
    if 轴 < 0 or 轴 >= n:
        raise RunValueError(
            f"「{名}」的「轴」越界：这是 {n} 维（{_形状文本(形)}），给了 {原}")
    外 = 1
    for d in 形[:轴]:
        外 *= d
    内 = 1
    for d in 形[轴 + 1:]:
        内 *= d
    return 外, 形[轴], 内, 轴


def _整套(值们, 方式: str) -> float:
    if 方式 == "最大":
        return max(值们)
    if 方式 == "最小":
        return min(值们)
    # 🔴 不用内置 `sum()`：Python 3.12 起它对小数做 Neumaier 补偿求和，
    # 而 Rust 的 `iter().sum()` 是**从左到右逐个加** —— 两边差 1 ULP 就会
    # 在 Adam 多步训练里放大成「两宿主权重不再逐字节相同」（M304 踩到）。
    总 = 0.0
    for v in 值们:
        总 = 总 + v
    if 方式 == "和":
        return 总
    return 总 / len(值们) if 值们 else 0.0


def 归约(t, 轴, 方式="平均"):
    """`归约(张, 轴, 方式="平均")`：沿一维合并，`方式` 是 `和` / `平均` / `最大` / `最小`。

    * `轴 = 空` ⇒ **全部元素合成一个数**（返回小数，不是张量）；
    * `轴 = 0` ⇒ 每列一个数（形状少一维）；`轴 = -1` ⇒ 每行一个数。

    例：`归约(张量.从列表([[1.0, 2.0], [3.0, 4.0]]), 0, "和")` → `[4.0, 6.0]`。
    """
    t = _取张("归约", [t, 轴, 方式], 0)
    if 方式 is None:
        方式 = "平均"
    if not isinstance(方式, str):
        raise RunTypeError(f"「归约」的「方式」要文本，但收到「{_显示(方式)}」")
    if 方式 not in ("和", "平均", "最大", "最小"):
        raise RunValueError(
            f"「归约」的「方式」认不出「{方式}」，只有：和 / 平均 / 最大 / 最小")
    if 轴 is None:
        return _整套(t.数据, 方式)
    轴号 = _要整数("归约", 轴, "轴")
    外, 轴长, 内, 轴 = _沿轴("归约", t.形状, 轴号)
    出形状 = list(t.形状)
    出形状.pop(轴)
    出 = [0.0] * (外 * 内)
    数据 = t.数据
    for o in range(外):
        for i in range(内):
            缓冲 = [数据[(o * 轴长 + a) * 内 + i] for a in range(轴长)]
            出[o * 内 + i] = _整套(缓冲, 方式)
    return 张量(出形状, 出)


def 激活(t, 名, 轴=-1):
    """`激活(张, "relu", 轴=-1)`：`relu` / `sigmoid` / `tanh` / `softmax`。

    🔴 **命名算子，不收函数**（路径图 §8.4 的原话）：传给操作用户函数是
    4.7 M/s 那条慢路，一次 1168×1024 的 relu 要 0.25 秒；算子内置就是一遍 memcpy。
    `softmax` 沿 `轴`（默认最后一维）做，**减最大值再 exp**（数值稳定）。
    """
    t = _取张("激活", [t, 名, 轴], 0)
    if not isinstance(名, str):
        raise RunTypeError(
            f"「激活」的「名」要文本（relu / sigmoid / tanh / softmax），但收到「{_显示(名)}」")
    if 名 in ("relu", "sigmoid", "tanh"):
        if 名 == "relu":
            出 = [x if x > 0.0 else 0.0 for x in t.数据]
        elif 名 == "sigmoid":
            出 = [1.0 / (1.0 + _exp(-x)) for x in t.数据]
        else:
            出 = [_tanh(x) for x in t.数据]
        return 张量(list(t.形状), 出)
    if 名 == "softmax":
        轴号 = -1 if 轴 is None else _要整数("激活", 轴, "轴")
        外, 轴长, 内, _ = _沿轴("激活", t.形状, 轴号)
        数据 = t.数据
        出 = [0.0] * len(数据)
        for o in range(外):
            for i in range(内):
                最大 = max(数据[(o * 轴长 + a) * 内 + i] for a in range(轴长))
                和 = 0.0
                for a in range(轴长):
                    e = _exp(数据[(o * 轴长 + a) * 内 + i] - 最大)
                    出[(o * 轴长 + a) * 内 + i] = e
                    和 += e
                for a in range(轴长):
                    出[(o * 轴长 + a) * 内 + i] /= 和
        return 张量(list(t.形状), 出)
    raise RunValueError(f"「激活」认不出「{名}」，只有：relu / sigmoid / tanh / softmax")


# ---------------------------------------------------------------------------
# 自带 PRNG（xorshift64*）—— 与 Rust 侧**同一序列**
# ---------------------------------------------------------------------------

class _随机源:
    """xorshift64*：**不是** `random` 模块（那玩意儿三平台各说各话）。"""

    __slots__ = ("状态",)

    def __init__(self, 种子: int):
        s = 种子 & _掩码64
        if s == 0:
            s = _零种子替代           # 0 是死点
        self.状态 = s

    def 下一(self) -> int:
        x = self.状态
        x ^= x >> 12
        x ^= (x << 25) & _掩码64
        x ^= x >> 27
        self.状态 = x
        return (x * _乘数) & _掩码64

    def 均匀(self) -> float:
        return (self.下一() >> 11) * (1.0 / _二53)

    def 正态(self) -> float:
        """Marsaglia 极坐标法（只用 `log` 与 `sqrt`，与 Rust 侧同一条式子）。"""
        while True:
            u = 2.0 * self.均匀() - 1.0
            v = 2.0 * self.均匀() - 1.0
            s = u * u + v * v
            if s >= 1.0 or s == 0.0:
                continue
            return u * _sqrt(-2.0 * _log(s) / s)


def _取随机选项(选项):
    正态 = False
    种子 = 0
    均值 = 0.0
    标准差 = 1.0
    if 选项 is None:
        return 正态, 种子, 均值, 标准差
    if not isinstance(选项, dict):
        raise RunTypeError(
            f"「随机」的「选项」要字典（如 {{\"分布\": \"正态\", \"种子\": 42}}），"
            f"但收到「{_显示(选项)}」")
    for k, v in 选项.items():
        键 = k if isinstance(k, str) else _显示(k)
        if 键 == "分布":
            名 = v if isinstance(v, str) else _显示(v)
            if 名 == "正态":
                正态 = True
            elif 名 == "均匀":
                正态 = False
            else:
                raise RunValueError(f"「随机」的「分布」认不出「{名}」，只有：均匀 / 正态")
        elif 键 == "种子":
            种子 = _要整数("随机", v, "种子")
        elif 键 == "均值":
            if not 正态:
                raise RunValueError("「随机」的「均值」只对「分布」=「正态」有用（现在是「均匀」）")
            均值 = _要数("随机", v)
        elif 键 == "标准差":
            if not 正态:
                raise RunValueError("「随机」的「标准差」只对「分布」=「正态」有用（现在是「均匀」）")
            标准差 = _要数("随机", v)
        else:
            raise RunValueError(
                f"「随机」的「选项」里有不认识的键「{键}」（只有：分布 / 种子 / 均值 / 标准差）")
    return 正态, 种子, 均值, 标准差


def 随机(形状, 选项=None):
    """`随机([2, 3], {"分布": "正态", "种子": 42})`：按形状造一个随机张量。

    * `分布`：`均匀`（默认，`[0, 1)`）或 `正态`（配 `均值` 默认 0、`标准差` 默认 1）；
    * `种子`：整数。**同种子 ⇒ 同序列，两宿主逐位相同**（M303 的权重初始化靠它）。

    ⚠️ 种子 0 会被换成固定常数（xorshift 的状态 0 出不来数）。
    ⚠️ 正态用 Marsaglia 极坐标法 —— 每次消耗的均匀数**不固定**（有拒绝重采样），
       但序列仍是确定的：同种子同结果。
    """
    形 = _取形状("随机", 形状)
    正态, 种子, 均值, 标准差 = _取随机选项(选项)
    总 = 1
    for d in 形:
        总 *= d
    r = _随机源(种子)
    if 正态:
        数据 = [均值 + 标准差 * r.正态() for _ in range(总)]
    else:
        数据 = [r.均匀() for _ in range(总)]
    return 张量(形, 数据)


# ---------------------------------------------------------------------------
# 洗牌 / 切片
# ---------------------------------------------------------------------------

def 洗牌(t, 种子=0):
    """`洗牌(张, 42)`：沿**第 0 维**打乱（Fisher-Yates），**返回新张量**。

    训练每个 epoch 打乱一次样本顺序用它。`种子` 给了就完全可复现。
    ⚠️ 不打乱原张量（`张` 不动）—— 与原张量共享行是不敢的：一行改另一行也变。
    """
    t = _取张("洗牌", [t, 种子], 0)
    种 = 0 if 种子 is None else _要整数("洗牌", 种子, "种子")
    行数 = t.形状[0]
    行宽 = len(t.数据) // 行数 if 行数 else 0
    数据 = list(t.数据)
    r = _随机源(种)
    i = 行数
    while i > 1:
        i -= 1
        j = r.下一() % (i + 1)
        if i != j:
            a, b = i * 行宽, j * 行宽
            for k in range(行宽):
                数据[a + k], 数据[b + k] = 数据[b + k], 数据[a + k]
    return 张量(list(t.形状), 数据)


def 切片(t, 轴, 起=None, 止=None):
    """`切片(张, 轴, 起, 止)`：沿一维切一段，**返回新张量**。

    `起`/`止` 可以省（省就是到头）、可以负数、越界自动夹到边界 ——
    与列表的 `甲[起:止]` 同一条口径。
    """
    t = _取张("切片", [t, 轴, 起, 止], 0)
    轴号 = _要整数("切片", 轴, "轴")
    外, 原长, 内, 轴 = _沿轴("切片", t.形状, 轴号)

    def 夹(v):
        v = v + 原长 if v < 0 else v
        return 0 if v < 0 else (原长 if v > 原长 else v)

    起 = 0 if 起 is None else 夹(_要整数("切片", 起, "起"))
    止 = 原长 if 止 is None else 夹(_要整数("切片", 止, "止"))
    取长 = 止 - 起 if 止 > 起 else 0
    出形状 = list(t.形状)
    出形状[轴] = 取长
    数据 = t.数据
    出 = []
    for o in range(外):
        for a in range(取长):
            起头 = (o * 原长 + 起 + a) * 内
            出.extend(数据[起头:起头 + 内])
    return 张量(出形状, 出)
