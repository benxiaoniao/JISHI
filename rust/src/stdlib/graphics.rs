//! 基石标准库：图形（M186）—— 2D 画布、输入、帧循环。
//!
//! ## 边界：**只在页面 / 窗口里有**
//!
//! | 宿主 | 状态 |
//! |---|---|
//! | 网页（wasm）· 原生窗口 · 应用模式窗口 | ✅ 真画（`<canvas>` + 2D 上下文） |
//! | 命令行 · Node | ❌ 报**同一句**中文平台错 |
//!
//! 命令行上要出图请用 `表格` / `站点`，或者自己拼 SVG —— 这里不给「假装能画」的
//! 降级实现（那会让同一段游戏代码在两个宿主上表现不同，最难查）。
//!
//! ## 通道：不加新协议，只有几个新 `op`
//!
//! 与 `浏览器` 走**同一条** `jishi_host_call(请求JSON)`，所有绘制都是
//! `{"op":"矩形","args":[x,y,宽,高,"{...样式...}"]}` 这种形状。
//! ⇒ 通道 ABI 没变；加新图元只是 shim 里多一个 `case`。
//!
//! ⚠️ **样式 / 点列 / 选项都序列化成 JSON 文本再传**：通道的 `args` 只认
//! 「文本 / 数字 / 布尔 / 空」四种标量（`browser::build_req` 定的）。要么改成
//! 递归序列化（动通道），要么在这里先拼好 —— 选后者，通道不动。
//!
//! ## 坐标系：**一律逻辑像素**
//!
//! `准备({宽:800, 高:600})` 说的是「看起来 800×600」。Retina / 125% 缩放下
//! shim 会按 `devicePixelRatio` 把**位图**放大、CSS 尺寸不变、再 `setTransform`
//! 一次性换算 ⇒ **游戏代码永远不用乘 DPR**（否则每个示例都要自己乘一遍，
//! 而且漏了就是「糊」）。
//!
//! ## 帧循环
//!
//! `运行(初始化, 每帧)` 进**常驻 VM**，由 shim 的 `requestAnimationFrame` 驱动
//! （设计见 `docs/设计决策.md` **D110**）。三条必须记住的：
//!
//! 1. `运行` **之后的代码只在启动时跑一次**，不会被每帧重跑；
//! 2. 常驻模式下**刷新页面状态不回来**（VM 随页面重建）⇒ 要存就 `浏览器.存本地`；
//! 3. 常驻期间**不能再开第二个窗口**（一个 wasm 实例一个 VM 一个循环）。

use std::collections::HashMap;

use crate::{err, err_with_hint, frame, BuiltinHost, JishiError, Val};

use super::browser::{esc, host_call, 通知宿主};
use super::{host, need, need_range, table, R};

/// 平台错。**三个宿主各写一份，必须逐字相同**（判据盯着）。
pub(crate) const 无画布: &str = "这个平台没有画布：「图形」模块只在网页 / 窗口里有\
（命令行和 Node 上没有画布）。要做图表请用「表格」，要出网页请用「站点」。";

/// 给同 crate 的其它模块（`精灵` / `瓦片`）用：先过平台检查，再走同一条通道。
///
/// 📌 为什么要过 `要画布()`：那两个模块画的图元就是这个模块的图元 ——
/// 命令行上必须报**同一句**平台错（不能报一句 `浏览器` 的）。
pub(crate) fn 调(op: &str, args: &[Val]) -> Result<Val, JishiError> {
    要画布()?;
    host_call(op, args)
}

// ---------------------------------------------------------------------------
// 小工具
// ---------------------------------------------------------------------------

/// 平台检查：非 wasm 一律报同一句话。
pub(crate) fn 要画布() -> Result<(), JishiError> {
    #[cfg(target_arch = "wasm32")]
    {
        Ok(())
    }
    #[cfg(not(target_arch = "wasm32"))]
    {
        Err(err("运行期错误", 无画布))
    }
}

/// 试宿主注入的基石后端（M306）：没接 / 没实现这个操作 ⇒ `None`（走默认宿主路径）。
fn 试后端(vm: &mut dyn BuiltinHost, op: &str, args: &[Val]) -> Option<Result<Val, JishiError>> {
    host::调后端(vm, "图形", op, args.to_vec())
}

/// 收一个数（`整数` 或 `浮点` 都收）。
fn 数(v: &Val, 名: &str, 参: &str) -> Result<f64, JishiError> {
    match v {
        Val::Int(i) => Ok(i.get() as f64),
        Val::Float(f) => Ok(*f),
        Val::Bool(b) => Ok(if *b { 1.0 } else { 0.0 }),
        other => Err(err(
            "类型错误",
            format!(
                "「{名}」的「{参}」要数字，给的是{}",
                crate::type_label(other)
            ),
        )),
    }
}

/// 收一个文本。
fn 文本(v: &Val, 名: &str, 参: &str) -> Result<String, JishiError> {
    match v {
        Val::Str(s) => Ok(s.to_string()),
        other => Err(err(
            "类型错误",
            format!(
                "「{名}」的「{参}」要文本，给的是{}",
                crate::type_label(other)
            ),
        )),
    }
}

/// 收一个可选文本：`空` ⇒ `None`。
fn 可选文本(args: &[Val], i: usize, 名: &str, 参: &str) -> Result<Option<String>, JishiError> {
    match args.get(i) {
        None | Some(Val::None_) => Ok(None),
        Some(v) => Ok(Some(文本(v, 名, 参)?)),
    }
}

/// 字典 → `(键, 值)` 列表。不是字典就报清楚。
fn 字典<'a>(v: &'a Val, 名: &str, 参: &str) -> Result<Vec<(String, Val)>, JishiError> {
    match v {
        Val::Dict(d) => Ok(d
            .borrow()
            .to_items()
            .into_iter()
            .map(|(k, v)| (crate::display(&k), v))
            .collect()),
        other => Err(err(
            "类型错误",
            format!(
                "「{名}」的「{参}」要字典，给的是{}",
                crate::type_label(other)
            ),
        )),
    }
}

/// 把一个「标量」写成 JSON（样式里的值只能是这几种）。
fn 标量json(v: &Val) -> Result<String, JishiError> {
    Ok(match v {
        Val::Str(s) => format!("\"{}\"", esc(s)),
        Val::Int(i) => i.to_string(),
        Val::Float(f) => {
            if f.is_finite() {
                format!("{f}")
            } else {
                return Err(err("值错误", "样式里的数字不能是 NaN / 无穷"));
            }
        }
        Val::Bool(b) => (if *b { "true" } else { "false" }).to_string(),
        Val::None_ => "null".to_string(),
        other => {
            return Err(err(
                "类型错误",
                format!(
                    "样式里的值只能是文本 / 数字 / 布尔 / 空，给的是{}",
                    crate::type_label(other)
                ),
            ))
        }
    })
}

/// 数字 → JSON 文本（整数不带 `.0`；-0 规整成 0）。
fn 数字串(f: f64) -> String {
    if f == 0.0 {
        "0".to_string()
    } else {
        format!("{f}")
    }
}

/// M311：位图字库的**字形表** → 规范化 JSON（键按字符码点排序，保证同一张表两次构建字节相同）。
///
/// 两种写法都收：
/// - 简写列表 `[x, y, 宽, 高]` 或 `[x, y, 宽, 高, 前进]`（前进缺省 = 宽）；
/// - 字典 `{"x","y","宽","高","前进"?,"偏x"?,"偏y"?}`。
///
/// 规范化后每个字形统一成 7 元数组 `[x, y, 宽, 高, 前进, 偏x, 偏y]`。
fn 字形表json(v: &Val) -> Result<String, JishiError> {
    let 项们 = 字典(v, "字库", "字形表")?;
    if 项们.is_empty() {
        return Err(err("值错误", "「字库」的字形表是空的 —— 至少要有一个字形"));
    }
    let mut 字们: Vec<(char, [f64; 7])> = Vec::with_capacity(项们.len());
    for (k, val) in 项们 {
        let mut it = k.chars();
        let ch = match (it.next(), it.next()) {
            (Some(c), None) => c,
            _ => {
                return Err(err(
                    "值错误",
                    format!("「字库」的字形表键要**单个字**，收到「{k}」"),
                ))
            }
        };
        let 读数 = |x: &Val, 名: &str| -> Result<f64, JishiError> {
            let n = 数(x, "字库", 名)?;
            if !n.is_finite() {
                return Err(err(
                    "值错误",
                    format!("「字库」字形「{ch}」的「{名}」不能是 NaN / 无穷"),
                ));
            }
            Ok(n)
        };
        let (x, y, w, h, adv, ox, oy) = match &val {
            Val::List(l) => {
                let q = l.borrow().clone();
                if q.len() != 4 && q.len() != 5 {
                    return Err(err(
                        "值错误",
                        format!(
                            "「字库」字形「{ch}」要 [x, y, 宽, 高] 或 [x, y, 宽, 高, 前进]，现在是 {} 项",
                            q.len()
                        ),
                    ));
                }
                let x = 读数(&q[0], "x")?;
                let y = 读数(&q[1], "y")?;
                let w = 读数(&q[2], "宽")?;
                let h = 读数(&q[3], "高")?;
                let adv = if q.len() == 5 { 读数(&q[4], "前进")? } else { w };
                (x, y, w, h, adv, 0.0, 0.0)
            }
            Val::Dict(_) => {
                let d = 字典(&val, "字库", "字形")?;
                let (mut x, mut y, mut w, mut h) = (None, None, None, None);
                let (mut adv, mut ox, mut oy) = (None, 0.0, 0.0);
                for (dk, dv) in d {
                    match dk.as_str() {
                        "x" => x = Some(读数(&dv, "x")?),
                        "y" => y = Some(读数(&dv, "y")?),
                        "宽" => w = Some(读数(&dv, "宽")?),
                        "高" => h = Some(读数(&dv, "高")?),
                        "前进" => adv = Some(读数(&dv, "前进")?),
                        "偏x" => ox = 读数(&dv, "偏x")?,
                        "偏y" => oy = 读数(&dv, "偏y")?,
                        other => {
                            return Err(err_with_hint(
                                "值错误",
                                format!("「字库」字形「{ch}」没有「{other}」这项"),
                                "能用的是：x / y / 宽 / 高 / 前进 / 偏x / 偏y（或简写 [x, y, 宽, 高, 前进]）".into(),
                            ))
                        }
                    }
                }
                let 缺 = |v: Option<f64>, n: &str| -> Result<f64, JishiError> {
                    v.ok_or_else(|| err("值错误", format!("「字库」字形「{ch}」缺「{n}」")))
                };
                let w = 缺(w, "宽")?;
                let h = 缺(h, "高")?;
                (
                    缺(x, "x")?,
                    缺(y, "y")?,
                    w,
                    h,
                    adv.unwrap_or(w),
                    ox,
                    oy,
                )
            }
            other => {
                return Err(err(
                    "类型错误",
                    format!(
                        "「字库」字形「{ch}」要列表 [x, y, 宽, 高, 前进] 或字典 {{…}}，给的是{}",
                        crate::type_label(other)
                    ),
                ))
            }
        };
        if x < 0.0 || y < 0.0 || w < 0.0 || h < 0.0 || adv < 0.0 {
            return Err(err(
                "值错误",
                format!("「字库」字形「{ch}」的 x / y / 宽 / 高 / 前进不能是负数"),
            ));
        }
        字们.push((ch, [x, y, w, h, adv, ox, oy]));
    }
    字们.sort_by_key(|(c, _)| *c as u32);
    let mut s = String::from("{");
    for (i, (ch, g)) in 字们.iter().enumerate() {
        if i > 0 {
            s.push(',');
        }
        s.push_str(&format!(
            "\"{}\":[{},{},{},{},{},{},{}]",
            esc(&ch.to_string()),
            数字串(g[0]),
            数字串(g[1]),
            数字串(g[2]),
            数字串(g[3]),
            数字串(g[4]),
            数字串(g[5]),
            数字串(g[6]),
        ));
    }
    s.push('}');
    Ok(s)
}

