//! 基石标准库：`宿主`（M306）与 `资源`（M306）。
//!
//! ## `宿主` 是什么
//!
//! 平台后端契约的基石侧入口：
//!
//! ```jishi
//! 宿主.接入({
//!     "平台": "小游戏",
//!     "能力": {"触摸": 真, "键盘": 假, "音频": "小游戏", ...},
//!     "图形": {"准备": 函数(配置) … , "读图": 函数(源) … , …},
//!     "声音": {"载入": 函数(路径) …, "播放": 函数(句柄, 选项) …},
//!     "存档": {"存": 函数(名, 值) …, "读": 函数(名, 默认) …},
//!     "资源": {"读文本": 函数(路径) …, "读字节": 函数(路径) …},
//! })
//! ```
//!
//! 三个要点（`docs/宿主契约.md` 是全文）：
//!
//! 1. **不接入 = 现在什么样还是什么样**：默认走页面 / DOM（wasm）或命令行平台错，
//!    旧程序零迁移成本。
//! 2. **图形 / 声音 / 存档 / 资源** 各自可以给「基石字典（函数表）」——由本机 VM 直接调；
//!    也可以写 `真` / `"宿主"`，表示交给 JS 宿主对象（`JishiWasm.load(…, {host})` 注入）。
//! 3. **命令行的图形 / 声音 / 存档仍然是平台错**：宿主专有能力不为 CLI 伪造实现
//!    （但 `平台` / `能力()` / `资源.读文本/读字节` 在三个宿主上口径一致）。
//!
//! ## 路由发生在哪
//!
//! `图形` / `声音` / `存档` 的每个已登记操作在走 `host_call`（JS 宿主）之前先问
//! [`调后端`]：基石后端实现了这个操作就直接调它，**参数就是调用方传进来的那些**
//! （可选参数没给就不补，由后端函数自己的缺省值决定）。后端没实现的操作回落到
//! 默认宿主路径（页面 = DOM canvas / WebAudio / localStorage）。

use std::cell::RefCell;
use std::collections::HashMap;
use std::path::Path;

use crate::{dict_get, dict_new, dict_set, err, err_with_hint, BuiltinHost, JishiError, Val};

use super::browser::esc;
use super::{as_text, need, need_range, table, R};

/// `环境()` 允许的三个取值（顺序就是报错里列出来的顺序）。
const 平台们: [&str; 3] = ["命令行", "页面", "小游戏"];

/// 四个后端类（顺序固定：报错 / 宿主对象启用列表都用它）。
const 类们: [&str; 4] = ["图形", "声音", "存档", "资源"];

/// 一个后端：没接 / 基石函数表 / JS 宿主对象。
#[derive(Clone)]
enum 后端 {
    无,
    基石(Val),
    宿主对象,
}

impl Default for 后端 {
    fn default() -> Self {
        后端::无
    }
}

#[derive(Clone, Default)]
struct 状态 {
    平台: Option<String>,
    能力覆写: Vec<(String, Val)>,
    图形: 后端,
    声音: 后端,
    存档: 后端,
    资源: 后端,
}

thread_local! {
    static 态: RefCell<状态> = RefCell::new(状态::default());
}

/// 每跑一次源码重置（wasm `jishi_run` 开头调；原生宿主一进程一次）。
///
/// ⚠️ 必须重置：wasm 一个实例会连着跑多段源码（playground / 判据），上一段
/// `宿主.接入` 的声明不该漏到下一段 —— 否则第二段莫名其妙 `环境() == "小游戏"`。
pub fn 重置() {
    态.with(|c| *c.borrow_mut() = 状态::default());
    资态.with(|c| *c.borrow_mut() = 资源态::default());
}

// ---------------------------------------------------------------------------
// M309：资源路径解析（资源根 / 分包前缀）
// ---------------------------------------------------------------------------

#[derive(Clone, Default)]
struct 资源态 {
    /// 资源根（前缀，规范成不带结尾斜杠；空 = 不设）
    根: String,
    /// 分包映射：名 → 前缀（按名的长度降序匹配，最长优先）
    分包: Vec<(String, String)>,
}

thread_local! {
    static 资态: RefCell<资源态> = RefCell::new(资源态::default());
}

