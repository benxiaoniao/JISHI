//! DEFLATE 压缩（RFC 1951），零依赖手写（M341）。
//!
//! ## 为什么现在才写
//!
//! 以前 `压缩` 与 `图像.写` 写的是 **stored（不压缩）块**：zip 规范与 gzip 都
//! 允许它（合法、通用工具读得出来），但**文件不变小** —— 营造 N11 / 磐石 O-19
//! 实测 `压缩.压缩字节` 48000 → 48023 字节；中文字形 #3 实测 1752 张 64×64 PNG
//! 共 27.6 MB。解压这边早就有完整的 `inflate.rs`，缺的是**压缩器**。
//!
//! ## 这一版有什么
//!
//! - **LZ77**：32 KB 窗口、3 字节哈希链（最多走 [`链步`] 步）、最长匹配 258；
//! - **Huffman**：`固定码表` 与 `动态码表`（码长 ≤15，码长码 ≤7；
//!   码长序列用 16/17/18 做 RLE）；
//! - **三种块按位数取最小**：`dynamic` / `fixed` / `stored`（stored 仍是对
//!   已经压不动的小块/随机数据的兜底，保证输出不会因为码表开销反而涨很多）；
//! - [`deflate_raw`] 裸 deflate、[`zlib_压缩`]（2 字节头 + Adler32，给 PNG 用）；
//!   gzip 的头/尾由 `zip::gzip_deflate` 拼。
//!
//! 与 zlib 规范互通：输出可被 Python `zlib.decompress` / `gzip` / `zipfile` /
//! PIL 解开；反过来 `inflate.rs` 解 zlib/gzip 的输出。⚠️ 压缩**字节**与 zlib
//! 不保证逐字节相同（同为合法 deflate，实现选择不同）—— 口径是「双向互通 +
//! 解压内容逐字节相同」。
//!
//! ## 为什么限长用「频率压平」而不是 zlib 的 overflow 修正
//!
//! 码长必须 ≤15（码长码 ≤7）才是合法 deflate。频率极偏斜时普通 Huffman 树
//! 深度会超过 15（理论极限可到符号数）。这里先建树，太深就把频率 `f → 1 + f/2`
//! 再建（倾向更平衡，通常一两次就落回 15 内）；极端情况用「按频率降序的准定长
//! 完备码」兜底（n 个符号：`2^(k+1)-n` 个码长 k、其余 k+1，Kraft = 1 一定合法）。
//! 两种结果都是**完整**码表（Kraft = 1；单符号表长 1 是规范特例，zlib 接受），
//! 且完全确定（同一输入每次输出字节相同）。

use std::cmp::Reverse;
use std::collections::BinaryHeap;

const 窗口: usize = 32768;
const 最短匹配: usize = 3;
const 最长匹配: usize = 258;
const 哈希位数: u32 = 15;
const 哈希大小: usize = 1 << 哈希位数;
/// 每块原始字节目标。stored 块的 LEN 是 u16（最大 65535），所以定在 65535。
const 块字节: usize = 65535;
/// 哈希链最多走几步（越大压得越狠、越慢）。
const 链步: usize = 128;

const 长度基: [u16; 29] = [
    3, 4, 5, 6, 7, 8, 9, 10, 11, 13, 15, 17, 19, 23, 27, 31, 35, 43, 51, 59, 67, 83, 99, 115, 131,
    163, 195, 227, 258,
];
const 长度额外: [u8; 29] = [
    0, 0, 0, 0, 0, 0, 0, 0, 1, 1, 1, 1, 2, 2, 2, 2, 3, 3, 3, 3, 4, 4, 4, 4, 5, 5, 5, 5, 0,
];
const 距离基: [u16; 30] = [
    1, 2, 3, 4, 5, 7, 9, 13, 17, 25, 33, 49, 65, 97, 129, 193, 257, 385, 513, 769, 1025, 1537,
    2049, 3073, 4097, 6145, 8193, 12289, 16385, 24577,
];
const 距离额外: [u8; 30] = [
    0, 0, 0, 0, 1, 1, 2, 2, 3, 3, 4, 4, 5, 5, 6, 6, 7, 7, 8, 8, 9, 9, 10, 10, 11, 11, 12, 12, 13,
    13,
];
/// 动态块的码长码在码长表里的写入顺序（RFC 1951 §3.2.7）。
const 码长顺序: [usize; 19] = [
    16, 17, 18, 0, 8, 7, 9, 6, 10, 5, 11, 4, 12, 3, 13, 2, 14, 1, 15,
];

