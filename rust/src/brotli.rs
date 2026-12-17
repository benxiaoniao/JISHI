//! M312：自带的 **Brotli 编码器**（RFC 7932）—— 给 `jishi 构建wasm` 直接产出 `.wasm.br`。
//!
//! ## 范围（如实写清楚）
//!
//! 合规的标准 Brotli 流：**LZ77 回溯引用 + 0 阶 Huffman 字面量**（每个 meta-block
//! 三棵树：字面量 256 符号 / 插入复制 704 符号 / 距离 64 符号；单块一种块类型、
//! 单一字面量树、`NPOSTFIX=NDIRECT=0`）。
//! - 不做：静态词典、上下文分块/上下文映射、RLE 码长压缩（码长直接编码）、多线程；
//! - 窗口：`WBITS = 16`（65520 字节回溯距离上限）；
//! - 输出可被 Node `zlib.brotliDecompressSync`、`brotli.exe`、浏览器直接解开。
//!
//! ## 流结构（对照 RFC 7932）
//!
//! - 流头：`WBITS = 16`（1 位 `0`）；
//! - 每个 meta-block（≤1 MiB）：`ISLAST`（末块 1，非末块补 `ISUNCOMPRESSED=0`）+
//!   `MNIBBLES`（4/5）+ `MLEN-1`；
//! - `NBLTYPES{L,I,D}=1`（各 1 位 `0`）、`NPOSTFIX=0`、`NDIRECT=0`、字面量上下文模式 0、
//!   `NTREESL=1`、`NTREESD=1`；
//! - 前缀码定义：≤4 个符号走**简单码**；否则**复杂码**（HSKIP=0；码长码 18 个符号
//!   全非零：按频次最高 14 个 4 位、其余 4 个 5 位，Kraft 和 32；码长序列去尾零）；
//! - 数据：每条命令 = 插入复制码 + 插入/复制 extra bits + 字面量 + 距离码 + 距离 extra bits；
//!   命令一律用「显式距离」区的命令号（0..127 是隐式复用上次距离，不用）；最后一条
//!   「只插入」命令的复制长度被忽略、距离不读（插完正好等于 MLEN）。

/// 输出字节缓冲 + 当前字节内的位（LSB 优先）。
struct 位写 {
    出: Vec<u8>,
    当前: u8,
    位数: u32,
}

impl 位写 {
    fn 新(容量: usize) -> Self {
        位写 { 出: Vec::with_capacity(容量), 当前: 0, 位数: 0 }
    }

    #[inline]
    fn 位(&mut self, b: bool) {
        if b {
            self.当前 |= 1u8 << self.位数;
        }
        self.位数 += 1;
        if self.位数 == 8 {
            self.出.push(self.当前);
            self.当前 = 0;
            self.位数 = 0;
        }
    }

    /// 写整数（低位先写）。
    fn 整数(&mut self, 值: u64, 位: u32) {
        for i in 0..位 {
            self.位((值 >> i) & 1 != 0);
        }
    }

    /// 写前缀码：按 RFC 7932 §1.5.1，前缀码从**最高位**开始写进比特流。
    fn 前缀(&mut self, 码: u32, 长: u32) {
        for i in (0..长).rev() {
            self.位((码 >> i) & 1 != 0);
        }
    }

    fn 对齐(&mut self) {
        if self.位数 > 0 {
            self.出.push(self.当前);
            self.当前 = 0;
            self.位数 = 0;
        }
    }

    fn 完(mut self) -> Vec<u8> {
        self.对齐();
        self.出
    }
}

/// MNIBBLES 的两位编码（RFC 7932 §9.2：Value 4=00, 5=01, 6=10 → LSB 先写 = 整数 0/1/2）。
const 编码位数_4: u32 = 0;
const 编码位数_5: u32 = 1;
const 编码位数_6: u32 = 2;

