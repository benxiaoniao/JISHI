//! 字体解析与光栅化（M299；M342 可变实例）—— **零依赖**手写 TrueType。
//!
//! 对应 Python 侧 `oracle/jishi/stdlib/字体.py`（同一套算法，逐函数镜像）。
//! 设计取舍见 `docs/设计决策.md` D151（M342 见 D197）与 `docs/路径图-0.4.x.md` §7.4。
//!
//! ## 解析范围（只做这些，别扩）
//!
//! | 表 | 用途 |
//! |---|---|
//! | `head` / `maxp` / `hhea` / `hmtx` | em、ascent/descent/行距、字形数、字形前进 |
//! | `loca` / `glyf` | TrueType **二次**轮廓（简单 + 复合，含 `ARGS_ARE_XY_VALUES`、三种缩放） |
//! | `cmap` | format 4（BMP）+ format 12（增补平面）；format 6 顺带 |
//! | `fvar` / `gvar` / `avar` / `HVAR` | 可变实例（M342）：`wght` 轴、点增量（IUP）、轴映射、前进映射 |
//!
//! **明确不做**：CFF/CFF2 可变（M300 做静态 CFF）、彩色字体、TrueType hinting
//! （`fpgm`/`prep`/`cvt`）、字距（`GPOS`/`GSUB`）、竖排；`gvar` 只做 `wght` 轴普通实例。
//!
//! ## 光栅化口径（与数据集的金标准对齐）
//!
//! * **字身框（em 方框）等比映射**：em 框 → `尺寸 - 2*边距` 的方块，四周留边距
//!   （默认 `round(尺寸*0.03)`，与 `中文字形数据集/工具/栅格化.ps1` 同一条式子：
//!   `pad = round(目标边*0.03)`）。
//!   🔴 **不是**「裁墨迹包围盒再拉满」—— 那会把「。」放大成圆圈（相对大小是识别信息）。
//! * **非零环绕 + 扫描线**，每像素 **4×4 超采样**（17 级灰度），`抗锯齿=假` 时取像素中心。
//! * 坐标全用 `f64`（Python 侧是同一个 IEEE 双精度、同一串运算顺序 ⇒ 结果逐位相同）。

use std::collections::HashMap;

/// 一个字形点：`连=true` 是曲线上（on-curve），否则是二次贝塞尔的控制点。
#[derive(Clone, Copy, Debug)]
pub struct 点 {
    pub x: f64,
    pub y: f64,
    pub 连: bool,
}

/// 轮廓来源。M299 只做 `Glyf`；CFF 的字体在 `打开` 时就明确报错（M300 再做）。
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum 轮廓源 {
    Glyf,
    Cff,
}

#[derive(Clone, Debug)]
struct Gvar信息 {
    off: usize,
    axc: usize,
    stc: usize,
    sto: usize,
    gc: usize,
    offsize: usize,
    gvdo: usize,
}

#[derive(Clone, Debug)]
struct Hvar块 {
    items: usize,
    long: bool,
    wc: usize,
    ris: Vec<usize>,
    start: usize,
    row: usize,
}

#[derive(Clone, Debug)]
struct Hvar映射 {
    mc: usize,
    q: usize,
    esz: usize,
    inside: usize,
}

#[derive(Clone, Debug)]
struct Hvar信息 {
    ac: usize,
    区们: Vec<Vec<(f64, f64, f64)>>,
    块们: Vec<Hvar块>,
    amap: Option<Hvar映射>,
}

pub struct Font {
    pub 数据: Vec<u8>,
    表: HashMap<[u8; 4], (usize, usize)>,
    pub em: u16,
    pub 字形数: u16,
    pub ascent: i16,
    pub descent: i16,
    pub 行距: i16,
    /// `hmtx` 里的长条目数（超过它的字形前进都等于最后一个）
    hmetrics: u16,
    /// `loca` 用长格式（`head.indexToLocFormat == 1`）
    长loca: bool,
    pub 轮廓: 轮廓源,
    /// CFF 表（`.otf`）；glyf 字体是 `None`（M300）
    pub cff: Option<crate::cff::Cff>,
    cmap4: Option<usize>,
    cmap6: Option<usize>,
    cmap12: Option<usize>,
    /// M342：`fvar` 的轴（tag, min, default, max）；非可变字体为 `None`
    pub fvar轴们: Option<Vec<(String, f64, f64, f64)>>,
    avar图: Vec<Vec<(f64, f64)>>,
    gvar信息: Option<Gvar信息>,
    hvar信息: Option<Hvar信息>,
}

fn u8at(b: &[u8], p: usize) -> u8 {
    b.get(p).copied().unwrap_or(0)
}
fn u16at(b: &[u8], p: usize) -> u16 {
    ((u8at(b, p) as u16) << 8) | u8at(b, p + 1) as u16
}
fn i16at(b: &[u8], p: usize) -> i16 {
    u16at(b, p) as i16
}
fn u32at(b: &[u8], p: usize) -> u32 {
    ((u8at(b, p) as u32) << 24)
        | ((u8at(b, p + 1) as u32) << 16)
        | ((u8at(b, p + 2) as u32) << 8)
        | u8at(b, p + 3) as u32
}
fn i32at(b: &[u8], p: usize) -> i32 {
    u32at(b, p) as i32
}
/// F2Dot14（有符号 16 位 / 16384）—— 与 Python `_f2` 同一串运算。
fn f2at(b: &[u8], p: usize) -> f64 {
    i16at(b, p) as f64 / 16384.0
}
/// OpenType 取整：`floor(x + 0.5)`（与 Python `_ot取整` 一致）。
pub(crate) fn ot取整(x: f64) -> i64 {
    (x + 0.5).floor() as i64
}
/// 数字 → 报错文案里的写法（整数值不带 `.0`，与 Python `_数文本` 一致）。
pub(crate) fn 数文本(x: f64) -> String {
    if x.is_nan() {
        return "nan".to_string();
    }
    if x.is_finite() && x.fract() == 0.0 && x.abs() < 1e15 {
        format!("{}", x as i128)
    } else {
        format!("{x}")
    }
}

