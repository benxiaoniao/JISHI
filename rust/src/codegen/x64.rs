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

// ===========================================================================
// M356：Tier 2 数值特化后端（x64）
// ===========================================================================

use super::num::{形, 强制模式, 常量值, 数值终结, 数值指令, 数值计划};

// 额外寄存器（callee-saved；基址寄存器避开 r12：modrm r/m=4 要 SIB）
const RCX: u8 = 1;
const RDX: u8 = 2;
const RBX: u8 = 3;
const R13_: u8 = 13; // raw_vals
const R14_: u8 = 14; // raw_locals
const R15_: u8 = 15; // local_set

fn 置信编号(守卫基: u32, 守卫: u32) -> u32 {
    守卫基 + 守卫 + 1
}

impl 发 {
    fn mov_ri64(&mut self, d: u8, v: u64) {
        self.rex(true, false, false, d >= 8);
        self.b(0xB8 | (d & 7));
        self.码.extend_from_slice(&v.to_le_bytes());
    }
    fn push_r(&mut self, r: u8) {
        if r >= 8 { self.b(0x41); }
        self.b(0x50 | (r & 7));
    }
    fn pop_r(&mut self, r: u8) {
        if r >= 8 { self.b(0x41); }
        self.b(0x58 | (r & 7));
    }
    fn add_rr(&mut self, d: u8, s: u8) {
        self.rex(true, s >= 8, false, d >= 8);
        self.b(0x01);
        self.modrm(0b11, s, d);
    }
    fn sub_rr(&mut self, d: u8, s: u8) {
        self.rex(true, s >= 8, false, d >= 8);
        self.b(0x29);
        self.modrm(0b11, s, d);
    }
    fn xor_rr(&mut self, d: u8, s: u8) {
        self.rex(true, s >= 8, false, d >= 8);
        self.b(0x31);
        self.modrm(0b11, s, d);
    }
    fn xor_imm8(&mut self, d: u8, v: u8) {
        self.rex(true, false, false, d >= 8);
        self.b(0x83);
        self.modrm(0b11, 6, d);
        self.b(v);
    }
    fn imul_rr(&mut self, d: u8, s: u8) {
        self.rex(true, d >= 8, false, s >= 8);
        self.b(0x0F);
        self.b(0xAF);
        self.modrm(0b11, d, s);
    }
    fn neg_r(&mut self, d: u8) {
        self.rex(true, false, false, d >= 8);
        self.b(0xF7);
        self.modrm(0b11, 3, d);
    }
    fn cqo(&mut self) {
        self.b(0x48);
        self.b(0x99);
    }
    fn idiv_r(&mut self, r: u8) {
        self.rex(true, false, false, r >= 8);
        self.b(0xF7);
        self.modrm(0b11, 7, r);
    }
    fn test_rr2(&mut self, a: u8, b: u8) {
        self.rex(true, b >= 8, false, a >= 8);
        self.b(0x85);
        self.modrm(0b11, b, a);
    }
    fn sar_imm(&mut self, d: u8, imm: u8) {
        self.rex(true, false, false, d >= 8);
        self.b(0xC1);
        self.modrm(0b11, 7, d);
        self.b(imm);
    }
    fn sete_al(&mut self, cc: u8) {
        self.b(0x0F);
        self.b(0x90 | (cc & 0xF));
        self.b(0xC0);
    }
    fn movzx_eax_al(&mut self) {
        self.b(0x0F);
        self.b(0xB6);
        self.b(0xC0);
    }
    fn add_rsp(&mut self, imm: u8) {
        self.b(0x48);
        self.b(0x83);
        self.b(0xC4);
        self.b(imm);
    }
    fn movq_xmm_r(&mut self, xmm: u8, r: u8) {
        self.b(0x66);
        self.rex(true, xmm >= 8, false, r >= 8);
        self.b(0x0F);
        self.b(0x6E);
        self.modrm(0b11, xmm & 7, r);
    }
    fn movq_r_xmm(&mut self, r: u8, xmm: u8) {
        self.b(0x66);
        self.rex(true, xmm >= 8, false, r >= 8);
        self.b(0x0F);
        self.b(0x7E);
        self.modrm(0b11, xmm & 7, r);
    }
    fn cvtsi2sd(&mut self, xmm: u8, r: u8) {
        self.b(0xF2);
        self.rex(true, xmm >= 8, false, r >= 8);
        self.b(0x0F);
        self.b(0x2A);
        self.modrm(0b11, xmm & 7, r);
    }
    fn sd_arith(&mut self, op: u8, d: u8, s: u8) {
        // op: 0x58 add, 0x5C sub, 0x59 mul, 0x5E div
        self.b(0xF2);
        if d >= 8 || s >= 8 {
            self.rex(false, d >= 8, false, s >= 8);
        }
        self.b(0x0F);
        self.b(op);
        self.modrm(0b11, d & 7, s & 7);
    }
    fn ucomisd(&mut self, a: u8, b_: u8) {
        self.b(0x66);
        if a >= 8 || b_ >= 8 {
            self.rex(false, a >= 8, false, b_ >= 8);
        }
        self.b(0x0F);
        self.b(0x2E);
        self.modrm(0b11, a & 7, b_ & 7);
    }
}

