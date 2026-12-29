//! 共享后端运行时（M353 x86-64 / M355 AArch64）：槽值 / 执行上下文 / 助手 ABI /
//! 执行入口 / 可执行内存。
//!
//! 两个后端共用同一份运行时与同一套 ABI（`docs/执行架构.md` §5.2）：
//! * 函数入口 `extern "C" fn(ctx: *mut 上下文) -> i64`（0 正常 / 1 去优化）；
//! * 运行时助手只通过 `ctx.handlers[op]` 调用，机器码只放表下标（不把 Rust 地址
//!   写进 `.jaot`）；
//! * 槽值 `槽值 { tag, a, b }` 24 字节 Copy（整数 `i128` / 浮点 / 布尔 / 空 /
//!   引用索引进 `ctx.refs`），机器码只做原始拷贝，不依赖 Rust `Val` 布局。
//!
//! 后端只负责把 IR 发成机器码（`x64.rs` / `arm64.rs`），本文件放两边共用的部分。

#![allow(dead_code)]

use super::num;
use crate::ir::types as irt;
use crate::{Module, Val};

// 助手编号（与 `上下文.handlers` 下标一致；机器码按 `[ctx + 8*号]` 取）
pub(crate) const H_返回数值: u8 = 0; // M356：Tier 2 数值返回
pub(crate) const H_读槽: u8 = 2;
pub(crate) const H_写槽: u8 = 3;
pub(crate) const H_读全局: u8 = 4;
pub(crate) const H_二元: u8 = 5;
pub(crate) const H_一元: u8 = 6;
pub(crate) const H_比较: u8 = 7;
pub(crate) const H_真值: u8 = 8;
pub(crate) const H_返回: u8 = 9;

// 上下文固定偏移（`#[repr(C)]` 前 112 字节；两个后端共用）
pub(crate) const 偏_助手表: i64 = 0;
pub(crate) const 偏_标志: i64 = 80;
pub(crate) const 偏_值槽: i64 = 88;
pub(crate) const 偏_局部: i64 = 96;
pub(crate) const 偏_已赋值: i64 = 104;
// M356：Tier 2 数值槽位与守卫注入（接在固定头之后，Tier 1 不用这些偏移）
pub(crate) const 偏_数值值: i64 = 112;
pub(crate) const 偏_数值局部: i64 = 120;
pub(crate) const 偏_强制集: i64 = 128;
pub(crate) const 偏_末守卫: i64 = 136;

// ---------------------------------------------------------------------------
// 槽值（24 字节 Copy）
// ---------------------------------------------------------------------------

/// 小串回收间隔（引用表长度超过「存活数 + 此值」就压缩一次；大串另走立即回收）。
pub(crate) const GC间隔: usize = 32;

pub(crate) const 标_整数: u64 = 0;
pub(crate) const 标_浮点: u64 = 1;
pub(crate) const 标_布尔: u64 = 2;
pub(crate) const 标_空: u64 = 3;
pub(crate) const 标_引用: u64 = 4;

#[repr(C)]
#[derive(Clone, Copy)]
pub(crate) struct 槽值 {
    pub(crate) tag: u64,
    pub(crate) a: u64,
    pub(crate) b: u64,
}

impl 槽值 {
    pub(crate) fn 空() -> Self {
        槽值 { tag: 标_空, a: 0, b: 0 }
    }
}

// ---------------------------------------------------------------------------
// 执行上下文
// ---------------------------------------------------------------------------

#[repr(C)]
pub struct 上下文 {
    pub(crate) handlers: [usize; 10],
    pub(crate) flags: *mut i64,
    pub(crate) vals_ptr: *mut 槽值,
    pub(crate) locals_ptr: *mut 槽值,
    pub(crate) local_set_ptr: *mut u8,
    // M356：Tier 2 数值槽（8 字节原始位）、强制去优化手持位图与最近守卫号
    pub(crate) raw_vals_ptr: *mut u64,
    pub(crate) raw_locals_ptr: *mut u64,
    pub(crate) force_bits_ptr: *mut u64,
    pub(crate) last_guard: u64,

    pub(crate) vals: Vec<槽值>,
    pub(crate) locals: Vec<槽值>,
    pub(crate) local_set: Vec<u8>,
    pub(crate) flag_buf: Vec<i64>,
    pub(crate) refs: Vec<Val>,
    /// 下次回收的引用表长度阈值（引用只增不减会让长循环内存 O(n²)）。
    pub(crate) gc_at: usize,
    /// 回收用的可复用缓冲（避免每回收一次又分配两块 Vec）。
    pub(crate) gc_map: Vec<usize>,
    pub(crate) gc_buf: Vec<Val>,
    pub(crate) result: 槽值,
    pub(crate) consts: *const Val,
    pub(crate) consts_len: usize,
    pub(crate) consts_base: usize,
    pub(crate) globals: *const Option<Val>,
    pub(crate) globals_len: usize,
    pub(crate) names_base: usize,
    // M356：Tier 2 数值工作区
    pub(crate) raw_vals: Vec<u64>,
    pub(crate) raw_locals: Vec<u64>,
    pub(crate) force_seen: Vec<u64>,
}

