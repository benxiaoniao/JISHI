//! JEIR 规范文本 dump（确定性：同一模块两次提升逐字节相同；无 HashMap 迭代序/时标/路径）。

use crate::ir::types::*;

fn 写操作(op: &操作) -> String {
    match op {
        操作::常量(a) => format!("常量({a})"),
        操作::读槽(a) => format!("读槽({a})"),
        操作::写槽(a) => format!("写槽({a})"),
        操作::读全局(a) => format!("读全局({a})"),
        操作::写全局(a) => format!("写全局({a})"),
        操作::读自由(a) => format!("读自由({a})"),
        操作::写自由(a) => format!("写自由({a})"),
        操作::读单元(a) => format!("读单元({a})"),
        操作::写单元(a) => format!("写单元({a})"),
        操作::新单元(a) => format!("新单元({a})"),
        操作::存最后值 => "存最后值".to_string(),
        操作::二元(a) => format!("二元({a})"),
        操作::一元(a) => format!("一元({a})"),
        操作::比较(a) => format!("比较({a})"),
        操作::真值 => "真值".to_string(),
        操作::取属性(a) => format!("取属性({a})"),
        操作::设属性(a) => format!("设属性({a})"),
        操作::取项 => "取项".to_string(),
        操作::设项 => "设项".to_string(),
        操作::建列表(a) => format!("建列表({a})"),
        操作::建字典(a) => format!("建字典({a})"),
        操作::建切片(a) => format!("建切片({a})"),
        操作::列表追加 => "列表追加".to_string(),
        操作::解包(a, b) => format!("解包({a},{b})"),
        操作::取迭代器 => "取迭代器".to_string(),
        操作::迭代下一个(a) => format!("迭代下一个({a})"),
        操作::建函数(a, b, c) => format!("建函数({a},{b},{c})"),
        操作::建类(a, b) => format!("建类({a},{b})"),
        操作::建记录(a, b) => format!("建记录({a},{b})"),
        操作::导入(a, b, c) => format!("导入({a},{b},{c})"),
        操作::调用(a, b, c) => format!("调用({a},{b},{c})"),
        操作::设循环次数(a) => format!("设循环次数({a})"),
        操作::进入循环块(a, b) => format!("进入循环块({a},{b})"),
        操作::退出块 => "退出块".to_string(),
        操作::中断循环 => "中断循环".to_string(),
        操作::继续循环 => "继续循环".to_string(),
        操作::进入异常块(a, b, c) => format!("进入异常块({a},{b},{c})"),
        操作::退出异常块 => "退出异常块".to_string(),
        操作::抛出(a) => format!("抛出({a})"),
        操作::匹配异常 => "匹配异常".to_string(),
        操作::结束Finally => "结束Finally".to_string(),
        操作::检查信号(a) => format!("检查信号({a})"),
        操作::合并 => "合并".to_string(),
    }
}

fn 写值们(vs: &[值]) -> String {
    vs.iter()
        .map(|v| format!("v{}:{}", v.号, v.类.名()))
        .collect::<Vec<_>>()
        .join(",")
}

pub fn 文本(模块: &模块) -> String {
    let mut out = String::new();
    out.push_str(&format!("模块 {} 函数 {}\n", 模块.名称, 模块.函数.len()));
    for f in &模块.函数 {
        out.push_str(&format!(
            "函数 #{} {} 参数={} 局部={} 单元={} 自由={} 源PC={}\n",
            f.代码号, f.名称, f.参数数, f.局部槽数, f.单元数, f.自由变量数, f.源pc数
        ));
        for b in &f.块 {
            out.push_str(&format!(
                "  块 B{} pc={} 覆盖=[{}]\n",
                b.id,
                b.源pc,
                b.pc们.iter().map(|x| x.to_string()).collect::<Vec<_>>().join(",")
            ));
            for ins in &b.指令 {
                let mut 行 = format!(
                    "    {} = {} 使用=[{}]",
                    写值们(&ins.定义),
                    写操作(&ins.操作),
                    写值们(&ins.使用)
                );
                if ins.定义.is_empty() {
                    行 = format!(
                        "    {} 使用=[{}]",
                        写操作(&ins.操作),
                        写值们(&ins.使用)
                    );
                }
                行.push_str(&format!(" pc={}@{}:{}", ins.源pc, ins.行, ins.列));
                if ins.副作用 {
                    行.push_str(" 副作用");
                }
                if ins.可能抛出 {
                    行.push_str(" 可能抛出");
                }
                if let Some(s) = ins.状态id {
                    行.push_str(&format!(" 状态={s}"));
                }
                行.push('\n');
                out.push_str(&行);
            }
            let 终 = match &b.终结 {
                终结::跳(t) => format!("跳(B{t})"),
                终结::条件跳 { 条件, 真, 假 } => {
                    format!("条件跳(v{}:{} → B{}, B{})", 条件.号, 条件.类.名(), 真, 假)
                }
                终结::返回(v) => match v {
                    Some(v) => format!("返回(v{}:{})", v.号, v.类.名()),
                    None => "返回(无)".to_string(),
                },
                终结::停机 => "停机".to_string(),
                终结::异常转交(s) => format!("异常转交(状态 {s})"),
            };
            out.push_str(&format!("    终结：{终}\n"));
        }
        for s in &f.状态表 {
            out.push_str(&format!(
                "  状态 S{}: pc={} 阶段={} 栈深={} 局部={} 块=B{}\n",
                s.id, s.源pc, s.阶段, s.栈深, s.局部槽数, s.块
            ));
        }
    }
    out
}