/// M311：`图形.字库` 的选项 → JSON（`字高` / `缺省`）。
fn 字库选项json(v: Option<&Val>) -> Result<String, JishiError> {
    let Some(v) = v else {
        return Ok("{}".to_string());
    };
    if matches!(v, Val::None_) {
        return Ok("{}".to_string());
    }
    let d = 字典(v, "字库", "选项")?;
    let mut 段: Vec<String> = Vec::new();
    for (k, val) in d {
        match k.as_str() {
            "字高" => {
                let n = 数(&val, "字库", "字高")?;
                if !n.is_finite() || n <= 0.0 {
                    return Err(err(
                        "值错误",
                        format!("「字库」的「字高」要大于 0，现在是 {n}"),
                    ));
                }
                段.push(format!("\"字高\":{}", 数字串(n)));
            }
            "缺省" => {
                let t = match &val {
                    Val::None_ => String::new(),
                    Val::Str(s) => s.to_string(),
                    other => {
                        return Err(err(
                            "类型错误",
                            format!(
                                "「字库」的「缺省」要一个字的文本或 空，给的是{}",
                                crate::type_label(other)
                            ),
                        ))
                    }
                };
                if t.is_empty() {
                    段.push("\"缺省\":null".to_string());
                } else if t.chars().count() != 1 {
                    return Err(err(
                        "值错误",
                        format!(
                            "「字库」的「缺省」要**一个**字（或空文本 = 缺字不画），收到「{t}」（{} 个字）",
                            t.chars().count()
                        ),
                    ));
                } else {
                    段.push(format!("\"缺省\":\"{}\"", esc(&t)));
                }
            }
            other => {
                return Err(err_with_hint(
                    "值错误",
                    format!("「字库」的选项里没有「{other}」"),
                    "能用的是：字高（字形高度，像素）/ 缺省（缺字时替它画的字，默认 ?）".into(),
                ))
            }
        }
    }
    Ok(format!("{{{}}}", 段.join(",")))
}

/// 数字列表 → JSON（`虚线` 用：`[6, 4]` 这种「实线段 / 空隙」）。
fn 数列json(v: &Val, 名: &str, 参: &str) -> Result<String, JishiError> {
    let Val::List(items) = v else {
        return Err(err(
            "类型错误",
            format!("「{名}」的{参}要一个数字列表（例如 [6, 4]），给的是{}", crate::type_label(v)),
        ));
    };
    let 表 = items.borrow();
    let mut 段: Vec<String> = Vec::with_capacity(表.len());
    for it in 表.iter() {
        let n = 数(it, 名, 参)?;
        if n < 0.0 {
            return Err(err("值错误", format!("「{名}」的{参}不能有负数，出现了 {n}")));
        }
        段.push(format!("{n}"));
    }
    Ok(format!("[{}]", 段.join(",")))
}

/// `批量` 的图元列表 → JSON：每项是 `["矩形", x, y, 宽, 高, {…样式…}]`。
///
/// 头一项是**图元名**（与 `图形.*` 同名：矩形 / 圆 / 椭圆 / 线 / 圆角矩形 / 文本 /
/// 画图 / 九宫格），后面是它的参数。样式/选项是字典时序列化成对象。
fn 图元们json(v: &Val) -> Result<String, JishiError> {
    let Val::List(items) = v else {
        return Err(err(
            "类型错误",
            format!(
                "「批量」要一个图元列表（每项形如 [\"矩形\", 0, 0, 16, 16, {{\"填充\": \"#f00\"}}]），给的是{}",
                crate::type_label(v)
            ),
        ));
    };
    let 表 = items.borrow();
    let mut 段: Vec<String> = Vec::with_capacity(表.len());
    for (i, it) in 表.iter().enumerate() {
        let Val::List(元) = it else {
            return Err(err(
                "类型错误",
                format!("「批量」第 {} 项不是列表（要 [图元名, 参数…]）", i + 1),
            ));
        };
        let 元 = 元.borrow();
        let Some(first) = 元.first() else {
            return Err(err("值错误", format!("「批量」第 {} 项是空的", i + 1)));
        };
        let Val::Str(名) = first else {
            return Err(err(
                "类型错误",
                format!("「批量」第 {} 项的第一项要图元名（文本）", i + 1),
            ));
        };
        let mut 字: Vec<String> = Vec::with_capacity(元.len());
        字.push(format!("\"{}\"", esc(名)));
        for x in 元.iter().skip(1) {
            match x {
                Val::Dict(d) => {
                    // 字典（样式 / 选项）→ 对象；键值都当标量
                    let 项 = d.borrow().to_items();
                    let mut kv: Vec<String> = Vec::with_capacity(项.len());
                    for (k, val) in 项 {
                        let 键 = match &k {
                            Val::Str(s) => s.to_string(),
                            other => crate::display(other),
                        };
                        kv.push(format!("\"{}\":{}", esc(&键), 标量json(&val)?));
                    }
                    kv.sort();  // 键顺序固定：同一段程序两次跑的字节相同
                    字.push(format!("{{{}}}", kv.join(",")));
                }
                other => 字.push(标量json(other)?),
            }
        }
        段.push(format!("[{}]", 字.join(",")));
    }
    Ok(format!("[{}]", 段.join(",")))
}

/// 样式字典 → JSON 文本。`空` ⇒ `"{}"`。
///
/// 认这几个键（认不出的**报错**，不静默忽略 —— 打错一个键名却「看起来没效果」
/// 是最难查的一类）：
///
/// `填充` `描边` `线宽` `字号` `对齐` `透明度` `圆角`
fn 样式json(v: Option<&Val>) -> Result<String, JishiError> {
    let Some(v) = v else { return Ok("{}".to_string()) };
    if matches!(v, Val::None_) {
        return Ok("{}".to_string());
    }
    let mut 段: Vec<String> = Vec::new();
    for (k, val) in 字典(v, "图形", "样式")? {
        match k.as_str() {
            // M196 加了 `行距`：`写段落` 用它。放进这张表而不是另开一张，
            // 是因为它就是「文本样式」的一项 —— 用户写 `矩形(…, {"行距": 20})`
            // 只是没效果，不该报错说「没这一项」。
            "填充" | "描边" | "对齐" | "字号" | "行距" | "线宽" | "透明度" | "圆角" => {
                段.push(format!("\"{}\":{}", esc(&k), 标量json(&val)?));
            }
            // M311：文字用哪个字体 —— 字族名（文本，来自 `字体.载入`）或位图字库句柄（整数，`图形.字库`）
            "字体" => match &val {
                Val::Str(_) | Val::Int(_) => {
                    段.push(format!("\"字体\":{}", 标量json(&val)?));
                }
                Val::Float(f) if f.is_finite() && f.fract() == 0.0 => {
                    段.push(format!("\"字体\":{}", *f as i128));
                }
                other => {
                    return Err(err(
                        "类型错误",
                        format!(
                            "样式的「字体」要字族名（文本）或位图字库句柄（整数），给的是{}",
                            crate::type_label(other)
                        ),
                    ))
                }
            },
            other => {
                return Err(err_with_hint(
                    "值错误",
                    format!("样式里没有「{other}」这一项"),
                    "能用的是：填充 / 描边 / 线宽 / 字号 / 行距 / 对齐 / 透明度 / 圆角 / 字体".into(),
                ))
            }
        }
    }
    Ok(format!("{{{}}}", 段.join(",")))
}

/// 图像选项 → JSON（`画图` / `画子图` 用）。
///
/// 与 [`样式json`] **分开**：这边认 `旋转 / 缩放 / 翻转 / 透明度`，那边认
/// `填充 / 描边 / …`。共用一张表的话，`图形.矩形(…, {"旋转": 30})` 会「静默无效」
/// —— 而这里的策略是**打错键就报错**。
fn 选项json(v: Option<&Val>) -> Result<String, JishiError> {
    let Some(v) = v else { return Ok("{}".to_string()) };
    if matches!(v, Val::None_) {
        return Ok("{}".to_string());
    }
    let mut 段: Vec<String> = Vec::new();
    for (k, val) in 字典(v, "图形", "选项")? {
        match k.as_str() {
            "旋转" | "缩放" | "翻转" | "透明度" => {
                段.push(format!("\"{}\":{}", esc(&k), 标量json(&val)?));
            }
            other => {
                return Err(err_with_hint(
                    "值错误",
                    format!("图像选项里没有「{other}」这一项"),
                    "能用的是：旋转（度）/ 缩放 / 翻转（「横」或「纵」）/ 透明度".into(),
                ))
            }
        }
    }
    Ok(format!("{{{}}}", 段.join(",")))
}

