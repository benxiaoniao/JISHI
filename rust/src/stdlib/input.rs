//! 基石标准库：输入映射、手柄与触摸手势（M208 + M307）。
//!
//! ## 为什么要有「动作」这一层
//!
//! 没有它，游戏里到处都是 `如果 图形.按着("a") 或 图形.按着("ArrowLeft") …`，
//! 想加个手柄或改个键就得满篇改；而且「这一帧按过」这种边沿语义在
//! `或` 里会**多消费**（`按过("a") 或 按过("b")` 两个都被清掉）。
//!
//! 有了 `操控`：
//!
//! ```jishi
//! 操控.绑定("左", ["a", "ArrowLeft"])
//! 操控.绑定("右", ["d", "ArrowRight"])
//! 如果 操控.按下("左")： …
//! 令 方向 = 操控.轴("左", "右")     # -1 / 0 / 1
//! ```
//!
//! ## 🔴 为什么不叫「输入」
//!
//! `输入()` 是**内建函数**（从命令行读一行）。同名模块一导入就会打一句
//! 「内建 `输入(...)` 会被模块「输入」遮蔽」—— 每个游戏文件都刷一行提示，
//! 而那句提示对写游戏的人毫无用处。所以模块叫 `操控`（键位 / 手柄的「操控」），
//! 函数名照旧（`绑定` / `按下` / `按过` / `轴` / `手柄`）。
//! 📌 路线图里写的 `输入.绑定` 在实现时改成了 `操控.绑定`，理由就是这条。
//!
//! ## 边界：**只在页面 / 窗口 / 小游戏里有**
//!
//! | 操作 | 网页 / 窗口 / 小游戏 | 命令行 |
//! |---|---|---|
//! | `绑定` / `解绑` / `绑定表` / `区域` / `当按下` | ✅ | ✅（**纯登记**） |
//! | `按下` / `按过` / `轴` / `手柄` / `触摸点` / `手势(名)` | ✅ 真读设备 | ❌ 报**同一句**平台错 |
//! | `手势(名, 选项, …)` | ✅ | ✅（纯登记） |
//! | `震动` / `文本输入` | ✅ | ✅（能力缺：震动 = 假、文本输入 = 直接取消） |
//!
//! 与 `图形` / `声音` 同一条边界：不假装「按键永远是松开」——那会让同一段
//! 游戏代码在两个宿主上行为不同，而且**看不出是平台的问题**。
//!
//! ## 键名口径
//!
//! 与 `图形.按着` **完全同一套**（就是浏览器的 `KeyboardEvent.key`）：
//! `"a"` / `"空格"` / `"ArrowLeft"` / `"Enter"` / `"Escape"`，数字键 `"1"`。
//! 单个字符不分大小写（`图形` 侧统一转小写）；功能键按原名写。
//!
//! 📌 绑定表存在 **Rust 侧**（不是 shim）：它是纯逻辑，改了立刻生效，
//! 也方便 `绑定表()` 原样读回来。shim 那边只负责「某个键现在按着吗」。
//!
//! ## M307：触摸状态机也住在 Rust 侧
//!
//! wasm 胶水只做两件事：① 把鼠标 / 触摸事件的**屏幕点换算成设计坐标**、带时间戳
//! 塞进事件队列；② `操控事件` 操作把队列交回 Rust。命中测试、滑动方向、
//! 长按 / 重复计时、多指编号全在这里（不用 JS / Rust 两套实现，也不会分叉）。
//!
//! - `区域(名, 矩形)`：命中区同时是**动作名**（后登记的压在上面），
//!   按到它就等于按下了这个动作 —— `按过 / 按下 / 轴` 都直接认，不必伪造按键事件。
//! - `手势(名, 选项, 回调?)`：整屏（或非区域处）按下后，滑过 `阈值` 给出方向；
//!   `长按` 毫秒触发一次「长按」；`重复` 毫秒按 `长按` 之后周期性再发一次边沿（连走）。
//!   `动作` 选项把方向映射到动作名（默认 上/下/左/右 各自同名）。
//! - **同帧 down+up 也留下「按过」边沿**：边沿是独立队列，抬手不删它（判据钉着）。

use std::cell::RefCell;
use std::collections::HashMap;

use crate::{err, err_with_hint, BuiltinHost, JishiError, Val};

use super::browser::host_call;
use super::{as_text, need, need_range, table, R};

/// 平台错。**三个宿主各写一份，必须逐字相同**（判据盯着）。
pub(crate) const 无输入: &str =
    "这个平台没有键盘 / 手柄：「操控」模块只在网页 / 窗口里有（命令行和 Node 上没有输入设备）。";

/// M307 触摸接口的平台错（只在原生命令行出现；wasm 上永远可读）。
pub(crate) const 无触摸: &str =
    "这个平台没有触摸屏：「操控」的触摸接口只在页面 / 窗口 / 小游戏里有（命令行上没有触摸设备）。";

fn 要输入() -> Result<(), JishiError> {
    #[cfg(target_arch = "wasm32")]
    {
        Ok(())
    }
    #[cfg(not(target_arch = "wasm32"))]
    {
        Err(err("运行期错误", 无输入))
    }
}

fn 要触摸() -> Result<(), JishiError> {
    #[cfg(target_arch = "wasm32")]
    {
        Ok(())
    }
    #[cfg(not(target_arch = "wasm32"))]
    {
        Err(err("运行期错误", 无触摸))
    }
}

thread_local! {
    /// 动作 → 键名们。**按登记顺序**保留（`绑定表()` 读回来的顺序才稳定）。
    ///
    /// 用 `Vec` 而不是 `HashMap`：一个游戏的动作数是个位数，顺序稳定比查找
    /// 快慢重要得多（`绑定表()` 的输出要能对拍）。
    static 绑定表: RefCell<Vec<(String, Vec<String>)>> = const { RefCell::new(Vec::new()) };
}