/// 规范一个资源路径：反斜杠 → 正斜杠、去掉 `.` 段、折叠空段；
/// 含 `..` 一律报错（**不允许跳出根** —— 跨端（命令行 / 包内）口径一致）。
fn 规范资源路径(原: &str, 谁: &str, 键: &str) -> Result<String, JishiError> {
    if 原.is_empty() {
        return Err(err("值错误", format!("「{谁}」的「{键}」不能是空文本")));
    }
    let s = 原.replace('\\', "/");
    let 绝对 = s.starts_with('/')
        || (s.len() >= 2
            && s.as_bytes()[1] == b':'
            && s.as_bytes()[0].is_ascii_alphabetic());
    let mut 段: Vec<&str> = Vec::new();
    for p in s.split('/') {
        match p {
            "" | "." => {}
            ".." => {
                let 只能弹盘符 = 段.len() == 1
                    && s.as_bytes().get(1) == Some(&b':');
                if 段.is_empty() || 只能弹盘符 {
                    return Err(err(
                        "值错误",
                        format!("「{谁}」的「{键}」不能含跳出根目录的「..」：{原}"),
                    ));
                }
                段.pop();
            }
            x => 段.push(x),
        }
    }
    if 段.is_empty() {
        return Err(err(
            "值错误",
            format!("「{谁}」的「{键}」里没有文件名：{原}"),
        ));
    }
    if 绝对 {
        if s.starts_with('/') {
            Ok(format!("/{}", 段.join("/")))
        } else {
            Ok(段.join("/"))
        }
    } else {
        Ok(段.join("/"))
    }
}

/// 规范前缀（设根 / 设分包）：空文本 = 不设；绝对路径保留；否则同路径规范化。
fn 规范前缀串(原: &str, 谁: &str, 键: &str) -> Result<String, JishiError> {
    let t = 原.trim();
    if t.is_empty() {
        return Ok(String::new());
    }
    let n = 规范资源路径(t, 谁, 键)?;
    Ok(n.trim_end_matches('/').to_string())
}

fn 拼前缀(前: &str, 后: &str) -> String {
    if 前.is_empty() {
        后.to_string()
    } else if 前.ends_with('/') {
        format!("{前}{后}")
    } else {
        format!("{前}/{后}")
    }
}

/// 把资源路径解析成**最终路径**（分包前缀 → 资源根；相对路径才加前缀，绝对路径原样规范化）。
pub(crate) fn 解析资源路径(路径: &str, 谁: &str) -> Result<String, JishiError> {
    let 规 = 规范资源路径(路径, 谁, "路径")?;
    let 绝对 = 规.starts_with('/')
        || (规.len() >= 2
            && 规.as_bytes()[1] == b':'
            && 规.as_bytes()[0].is_ascii_alphabetic());
    if 绝对 {
        return Ok(规);
    }
    let (根, 分包) = 资态.with(|c| {
        let s = c.borrow();
        (s.根.clone(), s.分包.clone())
    });
    let mut 出 = 规;
    // 最长名优先
    let mut 候选: Vec<(usize, &str, &str)> = 分包
        .iter()
        .filter(|(名, _)| {
            出 == *名
                || (出.len() > 名.len()
                    && 出.starts_with(名.as_str())
                    && 出.as_bytes().get(名.len()) == Some(&b'/'))
        })
        .map(|(名, 前)| (名.len(), 名.as_str(), 前.as_str()))
        .collect();
    候选.sort_by(|a, b| b.0.cmp(&a.0));
    if let Some((_, _, 前)) = 候选.first() {
        if !前.is_empty() {
            出 = 拼前缀(前, &出);
        }
    }
    if !根.is_empty() {
        出 = 拼前缀(&根, &出);
    }
    Ok(出)
}

/// 把某个类的后端值（字典函数表 / "宿主" / 真 / 假 / 文本）校验并设置。
/// `谁` 是报错里的函数名（`宿主.接入` / `存档.设后端` / `声音.设后端`）；
/// `认名` 是文本后端白名单（`宿主.接入` 只有 "宿主"）。
fn 设后端值(
    类: &str,
    v: &Val,
    谁: &str,
    认名: &[(&str, 后端)],
) -> Result<后端, JishiError> {
    let b = match v {
        Val::Dict(bd) => {
            for (mk, mv) in bd.borrow().to_items() {
                if !是函数(&mv) {
                    return Err(err(
                        "类型错误",
                        format!(
                            "「{谁}」的「{类}.{}」要函数，给的是{}",
                            as_text(&mk),
                            crate::type_label(&mv)
                        ),
                    ));
                }
            }
            后端::基石(v.clone())
        }
        Val::Bool(true) => 后端::宿主对象,
        Val::Bool(false) | Val::None_ => 后端::无,
        Val::Str(s) => {
            let 名 = s.to_string();
            match 认名.iter().find(|(n, _)| *n == 名.as_str()) {
                Some((_, b)) => b.clone(),
                None => {
                    let 列 = 认名
                        .iter()
                        .map(|(n, _)| n.to_string())
                        .collect::<Vec<_>>()
                        .join(" / ");
                    return Err(err(
                        "值错误",
                        format!(
                            "「{谁}」的「{类}」认不出后端名「{名}」（只有：{列}，或者给后端函数表）"
                        ),
                    ));
                }
            }
        }
        other => {
            return Err(err(
                "类型错误",
                format!(
                    "「{谁}」的「{类}」要后端函数表（字典），或者 \"宿主\" / 真 / 假，给的是{}",
                    crate::type_label(other)
                ),
            ));
        }
    };
    Ok(b)
}