/// 渐变色标 → JSON（M196）：`[[位置, 颜色], …]`。
///
/// 两种写法都收：
/// - `[[0, "#0a2a5e"], [1, "#4a90d9"]]` —— 位置自己定；
/// - `["#0a2a5e", "#4a90d9"]` —— 均匀分布（第 i 个的位置 = i / (n-1)）。
///
/// 📌 简写不是「为省事」：天空、光晕这类渐变九成都是均匀的，逼用户写位置只是
/// 让他多写两遍还得自己算。**两种都收，位置越界的照样报错**。
fn 色们json(v: &Val, 名: &str) -> Result<String, JishiError> {
    let Val::List(items) = v else {
        return Err(err(
            "类型错误",
            format!("「{名}」的「色们」要列表，给的是{}", crate::type_label(v)),
        ));
    };
    let 项们 = items.borrow().clone();
    if 项们.len() < 2 {
        return Err(err("值错误", format!("「{名}」的渐变至少要两个色标")));
    }
    let 总 = 项们.len();
    let mut 段: Vec<String> = Vec::with_capacity(总);
    for (i, x) in 项们.iter().enumerate() {
        match x {
            Val::List(p) => {
                let q = p.borrow().clone();
                if q.len() != 2 {
                    return Err(err(
                        "值错误",
                        format!("「{名}」每个色标要写成 [位置, 颜色]，现在是 {} 项", q.len()),
                    ));
                }
                let 位 = 数(&q[0], 名, "色标位置")?;
                if !(0.0..=1.0).contains(&位) {
                    return Err(err(
                        "值错误",
                        format!("「{名}」的色标位置要在 0–1 之间，现在是 {位}"),
                    ));
                }
                let 色 = 文本(&q[1], 名, "色标颜色")?;
                段.push(format!("[{},{}]", 标量json(&Val::Float(位))?, 标量json(&Val::Str(色.into()))?));
            }
            Val::Str(s) => {
                let 位 = i as f64 / (总 - 1) as f64;
                段.push(format!("[{},{}]", 标量json(&Val::Float(位))?, 标量json(&Val::Str(s.clone()))?));
            }
            other => {
                return Err(err(
                    "类型错误",
                    format!(
                        "「{名}」的色标要写成 [位置, 颜色] 或直接给颜色文本，给的是{}",
                        crate::type_label(other)
                    ),
                ))
            }
        }
    }
    Ok(format!("[{}]", 段.join(",")))
}

/// `{x, y, 宽, 高}` → JSON（M196：`设裁剪` 用）。
///
/// ⚠️ 四项**缺一个就报错**：少写 `高` 而默认成 0 的话，裁剪区就成了空集 ——
/// 画面上什么都不出来，而且不报错，最难查。
fn 矩形json(v: &Val, 名: &str) -> Result<String, JishiError> {
    // M308：矩形参数两种写法都收 —— 字典 `{"x","y","宽","高"}` 或 四元列表 `[x, y, 宽, 高]`
    if let Val::List(items) = v {
        let q = items.borrow().clone();
        if q.len() != 4 {
            return Err(err_with_hint(
                "值错误",
                format!("「{名}」的矩形列表要 4 个数 [x, y, 宽, 高]，现在是 {} 项", q.len()),
                "也可以写成字典 {\"x\": 0, \"y\": 0, \"宽\": 100, \"高\": 50}".into(),
            ));
        }
        let x = 数(&q[0], 名, "x")?;
        let y = 数(&q[1], 名, "y")?;
        let w = 数(&q[2], 名, "宽")?;
        let h = 数(&q[3], 名, "高")?;
        if w <= 0.0 || h <= 0.0 {
            return Err(err(
                "值错误",
                format!("「{名}」的宽和高要大于 0，现在是 {w} × {h}"),
            ));
        }
        return Ok(format!(
            "[{},{},{},{}]",
            标量json(&Val::Float(x))?,
            标量json(&Val::Float(y))?,
            标量json(&Val::Float(w))?,
            标量json(&Val::Float(h))?
        ));
    }
    let (mut x, mut y, mut w, mut h) = (None, None, None, None);
    for (k, val) in 字典(v, 名, "矩形")? {
        match k.as_str() {
            "x" => x = Some(数(&val, 名, "x")?),
            "y" => y = Some(数(&val, 名, "y")?),
            "宽" => w = Some(数(&val, 名, "宽")?),
            "高" => h = Some(数(&val, 名, "高")?),
            other => {
                return Err(err_with_hint(
                    "值错误",
                    format!("「{名}」的矩形里没有「{other}」这一项"),
                    "要写 {\"x\": 0, \"y\": 0, \"宽\": 100, \"高\": 50}".into(),
                ))
            }
        }
    }
    let (x, y, w, h) = match (x, y, w, h) {
        (Some(a), Some(b), Some(c), Some(d)) => (a, b, c, d),
        _ => {
            return Err(err_with_hint(
                "值错误",
                format!("「{名}」的矩形要有 x / y / 宽 / 高 四项"),
                "少一项就默认成 0 的话，裁剪区可能是空的 —— 画面上什么都不出来还不报错".into(),
            ))
        }
    };
    if w <= 0.0 || h <= 0.0 {
        return Err(err("值错误", format!("「{名}」的宽和高要大于 0，现在是 {w} × {h}")));
    }
    Ok(format!(
        "[{},{},{},{}]",
        标量json(&Val::Float(x))?,
        标量json(&Val::Float(y))?,
        标量json(&Val::Float(w))?,
        标量json(&Val::Float(h))?
    ))
}

/// 贴图选项（M308）：只有 透明度 / 翻转 / 旋转（缩放靠目标框大小表达）。
fn 贴图选项json(v: Option<&Val>) -> Result<String, JishiError> {
    let Some(v) = v else { return Ok("{}".to_string()) };
    if matches!(v, Val::None_) {
        return Ok("{}".to_string());
    }
    let mut 段: Vec<String> = Vec::new();
    for (k, val) in 字典(v, "贴图", "选项")? {
        match k.as_str() {
            "旋转" | "翻转" | "透明度" => {
                段.push(format!("\"{}\":{}", esc(&k), 标量json(&val)?));
            }
            other => {
                return Err(err_with_hint(
                    "值错误",
                    format!("「贴图」的选项里没有「{other}」"),
                    "能用的是：旋转（度）/ 翻转（「横」或「纵」）/ 透明度（大小靠目标框）".into(),
                ))
            }
        }
    }
    Ok(format!("{{{}}}", 段.join(",")))
}

/// 可空矩形（`贴图` 的源框）：`空` → `null`；否则按 [`矩形json`] 校验。
fn 可空矩形json(v: &Val, 名: &str) -> Result<String, JishiError> {
    if matches!(v, Val::None_) {
        return Ok("null".to_string());
    }
    矩形json(v, 名)
}

/// 点→`(x, y)`（`镜头跟随` 的目标：字典 `{x, y}` 或列表 `[x, y]`）。
fn 点xyjson(v: &Val, 名: &str, 参: &str) -> Result<(f64, f64), JishiError> {
    match v {
        Val::List(items) => {
            let q = items.borrow().clone();
            if q.len() != 2 {
                return Err(err(
                    "值错误",
                    format!("「{名}」的「{参}」要 2 个数 [x, y]，现在是 {} 项", q.len()),
                ));
            }
            Ok((数(&q[0], 名, "x")?, 数(&q[1], 名, "y")?))
        }
        Val::Dict(_) => {
            let (mut x, mut y) = (None, None);
            for (k, val) in 字典(v, 名, 参)? {
                match k.as_str() {
                    "x" => x = Some(数(&val, 名, "x")?),
                    "y" => y = Some(数(&val, 名, "y")?),
                    other => {
                        return Err(err_with_hint(
                            "值错误",
                            format!("「{名}」的「{参}」里没有「{other}」这一项"),
                            "要写 {\"x\": 0, \"y\": 0} 或 [x, y]".into(),
                        ))
                    }
                }
            }
            match (x, y) {
                (Some(a), Some(b)) => Ok((a, b)),
                _ => Err(err(
                    "值错误",
                    format!("「{名}」的「{参}」要有 x 和 y"),
                )),
            }
        }
        other => Err(err(
            "类型错误",
            format!(
                "「{名}」的「{参}」要字典（{{\"x\", \"y\"}}）或 [x, y]，给的是{}",
                crate::type_label(other)
            ),
        )),
    }
}

/// 点列表 → JSON：`[[x,y], …]`（`多边形` 用）。
fn 点列json(v: &Val) -> Result<String, JishiError> {
    let Val::List(items) = v else {
        return Err(err(
            "类型错误",
            format!(
                "「多边形」的点要列表（每项 `{{x, y}}` 或 `[x, y]`），给的是{}",
                crate::type_label(v)
            ),
        ));
    };
    let 表 = items.borrow();
    let mut 段: Vec<String> = Vec::new();
    for (i, it) in 表.iter().enumerate() {
        段.push(match it {
            Val::List(p) => {
                let p = p.borrow();
                if p.len() != 2 {
                    return Err(err(
                        "值错误",
                        format!("「多边形」第 {} 个点应当是 `[x, y]`（两个数），实际 {} 个", i + 1, p.len()),
                    ));
                }
                format!(
                    "[{},{}]",
                    数(&p[0], "多边形", "x")?,
                    数(&p[1], "多边形", "y")?
                )
            }
            Val::Dict(_) => {
                let d = 字典(it, "多边形", "点")?;
                let 取 = |名: &str| -> Result<f64, JishiError> {
                    d.iter()
                        .find(|(k, _)| k == 名)
                        .map(|(_, v)| 数(v, "多边形", 名))
                        .transpose()?
                        .ok_or_else(|| err("值错误", format!("「多边形」的点里缺「{名}」")))
                };
                format!("[{},{}]", 取("x")?, 取("y")?)
            }
            other => {
                return Err(err(
                    "类型错误",
                    format!(
                        "「多边形」第 {} 个点要是 `[x, y]` 或 `{{x, y}}`，给的是{}",
                        i + 1,
                        crate::type_label(other)
                    ),
                ))
            }
        });
    }
    Ok(format!("[{}]", 段.join(",")))
}

/// 从字典里取一个数（缺了就报「缺 xxx」）。
fn 取数(d: &[(String, Val)], 名: &str, 谁: &str) -> Result<f64, JishiError> {
    d.iter()
        .find(|(k, _)| k == 名)
        .map(|(_, v)| 数(v, 谁, 名))
        .transpose()?
        .ok_or_else(|| {
            err_with_hint(
                "值错误",
                format!("「{谁}」要的字典里缺「{名}」"),
                "矩形是 {x, y, 宽, 高}；圆是 {x, y, 半径}".into(),
            )
        })
}

/// 一个「形状」：矩形或圆。碰撞判定只认这两种。
struct 形状 {
    x: f64,
    y: f64,
    w: f64,
    h: f64,
    圆: bool,
}

impl 形状 {
    fn 读(v: &Val, 谁: &str) -> Result<Self, JishiError> {
        let d = 字典(v, "碰到", 谁)?;
        let x = 取数(&d, "x", "碰到")?;
        let y = 取数(&d, "y", "碰到")?;
        // 圆：给「半径」；矩形：给「宽」「高」
        if let Some((_, r)) = d.iter().find(|(k, _)| k == "半径") {
            let r = 数(r, "碰到", "半径")?;
            Ok(形状 { x, y, w: r, h: r, 圆: true })
        } else {
            Ok(形状 {
                x,
                y,
                w: 取数(&d, "宽", "碰到")?,
                h: 取数(&d, "高", "碰到")?,
                圆: false,
            })
        }
    }