// ---------------------------------------------------------------------------
// M307：触摸 / 区域 / 手势状态
// ---------------------------------------------------------------------------

/// 方向下标：0 上 / 1 下 / 2 左 / 3 右。
const 方向名: [&str; 4] = ["上", "下", "左", "右"];

/// 命中区形状（设计坐标）。
#[derive(Clone)]
enum 形 {
    矩形 { x: f64, y: f64, 宽: f64, 高: f64 },
    圆 { x: f64, y: f64, 半径: f64 },
}

impl 形 {
    fn 含(&self, x: f64, y: f64) -> bool {
        match self {
            形::矩形 { x: rx, y: ry, 宽, 高 } => {
                x >= *rx && x <= *rx + *宽 && y >= *ry && y <= *ry + *高
            }
            形::圆 { x: cx, y: cy, 半径 } => {
                let dx = x - *cx;
                let dy = y - *cy;
                dx * dx + dy * dy <= 半径 * 半径
            }
        }
    }
}

#[derive(Clone)]
struct 区域项 {
    名: String,
    形: 形,
}

#[derive(Clone)]
struct 手势项 {
    名: String,
    阈值: f64,
    长按: f64,
    重复: f64,
    动作: [String; 4],
    回调: Option<Val>,
}

#[derive(Clone)]
struct 手势进行 {
    名: String,
    起x: f64,
    起y: f64,
    已滑: bool,
    方向: usize,
    按下时刻: f64,
    方向时刻: f64,
    下次重复: f64,
    长按已发: bool,
}

#[derive(Clone)]
struct 触点 {
    编号: i64,
    x: f64,
    y: f64,
    区域: Option<String>,
    手势们: Vec<手势进行>,
}

#[derive(Clone)]
struct 边沿项 {
    名: String,
    编号: i64,
    x: f64,
    y: f64,
}

#[derive(Clone)]
struct 点记录 {
    编号: i64,
    x: f64,
    y: f64,
    状态: &'static str,
}

#[derive(Default)]
struct 触态 {
    区域表: Vec<区域项>,
    手势表: Vec<手势项>,
    当按下表: Vec<(String, Val)>,
    触点们: Vec<触点>,
    历史: Vec<点记录>,
    边沿: Vec<边沿项>,
    现在: f64,
    同步中: bool,
}

thread_local! {
    static 触态: RefCell<触态> = RefCell::new(触态::default());
}

/// 每跑一次源码重置（wasm `jishi_run` 开头调，与 `host::重置` 同一个时机）。
pub fn 重置() {
    // ⚠️ 绑定表**不清**（M208 起 wasm 的行为：同一实例里分几段跑源码时绑定要留着，
    //    判据 `test_wasm_按键与边沿` 钉着）；只清 M307 的触摸登记与触点状态。
    触态.with(|t| *t.borrow_mut() = 触态::default());
}

fn 取数(v: &Val) -> Option<f64> {
    match v {
        Val::Int(i) => Some(i.get() as f64),
        Val::Float(f) => Some(*f),
        _ => None,
    }
}

fn 取文(v: &Val) -> Option<String> {
    match v {
        Val::Str(s) => Some(s.to_string()),
        _ => None,
    }
}

fn 是函数(v: &Val) -> bool {
    matches!(
        v,
        Val::Func(_) | Val::WalkFn(_) | Val::Builtin(_) | Val::UserMethod { .. } | Val::BoundMethod(_)
    )
}

fn 数值(v: &Val, 谁: &str, 键: &str) -> Result<f64, JishiError> {
    match 取数(v) {
        Some(x) => Ok(x),
        None => Err(err(
            "类型错误",
            format!("{谁}的「{键}」要数字，给的是{}", crate::type_label(v)),
        )),
    }
}

fn 非负数(v: &Val, 谁: &str, 键: &str) -> Result<f64, JishiError> {
    let x = 数值(v, 谁, 键)?;
    if x < 0.0 {
        return Err(err(
            "值错误",
            format!("{谁}的「{键}」不能是负数，现在是 {}", crate::display(v)),
        ));
    }
    Ok(x)
}

fn 非空文本(v: &Val, 谁: &str, 落: &str) -> Result<String, JishiError> {
    let s = match v {
        Val::Str(s) => s.to_string(),
        other => {
            let 名类 = match 落 {
                "区域名" => "区域名",
                "手势名" => "手势名",
                _ => "动作名",
            };
            let 例 = match 落 {
                "区域名" => "确认",
                "手势名" => "滑动",
                _ => "确认",
            };
            return Err(err(
                "类型错误",
                format!(
                    "{谁}的{名类}要文本（例如 \"{例}\"），给的是{}",
                    crate::type_label(other)
                ),
            ));
        }
    };
    if s.trim().is_empty() {
        let 名类 = match 落 {
            "区域名" => "区域名",
            "手势名" => "手势名",
            _ => "动作名",
        };
        return Err(err("值错误", format!("{谁}的{名类}不能是空文本")));
    }
    Ok(s)
}