impl Font {
    /// 解一个字体文件。错误消息是**给用户看的中文**（Python 侧逐字一致）。
    pub fn 打开(数据: Vec<u8>, 标签: &str) -> Result<Font, String> {
        if 数据.len() < 12 {
            return Err(format!("「{标签}」不是字体文件（太短了）"));
        }
        let 版本 = u32at(&数据, 0);
        let 表数 = u16at(&数据, 4) as usize;
        // 0x00010000 = TrueType；'OTTO' = CFF 轮廓的 OpenType；'ttcf' = 字体集合
        if 版本 == 0x7474_6366 {
            return Err(format!("「{标签}」是字体集合（.ttc），请用其中一个单独的 .ttf/.otf"));
        }
        if 版本 != 0x0001_0000 && 版本 != 0x4F54_544F {
            return Err(format!("「{标签}」不是 TrueType/OpenType 字体（文件头不对）"));
        }
        let mut 表 = HashMap::new();
        for i in 0..表数 {
            let o = 12 + i * 16;
            if o + 16 > 数据.len() {
                return Err(format!("「{标签}」的表目录被截断了"));
            }
            let mut tag = [0u8; 4];
            tag.copy_from_slice(&数据[o..o + 4]);
            let off = u32at(&数据, o + 8) as usize;
            let len = u32at(&数据, o + 12) as usize;
            if off.saturating_add(len) > 数据.len() {
                return Err(format!(
                    "「{标签}」的表 {} 越界（偏移 {off} + 长度 {len} > 文件 {} 字节）",
                    String::from_utf8_lossy(&tag),
                    数据.len()
                ));
            }
            表.insert(tag, (off, len));
        }
        let 找 = |t: &[u8; 4]| 表.get(t).map(|v| v.0);
        let head = match 找(b"head") {
            Some(v) => v,
            None => return Err(format!("「{标签}」缺少 head 表，不是可用的 TrueType 字体")),
        };
        let maxp = match 找(b"maxp") {
            Some(v) => v,
            None => return Err(format!("「{标签}」缺少 maxp 表")),
        };
        let hhea = match 找(b"hhea") {
            Some(v) => v,
            None => return Err(format!("「{标签}」缺少 hhea 表")),
        };
        let em = u16at(&数据, head + 18);
        if em == 0 {
            return Err(format!("「{标签}」的 unitsPerEm 是 0，不合法"));
        }
        let 长loca = i16at(&数据, head + 50) == 1;

        // 轮廓来源：有 glyf 就是 TrueType 二次轮廓；只有 CFF 就是 Type 2（M300）
        let 轮廓 = if 表.contains_key(b"glyf") && 表.contains_key(b"loca") {
            轮廓源::Glyf
        } else if 表.contains_key(b"CFF ") || 表.contains_key(b"CFF2") {
            轮廓源::Cff
        } else {
            return Err(format!("「{标签}」既没有 glyf 也没有 CFF 轮廓表，不支持的字体"));
        };

        // cmap：优先 (3,10) format 12（增补平面），退 (3,1) format 4
        let mut cmap4 = None;
        let mut cmap6 = None;
        let mut cmap12 = None;
        if let Some(c) = 找(b"cmap") {
            let n = u16at(&数据, c + 2) as usize;
            for i in 0..n {
                let o = c + 4 + i * 8;
                let pid = u16at(&数据, o);
                let eid = u16at(&数据, o + 2);
                let sub = c + u32at(&数据, o + 4) as usize;
                let 格式 = u16at(&数据, sub);
                match (格式, pid, eid) {
                    (12, 3, 10) | (12, 0, 4) => cmap12 = Some(sub),
                    (4, 3, 1) | (4, 0, 3) => cmap4 = Some(sub),
                    (6, 3, 1) | (6, 0, 3) => cmap6 = Some(sub),
                    _ => {}
                }
            }
        }
        if cmap4.is_none() && cmap6.is_none() && cmap12.is_none() {
            return Err(format!("「{标签}」没有可用的 cmap（需要 format 4 或 12）"));
        }

        // CFF（`.otf`）：解析一次常驻（CharStrings 只存偏移，不复制字形数据）
        let cff = if 轮廓 == 轮廓源::Cff {
            let off = 表.get(b"CFF ").map(|v| v.0).unwrap_or(0);
            Some(crate::cff::Cff::解析(&数据, off)?)
        } else {
            None
        };
        let 字形数 = u16at(&数据, maxp + 4);
        let ascent = i16at(&数据, hhea + 4);
        let descent = i16at(&数据, hhea + 6);
        let 行距 = i16at(&数据, hhea + 8);
        let hmetrics = u16at(&数据, hhea + 34);
        let mut f = Font {
            数据,
            表,
            em,
            字形数,
            ascent,
            descent,
            行距,
            hmetrics,
            长loca,
            轮廓,
            cff,
            cmap4,
            cmap6,
            cmap12,
            fvar轴们: None,
            avar图: Vec::new(),
            gvar信息: None,
            hvar信息: None,
        };
        f.读可变表()?;
        Ok(f)
    }

    /// 表区间（按 tag）。
    fn 表区间(&self, t: &[u8; 4]) -> Option<(usize, usize)> {
        self.表.get(t).copied()
    }

    /// 字符 → 字形号（0 = 缺字）。
    pub fn 字形号(&self, 字: char) -> u16 {
        let cp = 字 as u32;
        if let Some(sub) = self.cmap12 {
            if let Some(g) = self._查12(sub, cp) {
                return g;
            }
        }
        if cp <= 0xFFFF {
            if let Some(sub) = self.cmap4 {
                return self._查4(sub, cp as u16);
            }
            if let Some(sub) = self.cmap6 {
                return self._查6(sub, cp as u16);
            }
        }
        0
    }

    fn _查12(&self, sub: usize, cp: u32) -> Option<u16> {
        let b = &self.数据;
        let n = u32at(b, sub + 12) as usize;
        // 群组固定 12 字节：start / end / startGlyph
        let mut lo = 0usize;
        let mut hi = n;
        while lo < hi {
            let mid = (lo + hi) / 2;
            let o = sub + 16 + mid * 12;
            let s = u32at(b, o);
            let e = u32at(b, o + 4);
            if cp < s {
                hi = mid;
            } else if cp > e {
                lo = mid + 1;
            } else {
                let g = u32at(b, o + 8) + (cp - s);
                return if g == 0 { None } else { Some(g as u16) };
            }
        }
        None
    }

    fn _查4(&self, sub: usize, cp: u16) -> u16 {
        let b = &self.数据;
        let segx2 = u16at(b, sub + 6) as usize;
        let seg = segx2 / 2;
        let 末端 = sub + 14;
        let 起点 = 末端 + segx2 + 2; // 跳过 reservedPad
        let 差值 = 起点 + segx2;
        let 范围 = 差值 + segx2;
        // 第一个 endCode >= cp
        let mut i = 0usize;
        while i < seg {
            if u16at(b, 末端 + i * 2) >= cp {
                break;
            }
            i += 1;
        }
        if i >= seg {
            return 0;
        }
        let s = u16at(b, 起点 + i * 2);
        if cp < s {
            return 0;
        }
        let delta = i16at(b, 差值 + i * 2) as u16;
        let ro = u16at(b, 范围 + i * 2) as usize;
        if ro == 0 {
            return cp.wrapping_add(delta);
        }
        // idRangeOffset 是相对它自己那个槽的偏移
        let 址 = 范围 + i * 2 + ro + (cp - s) as usize * 2;
        let g = u16at(b, 址);
        if g == 0 {
            0
        } else {
            g.wrapping_add(delta)
        }
    }

    fn _查6(&self, sub: usize, cp: u16) -> u16 {
        let b = &self.数据;
        let first = u16at(b, sub + 6);
        let count = u16at(b, sub + 8);
        if cp < first || cp >= first.wrapping_add(count) {
            return 0;
        }
        u16at(b, sub + 10 + (cp - first) as usize * 2)
    }

    /// 字形前进（font units；`em` 就是 unitsPerEm）。可变实例（M342）可传归一化坐标。
    pub fn 前进(&self, gid: u16, 坐标们: Option<&[f64]>) -> i64 {
        let 基 = match self.表区间(b"hmtx") {
            None => 0i64,
            Some((off, _)) => {
                let i = if self.hmetrics == 0 {
                    0
                } else if gid < self.hmetrics {
                    gid
                } else {
                    self.hmetrics - 1
                };
                u16at(&self.数据, off + i as usize * 4) as i64
            }
        };
        let 坐标们 = match 坐标们 {
            Some(c) => c,
            None => return 基,
        };
        if self.hvar信息.is_some() {
            return ot取整(基 as f64 + self.hvar增量(gid, 坐标们));
        }
        if self.gvar信息.is_some() {
            // 没有 HVAR：前进增量在 gvar 的 phantom point[1].x 上
            let n = self.字形点数(gid);
            let z = vec![0.0f64; n];
            if let Ok((dxs, _dys)) = self.gvar增量(gid, &z, &z, None, true, 坐标们) {
                if n + 1 < dxs.len() {
                    return ot取整(基 as f64 + dxs[n + 1]);
                }
            }
        }
        基
    }

