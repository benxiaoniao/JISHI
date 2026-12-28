//! AArch64（ARM64）Tier 1 后端（M355）：IR → AArch64 机器码。
//!
//! 与 `x64.rs` 共用同一套运行时（`rt.rs`）、同一个执行入口 ABI 与同一个基线子集：
//! 机器码只负责直发 `读槽` / `写槽` / 整数比较 / 标量真值 / 分支 / 返回调度，
//! 其余语义 op 一律调 `ctx.handlers[op]`（AAPCS64 调用约定：`x0` 上下文，
//! `x1`–`x3` 参数，返回值 `x0`＝0 正常 / 非 0 去优化）。
//!
//! ## 寄存器与栈帧（AAPCS64）
//!
//! | 寄存器 | 用法 |
//! |---|---|
//! | `x19` | 上下文指针（callee-saved：序言保存、尾声恢复） |
//! | `x0`–`x3` | 调助手时传参（`x0` = ctx，`x1`–`x3` = 最多 3 个整数参数） |
//! | `x9`–`x12` | 指令内草稿（load/store 基址与值、比较高/低位） |
//! | `x15` | 大偏移寻址临时寄存器（保留，不存值） |
//! | `x16` | 助手函数指针（`ldr x16,[x19,#...]; blr x16`） |
//! | `x29`/`x30` | 帧指针 / 返回地址（序言 `stp`，尾声 `ldp`） |
//!
//! 帧：`stp x29,x30,[sp,#-16]!; mov x29,sp; str x19,[sp,#-16]!`（共 32 字节，
//! 始终保持 16 字节对齐；尾声按同样顺序恢复并把 `sp` 还完 —— M184 那个「少还
//! 32 字节」的段错误教训在这里写成固定结构，不再手工算余额）。
//!
//! 机器码里不引用任何 Rust 助手地址常量：助手只经 `ctx.handlers` 表下标获取，
//! 因此同一份字节既能 JIT 直接执行，也能编进 `.jaot`（AOT）。
//!
//! 本地 x86-64 开发机也能编译本模块（`arm64` 不经 `cfg(target_arch)` 门控），
//! 用于编码结构自检；真机执行由 `macos-15`（arm64）CI 闸门覆盖。

#![allow(dead_code)]

use super::rt::*;
use crate::ir::types as irt;
use crate::Module;

// ---------------------------------------------------------------------------
// AArch64 编码常量与构造器（对照 ARMv8-A 手册 / 与 jit/aarch64.rs 同源经验）
// ---------------------------------------------------------------------------

const 条_EQ: u32 = 0b0000;
const 条_NE: u32 = 0b0001;
const 条_HS: u32 = 0b0010; // unsigned >=（CS）
const 条_LO: u32 = 0b0011; // unsigned <（CC）
const 条_HI: u32 = 0b1000; // unsigned >
const 条_LS: u32 = 0b1001; // unsigned <=
const 条_GE: u32 = 0b1010;
const 条_LT: u32 = 0b1011;
const 条_GT: u32 = 0b1100;
const 条_LE: u32 = 0b1101;

fn r3(码: u32, d: u8, n: u8, m: u8) -> u32 {
    码 | ((m as u32) << 16) | ((n as u32) << 5) | d as u32
}

/// `add xd, xn, xm`
fn 加(d: u8, n: u8, m: u8) -> u32 {
    r3(0x8B00_0000, d, n, m)
}
/// `cmp xn, xm`（= `subs xzr, xn, xm`）
fn 比(n: u8, m: u8) -> u32 {
    0xEB00_001F | ((m as u32) << 16) | ((n as u32) << 5)
}
/// `cmp xn, #imm12`
fn 比立即(n: u8, 立即: u32) -> u32 {
    0xF100_001F | ((立即 & 0xFFF) << 10) | ((n as u32) << 5)
}
/// `mov xd, xm`（= `orr xd, xzr, xm`）
fn 搬(d: u8, m: u8) -> u32 {
    0xAA00_03E0 | ((m as u32) << 16) | d as u32
}
/// `b.cond <imm19>`
fn 条件跳(条件: u32, imm19: u32) -> u32 {
    0x5400_0000 | ((imm19 & 0x7FFFF) << 5) | (条件 & 0xF)
}
/// `b <imm26>`
fn 无条件跳(imm26: u32) -> u32 {
    0x1400_0000 | (imm26 & 0x03FF_FFFF)
}
/// `cbz xn, <imm19>`
fn 零跳(n: u8, imm19: u32) -> u32 {
    0xB400_0000 | ((imm19 & 0x7FFFF) << 5) | n as u32
}
/// `cbnz xn, <imm19>`
fn 非零跳(n: u8, imm19: u32) -> u32 {
    0xB500_0000 | ((imm19 & 0x7FFFF) << 5) | n as u32
}
/// `blr xn`
fn 按寄调(n: u8) -> u32 {
    0xD63F_0000 | ((n as u32) << 5)
}

/// 把一个 64 位立即数装进寄存器：`movz` + 仅对非零 16 位块发 `movk`。
///
/// 小常数（槽号 / 标签 / 运算码打包）只发一条 `movz`；负数（如返回空用的 `-1`）
/// 按位模式装 4 条。
fn 装数(出: &mut Vec<u32>, d: u8, v: i64) {
    let u = v as u64;
    出.push(0xD280_0000 | (((u & 0xFFFF) as u32) << 5) | d as u32);
    for i in 1..4u32 {
        let 块 = ((u >> (16 * i)) & 0xFFFF) as u32;
        if 块 != 0 {
            出.push(0xF280_0000 | (i << 21) | (块 << 5) | d as u32);
        }
    }
}

