//! 统一执行 IR（JEIR v1，M351）：提升 / 验证 / 规范 dump / IR 解释器。
//!
//! 契约见 `docs/执行架构.md` §3。默认路径**不启用**（只有 `JISHI_IR=1` 才走
//! `eval::执行`；`JISHI_IR_DUMP=<文件>` 只写旁路 dump）。

pub mod dump;
pub mod eval;
pub mod lift;
pub mod types;
pub mod verify;

pub use types::*;

/// 是否启用 IR 解释器路径（`JISHI_IR=1` / `真` / `true`）。
pub fn 要IR() -> bool {
    match std::env::var("JISHI_IR") {
        Ok(v) => matches!(v.as_str(), "1" | "真" | "true" | "yes" | "on"),
        Err(_) => false,
    }
}

/// `JISHI_IR_DUMP=<路径>`：把规范 IR 文本写文件（旁路，不改变 stdout/stderr/退出码）。
pub(crate) fn 可能写转储(module: &crate::Module) {
    let Some(路径) = std::env::var_os("JISHI_IR_DUMP") else { return };
    if 路径.is_empty() {
        return;
    }
    if let Ok(ir) = lift::提升模块(module) {
        let _ = std::fs::write(路径, dump::文本(&ir));
    }
}

/// 自检（`--ir-selftest`）：验证器接受合法 IR、逐类拒绝被破坏的 IR 且不 panic。
pub fn 自检() -> Result<String, String> {
    fn 合法() -> 模块 {
        let v0 = 值 { 号: 0, 类: 类::Dyn };
        let c0 = 值 { 号: 1, 类: 类::I64 };
        let 指令0 = 指令 {
            操作: 操作::常量(1),
            源pc: 0,
            行: 1,
            列: 1,
            使用: vec![],
            定义: vec![v0.clone()],
            副作用: false,
            可能抛出: true,
            状态id: Some(0),
        };
        let 指令1 = 指令 {
            操作: 操作::真值,
            源pc: 0,
            行: 1,
            列: 1,
            使用: vec![v0.clone()],
            定义: vec![c0.clone()],
            副作用: false,
            可能抛出: true,
            状态id: Some(0),
        };
        let b0 = 块 {
            id: 0,
            源pc: 0,
            pc们: vec![0],
            指令: vec![指令0, 指令1],
            终结: 终结::条件跳 {
                条件: c0.clone(),
                真: 0,
                假: 0,
            },
        };
        let f = 函数 {
            代码号: 0,
            名称: "自检".to_string(),
            参数数: 0,
            局部槽数: 0,
            单元数: 0,
            自由变量数: 0,
            源pc数: 1,
            块: vec![b0],
            状态表: vec![状态项 {
                id: 0,
                源pc: 0,
                阶段: 0,
                栈深: 0,
                局部槽数: 0,
                块: 0,
            }],
            pc表: vec![步信息 {
                高度: 0,
                后继: vec![0],
                块: 0,
                高度多态: false,
            }],
        };
        模块 { 名称: "自检".to_string(), 函数: vec![f] }
    }
    let 基线 = 合法();
    verify::验证模块(&基线).map_err(|e| format!("合法 IR 被误拒：{}", e.join("；")))?;
    let mut 通过 = 1usize;
    let 必拒 = |名: &str, m: 模块| -> Result<(), String> {
        match verify::验证模块(&m) {
            Ok(()) => Err(format!("被破坏的 IR（{名}）竟通过验证")),
            Err(e) => {
                if e.is_empty() {
                    Err(format!("被破坏的 IR（{名}）验证失败但没有原因"))
                } else {
                    Ok(())
                }
            }
        }
    };
    // 1. 跳转目标越界
    {
        let mut m = 基线.clone();
        m.函数[0].块[0].终结 = 终结::跳(99);
        必拒("跳转越界", m)?;
        通过 += 1;
    }
    // 2. 状态表项缺失
    {
        let mut m = 基线.clone();
        m.函数[0].状态表.clear();
        必拒("缺状态表", m)?;
        通过 += 1;
    }
    // 3. 值重复定义
    {
        let mut m = 基线.clone();
        let 重 = m.函数[0].块[0].指令[0].clone();
        m.函数[0].块[0].指令.push(重);
        必拒("值重复定义", m)?;
        通过 += 1;
    }
    // 4. 使用/定义签名不符
    {
        let mut m = 基线.clone();
        m.函数[0].块[0].指令[0].使用 = vec![值 { 号: 0, 类: 类::Dyn }];
        必拒("操作数个数不符", m)?;
        通过 += 1;
    }
    // 5. 栈高与块入口合并指令数不符
    {
        let mut m = 基线.clone();
        m.函数[0].pc表[0].高度 = 1;
        必拒("入口栈高不符", m)?;
        通过 += 1;
    }
    // 6. 值类别不一致
    {
        let mut m = 基线.clone();
        m.函数[0].块[0].指令[1].使用[0].类 = 类::F64;
        必拒("值类别不一致", m)?;
        通过 += 1;
    }
    // 7. 条件跳条件不是 I64
    {
        let mut m = 基线.clone();
        if let 终结::条件跳 { 条件, .. } = &mut m.函数[0].块[0].终结 {
            条件.类 = 类::Dyn;
        }
        必拒("条件类别不符", m)?;
        通过 += 1;
    }
    // 8. pc 表长度不符
    {
        let mut m = 基线.clone();
        m.函数[0].pc表.clear();
        必拒("pc 表长度不符", m)?;
        通过 += 1;
    }
    Ok(format!("IR 自检通过：{通过} 项"))
}
