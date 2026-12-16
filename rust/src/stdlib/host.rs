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

/// 读一个文本资源。优先级：基石后端（`宿主.接入` 的 `资源.读文本`）→
/// wasm 宿主 `资源读文本`（`opts.host.资源.读文本`）→ 原生文件系统。
fn 资源读文本(args: &[Val], vm: &mut dyn BuiltinHost) -> R {
    need("读文本", args, 1)?;
    let 路径 = 要文本(&args[0], "资源.读文本", "路径")?;
    if let Some(r) = 调后端(vm, "资源", "读文本", vec![args[0].clone()]) {
        return r;
    }
    #[cfg(target_arch = "wasm32")]
    {
        super::browser::host_call("资源读文本", &[Val::Str(路径.into())])
    }
    #[cfg(not(target_arch = "wasm32"))]
    {
        if !Path::new(&路径).is_file() {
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
    if let Some(r) = 调后端(vm, "资源", "读字节", vec![args[0].clone()]) {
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
        if !Path::new(&路径).is_file() {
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

pub(crate) fn resource_module() -> HashMap<String, Val> {
    table! { "资源";
        "读文本" => |args: &[Val], vm: &mut dyn BuiltinHost| -> R {
            资源读文本(args, vm)
        },
        "读字节" => |args: &[Val], vm: &mut dyn BuiltinHost| -> R {
            资源读字节(args, vm)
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
