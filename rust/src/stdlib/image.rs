//! 标准库 `图像`（Python 侧 `jishi/stdlib/图像.py`，23 个函数：M298 的 14 个 + M302 的 9 个图像处理原语）。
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
//! - **只写 PNG**（`pngenc`；M341 起 IDAT 用真 zlib deflate，两宿主字节不要求相同、像素一致）；BMP 这站没做。
//!
//! ⚠️ 报错文案与 Python 侧**逐字一致**（`check_engines` / 判据会把两宿主的报错对拍）。

use crate::BuiltinHost;
use std::collections::HashMap;
use std::rc::Rc;

use super::{as_text, need, need_range, table, R};
use crate::jint::JInt;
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
/// M341 起 IDAT 用真 zlib deflate（`deflate.rs`）；与 Python 的 zlib 输出
/// 不要求逐字节相同（都合法、解码像素一致、互相能读）。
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


// ---------------------------------------------------------------------------
// M302：图像处理原语（都只收 1 通道：灰度 / 二值）
// ---------------------------------------------------------------------------

/// 9 个图像处理原语只收 1 通道图。文案与 Python 侧逐字一致。
fn 要单通道(名: &str, im: &Img) -> Result<(), JishiError> {
    if im.通道 != 1 {
        return Err(err(
            "值错误",
            format!(
                "「{名}」只收 1 通道图（灰度 / 二值），这张是 {} 通道 —— 先 `图像.灰度(图)` 或 `图像.二值(图, 128)`",
                im.通道
            ),
        ));
    }
    Ok(())
}

/// `卷积` 的选项：`{"边缘": "复制" | "零"}`。
struct 卷积选 {
    零: bool,
}

fn 取卷积选项(v: Option<&Val>) -> Result<卷积选, JishiError> {
    let mut 零 = false;
    let d = match v {
        None | Some(Val::None_) => return Ok(卷积选 { 零 }),
        Some(Val::Dict(d)) => d,
        Some(other) => {
            return Err(err(
                "类型错误",
                format!(
                    "「卷积」的「选项」要字典（如 {{\"边缘\": \"复制\"}}），但收到「{}」",
                    display(other)
                ),
            ))
        }
    };
    let 项们: Vec<(Val, Val)> = d.borrow().iter().cloned().collect();
    for (k, x) in 项们 {
        let 键 = match &k {
            Val::Str(s) => s.to_string(),
            other => display(other),
        };
        match 键.as_str() {
            "边缘" => {
                let 值 = match &x {
                    Val::Str(s) => s.to_string(),
                    other => display(other),
                };
                match 值.as_str() {
                    "复制" => 零 = false,
                    "零" => 零 = true,
                    _ => {
                        return Err(err(
                            "值错误",
                            format!("「卷积」的「边缘」只认「复制」/「零」，但收到「{值}」"),
                        ))
                    }
                }
            }
            other => {
                return Err(err(
                    "值错误",
                    format!("「卷积」的「选项」里有不认识的键「{other}」（只有：边缘）"),
                ))
            }
        }
    }
    Ok(卷积选 { 零 })
}

/// 卷积核：二维数字列表（奇数行 × 奇数列）。返回 `(高, 宽, 行优先的 f64)`。
fn 取卷积核(v: Option<&Val>) -> Result<(usize, usize, Vec<f64>), JishiError> {
    let 外层 = match v {
        Some(Val::List(l)) => l.borrow().clone(),
        Some(other) => {
            return Err(err(
                "类型错误",
                format!(
                    "「卷积」的「核」要二维列表（每行一样长），但收到「{}」（{}）",
                    display(other),
                    type_label(other)
                ),
            ))
        }
        None => {
            return Err(err(
                "类型错误",
                "「卷积」的「核」要二维列表（每行一样长），但没给",
            ))
        }
    };
    if 外层.is_empty() {
        return Err(err("值错误", "「卷积」的「核」不能为空"));
    }
    let mut 行们: Vec<Vec<f64>> = Vec::with_capacity(外层.len());
    let mut 宽: Option<usize> = None;
    for (i, row) in 外层.iter().enumerate() {
        let 行值 = match row {
            Val::List(r) => r.borrow().clone(),
            other => {
                return Err(err(
                    "类型错误",
                    format!(
                        "「卷积」的「核」第 {} 行要是列表，但收到「{}」（{}）",
                        i + 1,
                        display(other),
                        type_label(other)
                    ),
                ))
            }
        };
        if 行值.is_empty() {
            return Err(err("值错误", "「卷积」的「核」不能为空"));
        }
        match 宽 {
            None => 宽 = Some(行值.len()),
            Some(w) if w != 行值.len() => {
                return Err(err(
                    "值错误",
                    format!(
                        "「卷积」的「核」每行要一样长（第 {} 行是 {} 个，第一行是 {} 个）",
                        i + 1,
                        行值.len(),
                        w
                    ),
                ))
            }
            _ => {}
        }
        let mut 数行 = Vec::with_capacity(行值.len());
        for cell in 行值.iter() {
            let x = match cell {
                Val::Int(n) => n.get() as f64,
                Val::Float(f) => *f,
                other => {
                    return Err(err(
                        "类型错误",
                        format!(
                            "「卷积」的「核」里每一项要是数字，但收到「{}」（{}）",
                            display(other),
                            type_label(other)
                        ),
                    ))
                }
            };
            if !x.is_finite() {
                return Err(err("值错误", "「卷积」的「核」里每一项要是有限数字"));
            }
            数行.push(x);
        }
        行们.push(数行);
    }
    let kh = 行们.len();
    let kw = 宽.unwrap_or(0);
    if kh % 2 == 0 || kw % 2 == 0 {
        return Err(err(
            "值错误",
            format!("「卷积」的核要奇数尺寸（现在是 {kh}×{kw}）"),
        ));
    }
    let mut 核 = Vec::with_capacity(kh * kw);
    for 行 in 行们 {
        核.extend(行);
    }
    Ok((kh, kw, 核))
}

