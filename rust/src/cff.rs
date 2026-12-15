//! CFF / Type 2 charstring（M300）—— 零依赖手写，给 `字体` 补上 `.otf`。
//!
//! Python 侧 `oracle/jishi/stdlib/字体.py` 里有同一份算法（逐函数镜像）。
//! 取舍见 `docs/设计决策.md` D152。
//!
//! ## 支持面（只做这些）
//!
//! * **表结构**：Header / Name INDEX / Top DICT / String INDEX / Global Subrs /
//!   CharStrings / Private DICT（含 Local Subrs）/ **FDArray + FDSelect**（CID 键字体，
//!   思源黑/宋就是这一类）/ FontMatrix。
//! * **算子**：rmoveto / hmoveto / vmoveto / rlineto / hlineto / vlineto /
//!   rrcurveto / rcurveline / rlinecurve / vvcurveto / hhcurveto / vhcurveto /
//!   hvcurveto（**含"第 5 个参数"那条规范**）/ callsubr / callgsubr / return /
//!   endchar / hstem·vstem·hstemhm·vstemhm / hintmask·cntrmask（**只数数量、跳过掩码**）/
//!   flex 家族（hflex / flex / hflex1 / flex1）。
//! * **不做**：hinting 真正生效（stem 只用来算 hintmask 的字节数）、`seac` 式 endchar、
//!   算术/逻辑算子（`12 x` 的其他项）—— 遇到就**明确报错**，不静默画错。
//!
//! ## 为什么 hintmask 只数不画
//!
//! 真正按 hint 调坐标是 hinting 的活，而本项目明确不做 hinting（见 M299 的取舍）；
//! 但**必须知道有几个 stem**，否则 hintmask 后面那几个掩码字节会被当成数字或算子读进去
//! （症状：字形突然乱掉，且只在带 hint 的字上出现）。

use crate::font::{段, 路径};

/// 一个 FD（Font DICT）：局部子程序 + 宽度默认值。
pub struct Fd {
    pub subrs: Vec<(usize, usize)>,
    pub default_width: f64,
    pub nominal_width: f64,
}

/// FDSelect：字形 → FD 编号。
pub enum FdSelect {
    全(u8),
    区(Vec<(u16, u8)>),
}

pub struct Cff {
    pub charstrings: Vec<(usize, usize)>,
    pub gsubrs: Vec<(usize, usize)>,
    pub fds: Vec<Fd>,
    pub fdselect: FdSelect,
    pub fontmatrix: [f64; 6],
    pub cid: bool,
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

/// 一个 INDEX 表：返回各项的 `(起点, 长度)` 与「表末尾位置」。
fn 读index(b: &[u8], off: usize) -> (Vec<(usize, usize)>, usize) {
    let count = u16at(b, off) as usize;
    if count == 0 {
        return (Vec::new(), off + 2);
    }
    let osz = u8at(b, off + 2) as usize;
    if osz == 0 || osz > 4 {
        return (Vec::new(), off + 2);
    }
    let bp = off + 3;
    let mut offs = Vec::with_capacity(count + 1);
    for i in 0..=count {
        let mut v = 0usize;
        for k in 0..osz {
            v = (v << 8) | u8at(b, bp + i * osz + k) as usize;
        }
        offs.push(v);
    }
    let base = bp + (count + 1) * osz - 1;
    let mut out = Vec::with_capacity(count);
    for i in 0..count {
        out.push((base + offs[i], offs[i + 1].saturating_sub(offs[i])));
    }
    (out, base + offs[count])
}

/// 解一个 DICT：返回 `(算子, 操作数们)`。算子 `12 x` 记成 `1200 + x`。
fn 读dict(b: &[u8], 起: usize, 长: usize) -> Vec<(u16, Vec<f64>)> {
    let mut out = Vec::new();
    let mut ops: Vec<f64> = Vec::new();
    let mut i = 起;
    let 止 = 起 + 长;
    while i < 止 {
        let v = b[i];
        if v <= 21 {
            let key = if v == 12 {
                let k = 1200 + u8at(b, i + 1) as u16;
                i += 2;
                k
            } else {
                i += 1;
                v as u16
            };
            out.push((key, std::mem::take(&mut ops)));
        } else if v == 28 {
            ops.push(i16at(b, i + 1) as f64);
            i += 3;
        } else if v == 29 {
            ops.push(u32at(b, i + 1) as i32 as f64);
            i += 5;
        } else if v == 30 {
            // real：BCD 串，以 0xF 结束
            i += 1;
            let mut s = String::new();
            'outer: while i < 止 {
                let byte = b[i];
                i += 1;
                for nib in [byte >> 4, byte & 0x0F] {
                    if nib == 0x0F {
                        break 'outer;
                    }
                    s.push(match nib {
                        0..=9 => (b'0' + nib) as char,
                        0xA => '.',
                        0xB => 'E',
                        0xC => '-',
                        _ => ' ',
                    });
                }
            }
            ops.push(s.trim().parse::<f64>().unwrap_or(0.0));
        } else if (32..=246).contains(&v) {
            ops.push(v as f64 - 139.0);
            i += 1;
        } else if (247..=250).contains(&v) {
            ops.push((v as f64 - 247.0) * 256.0 + u8at(b, i + 1) as f64 + 108.0);
            i += 2;
        } else if (251..=254).contains(&v) {
            ops.push(-(v as f64 - 251.0) * 256.0 - u8at(b, i + 1) as f64 - 108.0);
            i += 2;
        } else {
            // 255：16.16 定点
            ops.push(i16at(b, i + 1) as f64 / 65536.0);
            i += 3;
        }
    }
    out
}