impl Default for 上下文 {
    fn default() -> Self {
        let mut handlers = [0usize; 10];
        handlers[H_返回数值 as usize] = t2_返回数值 as usize;
        handlers[H_读槽 as usize] = t1_读槽 as usize;
        handlers[H_写槽 as usize] = t1_写槽 as usize;
        handlers[H_读全局 as usize] = t1_读全局 as usize;
        handlers[H_二元 as usize] = t1_二元 as usize;
        handlers[H_一元 as usize] = t1_一元 as usize;
        handlers[H_比较 as usize] = t1_比较 as usize;
        handlers[H_真值 as usize] = t1_真值 as usize;
        handlers[H_返回 as usize] = t1_返回 as usize;
        上下文 {
            handlers,
            flags: std::ptr::null_mut(),
            vals_ptr: std::ptr::null_mut(),
            locals_ptr: std::ptr::null_mut(),
            local_set_ptr: std::ptr::null_mut(),
            raw_vals_ptr: std::ptr::null_mut(),
            raw_locals_ptr: std::ptr::null_mut(),
            force_bits_ptr: std::ptr::null_mut(),
            last_guard: 0,
            vals: Vec::new(),
            locals: Vec::new(),
            local_set: Vec::new(),
            flag_buf: Vec::new(),
            refs: Vec::new(),
            gc_at: GC间隔,
            gc_map: Vec::new(),
            gc_buf: Vec::new(),
            result: 槽值::空(),
            consts: std::ptr::null(),
            consts_len: 0,
            consts_base: 0,
            globals: std::ptr::null(),
            globals_len: 0,
            names_base: 0,
            raw_vals: Vec::new(),
            raw_locals: Vec::new(),
            force_seen: Vec::new(),
        }
    }
}

/// 编译/装载共用的函数元数据（AOT 装入时由 IR 重新推导，与 JIT 编译时的值一致）。
#[derive(Clone, Debug)]
pub(crate) struct 函数元数据 {
    pub(crate) n_vals: usize,
    pub(crate) n_locals: usize,
    pub(crate) n_flags: usize,
    pub(crate) param_count: usize,
    pub(crate) param_local: Vec<i64>,
    /// `(SSA 槽号, 常量池下标)`：入口一次性装入（`常量` 指令不在循环里重复调助手）
    pub(crate) consts_init: Vec<(usize, usize)>,
}

/// 离线编译产物（尚未分配可执行内存）—— M354 AOT 编码用。
pub(crate) struct 编译产物 {
    pub(crate) 码: Vec<u8>,
    pub(crate) 元数据: 函数元数据,
    /// `(函数内机器码偏移, 状态ID)`：每个基本块入口的安全点（M354 栈映射）。
    pub(crate) 栈映射们: Vec<(u32, u32)>,
}

pub struct 已编函数 {
    pub(crate) n_vals: usize,
    pub(crate) n_locals: usize,
    pub(crate) n_flags: usize,
    pub(crate) param_count: usize,
    pub(crate) param_local: Vec<i64>,
    /// `(SSA 槽号, 常量池下标)`：入口一次性装入（`常量` 指令不在循环里重复调助手）
    pub(crate) consts_init: Vec<(usize, usize)>,
    pub(crate) 入口: extern "C" fn(*mut 上下文) -> i64,
    pub(crate) 字节数: usize,
    /// JIT 自有的可执行块；AOT 函数借用产物代码段（`None`，由 `aot::已装载` 持有）。
    pub(crate) _块: Option<执行内存>,
    /// M356：Tier 2 数值特化标记与守卫表（Tier 1 / AOT 为 `false` / 空）。
    pub(crate) 是数值: bool,
    pub(crate) 守卫基: u32,
    pub(crate) 守卫们: Vec<num::守卫描述>,
    /// M361：块入口安全点 `(native_off, 源pc)`（数值特化码为空，守卫走状态表）。
    pub(crate) 栈映射们: Vec<(u32, u32)>,
}

impl 已编函数 {
    pub fn 字节数(&self) -> usize {
        self.字节数
    }
    /// M361：块入口安全点表（供栈映射定位/自检；数值码为空）。
    pub fn 栈映射们(&self) -> &[(u32, u32)] {
        &self.栈映射们
    }
    /// M361：按全局守卫号取守卫描述（Tier2 / AOT-PGO 调试定位用）。
    pub(crate) fn 守卫描述(&self, 全局号: u32) -> Option<&num::守卫描述> {
        if 全局号 == 0 || 全局号 <= self.守卫基 {
            return None;
        }
        let idx = (全局号 - self.守卫基 - 1) as usize;
        self.守卫们.get(idx)
    }
    pub fn 参数数(&self) -> usize {
        self.param_count
    }
    pub fn 局部槽数(&self) -> usize {
        self.n_locals
    }
    /// 从 AOT 产物代码段里的入口构造（不拥有内存；内存生命周期由 `aot::已装载` 管）。
    pub(crate) fn 外来(
        入口: extern "C" fn(*mut 上下文) -> i64,
        元: 函数元数据,
        字节数: usize,
    ) -> 已编函数 {
        已编函数 {
            n_vals: 元.n_vals,
            n_locals: 元.n_locals,
            n_flags: 元.n_flags,
            param_count: 元.param_count,
            param_local: 元.param_local,
            consts_init: 元.consts_init,
            入口,
            字节数,
            _块: None,
            是数值: false,
            守卫基: 0,
            守卫们: Vec::new(),
            栈映射们: Vec::new(),
        }
    }

    /// M356：构造一个 Tier 2 数值特化函数。
    pub(crate) fn 新数值(
        入口: extern "C" fn(*mut 上下文) -> i64,
        元: 函数元数据,
        字节数: usize,
        是数值: bool,
        守卫基: u32,
        守卫们: Vec<num::守卫描述>,
    ) -> 已编函数 {
        已编函数 {
            n_vals: 元.n_vals,
            n_locals: 元.n_locals,
            n_flags: 元.n_flags,
            param_count: 元.param_count,
            param_local: 元.param_local,
            consts_init: 元.consts_init,
            入口,
            字节数,
            _块: None,
            是数值,
            守卫基,
            守卫们,
            栈映射们: Vec::new(),
        }
    }
}