// ---------------------------------------------------------------------------
// 位写器（DEFLATE 是低位在前）
// ---------------------------------------------------------------------------

struct 位写 {
    buf: Vec<u8>,
    当前: u64,
    位数: u32,
}

impl 位写 {
    fn new() -> Self {
        位写 { buf: Vec::new(), 当前: 0, 位数: 0 }
    }

    /// 写 `n` 位（`val` 的低位先写）。
    fn 写(&mut self, val: u32, n: u32) {
        if n == 0 {
            return;
        }
        self.当前 |= (val as u64) << self.位数;
        self.位数 += n;
        while self.位数 >= 8 {
            self.buf.push((self.当前 & 0xff) as u8);
            self.当前 >>= 8;
            self.位数 -= 8;
        }
    }

    /// 对齐到下一个字节（stored 块前用）。
    fn 对齐(&mut self) {
        if self.位数 > 0 {
            self.buf.push((self.当前 & 0xff) as u8);
            self.当前 = 0;
            self.位数 = 0;
        }
    }

    fn 完成(mut self) -> Vec<u8> {
        self.对齐();
        self.buf
    }
}

// ---------------------------------------------------------------------------
// LZ77：哈希链
// ---------------------------------------------------------------------------

#[inline]
fn 哈希3(d: &[u8], p: usize) -> usize {
    let v = (d[p] as u32) | ((d[p + 1] as u32) << 8) | ((d[p + 2] as u32) << 16);
    (v.wrapping_mul(0x1E35_A7BD) >> (32 - 哈希位数)) as usize
}

fn 插(数据: &[u8], p: usize, head: &mut [usize], prev: &mut [usize]) {
    if p + 最短匹配 > 数据.len() {
        return;
    }
    let h = 哈希3(数据, p);
    prev[p & (窗口 - 1)] = head[h];
    head[h] = p;
}

/// 在位置 `p` 往前找工作区里的最长匹配 `(长度, 距离)`；没有返回 `(0, 0)`。
fn 找匹配(数据: &[u8], p: usize, head: &[usize], prev: &[usize]) -> (usize, usize) {
    if p + 最短匹配 > 数据.len() {
        return (0, 0);
    }
    let 最长 = (数据.len() - p).min(最长匹配);
    let mut 最佳长 = 最短匹配 - 1;
    let mut 最佳距 = 0usize;
    let mut cur = head[哈希3(数据, p)];
    let mut 步 = 0usize;
    while cur != usize::MAX && 步 < 链步 {
        if cur >= p {
            break;
        }
        let 距 = p - cur;
        if 距 > 窗口 {
            break;
        }
        // 快速筛：最佳长那一位不同就不可能更长。
        if 数据[cur + 最佳长] == 数据[p + 最佳长] && 数据[cur] == 数据[p] {
            let mut l = 1usize;
            while l < 最长 && 数据[cur + l] == 数据[p + l] {
                l += 1;
            }
            if l > 最佳长 {
                最佳长 = l;
                最佳距 = 距;
                if 最佳长 >= 最长 {
                    break;
                }
            }
        }
        cur = prev[cur & (窗口 - 1)];
        步 += 1;
    }
    if 最佳长 >= 最短匹配 {
        (最佳长, 最佳距)
    } else {
        (0, 0)
    }
}

// ---------------------------------------------------------------------------
// Huffman 码长
// ---------------------------------------------------------------------------

