//! 标准库 `字体`（Python 侧 `jishi/stdlib/字体.py`，5 个函数）—— M299。
//!
//! ```jishi
//! 导入 字体
//! 令 f = 字体.打开("NotoSansSC-VF.ttf")
//! 令 度量 = 字体.度量(f)              # {em: 1000, ascent: 1000, descent: -200, 行距: 0}
//! 令 图 = 字体.栅格化(f, "未", 64)     # → 1 通道灰度 图像
//! 令 有 = 字体.包含(f, "未")           # cmap 里有没有这个字
//! 令 进 = 字体.字形前进(f, "未")       # hmtx 的 advance（em 单位）
//! ```
//!
//! ⚠️ 报错文案与 Python 侧**逐字一致**（判据会拿几个错法把两宿主的整段报错对拍）。

use crate::BuiltinHost;
use std::any::Any;
use std::cell::RefCell;
use std::collections::HashMap;
use std::rc::Rc;

use super::{as_text, need, need_range, table, R};
use crate::{display, err, jint::JInt, native_obj, type_label, JishiError, Val};

/// 打开后的字体（`NativeObj.state` 里装它）。
pub(crate) struct 字体句柄 {
    pub 路径: String,
    pub 字体: Rc<crate::font::Font>,
}

fn 取字体(名: &str, args: &[Val], i: usize) -> Result<Rc<crate::font::Font>, JishiError> {
    let v = match args.get(i) {
        Some(v) => v,
        None => return Err(err("类型错误", format!("「{名}」要一个字体句柄，但没给"))),
    };
    if let Val::Native(o) = v {
        let st = o.state.borrow();
        if let Some(h) = st.downcast_ref::<字体句柄>() {
            return Ok(Rc::clone(&h.字体));
        }
        // 别的宿主对象（计时器 / 字节缓冲…）—— 说清是什么
        return Err(err(
            "类型错误",
            format!("「{名}」要一个字体句柄，但收到「{}」（{}）", display(v), o.type_name),
        ));
    }
    Err(err(
        "类型错误",
        format!("「{名}」要一个字体句柄，但收到「{}」（{}）", display(v), type_label(v)),
    ))
}

/// 取「一个字符」的文本参数。
fn 取一字(名: &str, args: &[Val], i: usize) -> Result<char, JishiError> {
    let v = match args.get(i) {
        Some(Val::Str(s)) => s.to_string(),
        Some(other) => {
            return Err(err(
                "类型错误",
                format!("「{名}」要一个字符（文本），但收到「{}」（{}）", display(other), type_label(other)),
            ))
        }
        None => return Err(err("类型错误", format!("「{名}」要一个字符，但没给"))),
    };
    let mut it = v.chars();
    match (it.next(), it.next()) {
        (Some(c), None) => Ok(c),
        (None, _) => Err(err("值错误", format!("「{名}」要一个字符，但收到空文本"))),
        (Some(_), Some(_)) => Err(err(
            "值错误",
            format!("「{名}」要**一个**字符，但收到「{v}」（{} 个字符）", v.chars().count()),
        )),
    }
}

/// 选项字典里的整数（缺省给 `默认`）。
fn 选项整数(名: &str, 选: &HashMap<String, Val>, 键: &str, 默认: i128) -> Result<i128, JishiError> {
    match 选.get(键) {
        None => Ok(默认),
        Some(Val::Int(i)) => Ok(i.get()),
        Some(other) => Err(err(
            "类型错误",
            format!("「{名}」的选项「{键}」要整数，但收到「{}」", display(other)),
        )),
    }
}

fn 选项布尔(名: &str, 选: &HashMap<String, Val>, 键: &str, 默认: bool) -> Result<bool, JishiError> {
    match 选.get(键) {
        None => Ok(默认),
        Some(Val::Bool(b)) => Ok(*b),
        Some(other) => Err(err(
            "类型错误",
            format!("「{名}」的选项「{键}」要真/假，但收到「{}」", display(other)),
        )),
    }
}