/// 条件跳码（0F 8x 的第二字节）。
fn 条件码台(op: i64) -> u8 {
    match op {
        0 => 0x84, // je
        1 => 0x85, // jne
        2 => 0x8C, // jl
        3 => 0x8F, // jg
        4 => 0x8E, // jle
        5 => 0x8D, // jge
        _ => 0x84,
    }
}
fn 置位码台(op: i64) -> u8 {
    match op {
        0 => 0x94,
        1 => 0x95,
        2 => 0x9C,
        3 => 0x9F,
        4 => 0x9E,
        5 => 0x9D,
        _ => 0x94,
    }
}

/// 守卫失败：把守卫号写进 `ctx.last_guard` 并跳到去优化标。
fn 发守卫失败(f: &mut 发, gid: u32, 去优化: u16) {
    f.mov_ri32(RAX, gid as i32);
    f.存32(RBX, 偏_末守卫 as i32, RAX);
    f.jmp(去优化);
}

/// 条件满足（`pass_op` 条件跳）则过；否则失败段。
fn 发守卫跳(f: &mut 发, pass_op: u8, gid: u32, 去优化: u16) {
    let 过 = f.新标();
    f.jcc(pass_op, 过);
    发守卫失败(f, gid, 去优化);
    f.打标(过);
}

/// 强制去优化注入（仅当环境变量开着时编译进来）：位图首次到达 → 去优化一次。
fn 发强制检查(f: &mut 发, 强迫: 强制模式, gid: u32, 状态: u32, 去优化: u16) {
    let 要 = match 强迫 {
        强制模式::无 => return,
        强制模式::全部 => true,
        强制模式::指定(s) => s == 状态,
    };
    if !要 {
        return;
    }
    let idx = (gid as u64).saturating_sub(1);
    let word = (idx / 64) as i32;
    let bit = idx % 64;
    let 过 = f.新标();
    f.取32(RDX, RBX, 偏_强制集 as i32);
    f.取32(RAX, RDX, word * 8);
    f.mov_ri64(R10, 1u64 << bit);
    f.test_rr2(RAX, R10);
    f.jnz(过);
    f.or_rr(RAX, R10);
    f.存32(RDX, word * 8, RAX);
    发守卫失败(f, gid, 去优化);
    f.打标(过);
}

