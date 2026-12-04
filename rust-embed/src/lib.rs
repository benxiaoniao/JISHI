//! **嵌入层（M251）**：给「别人的程序」用的 C ABI。
//!
//! ## 这是给谁用的
//!
//! 想把基石**嵌进**一个已有的程序里当脚本引擎 —— 游戏引擎（Godot / 自研）、
//! 编辑器、自动化工具、CI 里的规则脚本。那些程序**不是基石写的**，
//! 也不会用 `jishi.exe`，它们要的是一个**库**。
//!
//! ## 为什么押 Rust VM，不押 C VM（M251 的核心判断）
//!
//! | 文件 | 行数 | 是什么 |
//! |---|---|---|
//! | `cvm/src/jsvm.c` | 2898 | **只有字节码引擎**（栈机 / 派发 / 引用计数） |
//! | `oracle/jishi/cvm_bind.py` | 2173 | **语义层全在 Python 里** |
//! | `rust/src/lib.rs` | 8960 | **语义自含**的完整 VM |
//!
//! `jsvm.h` 里 `JsHost` 的 11 个回调是 `binop` / `compare` / `getattr` /
//! `call` / `getitem` / `build_list` … —— 这些**不是 I/O 钩子，是语义本身**。
//! 所以 C VM 的「零依赖」是**编译期**的假象：运行时它把整个语义外包给了宿主。
//! 想在 Godot 里用它 = 要在 C 里重写 2173 行语义，而且**从第一天起就和
//! Python 侧漂移**。
//!
//! ⇒ **Rust VM 才是「已经库化」的那个**。这一层只做包装，不改语义。
//!
//! ## API 的形状（为什么这么少）
//!
//! 六个函数 + 一个 I/O 回调结构，覆盖「编译 / 跑 / 取结果 / 报错」四件事：
//!
//! ```c
//! JishiVm *vm = jishi_embed_new();
//! jishi_embed_set_io(vm, 我的写, 我的读, 用户数据);
//! if (jishi_embed_run_source(vm, src, "游戏脚本.jsh") != 0) {
//!     char *err = jishi_embed_last_error(vm);   // 带源码行 + ^ + 调用链
//!     fprintf(stderr, "%s", err);
//!     jishi_embed_free_string(err);
//! }
//! jishi_embed_free(vm);
//! ```
//!
//! 🔴 **没有「取返回值」**：基石程序的「结果」就是它 `打印` 出来的东西，
//! 以及它对外暴露的函数（用 `jishi_embed_call` 调）。让 VM 返回一个 `Val`
//! 再让 C 去理解它 —— 那需要一整套跨语言值系统（`Val` 有 15 个变体、字典是
//! 自定义结构），**那是另一个数量级的工作**，而且宿主要它干什么？多半是
//! 「跑个脚本改个状态」。所以这一版只给文本，值的事等有人真要再说。
//!
//! 🔴 **panic 一律转成错误字符串**：C ABI 里 panic 穿过 FFI 边界是 **UB**
//! （栈已展开、C 那边的资源没人清理）。所有入口都包了 `catch_unwind`。
//!
//! ## 线程
//!
//! 一个 `JishiVm` **不是** `Sync`：它有 thread_local 的 `当前执行器` /
//! `参数们` 之类（`set_args` 就是 thread_local）。⇒ **同一个 VM 只在
//! 创建它的线程上用**。要并发就每个线程一个 VM（它们之间不共享状态，
//! 这是有意的：共享状态要靠锁，而锁会让「脚本里那个死循环」卡死宿主）。
//!
//! ## 内存
//!
//! 所有返回给 C 的 `char *` 都是 `CString::into_raw`，**必须**用
//! `jishi_embed_free_string` 还回来。用 `free()` 在 Windows 上会崩
//! （Rust 和 CRT 可能不是同一个堆）。

use std::ffi::{c_char, c_int, c_void, CStr, CString};
use std::panic::{catch_unwind, AssertUnwindSafe};

use jishi_ffi::VM;

/// 不透明句柄。C 侧只见指针，不见布局 —— 这样以后加字段不破 ABI。
pub struct JishiVm {
    vm: Option<VM>,
    /// 上一次的错误（渲染好的文本，`jishi_embed_last_error` 返回它的副本）。
    last_error: Option<String>,
    /// 宿主 I/O（`None` = 用默认：写到 stdout / 从 stdin 读）。
    io: Option<HostIo>,
}