/// 按频率建 Huffman 树，返回每个叶子的深度（与 `符号们` 一一对应）。
fn 建树深度(频率们: &[u64]) -> Vec<usize> {
    let n = 频率们.len();
    if n <= 1 {
        return vec![0; n];
    }
    let mut 子左 = vec![usize::MAX; 2 * n];
    let mut 子右 = vec![usize::MAX; 2 * n];
    let mut 总 = vec![0u64; 2 * n];
    let mut 堆: BinaryHeap<Reverse<(u64, usize)>> = BinaryHeap::new();
    for (i, &f) in 频率们.iter().enumerate() {
        总[i] = f;
        堆.push(Reverse((f, i)));
    }
    let mut 下一个 = n;
    while 堆.len() > 1 {
        let Reverse((f1, a)) = 堆.pop().unwrap();
        let Reverse((f2, b)) = 堆.pop().unwrap();
        总[下一个] = f1 + f2;
        子左[下一个] = a;
        子右[下一个] = b;
        堆.push(Reverse((总[下一个], 下一个)));
        下一个 += 1;
    }
    let 根 = 堆.pop().unwrap().0 .1;
    let mut 深 = vec![0usize; 下一个];
    let mut 栈 = vec![根];
    while let Some(u) = 栈.pop() {
        if u < n {
            continue;
        }
        let l = 子左[u];
        let r = 子右[u];
        深[l] = 深[u] + 1;
        深[r] = 深[u] + 1;
        if l >= n {
            栈.push(l);
        }
        if r >= n {
            栈.push(r);
        }
    }
    深[..n].to_vec()
}

/// 生成码长（≤ `最大位` 的完整码表）。
///
/// `必须完备 = true` 时：单个符号的码表补一个占位符号（长度 1、频率 0），
/// 因为 zlib 对**码长码表**（CODES）不接受不完备码（单码特例只给 LENS / DISTS）。
fn 码长(频: &[u32], 最大位: usize, 必须完备: bool) -> Vec<u8> {
    let n = 频.len();
    let mut out = vec![0u8; n];
    let 有: Vec<usize> = (0..n).filter(|&i| 频[i] > 0).collect();
    if 有.is_empty() {
        return out;
    }
    if 有.len() == 1 {
        out[有[0]] = 1;
        if 必须完备 && n >= 2 {
            let 另 = if 有[0] == 0 { 1 } else { 0 };
            out[另] = 1;
        }
        return out;
    }
    let mut 频率: Vec<u64> = 有.iter().map(|&i| 频[i] as u64).collect();
    for _轮 in 0..64 {
        let 深 = 建树深度(&频率);
        if 深.iter().all(|&d| d <= 最大位) {
            for (k, &i) in 有.iter().enumerate() {
                out[i] = 深[k] as u8;
            }
            return out;
        }
        // 太深：大频率减半（压平分布），再建一次树。
        let mut 变了 = false;
        for f in 频率.iter_mut() {
            if *f > 1 {
                *f = 1 + (*f >> 1);
                变了 = true;
            }
        }
        if !变了 {
            break;
        }
    }
    // 兜底：按频率降序的「准定长」完整码（n 个符号：2^(k+1)-n 个长度 k，其余 k+1）。
    let mut 序: Vec<usize> = (0..有.len()).collect();
    序.sort_by(|&a, &b| 频[有[b]].cmp(&频[有[a]]).then(有[a].cmp(&有[b])));
    let n2 = 有.len();
    let mut k = 0usize;
    while (1usize << (k + 1)) < n2 {
        k += 1;
    }
    let 短 = (1usize << (k + 1)) - n2;
    for (r, &idx) in 序.iter().enumerate() {
        out[有[idx]] = (if r < 短 { k } else { k + 1 }) as u8;
    }
    out
}

fn 反转位(mut c: u16, n: usize) -> u16 {
    let mut r = 0u16;
    for _ in 0..n {
        r = (r << 1) | (c & 1);
        c >>= 1;
    }
    r
}

/// canonical 码字（已按 deflate 位序反转，可以直接 `位写::写`）。
fn 生成码(长度们: &[u8], 最大位: usize) -> Vec<u16> {
    let mut 计数 = vec![0u16; 最大位 + 1];
    for &l in 长度们 {
        if l > 0 {
            计数[l as usize] += 1;
        }
    }
    let mut 下一个 = vec![0u16; 最大位 + 1];
    let mut code = 0u16;
    for bits in 1..=最大位 {
        code = (code + 计数[bits - 1]) << 1;
        下一个[bits] = code;
    }
    let mut 码们 = vec![0u16; 长度们.len()];
    for (sym, &l) in 长度们.iter().enumerate() {
        if l > 0 {
            let c = 下一个[l as usize];
            下一个[l as usize] += 1;
            码们[sym] = 反转位(c, l as usize);
        }
    }
    码们
}

// ---------------------------------------------------------------------------
// 固定码表
// ---------------------------------------------------------------------------

