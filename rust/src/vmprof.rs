//! VM 剖面探针（M349）—— **只在 `--features vmprofile` 的构建里存在**。
//!
//! 为什么不默认编进来：指令循环每步多一次判断实测会慢 3~7%（参考 `budget_tick`
//! 的 +6%）。M349 的三把尺子「启动 / 编译 / 运行」要量**真实性能**，所以
//! 剖面只在另编一份 `rust/target/profile/release/jishi-rs` 时打开：
//!
//! ```bash
//! cd rust && cargo build --release --locked --features vmprofile --target-dir target/profile
//! JISHI_PROFILE_OUT=build/profile.json ../rust/target/profile/release/jishi-rs 脚本.jsh
//! ```
//!
//! 默认 release 构建（不带 `vmprofile`）里 **`Profiler` 字段、指令循环里的
//! 钩子、全局分配器包装整个不存在**，生成码与 M348 一致。
//!
//! ## 采什么（M352/M356–M358 排序用）
//!
//! * 指令直方图（按 op 名，全量计数；`指令总数`）；
//! * 函数级：自身指令数、调用次数、墙钟采样（每 `间隔` 条指令记一次 `Instant`
//!   并把这段时间记到**当时正在跑的函数**头上；占比 = 该函数采样纳秒 / 总采样）；
//! * 内联缓存（属性缓存）命中 / 未命中次数；
//! * 分配：全堆分配统计（`CountingAlloc` 包一层 `System`）+ **类别**计数
//!   （字符串堆串来自 `jstr` 的裸 `alloc`，不经全局分配器，另记；容器 / 单元 /
//!   闭包 / 实例 / 记录在构造点记）；
//! * 最大帧深（由 `frames.len()` 采样得到）。
//!
//! 输出**只写文件**（`JISHI_PROFILE_OUT`），不往 stdout/stderr 写一个字节 ——
//! 开着剖面跑程序，程序自己的输出与退出码不变。

use std::alloc::{GlobalAlloc, Layout, System};
use std::env;
use std::fmt::Write as _;
use std::fs;
use std::path::PathBuf;
use std::sync::atomic::{AtomicU64, Ordering};
use std::time::Instant;

// ---------------------------------------------------------------------------
// 全局堆分配计数（只在本特征下生效）
// ---------------------------------------------------------------------------

static A_分配次数: AtomicU64 = AtomicU64::new(0);
static A_分配字节: AtomicU64 = AtomicU64::new(0);
static A_重分配次数: AtomicU64 = AtomicU64::new(0);
static A_重分配字节: AtomicU64 = AtomicU64::new(0);
static A_释放次数: AtomicU64 = AtomicU64::new(0);
static A_释放字节: AtomicU64 = AtomicU64::new(0);
static A_大小档: [AtomicU64; 7] = [
    AtomicU64::new(0), AtomicU64::new(0), AtomicU64::new(0), AtomicU64::new(0),
    AtomicU64::new(0), AtomicU64::new(0), AtomicU64::new(0),
];

const 大小档名: [&str; 7] = ["≤16B", "17-32B", "33-64B", "65-128B",
                             "129-256B", "257-1024B", ">1024B"];

fn 档位(n: usize) -> usize {
    match n {
        0..=16 => 0,
        17..=32 => 1,
        33..=64 => 2,
        65..=128 => 3,
        129..=256 => 4,
        257..=1024 => 5,
        _ => 6,
    }
}

/// 包一层系统分配器：只计数，不改行为。只用于 `vmprofile` 构建。
pub struct 计数分配器;

unsafe impl GlobalAlloc for 计数分配器 {
    unsafe fn alloc(&self, layout: Layout) -> *mut u8 {
        A_分配次数.fetch_add(1, Ordering::Relaxed);
        A_分配字节.fetch_add(layout.size() as u64, Ordering::Relaxed);
        A_大小档[档位(layout.size())].fetch_add(1, Ordering::Relaxed);
        System.alloc(layout)
    }

    unsafe fn alloc_zeroed(&self, layout: Layout) -> *mut u8 {
        A_分配次数.fetch_add(1, Ordering::Relaxed);
        A_分配字节.fetch_add(layout.size() as u64, Ordering::Relaxed);
        A_大小档[档位(layout.size())].fetch_add(1, Ordering::Relaxed);
        System.alloc_zeroed(layout)
    }

    unsafe fn dealloc(&self, ptr: *mut u8, layout: Layout) {
        A_释放次数.fetch_add(1, Ordering::Relaxed);
        A_释放字节.fetch_add(layout.size() as u64, Ordering::Relaxed);
        System.dealloc(ptr, layout)
    }

