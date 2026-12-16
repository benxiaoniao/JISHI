# -*- coding: utf-8 -*-
"""基石标准库：操控（M208 键位/手柄 → M307 触摸 / 手势 / 区域 / 屏幕文本输入）。

## 为什么要有「动作」这一层

没有它，游戏里到处都是 `如果 图形.按着("a") 或 图形.按着("ArrowLeft") …`，
想加个手柄或改个键就得满篇改；而且「这一帧按过」这种边沿语义写在 `或` 里
会**多消费**（两个键的边沿都被清掉）。

```jishi
操控.绑定("左", ["a", "ArrowLeft"])
操控.绑定("右", ["d", "ArrowRight"])
如果 操控.按下("左")： …
令 方向 = 操控.轴("左", "右")     # -1 / 0 / 1
```

## M307：触摸（区域 / 手势 / 屏幕文本输入）

```jishi
操控.区域("确认", {"x": 1180, "y": 460, "半径": 60})      # 虚拟按钮 = 命中区
操控.手势("滑动", {"阈值": 14, "长按": 300, "重复": 165})  # 整屏滑动 / 轻点 / 长按
如果 操控.按过("确认")： …        # 区域名与动作名同一套：按过 / 按下 / 轴 都认
令 结 = 操控.文本输入({"提示": "守灯人的名字", "默认": "", "最多": 10})
# 结 = {"完成": 真/假, "取消": 真/假, "文本": "…"}；没传选项就是查上次的结果
```

- 触摸逻辑（命中、滑动方向、长按 / 重复计时、多指编号）在 **wasm 侧**（Rust VM）
  实现；页面里 wasm 胶水自动把鼠标 / 触摸事件换算成设计坐标送进来；
  小游戏 / 节点桩调 `JishiWasm` 实例的 `触摸开始/移动/结束/取消` 喂屏幕点。
- `区域(名, 矩形)`：矩形 `{"x","y","宽","高"}` 或圆 `{"x","y","半径"}`；`名` 就是动作名
  （**后登记的压在上面**：全屏兜底先登记、按钮后登记）。`区域(名, 空)` 删掉它。
- `手势(名, 选项, 回调=空)`：选项 `阈值`（逻辑像素，默认 14）/ `长按`（毫秒，0=关）/
  `重复`（毫秒，0=关）/ `动作`（方向 → 动作名，默认 上/下/左/右 各自同名）。
  回调收 `{"名","阶段","方向","编号","x","y","起x","起y"}`，`阶段` 是
  `滑动 / 换向 / 重复 / 长按 / 轻点 / 结束 / 取消`。只给名（1 个参数）是查状态。
- `当按下(名, 函数)`：动作按下那一帧回调 `{"名","编号","x","y"}`；`函数=空` 取消登记。
- `触摸点()`：自上次调用以来的触点变化（`{"编号","x","y","状态"}`，状态 = 按下/移动/抬起）。
- `震动(毫秒)`：宿主有震动能力就震、返回真；没能力（含命令行）无声返回假。
- `文本输入(选项)`：弹屏幕输入（页面 = 内联输入框，小游戏 = 宿主键盘）；
  返回结果字典；结果没回来时 `完成` 为假，下一帧不带参数再调就是查。

## 边界

| 操作 | 网页 / 窗口 / 小游戏 | 命令行 |
|---|---|---|
| `绑定` / `解绑` / `绑定表` / `区域` / `当按下` | ✅ | ✅（**纯登记**） |
| `按下` / `按过` / `轴` / `手柄` / `触摸点` / `手势(名)` | ✅ 真读设备 | ❌ 报**同一句**平台错 |
| `手势(名, 选项, …)` | ✅ | ✅（纯登记） |
| `震动` / `文本输入` | ✅ | ✅（能力缺：震动=假、文本输入=直接取消） |

## 名字

模块叫 **`操控`** 而不是「输入」：`输入()` 是内建函数（读一行 stdin），
同名模块一导入就打一句「内建 输入(...) 会被模块遮蔽」—— 每个游戏文件刷一行，
对写游戏的人毫无用处。

真实现：`rust/src/stdlib/input.rs`（绑定表 + 触摸状态机）+ `wasm/jishi-wasm.js`
（键盘 / 鼠标 / 触摸事件 → 设计坐标、震动、文本输入层）。
"""