struct 固定表 {
    lit_len: Vec<u8>,
    lit_code: Vec<u16>,
    dist_len: Vec<u8>,
    dist_code: Vec<u16>,
}

impl 固定表 {
    fn new() -> Self {
        let mut lit_len = vec![0u8; 288];
        for (i, l) in lit_len.iter_mut().enumerate() {
            *l = if i < 144 {
                8
            } else if i < 256 {
                9
            } else if i < 280 {
                7
            } else {
                8
            };
        }
        let dist_len = vec![5u8; 30];
        let lit_code = 生成码(&lit_len, 9);
        let dist_code = 生成码(&dist_len, 5);
        固定表 { lit_len, lit_code, dist_len, dist_code }
    }
}

// ---------------------------------------------------------------------------
// 记号与码长 RLE
// ---------------------------------------------------------------------------

#[derive(Clone, Copy)]
enum 记号 {
    字(u8),
    对(u16, u16), // (长度 3..258, 距离 1..32768)
}

fn 长度符号(len: usize) -> usize {
    let mut i = 0usize;
    while i < 28 && len >= 长度基[i + 1] as usize {
        i += 1;
    }
    i
}

fn 距离符号(dist: usize) -> (usize, u16, u8) {
    let mut i = 29usize;
    while i > 0 && dist < 距离基[i] as usize {
        i -= 1;
    }
    (i, (dist - 距离基[i] as usize) as u16, 距离额外[i])
}

/// 码长序列 → `(符号, 额外位, 额外值)` 列表（16 重复前值 / 17 重复 0 短段 / 18 重复 0 长段）。
fn 码长_rle(长度们: &[u8]) -> Vec<(u8, u8, u16)> {
    let mut out = Vec::new();
    let mut i = 0usize;
    while i < 长度们.len() {
        let v = 长度们[i];
        let mut run = 1usize;
        while i + run < 长度们.len() && 长度们[i + run] == v {
            run += 1;
        }
        let 总长 = run;
        if v == 0 {
            while run >= 11 {
                let n = run.min(138);
                out.push((18, 7, (n - 11) as u16));
                run -= n;
            }
            while run >= 3 {
                let n = run.min(10);
                out.push((17, 3, (n - 3) as u16));
                run -= n;
            }
            while run > 0 {
                out.push((0, 0, 0));
                run -= 1;
            }
        } else {
            out.push((v, 0, 0));
            run -= 1;
            while run >= 3 {
                let n = run.min(6);
                out.push((16, 2, (n - 3) as u16));
                run -= n;
            }
            while run > 0 {
                out.push((v, 0, 0));
                run -= 1;
            }
        }
        i += 总长;
    }
    out
}

// ---------------------------------------------------------------------------
// 动态块
// ---------------------------------------------------------------------------

struct 动态计划 {
    lit_len: Vec<u8>,
    dist_len: Vec<u8>,
    hlit: usize,
    hdist: usize,
    rle: Vec<(u8, u8, u16)>,
    cl_len: Vec<u8>,
    hclen: usize,
    /// 数据 + 头总共要多少位（不含当前位对齐）。
    位数: usize,
}

fn 做动态计划(
    lit_freq: &[u32; 286],
    dist_freq: &[u32; 30],
    tokens: &[记号],
) -> 动态计划 {
    let lit_len = 码长(lit_freq, 15, false);
    let mut dist_len = 码长(dist_freq, 15, false);
    if dist_len.iter().all(|&x| x == 0) {
        // 没有距离符号：给一条长度 1 的占位距离码（zlib 对 DISTS 接受单码长 1）。
        dist_len[0] = 1;
    }
    let mut hlit = 257usize;
    for i in (257..286).rev() {
        if lit_len[i] != 0 {
            hlit = i + 1;
            break;
        }
    }
    let mut hdist = 1usize;
    for i in (0..30).rev() {
        if dist_len[i] != 0 {
            hdist = i + 1;
            break;
        }
    }
    let mut 全码长 = Vec::with_capacity(hlit + hdist);
    全码长.extend_from_slice(&lit_len[..hlit]);
    全码长.extend_from_slice(&dist_len[..hdist]);
    let rle = 码长_rle(&全码长);
    let mut cl_freq = [0u32; 19];
    for &(sym, _, _) in &rle {
        cl_freq[sym as usize] += 1;
    }
    let cl_len = 码长(&cl_freq, 7, true);
    let mut hclen = 4usize;
    for i in (4..19).rev() {
        if cl_len[码长顺序[i]] != 0 {
            hclen = i + 1;
            break;
        }
    }
    // 位数估算
    let mut 位数 = 3 + 5 + 5 + 4 + 3 * hclen;
    for &(sym, 额外位, _) in &rle {
        位数 += cl_len[sym as usize] as usize + 额外位 as usize;
    }
    for tok in tokens {
        match *tok {
            记号::字(b) => 位数 += lit_len[b as usize] as usize,
            记号::对(len, dist) => {
                let li = 长度符号(len as usize);
                位数 += lit_len[257 + li] as usize + 长度额外[li] as usize;
                let (di, _, deb) = 距离符号(dist as usize);
                位数 += dist_len[di] as usize + deb as usize;
            }
        }
    }
    位数 += lit_len[256] as usize; // 块结束符
    动态计划 { lit_len, dist_len, hlit, hdist, rle, cl_len, hclen, 位数 }
}