    unsafe fn realloc(&self, ptr: *mut u8, layout: Layout, new_size: usize) -> *mut u8 {
        A_重分配次数.fetch_add(1, Ordering::Relaxed);
        A_重分配字节.fetch_add(new_size as u64, Ordering::Relaxed);
        System.realloc(ptr, layout, new_size)
    }
}

#[global_allocator]
static 全局分配器: 计数分配器 = 计数分配器;

// ---------------------------------------------------------------------------
// 类别分配计数（字符串 / 容器 / 单元 / 闭包 / 实例 / 记录）
// ---------------------------------------------------------------------------

pub const 类_字符串堆: usize = 0;
pub const 类_列表: usize = 1;
pub const 类_字典: usize = 2;
pub const 类_集合: usize = 3;
pub const 类_单元: usize = 4;
pub const 类_闭包: usize = 5;
pub const 类_实例: usize = 6;
pub const 类_记录: usize = 7;
pub const 类别数: usize = 8;
const 类别名: [&str; 类别数] = ["字符串堆串", "列表", "字典", "集合",
                                  "单元", "闭包", "实例", "记录"];

static C_次数: [AtomicU64; 类别数] = [
    AtomicU64::new(0), AtomicU64::new(0), AtomicU64::new(0), AtomicU64::new(0),
    AtomicU64::new(0), AtomicU64::new(0), AtomicU64::new(0), AtomicU64::new(0),
];
static C_字节: [AtomicU64; 类别数] = [
    AtomicU64::new(0), AtomicU64::new(0), AtomicU64::new(0), AtomicU64::new(0),
    AtomicU64::new(0), AtomicU64::new(0), AtomicU64::new(0), AtomicU64::new(0),
];

/// 在构造点记一笔。`字节` 给 0 表示只记次数。
#[inline]
pub(crate) fn 记分配(类别: usize, 字节: usize) {
    if 类别 < 类别数 {
        C_次数[类别].fetch_add(1, Ordering::Relaxed);
        if 字节 > 0 {
            C_字节[类别].fetch_add(字节 as u64, Ordering::Relaxed);
        }
    }
}

// ---------------------------------------------------------------------------
// 指令名
// ---------------------------------------------------------------------------

fn op名(op: i64) -> &'static str {
    match op {
        0 => "HALT", 1 => "LOAD_CONST", 2 => "LOAD_GLOBAL",
        3 => "STORE_GLOBAL", 4 => "LOAD_FAST", 5 => "STORE_FAST",
        6 => "LOAD_DEREF", 7 => "STORE_DEREF", 8 => "LOAD_CELL",
        9 => "POP_TOP", 10 => "DUP_TOP", 11 => "ROT_TWO",
        12 => "ROT_THREE", 13 => "BIN_OP", 14 => "UNARY_OP",
        15 => "COMPARE", 16 => "JUMP", 17 => "POP_JUMP_IF_FALSE",
        18 => "POP_JUMP_IF_TRUE", 19 => "JUMP_IF_FALSE_OR_POP",
        20 => "CALL", 21 => "RETURN", 22 => "MAKE_FUNCTION",
        23 => "BUILD_LIST", 24 => "BUILD_DICT", 25 => "GET_ATTR",
        26 => "SET_ATTR", 27 => "GET_ITEM", 28 => "SET_ITEM",
        29 => "GET_ITER", 30 => "FOR_ITER", 31 => "IMPORT",
        32 => "DUP_TWO", 33 => "LOOP_SETUP", 34 => "SETUP_LOOP",
        35 => "POP_BLOCK", 36 => "BREAK_LOOP", 37 => "CONTINUE_LOOP",
        38 => "STORE_LAST", 39 => "SETUP_TRY", 40 => "POP_TRY",
        41 => "THROW", 42 => "CHECK_SIGNAL", 43 => "MATCH_EXC",
        44 => "END_FINALLY", 45 => "BUILD_CLASS", 46 => "UNPACK",
        47 => "LIST_APPEND", 48 => "BUILD_SLICE", 50 => "NEW_CELL",
        51 => "BIN_FF", 52 => "BIN_FC", 53 => "BIN_GG", 54 => "BIN_GC",
        55 => "SETITEM_FF", 56 => "SETITEM_GG", 57 => "BUILD_RECORD",
        58 => "CALLM_FF", 59 => "CALLM_GG",
        _ => "未知",
    }
}

const OP_MAX: usize = 64;

// ---------------------------------------------------------------------------
// 剖面数据
// ---------------------------------------------------------------------------

struct CodeStat {
    name: String,
    指令数: u64,
    调用次数: u64,
    采样纳秒: u64,
    采样数: u64,
}