/// 卷积（1 通道）。内核按行优先；边界「复制」= 夹到边缘，「零」= 出界算 0。
fn 卷积图(im: &Img, kh: usize, kw: usize, 核: &[f64], 零填充: bool) -> Img {
    let w = im.宽 as usize;
    let h = im.高 as usize;
    let 半高 = (kh / 2) as i64;
    let 半宽 = (kw / 2) as i64;
    let mut 出 = Vec::with_capacity(w * h);
    for y in 0..h {
        for x in 0..w {
            let mut 和 = 0.0f64;
            for ky in 0..kh {
                let sy = y as i64 + ky as i64 - 半高;
                let cy = sy.clamp(0, h as i64 - 1) as usize;
                for kx in 0..kw {
                    let sx = x as i64 + kx as i64 - 半宽;
                    let 像素 = if 零填充 && (sx < 0 || sx >= w as i64 || sy < 0 || sy >= h as i64)
                    {
                        0.0
                    } else {
                        let cx = sx.clamp(0, w as i64 - 1) as usize;
                        im.像素[cy * w + cx] as f64
                    };
                    和 += 像素 * 核[ky * kw + kx];
                }
            }
            // 四舍五入（半上去），再夹到 0..255 —— 两宿主同一个 floor(x+0.5)
            let v = (和 + 0.5).floor();
            出.push(v.clamp(0.0, 255.0) as u8);
        }
    }
    Img { 宽: im.宽, 高: im.高, 通道: 1, 像素: 出 }
}

/// 形态学核大小：正奇数（默认 3）。上限 999（防止一句 10^9 把机器拖死）。
fn 取核大小(名: &str, args: &[Val]) -> Result<usize, JishiError> {
    match args.get(1) {
        None | Some(Val::None_) => Ok(3),
        Some(Val::Int(x)) => {
            let n = x.get();
            if n <= 0 || n % 2 == 0 {
                return Err(err("值错误", format!("「{名}」的「核」要正奇数（收到 {n}）")));
            }
            if n > 999 {
                return Err(err(
                    "值错误",
                    format!("「{名}」的「核」太大（收到 {n}，上限 999）"),
                ));
            }
            Ok(n as usize)
        }
        Some(other) => Err(err(
            "类型错误",
            format!(
                "「{名}」的「核」要正奇数（如 3 / 5 / 7），但收到「{}」（{}）",
                display(other),
                type_label(other)
            ),
        )),
    }
}

/// 一次形态学（灰度 min/max；二值就退化成「全是墨 / 有墨」）。边界复制。
fn 形态一次(im: &Img, r: usize, 膨胀: bool) -> Img {
    let w = im.宽 as usize;
    let h = im.高 as usize;
    let ri = r as i64;
    let mut 出 = Vec::with_capacity(w * h);
    for y in 0..h {
        for x in 0..w {
            let mut 极: u8 = if 膨胀 { 0 } else { 255 };
            for dy in -ri..=ri {
                let sy = (y as i64 + dy).clamp(0, h as i64 - 1) as usize;
                for dx in -ri..=ri {
                    let sx = (x as i64 + dx).clamp(0, w as i64 - 1) as usize;
                    let v = im.像素[sy * w + sx];
                    if 膨胀 {
                        if v > 极 {
                            极 = v;
                        }
                    } else if v < 极 {
                        极 = v;
                    }
                }
            }
            出.push(极);
        }
    }
    Img { 宽: im.宽, 高: im.高, 通道: 1, 像素: 出 }
}