fn 写记号们(
    bw: &mut 位写,
    tokens: &[记号],
    lit_len: &[u8],
    lit_code: &[u16],
    dist_len: &[u8],
    dist_code: &[u16],
) {
    for tok in tokens {
        match *tok {
            记号::字(b) => {
                let s = b as usize;
                bw.写(lit_code[s] as u32, lit_len[s] as u32);
            }
            记号::对(len, dist) => {
                let li = 长度符号(len as usize);
                let sym = 257 + li;
                bw.写(lit_code[sym] as u32, lit_len[sym] as u32);
                let eb = 长度额外[li] as u32;
                if eb > 0 {
                    bw.写((len as usize - 长度基[li] as usize) as u32, eb);
                }
                let (di, ev, deb) = 距离符号(dist as usize);
                bw.写(dist_code[di] as u32, dist_len[di] as u32);
                if deb > 0 {
                    bw.写(ev as u32, deb as u32);
                }
            }
        }
    }
    bw.写(lit_code[256] as u32, lit_len[256] as u32);
}

fn 写动态(bw: &mut 位写, 计划: &动态计划, tokens: &[记号], 最后: bool) {
    bw.写(if 最后 { 1 } else { 0 }, 1);
    bw.写(2, 2);
    bw.写((计划.hlit - 257) as u32, 5);
    bw.写((计划.hdist - 1) as u32, 5);
    bw.写((计划.hclen - 4) as u32, 4);
    for i in 0..计划.hclen {
        bw.写(计划.cl_len[码长顺序[i]] as u32, 3);
    }
    let cl_code = 生成码(&计划.cl_len, 7);
    for &(sym, 额外位, 额外值) in &计划.rle {
        let s = sym as usize;
        bw.写(cl_code[s] as u32, 计划.cl_len[s] as u32);
        if 额外位 > 0 {
            bw.写(额外值 as u32, 额外位 as u32);
        }
    }
    let lit_code = 生成码(&计划.lit_len, 15);
    let dist_code = 生成码(&计划.dist_len, 15);
    写记号们(bw, tokens, &计划.lit_len, &lit_code, &计划.dist_len, &dist_code);
}

fn 写固定(bw: &mut 位写, 固定: &固定表, tokens: &[记号], 最后: bool) {
    bw.写(if 最后 { 1 } else { 0 }, 1);
    bw.写(1, 2);
    写记号们(bw, tokens, &固定.lit_len, &固定.lit_code, &固定.dist_len, &固定.dist_code);
}

fn 写存储(bw: &mut 位写, 数据: &[u8], 起: usize, 止: usize, 最后: bool) {
    let n = (止 - 起) as u16;
    bw.写(if 最后 { 1 } else { 0 }, 1);
    bw.写(0, 2);
    bw.对齐();
    bw.buf.extend_from_slice(&n.to_le_bytes());
    bw.buf.extend_from_slice(&(!n).to_le_bytes());
    bw.buf.extend_from_slice(&数据[起..止]);
}