/// 插入长度前缀码表：`(base, extra_bits)`，RFC 7932 §5。
const 插入码表: [(u32, u32); 24] = [
    (0, 0), (1, 0), (2, 0), (3, 0), (4, 0), (5, 0),
    (6, 1), (8, 1), (10, 2), (14, 2), (18, 3), (26, 3),
    (34, 4), (50, 4), (66, 5), (98, 5), (130, 6), (194, 7),
    (322, 8), (578, 9), (1090, 10), (2114, 12), (6210, 14),
    (22594, 24),
];

/// 复制长度前缀码表：`(base, extra_bits)`，RFC 7932 §5。
const 复制码表: [(u32, u32); 24] = [
    (2, 0), (3, 0), (4, 0), (5, 0), (6, 0), (7, 0),
    (8, 0), (9, 0), (10, 1), (12, 1), (14, 2), (18, 2),
    (22, 3), (30, 3), (38, 4), (54, 4), (70, 5), (102, 5),
    (134, 6), (198, 7), (326, 8), (582, 9), (1094, 10),
    (2118, 24),
];

fn 查长码表(表: &[(u32, u32); 24], 长: u64) -> (u32, u32, u64) {
    let mut 选 = 表.len() - 1;
    for (i, &(base, extra)) in 表.iter().enumerate() {
        let 上 = base as u64 + if extra >= 63 { u64::MAX } else { (1u64 << extra) - 1 };
        if 长 >= base as u64 && 长 <= 上 {
            选 = i;
            break;
        }
    }
    let (base, extra) = 表[选];
    (选 as u32, extra, 长 - base as u64)
}

/// 插入/复制组合命令号（**显式距离区**，RFC 7932 §5 的表）：
/// `基 = 偏移表[插入码>>3][复制码>>3] + ((插入码&7)<<3) + (复制码&7)`。
fn 命令号(插入码: u32, 复制码: u32) -> u32 {
    let 基 = match (插入码 >> 3, 复制码 >> 3) {
        (0, 0) => 128,
        (0, 1) => 192,
        (0, 2) => 384,
        (1, 0) => 256,
        (1, 1) => 320,
        (1, 2) => 512,
        (2, 0) => 448,
        (2, 1) => 576,
        (2, 2) => 640,
        _ => unreachable!(),
    };
    基 + ((插入码 & 7) << 3) + (复制码 & 7)
}

/// 距离 → `(距离码, 额外位数, 额外值)`（NPOSTFIX=0、NDIRECT=0；距离码 16..63）。
fn 距离码(距离: u32) -> (u32, u32, u64) {
    let d = 距离 as u64;
    for 码 in 16u32..64 {
        let hcode = (码 - 16) as u64;
        let nd = 1 + (hcode >> 1);
        let offset = ((2 + (hcode & 1)) << nd) - 4;
        let 基 = offset + 1;
        if d >= 基 && d < 基 + (1u64 << nd) {
            return (码, nd as u32, d - 基);
        }
    }
    unreachable!("距离 {距离} 超出编码范围")
}

// ---------------------------------------------------------------------------
// 前缀码
// ---------------------------------------------------------------------------

/// 由码长表造规范 Huffman 码（RFC 7932 §3.2：同长度按符号序号升序）。
fn 规范码(长: &[u8]) -> Vec<u32> {
    let mut 计数 = [0u32; 16];
    for &l in 长 {
        if l > 0 {
            计数[l as usize] += 1;
        }
    }
    let mut next = [0u32; 16];
    let mut 码 = 0u32;
    for b in 1..16 {
        码 = (码 + 计数[b - 1]) << 1;
        next[b] = 码;
    }
    let mut 出 = vec![0u32; 长.len()];
    for (s, &l) in 长.iter().enumerate() {
        if l > 0 {
            出[s] = next[l as usize];
            next[l as usize] += 1;
        }
    }
    出
}

