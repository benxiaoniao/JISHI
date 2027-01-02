//! M362：`jishi 剖析` 产品化剖面（热点 / 去优化 / 内联缓存 / 分配 / 内联决策）。
//!
//! 与 M349 的 `vmprof`（`--features vmprofile` 另编一份的指令采样探针）分开：
//! 本模块编进**默认** release 宿主，但**默认关闭** —— 只有 CLI `jishi 剖析`
//! （或 `--剖析`）才通过 `VM::开启剖析` 打开。默认路径只多一次
//! `Option::is_some()` 判断（预测不跳）。
//!
//! 口径（写进 `docs/工具链.md` 与 D219）：
//! * **不改被测程序**：报告默认写 **stderr**（`--输出 <文件>` 则写文件），
//!   `stdout` 与退出码原样；`--json-errors` 等运行期选项继续有效。
//! * **函数耗时是采样估计**：每 `--间隔`（默认 128）条解释器指令取一次
//!   `Instant::now()`，把这段墙钟记到当前函数（自身）并累加到调用栈上每个
//!   函数（含子）；自耗时占比按总采样纳秒算。
//! * **指令/行热点** 统计解释器执行的指令；JIT/AOT 原生码内的执行不计逐条，
//!   想做逐指令/行级精确热点请配 `--不用jit`。
//! * **去优化**：记录 Tier 2 数值守卫（含原因与源行/列）、AOT-PGO 守卫、
//!   Tier 1 守卫回退、旧 loop JIT 中途去优化；**内联决策**：旧 loop JIT 编译
//!   循环时对全局小函数调用的内联/未内联决定（M191/M358）。
//! * **内联缓存**：实例属性缓存命中/未命中 + 内建方法绑定缓存命中。
//! * **分配**：列表/字典/集合/单元/闭包/实例/记录 七类构造点计数（不接管
//!   全局分配器，避免默认路径付全堆计数成本）。
//! * **M380 性能覆盖尺子**：默认报告只留 Top 20 函数；`JISHI_PROFILE_FULL=1` 时不截断
//!   （全部被调用过的函数都进 `函数热点[]`，且每项带 `代码号` = 模块代码对象号）——
//!   只为 `tools/性能覆盖.py` 统计「按指令权重算的可编占比」，不改默认输出与语义。

use std::collections::HashMap;
use std::fmt::Write as _;
use std::path::PathBuf;
use std::sync::atomic::{AtomicBool, AtomicU64, Ordering};
use std::time::Instant;

use crate::Module;

// ---------------------------------------------------------------------------
// 分配类别计数（构造点调用；默认关闭时只做一次 Relaxed load）
// ---------------------------------------------------------------------------

pub const 类_列表: usize = 0;
pub const 类_字典: usize = 1;
pub const 类_集合: usize = 2;
pub const 类_单元: usize = 3;
pub const 类_闭包: usize = 4;
pub const 类_实例: usize = 5;
pub const 类_记录: usize = 6;
pub const 类别数: usize = 7;
pub const 类别名: [&str; 类别数] = ["列表", "字典", "集合", "单元", "闭包", "实例", "记录"];

static 分配开: AtomicBool = AtomicBool::new(false);
static 分配次: [AtomicU64; 类别数] = [
    AtomicU64::new(0), AtomicU64::new(0), AtomicU64::new(0), AtomicU64::new(0),
    AtomicU64::new(0), AtomicU64::new(0), AtomicU64::new(0),
];

/// 记一次类别分配（类别号越界忽略）。
#[inline]
pub(crate) fn 记分配(类别: usize) {
    if !分配开.load(Ordering::Relaxed) {
        return;
    }
    if 类别 < 类别数 {
        分配次[类别].fetch_add(1, Ordering::Relaxed);
    }
}

/// 打开/关闭类别计数（打开时清零）。
pub fn 设分配计数(开: bool) {
    if 开 {
        for a in &分配次 {
            a.store(0, Ordering::Relaxed);
        }
    }
    分配开.store(开, Ordering::Relaxed);
}