/// 由已验证的 IR 计算函数元数据（与 `编译字节` 的检查阶段同一口径）。
pub(crate) fn 元数据从IR(
    ir: &irt::函数,
    param_local: &[i64],
) -> Result<函数元数据, String> {
    if param_local.len() < ir.参数数 {
        return Err(format!("param_local 长度 {} 小于形参数 {}", param_local.len(), ir.参数数));
    }
    let mut 最大值: i64 = -1;
    let mut consts_init: Vec<(usize, usize)> = Vec::new();
    for b in &ir.块 {
        for ins in &b.指令 {
            for v in ins.定义.iter().chain(ins.使用.iter()) {
                最大值 = 最大值.max(v.号 as i64);
            }
            if let irt::操作::常量(c) = &ins.操作 {
                if *c < 0 {
                    return Err("常量下标为负".to_string());
                }
                if let Some(d) = ins.定义.first() {
                    consts_init.push((d.号 as usize, *c as usize));
                }
            }
        }
    }
    let n_vals = if 最大值 >= 0 { (最大值 + 1) as usize } else { 0 };
    let n_locals = ir.局部槽数;
    for &p in param_local.iter().take(ir.参数数) {
        if p < 0 || (p as usize) >= n_locals {
            return Err(format!("形参局部槽 {p} 越界（共 {n_locals} 槽）"));
        }
    }
    Ok(函数元数据 {
        n_vals,
        n_locals,
        n_flags: n_vals,
        param_count: ir.参数数,
        param_local: param_local.to_vec(),
        consts_init,
    })
}

/// 基线子集检查的公共结果（两个后端共用同一口径，避免各自漏一条检查）。
pub(crate) struct 子集信息 {
    pub(crate) n_vals: usize,
    pub(crate) n_locals: usize,
    pub(crate) consts_init: Vec<(usize, usize)>,
}

/// 检查一个已提升 + 验证过的 IR 函数是否落在 Tier 1 基线子集里。
pub(crate) fn 校验子集(
    ir: &irt::函数,
    param_local: &[i64],
) -> Result<子集信息, String> {
    if ir.块.is_empty() {
        return Err("函数没有任何基本块".to_string());
    }
    let 块数 = ir.块.len();
    let mut 最大值: i64 = -1;
    let mut consts_init: Vec<(usize, usize)> = Vec::new();
    for (i, b) in ir.块.iter().enumerate() {
        if b.id != i {
            return Err(format!("块号不连续：第 {i} 个块 id={}", b.id));
        }
        if b.pc们.is_empty() {
            return Err(format!("块 {i} 没有覆盖源 PC"));
        }
        for ins in &b.指令 {
            for v in ins.定义.iter().chain(ins.使用.iter()) {
                最大值 = 最大值.max(v.号 as i64);
            }
            let 因 = |msg: String| format!("PC {}/{}：{msg}", ins.源pc, ins.操作.名());
            match &ins.操作 {
                irt::操作::常量(c) => {
                    if ins.定义.len() != 1 || !ins.使用.is_empty() || *c < 0 {
                        return Err(因("常量签名不符".into()));
                    }
                    consts_init.push((ins.定义[0].号 as usize, *c as usize));
                }
                irt::操作::读槽(a) => {
                    if *a < 0 || (*a as usize) >= ir.局部槽数 {
                        return Err(因(format!("局部槽 {a} 越界")));
                    }
                    if ins.定义.len() != 1 || !ins.使用.is_empty() {
                        return Err(因("读槽签名不符".into()));
                    }
                }
                irt::操作::写槽(a) => {
                    if *a < 0 || (*a as usize) >= ir.局部槽数 {
                        return Err(因(format!("局部槽 {a} 越界")));
                    }
                    if !ins.定义.is_empty() || ins.使用.len() != 1 {
                        return Err(因("写槽签名不符".into()));
                    }
                }
                irt::操作::读全局(a) => {
                    if *a < 0 {
                        return Err(因("全局槽号为负".into()));
                    }
                    if ins.定义.len() != 1 || !ins.使用.is_empty() {
                        return Err(因("读全局签名不符".into()));
                    }
                }
                irt::操作::二元(op) => {
                    if !(0..=6).contains(op) {
                        return Err(因(format!("二元运算码 {op} 不在基线子集")));
                    }
                    if ins.定义.len() != 1 || ins.使用.len() != 2 {
                        return Err(因("二元签名不符".into()));
                    }
                }
                irt::操作::一元(op) => {
                    if !(0..=1).contains(op) {
                        return Err(因(format!("一元运算码 {op} 不在基线子集")));
                    }
                    if ins.定义.len() != 1 || ins.使用.len() != 1 {
                        return Err(因("一元签名不符".into()));
                    }
                }
                irt::操作::比较(op) => {
                    if !(0..=5).contains(op) {
                        return Err(因(format!("比较码 {op} 不在基线子集")));
                    }
                    if ins.定义.len() != 1 || ins.使用.len() != 2 {
                        return Err(因("比较签名不符".into()));
                    }
                }
                irt::操作::真值 => {
                    if ins.定义.len() != 1 || ins.使用.len() != 1 {
                        return Err(因("真值签名不符".into()));
                    }
                }
                irt::操作::进入循环块(_, _) | irt::操作::退出块 => {}
                other => {
                    return Err(因(format!("操作「{}」不在 Tier 1 基线子集", other.名())));
                }
            }
        }
        match &b.终结 {
            irt::终结::跳(t) => {
                标号(*t, 块数)?;
            }
            irt::终结::条件跳 { 条件, 真, 假 } => {
                标号(*真, 块数)?;
                标号(*假, 块数)?;
                if (条件.号 as i64) > 最大值 {
                    return Err(format!("条件跳引用未定义的值 v{}", 条件.号));
                }
            }
            irt::终结::返回(Some(v)) => {
                if (v.号 as i64) > 最大值 {
                    return Err(format!("返回引用未定义的值 v{}", v.号));
                }
            }
            irt::终结::返回(None) => {}
            irt::终结::停机 => return Err("函数含停机（只允许入口/不编）".to_string()),
            irt::终结::异常转交(_) => return Err("函数含异常转交（基线子集外）".to_string()),
        }
    }
    if param_local.len() < ir.参数数 {
        return Err(format!("param_local 长度 {} 小于形参数 {}", param_local.len(), ir.参数数));
    }
    let n_vals = if 最大值 >= 0 { (最大值 + 1) as usize } else { 0 };
    Ok(子集信息 { n_vals, n_locals: ir.局部槽数, consts_init })
}