/// 通知 JS 侧某个类走 / 不走宿主对象（wasm）；非 wasm 是空操作。
fn 设宿主启用(类: &str, 开: bool) -> Result<(), JishiError> {
    #[cfg(target_arch = "wasm32")]
    {
        super::browser::host_call(
            "设后端启用",
            &[Val::Str(类.into()), Val::Bool(开)],
        )?;
        Ok(())
    }
    #[cfg(not(target_arch = "wasm32"))]
    {
        let _ = (类, 开);
        Ok(())
    }
}

/// 直接设某一类的后端（`存档.设后端` / `声音.设后端` 用）——
/// 校验通过才改状态；wasm 上顺带把「是否启用 JS 宿主对象」告诉胶水。
pub(crate) fn 直接设后端(
    类: &str,
    v: &Val,
    谁: &str,
    认名: &[(&str, 后端)],
) -> Result<(), JishiError> {
    let b = 设后端值(类, v, 谁, 认名)?;
    let 宿主对象 = matches!(b, 后端::宿主对象);
    设宿主启用(类, 宿主对象)?;
    态.with(|c| 设类(&mut c.borrow_mut(), 类, b));
    Ok(())
}

/// `声音.设后端(后端)`：`"自动"` / `"网页"` / `"元素"` / `"宿主"` / 前端函数表。
pub(crate) fn 声音设后端(args: &[Val]) -> R {
    need("设后端", args, 1)?;
    let 值 = &args[0];
    // `开`：None = 不动 JS「是否启用宿主对象」；Some(true/false) = 显式开/关
    let (后, 明文, 开) = match 值 {
        Val::Dict(_) => {
            let b = 设后端值("声音", 值, "声音.设后端", &[])?;
            (b, Some("自动".to_string()), Some(false))
        }
        Val::Str(s) => {
            let 名 = s.to_string();
            match 名.as_str() {
                // `自动` / `网页` / `元素` 是引擎内置后端：清掉「基石函数表」后端，
                // **不动** JS 宿主对象启用位（宿主对象给了 `建上下文` / `建元素` 工厂还要用）
                "自动" | "网页" | "元素" => (后端::无, Some(名.clone()), None),
                "宿主" => (后端::宿主对象, None, Some(true)),
                _ => {
                    return Err(err(
                        "值错误",
                        format!(
                            "「声音.设后端」认不出后端名「{名}」（只有：\"自动\" / \"网页\" / \"元素\" / \"宿主\"，或者给后端函数表）"
                        ),
                    ))
                }
            }
        }
        other => {
            return Err(err(
                "类型错误",
                format!(
                    "「声音.设后端」要后端名（\"自动\" / \"网页\" / \"元素\" / \"宿主\"）或后端函数表（字典），给的是{}",
                    crate::type_label(other)
                ),
            ))
        }
    };
    if let Some(启) = 开 {
        设宿主启用("声音", 启)?;
    }
    if let Some(名) = 明文 {
        #[cfg(target_arch = "wasm32")]
        {
            super::browser::host_call("声音设后端", &[Val::Str(名.into())])?;
        }
        #[cfg(not(target_arch = "wasm32"))]
        {
            let _ = 名;
        }
    }
    态.with(|c| 设类(&mut c.borrow_mut(), "声音", 后));
    Ok(Val::Bool(true))
}

/// `存档.设后端(后端)`：`"默认"` / `"网页"` / `"宿主"` / 后端函数表。
pub(crate) fn 存档设后端(args: &[Val]) -> R {
    need("设后端", args, 1)?;
    let 值 = &args[0];
    let (后, 宿主开) = match 值 {
        Val::Dict(_) => {
            let b = 设后端值("存档", 值, "存档.设后端", &[])?;
            (b, false)
        }
        Val::Str(s) => {
            let 名 = s.to_string();
            match 名.as_str() {
                "默认" | "网页" => (后端::无, false),
                "宿主" => (后端::宿主对象, true),
                _ => {
                    return Err(err(
                        "值错误",
                        format!(
                            "「存档.设后端」认不出后端名「{名}」（只有：\"默认\" / \"网页\" / \"宿主\"，或者给后端函数表）"
                        ),
                    ))
                }
            }
        }
        other => {
            return Err(err(
                "类型错误",
                format!(
                    "「存档.设后端」要后端名（\"默认\" / \"网页\" / \"宿主\"）或后端函数表（字典），给的是{}",
                    crate::type_label(other)
                ),
            ))
        }
    };
    设宿主启用("存档", 宿主开)?;
    态.with(|c| 设类(&mut c.borrow_mut(), "存档", 后));
    Ok(Val::Bool(true))
}

