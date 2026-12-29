//! Tier 2 数值特化计划（M356）：
//! 反馈稳定的纯数值函数 → 带守卫的拆箱数值 IR（`i64` / `f64` / 布尔 0-1）。
//!
//! 契约见 `docs/执行架构.md` §5.4：
//! * **只做有反馈证据的**：入参形来自调用点观测（连续同形达到阈值才升级）；
//! * **每条特化都带守卫**：入参类型 / i64 范围、未赋值局部槽、整数溢出、
//!   整数除零与 `min/-1`、浮点除零；守卫失败 → 记状态/守卫号 → 去优化回解释器；
//! * **纯函数子集**：本计划只收「无调用、无全局、无引用/容器/异常」的函数，
//!   所以去优化时可安全丢弃本次执行、让解释器从入口重跑（精确语义）。
//!
//! 计划被两个后端消费（`x64.rs` / `arm64.rs` 的 `编译数值字节`）；值驻留在
//! 8 字节数值槽（`raw_vals` / `raw_locals`），操作数进寄存器运算。

use crate::ir::types as irt;
use crate::Val;

/// 数值特化形（布尔在数值平面里用 0/1 存）。
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum 形 {
    整,
    浮,
    布尔,
}

impl 形 {
    pub fn 名(self) -> &'static str {
        match self {
            形::整 => "整数",
            形::浮 => "浮点",
            形::布尔 => "布尔",
        }
    }
}

/// 从运行时值取形（只有整数/浮点/布尔可特化；其余返回 None）。
pub fn 形从值(v: &Val) -> Option<形> {
    match v {
        Val::Int(_) => Some(形::整),
        Val::Float(_) => Some(形::浮),
        Val::Bool(_) => Some(形::布尔),
        _ => None,
    }
}

/// `JISHI_FORCE_DEOPT` 编译期注入模式：无 / 全部守卫（每个首次到达一次） /
/// 仅指定状态号（首次到达一次）。
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum 强制模式 {
    无,
    全部,
    指定(u32),
}

/// 一个守卫点（按编译顺序；状态 ID 来自所属 IR 指令的 `状态id`）。
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct 守卫描述 {
    pub 状态: u32,
    pub 种类: &'static str,
}

/// 常量（入口一次性装入数值槽）。
#[derive(Clone, Copy, Debug, PartialEq)]
pub enum 常量值 {
    整(i64),
    浮(u64), // f64 bits
    布尔(bool),
}

#[derive(Clone, Debug)]
pub enum 数值指令 {
    读槽 {
        slot: i64,
        dst: u32,
        形: 形,
        状态: u32,
        守卫: Option<u32>,
    },
    写槽 {
        slot: i64,
        src: u32,
    },
    二元 {
        op: i64,
        左: u32,
        右: u32,
        左形: 形,
        右形: 形,
        结果形: 形,
        dst: u32,
        状态: u32,
        守卫: Option<u32>,
    },
    一元 {
        op: i64,
        源: u32,
        源形: 形,
        结果形: 形,
        dst: u32,
        状态: u32,
        守卫: Option<u32>,
    },
    比较 {
        op: i64,
        左: u32,
        右: u32,
        左形: 形,
        右形: 形,
        dst: u32,
        状态: u32,
    },
    真值 {
        源: u32,
        源形: 形,
        dst: u32,
    },
}

#[derive(Clone, Debug)]
pub enum 数值终结 {
    跳(usize),
    条件跳 {
        值: u32,
        形: 形,
        真: usize,
        假: usize,
    },
    条件跳比较 {
        op: i64,
        左: u32,
        右: u32,
        左形: 形,
        右形: 形,
        真: usize,
        假: usize,
    },
    返回 {
        值: u32,
        形: 形,
    },
}

#[derive(Clone, Debug)]
pub struct 数值块 {
    pub id: usize,
    pub 源pc: u32,
    pub 指令: Vec<数值指令>,
    pub 终结: 数值终结,
}