fn 解析矩形(v: &Val, 谁: &str) -> Result<形, JishiError> {
    let Val::Dict(d) = v else {
        return Err(err(
            "类型错误",
            format!(
                "{谁}的矩形要字典（例如 {{\"x\": 0, \"y\": 0, \"宽\": 100, \"高\": 40}}），给的是{}",
                crate::type_label(v)
            ),
        ));
    };
    let b = d.borrow();
    let 取 = |k: &str| crate::dict_get(&b, &Val::Str(k.into()));
    let (Some(vx), Some(vy)) = (取("x"), 取("y")) else {
        let 缺 = if 取("x").is_none() { "x" } else { "y" };
        return Err(err("值错误", format!("{谁}的矩形缺少「{缺}」")));
    };
    let x = 数值(&vx, 谁, "x")?;
    let y = 数值(&vy, 谁, "y")?;
    if let Some(vr) = 取("半径") {
        let r = 非负数(&vr, 谁, "半径")?;
        return Ok(形::圆 { x, y, 半径: r });
    }
    let (Some(vw), Some(vh)) = (取("宽"), 取("高")) else {
        return Err(err(
            "值错误",
            format!("{谁}的矩形要有「宽」「高」（矩形）或「半径」（圆）"),
        ));
    };
    let 宽 = 非负数(&vw, 谁, "宽")?;
    let 高 = 非负数(&vh, 谁, "高")?;
    Ok(形::矩形 { x, y, 宽, 高 })
}

struct 配 {
    阈值: f64,
    长按: f64,
    重复: f64,
    动作: [String; 4],
}

fn 解析手势选项(v: &Val) -> Result<配, JishiError> {
    let mut 配 = 配 {
        阈值: 14.0,
        长按: 0.0,
        重复: 0.0,
        动作: [
            "上".to_string(),
            "下".to_string(),
            "左".to_string(),
            "右".to_string(),
        ],
    };
    if matches!(v, Val::None_) {
        return Ok(配);
    }
    let Val::Dict(d) = v else {
        return Err(err(
            "类型错误",
            format!(
                "「手势」的选项要字典（例如 {{\"阈值\": 14, \"长按\": 300}}），给的是{}",
                crate::type_label(v)
            ),
        ));
    };
    let 项们 = d.borrow().to_items();
    for (k, val) in 项们 {
        match as_text(&k).as_str() {
            "阈值" => 配.阈值 = 非负数(&val, "「手势」", "阈值")?,
            "长按" => 配.长按 = 非负数(&val, "「手势」", "长按")?,
            "重复" => 配.重复 = 非负数(&val, "「手势」", "重复")?,
            "动作" => {
                let Val::Dict(ad) = &val else {
                    return Err(err(
                        "类型错误",
                        format!(
                            "「手势」的「动作」要字典（例如 {{\"上\": \"上\"}}），给的是{}",
                            crate::type_label(&val)
                        ),
                    ));
                };
                for (dk, dv) in ad.borrow().to_items() {
                    let dd = as_text(&dk);
                    let idx = match dd.as_str() {
                        "上" => 0,
                        "下" => 1,
                        "左" => 2,
                        "右" => 3,
                        _ => {
                            return Err(err(
                                "值错误",
                                format!("「手势」的「动作」里没有「{dd}」这个方向（只有：上 / 下 / 左 / 右）"),
                            ))
                        }
                    };
                    let Val::Str(s) = &dv else {
                        return Err(err(
                            "类型错误",
                            format!(
                                "「手势」的「动作.{dd}」要文本（动作名），给的是{}",
                                crate::type_label(&dv)
                            ),
                        ));
                    };
                    if s.trim().is_empty() {
                        return Err(err(
                            "值错误",
                            format!("「手势」的「动作.{dd}」不能是空文本"),
                        ));
                    }
                    配.动作[idx] = s.to_string();
                }
            }
            other => {
                return Err(err_with_hint(
                    "值错误",
                    format!("「手势」的选项里没有「{other}」这一项"),
                    "能用的是：阈值 / 长按 / 重复 / 动作".into(),
                ))
            }
        }
    }
    Ok(配)
}

fn 解析文本选项(v: &Val) -> Result<(String, String, i64), JishiError> {
    let Val::Dict(d) = v else {
        return Err(err(
            "类型错误",
            format!(
                "「文本输入」的选项要字典（例如 {{\"提示\": \"输入名字\", \"默认\": \"\", \"最多\": 10}}），给的是{}",
                crate::type_label(v)
            ),
        ));
    };
    let mut 提示 = String::new();
    let mut 默认 = String::new();
    let mut 最多: i64 = 0;
    for (k, val) in d.borrow().to_items() {
        let kk = as_text(&k);
        match kk.as_str() {
            "提示" | "默认" => {
                let Val::Str(s) = &val else {
                    return Err(err(
                        "类型错误",
                        format!("「文本输入」的「{kk}」要文本，给的是{}", crate::type_label(&val)),
                    ));
                };
                if kk == "提示" {
                    提示 = s.to_string();
                } else {
                    默认 = s.to_string();
                }
            }
            "最多" => {
                let Val::Int(i) = &val else {
                    return Err(err(
                        "类型错误",
                        format!("「文本输入」的「最多」要整数，给的是{}", crate::type_label(&val)),
                    ));
                };
                let n = i.get();
                if n < 0 {
                    return Err(err(
                        "值错误",
                        format!("「文本输入」的「最多」不能是负数，现在是 {}", crate::display(&val)),
                    ));
                }
                最多 = n as i64;
            }
            other => {
                return Err(err_with_hint(
                    "值错误",
                    format!("「文本输入」的选项里没有「{other}」这一项"),
                    "能用的是：提示 / 默认 / 最多".into(),
                ))
            }
        }
    }
    Ok((提示, 默认, 最多))
}

fn 文本结果(完成: bool, 取消: bool, 文本: &str) -> Val {
    crate::dict_new(vec![
        (Val::Str("完成".into()), Val::Bool(完成)),
        (Val::Str("取消".into()), Val::Bool(取消)),
        (Val::Str("文本".into()), Val::Str(文本.into())),
    ])
}