/// 当前某一类是不是「基石函数表」后端（`存档`/`声音` 判断要不要先走调后端）。
pub(crate) fn 是基石后端(类: &str) -> bool {
    态.with(|c| matches!(取类(&c.borrow(), 类), 后端::基石(_)))
}

/// 当前某一类是不是「JS 宿主对象」后端。
pub(crate) fn 是宿主对象(类: &str) -> bool {
    态.with(|c| matches!(取类(&c.borrow(), 类), 后端::宿主对象))
}

/// 脚本有没有用 `宿主.接入` 声明过平台。
pub(crate) fn 声明平台() -> Option<String> {
    态.with(|c| c.borrow().平台.clone())
}

/// 这个编译目标自己的默认平台（没声明时 `环境()` 的取值）。
fn 目标平台() -> &'static str {
    if cfg!(target_arch = "wasm32") {
        "页面"
    } else {
        "命令行"
    }
}

/// 当前环境名（宿主.接入 声明过就用声明值，否则按编译目标：wasm=页面，原生=命令行）。
pub(crate) fn 当前环境() -> String {
    态.with(|c| c.borrow().平台.clone()).unwrap_or_else(|| 目标平台().to_string())
}

/// 宿主.接入 的「能力」覆写里某一项的值（没有给 `None`）。
pub(crate) fn 能力覆写值(键: &str) -> Option<Val> {
    态.with(|c| {
        c.borrow()
            .能力覆写
            .iter()
            .find(|(k, _)| k == 键)
            .map(|(_, v)| v.clone())
    })
}

/// 所有 `Val` 里「能当函数调」的那几种。
fn 是函数(v: &Val) -> bool {
    matches!(
        v,
        Val::Func(_) | Val::WalkFn(_) | Val::Builtin(_) | Val::UserMethod { .. } | Val::BoundMethod(_)
    )
}

fn 取类<'a>(s: &'a 状态, 类: &str) -> &'a 后端 {
    match 类 {
        "图形" => &s.图形,
        "声音" => &s.声音,
        "存档" => &s.存档,
        _ => &s.资源,
    }
}

fn 设类(s: &mut 状态, 类: &str, b: 后端) {
    match 类 {
        "图形" => s.图形 = b,
        "声音" => s.声音 = b,
        "存档" => s.存档 = b,
        _ => s.资源 = b,
    }
}

/// 调一个基石后端操作。没接 / 没实现这个操作 ⇒ `None`（调用方走默认宿主路径）。
///
/// ⚠️ **不要在里面持着 `态` 的借用去调用户函数**：用户函数可以再调 `宿主.接入`、
/// `宿主.能力`，重入借用会 panic。所以先 clone 出后端值再放锁。
pub(crate) fn 调后端(
    vm: &mut dyn BuiltinHost,
    类: &str,
    操作: &str,
    参数: Vec<Val>,
) -> Option<Result<Val, JishiError>> {
    let b = 态.with(|c| 取类(&c.borrow(), 类).clone());
    let 后端::基石(v) = b else {
        return None;
    };
    let Val::Dict(d) = v else {
        return None;
    };
    let f = dict_get(&d.borrow(), &Val::Str(操作.into()));
    match f {
        Some(func) => {
            if !是函数(&func) {
                return Some(Err(err(
                    "类型错误",
                    format!(
                        "「宿主」的「{类}」后端里「{操作}」不是函数（是{}）",
                        crate::type_label(&func)
                    ),
                )));
            }
            Some(vm.call_value(func, 参数))
        }
        // 后端没实现这个操作 ⇒ 回落默认宿主（页面里是 DOM / WebAudio / localStorage）
        None => None,
    }
}

/// 有没有通过 `宿主.接入` 接上**基石函数表**后端（用来决定是否把 `环境` 等当声明）。
#[allow(dead_code)]
pub(crate) fn 有基石后端(类: &str) -> bool {
    态.with(|c| matches!(取类(&c.borrow(), 类), 后端::基石(_)))
}

/// wasm 上告诉 JS 宿主「平台声明 + 哪些类走宿主对象」（非 wasm 是空操作）。
#[cfg(target_arch = "wasm32")]
fn 通知宿主(平台: Option<&str>, 启用: &[String]) -> Result<(), JishiError> {
    let p = match 平台 {
        Some(x) => format!("\"{}\"", esc(x)),
        None => "null".to_string(),
    };
    let arr = 启用
        .iter()
        .map(|x| format!("\"{}\"", esc(x)))
        .collect::<Vec<_>>()
        .join(",");
    let payload = format!("{{\"平台\":{},\"启用\":[{}]}}", p, arr);
    super::browser::host_call("宿主接入", &[Val::Str(payload.into())])?;
    Ok(())
}

