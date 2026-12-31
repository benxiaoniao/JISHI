//! 字节码 → JEIR 提升（M351，`docs/执行架构.md` §3.3）。
//!
//! 两步：
//! 1. **静态栈高分析**（含循环/尝试块上下文）：算出每个可达 PC 的操作数栈深度与
//!    正常后继；尝试块的 `catch_ip` / `finally_ip` 作为独立入口种子（高度 = 建立
//!    尝试时的 `sp + 1` / `sp`）。编译器在「信号借道 finally」的少数路径上会给出
//!    两种栈深，这里记录 `高度多态` 而不硬报错（运行时以 VM 实际栈为准）。
//! 2. **按块提升成 CFG + SSA**：块入口的非空操作数栈用 `合并` phi 表示；超指令按
//!    §9 展开为多条语义 op（共享源 PC）；`POP_TOP`/`DUP_*`/`ROT_*` 在 SSA 里消失。

use std::collections::{BTreeSet, HashSet, VecDeque};

use crate::ir::types::*;
use crate::{op, Code, Instr, Module};

/// 静态分析结果（内部）。
struct 分析 {
    n: usize,
    /// M369：跳过的前导 PC 数（AOT 标注特化用：跳过编译器发射的 `检查实参` 前导；
    /// 只用于数值计划构建，正常 IR/IR 解释器仍保留前导检查）。
    跳过: usize,
    kw_names: Vec<Vec<String>>,
    kw_base: usize,
    heights: Vec<Option<i64>>,
    ambig: Vec<bool>,
    succ: Vec<BTreeSet<usize>>,
    seen: HashSet<(usize, i64, Vec<字块>)>,
    q_高: VecDeque<(usize, i64, Vec<字块>, bool)>,
    q_低: VecDeque<(usize, i64, Vec<字块>, bool)>,
    irst: Vec<Instr>,
}

#[derive(Clone, PartialEq, Eq, Hash, Debug)]
struct 字块 {
    try_: bool,
    sp: i64,
    a: i64,
    b: i64,
    c: i64,
}

impl 分析 {
    fn 新(code: &Code, kw_names: &[Vec<String>], kw_base: usize) -> Self {
        分析::新_跳过(code, kw_names, kw_base, 0)
    }

    fn 新_跳过(code: &Code, kw_names: &[Vec<String>], kw_base: usize,
               跳过: usize) -> Self {
        分析 {
            n: code.instrs.len(),
            跳过,
            kw_names: kw_names.to_vec(),
            kw_base,
            heights: vec![None; code.instrs.len()],
            ambig: vec![false; code.instrs.len()],
            succ: vec![BTreeSet::new(); code.instrs.len()],
            seen: HashSet::new(),
            q_高: VecDeque::new(),
            q_低: VecDeque::new(),
            irst: code.instrs.clone(),
        }
    }

    fn 加(&mut self, pc: usize, h: i64, blocks: Vec<字块>, 低: bool) {
        if pc >= self.n || h < 0 {
            return;
        }
        match self.heights[pc] {
            Some(旧) if 旧 != h => {
                // 信号/异常借道（编译器产生的少数路径）会给出另一种栈深；
                // 正常流（高优先级）先到并保留，标多态、不再从这条边传播状态。
                self.ambig[pc] = true;
                return;
            }
            None => self.heights[pc] = Some(h),
            _ => {}
        }
        let st = (pc, h, blocks, 低);
        if self.seen.insert((pc, h, st.2.clone())) {
            if 低 { self.q_低.push_back(st); } else { self.q_高.push_back(st); }
        }
    }

    fn 边(&mut self, 从: usize, 到: i64, h: i64, blocks: Vec<字块>, 低: bool) {
        if 到 < 0 {
            return;
        }
        let 到 = 到 as usize;
        if 到 >= self.n {
            return;
        }
        self.succ[从].insert(到);
        self.加(到, h, blocks, 低);
    }