// ---------------------------------------------------------------------------
// 发射器
// ---------------------------------------------------------------------------

#[derive(Clone, Copy, PartialEq, Eq)]
enum 类 {
    /// `b`：imm26，单位为指令（±128MB）
    近,
    /// `b.cond` / `cbz` / `cbnz`：imm19，单位为指令（±1MB）
    条件,
}

struct 发 {
    字: Vec<u32>,
    补: Vec<(usize, u16, 类)>,
    标: Vec<Option<usize>>,
}

impl 发 {
    fn new(标数: usize) -> Self {
        发 { 字: Vec::with_capacity(256), 补: Vec::new(), 标: vec![None; 标数] }
    }
    fn 新标(&mut self) -> u16 {
        let id = self.标.len() as u16;
        self.标.push(None);
        id
    }
    fn 打标(&mut self, 标: u16) {
        if let Some(s) = self.标.get_mut(标 as usize) {
            *s = Some(self.字.len());
        }
    }
    fn 跳(&mut self, 码: u32, 标: u16, 类: 类) {
        self.补.push((self.字.len(), 标, 类));
        self.字.push(码);
    }
    fn 收尾(self) -> Option<Vec<u8>> {
        let mut 字 = self.字;
        for (位, 标, 类) in &self.补 {
            let 到 = self.标.get(*标 as usize).copied().flatten()?;
            let 差 = 到 as i64 - *位 as i64;
            let 填 = match 类 {
                类::近 => {
                    if 差 < -(1 << 25) || 差 >= (1 << 25) {
                        return None;
                    }
                    (差 as u32) & 0x03FF_FFFF
                }
                类::条件 => {
                    if 差 < -(1 << 18) || 差 >= (1 << 18) {
                        return None;
                    }
                    ((差 as u32) & 0x7FFFF) << 5
                }
            };
            字[*位] |= 填;
        }
        let mut 出 = Vec::with_capacity(字.len() * 4);
        for w in 字 {
            出.extend_from_slice(&w.to_le_bytes());
        }
        Some(出)
    }

    /// `ldr x目, [x基, #偏]` / `ldur` / 寄存器偏移（大偏移走 x15 临时）。
    fn 取64(&mut self, 目: u8, 基: u8, 偏: i64) {
        if (0..=32760).contains(&偏) && 偏 % 8 == 0 {
            let imm12 = ((偏 / 8) as u32) & 0xFFF;
            self.字.push(0xF940_0000 | (imm12 << 10) | ((基 as u32) << 5) | 目 as u32);
        } else if (-256..=255).contains(&偏) {
            self.字.push(
                0xF840_0000 | (((偏 as u32) & 0x1FF) << 12) | ((基 as u32) << 5) | 目 as u32,
            );
        } else {
            装数(&mut self.字, 15, 偏);
            self.字.push(
                0xF860_6800 | ((15u32) << 16) | ((基 as u32) << 5) | 目 as u32,
            );
        }
    }

    /// `str x源, [x基, #偏]` / `stur` / 寄存器偏移（大偏移走 x15 临时）。
    fn 存64(&mut self, 基: u8, 偏: i64, 源: u8) {
        if (0..=32760).contains(&偏) && 偏 % 8 == 0 {
            let imm12 = ((偏 / 8) as u32) & 0xFFF;
            self.字.push(0xF900_0000 | (imm12 << 10) | ((基 as u32) << 5) | 源 as u32);
        } else if (-256..=255).contains(&偏) {
            self.字.push(
                0xF800_0000 | (((偏 as u32) & 0x1FF) << 12) | ((基 as u32) << 5) | 源 as u32,
            );
        } else {
            装数(&mut self.字, 15, 偏);
            self.字.push(
                0xF820_6800 | ((15u32) << 16) | ((基 as u32) << 5) | 源 as u32,
            );
        }
    }

    /// `ldrb w目, [x基, #偏]`（零扩展到 64 位）
    fn 取字节(&mut self, 目: u8, 基: u8, 偏: i64) {
        if (0..=4095).contains(&偏) {
            self.字.push(0x3940_0000 | ((偏 as u32) << 10) | ((基 as u32) << 5) | 目 as u32);
        } else {
            装数(&mut self.字, 15, 偏);
            self.字.push(
                0x3860_6800 | ((15u32) << 16) | ((基 as u32) << 5) | 目 as u32,
            );
        }
    }

    /// `strb w源, [x基, #偏]`
    fn 存字节(&mut self, 基: u8, 偏: i64, 源: u8) {
        if (0..=4095).contains(&偏) {
            self.字.push(0x3900_0000 | ((偏 as u32) << 10) | ((基 as u32) << 5) | 源 as u32);
        } else {
            装数(&mut self.字, 15, 偏);
            self.字.push(
                0x3820_6800 | ((15u32) << 16) | ((基 as u32) << 5) | 源 as u32,
            );
        }
    }

    fn 发(&mut self, w: u32) {
        self.字.push(w);
    }
    fn 搬立即(&mut self, d: u8, v: i64) {
        装数(&mut self.字, d, v);
    }
}

// ---------------------------------------------------------------------------
// 骨架 / 助手调用 / 内联 op
// ---------------------------------------------------------------------------

fn 序言(f: &mut 发) {
    f.发(0xA9BF_7BFD); // stp x29, x30, [sp, #-16]!
    f.发(0x9100_03FD); // mov x29, sp
    f.发(0xF81F_0FF3); // str x19, [sp, #-16]!
    f.发(搬(19, 0));   // mov x19, x0（ctx）
}