fn 取一笔(d: &[(u16, Vec<f64>)], key: u16) -> Option<Vec<f64>> {
    d.iter().find(|(k, _)| *k == key).map(|(_, v)| v.clone())
}

fn 取首(d: &[(u16, Vec<f64>)], key: u16) -> f64 {
    取一笔(d, key).and_then(|v| v.first().copied()).unwrap_or(0.0)
}

impl Cff {
    /// 解一份 CFF 表。`数据` 是整个字体文件，`cff` 是 CFF 表的起点。
    pub fn 解析(数据: &[u8], cff: usize) -> Result<Cff, String> {
        if 数据.len() < cff + 4 {
            return Err("CFF 表被截断了".to_string());
        }
        let 版本 = 数据[cff];
        if 版本 != 1 {
            return Err(format!("CFF 版本 {版本} 不支持（只做 1）"));
        }
        let hsz = 数据[cff + 2] as usize;
        let (_names, a) = 读index(数据, cff + hsz);
        let (tops, a) = 读index(数据, a);
        let (_strings, a) = 读index(数据, a);
        let (gsubrs, a) = 读index(数据, a);
        let _ = a;
        if tops.is_empty() {
            return Err("CFF 里没有 Top DICT".to_string());
        }
        let (t起, t长) = tops[0];
        let top = 读dict(数据, t起, t长);
        let cid = 取一笔(&top, 1230).is_some(); // 12 30 = ROS

        // CharStrings（算子 17）
        let cs_off = 取首(&top, 17);
        if cs_off <= 0.0 {
            return Err("CFF 里没有 CharStrings".to_string());
        }
        let (charstrings, _) = 读index(数据, cff + cs_off as usize);
        if charstrings.is_empty() {
            return Err("CFF 的 CharStrings 是空的".to_string());
        }

        // FontMatrix（12 7）：缺省 [0.001 0 0 0.001 0 0]
        let fontmatrix = match 取一笔(&top, 1207) {
            Some(v) if v.len() >= 6 => [v[0], v[1], v[2], v[3], v[4], v[5]],
            _ => [0.001, 0.0, 0.0, 0.001, 0.0, 0.0],
        };

        // FDArray（12 36）/ FDSelect（12 37）：CID 键字体的每个 FD 有自己的 Private
        let mut fds = Vec::new();
        let mut fdselect = FdSelect::全(0);
        if cid {
            let fda = 取首(&top, 1236);
            if fda > 0.0 {
                let (dicts, _) = 读index(数据, cff + fda as usize);
                for (起, 长) in dicts {
                    let d = 读dict(数据, 起, 长);
                    fds.push(读private(数据, cff, &d));
                }
            }
            let fds_off = 取首(&top, 1237);
            if fds_off > 0.0 {
                fdselect = 读fdselect(数据, cff + fds_off as usize);
            }
        } else {
            fds.push(读private(数据, cff, &top));
        }
        if fds.is_empty() {
            fds.push(Fd { subrs: Vec::new(), default_width: 0.0, nominal_width: 0.0 });
        }

        Ok(Cff { charstrings, gsubrs, fds, fdselect, fontmatrix, cid })
    }