fn 事件字典(
    名: &str,
    阶段: &str,
    方向: &str,
    编号: i64,
    x: f64,
    y: f64,
    起x: f64,
    起y: f64,
) -> Val {
    crate::dict_new(vec![
        (Val::Str("名".into()), Val::Str(名.into())),
        (Val::Str("阶段".into()), Val::Str(阶段.into())),
        (Val::Str("方向".into()), Val::Str(方向.into())),
        (Val::Str("编号".into()), Val::Int(crate::jint::JInt::new(编号 as i128))),
        (Val::Str("x".into()), Val::Float(x)),
        (Val::Str("y".into()), Val::Float(y)),
        (Val::Str("起x".into()), Val::Float(起x)),
        (Val::Str("起y".into()), Val::Float(起y)),
    ])
}

fn 按下字典(名: &str, 编号: i64, x: f64, y: f64) -> Val {
    crate::dict_new(vec![
        (Val::Str("名".into()), Val::Str(名.into())),
        (Val::Str("编号".into()), Val::Int(crate::jint::JInt::new(编号 as i128))),
        (Val::Str("x".into()), Val::Float(x)),
        (Val::Str("y".into()), Val::Float(y)),
    ])
}

fn 方向索引(dx: f64, dy: f64) -> usize {
    if dx.abs() >= dy.abs() {
        if dx > 0.0 {
            3
        } else {
            2
        }
    } else if dy > 0.0 {
        1
    } else {
        0
    }
}

fn 手势配<'a>(s: &'a 触态, 名: &str) -> Option<&'a 手势项> {
    s.手势表.iter().find(|g| g.名 == 名)
}

fn 处理事件(s: &mut 触态, ev: &Val, 待调: &mut Vec<(Val, Val)>) {
    let Val::Dict(d) = ev else { return };
    let (类, 编号, x, y, 时) = {
        let b = d.borrow();
        let 取 = |k: &str| crate::dict_get(&b, &Val::Str(k.into()));
        let 类 = 取("类").and_then(|v| 取文(&v)).unwrap_or_default();
        let 编号 = match 取("编号") {
            Some(Val::Int(i)) => i.get() as i64,
            Some(Val::Float(f)) => f as i64,
            _ => 0,
        };
        let x = 取("x").and_then(|v| 取数(&v)).unwrap_or(0.0);
        let y = 取("y").and_then(|v| 取数(&v)).unwrap_or(0.0);
        let 时 = 取("时").and_then(|v| 取数(&v)).unwrap_or(0.0);
        (类, 编号, x, y, 时)
    };
    if 时 > s.现在 {
        s.现在 = 时;
    }
    match 类.as_str() {
        "start" => {
            s.触点们.retain(|p| p.编号 != 编号);
            let 命中 = s
                .区域表
                .iter()
                .rev()
                .find(|r| r.形.含(x, y))
                .map(|r| r.名.clone());
            if let Some(名) = 命中 {
                s.触点们.push(触点 {
                    编号,
                    x,
                    y,
                    区域: Some(名.clone()),
                    手势们: Vec::new(),
                });
                s.历史.push(点记录 { 编号, x, y, 状态: "按下" });
                s.边沿.push(边沿项 {
                    名: 名.clone(),
                    编号,
                    x,
                    y,
                });
                if let Some((_, cb)) = s.当按下表.iter().find(|(k, _)| *k == 名) {
                    待调.push((cb.clone(), 按下字典(&名, 编号, x, y)));
                }
            } else {
                let mut gs = Vec::new();
                for g in &s.手势表 {
                    gs.push(手势进行 {
                        名: g.名.clone(),
                        起x: x,
                        起y: y,
                        已滑: false,
                        方向: 0,
                        按下时刻: 时,
                        方向时刻: 时,
                        下次重复: 时,
                        长按已发: false,
                    });
                }
                s.触点们.push(触点 {
                    编号,
                    x,
                    y,
                    区域: None,
                    手势们: gs,
                });
                s.历史.push(点记录 { 编号, x, y, 状态: "按下" });
            }
        }
        "move" => {
            s.历史.push(点记录 { 编号, x, y, 状态: "移动" });
            let Some(idx) = s.触点们.iter().position(|p| p.编号 == 编号) else {
                return;
            };
            s.触点们[idx].x = x;
            s.触点们[idx].y = y;
            if s.触点们[idx].区域.is_some() {
                return;
            }
            let mut gs = s.触点们[idx].手势们.clone();
            let mut 出边: Vec<边沿项> = Vec::new();
            let mut 局部: Vec<(Val, Val)> = Vec::new();
            for h in gs.iter_mut() {
                let Some(cfg) = 手势配(s, &h.名) else { continue };
                let dx = x - h.起x;
                let dy = y - h.起y;
                if !h.已滑 {
                    if dx.abs() >= cfg.阈值 || dy.abs() >= cfg.阈值 {
                        h.已滑 = true;
                        h.方向 = 方向索引(dx, dy);
                        h.方向时刻 = 时;
                        h.下次重复 = 时 + if cfg.长按 > 0.0 { cfg.长按 } else { cfg.重复 };
                        let 方向 = 方向名[h.方向];
                        出边.push(边沿项 {
                            名: cfg.动作[h.方向].clone(),
                            编号,
                            x,
                            y,
                        });
                        if let Some(cb) = &cfg.回调 {
                            局部.push((
                                cb.clone(),
                                事件字典(&h.名, "滑动", 方向, 编号, x, y, h.起x, h.起y),
                            ));
                        }
                    }
                } else {
                    let d = 方向索引(dx, dy);
                    if d != h.方向 {
                        h.方向 = d;
                        h.方向时刻 = 时;
                        h.下次重复 = 时 + if cfg.长按 > 0.0 { cfg.长按 } else { cfg.重复 };
                        出边.push(边沿项 {
                            名: cfg.动作[d].clone(),
                            编号,
                            x,
                            y,
                        });
                        if let Some(cb) = &cfg.回调 {
                            局部.push((
                                cb.clone(),
                                事件字典(&h.名, "换向", 方向名[d], 编号, x, y, h.起x, h.起y),
                            ));
                        }
                    }
                }
            }
            s.触点们[idx].手势们 = gs;
            s.边沿.extend(出边);
            待调.extend(局部);
        }
        "end" | "cancel" => {
            let 取消 = 类 == "cancel";
            if 取消 && 编号 < 0 {
                let 旧 = std::mem::take(&mut s.触点们);
                for p in 旧 {
                    let (px, py) = (p.x, p.y);
                    结束触点(s, p, px, py, true, 待调);
                }
                return;
            }
            if let Some(idx) = s.触点们.iter().position(|p| p.编号 == 编号) {
                let p = s.触点们.remove(idx);
                结束触点(s, p, x, y, 取消, 待调);
            } else {
                s.历史.push(点记录 { 编号, x, y, 状态: "抬起" });
            }
        }
        _ => {}
    }
}

