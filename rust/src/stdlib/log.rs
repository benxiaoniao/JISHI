//! 标准库 `日志`（Python 侧 `jishi/stdlib/日志.py`，16 个函数）。
//!
//! 两种用法：
//! 1. **老式分级输出**（M41，行为不变）：`调试/信息/警告/错误` 按 `设级别` 过滤后
//!    写 stdout / 标准错误缓冲；状态用 `thread_local` 存（`Val` 含 `Rc` 放不进
//!    `Mutex`），模块实例按 VM 缓存（M335）—— 每次执行重置默认值。
//! 2. **结构化日志**（M375）：`新建` 造日志器字典（时间 / 级别 / 消息 / 上下文），
//!    `记` / `记调试` / `记信息` / `记警告` / `记错误` 写 JSON 行或文本行；写文件时
//!    按大小轮转保留 N 份；不给路径可写标准错误 / 标准输出或留在内存（`行们` 取）。

use crate::BuiltinHost;
use std::cell::RefCell;
use std::collections::HashMap;
use std::io::Write;

use super::{need_range, table, R};
use crate::{dict_get, dict_items, dict_new, dict_set, display, err, list_new, Val};

/// 级别名 → 序号（越大越严重）。`静默` 比 `错误` 还大，用来彻底闭嘴。
fn 级别序号(名: &str) -> Option<i32> {
    match 名 {
        "调试" => Some(10),
        "信息" => Some(20),
        "警告" => Some(30),
        "错误" => Some(40),
        "静默" => Some(99),
        _ => None,
    }
}

/// 级别顺序（从松到严）。
const 级别顺序: [&str; 5] = ["调试", "信息", "警告", "错误", "静默"];
/// 日志记录本身能用的级别（`静默` 只用于过滤，不能当消息级别）。
const 消息级别: [&str; 4] = ["调试", "信息", "警告", "错误"];

// 用 `thread_local`：`Val` 含 `Rc` 不满足 `Send`，放不进 `Mutex`；
// Rust 宿主是单线程的，这样就够（与 args.rs 同一理由）。
thread_local! {
    static 状态: RefCell<(String, String)> =
        RefCell::new(("信息".to_string(), String::new()));
}

fn 取状态<R>(f: impl FnOnce(&mut (String, String)) -> R) -> R {
    状态.with(|s| f(&mut s.borrow_mut()))
}

fn 输出(vm: &mut dyn BuiltinHost, 级别: &str, 内容: &[Val]) {
    let (当前, 前缀) = 取状态(|s| (s.0.clone(), s.1.clone()));
    let 阈值 = 级别序号(&当前).unwrap_or(20);
    if 级别序号(级别).unwrap_or(0) < 阈值 {
        return;
    }
    let mut 段: Vec<String> = Vec::new();
    if !前缀.is_empty() {
        段.push(前缀);
    }
    段.push(format!("[{级别}]"));
    for x in 内容 {
        段.push(display(x));
    }
    let 行 = 段.join(" ");
    // **写进 vm.output**（与 `打印` 同一条缓冲），不要直接 println!/eprintln!：
    // 宿主的 stdout 有缓冲、stderr 没有，两者混着写会让「日志行」跑到
    // 「打印行」前面去——五路对拍立刻暴露（M41 踩到）。
    vm.write_output(&行);
    vm.write_output("\n");
}

// ---------------------------------------------------------------------------
// M375：结构化日志（与 Python 侧逐字同文案、同轮转规则）
// ---------------------------------------------------------------------------

fn 要文本(v: &Val, 谁: &str) -> Result<String, crate::JishiError> {
    match v {
        Val::Str(s) => Ok(s.to_string()),
        other => Err(err(
            "类型错误",
            format!("{谁}要给文本，得到了「{}」", crate::type_label(other)),
        )),
    }
}

fn 查级别(v: &Val, 谁: &str, 允许静默: bool) -> Result<String, crate::JishiError> {
    let 名 = 要文本(v, &format!("「{谁}」的级别"))?;
    if 级别序号(&名).is_none() || (!允许静默 && 名 == "静默") {
        if 允许静默 {
            return Err(err(
                "值错误",
                format!("不认识级别「{名}」，可用的有：{}", 级别顺序.join("、")),
            ));
        }
        return Err(err(
            "值错误",
            format!(
                "不认识级别「{名}」，可用的有：{}（静默 只用于日志器过滤）",
                消息级别.join("、")
            ),
        ));
    }
    Ok(名)
}