pub struct Profiler {
    out: PathBuf,
    codes: Vec<CodeStat>,
    op_counts: [u64; OP_MAX],
    其他指令: u64,
    total_ops: u64,
    ic_hit: u64,
    ic_miss: u64,
    total_calls: u64,
    max_depth: usize,
    采样间隔: u64,
    last_sample: Instant,
}

impl Profiler {
    pub fn new(函数名们: Vec<String>, out: PathBuf, 采样间隔: u64) -> Self {
        let codes = 函数名们.into_iter().map(|name| CodeStat {
            name, 指令数: 0, 调用次数: 0, 采样纳秒: 0, 采样数: 0,
        }).collect();
        Profiler {
            out, codes,
            op_counts: [0; OP_MAX],
            其他指令: 0,
            total_ops: 0,
            ic_hit: 0, ic_miss: 0,
            total_calls: 0,
            max_depth: 0,
            采样间隔: 采样间隔.max(1),
            last_sample: Instant::now(),
        }
    }

    /// 每执行一条指令调用一次（**只在这个特征构建里存在**）。
    #[inline]
    pub fn tick(&mut self, code_idx: usize, op_code: i64, 帧深: usize) {
        self.total_ops += 1;
        if op_code >= 0 && (op_code as usize) < OP_MAX {
            self.op_counts[op_code as usize] += 1;
        } else {
            self.其他指令 += 1;
        }
        if let Some(s) = self.codes.get_mut(code_idx) {
            s.指令数 += 1;
        }
        if 帧深 > self.max_depth { self.max_depth = 帧深; }
        if self.total_ops % self.采样间隔 == 0 {
            let now = Instant::now();
            let dt = now.duration_since(self.last_sample).as_nanos() as u64;
            self.last_sample = now;
            if let Some(s) = self.codes.get_mut(code_idx) {
                s.采样纳秒 += dt;
                s.采样数 += 1;
            }
        }
    }

    #[inline]
    pub fn on_call(&mut self, code_idx: usize, 新帧深: usize) {
        self.total_calls += 1;
        if 新帧深 > self.max_depth { self.max_depth = 新帧深; }
        if let Some(s) = self.codes.get_mut(code_idx) {
            s.调用次数 += 1;
        }
    }

    #[inline]
    pub fn on_ic(&mut self, 命中: bool) {
        if 命中 { self.ic_hit += 1; } else { self.ic_miss += 1; }
    }