    // -----------------------------------------------------------------------
    // M342：可变字体（fvar / gvar / avar / HVAR）
    // -----------------------------------------------------------------------

    fn 读可变表(&mut self) -> Result<(), String> {
        let len = self.数据.len();
        if !self.表.contains_key(b"fvar") {
            return Ok(());
        }
        // fvar
        let (foff, flen) = self.表[b"fvar"];
        if flen < 16 {
            return Err("fvar 表被截断了".to_string());
        }
        let b = &self.数据;
        let axoff = u16at(b, foff + 4) as usize;
        let acount = u16at(b, foff + 8) as usize;
        let asz = u16at(b, foff + 10) as usize;
        if axoff < 16 || asz < 20 || foff + axoff + acount * asz > len {
            return Err("fvar 表的轴记录不合法".to_string());
        }
        let mut 轴们: Vec<(String, f64, f64, f64)> = Vec::with_capacity(acount);
        for i in 0..acount {
            let q = foff + axoff + i * asz;
            let tag_b = &b[q..q + 4];
            let tag = match std::str::from_utf8(tag_b) {
                Ok(s) => s.to_string(),
                Err(_) => tag_b.iter().map(|&x| x as char).collect::<String>(),
            };
            let mn = i32at(b, q + 4) as f64 / 65536.0;
            let df = i32at(b, q + 8) as f64 / 65536.0;
            let mx = i32at(b, q + 12) as f64 / 65536.0;
            if !(mn <= df && df <= mx) {
                return Err(format!(
                    "fvar 轴「{tag}」的取值不合法（最小 {} / 默认 {} / 最大 {}）",
                    数文本(mn), 数文本(df), 数文本(mx)
                ));
            }
            轴们.push((tag, mn, df, mx));
        }
        self.fvar轴们 = Some(轴们);
        // avar
        if let Some(&(aoff, alen)) = self.表.get(b"avar") {
            if alen >= 8 {
                let ac = u16at(&self.数据, aoff + 6) as usize;
                let mut q = aoff + 8;
                let mut maps: Vec<Vec<(f64, f64)>> = Vec::new();
                for _ in 0..ac {
                    if q + 2 > aoff + alen {
                        return Err("avar 表被截断了".to_string());
                    }
                    let cnt = u16at(&self.数据, q) as usize;
                    q += 2;
                    if q + cnt * 4 > aoff + alen {
                        return Err("avar 表被截断了".to_string());
                    }
                    let mut ps = Vec::with_capacity(cnt);
                    for j in 0..cnt {
                        ps.push((
                            f2at(&self.数据, q + j * 4),
                            f2at(&self.数据, q + j * 4 + 2),
                        ));
                    }
                    maps.push(ps);
                    q += cnt * 4;
                }
                let acount = self.fvar轴们.as_ref().map(|a| a.len()).unwrap_or(0);
                if ac == acount {
                    self.avar图 = maps;
                }
            }
        }
        // gvar
        if let Some(&(goff, glen)) = self.表.get(b"gvar") {
            if glen < 20 {
                return Err("gvar 表被截断了".to_string());
            }
            let b = &self.数据;
            let axc = u16at(b, goff + 4) as usize;
            let stc = u16at(b, goff + 6) as usize;
            let sto = u32at(b, goff + 8) as usize;
            let gc = u16at(b, goff + 12) as usize;
            let flags = u16at(b, goff + 14);
            let gvdo = u32at(b, goff + 16) as usize;
            let acount = self.fvar轴们.as_ref().map(|a| a.len()).unwrap_or(0);
            if axc != acount {
                return Err("gvar 的轴数与 fvar 不一致".to_string());
            }
            let offsize = if flags & 1 != 0 { 4 } else { 2 };
            if goff + 20 + (gc + 1) * offsize > len {
                return Err("gvar 表的偏移表被截断了".to_string());
            }
            self.gvar信息 = Some(Gvar信息 { off: goff, axc, stc, sto, gc, offsize, gvdo });
        }
        // HVAR
        if let Some(&(hoff, hlen)) = self.表.get(b"HVAR") {
            if hlen < 20 {
                return Err("HVAR 表被截断了".to_string());
            }
            let b = &self.数据;
            let ivs_off = u32at(b, hoff + 4) as usize;
            let awm_off = u32at(b, hoff + 8) as usize;
            if ivs_off == 0 || ivs_off + 8 > hlen {
                return Err("HVAR 表被截断了".to_string());
            }
            let ivs = hoff + ivs_off;
            let fmt = u16at(b, ivs);
            if fmt != 1 {
                return Err("HVAR 的 ItemVariationStore 格式不支持".to_string());
            }
            let rlo = u32at(b, ivs + 2) as usize;
            let dcnt = u16at(b, ivs + 6) as usize;
            let rl = ivs + rlo;
            if rl + 4 > hoff + hlen {
                return Err("HVAR 表被截断了".to_string());
            }
            let ac = u16at(b, rl) as usize;
            let rc = u16at(b, rl + 2) as usize;
            if rl + 4 + rc * ac * 6 > hoff + hlen {
                return Err("HVAR 表被截断了".to_string());
            }
            let mut 区们 = Vec::with_capacity(rc);
            for r in 0..rc {
                let q = rl + 4 + r * ac * 6;
                let mut axes = Vec::with_capacity(ac);
                for a in 0..ac {
                    axes.push((
                        f2at(b, q + a * 6),
                        f2at(b, q + a * 6 + 2),
                        f2at(b, q + a * 6 + 4),
                    ));
                }
                区们.push(axes);
            }
            let mut 块们 = Vec::with_capacity(dcnt);
            for k in 0..dcnt {
                let doff = u32at(b, ivs + 8 + k * 4) as usize;
                let dq = ivs + doff;
                if dq + 6 > hoff + hlen {
                    return Err("HVAR 表被截断了".to_string());
                }
                let items = u16at(b, dq) as usize;
                let wdc = u16at(b, dq + 2);
                let ric = u16at(b, dq + 4) as usize;
                if dq + 6 + ric * 2 > hoff + hlen {
                    return Err("HVAR 表被截断了".to_string());
                }
                let mut ris = Vec::with_capacity(ric);
                for j in 0..ric {
                    ris.push(u16at(b, dq + 6 + j * 2) as usize);
                }
                let start = dq + 6 + ric * 2;
                let longw = wdc & 0x8000 != 0;
                let wc = (wdc & 0x7FFF) as usize;
                if wc > ric {
                    return Err("HVAR 的 wordDeltaCount 不合法".to_string());
                }
                let row = if longw {
                    wc * 4 + (ric - wc) * 2
                } else {
                    wc * 2 + (ric - wc)
                };
                if start + items * row > hoff + hlen {
                    return Err("HVAR 表被截断了".to_string());
                }
                块们.push(Hvar块 { items, long: longw, wc, ris, start, row });
            }
            let mut amap = None;
            if awm_off != 0 {
                let mut q = hoff + awm_off;
                if q + 4 > hoff + hlen {
                    return Err("HVAR 表被截断了".to_string());
                }
                let afmt = b[q];
                let ef = b[q + 1];
                let mc;
                if afmt == 0 {
                    mc = u16at(b, q + 2) as usize;
                    q += 4;
                } else if afmt == 1 {
                    if q + 6 > hoff + hlen {
                        return Err("HVAR 表被截断了".to_string());
                    }
                    mc = u32at(b, q + 2) as usize;
                    q += 6;
                } else {
                    return Err("HVAR 的 DeltaSetIndexMap 格式不支持".to_string());
                }
                let esz = (((ef & 0x30) >> 4) + 1) as usize;
                let inside = ((ef & 0x0F) + 1) as usize;
                if q + mc * esz > hoff + hlen {
                    return Err("HVAR 表被截断了".to_string());
                }
                amap = Some(Hvar映射 { mc, q, esz, inside });
            }
            self.hvar信息 = Some(Hvar信息 { ac, 区们, 块们, amap });
        }
        Ok(())
    }