// ---------------------------------------------------------------------------
// 选项 / 数据结构
// ---------------------------------------------------------------------------

#[derive(Clone, Debug)]
pub struct 选项 {
    /// 报告落盘路径；`None` = 打 stderr。
    pub 输出: Option<PathBuf>,
    /// 报告用 JSON（否则中文文本）。
    pub 报告json: bool,
    /// 采样间隔（每多少条解释器指令采一次；至少 1）。
    pub 间隔: u64,
}

impl Default for 选项 {
    fn default() -> Self {
        选项 { 输出: None, 报告json: false, 间隔: 128 }
    }
}

const OP_MAX: usize = 64;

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

struct 码统计 {
    name: String,
    calls: u64,
    ops: u64,
    pc计数: Vec<u64>,
    self_ns: u64,
    incl_ns: u64,
    samples: u64,
}

impl 码统计 {
    fn 新(name: String) -> Self {
        码统计 {
            name,
            calls: 0,
            ops: 0,
            pc计数: Vec::new(),
            self_ns: 0,
            incl_ns: 0,
            samples: 0,
        }
    }
}

pub struct 剖析器 {
    选项: 选项,
    脚名: String,
    codes: Vec<码统计>,
    op计数: [u64; OP_MAX],
    其他指令: u64,
    total_ops: u64,
    ic_hit: u64,
    ic_miss: u64,
    total_calls: u64,
    max_depth: usize,
    call_stack: Vec<usize>,
    去优化: HashMap<(String, String, Option<i64>, Option<i64>), u64>,
    内联: HashMap<(String, String, bool, String), u64>,
    步计数: u64,
    last_sample: Instant,
    开始: Instant,
    最近码: Option<usize>,
    档案: Option<档案摘要>,
}

/// M362：把 `JISHI_FEEDBACK_IN` 载入的 `.jip` 档案（M352 / M360）摘要进报告，
/// 让「剖析看到了什么」与「PGO 档案记了什么」能对上（同源：同 code_idx/pc/站点类别）。
#[derive(Clone, Debug, Default)]
pub struct 档案摘要 {
    pub 模块数: usize,
    pub 站点数: usize,
    pub 类型站: usize,
    pub 调用站: usize,
    pub 单态调用: usize,
    pub 多态调用: usize,
    pub 属性站: usize,
    pub 元素站: usize,
    pub 分支站: usize,
    pub 回边站: usize,
    pub 去优化状态数: usize,
    pub 截断: bool,
}

pub fn 摘要自档案(档: &crate::feedback::档案) -> 档案摘要 {
    let mut s = 档案摘要 {
        模块数: 档.模块们.len(),
        站点数: 档.站点们.len(),
        去优化状态数: 档.去优化.len(),
        截断: 档.截断,
        ..Default::default()
    };
    for 站 in &档.站点们 {
        match 站.类别.as_str() {
            "type" => s.类型站 += 1,
            "call" => {
                s.调用站 += 1;
                if 站.calls.len() == 1 && !站.mega {
                    s.单态调用 += 1;
                } else {
                    s.多态调用 += 1;
                }
            }
            "attr" => s.属性站 += 1,
            "element" => s.元素站 += 1,
            "branch" => s.分支站 += 1,
            "backedge" => s.回边站 += 1,
            _ => {}
        }
    }
    s
}

impl 剖析器 {
    pub fn 新(脚名: &str, 函数名们: Vec<String>, 选项: 选项) -> Self {
        let 开始 = Instant::now();
        let codes = 函数名们.into_iter().map(码统计::新).collect();
        剖析器 {
            选项,
            脚名: 脚名.to_string(),
            codes,
            op计数: [0; OP_MAX],
            其他指令: 0,
            total_ops: 0,
            ic_hit: 0,
            ic_miss: 0,
            total_calls: 0,
            max_depth: 0,
            call_stack: Vec::new(),
            去优化: HashMap::new(),
            内联: HashMap::new(),
            步计数: 0,
            last_sample: 开始,
            开始,
            最近码: None,
            档案: None,
        }
    }