#[cfg(not(target_arch = "wasm32"))]
fn 通知宿主(_平台: Option<&str>, _启用: &[String]) -> Result<(), JishiError> {
    Ok(())
}

fn 要文本(v: &Val, 谁: &str, 键: &str) -> Result<String, JishiError> {
    match v {
        Val::Str(s) => Ok(s.to_string()),
        other => Err(err(
            "类型错误",
            format!("「{谁}」的「{键}」要文本，给的是{}", crate::type_label(other)),
        )),
    }
}

/// `宿主.接入(配置)` —— 校验 + 记录 +（wasm）通知 JS 宿主。
fn 接入(args: &[Val]) -> R {
    need("接入", args, 1)?;
    let Val::Dict(d) = &args[0] else {
        return Err(err(
            "类型错误",
            format!(
                "「宿主.接入」的「配置」要字典，给的是{}",
                crate::type_label(&args[0])
            ),
        ));
    };
    let 项们 = d.borrow().to_items();
    let mut 新平台: Option<String> = None;
    let mut 新能力: Vec<(String, Val)> = Vec::new();
    let mut 类值: Vec<(&'static str, 后端)> = Vec::new();
    for (k, v) in 项们 {
        let 键 = as_text(&k);
        match 键.as_str() {
            "平台" => {
                let p = 要文本(&v, "宿主.接入", "平台")?;
                if !平台们.contains(&p.as_str()) {
                    return Err(err_with_hint(
                        "值错误",
                        format!(
                            "「宿主.接入」的「平台」认不出「{p}」，只有：命令行 / 页面 / 小游戏"
                        ),
                        "页面：浏览器 / 窗口；小游戏：微信 / 抖音等小游戏容器；命令行：CLI".into(),
                    ));
                }
                新平台 = Some(p);
            }
            "能力" => {
                let Val::Dict(cd) = &v else {
                    return Err(err(
                        "类型错误",
                        format!(
                            "「宿主.接入」的「能力」要字典，给的是{}",
                            crate::type_label(&v)
                        ),
                    ));
                };
                for (ck, cv) in cd.borrow().to_items() {
                    let 名 = 要文本(&ck, "宿主.接入", "能力键")?;
                    match &cv {
                        Val::Bool(_) | Val::Str(_) | Val::Int(_) | Val::Float(_) => {}
                        other => {
                            return Err(err(
                                "类型错误",
                                format!(
                                    "「宿主.接入」的「能力.{名}」要布尔 / 文本 / 数字，给的是{}",
                                    crate::type_label(other)
                                ),
                            ))
                        }
                    }
                    新能力.push((名, cv));
                }
            }
            "图形" | "声音" | "存档" | "资源" => {
                let 类 = 类们.iter().find(|c| **c == 键.as_str()).copied().unwrap_or("图形");
                let b = match &v {
                    Val::Dict(bd) => {
                        // 函数表：每项都得是函数（当场查，别等到调用时才发现打错字）
                        for (mk, mv) in bd.borrow().to_items() {
                            if !是函数(&mv) {
                                return Err(err(
                                    "类型错误",
                                    format!(
                                        "「宿主.接入」的「{类}.{}」要函数，给的是{}",
                                        as_text(&mk),
                                        crate::type_label(&mv)
                                    ),
                                ));
                            }
                        }
                        后端::基石(v.clone())
                    }
                    Val::Bool(true) => 后端::宿主对象,
                    Val::Bool(false) | Val::None_ => 后端::无,
                    Val::Str(s) => {
                        if s.to_string() == "宿主" {
                            后端::宿主对象
                        } else {
                            return Err(err(
                                "值错误",
                                format!(
                                    "「宿主.接入」的「{类}」认不出后端名「{}」（只有：\"宿主\"，或者给后端函数表）",
                                    s.to_string()
                                ),
                            ));
                        }
                    }
                    other => {
                        return Err(err(
                            "类型错误",
                            format!(
                                "「宿主.接入」的「{类}」要后端函数表（字典），或者 \"宿主\" / 真 / 假，给的是{}",
                                crate::type_label(other)
                            ),
                        ));
                    }
                };
                类值.push((类, b));
            }
            other => {
                return Err(err_with_hint(
                    "值错误",
                    format!("「宿主.接入」的配置里没有「{other}」这一项"),
                    "能用的是：平台 / 能力 / 图形 / 声音 / 存档 / 资源".into(),
                ));
            }
        }
    }
    // 先算出「接入之后」的启用列表，再通知宿主（失败就不改本地状态，别留下半套）
    let mut 启用: Vec<String> = Vec::new();
    for (类, b) in &类值 {
        if matches!(b, 后端::宿主对象) {
            启用.push((*类).to_string());
        }
    }
    通知宿主(新平台.as_deref(), &启用)?;
    态.with(|c| {
        let mut s = c.borrow_mut();
        if let Some(p) = 新平台 {
            s.平台 = Some(p);
        }
        for (k, v) in 新能力 {
            // 同名覆盖（保序：已经在列表里就原地换值），新键追加
            if let Some(slot) = s.能力覆写.iter_mut().find(|(ek, _)| *ek == k) {
                slot.1 = v;
            } else {
                s.能力覆写.push((k, v));
            }
        }
        for (类, b) in 类值 {
            设类(&mut s, 类, b);
        }
    });
    Ok(Val::Bool(true))
}

/// 某个平台的默认能力表（顺序固定 —— 两宿主必须一致：`test_m51` / 对拍盯着）。
fn 默认能力(平台: &str) -> Vec<(String, Val)> {
    let (触摸, 键盘, 鼠标, 音频, 存储, 屏幕, 像素比) = match 平台 {
        "小游戏" => (true, false, false, true, true, "横屏", 2),
        "页面" => (false, true, true, true, true, "窗口", 1),
        _ => (false, true, false, false, false, "无", 1),
    };
    vec![
        ("触摸".to_string(), Val::Bool(触摸)),
        ("键盘".to_string(), Val::Bool(键盘)),
        ("鼠标".to_string(), Val::Bool(鼠标)),
        ("音频".to_string(), Val::Bool(音频)),
        ("存储".to_string(), Val::Bool(存储)),
        ("屏幕".to_string(), Val::Str(屏幕.into())),
        (
            "像素比".to_string(),
            Val::Int(crate::jint::JInt::new(像素比)),
        ),
    ]
}

/// wasm 页面里：默认能力问 JS 宿主要真实值（像素比 / 触摸），拿不到再用静态表。
#[cfg(target_arch = "wasm32")]
fn 宿主默认能力() -> Option<Vec<(String, Val)>> {
    let r = super::browser::host_call("平台能力", &[]).ok()?;
    let Val::Dict(d) = r else { return None };
    let mut out: Vec<(String, Val)> = Vec::new();
    for (k, v) in d.borrow().to_items() {
        let 名 = as_text(&k);
        if 名 == "平台" {
            continue;
        }
        out.push((名, v));
    }
    if out.is_empty() {
        None
    } else {
        Some(out)
    }
}

#[cfg(not(target_arch = "wasm32"))]
fn 宿主默认能力() -> Option<Vec<(String, Val)>> {
    None
}

/// `宿主.能力()` → 能力表（固定键序：平台 / 触摸 / 键盘 / 鼠标 / 音频 / 存储 / 屏幕 / 像素比，
/// 之后是 `宿主.接入` 里 `能力` 给的新键，按给的顺序）。
fn 能力(args: &[Val]) -> R {
    need("能力", args, 0)?;
    let (声明, 覆写) = 态.with(|c| {
        let s = c.borrow();
        (s.平台.clone(), s.能力覆写.clone())
    });
    let 平台 = 声明.unwrap_or_else(|| 目标平台().to_string());
    let 基 = if 平台 == "页面" {
        宿主默认能力().unwrap_or_else(|| 默认能力("页面"))
    } else {
        默认能力(&平台)
    };
    let mut 表: Vec<(String, Val)> = Vec::new();
    // 平台永远排第一（接入里的 能力 即使写了「平台」也不覆盖位置）
    表.push(("平台".to_string(), Val::Str(平台.as_str().into())));
    for (k, v) in 基 {
        if k == "平台" {
            continue;
        }
        表.push((k, v));
    }
    for (k, v) in 覆写 {
        if k == "平台" {
            continue;
        }
        if let Some(slot) = 表.iter_mut().find(|(ek, _)| *ek == k) {
            slot.1 = v;
        } else {
            表.push((k, v));
        }
    }
    let pairs: Vec<(Val, Val)> = 表
        .into_iter()
        .map(|(k, v)| (Val::Str(k.into()), v))
        .collect();
    Ok(dict_new(pairs))
}

// ---------------------------------------------------------------------------
// 模块：宿主
// ---------------------------------------------------------------------------

pub(crate) fn host_module() -> HashMap<String, Val> {
    table! { "宿主";
        "接入" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            接入(args)
        },
        "能力" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            能力(args)
        },
    }
}