#[derive(Clone, Debug)]
pub struct 数值计划 {
    /// `(局部槽号, 期望形, 守卫状态号)`；入口先逐个校验并装入数值局部槽。
    pub 参数: Vec<(i64, 形, u32)>,
    pub 常量们: Vec<(u32, 常量值)>,
    pub 块: Vec<数值块>,
    /// 守卫描述（下标 0 起；全局守卫号 = 守卫基 + 下标 + 1）。
    pub 守卫们: Vec<守卫描述>,
    pub n_vals: usize,
    pub n_locals: usize,
}

/// 把常量池值转成数值常量（只收能塞进 i64 的整数 / 浮点 / 布尔）。
fn 取常量(v: &Val) -> Option<常量值> {
    match v {
        Val::Int(i) => {
            let x = i.get();
            if x < i64::MIN as i128 || x > i64::MAX as i128 {
                None
            } else {
                Some(常量值::整(x as i64))
            }
        }
        Val::Float(f) => Some(常量值::浮(f.to_bits())),
        Val::Bool(b) => Some(常量值::布尔(*b)),
        _ => None,
    }
}

fn 状态号(ins: &irt::指令) -> u32 {
    ins.状态id.unwrap_or(ins.源pc as u32)
}

/// 从语义 IR 构建数值特化计划；不在子集内/反馈形不足 → `Err(原因)`（退回 Tier 1）。
pub fn 建计划(
    ir: &irt::函数,
    参数形: &[形],
    param_local: &[i64],
    常量们: &[Val],
) -> Result<数值计划, String> {
    建计划_选(ir, 参数形, param_local, 常量们, false)
}

/// M360：AOT-PGO 用的计划构建 —— 额外做 `必赋值` 数据流消掉冗余「读槽未赋值」守卫。
/// 语义不变（只在所有前驱路径都写过该槽的读点去掉检查）；Tier 2 JIT 仍用原口径，
/// 保持 M356 守卫种类全覆盖判据。
pub fn 建计划_pgo(
    ir: &irt::函数,
    参数形: &[形],
    param_local: &[i64],
    常量们: &[Val],
) -> Result<数值计划, String> {
    建计划_选(ir, 参数形, param_local, 常量们, true)
}