/// 连通域标记（前景 = 非零）。返回 `(个数, 标注, 各块面积)`；标注按行优先发现顺序 1..n。
fn 连通域图(im: &Img, 连通: u8) -> Result<(u32, Img, Vec<i128>), JishiError> {
    let w = im.宽 as usize;
    let h = im.高 as usize;
    let mut 标 = vec![0u32; w * h];
    let mut 面积们: Vec<i128> = Vec::new();
    let mut 个数 = 0u32;
    let mut 栈: Vec<usize> = Vec::new();
    let 邻8: [(i64, i64); 8] =
        [(-1, -1), (0, -1), (1, -1), (-1, 0), (1, 0), (-1, 1), (0, 1), (1, 1)];
    let 邻4: [(i64, i64); 4] = [(-1, 0), (1, 0), (0, -1), (0, 1)];
    for p in 0..w * h {
        if im.像素[p] != 0 && 标[p] == 0 {
            个数 += 1;
            let 标号 = 个数;
            标[p] = 标号;
            栈.clear();
            栈.push(p);
            let mut 面积 = 0i128;
            while let Some(q) = 栈.pop() {
                面积 += 1;
                let qy = (q / w) as i64;
                let qx = (q % w) as i64;
                let 邻们: &[(i64, i64)] = if 连通 == 8 { &邻8 } else { &邻4 };
                for (dy, dx) in 邻们 {
                    let ny = qy + dy;
                    let nx = qx + dx;
                    if ny < 0 || ny >= h as i64 || nx < 0 || nx >= w as i64 {
                        continue;
                    }
                    let np = ny as usize * w + nx as usize;
                    if im.像素[np] != 0 && 标[np] == 0 {
                        标[np] = 标号;
                        栈.push(np);
                    }
                }
            }
            面积们.push(面积);
        }
    }
    if 个数 > 255 {
        return Err(err(
            "值错误",
            format!("「连通域」的连通块有 {个数} 个，超过 1 通道标注图的上限 255"),
        ));
    }
    let 像素: Vec<u8> = 标.iter().map(|&x| x as u8).collect();
    Ok((个数, Img { 宽: im.宽, 高: im.高, 通道: 1, 像素 }, 面积们))
}

/// 4 连通地把 `栈` 里的背景像素泛洪完（调用前已经标过 `见`）。
fn 泛洪背景(im: &Img, 见: &mut Vec<bool>, 栈: &mut Vec<usize>) {
    let w = im.宽 as usize;
    let h = im.高 as usize;
    let 邻4: [(i64, i64); 4] = [(-1, 0), (1, 0), (0, -1), (0, 1)];
    while let Some(q) = 栈.pop() {
        let qy = (q / w) as i64;
        let qx = (q % w) as i64;
        for (dy, dx) in 邻4 {
            let ny = qy + dy;
            let nx = qx + dx;
            if ny < 0 || ny >= h as i64 || nx < 0 || nx >= w as i64 {
                continue;
            }
            let np = ny as usize * w + nx as usize;
            if im.像素[np] == 0 && !见[np] {
                见[np] = true;
                栈.push(np);
            }
        }
    }
}

/// 孔洞数：背景（像素 == 0）的 4 连通块里，**不碰边框**的那些（与数据集同一口径）。
fn 孔洞计(im: &Img) -> i128 {
    let w = im.宽 as usize;
    let h = im.高 as usize;
    let mut 见 = vec![false; w * h];
    let mut 栈: Vec<usize> = Vec::new();
    // 先把边框上的背景像素全标上（等价于从外面泛洪）
    for x in 0..w {
        for y in [0usize, h - 1] {
            let p = y * w + x;
            if im.像素[p] == 0 && !见[p] {
                见[p] = true;
                栈.push(p);
            }
        }
    }
    for y in 0..h {
        for x in [0usize, w - 1] {
            let p = y * w + x;
            if im.像素[p] == 0 && !见[p] {
                见[p] = true;
                栈.push(p);
            }
        }
    }
    泛洪背景(im, &mut 见, &mut 栈);
    let mut 孔 = 0i128;
    for p in 0..w * h {
        if im.像素[p] == 0 && !见[p] {
            孔 += 1;
            见[p] = true;
            栈.push(p);
            泛洪背景(im, &mut 见, &mut 栈);
        }
    }
    孔
}