    /// 报告里附上当前进程载入的 `.jip` 档案摘要（`None` = 没载入）。
    pub fn 设档案摘要(&mut self, 摘要: Option<档案摘要>) {
        self.档案 = 摘要;
    }

    #[allow(dead_code)]
    fn 间隔(&self) -> u64 {
        self.选项.间隔.max(1)
    }

    /// 运行期加载包追加了代码块：补上函数名槽位。
    pub fn 加代码们(&mut self, 名们: Vec<String>) {
        for n in 名们 {
            self.codes.push(码统计::新(n));
        }
    }

    #[inline]
    fn 确保(&mut self, ci: usize) {
        if ci >= self.codes.len() {
            self.codes.resize_with(ci + 1, || 码统计::新(String::new()));
        }
    }

    /// 每条解释器指令调一次（只在剖析打开时；默认关时主循环不调）。
    #[inline]
    pub fn 记指令(&mut self, ci: usize, pc: usize, op: i64, 帧深: usize) {
        self.total_ops = self.total_ops.saturating_add(1);
        self.步计数 = self.步计数.wrapping_add(1);
        if op >= 0 && (op as usize) < OP_MAX {
            self.op计数[op as usize] += 1;
        } else {
            self.其他指令 += 1;
        }
        if 帧深 > self.max_depth {
            self.max_depth = 帧深;
        }
        self.确保(ci);
        let 间隔 = self.选项.间隔.max(1);
        let 到点 = self.步计数 % 间隔 == 0;
        let c = &mut self.codes[ci];
        c.ops += 1;
        if c.pc计数.len() <= pc {
            c.pc计数.resize(pc + 1, 0);
        }
        c.pc计数[pc] += 1;
        self.最近码 = Some(ci);
        if 到点 {
            let now = Instant::now();
            let dt = now.duration_since(self.last_sample).as_nanos() as u64;
            self.last_sample = now;
            self.codes[ci].samples += 1;
            self.codes[ci].self_ns = self.codes[ci].self_ns.saturating_add(dt);
            for &k in self.call_stack.iter() {
                if let Some(cc) = self.codes.get_mut(k) {
                    cc.incl_ns = cc.incl_ns.saturating_add(dt);
                }
            }
        }
    }

    /// 进入一个帧（`计调用=false` 用于模块主帧）。
    #[inline]
    pub fn 进入(&mut self, ci: usize, 计调用: bool, 新帧深: usize) {
        self.确保(ci);
        if 计调用 {
            self.total_calls = self.total_calls.saturating_add(1);
            self.codes[ci].calls = self.codes[ci].calls.saturating_add(1);
        }
        self.call_stack.push(ci);
        if 新帧深 > self.max_depth {
            self.max_depth = 新帧深;
        }
    }

    /// 离开一个帧（正常返回 / 异常展开 / 中断都走这里）。
    #[inline]
    pub fn 离开(&mut self, ci: usize) {
        if self.call_stack.last().copied() == Some(ci) {
            self.call_stack.pop();
        } else if let Some(pos) = self.call_stack.iter().rposition(|x| *x == ci) {
            self.call_stack.truncate(pos);
        }
    }

    #[inline]
    pub fn 记缓存(&mut self, 命中: bool) {
        if 命中 {
            self.ic_hit = self.ic_hit.saturating_add(1);
        } else {
            self.ic_miss = self.ic_miss.saturating_add(1);
        }
    }

    pub fn 记录去优化(&mut self, 函数: &str, 原因: &str, 行: Option<i64>, 列: Option<i64>) {
        *self
            .去优化
            .entry((函数.to_string(), 原因.to_string(), 行, 列))
            .or_insert(0) += 1;
    }

    pub fn 记录内联(&mut self, 宿主: &str, 被调: &str, 已内联: bool, 说明: &str) {
        *self
            .内联
            .entry((宿主.to_string(), 被调.to_string(), 已内联, 说明.to_string()))
            .or_insert(0) += 1;
    }