    pub fn wght轴(&self) -> Option<(f64, f64, f64)> {
        let 轴们 = self.fvar轴们.as_ref()?;
        for a in 轴们 {
            if a.0 == "wght" {
                return Some((a.1, a.2, a.3));
            }
        }
        None
    }

    /// 用户字重 → 各轴归一化坐标（已过 avar）；只认 wght，其余轴取默认 0。
    pub fn 实例坐标(&self, 字重: f64) -> Result<Vec<f64>, String> {
        let 轴们 = match &self.fvar轴们 {
            Some(a) => a,
            None => return Err("这个可变字体没有 wght 轴".to_string()),
        };
        let mut widx: Option<usize> = None;
        for (i, a) in 轴们.iter().enumerate() {
            if a.0 == "wght" {
                widx = Some(i);
                break;
            }
        }
        let widx = match widx {
            Some(i) => i,
            None => return Err("这个可变字体没有 wght 轴".to_string()),
        };
        let (mn, df, mx) = (轴们[widx].1, 轴们[widx].2, 轴们[widx].3);
        let v = 字重;
        let n = if v < df {
            (v - df) / (df - mn)
        } else if v > df {
            (v - df) / (mx - df)
        } else {
            0.0
        };
        let mut 坐标们 = vec![0.0f64; 轴们.len()];
        坐标们[widx] = n;
        for i in 0..坐标们.len() {
            if let Some(m) = self.avar图.get(i) {
                if !m.is_empty() {
                    坐标们[i] = avar映(m, 坐标们[i]);
                }
            }
        }
        Ok(坐标们)
    }

    fn hvar增量(&self, gid: u16, 坐标们: &[f64]) -> f64 {
        let h = match &self.hvar信息 {
            Some(h) => h,
            None => return 0.0,
        };
        let mut outer = 0usize;
        let mut inner = gid as usize;
        if let Some(amap) = &h.amap {
            if amap.mc > 0 {
                let idx = if inner < amap.mc { inner } else { amap.mc - 1 };
                let q = amap.q + idx * amap.esz;
                let b = &self.数据;
                let mut val: u32 = 0;
                for k in 0..amap.esz {
                    val = (val << 8) | u8at(b, q + k) as u32;
                }
                inner = val as usize & ((1usize << amap.inside) - 1);
                outer = val as usize >> amap.inside;
            }
        }
        if outer >= h.块们.len() {
            return 0.0;
        }
        let d = &h.块们[outer];
        if inner >= d.items {
            return 0.0;
        }
        let b = &self.数据;
        let mut pos = d.start + inner * d.row;
        let mut total = 0.0f64;
        for (c, &ri) in d.ris.iter().enumerate() {
            let val: i64;
            if d.long {
                if c < d.wc {
                    val = i32at(b, pos) as i64;
                    pos += 4;
                } else {
                    val = i16at(b, pos) as i64;
                    pos += 2;
                }
            } else if c < d.wc {
                val = i16at(b, pos) as i64;
                pos += 2;
            } else {
                val = u8at(b, pos) as i8 as i64;
                pos += 1;
            }
            if ri >= h.区们.len() {
                continue;
            }
            let sc = 区域标量(&h.区们[ri], 坐标们);
            if sc != 0.0 {
                total += val as f64 * sc;
            }
        }
        total
    }

    fn 字形点数(&self, gid: u16) -> usize {
        let (起, 止) = match self.字形区间(gid) {
            Some(v) => v,
            None => return 0,
        };
        let b = &self.数据;
        let n = i16at(b, 起);
        if n >= 0 {
            let n = n as usize;
            if n == 0 {
                return 0;
            }
            return u16at(b, 起 + 10 + (n - 1) * 2) as usize + 1;
        }
        let mut p = 起 + 10;
        let mut cnt = 0usize;
        while p + 4 <= 止 {
            let f = u16at(b, p);
            p += 4;
            p += if f & 0x0001 != 0 { 4 } else { 2 };
            if f & 0x0008 != 0 {
                p += 2;
            } else if f & 0x0040 != 0 {
                p += 4;
            } else if f & 0x0080 != 0 {
                p += 8;
            }
            cnt += 1;
            if f & 0x0020 == 0 {
                break;
            }
        }
        cnt
    }

