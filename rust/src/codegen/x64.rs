//! x86-64 Tier 1 后端（M353）：IR → x86-64 机器码。
//!
//! 约定（`docs/执行架构.md` §5.2 ABI v1）：编译函数入口 `extern "C" fn(ctx)->i64`，
//! 0 = 正常返回（结果在 `ctx.result`），1 = 去优化（交回 Tier 0）。助手函数只通过
//! `ctx.handlers[op]`（`ExecCtx.handlers` 表同构）调用；本文件不把 Rust 地址写进
//! 任何持久化产物（AOT 站改用表下标）。
//!
//! 层的分工（M353 基线）：
//! * 机器码直发简单 op：`读槽` / `写槽` 做 24 字节槽值拷贝 + 已赋值位检查；
//!   `常量` 在函数入口一次性装进 SSA 槽（循环里零成本）；跳转/条件真值/返回由
//!   机器码控制流完成。
//! * 其余语义 op 调运行时助手（`二元`/`比较`/`一元`/`真值`/`读全局`/`返回`），
//!   助手与解释器共用 `binop`/`compare`/`unary_neg`/`truthy` 同一份实现。
//! * 共享运行时（槽值 / 上下文 / 助手 / 可执行内存）在 `rt.rs`；AArch64 后端在
//!   `arm64.rs`（M355），两边同一套 ABI 与同一个执行入口。

#![allow(dead_code)]

use super::rt::*;
use crate::ir::types as irt;
use crate::Module;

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
    f.取32(R11, RAX, 偏_助手表 as i32 + (助手 as i32) * 8);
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
    f.取32(R10, RAX, 偏_标志 as i32);
    f.取32(R10, R10, (标志位 as i32) * 8);
    f.test_rr(R10);
    f.jz(假);
    f.jmp(真);
}

/// 内联 `读槽`：已赋值位检查（0 → 去优化）→ 24 字节槽拷贝（局部 → SSA）。
fn 发读槽(f: &mut 发, slot: i64, dst: usize, 去优化: u16) {
    let 偏 = slot as i32;
    f.取8(RAX, RBP, -8);
    f.取32(R10, RAX, 偏_已赋值 as i32);
    f.读字节(RAX, R10, 偏);
    f.test_rr(RAX);
    f.jz(去优化);
    f.取8(RAX, RBP, -8);
    f.取32(R10, RAX, 偏_局部 as i32);
    f.取32(R11, RAX, 偏_值槽 as i32);
    for k in 0..3 {
        f.取32(RAX, R10, 偏 * 24 + k * 8);
        f.存32(R11, (dst as i32) * 24 + k * 8, RAX);
    }
}

/// 内联 `写槽`：24 字节槽拷贝（SSA → 局部）+ 置已赋值位。
fn 发写槽(f: &mut 发, slot: i64, src: usize) {
    let 偏 = slot as i32;
    f.取8(RAX, RBP, -8);
    f.取32(R10, RAX, 偏_值槽 as i32);
    f.取32(R11, RAX, 偏_局部 as i32);
    for k in 0..3 {
        f.取32(RAX, R10, (src as i32) * 24 + k * 8);
        f.存32(R11, 偏 * 24 + k * 8, RAX);
    }
    f.取8(RAX, RBP, -8);
    f.取32(R10, RAX, 偏_已赋值 as i32);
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
    f.取32(R10, RAX, 偏_值槽 as i32);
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
    f.取32(R11, R11, 偏_标志 as i32);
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
    f.取32(R10, RAX, 偏_值槽 as i32);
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
            f.取32(R10, RAX, 偏_值槽 as i32);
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
    f.取32(R10, R11, 偏_值槽 as i32);
    f.mov_ri32(R11, 2);
    f.存32(R10, (dst as i32) * 24, R11);
    f.存32(R10, (dst as i32) * 24 + 8, RAX);
    f.mov_ri32(RAX, 0);
    f.存32(R10, (dst as i32) * 24 + 16, RAX);
    f.打标(l_end);
}

/// 编译一个已提升并验证过的 IR 函数为**字节**（不申请可执行内存；AOT 编码用）。
pub(crate) fn 编译字节(
    ir: &irt::函数,
    _module: &Module,
    param_local: &[i64],
) -> Result<编译产物, String> {
    let 信息 = 校验子集(ir, param_local)?;
    let 块数 = ir.块.len();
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
        n_vals: 信息.n_vals,
        n_locals: 信息.n_locals,
        n_flags: 信息.n_vals,
        param_count: ir.参数数,
        param_local: param_local.to_vec(),
        consts_init: 信息.consts_init,
    };
    Ok(编译产物 { 码, 元数据, 栈映射们 })
}

/// 编译一个已提升并验证过的 IR 函数（JIT：自带可执行内存）。
pub fn 编译(ir: &irt::函数, module: &Module, param_local: &[i64]) -> Result<已编函数, String> {
    let 产物 = 编译字节(ir, module, param_local)?;
    编译为函数(&产物).ok_or_else(|| "申请可执行内存失败".to_string())
}