fn 尾声(f: &mut 发, 返回码: u32) {
    f.发(0xF841_07F3); // ldr x19, [sp], #16
    f.发(0xA8C1_7BFD); // ldp x29, x30, [sp], #16
    f.搬立即(0, 返回码 as i64);
    f.发(0xD65F_03C0); // ret
}

/// 调助手：`x0 = ctx`，`x1`–`x3` 按 `args` 装立即数，经 `ctx.handlers[助手]` 取址；
/// 返回值非 0（`x0 != 0`）→ 去优化。
fn 调助手(f: &mut 发, 助手: u8, args: &[i64], 去优化: u16) {
    f.取64(16, 19, 偏_助手表 + (助手 as i64) * 8);
    f.发(搬(0, 19));
    let 寄们 = [1u8, 2u8, 3u8, 4u8];
    for (i, v) in args.iter().enumerate() {
        if i >= 寄们.len() {
            break;
        }
        f.搬立即(寄们[i], *v);
    }
    f.发(按寄调(16));
    f.跳(非零跳(0, 0), 去优化, 类::条件);
}

fn 发条件(f: &mut 发, 标志位: u32, 真: u16, 假: u16) {
    f.取64(9, 19, 偏_标志);
    f.取64(10, 9, (标志位 as i64) * 8);
    f.跳(非零跳(10, 0), 真, 类::条件);
    f.跳(无条件跳(0), 假, 类::近);
}

/// 内联 `读槽`：已赋值位检查（0 → 去优化）→ 24 字节槽拷贝（局部 → SSA）。
fn 发读槽(f: &mut 发, slot: i64, dst: usize, 去优化: u16) {
    f.取64(9, 19, 偏_已赋值);
    f.取字节(10, 9, slot);
    f.跳(零跳(10, 0), 去优化, 类::条件);
    f.取64(10, 19, 偏_局部);
    f.取64(9, 19, 偏_值槽);
    for k in 0..3i64 {
        f.取64(11, 10, slot * 24 + k * 8);
        f.存64(9, (dst as i64) * 24 + k * 8, 11);
    }
}

/// 内联 `写槽`：24 字节槽拷贝（SSA → 局部）+ 置已赋值位。
fn 发写槽(f: &mut 发, slot: i64, src: usize) {
    f.取64(9, 19, 偏_值槽);
    f.取64(10, 19, 偏_局部);
    for k in 0..3i64 {
        f.取64(11, 9, (src as i64) * 24 + k * 8);
        f.存64(10, slot * 24 + k * 8, 11);
    }
    f.取64(9, 19, 偏_已赋值);
    f.搬立即(11, 1);
    f.存字节(9, slot, 11);
}

/// 内联 `真值`：整数 / 浮点 / 布尔 / 空在机器码里直接算（写 `flag_buf[dst]`）；
/// 引用（文本/列表/…）走助手 `t1_真值`。
fn 发真值(f: &mut 发, dst: usize, src: usize, 去优化: u16) {
    let l_int = f.新标();
    let l_bool = f.新标();
    let l_float = f.新标();
    let l_true = f.新标();
    let l_false = f.新标();
    let l_slow = f.新标();
    let l_store = f.新标();
    let l_end = f.新标();
    let 基 = (src as i64) * 24;
    f.取64(9, 19, 偏_值槽);
    f.取64(10, 9, 基); // tag
    f.发(比立即(10, 0));
    f.跳(条件跳(条_EQ, 0), l_int, 类::条件);
    f.发(比立即(10, 2));
    f.跳(条件跳(条_EQ, 0), l_bool, 类::条件);
    f.发(比立即(10, 3));
    f.跳(条件跳(条_EQ, 0), l_false, 类::条件);
    f.发(比立即(10, 1));
    f.跳(条件跳(条_EQ, 0), l_float, 类::条件);
    f.跳(无条件跳(0), l_slow, 类::近);

    f.打标(l_int);
    f.取64(11, 9, 基 + 8);
    f.取64(12, 9, 基 + 16);
    f.发(加(11, 11, 12));
    f.跳(非零跳(11, 0), l_true, 类::条件);
    f.跳(无条件跳(0), l_false, 类::近);

    f.打标(l_bool);
    f.取64(11, 9, 基 + 8);
    f.跳(非零跳(11, 0), l_true, 类::条件);
    f.跳(无条件跳(0), l_false, 类::近);

    f.打标(l_float);
    f.取64(11, 9, 基 + 8);
    f.发(加(11, 11, 11)); // 左移 1 位：+0.0 / -0.0 都变 0
    f.跳(非零跳(11, 0), l_true, 类::条件);
    f.跳(无条件跳(0), l_false, 类::近);

    f.打标(l_true);
    f.搬立即(11, 1);
    f.跳(无条件跳(0), l_store, 类::近);
    f.打标(l_false);
    f.搬立即(11, 0);
    f.跳(无条件跳(0), l_store, 类::近);

    f.打标(l_slow);
    调助手(f, H_真值, &[dst as i64, src as i64], 去优化);
    f.跳(无条件跳(0), l_end, 类::近);

    f.打标(l_store);
    f.取64(9, 19, 偏_标志);
    f.存64(9, (dst as i64) * 8, 11);
    f.打标(l_end);
}