    /// gvar 对 `gid` 的点增量（含 4 个 phantom 点位置）；返回 `(dx, dy)`。
    fn gvar增量(
        &self,
        gid: u16,
        原x: &[f64],
        原y: &[f64],
        端们: Option<&[u16]>,
        复合: bool,
        坐标们: &[f64],
    ) -> Result<(Vec<f64>, Vec<f64>), String> {
        let n0 = 原x.len();
        let 总 = n0 + 4;
        let mut dx = vec![0.0f64; 总];
        let mut dy = vec![0.0f64; 总];
        let 信息 = match &self.gvar信息 {
            Some(g) if (gid as usize) < g.gc => g,
            _ => return Ok((dx, dy)),
        };
        let b = &self.数据;
        let goff = 信息.off;
        let (a, z) = if 信息.offsize == 4 {
            (
                u32at(b, goff + 20 + gid as usize * 4) as usize,
                u32at(b, goff + 20 + gid as usize * 4 + 4) as usize,
            )
        } else {
            (
                u16at(b, goff + 20 + gid as usize * 2) as usize * 2,
                u16at(b, goff + 20 + gid as usize * 2 + 2) as usize * 2,
            )
        };
        if z <= a || z - a < 4 {
            return Ok((dx, dy));
        }
        let 起 = goff + 信息.gvdo + a;
        let mut 止 = goff + 信息.gvdo + z;
        if 止 > b.len() {
            止 = b.len();
        }
        let tvc = u16at(b, 起);
        let 元数 = (tvc & 0x0FFF) as usize;
        let 共享点 = tvc & 0x8000 != 0;
        let 数据起 = u16at(b, 起 + 2) as usize;
        if 数据起 < 4 || 起 + 数据起 > 止 {
            return Err("gvar 的数据偏移不合法".to_string());
        }
        let axc = 信息.axc;
        let mut p = 起 + 4;
        let 头止 = 起 + 数据起;
        let mut 元们: Vec<(usize, u16, Vec<(f64, f64, f64)>)> = Vec::with_capacity(元数);
        for _ in 0..元数 {
            if p + 4 > 头止 {
                return Err("gvar 的元组头被截断了".to_string());
            }
            let vsize = u16at(b, p) as usize;
            let ti = u16at(b, p + 2);
            p += 4;
            let peak: Vec<f64>;
            if ti & 0x8000 != 0 {
                if p + 2 * axc > 头止 {
                    return Err("gvar 的元组头被截断了".to_string());
                }
                peak = (0..axc).map(|j| f2at(b, p + j * 2)).collect();
                p += 2 * axc;
            } else {
                let idx = (ti & 0x0FFF) as usize;
                if idx >= 信息.stc {
                    return Err("gvar 引用了不存在的共享元组".to_string());
                }
                let sq = goff + 信息.sto + idx * 2 * axc;
                peak = (0..axc).map(|j| f2at(b, sq + j * 2)).collect();
            }
            let (lo, hi): (Vec<f64>, Vec<f64>);
            if ti & 0x4000 != 0 {
                if p + 4 * axc > 头止 {
                    return Err("gvar 的元组头被截断了".to_string());
                }
                lo = (0..axc).map(|j| f2at(b, p + j * 2)).collect();
                hi = (0..axc).map(|j| f2at(b, p + 2 * axc + j * 2)).collect();
                p += 4 * axc;
            } else {
                lo = peak.iter().map(|&x| x.min(0.0)).collect();
                hi = peak.iter().map(|&x| x.max(0.0)).collect();
            }
            let 区: Vec<(f64, f64, f64)> =
                lo.into_iter().zip(peak.into_iter()).zip(hi.into_iter()).map(|((l, pk), h)| (l, pk, h)).collect();
            元们.push((vsize, ti, 区));
        }
        let mut q = 起 + 数据起;
        let mut 共享列: Option<Option<Vec<usize>>> = None;
        if 共享点 {
            let (pts, nq) = 读点列(b, q, 止)?;
            共享列 = Some(pts);
            q = nq;
        }
        let 共享列 = 共享列.unwrap_or(None);
        let mut 已触 = vec![false; 总];
        for (vsize, ti, 区) in &元们 {
            let tq0 = q;
            let mut tq = q;
            let 列: Option<Vec<usize>>;
            if ti & 0x2000 != 0 {
                let (pts, nq) = 读点列(b, tq, 止)?;
                列 = pts;
                tq = nq;
            } else {
                列 = 共享列.clone();
            }
            let npt = match &列 {
                None => 总,
                Some(v) => v.len(),
            };
            let (xd, nq1) = 读增量列(b, tq, 止, npt)?;
            let (yd, nq2) = 读增量列(b, nq1, 止, npt)?;
            q = tq0 + vsize;
            if q > 止 {
                return Err("gvar 的元组数据越界".to_string());
            }
            let _ = nq2;
            let sc = 区域标量(区, 坐标们);
            if sc == 0.0 {
                continue;
            }
            match &列 {
                None => {
                    for i in 0..总 {
                        dx[i] += xd[i] * sc;
                        dy[i] += yd[i] * sc;
                        已触[i] = true;
                    }
                }
                Some(列) => {
                    for (j, &pi) in 列.iter().enumerate() {
                        if pi < 总 {
                            dx[pi] += xd[j] * sc;
                            dy[pi] += yd[j] * sc;
                            已触[pi] = true;
                        }
                    }
                }
            }
        }
        if !复合 {
            let 端们 = 端们.unwrap_or(&[]);
            let mut start = 0usize;
            for &end in 端们 {
                let end = end as usize;
                if end < start || end >= n0 {
                    break;
                }
                let inds: Vec<usize> = (start..=end).filter(|&i| 已触[i]).collect();
                if !inds.is_empty() {
                    if inds.len() == 1 {
                        let di = inds[0];
                        for i in start..=end {
                            if !已触[i] {
                                dx[i] = dx[di];
                                dy[i] = dy[di];
                            }
                        }
                    } else {
                        let m = inds.len();
                        for a_i in 0..m {
                            let p_i = inds[a_i];
                            let q_i = inds[(a_i + 1) % m];
                            let rng: Vec<usize> = if p_i < q_i {
                                (p_i + 1..q_i).collect()
                            } else {
                                (p_i + 1..=end).chain(start..q_i).collect()
                            };
                            for i in rng {
                                if !已触[i] {
                                    dx[i] = iup插(原x, &dx, i, p_i, q_i);
                                    dy[i] = iup插(原y, &dy, i, p_i, q_i);
                                }
                            }
                        }
                    }
                }
                start = end + 1;
            }
        }
        Ok((dx, dy))
    }

    // -----------------------------------------------------------------------
    // 轮廓：glyf → 一组「点」序列（每段是一个闭合轮廓，含 off-curve 控制点）
    // -----------------------------------------------------------------------

    fn 字形区间(&self, gid: u16) -> Option<(usize, usize)> {
        let (loca, _) = self.表区间(b"loca")?;
        let (glyf, glyf_len) = self.表区间(b"glyf")?;
        let (a, b) = if self.长loca {
            if gid as usize + 1 >= self.字形数 as usize + 1 {
                return None;
            }
            (
                u32at(&self.数据, loca + gid as usize * 4) as usize,
                u32at(&self.数据, loca + gid as usize * 4 + 4) as usize,
            )
        } else {
            (
                u16at(&self.数据, loca + gid as usize * 2) as usize * 2,
                u16at(&self.数据, loca + gid as usize * 2 + 2) as usize * 2,
            )
        };
        if b <= a {
            return None; // 空字形（空格之类）
        }
        if a > glyf_len {
            return None;
        }
        Some((glyf + a, glyf + b.min(glyf_len)))
    }

    /// 取一个字形的**通用路径**（glyf 走二次贝塞尔，CFF 走三次）——光栅化只用这一个入口。
    pub fn 路径们(&self, gid: u16, 坐标们: Option<&[f64]>) -> Result<Vec<路径>, String> {
        match self.轮廓 {
            轮廓源::Glyf => Ok(glyf路径(&self.轮廓们(gid, 坐标们)?)),
            轮廓源::Cff => {
                if 坐标们.is_some() {
                    return Err("这个字体是 CFF 轮廓，不支持可变实例（只做 glyf + gvar）".to_string());
                }
                match &self.cff {
                    Some(c) => c.路径(&self.数据, gid),
                    None => Err("这个字体标着 CFF，却没解出 CFF 表".to_string()),
                }
            }
        }
    }

    /// 取一个字形的轮廓（复合字形递归展开）。`深度` 防递归环。
    pub fn 轮廓们(&self, gid: u16, 坐标们: Option<&[f64]>) -> Result<Vec<Vec<点>>, String> {
        let mut 出 = Vec::new();
        self._收轮廓(gid, 0, 0.0, 0.0, &mut 出, None, 坐标们)?;
        Ok(出)
    }

