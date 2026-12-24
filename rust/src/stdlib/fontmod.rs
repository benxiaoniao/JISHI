//! 标准库 `字体`（Python 侧 `jishi/stdlib/字体.py`，5 个函数）—— M299 glyf / M300 CFF。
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

/// 数字输入 → `(f64, 文案写法)`；只收整数与小数（布尔 / 文本 / 精确小数不算，与 Python 一致）。
fn 取数字(v: &Val) -> Option<(f64, String)> {
    match v {
        Val::Int(i) => Some((i.get() as f64, i.get().to_string())),
        Val::Float(x) => Some((*x, crate::font::数文本(*x))),
        _ => None,
    }
}

/// 选项里的 `字重`（M342）：没给给 `None`；给了按与 Python 逐字一致的文案校验。
fn 取字重选项(
    名: &str,
    f: &crate::font::Font,
    选: &HashMap<String, Val>,
) -> Result<Option<f64>, JishiError> {
    let v = match 选.get("字重") {
        None => return Ok(None),
        Some(v) => v,
    };
    let (x, txt) = match 取数字(v) {
        Some(t) => t,
        None => {
            return Err(err(
                "类型错误",
                format!("「{名}」的选项「字重」要数字，但收到「{}」", display(v)),
            ))
        }
    };
    if !x.is_finite() {
        return Err(err(
            "值错误",
            format!("「{名}」的选项「字重」要有限数字（收到 {txt}）"),
        ));
    }
    if f.fvar轴们.is_none() {
        return Err(err(
            "值错误",
            format!("「{名}」的选项「字重」用不了：这个字体不是可变字体"),
        ));
    }
    let ax = match f.wght轴() {
        Some(a) => a,
        None => {
            return Err(err(
                "值错误",
                format!("「{名}」的选项「字重」用不了：这个可变字体没有 wght 轴"),
            ))
        }
    };
    if f.轮廓 != crate::font::轮廓源::Glyf {
        return Err(err(
            "值错误",
            format!("「{名}」的选项「字重」用不了：这个字体是 CFF 轮廓，只支持 glyf + gvar"),
        ));
    }
    let (mn, _df, mx) = ax;
    if x < mn || x > mx {
        return Err(err(
            "值错误",
            format!(
                "「{名}」的选项「字重」要在 {} 到 {} 之间（收到 {txt}）",
                crate::font::数文本(mn),
                crate::font::数文本(mx)
            ),
        ));
    }
    Ok(Some(x))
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
                // M300：轮廓格式（`TrueType` = glyf 二次 / `CFF` = Type 2 三次）
                (Val::Str("轮廓".into()), Val::Str(
                    match f.轮廓 {
                        crate::font::轮廓源::Glyf => "TrueType",
                        crate::font::轮廓源::Cff => "CFF",
                    }.into())),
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
            need_range("字形前进", args, 2, 3)?;
            let f = 取字体("字形前进", args, 0)?;
            let c = 取一字("字形前进", args, 1)?;
            let 选: HashMap<String, Val> = match args.get(2) {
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
                        format!("「字形前进」的选项要字典（或省略），但收到「{}」", display(other)),
                    ))
                }
            };
            for k in 选.keys() {
                if k != "字重" {
                    return Err(err(
                        "值错误",
                        format!("「字形前进」不认识的选项「{k}」（只有 `字重`）"),
                    ));
                }
            }
            let 字重 = 取字重选项("字形前进", &f, &选)?;
            let gid = f.字形号(c);
            if gid == 0 {
                return Err(crate::err_with_hint(
                    "值错误",
                    format!("字「{c}」不在这个字体里"),
                    "先用 `字体.包含(句柄, 字)` 判一下，别拿缺字当正常结果".to_string(),
                ));
            }
            let 坐标们 = match 字重 {
                None => None,
                Some(w) => Some(f.实例坐标(w).map_err(|m| err("值错误", m))?),
            };
            Ok(Val::Int(JInt::new(f.前进(gid, 坐标们.as_deref()) as i128)))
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
                if k != "边距" && k != "抗锯齿" && k != "字重" {
                    return Err(err(
                        "值错误",
                        format!("「栅格化」不认识的选项「{k}」（只有 `边距`、`抗锯齿` 与 `字重`）"),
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
            let 字重 = 取字重选项("栅格化", &f, &选)?;
            let gid = f.字形号(c);
            if gid == 0 {
                return Err(crate::err_with_hint(
                    "值错误",
                    format!("字「{c}」不在这个字体里"),
                    "先用 `字体.包含(句柄, 字)` 判一下，别拿缺字当正常结果".to_string(),
                ));
            }
            let 坐标们 = match 字重 {
                None => None,
                Some(w) => Some(f.实例坐标(w).map_err(|m| err("值错误", m))?),
            };
            let 路径们 = f.路径们(gid, 坐标们.as_deref()).map_err(|m| err("值错误", m))?;
            let em = f.em as f64;
            let 满 = (尺寸u as f64) - 2.0 * (边距 as f64);
            let 线们 = crate::font::摊平路径(&路径们, em, 满, 边距 as f64, 0.1);
            let 像素 = crate::font::光栅化(&线们, 尺寸u, 抗锯齿);
            Ok(crate::stdlib::image::image_new(尺寸u as u32, 尺寸u as u32, 1, 像素))
        },
        // M311：给「图形」的文字用的字体注册（＝ CSS 字族 / 小游戏 loadFont）
        "载入" => |args: &[Val], vm: &mut dyn BuiltinHost| -> R {
            need_range("载入", args, 1, 2)?;
            // 图形文字只在页面 / 窗口 / 小游戏里有 —— 命令行报与「图形」同一句平台错
            super::graphics::要画布()?;
            let (数据, 标签): (Vec<u8>, String) = match &args[0] {
                // 路径走统一资源解析（分包前缀 → 资源根），wasm 上走宿主资源后端
                Val::Str(s) => {
                    let 路 = super::host::解析资源路径(s, "字体.载入")?;
                    let b = super::host::读资源字节底层(&路, "字体.载入", vm)?;
                    (b, 路)
                }
                Val::Bytes(b) => (b.as_ref().clone(), "<字节>".to_string()),
                other => {
                    return Err(err(
                        "类型错误",
                        format!(
                            "「载入」的「源」要路径（文本）或字节，给的是{}",
                            crate::type_label(other)
                        ),
                    ))
                }
            };
            // 用自带解析器验一遍：坏文件在这里明确报错（文案与「字体.打开」同一套）
            let 字体 = crate::font::Font::打开(数据.clone(), &标签).map_err(|m| err("文件错误", m))?;

            let mut 名: Option<String> = None;
            let mut 回退 = "sans-serif".to_string();
            let mut 字重: Option<f64> = None;
            if let Some(o) = args.get(1) {
                if !matches!(o, Val::None_) {
                    let 选 = match o {
                        Val::Dict(d) => {
                            let mut m = HashMap::new();
                            for (k, v) in d.borrow().iter() {
                                m.insert(as_text(k), v.clone());
                            }
                            m
                        }
                        other => {
                            return Err(err(
                                "类型错误",
                                format!("「载入」的选项要字典（或省略），但收到「{}」", display(other)),
                            ))
                        }
                    };
                    for k in 选.keys() {
                        if k != "名" && k != "回退" && k != "字重" {
                            return Err(err(
                                "值错误",
                                format!("「载入」不认识的选项「{k}」（只有 `名`、`回退` 与 `字重`）"),
                            ));
                        }
                    }
                    if let Some(v) = 选.get("名") {
                        let 名字 = match v {
                            Val::Str(s) => s.to_string(),
                            other => {
                                return Err(err(
                                    "类型错误",
                                    format!("「载入」的「名」要文本，但收到「{}」", display(other)),
                                ))
                            }
                        };
                        if 名字.trim().is_empty() {
                            return Err(err("值错误", "「载入」的「名」不能是空文本"));
                        }
                        if 名字.chars().count() > 64
                            || 名字.chars().any(|c| c == '"' || c.is_control())
                        {
                            return Err(err(
                                "值错误",
                                format!("「载入」的「名」不能带引号 / 控制字符，且不超过 64 个字：「{名字}」"),
                            ));
                        }
                        名 = Some(名字);
                    }
                    if let Some(v) = 选.get("回退") {
                        回退 = match v {
                            Val::Str(s) => s.to_string(),
                            other => {
                                return Err(err(
                                    "类型错误",
                                    format!("「载入」的「回退」要文本，但收到「{}」", display(other)),
                                ))
                            }
                        };
                        if 回退.trim().is_empty() {
                            return Err(err("值错误", "「载入」的「回退」不能是空文本（例如 sans-serif）"));
                        }
                        if 回退.chars().any(|c| c == '"' || c.is_control()) {
                            return Err(err(
                                "值错误",
                                format!("「载入」的「回退」不能带引号 / 控制字符：「{回退}」"),
                            ));
                        }
                    }
                    字重 = 取字重选项("载入", &字体, &选)?;
                }
            }
            // 没起名：按字节算一个稳定名字（同一份字体两次载入同名；不同字体不同名）
            let 名 = 名.unwrap_or_else(|| {
                let mut h: u32 = 0x811c_9dc5;
                for b in &数据 {
                    h ^= *b as u32;
                    h = h.wrapping_mul(0x0100_0193);
                }
                format!("基石字-{h:08x}")
            });
            // OTTO 头 = CFF 轮廓的 OpenType
            let mime = if 数据.len() >= 4 && &数据[..4] == b"OTTO" {
                "font/otf"
            } else {
                "font/ttf"
            };
            let b64 = super::encode::b64_encode_pub(&数据);
            let mut 参 = vec![
                Val::Str(名.as_str().into()),
                Val::Str(mime.into()),
                Val::Str(b64.into()),
                Val::Str(回退.into()),
            ];
            if let Some(w) = 字重 {
                参.push(Val::Str(crate::font::数文本(w).into()));
            }
            super::browser::host_call("载字体", &参)?;
            Ok(Val::Str(名.into()))
        },
    }
}
