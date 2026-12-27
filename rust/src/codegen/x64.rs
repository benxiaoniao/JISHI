//! x86-64 Tier 1 后端（M353）：IR → 机器码 + 运行时助手 + 执行上下文。
//!
//! 约定（`docs/执行架构.md` §5.2 ABI v1）：编译函数入口 `extern "C" fn(ctx)->i64`，
//! 0 = 正常返回（结果在 `ctx.result`），1 = 去优化（交回 Tier 0）。助手函数只通过
//! `ctx.handlers[op]`（`ExecCtx.handlers` 表同构）调用；本文件不把 Rust 地址写进
//! 任何持久化产物（AOT 站会改为表下标）。
//!
//! 层的分工（M353 基线）：
//! * 机器码直发简单 op：`读槽` / `写槽` 做 24 字节槽值拷贝 + 已赋值位检查；
//!   `常量` 在函数入口一次性装进 SSA 槽（循环里零成本）；跳转/条件真值/返回由
//!   机器码控制流完成。
//! * 其余语义 op 调运行时助手（`二元`/`比较`/`一元`/`真值`/`读全局`/`返回`），
//!   助手与解释器共用 `binop`/`compare`/`unary_neg`/`truthy` 同一份实现。
//! * 内部槽值 `槽值 { tag, a, b }`（24 字节、Copy）：整数 `i128` / 浮点 / 布尔 /
//!   空 / 引用索引进 `ctx.refs`（字符串等不可变引用共享，零逐次 Rc 计数）；机器码
//!   只做原始拷贝，不依赖 Rust `Val` 的内存布局。
//! * 任何运行时类型不在安全子集/越界/出错 → 助手返回 1（去优化），由调用方丢弃
//!   本次纯函数结果、让解释器从函数入口重跑（精确语义、含报错位置与调用链）。

#![allow(dead_code)]

use crate::ir::types as irt;
use crate::{Module, Val};

// ---------------------------------------------------------------------------
// 寄存器（只用 caller-saved + rbp；Win64 / SysV 各自前 4 个实参寄存器）
// ---------------------------------------------------------------------------

const RAX: u8 = 0;
const RBP: u8 = 5;
const R10: u8 = 10;
const R11: u8 = 11;

#[cfg(windows)]
const 参1: u8 = 1; // rcx
#[cfg(not(windows))]
const 参1: u8 = 7; // rdi

#[cfg(windows)]
const 参2: u8 = 2; // rdx
#[cfg(not(windows))]
const 参2: u8 = 6; // rsi

#[cfg(windows)]
const 参3: u8 = 8; // r8
#[cfg(not(windows))]
const 参3: u8 = 2; // rdx

#[cfg(windows)]
const 参4: u8 = 9; // r9
#[cfg(not(windows))]
const 参4: u8 = 1; // rcx

// 助手编号（与 `上下文.handlers` 下标一致；机器码按 `[ctx + 8*号]` 取）
const H_读槽: u8 = 2;
const H_写槽: u8 = 3;
const H_读全局: u8 = 4;
const H_二元: u8 = 5;
const H_一元: u8 = 6;
const H_比较: u8 = 7;
const H_真值: u8 = 8;
const H_返回: u8 = 9;

// 上下文固定偏移（`#[repr(C)]` 前 112 字节）
const 偏_助手表: i32 = 0;
const 偏_标志: i32 = 80;
const 偏_值槽: i32 = 88;
const 偏_局部: i32 = 96;
const 偏_已赋值: i32 = 104;

// ---------------------------------------------------------------------------
// 槽值（24 字节 Copy；机器码按 3 个 qword 拷贝）
// ---------------------------------------------------------------------------

/// 小串回收间隔（引用表长度超过「存活数 + 此值」就压缩一次；大串另走立即回收）。
const GC间隔: usize = 32;

const 标_整数: u64 = 0;
const 标_浮点: u64 = 1;
const 标_布尔: u64 = 2;
const 标_空: u64 = 3;
const 标_引用: u64 = 4;