fn 建计划_选(
    ir: &irt::函数,
    参数形: &[形],
    param_local: &[i64],
    常量们: &[Val],
    消守卫: bool,
) -> Result<数值计划, String> {
    if ir.块.is_empty() {
        return Err("没有基本块".to_string());
    }
    if 参数形.len() != ir.参数数 || param_local.len() < ir.参数数 {
        return Err("参数形与形参个数不符".to_string());
    }
    let 块数 = ir.块.len();
    let n_locals = ir.局部槽数;
    let mut 最大 = -1i64;
    for (i, b) in ir.块.iter().enumerate() {
        if b.id != i {
            return Err(format!("块号不连续（第 {i} 块 id={}）", b.id));
        }
        for ins in &b.指令 {
            for v in ins.定义.iter().chain(ins.使用.iter()) {
                最大 = 最大.max(v.号 as i64);
            }
        }
        if let irt::终结::条件跳 { 条件, .. } = &b.终结 {
            最大 = 最大.max(条件.号 as i64);
        }
        if let irt::终结::返回(Some(v)) = &b.终结 {
            最大 = 最大.max(v.号 as i64);
        }
    }
    let n_vals = if 最大 >= 0 { (最大 + 1) as usize } else { 0 };

    // 参数槽 → 形
    let mut 局部形: Vec<Option<形>> = vec![None; n_locals];
    let mut 是参数槽 = vec![false; n_locals];
    for (i, &slot) in param_local.iter().take(ir.参数数).enumerate() {
        if slot < 0 || (slot as usize) >= n_locals {
            return Err(format!("形参局部槽 {slot} 越界"));
        }
        let s = slot as usize;
        是参数槽[s] = true;
        match 局部形[s] {
            None => 局部形[s] = Some(参数形[i]),
            Some(旧) if 旧 == 参数形[i] => {}
            _ => return Err("两个形参共用同一局部槽且形不同".to_string()),
        }
    }

    // 值定义所在位置与操作（用于第二遍 lowering）
    let mut 值形: Vec<Option<形>> = vec![None; n_vals];

    // ---- 类型不动点：局部槽形 ← 写槽源；SSA 形 ← 指令 ----
    for _ in 0..(n_vals + n_locals + 4) {
        let mut 变 = false;
        for b in &ir.块 {
            for ins in &b.指令 {
                match &ins.操作 {
                    irt::操作::常量(c) => {
                        let idx = *c as usize;
                        let v = 常量们.get(idx).and_then(取常量)
                            .ok_or_else(|| format!("常量 {c} 不是可特化数值或越界"))?;
                        let 形 = match v {
                            常量值::整(_) => 形::整,
                            常量值::浮(_) => 形::浮,
                            常量值::布尔(_) => 形::布尔,
                        };
                        let dst = ins.定义[0].号 as usize;
                        if 值形[dst] != Some(形) {
                            值形[dst] = Some(形);
                            变 = true;
                        }
                    }
                    irt::操作::读槽(slot) => {
                        let s = *slot as usize;
                        let Some(f) = 局部形.get(s).and_then(|x| *x) else { continue };
                        let dst = ins.定义[0].号 as usize;
                        if 值形[dst] != Some(f) {
                            值形[dst] = Some(f);
                            变 = true;
                        }
                    }
                    irt::操作::写槽(slot) => {
                        let src = ins.使用[0].号 as usize;
                        let Some(f) = 值形[src] else { continue };
                        let s = *slot as usize;
                        match 局部形[s] {
                            None => {
                                局部形[s] = Some(f);
                                变 = true;
                            }
                            Some(旧) if 旧 != f => {
                                return Err(format!("局部槽 {slot} 被写入不同形（{} 与 {}）", 旧.名(), f.名()));
                            }
                            _ => {}
                        }
                    }
                    irt::操作::二元(op) => {
                        let l = 值形[ins.使用[0].号 as usize];
                        let r = 值形[ins.使用[1].号 as usize];
                        if let (Some(lf), Some(rf)) = (l, r) {
                            if lf == 形::布尔 || rf == 形::布尔 || !(0..=5).contains(op) {
                                continue;
                            }
                            if matches!(*op, 4 | 5) && (lf == 形::浮 || rf == 形::浮) {
                                return Err("浮点 // % 交给 Tier 1".to_string());
                            }
                            let res = if *op == 3 || lf == 形::浮 || rf == 形::浮 { 形::浮 } else { 形::整 };
                            let dst = ins.定义[0].号 as usize;
                            if 值形[dst] != Some(res) {
                                值形[dst] = Some(res);
                                变 = true;
                            }
                        }
                    }
                    irt::操作::一元(op) => {
                        let src = 值形[ins.使用[0].号 as usize];
                        if let Some(sf) = src {
                            let res = match *op {
                                0 if sf == 形::整 || sf == 形::浮 => sf,
                                1 => 形::布尔,
                                _ => continue,
                            };
                            let dst = ins.定义[0].号 as usize;
                            if 值形[dst] != Some(res) {
                                值形[dst] = Some(res);
                                变 = true;
                            }
                        }
                    }
                    irt::操作::比较(op) => {
                        let l = 值形[ins.使用[0].号 as usize];
                        let r = 值形[ins.使用[1].号 as usize];
                        if let (Some(lf), Some(rf)) = (l, r) {
                            if (0..=5).contains(op) && (lf == 形::整 || lf == 形::浮) && (rf == 形::整 || rf == 形::浮) {
                                let dst = ins.定义[0].号 as usize;
                                if 值形[dst] != Some(形::布尔) {
                                    值形[dst] = Some(形::布尔);
                                    变 = true;
                                }
                            }
                        }
                    }
                    irt::操作::真值 => {
                        let src = 值形[ins.使用[0].号 as usize];
                        if src.is_some() {
                            let dst = ins.定义[0].号 as usize;
                            if 值形[dst] != Some(形::布尔) {
                                值形[dst] = Some(形::布尔);
                                变 = true;
                            }
                        }
                    }
                    irt::操作::进入循环块(_, _) | irt::操作::退出块 => {}
                    other => return Err(format!("操作「{}」不在数值特化子集", other.名())),
                }
            }
            match &b.终结 {
                irt::终结::跳(t) => {
                    if *t >= 块数 {
                        return Err("跳转目标块越界".to_string());
                    }
                }
                irt::终结::条件跳 { 条件, 真, 假 } => {
                    if *真 >= 块数 || *假 >= 块数 {
                        return Err("条件跳目标块越界".to_string());
                    }
                    if 值形.get(条件.号 as usize).and_then(|x| *x).is_none() {
                        return Err("条件跳的值形未知".to_string());
                    }
                }
                irt::终结::返回(Some(v)) => {
                    if 值形.get(v.号 as usize).and_then(|x| *x).is_none() {
                        return Err("返回值形未知".to_string());
                    }
                }
                irt::终结::返回(None) => return Err("返回空不在数值特化子集".to_string()),
                irt::终结::停机 => return Err("函数含停机".to_string()),
                irt::终结::异常转交(_) => return Err("函数含异常转交".to_string()),
            }
        }
        if !变 {
            break;
        }
    }

    // 类型检查：所有被读的值/返回/分支条件必须有形
    for b in &ir.块 {
        for ins in &b.指令 {
            for v in &ins.使用 {
                if 值形.get(v.号 as usize).and_then(|x| *x).is_none() {
                    return Err(format!("值 v{} 的类型未知（操作 {}）", v.号, ins.操作.名()));
                }
            }
        }
    }
    // 使用次数（判断能否把 比较 + 真值 融合进条件跳；也用于确认唯一使用）
    let mut 用次 = vec![0u32; n_vals];
    for b in &ir.块 {
        for ins in &b.指令 {
            for v in &ins.使用 {
                用次[v.号 as usize] += 1;
            }
        }
        if let irt::终结::条件跳 { 条件, .. } = &b.终结 {
            用次[条件.号 as usize] += 1;
        }
        if let irt::终结::返回(Some(v)) = &b.终结 {
            用次[v.号 as usize] += 1;
        }
    }

    // 参数入口守卫：状态号取该参数槽第一次「读槽」的指令状态号（没有读则用 0）
    let mut 参数守卫状态: Vec<u32> = vec![0; ir.参数数];
    let mut 参数已见 = vec![false; ir.参数数];
    for b in &ir.块 {
        for ins in &b.指令 {
            if let irt::操作::读槽(slot) = &ins.操作 {
                for (i, &ps) in param_local.iter().take(ir.参数数).enumerate() {
                    if ps == *slot && !参数已见[i] {
                        参数已见[i] = true;
                        参数守卫状态[i] = 状态号(ins);
                    }
                }
            }
        }
    }

    let mut 守卫们: Vec<守卫描述> = Vec::new();
    let mut 参数: Vec<(i64, 形, u32)> = Vec::new();
    for i in 0..ir.参数数 {
        参数.push((param_local[i], 参数形[i], 参数守卫状态[i]));
        守卫们.push(守卫描述 { 状态: 参数守卫状态[i], 种类: "入参类型" });
    }

    let mut 常量们计划: Vec<(u32, 常量值)> = Vec::new();
    let mut 块们: Vec<数值块> = Vec::with_capacity(块数);

    for b in &ir.块 {
        // 融合识别：比较 → 真值 → 条件跳
        let mut 跳过: Vec<usize> = Vec::new();
        let mut 终结 = match &b.终结 {
            irt::终结::跳(t) => 数值终结::跳(*t),
            irt::终结::返回(Some(v)) => 数值终结::返回 {
                值: v.号,
                形: 值形[v.号 as usize].unwrap(),
            },
            irt::终结::条件跳 { 条件, 真, 假 } => {
                let 条件号 = 条件.号;
                let 真值位置 = b.指令.iter().position(|ins| {
                    ins.操作 == irt::操作::真值 && ins.定义.iter().any(|v| v.号 == 条件号)
                });
                if let Some(ti) = 真值位置 {
                    if 用次[条件号 as usize] == 1 {
                        let 源 = b.指令[ti].使用[0].号;
                        let 比较位置 = b.指令.iter().position(|ins| {
                            matches!(&ins.操作, irt::操作::比较(op) if (0..=5).contains(op))
                                && ins.定义.iter().any(|v| v.号 == 源)
                        });
                        if let Some(ci) = 比较位置 {
                            if 用次[源 as usize] == 1 {
                                let ins = &b.指令[ci];
                                let op = match &ins.操作 {
                                    irt::操作::比较(o) => *o,
                                    _ => unreachable!(),
                                };
                                let l = ins.使用[0].号;
                                let r = ins.使用[1].号;
                                let lf = 值形[l as usize].unwrap();
                                let rf = 值形[r as usize].unwrap();
                                跳过.push(ti);
                                跳过.push(ci);
                                数值终结::条件跳比较 {
                                    op, 左: l, 右: r, 左形: lf, 右形: rf, 真: *真, 假: *假,
                                }
                            } else {
                                let 源形 = 值形[源 as usize].unwrap();
                                跳过.push(ti);
                                数值终结::条件跳 { 值: 源, 形: 源形, 真: *真, 假: *假 }
                            }
                        } else {
                            let 源形 = 值形[源 as usize].unwrap();
                            跳过.push(ti);
                            数值终结::条件跳 { 值: 源, 形: 源形, 真: *真, 假: *假 }
                        }
                    } else {
                        数值终结::条件跳 { 值: 条件号, 形: 形::布尔, 真: *真, 假: *假 }
                    }
                } else {
                    数值终结::条件跳 { 值: 条件号, 形: 形::布尔, 真: *真, 假: *假 }
                }
            }
            irt::终结::返回(None) | irt::终结::停机 | irt::终结::异常转交(_) => {
                unreachable!("类型检查阶段已拒绝")
            }
        };
        let _ = &mut 终结;
        let mut 指令们: Vec<数值指令> = Vec::with_capacity(b.指令.len());
        for (ii, ins) in b.指令.iter().enumerate() {
            if 跳过.contains(&ii) {
                continue;
            }
            let st = 状态号(ins);
            match &ins.操作 {
                irt::操作::常量(c) => {
                    let dst = ins.定义[0].号;
                    let idx = *c as usize;
                    let v = 常量们.get(idx).and_then(取常量).ok_or_else(|| "常量越界".to_string())?;
                    常量们计划.push((dst, v));
                }
                irt::操作::读槽(slot) => {
                    let dst = ins.定义[0].号;
                    let f = 值形[dst as usize].unwrap();
                    let mut g = None;
                    if !是参数槽[*slot as usize] {
                        g = Some(守卫们.len() as u32);
                        守卫们.push(守卫描述 { 状态: st, 种类: "读槽未赋值" });
                    }
                    指令们.push(数值指令::读槽 { slot: *slot, dst, 形: f, 状态: st, 守卫: g });
                }
                irt::操作::写槽(slot) => {
                    指令们.push(数值指令::写槽 { slot: *slot, src: ins.使用[0].号 });
                }
                irt::操作::二元(op) => {
                    let l = ins.使用[0].号;
                    let r = ins.使用[1].号;
                    let lf = 值形[l as usize].unwrap();
                    let rf = 值形[r as usize].unwrap();
                    let dst = ins.定义[0].号;
                    let res = 值形[dst as usize].unwrap();
                    if !(0..=5).contains(op) || lf == 形::布尔 || rf == 形::布尔 {
                        return Err("二元不在数值特化子集".to_string());
                    }
                    let mut g = None;
                    if *op == 3 {
                        g = Some(守卫们.len() as u32);
                        if lf == 形::浮 || rf == 形::浮 {
                            守卫们.push(守卫描述 { 状态: st, 种类: "浮点除零" });
                        } else {
                            守卫们.push(守卫描述 { 状态: st, 种类: "整数除零" });
                        }
                    } else if matches!(*op, 4 | 5) {
                        if lf == 形::浮 || rf == 形::浮 {
                            return Err("浮点 // % 交给 Tier 1".to_string());
                        }
                        g = Some(守卫们.len() as u32);
                        守卫们.push(守卫描述 { 状态: st, 种类: "整数除零/溢出" });
                    } else if lf == 形::整 && rf == 形::整 {
                        g = Some(守卫们.len() as u32);
                        守卫们.push(守卫描述 { 状态: st, 种类: "整数溢出" });
                    }
                    指令们.push(数值指令::二元 {
                        op: *op,
                        dst,
                        左: l,
                        右: r,
                        左形: lf,
                        右形: rf,
                        结果形: res,
                        状态: st,
                        守卫: g,
                    });
                }
                irt::操作::一元(op) => {
                    let src = ins.使用[0].号;
                    let sf = 值形[src as usize].unwrap();
                    let dst = ins.定义[0].号;
                    let res = 值形[dst as usize].unwrap();
                    let mut g = None;
                    match *op {
                        0 if sf == 形::整 || sf == 形::浮 => {
                            if sf == 形::整 {
                                g = Some(守卫们.len() as u32);
                                守卫们.push(守卫描述 { 状态: st, 种类: "整数取负溢出" });
                            }
                        }
                        1 => {}
                        _ => return Err("一元不在数值特化子集".to_string()),
                    }
                    指令们.push(数值指令::一元 {
                        op: *op,
                        源: src,
                        源形: sf,
                        结果形: res,
                        dst,
                        状态: st,
                        守卫: g,
                    });
                }
                irt::操作::比较(op) => {
                    let l = ins.使用[0].号;
                    let r = ins.使用[1].号;
                    let lf = 值形[l as usize].unwrap();
                    let rf = 值形[r as usize].unwrap();
                    if !(0..=5).contains(op) || (lf != 形::整 && lf != 形::浮) || (rf != 形::整 && rf != 形::浮) {
                        return Err("比较不在数值特化子集".to_string());
                    }
                    指令们.push(数值指令::比较 {
                        op: *op,
                        左: l,
                        右: r,
                        左形: lf,
                        右形: rf,
                        dst: ins.定义[0].号,
                        状态: st,
                    });
                }
                irt::操作::真值 => {
                    let src = ins.使用[0].号;
                    let sf = 值形[src as usize].unwrap();
                    指令们.push(数值指令::真值 {
                        源: src,
                        源形: sf,
                        dst: ins.定义[0].号,
                    });
                }
                irt::操作::进入循环块(_, _) | irt::操作::退出块 => {}
                other => return Err(format!("操作「{}」不在数值特化子集", other.名())),
            }
        }
        // 终结可能指向融合后被跳过的值？已确保唯一使用；把终结改成不可变局部
        块们.push(数值块 { id: b.id, 源pc: b.源pc as u32, 指令: 指令们, 终结 });
    }

    let mut 计划 = 数值计划 {
        参数,
        常量们: 常量们计划,
        块: 块们,
        守卫们,
        n_vals,
        n_locals,
    };
    if 消守卫 {
        消冗余读槽守卫(&mut 计划);
    }
    Ok(计划)
}