fn 查日志器(v: &Val, 谁: &str) -> Result<crate::JDict, crate::JishiError> {
    let d = match v {
        Val::Dict(d) => d.clone(),
        other => {
            return Err(err(
                "类型错误",
                format!(
                    "「{谁}」的第一个参数要是日志器（日志.新建(...) 的返回值），得到了「{}」",
                    crate::type_label(other)
                ),
            ))
        }
    };
    for 键 in ["路径", "级别", "格式", "最大字节", "保留", "输出", "行们"] {
        let 有 = {
            let b = d.borrow();
            dict_get(&b, &Val::Str(键.into())).is_some()
        };
        if !有 {
            return Err(err(
                "值错误",
                format!(
                    "「{谁}」的第一个参数不是日志器（少了「{键}」配置 —— 用 日志.新建(...) 造一个）"
                ),
            ));
        }
    }
    Ok(d)
}

fn 非负整数(v: &Val, 名: &str) -> Result<i128, crate::JishiError> {
    match v {
        Val::Int(i) => {
            let n = i.get();
            if n < 0 {
                return Err(err(
                    "值错误",
                    format!("日志选项「{名}」不能是负数，现在是 {n}"),
                ));
            }
            Ok(n)
        }
        other => Err(err(
            "类型错误",
            format!(
                "日志选项「{名}」要给整数，得到了「{}」",
                crate::type_label(other)
            ),
        )),
    }
}

/// 当前本地时间：`年-月-日 时:分:秒.毫秒`（与 Python 侧同一算法：epoch 毫秒拆秒+余数）。
fn 时间文() -> String {
    let 毫 = super::datetime::现在毫秒();
    let 秒 = (毫 / 1000) as f64;
    let dt = super::datetime::local_from_unix(秒);
    format!(
        "{}.{:03}",
        super::datetime::strftime(&dt, "%Y-%m-%d %H:%M:%S"),
        毫 % 1000
    )
}

fn 轮转(路径: &str, 保留: i64) -> std::io::Result<()> {
    let p = std::path::Path::new(路径);
    if 保留 <= 0 {
        if p.exists() {
            std::fs::remove_file(p)?;
        }
        return Ok(());
    }
    let 最旧 = format!("{路径}.{保留}");
    if std::path::Path::new(&最旧).exists() {
        std::fs::remove_file(&最旧)?;
    }
    let mut i = 保留 - 1;
    while i >= 1 {
        let 源 = format!("{路径}.{i}");
        let 目 = format!("{路径}.{}", i + 1);
        if std::path::Path::new(&源).exists() {
            if std::path::Path::new(&目).exists() {
                std::fs::remove_file(&目)?;
            }
            std::fs::rename(&源, &目)?;
        }
        i -= 1;
    }
    if p.exists() {
        let 目 = format!("{路径}.1");
        if std::path::Path::new(&目).exists() {
            std::fs::remove_file(&目)?;
        }
        std::fs::rename(p, &目)?;
    }
    Ok(())
}

fn 落盘(路径: &str, 行: &str, 最大: i64, 保留: i64) -> Result<(), crate::JishiError> {
    let mut 数据 = Vec::with_capacity(行.len() + 1);
    数据.extend_from_slice(行.as_bytes());
    数据.push(b'\n');
    let p = std::path::Path::new(路径);
    let 错 = |e: std::io::Error| err("文件错误", format!("写日志文件「{路径}」失败：{e}"));
    if 最大 > 0 {
        if let Ok(元) = std::fs::metadata(p) {
            let 现 = 元.len() as i128;
            if 现 > 0 && 现 + 数据.len() as i128 > 最大 as i128 {
                轮转(路径, 保留).map_err(错)?;
            }
        }
    }
    let mut f = std::fs::OpenOptions::new()
        .create(true)
        .append(true)
        .open(p)
        .map_err(错)?;
    f.write_all(&数据).map_err(错)?;
    Ok(())
}