    pub fn fd号(&self, gid: u16) -> usize {
        match &self.fdselect {
            FdSelect::全(i) => *i as usize,
            FdSelect::区(区们) => {
                for (i, (起, fd)) in 区们.iter().enumerate() {
                    let 止 = 区们.get(i + 1).map(|x| x.0).unwrap_or(0xFFFF);
                    if *起 <= gid && gid < 止 {
                        return *fd as usize;
                    }
                }
                区们.last().map(|x| x.1 as usize).unwrap_or(0)
            }
        }
    }

    /// 跑一遍 Type 2 charstring，得到**路径**（font units，y 向上）。
    pub fn 路径(&self, 数据: &[u8], gid: u16) -> Result<Vec<路径>, String> {
        let fd = self.fds.get(self.fd号(gid)).or_else(|| self.fds.first())
            .ok_or_else(|| "CFF 里一个 FD 都没有".to_string())?;
        let (cs起, cs长) = match self.charstrings.get(gid as usize) {
            Some(v) => *v,
            None => return Err(format!("字形号 {gid} 超出 CFF 的 CharStrings")),
        };
        let mut 跑 = 执行器 {
            数据,
            gsubrs: &self.gsubrs,
            lsubrs: &fd.subrs,
            st: Vec::new(),
            路径们: Vec::new(),
            当: Vec::new(),
            x: 0.0,
            y: 0.0,
            起: (0.0, 0.0),
            nstems: 0,
            完: false,
            深度: 0,
        };
        跑.跑段(cs起, cs长)?;
        if !跑.当.is_empty() {
            let 段们 = std::mem::take(&mut 跑.当);
            跑.路径们.push(路径 { 起: 跑.起, 段们 });
        }
        Ok(跑.路径们)
    }
}

fn 读private(数据: &[u8], cff: usize, d: &[(u16, Vec<f64>)]) -> Fd {
    let priv_ = match 取一笔(d, 18) {
        Some(v) if v.len() >= 2 => v,
        _ => return Fd { subrs: Vec::new(), default_width: 0.0, nominal_width: 0.0 },
    };
    let size = priv_[0] as usize;
    let off = priv_[1] as usize;
    let pd = 读dict(数据, cff + off, size);
    let subrs = match 取笔首(&pd, 19) {
        Some(s) if s > 0.0 => 读index(数据, cff + off + s as usize).0,
        _ => Vec::new(),
    };
    Fd {
        subrs,
        default_width: 取首(&pd, 20),
        nominal_width: 取首(&pd, 21),
    }
}

fn 取笔首(d: &[(u16, Vec<f64>)], key: u16) -> Option<f64> {
    取一笔(d, key).and_then(|v| v.first().copied())
}

fn 读fdselect(数据: &[u8], s: usize) -> FdSelect {
    let fmt = u8at(数据, s);
    match fmt {
        0 => FdSelect::全(u8at(数据, s + 1)),
        3 => {
            let n = u16at(数据, s + 1) as usize;
            let mut 区 = Vec::with_capacity(n);
            for i in 0..n {
                let 起 = u16at(数据, s + 3 + i * 3);
                let fd = u8at(数据, s + 5 + i * 3);
                区.push((起, fd));
            }
            FdSelect::区(区)
        }
        _ => FdSelect::全(0), // 格式 4/… 罕见：退回 0 号 FD（至少不会崩）
    }
}

fn bias(n: usize) -> i32 {
    if n < 1240 {
        107
    } else if n < 33900 {
        1131
    } else {
        32768
    }
}

struct 执行器<'a> {
    数据: &'a [u8],
    gsubrs: &'a [(usize, usize)],
    lsubrs: &'a [(usize, usize)],
    st: Vec<f64>,
    路径们: Vec<路径>,
    当: Vec<段>,
    x: f64,
    y: f64,
    /// 当前路径的起点（font units）——`moveto` 时更新
    起: (f64, f64),
    nstems: i32,
    完: bool,
    深度: u8,
}

impl<'a> 执行器<'a> {
    fn moveto(&mut self, dx: f64, dy: f64) {
        self.x += dx;
        self.y += dy;
        if !self.当.is_empty() {
            let 段们 = std::mem::take(&mut self.当);
            self.路径们.push(路径 { 起: self.起, 段们 });
        }
        self.起 = (self.x, self.y);
        self.当.clear();
    }