fn 发数值字节(计划: &数值计划, 守卫基: u32, 强迫: 强制模式) -> Result<Vec<u8>, String> {
    let 块数 = 计划.块.len();
    let 成功标 = 块数 as u16;
    let 去优化标 = (块数 + 1) as u16;
    let mut f = 发::new(块数 + 2);
    let 尾声标 = f.新标();

    // ---- 序言 ----
    f.b(0x55); // push rbp
    f.b(0x48); f.b(0x89); f.b(0xE5); // mov rbp, rsp
    f.push_r(RBX);
    f.push_r(R13_);
    f.push_r(R14_);
    f.push_r(R15_);
    f.b(0x48); f.b(0x83); f.b(0xEC); f.b(48); // sub rsp, 48
    f.mov_rr(RBX, 参1); // rbx = ctx
    f.取32(R13_, RBX, 偏_数值值 as i32);
    f.取32(R14_, RBX, 偏_数值局部 as i32);
    f.取32(R15_, RBX, 偏_已赋值 as i32); // r15 = local_set

    // ---- 入参守卫 + 装数值局部槽 ----
    for (i, &(slot, 形, 状态)) in 计划.参数.iter().enumerate() {
        let gid = 置信编号(守卫基, i as u32);
        发强制检查(&mut f, 强迫, gid, 状态, 去优化标);
        f.取32(R10, RBX, 偏_局部 as i32); // 槽值 locals
        let 基 = slot as i32 * 24;
        match 形 {
            形::整 => {
                f.取32(RAX, R10, 基);
                f.cmp_rax_imm8(0);
                发守卫跳(&mut f, 0x84, gid, 去优化标); // je pass
                f.取32(RAX, R10, 基 + 8);
                f.取32(R11, R10, 基 + 16);
                f.mov_rr(RDX, RAX);
                f.sar_imm(RDX, 63);
                f.cmp_rr(R11, RDX);
                发守卫跳(&mut f, 0x84, gid, 去优化标); // je pass
                f.存32(R14_, slot as i32 * 8, RAX);
            }
            形::浮 => {
                f.取32(RAX, R10, 基);
                f.cmp_rax_imm8(1);
                发守卫跳(&mut f, 0x84, gid, 去优化标);
                f.取32(RAX, R10, 基 + 8);
                f.存32(R14_, slot as i32 * 8, RAX);
            }
            形::布尔 => {
                f.取32(RAX, R10, 基);
                f.cmp_rax_imm8(2);
                发守卫跳(&mut f, 0x84, gid, 去优化标);
                f.取32(RAX, R10, 基 + 8);
                f.cmp_rax_imm8(1);
                发守卫跳(&mut f, 0x8E, gid, 去优化标); // jle pass（a≤1）
                f.存32(R14_, slot as i32 * 8, RAX);
            }
        }
    }

    // ---- 常量入口预装 ----
    for &(dst, v) in &计划.常量们 {
        let bits = match v {
            常量值::整(x) => x as u64,
            常量值::浮(bits) => bits,
            常量值::布尔(b) => if b { 1 } else { 0 },
        };
        f.mov_ri64(RAX, bits);
        f.存32(R13_, dst as i32 * 8, RAX);
    }

    // ---- 基本块 ----
    for b in &计划.块 {
        let 本标 = u16::try_from(b.id).map_err(|_| "块号超出 u16".to_string())?;
        f.打标(本标);
        for ins in &b.指令 {
            match ins {
                数值指令::读槽 { slot, dst, 形: _, 状态, 守卫 } => {
                    if let Some(g) = 守卫 {
                        let gid = 置信编号(守卫基, *g);
                        发强制检查(&mut f, 强迫, gid, *状态, 去优化标);
                        f.读字节(RAX, R15_, *slot as i32);
                        f.test_rr(RAX);
                        发守卫跳(&mut f, 0x85, gid, 去优化标); // jne pass
                    }
                    f.取32(RAX, R14_, *slot as i32 * 8);
                    f.存32(R13_, *dst as i32 * 8, RAX);
                }
                数值指令::写槽 { slot, src } => {
                    f.取32(RAX, R13_, *src as i32 * 8);
                    f.存32(R14_, *slot as i32 * 8, RAX);
                    f.存字节立即(R15_, *slot as i32, 1);
                }
                数值指令::二元 {
                    op, 左, 右, 左形, 右形, 结果形, dst, 状态, 守卫,
                } => {
                    if let Some(g) = 守卫 {
                        let gid = 置信编号(守卫基, *g);
                        发强制检查(&mut f, 强迫, gid, *状态, 去优化标);
                    }
                    let gid = 守卫.map(|g| 置信编号(守卫基, g)).unwrap_or(0);
                    f.取32(RAX, R13_, *左 as i32 * 8);
                    f.取32(RCX, R13_, *右 as i32 * 8);
                    match *op {
                        0 | 1 | 2 if *左形 == 形::整 && *右形 == 形::整 => {
                            match *op {
                                0 => f.add_rr(RAX, RCX),
                                1 => f.sub_rr(RAX, RCX),
                                _ => f.imul_rr(RAX, RCX),
                            }
                            发守卫跳(&mut f, 0x81, gid, 去优化标); // jno pass
                            f.存32(R13_, *dst as i32 * 8, RAX);
                        }
                        3 => {
                            if *左形 == 形::整 && *右形 == 形::整 {
                                f.test_rr(RCX);
                                发守卫跳(&mut f, 0x85, gid, 去优化标); // jnz pass
                                f.cvtsi2sd(0, RAX);
                                f.cvtsi2sd(1, RCX);
                            } else {
                                if *左形 == 形::整 { f.cvtsi2sd(0, RAX); } else { f.movq_xmm_r(0, RAX); }
                                if *右形 == 形::整 { f.cvtsi2sd(1, RCX); } else { f.movq_xmm_r(1, RCX); }
                                f.movq_r_xmm(R10, 1);
                                f.add_rr(R10, R10);
                                f.test_rr(R10);
                                发守卫跳(&mut f, 0x85, gid, 去优化标);
                            }
                            f.sd_arith(0x5E, 0, 1);
                            f.movq_r_xmm(RAX, 0);
                            f.存32(R13_, *dst as i32 * 8, RAX);
                        }
                        4 | 5 if *左形 == 形::整 && *右形 == 形::整 => {
                            let 过1 = f.新标();
                            f.test_rr(RCX);
                            f.jnz(过1);
                            发守卫失败(&mut f, gid, 去优化标);
                            f.打标(过1);
                            let 过2 = f.新标();
                            f.mov_ri64(R11, u64::MAX); // -1
                            f.cmp_rr(RCX, R11);
                            f.jnz(过2);
                            f.mov_ri64(R11, (i64::MIN) as u64);
                            f.cmp_rr(RAX, R11);
                            f.jnz(过2);
                            发守卫失败(&mut f, gid, 去优化标);
                            f.打标(过2);
                            f.cqo();
                            f.idiv_r(RCX);
                            if *op == 4 {
                                let 过3 = f.新标();
                                f.test_rr(RDX);
                                f.jz(过3);
                                f.mov_rr(R11, RDX);
                                f.xor_rr(R11, RCX);
                                f.test_rr(R11);
                                f.jcc(0x89, 过3); // jns
                                f.mov_ri64(R11, 1);
                                f.sub_rr(RAX, R11);
                                f.打标(过3);
                                f.存32(R13_, *dst as i32 * 8, RAX);
                            } else {
                                let 过3 = f.新标();
                                f.test_rr(RDX);
                                f.jz(过3);
                                f.mov_rr(R11, RDX);
                                f.xor_rr(R11, RCX);
                                f.test_rr(R11);
                                f.jcc(0x89, 过3);
                                f.add_rr(RDX, RCX);
                                f.打标(过3);
                                f.存32(R13_, *dst as i32 * 8, RDX);
                            }
                        }
                        0 | 1 | 2 => {
                            // 浮点/混合加法族
                            let 转 = |f: &mut 发, f形: 形, 源: u8, 目的: u8| {
                                if f形 == 形::整 {
                                    f.cvtsi2sd(目的, 源);
                                } else {
                                    f.movq_xmm_r(目的, 源);
                                }
                            };
                            转(&mut f, *左形, RAX, 0);
                            转(&mut f, *右形, RCX, 1);
                            let code = match *op { 0 => 0x58, 1 => 0x5C, _ => 0x59 };
                            f.sd_arith(code, 0, 1);
                            f.movq_r_xmm(RAX, 0);
                            f.存32(R13_, *dst as i32 * 8, RAX);
                        }
                        _ => return Err("二元特化码不在支持范围".to_string()),
                    }
                    let _ = 结果形;
                }
                数值指令::一元 { op, 源, 源形, 结果形, dst, 状态, 守卫 } => {
                    if let Some(g) = 守卫 {
                        let gid = 置信编号(守卫基, *g);
                        发强制检查(&mut f, 强迫, gid, *状态, 去优化标);
                    }
                    let gid = 守卫.map(|g| 置信编号(守卫基, g)).unwrap_or(0);
                    f.取32(RAX, R13_, *源 as i32 * 8);
                    if *op == 0 {
                        if *源形 == 形::整 {
                            f.neg_r(RAX);
                            发守卫跳(&mut f, 0x81, gid, 去优化标); // jno
                        } else {
                            f.mov_ri64(R11, 0x8000_0000_0000_0000);
                            f.xor_rr(RAX, R11);
                        }
                        f.存32(R13_, *dst as i32 * 8, RAX);
                    } else {
                        match *源形 {
                            形::布尔 => {
                                f.xor_imm8(RAX, 1);
                            }
                            形::整 => {
                                f.cmp_rax_imm8(0);
                                f.sete_al(0x94);
                                f.movzx_eax_al();
                            }
                            形::浮 => {
                                f.add_rr(RAX, RAX);
                                f.cmp_rax_imm8(0);
                                f.sete_al(0x94);
                                f.movzx_eax_al();
                            }
                        }
                        f.存32(R13_, *dst as i32 * 8, RAX);
                    }
                    let _ = 结果形;
                }
                数值指令::比较 { op, 左, 右, 左形, 右形, dst, 状态: _ } => {
                    f.取32(RAX, R13_, *左 as i32 * 8);
                    f.取32(RCX, R13_, *右 as i32 * 8);
                    if *左形 == 形::整 && *右形 == 形::整 {
                        f.cmp_rr(RAX, RCX);
                        f.sete_al(置位码台(*op));
                        f.movzx_eax_al();
                        f.存32(R13_, *dst as i32 * 8, RAX);
                    } else {
                        if *左形 == 形::整 { f.cvtsi2sd(0, RAX); } else { f.movq_xmm_r(0, RAX); }
                        if *右形 == 形::整 { f.cvtsi2sd(1, RCX); } else { f.movq_xmm_r(1, RCX); }
                        f.ucomisd(0, 1);
                        let 真 = f.新标();
                        let 假 = f.新标();
                        let 汇 = f.新标();
                        match *op {
                            0 => {
                                f.jcc(0x8A, 假); // jp
                                f.jcc(0x85, 假); // jne
                                f.jmp(真);
                            }
                            1 => {
                                f.jcc(0x8A, 真);
                                f.jcc(0x85, 真);
                                f.jmp(假);
                            }
                            2 => {
                                f.jcc(0x8A, 假);
                                f.jcc(0x82, 真); // jb
                                f.jmp(假);
                            }
                            3 => {
                                f.jcc(0x8A, 假);
                                f.jcc(0x87, 真); // ja
                                f.jmp(假);
                            }
                            4 => {
                                f.jcc(0x8A, 假);
                                f.jcc(0x86, 真); // jbe
                                f.jmp(假);
                            }
                            _ => {
                                f.jcc(0x8A, 假);
                                f.jcc(0x83, 真); // jae
                                f.jmp(假);
                            }
                        }
                        f.打标(真);
                        f.mov_ri32(RAX, 1);
                        f.jmp(汇);
                        f.打标(假);
                        f.mov_ri32(RAX, 0);
                        f.打标(汇);
                        f.存32(R13_, *dst as i32 * 8, RAX);
                    }
                }
                数值指令::真值 { 源, 源形, dst } => {
                    f.取32(RAX, R13_, *源 as i32 * 8);
                    match *源形 {
                        形::布尔 => {}
                        形::整 => {
                            f.test_rr(RAX);
                            f.sete_al(0x95); // setne
                            f.movzx_eax_al();
                        }
                        形::浮 => {
                            f.add_rr(RAX, RAX);
                            f.test_rr(RAX);
                            f.sete_al(0x95);
                            f.movzx_eax_al();
                        }
                    }
                    f.存32(R13_, *dst as i32 * 8, RAX);
                }
            }
        }
        match &b.终结 {
            数值终结::跳(t) => {
                let 标 = u16::try_from(*t).map_err(|_| "块号超出 u16".to_string())?;
                f.jmp(标);
            }
            数值终结::条件跳 { 值, 形, 真, 假 } => {
                let 真标 = u16::try_from(*真).map_err(|_| "块号超出 u16".to_string())?;
                let 假标 = u16::try_from(*假).map_err(|_| "块号超出 u16".to_string())?;
                f.取32(RAX, R13_, *值 as i32 * 8);
                if *形 == 形::浮 {
                    f.add_rr(RAX, RAX);
                }
                f.test_rr(RAX);
                f.jnz(真标);
                f.jmp(假标);
            }
            数值终结::条件跳比较 { op, 左, 右, 左形, 右形, 真, 假 } => {
                let 真标 = u16::try_from(*真).map_err(|_| "块号超出 u16".to_string())?;
                let 假标 = u16::try_from(*假).map_err(|_| "块号超出 u16".to_string())?;
                f.取32(RAX, R13_, *左 as i32 * 8);
                f.取32(RCX, R13_, *右 as i32 * 8);
                if *左形 == 形::整 && *右形 == 形::整 {
                    f.cmp_rr(RAX, RCX);
                    f.jcc(条件码台(*op), 真标);
                    f.jmp(假标);
                } else {
                    if *左形 == 形::整 { f.cvtsi2sd(0, RAX); } else { f.movq_xmm_r(0, RAX); }
                    if *右形 == 形::整 { f.cvtsi2sd(1, RCX); } else { f.movq_xmm_r(1, RCX); }
                    f.ucomisd(0, 1);
                    match *op {
                        0 => {
                            f.jcc(0x8A, 假标);
                            f.jcc(0x85, 假标);
                            f.jmp(真标);
                        }
                        1 => {
                            f.jcc(0x8A, 真标);
                            f.jcc(0x85, 真标);
                            f.jmp(假标);
                        }
                        2 => {
                            f.jcc(0x8A, 假标);
                            f.jcc(0x82, 真标);
                            f.jmp(假标);
                        }
                        3 => {
                            f.jcc(0x8A, 假标);
                            f.jcc(0x87, 真标);
                            f.jmp(假标);
                        }
                        4 => {
                            f.jcc(0x8A, 假标);
                            f.jcc(0x86, 真标);
                            f.jmp(假标);
                        }
                        _ => {
                            f.jcc(0x8A, 假标);
                            f.jcc(0x83, 真标);
                            f.jmp(假标);
                        }
                    }
                }
            }
            数值终结::返回 { 值, 形 } => {
                // 调 ctx.handlers[0] = t2_返回数值(ctx, raw, kind)
                f.取32(参2, R13_, *值 as i32 * 8);
                let kind = match 形 {
                    形::整 => 0,
                    形::浮 => 1,
                    形::布尔 => 2,
                };
                f.mov_ri32(参3, kind);
                f.取32(R11, RBX, 偏_助手表 as i32);
                f.mov_rr(参1, RBX);
                f.call_r(R11);
                f.test_rr(RAX);
                f.jnz(去优化标);
                f.jmp(成功标);
            }
        }
    }

    // ---- 尾声 ----
    f.打标(成功标);
    f.mov_ri32(RAX, 0);
    f.jmp(尾声标);
    f.打标(去优化标);
    f.mov_ri32(RAX, 1);
    f.打标(尾声标);
    f.add_rsp(48);
    f.pop_r(R15_);
    f.pop_r(R14_);
    f.pop_r(R13_);
    f.pop_r(RBX);
    f.pop_r(5); // rbp
    f.b(0xC3);  // ret
    f.收尾().ok_or_else(|| "跳转补丁越界".to_string())
}

/// 编译 Tier 2 数值特化字节（x64）。
pub(crate) fn 编译数值字节(
    计划: &数值计划,
    守卫基: u32,
    强迫: 强制模式,
) -> Result<Vec<u8>, String> {
    发数值字节(计划, 守卫基, 强迫)
}