// ---------------------------------------------------------------------------
// 模块：资源（读文本 / 读字节）
// ---------------------------------------------------------------------------

/// 文件存在且**每一级路径大小写都与磁盘一致**（Windows 文件系统默认不区分大小写，
/// 但小游戏包 / Unix 区分 —— 这里把口径统一成「按原样、区分大小写」）。
fn 存在且大小写一致(路径: &str) -> bool {
    let p = Path::new(路径);
    if !p.is_file() {
        return false;
    }
    fn 查(p: &Path) -> bool {
        if !p.exists() {
            return false;
        }
        let Some(name) = p.file_name() else {
            return true;
        };
        let 显示 = name.to_string_lossy();
        let parent = p.parent().unwrap_or_else(|| Path::new(""));
        let 查目录 = if parent.as_os_str().is_empty() {
            Path::new(".")
        } else {
            parent
        };
        let Ok(rd) = std::fs::read_dir(查目录) else {
            return false;
        };
        let mut 有 = false;
        for e in rd.flatten() {
            if e.file_name().to_string_lossy() == 显示 {
                有 = true;
                break;
            }
        }
        if !有 {
            return false;
        }
        if parent.as_os_str().is_empty() || parent.file_name().is_none() {
            return true;
        }
        查(parent)
    }
    查(p)
}

