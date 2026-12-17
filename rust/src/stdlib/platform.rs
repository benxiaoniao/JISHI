//! 基石标准库：平台（M310）—— 平台能力桥、生命周期钩子与宿主↔游戏双向钩子。
//!
//! 宿主（小游戏适配层）通过 `JishiWasm.load(…, {host: {平台: {名称, 能力, 调用, 取共享画布}}})`
//! 提供平台桥；引擎把 `平台.调用` 转发给桥，桥的异步结果 / 平台事件经 `引擎.平台事件` 排队，
//! 由帧循环在**帧边界**统一派发（不在帧内重入）。
//!
//! 生命周期（`系统.当("显示"|"隐藏"|"内存告警")`）与 `平台.绑定(事件, 回调)`、
//! `系统.出口(名, 函数)` 的登记都放在这里；`系统.进口` / `引擎.进口` 触发登记的回调。

use std::cell::RefCell;
use std::collections::HashMap;

use crate::{dict_new, err, BuiltinHost, JishiError, Val};

use super::browser::host_call;
use super::{need, need_range, table, R};

#[derive(Default)]
struct 态 {
    显示: Option<Val>,
    隐藏: Option<Val>,
    内存告警: Option<Val>,
    出口表: Vec<(String, Val)>,
    绑定表: Vec<(String, Val)>,
    隐藏中: bool,
    同步中: bool,
}

thread_local! {
    static 平态: RefCell<态> = RefCell::new(态::default());
}

/// 每跑一段源码重置（wasm `jishi_run` 调；原生一进程一次）。
pub fn 重置() {
    平态.with(|c| *c.borrow_mut() = 态::default());
}

fn 是函数(v: &Val) -> bool {
    matches!(
        v,
        Val::Func(_) | Val::WalkFn(_) | Val::Builtin(_) | Val::UserMethod { .. } | Val::BoundMethod(_)
    )
}

/// 帧循环当前是否处于「隐藏」暂停（`系统.当("隐藏")` 之后停帧，`显示` 后续帧）。
pub fn 隐藏中() -> bool {
    平态.with(|c| c.borrow().隐藏中)
}

/// `系统.当(事件, 函数)` 的生命周期事件登记（`空` = 清掉）。
pub fn 设生命周期钩子(事件: &str, f: Option<Val>) {
    平态.with(|c| {
        let mut s = c.borrow_mut();
        match 事件 {
            "显示" => s.显示 = f,
            "隐藏" => s.隐藏 = f,
            _ => s.内存告警 = f,
        }
    });
}

fn 取生命周期钩子(事件: &str) -> Option<Val> {
    平态.with(|c| {
        let s = c.borrow();
        match 事件 {
            "显示" => s.显示.clone(),
            "隐藏" => s.隐藏.clone(),
            _ => s.内存告警.clone(),
        }
    })
}

/// `系统.出口(名, 函数)`：登记 /（`None`）取消一个可由宿主触发的入口。
pub fn 登记出口(名: &str, f: Option<Val>) {
    平态.with(|c| {
        let mut s = c.borrow_mut();
        s.出口表.retain(|(n, _)| n != 名);
        if let Some(v) = f {
            s.出口表.push((名.to_string(), v));
        }
    });
}

fn 取出口(名: &str) -> Option<Val> {
    平态.with(|c| c.borrow().出口表.iter().find(|(n, _)| n == 名).map(|(_, v)| v.clone()))
}

/// `平台.绑定(事件, 回调)`：登记 /（`None`）取消一个平台事件回调。
pub fn 登记绑定(事件: &str, f: Option<Val>) {
    平态.with(|c| {
        let mut s = c.borrow_mut();
        s.绑定表.retain(|(n, _)| n != 事件);
        if let Some(v) = f {
            s.绑定表.push((事件.to_string(), v));
        }
    });
}

fn 取绑定(事件: &str) -> Option<Val> {
    平态.with(|c| c.borrow().绑定表.iter().find(|(n, _)| n == 事件).map(|(_, v)| v.clone()))
}

/// `系统.进口(名, 数据)`（VM 内直接调）—— 触发登记的回调；没登记给 `假`。
pub fn 触发出口(vm: &mut dyn BuiltinHost, 名: &str, 数据: Val) -> Result<Val, JishiError> {
    match 取出口(名) {
        Some(f) => vm.call_value(f, vec![数据]),
        None => Ok(Val::Bool(false)),
    }
}