/// 内联 `比较`：整数对整数按 i128 有符号比较（hi 有符号、lo 无符号），
/// 结果写布尔槽；其它类型走助手 `t1_比较`。
fn 发比较(f: &mut 发, op: i64, dst: usize, lhs: usize, rhs: usize, 去优化: u16) {
    let l_true = f.新标();
    let l_false = f.新标();
    let l_slow = f.新标();
    let l_store = f.新标();
    let l_end = f.新标();
    let 左 = (lhs as i64) * 24;
    let 右 = (rhs as i64) * 24;
    f.取64(9, 19, 偏_值槽);
    f.取64(10, 9, 左); // lhs tag
    f.发(比立即(10, 0));
    f.跳(条件跳(条_NE, 0), l_slow, 类::条件);
    f.取64(10, 9, 右);
    f.发(比立即(10, 0));
    f.跳(条件跳(条_NE, 0), l_slow, 类::条件);
    f.取64(11, 9, 左 + 16); // hi lhs
    f.取64(12, 9, 右 + 16); // hi rhs
    f.发(比(11, 12));
    match op {
        0 => {
            f.跳(条件跳(条_NE, 0), l_false, 类::条件);
            f.取64(11, 9, 左 + 8);
            f.取64(12, 9, 右 + 8);
            f.发(比(11, 12));
            f.跳(条件跳(条_EQ, 0), l_true, 类::条件);
            f.跳(无条件跳(0), l_false, 类::近);
        }
        1 => {
            f.跳(条件跳(条_NE, 0), l_true, 类::条件);
            f.取64(11, 9, 左 + 8);
            f.取64(12, 9, 右 + 8);
            f.发(比(11, 12));
            f.跳(条件跳(条_NE, 0), l_true, 类::条件);
            f.跳(无条件跳(0), l_false, 类::近);
        }
        2 => {
            f.跳(条件跳(条_LT, 0), l_true, 类::条件);
            f.跳(条件跳(条_GT, 0), l_false, 类::条件);
            f.取64(11, 9, 左 + 8);
            f.取64(12, 9, 右 + 8);
            f.发(比(11, 12));
            f.跳(条件跳(条_LO, 0), l_true, 类::条件);
            f.跳(无条件跳(0), l_false, 类::近);
        }
        3 => {
            f.跳(条件跳(条_GT, 0), l_true, 类::条件);
            f.跳(条件跳(条_LT, 0), l_false, 类::条件);
            f.取64(11, 9, 左 + 8);
            f.取64(12, 9, 右 + 8);
            f.发(比(11, 12));
            f.跳(条件跳(条_HI, 0), l_true, 类::条件);
            f.跳(无条件跳(0), l_false, 类::近);
        }
        4 => {
            f.跳(条件跳(条_LT, 0), l_true, 类::条件);
            f.跳(条件跳(条_GT, 0), l_false, 类::条件);
            f.取64(11, 9, 左 + 8);
            f.取64(12, 9, 右 + 8);
            f.发(比(11, 12));
            f.跳(条件跳(条_LS, 0), l_true, 类::条件);
            f.跳(无条件跳(0), l_false, 类::近);
        }
        _ => {
            f.跳(条件跳(条_GT, 0), l_true, 类::条件);
            f.跳(条件跳(条_LT, 0), l_false, 类::条件);
            f.取64(11, 9, 左 + 8);
            f.取64(12, 9, 右 + 8);
            f.发(比(11, 12));
            f.跳(条件跳(条_HS, 0), l_true, 类::条件);
            f.跳(无条件跳(0), l_false, 类::近);
        }
    }
    f.打标(l_true);
    f.搬立即(11, 1);
    f.跳(无条件跳(0), l_store, 类::近);
    f.打标(l_false);
    f.搬立即(11, 0);
    f.跳(无条件跳(0), l_store, 类::近);
    f.打标(l_slow);
    调助手(
        f,
        H_比较,
        &[打包(op, dst as u32), lhs as i64, rhs as i64],
        去优化,
    );
    f.跳(无条件跳(0), l_end, 类::近);
    f.打标(l_store);
    f.取64(9, 19, 偏_值槽);
    f.搬立即(12, 2); // tag = 布尔
    f.存64(9, (dst as i64) * 24, 12);
    f.存64(9, (dst as i64) * 24 + 8, 11);
    f.搬立即(12, 0);
    f.存64(9, (dst as i64) * 24 + 16, 12);
    f.打标(l_end);
}