/// 读一个文本资源。优先级：基石后端（`宿主.接入` 的 `资源.读文本`）→
/// wasm 宿主 `资源读文本`（`opts.host.资源.读文本`）→ 原生文件系统。
fn 资源读文本(args: &[Val], vm: &mut dyn BuiltinHost) -> R {
    need("读文本", args, 1)?;
    let 路径 = 要文本(&args[0], "资源.读文本", "路径")?;
    // M309：统一解析（分包前缀 → 资源根），后端收到的是解析后的路径
    let 路径 = 解析资源路径(&路径, "资源.读文本")?;
    if let Some(r) = 调后端(vm, "资源", "读文本", vec![Val::Str(路径.as_str().into())]) {
        return r;
    }
    #[cfg(target_arch = "wasm32")]
    {
        super::browser::host_call("资源读文本", &[Val::Str(路径.into())])
    }
    #[cfg(not(target_arch = "wasm32"))]
    {
        if !存在且大小写一致(&路径) {
            return Err(err(
                "文件错误",
                format!("找不到文件「{路径}」，没法读取"),
            ));
        }
        let bytes = std::fs::read(&路径)
            .map_err(|e| err("文件错误", format!("读文件「{路径}」失败：{e}")))?;
        String::from_utf8(bytes)
            .map(|s| Val::Str(s.as_str().into()))
            .map_err(|_| {
                err(
                    "文件错误",
                    format!("文件「{路径}」不是 UTF-8 编码，没法按文本读取"),
                )
            })
    }
}

/// 读一个字节资源。优先级同上；wasm 宿主回 base64（JSON 过不了裸字节）。
fn 资源读字节(args: &[Val], vm: &mut dyn BuiltinHost) -> R {
    need("读字节", args, 1)?;
    let 路径 = 要文本(&args[0], "资源.读字节", "路径")?;
    let 路径 = 解析资源路径(&路径, "资源.读字节")?;
    if let Some(r) = 调后端(vm, "资源", "读字节", vec![Val::Str(路径.as_str().into())]) {
        return r;
    }
    #[cfg(target_arch = "wasm32")]
    {
        let r = super::browser::host_call("资源读字节", &[Val::Str(路径.into())])?;
        let b64 = match r {
            Val::Str(s2) => s2.to_string(),
            other => {
                return Err(err(
                    "运行期错误",
                    format!(
                        "宿主返回的「资源读字节」不是 base64 文本（是{}）",
                        crate::type_label(&other)
                    ),
                ))
            }
        };
        let bytes = super::encode::b64_decode_pub(&b64)?;
        Ok(Val::Bytes(std::rc::Rc::new(bytes)))
    }
    #[cfg(not(target_arch = "wasm32"))]
    {
        if !存在且大小写一致(&路径) {
            return Err(err(
                "文件错误",
                format!("找不到文件「{路径}」，没法读取"),
            ));
        }
        let bytes = std::fs::read(&路径)
            .map_err(|e| err("文件错误", format!("读文件「{路径}」失败：{e}")))?;
        Ok(Val::Bytes(std::rc::Rc::new(bytes)))
    }
}