    pub fn finish(&self) {
        // 先把全局计数器读成局部数（后面拼 JSON 自己也会分配，不能把拼串的
        // 分配算进「程序分配」里）。
        let 全堆次数 = A_分配次数.load(Ordering::Relaxed);
        let 全堆字节 = A_分配字节.load(Ordering::Relaxed);
        let 重分配次数 = A_重分配次数.load(Ordering::Relaxed);
        let 重分配字节 = A_重分配字节.load(Ordering::Relaxed);
        let 释放次数 = A_释放次数.load(Ordering::Relaxed);
        let 释放字节 = A_释放字节.load(Ordering::Relaxed);
        let mut 大小档们 = [0u64; 7];
        for (i, a) in A_大小档.iter().enumerate() {
            大小档们[i] = a.load(Ordering::Relaxed);
        }
        let mut 类别次 = [0u64; 类别数];
        let mut 类别字 = [0u64; 类别数];
        for i in 0..类别数 {
            类别次[i] = C_次数[i].load(Ordering::Relaxed);
            类别字[i] = C_字节[i].load(Ordering::Relaxed);
        }

        let 总采样纳秒: u64 = self.codes.iter().map(|s| s.采样纳秒).sum();
        let mut 函数序: Vec<(usize, u64, u64)> = self.codes.iter().enumerate()
            .map(|(i, s)| (i, s.采样纳秒, s.指令数))
            .collect();
        // 热点排序：先看墙钟采样，再看待执行指令数；只留前 30 名（后面
        // 几百个内建/模块入口全是 0，不进基线）。
        函数序.sort_by(|a, b| b.1.cmp(&a.1).then(b.2.cmp(&a.2)));
        函数序.truncate(30);

        let mut 指令序: Vec<(i64, u64)> = self.op_counts.iter().enumerate()
            .filter(|(_, &n)| n > 0)
            .map(|(i, &n)| (i as i64, n))
            .collect();
        指令序.sort_by(|a, b| b.1.cmp(&a.1));

        let mut s = String::with_capacity(8192);
        s.push_str("{\n");
        let _ = writeln!(s, "  \"格式\": \"jishi-vm-profile\",");
        let _ = writeln!(s, "  \"版本\": 1,");
        let _ = writeln!(s, "  \"说明\": \"M349 VM 剖面探针（--features vmprofile）；只写文件、不改程序输出\",");
        let _ = writeln!(s, "  \"指令总数\": {},", self.total_ops);
        let _ = writeln!(s, "  \"采样间隔\": {},", self.采样间隔);
        s.push_str("  \"指令\": {");
        for (i, (op, n)) in 指令序.iter().enumerate() {
            if i > 0 { s.push_str(", "); }
            let _ = write!(s, "\"{}\": {}", op名(*op), n);
        }
        if self.其他指令 > 0 {
            if !指令序.is_empty() { s.push_str(", "); }
            let _ = write!(s, "\"未知\": {}", self.其他指令);
        }
        s.push_str("},\n");
        s.push_str("  \"内联缓存\": {");
        let _ = write!(s, "\"命中\": {}, \"未命中\": {}, \"命中率\": {:.4}",
                       self.ic_hit, self.ic_miss,
                       if self.ic_hit + self.ic_miss == 0 { 0.0 }
                       else { self.ic_hit as f64 / (self.ic_hit + self.ic_miss) as f64 });
        s.push_str("},\n");
        let _ = writeln!(s, "  \"调用\": {{\"总次数\": {}, \"最大帧深\": {}}},", self.total_calls, self.max_depth);
        // 热点表（top-N）
        s.push_str("  \"热点\": [\n");
        for (k, (i, _ns, _ops)) in 函数序.iter().enumerate() {
            let c = &self.codes[*i];
            if c.采样纳秒 == 0 && c.指令数 == 0 { continue; }
            let 采样占比 = if 总采样纳秒 == 0 { 0.0 }
                       else { c.采样纳秒 as f64 / 总采样纳秒 as f64 };
            let _ = write!(s,
                "    {{\"函数\": \"{}\", \"指令数\": {}, \"指令占比\": {:.4}, \"调用次数\": {}, \"采样数\": {}, \"采样占比\": {:.4}, \"采样ms\": {:.2}}}",
                转义(&c.name), c.指令数,
                if self.total_ops == 0 { 0.0 } else { c.指令数 as f64 / self.total_ops as f64 },
                c.调用次数, c.采样数, 采样占比, c.采样纳秒 as f64 / 1_000_000.0);
            s.push_str(",\n");
        }
        if s.ends_with(",\n") { let n = s.len(); s.truncate(n - 2); s.push('\n'); }
        s.push_str("  ],\n");
        // 分配
        s.push_str("  \"分配\": {\n");
        let _ = writeln!(s, "    \"全堆\": {{\"分配次数\": {}, \"分配字节\": {}, \"重分配次数\": {}, \"重分配字节\": {}, \"释放次数\": {}, \"释放字节\": {}, \"大小档\": {{",
                      全堆次数, 全堆字节, 重分配次数, 重分配字节, 释放次数, 释放字节);
        for (i, &n) in 大小档们.iter().enumerate() {
            let _ = write!(s, "\"{}\": {}", 大小档名[i], n);
            if i + 1 < 大小档们.len() { s.push_str(", "); }
        }
        s.push_str("}},\n");
        s.push_str("    \"类别\": {");
        for i in 0..类别数 {
            if i > 0 { s.push_str(", "); }
            let _ = write!(s, "\"{}\": {{\"次数\": {}, \"字节\": {}}}",
                           类别名[i], 类别次[i], 类别字[i]);
        }
        s.push_str("}\n  }\n}\n");

        if let Some(p) = self.out.parent() {
            let _ = fs::create_dir_all(p);
        }
        let _ = fs::write(&self.out, s);
    }
}

fn 转义(s: &str) -> String {
    let mut o = String::with_capacity(s.len() + 4);
    for ch in s.chars() {
        match ch {
            '"' => o.push_str("\\\""),
            '\\' => o.push_str("\\\\"),
            '\n' => o.push_str("\\n"),
            '\r' => o.push_str("\\r"),
            '\t' => o.push_str("\\t"),
            c if (c as u32) < 0x20 => { let _ = write!(o, "\\u{:04x}", c as u32); }
            c => o.push(c),
        }
    }
    o
}

/// 按环境变量建剖面器：`JISHI_PROFILE_OUT=<文件>` 给了才开。
/// 可选 `JISHI_PROFILE_INTERVAL=<每多少条指令采样一次>`（默认 512，至少 1）。
pub fn 按环境建造(函数名们: Vec<String>) -> Option<Profiler> {
    let out = env::var_os("JISHI_PROFILE_OUT")?;
    if out.is_empty() { return None; }
    let 间隔 = env::var("JISHI_PROFILE_INTERVAL").ok()
        .and_then(|v| v.trim().parse::<u64>().ok()).unwrap_or(512);
    Some(Profiler::new(函数名们, PathBuf::from(out), 间隔))
}