pub(crate) fn 标号(块号: usize, 块数: usize) -> Result<u16, String> {
    if 块号 >= 块数 {
        return Err(format!("跳转目标块 {块号} 越界（共 {块数} 块）"));
    }
    u16::try_from(块号).map_err(|_| "块号超出 u16".to_string())
}

pub(crate) fn 打包(op: i64, dst: u32) -> i64 {
    ((dst as i64) << 8) | (op & 0xFF)
}

// ---------------------------------------------------------------------------
// 可执行内存（x86-64 三平台；AArch64 Linux/macOS）
// ---------------------------------------------------------------------------

pub(crate) struct 执行内存 {
    地: *mut u8,
    长: usize,
}

impl Drop for 执行内存 {
    fn drop(&mut self) {
        归还(self.地, self.长);
    }
}

fn 申请(长: usize) -> Option<执行内存> {
    if 长 == 0 {
        return None;
    }
    #[cfg(windows)]
    {
        const PAGE_EXECUTE_READWRITE: u32 = 0x40;
        const MEM_COMMIT: u32 = 0x1000;
        const MEM_RESERVE: u32 = 0x2000;
        extern "system" {
            fn VirtualAlloc(地: *mut u8, 长: usize, 型: u32, 护: u32) -> *mut u8;
        }
        let p = unsafe {
            VirtualAlloc(std::ptr::null_mut(), 长, MEM_COMMIT | MEM_RESERVE, PAGE_EXECUTE_READWRITE)
        };
        if p.is_null() { None } else { Some(执行内存 { 地: p, 长 }) }
    }
    #[cfg(not(windows))]
    {
        #[cfg(not(target_os = "macos"))]
        const MAP_ANON: i32 = 0x20;
        #[cfg(target_os = "macos")]
        const MAP_ANON: i32 = 0x1000;
        // Apple Silicon 上必须带 MAP_JIT 才能 mmap 出可执行页（返回 EPERM）。
        #[cfg(target_os = "macos")]
        const MAP_JIT: i32 = 0x0800;
        #[cfg(not(target_os = "macos"))]
        const MAP_JIT: i32 = 0;
        const PROT_RWX: i32 = 7;
        const MAP_PRIVATE: i32 = 0x02;
        extern "C" {
            fn mmap(地: *mut u8, 长: usize, 护: i32, 旗: i32, 句: i32, 偏: i64) -> *mut u8;
        }
        let p = unsafe {
            mmap(std::ptr::null_mut(), 长, PROT_RWX, MAP_PRIVATE | MAP_ANON | MAP_JIT, -1, 0)
        };
        if p as isize == -1 { None } else { Some(执行内存 { 地: p, 长 }) }
    }
}

fn 归还(地: *mut u8, 长: usize) {
    let _ = 长;
    #[cfg(windows)]
    {
        const MEM_RELEASE: u32 = 0x8000;
        extern "system" {
            fn VirtualFree(地: *mut u8, 长: usize, 型: u32) -> i32;
        }
        unsafe { VirtualFree(地, 0, MEM_RELEASE); }
    }
    #[cfg(not(windows))]
    {
        extern "C" {
            fn munmap(地: *mut u8, 长: usize) -> i32;
        }
        unsafe { munmap(地, 长); }
    }
}

/// 允许 / 禁止往 `MAP_JIT` 内存写（仅 macOS + AArch64 真的做事；per-thread）。
#[inline]
pub(crate) fn jit写允许() {
    #[cfg(all(target_arch = "aarch64", target_os = "macos"))]
    unsafe {
        extern "C" {
            fn pthread_jit_write_protect_np(enabled: i32);
        }
        pthread_jit_write_protect_np(0);
    }
}

#[inline]
pub(crate) fn jit写禁止() {
    #[cfg(all(target_arch = "aarch64", target_os = "macos"))]
    unsafe {
        extern "C" {
            fn pthread_jit_write_protect_np(enabled: i32);
        }
        pthread_jit_write_protect_np(1);
    }
}