fn 结束触点(
    s: &mut 触态,
    p: 触点,
    x: f64,
    y: f64,
    取消: bool,
    待调: &mut Vec<(Val, Val)>,
) {
    s.历史.push(点记录 {
        编号: p.编号,
        x,
        y,
        状态: "抬起",
    });
    for h in &p.手势们 {
        let Some(cfg) = 手势配(s, &h.名) else { continue };
        let Some(cb) = &cfg.回调 else { continue };
        let 事 = if !h.已滑 {
            if 取消 {
                事件字典(&h.名, "取消", "", p.编号, x, y, h.起x, h.起y)
            } else if h.长按已发 {
                continue;
            } else {
                事件字典(&h.名, "轻点", "", p.编号, x, y, h.起x, h.起y)
            }
        } else {
            let 阶段 = if 取消 { "取消" } else { "结束" };
            事件字典(&h.名, 阶段, 方向名[h.方向], p.编号, x, y, h.起x, h.起y)
        };
        待调.push((cb.clone(), 事));
    }
}

fn 推进(s: &mut 触态, 待调: &mut Vec<(Val, Val)>) {
    let 现在 = s.现在;
    let mut 出边: Vec<边沿项> = Vec::new();
    for p in s.触点们.iter_mut() {
        if p.区域.is_some() {
            continue;
        }
        for h in p.手势们.iter_mut() {
            let Some(cfg) = s.手势表.iter().find(|g| g.名 == h.名) else {
                continue;
            };
            if !h.已滑 {
                if cfg.长按 > 0.0 && !h.长按已发 && 现在 - h.按下时刻 >= cfg.长按 {
                    h.长按已发 = true;
                    if let Some(cb) = &cfg.回调 {
                        待调.push((
                            cb.clone(),
                            事件字典(&h.名, "长按", "", p.编号, p.x, p.y, h.起x, h.起y),
                        ));
                    }
                }
            } else if cfg.重复 > 0.0 {
                let mut 保护 = 0;
                while 现在 >= h.下次重复 && 保护 < 1000 {
                    保护 += 1;
                    let 方向 = 方向名[h.方向];
                    出边.push(边沿项 {
                        名: cfg.动作[h.方向].clone(),
                        编号: p.编号,
                        x: p.x,
                        y: p.y,
                    });
                    if let Some(cb) = &cfg.回调 {
                        待调.push((
                            cb.clone(),
                            事件字典(&h.名, "重复", 方向, p.编号, p.x, p.y, h.起x, h.起y),
                        ));
                    }
                    h.下次重复 += cfg.重复;
                }
            }
        }
    }
    s.边沿.extend(出边);
}

/// 从宿主拉一次触摸事件并推进状态机（wasm 才有；原生是空操作）。
fn 同步(vm: &mut dyn BuiltinHost) -> Result<(), JishiError> {
    #[cfg(not(target_arch = "wasm32"))]
    {
        let _ = vm;
        Ok(())
    }
    #[cfg(target_arch = "wasm32")]
    {
        let 重入 = 触态.with(|t| {
            let mut s = t.borrow_mut();
            if s.同步中 {
                true
            } else {
                s.同步中 = true;
                false
            }
        });
        if 重入 {
            return Ok(());
        }
        let mut 待调: Vec<(Val, Val)> = Vec::new();
        let mut 事件s: Vec<Val> = Vec::new();
        let mut 现在 = 0.0f64;
        if let Ok(Val::Dict(d)) = host_call("操控事件", &[]) {
            let b = d.borrow();
            if let Some(v) = crate::dict_get(&b, &Val::Str("现在".into())) {
                if let Some(x) = 取数(&v) {
                    现在 = x;
                }
            }
            if let Some(Val::List(items)) = crate::dict_get(&b, &Val::Str("事件".into())) {
                事件s = items.borrow().clone();
            }
        }
        触态.with(|t| {
            let mut s = t.borrow_mut();
            // 宿主给的 `现在` 是权威时钟（镜像从前一帧的大数值回到小数值时也要跟着走 ——
            // 判据用假时钟、先前帧用的是 Date.now()，只取 max 的话计时器会瞬间全到期）
            if 现在 > 0.0 {
                s.现在 = 现在;
            }
            for ev in &事件s {
                处理事件(&mut s, ev, &mut 待调);
            }
            推进(&mut s, &mut 待调);
        });
        let 果 = (|| -> Result<(), JishiError> {
            for (f, arg) in 待调 {
                vm.call_value(f, vec![arg])?;
            }
            Ok(())
        })();
        触态.with(|t| t.borrow_mut().同步中 = false);
        果
    }
}