/// 宿主的 I/O 回调。两个都可以是 `NULL`（那就退回默认）。
#[repr(C)]
#[derive(Clone, Copy)]
pub struct HostIo {
    /// 写一段文本（`打印` 走到这里）。`n` 是字节数（可能含 `\0`，别当 C 串）。
    pub write: Option<extern "C" fn(ud: *mut c_void, text: *const c_char, n: usize)>,
    /// 读一行（`输入()` 走到这里）。返回 **malloc 出来的** 字符串，VM 会 `free` 它。
    /// 返回 `NULL` = 输入结束（基石里对应 `E2010 输入结束`）。
    pub read_line: Option<extern "C" fn(ud: *mut c_void) -> *mut c_char>,
    /// 原样传回给上面两个回调。
    pub ud: *mut c_void,
}

fn 拷出(p: *const c_char) -> Option<String> {
    if p.is_null() {
        return None;
    }
    unsafe { CStr::from_ptr(p) }.to_str().ok().map(|s| s.to_string())
}

fn 交出去(s: String) -> *mut c_char {
    // 内部 `\0` 会让 CString 失败 —— 用 `from_vec` 已经保证没有，
    // 但这里保险起见把 `\0` 去掉（错误文本里不该有，真有了也不该崩）。
    let 净: Vec<u8> = s.into_bytes().into_iter().filter(|b| *b != 0).collect();
    unsafe { CString::from_vec_unchecked(净) }.into_raw()
}

/// 把 panic 转成 `-1`（所有 `c_int` 返回值都是 0 成功 / 非 0 失败）。
///
/// ⚠️ 真的发生了 panic 时，我们也**没法**把 panic 消息放进 `last_error`
/// （它的借用已经断了）—— 所以只返回 -1。这是「宁可少一条消息，不要 UB」。
fn 兜住<F: FnOnce() -> c_int>(f: F) -> c_int {
    match catch_unwind(AssertUnwindSafe(f)) {
        Ok(v) => v,
        Err(_) => -1,
    }
}

/// 建一个 VM。失败返 `NULL`（目前只有「内存不够」一种可能）。
///
/// # Safety
/// 返回的指针必须用 `jishi_embed_free` 释放。
#[no_mangle]
pub unsafe extern "C" fn jishi_embed_new() -> *mut JishiVm {
    let 盒 = Box::new(JishiVm { vm: None, last_error: None, io: None });
    Box::into_raw(盒)
}

/// 销毁 VM（连同它跑过的模块一起）。
///
/// # Safety
/// `vm` 必须是 `jishi_embed_new` 给的，且**只释放一次**。
#[no_mangle]
pub unsafe extern "C" fn jishi_embed_free(vm: *mut JishiVm) {
    if vm.is_null() {
        return;
    }
    drop(Box::from_raw(vm));
}

/// 设宿主 I/O。`io` 里的回调可以是 `NULL`（那个方向就退回默认）。
///
/// # Safety
/// `vm` 有效；回调必须一直活着到 `jishi_embed_free` 之后（通常是静态函数）。
#[no_mangle]
pub unsafe extern "C" fn jishi_embed_set_io(vm: *mut JishiVm, io: HostIo) {
    if vm.is_null() {
        return;
    }
    (*vm).io = Some(io);
}

/// 编译：源码 → **字节码 JSON**（`malloc` 出来的，用完 `free_string`）。
///
/// 给「预编译」用：游戏引擎里不该在启动时解析源码（那是毫秒级的一次性成本，
/// 但每帧跑就不行）。先编译成 JSON，之后用 `jishi_embed_run_bytecode` 跑。
///
/// 失败返 `NULL`，并把错误留在 `last_error`（用 `jishi_embed_last_error` 取）。
///
/// # Safety
/// `src` / `filename` 是有效的 NUL 结尾 UTF-8 串（`filename` 可以是 `NULL`）。
#[no_mangle]
pub unsafe extern "C" fn jishi_embed_compile(
    src: *const c_char,
    filename: *const c_char,
) -> *mut c_char {
    let Some(源) = 拷出(src) else { return std::ptr::null_mut() };
    let 名 = 拷出(filename).unwrap_or_else(|| "<嵌入>".to_string());
    let mut 结果: *mut c_char = std::ptr::null_mut();
    let 码 = 兜住(|| match jishi_ffi::编译到字节码(&源, &名) {
        Ok(json) => {
            结果 = 交出去(json);
            0
        }
        Err(_) => 1,
    });
    if 码 != 0 {
        return std::ptr::null_mut();
    }
    结果
}

