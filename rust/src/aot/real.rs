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

/// 编译整个模块里能编的函数为 `.jaot` 字节。
pub fn 编译产物(
    module: &crate::Module,
    模块键: &str,
    模块摘要: &str,
    字节码长: usize,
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

    let payload_len = u32::try_from(p.len()).map_err(|_| "载荷超过 4GB".to_string())?;
    let mut out = Vec::with_capacity(16 + p.len() + 32);
    out.extend_from_slice(魔数);
    写u16(&mut out, 版本);
    写u16(&mut out, 0); // flags：M354 基线无 PGO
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

fn 解析段(payload: &[u8]) -> Result<[Option<&[u8]>; 7], String> {
    let mut 段: [Option<&[u8]>; 7] = [None; 7];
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
        if tag == 0 || tag > 6 || tag <= last {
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
}

impl 已装载 {
    pub(crate) fn 取函数(&self, code_idx: usize) -> Option<Rc<crate::codegen::已编函数>> {
        self.函数.get(&code_idx).cloned()
    }
    pub(crate) fn 函数数(&self) -> usize {
        self.函数.len()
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
    if flags != 0 {
        return Err("标志不支持".to_string());
    }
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
    let 段 = 解析段(payload)?;
    let 引擎 = 段[段_引擎 as usize].ok_or_else(|| "引擎版本不匹配".to_string())?;
    let 模块 = 段[段_模块 as usize].ok_or_else(|| "模块表不匹配".to_string())?;
    let 函数 = 段[段_函数 as usize].ok_or_else(|| "模块表不匹配".to_string())?;
    let 代码 = 段[段_代码 as usize].ok_or_else(|| "模块表不匹配".to_string())?;
    let 状态 = 段[段_状态 as usize].ok_or_else(|| "状态表损坏".to_string())?;
    let 栈映 = 段[段_栈映射 as usize].ok_or_else(|| "栈映射损坏".to_string())?;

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
        }
        待装们.push(待装 {
            code_idx,
            entry_off: it.entry_off,
            code_len: it.code_len as usize,
            元,
        });
    }

    // 7. W^X 内存映射 & 填表
    let 码内存 = if 代码.is_empty() {
        None
    } else {
        Some(代码内存::申请(代码).ok_or_else(|| "内存映射失败".to_string())?)
    };
    let mut 表: HashMap<usize, Rc<crate::codegen::已编函数>> = HashMap::new();
    if let Some(mem) = 码内存.as_ref() {
        for v in 待装们 {
            let 址 = unsafe { mem.地.add(v.entry_off as usize) };
            let 入口: extern "C" fn(*mut crate::codegen::上下文) -> i64 =
                unsafe { std::mem::transmute(址) };
            let cf = crate::codegen::已编函数::外来(入口, v.元, v.code_len);
            表.insert(v.code_idx, Rc::new(cf));
        }
    }
    Ok(已装载 {
        _码: 码内存,
        函数: 表,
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