    fn 跑(mut self) -> Result<(Vec<i64>, Vec<bool>, Vec<BTreeSet<usize>>), String> {
        if self.n == 0 {
            return Ok((Vec::new(), Vec::new(), Vec::new()));
        }
        self.heights[0] = Some(0);
        self.seen.insert((0, 0, Vec::new()));
        self.q_高.push_back((0, 0, Vec::new(), false));
        loop {
            let 下一状态 = if let Some(x) = self.q_高.pop_front() {
                Some(x)
            } else if let Some(x) = self.q_低.pop_front() {
                Some(x)
            } else {
                None
            };
            let Some((pc, h, blocks, 低)) = 下一状态 else { break };
            if pc < self.跳过 {
                // 跳过的前导指令：栈高不变、直接走到下一条（PC 号保持原样）
                self.边(pc, pc as i64 + 1, h, blocks, 低);
                continue;
            }
            let ins = self.irst[pc].clone();
            let 名 = jishi_frontend::opcodes::OP_NAMES.get(ins.op as usize).copied().unwrap_or("?");
            match ins.op {
                x if x == op::HALT => {}
                x if x == op::LOAD_CONST
                    || x == op::LOAD_GLOBAL
                    || x == op::LOAD_FAST
                    || x == op::LOAD_DEREF
                    || x == op::LOAD_CELL
                    || x == op::IMPORT
                    || x == op::DUP_TOP
                    || x == op::BIN_GG
                    || x == op::BIN_GC
                    || x == op::BIN_FF
                    || x == op::BIN_FC
                    || x == op::CALLM_FF
                    || x == op::CALLM_GG =>
                {
                    self.边(pc, pc as i64 + 1, h + 1, blocks, 低);
                }
                x if x == op::STORE_GLOBAL
                    || x == op::STORE_FAST
                    || x == op::STORE_DEREF
                    || x == op::POP_TOP
                    || x == op::STORE_LAST
                    || x == op::LOOP_SETUP =>
                {
                    self.边(pc, pc as i64 + 1, h - 1, blocks, 低);
                }
                x if x == op::SETUP_LOOP => {
                    let mut nb = blocks.clone();
                    nb.push(字块 { try_: false, sp: h, a: ins.a, b: ins.b, c: 0 });
                    self.边(pc, pc as i64 + 1, h, nb, 低);
                }
                x if x == op::POP_BLOCK => {
                    let mut nb = blocks.clone();
                    if let Some(k) = nb.iter().rposition(|b| !b.try_) {
                        nb.remove(k);
                    }
                    self.边(pc, pc as i64 + 1, h, nb, 低);
                }
                x if x == op::POP_TRY => {
                    let mut nb = blocks.clone();
                    if let Some(k) = nb.iter().rposition(|b| b.try_) {
                        nb.remove(k);
                    }
                    self.边(pc, pc as i64 + 1, h, nb, 低);
                }
                x if x == op::NEW_CELL
                    || x == op::UNARY_OP
                    || x == op::GET_ITER
                    || x == op::GET_ATTR
                    || x == op::END_FINALLY
                    || x == op::MATCH_EXC
                    || x == op::ROT_TWO
                    || x == op::ROT_THREE =>
                {
                    self.边(pc, pc as i64 + 1, h, blocks, 低);
                }
                x if x == op::DUP_TWO => {
                    self.边(pc, pc as i64 + 1, h + 2, blocks, 低);
                }
                x if x == op::BIN_OP || x == op::COMPARE || x == op::GET_ITEM => {
                    self.边(pc, pc as i64 + 1, h - 1, blocks, 低);
                }
                x if x == op::SET_ATTR => {
                    self.边(pc, pc as i64 + 1, h - 2, blocks, 低);
                }
                x if x == op::SET_ITEM => {
                    self.边(pc, pc as i64 + 1, h - 3, blocks, 低);
                }
                x if x == op::LIST_APPEND || x == op::SETITEM_FF || x == op::SETITEM_GG => {
                    self.边(pc, pc as i64 + 1, h - 1, blocks, 低);
                }
                x if x == op::JUMP => {
                    self.边(pc, ins.a, h, blocks, 低);
                }
                x if x == op::POP_JUMP_IF_FALSE || x == op::POP_JUMP_IF_TRUE => {
                    self.边(pc, pc as i64 + 1, h - 1, blocks.clone(), 低);
                    self.边(pc, ins.a, h - 1, blocks, 低);
                }
                x if x == op::JUMP_IF_FALSE_OR_POP => {
                    self.边(pc, pc as i64 + 1, h - 1, blocks.clone(), 低);
                    self.边(pc, ins.a, h, blocks, 低);
                }
                x if x == op::FOR_ITER => {
                    self.边(pc, pc as i64 + 1, h + 1, blocks.clone(), 低);
                    self.边(pc, ins.a, h - 1, blocks, 低);
                }
                x if x == op::CALL => {
                    let nkw = if ins.b >= 0 {
                        self.kw_names
                            .get(self.kw_base + ins.b as usize)
                            .map(|v| v.len() as i64)
                            .unwrap_or(0)
                    } else {
                        0
                    };
                    self.边(pc, pc as i64 + 1, h - ins.a - nkw, blocks, 低);
                }
                x if x == op::MAKE_FUNCTION => {
                    self.边(pc, pc as i64 + 1, h - ins.b - ins.c + 1, blocks, 低);
                }
                x if x == op::BUILD_LIST => {
                    self.边(pc, pc as i64 + 1, h - ins.a + 1, blocks, 低);
                }
                x if x == op::BUILD_DICT => {
                    self.边(pc, pc as i64 + 1, h - 2 * ins.a + 1, blocks, 低);
                }
                x if x == op::BUILD_SLICE => {
                    let cnt = (ins.a & 1).min(1) + ((ins.a >> 1) & 1) + ((ins.a >> 2) & 1);
                    self.边(pc, pc as i64 + 1, h - cnt + 1, blocks, 低);
                }
                x if x == op::BUILD_CLASS => {
                    let base = if ins.b != 0 { 1 } else { 0 };
                    self.边(pc, pc as i64 + 1, h - (1 + ins.a + base) + 1, blocks, 低);
                }
                x if x == op::BUILD_RECORD => {
                    let d = (ins.a - ins.b).max(0);
                    self.边(pc, pc as i64 + 1, h - (1 + ins.a + d) + 1, blocks, 低);
                }
                x if x == op::UNPACK => {
                    self.边(pc, pc as i64 + 1, h - 1 + ins.a, blocks, 低);
                }
                x if x == op::SETUP_TRY => {
                    let mut nb = blocks.clone();
                    nb.push(字块 { try_: true, sp: h, a: ins.a, b: ins.b, c: ins.c });
                    self.边(pc, pc as i64 + 1, h, nb, 低);
                    // 异常/信号进入处理器的栈：建立时 sp + 1（异常/LoopSignal）
                    // 与 finally 入口（返回值被截到 sp）。两者都作为独立根块种子。
                    if ins.a >= 0 && (ins.a as usize) < self.n {
                        self.加(ins.a as usize, h + 1, blocks.clone(), true);
                    }
                    if ins.b >= 0 && (ins.b as usize) < self.n {
                        self.加(ins.b as usize, h, blocks, true);
                    }
                }
                x if x == op::CHECK_SIGNAL => {
                    self.边(pc, pc as i64 + 1, h, blocks.clone(), 低);
                    // 信号借道的跳转目标：只记后继（Eval 校验）并标多态，不抢正常流的高度
                    if ins.a >= 0 && (ins.a as usize) < self.n {
                        let 目标 = ins.a as usize;
                        self.succ[pc].insert(目标);
                        if let Some(旧) = self.heights[目标] {
                            if 旧 != h {
                                self.ambig[目标] = true;
                            }
                        }
                        // 目标若只由信号路径可达（正常流到不了），会由它自己的正常前驱
                        // 或后续「中断/继续 → 循环出口」边补高度；不在这里抢一个错误高度。
                    }
                }
                x if x == op::THROW => {
                    // 异常边由 SETUP_TRY 的根块覆盖；这里不要求静态高度一致。
                }
                x if x == op::RETURN => {
                    // 返回落在带 finally 的尝试块里会跳到 finally（sp 处）；
                    // finally 已由 SETUP_TRY 种子覆盖，这里只记可达目标供校验参考。
                    if let Some(k) = blocks.iter().rposition(|b| b.try_ && b.b >= 0) {
                        let fin = blocks[k].b;
                        if fin >= 0 && (fin as usize) < self.n {
                            self.succ[pc].insert(fin as usize);
                        }
                    }
                }
                x if x == op::BREAK_LOOP || x == op::CONTINUE_LOOP => {
                    let li = blocks.iter().rposition(|b| !b.try_);
                    let ti = blocks.iter().rposition(|b| b.try_);
                    match (li, ti) {
                        (Some(l), t) if t.map(|t| l > t).unwrap_or(true) => {
                            let b = &blocks[l];
                            let 目标 = if x == op::BREAK_LOOP { b.b } else { b.a };
                            self.边(pc, 目标, b.sp, blocks, 低);
                        }
                        (Some(l), Some(t)) => {
                            // 信号借道 try 的 finally：处理器入口 sp + 1（LoopSignal）；
                            // 重抛后最终仍会落到循环出口（同一 b.sp）——两条边都记，
                            // 后者是低优先级可达性补全（不抢正常流高度）。
                            let b = &blocks[t];
                            let 目标 = b.a.max(0) as usize;
                            if 目标 < self.n {
                                self.加(目标, b.sp + 1, blocks[..t].to_vec(), true);
                            }
                            let lb = &blocks[l];
                            let 出口 = if x == op::BREAK_LOOP { lb.b } else { lb.a };
                            if 出口 >= 0 && (出口 as usize) < self.n {
                                let 出口 = 出口 as usize;
                                self.succ[pc].insert(出口);
                                // 重抛走出处理器后 try 已弹掉：循环出口上下文不再带这个 try
                                self.加(出口, lb.sp, blocks[..t].to_vec(), true);
                            }
                        }
                        (_, Some(t)) => {
                            let b = &blocks[t];
                            self.加(b.a.max(0) as usize, b.sp + 1, blocks[..t].to_vec(), true);
                        }
                        _ => {}
                    }
                }
                _ => {
                    return Err(format!(
                        "IR 提升失败：字节码含不支持的指令 {}（PC {}）",
                        名, pc
                    ));
                }
            }
        }
        let mut heights = vec![-1i64; self.n];
        for (i, h) in self.heights.iter().enumerate() {
            if let Some(x) = h {
                heights[i] = *x;
            }
        }
        // 高度多态向下游传播：同一信号路径后续指令的实际栈深也会带偏移（例如
        // 「继续」借道 finally 时多出的 LoopSignal 直到 RETURN 才被截掉）。
        let mut amb = self.ambig.clone();
        let mut dq: VecDeque<usize> = amb
            .iter()
            .enumerate()
            .filter(|(_, v)| **v)
            .map(|(i, _)| i)
            .collect();
        while let Some(p) = dq.pop_front() {
            for &t in &self.succ[p] {
                if t < self.n && heights[t] >= 0 && !amb[t] {
                    amb[t] = true;
                    dq.push_back(t);
                }
            }
        }
        Ok((heights, amb, self.succ))
    }
}