    fn _收轮廓(
        &self,
        gid: u16,
        深度: u8,
        平移x: f64,
        平移y: f64,
        出: &mut Vec<Vec<点>>,
        变换: Option<[f64; 6]>,
        坐标们: Option<&[f64]>,
    ) -> Result<(), String> {
        if 深度 > 8 {
            return Err("字形的复合嵌套太深（可能是坏字体）".to_string());
        }
        // 变换：[a b c d e f]（x' = a*x + c*y + e；y' = b*x + d*y + f）
        let 变 = 变换.unwrap_or([1.0, 0.0, 0.0, 1.0, 平移x, 平移y]);
        let (起, 止) = match self.字形区间(gid) {
            Some(v) => v,
            None => return Ok(()),          // 空字形（空格之类）
        };
        let b = &self.数据;
        let 轮廓数 = i16at(b, 起);
        if 轮廓数 >= 0 {
            let n = 轮廓数 as usize;
            let 末端们 = 起 + 10;
            let mut p = 末端们 + n * 2;
            let 指令长 = u16at(b, p) as usize;
            p += 2 + 指令长;
            let 点数 = if n == 0 {
                0
            } else {
                u16at(b, 末端们 + (n - 1) * 2) as usize + 1
            };
            // flags（带重复）
            let mut flags: Vec<u8> = Vec::with_capacity(点数);
            while flags.len() < 点数 && p < 止 {
                let f = u8at(b, p);
                p += 1;
                flags.push(f);
                if f & 0x08 != 0 {
                    let rep = u8at(b, p) as usize;
                    p += 1;
                    for _ in 0..rep {
                        flags.push(f);
                    }
                }
            }
            // x 坐标（增量，可正可负）—— 负的是「短且有符号」，正的是「短且正」
            let mut xs = Vec::with_capacity(点数);
            let mut x = 0i32;
            for &f in flags.iter().take(点数) {
                if f & 0x02 != 0 {
                    let d = u8at(b, p) as i32;
                    p += 1;
                    x += if f & 0x10 != 0 { d } else { -d };
                } else if f & 0x10 == 0 {
                    x += i16at(b, p) as i32;
                    p += 2;
                }
                xs.push(x);
            }
            let mut ys = Vec::with_capacity(点数);
            let mut y = 0i32;
            for &f in flags.iter().take(点数) {
                if f & 0x04 != 0 {
                    let d = u8at(b, p) as i32;
                    p += 1;
                    y += if f & 0x20 != 0 { d } else { -d };
                } else if f & 0x20 == 0 {
                    y += i16at(b, p) as i32;
                    p += 2;
                }
                ys.push(y);
            }
            let (xs, ys): (Vec<f64>, Vec<f64>) = if let Some(坐标们) = 坐标们 {
                if self.gvar信息.is_some() && 点数 > 0 {
                    let 端们: Vec<u16> =
                        (0..n).map(|k| u16at(b, 末端们 + k * 2)).collect();
                    let ox: Vec<f64> = xs.iter().map(|&v| v as f64).collect();
                    let oy: Vec<f64> = ys.iter().map(|&v| v as f64).collect();
                    let (dxs, dys) = self.gvar增量(gid, &ox, &oy, Some(&端们), false, 坐标们)?;
                    let mut nx = Vec::with_capacity(点数);
                    let mut ny = Vec::with_capacity(点数);
                    for i in 0..点数 {
                        nx.push(ox[i] + dxs[i]);
                        ny.push(oy[i] + dys[i]);
                    }
                    (nx, ny)
                } else {
                    (
                        xs.iter().map(|&v| v as f64).collect(),
                        ys.iter().map(|&v| v as f64).collect(),
                    )
                }
            } else {
                (
                    xs.iter().map(|&v| v as f64).collect(),
                    ys.iter().map(|&v| v as f64).collect(),
                )
            };
            // 按 endPts 切轮廓
            let mut 起i = 0usize;
            for k in 0..n {
                let 末 = u16at(b, 末端们 + k * 2) as usize;
                let mut 段 = Vec::with_capacity(末.saturating_sub(起i) + 1);
                for i in 起i..=末 {
                    if i >= 点数 {
                        break;
                    }
                    let (fx, fy) = (xs[i] as f64, ys[i] as f64);
                    段.push(点 {
                        x: 变[0] * fx + 变[2] * fy + 变[4],
                        y: 变[1] * fx + 变[3] * fy + 变[5],
                        连: flags[i] & 0x01 != 0,
                    });
                }
                if !段.is_empty() {
                    出.push(段);
                }
                起i = 末 + 1;
            }
        } else {
            // 复合字形：先解析组件，再按 gvar 调组件位移，最后递归收轮廓
            let mut p = 起 + 10;
            let mut 组件们: Vec<(u16, u16, f64, f64, [f64; 4])> = Vec::new();
            loop {
                if p + 4 > 止 {
                    break;
                }
                let f = u16at(b, p);
                let gi = u16at(b, p + 2);
                p += 4;
                let (a1, a2) = if f & 0x0001 != 0 {
                    let v = (i16at(b, p) as f64, i16at(b, p + 2) as f64);
                    p += 4;
                    v
                } else {
                    let v = (u8at(b, p) as i8 as f64, u8at(b, p + 1) as i8 as f64);
                    p += 2;
                    v
                };
                // 缩放（三种形态）
                let mut m = [1.0f64, 0.0, 0.0, 1.0];
                if f & 0x0008 != 0 {
                    let s = i16at(b, p) as f64 / 16384.0;
                    p += 2;
                    m = [s, 0.0, 0.0, s];
                } else if f & 0x0040 != 0 {
                    let sx = i16at(b, p) as f64 / 16384.0;
                    let sy = i16at(b, p + 2) as f64 / 16384.0;
                    p += 4;
                    m = [sx, 0.0, 0.0, sy];
                } else if f & 0x0080 != 0 {
                    let a = i16at(b, p) as f64 / 16384.0;
                    let bb = i16at(b, p + 2) as f64 / 16384.0;
                    let c = i16at(b, p + 4) as f64 / 16384.0;
                    let d = i16at(b, p + 6) as f64 / 16384.0;
                    p += 8;
                    m = [a, bb, c, d];
                }
                let (tx, ty) = if f & 0x0002 != 0 {
                    // ARGS_ARE_XY_VALUES：参数就是位移（未缩放的字体单位）
                    (a1, a2)
                } else {
                    // 点对齐（罕见）：忽略位移，只保留缩放 —— 比崩掉好，但要在文档里写明
                    (0.0, 0.0)
                };
                组件们.push((f, gi, tx, ty, m));
                if f & 0x0020 == 0 {
                    break; // 没有 MORE_COMPONENTS
                }
            }
            if let Some(坐标们) = 坐标们 {
                if self.gvar信息.is_some() && !组件们.is_empty() {
                    let ncomp = 组件们.len();
                    let z = vec![0.0f64; ncomp];
                    let (dxs, dys) = self.gvar增量(gid, &z, &z, None, true, 坐标们)?;
                    for (ci, c) in 组件们.iter_mut().enumerate() {
                        if c.0 & 0x0002 != 0 {
                            c.2 += dxs[ci];
                            c.3 += dys[ci];
                        }
                    }
                }
            }
            for (f, gi, tx, ty, m) in 组件们 {
                let 局部 = [
                    变[0] * m[0] + 变[2] * m[1],
                    变[1] * m[0] + 变[3] * m[1],
                    变[0] * m[2] + 变[2] * m[3],
                    变[1] * m[2] + 变[3] * m[3],
                    变[0] * tx + 变[2] * ty + 变[4],
                    变[1] * tx + 变[3] * ty + 变[5],
                ];
                let _ = f;
                self._收轮廓(gi, 深度 + 1, 0.0, 0.0, 出, Some(局部), 坐标们)?;
            }
        }
        Ok(())
    }
}

// ---------------------------------------------------------------------------
// 可变字体帮手（M342）—— 与 Python 侧逐式镜像
// ---------------------------------------------------------------------------