    /// 圆心 / 左上角（矩形的 x,y 是左上角；圆的 x,y 是圆心）。
    fn 中心(&self) -> (f64, f64) {
        if self.圆 {
            (self.x, self.y)
        } else {
            (self.x + self.w / 2.0, self.y + self.h / 2.0)
        }
    }

    /// 点到这个形状的「是否有交叠」判定（点用零尺寸矩形表示时够用）。
    fn 含点(&self, px: f64, py: f64) -> bool {
        if self.圆 {
            let dx = px - self.x;
            let dy = py - self.y;
            return dx * dx + dy * dy <= self.w * self.w;
        }
        px >= self.x && px <= self.x + self.w && py >= self.y && py <= self.y + self.h
    }
}

// ---------------------------------------------------------------------------
// 模块
// ---------------------------------------------------------------------------

pub(crate) fn module() -> HashMap<String, Val> {
    table! { "图形";
        // ---- 画布 ----------------------------------------------------------
        "准备" => |args: &[Val], vm: &mut dyn BuiltinHost| -> R {
            need_range("准备", args, 0, 1)?;
            要画布()?;
            let mut 宽 = String::from("null");
            let mut 高 = String::from("null");
            let mut 背景 = String::from("null");
            let mut 适配 = String::from("\"原始\"");
            let mut 边 = String::from("null");
            let mut 像素比 = String::from("null");
            // M338（D20）：画布选择器 / 键盘作用域
            let mut 画布 = String::from("\"#画布\"");
            let mut 键盘 = String::from("\"画布\"");
            if let Some(o) = args.first() {
                if !matches!(o, Val::None_) {
                    let d = 字典(o, "准备", "选项")?;
                    for (k, v) in &d {
                        match k.as_str() {
                            "宽" => 宽 = 标量json(v)?,
                            "高" => 高 = 标量json(v)?,
                            "背景" => 背景 = 标量json(v)?,
                            "适配" => {
                                let t = 文本(v, "准备", "适配")?;
                                if !["原始", "拉伸", "适配宽", "适配高", "裁切"]
                                    .contains(&t.as_str())
                                {
                                    return Err(err_with_hint(
                                        "值错误",
                                        format!(
                                            "「准备」的「适配」认不出「{t}」，只有：原始 / 拉伸 / 适配宽 / 适配高 / 裁切"
                                        ),
                                        "原始 = 旧行为；其余四种按宿主画布的 CSS 尺寸（clientWidth × clientHeight）铺放".into(),
                                    ));
                                }
                                适配 = format!("\"{}\"", t);
                            }
                            "边" => {
                                let t = 文本(v, "准备", "边")?;
                                边 = format!("\"{}\"", super::browser::esc(&t));
                            }
                            "像素比" => {
                                let n = 数(v, "准备", "像素比")?;
                                if !(n > 0.0) {
                                    return Err(err(
                                        "值错误",
                                        format!("「准备」的「像素比」要大于 0，现在是 {n}"),
                                    ));
                                }
                                像素比 = 标量json(v)?;
                            }
                            "画布" => {
                                let t = 文本(v, "准备", "画布")?;
                                if t.trim().is_empty() {
                                    return Err(err_with_hint(
                                        "值错误",
                                        "「准备」的「画布」要给一个 CSS 选择器（例如 \"#游戏画布\"）",
                                        "默认 \"#画布\"；一页多块画布就各自写选择器".into(),
                                    ));
                                }
                                画布 = format!("\"{}\"", super::browser::esc(&t));
                            }
                            "键盘" => {
                                let t = 文本(v, "准备", "键盘")?;
                                if !["画布", "页面", "关"].contains(&t.as_str()) {
                                    return Err(err_with_hint(
                                        "值错误",
                                        format!("「准备」的「键盘」认不出「{t}」，只有：画布 / 页面 / 关"),
                                        "画布 = 只在画布有焦点时收键（默认，不抢输入框）；页面 = 全页收键（输入框里不抢）；关 = 不挂键盘".into(),
                                    ));
                                }
                                键盘 = format!("\"{}\"", t);
                            }
                            other => {
                                return Err(err_with_hint(
                                    "值错误",
                                    format!("「准备」的选项里没有「{other}」"),
                                    "能用的是：宽 / 高 / 背景 / 适配 / 边 / 像素比 / 画布 / 键盘".into(),
                                ))
                            }
                        }
                    }
                }
            }
            // M306：宿主注入的后端优先（基石函数表）
            if let Some(r) = 试后端(vm, "准备", args) {
                let r = r?;
                let d = 字典(&r, "准备", "结果")?;
                let w = 取数(&d, "宽", "准备")?;
                let h = 取数(&d, "高", "准备")?;
                frame::记画布(w, h);
                return Ok(r);
            }
            // shim 回 `{宽, 高}`（逻辑像素，与它实际建出来的位图对应）
            let r = host_call(
                "准备",
                &[Val::Str(
                    format!("[{宽},{高},{背景},{适配},{边},{像素比},{画布},{键盘}]").into(),
                )],
            )?;
            let d = 字典(&r, "准备", "结果")?;
            let w = 取数(&d, "宽", "准备")?;
            let h = 取数(&d, "高", "准备")?;
            frame::记画布(w, h);
            Ok(r)
        },
        // ---- M308：显示适配（视图 / 镜头 / 层次 / 锚点 / 贴图 / 裁剪 / 帧率）----

        // 视图() → {缩放, 缩放y, 左, 上, 宽, 高}（宽/高 = 设计尺寸）
        "视图" => |a: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need("视图", a, 0)?;
            要画布()?;
            调("视图", &[])
        },
        // 设镜头({x, y, 宽, 高, 缩放, 左, 上})
        "设镜头" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need("设镜头", args, 1)?;
            要画布()?;
            let 项们 = 字典(&args[0], "设镜头", "选项")?;
            let (mut x, mut y, mut w, mut h) = (0.0f64, 0.0f64, None::<f64>, None::<f64>);
            let (mut 缩, mut 左, mut 上) = (1.0f64, 0.0f64, 0.0f64);
            for (k, v) in &项们 {
                match k.as_str() {
                    "x" => x = 数(v, "设镜头", "x")?,
                    "y" => y = 数(v, "设镜头", "y")?,
                    "宽" => w = Some(数(v, "设镜头", "宽")?),
                    "高" => h = Some(数(v, "设镜头", "高")?),
                    "缩放" => 缩 = 数(v, "设镜头", "缩放")?,
                    "左" => 左 = 数(v, "设镜头", "左")?,
                    "上" => 上 = 数(v, "设镜头", "上")?,
                    other => {
                        return Err(err_with_hint(
                            "值错误",
                            format!("「设镜头」的选项里没有「{other}」这一项"),
                            "能用的是：x / y / 宽 / 高 / 缩放 / 左 / 上".into(),
                        ))
                    }
                }
            }
            if !(缩 > 0.0) {
                return Err(err("值错误", format!("「设镜头」的「缩放」要大于 0，现在是 {缩}")));
            }
            let (设宽, 设高) = 画布尺寸()?;
            let w = match w {
                Some(v) => v,
                None => 设宽 / 缩,
            };
            let h = match h {
                Some(v) => v,
                None => 设高 / 缩,
            };
            if !(w > 0.0) || !(h > 0.0) {
                return Err(err(
                    "值错误",
                    format!("「设镜头」的宽和高要大于 0，现在是 {w} × {h}"),
                ));
            }
            调(
                "设镜头",
                &[Val::Str(
                    format!(
                        "{{\"x\":{},\"y\":{},\"宽\":{},\"高\":{},\"缩放\":{},\"左\":{},\"上\":{}}}",
                        标量json(&Val::Float(x))?,
                        标量json(&Val::Float(y))?,
                        标量json(&Val::Float(w))?,
                        标量json(&Val::Float(h))?,
                        标量json(&Val::Float(缩))?,
                        标量json(&Val::Float(左))?,
                        标量json(&Val::Float(上))?
                    )
                    .into(),
                )],
            )
        },
        // 镜头() → {x, y, 宽, 高, 缩放, 左, 上}（没设过给恒等默认）
        "镜头" => |a: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need("镜头", a, 0)?;
            要画布()?;
            let r = 调("镜头", &[])?;
            if let Val::Dict(_) = &r {
                return Ok(r);
            }
            let (设宽, 设高) = 画布尺寸()?;
            Ok(crate::dict_new(vec![
                (Val::Str("x".into()), Val::Float(0.0)),
                (Val::Str("y".into()), Val::Float(0.0)),
                (Val::Str("宽".into()), Val::Float(设宽)),
                (Val::Str("高".into()), Val::Float(设高)),
                (Val::Str("缩放".into()), Val::Float(1.0)),
                (Val::Str("左".into()), Val::Float(0.0)),
                (Val::Str("上".into()), Val::Float(0.0)),
            ]))
        },
        // 镜头跟随(目标, 选项=空) —— 目标 {x,y} 或 [x,y]；选项 {"夹在":[minx,miny,maxx,maxy]}
        "镜头跟随" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need_range("镜头跟随", args, 1, 2)?;
            要画布()?;
            let (tx, ty) = 点xyjson(&args[0], "镜头跟随", "目标")?;
            let mut 夹: Option<(f64, f64, f64, f64)> = None;
            if let Some(o) = args.get(1) {
                if !matches!(o, Val::None_) {
                    for (k, v) in 字典(o, "镜头跟随", "选项")? {
                        match k.as_str() {
                            "夹在" => {
                                let Val::List(items) = &v else {
                                    return Err(err(
                                        "类型错误",
                                        format!(
                                            "「镜头跟随」的「夹在」要 4 个数的列表 [最小x, 最小y, 最大x, 最大y]，给的是{}",
                                            crate::type_label(&v)
                                        ),
                                    ));
                                };
                                let q = items.borrow().clone();
                                if q.len() != 4 {
                                    return Err(err(
                                        "值错误",
                                        format!(
                                            "「镜头跟随」的「夹在」要 4 个数 [最小x, 最小y, 最大x, 最大y]，现在是 {} 项",
                                            q.len()
                                        ),
                                    ));
                                }
                                let a = 数(&q[0], "镜头跟随", "夹在")?;
                                let b = 数(&q[1], "镜头跟随", "夹在")?;
                                let c = 数(&q[2], "镜头跟随", "夹在")?;
                                let d = 数(&q[3], "镜头跟随", "夹在")?;
                                if a > c || b > d {
                                    return Err(err(
                                        "值错误",
                                        "「镜头跟随」的「夹在」要 [最小x, 最小y, 最大x, 最大y]，最小不能大于最大",
                                    ));
                                }
                                夹 = Some((a, b, c, d));
                            }
                            other => {
                                return Err(err_with_hint(
                                    "值错误",
                                    format!("「镜头跟随」的选项里没有「{other}」这一项"),
                                    "能用的是：夹在".into(),
                                ))
                            }
                        }
                    }
                }
            }
            let 夹json = match 夹 {
                Some((a, b, c, d)) => format!(
                    "[{},{},{},{}]",
                    标量json(&Val::Float(a))?,
                    标量json(&Val::Float(b))?,
                    标量json(&Val::Float(c))?,
                    标量json(&Val::Float(d))?
                ),
                None => "null".to_string(),
            };
            let payload = format!(
                "{{\"目标\":[{},{}],\"夹在\":{}}}",
                标量json(&Val::Float(tx))?,
                标量json(&Val::Float(ty))?,
                夹json
            );
            调("镜头跟随", &[Val::Str(payload.into())])
        },
        // 层次("屏幕" | "世界")
        "层次" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need("层次", args, 1)?;
            let 层 = 文本(&args[0], "层次", "层")?;
            if 层 != "屏幕" && 层 != "世界" {
                return Err(err_with_hint(
                    "值错误",
                    format!("「层次」的层只有「屏幕」或「世界」，给的是「{层}」"),
                    "世界 = 吃镜头 / 设相机；屏幕 = 1:1 的界面坐标（顶栏 / 日志 / 面板）".into(),
                ));
            }
            要画布()?;
            调("层次", &[Val::Str(层.into())])
        },
        // 世界到屏幕(x, y) / 屏幕到世界(x, y)
        "世界到屏幕" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need("世界到屏幕", args, 2)?;
            要画布()?;
            调(
                "世界到屏幕",
                &[
                    Val::Float(数(&args[0], "世界到屏幕", "x")?),
                    Val::Float(数(&args[1], "世界到屏幕", "y")?),
                ],
            )
        },
        "屏幕到世界" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need("屏幕到世界", args, 2)?;
            要画布()?;
            调(
                "屏幕到世界",
                &[
                    Val::Float(数(&args[0], "屏幕到世界", "x")?),
                    Val::Float(数(&args[1], "屏幕到世界", "y")?),
                ],
            )
        },
        // 贴图(句柄, 源框, 目标框, 选项=空) —— 图或离屏画布都收；源框 空 = 整张
        "贴图" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need_range("贴图", args, 3, 4)?;
            要画布()?;
            let 句 = 数(&args[0], "贴图", "句柄")?;
            let 源框 = 可空矩形json(&args[1], "贴图")?;
            let 目标 = 矩形json(&args[2], "贴图")?;
            let 选 = 贴图选项json(args.get(3))?;
            调(
                "贴图",
                &[
                    Val::Float(句),
                    Val::Str(源框.into()),
                    Val::Str(目标.into()),
                    Val::Str(选.into()),
                ],
            )
        },
        // 裁剪(矩形) —— 与 设裁剪 同一条（字典或 [x,y,w,h] 都收）
        "裁剪" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need("裁剪", args, 1)?;
            let 矩 = 矩形json(&args[0], "裁剪")?;
            调("设裁剪", &[Val::Str(矩.into())])
        },
        // 居中(宽) → 设计宽内居中这个宽度的 x；右缘(距) → 距右边缘 距 的 x
        "居中" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need("居中", args, 1)?;
            要画布()?;
            let 宽 = 数(&args[0], "居中", "宽")?;
            if 宽 < 0.0 {
                return Err(err("值错误", format!("「居中」的宽不能是负数，现在是 {宽}")));
            }
            let (设宽, _) = 画布尺寸()?;
            Ok(Val::Float((设宽 - 宽) / 2.0))
        },
        "右缘" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need("右缘", args, 1)?;
            要画布()?;
            let 距 = 数(&args[0], "右缘", "距")?;
            if 距 < 0.0 {
                return Err(err("值错误", format!("「右缘」的距不能是负数，现在是 {距}")));
            }
            let (设宽, _) = 画布尺寸()?;
            Ok(Val::Float(设宽 - 距))
        },
        // 分栏(列数, 间隔=0, 边距=0) → {列数, 列宽, 列们: [{x, 宽}, …]}
        "分栏" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need_range("分栏", args, 1, 3)?;
            要画布()?;
            let 列数 = match &args[0] {
                Val::Int(i) => i.get(),
                other => {
                    return Err(err(
                        "类型错误",
                        format!("「分栏」的列数要整数，给的是{}", crate::type_label(other)),
                    ))
                }
            };
            if 列数 < 1 {
                return Err(err("值错误", format!("「分栏」的列数要大于 0，现在是 {列数}")));
            }
            let 间隔 = match args.get(1) {
                None | Some(Val::None_) => 0.0,
                Some(v) => 数(v, "分栏", "间隔")?,
            };
            let 边距 = match args.get(2) {
                None | Some(Val::None_) => 0.0,
                Some(v) => 数(v, "分栏", "边距")?,
            };
            if 间隔 < 0.0 || 边距 < 0.0 {
                return Err(err("值错误", "「分栏」的间隔和边距不能是负数"));
            }
            let (设宽, _) = 画布尺寸()?;
            let 列数f = 列数 as f64;
            let 可用 = 设宽 - 2.0 * 边距 - 间隔 * (列数f - 1.0);
            let 列宽 = 可用 / 列数f;
            if !(列宽 > 0.0) {
                return Err(err(
                    "值错误",
                    format!("「分栏」的列宽算出来要大于 0（现在 {列宽}）—— 列太多、间隔或边距太大"),
                ));
            }
            let mut 列们: Vec<Val> = Vec::with_capacity(列数 as usize);
            for i in 0..列数 {
                let x = 边距 + (i as f64) * (列宽 + 间隔);
                列们.push(crate::dict_new(vec![
                    (Val::Str("x".into()), Val::Float(x)),
                    (Val::Str("宽".into()), Val::Float(列宽)),
                ]));
            }
            Ok(crate::dict_new(vec![
                (Val::Str("列数".into()), Val::Int(crate::jint::JInt::new(列数))),
                (Val::Str("列宽".into()), Val::Float(列宽)),
                (Val::Str("列们".into()), crate::list_new(列们)),
            ]))
        },
        // 设帧率(帧率) —— 调宿主（wasm/小游戏）；宿主没有这个能力给假
        "设帧率" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need("设帧率", args, 1)?;
            要画布()?;
            let 帧率 = match &args[0] {
                Val::Int(i) => i.get(),
                other => {
                    return Err(err(
                        "类型错误",
                        format!("「设帧率」的帧率要整数，给的是{}", crate::type_label(other)),
                    ))
                }
            };
            if 帧率 < 1 {
                return Err(err("值错误", format!("「设帧率」的帧率要大于 0，现在是 {帧率}")));
            }
            #[cfg(target_arch = "wasm32")]
            {
                调("设帧率", &[Val::Int(crate::jint::JInt::new(帧率))])
            }
            #[cfg(not(target_arch = "wasm32"))]
            {
                let _ = 帧率;
                Ok(Val::Bool(false))
            }
        },

        "宽度" => |_a: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            要画布()?;
            let (w, _) = 画布尺寸()?;
            Ok(Val::Float(w))
        },
        "高度" => |_a: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            要画布()?;
            let (_, h) = 画布尺寸()?;
            Ok(Val::Float(h))
        },

        // ---- 绘制 ----------------------------------------------------------
        "清屏" => |args: &[Val], vm: &mut dyn BuiltinHost| -> R {
            need_range("清屏", args, 0, 1)?;
            要画布()?;
            let 色 = 可选文本(args, 0, "清屏", "颜色")?.unwrap_or_else(|| "#000".into());
            if let Some(r) = host::调后端(vm, "图形", "清屏", vec![Val::Str(色.clone().into())]) {
                return r;
            }
            host_call("清屏", &[Val::Str(色.into())])
        },
        "矩形" => |args: &[Val], vm: &mut dyn BuiltinHost| -> R {
            need_range("矩形", args, 4, 5)?;
            要画布()?;
            let 样 = 样式json(args.get(4))?;
            if let Some(r) = 试后端(vm, "椭圆", args) { return r; }
            if let Some(r) = 试后端(vm, "矩形", args) { return r; }
            host_call("矩形", &[
                Val::Float(数(&args[0], "矩形", "x")?),
                Val::Float(数(&args[1], "矩形", "y")?),
                Val::Float(数(&args[2], "矩形", "宽")?),
                Val::Float(数(&args[3], "矩形", "高")?),
                Val::Str(样.into()),
            ])
        },
        "圆" => |args: &[Val], vm: &mut dyn BuiltinHost| -> R {
            need_range("圆", args, 3, 4)?;
            要画布()?;
            let 样 = 样式json(args.get(3))?;
            if let Some(r) = 试后端(vm, "圆", args) { return r; }
            host_call("圆", &[
                Val::Float(数(&args[0], "圆", "x")?),
                Val::Float(数(&args[1], "圆", "y")?),
                Val::Float(数(&args[2], "圆", "半径")?),
                Val::Str(样.into()),
            ])
        },
        "椭圆" => |args: &[Val], vm: &mut dyn BuiltinHost| -> R {
            need_range("椭圆", args, 4, 5)?;
            要画布()?;
            let 样 = 样式json(args.get(4))?;
            host_call("椭圆", &[
                Val::Float(数(&args[0], "椭圆", "x")?),
                Val::Float(数(&args[1], "椭圆", "y")?),
                Val::Float(数(&args[2], "椭圆", "半宽")?),
                Val::Float(数(&args[3], "椭圆", "半高")?),
                Val::Str(样.into()),
            ])
        },
        "线" => |args: &[Val], vm: &mut dyn BuiltinHost| -> R {
            need_range("线", args, 4, 5)?;
            要画布()?;
            let 样 = 样式json(args.get(4))?;
            if let Some(r) = 试后端(vm, "线", args) { return r; }
            host_call("线", &[
                Val::Float(数(&args[0], "线", "x1")?),
                Val::Float(数(&args[1], "线", "y1")?),
                Val::Float(数(&args[2], "线", "x2")?),
                Val::Float(数(&args[3], "线", "y2")?),
                Val::Str(样.into()),
            ])
        },
        "多边形" => |args: &[Val], vm: &mut dyn BuiltinHost| -> R {
            need_range("多边形", args, 1, 2)?;
            要画布()?;
            let 点 = 点列json(&args[0])?;
            let 样 = 样式json(args.get(1))?;
            if let Some(r) = 试后端(vm, "多边形", args) { return r; }
            host_call("多边形", &[Val::Str(点.into()), Val::Str(样.into())])
        },
        "文本" => |args: &[Val], vm: &mut dyn BuiltinHost| -> R {
            need_range("文本", args, 3, 4)?;
            要画布()?;
            let 内 = 文本(&args[0], "文本", "内容")?;
            let 样 = 样式json(args.get(3))?;
            if let Some(r) = 试后端(vm, "文本", args) { return r; }
            host_call("文本", &[
                Val::Str(内.into()),
                Val::Float(数(&args[1], "文本", "x")?),
                Val::Float(数(&args[2], "文本", "y")?),
                Val::Str(样.into()),
            ])
        },
        "测文本" => |args: &[Val], vm: &mut dyn BuiltinHost| -> R {
            need_range("测文本", args, 1, 2)?;
            要画布()?;
            let 内 = 文本(&args[0], "测文本", "内容")?;
            let 样 = 样式json(args.get(1))?;
            if let Some(r) = 试后端(vm, "测文本", args) { return r; }
            host_call("测文本", &[Val::Str(内.into()), Val::Str(样.into())])
        },

        // ---- M311：位图字库 / 字体选择 --------------------------------------
        // 字库(图集句柄, 字形表, 选项=空) → 字库句柄（整数）
        "字库" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need_range("字库", args, 2, 3)?;
            要画布()?;
            let 图 = 数(&args[0], "字库", "图集")?;
            if !图.is_finite() || 图 < 0.0 || 图.fract() != 0.0 {
                return Err(err(
                    "值错误",
                    format!("「字库」的「图集」要图集句柄（非负整数），现在是 {图}"),
                ));
            }
            let 表 = 字形表json(&args[1])?;
            let 选 = 字库选项json(args.get(2))?;
            调("字库", &[
                Val::Float(图),
                Val::Str(表.into()),
                Val::Str(选.into()),
            ])
        },
        // 设字库(句柄 | 空) —— 设当前位图字库；空 / 0 = 回到矢量字体
        "设字库" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need_range("设字库", args, 1, 1)?;
            要画布()?;
            let 参 = match &args[0] {
                Val::None_ => Val::None_,
                Val::Int(i) => {
                    let n = i.get();
                    if n < 0 {
                        return Err(err(
                            "值错误",
                            format!("「设字库」的句柄不能是负数（现在是 {n}）"),
                        ));
                    }
                    if n == 0 {
                        Val::None_
                    } else {
                        Val::Int(crate::jint::JInt::new(n))
                    }
                }
                Val::Float(f) if f.is_finite() && f.fract() == 0.0 && *f >= 0.0 => {
                    if *f == 0.0 {
                        Val::None_
                    } else {
                        Val::Int(crate::jint::JInt::new(*f as i128))
                    }
                }
                other => {
                    return Err(err(
                        "类型错误",
                        format!(
                            "「设字库」要字库句柄（整数）或 空，给的是{}",
                            crate::type_label(other)
                        ),
                    ))
                }
            };
            调("设字库", &[参])
        },
        // 设字体(字族名 | 空) —— 设默认矢量字族；空 / 空文本 = 回到系统 sans-serif
        "设字体" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need_range("设字体", args, 1, 1)?;
            要画布()?;
            let 参 = match &args[0] {
                Val::None_ => Val::None_,
                Val::Str(s) => {
                    let t = s.trim();
                    if t.is_empty() {
                        Val::None_
                    } else if t.contains('"') || t.chars().any(|c| c.is_control()) {
                        return Err(err(
                            "值错误",
                            format!("「设字体」的字族名不能带引号 / 控制字符：「{t}」"),
                        ));
                    } else {
                        Val::Str(t.into())
                    }
                }
                other => {
                    return Err(err(
                        "类型错误",
                        format!(
                            "「设字体」要字族名（文本）或 空，给的是{}",
                            crate::type_label(other)
                        ),
                    ))
                }
            };
            调("设字体", &[参])
        },

        // ---- 图像 ----------------------------------------------------------
        "读图" => |args: &[Val], vm: &mut dyn BuiltinHost| -> R {
            need("读图", args, 1)?;
            要画布()?;
            // M306：**文本路径或字节都收**（小游戏里 `readFileSync(path,'base64')`
            // 包成 data URL 才认，业务代码不感知）
            let 源 = match &args[0] {
                // M309：路径走统一资源解析（分包前缀 → 资源根）；后端 / 胶水收到的是解析后的路径
                Val::Str(s) => host::解析资源路径(s, "图形.读图")?,
                Val::Bytes(b) => {
                    let mime = host::图片_mime(b);
                    format!("data:{};base64,{}", mime, super::encode::b64_encode_pub(b))
                }
                other => {
                    return Err(err(
                        "类型错误",
                        format!(
                            "「读图」的「路径」要文本或字节，给的是{}",
                            crate::type_label(other)
                        ),
                    ))
                }
            };
            // 后端收到的是：字节原样传（M306 判据钉着）；路径传解析后的文本（M309）
            let 后端参 = if matches!(&args[0], Val::Bytes(_)) {
                args.to_vec()
            } else {
                vec![Val::Str(源.as_str().into())]
            };
            if let Some(r) = host::调后端(vm, "图形", "读图", 后端参) {
                return r;
            }
            host_call("读图", &[Val::Str(源.into())])
        },
        "画图" => |args: &[Val], vm: &mut dyn BuiltinHost| -> R {
            need_range("画图", args, 3, 4)?;
            要画布()?;
            let 句 = 数(&args[0], "画图", "图")?;
            let 选 = 选项json(args.get(3))?;
            if let Some(r) = 试后端(vm, "画图", args) { return r; }
            host_call("画图", &[
                Val::Float(句),
                Val::Float(数(&args[1], "画图", "x")?),
                Val::Float(数(&args[2], "画图", "y")?),
                Val::Str(选.into()),
            ])
        },
        "画子图" => |args: &[Val], vm: &mut dyn BuiltinHost| -> R {
            need_range("画子图", args, 9, 10)?;
            要画布()?;
            let 句 = 数(&args[0], "画子图", "图")?;
            let 名 = ["源x", "源y", "源宽", "源高", "目标x", "目标y", "目标宽", "目标高"];
            let mut 数们: Vec<f64> = Vec::with_capacity(8);
            for (i, n) in 名.iter().enumerate() {
                数们.push(数(&args[i + 1], "画子图", n)?);
            }
            let 选 = 选项json(args.get(9))?;
            if let Some(r) = 试后端(vm, "画子图", args) { return r; }
            尺(句, &数们, &选)
        },

        // ---- 像素 ----------------------------------------------------------
        "取像素" => |args: &[Val], vm: &mut dyn BuiltinHost| -> R {
            need("取像素", args, 2)?;
            要画布()?;
            let x = 数(&args[0], "取像素", "x")?;
            let y = 数(&args[1], "取像素", "y")?;
            if let Some(r) = 试后端(vm, "取像素", args) { return r; }
            host_call("取像素", &[Val::Float(x), Val::Float(y)])
        },

        // ---- 相机 ----------------------------------------------------------
        "设相机" => |args: &[Val], vm: &mut dyn BuiltinHost| -> R {
            need("设相机", args, 2)?;
            要画布()?;
            let x = 数(&args[0], "设相机", "x")?;
            let y = 数(&args[1], "设相机", "y")?;
            if let Some(r) = 试后端(vm, "设相机", args) { return r; }
            host_call("设相机", &[Val::Float(x), Val::Float(y)])
        },
        "读相机" => |_a: &[Val], vm: &mut dyn BuiltinHost| -> R {
            要画布()?;
            if let Some(r) = 试后端(vm, "读相机", &[]) { return r; }
            host_call("读相机", &[])
        },

        // ---- 输入 ----------------------------------------------------------
        "按着" => |args: &[Val], vm: &mut dyn BuiltinHost| -> R {
            need("按着", args, 1)?;
            要画布()?;
            let 键 = 文本(&args[0], "按着", "键")?;
            if let Some(r) = 试后端(vm, "按着", args) { return r; }
            host_call("按着", &[Val::Str(键.into())])
        },
        "按过" => |args: &[Val], vm: &mut dyn BuiltinHost| -> R {
            need("按过", args, 1)?;
            要画布()?;
            let 键 = 文本(&args[0], "按过", "键")?;
            if let Some(r) = 试后端(vm, "按过", args) { return r; }
            host_call("按过", &[Val::Str(键.into())])
        },
        "鼠标" => |_a: &[Val], vm: &mut dyn BuiltinHost| -> R {
            要画布()?;
            if let Some(r) = 试后端(vm, "鼠标", &[]) { return r; }
            host_call("鼠标", &[])
        },
        "滚轮" => |_a: &[Val], vm: &mut dyn BuiltinHost| -> R {
            要画布()?;
            if let Some(r) = 试后端(vm, "滚轮", &[]) { return r; }
            host_call("滚轮", &[])
        },

        // ---- 碰撞（纯计算，不问宿主）----------------------------------------
        "碰到" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need("碰到", args, 2)?;
            要画布()?;
            let 甲 = 形状::读(&args[0], "甲")?;
            let 乙 = 形状::读(&args[1], "乙")?;
            Ok(Val::Bool(有交叠(&甲, &乙)))
        },
        "点到" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need("点到", args, 2)?;
            要画布()?;
            let d = 字典(&args[0], "点到", "点")?;
            let px = 取数(&d, "x", "点到")?;
            let py = 取数(&d, "y", "点到")?;
            let 形 = 形状::读(&args[1], "形状")?;
            Ok(Val::Bool(形.含点(px, py)))
        },
        "距离" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need("距离", args, 2)?;
            要画布()?;
            let a = 字典(&args[0], "距离", "甲")?;
            let b = 字典(&args[1], "距离", "乙")?;
            let (x1, y1) = (取数(&a, "x", "距离")?, 取数(&a, "y", "距离")?);
            let (x2, y2) = (取数(&b, "x", "距离")?, 取数(&b, "y", "距离")?);
            Ok(Val::Float(((x2 - x1).powi(2) + (y2 - y1).powi(2)).sqrt()))
        },

        // ---- 帧循环 ---------------------------------------------------------
        "运行" => |args: &[Val], vm: &mut dyn BuiltinHost| -> R {
            need("运行", args, 2)?;
            要画布()?;
            if frame::在事件里() {
                return Err(err_with_hint(
                    "运行期错误",
                    "「图形.运行」只能写在顶层，不能放在事件处理函数里",
                    "事件来的时候顶层已经重跑过一遍了，那时再登记等于让程序从「跑了一半」开始。\
                     把 `图形.运行(初始化, 每帧)` 挪到脚本最外层。"
                        .into(),
                ));
            }
            if frame::有() {
                return Err(err_with_hint(
                    "运行期错误",
                    "帧循环已经在跑了",
                    "要换一套就用 `图形.停()`，或者刷新页面".into(),
                ));
            }
            // ⚠️ M224：**这里不能清「最后错误」** —— `窗口.当` / `浏览器.绑定` 的
            // 回调是「重跑整份源码再调函数」，重跑时 `图形.运行` 会再执行一遍，
            // 清掉的话页面里永远读不到刚犯的错（实测撞出来的）。
            // 错误保留到下一次真出错被覆盖；引擎重启（新页面）自然清空。
            let 初始化 = match &args[0] {
                Val::Func(_) => Some(args[0].clone()),
                Val::None_ => None,
                other => {
                    return Err(err(
                        "类型错误",
                        format!(
                            "「图形.运行」的第一个参数要函数（初始化），给的是{}",
                            crate::type_label(other)
                        ),
                    ))
                }
            };
            let 每帧 = match &args[1] {
                Val::Func(_) => args[1].clone(),
                other => {
                    return Err(err(
                        "类型错误",
                        format!(
                            "「图形.运行」的第二个参数要函数（每帧），给的是{}",
                            crate::type_label(other)
                        ),
                    ))
                }
            };
            frame::登记(初始化.clone(), 每帧);
            // 初始化**当场跑**（D110 §七）：它跑完才开始出帧。
            // 它报错就直接抛出去 —— 用「启动失败」比「跑到第 3 帧才崩」好查得多。
            if let Some(f) = 初始化 {
                vm.call_value(f, Vec::new())
                    .map_err(|e| crate::err("运行期错误", format!("初始化函数出错：{}", e.message)))?;
            }
            Ok(Val::Bool(true))
        },
        // ---- M196：离屏画布 ------------------------------------------------
        //
        // 📌 这一批统一走 `调()`（= 先 `要画布()` 再 `host_call`），**而且放在
        // 参数校验之后**：用户把 `离屏(0, 10)` 写错时，先说「宽要大于 0」比说
        // 「这个平台没有画布」有用得多 —— 后者会让人以为「换到网页就好了」。
        // M186 那批是「先判平台」，保持原样（改它没有收益，只有回归风险）。
        "离屏" => |args: &[Val], vm: &mut dyn BuiltinHost| -> R {
            need_range("离屏", args, 2, 2)?;
            let 宽 = 数(&args[0], "离屏", "宽")?;
            let 高 = 数(&args[1], "离屏", "高")?;
            if 宽 < 1.0 || 高 < 1.0 {
                return Err(err("值错误", format!("「离屏」的宽和高要大于 0，现在是 {宽} × {高}")));
            }
            if 宽 > 8192.0 || 高 > 8192.0 {
                return Err(err("值错误", format!("「离屏」最大 8192 × 8192，现在是 {宽} × {高}")));
            }
            要画布()?;
            if let Some(r) = 试后端(vm, "离屏", args) { return r; }
            调("离屏", &[Val::Float(宽), Val::Float(高)])
        },
        "用画布" => |args: &[Val], vm: &mut dyn BuiltinHost| -> R {
            need_range("用画布", args, 1, 1)?;
            // `空` = 回主画布
            let 句 = match &args[0] {
                Val::None_ => Val::None_,
                v => Val::Float(数(v, "用画布", "画布")?),
            };
            要画布()?;
            if let Some(r) = 试后端(vm, "用画布", args) { return r; }
            调("用画布", &[句])
        },
        "贴到" => |args: &[Val], vm: &mut dyn BuiltinHost| -> R {
            need_range("贴到", args, 3, 4)?;
            let 选 = 选项json(args.get(3))?;
            let 布号 = 数(&args[0], "贴到", "画布")?;
            let x = 数(&args[1], "贴到", "x")?;
            let y = 数(&args[2], "贴到", "y")?;
            要画布()?;
            if let Some(r) = 试后端(vm, "贴到", args) { return r; }
            调("贴到", &[
                Val::Float(布号),
                Val::Float(x),
                Val::Float(y),
                Val::Str(选.into()),
            ])
        },
        "离屏像素" => |args: &[Val], vm: &mut dyn BuiltinHost| -> R {
            need_range("离屏像素", args, 3, 3)?;
            let 布号 = 数(&args[0], "离屏像素", "画布")?;
            let x = 数(&args[1], "离屏像素", "x")?;
            let y = 数(&args[2], "离屏像素", "y")?;
            要画布()?;
            if let Some(r) = 试后端(vm, "离屏像素", args) { return r; }
            调("离屏像素", &[Val::Float(布号), Val::Float(x), Val::Float(y)])
        },

        // ---- M196：裁剪 ----------------------------------------------------
        "设裁剪" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need_range("设裁剪", args, 1, 1)?;
            let 矩 = 矩形json(&args[0], "设裁剪")?;
            调("设裁剪", &[Val::Str(矩.into())])
        },
        "清裁剪" => |_a: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            调("清裁剪", &[])
        },

        // ---- M196：文字排版 ------------------------------------------------
        "文字折行" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need_range("文字折行", args, 2, 3)?;
            let 内 = 文本(&args[0], "文字折行", "文本")?;
            let 宽 = 数(&args[1], "文字折行", "最大宽")?;
            if 宽 <= 0.0 {
                return Err(err("值错误", format!("「文字折行」的最大宽要大于 0，现在是 {宽}")));
            }
            let 样 = 样式json(args.get(2))?;
            调("文字折行", &[
                Val::Str(内.into()),
                Val::Float(宽),
                Val::Str(样.into()),
            ])
        },
        "写段落" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need_range("写段落", args, 4, 5)?;
            let 内 = 文本(&args[0], "写段落", "文本")?;
            let 宽 = 数(&args[3], "写段落", "最大宽")?;
            if 宽 <= 0.0 {
                return Err(err("值错误", format!("「写段落」的最大宽要大于 0，现在是 {宽}")));
            }
            let 样 = 样式json(args.get(4))?;
            调("写段落", &[
                Val::Str(内.into()),
                Val::Float(数(&args[1], "写段落", "x")?),
                Val::Float(数(&args[2], "写段落", "y")?),
                Val::Float(宽),
                Val::Str(样.into()),
            ])
        },

        // ---- M196：路径 ----------------------------------------------------
        "路径" => |_a: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            调("路径", &[])
        },
        "移到" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need_range("移到", args, 3, 3)?;
            调("移到", &[
                Val::Float(数(&args[0], "移到", "路径")?),
                Val::Float(数(&args[1], "移到", "x")?),
                Val::Float(数(&args[2], "移到", "y")?),
            ])
        },
        "线到" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need_range("线到", args, 3, 3)?;
            调("线到", &[
                Val::Float(数(&args[0], "线到", "路径")?),
                Val::Float(数(&args[1], "线到", "x")?),
                Val::Float(数(&args[2], "线到", "y")?),
            ])
        },
        "弧到" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need_range("弧到", args, 6, 6)?;
            let 半 = 数(&args[5], "弧到", "半径")?;
            if 半 < 0.0 {
                return Err(err("值错误", format!("「弧到」的半径不能是负数，现在是 {半}")));
            }
            调("弧到", &[
                Val::Float(数(&args[0], "弧到", "路径")?),
                Val::Float(数(&args[1], "弧到", "x1")?),
                Val::Float(数(&args[2], "弧到", "y1")?),
                Val::Float(数(&args[3], "弧到", "x2")?),
                Val::Float(数(&args[4], "弧到", "y2")?),
                Val::Float(半),
            ])
        },
        "闭合路径" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need_range("闭合路径", args, 1, 1)?;
            调("闭合路径", &[Val::Float(数(&args[0], "闭合路径", "路径")?)])
        },
        "填充路径" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need_range("填充路径", args, 1, 2)?;
            let 样 = 样式json(args.get(1))?;
            调("填充路径", &[
                Val::Float(数(&args[0], "填充路径", "路径")?),
                Val::Str(样.into()),
            ])
        },
        "描边路径" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need_range("描边路径", args, 1, 2)?;
            let 样 = 样式json(args.get(1))?;
            调("描边路径", &[
                Val::Float(数(&args[0], "描边路径", "路径")?),
                Val::Str(样.into()),
            ])
        },

        // ---- M196：渐变 ----------------------------------------------------
        "线性渐变" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need_range("线性渐变", args, 5, 5)?;
            let 色 = 色们json(&args[4], "线性渐变")?;
            调("线性渐变", &[
                Val::Float(数(&args[0], "线性渐变", "x1")?),
                Val::Float(数(&args[1], "线性渐变", "y1")?),
                Val::Float(数(&args[2], "线性渐变", "x2")?),
                Val::Float(数(&args[3], "线性渐变", "y2")?),
                Val::Str(色.into()),
            ])
        },
        "径向渐变" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need_range("径向渐变", args, 5, 5)?;
            let 内 = 数(&args[2], "径向渐变", "内半径")?;
            let 外 = 数(&args[3], "径向渐变", "外半径")?;
            if 内 < 0.0 || 外 <= 0.0 || 内 > 外 {
                return Err(err(
                    "值错误",
                    format!("「径向渐变」要 0 ≤ 内半径 ≤ 外半径，现在是 {内} / {外}"),
                ));
            }
            let 色 = 色们json(&args[4], "径向渐变")?;
            调("径向渐变", &[
                Val::Float(数(&args[0], "径向渐变", "x")?),
                Val::Float(数(&args[1], "径向渐变", "y")?),
                Val::Float(内),
                Val::Float(外),
                Val::Str(色.into()),
            ])
        },

        // ---- M196：混合 ----------------------------------------------------
        "设混合" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need_range("设混合", args, 1, 1)?;
            let 名 = 文本(&args[0], "设混合", "模式")?;
            // 中文名在 Rust 侧就翻译好（shim 只认规范里的那几个英文值）
            let 值 = match 名.as_str() {
                "正常" => "source-over",
                "叠加" => "lighter",
                "相乘" => "multiply",
                "变亮" => "screen",
                "变暗" => "darken",
                other => {
                    return Err(err_with_hint(
                        "值错误",
                        format!("「设混合」不认识的模式「{other}」"),
                        "能用的是：正常 / 叠加 / 相乘 / 变亮 / 变暗".into(),
                    ))
                }
            };
            调("设混合", &[Val::Str(值.into())])
        },
        "设透明度" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need_range("设透明度", args, 1, 1)?;
            let 值 = 数(&args[0], "设透明度", "值")?;
            if !(0.0..=1.0).contains(&值) {
                return Err(err(
                    "值错误",
                    format!("「设透明度」要在 0–1 之间，现在是 {值}"),
                ));
            }
            调("设透明度", &[Val::Float(值)])
        },
        // ---- M207：虚线 / 圆角 / 九宫格 / 纹理池 / 批量 / 截图 --------------
        "虚线" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need_range("虚线", args, 0, 1)?;
            let 段 = match args.first() {
                None | Some(Val::None_) => "[]".to_string(),
                Some(v) => 数列json(v, "虚线", "段们")?,
            };
            调("虚线", &[Val::Str(段.into())])
        },
        "圆角矩形" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need_range("圆角矩形", args, 5, 6)?;
            let 半 = 数(&args[4], "圆角矩形", "圆角")?;
            if 半 < 0.0 {
                return Err(err("值错误", format!("「圆角矩形」的圆角不能是负数，现在是 {半}")));
            }
            let 样 = 样式json(args.get(5))?;
            调("圆角矩形", &[
                Val::Float(数(&args[0], "圆角矩形", "x")?),
                Val::Float(数(&args[1], "圆角矩形", "y")?),
                Val::Float(数(&args[2], "圆角矩形", "宽")?),
                Val::Float(数(&args[3], "圆角矩形", "高")?),
                Val::Float(半),
                Val::Str(样.into()),
            ])
        },
        "九宫格" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need_range("九宫格", args, 6, 7)?;
            let 边 = 数(&args[5], "九宫格", "边");
            let 边 = match 边 {
                Ok(v) if v <= 0.0 => {
                    return Err(err("值错误", format!("「九宫格」的边要大于 0，现在是 {v}")));
                }
                Ok(v) => v,
                Err(e) => return Err(e),
            };
            let 样 = 选项json(args.get(6))?;
            调("九宫格", &[
                Val::Float(数(&args[0], "九宫格", "图")?),
                Val::Float(数(&args[1], "九宫格", "x")?),
                Val::Float(数(&args[2], "九宫格", "y")?),
                Val::Float(数(&args[3], "九宫格", "宽")?),
                Val::Float(数(&args[4], "九宫格", "高")?),
                Val::Float(边),
                Val::Str(样.into()),
            ])
        },
        "借画布" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need_range("借画布", args, 2, 2)?;
            let 宽 = 数(&args[0], "借画布", "宽")?;
            let 高 = 数(&args[1], "借画布", "高")?;
            if 宽 < 1.0 || 高 < 1.0 {
                return Err(err("值错误", format!("「借画布」的宽和高要大于 0，现在是 {宽} × {高}")));
            }
            if 宽 > 8192.0 || 高 > 8192.0 {
                return Err(err("值错误", format!("「借画布」最大 8192 × 8192，现在是 {宽} × {高}")));
            }
            调("借画布", &[Val::Float(宽), Val::Float(高)])
        },
        "还画布" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need_range("还画布", args, 1, 1)?;
            调("还画布", &[Val::Float(数(&args[0], "还画布", "画布")?)])
        },
        "池信息" => |_a: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            调("池信息", &[])
        },
        "批量" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need_range("批量", args, 1, 1)?;
            let 图元 = 图元们json(&args[0])?;
            调("批量", &[Val::Str(图元.into())])
        },
        "截图" => |_a: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            要画布()?;
            // 让宿主把**当前目标画布**的像素整块给我（base64 的 RGBA），
            // 再由这里的 `pngenc` 编成 PNG（M341 起 IDAT 真 deflate）—— 编码器在我们手里，判据才能逐字节验。
            let r = host_call("像素块", &[])?;
            let d = 字典(&r, "截图", "结果")?;
            let 宽 = 取数(&d, "宽", "截图")?;
            let 高 = 取数(&d, "高", "截图")?;
            let 数据 = d
                .iter()
                .find(|(k, _)| k == "数据")
                .map(|(_, v)| v.clone())
                .ok_or_else(|| err("运行期错误", "宿主没有返回像素数据"))?;
            let b64 = 文本(&数据, "截图", "数据")?;
            let 像素 = crate::stdlib::encode::b64_decode_pub(&b64)
                .map_err(|e| err("运行期错误", format!("截图数据坏了：{}", e.message)))?;
            let png = crate::pngenc::编码_rgba(宽 as u32, 高 as u32, &像素).ok_or_else(|| {
                err(
                    "运行期错误",
                    format!(
                        "截图的像素数不对（{宽}×{高} 应当是 {} 字节，实际 {}）",
                        宽 as usize * 高 as usize * 4,
                        像素.len()
                    ),
                )
            })?;
            Ok(Val::Bytes(std::rc::Rc::new(png)))
        },
        // ---- M208：帧耗时直方图（卡顿能定位）---------------------------------
        //
        // 帧统计(卡顿阈值 = 33.4) → {帧数, 平均, 最小, 最大, p95, 卡顿, 阈值, 桶们}
        //
        // 数据来自 **rAF 时间戳的差**（不是 Rust 取的时钟）：wasm 上没有可靠的
        // 高精度时钟，而 `jishi_frame(ts)` 本来就拿到了「这一帧什么时候开始」。
        // 只留最近 240 帧（≈4 秒 60fps）—— 卡顿问的是「现在」。
        "帧统计" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need_range("帧统计", args, 0, 1)?;
            let 阈 = match args.first() {
                None | Some(Val::None_) => 33.4,
                Some(v) => 数(v, "帧统计", "卡顿阈值")?,
            };
            if !(阈 > 0.0) {
                return Err(err("值错误", format!("「帧统计」的卡顿阈值要大于 0，现在是 {阈}")));
            }
            // M306：**空样本给零值，不抛错**。
            // 原来空样本报错 —— 而在 `每帧` 第一帧读它（dt=0 不记样本）就会把
            // 整条帧循环终止掉（两个真实项目都踩过：按 F 开帧况那一帧整个游戏停住）。
            // 没跑过帧循环时也给零值（「没有样本」比「函数不存在」准确，口径同 帧错误）。
            let st = crate::frame::帧统计(阈).unwrap_or_else(|| {
                let mut 桶们: Vec<(f64, f64, usize)> = Vec::new();
                let mut 下 = 0.0;
                for 上 in [8.0, 16.0, 33.0, 50.0, 100.0] {
                    桶们.push((下, 上, 0));
                    下 = 上;
                }
                桶们.push((下, f64::INFINITY, 0));
                crate::frame::帧统计 {
                    帧数: 0,
                    平均: 0.0,
                    最小: 0.0,
                    最大: 0.0,
                    p95: 0.0,
                    卡顿: 0,
                    桶们,
                }
            });
            let 桶们 = crate::list_new(
                st.桶们
                    .iter()
                    .map(|(起, 止, 数)| {
                        crate::dict_new(vec![
                            (Val::Str("起".into()), Val::Float(*起)),
                            (Val::Str("止".into()), Val::Float(*止)),
                            (Val::Str("数".into()), Val::Int(crate::jint::JInt::new(*数 as i128))),
                        ])
                    })
                    .collect(),
            );
            Ok(crate::dict_new(vec![
                (Val::Str("帧数".into()), Val::Int(crate::jint::JInt::new(st.帧数 as i128))),
                (Val::Str("平均".into()), Val::Float(st.平均)),
                (Val::Str("最小".into()), Val::Float(st.最小)),
                (Val::Str("最大".into()), Val::Float(st.最大)),
                (Val::Str("p95".into()), Val::Float(st.p95)),
                (Val::Str("卡顿".into()), Val::Int(crate::jint::JInt::new(st.卡顿 as i128))),
                (Val::Str("阈值".into()), Val::Float(阈)),
                (Val::Str("桶们".into()), 桶们),
            ]))
        },
        "清帧统计" => |_a: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            crate::frame::清帧耗时();
            Ok(Val::None_)
        },
        // M224：`图形.帧错误()` —— 帧循环最后一次错误（JSON 文本）；没出过错给空串。
        //
        // 用户实测要的：页面模式下帧循环出错只进 `console.error`，桌面窗口里
        // **看不见**（黑屏、无从下手）。现在调一次就能拿到完整错误（含行列）。
        "帧错误" => |a: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need("帧错误", a, 0)?;
            #[cfg(target_arch = "wasm32")]
            {
                return Ok(Val::Str(
                    crate::frame::取最后错误().unwrap_or_default().into(),
                ));
            }
            #[cfg(not(target_arch = "wasm32"))]
            {
                // 命令行没有帧循环 —— 有的帧错误在桌面窗口里出（那边是 wasm），
                // 所以这里给空串而不是报错（「没有错误」比「函数不存在」准确）。
                Ok(Val::Str("".into()))
            }
        },
        "停" => |_a: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            要画布()?;
            let 有 = frame::有();
            frame::清();
            通知宿主("停帧");
            Ok(Val::Bool(有))
        },
    }
}

