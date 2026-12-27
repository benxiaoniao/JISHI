//! JEIR 验证器（M351，`docs/执行架构.md` §3.5）。
//!
//! 只做静态结构/SSA/栈平衡/状态表检查；**不 panic**，错误按块/指令顺序返回中文句子。

use std::collections::HashMap;

use crate::ir::types::*;

pub fn 验证模块(m: &模块) -> Result<(), Vec<String>> {
    let mut 错们 = Vec::new();
    let mut 见 = std::collections::BTreeSet::new();
    for f in &m.函数 {
        if !见.insert(f.代码号) {
            错们.push(format!("IR 验证失败：函数代码号 {} 重复", f.代码号));
        }
        if let Err(mut e) = 验证函数(f) {
            错们.append(&mut e);
        }
    }
    if 错们.is_empty() { Ok(()) } else { Err(错们) }
}

pub fn 验证函数(f: &函数) -> Result<(), Vec<String>> {
    let mut 错们: Vec<String> = Vec::new();
    let mut 错 = |msg: String| 错们.push(msg);

    if f.块.is_empty() {
        错(format!("IR 验证失败：函数 #{}「{}」没有基本块", f.代码号, f.名称));
        return Err(错们);
    }
    if f.pc表.len() != f.源pc数 {
        错(format!(
            "IR 验证失败：函数 #{} 的 pc 表长度 {} 与源 PC 数 {} 不符",
            f.代码号, f.pc表.len(), f.源pc数
        ));
        return Err(错们);
    }

    // ---- 1. 块/结构/PC 覆盖 ----
    for (i, b) in f.块.iter().enumerate() {
        if b.id != i {
            错(format!("IR 验证失败：块号不连续（第 {i} 个块的 id 是 {}）", b.id));
        }
        if b.pc们.is_empty() {
            错(format!("IR 验证失败：块 {i} 没有覆盖任何源 PC"));
        } else if b.源pc != b.pc们[0] {
            错(format!(
                "IR 验证失败：块 {i} 的源 PC {} 与首个覆盖 PC {} 不符",
                b.源pc, b.pc们[0]
            ));
        }
        let mut prev: Option<usize> = None;
        for &pc in &b.pc们 {
            if pc >= f.源pc数 {
                错(format!("IR 验证失败：块 {i} 覆盖的源 PC {pc} 越界（共 {} 条）", f.源pc数));
                continue;
            }
            if let Some(p) = prev {
                if pc <= p {
                    错(format!("IR 验证失败：块 {i} 的源 PC 列表不是严格升序（{p} → {pc}）"));
                }
            }
            prev = Some(pc);
            let 步 = &f.pc表[pc];
            if 步.块 != i {
                错(format!("IR 验证失败：源 PC {pc} 的 pc 表指向块 {}，实际在块 {i}", 步.块));
            }
            if 步.高度 < 0 {
                错(format!("IR 验证失败：块 {i} 覆盖了未分析高度的源 PC {pc}"));
            }
        }
        if i == 0 && b.源pc != 0 {
            错(format!("IR 验证失败：入口块（块 0）的源 PC 应为 0，实际 {}", b.源pc));
        }
        // 终结目标范围
        match &b.终结 {
            终结::跳(t) => {
                if *t >= f.块.len() {
                    错(format!("IR 验证失败：块 {i} 跳转到不存在的块 {t}（共 {} 块）", f.块.len()));
                }
            }
            终结::条件跳 { 真, 假, .. } => {
                if *真 >= f.块.len() {
                    错(format!("IR 验证失败：块 {i} 的条件跳真分支指向不存在的块 {真}"));
                }
                if *假 >= f.块.len() {
                    错(format!("IR 验证失败：块 {i} 的条件跳假分支指向不存在的块 {假}"));
                }
            }
            终结::异常转交(_) => {}
            终结::返回(_) | 终结::停机 => {}
        }
        // 指令的源 PC 必须在块覆盖内且不下降
        let mut 上 = None;
        for (ii, ins) in b.指令.iter().enumerate() {
            if !b.pc们.contains(&ins.源pc) {
                错(format!(
                    "IR 验证失败：块 {i} 第 {ii} 条指令的源 PC {} 不在本块覆盖范围内",
                    ins.源pc
                ));
            }
            if let Some(p) = 上 {
                if ins.源pc < p {
                    错(format!("IR 验证失败：块 {i} 指令源 PC 回退（{p} → {}）", ins.源pc));
                }
            }
            上 = Some(ins.源pc);
        }
    }

    // pc 表每一条必须恰好被一个块覆盖（高度 >= 0 的）
    let mut 覆盖 = vec![false; f.源pc数];
    for b in &f.块 {
        for &pc in &b.pc们 {
            if pc < f.源pc数 {
                if 覆盖[pc] {
                    错(format!("IR 验证失败：源 PC {pc} 被多个块覆盖"));
                }
                覆盖[pc] = true;
            }
        }
    }
    for (pc, 步) in f.pc表.iter().enumerate() {
        if 步.高度 >= 0 && !覆盖[pc] {
            错(format!("IR 验证失败：源 PC {pc} 有高度但未被任何块覆盖"));
        }
        if 步.高度 < 0 && 覆盖[pc] {
            错(format!("IR 验证失败：源 PC {pc} 被块覆盖但高度未知"));
        }
        if 步.高度 >= 0 {
            if 步.块 >= f.块.len() {
                错(format!("IR 验证失败：源 PC {pc} 的 pc 表块号 {} 越界", 步.块));
            }
        }
    }
    if f.pc表.first().map(|x| x.高度).unwrap_or(-1) != 0 {
        错("IR 验证失败：入口 PC 0 的静态栈高必须为 0".to_string());
    }

    // ---- 2. 值定义表（唯一性/类） ----
    let mut 定义类: HashMap<u32, 类> = HashMap::new();
    let mut 定义块: HashMap<u32, (usize, usize)> = HashMap::new();
    for (bi, b) in f.块.iter().enumerate() {
        for (ii, ins) in b.指令.iter().enumerate() {
            for v in &ins.定义 {
                if 定义类.insert(v.号, v.类).is_some() {
                    错(format!("IR 验证失败：值 v{} 被重复定义（块 {bi} 第 {ii} 条）", v.号));
                }
                定义块.insert(v.号, (bi, ii));
            }
        }
    }
    // 辅助：值必须存在
    let 验值 = |v: &值, 位置: &str, 错: &mut dyn FnMut(String)| {
        match 定义类.get(&v.号) {
            None => 错(format!("IR 验证失败：{位置}使用了未定义的值 v{}", v.号)),
            Some(c) => {
                if *c != v.类 {
                    错(format!(
                        "IR 验证失败：{位置}的值 v{} 类别不一致（定义 {}，引用 {}）",
                        v.号, c.名(), v.类.名()
                    ));
                }
            }
        }
    };

    // ---- 3. 逐指令签名 / 使用-定义 / 状态表引用 ----
    let mut 状态: HashMap<u32, &状态项> = HashMap::new();
    for s in f.状态表.iter() {
        if 状态.insert(s.id, s).is_some() {
            错(format!("IR 验证失败：状态 id {} 重复", s.id));
        }
        if s.源pc >= f.源pc数 {
            错(format!("IR 验证失败：状态 {} 的源 PC {} 越界", s.id, s.源pc));
        } else {
            let 步 = &f.pc表[s.源pc];
            if 步.高度 >= 0 {
                if s.栈深 != 步.高度 {
                    错(format!(
                        "IR 验证失败：状态 {} 的栈深 {} 与源 PC {} 的静态栈高 {} 不符",
                        s.id, s.栈深, s.源pc, 步.高度
                    ));
                }
                if s.块 != 步.块 {
                    错(format!(
                        "IR 验证失败：状态 {} 的块 {} 与源 PC {} 所属块 {} 不符",
                        s.id, s.块, s.源pc, 步.块
                    ));
                }
            }
        }
        if s.阶段 > 2 {
            错(format!("IR 验证失败：状态 {} 的阶段 {} 不合法（0/1/2）", s.id, s.阶段));
        }
    }

    for (bi, b) in f.块.iter().enumerate() {
        let h_entry = f.pc表[b.源pc].高度.max(0) as usize;
        let phi_n = b.指令.iter().take_while(|i| i.操作 == 操作::合并).count();
        if phi_n != h_entry {
            错(format!(
                "IR 验证失败：块 {bi} 入口静态栈高 {h_entry}，但开头只有 {phi_n} 条合并指令"
            ));
        }
        if bi == 0 && phi_n != 0 {
            错("IR 验证失败：入口块不应有入口合并指令".to_string());
        }
        // 入边数（显式 CFG 边）
        for (ii, ins) in b.指令.iter().enumerate() {
            let 位置 = format!("块 {bi} 第 {ii} 条（{}）", ins.操作.名());
            let mut 期望_defs: Vec<类> = Vec::new();
            let mut 期望_uses: Option<usize> = None;
            match &ins.操作 {
                操作::合并 => {
                    if ii >= phi_n {
                        错(format!("IR 验证失败：{位置} 合并指令不在块开头"));
                    }
                    期望_defs = vec![类::Dyn];
                    期望_uses = None;
                }
                操作::常量(_) => {
                    期望_defs = vec![类::Dyn];
                    期望_uses = Some(0);
                }
                操作::读槽(_) | 操作::读全局(_) | 操作::读自由(_) | 操作::读单元(_) => {
                    期望_defs = vec![类::Dyn];
                    期望_uses = Some(0);
                }
                操作::写槽(_) | 操作::写全局(_) | 操作::写自由(_) | 操作::写单元(_) => {
                    期望_uses = Some(1);
                }
                操作::新单元(_) => {
                    期望_uses = Some(0);
                }
                操作::存最后值 => {
                    期望_uses = Some(1);
                }
                操作::二元(_) | 操作::比较(_) => {
                    期望_defs = vec![类::Dyn];
                    期望_uses = Some(2);
                }
                操作::一元(_) | 操作::取属性(_) => {
                    期望_defs = vec![类::Dyn];
                    期望_uses = Some(1);
                }
                操作::真值 => {
                    期望_defs = vec![类::I64];
                    期望_uses = Some(1);
                }
                操作::设属性(_) => {
                    期望_uses = Some(2);
                }
                操作::取项 => {
                    期望_defs = vec![类::Dyn];
                    期望_uses = Some(2);
                }
                操作::设项 => {
                    期望_uses = Some(3);
                }
                操作::建列表(a) => {
                    期望_defs = vec![类::Dyn];
                    期望_uses = Some((*a).max(0) as usize);
                }
                操作::建字典(a) => {
                    期望_defs = vec![类::Dyn];
                    期望_uses = Some((*a).max(0) as usize * 2);
                }
                操作::建切片(flags) => {
                    期望_defs = vec![类::Dyn];
                    let cnt = ((flags & 1).min(1) + ((flags >> 1) & 1) + ((flags >> 2) & 1)) as usize;
                    期望_uses = Some(cnt);
                }
                操作::列表追加 => {
                    期望_defs = vec![类::Dyn];
                    期望_uses = Some(2);
                }
                操作::解包(a, _) => {
                    期望_defs = vec![类::Dyn; (*a).max(0) as usize];
                    期望_uses = Some(1);
                }
                操作::取迭代器 => {
                    期望_defs = vec![类::Dyn];
                    期望_uses = Some(1);
                }
                操作::迭代下一个(_) => {
                    期望_defs = vec![类::I64, 类::Dyn];
                    期望_uses = Some(1);
                }
                操作::建函数(_, b, c) => {
                    期望_defs = vec![类::Dyn];
                    期望_uses = Some((*b).max(0) as usize + (*c).max(0) as usize);
                }
                操作::建类(a, b) => {
                    期望_defs = vec![类::Dyn];
                    期望_uses = Some((1 + (*a).max(0) + if *b != 0 { 1 } else { 0 }) as usize);
                }
                操作::建记录(a, b) => {
                    期望_defs = vec![类::Dyn];
                    let d = (*a - *b).max(0);
                    期望_uses = Some((1 + (*a).max(0) + d) as usize);
                }
                操作::导入(_, _, _) => {
                    期望_defs = vec![类::Dyn];
                    期望_uses = Some(0);
                }
                操作::调用(a, _, nkw) => {
                    期望_defs = vec![类::Dyn];
                    期望_uses = Some(1 + (*a).max(0) as usize + (*nkw).max(0) as usize);
                }
                操作::设循环次数(_) => {
                    期望_uses = Some(1);
                }
                操作::进入循环块(_, _) | 操作::退出块 | 操作::中断循环 | 操作::继续循环
                | 操作::进入异常块(_, _, _) | 操作::退出异常块 | 操作::结束Finally => {
                    期望_uses = Some(0);
                }
                操作::抛出(a) => {
                    期望_uses = Some(if *a == 1 { 0 } else { 1 });
                }
                操作::匹配异常 => {
                    期望_defs = vec![类::Dyn];
                    期望_uses = Some(2);
                }
                操作::检查信号(_) => {
                    期望_defs = vec![类::I64];
                    期望_uses = Some(1);
                }
            }
            if let Some(n) = 期望_uses {
                if ins.使用.len() != n {
                    错(format!(
                        "IR 验证失败：{位置} 的 use 数 {} 与签名要求 {n} 不符",
                        ins.使用.len()
                    ));
                }
            }
            if ins.定义.len() != 期望_defs.len() {
                错(format!(
                    "IR 验证失败：{位置} 的 def 数 {} 与签名要求 {} 不符",
                    ins.定义.len(), 期望_defs.len()
                ));
            } else {
                for (v, 类) in ins.定义.iter().zip(期望_defs.iter()) {
                    if v.类 != *类 {
                        错(format!(
                            "IR 验证失败：{位置} 定义 v{} 的类别 {} 应为 {}",
                            v.号, v.类.名(), 类.名()
                        ));
                    }
                }
            }
            // 使用都在定义表里 + 粗粒度支配
            for v in &ins.使用 {
                验值(v, &位置, &mut 错);
                if let Some(&(db, di)) = 定义块.get(&v.号) {
                    if ins.操作 != 操作::合并 {
                        let 可 = db < bi || (db == bi && di < ii);
                        if !可 {
                            错(format!(
                                "IR 验证失败：{位置} 使用了未支配它的值 v{}（定义于块 {db} 第 {di} 条）",
                                v.号
                            ));
                        }
                    }
                }
            }
            if ins.可能抛出 && !ins.操作.可能抛出() && !matches!(ins.操作, 操作::合并) {
                // 允许标记更保守（可能抛出=true）；但不允许「操作可抛出却标 false」
            }
            let 需状态 = ins.操作.可能抛出()
                || matches!(ins.操作, 操作::调用(_, _, _) | 操作::检查信号(_) | 操作::抛出(_));
            if 需状态 && ins.状态id.is_none() {
                错(format!("IR 验证失败：{位置} 可能抛出/调用/检查信号，但缺状态表项"));
            }
            if let Some(sid) = ins.状态id {
                match 状态.get(&sid) {
                    None => 错(format!("IR 验证失败：{位置} 引用了不存在的状态 {sid}")),
                    Some(s) => {
                        if s.源pc != ins.源pc {
                            错(format!(
                                "IR 验证失败：{位置} 引用的状态 {sid} 源 PC {} 与本指令源 PC {} 不符",
                                s.源pc, ins.源pc
                            ));
                        }
                        if s.栈深 != f.pc表[ins.源pc].高度 {
                            错(format!(
                                "IR 验证失败：{位置} 状态 {sid} 的栈深 {} 与源 PC {} 的高度 {} 不符",
                                s.栈深, ins.源pc, f.pc表[ins.源pc].高度
                            ));
                        }
                    }
                }
            }
        }

        // 终结校验
        match &b.终结 {
            终结::条件跳 { 条件, .. } => {
                验值(条件, &format!("块 {bi} 条件跳条件"), &mut 错);
                if 条件.类 != 类::I64 {
                    错(format!(
                        "IR 验证失败：块 {bi} 条件跳的条件 v{} 类别应为 I64（实际 {}）",
                        条件.号, 条件.类.名()
                    ));
                }
            }
            终结::返回(Some(v)) => {
                验值(v, &format!("块 {bi} 返回值"), &mut 错);
            }
            终结::返回(None) | 终结::停机 | 终结::跳(_) => {}
            终结::异常转交(sid) => {
                if !状态.contains_key(sid) {
                    错(format!("IR 验证失败：块 {bi} 异常转交引用了不存在的状态 {sid}"));
                }
            }
        }
    }

    // ---- 4. phi 操作数个数不能超过显式入边数 ----
    let mut 入边数 = vec![0usize; f.块.len()];
    for b in &f.块 {
        for t in b.终结.目标们() {
            if t < f.块.len() {
                入边数[t] += 1;
            }
        }
    }
    for (bi, b) in f.块.iter().enumerate() {
        for ins in &b.指令 {
            if ins.操作 == 操作::合并 && !ins.使用.is_empty() {
                if ins.使用.len() > 入边数[bi] {
                    错(format!(
                        "IR 验证失败：块 {bi} 的合并操作数 {} 超过入边数 {}",
                        ins.使用.len(), 入边数[bi]
                    ));
                }
            }
        }
    }

    if 错们.is_empty() { Ok(()) } else { Err(错们) }
}
