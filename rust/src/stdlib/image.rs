//! 标准库 `图像`（Python 侧 `jishi/stdlib/图像.py`，14 个函数）。
//!
//! M298：给语言一个**值类型** `图像`（宽 / 高 / 通道 / 像素，不可变）。
//! 设计取舍见 `docs/设计决策.md` D150 与 `docs/路径图-0.4.x.md` §7.3。
//!
//! ## 几条定下来的口径（Python 侧必须逐字一致）
//!
//! - **通道只有两种**：`4`（RGBA，8 位）与 `1`（灰度，8 位）。
//!   `读` 进来的 PNG 一律是 4 通道（`pngdec` 的输出就是 RGBA）；
//!   `灰度(…)` / `二值(…)` / `新建(宽, 高, 灰度值)` 给 1 通道。
//! - **`取像素` 一律给 `[红, 绿, 蓝, 透明]` 四个数**（灰度图也给四元：`[v, v, v, 255]`）——
//!   调用方不用先问「你这张图几个通道」再决定下标。
//! - **`下采样` 是面积平均**（按覆盖面积加权，不是抽点）；**`放大` 是最近邻**。
//!   面积加权全用**整数**算（单位 1/(目标宽×目标高)），两宿主的舍入不可能不同。
//! - **`灰度` 用 ITU-R 601**：`(299R + 587G + 114B + 500) / 1000`（整数，四舍五入）——
//!   与 PIL 的 `convert("L")` 同一条式子。
//! - **只写 PNG**（`pngenc` 的 stored 块，两宿主逐字节相同）；BMP 这站没做。
//!
//! ⚠️ 报错文案与 Python 侧**逐字一致**（`check_engines` / 判据会把两宿主的报错对拍）。

use crate::BuiltinHost;
use std::collections::HashMap;
use std::rc::Rc;

use super::{as_text, need, need_range, table, R};
use crate::{display, err, type_label, JishiError, Val};

/// 宽×高的上限（再大就 4 亿字节了）。两宿主同一条数。
pub(crate) const 像素上限: u64 = 100_000_000;

/// 一张图：宽、高、通道（1 = 灰度 / 4 = RGBA）、逐行紧排的像素。
#[derive(Clone, Debug, PartialEq, Eq, Hash)]
pub(crate) struct Img {
    pub(crate) 宽: u32,
    pub(crate) 高: u32,
    pub(crate) 通道: u8,
    pub(crate) 像素: Vec<u8>,
}

impl Img {
    /// `打印(图)` / 报错里的显示 —— 与 Python 的 `__repr__` 逐字一致。
    pub(crate) fn 显示(&self) -> String {
        format!("<图像 {}x{} {}通道>", self.宽, self.高, self.通道)
    }
}

/// 造一个图像值。
pub(crate) fn image_new(宽: u32, 高: u32, 通道: u8, 像素: Vec<u8>) -> Val {
    Val::Image(Rc::new(Img { 宽, 高, 通道, 像素 }))
}

/// 取第 `i` 个参数当图像。文案与 Python `_取图` 逐字一致。
fn 取图(名: &str, args: &[Val], i: usize) -> Result<Rc<Img>, JishiError> {
    match args.get(i) {
        Some(Val::Image(im)) => Ok(Rc::clone(im)),
        Some(other) => Err(err(
            "类型错误",
            format!("「{名}」要一个图像，但收到「{}」（{}）", display(other), type_label(other)),
        )),
        None => Err(err("类型错误", format!("「{名}」要一个图像，但没给"))),
    }
}

/// 取正整数（宽 / 高 / 目标尺寸）。
fn 取正数(名: &str, 参: &str, args: &[Val], i: usize) -> Result<u32, JishiError> {
    let v = match args.get(i) {
        Some(v) => v,
        None => return Err(err("类型错误", format!("「{名}」缺少参数「{参}」"))),
    };
    let n = match v {
        Val::Int(x) => x.get(),
        other => {
            return Err(err(
                "类型错误",
                format!("「{名}」的「{参}」要是正整数，但收到「{}」（{}）",
                        display(other), type_label(other)),
            ))
        }
    };
    if n <= 0 {
        return Err(err("值错误", format!("「{名}」的「{参}」要大于 0（收到 {n}）")));
    }
    if n > u32::MAX as i128 {
        return Err(err("值错误", format!("「{名}」的「{参}」太大（收到 {n}）")));
    }
    Ok(n as u32)
}

