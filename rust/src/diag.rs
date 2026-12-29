//! M361：优化码诊断定位（状态表 / 栈映射 → 源 PC / 行 / 列）。
//!
//! 契约见 `docs/执行架构.md` §5.5 / §11：优化后的机器码不改变「错误类型 / 消息 /
//! 行列 / 源码行 / 调用链 / `--json-errors`」；本模块把优化码里的两个诊断入口
//! 都接回模块的源码位置：
//! * Tier 1 / AOT 基线码：块入口安全点表（栈映射 `native_off → 状态ID(=块源pc)`）
//!   按 `native_off` 找不大于它的最近安全点，再查该源 PC 指令的 `line/col`；
//! * Tier 2 / AOT-PGO 数值码：守卫描述里的 IR `状态ID` 经 `ir::提升函数` 的状态表
//!   查回 `源pc`，再取 `line/col`。
//!
//! 运行时错误本身仍走「去优化 → Tier 0 解释器重跑」得到与解释器逐字节相同的
//! 报错/调用链；本模块用于调试输出（`JISHI_JIT=调试` 的「去优化」行给出源行/列）
//! 和 `--diag-selftest` 的结构自检（不执行机器码）。

use crate::Module;

/// 把 IR 状态号还原成 `(源pc, 行, 列)`；找不到状态项时退化为「状态号即源 PC」。
pub fn 状态定位(module: &Module, code_idx: usize, 状态id: u32) -> Option<(usize, i64, i64)> {
    let code = module.codes.get(code_idx)?;
    if let Ok(irf) = crate::ir::lift::提升函数(module, code_idx, code) {
        if let Some(s) = irf.状态表.iter().find(|s| s.id == 状态id) {
            let pc = s.源pc;
            if let Some(ins) = code.instrs.get(pc) {
                return Some((pc, ins.line, ins.col));
            }
        }
    }
    let pc = 状态id as usize;
    code.instrs.get(pc).map(|i| (pc, i.line, i.col))
}

/// 用块入口栈映射还原原生偏移所属源码位置：取 `native_off <= 给定偏移` 的最近一条。
pub fn 栈映射定位(
    栈映射们: &[(u32, u32)],
    module: &Module,
    code_idx: usize,
    native_off: u32,
) -> Option<(usize, i64, i64)> {
    let code = module.codes.get(code_idx)?;
    let mut 最近: Option<(u32, u32)> = None;
    for &(off, state) in 栈映射们 {
        if off <= native_off && 最近.map(|(o, _)| off >= o).unwrap_or(true) {
            最近 = Some((off, state));
        }
    }
    let (_, state) = 最近?;
    let pc = state as usize;
    let ins = code.instrs.get(pc)?;
    Some((pc, ins.line, ins.col))
}

/// `jishi-rs --diag-selftest`：栈映射/状态表定位的结构自检（不执行机器码）。
pub fn 自检() -> Result<String, String> {
    if !crate::codegen::平台支持() {
        return Ok("诊断定位自检通过：0 项（本平台没有 Tier 1 后端）".to_string());
    }
    let 源 = "函数 算(份)：\n    令 和 = 0\n    令 i = 0\n    当 i < 份：\n        和 = 和 + i\n        i = i + 1\n    返回 和\n打印(算(10))\n";
    let fm = crate::sandbox::compile_module(源, "<diag-selftest>")
        .map_err(|e| format!("诊断定位自检：样例编译失败：{}", e.message))?;
    let module = crate::模块从后端(&fm).map_err(|e| format!("诊断定位自检：模块转换失败：{e}"))?;
    let code_idx = module
        .codes
        .iter()
        .position(|c| c.name == "算")
        .ok_or_else(|| "诊断定位自检：找不到样例函数「算」".to_string())?;
    let code = &module.codes[code_idx];
    let irf = crate::ir::lift::提升函数(&module, code_idx, code)
        .map_err(|e| format!("诊断定位自检：提升失败：{e}"))?;
    let cf = crate::codegen::编译代码(&module, code_idx)
        .map_err(|e| format!("诊断定位自检：Tier 1 编译失败：{e}"))?;
    let 映射 = cf.栈映射们();
    if 映射.len() != irf.块.len() || 映射.is_empty() {
        return Err(format!(
            "诊断定位自检：栈映射条数 {} 与基本块数 {} 不符",
            映射.len(),
            irf.块.len()
        ));
    }
    let mut 通过 = 0usize;

    // 1. 每条栈映射 offsets 都能按「不大于它的最近安全点」还原到对应块源 PC 的 line/col
    for &(off, state) in 映射 {
        let (pc, 行, 列) = 栈映射定位(映射, &module, code_idx, off)
            .ok_or_else(|| format!("诊断定位自检：栈映射偏移 {off} 定位失败"))?;
        let 期望 = code
            .instrs
            .get(state as usize)
            .ok_or_else(|| format!("诊断定位自检：栈映射状态 {state} 超出源 PC 范围"))?;
        if pc != state as usize || 行 != 期望.line || 列 != 期望.col || 行 <= 0 {
            return Err(format!(
                "诊断定位自检：栈映射 {off}→状态 {state} 定位 {pc}:{行}:{列} 与源码不符"
            ));
        }
    }
    通过 += 1;

    // 2. 函数中段偏移落回最近的前一个安全点（不是更早/越界）；序言偏移在首个
    //    安全点之前无块状态（返回 None，不冒充入口）
    let 首偏 = 映射.first().map(|x| x.0).unwrap_or(0);
    let 最后 = *映射.last().map(|x| &x.0).unwrap_or(&0);
    let (_, 首行, _) = 栈映射定位(映射, &module, code_idx, 首偏)
        .ok_or_else(|| "诊断定位自检：首个安全点定位失败".to_string())?;
    if 首行 <= 0 {
        return Err("诊断定位自检：首个安全点定位到非法行".to_string());
    }
    let (_, 尾行, _) = 栈映射定位(映射, &module, code_idx, 最后.saturating_add(100))
        .ok_or_else(|| "诊断定位自检：越界偏移定位失败".to_string())?;
    if 尾行 <= 0 {
        return Err("诊断定位自检：尾部偏移定位到非法行".to_string());
    }
    if 首偏 > 0 && 栈映射定位(映射, &module, code_idx, 首偏 - 1).is_some() {
        return Err("诊断定位自检：首个安全点之前的偏移不该定位到块状态".to_string());
    }
    通过 += 1;

    // 3. IR 状态表每个状态号都能还原到模块指令的行/列（含循环体那条）
    let mut 见循环行 = false;
    for s in &irf.状态表 {
        let (pc, 行, 列) = 状态定位(&module, code_idx, s.id)
            .ok_or_else(|| format!("诊断定位自检：状态 {} 定位失败", s.id))?;
        let 期望 = code
            .instrs
            .get(pc)
            .ok_or_else(|| format!("诊断定位自检：状态 {} 源 PC {pc} 越界", s.id))?;
        if 行 != 期望.line || 列 != 期望.col || 行 <= 0 {
            return Err(format!("诊断定位自检：状态 {} 行列不符", s.id));
        }
        if 行 == 5 {
            见循环行 = true;
        }
    }
    if !见循环行 {
        return Err("诊断定位自检：状态表还原不到循环体第 5 行".to_string());
    }
    通过 += 1;

    // 4. 坏代码块号安全返回 None
    if 状态定位(&module, 9999, 0).is_some() || 栈映射定位(&[], &module, code_idx, 0).is_some() {
        return Err("诊断定位自检：非法输入应返回 None".to_string());
    }
    通过 += 1;

    Ok(format!("诊断定位自检通过：{通过} 项"))
}
