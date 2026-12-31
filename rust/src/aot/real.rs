//! AOT 实现（x86-64 / AArch64）：`.jaot` v1 编码 / 校验 / W^X 装载。

use std::collections::HashMap;
use std::rc::Rc;

use super::{当前架构, 当前系统, 装载期望, 版本, 运行时ABI, 魔数};
use crate::ir::types as irt;

const 段_引擎: u8 = 1;
const 段_模块: u8 = 2;
const 段_函数: u8 = 3;
const 段_代码: u8 = 4;
const 段_状态: u8 = 5;
const 段_栈映射: u8 = 6;
const 段_数值: u8 = 7;

/// M360：头部 flags 位 —— 带 PGO 数值特化段（第 7 段）；基线产物仍是 0。
/// 用 0x0100 而不是 1，避免与「错 flags = 1」的损坏矩阵撞车。
pub const 标志_PGO: u16 = 0x0100;
/// M369：无档案时用函数参数/返回**标注**作为保守特化提示（仍带运行期守卫）。
pub const 标志_标注: u16 = 0x0200;

const 状态项长: usize = 24;
const 栈映射项长: usize = 16;
const 函数项长: usize = 4 + 4 + 8 + 4 + 4 + 4 + 4 + 4 + 1; // 37

// ---------------------------------------------------------------------------
// 编码
// ---------------------------------------------------------------------------

fn 写u16(v: &mut Vec<u8>, x: u16) {
    v.extend_from_slice(&x.to_le_bytes());
}
fn 写u32(v: &mut Vec<u8>, x: u32) {
    v.extend_from_slice(&x.to_le_bytes());
}
fn 写u64(v: &mut Vec<u8>, x: u64) {
    v.extend_from_slice(&x.to_le_bytes());
}

fn 十六进制到32(s: &str) -> Option<[u8; 32]> {
    if s.len() != 64 {
        return None;
    }
    let b = s.as_bytes();
    let mut out = [0u8; 32];
    for i in 0..32 {
        let hi = (b[i * 2] as char).to_digit(16)?;
        let lo = (b[i * 2 + 1] as char).to_digit(16)?;
        out[i] = ((hi << 4) | lo) as u8;
    }
    Some(out)
}

fn 装段(v: &mut Vec<u8>, tag: u8, data: &[u8]) -> Result<(), String> {
    let len = u32::try_from(data.len()).map_err(|_| "段长度超过 u32".to_string())?;
    v.push(tag);
    v.push(0);
    写u32(v, len);
    v.extend_from_slice(data);
    Ok(())
}

/// 守卫种类名 ↔ 段 7 里的 1 字节码（封闭词表；解码遇未知值视为损坏）。
fn 种类码(名: &str) -> Result<u8, String> {
    Ok(match 名 {
        "入参类型" => 1,
        "读槽未赋值" => 2,
        "整数溢出" => 3,
        "整数除零" => 4,
        "整数除零/溢出" => 5,
        "整数取负溢出" => 6,
        "浮点除零" => 7,
        _ => return Err(format!("未知守卫种类：{名}")),
    })
}
fn 种类名(码: u8) -> Option<&'static str> {
    Some(match 码 {
        1 => "入参类型",
        2 => "读槽未赋值",
        3 => "整数溢出",
        4 => "整数除零",
        5 => "整数除零/溢出",
        6 => "整数取负溢出",
        7 => "浮点除零",
        _ => return None,
    })
}

/// M369：编译器在带标注函数最前面发射的「检查实参」prologue 长度（字节码条数）。
/// 只认编译器实际发射的形状：`LOAD_GLOBAL 检查实参` → `LOAD_CONST/LOAD_FAST/
/// BUILD_LIST…` → `CALL 3 -1` → `POP_TOP`；不匹配返回 0（保守不碰）。
fn 检查实参前导长(module: &crate::Module, code: &crate::Code) -> usize {
    use jishi_frontend::opcodes as op;
    let ins = &code.instrs;
    if ins.is_empty() || ins[0].op != op::LOAD_GLOBAL {
        return 0;
    }
    let ni = code.names_base + ins[0].a.max(0) as usize;
    if module.names.get(ni).map(|x| x.as_str()) != Some("检查实参") {
        return 0;
    }
    let mut i = 1usize;
    while i < ins.len() {
        let opc = ins[i].op;
        if opc == op::LOAD_CONST || opc == op::LOAD_FAST || opc == op::BUILD_LIST {
            i += 1;
            continue;
        }
        if opc == op::CALL && ins[i].a == 3 && ins[i].b == -1 {
            if i + 1 < ins.len() && ins[i + 1].op == op::POP_TOP {
                return i + 2;
            }
            return 0;
        }
        return 0;
    }
    0
}

/// M369：从函数标注推出数值特化形（只认全标注且数值类型的「保守提示」）。
fn 标注形状(code: &crate::Code) -> Option<Vec<crate::codegen::num::形>> {
    use crate::codegen::num::形;
    if code.param_annotations.len() != code.params.len() {
        return None;
    }
    if code.param_kind.iter().any(|k| *k != 0)
        || code.param_cell.iter().any(|c| *c >= 0)
        || !code.freevars.is_empty()
    {
        return None;
    }
    let ret = code.return_annotation.as_str();
    if ret.is_empty() || !matches!(ret, "整数" | "小数" | "布尔" | "空" | "任意" | "值") {
        return None;
    }
    let mut shapes = Vec::with_capacity(code.param_annotations.len());
    for a in &code.param_annotations {
        shapes.push(match a.as_str() {
            "整数" => 形::整,
            "小数" => 形::浮,
            "布尔" => 形::布尔,
            _ => return None,
        });
    }
    Some(shapes)
}