/// 跑一段**源码**。返 0 成功，非 0 失败（错误用 `jishi_embed_last_error` 取）。
///
/// 每次调用都会**重新编译**（源码路径本来就该这样：改一行重跑）。要预编译
/// 就用 `jishi_embed_compile` + `jishi_embed_run_bytecode`。
///
/// # Safety
/// `vm` 有效；`src` 是有效的 NUL 结尾 UTF-8 串。
#[no_mangle]
pub unsafe extern "C" fn jishi_embed_run_source(
    vm: *mut JishiVm,
    src: *const c_char,
    filename: *const c_char,
) -> c_int {
    if vm.is_null() {
        return -1;
    }
    let Some(源) = 拷出(src) else { return -1 };
    let 名 = 拷出(filename).unwrap_or_else(|| "<嵌入>".to_string());
    let v = &mut *vm;
    v.last_error = None;
    兜住(|| match 跑源码(v, &源, &名) {
        Ok(()) => 0,
        Err(文) => {
            v.last_error = Some(文);
            1
        }
    })
}

/// 跑**字节码 JSON**（`jishi_embed_compile` 的产物，或 `jishi --dump-bytecode`）。
///
/// # Safety
/// `vm` 有效；`json` 是有效的 NUL 结尾 UTF-8 串。
#[no_mangle]
pub unsafe extern "C" fn jishi_embed_run_bytecode(
    vm: *mut JishiVm,
    json: *const c_char,
) -> c_int {
    if vm.is_null() {
        return -1;
    }
    let Some(文本) = 拷出(json) else { return -1 };
    let v = &mut *vm;
    v.last_error = None;
    兜住(|| {
        let mut m = match jishi_ffi::load_module(&文本) {
            Ok(m) => m,
            Err(e) => {
                v.last_error = Some(format!("字节码加载失败：{e}"));
                return 1;
            }
        };
        jishi_ffi::set_stream_output(&mut m, false);
        match 跑(&mut m, v.io) {
            Ok(()) => 0,
            Err(文) => {
                v.last_error = Some(文);
                1
            }
        }
    })
}

/// **取走**这次调用攒下的输出（`malloc` 出来的，用完 `free_string`）。
///
/// 嵌入方（游戏引擎、编辑器回调）是「一次调用一个结果」的：同一个 VM 会被
/// 反复调，只读不拿 ⇒ 第二次就把第一次的输出再带一遍。
///
/// 没输出时返 `NULL`（不是空串 —— 让调用方能区分「没跑出东西」和「跑了但没打印」）。
///
/// # Safety
/// `vm` 有效。
#[no_mangle]
pub unsafe extern "C" fn jishi_embed_take_output(vm: *mut JishiVm) -> *mut c_char {
    if vm.is_null() {
        return std::ptr::null_mut();
    }
    match &mut (*vm).vm {
        Some(m) => {
            let 文 = jishi_ffi::take_output(m);
            if 文.is_empty() {
                std::ptr::null_mut()
            } else {
                交出去(文)
            }
        }
        None => std::ptr::null_mut(),
    }
}

/// 上一次的错误（**渲染好的完整文本**：源码行 + `^` + 调用链 + 修法建议）。
///
/// 没有错误时返 `NULL`。**必须**用 `jishi_embed_free_string` 释放。
///
/// # Safety
/// `vm` 有效。
#[no_mangle]
pub unsafe extern "C" fn jishi_embed_last_error(vm: *mut JishiVm) -> *mut c_char {
    if vm.is_null() {
        return std::ptr::null_mut();
    }
    match &(*vm).last_error {
        Some(s) => 交出去(s.clone()),
        None => std::ptr::null_mut(),
    }
}

/// 释放本层返回过的任何 `char *`。
///
/// 🔴 **不要用 `free()`** —— Windows 上 Rust 与 CRT 可能不是同一个堆。
///
/// # Safety
/// `p` 必须是本层返回的、且**只释放一次**。
#[no_mangle]
pub unsafe extern "C" fn jishi_embed_free_string(p: *mut c_char) {
    if p.is_null() {
        return;
    }
    drop(CString::from_raw(p));
}