#[repr(C)]
#[derive(Clone, Copy)]
struct 槽值 {
    tag: u64,
    a: u64,
    b: u64,
}

impl 槽值 {
    fn 空() -> Self {
        槽值 { tag: 标_空, a: 0, b: 0 }
    }
}

// ---------------------------------------------------------------------------
// 执行上下文
// ---------------------------------------------------------------------------

#[repr(C)]
pub struct 上下文 {
    handlers: [usize; 10],
    flags: *mut i64,
    vals_ptr: *mut 槽值,
    locals_ptr: *mut 槽值,
    local_set_ptr: *mut u8,

    vals: Vec<槽值>,
    locals: Vec<槽值>,
    local_set: Vec<u8>,
    flag_buf: Vec<i64>,
    refs: Vec<Val>,
    /// 下次回收的引用表长度阈值（引用只增不减会让长循环内存 O(n²)）。
    gc_at: usize,
    /// 回收用的可复用缓冲（避免每回收一次又分配两块 Vec）。
    gc_map: Vec<usize>,
    gc_buf: Vec<Val>,
    result: 槽值,
    consts: *const Val,
    consts_len: usize,
    consts_base: usize,
    globals: *const Option<Val>,
    globals_len: usize,
    names_base: usize,
}

impl Default for 上下文 {
    fn default() -> Self {
        let mut handlers = [0usize; 10];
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
    n_vals: usize,
    n_locals: usize,
    n_flags: usize,
    param_count: usize,
    param_local: Vec<i64>,
    /// `(SSA 槽号, 常量池下标)`：入口一次性装入（`常量` 指令不在循环里重复调助手）
    consts_init: Vec<(usize, usize)>,
    入口: extern "C" fn(*mut 上下文) -> i64,
    字节数: usize,
    /// JIT 自有的可执行块；AOT 函数借用产物代码段（`None`，由 `aot::已装载` 持有）。
    _块: Option<执行内存>,
}

impl 已编函数 {
    pub fn 字节数(&self) -> usize {
        self.字节数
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

// ---------------------------------------------------------------------------
// 可执行内存（x86-64 三平台；M353 沿用旧 JIT 的 RWX 折中，AOT 站按 W^X）
// ---------------------------------------------------------------------------

struct 执行内存 {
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

// ---------------------------------------------------------------------------
// 发射器（极简 x86-64：够本轮基线用，零依赖）
// ---------------------------------------------------------------------------

struct 发 {
    码: Vec<u8>,
    补: Vec<(usize, u16)>,
    标: Vec<Option<usize>>,
}

impl 发 {
    fn new(标数: usize) -> Self {
        发 { 码: Vec::with_capacity(512), 补: Vec::new(), 标: vec![None; 标数] }
    }
    fn b(&mut self, x: u8) { self.码.push(x); }
    fn rex(&mut self, w: bool, r: bool, x: bool, b: bool) {
        if w || r || x || b {
            self.b(0x40 | ((w as u8) << 3) | ((r as u8) << 2) | ((x as u8) << 1) | (b as u8));
        }
    }
    fn modrm(&mut self, md: u8, reg: u8, rm: u8) {
        self.b((md << 6) | ((reg & 7) << 3) | (rm & 7));
    }
    fn 取8(&mut self, 目: u8, 基: u8, 偏: i8) {
        self.rex(true, 目 >= 8, false, 基 >= 8);
        self.b(0x8B);
        self.modrm(0b01, 目, 基);
        self.b(偏 as u8);
    }
    fn 存8(&mut self, 基: u8, 偏: i8, 源: u8) {
        self.rex(true, 源 >= 8, false, 基 >= 8);
        self.b(0x89);
        self.modrm(0b01, 源, 基);
        self.b(偏 as u8);
    }
    fn 取32(&mut self, 目: u8, 基: u8, 偏: i32) {
        self.rex(true, 目 >= 8, false, 基 >= 8);
        self.b(0x8B);
        self.modrm(0b10, 目, 基);
        self.码.extend_from_slice(&偏.to_le_bytes());
    }
    fn 存32(&mut self, 基: u8, 偏: i32, 源: u8) {
        self.rex(true, 源 >= 8, false, 基 >= 8);
        self.b(0x89);
        self.modrm(0b10, 源, 基);
        self.码.extend_from_slice(&偏.to_le_bytes());
    }
    fn 读字节(&mut self, 目: u8, 基: u8, 偏: i32) {
        if 基 >= 8 { self.b(0x41); }
        self.b(0x0F);
        self.b(0xB6);
        self.modrm(0b10, 目, 基);
        self.码.extend_from_slice(&偏.to_le_bytes());
    }
    fn 存字节立即(&mut self, 基: u8, 偏: i32, 值: u8) {
        if 基 >= 8 { self.b(0x41); }
        self.b(0xC6);
        self.modrm(0b10, 0, 基);
        self.码.extend_from_slice(&偏.to_le_bytes());
        self.b(值);
    }
    fn mov_rr(&mut self, 目: u8, 源: u8) {
        self.rex(true, 源 >= 8, false, 目 >= 8);
        self.b(0x89);
        self.modrm(0b11, 源, 目);
    }
    fn mov_ri32(&mut self, 目: u8, 值: i32) {
        self.rex(true, false, false, 目 >= 8);
        self.b(0xC7);
        self.modrm(0b11, 0, 目);
        self.码.extend_from_slice(&值.to_le_bytes());
    }
    fn mov_eax_imm(&mut self, 值: u32) {
        self.b(0xB8);
        self.码.extend_from_slice(&值.to_le_bytes());
    }
    fn call_r(&mut self, r: u8) {
        if r >= 8 { self.b(0x41); }
        self.b(0xFF);
        self.modrm(0b11, 2, r);
    }
    fn test_rr(&mut self, r: u8) {
        self.rex(true, r >= 8, false, r >= 8);
        self.b(0x85);
        self.modrm(0b11, r, r);
    }
    fn jmp(&mut self, 标: u16) {
        self.b(0xE9);
        self.补.push((self.码.len(), 标));
        self.码.extend_from_slice(&[0u8; 4]);
    }
    fn jz(&mut self, 标: u16) {
        self.b(0x0F);
        self.b(0x84);
        self.补.push((self.码.len(), 标));
        self.码.extend_from_slice(&[0u8; 4]);
    }
    fn jnz(&mut self, 标: u16) {
        self.b(0x0F);
        self.b(0x85);
        self.补.push((self.码.len(), 标));
        self.码.extend_from_slice(&[0u8; 4]);
    }
    fn 新标(&mut self) -> u16 {
        let id = self.标.len() as u16;
        self.标.push(None);
        id
    }
    fn jcc(&mut self, op: u8, 标: u16) {
        self.b(0x0F);
        self.b(op);
        self.补.push((self.码.len(), 标));
        self.码.extend_from_slice(&[0u8; 4]);
    }
    fn cmp_rax_imm8(&mut self, v: u8) {
        self.b(0x48);
        self.b(0x83);
        self.b(0xF8);
        self.b(v);
    }
    fn cmp_rr(&mut self, a: u8, b: u8) {
        self.rex(true, b >= 8, false, a >= 8);
        self.b(0x39);
        self.modrm(0b11, b, a);
    }
    fn or_rr(&mut self, dst: u8, src: u8) {
        self.rex(true, src >= 8, false, dst >= 8);
        self.b(0x09);
        self.modrm(0b11, src, dst);
    }
    fn shl_rax_1(&mut self) {
        self.b(0x48);
        self.b(0xD1);
        self.b(0xE0);
    }
    fn 打标(&mut self, 标: u16) {
        if let Some(s) = self.标.get_mut(标 as usize) {
            *s = Some(self.码.len());
        }
    }
    fn 收尾(mut self) -> Option<Vec<u8>> {
        for (位, 标) in self.补.clone() {
            let 目标 = (*self.标.get(标 as usize)?)? as isize;
            let 差 = 目标 - (位 as isize + 4);
            if 差 < i32::MIN as isize || 差 > i32::MAX as isize {
                return None;
            }
            self.码[位..位 + 4].copy_from_slice(&(差 as i32).to_le_bytes());
        }
        Some(self.码)
    }
}

fn 帧大小() -> u8 {
    #[cfg(windows)]
    { 48 }
    #[cfg(not(windows))]
    { 16 }
}

fn 序言(f: &mut 发) {
    f.b(0x55);
    f.b(0x48); f.b(0x89); f.b(0xE5);
    f.b(0x48); f.b(0x83); f.b(0xEC); f.b(帧大小());
    f.存8(RBP, -8, 参1);
}

fn 尾声(f: &mut 发, 返回码: u32) {
    f.mov_eax_imm(返回码);
    f.b(0xC9);
    f.b(0xC3);
}

/// 调一个助手：`args` 最多 3 项（加上 ctx 共 ≤4 实参，Win64/SysV 全走寄存器）。
fn 调助手(f: &mut 发, 助手: u8, args: &[i64], 去优化: u16) {
    f.取8(RAX, RBP, -8);
    f.取32(R11, RAX, 偏_助手表 + (助手 as i32) * 8);
    f.mov_rr(参1, RAX);
    let 寄们 = [参2, 参3, 参4];
    for (i, v) in args.iter().enumerate() {
        if i >= 寄们.len() {
            break;
        }
        f.mov_ri32(寄们[i], *v as i32);
    }
    f.call_r(R11);
    f.test_rr(RAX);
    f.jnz(去优化);
}

fn 发条件(f: &mut 发, 标志位: u32, 真: u16, 假: u16) {
    f.取8(RAX, RBP, -8);
    f.取32(R10, RAX, 偏_标志);
    f.取32(R10, R10, (标志位 as i32) * 8);
    f.test_rr(R10);
    f.jz(假);
    f.jmp(真);
}

/// 内联 `读槽`：已赋值位检查（0 → 去优化）→ 24 字节槽拷贝（局部 → SSA）。
fn 发读槽(f: &mut 发, slot: i64, dst: usize, 去优化: u16) {
    let 偏 = slot as i32;
    f.取8(RAX, RBP, -8);
    f.取32(R10, RAX, 偏_已赋值);
    f.读字节(RAX, R10, 偏);
    f.test_rr(RAX);
    f.jz(去优化);
    f.取8(RAX, RBP, -8);
    f.取32(R10, RAX, 偏_局部);
    f.取32(R11, RAX, 偏_值槽);
    for k in 0..3 {
        f.取32(RAX, R10, 偏 * 24 + k * 8);
        f.存32(R11, (dst as i32) * 24 + k * 8, RAX);
    }
}

/// 内联 `写槽`：24 字节槽拷贝（SSA → 局部）+ 置已赋值位。
fn 发写槽(f: &mut 发, slot: i64, src: usize) {
    let 偏 = slot as i32;
    f.取8(RAX, RBP, -8);
    f.取32(R10, RAX, 偏_值槽);
    f.取32(R11, RAX, 偏_局部);
    for k in 0..3 {
        f.取32(RAX, R10, (src as i32) * 24 + k * 8);
        f.存32(R11, 偏 * 24 + k * 8, RAX);
    }
    f.取8(RAX, RBP, -8);
    f.取32(R10, RAX, 偏_已赋值);
    f.存字节立即(R10, 偏, 1);
}

/// 内联 `真值`：整数/浮点/布尔/空在机器码里直接算（写 `flag_buf[dst]`）；
/// 其它（引用：文本/列表/…）走助手 `t1_真值`。
fn 发真值(f: &mut 发, dst: usize, src: usize, 去优化: u16) {
    let l_int = f.新标();
    let l_bool = f.新标();
    let l_float = f.新标();
    let l_true = f.新标();
    let l_false = f.新标();
    let l_slow = f.新标();
    let l_store = f.新标();
    let l_end = f.新标();
    let 基 = (src as i32) * 24;
    f.取8(RAX, RBP, -8);
    f.取32(R10, RAX, 偏_值槽);
    f.取32(RAX, R10, 基);
    f.cmp_rax_imm8(0);
    f.jz(l_int);
    f.cmp_rax_imm8(2);
    f.jz(l_bool);
    f.cmp_rax_imm8(3);
    f.jz(l_false);
    f.cmp_rax_imm8(1);
    f.jz(l_float);
    f.jmp(l_slow);
    f.打标(l_int);
    f.取32(RAX, R10, 基 + 8);
    f.取32(R11, R10, 基 + 16);
    f.or_rr(RAX, R11);
    f.jnz(l_true);
    f.jmp(l_false);
    f.打标(l_bool);
    f.取32(RAX, R10, 基 + 8);
    f.test_rr(RAX);
    f.jnz(l_true);
    f.jmp(l_false);
    f.打标(l_float);
    f.取32(RAX, R10, 基 + 8);
    f.shl_rax_1();
    f.jnz(l_true);
    f.jmp(l_false);
    f.打标(l_true);
    f.mov_ri32(RAX, 1);
    f.jmp(l_store);
    f.打标(l_false);
    f.mov_ri32(RAX, 0);
    f.jmp(l_store);
    f.打标(l_slow);
    调助手(f, H_真值, &[dst as i64, src as i64], 去优化);
    f.jmp(l_end);
    f.打标(l_store);
    f.取8(R11, RBP, -8);
    f.取32(R11, R11, 偏_标志);
    f.存32(R11, (dst as i32) * 8, RAX);
    f.打标(l_end);
}

/// 内联 `比较`：整数对整数在机器码里按 i128 有符号比较（hi 有符号、lo 无符号），
/// 结果写布尔槽；其它类型/比较码走助手 `t1_比较`。
fn 发比较(f: &mut 发, op: i64, dst: usize, lhs: usize, rhs: usize, 去优化: u16) {
    let l_true = f.新标();
    let l_false = f.新标();
    let l_slow = f.新标();
    let l_store = f.新标();
    let l_end = f.新标();
    let 左 = (lhs as i32) * 24;
    let 右 = (rhs as i32) * 24;
    f.取8(RAX, RBP, -8);
    f.取32(R10, RAX, 偏_值槽);
    f.取32(RAX, R10, 左);
    f.cmp_rax_imm8(0);
    f.jnz(l_slow);
    f.取32(RAX, R10, 右);
    f.cmp_rax_imm8(0);
    f.jnz(l_slow);
    f.取32(RAX, R10, 左 + 16);
    f.取32(R11, R10, 右 + 16);
    f.cmp_rr(RAX, R11);
    match op {
        0 => {
            f.jcc(0x85, l_false);
            f.取32(RAX, R10, 左 + 8);
            f.取32(R11, R10, 右 + 8);
            f.cmp_rr(RAX, R11);
            f.jz(l_true);
            f.jmp(l_false);
        }
        1 => {
            f.jcc(0x85, l_true);
            f.取32(RAX, R10, 左 + 8);
            f.取32(R11, R10, 右 + 8);
            f.cmp_rr(RAX, R11);
            f.jnz(l_true);
            f.jmp(l_false);
        }
        2 => {
            f.jcc(0x8C, l_true); // jl
            f.jcc(0x8F, l_false); // jg
            f.取32(RAX, R10, 左 + 8);
            f.取32(R11, R10, 右 + 8);
            f.cmp_rr(RAX, R11);
            f.jcc(0x82, l_true); // jb
            f.jmp(l_false);
        }
        3 => {
            f.jcc(0x8F, l_true);
            f.jcc(0x8C, l_false);
            f.取32(RAX, R10, 左 + 8);
            f.取32(R11, R10, 右 + 8);
            f.cmp_rr(RAX, R11);
            f.jcc(0x87, l_true); // ja
            f.jmp(l_false);
        }
        4 => {
            f.jcc(0x8C, l_true);
            f.jcc(0x8F, l_false);
            f.取32(RAX, R10, 左 + 8);
            f.取32(R11, R10, 右 + 8);
            f.cmp_rr(RAX, R11);
            f.jcc(0x86, l_true); // jbe
            f.jmp(l_false);
        }
        5 => {
            f.jcc(0x8F, l_true);
            f.jcc(0x8C, l_false);
            f.取32(RAX, R10, 左 + 8);
            f.取32(R11, R10, 右 + 8);
            f.cmp_rr(RAX, R11);
            f.jcc(0x83, l_true); // jae
            f.jmp(l_false);
        }
        _ => {
            f.取8(RAX, RBP, -8);
            f.取32(R10, RAX, 偏_值槽);
            f.取32(RAX, R10, 左);
            f.cmp_rax_imm8(0);
            f.jnz(l_slow);
            f.取32(RAX, R10, 右);
            f.cmp_rax_imm8(0);
            f.jnz(l_slow);
            f.jmp(l_slow);
        }
    }
    f.打标(l_true);
    f.mov_ri32(RAX, 1);
    f.jmp(l_store);
    f.打标(l_false);
    f.mov_ri32(RAX, 0);
    f.jmp(l_store);
    f.打标(l_slow);
    调助手(f, H_比较,
           &[打包(op, dst as u32), lhs as i64, rhs as i64], 去优化);
    f.jmp(l_end);
    f.打标(l_store);
    f.取8(R11, RBP, -8);
    f.取32(R10, R11, 偏_值槽);
    f.mov_ri32(R11, 2);
    f.存32(R10, (dst as i32) * 24, R11);
    f.存32(R10, (dst as i32) * 24 + 8, RAX);
    f.mov_ri32(RAX, 0);
    f.存32(R10, (dst as i32) * 24 + 16, RAX);
    f.打标(l_end);
}

fn 标号(块号: usize, 块数: usize) -> Result<u16, String> {
    if 块号 >= 块数 {
        return Err(format!("跳转目标块 {块号} 越界（共 {块数} 块）"));
    }
    u16::try_from(块号).map_err(|_| "块号超出 u16".to_string())
}

fn 打包(op: i64, dst: u32) -> i64 {
    ((dst as i64) << 8) | (op & 0xFF)
}

/// 编译一个已提升并验证过的 IR 函数为**字节**（不申请可执行内存；AOT 编码用）。
pub(crate) fn 编译字节(
    ir: &irt::函数,
    _module: &Module,
    param_local: &[i64],
) -> Result<编译产物, String> {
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
    let n_locals = ir.局部槽数;

    let 成功标 = 块数 as u16;
    let 去优化标 = (块数 + 1) as u16;
    let mut f = 发::new(块数 + 2);
    序言(&mut f);
    for b in &ir.块 {
        let 本标 = 标号(b.id, 块数)?;
        f.打标(本标);
        for ins in &b.指令 {
            match &ins.操作 {
                irt::操作::常量(_) => {}
                irt::操作::读槽(a) => {
                    发读槽(&mut f, *a, ins.定义[0].号 as usize, 去优化标);
                }
                irt::操作::写槽(a) => {
                    发写槽(&mut f, *a, ins.使用[0].号 as usize);
                }
                irt::操作::读全局(a) => {
                    调助手(&mut f, H_读全局, &[ins.定义[0].号 as i64, *a], 去优化标);
                }
                irt::操作::二元(op) => {
                    调助手(&mut f, H_二元,
                           &[打包(*op, ins.定义[0].号), ins.使用[0].号 as i64, ins.使用[1].号 as i64],
                           去优化标);
                }
                irt::操作::一元(op) => {
                    调助手(&mut f, H_一元,
                           &[打包(*op, ins.定义[0].号), ins.使用[0].号 as i64],
                           去优化标);
                }
                irt::操作::比较(op) => {
                    if (0..=5).contains(op) {
                        发比较(&mut f, *op, ins.定义[0].号 as usize, ins.使用[0].号 as usize,
                              ins.使用[1].号 as usize, 去优化标);
                    } else {
                        调助手(&mut f, H_比较,
                               &[打包(*op, ins.定义[0].号), ins.使用[0].号 as i64, ins.使用[1].号 as i64],
                               去优化标);
                    }
                }
                irt::操作::真值 => {
                    发真值(&mut f, ins.定义[0].号 as usize, ins.使用[0].号 as usize, 去优化标);
                }
                irt::操作::进入循环块(_, _) | irt::操作::退出块 => {}
                _ => unreachable!("检查阶段已拒绝"),
            }
        }
        match &b.终结 {
            irt::终结::跳(t) => {
                let 标 = 标号(*t, 块数)?;
                f.jmp(标);
            }
            irt::终结::条件跳 { 条件, 真, 假 } => {
                let 真标 = 标号(*真, 块数)?;
                let 假标 = 标号(*假, 块数)?;
                发条件(&mut f, 条件.号, 真标, 假标);
            }
            irt::终结::返回(Some(v)) => {
                调助手(&mut f, H_返回, &[v.号 as i64], 去优化标);
                f.jmp(成功标);
            }
            irt::终结::返回(None) => {
                调助手(&mut f, H_返回, &[-1], 去优化标);
                f.jmp(成功标);
            }
            _ => unreachable!("检查阶段已拒绝"),
        }
    }
    f.打标(成功标);
    尾声(&mut f, 0);
    f.打标(去优化标);
    尾声(&mut f, 1);
    // 安全点：每个基本块入口的偏移（收尾只改跳转占位，不改长度，此刻偏移即最终值）
    let mut 栈映射们: Vec<(u32, u32)> = Vec::with_capacity(ir.块.len());
    for b in &ir.块 {
        let 偏 = f.标.get(b.id).and_then(|x| *x).ok_or_else(|| "块入口没有标号".to_string())?;
        let 偏32 = u32::try_from(偏).map_err(|_| "机器码超过 4GB".to_string())?;
        let 状态id = u32::try_from(b.源pc).map_err(|_| "源 PC 超过 u32".to_string())?;
        栈映射们.push((偏32, 状态id));
    }
    let 码 = f.收尾().ok_or_else(|| "跳转补丁越界".to_string())?;
    if 码.is_empty() {
        return Err("编译产出 0 字节".to_string());
    }
    let 元数据 = 函数元数据 {
        n_vals,
        n_locals,
        n_flags: n_vals,
        param_count: ir.参数数,
        param_local: param_local.to_vec(),
        consts_init,
    };
    Ok(编译产物 { 码, 元数据, 栈映射们 })
}

/// 编译一个已提升并验证过的 IR 函数（JIT：自带可执行内存）。
pub fn 编译(ir: &irt::函数, module: &Module, param_local: &[i64]) -> Result<已编函数, String> {
    let 产物 = 编译字节(ir, module, param_local)?;
    let 块 = 申请(产物.码.len()).ok_or_else(|| "申请可执行内存失败".to_string())?;
    unsafe {
        std::ptr::copy_nonoverlapping(产物.码.as_ptr(), 块.地, 产物.码.len());
    }
    let 入口: extern "C" fn(*mut 上下文) -> i64 = unsafe { std::mem::transmute(块.地) };
    let mut cf = 已编函数::外来(入口, 产物.元数据, 产物.码.len());
    cf._块 = Some(块);
    Ok(cf)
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

pub fn 平台支持() -> bool {
    true
}

pub fn 新上下文() -> 上下文 {
    上下文::default()
}