/// 编译整个模块里能编的函数为 `.jaot` 字节。
pub fn 编译产物(
    module: &crate::Module,
    模块键: &str,
    模块摘要: &str,
    字节码长: usize,
    档案: Option<&crate::feedback::档案>,
) -> Result<Vec<u8>, String> {
    let 键字节 = 模块键.as_bytes();
    if 键字节.len() > u16::MAX as usize {
        return Err("模块键太长".to_string());
    }
    let 摘要字节 = 十六进制到32(模块摘要).ok_or_else(|| "模块摘要不是 64 位十六进制".to_string())?;
    let 字节码长32 = u32::try_from(字节码长).map_err(|_| "字节码长度超过 u32".to_string())?;

    let mut 代码段: Vec<u8> = Vec::new();
    let mut 状态段: Vec<u8> = Vec::new();
    let mut 栈映射段: Vec<u8> = Vec::new();
    struct 项 {
        code_idx: u32,
        entry_off: u64,
        code_len: u32,
        state_off: u32,
        state_count: u32,
        stack_off: u32,
        stack_count: u32,
    }
    let mut 项们: Vec<项> = Vec::new();
    let mut 已编码状态数: usize = 0;
    let mut 已编码栈数: usize = 0;

    for (i, code) in module.codes.iter().enumerate() {
        let irf = match crate::ir::lift::提升函数(module, i, code) {
            Ok(f) => f,
            Err(_) => continue, // 编不了就不写入该函数（运行回退 Tier 0）
        };
        if crate::ir::verify::验证函数(&irf).is_err() {
            continue;
        }
        let 产物 = match crate::codegen::编译字节(&irf, module, &code.param_local) {
            Ok(p) => p,
            Err(_) => continue,
        };
        let 码长 = u32::try_from(产物.码.len()).map_err(|_| "函数机器码超过 u32".to_string())?;
        if 码长 == 0 {
            continue;
        }
        let 入口偏 = 代码段.len() as u64;
        let 状态偏 = u32::try_from(已编码状态数).map_err(|_| "状态表条目过多".to_string())?;
        let 状态数 = u32::try_from(irf.状态表.len()).map_err(|_| "状态表条目过多".to_string())?;
        let 栈偏 = u32::try_from(已编码栈数).map_err(|_| "栈映射条目过多".to_string())?;
        let 栈数 = u32::try_from(产物.栈映射们.len()).map_err(|_| "栈映射条目过多".to_string())?;
        let 帧大小 = u32::try_from(产物.元数据.n_vals.saturating_mul(24))
            .map_err(|_| "帧大小超过 u32".to_string())?;

        for s in &irf.状态表 {
            写u32(&mut 状态段, s.id);
            写u32(
                &mut 状态段,
                u32::try_from(s.源pc).map_err(|_| "源 PC 超过 u32".to_string())?,
            );
            状态段.push(s.阶段);
            状态段.extend_from_slice(&[0, 0, 0]); // 保留 3 字节对齐
            写u32(
                &mut 状态段,
                u32::try_from(s.栈深).map_err(|_| "栈深超出范围".to_string())?,
            );
            写u32(
                &mut 状态段,
                u32::try_from(s.局部槽数).map_err(|_| "局部槽数超过 u32".to_string())?,
            );
            写u32(
                &mut 状态段,
                u32::try_from(s.块).map_err(|_| "块号超过 u32".to_string())?,
            );
        }
        已编码状态数 += irf.状态表.len();

        for &(native_off, state_id) in &产物.栈映射们 {
            写u32(&mut 栈映射段, native_off);
            写u32(&mut 栈映射段, state_id);
            写u32(&mut 栈映射段, 帧大小);
            写u32(&mut 栈映射段, 0); // live_words：M354 基线为空，M358 收紧
        }
        已编码栈数 += 产物.栈映射们.len();

        代码段.extend_from_slice(&产物.码);
        项们.push(项 {
            code_idx: u32::try_from(i).map_err(|_| "代码对象号超过 u32".to_string())?,
            entry_off: 入口偏,
            code_len: 码长,
            state_off: 状态偏,
            state_count: 状态数,
            stack_off: 栈偏,
            stack_count: 栈数,
        });
    }

    // ---- M360/M369：数值特化函数（段 7：档案 PGO，或无档案时的标注提示）----
    struct 数项 {
        code_idx: u32,
        entry_off: u64,
        code_len: u32,
        n_vals: u32,
        n_locals: u32,
        param_count: u32,
        guard_base: u32,
        shapes: Vec<u8>,
        guards: Vec<(u32, u8)>,
    }
    let mut 数项们: Vec<数项> = Vec::new();
    let mut 下一基: u32 = 0;
    if let Some(档) = 档案 {
        let 观 = crate::aot::pgo::观测::建(档);
        for (i, code) in module.codes.iter().enumerate() {
            let irf = match crate::ir::lift::提升函数(module, i, code) {
                Ok(f) => f,
                Err(_) => continue,
            };
            if crate::ir::verify::验证函数(&irf).is_err() {
                continue;
            }
            let Some(形们) = crate::aot::pgo::推导数值形状(module, i, &irf, &观) else {
                continue;
            };
            let 常量们 = module.consts.get(code.consts_base..).unwrap_or(&[]);
            let 计划 = match crate::codegen::num::建计划_pgo(&irf, &形们, &code.param_local, 常量们) {
                Ok(p) => p,
                Err(_) => continue,
            };
            let 码 = match crate::codegen::编译数值字节(
                &计划,
                下一基,
                crate::codegen::num::强制模式::无,
            ) {
                Ok(c) => c,
                Err(_) => continue,
            };
            if 码.is_empty() {
                continue;
            }
            let 码长 = u32::try_from(码.len()).map_err(|_| "数值函数机器码超过 u32".to_string())?;
            let 入口偏 = 代码段.len() as u64;
            let mut shapes = Vec::with_capacity(形们.len());
            for f in &形们 {
                shapes.push(match f {
                    crate::codegen::num::形::整 => 1u8,
                    crate::codegen::num::形::浮 => 2u8,
                    crate::codegen::num::形::布尔 => 3u8,
                });
            }
            let mut guards = Vec::with_capacity(计划.守卫们.len());
            for g in &计划.守卫们 {
                guards.push((g.状态, 种类码(g.种类)?));
            }
            let 项 = 数项 {
                code_idx: u32::try_from(i).map_err(|_| "代码对象号超过 u32".to_string())?,
                entry_off: 入口偏,
                code_len: 码长,
                n_vals: u32::try_from(计划.n_vals).map_err(|_| "数值槽数超过 u32".to_string())?,
                n_locals: u32::try_from(计划.n_locals)
                    .map_err(|_| "局部槽数超过 u32".to_string())?,
                param_count: u32::try_from(计划.参数.len())
                    .map_err(|_| "形参数超过 u32".to_string())?,
                guard_base: 下一基,
                shapes,
                guards,
            };
            下一基 = 下一基
                .checked_add(计划.守卫们.len() as u32)
                .ok_or_else(|| "守卫编号溢出".to_string())?;
            代码段.extend_from_slice(&码);
            数项们.push(项);
        }
    }

    // M369：无档案时，用「全标注且数值类型」的函数标注作保守特化提示。
    if 档案.is_none() {
        for (i, code) in module.codes.iter().enumerate() {
            let Some(形们) = 标注形状(code) else { continue };
            let 跳过数 = 检查实参前导长(module, code);
            if !code.params.is_empty() && 跳过数 == 0 {
                continue;
            }
            let irf = match crate::ir::lift::提升函数_跳过(module, i, code, 跳过数) {
                Ok(f) => f,
                Err(_) => continue,
            };
            if crate::ir::verify::验证函数(&irf).is_err() {
                continue;
            }
            let 常量们 = module.consts.get(code.consts_base..).unwrap_or(&[]);
            let 计划 = match crate::codegen::num::建计划_pgo(
                &irf, &形们, &code.param_local, 常量们)
            {
                Ok(p) => p,
                Err(_) => continue,
            };
            let 码 = match crate::codegen::编译数值字节(
                &计划,
                下一基,
                crate::codegen::num::强制模式::无,
            ) {
                Ok(c) => c,
                Err(_) => continue,
            };
            if 码.is_empty() {
                continue;
            }
            let 码长 = u32::try_from(码.len()).map_err(|_| "数值函数机器码超过 u32".to_string())?;
            let 入口偏 = 代码段.len() as u64;
            let mut shapes = Vec::with_capacity(形们.len());
            for f in &形们 {
                shapes.push(match f {
                    crate::codegen::num::形::整 => 1u8,
                    crate::codegen::num::形::浮 => 2u8,
                    crate::codegen::num::形::布尔 => 3u8,
                });
            }
            let mut guards = Vec::with_capacity(计划.守卫们.len());
            for g in &计划.守卫们 {
                guards.push((g.状态, 种类码(g.种类)?));
            }
            let 项 = 数项 {
                code_idx: u32::try_from(i).map_err(|_| "代码对象号超过 u32".to_string())?,
                entry_off: 入口偏,
                code_len: 码长,
                n_vals: u32::try_from(计划.n_vals).map_err(|_| "数值槽数超过 u32".to_string())?,
                n_locals: u32::try_from(计划.n_locals)
                    .map_err(|_| "局部槽数超过 u32".to_string())?,
                param_count: u32::try_from(计划.参数.len())
                    .map_err(|_| "形参数超过 u32".to_string())?,
                guard_base: 下一基,
                shapes,
                guards,
            };
            下一基 = 下一基
                .checked_add(计划.守卫们.len() as u32)
                .ok_or_else(|| "守卫编号溢出".to_string())?;
            代码段.extend_from_slice(&码);
            数项们.push(项);
        }
    }

    // tag1 引擎版本
    let mut p: Vec<u8> = Vec::new();
    装段(&mut p, 段_引擎, crate::langdata::LANG_VERSION.as_bytes())?;
    // tag2 模块表（1 个模块：key + sha256 + jbc 长度）
    let mut m: Vec<u8> = Vec::new();
    写u32(&mut m, 1);
    写u16(&mut m, 键字节.len() as u16);
    m.extend_from_slice(键字节);
    m.extend_from_slice(&摘要字节);
    写u32(&mut m, 字节码长32);
    装段(&mut p, 段_模块, &m)?;
    // tag3 函数表
    let mut f: Vec<u8> = Vec::new();
    写u32(
        &mut f,
        u32::try_from(项们.len()).map_err(|_| "函数过多".to_string())?,
    );
    for it in &项们 {
        写u32(&mut f, 0); // 模块序号
        写u32(&mut f, it.code_idx);
        写u64(&mut f, it.entry_off);
        写u32(&mut f, it.code_len);
        写u32(&mut f, it.state_off);
        写u32(&mut f, it.state_count);
        写u32(&mut f, it.stack_off);
        写u32(&mut f, it.stack_count);
        f.push(0); // flags
    }
    装段(&mut p, 段_函数, &f)?;
    装段(&mut p, 段_代码, &代码段)?;
    装段(&mut p, 段_状态, &状态段)?;
    装段(&mut p, 段_栈映射, &栈映射段)?;
    if 档案.is_some() || !数项们.is_empty() {
        let mut nseg: Vec<u8> = Vec::new();
        写u32(
            &mut nseg,
            u32::try_from(数项们.len()).map_err(|_| "数值函数过多".to_string())?,
        );
        for it in &数项们 {
            写u32(&mut nseg, it.code_idx);
            写u64(&mut nseg, it.entry_off);
            写u32(&mut nseg, it.code_len);
            写u32(&mut nseg, it.n_vals);
            写u32(&mut nseg, it.n_locals);
            写u32(&mut nseg, it.param_count);
            写u32(&mut nseg, it.guard_base);
            nseg.extend_from_slice(&it.shapes);
            写u32(
                &mut nseg,
                u32::try_from(it.guards.len()).map_err(|_| "守卫过多".to_string())?,
            );
            for &(st, kind) in &it.guards {
                写u32(&mut nseg, st);
                nseg.push(kind);
            }
        }
        装段(&mut p, 段_数值, &nseg)?;
    }

    let payload_len = u32::try_from(p.len()).map_err(|_| "载荷超过 4GB".to_string())?;
    let mut out = Vec::with_capacity(16 + p.len() + 32);
    out.extend_from_slice(魔数);
    写u16(&mut out, 版本);
    let flags: u16 = if 档案.is_some() {
        标志_PGO
    } else if !数项们.is_empty() {
        标志_标注
    } else {
        0
    };
    写u16(&mut out, flags);
    写u32(&mut out, payload_len);
    out.push(当前架构());
    out.push(当前系统());
    写u16(&mut out, 运行时ABI);
    out.extend_from_slice(&p);
    out.extend_from_slice(&crate::crypto::sha256_raw(&p));
    Ok(out)
}