from __future__ import annotations

from ..errors import RunError, RunTypeError, RunValueError
from ..runtime import type_name, jishi_repr

__all__ = ["绑定", "解绑", "按下", "按过", "轴", "绑定表", "手柄",
           "区域", "手势", "当按下", "触摸点", "震动", "文本输入"]

_无输入 = ("这个平台没有键盘 / 手柄：「操控」模块只在网页 / 窗口里有"
           "（命令行和 Node 上没有输入设备）。")
_无触摸 = ("这个平台没有触摸屏：「操控」的触摸接口只在页面 / 窗口 / 小游戏里有"
           "（命令行上没有触摸设备）。")

# 动作 → 键名们。**有序**（`绑定表()` 的输出要能对拍）。
_表 = []
# M307：登记表（纯逻辑，命令行也能登记 / 读回）
_区域表 = []      # [(名, 形)]
_手势表 = []      # [(名, 配)]  配 = {"阈值","长按","重复","动作"}
_当按下表 = []    # [(名, 函数)]
_未定 = object()

_方向们 = ("上", "下", "左", "右")
_默认动作 = {"上": "上", "下": "下", "左": "左", "右": "右"}


def _重置() -> None:
    """每跑一段程序重置（`runtime.new_builtins()` 调）。

    ⚠️ 绑定表 `_表` **不清**（与 wasm 侧 `input::重置` 同口径：M208 起同实例分段跑要留着绑定）；
    只清 M307 的触摸登记（区域 / 手势 / 当按下）。
    """
    _区域表[:] = []
    _手势表[:] = []
    _当按下表[:] = []


def _做不到(谁):
    raise RunError(_无输入)


def _触摸做不到():
    raise RunError(_无触摸)


def _显示(v):
    return jishi_repr(v, top=True)