pub(crate) fn 提升模块(module: &Module) -> Result<模块, String> {
    let mut 函数们 = Vec::with_capacity(module.codes.len());
    for (i, code) in module.codes.iter().enumerate() {
        函数们.push(提升函数(module, i, code)?);
    }
    Ok(模块 { 名称: module.filename.clone(), 函数: 函数们 })
}

pub(crate) fn 提升函数(module: &Module, 代码号: usize, code: &Code) -> Result<函数, String> {
    提升函数_跳过(module, 代码号, code, 0)
}

/// M369：跳过前 `跳过数` 条前导字节码（AOT 标注特化的数值计划用）——
/// 静态栈高/PC 编号/状态表都保持原始字节码编号，只不在 IR 里生成前导指令。
pub(crate) fn 提升函数_跳过(module: &Module, 代码号: usize, code: &Code,
                             跳过数: usize) -> Result<函数, String> {
    let n = code.instrs.len();
    let (heights, ambig, succ) =
        match 分析::新_跳过(code, &module.kw_names, code.kw_base, 跳过数).跑() {
            Ok(x) => x,
            Err(e) => return Err(format!("代码块 #{}「{}」：{e}", 代码号, code.name)),
        };

    // ---- 块边界 ----
    let mut leader = vec![false; n];
    if n > 0 {
        leader[0] = true;
    }
    let 是控制 = |x: i64| {
        matches!(
            x,
            op::JUMP
                | op::POP_JUMP_IF_FALSE
                | op::POP_JUMP_IF_TRUE
                | op::JUMP_IF_FALSE_OR_POP
                | op::FOR_ITER
                | op::CHECK_SIGNAL
                | op::RETURN
                | op::THROW
                | op::HALT
                | op::BREAK_LOOP
                | op::CONTINUE_LOOP
        )
    };
    for pc in 0..n {
        if heights[pc] < 0 {
            continue;
        }
        let ins = &code.instrs[pc];
        let mut 标 = |t: i64| {
            if t >= 0 && (t as usize) < n && heights[t as usize] >= 0 {
                leader[t as usize] = true;
            }
        };
        match ins.op {
            x if x == op::JUMP
                || x == op::POP_JUMP_IF_FALSE
                || x == op::POP_JUMP_IF_TRUE
                || x == op::JUMP_IF_FALSE_OR_POP
                || x == op::FOR_ITER
                || x == op::CHECK_SIGNAL =>
            {
                标(ins.a);
            }
            x if x == op::SETUP_TRY => {
                标(ins.a);
                标(ins.b);
            }
            _ => {}
        }
        if 是控制(ins.op) && pc + 1 < n && heights[pc + 1] >= 0 {
            leader[pc + 1] = true;
        }
    }

    // ---- 分块 ----
    let mut pc_to_block = vec![usize::MAX; n];
    let mut blocks: Vec<块> = Vec::new();
    let mut pc = 0usize;
    while pc < n {
        if heights[pc] < 0 || !leader[pc] {
            pc += 1;
            continue;
        }
        let id = blocks.len();
        let mut pcs = Vec::new();
        let mut q = pc;
        while q < n && heights[q] >= 0 {
            if q > pc && leader[q] {
                break;
            }
            pcs.push(q);
            pc_to_block[q] = id;
            q += 1;
            if q < n && heights[q] < 0 {
                // 中间有静态死代码：跳到下一个可达块起点
                while q < n && heights[q] < 0 {
                    q += 1;
                }
                break;
            }
        }
        blocks.push(块 { id, 源pc: pc, pc们: pcs, 指令: Vec::new(), 终结: 终结::停机 });
        pc = q.max(pc + 1);
    }
    if blocks.is_empty() {
        return Err(format!("代码块 #{}「{}」没有任何可达指令", 代码号, code.name));
    }

    // ---- 状态表（每个可达 PC 一项；M351 全为阶段 0） ----
    let mut 状态表 = Vec::new();
    for (i, h) in heights.iter().enumerate() {
        if *h >= 0 {
            状态表.push(状态项 {
                id: i as u32,
                源pc: i,
                阶段: 0,
                栈深: *h,
                局部槽数: code.nlocals,
                块: pc_to_block[i],
            });
        }
    }

    // ---- 逐块 SSA 提升 ----
    let mut 下一值: u32 = 0;
    fn 新值(类: 类, 下一值: &mut u32) -> 值 {
        let v = 值 { 号: *下一值, 类 };
        *下一值 += 1;
        v
    }
    // 每块的出边：(目标块, 出栈值们)；栈长与目标块入口高度不符时为 None（高度多态边）
    let mut 出边: Vec<Vec<(usize, Option<Vec<值>>)>> = vec![Vec::new(); blocks.len()];
    let mut 入口高度: Vec<i64> = vec![0; blocks.len()];
    for b in 0..blocks.len() {
        入口高度[b] = heights[blocks[b].源pc];
    }

    for b in 0..blocks.len() {
        let block_id = blocks[b].id;
        let h_entry = 入口高度[b];
        let mut instrs: Vec<指令> = Vec::new();
        let mut stack: Vec<值> = Vec::new();
        if h_entry > 0 {
            for _ in 0..h_entry {
                let v = 新值(类::Dyn, &mut 下一值);
                instrs.push(指令 {
                    操作: 操作::合并,
                    源pc: blocks[b].源pc,
                    行: 0,
                    列: 0,
                    使用: Vec::new(),
                    定义: vec![v.clone()],
                    副作用: false,
                    可能抛出: false,
                    状态id: None,
                });
                stack.push(v);
            }
        }
        let mut 终结项 = 终结::停机;
        let mut 边们: Vec<(usize, Option<Vec<值>>)> = Vec::new();
        let pcs = blocks[b].pc们.clone();
        let mut 结束 = false;
        for &pc in &pcs {
            if pc < 跳过数 {
                continue;
            }
            let ins = code.instrs[pc].clone();
            let (行, 列) = (ins.line, ins.col);
            let mut 发 = |操作: 操作,
                          使用: Vec<值>,
                          新类: Vec<类>,
                          副作用: bool,
                          可能抛出: bool,
                          状态id: Option<u32>,
                          stack: &mut Vec<值>,
                          nextv: &mut u32|
             -> Vec<值> {
                let mut 定义 = Vec::new();
                for c in 新类 {
                    定义.push(新值(c, nextv));
                }
                instrs.push(指令 {
                    操作,
                    源pc: pc,
                    行,
                    列,
                    使用,
                    定义: 定义.clone(),
                    副作用,
                    可能抛出,
                    状态id,
                });
                for v in &定义 {
                    stack.push(v.clone());
                }
                定义
            };
            let stid = Some(pc as u32);
            let popn = |n: usize, stack: &mut Vec<值>| -> Vec<值> {
                let mut out = Vec::with_capacity(n);
                for _ in 0..n {
                    if let Some(v) = stack.pop() {
                        out.push(v);
                    }
                }
                out.reverse();
                out
            };
            match ins.op {
                x if x == op::LOAD_CONST => {
                    发(操作::常量(ins.a), vec![], vec![类::Dyn], false,
                       true, stid, &mut stack, &mut 下一值);
                }
                x if x == op::LOAD_GLOBAL => {
                    发(操作::读全局(ins.a), vec![], vec![类::Dyn], false,
                       true, stid, &mut stack, &mut 下一值);
                }
                x if x == op::STORE_GLOBAL => {
                    let u = popn(1, &mut stack);
                    发(操作::写全局(ins.a), u, vec![], true, false, None,
                       &mut stack, &mut 下一值);
                }
                x if x == op::LOAD_FAST => {
                    发(操作::读槽(ins.a), vec![], vec![类::Dyn], false,
                       true, stid, &mut stack, &mut 下一值);
                }
                x if x == op::STORE_FAST => {
                    let u = popn(1, &mut stack);
                    发(操作::写槽(ins.a), u, vec![], false, false, None,
                       &mut stack, &mut 下一值);
                }
                x if x == op::LOAD_DEREF => {
                    发(操作::读自由(ins.a), vec![], vec![类::Dyn], false,
                       true, stid, &mut stack, &mut 下一值);
                }
                x if x == op::STORE_DEREF => {
                    let u = popn(1, &mut stack);
                    发(操作::写自由(ins.a), u, vec![], true, false, None,
                       &mut stack, &mut 下一值);
                }
                x if x == op::LOAD_CELL => {
                    发(操作::读单元(ins.a), vec![], vec![类::Dyn], false,
                       true, stid, &mut stack, &mut 下一值);
                }
                x if x == op::NEW_CELL => {
                    发(操作::新单元(ins.a), vec![], vec![], true, false, None,
                       &mut stack, &mut 下一值);
                }
                x if x == op::BIN_OP => {
                    let u = popn(2, &mut stack);
                    发(操作::二元(ins.a), u, vec![类::Dyn], false, true, stid,
                       &mut stack, &mut 下一值);
                }
                x if x == op::BIN_FF || x == op::BIN_FC || x == op::BIN_GG
                    || x == op::BIN_GC =>
                {
                    // 展开成两条取数 + 一条二元（共享源 PC）
                    let (左操作, 右操作) = match ins.op {
                        x if x == op::BIN_FF => (操作::读槽(ins.a), 操作::读槽(ins.b)),
                        x if x == op::BIN_FC => (操作::读槽(ins.a), 操作::常量(ins.b)),
                        x if x == op::BIN_GG => (操作::读全局(ins.a), 操作::读全局(ins.b)),
                        _ => (操作::读全局(ins.a), 操作::常量(ins.b)),
                    };
                    发(左操作, vec![], vec![类::Dyn], false, true, stid,
                       &mut stack, &mut 下一值);
                    发(右操作, vec![], vec![类::Dyn], false, true, stid,
                       &mut stack, &mut 下一值);
                    let u = popn(2, &mut stack);
                    发(操作::二元(ins.c), u, vec![类::Dyn], false, true, stid,
                       &mut stack, &mut 下一值);
                }
                x if x == op::COMPARE => {
                    let u = popn(2, &mut stack);
                    发(操作::比较(ins.a), u, vec![类::Dyn], false, true, stid,
                       &mut stack, &mut 下一值);
                }
                x if x == op::UNARY_OP => {
                    let u = popn(1, &mut stack);
                    发(操作::一元(ins.a), u, vec![类::Dyn], false, true, stid,
                       &mut stack, &mut 下一值);
                }
                x if x == op::JUMP => {
                    let t = ins.a as usize;
                    终结项 = 终结::跳(pc_to_block.get(t).copied().unwrap_or(0));
                    边们.push((pc_to_block.get(t).copied().unwrap_or(0), Some(stack.clone())));
                    结束 = true;
                }
                x if x == op::POP_JUMP_IF_FALSE || x == op::POP_JUMP_IF_TRUE => {
                    let u = popn(1, &mut stack);
                    let cond = 发(操作::真值, u, vec![类::I64], false, true, stid,
                                  &mut stack, &mut 下一值);
                    stack.pop(); // 真值的结果不在字节码操作数栈上
                    let condv = cond.into_iter().next().unwrap();
                    let t = ins.a as usize;
                    let next_b = pc_to_block.get(pc + 1).copied().unwrap_or(0);
                    let tgt_b = pc_to_block.get(t).copied().unwrap_or(0);
                    if ins.op == op::POP_JUMP_IF_FALSE {
                        终结项 = 终结::条件跳 { 条件: condv, 真: next_b, 假: tgt_b };
                    } else {
                        终结项 = 终结::条件跳 { 条件: condv, 真: tgt_b, 假: next_b };
                    }
                    边们.push((next_b, 适配栈(&stack, 入口高度[next_b])));
                    边们.push((tgt_b, 适配栈(&stack, 入口高度[tgt_b])));
                    结束 = true;
                }
                x if x == op::JUMP_IF_FALSE_OR_POP => {
                    let top = stack.last().cloned().unwrap_or_else(|| 新值(类::Dyn, &mut 下一值));
                    let cond = 发(操作::真值, vec![top], vec![类::I64], false, true, stid,
                                  &mut stack, &mut 下一值);
                    stack.pop();
                    let condv = cond.into_iter().next().unwrap();
                    let t = ins.a as usize;
                    let next_b = pc_to_block.get(pc + 1).copied().unwrap_or(0);
                    let tgt_b = pc_to_block.get(t).copied().unwrap_or(0);
                    终结项 = 终结::条件跳 { 条件: condv, 真: next_b, 假: tgt_b };
                    // 真：弹出栈顶；假：保留栈顶（对应高度多 1 的目标块）
                    let mut 真栈 = stack.clone();
                    真栈.pop();
                    边们.push((next_b, 适配栈(&真栈, 入口高度[next_b])));
                    边们.push((tgt_b, 适配栈(&stack, 入口高度[tgt_b])));
                    结束 = true;
                }
                x if x == op::POP_TOP => {
                    stack.pop();
                }
                x if x == op::DUP_TOP => {
                    if let Some(v) = stack.last().cloned() {
                        stack.push(v);
                    }
                }
                x if x == op::DUP_TWO => {
                    let l = stack.len();
                    if l >= 2 {
                        let a = stack[l - 2].clone();
                        let b = stack[l - 1].clone();
                        stack.push(a);
                        stack.push(b);
                    }
                }
                x if x == op::ROT_TWO => {
                    let l = stack.len();
                    if l >= 2 {
                        stack.swap(l - 1, l - 2);
                    }
                }
                x if x == op::ROT_THREE => {
                    let l = stack.len();
                    if l >= 3 {
                        let a = stack[l - 3].clone();
                        let b = stack[l - 2].clone();
                        let c = stack[l - 1].clone();
                        stack[l - 3] = c;
                        stack[l - 2] = a;
                        stack[l - 1] = b;
                    }
                }
                x if x == op::CALLM_FF || x == op::CALLM_GG => {
                    let 读 = if x == op::CALLM_FF {
                        操作::读槽(ins.a)
                    } else {
                        操作::读全局(ins.a)
                    };
                    发(读, vec![], vec![类::Dyn], false, true, stid,
                       &mut stack, &mut 下一值);
                    let recv = popn(1, &mut stack);
                    发(操作::取属性(ins.b), recv, vec![类::Dyn], false, true, stid,
                       &mut stack, &mut 下一值);
                    let attr = popn(1, &mut stack);
                    发(操作::调用(0, -1, 0), attr, vec![类::Dyn], false, true, stid,
                       &mut stack, &mut 下一值);
                }
                x if x == op::CALL => {
                    let nkw = if ins.b >= 0 {
                        module
                            .kw_names
                            .get(code.kw_base + ins.b as usize)
                            .map(|v| v.len() as i64)
                            .unwrap_or(0)
                    } else {
                        0
                    };
                    let total = 1 + ins.a as usize + nkw as usize;
                    let u = popn(total, &mut stack);
                    发(操作::调用(ins.a, ins.b, nkw), u, vec![类::Dyn], true, true, stid,
                       &mut stack, &mut 下一值);
                }
                x if x == op::RETURN => {
                    let v = stack.pop();
                    终结项 = 终结::返回(v);
                    结束 = true;
                }
                x if x == op::MAKE_FUNCTION => {
                    let total = ins.b as usize + ins.c as usize;
                    let u = popn(total, &mut stack);
                    发(操作::建函数(ins.a, ins.b, ins.c), u, vec![类::Dyn], false, true, stid,
                       &mut stack, &mut 下一值);
                }
                x if x == op::BUILD_LIST => {
                    let u = popn(ins.a as usize, &mut stack);
                    发(操作::建列表(ins.a), u, vec![类::Dyn], false, true, stid,
                       &mut stack, &mut 下一值);
                }
                x if x == op::BUILD_DICT => {
                    let u = popn(2 * ins.a as usize, &mut stack);
                    发(操作::建字典(ins.a), u, vec![类::Dyn], false, true, stid,
                       &mut stack, &mut 下一值);
                }
                x if x == op::BUILD_SLICE => {
                    let cnt = ((ins.a & 1).min(1) + ((ins.a >> 1) & 1) + ((ins.a >> 2) & 1)) as usize;
                    let u = popn(cnt, &mut stack);
                    发(操作::建切片(ins.a), u, vec![类::Dyn], false, true, stid,
                       &mut stack, &mut 下一值);
                }
                x if x == op::GET_ATTR => {
                    let u = popn(1, &mut stack);
                    发(操作::取属性(ins.a), u, vec![类::Dyn], false, true, stid,
                       &mut stack, &mut 下一值);
                }
                x if x == op::SET_ATTR => {
                    let u = popn(2, &mut stack);
                    发(操作::设属性(ins.a), u, vec![], true, true, stid,
                       &mut stack, &mut 下一值);
                }
                x if x == op::GET_ITEM => {
                    let u = popn(2, &mut stack);
                    发(操作::取项, u, vec![类::Dyn], false, true, stid,
                       &mut stack, &mut 下一值);
                }
                x if x == op::SET_ITEM => {
                    let u = popn(3, &mut stack);
                    发(操作::设项, u, vec![], true, true, stid,
                       &mut stack, &mut 下一值);
                }
                x if x == op::SETITEM_FF || x == op::SETITEM_GG => {
                    let (a, b) = (操作::读槽(ins.a), 操作::读槽(ins.b));
                    let (a, b) = if x == op::SETITEM_FF {
                        (a, b)
                    } else {
                        (操作::读全局(ins.a), 操作::读全局(ins.b))
                    };
                    发(a, vec![], vec![类::Dyn], false, true, stid,
                       &mut stack, &mut 下一值);
                    发(b, vec![], vec![类::Dyn], false, true, stid,
                       &mut stack, &mut 下一值);
                    let u = popn(3, &mut stack);
                    发(操作::设项, u, vec![], true, true, stid,
                       &mut stack, &mut 下一值);
                }
                x if x == op::GET_ITER => {
                    let u = popn(1, &mut stack);
                    发(操作::取迭代器, u, vec![类::Dyn], false, true, stid,
                       &mut stack, &mut 下一值);
                }
                x if x == op::FOR_ITER => {
                    let it = stack.last().cloned().unwrap_or_else(|| 新值(类::Dyn, &mut 下一值));
                    let 栈深旧 = stack.len();
                    let 定们 = 发(操作::迭代下一个(ins.a), vec![it], vec![类::I64, 类::Dyn],
                                   false, true, stid, &mut stack, &mut 下一值);
                    stack.truncate(栈深旧); // 迭代下一个的两个结果不进字节码栈
                    let (继, 值v) = (定们[0].clone(), 定们[1].clone());
                    let t = ins.a as usize;
                    let next_b = pc_to_block.get(pc + 1).copied().unwrap_or(0);
                    let tgt_b = pc_to_block.get(t).copied().unwrap_or(0);
                    终结项 = 终结::条件跳 { 条件: 继, 真: next_b, 假: tgt_b };
                    let mut 真栈 = stack.clone();
                    真栈.push(值v);
                    边们.push((next_b, 适配栈(&真栈, 入口高度[next_b])));
                    // 迭代结束：迭代器弹出
                    let mut 假栈 = stack.clone();
                    假栈.pop();
                    边们.push((tgt_b, 适配栈(&假栈, 入口高度[tgt_b])));
                    结束 = true;
                }
                x if x == op::UNPACK => {
                    let u = popn(1, &mut stack);
                    let 数 = ins.a.max(0) as usize;
                    let 新类 = vec![类::Dyn; 数];
                    发(操作::解包(ins.a, ins.b), u, 新类, false, true, stid,
                       &mut stack, &mut 下一值);
                }
                x if x == op::LIST_APPEND => {
                    let u = popn(2, &mut stack);
                    发(操作::列表追加, u, vec![类::Dyn], true, true, stid,
                       &mut stack, &mut 下一值);
                }
                x if x == op::BUILD_CLASS => {
                    let base = if ins.b != 0 { 1 } else { 0 };
                    let total = (1 + ins.a + base) as usize;
                    let u = popn(total, &mut stack);
                    发(操作::建类(ins.a, ins.b), u, vec![类::Dyn], false, true, stid,
                       &mut stack, &mut 下一值);
                }
                x if x == op::BUILD_RECORD => {
                    let d = (ins.a - ins.b).max(0);
                    let total = (1 + ins.a + d) as usize;
                    let u = popn(total, &mut stack);
                    发(操作::建记录(ins.a, ins.b), u, vec![类::Dyn], false, true, stid,
                       &mut stack, &mut 下一值);
                }
                x if x == op::IMPORT => {
                    发(操作::导入(ins.a, ins.b, ins.c), vec![], vec![类::Dyn],
                       true, true, stid, &mut stack, &mut 下一值);
                }
                x if x == op::STORE_LAST => {
                    let u = popn(1, &mut stack);
                    发(操作::存最后值, u, vec![], true, false, None,
                       &mut stack, &mut 下一值);
                }
                x if x == op::SETUP_LOOP => {
                    发(操作::进入循环块(ins.a, ins.b), vec![], vec![], true, false, None,
                       &mut stack, &mut 下一值);
                }
                x if x == op::POP_BLOCK => {
                    发(操作::退出块, vec![], vec![], true, false, None,
                       &mut stack, &mut 下一值);
                }
                x if x == op::BREAK_LOOP => {
                    发(操作::中断循环, vec![], vec![], true, false, None,
                       &mut stack, &mut 下一值);
                    let 目标 = succ[pc].iter().next().copied()
                        .and_then(|t| pc_to_block.get(t).copied())
                        .unwrap_or(0);
                    终结项 = 终结::跳(目标);
                    边们.push((目标, 适配栈(&stack, 入口高度[目标])));
                    结束 = true;
                }
                x if x == op::CONTINUE_LOOP => {
                    发(操作::继续循环, vec![], vec![], true, false, None,
                       &mut stack, &mut 下一值);
                    let 目标 = succ[pc].iter().next().copied()
                        .and_then(|t| pc_to_block.get(t).copied())
                        .unwrap_or(0);
                    终结项 = 终结::跳(目标);
                    边们.push((目标, 适配栈(&stack, 入口高度[目标])));
                    结束 = true;
                }
                x if x == op::LOOP_SETUP => {
                    let u = popn(1, &mut stack);
                    发(操作::设循环次数(ins.a), u, vec![], false, true, stid,
                       &mut stack, &mut 下一值);
                }
                x if x == op::SETUP_TRY => {
                    发(操作::进入异常块(ins.a, ins.b, ins.c), vec![], vec![], true, false, None,
                       &mut stack, &mut 下一值);
                }
                x if x == op::POP_TRY => {
                    发(操作::退出异常块, vec![], vec![], true, false, None,
                       &mut stack, &mut 下一值);
                }
                x if x == op::CHECK_SIGNAL => {
                    let top = stack.last().cloned().unwrap_or_else(|| 新值(类::Dyn, &mut 下一值));
                    let cond = 发(操作::检查信号(ins.a), vec![top], vec![类::I64], true, true, stid,
                                  &mut stack, &mut 下一值);
                    stack.pop();
                    let condv = cond.into_iter().next().unwrap();
                    let t = ins.a as usize;
                    let next_b = pc_to_block.get(pc + 1).copied().unwrap_or(0);
                    let tgt_opt = pc_to_block
                        .get(t)
                        .copied()
                        .filter(|&x| x != usize::MAX);
                    if let Some(tgt_b) = tgt_opt {
                        终结项 = 终结::条件跳 { 条件: condv, 真: tgt_b, 假: next_b };
                        边们.push((next_b, 适配栈(&stack, 入口高度[next_b])));
                        边们.push((tgt_b, 适配栈(&stack, 入口高度[tgt_b])));
                    } else {
                        // 信号借道目标静态不可达（该路径没有实际信号）：只留正常后继
                        终结项 = 终结::跳(next_b);
                        边们.push((next_b, 适配栈(&stack, 入口高度[next_b])));
                    }
                    结束 = true;
                }
                x if x == op::THROW => {
                    let u = if ins.a == 1 { vec![] } else { popn(1, &mut stack) };
                    发(操作::抛出(ins.a), u, vec![], true, true, stid,
                       &mut stack, &mut 下一值);
                    let st = *stid.as_ref().unwrap();
                    终结项 = 终结::异常转交(st);
                    结束 = true;
                }
                x if x == op::MATCH_EXC => {
                    let cond = popn(1, &mut stack);
                    let exc = stack.last().cloned().unwrap_or_else(|| 新值(类::Dyn, &mut 下一值));
                    let mut u = vec![exc];
                    u.extend(cond);
                    发(操作::匹配异常, u, vec![类::Dyn], false, true, stid,
                       &mut stack, &mut 下一值);
                }
                x if x == op::END_FINALLY => {
                    发(操作::结束Finally, vec![], vec![], true, false, None,
                       &mut stack, &mut 下一值);
                }
                x if x == op::HALT => {
                    终结项 = 终结::停机;
                    结束 = true;
                }
                x if x == 49 => {
                    return Err(format!(
                        "IR 提升失败：字节码含已退役的 METHOD_CALL（指令 49，代码块 #{}「{}」）",
                        代码号, code.name
                    ));
                }
                other => {
                    return Err(format!(
                        "IR 提升失败：字节码含未知指令 {}（代码块 #{}「{}」PC {}）",
                        other, 代码号, code.name, pc
                    ));
                }
            }
            if 结束 {
                break;
            }
        }
        if !结束 {
            // 落出块尾（正常应接下一个块起点；否则函数末尾返回）
            let last = *pcs.last().unwrap();
            if let Some(&next_b) = pc_to_block.get(last + 1) {
                if next_b != usize::MAX && next_b != block_id {
                    终结项 = 终结::跳(next_b);
                    边们.push((next_b, 适配栈(&stack, 入口高度[next_b])));
                } else {
                    终结项 = 终结::返回(None);
                }
            } else {
                终结项 = 终结::返回(None);
            }
        }
        blocks[b].指令 = instrs;
        blocks[b].终结 = 终结项;
        出边[b] = 边们;
    }

    // ---- 填 phi 操作数 ----
    for b in 0..blocks.len() {
        let h = 入口高度[b];
        if h <= 0 {
            continue;
        }
        let mut 入: Vec<(usize, usize, Vec<值>)> = Vec::new();
        for from in 0..blocks.len() {
            for (ei, (to, st)) in 出边[from].iter().enumerate() {
                if *to == b {
                    if let Some(stk) = st {
                        if stk.len() as i64 == h {
                            入.push((from, ei, stk.clone()));
                        }
                    }
                }
            }
        }
        if 入.is_empty() {
            continue;
        }
        入.sort_by_key(|(f, e, _)| (*f, *e));
        // 块开头 h 个 phi 指令
        let phi_n = blocks[b].指令.iter().take_while(|i| i.操作 == 操作::合并).count();
        if phi_n == h as usize {
            for slot in 0..h as usize {
                let mut outs = Vec::new();
                for (_, _, stk) in &入 {
                    outs.push(stk[slot].clone());
                }
                blocks[b].指令[slot].使用 = outs;
            }
        }
    }

    let pc表 = (0..n)
        .map(|i| {
            if heights[i] >= 0 {
                步信息 {
                    高度: heights[i],
                    后继: succ[i].iter().copied().collect(),
                    块: pc_to_block[i],
                    高度多态: ambig[i],
                }
            } else {
                步信息 { 高度: -1, 后继: Vec::new(), 块: usize::MAX, 高度多态: false }
            }
        })
        .collect();

    Ok(函数 {
        代码号,
        名称: code.name.clone(),
        参数数: code.params.len(),
        局部槽数: code.nlocals,
        单元数: code.cellvars.len(),
        自由变量数: code.freevars.len(),
        源pc数: n,
        块: blocks,
        状态表,
        pc表,
    })
}

/// 把一条边的出栈值适配到目标块入口高度（不等时返回 None，交给多态处理）。
fn 适配栈(stack: &[值], 目标高: i64) -> Option<Vec<值>> {
    if 目标高 < 0 {
        return None;
    }
    if stack.len() as i64 == 目标高 {
        return Some(stack.to_vec());
    }
    if stack.len() as i64 > 目标高 {
        // 正常路径（signal 出口会截栈），截到目标高度
        return Some(stack[..目标高 as usize].to_vec());
    }
    None
}