// ---------------------------------------------------------------------------
// 校验 / 装载
// ---------------------------------------------------------------------------

fn 读u16(b: &[u8], o: usize) -> Option<u16> {
    let e = o.checked_add(2)?;
    let s = b.get(o..e)?;
    Some(u16::from_le_bytes([s[0], s[1]]))
}
fn 读u32(b: &[u8], o: usize) -> Option<u32> {
    let e = o.checked_add(4)?;
    let s = b.get(o..e)?;
    Some(u32::from_le_bytes([s[0], s[1], s[2], s[3]]))
}
fn 读u64(b: &[u8], o: usize) -> Option<u64> {
    let e = o.checked_add(8)?;
    let s = b.get(o..e)?;
    Some(u64::from_le_bytes([
        s[0], s[1], s[2], s[3], s[4], s[5], s[6], s[7],
    ]))
}

struct 已解码状态 {
    id: u32,
    源pc: u32,
    阶段: u8,
    栈深: u32,
    局部槽数: u32,
    块: u32,
}

fn 读状态(b: &[u8], o: usize) -> Option<已解码状态> {
    let e = o.checked_add(状态项长)?;
    let s = b.get(o..e)?;
    if s[9] != 0 || s[10] != 0 || s[11] != 0 {
        return None; // 保留位（阶段后 3 字节）必须为 0
    }
    Some(已解码状态 {
        id: 读u32(s, 0)?,
        源pc: 读u32(s, 4)?,
        阶段: s[8],
        栈深: 读u32(s, 12)?,
        局部槽数: 读u32(s, 16)?,
        块: 读u32(s, 20)?,
    })
}