/// 写一个块：比较 dynamic / fixed / stored 的位数，取最小的那个。
fn 写块(
    bw: &mut 位写,
    数据: &[u8],
    起: usize,
    止: usize,
    tokens: &[记号],
    最后: bool,
    固定: &固定表,
) {
    let mut lit_freq = [0u32; 286];
    let mut dist_freq = [0u32; 30];
    let mut 固定位 = 3usize + 固定.lit_len[256] as usize;
    for tok in tokens {
        match *tok {
            记号::字(b) => {
                lit_freq[b as usize] += 1;
                固定位 += 固定.lit_len[b as usize] as usize;
            }
            记号::对(len, dist) => {
                let li = 长度符号(len as usize);
                lit_freq[257 + li] += 1;
                固定位 += 固定.lit_len[257 + li] as usize + 长度额外[li] as usize;
                let (di, _, deb) = 距离符号(dist as usize);
                dist_freq[di] += 1;
                固定位 += 固定.dist_len[di] as usize + deb as usize;
            }
        }
    }
    lit_freq[256] = 1;
    let 计划 = 做动态计划(&lit_freq, &dist_freq, tokens);
    let 当前位数 = bw.位数 as usize;
    let 到对齐 = (8 - ((当前位数 + 3) % 8)) % 8;
    let 存储位 = 3 + 到对齐 + 32 + 8 * (止 - 起);

    if 计划.位数 <= 固定位 && 计划.位数 <= 存储位 {
        写动态(bw, &计划, tokens, 最后);
    } else if 固定位 <= 存储位 {
        写固定(bw, 固定, tokens, 最后);
    } else {
        写存储(bw, 数据, 起, 止, 最后);
    }
}

// ---------------------------------------------------------------------------
// 对外：裸 deflate / zlib
// ---------------------------------------------------------------------------

/// 把数据压成**裸 deflate**（没有 zlib / gzip 包装）。
pub(crate) fn deflate_raw(数据: &[u8]) -> Vec<u8> {
    let mut bw = 位写::new();
    let 固定 = 固定表::new();
    if 数据.is_empty() {
        // 空输入：固定块只写 EOB（10 位 → 2 字节），zlib / gzip 都认。
        bw.写(1, 1);
        bw.写(1, 2);
        bw.写(固定.lit_code[256] as u32, 固定.lit_len[256] as u32);
        return bw.完成();
    }
    let mut head = vec![usize::MAX; 哈希大小];
    let mut prev = vec![usize::MAX; 窗口];
    let mut tokens: Vec<记号> = Vec::with_capacity(块字节 / 2);
    let mut p = 0usize;
    let mut 块起 = 0usize;
    while p < 数据.len() {
        let (len, dist) = 找匹配(数据, p, &head, &prev);
        if len >= 最短匹配 {
            tokens.push(记号::对(len as u16, dist as u16));
            let 末 = p + len;
            let mut k = p;
            while k < 末 {
                插(数据, k, &mut head, &mut prev);
                k += 1;
            }
            p = 末;
        } else {
            tokens.push(记号::字(数据[p]));
            插(数据, p, &mut head, &mut prev);
            p += 1;
        }
        if p - 块起 >= 块字节 && p < 数据.len() {
            写块(&mut bw, 数据, 块起, p, &tokens, false, &固定);
            tokens.clear();
            块起 = p;
        }
    }
    写块(&mut bw, 数据, 块起, 数据.len(), &tokens, true, &固定);
    bw.完成()
}

pub(crate) fn adler32(数据: &[u8]) -> u32 {
    const 模: u32 = 65521;
    let (mut a, mut b) = (1u32, 0u32);
    for 段 in 数据.chunks(5552) {
        for &x in 段 {
            a += x as u32;
            b += a;
        }
        a %= 模;
        b %= 模;
    }
    (b << 16) | a
}

/// zlib 包装（2 字节头 + deflate + Adler32 大端）——用于 PNG 的 IDAT。
pub(crate) fn zlib_压缩(数据: &[u8]) -> Vec<u8> {
    let mut out = Vec::with_capacity(数据.len() / 2 + 16);
    // CMF/FLG：(0x78, 0x01) —— CM=8(deflate)、CINFO=7(32K 窗口)、
    // (0x78<<8 | 0x01) % 31 == 0。FLEVEL=0 只是给 zlib 的提示，不影响解码。
    out.push(0x78);
    out.push(0x01);
    out.extend_from_slice(&deflate_raw(数据));
    out.extend_from_slice(&adler32(数据).to_be_bytes());
    out
}