pub(crate) fn module() -> HashMap<String, Val> {
    table! { "字体";
        "打开" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need("打开", args, 1)?;
            let p = as_text(&args[0]);
            let 数据 = match std::fs::read(&p) {
                Ok(b) => b,
                Err(e) if e.kind() == std::io::ErrorKind::NotFound => {
                    return Err(err("文件错误", format!("找不到文件「{p}」")))
                }
                Err(_) => return Err(err("文件错误", format!("文件「{p}」读不出来"))),
            };
            let 字体 = crate::font::Font::打开(数据, &p).map_err(|m| err("文件错误", m))?;
            if 字体.轮廓 == crate::font::轮廓源::Cff {
                return Err(crate::err_with_hint(
                    "值错误",
                    format!("「{p}」是 CFF 轮廓的字体（思源黑/宋那种 .otf）—— 这个版本只做 TrueType"),
                    "TrueType（.ttf，`glyf` 表）已经支持；CFF 的 Type 2 charstring 留到 M300"
                        .to_string(),
                ));
            }
            let 句 = 字体句柄 { 路径: p.clone(), 字体: Rc::new(字体) };
            Ok(native_obj("字体", &[], Rc::new(RefCell::new(句))))
        },
        "度量" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need("度量", args, 1)?;
            let f = 取字体("度量", args, 0)?;
            let 对 = vec![
                (Val::Str("em".into()), Val::Int(JInt::new(f.em as i128))),
                (Val::Str("ascent".into()), Val::Int(JInt::new(f.ascent as i128))),
                (Val::Str("descent".into()), Val::Int(JInt::new(f.descent as i128))),
                (Val::Str("行距".into()), Val::Int(JInt::new(f.行距 as i128))),
            ];
            Ok(crate::dict_new(对))
        },
        "包含" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need("包含", args, 2)?;
            let f = 取字体("包含", args, 0)?;
            let c = 取一字("包含", args, 1)?;
            Ok(Val::Bool(f.字形号(c) != 0))
        },
        "字形前进" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need("字形前进", args, 2)?;
            let f = 取字体("字形前进", args, 0)?;
            let c = 取一字("字形前进", args, 1)?;
            let gid = f.字形号(c);
            if gid == 0 {
                return Err(crate::err_with_hint(
                    "值错误",
                    format!("字「{c}」不在这个字体里"),
                    "先用 `字体.包含(句柄, 字)` 判一下，别拿缺字当正常结果".to_string(),
                ));
            }
            Ok(Val::Int(JInt::new(f.前进(gid) as i128)))
        },
        "栅格化" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need_range("栅格化", args, 2, 4)?;
            let f = 取字体("栅格化", args, 0)?;
            let c = 取一字("栅格化", args, 1)?;
            let 尺寸 = match args.get(2) {
                None | Some(Val::None_) => 64i128,
                Some(Val::Int(i)) => i.get(),
                Some(other) => {
                    return Err(err(
                        "类型错误",
                        format!("「栅格化」的尺寸要整数，但收到「{}」", display(other)),
                    ))
                }
            };
            if 尺寸 < 1 || 尺寸 > 4096 {
                return Err(err(
                    "值错误",
                    format!("「栅格化」的尺寸要在 1–4096 之间（收到 {尺寸}）"),
                ));
            }
            // 选项：{"边距": n, "抗锯齿": 真/假}
            let 选: HashMap<String, Val> = match args.get(3) {
                None | Some(Val::None_) => HashMap::new(),
                Some(Val::Dict(d)) => {
                    let mut m = HashMap::new();
                    for (k, v) in d.borrow().iter() {
                        m.insert(as_text(k), v.clone());
                    }
                    m
                }
                Some(other) => {
                    return Err(err(
                        "类型错误",
                        format!("「栅格化」的选项要字典（或省略），但收到「{}」", display(other)),
                    ))
                }
            };
            for k in 选.keys() {
                if k != "边距" && k != "抗锯齿" {
                    return Err(err(
                        "值错误",
                        format!("「栅格化」不认识的选项「{k}」（只有 `边距` 与 `抗锯齿`）"),
                    ));
                }
            }
            let 尺寸u = 尺寸 as usize;
            let 默认边距 = ((尺寸u as f64) * 0.03).round() as i128;
            let 边距 = 选项整数("栅格化", &选, "边距", 默认边距)?;
            if 边距 < 0 || 边距 * 2 >= 尺寸 {
                return Err(err(
                    "值错误",
                    format!("「栅格化」的边距要在 0 到 尺寸/2 之间（收到 {边距}，尺寸 {尺寸}）"),
                ));
            }
            let 抗锯齿 = 选项布尔("栅格化", &选, "抗锯齿", true)?;
            let gid = f.字形号(c);
            if gid == 0 {
                return Err(crate::err_with_hint(
                    "值错误",
                    format!("字「{c}」不在这个字体里"),
                    "先用 `字体.包含(句柄, 字)` 判一下，别拿缺字当正常结果".to_string(),
                ));
            }
            let 轮廓们 = f.轮廓们(gid).map_err(|m| err("值错误", m))?;
            let em = f.em as f64;
            let 满 = (尺寸u as f64) - 2.0 * (边距 as f64);
            let 线们 = crate::font::摊平(&轮廓们, em, 满, 边距 as f64, 0.1);
            let 像素 = crate::font::光栅化(&线们, 尺寸u, 抗锯齿);
            Ok(crate::stdlib::image::image_new(尺寸u as u32, 尺寸u as u32, 1, 像素))
        },
    }
}