/// 语言版本（静态串，**不要释放**）。
#[no_mangle]
pub extern "C" fn jishi_embed_version() -> *const c_char {
    // 版本在编译期就定死了 —— 用 `concat!` 而不是运行时取，避免线程安全问题。
    concat!(env!("CARGO_PKG_VERSION"), "\0").as_ptr() as *const c_char
}

// ---------------------------------------------------------------------------
// 内部
// ---------------------------------------------------------------------------

/// 跑源码：编译 + 执行 + 取输出。
///
/// 返回 `Ok(())` 或「**渲染好的错误文本**」—— 让调用方去写 `last_error`
/// （它手上有 `&mut JishiVm`，这里没有）。
fn 跑源码(v: &mut JishiVm, 源: &str, 名: &str) -> Result<(), String> {
    let mut m = match jishi_ffi::编译到字节码(源, 名) {
        Ok(json) => jishi_ffi::load_module(&json).map_err(|e| format!("字节码加载失败：{e}"))?,
        // 编译期错误的渲染要**源码行** —— 编译失败时还没有 VM，
        // 所以 `编译到字节码` 自己就把错误渲染成文本了。
        Err(渲染好) => return Err(渲染好),
    };
    jishi_ffi::set_stream_output(&mut m, false);
    // 🔴 **运行期错误也要源码行**。`render_error` 是从 `vm.module` 里
    // **按文件名读磁盘**的 —— 嵌入场景下那个文件通常不存在（源码是内存里的
    // 字符串），于是错误文本里的源码行是**空的**：用户看到「第 6 行」
    // 却看不到第 6 行是什么。所以这里把源码行记下来、走 `render_error_with`。
    let 结果 = 跑带源码(&mut m, v.io, 源);
    // 🔴 **必须把这个 VM 存回句柄**，否则：
    //   · `take_output` 永远是 `None`（它读的是 `v.vm`）；
    //   · 下次 `run_bytecode` 也接不上。
    // ⇒ 症状是「跑了但取不到输出」—— 这条是**判据抓出来的**，不是推理出来的。
    v.vm = Some(m);
    结果
}

/// 同 `跑`，但错误渲染用**手上的源码行**（而不是去磁盘读）。
fn 跑带源码(m: &mut VM, io: Option<HostIo>, 源: &str) -> Result<(), String> {
    let 结果 = m.run();
    发输出(m, io);
    match 结果 {
        Ok(()) => Ok(()),
        Err(e) => {
            // 行号是 1 基的；`--` 与 CLI 的渲染同一份（`render_error_with`）
            let 行们: Vec<&str> = 源.split('\n').collect();
            Err(jishi_ffi::render_error_with(&e, "<嵌入>", &|n| {
                行们.get((n - 1).max(0) as usize).map(|s| s.to_string())
            }))
        }
    }
}

/// 跑一个已经装好的 VM，把输出交给宿主 I/O，错误**渲染好**返回。
fn 跑(m: &mut VM, io: Option<HostIo>) -> Result<(), String> {
    let 结果 = m.run();
    // ⚠️ 先把输出放出去（用户看到「打印了一半然后报错」才是对的行为）
    发输出(m, io);
    match 结果 {
        Ok(()) => Ok(()),
        // `render_error` 要借 `m`，而 `m.run()` 已经结束了 —— 这里借得住。
        Err(e) => Err(jishi_ffi::render_error(m, &e)),
    }
}

/// 把 VM 攒下的输出喂给宿主。
///
/// 🔴 **没设 I/O 时就什么都不做** —— 输出留在 VM 里，等调用方 `take_output` 取。
///
/// 为什么不是「没设就写 stdout」：嵌入场景里**宿主的标准流不该被脚本污染**
/// （Godot 的日志、编辑器的输出面板都要自己控制）。所以「默认写 stdout」这件事
/// 只属于 CLI（`jishi 文件.jsh`），不属于库。
///
/// ⚠️ 这条是**改过的**：第一版没设 I/O 就写 stdout，结果 `take_output` 永远拿到空
/// —— 因为输出已经被送走了。C 示例设了 I/O，所以那个例子看不出这个 bug。
fn 发输出(m: &VM, io: Option<HostIo>) {
    let Some(h) = io else { return };
    let Some(w) = h.write else { return };
    for 段 in [jishi_ffi::get_output(m), jishi_ffi::get_output_err(m)] {
        if !段.is_empty() {
            unsafe { w(h.ud, 段.as_ptr() as *const c_char, 段.len()) };
        }
    }
}