fn 读栈映射(b: &[u8], o: usize) -> Option<(u32, u32, u32, u32)> {
    let e = o.checked_add(栈映射项长)?;
    let s = b.get(o..e)?;
    Some((
        读u32(s, 0)?,
        读u32(s, 4)?,
        读u32(s, 8)?,
        读u32(s, 12)?,
    ))
}

struct 函数条目 {
    code_idx: u32,
    entry_off: u64,
    code_len: u32,
    state_off: u32,
    state_count: u32,
    stack_off: u32,
    stack_count: u32,
    flags: u8,
}

fn 解析函数表(seg: &[u8]) -> Result<Vec<函数条目>, String> {
    let n = 读u32(seg, 0).ok_or_else(|| "模块表不匹配".to_string())? as usize;
    let 需长 = n
        .checked_mul(函数项长)
        .and_then(|x| x.checked_add(4))
        .ok_or_else(|| "模块表不匹配".to_string())?;
    if seg.len() != 需长 {
        return Err("模块表不匹配".to_string());
    }
    let mut out = Vec::with_capacity(n);
    let mut pos = 4usize;
    for _ in 0..n {
        let 模块号 = 读u32(seg, pos).ok_or_else(|| "模块表不匹配".to_string())?;
        let code_idx = 读u32(seg, pos + 4).ok_or_else(|| "模块表不匹配".to_string())?;
        let entry_off = 读u64(seg, pos + 8).ok_or_else(|| "模块表不匹配".to_string())?;
        let code_len = 读u32(seg, pos + 16).ok_or_else(|| "模块表不匹配".to_string())?;
        let state_off = 读u32(seg, pos + 20).ok_or_else(|| "模块表不匹配".to_string())?;
        let state_count = 读u32(seg, pos + 24).ok_or_else(|| "模块表不匹配".to_string())?;
        let stack_off = 读u32(seg, pos + 28).ok_or_else(|| "模块表不匹配".to_string())?;
        let stack_count = 读u32(seg, pos + 32).ok_or_else(|| "模块表不匹配".to_string())?;
        let flags = *seg.get(pos + 36).ok_or_else(|| "模块表不匹配".to_string())?;
        if 模块号 != 0 {
            return Err("模块表不匹配".to_string());
        }
        if flags != 0 {
            return Err("标志不支持".to_string());
        }
        out.push(函数条目 {
            code_idx,
            entry_off,
            code_len,
            state_off,
            state_count,
            stack_off,
            stack_count,
            flags,
        });
        pos += 函数项长;
    }
    Ok(out)
}

fn 解析段(payload: &[u8], 最大tag: u8) -> Result<[Option<&[u8]>; 8], String> {
    let mut 段: [Option<&[u8]>; 8] = [None; 8];
    let mut pos = 0usize;
    let mut last: u8 = 0;
    while pos < payload.len() {
        let 余 = payload.len() - pos;
        if 余 < 6 {
            return Err("长度不符".to_string());
        }
        let tag = payload[pos];
        let res = payload[pos + 1];
        let len = 读u32(payload, pos + 2).ok_or_else(|| "长度不符".to_string())? as usize;
        if tag == 0 || tag > 最大tag || tag <= last {
            return Err("版本不支持".to_string());
        }
        if res != 0 {
            return Err("版本不支持".to_string());
        }
        let start = pos + 6;
        let end = start.checked_add(len).ok_or_else(|| "长度不符".to_string())?;
        if end > payload.len() {
            return Err("长度不符".to_string());
        }
        段[tag as usize] = Some(&payload[start..end]);
        last = tag;
        pos = end;
    }
    Ok(段)
}