fn 有触控动作(动: &str) -> bool {
    触态.with(|t| {
        let s = t.borrow();
        s.区域表.iter().any(|r| r.名 == 动)
            || s.手势表.iter().any(|g| g.动作.iter().any(|a| a == 动))
    })
}

fn 触边取(动: &str) -> bool {
    触态.with(|t| {
        let mut s = t.borrow_mut();
        let 有 = s.边沿.iter().any(|e| e.名 == 动);
        s.边沿.retain(|e| e.名 != 动);
        有
    })
}

fn 触按着(动: &str) -> bool {
    触态.with(|t| {
        let s = t.borrow();
        for p in &s.触点们 {
            if let Some(r) = &p.区域 {
                if r == 动 {
                    return true;
                }
            }
            for h in &p.手势们 {
                if h.已滑 {
                    if let Some(cfg) = 手势配(&s, &h.名) {
                        if cfg.动作[h.方向] == 动 {
                            return true;
                        }
                    }
                }
            }
        }
        false
    })
}

fn 查询手势(名: &str) -> Result<Val, JishiError> {
    触态.with(|t| {
        let s = t.borrow();
        if !s.手势表.iter().any(|g| g.名 == 名) {
            return Err(err_with_hint(
                "名称错误",
                format!("「手势」的手势「{名}」还没登记"),
                format!("先写 `操控.手势(\"{名}\", {{…}})` 登记"),
            ));
        }
        for p in s.触点们.iter().rev() {
            for h in &p.手势们 {
                if h.名 == 名 {
                    return Ok(crate::dict_new(vec![
                        (Val::Str("名".into()), Val::Str(名.into())),
                        (Val::Str("按着".into()), Val::Bool(true)),
                        (Val::Str("已滑".into()), Val::Bool(h.已滑)),
                        (
                            Val::Str("方向".into()),
                            Val::Str(if h.已滑 { 方向名[h.方向] } else { "" }.into()),
                        ),
                        (Val::Str("长按".into()), Val::Bool(h.长按已发)),
                        (Val::Str("编号".into()), Val::Int(crate::jint::JInt::new(p.编号 as i128))),
                        (Val::Str("x".into()), Val::Float(p.x)),
                        (Val::Str("y".into()), Val::Float(p.y)),
                    ]));
                }
            }
        }
        Ok(crate::dict_new(vec![
            (Val::Str("名".into()), Val::Str(名.into())),
            (Val::Str("按着".into()), Val::Bool(false)),
            (Val::Str("已滑".into()), Val::Bool(false)),
            (Val::Str("方向".into()), Val::Str("".into())),
            (Val::Str("长按".into()), Val::Bool(false)),
            (Val::Str("编号".into()), Val::Int(crate::jint::JInt::new(0))),
            (Val::Str("x".into()), Val::Float(0.0)),
            (Val::Str("y".into()), Val::Float(0.0)),
        ]))
    })
}

/// 收动作名（非空文本）。
fn 动作(v: &Val, 名: &str) -> Result<String, JishiError> {
    let s = match v {
        Val::Str(s) => s.to_string(),
        other => {
            return Err(err(
                "类型错误",
                format!(
                    "「{名}」的动作名要文本（例如 \"左\"），给的是{}",
                    crate::type_label(other)
                ),
            ))
        }
    };
    if s.trim().is_empty() {
        return Err(err("值错误", format!("「{名}」的动作名不能是空文本")));
    }
    Ok(s)
}

/// 收「键们」：一个文本，或一串文本。
fn 键们(v: &Val, 名: &str) -> Result<Vec<String>, JishiError> {
    let 收一个 = |x: &Val| -> Result<String, JishiError> {
        match x {
            Val::Str(s) => {
                if s.trim().is_empty() {
                    Err(err("值错误", format!("「{名}」的键名不能是空文本")))
                } else {
                    Ok(s.to_string())
                }
            }
            other => Err(err(
                "类型错误",
                format!(
                    "「{名}」的键名要文本（例如 \"a\" / \"空格\" / \"ArrowLeft\"），给的是{}",
                    crate::type_label(other)
                ),
            )),
        }
    };
    match v {
        Val::Str(_) => Ok(vec![收一个(v)?]),
        Val::List(items) => {
            let 表 = items.borrow();
            let mut 出 = Vec::with_capacity(表.len());
            for it in 表.iter() {
                出.push(收一个(it)?);
            }
            Ok(出)
        }
        other => Err(err(
            "类型错误",
            format!(
                "「{名}」的键们要给文本或文本列表（例如 [\"a\", \"ArrowLeft\"]），给的是{}",
                crate::type_label(other)
            ),
        )),
    }
}

/// 有没有哪个键**按着**（任何一个真就算真）。
fn 任按着(键s: &[String]) -> Result<bool, JishiError> {
    let mut 有 = false;
    // ⚠️ **不许短路**：`按着` 没有副作用，看起来短路无所谓，但同一段逻辑
    //    在 `任按过` 里必须全查一遍（那边会清边沿）—— 两处保持一个写法，
    //    以后改一处不会只改半边。
    for k in 键s {
        if crate::truthy(host_call("按着", &[Val::Str(k.as_str().into())])?) {
            有 = true;
        }
    }
    Ok(有)
}

/// 有没有哪个键**这一帧按过**（边沿；查过的键都会被清）。
fn 任按过(键s: &[String]) -> Result<bool, JishiError> {
    let mut 有 = false;
    for k in 键s {
        if crate::truthy(host_call("按过", &[Val::Str(k.as_str().into())])?) {
            有 = true;
        }
    }
    Ok(有)
}