    /// 生成报告文本（文本或 JSON，取决于 `选项.报告json`）。
    pub(crate) fn 报告(&mut self, module: &Module) -> String {
        // 收尾采样：把最后一段墙钟记给最近执行的函数（调用栈可能已空）
        if self.total_ops > 0 {
            let now = Instant::now();
            let dt = now.duration_since(self.last_sample).as_nanos() as u64;
            self.last_sample = now;
            if let Some(ci) = self.最近码 {
                if let Some(c) = self.codes.get_mut(ci) {
                    c.self_ns = c.self_ns.saturating_add(dt);
                }
            }
        }
        let 墙钟ms = self.开始.elapsed().as_secs_f64() * 1000.0;
        let 总自 = self.codes.iter().map(|c| c.self_ns).sum::<u64>().max(1);
        // 函数热点排序：自耗时 → 含子耗时 → 指令数 → 函数名
        let mut 函序: Vec<usize> = (0..self.codes.len())
            .filter(|&i| self.codes[i].calls > 0 || self.codes[i].ops > 0 || self.codes[i].self_ns > 0)
            .collect();
        函序.sort_by(|&a, &b| {
            let x = &self.codes[a];
            let y = &self.codes[b];
            y.self_ns
                .cmp(&x.self_ns)
                .then(y.incl_ns.cmp(&x.incl_ns))
                .then(y.ops.cmp(&x.ops))
                .then(x.name.cmp(&y.name))
        });
        // M380：默认只留 Top 20；`JISHI_PROFILE_FULL=1` 时全量输出（性能覆盖尺子用）。
        if !crate::环境开关为真("JISHI_PROFILE_FULL") {
            函序.truncate(20);
        }
        // 热点行：聚合 (code_idx, line)
        let mut 行表: HashMap<(usize, i64), u64> = HashMap::new();
        for (ci, c) in self.codes.iter().enumerate() {
            let Some(mc) = module.codes.get(ci) else { continue };
            for (pc, &n) in c.pc计数.iter().enumerate() {
                if n == 0 {
                    continue;
                }
                if let Some(ins) = mc.instrs.get(pc) {
                    *行表.entry((ci, ins.line)).or_insert(0) += n;
                }
            }
        }
        let mut 行序: Vec<((usize, i64), u64)> = 行表.into_iter().collect();
        行序.sort_by(|a, b| b.1.cmp(&a.1).then(a.0 .0.cmp(&b.0 .0)).then(a.0 .1.cmp(&b.0 .1)));
        行序.truncate(12);
        // 指令直方图排序
        let mut 指序: Vec<(usize, u64)> = self
            .op计数
            .iter()
            .enumerate()
            .filter(|(_, &n)| n > 0)
            .map(|(i, &n)| (i, n))
            .collect();
        指序.sort_by(|a, b| b.1.cmp(&a.1).then(a.0.cmp(&b.0)));
        // 去优化 / 内联 排序
        let mut 去序: Vec<(&(String, String, Option<i64>, Option<i64>), &u64)> =
            self.去优化.iter().collect();
        去序.sort_by(|a, b| {
            b.1.cmp(a.1)
                .then(a.0 .0.cmp(&b.0 .0))
                .then(a.0 .1.cmp(&b.0 .1))
                .then(a.0 .2.cmp(&b.0 .2))
        });
        let mut 内序: Vec<(&(String, String, bool, String), &u64)> = self.内联.iter().collect();
        内序.sort_by(|a, b| {
            b.1.cmp(a.1)
                .then(a.0 .0.cmp(&b.0 .0))
                .then(a.0 .1.cmp(&b.0 .1))
                .then(a.0 .2.cmp(&b.0 .2))
        });
        let 分配们: Vec<u64> = (0..类别数)
            .map(|i| 分配次[i].load(Ordering::Relaxed))
            .collect();
        let 总缓存 = self.ic_hit + self.ic_miss;
        let 缓存率 = if 总缓存 == 0 { 0.0 } else { self.ic_hit as f64 / 总缓存 as f64 };
        let 去总: u64 = self.去优化.values().sum();

        if self.选项.报告json {
            self.报告_json(
                module, 墙钟ms, 总自, &函序, &行序, &指序, &去序, &内序, &分配们, 缓存率, 去总,
            )
        } else {
            self.报告_文本(
                module, 墙钟ms, 总自, &函序, &行序, &指序, &去序, &内序, &分配们, 缓存率, 去总,
            )
        }
    }