/// 已装载的 AOT 产物：持有 W^X 代码内存与函数条目。
pub struct 已装载 {
    _码: Option<代码内存>,
    函数: HashMap<usize, Rc<crate::codegen::已编函数>>,
    数值: HashMap<usize, Rc<crate::codegen::已编函数>>,
}

impl 已装载 {
    pub(crate) fn 取函数(&self, code_idx: usize) -> Option<Rc<crate::codegen::已编函数>> {
        self.函数.get(&code_idx).cloned()
    }
    pub(crate) fn 函数数(&self) -> usize {
        self.函数.len()
    }
    pub(crate) fn 取数值(&self, code_idx: usize) -> Option<Rc<crate::codegen::已编函数>> {
        self.数值.get(&code_idx).cloned()
    }
    pub(crate) fn 数值数(&self) -> usize {
        self.数值.len()
    }
}

fn 平台标识() -> (u8, u8) {
    (当前架构(), 当前系统())
}

/// 校验 `.jaot` 并按 W^X 装载代码段。失败返回原因词（不 panic、不执行产物字节）。
pub fn 装载(字节: &[u8], 期望: &装载期望) -> Result<已装载, String> {
    // 1. 长度/魔数/payload_len/校验和
    if 字节.len() < 16 + 32 {
        return Err("长度不符".to_string());
    }
    if &字节[0..4] != 魔数 {
        return Err("魔数不对".to_string());
    }
    let ver = 读u16(字节, 4).ok_or_else(|| "长度不符".to_string())?;
    let flags = 读u16(字节, 6).ok_or_else(|| "长度不符".to_string())?;
    let payload_len = 读u32(字节, 8).ok_or_else(|| "长度不符".to_string())? as usize;
    let 实际载荷 = 字节.len() - 48;
    if payload_len != 实际载荷 {
        return Err("长度不符".to_string());
    }
    let payload = &字节[16..16 + payload_len];
    let tail = &字节[16 + payload_len..];
    let 摘要 = crate::crypto::sha256_raw(payload);
    if 摘要.as_slice() != tail {
        return Err("校验和不匹配".to_string());
    }
    // 2. version / flags / arch/os / abi
    if ver != 版本 {
        return Err("版本不支持".to_string());
    }
    let 带数值 = match flags {
        0 => false,
        f if f == 标志_PGO || f == 标志_标注 => true,
        _ => return Err("标志不支持".to_string()),
    };
    let arch = 字节[12];
    let os = 字节[13];
    let abi = 读u16(字节, 14).ok_or_else(|| "长度不符".to_string())?;
    if (arch, os) != 平台标识() {
        return Err("架构或平台不匹配".to_string());
    }
    if abi != 运行时ABI {
        return Err("运行时 ABI 不匹配".to_string());
    }

    // 段结构（TLV）
    let 段 = 解析段(payload, if 带数值 { 7 } else { 6 })?;
    let 引擎 = 段[段_引擎 as usize].ok_or_else(|| "引擎版本不匹配".to_string())?;
    let 模块 = 段[段_模块 as usize].ok_or_else(|| "模块表不匹配".to_string())?;
    let 函数 = 段[段_函数 as usize].ok_or_else(|| "模块表不匹配".to_string())?;
    let 代码 = 段[段_代码 as usize].ok_or_else(|| "模块表不匹配".to_string())?;
    let 状态 = 段[段_状态 as usize].ok_or_else(|| "状态表损坏".to_string())?;
    let 栈映 = 段[段_栈映射 as usize].ok_or_else(|| "栈映射损坏".to_string())?;
    let 数值段 = if 带数值 {
        Some(段[段_数值 as usize].ok_or_else(|| "数值表损坏".to_string())?)
    } else {
        None
    };

    // 3. 引擎版本
    let 引擎文 = std::str::from_utf8(引擎).map_err(|_| "引擎版本不匹配".to_string())?;
    if 引擎文 != crate::langdata::LANG_VERSION {
        return Err("引擎版本不匹配".to_string());
    }

    // 4. 模块表
    if 模块.len() < 4 {
        return Err("模块表不匹配".to_string());
    }
    let 模块数 = 读u32(模块, 0).ok_or_else(|| "模块表不匹配".to_string())?;
    if 模块数 != 1 {
        return Err("模块表不匹配".to_string());
    }
    let mut pos = 4usize;
    let 键长 = 读u16(模块, pos).ok_or_else(|| "模块表不匹配".to_string())? as usize;
    pos += 2;
    let 键 = 模块
        .get(pos..pos.checked_add(键长).ok_or_else(|| "模块表不匹配".to_string())?)
        .ok_or_else(|| "模块表不匹配".to_string())?;
    pos += 键长;
    if 键 != 期望.模块键.as_bytes() {
        return Err("模块表不匹配".to_string());
    }
    let 摘要段 = 模块
        .get(pos..pos.checked_add(32).ok_or_else(|| "模块表不匹配".to_string())?)
        .ok_or_else(|| "模块表不匹配".to_string())?;
    pos += 32;
    let 码长 = 读u32(模块, pos).ok_or_else(|| "模块表不匹配".to_string())? as usize;
    pos += 4;
    if pos != 模块.len() {
        return Err("模块表不匹配".to_string());
    }
    let 期望摘要 = 十六进制到32(期望.模块摘要).ok_or_else(|| "模块哈希不匹配".to_string())?;
    if 摘要段 != 期望摘要 || 码长 != 期望.字节码长 {
        return Err("模块哈希不匹配".to_string());
    }

    // 5. 函数表 + 段结构
    let 函数们 = 解析函数表(函数)?;
    if 状态.len() % 状态项长 != 0 {
        return Err("状态表损坏".to_string());
    }
    if 栈映.len() % 栈映射项长 != 0 {
        return Err("栈映射损坏".to_string());
    }
    let 状态总数 = 状态.len() / 状态项长;
    let 栈总数 = 栈映.len() / 栈映射项长;
    let mut 上一函数: Option<u32> = None;
    for it in &函数们 {
        if let Some(上) = 上一函数 {
            if it.code_idx <= 上 {
                return Err("模块表不匹配".to_string());
            }
        }
        上一函数 = Some(it.code_idx);
        if (it.code_idx as usize) >= 期望.模块.codes.len() {
            return Err("模块表不匹配".to_string());
        }
        if it.code_len == 0 {
            return Err("模块表不匹配".to_string());
        }
        let 尾 = it
            .entry_off
            .checked_add(it.code_len as u64)
            .ok_or_else(|| "模块表不匹配".to_string())?;
        if 尾 > 代码.len() as u64 {
            return Err("模块表不匹配".to_string());
        }
        let 状态尾 = (it.state_off as usize)
            .checked_add(it.state_count as usize)
            .ok_or_else(|| "状态表损坏".to_string())?;
        if 状态尾 > 状态总数 {
            return Err("状态表损坏".to_string());
        }
        let 栈尾 = (it.stack_off as usize)
            .checked_add(it.stack_count as usize)
            .ok_or_else(|| "栈映射损坏".to_string())?;
        if 栈尾 > 栈总数 {
            return Err("栈映射损坏".to_string());
        }
    }

    // 6. 同构校验（提升 + 验证 + 状态表/栈映射逐项核对）
    struct 待装 {
        code_idx: usize,
        entry_off: u64,
        code_len: usize,
        元: crate::codegen::函数元数据,
        栈映射们: Vec<(u32, u32)>,
    }
    let mut 待装们: Vec<待装> = Vec::with_capacity(函数们.len());
    for it in &函数们 {
        let code_idx = it.code_idx as usize;
        let code = &期望.模块.codes[code_idx];
        let irf = crate::ir::lift::提升函数(期望.模块, code_idx, code)
            .map_err(|_| "状态表损坏".to_string())?;
        crate::ir::verify::验证函数(&irf).map_err(|_| "状态表损坏".to_string())?;
        if irf.状态表.len() != it.state_count as usize {
            return Err("状态表损坏".to_string());
        }
        for (j, s) in irf.状态表.iter().enumerate() {
            let 偏 = (it.state_off as usize + j)
                .checked_mul(状态项长)
                .ok_or_else(|| "状态表损坏".to_string())?;
            let d = 读状态(状态, 偏).ok_or_else(|| "状态表损坏".to_string())?;
            if d.id != s.id
                || d.源pc as usize != s.源pc
                || d.阶段 != s.阶段
                || d.栈深 as i64 != s.栈深
                || d.局部槽数 as usize != s.局部槽数
                || d.块 as usize != s.块
            {
                return Err("状态表损坏".to_string());
            }
        }
        let 元 = crate::codegen::元数据从IR(&irf, &code.param_local)
            .map_err(|_| "状态表损坏".to_string())?;
        for &p in &元.param_local {
            if p < 0 || (p as usize) >= 元.n_locals {
                return Err("模块表不匹配".to_string());
            }
        }
        let 常量上限 = 期望.模块.consts.len().saturating_sub(code.consts_base);
        for &(_, c) in &元.consts_init {
            if c >= 常量上限 {
                return Err("模块表不匹配".to_string());
            }
        }
        if irf.块.len() != it.stack_count as usize {
            return Err("栈映射损坏".to_string());
        }
        let 帧大小 = u32::try_from(元.n_vals.saturating_mul(24))
            .map_err(|_| "栈映射损坏".to_string())?;
        let mut 上偏: Option<u32> = None;
        let mut 栈映射们: Vec<(u32, u32)> = Vec::with_capacity(irf.块.len());
        for (j, b) in irf.块.iter().enumerate() {
            let 偏 = (it.stack_off as usize + j)
                .checked_mul(栈映射项长)
                .ok_or_else(|| "栈映射损坏".to_string())?;
            let (native_off, state_id, fsize, live_words) =
                读栈映射(栈映, 偏).ok_or_else(|| "栈映射损坏".to_string())?;
            if native_off >= it.code_len {
                return Err("栈映射损坏".to_string());
            }
            if let Some(上) = 上偏 {
                if native_off <= 上 {
                    return Err("栈映射损坏".to_string());
                }
            }
            上偏 = Some(native_off);
            if state_id as usize != b.源pc {
                return Err("栈映射损坏".to_string());
            }
            if fsize != 帧大小 || live_words != 0 {
                return Err("栈映射损坏".to_string());
            }
            栈映射们.push((native_off, state_id));
        }
        待装们.push(待装 {
            code_idx,
            entry_off: it.entry_off,
            code_len: it.code_len as usize,
            元,
            栈映射们,
        });
    }

    // 6b. M360：数值特化段（段 7）：结构校验 + 重推计划核对守卫表
    struct 待装数值 {
        code_idx: usize,
        entry_off: u64,
        code_len: usize,
        元: crate::codegen::函数元数据,
        守卫基: u32,
        守卫们: Vec<crate::codegen::num::守卫描述>,
    }
    let mut 待装数值们: Vec<待装数值> = Vec::new();
    if let Some(seg) = 数值段 {
        let n = 读u32(seg, 0).ok_or_else(|| "数值表损坏".to_string())? as usize;
        let mut pos = 4usize;
        let mut 上一: Option<u32> = None;
        let mut 期望基: u32 = 0;
        for _ in 0..n {
            let 需 = 4 + 8 + 4 * 5;
            let code_idx = 读u32(seg, pos).ok_or_else(|| "数值表损坏".to_string())?;
            let entry_off = 读u64(seg, pos + 4).ok_or_else(|| "数值表损坏".to_string())?;
            let code_len = 读u32(seg, pos + 12).ok_or_else(|| "数值表损坏".to_string())?;
            let n_vals = 读u32(seg, pos + 16).ok_or_else(|| "数值表损坏".to_string())?;
            let n_locals = 读u32(seg, pos + 20).ok_or_else(|| "数值表损坏".to_string())?;
            let param_count = 读u32(seg, pos + 24).ok_or_else(|| "数值表损坏".to_string())?;
            let guard_base = 读u32(seg, pos + 28).ok_or_else(|| "数值表损坏".to_string())?;
            pos = pos.checked_add(需).ok_or_else(|| "数值表损坏".to_string())?;
            if param_count > 8 {
                return Err("数值表损坏".to_string());
            }
            let shapes_end = pos
                .checked_add(param_count as usize)
                .ok_or_else(|| "数值表损坏".to_string())?;
            let shapes_bytes = seg.get(pos..shapes_end).ok_or_else(|| "数值表损坏".to_string())?;
            pos = shapes_end;
            let mut 形们 = Vec::with_capacity(shapes_bytes.len());
            for &b in shapes_bytes {
                let f = match b {
                    1 => crate::codegen::num::形::整,
                    2 => crate::codegen::num::形::浮,
                    3 => crate::codegen::num::形::布尔,
                    _ => return Err("数值表损坏".to_string()),
                };
                形们.push(f);
            }
            let guard_count = 读u32(seg, pos).ok_or_else(|| "数值表损坏".to_string())? as usize;
            pos = pos.checked_add(4).ok_or_else(|| "数值表损坏".to_string())?;
            if guard_count > 65535 {
                return Err("数值表损坏".to_string());
            }
            let guards_end = pos
                .checked_add(guard_count.checked_mul(5).ok_or_else(|| "数值表损坏".to_string())?)
                .ok_or_else(|| "数值表损坏".to_string())?;
            if guards_end > seg.len() {
                return Err("数值表损坏".to_string());
            }
            let mut guards = Vec::with_capacity(guard_count);
            for j in 0..guard_count {
                let st = 读u32(seg, pos + j * 5).ok_or_else(|| "数值表损坏".to_string())?;
                let kd = *seg.get(pos + j * 5 + 4).ok_or_else(|| "数值表损坏".to_string())?;
                if 种类名(kd).is_none() {
                    return Err("数值表损坏".to_string());
                }
                guards.push((st, kd));
            }
            pos = guards_end;
            if let Some(上) = 上一 {
                if code_idx <= 上 {
                    return Err("数值表损坏".to_string());
                }
            }
            上一 = Some(code_idx);
            let ci = code_idx as usize;
            if ci >= 期望.模块.codes.len() {
                return Err("数值表损坏".to_string());
            }
            if code_len == 0 {
                return Err("数值表损坏".to_string());
            }
            let 尾 = entry_off
                .checked_add(code_len as u64)
                .ok_or_else(|| "数值表损坏".to_string())?;
            if 尾 > 代码.len() as u64 {
                return Err("数值表损坏".to_string());
            }
            if guard_base != 期望基 {
                return Err("数值表损坏".to_string());
            }
            期望基 = 期望基
                .checked_add(guard_count as u32)
                .ok_or_else(|| "数值表损坏".to_string())?;
            if n_vals == 0 || n_locals == 0 || param_count == 0 {
                return Err("数值表损坏".to_string());
            }
            // 重推 IR + 数值计划：与产物里记录的形/槽数/守卫逐项核对
            let code = &期望.模块.codes[ci];
            let 跳过数 = 检查实参前导长(期望.模块, code);
            let irf = crate::ir::lift::提升函数_跳过(期望.模块, ci, code, 跳过数)
                .map_err(|_| "数值表损坏".to_string())?;
            crate::ir::verify::验证函数(&irf).map_err(|_| "数值表损坏".to_string())?;
            let 常量们 = 期望.模块.consts.get(code.consts_base..).unwrap_or(&[]);
            let plan = crate::codegen::num::建计划_pgo(&irf, &形们, &code.param_local, 常量们)
                .map_err(|_| "数值表损坏".to_string())?;
            if plan.参数.len() != param_count as usize
                || plan.n_vals != n_vals as usize
                || plan.n_locals != n_locals as usize
                || plan.守卫们.len() != guard_count
            {
                return Err("数值表损坏".to_string());
            }
            for (j, (st, kd)) in guards.iter().enumerate() {
                let g = &plan.守卫们[j];
                if g.状态 != *st || 种类码(g.种类)? != *kd {
                    return Err("数值表损坏".to_string());
                }
            }
            let 元 = crate::codegen::函数元数据 {
                n_vals: plan.n_vals,
                n_locals: plan.n_locals,
                n_flags: 0,
                param_count: plan.参数.len(),
                param_local: plan.参数.iter().map(|x| x.0).collect(),
                consts_init: Vec::new(),
            };
            待装数值们.push(待装数值 {
                code_idx: ci,
                entry_off,
                code_len: code_len as usize,
                元,
                守卫基: guard_base,
                守卫们: plan.守卫们,
            });
        }
        if pos != seg.len() {
            return Err("数值表损坏".to_string());
        }
    }

    // 7. W^X 内存映射 & 填表
    let 码内存 = if 代码.is_empty() {
        None
    } else {
        Some(代码内存::申请(代码).ok_or_else(|| "内存映射失败".to_string())?)
    };
    let mut 表: HashMap<usize, Rc<crate::codegen::已编函数>> = HashMap::new();
    let mut 数值表: HashMap<usize, Rc<crate::codegen::已编函数>> = HashMap::new();
    if let Some(mem) = 码内存.as_ref() {
        for v in 待装们 {
            let 址 = unsafe { mem.地.add(v.entry_off as usize) };
            let 入口: extern "C" fn(*mut crate::codegen::上下文) -> i64 =
                unsafe { std::mem::transmute(址) };
            let mut cf = crate::codegen::已编函数::外来(入口, v.元, v.code_len);
            cf.栈映射们 = v.栈映射们;
            表.insert(v.code_idx, Rc::new(cf));
        }
        for v in 待装数值们 {
            let 址 = unsafe { mem.地.add(v.entry_off as usize) };
            let 入口: extern "C" fn(*mut crate::codegen::上下文) -> i64 =
                unsafe { std::mem::transmute(址) };
            let cf = crate::codegen::已编函数::新数值(
                入口,
                v.元,
                v.code_len,
                true,
                v.守卫基,
                v.守卫们,
            );
            数值表.insert(v.code_idx, Rc::new(cf));
        }
    }
    Ok(已装载 {
        _码: 码内存,
        函数: 表,
        数值: 数值表,
    })
}