/// 简单前缀码（≤4 个符号）的码长表（`符号们` 按频次降序；4 符号走 tree-select=0 等长）。
fn 简单树长(字母数: usize, 符号们: &[usize]) -> Vec<u8> {
    let mut 长 = vec![0u8; 字母数];
    match 符号们.len() {
        1 => {}
        2 => {
            长[符号们[0]] = 1;
            长[符号们[1]] = 1;
        }
        3 => {
            长[符号们[0]] = 1;
            长[符号们[1]] = 2;
            长[符号们[2]] = 2;
        }
        4 => {
            for &s in 符号们 {
                长[s] = 2;
            }
        }
        _ => unreachable!(),
    }
    长
}

/// 长度受限（≤15 位）的 Huffman 码长；`频.len()` = 字母数。
/// 返回 `None` 表示出现符号 ≤1（调用方走简单码）。
fn 造huffman长(原始频: &[u64]) -> Option<Vec<u8>> {
    let n = 原始频.len();
    let 出现: Vec<usize> = (0..n).filter(|&s| 原始频[s] > 0).collect();
    if 出现.len() <= 1 {
        return None;
    }
    let mut 频: Vec<u64> = 原始频.to_vec();
    for _尝试 in 0..200 {
        let mut 子: Vec<(usize, usize)> = vec![(usize::MAX, usize::MAX); n * 2];
        let mut 活: Vec<(u64, usize)> = 出现.iter().map(|&s| (频[s], s)).collect();
        let mut 下 = n;
        while 活.len() > 1 {
            活.sort_by(|a, b| a.0.cmp(&b.0).then(a.1.cmp(&b.1)));
            let a = 活.remove(0);
            let b = 活.remove(0);
            let 新 = 下;
            下 += 1;
            if 新 >= 子.len() {
                子.resize(新 + n, (usize::MAX, usize::MAX));
            }
            子[新] = (a.1, b.1);
            活.push((a.0 + b.0, 新));
        }
        let 根 = 活[0].1;
        let mut 深 = vec![0u8; 下];
        let mut 栈: Vec<(usize, u8)> = vec![(根, 0)];
        let mut 最大 = 0u8;
        while let Some((u, d)) = 栈.pop() {
            深[u] = d;
            if 子[u].0 != usize::MAX {
                栈.push((子[u].0, d + 1));
                栈.push((子[u].1, d + 1));
            } else if d > 最大 {
                最大 = d;
            }
        }
        if 最大 <= 15 {
            let mut 长 = vec![0u8; n];
            for &s in &出现 {
                长[s] = 深[s];
            }
            return Some(长);
        }
        // 超过 15 位：频数压扁再试（反复对半最终变成近似等频，深度必然 ≤15）
        for &s in &出现 {
            频[s] = ((频[s] + 1) / 2).max(1);
        }
    }
    // 兜底：等长完全二叉树（k 个符号：位 = ceil(log2 k)；2^位 - k 个取 位 位，其余取 位+1 位）
    let k = 出现.len();
    let mut 位 = 1u8;
    while (1usize << 位) < k {
        位 += 1;
    }
    let 用位 = 位.min(14);
    let 短数 = (1usize << 用位) * 2 - k;
    let mut 长 = vec![0u8; n];
    for (i, &s) in 出现.iter().enumerate() {
        长[s] = if i < 短数 { 用位 } else { 用位 + 1 };
    }
    Some(长)
}

/// 码长值 `v` 的变长码（RFC 7932 §3.5 表；「Code」列就是从高位到低位的写法）。
fn 写码长值(w: &mut 位写, v: u8) {
    match v {
        0 => w.整数(0b00, 2),
        1 => w.整数(0b0111, 4),
        2 => w.整数(0b011, 3),
        3 => w.整数(0b10, 2),
        4 => w.整数(0b01, 2),
        5 => w.整数(0b1111, 4),
        _ => unreachable!("码长值只允许 0..5（收到 {v}）"),
    }
}