    #[allow(clippy::too_many_arguments)]
    fn 报告_文本(
        &self,
        module: &Module,
        墙钟ms: f64,
        总自: u64,
        函序: &[usize],
        行序: &[((usize, i64), u64)],
        指序: &[(usize, u64)],
        去序: &[(&(String, String, Option<i64>, Option<i64>), &u64)],
        内序: &[(&(String, String, bool, String), &u64)],
        分配们: &[u64],
        缓存率: f64,
        去总: u64,
    ) -> String {
        let mut s = String::with_capacity(4096);
        let _ = writeln!(s, "== 基石剖析报告（jishi-profiler v1）==");
        let _ = writeln!(s, "脚本: {}", self.脚名);
        let _ = writeln!(
            s,
            "墙钟: {:.2} ms ｜ 指令: {} ｜ 调用: {} ｜ 最大帧深: {} ｜ 采样间隔: {}",
            self.总时间ms(墙钟ms),
            self.total_ops,
            self.total_calls,
            self.max_depth,
            self.选项.间隔.max(1)
        );
        let _ = writeln!(
            s,
            "内联缓存: 命中 {} / 未命中 {}（{:.1}%）",
            self.ic_hit,
            self.ic_miss,
            缓存率 * 100.0
        );
        match &self.档案 {
            Some(a) => {
                let _ = writeln!(
                    s,
                    "反馈档案: 站点 {}（type {} · call {}（单态 {} / 多态 {}）· attr {} · element {} · branch {} · backedge {}）模块 {} 去优化记录 {}{}",
                    a.站点数, a.类型站, a.调用站, a.单态调用, a.多态调用, a.属性站,
                    a.元素站, a.分支站, a.回边站, a.模块数, a.去优化状态数,
                    if a.截断 { "（已截断）" } else { "" }
                );
            }
            None => {
                let _ = writeln!(s, "反馈档案: 无（可设 JISHI_FEEDBACK_IN=<.jip> 复用 M352/M360 档案）");
            }
        }
        s.push_str("函数热点（采样估计；自身 = 本函数，含子 = 含被调）：\n");
        let _ = writeln!(s, "  {:>7} {:>7} {:>8} {:>10}  {}", "自身%", "含子%", "调用", "指令", "函数");
        for &i in 函序 {
            let c = &self.codes[i];
            let 自比 = c.self_ns as f64 / 总自 as f64 * 100.0;
            let 含比 = c.incl_ns as f64 / 总自 as f64 * 100.0;
            let _ = writeln!(
                s,
                "  {:>6.1}% {:>6.1}% {:>8} {:>10}  {}（{:.2}ms / {:.2}ms）",
                自比,
                含比,
                c.calls,
                c.ops,
                c.name,
                c.self_ns as f64 / 1e6,
                c.incl_ns as f64 / 1e6
            );
        }
        if 行序.is_empty() {
            s.push_str("热点行: （没有解释器指令记录）\n");
        } else {
            s.push_str("热点行 Top:\n");
            for ((ci, 行), n) in 行序 {
                let 名 = module
                    .codes
                    .get(*ci)
                    .map(|c| c.name.as_str())
                    .unwrap_or("?");
                let 占 = if self.total_ops == 0 { 0.0 } else { *n as f64 / self.total_ops as f64 * 100.0 };
                let _ = writeln!(s, "  {:>6.1}% {:>10}  {}:{}", 占, n, 名, 行);
            }
        }
        s.push_str("指令 Top: ");
        if 指序.is_empty() {
            s.push_str("（无）\n");
        } else {
            for (k, (op, n)) in 指序.iter().take(12).enumerate() {
                if k > 0 {
                    s.push_str(" · ");
                }
                let _ = write!(s, "{} {}", op名(*op as i64), n);
            }
            if self.其他指令 > 0 {
                let _ = write!(s, " · 其他 {}", self.其他指令);
            }
            s.push('\n');
        }
        let _ = writeln!(s, "去优化: 共 {} 次", 去总);
        for ((函, 因, 行, 列), n) in 去序 {
            match (行, 列) {
                (Some(l), Some(c)) => {
                    let _ = writeln!(s, "  {} 次  {}  {}  行={} 列={}", n, 函, 因, l, c);
                }
                (Some(l), None) => {
                    let _ = writeln!(s, "  {} 次  {}  {}  行={}", n, 函, 因, l);
                }
                _ => {
                    let _ = writeln!(s, "  {} 次  {}  {}", n, 函, 因);
                }
            }
        }
        s.push_str("分配: ");
        for (i, n) in 分配们.iter().enumerate() {
            if i > 0 {
                s.push_str(" · ");
            }
            let _ = write!(s, "{} {}", 类别名[i], n);
        }
        s.push('\n');
        s.push_str("内联决策:\n");
        if 内序.is_empty() {
            s.push_str("  （无旧 JIT 全局函数调用点）\n");
        } else {
            for ((宿主, 被调, 已, 说明), n) in 内序 {
                let _ = writeln!(
                    s,
                    "  {} 次  {} → {}：{}（{}）",
                    n,
                    宿主,
                    被调,
                    if *已 { "已内联" } else { "未内联" },
                    说明
                );
            }
        }
        s.push_str("说明: 指令/行热点只统计解释器；JIT/AOT 原生码只记调用/去优化事件（逐指令请加 --不用jit）。\n");
        s
    }