/// 宽×高不能超上限（防止一句 `图像.新建(999999, 999999)` 把内存吃光）。
fn 查大小(名: &str, 宽: u32, 高: u32) -> Result<(), JishiError> {
    let 总 = 宽 as u64 * 高 as u64;
    if 总 > 像素上限 {
        return Err(err(
            "值错误",
            format!("「{名}」太大：{宽}×{高} = {总} 个像素，超过上限 {像素上限}"),
        ));
    }
    Ok(())
}

/// 0–255 的整数。
fn 取字节值(名: &str, 什么: &str, v: &Val) -> Result<u8, JishiError> {
    let n = match v {
        Val::Int(x) => x.get(),
        other => {
            return Err(err(
                "值错误",
                format!("{什么}要 0–255 的整数，但收到「{}」", display(other)),
            ))
        }
    };
    if !(0..=255).contains(&n) {
        return Err(err(
            "值错误",
            format!("{什么}要在 0–255 之间（收到 {n}）"),
        ));
    }
    Ok(n as u8)
}

/// 编码成 PNG 字节（1 通道先展开成 RGBA，再走 `pngenc::编码_rgba`）。
/// 两宿主的输出**逐字节相同**（pngenc 用 stored 块 + 过滤器 0）。
fn 编码_png(im: &Img) -> Result<Vec<u8>, JishiError> {
    let rgba: Vec<u8> = if im.通道 == 4 {
        im.像素.clone()
    } else {
        let mut v = Vec::with_capacity(im.像素.len() * 4);
        for &g in &im.像素 {
            v.extend_from_slice(&[g, g, g, 255]);
        }
        v
    };
    crate::pngenc::编码_rgba(im.宽, im.高, &rgba)
        .ok_or_else(|| err("值错误", format!("图像编码失败（{}×{}）", im.宽, im.高)))
}

/// 「到字节」的格式参数：只认 PNG。
fn 取格式(args: &[Val], 名: &str) -> Result<(), JishiError> {
    let v = match args.get(1) {
        None | Some(Val::None_) => return Ok(()),
        Some(v) => v,
    };
    let s = match v {
        Val::Str(s) => s.to_string(),
        other => {
            return Err(err(
                "类型错误",
                format!("「{名}」的格式要文本，但收到「{}」（{}）", display(other), type_label(other)),
            ))
        }
    };
    if s.eq_ignore_ascii_case("png") {
        Ok(())
    } else {
        Err(err("值错误", format!("「{名}」只认「PNG」（收到「{s}」）")))
    }
}

/// **面积平均**：`目标` 尺寸的每个像素对原图求「覆盖面积加权平均」（纯整数）。
///
/// 坐标系：原图第 `i` 个格子在 1/目标宽 的单位下占 `[i*目标宽, (i+1)*目标宽)`；
/// 目标第 `t` 格占 `[t*原宽, (t+1)*原宽)` —— 两者交叠长度就是权重。
/// 每行权重和恰是 `原宽`，每列恰是 `原高` ⇒ 总权重 `原宽×原高`（与 t 无关），
/// 于是 `(加权和 + 总权重/2) / 总权重` 就是四舍五入的整数平均。
/// 两宿主照这条式子各写一遍，结果**必相同**（没有任何浮点）。
fn 面积平均(im: &Img, 新宽: u32, 新高: u32) -> Img {
    let (w, h, c) = (im.宽 as usize, im.高 as usize, im.通道 as usize);
    let (nw, nh) = (新宽 as usize, 新高 as usize);
    let mut 出 = vec![0u8; nw * nh * c];
    // 每个目标列对原列的 (原列, 权重) 表；每个目标行同理
    let mut 列权: Vec<Vec<(usize, u64)>> = Vec::with_capacity(nw);
    for tx in 0..nw {
        let 起 = tx * w;
        let 止 = 起 + w;
        let mut v = Vec::new();
        for i in 0..w {
            let a = i * nw;
            let b = a + nw;
            let 交 = 止.min(b).saturating_sub(起.max(a));
            if 交 > 0 {
                v.push((i, 交 as u64));
            }
        }
        列权.push(v);
    }
    let mut 行权: Vec<Vec<(usize, u64)>> = Vec::with_capacity(nh);
    for ty in 0..nh {
        let 起 = ty * h;
        let 止 = 起 + h;
        let mut v = Vec::new();
        for j in 0..h {
            let a = j * nh;
            let b = a + nh;
            let 交 = 止.min(b).saturating_sub(起.max(a));
            if 交 > 0 {
                v.push((j, 交 as u64));
            }
        }
        行权.push(v);
    }
    let 总权 = (w as u64) * (h as u64);
    let 半 = 总权 / 2;
    for ty in 0..nh {
        for tx in 0..nw {
            let 基 = (ty * nw + tx) * c;
            for ch in 0..c {
                let mut 和: u64 = 0;
                for &(j, wy) in &行权[ty] {
                    let 行基 = (j * w) * c;
                    for &(i, wx) in &列权[tx] {
                        和 += im.像素[行基 + i * c + ch] as u64 * wx * wy;
                    }
                }
                出[基 + ch] = ((和 + 半) / 总权) as u8;
            }
        }
    }
    Img { 宽: 新宽, 高: 新高, 通道: im.通道, 像素: 出 }
}