/// 投影/行谱：沿一个方向逐行（或逐列）统计。
/// `方式` = `墨量`（非零像素数）/ `段数`（连续墨段数）/ `最长段`（最长连续墨段）。
fn 投影值(im: &Img, 轴: &str, 方式: &str) -> Vec<i128> {
    let w = im.宽 as usize;
    let h = im.高 as usize;
    let 按行 = 轴 == "行";
    let 外长 = if 按行 { h } else { w };
    let 内长 = if 按行 { w } else { h };
    let mut 出 = Vec::with_capacity(外长);
    for i in 0..外长 {
        let mut 墨 = 0i128;
        let mut 段 = 0i128;
        let mut 最长 = 0i128;
        let mut 当前 = 0i128;
        let mut 前墨 = false;
        for j in 0..内长 {
            let p = if 按行 { i * w + j } else { j * w + i };
            let 亮 = im.像素[p] != 0;
            if 亮 {
                墨 += 1;
                当前 += 1;
                if !前墨 {
                    段 += 1;
                }
                if 当前 > 最长 {
                    最长 = 当前;
                }
            } else {
                当前 = 0;
            }
            前墨 = 亮;
        }
        出.push(match 方式 {
            "段数" => 段,
            "最长段" => 最长,
            _ => 墨,
        });
    }
    出
}