    fn 总时间ms(&self, 墙钟ms: f64) -> f64 {
        墙钟ms
    }

    #[allow(clippy::too_many_arguments)]
    fn 报告_json(
        &self,
        module: &Module,
        墙钟ms: f64,
        总自: u64,
        函序: &[usize],
        行序: &[((usize, i64), u64)],
        指序: &[(usize, u64)],
        去序: &[(&(String, String, Option<i64>, Option<i64>), &u64)],
        内序: &[(&(String, String, bool, String), &u64)],
        分配们: &[u64],
        缓存率: f64,
        去总: u64,
    ) -> String {
        let mut s = String::with_capacity(8192);
        s.push_str("{\n");
        let _ = writeln!(s, "  \"格式\": \"jishi-profiler\",");
        let _ = writeln!(s, "  \"版本\": 1,");
        let _ = writeln!(s, "  \"脚本\": \"{}\",", 转义(&self.脚名));
        let _ = writeln!(s, "  \"墙钟ms\": {:.3},", 墙钟ms);
        let _ = writeln!(s, "  \"总指令数\": {},", self.total_ops);
        let _ = writeln!(s, "  \"调用总次数\": {},", self.total_calls);
        let _ = writeln!(s, "  \"最大帧深\": {},", self.max_depth);
        let _ = writeln!(s, "  \"采样间隔\": {},", self.选项.间隔.max(1));
        let _ = writeln!(
            s,
            "  \"内联缓存\": {{\"命中\": {}, \"未命中\": {}, \"命中率\": {:.4}}},",
            self.ic_hit, self.ic_miss, 缓存率
        );
        match &self.档案 {
            Some(a) => {
                let _ = writeln!(
                    s,
                    "  \"反馈档案\": {{\"模块数\": {}, \"站点数\": {}, \"类型站\": {}, \"调用站\": {}, \"单态调用\": {}, \"多态调用\": {}, \"属性站\": {}, \"元素站\": {}, \"分支站\": {}, \"回边站\": {}, \"去优化状态数\": {}, \"截断\": {}}},",
                    a.模块数, a.站点数, a.类型站, a.调用站, a.单态调用, a.多态调用,
                    a.属性站, a.元素站, a.分支站, a.回边站, a.去优化状态数,
                    if a.截断 { "true" } else { "false" }
                );
            }
            None => {
                s.push_str("  \"反馈档案\": null,\n");
            }
        }
        s.push_str("  \"函数热点\": [\n");
        for (k, &i) in 函序.iter().enumerate() {
            let c = &self.codes[i];
            let _ = write!(
                s,
                "    {{\"函数\": \"{}\", \"代码号\": {}, \"调用次数\": {}, \"自身指令数\": {}, \"指令占比\": {:.4}, \"自耗时ms\": {:.3}, \"自耗时占比\": {:.4}, \"含子耗时ms\": {:.3}, \"含子耗时占比\": {:.4}, \"采样数\": {}}}",
                转义(&c.name),
                i,
                c.calls,
                c.ops,
                if self.total_ops == 0 { 0.0 } else { c.ops as f64 / self.total_ops as f64 },
                c.self_ns as f64 / 1e6,
                c.self_ns as f64 / 总自 as f64,
                c.incl_ns as f64 / 1e6,
                c.incl_ns as f64 / 总自 as f64,
                c.samples
            );
            if k + 1 < 函序.len() {
                s.push(',');
            }
            s.push('\n');
        }
        s.push_str("  ],\n");
        s.push_str("  \"热点行\": [\n");
        for (k, ((ci, 行), n)) in 行序.iter().enumerate() {
            let 名 = module
                .codes
                .get(*ci)
                .map(|c| c.name.as_str())
                .unwrap_or("?");
            let _ = write!(
                s,
                "    {{\"函数\": \"{}\", \"行\": {}, \"指令数\": {}, \"占比\": {:.4}}}",
                转义(名),
                行,
                n,
                if self.total_ops == 0 { 0.0 } else { *n as f64 / self.total_ops as f64 }
            );
            if k + 1 < 行序.len() {
                s.push(',');
            }
            s.push('\n');
        }
        s.push_str("  ],\n");
        s.push_str("  \"指令\": {");
        for (k, (op, n)) in 指序.iter().enumerate() {
            if k > 0 {
                s.push_str(", ");
            }
            let _ = write!(s, "\"{}\": {}", op名(*op as i64), n);
        }
        if self.其他指令 > 0 {
            if !指序.is_empty() {
                s.push_str(", ");
            }
            let _ = write!(s, "\"未知\": {}", self.其他指令);
        }
        s.push_str("},\n");
        s.push_str("  \"去优化\": {\"总次数\": ");
        let _ = write!(s, "{}, \"明细\": [", 去总);
        for (k, ((函, 因, 行, 列), n)) in 去序.iter().enumerate() {
            if k > 0 {
                s.push_str(", ");
            }
            let 行j = 行.map(|x| x.to_string()).unwrap_or_else(|| "null".to_string());
            let 列j = 列.map(|x| x.to_string()).unwrap_or_else(|| "null".to_string());
            let _ = write!(
                s,
                "{{\"函数\": \"{}\", \"原因\": \"{}\", \"行\": {}, \"列\": {}, \"次数\": {}}}",
                转义(函),
                转义(因),
                行j,
                列j,
                n
            );
        }
        s.push_str("]},\n");
        s.push_str("  \"分配\": {");
        for (i, n) in 分配们.iter().enumerate() {
            if i > 0 {
                s.push_str(", ");
            }
            let _ = write!(s, "\"{}\": {}", 类别名[i], n);
        }
        s.push_str("},\n");
        s.push_str("  \"内联决策\": [");
        for (k, ((宿主, 被调, 已, 说明), n)) in 内序.iter().enumerate() {
            if k > 0 {
                s.push_str(", ");
            }
            let _ = write!(
                s,
                "{{\"函数\": \"{}\", \"被调\": \"{}\", \"决定\": \"{}\", \"说明\": \"{}\", \"次数\": {}}}",
                转义(宿主),
                转义(被调),
                if *已 { "内联" } else { "未内联" },
                转义(说明),
                n
            );
        }
        s.push_str("]\n}\n");
        s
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
            c if (c as u32) < 0x20 => {
                let _ = write!(o, "\\u{:04x}", c as u32);
            }
            c => o.push(c),
        }
    }
    o
}