/// 写完机器码后刷指令缓存（AArch64 必做：I-cache 与 D-cache 不保证一致）。
#[inline]
pub(crate) fn 刷新指令缓存(地: *mut u8, 长: usize) {
    #[cfg(all(target_arch = "aarch64", target_os = "macos"))]
    unsafe {
        extern "C" {
            fn sys_icache_invalidate(start: *const u8, len: usize);
        }
        sys_icache_invalidate(地 as *const u8, 长);
    }
    #[cfg(all(target_arch = "aarch64", not(target_os = "macos")))]
    unsafe {
        extern "C" {
            fn __clear_cache(begin: *mut u8, end: *mut u8);
        }
        __clear_cache(地, 地.add(长));
    }
    #[cfg(not(target_arch = "aarch64"))]
    {
        let _ = (地, 长);
    }
}

/// 把一份离线编译产物装进可执行内存并返回可调用函数（JIT 用）。
pub(crate) fn 编译为函数(产物: &编译产物) -> Option<已编函数> {
    let 块 = 申请(产物.码.len())?;
    写机器码(&块, &产物.码);
    let 入口: extern "C" fn(*mut 上下文) -> i64 = unsafe { std::mem::transmute(块.地) };
    let mut cf = 已编函数::外来(入口, 产物.元数据.clone(), 产物.码.len());
    cf.栈映射们 = 产物.栈映射们.clone();
    cf._块 = Some(块);
    Some(cf)
}

/// M356：把数值特化编译产物装进可执行内存（带守卫元数据）。
pub(crate) fn 数值编译为函数(
    产物: &编译产物,
    是数值: bool,
    守卫基: u32,
    守卫们: Vec<num::守卫描述>,
) -> Option<已编函数> {
    let 块 = 申请(产物.码.len())?;
    写机器码(&块, &产物.码);
    let 入口: extern "C" fn(*mut 上下文) -> i64 = unsafe { std::mem::transmute(块.地) };
    let mut cf = 已编函数::新数值(入口, 产物.元数据.clone(), 产物.码.len(), 是数值, 守卫基, 守卫们);
    cf._块 = Some(块);
    Some(cf)
}

/// 写机器码（带 mac/arm64 JIT 写保护开关与 I-cache 刷新）。
pub(crate) fn 写机器码(块: &执行内存, 码: &[u8]) {
    jit写允许();
    unsafe {
        std::ptr::copy_nonoverlapping(码.as_ptr(), 块.地, 码.len());
    }
    刷新指令缓存(块.地, 码.len());
    jit写禁止();
}

// ---------------------------------------------------------------------------
// 槽值 ↔ Val 与运行时助手（ctx 第 1 参数；其余走寄存器）
// ---------------------------------------------------------------------------

fn 取下标(i: i64, 长: usize) -> Option<usize> {
    if i < 0 { None } else {
        let n = i as usize;
        if n < 长 { Some(n) } else { None }
    }
}

fn 转槽(v: &Val, refs: &mut Vec<Val>) -> 槽值 {
    match v {
        Val::Int(i) => {
            let bits = i.get() as u128;
            槽值 { tag: 标_整数, a: bits as u64, b: (bits >> 64) as u64 }
        }
        Val::Float(f) => 槽值 { tag: 标_浮点, a: f.to_bits(), b: 0 },
        Val::Bool(b) => 槽值 { tag: 标_布尔, a: if *b { 1 } else { 0 }, b: 0 },
        Val::None_ => 槽值 { tag: 标_空, a: 0, b: 0 },
        other => {
            refs.push(other.clone());
            槽值 { tag: 标_引用, a: (refs.len() - 1) as u64, b: 0 }
        }
    }
}

fn 槽转值(s: 槽值, refs: &[Val]) -> Option<Val> {
    match s.tag {
        标_整数 => {
            let bits = ((s.b as u128) << 64) | (s.a as u128);
            Some(Val::Int(crate::jint::JInt::new(bits as i128)))
        }
        标_浮点 => Some(Val::Float(f64::from_bits(s.a))),
        标_布尔 => Some(Val::Bool(s.a != 0)),
        标_空 => Some(Val::None_),
        标_引用 => refs.get(s.a as usize).cloned(),
        _ => None,
    }
}

fn 槽数值(s: &槽值) -> bool {
    s.tag == 标_整数 || s.tag == 标_浮点
}

fn 槽标量(s: 槽值, refs: &[Val]) -> bool {
    match s.tag {
        标_整数 | 标_浮点 | 标_布尔 | 标_空 => true,
        标_引用 => matches!(refs.get(s.a as usize), Some(Val::Str(_))),
        _ => false,
    }
}

fn 二元安全(op: i64, l: 槽值, r: 槽值, refs: &[Val]) -> bool {
    match op {
        0 => {
            (槽数值(&l) && 槽数值(&r))
                || (l.tag == 标_引用
                    && r.tag == 标_引用
                    && matches!(refs.get(l.a as usize), Some(Val::Str(_)))
                    && matches!(refs.get(r.a as usize), Some(Val::Str(_))))
        }
        1..=6 => 槽数值(&l) && 槽数值(&r),
        _ => false,
    }
}