/// M311：给别的模块（`字体.载入`）用 —— 按统一资源规则（分包前缀 → 资源根）读字节。
/// `路径` 传**原始**路径（这里再解析）；返回解好的字节。
pub(crate) fn 读资源字节底层(
    路径原: &str,
    谁: &str,
    vm: &mut dyn BuiltinHost,
) -> Result<Vec<u8>, JishiError> {
    let 路径 = 解析资源路径(路径原, 谁)?;
    if let Some(r) = 调后端(vm, "资源", "读字节", vec![Val::Str(路径.as_str().into())]) {
        return match r? {
            Val::Bytes(b) => Ok(b.as_ref().clone()),
            Val::Str(s) => super::encode::b64_decode_pub(&s),
            other => Err(err(
                "运行期错误",
                format!("资源后端「读字节」要回字节（或 base64 文本），给的是{}",
                        crate::type_label(&other)),
            )),
        };
    }
    #[cfg(target_arch = "wasm32")]
    {
        let r = super::browser::host_call("资源读字节", &[Val::Str(路径.into())])?;
        match r {
            Val::Str(b64) => super::encode::b64_decode_pub(&b64),
            other => Err(err(
                "运行期错误",
                format!(
                    "宿主返回的「资源读字节」不是 base64 文本（是{}）",
                    crate::type_label(&other)
                ),
            )),
        }
    }
    #[cfg(not(target_arch = "wasm32"))]
    {
        if !存在且大小写一致(&路径) {
            return Err(err(
                "文件错误",
                format!("找不到文件「{路径}」，没法读取"),
            ));
        }
        std::fs::read(&路径).map_err(|e| err("文件错误", format!("读文件「{路径}」失败：{e}")))
    }
}

pub(crate) fn resource_module() -> HashMap<String, Val> {
    table! { "资源";
        "读文本" => |args: &[Val], vm: &mut dyn BuiltinHost| -> R {
            资源读文本(args, vm)
        },
        "读字节" => |args: &[Val], vm: &mut dyn BuiltinHost| -> R {
            资源读字节(args, vm)
        },
        "设根" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need("设根", args, 1)?;
            let 前 = 要文本(&args[0], "资源.设根", "前缀")?;
            let 规 = 规范前缀串(&前, "资源.设根", "前缀")?;
            资态.with(|c| c.borrow_mut().根 = 规);
            Ok(Val::Bool(true))
        },
        "设分包" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need("设分包", args, 2)?;
            let 名 = 要文本(&args[0], "资源.设分包", "名")?;
            let 名 = 名.trim().to_string();
            if 名.is_empty() {
                return Err(err("值错误", "「资源.设分包」的分包名不能是空文本"));
            }
            if 名.contains('/') || 名.contains('\\') {
                return Err(err(
                    "值错误",
                    format!("「资源.设分包」的分包名不能带路径分隔符：{名}"),
                ));
            }
            // 前缀可以是 `空`（删除这个分包）或文本（空前缀 = 加一个空前缀 = 删除）
            let 前 = match &args[1] {
                Val::None_ => String::new(),
                Val::Str(s) => s.to_string(),
                other => {
                    return Err(err(
                        "类型错误",
                        format!(
                            "「资源.设分包」的「前缀」要文本或空，给的是{}",
                            crate::type_label(other)
                        ),
                    ))
                }
            };
            let 规 = 规范前缀串(&前, "资源.设分包", "前缀")?;
            资态.with(|c| {
                let mut s = c.borrow_mut();
                s.分包.retain(|(n, _)| *n != 名);
                if !前.trim().is_empty() {
                    s.分包.push((名.clone(), 规));
                }
            });
            Ok(Val::Bool(true))
        },
        "解析" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need("解析", args, 1)?;
            let 路 = 要文本(&args[0], "资源.解析", "路径")?;
            Ok(Val::Str(解析资源路径(&路, "资源.解析")?.into()))
        },
    }
}

/// 让别的模块能把「读图」的字节转成 data URL 用的 MIME 探测（纯函数）。
pub(crate) fn 图片_mime(数据: &[u8]) -> &'static str {
    if 数据.len() >= 8 && &数据[..8] == b"\x89PNG\r\n\x1a\n" {
        "image/png"
    } else if 数据.len() >= 3 && &数据[..3] == b"\xff\xd8\xff" {
        "image/jpeg"
    } else if 数据.len() >= 6 && (&数据[..6] == b"GIF87a" || &数据[..6] == b"GIF89a") {
        "image/gif"
    } else if 数据.len() >= 12 && &数据[..4] == b"RIFF" && &数据[8..12] == b"WEBP" {
        "image/webp"
    } else {
        "application/octet-stream"
    }
}

/// 把 `宿主.接入` 的「能力覆写」拿给 Python 侧对齐用（目前只在测试 / 文档里提）。
#[allow(dead_code)]
pub(crate) fn 能力键序() -> Vec<&'static str> {
    vec!["平台", "触摸", "键盘", "鼠标", "音频", "存储", "屏幕", "像素比"]
}

// 占位：让 `dict_set` / `dict_get` 的导入在非调试构建下也用到（避免 unused 警告）
#[allow(dead_code)]
fn _保持导入(d: &mut crate::Dict) {
    dict_set(d, Val::Str("x".into()), Val::None_);
}