/// 码长码的符号顺序（RFC 7932 §3.5）。
const 码长码序: [usize; 18] = [1, 2, 3, 4, 0, 5, 17, 6, 16, 7, 8, 9, 10, 11, 12, 13, 14, 15];

/// 写前缀码定义并返回「符号 → (码, 长)」表。
///
/// 出现符号 ≤4 用简单码（1 个符号时每个出现 0 次位）；否则复杂码。
/// `字母位` = ALPHABET_BITS（仅简单码用：字面量 8 / 命令 10 / 距离 6）。
fn 写前缀树(w: &mut 位写, 频: &[u64], 字母位: u32) -> Vec<(u32, u8)> {
    let n = 频.len();
    let mut 出现: Vec<usize> = (0..n).filter(|&s| 频[s] > 0).collect();
    出现.sort_by(|&a, &b| 频[b].cmp(&频[a]).then(a.cmp(&b)));

    if 出现.is_empty() {
        // 这棵树这块没用到：单符号 0（0 位/符号）
        w.整数(1, 2);
        w.整数(0, 2);
        w.整数(0, 字母位);
        return vec![(0u32, 0u8); n];
    }
    if 出现.len() <= 4 {
        w.整数(1, 2); // 简单码
        w.整数((出现.len() - 1) as u64, 2);
        for &s in &出现 {
            w.整数(s as u64, 字母位);
        }
        if 出现.len() == 4 {
            w.整数(0, 1); // tree-select = 0：2,2,2,2
        }
        let 长 = 简单树长(n, &出现);
        let 码 = 规范码(&长);
        let mut 表 = vec![(0u32, 0u8); n];
        for s in 0..n {
            if 长[s] > 0 {
                表[s] = (码[s], 长[s]);
            }
        }
        return 表;
    }

    let 长 = 造huffman长(频).expect(">4 个符号一定有码长");
    let mut 尾 = n;
    while 尾 > 0 && 长[尾 - 1] == 0 {
        尾 -= 1;
    }
    let 序 = &长[..尾];

    let mut 频18 = [0u64; 18];
    for &l in 序 {
        频18[(l as usize).min(17)] += 1;
    }
    // 码长码的码长：出现最多的 14 个符号 4 位，其余 4 个 5 位（全非零，Kraft=32）
    let mut 序18: Vec<usize> = (0..18).collect();
    序18.sort_by(|&a, &b| 频18[b].cmp(&频18[a]).then(a.cmp(&b)));
    let mut 长18 = [4u8; 18];
    for &s in 序18.iter().skip(14) {
        长18[s] = 5;
    }
    let 码18 = 规范码(&长18);

    w.整数(0, 2); // HSKIP = 0（复杂码）
    for &s in 码长码序.iter() {
        写码长值(w, 长18[s]);
    }
    for &l in 序 {
        let s = l as usize;
        w.前缀(码18[s], 长18[s] as u32);
    }

    let 码 = 规范码(&长);
    let mut 表 = vec![(0u32, 0u8); n];
    for s in 0..n {
        if 长[s] > 0 {
            表[s] = (码[s], 长[s]);
        }
    }
    表
}

// ---------------------------------------------------------------------------
// LZ77：简单哈希链（3 字节哈希、~64K 窗口、链长 24）
// ---------------------------------------------------------------------------

/// 最长复制长度（再长收益小；Brotli 复制长度码本身支持更大）。
const 最大匹配: usize = 258;
/// 窗口上限（WBITS=16 → 65520；留点余量）。
const 窗口: usize = 65500;
/// 每条哈希链最多看几个候选。
const 链深: usize = 24;
const 哈希表大小: usize = 1 << 16;

fn 哈希(b: &[u8], i: usize) -> usize {
    let h = (b[i] as usize).wrapping_mul(506832829)
        ^ (b[i + 1] as usize).wrapping_mul(2654435761)
        ^ (b[i + 2] as usize).wrapping_mul(2246822519);
    (h >> 8) & (哈希表大小 - 1)
}

