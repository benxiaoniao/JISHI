//! IR 解释器（M351，仅 `JISHI_IR=1` 的测试/自检路径，不是产品默认）。
//!
//! 驱动方式：按提升后的 IR 的 **CFG/栈高/后继表** 逐步校验当前 VM 帧，然后让
//! VM 现有的语义实现执行**一条**字节码指令（`VM::ir单步`：与 VM 共用同一份
//! 语义函数/异常分发，不重写第二套语义）。这样：
//! - 提升若把块/栈高/后继弄错，Eval 会在运行期当场报错；
//! - 所有动态语义（内建、类、导入、异常/finally、回调）与默认 VM 同一实现，
//!   报错位置/调用链/退出码天然逐字相同。

use crate::ir::types::*;
use crate::ir::{lift, verify};
use crate::{err, op, Flow, JishiError, VM};

fn 提错误(e: &[String]) -> JishiError {
    err("运行期错误", format!("IR 校验失败：{}", e.join("；")))
}

fn 确保函数(程序: &mut 模块, vm: &VM, code_idx: usize) -> Result<(), JishiError> {
    if 程序.取函数(code_idx).is_some() {
        return Ok(());
    }
    let code = vm
        .module
        .codes
        .get(code_idx)
        .ok_or_else(|| err("运行期错误", format!("IR：代码块编号 {code_idx} 越界")))?;
    let f = lift::提升函数(&vm.module, code_idx, code)
        .map_err(|e| err("运行期错误", e))?;
    if let Err(e) = verify::验证函数(&f) {
        return Err(提错误(&e));
    }
    程序.函数.push(f);
    程序.函数.sort_by_key(|x| x.代码号);
    Ok(())
}

pub(crate) fn 执行(vm: &mut VM) -> Result<(), JishiError> {
    let mut 程序 = lift::提升模块(&vm.module).map_err(|e| err("运行期错误", e))?;
    if let Err(e) = verify::验证模块(&程序) {
        return Err(提错误(&e));
    }

    loop {
        if vm.frames.is_empty() {
            return Ok(());
        }
        let fi = vm.frames.len() - 1;
        let code_idx = vm.frames[fi].code_idx;
        let ip = vm.frames[fi].ip;
        确保函数(&mut 程序, vm, code_idx)?;

        let (步, 源pc数, 有本pc) = {
            let f = 程序.取函数(code_idx).unwrap();
            if ip >= f.源pc数 {
                (None, f.源pc数, false)
            } else {
                let 步 = f.pc表[ip].clone();
                let 有 = 步.高度 >= 0;
                (Some(步), f.源pc数, 有)
            }
        };

        if let Some(步) = &步 {
            if !有本pc {
                return Err(err(
                    "运行期错误",
                    format!(
                        "IR 执行校验失败：代码块 #{code_idx} 跑到静态不可达的 PC {ip}（源 PC 数 {源pc数}）"
                    ),
                ));
            }
            if !步.高度多态 {
                let base = vm.frames[fi].base;
                let 实际 = vm.stack.len().saturating_sub(base) as i64;
                if 实际 != 步.高度 {
                    return Err(err(
                        "运行期错误",
                        format!(
                            "IR 执行校验失败：代码块 #{code_idx} PC {ip} 的实际栈深 {实际} 与 IR 静态高度 {} 不符",
                            步.高度
                        ),
                    ));
                }
            }
        }

        let 源op = vm
            .module
            .codes
            .get(code_idx)
            .and_then(|c| c.instrs.get(ip))
            .map(|i| i.op)
            .unwrap_or(-1);
        let 旧帧数 = vm.frames.len();
        let flow = vm.ir单步(fi);
        match flow {
            Ok(Flow::Step) => {
                if vm.frames.is_empty() {
                    return Ok(());
                }
                let 新帧数 = vm.frames.len();
                let 新fi = 新帧数 - 1;
                let 新code = vm.frames[新fi].code_idx;
                let 新ip = vm.frames[新fi].ip;
                if 新帧数 == 旧帧数 {
                    // 同一帧：检查下一 PC 在 IR 后继表里
                    if let Some(步) = &步 {
                        let 是控制 = matches!(
                            源op,
                            x if x == op::JUMP
                                || x == op::POP_JUMP_IF_FALSE
                                || x == op::POP_JUMP_IF_TRUE
                                || x == op::JUMP_IF_FALSE_OR_POP
                                || x == op::FOR_ITER
                                || x == op::CHECK_SIGNAL
                        );
                        if 是控制 {
                            if !步.后继.contains(&新ip) {
                                return Err(err(
                                    "运行期错误",
                                    format!(
                                        "IR 执行校验失败：代码块 #{code_idx} PC {ip} 执行后落到 PC {新ip}，不在 IR 后继表 {:?} 中",
                                        步.后继
                                    ),
                                ));
                            }
                        } else if 新ip != ip + 1 {
                            // 返回落在 finally / 结束处理：允许跳到合法且可达的 PC
                            let 合法 = matches!(源op, x if x == op::RETURN || x == op::END_FINALLY)
                                && 程序
                                    .取函数(code_idx)
                                    .map(|f| 新ip < f.源pc数 && f.pc表[新ip].高度 >= 0)
                                    .unwrap_or(false);
                            if !合法 {
                                return Err(err(
                                    "运行期错误",
                                    format!(
                                        "IR 执行校验失败：代码块 #{code_idx} PC {ip}（op {源op}）顺序执行后落到 PC {新ip}（应为 {}）",
                                        ip + 1
                                    ),
                                ));
                            }
                        }
                    }
                } else if 新帧数 == 旧帧数 + 1 {
                    // CALL 压入一帧：新帧必须从 PC 0 开始
                    if 新ip != 0 {
                        return Err(err(
                            "运行期错误",
                            format!(
                                "IR 执行校验失败：新帧（代码块 #{新code}）入口 PC 应为 0，实际 {新ip}"
                            ),
                        ));
                    }
                }
            }
            Ok(Flow::Return) => {
                vm.pop_frame();
                if vm.frames.is_empty() {
                    return Ok(());
                }
            }
            Ok(Flow::Halt) => {
                vm.pop_frame();
                return Ok(());
            }
            Ok(Flow::Call) => {
                // execute_frame 不再返回 Call；保守忽略（等同继续）
            }
            Ok(Flow::Signal(s)) => {
                if !vm.dispatch_signal(s, None)? {
                    return Err(err("运行期错误", "中断/继续没有对应的循环"));
                }
            }
            Ok(Flow::Error(mut e)) | Err(mut e) => {
                let 出错帧 = vm.frames.len().saturating_sub(1);
                vm.fill_error_loc(&mut e, 出错帧);
                vm.snapshot_trace(&mut e);
                let 已处理 = vm.dispatch_exception(&e, None)?;
                if !已处理 {
                    return Err(e);
                }
            }
        }
    }
}