fn 派发生命周期(vm: &mut dyn BuiltinHost, 名: &str, 数据: &Val) -> Result<(), JishiError> {
    // 隐藏/显示 同时改「停帧」状态（先改再调回调：回调里读 隐藏中 也对）
    平态.with(|c| {
        let mut s = c.borrow_mut();
        match 名 {
            "隐藏" => s.隐藏中 = true,
            "显示" => s.隐藏中 = false,
            _ => {}
        }
    });
    let Some(f) = 取生命周期钩子(名) else {
        return Ok(());
    };
    // 参数：{"事件": 名}，再并入数据字典的键（非字典放「数据」）
    let mut 项: Vec<(Val, Val)> = vec![(
        Val::Str("事件".into()),
        Val::Str(名.into()),
    )];
    if let Val::Dict(d) = 数据 {
        for (k, v) in d.borrow().to_items() {
            项.push((k, v));
        }
    } else if !matches!(数据, Val::None_) {
        项.push((Val::Str("数据".into()), 数据.clone()));
    }
    let 参 = dict_new(项);
    vm.call_value(f, vec![参])?;
    Ok(())
}

/// 把 JS 侧排队的平台事件（生命周期 / 平台事件 / 宿主进口 / 异步调用完成）在帧边界派发。
pub fn 同步(vm: &mut dyn BuiltinHost) -> Result<(), JishiError> {
    let 重入 = 平态.with(|c| {
        let mut s = c.borrow_mut();
        if s.同步中 {
            true
        } else {
            s.同步中 = true;
            false
        }
    });
    if 重入 {
        return Ok(());
    }
    let 结果 = (|| -> Result<(), JishiError> {
        loop {
            #[cfg(target_arch = "wasm32")]
            let 事件 = host_call("平台事件", &[])?;
            #[cfg(not(target_arch = "wasm32"))]
            let 事件 = Val::None_;
            let Val::Dict(d) = 事件 else {
                break;
            };
            let 类 = crate::dict_get(&d.borrow(), &Val::Str("类".into()))
                .map(|v| crate::display(&v))
                .unwrap_or_default();
            let 名 = crate::dict_get(&d.borrow(), &Val::Str("名".into()))
                .map(|v| crate::display(&v))
                .unwrap_or_default();
            let 数据 = crate::dict_get(&d.borrow(), &Val::Str("数据".into()))
                .unwrap_or(Val::None_);
            match 类.as_str() {
                "生命周期" => 派发生命周期(vm, &名, &数据)?,
                "平台" => {
                    if let Some(f) = 取绑定(&名) {
                        vm.call_value(f, vec![数据])?;
                    }
                }
                "进口" => {
                    if let Some(f) = 取出口(&名) {
                        vm.call_value(f, vec![数据])?;
                    }
                }
                _ => {}
            }
        }
        Ok(())
    })();
    平态.with(|c| c.borrow_mut().同步中 = false);
    结果
}

/// `系统.平台()` —— 桌面 / 网页 / 微信小游戏 / 抖音小游戏（宿主没报名时给小游戏）。
pub fn 平台名() -> String {
    // ① 宿主.能力() 里的「平台名」覆写优先（跨宿主可测试）
    if let Some(Val::Str(s)) = super::host::能力覆写值("平台名") {
        if !s.trim().is_empty() {
            return s.to_string();
        }
    }
    #[cfg(target_arch = "wasm32")]
    {
        if let Ok(Val::Str(s)) = host_call("平台名称", &[]) {
            if !s.trim().is_empty() {
                return s.to_string();
            }
        }
    }
    match super::host::当前环境().as_str() {
        "页面" => "网页".to_string(),
        "小游戏" => "小游戏".to_string(),
        _ => "桌面".to_string(),
    }
}

fn 要能力(v: &Val, 谁: &str) -> Result<String, JishiError> {
    let s = match v {
        Val::Str(s) => s.to_string(),
        other => {
            return Err(err(
                "类型错误",
                format!("「{谁}」的「能力」要文本，给的是{}", crate::type_label(other)),
            ))
        }
    };
    if s.trim().is_empty() {
        return Err(err("值错误", format!("「{谁}」的「能力」不能是空文本")));
    }
    Ok(s)
}

fn 数(v: &Val, 谁: &str, 参: &str) -> Result<f64, JishiError> {
    match v {
        Val::Int(i) => Ok(i.get() as f64),
        Val::Float(f) => Ok(*f),
        other => Err(err(
            "类型错误",
            format!("「{谁}」的「{参}」要数字，给的是{}", crate::type_label(other)),
        )),
    }
}