struct 命令 {
    字面起: usize,
    插入长: usize,
    复制长: usize,
    插入额外位: u32,
    插入额外值: u64,
    复制额外位: u32,
    复制额外值: u64,
    命令码: u32,
    距码: u32,
    距额外位: u32,
    距额外值: u64,
}

/// 把一块数据切成命令（只在本块内找回溯匹配；窗口 ≤ 65500）。
fn 切命令(块: &[u8]) -> Vec<命令> {
    let n = 块.len();
    let mut 命令们: Vec<命令> = Vec::new();
    let mut 头 = vec![u32::MAX; 哈希表大小];
    let mut 前 = vec![u32::MAX; n.max(1)];
    let mut 字面起 = 0usize;
    let mut i = 0usize;

    let 造命令 = |字面起: usize, 插入长: usize, 复制长: usize, 距离: usize| -> 命令 {
        let (插入码, 插入额外位, 插入额外值) = 查长码表(&插入码表, 插入长 as u64);
        let (复制码, 复制额外位, 复制额外值) = if 复制长 == 0 {
            (0u32, 0u32, 0u64)
        } else {
            查长码表(&复制码表, 复制长 as u64)
        };
        let 命令码 = 命令号(插入码, 复制码);
        let (距码, 距额外位, 距额外值) = if 复制长 == 0 {
            (0u32, 0u32, 0u64)
        } else {
            距离码(距离 as u32)
        };
        命令 {
            字面起,
            插入长,
            复制长,
            插入额外位,
            插入额外值,
            复制额外位,
            复制额外值,
            命令码,
            距码,
            距额外位,
            距额外值,
        }
    };

    while i < n {
        let mut 最好长 = 0usize;
        let mut 最好位 = 0usize;
        if i + 2 < n {
            let h = 哈希(块, i);
            let mut p = 头[h];
            let mut 步 = 0usize;
            let 最早 = i.saturating_sub(窗口);
            while p != u32::MAX && 步 < 链深 {
                let pu = p as usize;
                if pu < 最早 {
                    break;
                }
                if pu < i && 块[pu] == 块[i] && 块[pu + 1] == 块[i + 1] && 块[pu + 2] == 块[i + 2] {
                    let 限 = 最大匹配.min(n - i);
                    let mut l = 3usize;
                    while l < 限 && 块[pu + l] == 块[i + l] {
                        l += 1;
                    }
                    if l > 最好长 {
                        最好长 = l;
                        最好位 = pu;
                        if l >= 最大匹配 {
                            break;
                        }
                    }
                }
                p = 前[pu];
                步 += 1;
            }
            // 把当前位置挂进链
            前[i] = 头[h];
            头[h] = i as u32;
        }

        if 最好长 >= 3 {
            let 距离 = i - 最好位;
            命令们.push(造命令(字面起, i - 字面起, 最好长, 距离));
            // 把复制区间里的位置也挂进链（后 2 字节不够的跳过）
            let 止 = (i + 最好长).min(n.saturating_sub(2));
            for j in (i + 1)..止 {
                let h = 哈希(块, j);
                前[j] = 头[h];
                头[h] = j as u32;
            }
            i += 最好长;
            字面起 = i;
        } else {
            i += 1;
        }
    }
    if 字面起 < n {
        命令们.push(造命令(字面起, n - 字面起, 0, 0));
    }
    命令们
}

// ---------------------------------------------------------------------------
// 元块 / 流
// ---------------------------------------------------------------------------