fn 写记录(
    d: &crate::JDict,
    级别: &str,
    消息: &str,
    上下文: &Val,
    vm: &mut dyn BuiltinHost,
) -> Result<String, crate::JishiError> {
    let (阈值, 格式, 路径, 输出, 最大, 保留) = {
        let b = d.borrow();
        let 取文 = |键: &str| -> String {
            match dict_get(&b, &Val::Str(键.into())) {
                Some(Val::Str(s)) => s.to_string(),
                _ => String::new(),
            }
        };
        let 取整 = |键: &str, 缺省: i64| -> i64 {
            match dict_get(&b, &Val::Str(键.into())) {
                Some(Val::Int(i)) => i.get() as i64,
                _ => 缺省,
            }
        };
        let 阈值 = 级别序号(&取文("级别")).unwrap_or(20);
        (
            阈值,
            取文("格式"),
            取文("路径"),
            取文("输出"),
            取整("最大字节", 0),
            取整("保留", 0),
        )
    };
    if 级别序号(级别).unwrap_or(0) < 阈值 {
        return Ok(String::new());
    }
    let 时 = 时间文();
    let 行 = if 格式 == "json" {
        let 包 = dict_new(vec![
            (Val::Str("时间".into()), Val::Str(时.into())),
            (Val::Str("级别".into()), Val::Str(级别.into())),
            (Val::Str("消息".into()), Val::Str(消息.into())),
            (Val::Str("上下文".into()), 上下文.clone()),
        ]);
        super::jsonmod::to_text(&包, None)?
    } else {
        let mut s = format!("{时} [{级别}] {消息}");
        if let Val::Dict(cd) = 上下文 {
            if !dict_items(&cd.borrow()).is_empty() {
                s.push(' ');
                s.push_str(&super::jsonmod::to_text(上下文, None)?);
            }
        }
        s
    };
    if !路径.is_empty() {
        落盘(&路径, &行, 最大, 保留)?;
    } else if 输出 == "标准错误" {
        vm.write_stderr(&行);
        vm.write_stderr("\n");
    } else if 输出 == "标准输出" {
        vm.write_output(&行);
        vm.write_output("\n");
    } else {
        let b = d.borrow();
        if let Some(Val::List(l)) = dict_get(&b, &Val::Str("行们".into())) {
            l.borrow_mut().push(Val::Str(行.clone().into()));
        }
    }
    Ok(行)
}

fn 记之一(
    args: &[Val],
    级别: &str,
    谁: &str,
    vm: &mut dyn BuiltinHost,
) -> Result<String, crate::JishiError> {
    查日志器(&args[0], 谁)?;
    let 消息 = 要文本(&args[1], "日志消息")?;
    let 上下文 = match args.get(2) {
        None | Some(Val::None_) => dict_new(vec![]),
        Some(v @ Val::Dict(_)) => v.clone(),
        Some(other) => {
            return Err(err(
                "类型错误",
                format!(
                    "日志上下文要给字典（或省略），得到了「{}」",
                    crate::type_label(other)
                ),
            ))
        }
    };
    let d = 查日志器(&args[0], 谁)?;
    写记录(&d, 级别, &消息, &上下文, vm)
}