/// **最近邻**放大：目标 (x, y) 取原图 `(x*原宽/新宽, y*原高/新高)`（向下取整）。
fn 最近邻(im: &Img, 新宽: u32, 新高: u32) -> Img {
    let (w, h, c) = (im.宽 as usize, im.高 as usize, im.通道 as usize);
    let (nw, nh) = (新宽 as usize, 新高 as usize);
    let mut 出 = vec![0u8; nw * nh * c];
    for ty in 0..nh {
        let sy = ty * h / nh;
        for tx in 0..nw {
            let sx = tx * w / nw;
            let 源 = (sy * w + sx) * c;
            let 目标 = (ty * nw + tx) * c;
            出[目标..目标 + c].copy_from_slice(&im.像素[源..源 + c]);
        }
    }
    Img { 宽: 新宽, 高: 新高, 通道: im.通道, 像素: 出 }
}

/// 灰度公式（ITU-R 601，四舍五入）：`(299R + 587G + 114B + 500) / 1000`。
pub(crate) fn 亮度(r: u8, g: u8, b: u8) -> u8 {
    ((299u32 * r as u32 + 587 * g as u32 + 114 * b as u32 + 500) / 1000) as u8
}

/// 转 1 通道灰度（已是 1 通道就原样复制）。
fn 转灰度(im: &Img) -> Img {
    if im.通道 == 1 {
        return im.clone();
    }
    let mut 出 = Vec::with_capacity(im.像素.len() / 4);
    for p in im.像素.chunks_exact(4) {
        出.push(亮度(p[0], p[1], p[2]));
    }
    Img { 宽: im.宽, 高: im.高, 通道: 1, 像素: 出 }
}