/// Zhang-Suen 细化（二值，非零当墨）：两轮子迭代直到不再删像素。边界外按 0。
fn 细化图(im: &Img) -> Img {
    let w = im.宽 as usize;
    let h = im.高 as usize;
    let mut 图: Vec<u8> = im.像素.iter().map(|&v| if v != 0 { 1 } else { 0 }).collect();
    let mut 已改;
    loop {
        已改 = false;
        for 步 in 0..2 {
            let 源 = 图.clone();
            let mut 删: Vec<usize> = Vec::new();
            if w >= 3 && h >= 3 {
                for y in 1..h - 1 {
                    for x in 1..w - 1 {
                        let p = y * w + x;
                        if 源[p] == 0 {
                            continue;
                        }
                        let p2 = 源[(y - 1) * w + x];
                        let p3 = 源[(y - 1) * w + x + 1];
                        let p4 = 源[y * w + x + 1];
                        let p5 = 源[(y + 1) * w + x + 1];
                        let p6 = 源[(y + 1) * w + x];
                        let p7 = 源[(y + 1) * w + x - 1];
                        let p8 = 源[y * w + x - 1];
                        let p9 = 源[(y - 1) * w + x - 1];
                        let b = p2 + p3 + p4 + p5 + p6 + p7 + p8 + p9;
                        if !(2..=6).contains(&b) {
                            continue;
                        }
                        let 序 = [p2, p3, p4, p5, p6, p7, p8, p9, p2];
                        let mut a = 0u8;
                        for i in 0..8 {
                            if 序[i] == 0 && 序[i + 1] == 1 {
                                a += 1;
                            }
                        }
                        if a != 1 {
                            continue;
                        }
                        let 可删 = if 步 == 0 {
                            p2 * p4 * p6 == 0 && p4 * p6 * p8 == 0
                        } else {
                            p2 * p4 * p8 == 0 && p2 * p6 * p8 == 0
                        };
                        if 可删 {
                            删.push(p);
                        }
                    }
                }
            }
            if !删.is_empty() {
                已改 = true;
                for p in 删 {
                    图[p] = 0;
                }
            }
        }
        if !已改 {
            break;
        }
    }
    let 像素: Vec<u8> = 图.iter().map(|&v| if v != 0 { 255 } else { 0 }).collect();
    Img { 宽: im.宽, 高: im.高, 通道: 1, 像素 }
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
        // ---- M302：图像处理原语（都只收 1 通道图） ----
        "卷积" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need_range("卷积", args, 2, 3)?;
            let im = 取图("卷积", args, 0)?;
            要单通道("卷积", &im)?;
            let (kh, kw, 核) = 取卷积核(args.get(1))?;
            let 选 = 取卷积选项(args.get(2))?;
            let 出 = 卷积图(&im, kh, kw, &核, 选.零);
            Ok(image_new(出.宽, 出.高, 出.通道, 出.像素))
        },
        "腐蚀" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need_range("腐蚀", args, 1, 2)?;
            let im = 取图("腐蚀", args, 0)?;
            要单通道("腐蚀", &im)?;
            let n = 取核大小("腐蚀", args)?;
            let 出 = 形态一次(&im, n / 2, false);
            Ok(image_new(出.宽, 出.高, 出.通道, 出.像素))
        },
        "膨胀" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need_range("膨胀", args, 1, 2)?;
            let im = 取图("膨胀", args, 0)?;
            要单通道("膨胀", &im)?;
            let n = 取核大小("膨胀", args)?;
            let 出 = 形态一次(&im, n / 2, true);
            Ok(image_new(出.宽, 出.高, 出.通道, 出.像素))
        },
        "开" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need_range("开", args, 1, 2)?;
            let im = 取图("开", args, 0)?;
            要单通道("开", &im)?;
            let n = 取核大小("开", args)?;
            let 出 = 形态一次(&形态一次(&im, n / 2, false), n / 2, true);
            Ok(image_new(出.宽, 出.高, 出.通道, 出.像素))
        },
        "闭" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need_range("闭", args, 1, 2)?;
            let im = 取图("闭", args, 0)?;
            要单通道("闭", &im)?;
            let n = 取核大小("闭", args)?;
            let 出 = 形态一次(&形态一次(&im, n / 2, true), n / 2, false);
            Ok(image_new(出.宽, 出.高, 出.通道, 出.像素))
        },
        "连通域" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need_range("连通域", args, 1, 2)?;
            let im = 取图("连通域", args, 0)?;
            要单通道("连通域", &im)?;
            let 连通: u8 = match args.get(1) {
                None | Some(Val::None_) => 8,
                Some(Val::Int(x)) => {
                    let n = x.get();
                    if n == 4 {
                        4
                    } else if n == 8 {
                        8
                    } else {
                        return Err(err(
                            "值错误",
                            format!("「连通域」的「连通」只认 4 或 8，但收到 {n}"),
                        ));
                    }
                }
                Some(other) => {
                    return Err(err(
                        "类型错误",
                        format!(
                            "「连通域」的「连通」要整数 4 或 8，但收到「{}」（{}）",
                            display(other),
                            type_label(other)
                        ),
                    ))
                }
            };
            let (个数, 标注, 面积们) = 连通域图(&im, 连通)?;
            let 面积表: Vec<Val> = 面积们.iter().map(|&n| Val::Int(JInt::new(n))).collect();
            Ok(crate::dict_new(vec![
                (Val::Str("个数".into()), Val::Int(JInt::new(个数 as i128))),
                (Val::Str("标注图".into()), image_new(标注.宽, 标注.高, 标注.通道, 标注.像素)),
                (Val::Str("各块面积".into()), crate::list_new(面积表)),
            ]))
        },
        "孔洞数" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need("孔洞数", args, 1)?;
            let im = 取图("孔洞数", args, 0)?;
            要单通道("孔洞数", &im)?;
            Ok(Val::Int(JInt::new(孔洞计(&im))))
        },
        "投影" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need_range("投影", args, 2, 3)?;
            let im = 取图("投影", args, 0)?;
            要单通道("投影", &im)?;
            let 轴 = match &args[1] {
                Val::Str(s) => s.to_string(),
                other => {
                    return Err(err(
                        "类型错误",
                        format!(
                            "「投影」的「轴」只认「行」/「列」，但收到「{}」（{}）",
                            display(other),
                            type_label(other)
                        ),
                    ))
                }
            };
            if 轴 != "行" && 轴 != "列" {
                return Err(err(
                    "值错误",
                    format!("「投影」的「轴」只认「行」/「列」，但收到「{轴}」"),
                ));
            }
            let 方式 = match args.get(2) {
                None | Some(Val::None_) => "墨量".to_string(),
                Some(Val::Str(s)) => s.to_string(),
                Some(other) => {
                    return Err(err(
                        "类型错误",
                        format!(
                            "「投影」的「方式」只认「墨量」/「段数」/「最长段」，但收到「{}」（{}）",
                            display(other),
                            type_label(other)
                        ),
                    ))
                }
            };
            if !matches!(方式.as_str(), "墨量" | "段数" | "最长段") {
                return Err(err(
                    "值错误",
                    format!("「投影」的「方式」只认「墨量」/「段数」/「最长段」，但收到「{方式}」"),
                ));
            }
            let 值们 = 投影值(&im, &轴, &方式);
            let 表: Vec<Val> = 值们.iter().map(|&n| Val::Int(JInt::new(n))).collect();
            Ok(crate::list_new(表))
        },
        "细化" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need("细化", args, 1)?;
            let im = 取图("细化", args, 0)?;
            要单通道("细化", &im)?;
            let 出 = 细化图(&im);
            Ok(image_new(出.宽, 出.高, 出.通道, 出.像素))
        },
    }
}