/// 必赋值分析：入口参数视为已赋值；块入口集合 = 所有可达前驱出口集合的交；
/// 若某 `读槽` 带「读槽未赋值」守卫且所在槽在块入口/本块前面已必赋值，就去掉守卫。
/// 只对从块 0 可达的块做（不可达块保守保留）。纯优化，不改语义。
fn 消冗余读槽守卫(计划: &mut 数值计划) {
    let nb = 计划.块.len();
    let nl = 计划.n_locals;
    if nb == 0 || nl == 0 {
        return;
    }
    let mut 后继: Vec<Vec<usize>> = vec![Vec::new(); nb];
    for b in &计划.块 {
        let mut add = |t: usize, v: &mut Vec<usize>| {
            if t < nb {
                v.push(t);
            }
        };
        match &b.终结 {
            数值终结::跳(t) => add(*t, &mut 后继[b.id]),
            数值终结::条件跳 { 真, 假, .. } | 数值终结::条件跳比较 { 真, 假, .. } => {
                add(*真, &mut 后继[b.id]);
                add(*假, &mut 后继[b.id]);
            }
            数值终结::返回 { .. } => {}
        }
    }
    // 可达块
    let mut 可达 = vec![false; nb];
    let mut 栈 = vec![0usize];
    可达[0] = true;
    while let Some(b) = 栈.pop() {
        for &t in &后继[b] {
            if !可达[t] {
                可达[t] = true;
                栈.push(t);
            }
        }
    }
    let mut 前驱: Vec<Vec<usize>> = vec![Vec::new(); nb];
    for b in 0..nb {
        if !可达[b] {
            continue;
        }
        for &t in &后继[b] {
            if 可达[t] {
                前驱[t].push(b);
            }
        }
    }
    // 初始：入口块 = 参数槽已赋值，其余可达块 = 全集（乐观，再往下取交）
    let mut 入口: Vec<Vec<bool>> = vec![vec![true; nl]; nb];
    入口[0] = vec![false; nl];
    for &(slot, _, _) in &计划.参数 {
        if slot >= 0 && (slot as usize) < nl {
            入口[0][slot as usize] = true;
        }
    }
    for b in 1..nb {
        if !可达[b] {
            入口[b] = vec![false; nl];
        }
    }
    let 算出口 = |b: usize, 入: &[bool]| -> Vec<bool> {
        let mut out = 入.to_vec();
        for ins in &计划.块[b].指令 {
            if let 数值指令::写槽 { slot, .. } = ins {
                if *slot >= 0 && (*slot as usize) < nl {
                    out[*slot as usize] = true;
                }
            }
        }
        out
    };
    // 不动点：from 可达前驱取交；入口块也要与回边取交（参数始终保留）
    let mut 轮 = 0usize;
    let 上限 = (nb + 2) * (nl + 2) + 16;
    loop {
        轮 += 1;
        let mut 变 = false;
        let mut 出口们: Vec<Vec<bool>> = Vec::with_capacity(nb);
        for b in 0..nb {
            出口们.push(if 可达[b] { 算出口(b, &入口[b]) } else { vec![false; nl] });
        }
        for b in 0..nb {
            if !可达[b] {
                continue;
            }
            let mut 新 = vec![true; nl];
            let mut 有前 = false;
            for &p in &前驱[b] {
                有前 = true;
                for i in 0..nl {
                    新[i] = 新[i] && 出口们[p][i];
                }
            }
            if b == 0 || !有前 {
                // 入口块参数恒已赋值；无前驱块（只有 0）按入口处理
                if b == 0 {
                    for i in 0..nl {
                        新[i] = 新[i] && 入口[0][i];
                    }
                } else {
                    新 = 入口[b].clone();
                }
            }
            if 新 != 入口[b] {
                入口[b] = 新;
                变 = true;
            }
        }
        if !变 || 轮 >= 上限 {
            break;
        }
    }
    // 逐块去掉必赋值读点上的守卫
    for b in 0..nb {
        if !可达[b] {
            continue;
        }
        let mut 已 = 入口[b].clone();
        for ins in &mut 计划.块[b].指令 {
            match ins {
                数值指令::读槽 { slot, 守卫, .. } => {
                    if let Some(s) = 守卫 {
                        let si = *slot;
                        if si >= 0 && (si as usize) < nl && 已[si as usize] && *s != u32::MAX {
                            *守卫 = None;
                        }
                    }
                }
                数值指令::写槽 { slot, .. } => {
                    let si = *slot;
                    if si >= 0 && (si as usize) < nl {
                        已[si as usize] = true;
                    }
                }
                _ => {}
            }
        }
    }
}