/// 引用表回收：只保留仍被 vals / locals / result 引用的 `Val`，重排索引。
/// 机器码在助手调用边界不持有槽值（都从 ctx 重新加载），因此这里可安全移动。
fn 回收引用(ctx: &mut 上下文) {
    let 暂存 = std::mem::take(&mut ctx.gc_buf);
    let mut 旧 = std::mem::replace(&mut ctx.refs, 暂存);
    ctx.gc_map.clear();
    ctx.gc_map.resize(旧.len(), usize::MAX);
    fn 改(s: &mut 槽值, 旧: &[Val], 图: &mut [usize], 新: &mut Vec<Val>) {
        if s.tag != 标_引用 {
            return;
        }
        let i = s.a as usize;
        if i >= 旧.len() {
            return;
        }
        if 图[i] == usize::MAX {
            图[i] = 新.len();
            新.push(旧[i].clone());
        }
        s.a = 图[i] as u64;
    }
    let 图 = &mut ctx.gc_map;
    let 新 = &mut ctx.refs;
    for s in ctx.vals.iter_mut() {
        改(s, &旧, 图, 新);
    }
    for s in ctx.locals.iter_mut() {
        改(s, &旧, 图, 新);
    }
    改(&mut ctx.result, &旧, 图, 新);
    旧.clear();
    ctx.gc_buf = 旧;
    ctx.gc_at = ctx.refs.len() + GC间隔;
}

fn 可能回收(ctx: &mut 上下文) {
    if ctx.refs.len() >= ctx.gc_at {
        回收引用(ctx);
    }
}

/// 小串攒着批量回收，大串（>256 字节）立刻回收 —— 避免几千份大串同时活着把内存拉高。
fn 回收按大小(ctx: &mut 上下文, 串长: usize) {
    if 串长 >= 256 {
        回收引用(ctx);
    } else {
        可能回收(ctx);
    }
}

extern "C" fn t1_读槽(p: *mut 上下文, dst: i64, slot: i64) -> i64 {
    let ctx = unsafe { &mut *p };
    let Some(槽) = 取下标(slot, ctx.locals.len()) else { return 1 };
    let Some(目) = 取下标(dst, ctx.vals.len()) else { return 1 };
    if ctx.local_set.get(槽).copied().unwrap_or(0) == 0 {
        return 1;
    }
    ctx.vals[目] = ctx.locals[槽];
    0
}

extern "C" fn t1_写槽(p: *mut 上下文, slot: i64, src: i64) -> i64 {
    let ctx = unsafe { &mut *p };
    let Some(槽) = 取下标(slot, ctx.locals.len()) else { return 1 };
    let Some(源) = 取下标(src, ctx.vals.len()) else { return 1 };
    ctx.locals[槽] = ctx.vals[源];
    ctx.local_set[槽] = 1;
    0
}

extern "C" fn t1_读全局(p: *mut 上下文, dst: i64, slot: i64) -> i64 {
    let ctx = unsafe { &mut *p };
    let Some(标) = 取下标(ctx.names_base as i64 + slot, ctx.globals_len) else { return 1 };
    let Some(目) = 取下标(dst, ctx.vals.len()) else { return 1 };
    if ctx.globals.is_null() { return 1; }
    let 值 = unsafe { (*ctx.globals.add(标)).as_ref() };
    let Some(v) = 值 else { return 1 };
    let s = 转槽(v, &mut ctx.refs);
    ctx.vals[目] = s;
    可能回收(ctx);
    0
}

extern "C" fn t1_二元(p: *mut 上下文, extra: i64, lhs: i64, rhs: i64) -> i64 {
    let ctx = unsafe { &mut *p };
    let op = extra & 0xFF;
    let 目 = extra >> 8;
    let Some(左) = 取下标(lhs, ctx.vals.len()) else { return 1 };
    let Some(右) = 取下标(rhs, ctx.vals.len()) else { return 1 };
    let Some(目) = 取下标(目, ctx.vals.len()) else { return 1 };
    let l = ctx.vals[左];
    let r = ctx.vals[右];
    // 文本拼接快路径：直接对槽值里的文本做单次分配拼接（不经 Val 转换/format）
    if op == 0 && l.tag == 标_引用 && r.tag == 标_引用 {
        if let (Some(Val::Str(a)), Some(Val::Str(b))) =
            (ctx.refs.get(l.a as usize), ctx.refs.get(r.a as usize))
        {
            let 串长 = a.as_str().len() + b.as_str().len();
            let 新串 = crate::jstr::JStr::拼接(a.as_str(), b.as_str());
            let 索引 = ctx.refs.len() as u64;
            ctx.refs.push(Val::Str(新串));
            ctx.vals[目] = 槽值 { tag: 标_引用, a: 索引, b: 0 };
            回收按大小(ctx, 串长);
            return 0;
        }
    }
    // 整数四则/整除/取余快路径（i128 检查溢出与除零；溢出/非整数交回通用路径去优化）
    if l.tag == 标_整数 && r.tag == 标_整数 && matches!(op, 0..=5) {
        let a = ((l.b as u128) << 64 | l.a as u128) as i128;
        let b = ((r.b as u128) << 64 | r.a as u128) as i128;
        if matches!(op, 3..=5) && b == 0 {
            return 1;
        }
        let 果 = match op {
            0 => a.checked_add(b),
            1 => a.checked_sub(b),
            2 => a.checked_mul(b),
            3 => return {
                // 与 `binop` 的 op 3 一致：整数 `/` 走浮点结果
                ctx.vals[目] = 槽值 {
                    tag: 标_浮点,
                    a: ((a as f64) / (b as f64)).to_bits(),
                    b: 0,
                };
                0
            },
            4 => {
                if b == 0 {
                    return 1;
                }
                match a.checked_div(b) {
                    Some(q) => Some(if a % b != 0 && ((a < 0) != (b < 0)) { q - 1 } else { q }),
                    None => None,
                }
            }
            _ => {
                if b == 0 {
                    return 1;
                }
                match a.checked_rem(b) {
                    Some(r) => Some(if r != 0 && ((r < 0) != (b < 0)) { r + b } else { r }),
                    None => None,
                }
            }
        };
        if let Some(v) = 果 {
            let bits = v as u128;
            ctx.vals[目] = 槽值 {
                tag: 标_整数,
                a: bits as u64,
                b: (bits >> 64) as u64,
            };
            return 0;
        }
        return 1;
    }
    if !(0..=6).contains(&op) || !二元安全(op, l, r, &ctx.refs) {
        return 1;
    }
    let Some(lv) = 槽转值(l, &ctx.refs) else { return 1 };
    let Some(rv) = 槽转值(r, &ctx.refs) else { return 1 };
    match crate::binop(op, lv, rv) {
        Ok(v) => {
            let s = 转槽(&v, &mut ctx.refs);
            ctx.vals[目] = s;
            可能回收(ctx);
            0
        }
        Err(_) => 1,
    }
}