pub(crate) fn module() -> HashMap<String, Val> {
    table! { "平台";
        // 有(能力) → 布尔（没有平台桥 / 能力缺失给假）
        "有" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need("有", args, 1)?;
            let 能力 = 要能力(&args[0], "平台.有")?;
            #[cfg(target_arch = "wasm32")]
            {
                match host_call("平台有", &[Val::Str(能力.into())])? {
                    Val::Bool(b) => Ok(Val::Bool(b)),
                    _ => Ok(Val::Bool(false)),
                }
            }
            #[cfg(not(target_arch = "wasm32"))]
            {
                let _ = 能力;
                Ok(Val::Bool(false))
            }
        },
        // 能力() → 宿主报的能力表（没有平台桥给 {}）
        "能力" => |_args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            #[cfg(target_arch = "wasm32")]
            {
                match host_call("平台桥能力", &[])? {
                    Val::Dict(_) => host_call("平台桥能力", &[]),
                    _ => Ok(dict_new(Vec::new())),
                }
            }
            #[cfg(not(target_arch = "wasm32"))]
            {
                Ok(dict_new(Vec::new()))
            }
        },
        // 调用(能力, 参数=空) —— 转发给宿主桥；缺失 / 无桥给假
        "调用" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need_range("调用", args, 1, 2)?;
            let 能力 = 要能力(&args[0], "平台.调用")?;
            let 参 = match args.get(1) {
                None | Some(Val::None_) => crate::dict_new(Vec::new()),
                Some(v) => {
                    if !matches!(v, Val::Dict(_)) {
                        return Err(err(
                            "类型错误",
                            format!(
                                "「平台.调用」的「参数」要字典或空，给的是{}",
                                crate::type_label(v)
                            ),
                        ));
                    }
                    v.clone()
                }
            };
            let jv = crate::sandbox::val_to_jv(&参).map_err(|t| {
                err(
                    "类型错误",
                    format!("「平台.调用」的「参数」里有「{t}」这类东西，转不成 JSON"),
                )
            })?;
            let 参json = crate::jsonw::dump_compact(&jv);
            #[cfg(target_arch = "wasm32")]
            {
                host_call(
                    "平台调用",
                    &[Val::Str(能力.into()), Val::Str(参json.into())],
                )
            }
            #[cfg(not(target_arch = "wasm32"))]
            {
                let _ = (能力, 参json);
                Ok(Val::Bool(false))
            }
        },
        // 绑定(事件, 回调) —— 宿主平台事件（或 异步调用完成）的回调
        "绑定" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need("绑定", args, 2)?;
            let 事件 = match &args[0] {
                Val::Str(s) => s.to_string(),
                other => {
                    return Err(err(
                        "类型错误",
                        format!("「平台.绑定」的「事件」要文本，给的是{}", crate::type_label(other)),
                    ))
                }
            };
            if 事件.trim().is_empty() {
                return Err(err("值错误", "「平台.绑定」的「事件」不能是空文本"));
            }
            match &args[1] {
                Val::None_ => 登记绑定(&事件, None),
                v if 是函数(v) => 登记绑定(&事件, Some(v.clone())),
                other => {
                    return Err(err(
                        "类型错误",
                        format!(
                            "「平台.绑定」的「回调」要函数或空，给的是{}",
                            crate::type_label(other)
                        ),
                    ))
                }
            }
            Ok(Val::Bool(true))
        },
        // 贴共享(x, y, 宽, 高) —— 把开放数据域的 sharedCanvas 贴到引擎画布
        "贴共享" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need("贴共享", args, 4)?;
            let x = 数(&args[0], "平台.贴共享", "x")?;
            let y = 数(&args[1], "平台.贴共享", "y")?;
            let w = 数(&args[2], "平台.贴共享", "宽")?;
            let h = 数(&args[3], "平台.贴共享", "高")?;
            if !(w > 0.0) || !(h > 0.0) {
                return Err(err(
                    "值错误",
                    format!("「平台.贴共享」的宽和高要大于 0，现在是 {w} × {h}"),
                ));
            }
            #[cfg(target_arch = "wasm32")]
            {
                match host_call(
                    "平台贴共享",
                    &[
                        Val::Float(x),
                        Val::Float(y),
                        Val::Float(w),
                        Val::Float(h),
                    ],
                )? {
                    Val::Bool(b) => Ok(Val::Bool(b)),
                    _ => Ok(Val::Bool(false)),
                }
            }
            #[cfg(not(target_arch = "wasm32"))]
            {
                let _ = (x, y, w, h);
                Ok(Val::Bool(false))
            }
        },
    }
}