/// 编译一个已提升并验证过的 IR 函数为 AArch64 **字节**（不申请可执行内存）。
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
                    调助手(
                        &mut f,
                        H_二元,
                        &[打包(*op, ins.定义[0].号), ins.使用[0].号 as i64, ins.使用[1].号 as i64],
                        去优化标,
                    );
                }
                irt::操作::一元(op) => {
                    调助手(
                        &mut f,
                        H_一元,
                        &[打包(*op, ins.定义[0].号), ins.使用[0].号 as i64],
                        去优化标,
                    );
                }
                irt::操作::比较(op) => {
                    if (0..=5).contains(op) {
                        发比较(
                            &mut f,
                            *op,
                            ins.定义[0].号 as usize,
                            ins.使用[0].号 as usize,
                            ins.使用[1].号 as usize,
                            去优化标,
                        );
                    } else {
                        调助手(
                            &mut f,
                            H_比较,
                            &[打包(*op, ins.定义[0].号), ins.使用[0].号 as i64, ins.使用[1].号 as i64],
                            去优化标,
                        );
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
                f.跳(无条件跳(0), 标, 类::近);
            }
            irt::终结::条件跳 { 条件, 真, 假 } => {
                let 真标 = 标号(*真, 块数)?;
                let 假标 = 标号(*假, 块数)?;
                发条件(&mut f, 条件.号, 真标, 假标);
            }
            irt::终结::返回(Some(v)) => {
                调助手(&mut f, H_返回, &[v.号 as i64], 去优化标);
                f.跳(无条件跳(0), 成功标, 类::近);
            }
            irt::终结::返回(None) => {
                调助手(&mut f, H_返回, &[-1], 去优化标);
                f.跳(无条件跳(0), 成功标, 类::近);
            }
            _ => unreachable!("检查阶段已拒绝"),
        }
    }
    f.打标(成功标);
    尾声(&mut f, 0);
    f.打标(去优化标);
    尾声(&mut f, 1);
    // 安全点：每个基本块入口的字节偏移（收尾只补跳转位，不改长度）
    let mut 栈映射们: Vec<(u32, u32)> = Vec::with_capacity(ir.块.len());
    for b in &ir.块 {
        let 位 = f.标.get(b.id).and_then(|x| *x).ok_or_else(|| "块入口没有标号".to_string())?;
        let 偏 = 位 * 4;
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

/// 供 `--tier1-selftest` 在任意宿主上做的 AArch64 编码结构自检：
/// 不执行机器码，只核对「能编出非空 4 字节对齐字节码 / 坏 IR 拒绝 / 4 字节定长指令数一致」。
pub(crate) fn 自检编码(
    ir合法: &irt::函数,
    ir跳越界: &irt::函数,
    ir坏块: &irt::函数,
    ir空块: &irt::函数,
    ir子集外: &irt::函数,
    module: &Module,
) -> Result<(), String> {
    let cf = 编译字节(ir合法, module, &[]).map_err(|e| format!("AArch64 合法 IR 编不了（{e}）"))?;
    if cf.码.is_empty() || cf.码.len() % 4 != 0 {
        return Err(format!("AArch64 编码长度异常：{} 字节", cf.码.len()));
    }
    if cf.栈映射们.len() != ir合法.块.len() {
        return Err("AArch64 栈映射条数与基本块数不符".to_string());
    }
    for (i, &(偏, _)) in cf.栈映射们.iter().enumerate() {
        if 偏 as usize % 4 != 0 || 偏 as usize >= cf.码.len() {
            return Err(format!("AArch64 栈映射偏移非法：第 {i} 项 {偏}"));
        }
    }
    for (名, bad) in [
        ("跳转越界", ir跳越界),
        ("坏块号", ir坏块),
        ("空块", ir空块),
        ("子集外 op", ir子集外),
    ] {
        if 编译字节(bad, module, &[]).is_ok() {
            return Err(format!("AArch64 自检失败：{名} 的 IR 竟通过"));
        }
    }
    Ok(())
}

// ===========================================================================
// M356：Tier 2 数值特化后端（AArch64）
// ===========================================================================

use super::num::{形, 强制模式, 常量值, 数值终结, 数值指令, 数值计划};

const 条_VS: u32 = 0b0110;
const 条_VC: u32 = 0b0111;
const 关19: u8 = 19;
const 关20: u8 = 20;
const 关21: u8 = 21;
const 关22: u8 = 22;

fn 加s(d: u8, n: u8, m: u8) -> u32 { r3(0xAB00_0000, d, n, m) }
fn 减s(d: u8, n: u8, m: u8) -> u32 { r3(0xEB00_0000, d, n, m) }
fn 乘(d: u8, n: u8, m: u8) -> u32 { r3(0x9B00_7C00, d, n, m) }
fn 乘高(d: u8, n: u8, m: u8) -> u32 { r3(0x9B40_7C00, d, n, m) }
fn 除s(d: u8, n: u8, m: u8) -> u32 { r3(0x9AC0_0C00, d, n, m) }
fn 乘减(d: u8, n: u8, m: u8, a: u8) -> u32 {
    0x9B00_8000 | ((m as u32) << 16) | ((a as u32) << 10) | ((n as u32) << 5) | d as u32
}
fn 取负s(d: u8, m: u8) -> u32 { 0xEB00_03E0 | ((m as u32) << 16) | d as u32 }
fn 减立即(d: u8, n: u8, 立即: u32) -> u32 {
    0xD100_0000 | ((立即 & 0xFFF) << 10) | ((n as u32) << 5) | d as u32
}
fn 定值(d: u8, 条件: u32) -> u32 {
    0x9A9F_07E0 | (((条件 ^ 1) & 0xF) << 12) | d as u32
}
fn 试(n: u8, m: u8) -> u32 { 0xEA00_001F | ((m as u32) << 16) | ((n as u32) << 5) }
fn 或(d: u8, n: u8, m: u8) -> u32 { r3(0xAA00_0000, d, n, m) }
fn 异或(d: u8, n: u8, m: u8) -> u32 { r3(0xCA00_0000, d, n, m) }
fn 加比立即(m: u8, 立即: u32) -> u32 {
    0xB100_0000 | ((立即 & 0xFFF) << 10) | ((m as u32) << 5) | 31
}
fn 比右移63(n: u8, m: u8) -> u32 {
    0xEB80_FC00 | ((m as u32) << 16) | ((n as u32) << 5) | 31
}
fn 右移63(d: u8, n: u8) -> u32 {
    0x9340_0000 | (63u32 << 16) | (63u32 << 10) | ((n as u32) << 5) | d as u32
}
/// `fmov xd, dn`（把浮点寄存器位搬到整数寄存器）
fn 浮移出(d: u8, n: u8) -> u32 { 0x9E66_0000 | ((n as u32) << 5) | d as u32 }
/// `fmov dd, xn`（把整数寄存器位搬进浮点寄存器）
fn 浮移入(d: u8, n: u8) -> u32 { 0x9E67_0000 | ((n as u32) << 5) | d as u32 }
/// `scvtf dd, xn`
fn 转浮(d: u8, n: u8) -> u32 { 0x9E62_0000 | ((n as u32) << 5) | d as u32 }
/// `fcmp dn, dm`
fn 浮比(n: u8, m: u8) -> u32 { 0x1E60_2000 | ((m as u32) << 16) | ((n as u32) << 5) }
fn 浮算(码: u32, d: u8, n: u8, m: u8) -> u32 { r3(码, d, n, m) }
const 浮加: u32 = 0x1E60_2800;
const 浮减: u32 = 0x1E60_3800;
const 浮乘: u32 = 0x1E60_0800;
const 浮除_: u32 = 0x1E60_1800;

fn 存字32(f: &mut 发, 基: u8, 偏: i64, 源: u8) {
    debug_assert!(偏 >= 0 && 偏 % 4 == 0 && 偏 / 4 <= 4095);
    f.字.push(0xB900_0000 | (((偏 / 4) as u32) << 10) | ((基 as u32) << 5) | 源 as u32);
}

fn 发守卫失败(f: &mut 发, gid: u32, 去优化: u16) {
    装数(&mut f.字, 9, gid as i64);
    存字32(f, 关19, 偏_末守卫, 9);
    f.跳(无条件跳(0), 去优化, 类::近);
}

fn 发守卫跳(f: &mut 发, cond: u32, gid: u32, 去优化: u16) {
    let 过 = f.新标();
    f.跳(条件跳(cond, 0), 过, 类::条件);
    发守卫失败(f, gid, 去优化);
    f.打标(过);
}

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
    let word = (idx / 64) as i64;
    let bit = idx % 64;
    let 过 = f.新标();
    f.取64(10, 关19, 偏_强制集);
    f.取64(11, 10, word * 8);
    装数(&mut f.字, 12, (1u64 << bit) as i64);
    f.字.push(试(11, 12));
    f.跳(条件跳(条_NE, 0), 过, 类::条件);
    f.字.push(或(11, 11, 12));
    f.存64(10, word * 8, 11);
    发守卫失败(f, gid, 去优化);
    f.打标(过);
}