extern "C" fn t1_一元(p: *mut 上下文, extra: i64, src: i64) -> i64 {
    let ctx = unsafe { &mut *p };
    let op = extra & 0xFF;
    let 目 = extra >> 8;
    let Some(源) = 取下标(src, ctx.vals.len()) else { return 1 };
    let Some(目) = 取下标(目, ctx.vals.len()) else { return 1 };
    let s = ctx.vals[源];
    if op == 0 {
        if !(s.tag == 标_整数 || s.tag == 标_浮点 || s.tag == 标_布尔) {
            return 1;
        }
        let Some(v) = 槽转值(s, &ctx.refs) else { return 1 };
        match crate::unary_neg(v) {
            Ok(out) => {
                ctx.vals[目] = 转槽(&out, &mut ctx.refs);
                可能回收(ctx);
                0
            }
            Err(_) => 1,
        }
    } else if op == 1 {
        let Some(v) = 槽转值(s, &ctx.refs) else { return 1 };
        let b = !crate::truthy(v);
        ctx.vals[目] = 槽值 { tag: 标_布尔, a: if b { 1 } else { 0 }, b: 0 };
        0
    } else {
        1
    }
}

extern "C" fn t1_比较(p: *mut 上下文, extra: i64, lhs: i64, rhs: i64) -> i64 {
    let ctx = unsafe { &mut *p };
    let op = extra & 0xFF;
    let 目 = extra >> 8;
    let Some(左) = 取下标(lhs, ctx.vals.len()) else { return 1 };
    let Some(右) = 取下标(rhs, ctx.vals.len()) else { return 1 };
    let Some(目) = 取下标(目, ctx.vals.len()) else { return 1 };
    let l = ctx.vals[左];
    let r = ctx.vals[右];
    // 整数/浮点同类型比较快路径（直接出布尔槽，不经 Val 转换）
    if matches!(op, 0..=5) && l.tag == r.tag && matches!(l.tag, 标_整数 | 标_浮点) {
        let 有 = {
            if l.tag == 标_整数 {
                let a = ((l.b as u128) << 64 | l.a as u128) as i128;
                let b = ((r.b as u128) << 64 | r.a as u128) as i128;
                Some(match op {
                    0 => a == b,
                    1 => a != b,
                    2 => a < b,
                    3 => a > b,
                    4 => a <= b,
                    _ => a >= b,
                })
            } else {
                let a = f64::from_bits(l.a);
                let b = f64::from_bits(r.a);
                Some(match op {
                    0 => a == b,
                    1 => a != b,
                    2 => a < b,
                    3 => a > b,
                    4 => a <= b,
                    _ => a >= b,
                })
            }
        };
        if let Some(b) = 有 {
            ctx.vals[目] = 槽值 { tag: 标_布尔, a: if b { 1 } else { 0 }, b: 0 };
            return 0;
        }
    }
    if !(0..=5).contains(&op) || !槽标量(l, &ctx.refs) || !槽标量(r, &ctx.refs) {
        return 1;
    }
    let Some(lv) = 槽转值(l, &ctx.refs) else { return 1 };
    let Some(rv) = 槽转值(r, &ctx.refs) else { return 1 };
    match crate::compare(op, lv, rv) {
        Ok(v) => {
            let s = 转槽(&v, &mut ctx.refs);
            ctx.vals[目] = s;
            可能回收(ctx);
            0
        }
        Err(_) => 1,
    }
}

extern "C" fn t1_真值(p: *mut 上下文, dst: i64, src: i64) -> i64 {
    let ctx = unsafe { &mut *p };
    let Some(源) = 取下标(src, ctx.vals.len()) else { return 1 };
    let Some(目) = 取下标(dst, ctx.flag_buf.len()) else { return 1 };
    let s = ctx.vals[源];
    let t = match s.tag {
        标_整数 => s.a != 0 || s.b != 0,
        标_浮点 => f64::from_bits(s.a) != 0.0,
        标_布尔 => s.a != 0,
        标_空 => false,
        标_引用 => match ctx.refs.get(s.a as usize) {
            Some(v) => crate::truthy(v.clone()),
            None => return 1,
        },
        _ => return 1,
    };
    ctx.flag_buf[目] = if t { 1 } else { 0 };
    0
}

extern "C" fn t1_返回(p: *mut 上下文, src: i64) -> i64 {
    let ctx = unsafe { &mut *p };
    if src < 0 {
        ctx.result = 槽值::空();
    } else {
        let Some(源) = 取下标(src, ctx.vals.len()) else { return 1 };
        ctx.result = ctx.vals[源];
    }
    0
}