def _是数(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _数值(v, 谁, 键):
    if not _是数(v):
        raise RunTypeError(f"{谁}的「{键}」要数字，给的是{type_name(v)}")
    return float(v)


def _非负(v, 谁, 键):
    x = _数值(v, 谁, 键)
    if x < 0:
        raise RunValueError(f"{谁}的「{键}」不能是负数，现在是 {_显示(v)}")
    return x


def _是非空文本(v, 谁, 落):
    if not isinstance(v, str):
        if 落 == "区域名":
            raise RunTypeError(f"{谁}的区域名要文本（例如 \"确认\"），给的是{type_name(v)}")
        if 落 == "手势名":
            raise RunTypeError(f"{谁}的手势名要文本（例如 \"滑动\"），给的是{type_name(v)}")
        raise RunTypeError(f"{谁}的动作名要文本（例如 \"确认\"），给的是{type_name(v)}")
    if not v.strip():
        if 落 == "区域名":
            raise RunValueError(f"{谁}的区域名不能是空文本")
        if 落 == "手势名":
            raise RunValueError(f"{谁}的手势名不能是空文本")
        raise RunValueError(f"{谁}的动作名不能是空文本")
    return v


def _解析矩形(v, 谁="「区域」"):
    if not isinstance(v, dict):
        raise RunTypeError(
            f"{谁}的矩形要字典（例如 {{\"x\": 0, \"y\": 0, \"宽\": 100, \"高\": 40}}），"
            f"给的是{type_name(v)}")
    for 轴 in ("x", "y"):
        if 轴 not in v:
            raise RunValueError(f"{谁}的矩形缺少「{轴}」")
    x = _数值(v["x"], 谁, "x")
    y = _数值(v["y"], 谁, "y")
    if "半径" in v:
        r = _非负(v["半径"], 谁, "半径")
        return {"形": "圆", "x": x, "y": y, "半径": r}
    if "宽" not in v or "高" not in v:
        raise RunValueError(f"{谁}的矩形要有「宽」「高」（矩形）或「半径」（圆）")
    宽 = _非负(v["宽"], 谁, "宽")
    高 = _非负(v["高"], 谁, "高")
    return {"形": "矩形", "x": x, "y": y, "宽": 宽, "高": 高}


def _解析手势选项(v, 名):
    配 = {"阈值": 14.0, "长按": 0.0, "重复": 0.0, "动作": dict(_默认动作)}
    if v is _未定 or v is None:
        return 配
    if not isinstance(v, dict):
        raise RunTypeError(
            f"「手势」的选项要字典（例如 {{\"阈值\": 14, \"长按\": 300}}），给的是{type_name(v)}")
    for k, val in v.items():
        kk = _显示(k)
        if kk == "阈值":
            配["阈值"] = _非负(val, "「手势」", "阈值")
        elif kk == "长按":
            配["长按"] = _非负(val, "「手势」", "长按")
        elif kk == "重复":
            配["重复"] = _非负(val, "「手势」", "重复")
        elif kk == "动作":
            if not isinstance(val, dict):
                raise RunTypeError(
                    f"「手势」的「动作」要字典（例如 {{\"上\": \"上\"}}），给的是{type_name(val)}")
            for dk, dv in val.items():
                dd = _显示(dk)
                if dd not in _方向们:
                    raise RunValueError(
                        f"「手势」的「动作」里没有「{dd}」这个方向（只有：上 / 下 / 左 / 右）")
                if not isinstance(dv, str):
                    raise RunTypeError(
                        f"「手势」的「动作.{dd}」要文本（动作名），给的是{type_name(dv)}")
                if not dv.strip():
                    raise RunValueError(f"「手势」的「动作.{dd}」不能是空文本")
                配["动作"][dd] = dv
        else:
            raise RunValueError(f"「手势」的选项里没有「{kk}」这一项")
    return 配


def _解析文本选项(v):
    配 = {"提示": "", "默认": "", "最多": 0}
    if not isinstance(v, dict):
        raise RunTypeError(
            f"「文本输入」的选项要字典（例如 {{\"提示\": \"输入名字\", \"默认\": \"\", \"最多\": 10}}），"
            f"给的是{type_name(v)}")
    for k, val in v.items():
        kk = _显示(k)
        if kk in ("提示", "默认"):
            if not isinstance(val, str):
                raise RunTypeError(f"「文本输入」的「{kk}」要文本，给的是{type_name(val)}")
            配[kk] = val
        elif kk == "最多":
            if not isinstance(val, int) or isinstance(val, bool):
                raise RunTypeError(f"「文本输入」的「最多」要整数，给的是{type_name(val)}")
            if val < 0:
                raise RunValueError(f"「文本输入」的「最多」不能是负数，现在是 {_显示(val)}")
            配["最多"] = val
        else:
            raise RunValueError(f"「文本输入」的选项里没有「{kk}」这一项")
    return 配


def _动作(v, 名):
    if not isinstance(v, str):
        raise RunTypeError(
            f"「{名}」的动作名要文本（例如 \"左\"），给的是{type_name(v)}")
    if not v.strip():
        raise RunValueError(f"「{名}」的动作名不能是空文本")
    return v


def _键们(v, 名):
    def 一个(x):
        if not isinstance(x, str):
            raise RunTypeError(
                f"「{名}」的键名要文本（例如 \"a\" / \"空格\" / \"ArrowLeft\"），"
                f"给的是{type_name(x)}")
        if not x.strip():
            raise RunValueError(f"「{名}」的键名不能是空文本")
        return x

    if isinstance(v, str):
        return [一个(v)]
    if isinstance(v, (list, tuple)):
        return [一个(x) for x in v]
    raise RunTypeError(
        f"「{名}」的键们要给文本或文本列表（例如 [\"a\", \"ArrowLeft\"]），"
        f"给的是{type_name(v)}")


def _键s_of(动, 谁):
    for k, v in _表:
        if k == 动:
            return v
    raise RunError(
        f"「{谁}」的动作「{动}」还没绑定键 —— 先写 `操控.绑定(\"{动}\", [\"a\"])`"
        "（`操控.绑定表()` 能看现在有哪些动作）")


def 绑定(动作, 键们):
    """M208：把一个动作绑到若干键上（`[]` = 解绑）。**纯逻辑，命令行也能用。**"""
    动 = _动作(动作, "绑定")
    ks = _键们(键们, "绑定")
    清 = []
    for k in ks:
        if k not in 清:
            清.append(k)
    _表[:] = [(k, v) for (k, v) in _表 if k != 动]
    if 清:
        _表.append((动, 清))
        return True
    return False


def 解绑(动作):
    """M208：解掉一个动作（没绑过也算成功）。**纯逻辑。**"""
    动 = _动作(动作, "解绑")
    前 = len(_表)
    _表[:] = [(k, v) for (k, v) in _表 if k != 动]
    return len(_表) != 前


def 按下(动作):
    """M208：这个动作的键（或触摸区域 / 手势方向）**按着**吗。**只在页面 / 窗口 / 小游戏里有。**"""
    _做不到("按下")


def 按过(动作):
    """M208：这个动作**这一帧按过**吗（边沿）。**只在页面 / 窗口 / 小游戏里有。**"""
    _做不到("按过")


def 轴(负动作, 正动作):
    """M208：`-1 / 0 / 1`（两边都按着给 0）。**只在页面 / 窗口 / 小游戏里有。**"""
    _做不到("轴")


def 绑定表():
    """M208：现在有哪些动作、各绑了什么键（按绑定顺序）。**纯逻辑。**"""
    return {k: list(v) for (k, v) in _表}


def 手柄(序号=0):
    """M208：读一个手柄 `{连接, 左x, 左y, 右x, 右y, 按钮们, 扳机们}`。**只在页面 / 窗口里有。**"""
    _做不到("手柄")


def 区域(名, 矩形):
    """M307：登记一个触摸命中区（`名` 同时是动作名；`矩形` 给 `空` 删掉它）。**纯登记。**"""
    n = _是非空文本(名, "「区域」", "区域名")
    if 矩形 is None:
        前 = len(_区域表)
        _区域表[:] = [(k, v) for (k, v) in _区域表 if k != n]
        return len(_区域表) != 前
    形 = _解析矩形(矩形, "「区域」")
    for i, (k, _) in enumerate(_区域表):
        if k == n:
            _区域表[i] = (n, 形)
            return True
    _区域表.append((n, 形))
    return True


def 手势(名, 选项=_未定, 函数=_未定):
    """M307：登记一个手势识别器（只给名 = 查状态）。**只在页面 / 窗口 / 小游戏里有读写。**"""
    n = _是非空文本(名, "「手势」", "手势名")
    if 选项 is _未定:
        _触摸做不到()
    if isinstance(选项, dict):
        配 = _解析手势选项(选项, n)
    elif 选项 is None:
        配 = _解析手势选项(None, n)
    else:
        raise RunTypeError(
            f"「手势」的选项要字典（例如 {{\"阈值\": 14, \"长按\": 300}}），给的是{type_name(选项)}")
    回调 = None
    if 函数 is not _未定 and 函数 is not None:
        if not callable(函数):
            raise RunTypeError(f"「手势」的回调要函数，给的是{type_name(函数)}")
        回调 = 函数
    for i, (k, old) in enumerate(_手势表):
        if k == n:
            _手势表[i] = (n, 配)
            return True
    _手势表.append((n, 配))
    return True


def 当按下(名, 函数):
    """M307：动作被按下的那一帧回调 `函数`（`空` = 取消登记）。**纯登记。**"""
    n = _是非空文本(名, "「当按下」", "动作名")
    if 函数 is None:
        前 = len(_当按下表)
        _当按下表[:] = [(k, v) for (k, v) in _当按下表 if k != n]
        return len(_当按下表) != 前
    if not callable(函数):
        raise RunTypeError(f"「当按下」的回调要函数，给的是{type_name(函数)}")
    for i, (k, _) in enumerate(_当按下表):
        if k == n:
            _当按下表[i] = (n, 函数)
            return True
    _当按下表.append((n, 函数))
    return True


def 触摸点():
    """M307：自上次调用以来的触点变化 `[{编号, x, y, 状态}]`。**只在页面 / 窗口 / 小游戏里有。**"""
    _触摸做不到()


def 震动(毫秒):
    """M307：震一下（毫秒）。能力缺（含命令行）无声返回假。"""
    _非负(毫秒, "「震动」", "毫秒")
    return False


def 文本输入(选项=None):
    """M307：屏幕文本输入。传选项 = 发起一次；不传 = 查结果（没有待处理请求给 `空`）。"""
    if 选项 is None:
        return None
    _解析文本选项(选项)
    return {"完成": True, "取消": True, "文本": ""}