// ---------------------------------------------------------------------------
// W^X 可执行内存（Windows: VirtualAlloc RW → VirtualProtect RX；Unix: mmap RW → mprotect RX）
// ---------------------------------------------------------------------------

struct 代码内存 {
    地: *mut u8,
    长: usize,
}

impl Drop for 代码内存 {
    fn drop(&mut self) {
        #[cfg(windows)]
        {
            const MEM_RELEASE: u32 = 0x8000;
            extern "system" {
                fn VirtualFree(addr: *mut u8, size: usize, typ: u32) -> i32;
            }
            unsafe {
                VirtualFree(self.地, 0, MEM_RELEASE);
            }
        }
        #[cfg(not(windows))]
        {
            extern "C" {
                fn munmap(addr: *mut u8, len: usize) -> i32;
            }
            unsafe {
                munmap(self.地, self.长);
            }
        }
    }
}

impl 代码内存 {
    fn 申请(码: &[u8]) -> Option<代码内存> {
        if 码.is_empty() {
            return None;
        }
        let 长 = 码.len();
        #[cfg(windows)]
        {
            const PAGE_READWRITE: u32 = 0x04;
            const PAGE_EXECUTE_READ: u32 = 0x20;
            const MEM_COMMIT: u32 = 0x1000;
            const MEM_RESERVE: u32 = 0x2000;
            const MEM_RELEASE: u32 = 0x8000;
            extern "system" {
                fn VirtualAlloc(addr: *mut u8, size: usize, typ: u32, prot: u32) -> *mut u8;
                fn VirtualProtect(addr: *mut u8, size: usize, newprot: u32, old: *mut u32) -> i32;
                fn VirtualFree(addr: *mut u8, size: usize, typ: u32) -> i32;
            }
            let p = unsafe {
                VirtualAlloc(std::ptr::null_mut(), 长, MEM_COMMIT | MEM_RESERVE, PAGE_READWRITE)
            };
            if p.is_null() {
                return None;
            }
            unsafe {
                std::ptr::copy_nonoverlapping(码.as_ptr(), p, 长);
                let mut 旧 = 0u32;
                if VirtualProtect(p, 长, PAGE_EXECUTE_READ, &mut 旧) == 0 {
                    VirtualFree(p, 0, MEM_RELEASE);
                    return None;
                }
            }
            Some(代码内存 { 地: p, 长 })
        }
        #[cfg(not(windows))]
        {
            #[cfg(target_os = "macos")]
            const MAP_ANON: i32 = 0x1000;
            #[cfg(not(target_os = "macos"))]
            const MAP_ANON: i32 = 0x20;
            #[cfg(target_os = "macos")]
            const MAP_JIT: i32 = 0x0800;
            #[cfg(not(target_os = "macos"))]
            const MAP_JIT: i32 = 0;
            const PROT_READ: i32 = 1;
            const PROT_WRITE: i32 = 2;
            const PROT_EXEC: i32 = 4;
            const MAP_PRIVATE: i32 = 0x02;
            extern "C" {
                fn mmap(addr: *mut u8, len: usize, prot: i32, flags: i32, fd: i32, off: i64) -> *mut u8;
            }
            // Apple Silicon：MAP_JIT 内存靠 pthread_jit_write_protect_np 做 W^X 切换
            // （写完关闭写权限即为 RX），不额外 mprotect；与旧 JIT 的用法同源。
            #[cfg(all(target_arch = "aarch64", target_os = "macos"))]
            {
                let p = unsafe {
                    mmap(
                        std::ptr::null_mut(),
                        长,
                        PROT_READ | PROT_WRITE | PROT_EXEC,
                        MAP_PRIVATE | MAP_ANON | MAP_JIT,
                        -1,
                        0,
                    )
                };
                if p as isize == -1 {
                    return None;
                }
                unsafe {
                    crate::codegen::jit写允许();
                    std::ptr::copy_nonoverlapping(码.as_ptr(), p, 长);
                    crate::codegen::刷新指令缓存(p, 长);
                    crate::codegen::jit写禁止();
                }
                return Some(代码内存 { 地: p, 长 });
            }
            #[cfg(not(all(target_arch = "aarch64", target_os = "macos")))]
            {
                extern "C" {
                    fn mprotect(addr: *mut u8, len: usize, prot: i32) -> i32;
                }
                let p = unsafe {
                    mmap(
                        std::ptr::null_mut(),
                        长,
                        PROT_READ | PROT_WRITE,
                        MAP_PRIVATE | MAP_ANON | MAP_JIT,
                        -1,
                        0,
                    )
                };
                if p as isize == -1 {
                    return None;
                }
                unsafe {
                    crate::codegen::jit写允许();
                    std::ptr::copy_nonoverlapping(码.as_ptr(), p, 长);
                    let rc = mprotect(p, 长, PROT_READ | PROT_EXEC);
                    crate::codegen::刷新指令缓存(p, 长);
                    crate::codegen::jit写禁止();
                    if rc != 0 {
                        extern "C" {
                            fn munmap(addr: *mut u8, len: usize) -> i32;
                        }
                        munmap(p, 长);
                        return None;
                    }
                }
                Some(代码内存 { 地: p, 长 })
            }
        }
    }
}