    fn 曲线(&mut self, c1: (f64, f64), c2: (f64, f64), e: (f64, f64)) {
        self.当.push(段::曲3(c1.0, c1.1, c2.0, c2.1, e.0, e.1));
        self.x = e.0;
        self.y = e.1;
    }

    fn 直线(&mut self, dx: f64, dy: f64) {
        self.x += dx;
        self.y += dy;
        self.当.push(段::线(self.x, self.y));
    }

    /// 取一个数字；不是数字就返回 `None`。
    fn 数(&mut self, i: &mut usize, 起: usize, 长: usize) -> Option<f64> {
        let b = self.数据;
        let p = 起 + *i;
        if p >= 起 + 长 {
            return None;
        }
        let v = b[p];
        if v == 28 {
            *i += 3;
            Some(i16at(b, p + 1) as f64)
        } else if v == 255 {
            *i += 5;
            Some(u32at(b, p + 1) as i32 as f64 / 65536.0)
        } else if (32..=246).contains(&v) {
            *i += 1;
            Some(v as f64 - 139.0)
        } else if (247..=250).contains(&v) {
            *i += 2;
            Some((v as f64 - 247.0) * 256.0 + b[p + 1] as f64 + 108.0)
        } else if (251..=254).contains(&v) {
            *i += 2;
            Some(-(v as f64 - 251.0) * 256.0 - b[p + 1] as f64 - 108.0)
        } else {
            None
        }
    }