fn avar映(图: &[(f64, f64)], n: f64) -> f64 {
    if 图.is_empty() {
        return n;
    }
    if n <= 图[0].0 {
        return 图[0].1;
    }
    if n >= 图[图.len() - 1].0 {
        return 图[图.len() - 1].1;
    }
    for i in 0..图.len() - 1 {
        let (a0, t0) = 图[i];
        let (a1, t1) = 图[i + 1];
        if n <= a1 {
            if a1 == a0 {
                return t1;
            }
            let t = (n - a0) / (a1 - a0);
            return t0 + t * (t1 - t0);
        }
    }
    图[图.len() - 1].1
}

fn 区域标量(区: &[(f64, f64, f64)], 坐标们: &[f64]) -> f64 {
    let mut sc = 1.0f64;
    for (ai, &(lo, pk, hi)) in 区.iter().enumerate() {
        if pk == 0.0 {
            continue;
        }
        if lo > pk || pk > hi {
            continue;
        }
        if lo < 0.0 && hi > 0.0 {
            continue;
        }
        let v = if ai < 坐标们.len() { 坐标们[ai] } else { 0.0 };
        if v == pk {
            continue;
        }
        if v <= lo || hi <= v {
            return 0.0;
        }
        if v < pk {
            sc *= (v - lo) / (pk - lo);
        } else {
            sc *= (v - hi) / (pk - hi);
        }
    }
    sc
}

fn iup插(原: &[f64], 增量: &[f64], i: usize, p: usize, q: usize) -> f64 {
    let mut x1 = 原[p];
    let mut x2 = 原[q];
    let mut d1 = 增量[p];
    let mut d2 = 增量[q];
    if x1 == x2 {
        return if d1 == d2 { d1 } else { 0.0 };
    }
    if x1 > x2 {
        std::mem::swap(&mut x1, &mut x2);
        std::mem::swap(&mut d1, &mut d2);
    }
    let scale = (d2 - d1) / (x2 - x1);
    let x = 原[i];
    if x <= x1 {
        return d1;
    }
    if x >= x2 {
        return d2;
    }
    let nudge = (x - x1) * scale;
    d1 + nudge
}

fn 读点列(b: &[u8], mut qq: usize, 止: usize) -> Result<(Option<Vec<usize>>, usize), String> {
    if qq >= 止 {
        return Err("gvar 的点号被截断了".to_string());
    }
    let b0 = b[qq];
    qq += 1;
    let mut 总数 = b0 as usize;
    if b0 & 0x80 != 0 {
        if qq >= 止 {
            return Err("gvar 的点号被截断了".to_string());
        }
        总数 = (((b0 & 0x7F) as usize) << 8) | b[qq] as usize;
        qq += 1;
    }
    if 总数 == 0 {
        return Ok((None, qq));
    }
    let mut pts: Vec<usize> = Vec::new();
    while pts.len() < 总数 {
        if qq >= 止 {
            return Err("gvar 的点号被截断了".to_string());
        }
        let hdr = b[qq];
        qq += 1;
        let n = ((hdr & 0x7F) as usize) + 1;
        let 字 = hdr & 0x80 != 0;
        if pts.len() + n > 总数 {
            return Err("gvar 的点号不合法".to_string());
        }
        for _ in 0..n {
            if 字 {
                if qq + 2 > 止 {
                    return Err("gvar 的点号被截断了".to_string());
                }
                pts.push(u16at(b, qq) as usize);
                qq += 2;
            } else {
                if qq >= 止 {
                    return Err("gvar 的点号被截断了".to_string());
                }
                pts.push(b[qq] as usize);
                qq += 1;
            }
        }
    }
    let mut cur = 0usize;
    let mut 出 = Vec::with_capacity(pts.len());
    for v in pts {
        cur += v;
        出.push(cur);
    }
    Ok((Some(出), qq))
}

fn 读增量列(b: &[u8], mut qq: usize, 止: usize, n: usize) -> Result<(Vec<f64>, usize), String> {
    let mut 出: Vec<f64> = Vec::with_capacity(n);
    while 出.len() < n {
        if qq >= 止 {
            return Err("gvar 的增量数据被截断了".to_string());
        }
        let ctl = b[qq];
        qq += 1;
        let cnt = ((ctl & 0x3F) as usize) + 1;
        let 种 = ctl & 0xC0;
        if 出.len() + cnt > n {
            return Err("gvar 的增量数据不合法".to_string());
        }
        if 种 == 0x80 {
            for _ in 0..cnt {
                出.push(0.0);
            }
        } else if 种 == 0x40 {
            if qq + cnt * 2 > 止 {
                return Err("gvar 的增量数据被截断了".to_string());
            }
            for _ in 0..cnt {
                出.push(i16at(b, qq) as f64);
                qq += 2;
            }
        } else if 种 == 0xC0 {
            if qq + cnt * 4 > 止 {
                return Err("gvar 的增量数据被截断了".to_string());
            }
            for _ in 0..cnt {
                出.push(i32at(b, qq) as f64);
                qq += 4;
            }
        } else {
            if qq + cnt > 止 {
                return Err("gvar 的增量数据被截断了".to_string());
            }
            for _ in 0..cnt {
                出.push(b[qq] as i8 as f64);
                qq += 1;
            }
        }
    }
    Ok((出, qq))
}

// ---------------------------------------------------------------------------
// 摊平 + 光栅化
// ---------------------------------------------------------------------------

/// 设备坐标下的一个闭合多边形（点序列，首尾自动相连）。
pub type 多边形 = Vec<(f64, f64)>;

/// 一段轮廓（**字体单位，y 向上**）。CFF 是三次贝塞尔、glyf 是二次 —— 两种都收。
#[derive(Clone, Copy, Debug)]
pub enum 段 {
    /// 直线到 `(x, y)`
    线(f64, f64),
    /// 二次贝塞尔：控制点 `(cx, cy)`、终点 `(x, y)`
    曲2(f64, f64, f64, f64),
    /// 三次贝塞尔：两个控制点 + 终点（CFF / Type 2 用的就是它）
    曲3(f64, f64, f64, f64, f64, f64),
}

/// 一条闭合路径：起点 + 若干段。
#[derive(Clone, Debug)]
pub struct 路径 {
    pub 起: (f64, f64),
    pub 段们: Vec<段>,
}

/// glyf 的「二次轮廓点列」→ 通用路径。
///
/// 规范细节：两个相邻的控制点之间**隐含一个在曲线上的中点**，这里先把它补出来，
/// 之后「控制点后一定跟着一个在曲线上的点」就成立了。
pub fn glyf路径(轮廓们: &[Vec<点>]) -> Vec<路径> {
    let mut 出 = Vec::new();
    for 段 in 轮廓们 {
        if 段.is_empty() {
            continue;
        }
        let mut 点们: Vec<点> = Vec::with_capacity(段.len() * 2);
        let n0 = 段.len();
        for i in 0..n0 {
            let 当 = 段[i];
            let 下 = 段[(i + 1) % n0];
            点们.push(当);
            if !当.连 && !下.连 {
                点们.push(点 { x: (当.x + 下.x) / 2.0, y: (当.y + 下.y) / 2.0, 连: true });
            }
        }
        // 起点：第一个在曲线上的点（找不到就全用控制点，取首尾中点当起点）
        match 点们.iter().position(|p| p.连) {
            Some(i) => 点们.rotate_left(i),
            None => {
                let a = 点们[0];
                let z = 点们[点们.len() - 1];
                点们.insert(0, 点 { x: (a.x + z.x) / 2.0, y: (a.y + z.y) / 2.0, 连: true });
            }
        }
        let n = 点们.len();
        let mut 段们 = Vec::with_capacity(n);
        let mut i = 1usize;
        while i <= n {
            let p = 点们[i % n];
            if p.连 {
                段们.push(段::线(p.x, p.y));
                i += 1;
            } else {
                let 终 = 点们[(i + 1) % n];
                段们.push(段::曲2(p.x, p.y, 终.x, 终.y));
                i += 2;
            }
        }
        出.push(路径 { 起: (点们[0].x, 点们[0].y), 段们 });
    }
    出
}