pub(crate) fn module() -> HashMap<String, Val> {
    // M335：每次执行一份模块实例（VM 缓存），这里重置默认级别/前缀
    取状态(|s| {
        s.0 = "信息".to_string();
        s.1.clear();
    });
    table! { "日志";
        "级别们" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need_range("级别们", args, 0, 0)?;
            Ok(list_new(级别顺序.iter().map(|s| Val::Str(s.to_string().into())).collect()))
        },
        "设级别" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need_range("设级别", args, 1, 1)?;
            let 名 = match &args[0] { Val::Str(s) => s.to_string(), o => display(o) };
            if 级别序号(&名).is_none() {
                return Err(err(
                    "值错误",
                    format!("不认识级别「{名}」，可用的有：{}", 级别顺序.join("、")),
                ));
            }
            取状态(|s| s.0 = 名);
            Ok(Val::None_)
        },
        "取级别" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need_range("取级别", args, 0, 0)?;
            Ok(Val::Str(取状态(|s| s.0.clone()).into()))
        },
        "设前缀" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need_range("设前缀", args, 1, 1)?;
            let 名 = match &args[0] { Val::Str(s) => s.to_string(), o => display(o) };
            取状态(|s| s.1 = 名);
            Ok(Val::None_)
        },
        "调试" => |args: &[Val], vm: &mut dyn BuiltinHost| -> R {
            输出(vm, "调试", args);
            Ok(Val::None_)
        },
        "信息" => |args: &[Val], vm: &mut dyn BuiltinHost| -> R {
            输出(vm, "信息", args);
            Ok(Val::None_)
        },
        "警告" => |args: &[Val], vm: &mut dyn BuiltinHost| -> R {
            输出(vm, "警告", args);
            Ok(Val::None_)
        },
        "错误" => |args: &[Val], vm: &mut dyn BuiltinHost| -> R {
            输出(vm, "错误", args);
            Ok(Val::None_)
        },
        // ----- M375：结构化日志 -----
        "新建" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need_range("新建", args, 0, 1)?;
            let mut 路径 = String::new();
            let mut 级别 = "信息".to_string();
            let mut 格式 = "json".to_string();
            let mut 最大: i128 = 1048576;
            let mut 保留: i128 = 5;
            let mut 输出 = String::new();
            if let Some(选) = args.first() {
                if !matches!(选, Val::None_) {
                    let d = match 选 {
                        Val::Dict(d) => d.clone(),
                        other => {
                            return Err(err(
                                "类型错误",
                                format!(
                                    "「新建」的选项要给字典（或省略），得到了「{}」",
                                    crate::type_label(other)
                                ),
                            ))
                        }
                    };
                    let 对们 = dict_items(&d.borrow());
                    for (k, v) in 对们 {
                        let 键 = match &k {
                            Val::Str(s) => s.to_string(),
                            _ => display(&k),
                        };
                        match 键.as_str() {
                            "路径" => 路径 = 要文本(&v, "日志选项「路径」")?,
                            "级别" => 级别 = 查级别(&v, "新建", true)?,
                            "格式" => 格式 = 要文本(&v, "日志选项「格式」")?,
                            "最大字节" => 最大 = 非负整数(&v, "最大字节")?,
                            "保留" => 保留 = 非负整数(&v, "保留")?,
                            "输出" => 输出 = 要文本(&v, "日志选项「输出」")?,
                            other => {
                                return Err(err(
                                    "值错误",
                                    format!(
                                        "日志选项不认识「{other}」（可用：路径、级别、格式、最大字节、保留、输出）"
                                    ),
                                ))
                            }
                        }
                    }
                }
            }
            if 格式 != "json" && 格式 != "文本" {
                return Err(err(
                    "值错误",
                    format!("日志选项「格式」只能是 \"json\" 或 \"文本\"，得到了「{格式}」"),
                ));
            }
            if 输出 != "" && 输出 != "标准错误" && 输出 != "标准输出" {
                return Err(err(
                    "值错误",
                    format!(
                        "日志选项「输出」只能是 \"标准错误\" / \"标准输出\"（或省略=不落文件时放内存），得到了「{输出}」"
                    ),
                ));
            }
            if !路径.is_empty() && !输出.is_empty() {
                return Err(err(
                    "值错误",
                    "日志选项「路径」和「输出」不能同时给（给了路径就写文件）",
                ));
            }
            Ok(dict_new(vec![
                (Val::Str("路径".into()), Val::Str(路径.into())),
                (Val::Str("级别".into()), Val::Str(级别.into())),
                (Val::Str("格式".into()), Val::Str(格式.into())),
                (Val::Str("最大字节".into()), Val::Int(crate::jint::JInt::new(最大))),
                (Val::Str("保留".into()), Val::Int(crate::jint::JInt::new(保留))),
                (Val::Str("输出".into()), Val::Str(输出.into())),
                (Val::Str("行们".into()), list_new(vec![])),
            ]))
        },
        "记" => |args: &[Val], vm: &mut dyn BuiltinHost| -> R {
            need_range("记", args, 3, 4)?;
            let d = 查日志器(&args[0], "记")?;
            let 级别 = 查级别(&args[1], "记", false)?;
            let 消息 = 要文本(&args[2], "日志消息")?;
            let 上下文 = match args.get(3) {
                None | Some(Val::None_) => dict_new(vec![]),
                Some(v @ Val::Dict(_)) => v.clone(),
                Some(other) => {
                    return Err(err(
                        "类型错误",
                        format!(
                            "日志上下文要给字典（或省略），得到了「{}」",
                            crate::type_label(other)
                        ),
                    ))
                }
            };
            let 行 = 写记录(&d, &级别, &消息, &上下文, vm)?;
            Ok(Val::Str(行.into()))
        },
        "记调试" => |args: &[Val], vm: &mut dyn BuiltinHost| -> R {
            need_range("记调试", args, 2, 3)?;
            Ok(Val::Str(记之一(args, "调试", "记调试", vm)?.into()))
        },
        "记信息" => |args: &[Val], vm: &mut dyn BuiltinHost| -> R {
            need_range("记信息", args, 2, 3)?;
            Ok(Val::Str(记之一(args, "信息", "记信息", vm)?.into()))
        },
        "记警告" => |args: &[Val], vm: &mut dyn BuiltinHost| -> R {
            need_range("记警告", args, 2, 3)?;
            Ok(Val::Str(记之一(args, "警告", "记警告", vm)?.into()))
        },
        "记错误" => |args: &[Val], vm: &mut dyn BuiltinHost| -> R {
            need_range("记错误", args, 2, 3)?;
            Ok(Val::Str(记之一(args, "错误", "记错误", vm)?.into()))
        },
        "设记录级别" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need_range("设记录级别", args, 2, 2)?;
            let d = 查日志器(&args[0], "设记录级别")?;
            let 级别 = 查级别(&args[1], "设记录级别", true)?;
            dict_set(
                &mut d.borrow_mut(),
                Val::Str("级别".into()),
                Val::Str(级别.into()),
            );
            Ok(Val::None_)
        },
        "行们" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need_range("行们", args, 1, 1)?;
            let d = 查日志器(&args[0], "行们")?;
            let 源 = {
                let b = d.borrow();
                match dict_get(&b, &Val::Str("行们".into())) {
                    Some(Val::List(l)) => l.clone(),
                    _ => return Ok(list_new(vec![])),
                }
            };
            let 项们 = 源.borrow().clone();
            Ok(list_new(项们))
        },
    }
}
