//! M360：PGO 档案驱动的 AOT 数值特化选形。
//!
//! 输入：已验证的 IR、函数代码对象、模块常量、`.jip` 档案（M352 格式，不改格式）。
//! 输出：若函数落在 M356 数值特化子集内、且档案里的运行期类型证据支持某组形参形
//! （整数 / 浮点 / 布尔），返回这组形；否则 `None`（该函数只保留基线 AOT 码）。
//!
//! 判据口径：
//! * 只认 `.jip` 已有的 `type` 站点（每条指令入口的栈顶标签），**不新增档案字段**；
//! * 站点在「指令执行前栈深 ≤ 0」时栈顶标签不是当前帧的操作数（可能是调用方残留），
//!   一律忽略，不当证据；
//! * 候选形必须能通过 `num::建计划`；再逐站点核对「IR 预测的栈顶类型」与档案观测标签，
//!   有冲突就否决该候选；
//! * 同一函数若有候选零冲突则取命中最多者（并列取枚举序第一，整 < 浮 < 布尔）；
//!   形只影响 AOT 选哪份带守卫的数值码，运行期守卫失败仍安全退回基线 AOT / 解释器。

use std::collections::{BTreeMap, HashMap};

use crate::codegen::num::{self, 形};
use crate::feedback::档案;
use crate::ir::types as irt;

fn 候选形们(参数数: usize) -> Vec<Vec<形>> {
    let mut out = vec![Vec::new()];
    const 三形: [形; 3] = [形::整, 形::浮, 形::布尔];
    for _ in 0..参数数 {
        let mut next = Vec::with_capacity(out.len() * 3);
        for p in &out {
            for s in 三形 {
                let mut q = p.clone();
                q.push(s);
                next.push(q);
            }
        }
        out = next;
    }
    out
}

/// 档案里所有 `type` 站点，按 `(code, pc)` 索引。
pub struct 观测<'a> {
    表: HashMap<(u32, u32), &'a BTreeMap<String, u32>>,
}

impl<'a> 观测<'a> {
    pub fn 建(档: &'a 档案) -> Self {
        let mut 表 = HashMap::new();
        for s in &档.站点们 {
            if s.类别 == "type" && !s.types.is_empty() {
                表.insert((s.代码, s.pc), &s.types);
            }
        }
        观测 { 表 }
    }

    /// 站点 pc 的顶部标签是否与预测一致。`None` = 无有效证据（跳过）。
    fn 核对(&self, code: u32, pc: u32, 预测: &'static str) -> Option<bool> {
        let t = self.表.get(&(code, pc))?;
        if t.is_empty() {
            return None;
        }
        Some(t.keys().all(|k| k == 预测))
    }
}

/// 为 `code_idx` 推导一组与档案一致的数值形参形；没有可靠候选返回 `None`。
pub fn 推导数值形状(
    module: &crate::Module,
    code_idx: usize,
    irf: &irt::函数,
    观: &观测,
) -> Option<Vec<形>> {
    let code = module.codes.get(code_idx)?;
    if irf.参数数 != code.params.len() || irf.参数数 > 3 {
        return None;
    }
    let 常量们 = module.consts.get(code.consts_base..).unwrap_or(&[]);
    let mut 最优: Option<(usize, Vec<形>)> = None;
    for shapes in 候选形们(irf.参数数) {
        let plan = match num::建计划_pgo(irf, &shapes, &code.param_local, 常量们) {
            Ok(p) => p,
            Err(_) => continue,
        };
        // 计划里的 SSA 值号 → 形
        let mut 值形: HashMap<u32, 形> = HashMap::new();
        for &(dst, v) in &plan.常量们 {
            let f = match v {
                num::常量值::整(_) => 形::整,
                num::常量值::浮(_) => 形::浮,
                num::常量值::布尔(_) => 形::布尔,
            };
            值形.insert(dst, f);
        }
        for b in &plan.块 {
            for ins in &b.指令 {
                match ins {
                    num::数值指令::读槽 { dst, 形, .. } => {
                        值形.insert(*dst, *形);
                    }
                    num::数值指令::二元 { dst, 结果形, .. } => {
                        值形.insert(*dst, *结果形);
                    }
                    num::数值指令::一元 { dst, 结果形, .. } => {
                        值形.insert(*dst, *结果形);
                    }
                    num::数值指令::比较 { dst, .. } => {
                        值形.insert(*dst, 形::布尔);
                    }
                    num::数值指令::真值 { dst, .. } => {
                        值形.insert(*dst, 形::布尔);
                    }
                    num::数值指令::写槽 { .. } => {}
                }
            }
        }
        let mut 冲突 = 0usize;
        let mut 命中 = 0usize;
        let mut 查 = |pc: usize, 号: u32| {
            let Some(&s) = 值形.get(&号) else { return };
            let depth = irf.pc表.get(pc).map(|x| x.高度).unwrap_or(-1);
            if depth <= 0 {
                return;
            }
            match 观.核对(code_idx as u32, pc as u32, s.名()) {
                Some(true) => 命中 += 1,
                Some(false) => 冲突 += 1,
                None => {}
            }
        };
        for b in &irf.块 {
            for ins in &b.指令 {
                let depth = irf.pc表.get(ins.源pc).map(|x| x.高度).unwrap_or(-1);
                match &ins.操作 {
                    irt::操作::二元(_) | irt::操作::比较(_) if depth >= 2 => {
                        if let Some(v) = ins.使用.last() {
                            查(ins.源pc, v.号);
                        }
                    }
                    irt::操作::一元(_) | irt::操作::真值 | irt::操作::写槽(_) if depth >= 1 => {
                        if let Some(v) = ins.使用.last() {
                            查(ins.源pc, v.号);
                        }
                    }
                    _ => {}
                }
            }
            if let Some(&pc) = b.pc们.last() {
                match &b.终结 {
                    irt::终结::条件跳 { 条件, .. } => 查(pc, 条件.号),
                    irt::终结::返回(Some(v)) => 查(pc, v.号),
                    _ => {}
                }
            }
        }
        if 冲突 == 0 && 命中 > 0 {
            let 取代 = match &最优 {
                None => true,
                Some((s, _)) => 命中 > *s,
            };
            if 取代 {
                最优 = Some((命中, shapes));
            }
        }
    }
    最优.map(|(_, s)| s)
}