fn 装浮(f: &mut 发, f形: 形, 源: u8, 目: u8) {
    if f形 == 形::整 {
        f.字.push(转浮(目, 源));
    } else {
        f.字.push(浮移入(目, 源));
    }
}

fn 发数值字节(计划: &数值计划, 守卫基: u32, 强迫: 强制模式) -> Result<Vec<u8>, String> {
    let 块数 = 计划.块.len();
    let 成功标 = 块数 as u16;
    let 去优化标 = (块数 + 1) as u16;
    let mut f = 发::new(块数 + 2);
    let 尾声标 = f.新标();

    // ---- 序言 ----
    f.发(0xA9BF_7BFD); // stp x29,x30,[sp,#-16]!
    f.发(0x9100_03FD); // mov x29,sp
    f.发(0xF81F_0FF3); // str x19,[sp,#-16]!
    f.发(0xF81F_0FF4);
    f.发(0xF81F_0FF5);
    f.发(0xF81F_0FF6);
    f.发(搬(关19, 0));
    f.取64(关20, 关19, 偏_数值值);
    f.取64(关21, 关19, 偏_数值局部);
    f.取64(关22, 关19, 偏_已赋值);

    // ---- 入参守卫 ----
    for (i, &(slot, 形, 状态)) in 计划.参数.iter().enumerate() {
        let gid = 守卫基 + i as u32 + 1;
        发强制检查(&mut f, 强迫, gid, 状态, 去优化标);
        f.取64(9, 关19, 偏_局部);
        let 基 = slot * 24;
        match 形 {
            形::整 => {
                f.取64(10, 9, 基);
                f.字.push(比立即(10, 0));
                发守卫跳(&mut f, 条_EQ, gid, 去优化标);
                f.取64(11, 9, 基 + 8);
                f.取64(12, 9, 基 + 16);
                f.字.push(右移63(13, 11));
                f.字.push(比(12, 13));
                发守卫跳(&mut f, 条_EQ, gid, 去优化标);
                f.存64(关21, slot * 8, 11);
            }
            形::浮 => {
                f.取64(10, 9, 基);
                f.字.push(比立即(10, 1));
                发守卫跳(&mut f, 条_EQ, gid, 去优化标);
                f.取64(11, 9, 基 + 8);
                f.存64(关21, slot * 8, 11);
            }
            形::布尔 => {
                f.取64(10, 9, 基);
                f.字.push(比立即(10, 2));
                发守卫跳(&mut f, 条_EQ, gid, 去优化标);
                f.取64(11, 9, 基 + 8);
                f.字.push(比立即(11, 1));
                发守卫跳(&mut f, 条_LS, gid, 去优化标);
                f.存64(关21, slot * 8, 11);
            }
        }
    }

    // ---- 常量预装 ----
    for &(dst, v) in &计划.常量们 {
        let bits = match v {
            常量值::整(x) => x as u64,
            常量值::浮(bits) => bits,
            常量值::布尔(b) => if b { 1 } else { 0 },
        };
        装数(&mut f.字, 9, bits as i64);
        f.存64(关20, dst as i64 * 8, 9);
    }

    // ---- 基本块 ----
    for b in &计划.块 {
        let 本标 = u16::try_from(b.id).map_err(|_| "块号超出 u16".to_string())?;
        f.打标(本标);
        for ins in &b.指令 {
            match ins {
                数值指令::读槽 { slot, dst, 形: _, 状态, 守卫 } => {
                    if let Some(g) = 守卫 {
                        let gid = 守卫基 + *g + 1;
                        发强制检查(&mut f, 强迫, gid, *状态, 去优化标);
                        f.取字节(9, 关22, *slot);
                        let 过 = f.新标();
                        f.跳(非零跳(9, 0), 过, 类::条件);
                        发守卫失败(&mut f, gid, 去优化标);
                        f.打标(过);
                    }
                    f.取64(9, 关21, *slot * 8);
                    f.存64(关20, *dst as i64 * 8, 9);
                }
                数值指令::写槽 { slot, src } => {
                    f.取64(9, 关20, *src as i64 * 8);
                    f.存64(关21, *slot * 8, 9);
                    装数(&mut f.字, 9, 1);
                    f.存字节(关22, *slot, 9);
                }
                数值指令::二元 {
                    op, 左, 右, 左形, 右形, 结果形: _, dst, 状态, 守卫,
                } => {
                    if let Some(g) = 守卫 {
                        let gid = 守卫基 + *g + 1;
                        发强制检查(&mut f, 强迫, gid, *状态, 去优化标);
                    }
                    let gid = 守卫.map(|g| 守卫基 + g + 1).unwrap_or(0);
                    f.取64(9, 关20, *左 as i64 * 8);
                    f.取64(10, 关20, *右 as i64 * 8);
                    match *op {
                        0 | 1 | 2 if *左形 == 形::整 && *右形 == 形::整 => {
                            match *op {
                                0 => f.字.push(加s(11, 9, 10)),
                                1 => f.字.push(减s(11, 9, 10)),
                                _ => {
                                    f.字.push(乘(11, 9, 10));
                                    f.字.push(乘高(12, 9, 10));
                                    f.字.push(比右移63(12, 11));
                                }
                            }
                            let 过 = f.新标();
                            if *op == 2 {
                                f.跳(条件跳(条_EQ, 0), 过, 类::条件);
                            } else {
                                f.跳(条件跳(条_VC, 0), 过, 类::条件);
                            }
                            发守卫失败(&mut f, gid, 去优化标);
                            f.打标(过);
                            f.存64(关20, *dst as i64 * 8, 11);
                        }
                        3 => {
                            if *左形 == 形::整 && *右形 == 形::整 {
                                f.字.push(比立即(10, 0));
                                发守卫跳(&mut f, 条_NE, gid, 去优化标);
                                f.字.push(转浮(0, 9));
                                f.字.push(转浮(1, 10));
                            } else {
                                装浮(&mut f, *左形, 9, 0);
                                装浮(&mut f, *右形, 10, 1);
                                f.字.push(浮移出(11, 1));
                                f.字.push(加(11, 11, 11));
                                f.字.push(比立即(11, 0));
                                发守卫跳(&mut f, 条_NE, gid, 去优化标);
                            }
                            f.字.push(浮算(浮除_, 0, 0, 1));
                            f.字.push(浮移出(11, 0));
                            f.存64(关20, *dst as i64 * 8, 11);
                        }
                        4 | 5 if *左形 == 形::整 && *右形 == 形::整 => {
                            f.字.push(比立即(10, 0));
                            发守卫跳(&mut f, 条_NE, gid, 去优化标);
                            let 过2 = f.新标();
                            let 过3 = f.新标();
                            f.字.push(加比立即(10, 1));
                            f.跳(条件跳(条_NE, 0), 过2, 类::条件);
                            装数(&mut f.字, 11, (i64::MIN) as u64 as i64);
                            f.字.push(比(9, 11));
                            f.跳(条件跳(条_NE, 0), 过3, 类::条件);
                            发守卫失败(&mut f, gid, 去优化标);
                            f.打标(过2);
                            f.打标(过3);
                            f.字.push(除s(11, 9, 10));
                            f.字.push(乘减(12, 11, 10, 9));
                            let 过4 = f.新标();
                            f.跳(零跳(12, 0), 过4, 类::条件);
                            f.字.push(异或(13, 12, 10));
                            f.字.push(比立即(13, 0));
                            f.跳(条件跳(条_GE, 0), 过4, 类::条件);
                            if *op == 4 {
                                f.字.push(减立即(11, 11, 1));
                            } else {
                                f.字.push(加(12, 12, 10));
                            }
                            f.打标(过4);
                            f.存64(关20, *dst as i64 * 8, if *op == 4 { 11 } else { 12 });
                        }
                        0 | 1 | 2 => {
                            装浮(&mut f, *左形, 9, 0);
                            装浮(&mut f, *右形, 10, 1);
                            let code = match *op { 0 => 浮加, 1 => 浮减, _ => 浮乘 };
                            f.字.push(浮算(code, 0, 0, 1));
                            f.字.push(浮移出(11, 0));
                            f.存64(关20, *dst as i64 * 8, 11);
                        }
                        _ => return Err("二元特化码不在支持范围".to_string()),
                    }
                }
                数值指令::一元 { op, 源, 源形, 结果形: _, dst, 状态, 守卫 } => {
                    if let Some(g) = 守卫 {
                        let gid = 守卫基 + *g + 1;
                        发强制检查(&mut f, 强迫, gid, *状态, 去优化标);
                    }
                    let gid = 守卫.map(|g| 守卫基 + g + 1).unwrap_or(0);
                    f.取64(9, 关20, *源 as i64 * 8);
                    if *op == 0 {
                        if *源形 == 形::整 {
                            f.字.push(取负s(11, 9));
                            let 过 = f.新标();
                            f.跳(条件跳(条_VC, 0), 过, 类::条件);
                            发守卫失败(&mut f, gid, 去优化标);
                            f.打标(过);
                            f.存64(关20, *dst as i64 * 8, 11);
                        } else {
                            装数(&mut f.字, 12, 0x8000_0000_0000_0000u64 as i64);
                            f.字.push(异或(11, 9, 12));
                            f.存64(关20, *dst as i64 * 8, 11);
                        }
                    } else {
                        match *源形 {
                            形::布尔 | 形::整 => {
                                f.字.push(比立即(9, 0));
                                f.字.push(定值(11, 条_EQ));
                            }
                            形::浮 => {
                                f.字.push(加(11, 9, 9));
                                f.字.push(比立即(11, 0));
                                f.字.push(定值(11, 条_EQ));
                            }
                        }
                        f.存64(关20, *dst as i64 * 8, 11);
                    }
                }
                数值指令::比较 { op, 左, 右, 左形, 右形, dst, 状态: _ } => {
                    f.取64(9, 关20, *左 as i64 * 8);
                    f.取64(10, 关20, *右 as i64 * 8);
                    if *左形 == 形::整 && *右形 == 形::整 {
                        f.字.push(比(9, 10));
                        let cond = match *op {
                            0 => 条_EQ, 1 => 条_NE, 2 => 条_LT, 3 => 条_GT, 4 => 条_LE, _ => 条_GE,
                        };
                        f.字.push(定值(11, cond));
                    } else {
                        装浮(&mut f, *左形, 9, 0);
                        装浮(&mut f, *右形, 10, 1);
                        let (n, m, cond) = match *op {
                            0 => (0u8, 1u8, 条_EQ),
                            1 => (0, 1, 条_NE),
                            2 => (1, 0, 条_GT),
                            3 => (0, 1, 条_GT),
                            4 => (1, 0, 条_GE),
                            _ => (0, 1, 条_GE),
                        };
                        f.字.push(浮比(n, m));
                        f.字.push(定值(11, cond));
                    }
                    f.存64(关20, *dst as i64 * 8, 11);
                }
                数值指令::真值 { 源, 源形, dst } => {
                    f.取64(11, 关20, *源 as i64 * 8);
                    match *源形 {
                        形::布尔 => {}
                        形::整 => {
                            f.字.push(比立即(11, 0));
                            f.字.push(定值(11, 条_NE));
                        }
                        形::浮 => {
                            f.字.push(加(11, 11, 11));
                            f.字.push(比立即(11, 0));
                            f.字.push(定值(11, 条_NE));
                        }
                    }
                    f.存64(关20, *dst as i64 * 8, 11);
                }
            }
        }
        match &b.终结 {
            数值终结::跳(t) => {
                let 标 = u16::try_from(*t).map_err(|_| "块号超出 u16".to_string())?;
                f.跳(无条件跳(0), 标, 类::近);
            }
            数值终结::条件跳 { 值, 形, 真, 假 } => {
                let 真标 = u16::try_from(*真).map_err(|_| "块号超出 u16".to_string())?;
                let 假标 = u16::try_from(*假).map_err(|_| "块号超出 u16".to_string())?;
                f.取64(9, 关20, *值 as i64 * 8);
                if *形 == 形::浮 {
                    f.字.push(加(9, 9, 9));
                }
                f.跳(非零跳(9, 0), 真标, 类::条件);
                f.跳(无条件跳(0), 假标, 类::近);
            }
            数值终结::条件跳比较 { op, 左, 右, 左形, 右形, 真, 假 } => {
                let 真标 = u16::try_from(*真).map_err(|_| "块号超出 u16".to_string())?;
                let 假标 = u16::try_from(*假).map_err(|_| "块号超出 u16".to_string())?;
                f.取64(9, 关20, *左 as i64 * 8);
                f.取64(10, 关20, *右 as i64 * 8);
                if *左形 == 形::整 && *右形 == 形::整 {
                    f.字.push(比(9, 10));
                    let cond = match *op {
                        0 => 条_EQ, 1 => 条_NE, 2 => 条_LT, 3 => 条_GT, 4 => 条_LE, _ => 条_GE,
                    };
                    f.跳(条件跳(cond, 0), 真标, 类::条件);
                    f.跳(无条件跳(0), 假标, 类::近);
                } else {
                    装浮(&mut f, *左形, 9, 0);
                    装浮(&mut f, *右形, 10, 1);
                    let (n, m, cond) = match *op {
                        0 => (0u8, 1u8, 条_EQ),
                        1 => (0, 1, 条_NE),
                        2 => (1, 0, 条_GT),
                        3 => (0, 1, 条_GT),
                        4 => (1, 0, 条_GE),
                        _ => (0, 1, 条_GE),
                    };
                    f.字.push(浮比(n, m));
                    f.跳(条件跳(cond, 0), 真标, 类::条件);
                    f.跳(无条件跳(0), 假标, 类::近);
                }
            }
            数值终结::返回 { 值, 形 } => {
                f.取64(1, 关20, *值 as i64 * 8);
                let kind = match 形 {
                    形::整 => 0,
                    形::浮 => 1,
                    形::布尔 => 2,
                };
                装数(&mut f.字, 2, kind);
                f.取64(16, 关19, 偏_助手表);
                f.发(搬(0, 关19));
                f.发(按寄调(16));
                f.跳(非零跳(0, 0), 去优化标, 类::条件);
                f.跳(无条件跳(0), 成功标, 类::近);
            }
        }
    }

    // ---- 尾声 ----
    f.打标(成功标);
    装数(&mut f.字, 0, 0);
    f.跳(无条件跳(0), 尾声标, 类::近);
    f.打标(去优化标);
    装数(&mut f.字, 0, 1);
    f.打标(尾声标);
    f.发(0xF841_07F6); // ldr x22,[sp],#16
    f.发(0xF841_07F5);
    f.发(0xF841_07F4);
    f.发(0xF841_07F3);
    f.发(0xA8C1_7BFD); // ldp x29,x30,[sp],#16
    f.发(0xD65F_03C0); // ret
    f.收尾().ok_or_else(|| "跳转补丁越界".to_string())
}

pub(crate) fn 编译数值字节(
    计划: &数值计划,
    守卫基: u32,
    强迫: 强制模式,
) -> Result<Vec<u8>, String> {
    发数值字节(计划, 守卫基, 强迫)
}