pub(crate) fn module() -> HashMap<String, Val> {
    table! { "图像";
        "读" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need("读", args, 1)?;
            let p = match &args[0] {
                Val::Str(s) => s.to_string(),
                other => return Err(err(
                    "类型错误",
                    format!("「读」的路径要文本，但收到「{}」（{}）", display(other), type_label(other)),
                )),
            };
            let 数据 = match std::fs::read(&p) {
                Ok(b) => b,
                Err(e) if e.kind() == std::io::ErrorKind::NotFound => {
                    return Err(err("文件错误", format!("找不到文件「{p}」")))
                }
                Err(_) => return Err(err("文件错误", format!("文件「{p}」读不出来"))),
            };
            let 图 = crate::pngdec::解码(&数据, &p)
                .map_err(|m| err("文件错误", m))?;
            Ok(image_new(图.宽, 图.高, 4, 图.rgba))
        },
        "写" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need("写", args, 2)?;
            let im = 取图("写", args, 0)?;
            let p = match &args[1] {
                Val::Str(s) => s.to_string(),
                other => return Err(err(
                    "类型错误",
                    format!("「写」的路径要文本，但收到「{}」（{}）", display(other), type_label(other)),
                )),
            };
            // 只写 PNG：给了别的扩展名就**明确报错**，不去写一个「.bmp 里装着 PNG」的坑
            if let Some(点) = p.rfind('.') {
                let 扩展 = &p[点 + 1..];
                if !扩展.contains('/') && !扩展.contains('\\') && !扩展.eq_ignore_ascii_case("png") {
                    return Err(err(
                        "值错误",
                        format!("「写」只写 PNG；路径「{p}」的扩展名是「{扩展}」"),
                    ));
                }
            }
            let 字节 = 编码_png(&im)?;
            std::fs::write(&p, &字节)
                .map_err(|e| err("文件错误", format!("写「{p}」失败：{e}")))?;
            Ok(Val::None_)
        },
        "到字节" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need_range("到字节", args, 1, 2)?;
            let im = 取图("到字节", args, 0)?;
            取格式(args, "到字节")?;
            let 字节 = 编码_png(&im)?;
            Ok(Val::Bytes(Rc::new(字节)))
        },
        "新建" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need_range("新建", args, 2, 3)?;
            let 宽 = 取正数("新建", "宽", args, 0)?;
            let 高 = 取正数("新建", "高", args, 1)?;
            查大小("新建", 宽, 高)?;
            let 颜色 = args.get(2);
            let (通道, 分量): (u8, Vec<u8>) = match 颜色 {
                None | Some(Val::None_) => (4, vec![0, 0, 0, 0]),
                Some(Val::Int(x)) => {
                    let g = 取字节值("新建", "颜色", &Val::Int(*x))?;
                    (1, vec![g])
                }
                Some(Val::List(l)) => {
                    let v = l.borrow();
                    match v.len() {
                        3 => {
                            let mut c = Vec::with_capacity(4);
                            for x in v.iter() { c.push(取字节值("新建", "颜色里的每一项", x)?); }
                            c.push(255);
                            (4, c)
                        }
                        4 => {
                            let mut c = Vec::with_capacity(4);
                            for x in v.iter() { c.push(取字节值("新建", "颜色里的每一项", x)?); }
                            (4, c)
                        }
                        _ => {
                            return Err(err(
                                "值错误",
                                format!("颜色要 3 或 4 个数（[红, 绿, 蓝] / [红, 绿, 蓝, 透明]），但给了 {} 个", v.len()),
                            ))
                        }
                    }
                }
                Some(other) => {
                    return Err(err(
                        "值错误",
                        format!("颜色要 [红, 绿, 蓝] / [红, 绿, 蓝, 透明] 或单个 0–255 的整数（灰度），但收到「{}」", display(other)),
                    ))
                }
            };
            let n = 宽 as usize * 高 as usize;
            let mut 像素 = Vec::with_capacity(n * 分量.len());
            let 分量长 = 分量.len();
            for _ in 0..n {
                像素.extend_from_slice(&分量);
            }
            let _ = 分量长;
            Ok(image_new(宽, 高, 通道, 像素))
        },
        "从字节" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need_range("从字节", args, 3, 4)?;
            let 宽 = 取正数("从字节", "宽", args, 0)?;
            let 高 = 取正数("从字节", "高", args, 1)?;
            查大小("从字节", 宽, 高)?;
            let 字节 = match &args[2] {
                Val::Bytes(b) => b.clone(),
                other => return Err(err(
                    "类型错误",
                    format!("「从字节」的第 3 个参数要字节，但收到「{}」（{}）", display(other), type_label(other)),
                )),
            };
            let 通道 = match args.get(3) {
                None | Some(Val::None_) => 4u8,
                Some(Val::Int(x)) => match x.get() { 1 => 1u8, 4 => 4u8, n => {
                    return Err(err("值错误", format!("「从字节」的通道只能是 1 或 4，收到 {n}")))
                } },
                Some(other) => return Err(err(
                    "值错误",
                    format!("「从字节」的通道只能是 1 或 4，收到「{}」", display(other)),
                )),
            };
            let 期望 = 宽 as usize * 高 as usize * 通道 as usize;
            if 字节.len() != 期望 {
                return Err(err(
                    "值错误",
                    format!("字节个数不对：宽 {宽} × 高 {高} × 通道 {通道} = {期望}，但收到 {} 个字节", 字节.len()),
                ));
            }
            Ok(image_new(宽, 高, 通道, 字节.as_ref().clone()))
        },
        "宽" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need("宽", args, 1)?;
            Ok(Val::Int(crate::jint::JInt::new(取图("宽", args, 0)?.宽 as i128)))
        },
        "高" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need("高", args, 1)?;
            Ok(Val::Int(crate::jint::JInt::new(取图("高", args, 0)?.高 as i128)))
        },
        "通道" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need("通道", args, 1)?;
            Ok(Val::Int(crate::jint::JInt::new(取图("通道", args, 0)?.通道 as i128)))
        },
        "取像素" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need("取像素", args, 3)?;
            let im = 取图("取像素", args, 0)?;
            let 取整 = |v: &Val, 参: &str| -> Result<i128, JishiError> {
                match v {
                    Val::Int(x) => Ok(x.get()),
                    other => Err(err(
                        "类型错误",
                        format!("「取像素」的「{参}」要是整数，但收到「{}」（{}）", display(other), type_label(other)),
                    )),
                }
            };
            let x = 取整(&args[1], "x")?;
            let y = 取整(&args[2], "y")?;
            if x < 0 || y < 0 || x >= im.宽 as i128 || y >= im.高 as i128 {
                return Err(crate::err_with_hint(
                    "索引错误",
                    format!("像素坐标 ({x}, {y}) 超出图像范围（宽 {}，高 {}）", im.宽, im.高),
                    "坐标从 0 起，左上角是 (0, 0)；x 向右、y 向下".to_string(),
                ));
            }
            let (ux, uy) = (x as usize, y as usize);
            let 四 = |r: u8, g: u8, b: u8, a: u8| -> Val {
                let n = |v: u8| Val::Int(crate::jint::JInt::new(v as i128));
                Val::List(Rc::new(std::cell::RefCell::new(vec![n(r), n(g), n(b), n(a)])))
            };
            let p = if im.通道 == 1 {
                let v = im.像素[uy * im.宽 as usize + ux];
                四(v, v, v, 255)
            } else {
                let i = (uy * im.宽 as usize + ux) * 4;
                四(im.像素[i], im.像素[i + 1], im.像素[i + 2], im.像素[i + 3])
            };
            Ok(p)
        },
        "像素字节" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need("像素字节", args, 1)?;
            let im = 取图("像素字节", args, 0)?;
            Ok(Val::Bytes(Rc::new(im.像素.clone())))
        },
        "下采样" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need("下采样", args, 3)?;
            let im = 取图("下采样", args, 0)?;
            let 新宽 = 取正数("下采样", "宽", args, 1)?;
            let 新高 = 取正数("下采样", "高", args, 2)?;
            查大小("下采样", 新宽, 新高)?;
            if 新宽 > im.宽 || 新高 > im.高 {
                return Err(err(
                    "值错误",
                    format!("「下采样」只能缩小：{新宽}×{新高} 不能比原图 {}×{} 大（要放大用「图像.放大」）", im.宽, im.高),
                ));
            }
            let 出 = 面积平均(&im, 新宽, 新高);
            Ok(image_new(出.宽, 出.高, 出.通道, 出.像素))
        },
        "放大" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need("放大", args, 3)?;
            let im = 取图("放大", args, 0)?;
            let 新宽 = 取正数("放大", "宽", args, 1)?;
            let 新高 = 取正数("放大", "高", args, 2)?;
            查大小("放大", 新宽, 新高)?;
            if 新宽 < im.宽 || 新高 < im.高 {
                return Err(err(
                    "值错误",
                    format!("「放大」只能放大：{新宽}×{新高} 不能比原图 {}×{} 小（要缩小用「图像.下采样」）", im.宽, im.高),
                ));
            }
            let 出 = 最近邻(&im, 新宽, 新高);
            Ok(image_new(出.宽, 出.高, 出.通道, 出.像素))
        },
        "灰度" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need("灰度", args, 1)?;
            let im = 取图("灰度", args, 0)?;
            let 出 = 转灰度(&im);
            Ok(image_new(出.宽, 出.高, 出.通道, 出.像素))
        },
        "二值" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need_range("二值", args, 1, 2)?;
            let im = 取图("二值", args, 0)?;
            let 阈值: i128 = match args.get(1) {
                None | Some(Val::None_) => 128,
                Some(Val::Int(x)) => x.get(),
                Some(other) => return Err(err(
                    "类型错误",
                    format!("「二值」的阈值要是整数，但收到「{}」（{}）", display(other), type_label(other)),
                )),
            };
            if !(0..=255).contains(&阈值) {
                return Err(err("值错误", format!("「二值」的阈值要在 0–255 之间（收到 {阈值}）")));
            }
            let 灰 = 转灰度(&im);
            let 像素: Vec<u8> = 灰.像素.iter()
                .map(|&v| if v as i128 >= 阈值 { 255 } else { 0 })
                .collect();
            Ok(image_new(灰.宽, 灰.高, 1, 像素))
        },
    }
}