/// `画子图` 的参数太多，单独拼（`table!` 里塞 10 个 `Val::Float(...)` 读不下去）。
fn 尺(句: f64, 数们: &[f64], 选: &str) -> Result<Val, JishiError> {
    let mut a: Vec<Val> = Vec::with_capacity(10);
    a.push(Val::Float(句));
    for n in 数们 {
        a.push(Val::Float(*n));
    }
    a.push(Val::Str(选.to_string().into()));
    host_call("画子图", &a)
}

/// 没准备过画布就先准备一块（`宽度` / `高度` 用）。
fn 画布尺寸() -> Result<(f64, f64), JishiError> {
    if let Some(wh) = frame::画布尺寸() {
        return Ok(wh);
    }
    let r = host_call("准备", &[Val::Str("[null,null,null]".into())])?;
    let d = 字典(&r, "准备", "结果")?;
    let w = 取数(&d, "宽", "准备")?;
    let h = 取数(&d, "高", "准备")?;
    frame::记画布(w, h);
    Ok((w, h))
}

// ---------------------------------------------------------------------------
// 碰撞：两种形状（矩形 / 圆）两两组合
// ---------------------------------------------------------------------------
//
// 为什么不问宿主：这是**纯算术**，过一趟 JSON 只是白花钱（一帧可能判定几十次）。
// 而且放在 Rust 里意味着判据能在 Node 里**精确**验它，不依赖 canvas 实现。

/// 两个形状有没有交叠。矩形 × 矩形 / 圆 × 圆 / 矩形 × 圆。
fn 有交叠(a: &形状, b: &形状) -> bool {
    match (a.圆, b.圆) {
        (false, false) => {
            // 轴对齐矩形：两条轴的投影都重叠才算（贴着边算碰到 —— 与「格子游戏」的直觉一致）
            a.x <= b.x + b.w && b.x <= a.x + a.w && a.y <= b.y + b.h && b.y <= a.y + a.h
        }
        (true, true) => {
            let (ax, ay) = a.中心();
            let (bx, by) = b.中心();
            let r = a.w + b.w;
            (ax - bx).powi(2) + (ay - by).powi(2) <= r * r
        }
        _ => {
            // 一个圆一个矩形：把圆心「夹」到矩形里最近的点，比距离
            let (圆, 矩) = if a.圆 { (a, b) } else { (b, a) };
            let (cx, cy) = (圆.x, 圆.y);
            let 近x = cx.max(矩.x).min(矩.x + 矩.w);
            let 近y = cy.max(矩.y).min(矩.y + 矩.h);
            (cx - 近x).powi(2) + (cy - 近y).powi(2) <= 圆.w * 圆.w
        }
    }
}