/// 取某动作的键们；没绑定 ⇒ 报一句「先绑定」。
/// M307：若这个动作是触摸区域名 / 手势方向映射到的动作名，没有键绑定也算合法（键们为空）。
fn 键s_of(动: &str, 谁: &str) -> Result<Vec<String>, JishiError> {
    let 找 = 绑定表.with(|t| {
        t.borrow()
            .iter()
            .find(|(k, _)| k == 动)
            .map(|(_, v)| v.clone())
    });
    match 找 {
        Some(v) => Ok(v),
        None if 有触控动作(动) => Ok(Vec::new()),
        None => Err(err_with_hint(
            "名称错误",
            format!("「{谁}」的动作「{动}」还没绑定键"),
            format!("先写 `操控.绑定(\"{动}\", [\"a\"])`（`操控.绑定表()` 能看现在有哪些动作）"),
        )),
    }
}

pub(crate) fn module() -> HashMap<String, Val> {
    table! { "操控";
        // 绑定(动作, 键们)
        "绑定" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need("绑定", args, 2)?;
            let 动 = 动作(&args[0], "绑定")?;
            let ks = 键们(&args[1], "绑定")?;
            // 去重但保序：同一动作写两次 `"a"` 不该变成两次宿主动作
            let mut 清: Vec<String> = Vec::with_capacity(ks.len());
            for k in ks {
                if !清.iter().any(|x| x == &k) {
                    清.push(k);
                }
            }
            let 空 = 清.is_empty();
            绑定表.with(|t| {
                let mut 表 = t.borrow_mut();
                表.retain(|(k, _)| k != &动);
                if !空 {
                    表.push((动.clone(), 清.clone()));
                }
            });
            Ok(Val::Bool(!空))
        },
        // 解绑(动作) —— 没绑过也当成功（幂等）
        "解绑" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need("解绑", args, 1)?;
            let 动 = 动作(&args[0], "解绑")?;
            let 有 = 绑定表.with(|t| {
                let 前 = t.borrow().len();
                t.borrow_mut().retain(|(k, _)| k != &动);
                前 != t.borrow().len()
            });
            Ok(Val::Bool(有))
        },
        "按下" => |args: &[Val], vm: &mut dyn BuiltinHost| -> R {
            need("按下", args, 1)?;
            要输入()?;
            let 动 = 动作(&args[0], "按下")?;
            同步(vm)?;
            let ks = 键s_of(&动, "按下")?;
            let 键 = 任按着(&ks)?;
            Ok(Val::Bool(键 || 触按着(&动)))
        },
        "按过" => |args: &[Val], vm: &mut dyn BuiltinHost| -> R {
            need("按过", args, 1)?;
            要输入()?;
            let 动 = 动作(&args[0], "按过")?;
            同步(vm)?;
            let ks = 键s_of(&动, "按过")?;
            // 键的边沿全都读一遍（不清干净会残留到下一帧）；触摸边沿单独一条队列
            let 键 = 任按过(&ks)?;
            let 触 = 触边取(&动);
            Ok(Val::Bool(键 || 触))
        },
        // 轴(负动作, 正动作) → -1 / 0 / 1
        "轴" => |args: &[Val], vm: &mut dyn BuiltinHost| -> R {
            need("轴", args, 2)?;
            要输入()?;
            let 负 = 动作(&args[0], "轴")?;
            let 正 = 动作(&args[1], "轴")?;
            同步(vm)?;
            let k负 = 键s_of(&负, "轴")?;
            let k正 = 键s_of(&正, "轴")?;
            let a = 任按着(&k负)? || 触按着(&负);
            let b = 任按着(&k正)? || 触按着(&正);
            // 两边都按着 ⇒ 0（不是「都算」，那会让角色原地抖）；与手柄的死区同口径
            Ok(Val::Int(crate::jint::JInt::new(match (a, b) {
                (true, true) => 0,
                (true, false) => -1,
                (false, true) => 1,
                (false, false) => 0,
            })))
        },
        // 绑定表() → {动作: [键们], …}（顺序 = 绑定顺序）
        "绑定表" => |_a: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            let 项 = 绑定表.with(|t| {
                t.borrow()
                    .iter()
                    .map(|(k, v)| {
                        (
                            Val::Str(k.as_str().into()),
                            crate::list_new(
                                v.iter().map(|x| Val::Str(x.as_str().into())).collect(),
                            ),
                        )
                    })
                    .collect::<Vec<_>>()
            });
            Ok(crate::dict_new(项))
        },
        // 手柄(序号 = 0) → {连接, 左x, 左y, 右x, 右y, 按钮们, 按过们}
        "手柄" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need_range("手柄", args, 0, 1)?;
            要输入()?;
            let 号 = match args.first() {
                None | Some(Val::None_) => 0.0,
                Some(v) => match 取数(v) {
                    Some(x) => x,
                    None => {
                        return Err(err(
                            "类型错误",
                            format!("「手柄」的序号要数字，给的是{}", crate::type_label(v)),
                        ))
                    }
                },
            };
            if 号 < 0.0 {
                return Err(err(
                    "值错误",
                    format!("「手柄」的序号不能是负数，现在是 {}", crate::display(&args[0])),
                ));
            }
            // shim 那边读 `navigator.getGamepads()`；**没连手柄也给一个完整的字典**
            // （`连接: 假`），不要返回 `空` —— 那样 `手柄()` 后面每一处都要判空。
            host_call("手柄", &[Val::Float(号)])
        },

        // ---- M307：区域 / 手势 / 当按下 / 触摸点 / 震动 / 文本输入 ----

        // 区域(名, 矩形) —— 登记命中区（`空` = 删掉）
        "区域" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need("区域", args, 2)?;
            let 名 = 非空文本(&args[0], "「区域」", "区域名")?;
            if matches!(args[1], Val::None_) {
                let 有 = 触态.with(|t| {
                    let mut s = t.borrow_mut();
                    let 前 = s.区域表.len();
                    s.区域表.retain(|r| r.名 != 名);
                    前 != s.区域表.len()
                });
                return Ok(Val::Bool(有));
            }
            let 形 = 解析矩形(&args[1], "「区域」")?;
            触态.with(|t| {
                let mut s = t.borrow_mut();
                if let Some(slot) = s.区域表.iter_mut().find(|r| r.名 == 名) {
                    slot.形 = 形;
                } else {
                    s.区域表.push(区域项 { 名: 名.clone(), 形 });
                }
            });
            Ok(Val::Bool(true))
        },

        // 手势(名) 查状态；手势(名, 选项, 回调?) 登记
        "手势" => |args: &[Val], vm: &mut dyn BuiltinHost| -> R {
            need_range("手势", args, 1, 3)?;
            let 名 = 非空文本(&args[0], "「手势」", "手势名")?;
            if args.len() == 1 {
                要触摸()?;
                同步(vm)?;
                return 查询手势(&名);
            }
            let 配 = 解析手势选项(&args[1])?;
            let mut 回调: Option<Val> = None;
            if args.len() >= 3 && !matches!(args[2], Val::None_) {
                if !是函数(&args[2]) {
                    return Err(err(
                        "类型错误",
                        format!("「手势」的回调要函数，给的是{}", crate::type_label(&args[2])),
                    ));
                }
                回调 = Some(args[2].clone());
            }
            let 项 = 手势项 {
                名: 名.clone(),
                阈值: 配.阈值,
                长按: 配.长按,
                重复: 配.重复,
                动作: 配.动作,
                回调,
            };
            触态.with(|t| {
                let mut s = t.borrow_mut();
                if let Some(slot) = s.手势表.iter_mut().find(|g| g.名 == 名) {
                    *slot = 项;
                } else {
                    s.手势表.push(项);
                }
            });
            Ok(Val::Bool(true))
        },

        // 当按下(名, 函数) —— 按下那一帧回调（`空` = 取消登记）
        "当按下" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need("当按下", args, 2)?;
            let 名 = 非空文本(&args[0], "「当按下」", "动作名")?;
            if matches!(args[1], Val::None_) {
                let 有 = 触态.with(|t| {
                    let mut s = t.borrow_mut();
                    let 前 = s.当按下表.len();
                    s.当按下表.retain(|(k, _)| *k != 名);
                    前 != s.当按下表.len()
                });
                return Ok(Val::Bool(有));
            }
            if !是函数(&args[1]) {
                return Err(err(
                    "类型错误",
                    format!("「当按下」的回调要函数，给的是{}", crate::type_label(&args[1])),
                ));
            }
            触态.with(|t| {
                let mut s = t.borrow_mut();
                if let Some(slot) = s.当按下表.iter_mut().find(|(k, _)| *k == 名) {
                    slot.1 = args[1].clone();
                } else {
                    s.当按下表.push((名.clone(), args[1].clone()));
                }
            });
            Ok(Val::Bool(true))
        },

        // 触摸点() —— 自上次调用以来的触点变化
        "触摸点" => |args: &[Val], vm: &mut dyn BuiltinHost| -> R {
            need("触摸点", args, 0)?;
            要触摸()?;
            同步(vm)?;
            let 记录 = 触态.with(|t| std::mem::take(&mut t.borrow_mut().历史));
            let 项: Vec<Val> = 记录
                .into_iter()
                .map(|r| {
                    crate::dict_new(vec![
                        (Val::Str("编号".into()), Val::Int(crate::jint::JInt::new(r.编号 as i128))),
                        (Val::Str("x".into()), Val::Float(r.x)),
                        (Val::Str("y".into()), Val::Float(r.y)),
                        (Val::Str("状态".into()), Val::Str(r.状态.into())),
                    ])
                })
                .collect();
            Ok(crate::list_new(项))
        },

        // 震动(毫秒) —— 能力缺无声返回假
        "震动" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need("震动", args, 1)?;
            let ms = 非负数(&args[0], "「震动」", "毫秒")?;
            #[cfg(target_arch = "wasm32")]
            {
                let r = host_call("震动", &[Val::Float(ms)])?;
                Ok(Val::Bool(crate::truthy(r)))
            }
            #[cfg(not(target_arch = "wasm32"))]
            {
                let _ = ms;
                Ok(Val::Bool(false))
            }
        },

        // 文本输入(选项?) —— 传选项开始 / 不传查结果
        "文本输入" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need_range("文本输入", args, 0, 1)?;
            let 查 = args.is_empty() || matches!(args.first(), Some(Val::None_));
            if 查 {
                #[cfg(target_arch = "wasm32")]
                {
                    let r = host_call("文本输入结果", &[])?;
                    Ok(if matches!(r, Val::None_) { Val::None_ } else { r })
                }
                #[cfg(not(target_arch = "wasm32"))]
                {
                    Ok(Val::None_)
                }
            } else {
                let (提示, 默认, 最多) = 解析文本选项(&args[0])?;
                #[cfg(target_arch = "wasm32")]
                {
                    let payload = format!(
                        "{{\"提示\":\"{}\",\"默认\":\"{}\",\"最多\":{}}}",
                        super::browser::esc(&提示),
                        super::browser::esc(&默认),
                        最多
                    );
                    host_call("文本输入", &[Val::Str(payload.into())])
                }
                #[cfg(not(target_arch = "wasm32"))]
                {
                    let _ = (提示, 默认, 最多);
                    Ok(文本结果(true, true, ""))
                }
            }
        },
    }
}