fn 写元块(w: &mut 位写, 块: &[u8], 末块: bool) {
    let mlen = 块.len();
    let 命令们 = 切命令(块);

    w.位(末块);
    if 末块 {
        w.位(false); // ISLASTEMPTY = 0
    }
    let (编码, 半字节) = if mlen <= 65536 {
        (编码位数_4, 4u32)
    } else if mlen <= 1_048_576 {
        (编码位数_5, 5u32)
    } else {
        (编码位数_6, 6u32)
    };
    w.整数(编码 as u64, 2);
    w.整数((mlen - 1) as u64, 半字节 * 4);
    if !末块 {
        w.位(false); // ISUNCOMPRESSED = 0
    }
    // NBLTYPES L / I / D = 1
    w.位(false);
    w.位(false);
    w.位(false);
    // NPOSTFIX = 0，NDIRECT = 0
    w.整数(0, 2);
    w.整数(0, 4);
    // 字面量上下文模式 0（LSB6）
    w.整数(0, 2);
    // NTREESL = 1，NTREESD = 1
    w.位(false);
    w.位(false);

    // 三棵树的频次
    let mut 频字面 = [0u64; 256];
    let mut 频命令 = [0u64; 704];
    let mut 频距离 = [0u64; 64];
    for c in &命令们 {
        频命令[c.命令码 as usize] += 1;
        for k in 0..c.插入长 {
            频字面[块[c.字面起 + k] as usize] += 1;
        }
        if c.复制长 > 0 {
            频距离[c.距码 as usize] += 1;
        }
    }
    let 表字面 = 写前缀树(w, &频字面, 8);
    let 表命令 = 写前缀树(w, &频命令, 10);
    let 表距离 = 写前缀树(w, &频距离, 6);

    // 数据
    for c in &命令们 {
        let (码, 长) = 表命令[c.命令码 as usize];
        if 长 > 0 {
            w.前缀(码, 长 as u32);
        }
        w.整数(c.插入额外值, c.插入额外位);
        if c.复制长 > 0 {
            w.整数(c.复制额外值, c.复制额外位);
        }
        for k in 0..c.插入长 {
            let b = 块[c.字面起 + k] as usize;
            let (码, 长) = 表字面[b];
            if 长 > 0 {
                w.前缀(码, 长 as u32);
            }
        }
        if c.复制长 > 0 {
            let (码, 长) = 表距离[c.距码 as usize];
            if 长 > 0 {
                w.前缀(码, 长 as u32);
            }
            w.整数(c.距额外值, c.距额外位);
        }
    }
}

/// 压缩入口：输入任意字节，输出合规 Brotli 流。
pub fn 压缩(数据: &[u8]) -> Vec<u8> {
    let mut w = 位写::新(数据.len() / 2 + 64);
    // 流头：WBITS = 16 → 1 位 0
    w.位(false);
    if 数据.is_empty() {
        // 空输入：ISLAST=1, ISLASTEMPTY=1 → 单字节 0x06
        w.位(true);
        w.位(true);
        return w.完();
    }
    const 块大小: usize = 1 << 20;
    let mut 起 = 0usize;
    while 起 < 数据.len() {
        let 止 = (起 + 块大小).min(数据.len());
        写元块(&mut w, &数据[起..止], 止 == 数据.len());
        起 = 止;
    }
    w.完()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn 空输入() {
        assert_eq!(压缩(b""), vec![0x06]);
    }

    #[test]
    fn 命令号覆盖显式区() {
        assert_eq!(命令号(0, 0), 128);
        assert_eq!(命令号(1, 2), 128 + 8 + 2);
        assert_eq!(命令号(8, 0), 256);
        assert_eq!(命令号(23, 23), 640 + 7 * 8 + 7);
    }

    #[test]
    fn 距离码往返() {
        for d in [1u32, 2, 3, 4, 5, 8, 9, 16, 100, 1000, 65500] {
            let (码, 位, 值) = 距离码(d);
            let hcode = (码 - 16) as u64;
            let nd = 1 + (hcode >> 1);
            let offset = ((2 + (hcode & 1)) << nd) - 4;
            assert_eq!(位, nd as u32);
            assert_eq!(offset + 值 + 1, d as u64);
        }
    }
}