/// 把路径摊平成多边形（设备坐标）：em 方框 → `边` 像素，左上角在 `(pad, pad)`。
///
/// 曲线按**弦高**自适应分割（容差 `容差` 像素）：二次用 `sqrt(d/(4·tol))`、
/// 三次用 `sqrt(3·max(d1,d2)/(4·tol))`（`d` 都是二阶差分的大小）。
pub fn 摊平路径(路径们: &[路径], em: f64, 边: f64, pad: f64, 容差: f64) -> Vec<多边形> {
    let 比 = 边 / em;
    let 换 = |x: f64, y: f64| -> (f64, f64) { (pad + x * 比, pad + (em - y) * 比) };
    let mut 出 = Vec::new();
    for 路 in 路径们 {
        let p0 = 换(路.起.0, 路.起.1);
        let mut 折线: 多边形 = Vec::with_capacity(路.段们.len() + 8);
        折线.push(p0);
        let mut cur = p0;
        for 段 in &路.段们 {
            match *段 {
                段::线(x, y) => {
                    let q = 换(x, y);
                    折线.push(q);
                    cur = q;
                }
                段::曲2(cx, cy, x, y) => {
                    let 控 = 换(cx, cy);
                    let 终 = 换(x, y);
                    let d = {
                        let dx = cur.0 - 2.0 * 控.0 + 终.0;
                        let dy = cur.1 - 2.0 * 控.1 + 终.1;
                        (dx * dx + dy * dy).sqrt()
                    };
                    let mut 段数 = (d / (4.0 * 容差).max(1e-9)).sqrt().ceil() as usize;
                    段数 = 段数.clamp(1, 64);
                    for k in 1..=段数 {
                        let t = k as f64 / 段数 as f64;
                        let u = 1.0 - t;
                        let x = u * u * cur.0 + 2.0 * u * t * 控.0 + t * t * 终.0;
                        let y = u * u * cur.1 + 2.0 * u * t * 控.1 + t * t * 终.1;
                        折线.push((x, y));
                    }
                    cur = 终;
                }
                段::曲3(c1x, c1y, c2x, c2y, x, y) => {
                    let p1 = 换(c1x, c1y);
                    let p2 = 换(c2x, c2y);
                    let p3 = 换(x, y);
                    let d1 = {
                        let dx = cur.0 - 2.0 * p1.0 + p2.0;
                        let dy = cur.1 - 2.0 * p1.1 + p2.1;
                        (dx * dx + dy * dy).sqrt()
                    };
                    let d2 = {
                        let dx = p1.0 - 2.0 * p2.0 + p3.0;
                        let dy = p1.1 - 2.0 * p2.1 + p3.1;
                        (dx * dx + dy * dy).sqrt()
                    };
                    let d = d1.max(d2);
                    let mut 段数 = (3.0 * d / (4.0 * 容差).max(1e-9)).sqrt().ceil() as usize;
                    段数 = 段数.clamp(1, 64);
                    for k in 1..=段数 {
                        let t = k as f64 / 段数 as f64;
                        let u = 1.0 - t;
                        let x = u * u * u * cur.0 + 3.0 * u * u * t * p1.0
                            + 3.0 * u * t * t * p2.0 + t * t * t * p3.0;
                        let y = u * u * u * cur.1 + 3.0 * u * u * t * p1.1
                            + 3.0 * u * t * t * p2.1 + t * t * t * p3.1;
                        折线.push((x, y));
                    }
                    cur = p3;
                }
            }
        }
        出.push(折线);
    }
    出
}

/// 非零环绕的扫描线填充，每像素 `4×4` 超采样 → 灰度（`0..=255`）。
pub fn 光栅化(多边形们: &[多边形], 尺寸: usize, 抗锯齿: bool) -> Vec<u8> {
    let n = 尺寸;
    let mut cov = vec![0u16; n * n];
    let 子 = if 抗锯齿 { 4usize } else { 1usize };
    let 满 = (子 * 子) as u16;

    // 收集边（跳过水平边 —— 它们对扫描线没有贡献）
    let mut 边们: Vec<(f64, f64, f64, f64)> = Vec::new();
    for 线 in 多边形们 {
        let m = 线.len();
        if m < 2 {
            continue;
        }
        for i in 0..m {
            let (x0, y0) = 线[i];
            let (x1, y1) = 线[(i + 1) % m];
            if y0 == y1 {
                continue;
            }
            边们.push((x0, y0, x1, y1));
        }
    }
    if 边们.is_empty() {
        return vec![0u8; n * n];
    }

    // 每个子扫描行：求交点 + 排序 + 前缀环绕数
    let mut 交: Vec<(f64, i32)> = Vec::with_capacity(边们.len());
    for row in 0..(n * 子) {
        let y = (row as f64 + 0.5) / 子 as f64;
        交.clear();
        for &(x0, y0, x1, y1) in &边们 {
            let (lo, hi) = if y0 < y1 { (y0, y1) } else { (y1, y0) };
            if y < lo || y >= hi {
                continue;
            }
            let t = (y - y0) / (y1 - y0);
            let x = x0 + t * (x1 - x0);
            // 方向：向上（y 减小）算 +1
            交.push((x, if y1 < y0 { 1 } else { -1 }));
        }
        if 交.is_empty() {
            continue;
        }
        交.sort_by(|a, b| a.0.partial_cmp(&b.0).unwrap_or(std::cmp::Ordering::Equal));
        // 前缀环绕数
        let mut 前缀: Vec<i32> = Vec::with_capacity(交.len());
        let mut w = 0i32;
        for &(_, d) in 交.iter() {
            前缀.push(w);
            w += d;
        }
        let py = row / 子;
        let 基 = py * n;
        for px in 0..n {
            let mut 记 = 0u16;
            for k in 0..子 {
                let sx = (px as f64 + (k as f64 + 0.5) / 子 as f64);
                // 最后一个「交点 x <= sx」的下标
                let mut lo = 0usize;
                let mut hi = 交.len();
                while lo < hi {
                    let mid = (lo + hi) / 2;
                    if 交[mid].0 <= sx {
                        lo = mid + 1;
                    } else {
                        hi = mid;
                    }
                }
                if lo > 0 {
                    let w = 前缀[lo - 1];
                    // 加上这个交点自己的方向
                    let w = w + 交[lo - 1].1;
                    if w != 0 {
                        记 += 1;
                    }
                }
            }
            cov[基 + px] += 记;
        }
    }

    // 覆盖率 → 灰度：`cov*255/满`，四舍五入
    let mut 出 = vec![0u8; n * n];
    for i in 0..n * n {
        let c = cov[i];
        出[i] = if c == 0 {
            0
        } else if c >= 满 {
            255
        } else {
            ((c as u32 * 255 + 满 as u32 / 2) / 满 as u32) as u8
        };
    }
    出
}