extern "C" fn t2_返回数值(p: *mut 上下文, raw: i64, kind: i64) -> i64 {
    let ctx = unsafe { &mut *p };
    match kind {
        0 => {
            let u = raw as u64;
            ctx.result = 槽值 {
                tag: 标_整数,
                a: u,
                b: if raw < 0 { u64::MAX } else { 0 },
            };
        }
        1 => {
            ctx.result = 槽值 { tag: 标_浮点, a: raw as u64, b: 0 };
        }
        2 => {
            ctx.result = 槽值 {
                tag: 标_布尔,
                a: if raw != 0 { 1 } else { 0 },
                b: 0,
            };
        }
        _ => return 1,
    }
    0
}

/// M356：Tier 2 数值特化函数的执行入口（前置准备：参数槽值、数值槽位、守卫位图）。
pub fn 执行数值(
    cf: &已编函数,
    ctx: &mut 上下文,
    module: &Module,
    args: &[Val],
    code_idx: usize,
) -> Option<Val> {
    if !cf.是数值 {
        return None;
    }
    let Some(_code) = module.codes.get(code_idx) else { return None };
    if args.len() != cf.param_count {
        return None;
    }
    ctx.locals.clear();
    ctx.locals.resize(cf.n_locals, 槽值::空());
    ctx.local_set.clear();
    ctx.local_set.resize(cf.n_locals, 0);
    ctx.vals.clear();
    ctx.vals.resize(cf.n_vals.min(1), 槽值::空());
    ctx.flag_buf.clear();
    ctx.refs.clear();
    ctx.result = 槽值::空();
    ctx.raw_vals.clear();
    ctx.raw_vals.resize(cf.n_vals.max(1), 0);
    ctx.raw_locals.clear();
    ctx.raw_locals.resize(cf.n_locals.max(1), 0);
    let 需位 = ((cf.守卫基 as usize + cf.守卫们.len()) + 63) / 64;
    if ctx.force_seen.len() < 需位 {
        ctx.force_seen.resize(需位, 0);
    }
    ctx.locals_ptr = ctx.locals.as_mut_ptr();
    ctx.local_set_ptr = ctx.local_set.as_mut_ptr();
    ctx.raw_vals_ptr = ctx.raw_vals.as_mut_ptr();
    ctx.raw_locals_ptr = ctx.raw_locals.as_mut_ptr();
    ctx.force_bits_ptr = if ctx.force_seen.is_empty() {
        std::ptr::null_mut()
    } else {
        ctx.force_seen.as_mut_ptr()
    };
    ctx.last_guard = 0;
    // 实参装进槽值 locals（入口守卫按槽值标签/值域核对，再写数值局部槽）
    for (i, a) in args.iter().enumerate() {
        let Some(槽) = cf.param_local.get(i).copied().and_then(|x| 取下标(x, cf.n_locals)) else {
            return None;
        };
        let s = 转槽(a, &mut ctx.refs);
        ctx.locals[槽] = s;
        ctx.local_set[槽] = 1;
    }
    let p: *mut 上下文 = ctx;
    let 标志 = (cf.入口)(p);
    if 标志 == 0 {
        槽转值(ctx.result, &ctx.refs)
    } else {
        None
    }
}

/// 调一次已编函数；`None` = 去优化（调用方走解释器）。
pub fn 执行(
    cf: &已编函数,
    ctx: &mut 上下文,
    module: &Module,
    globals: &[Option<Val>],
    args: &[Val],
    code_idx: usize,
) -> Option<Val> {
    let Some(code) = module.codes.get(code_idx) else { return None };
    if args.len() != cf.param_count {
        return None;
    }
    ctx.vals.clear();
    ctx.vals.resize(cf.n_vals, 槽值::空());
    ctx.locals.clear();
    ctx.locals.resize(cf.n_locals, 槽值::空());
    ctx.local_set.clear();
    ctx.local_set.resize(cf.n_locals, 0);
    ctx.flag_buf.clear();
    ctx.flag_buf.resize(cf.n_flags, 0);
    ctx.refs.clear();
    ctx.gc_at = GC间隔;
    ctx.result = 槽值::空();
    ctx.vals_ptr = ctx.vals.as_mut_ptr();
    ctx.locals_ptr = ctx.locals.as_mut_ptr();
    ctx.local_set_ptr = ctx.local_set.as_mut_ptr();
    ctx.flags = ctx.flag_buf.as_mut_ptr();
    ctx.consts = module.consts.as_ptr();
    ctx.consts_len = module.consts.len();
    ctx.consts_base = code.consts_base;
    ctx.globals = globals.as_ptr();
    ctx.globals_len = globals.len();
    ctx.names_base = code.names_base;
    for (i, a) in args.iter().enumerate() {
        let Some(槽) = cf.param_local.get(i).copied().and_then(|x| 取下标(x, cf.n_locals)) else {
            return None;
        };
        let s = 转槽(a, &mut ctx.refs);
        ctx.locals[槽] = s;
        ctx.local_set[槽] = 1;
    }
    for &(dst, cidx) in &cf.consts_init {
        if dst >= ctx.vals.len() || cidx >= ctx.consts_len.saturating_sub(ctx.consts_base) {
            return None;
        }
        let v = &module.consts[ctx.consts_base + cidx];
        ctx.vals[dst] = 转槽(v, &mut ctx.refs);
    }
    let p: *mut 上下文 = ctx;
    let 标志 = (cf.入口)(p);
    if 标志 == 0 {
        槽转值(ctx.result, &ctx.refs)
    } else {
        None
    }
}

pub fn 新上下文() -> 上下文 {
    上下文::default()
}