    fn 跑段(&mut self, 起: usize, 长: usize) -> Result<(), String> {
        if self.深度 > 12 {
            return Err("charstring 的 subr 递归太深（可能是坏字体）".to_string());
        }
        let mut i = 0usize;
        while i < 长 {
            if self.完 {
                return Ok(());
            }
            if let Some(v) = self.数(&mut i, 起, 长) {
                self.st.push(v);
                continue;
            }
            let op = self.数据[起 + i];
            i += 1;
            let mut op2 = -1i32;
            if op == 12 {
                if i >= 长 {
                    break;
                }
                op2 = self.数据[起 + i] as i32;
                i += 1;
            }
            match op {
                1 | 3 | 18 | 23 => {
                    self.nstems += (self.st.len() / 2) as i32;
                    self.st.clear();
                }
                19 | 20 => {
                    if !self.st.is_empty() {
                        self.nstems += (self.st.len() / 2) as i32;
                        self.st.clear();
                    }
                    i += ((self.nstems + 7) / 8) as usize;
                }
                21 => {
                    // rmoveto
                    if self.st.len() > 2 {
                        self.st.remove(0); // 宽度
                    }
                    let n = self.st.len();
                    if n < 2 {
                        return Err("rmoveto 参数不够".to_string());
                    }
                    self.moveto(self.st[n - 2], self.st[n - 1]);
                    self.st.clear();
                }
                22 => {
                    if self.st.len() > 1 {
                        self.st.remove(0);
                    }
                    let v = *self.st.last().unwrap_or(&0.0);
                    self.moveto(v, 0.0);
                    self.st.clear();
                }
                4 => {
                    if self.st.len() > 1 {
                        self.st.remove(0);
                    }
                    let v = *self.st.last().unwrap_or(&0.0);
                    self.moveto(0.0, v);
                    self.st.clear();
                }
                5 => {
                    let mut k = 0;
                    while k + 1 < self.st.len() {
                        self.直线(self.st[k], self.st[k + 1]);
                        k += 2;
                    }
                    self.st.clear();
                }
                6 | 7 => {
                    let mut horiz = op == 6;
                    let vals = std::mem::take(&mut self.st);
                    for v in vals {
                        if horiz {
                            self.直线(v, 0.0);
                        } else {
                            self.直线(0.0, v);
                        }
                        horiz = !horiz;
                    }
                }
                8 => {
                    let mut k = 0;
                    while k + 5 < self.st.len() {
                        let (x0, y0) = (self.x, self.y);
                        let c1 = (x0 + self.st[k], y0 + self.st[k + 1]);
                        let c2 = (c1.0 + self.st[k + 2], c1.1 + self.st[k + 3]);
                        let e = (c2.0 + self.st[k + 4], c2.1 + self.st[k + 5]);
                        self.曲线(c1, c2, e);
                        k += 6;
                    }
                    self.st.clear();
                }
                24 => {
                    // rcurveline
                    let n = self.st.len();
                    let mut k = 0;
                    while k + 5 < n.saturating_sub(2) {
                        let (x0, y0) = (self.x, self.y);
                        let c1 = (x0 + self.st[k], y0 + self.st[k + 1]);
                        let c2 = (c1.0 + self.st[k + 2], c1.1 + self.st[k + 3]);
                        let e = (c2.0 + self.st[k + 4], c2.1 + self.st[k + 5]);
                        self.曲线(c1, c2, e);
                        k += 6;
                    }
                    if k + 1 < n {
                        self.直线(self.st[k], self.st[k + 1]);
                    }
                    self.st.clear();
                }
                25 => {
                    // rlinecurve
                    let n = self.st.len();
                    let mut k = 0;
                    while k + 1 < n.saturating_sub(6) {
                        self.直线(self.st[k], self.st[k + 1]);
                        k += 2;
                    }
                    if k + 5 < n {
                        let (x0, y0) = (self.x, self.y);
                        let c1 = (x0 + self.st[k], y0 + self.st[k + 1]);
                        let c2 = (c1.0 + self.st[k + 2], c1.1 + self.st[k + 3]);
                        let e = (c2.0 + self.st[k + 4], c2.1 + self.st[k + 5]);
                        self.曲线(c1, c2, e);
                    }
                    self.st.clear();
                }
                26 => {
                    // vvcurveto（参数个数 4n 或 4n+1，多出来的第一个是 dx1）
                    let n = self.st.len();
                    let mut k = 0;
                    let mut dx1 = 0.0;
                    if n % 4 == 1 {
                        dx1 = self.st[0];
                        k = 1;
                    }
                    while k + 3 < n {
                        let (x0, y0) = (self.x, self.y);
                        let c1 = (x0 + dx1, y0 + self.st[k]);
                        let c2 = (c1.0 + self.st[k + 1], c1.1 + self.st[k + 2]);
                        let e = (c2.0, c2.1 + self.st[k + 3]);
                        self.曲线(c1, c2, e);
                        dx1 = 0.0;
                        k += 4;
                    }
                    self.st.clear();
                }
                27 => {
                    // hhcurveto
                    let n = self.st.len();
                    let mut k = 0;
                    let mut dy1 = 0.0;
                    if n % 4 == 1 {
                        dy1 = self.st[0];
                        k = 1;
                    }
                    while k + 3 < n {
                        let (x0, y0) = (self.x, self.y);
                        let c1 = (x0 + self.st[k], y0 + dy1);
                        let c2 = (c1.0 + self.st[k + 1], c1.1 + self.st[k + 2]);
                        let e = (c2.0 + self.st[k + 3], c2.1);
                        self.曲线(c1, c2, e);
                        dy1 = 0.0;
                        k += 4;
                    }
                    self.st.clear();
                }
                30 | 31 => {
                    // vhcurveto / hvcurveto —— 🔴 参数总数 4n+1 时，最后一个参数
                    // 给最后一段曲线的「另一轴」坐标（漏了它，钩/捺会整体错位：
                    // 实测「力」的右侧竖笔被画成 10px 宽）。
                    let n = self.st.len();
                    let n组 = n / 4;
                    let 余 = n % 4;
                    let mut horiz = op == 31;
                    for gi in 0..n组 {
                        let k = gi * 4;
                        let (x0, y0) = (self.x, self.y);
                        let (c1, c2, ex, ey);
                        if horiz {
                            c1 = (x0 + self.st[k], y0);
                            c2 = (c1.0 + self.st[k + 1], c1.1 + self.st[k + 2]);
                            ex = if gi == n组 - 1 && 余 == 1 {
                                c2.0 + self.st[4 * n组]
                            } else {
                                c2.0
                            };
                            ey = c2.1 + self.st[k + 3];
                        } else {
                            c1 = (x0, y0 + self.st[k]);
                            c2 = (c1.0 + self.st[k + 1], c1.1 + self.st[k + 2]);
                            ex = c2.0 + self.st[k + 3];
                            ey = if gi == n组 - 1 && 余 == 1 {
                                c2.1 + self.st[4 * n组]
                            } else {
                                c2.1
                            };
                        }
                        self.曲线(c1, c2, (ex, ey));
                        horiz = !horiz;
                    }
                    self.st.clear();
                }
                10 | 29 => {
                    let sub = match self.st.pop() {
                        Some(v) => v,
                        None => return Err("callsubr 没有下标".to_string()),
                    };
                    let (arr, 名) = if op == 10 {
                        (self.lsubrs, "callsubr")
                    } else {
                        (self.gsubrs, "callgsubr")
                    };
                    let idx = sub as i32 + bias(arr.len());
                    if idx < 0 || idx as usize >= arr.len() {
                        return Err(format!(
                            "{名} 下标越界（{sub} → {idx}，共 {} 个）",
                            arr.len()
                        ));
                    }
                    let (起2, 长2) = arr[idx as usize];
                    self.深度 += 1;
                    self.跑段(起2, 长2)?;
                    self.深度 -= 1;
                }
                11 => return Ok(()),
                14 => {
                    self.st.clear();
                    self.完 = true;
                    return Ok(());
                }
                12 => {
                    match op2 {
                        34 => {
                            // hflex
                            let s = std::mem::take(&mut self.st);
                            if s.len() < 7 {
                                return Err("hflex 参数不够".to_string());
                            }
                            let (x0, y0) = (self.x, self.y);
                            let c1 = (x0 + s[0], y0);
                            let c2 = (c1.0 + s[1], c1.1 + s[2]);
                            let e = (c2.0 + s[3], c2.1);
                            self.曲线(c1, c2, e);
                            let c1 = (e.0 + s[4], e.1);
                            let c2 = (c1.0 + s[5], c1.1 + s[2]);
                            self.曲线(c1, c2, (c2.0 + s[6], y0));
                        }
                        35 => {
                            // flex
                            let s = std::mem::take(&mut self.st);
                            if s.len() < 13 {
                                return Err("flex 参数不够".to_string());
                            }
                            let (x0, y0) = (self.x, self.y);
                            let c1 = (x0 + s[0], y0 + s[1]);
                            let c2 = (x0 + s[2], y0 + s[3]);
                            let e = (x0 + s[4], y0 + s[5]);
                            self.曲线(c1, c2, e);
                            let c1 = (e.0 + s[6], e.1 + s[7]);
                            let c2 = (e.0 + s[8], e.1 + s[9]);
                            let e2 = (e.0 + s[10], e.1 + s[11]);
                            self.曲线(c1, c2, e2);
                            self.直线(s[12], s[13]);
                        }
                        36 => {
                            // hflex1
                            let s = std::mem::take(&mut self.st);
                            if s.len() < 9 {
                                return Err("hflex1 参数不够".to_string());
                            }
                            let (x0, y0) = (self.x, self.y);
                            let c1 = (x0 + s[0], y0 + s[1]);
                            let c2 = (x0 + s[2], y0 + s[3]);
                            let e = (x0 + s[4], y0);
                            self.曲线(c1, c2, e);
                            let c1 = (e.0 + s[5], e.1 + s[6]);
                            let c2 = (e.0 + s[7], e.1 + s[8]);
                            self.曲线(c1, c2, (e.0 + s[9], y0));
                        }
                        37 => {
                            // flex1
                            let s = std::mem::take(&mut self.st);
                            if s.len() < 11 {
                                return Err("flex1 参数不够".to_string());
                            }
                            let (x0, y0) = (self.x, self.y);
                            let dx = s[0] + s[2] + s[4] + s[6] + s[8];
                            let dy = s[1] + s[3] + s[5] + s[7] + s[9];
                            let c1 = (x0 + s[0], y0 + s[1]);
                            let c2 = (x0 + s[2], y0 + s[3]);
                            let e = (x0 + s[4], y0 + s[5]);
                            self.曲线(c1, c2, e);
                            let c1 = (e.0 + s[6], e.1 + s[7]);
                            let c2 = (e.0 + s[8], e.1 + s[9]);
                            let e2 = if dx.abs() > dy.abs() {
                                (e.0 + s[10], y0)
                            } else {
                                (x0, e.1 + s[10])
                            };
                            self.曲线(c1, c2, e2);
                        }
                        _ => {
                            return Err(format!(
                                "不支持的 Type 2 算子 12 {op2}（算术/逻辑算子这一版不做）"
                            ))
                        }
                    }
                }
                _ => return Err(format!("不认识的 Type 2 算子 {op}")),
            }
        }
        Ok(())
    }
}

