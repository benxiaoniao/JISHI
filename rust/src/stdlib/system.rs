//! 标准库 `系统`（Python 侧 `jishi/stdlib/系统.py`，13 个函数）。
//!
//! 薄封装 `std::env` / `std::process`。两处要绕一下：
//!
//! - **`系统版本`**：`std` 没有这个 API。Windows 上绑 `RtlGetVersion`
//!   （`GetVersionEx` 会撒谎，说自己是 6.2），Unix 上取 `uname -v`。
//!   仍然是 FFI / 系统命令，**不是第三方 crate**。
//! - **`执行` 的超时**：`std::process::Child` 没有带超时的 `wait`，
//!   所以自己轮询 `try_wait`，超时就 `kill` 并报中文错。
//!   🔴 **两条流各起一个读线程**（M293）：管道只有 64KB，一边等退出一边不读，
//!   子进程写满就互锁 —— 大输出（如 `pytest --collect-only` 25 万字节）必挂到超时。
//!
//! `执行` 的输出按 Python 的顺序拼：**先 stdout、再 stderr**，都用
//! UTF-8（非法字节替换成 `\u{FFFD}`，与 Python 的 `errors="replace"` 同）。

use crate::BuiltinHost;
use std::collections::HashMap;
use std::io::Read;
use std::path::Path;
use std::process::{Command, Stdio};
use std::time::{Duration, Instant};

use super::{as_num, as_text, need, need_range, script_args, table, to_vec, R};
use crate::{err, Val};

// ---------------------------------------------------------------------------
// 默认程序打开（`系统.打开`）
// ---------------------------------------------------------------------------

/// 用系统默认程序打开一个文件 / 网址。**目标不存在（且不是网址）直接返回
/// `false`、什么都不启动** —— 这条规矩与另外四个执行器一致（见 Python 侧的
/// 说明），既挡掉「路径打错弹空白窗」，又让行为可判。
fn 打开(目标: &str) -> bool {
    if !目标.contains("://") && !Path::new(目标).exists() {
        return false;
    }
    启动(目标)
}

#[cfg(windows)]
fn 启动(目标: &str) -> bool {
    // `cmd /C start "" <目标>`：第一个空串是**窗口标题占位**（不占位的话，
    // 带引号的路径会被当成标题）。`start` 就是 Windows 上「用默认程序打开」。
    Command::new("cmd")
        .args(["/C", "start", "", 目标])
        .stdin(Stdio::null())
        .stdout(Stdio::null())
        .stderr(Stdio::null())
        .spawn()
        .is_ok()
}

#[cfg(target_os = "macos")]
fn 启动(目标: &str) -> bool {
    Command::new("open")
        .arg(目标)
        .stdin(Stdio::null())
        .stdout(Stdio::null())
        .stderr(Stdio::null())
        .spawn()
        .is_ok()
}

#[cfg(not(any(windows, target_os = "macos")))]
fn 启动(目标: &str) -> bool {
    Command::new("xdg-open")
        .arg(目标)
        .stdin(Stdio::null())
        .stdout(Stdio::null())
        .stderr(Stdio::null())
        .spawn()
        .is_ok()
}

// ---------------------------------------------------------------------------
// 系统版本
// ---------------------------------------------------------------------------

#[cfg(windows)]
mod ver {
    #[repr(C)]
    struct OsVersionInfoW {
        size: u32,
        major: u32,
        minor: u32,
        build: u32,
        platform_id: u32,
        csd: [u16; 128],
    }

    #[link(name = "ntdll")]
    extern "system" {
        fn RtlGetVersion(info: *mut OsVersionInfoW) -> i32;
    }

    /// 与 Python 的 `platform.version()` 对齐（`10.0.22631` 这种）。
    pub fn version() -> String {
        let mut v = OsVersionInfoW {
            size: std::mem::size_of::<OsVersionInfoW>() as u32,
            major: 0,
            minor: 0,
            build: 0,
            platform_id: 0,
            csd: [0u16; 128],
        };
        let ok = unsafe { RtlGetVersion(&mut v) } == 0;
        if ok {
            format!("{}.{}.{}", v.major, v.minor, v.build)
        } else {
            String::new()
        }
    }
}

#[cfg(not(windows))]
mod ver {
    pub fn version() -> String {
        // Python 的 `platform.version()` 在 Unix 上就是 `uname -v`
        match std::process::Command::new("uname").arg("-v").output() {
            Ok(o) => String::from_utf8_lossy(&o.stdout).trim().to_string(),
            Err(_) => String::new(),
        }
    }
}

fn os_name() -> String {
    match std::env::consts::OS {
        "windows" => "Windows".to_string(),
        "linux" => "Linux".to_string(),
        "macos" => "Darwin".to_string(),
        other => other.to_string(),
    }
}

/// `platform.machine()` 的名字 —— **四执行器必须逐字一致**（`probe_stdlib.py` 会比）。
///
/// 坑都在「Rust 的名字与宿主 `uname -m` 不一样」上：
/// * Windows：Python 给 `AMD64`，Rust 的 `ARCH` 是 `x86_64` ⇒ 要翻；
/// * **macOS arm64**：Apple 的 `uname -m` 给 **`arm64`**，而 Rust 的 `ARCH` 是
///   **`aarch64`** ⇒ 也要翻（2026-10-10 在 CI 的 macos-arm64 上抓到，
///   Windows / Linux 都复现不了）；
/// * Linux：两边都叫 `x86_64` / `aarch64` ⇒ 原样即可。
fn machine() -> String {
    match (std::env::consts::OS, std::env::consts::ARCH) {
        ("windows", "x86_64") => "AMD64".to_string(),
        ("windows", "x86") => "x86".to_string(),
        ("windows", "aarch64") => "ARM64".to_string(),
        ("macos", "aarch64") => "arm64".to_string(),
        (_, arch) => arch.to_string(),
    }
}

/// `platform.processor()`：Windows 上是 `PROCESSOR_IDENTIFIER`，
/// 其它平台 Python 一般给空串（于是模块给「未知」）。
fn processor() -> String {
    if cfg!(windows) {
        if let Ok(v) = std::env::var("PROCESSOR_IDENTIFIER") {
            if !v.is_empty() {
                return v;
            }
        }
    }
    String::new()
}

fn hostname() -> String {
    // M375：Unix（尤其 macOS）不能先读 HOSTNAME 环境变量 —— 那是 shell 变量，可能不是
    // 真实主机名（GitHub macOS runner 上会与 `gethostname(2)` 不一致），导致锁文件里
    // 的「主机名」对不上、陈旧锁不能回收。Windows 继续用 COMPUTERNAME；Unix 走系统调用。
    #[cfg(windows)]
    {
        if let Ok(v) = std::env::var("COMPUTERNAME") {
            if !v.is_empty() {
                return v;
            }
        }
    }
    #[cfg(unix)]
    {
        extern "C" {
            fn gethostname(buf: *mut u8, len: usize) -> i32;
        }
        let mut 缓 = [0u8; 256];
        let r = unsafe { gethostname(缓.as_mut_ptr(), 缓.len()) };
        if r == 0 {
            let n = 缓.iter().position(|&b| b == 0).unwrap_or(缓.len());
            let s = String::from_utf8_lossy(&缓[..n]).trim().to_string();
            if !s.is_empty() {
                return s;
            }
        }
    }
    if let Ok(v) = std::env::var("HOSTNAME") {
        if !v.is_empty() {
            return v;
        }
    }
    for f in ["/proc/sys/kernel/hostname", "/etc/hostname"] {
        if let Ok(s) = std::fs::read_to_string(f) {
            let s = s.trim().to_string();
            if !s.is_empty() {
                return s;
            }
        }
    }
    String::new()
}

// ---------------------------------------------------------------------------
// 执行外部命令
// ---------------------------------------------------------------------------

/// 一条命令的**纯文本表示**（不含任何 `Val`）。
///
/// 🔴 为什么要多这一层（M134，2026-10-24）：`Val` 里含 `Rc`（字符串/精确小数/
/// 日期/切片都是），而 **`Rc` 不是 `Send`** —— 拿 `Val` 去多线程直接编译不过。
/// 这正是 M114 那条规矩：**线程里一个 `Val` 都不跨**。
/// ⇒ 在主线程里把 `Val` 拆成纯 `String`，线程里只碰 `String`，回来再包成 `Val`。
pub(crate) enum 命令形 {
    /// 列表形式：程序 + 参数（**不经过 shell**，参数边界原样保留）。
    数组(Vec<String>),
    /// 文本形式：交给 shell 解析。
    文本(String),
}

/// 主线程里做：把 `Val` 拆成 `命令形`（这是**唯一**碰 `Val` 的地方）。
fn 拆命令(cmd: &Val) -> Result<命令形, crate::JishiError> {
    if matches!(cmd, Val::List(_)) {
        let parts = to_vec(cmd)?;
        if parts.is_empty() {
            return Err(err("值错误", "命令列表不能是空的"));
        }
        Ok(命令形::数组(parts.iter().map(as_text).collect()))
    } else {
        Ok(命令形::文本(as_text(cmd)))
    }
}

/// 线程里做：只碰 `命令形`（纯 String）。
fn 造命令(形: &命令形) -> Command {
    match 形 {
        命令形::数组(parts) => {
            let mut c = Command::new(&parts[0]);
            for a in &parts[1..] {
                c.arg(a);
            }
            c
        }
        命令形::文本(line) => {
            if cfg!(windows) {
                let mut c = Command::new("cmd");
                c.arg("/C").arg(line);
                c
            } else {
                let mut c = Command::new("sh");
                c.arg("-c").arg(line);
                c
            }
        }
    }
}

/// 造一个命令：列表按「程序 + 参数」走（不经过 shell），文本按 shell 走
/// ——与 Python 侧 `subprocess.run(list)` / `shell=True` 的分工一致。
fn build_command(cmd: &Val) -> Result<Command, crate::JishiError> {
    Ok(造命令(&拆命令(cmd)?))
}

/// 输出该怎么解码（M219）。`执行` / `执行详细` / `并行执行` 共用。
///
/// 🔴 为什么需要它：**外部命令吐的是字节，不是文本**。Windows 控制台程序
/// （`cmd` / `dir` / 老式 `.exe`）默认按**本机代码页**（简体中文 = GBK / 936）
/// 写 stdout —— 按 UTF-8 硬解出来就是一片 `����`，而用户看到的控制台里明明是中文。
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub(crate) enum 输出编码 {
    /// 先按 UTF-8 严格解；不合法再按**本机代码页**（Windows 的 ACP）解。
    /// 这是默认值 —— 现代工具（python / git / node）都吐 UTF-8，
    /// 老式 Windows 工具吐 GBK，两种都能读对。
    自动,
    Utf8,
    Gbk,
}

impl 输出编码 {
    fn 解析(名: &str) -> Result<输出编码, crate::JishiError> {
        match 名.trim().to_ascii_lowercase().as_str() {
            "" | "自动" | "auto" => Ok(输出编码::自动),
            "utf-8" | "utf8" => Ok(输出编码::Utf8),
            "gbk" | "936" | "gb2312" | "gb18030" | "cp936" => Ok(输出编码::Gbk),
            other => Err(err(
                "值错误",
                format!("不认识的输出编码「{other}」—— 能写的是：自动 / utf-8 / gbk"),
            )),
        }
    }

    fn 解码(self, bs: &[u8]) -> String {
        match self {
            输出编码::Utf8 => String::from_utf8_lossy(bs).to_string(),
            输出编码::Gbk => super::encode::gbk_解码宽松(bs),
            输出编码::自动 => {
                if let Ok(s) = std::str::from_utf8(bs) {
                    return s.to_string();
                }
                // 不是合法 UTF-8 ⇒ 大概率是本机代码页写出来的
                match 本机代码页() {
                    936 => super::encode::gbk_解码宽松(bs),
                    _ => String::from_utf8_lossy(bs).to_string(),
                }
            }
        }
    }
}

/// 本机 ANSI 代码页（Windows 才是真的；别的平台一律 65001 = UTF-8）。
///
/// 简体中文 Windows 是 **936**，所以「控制台输出按 GBK 解」这条在那边才生效。
/// 别的代码页（日文 932、西欧 1252…）这里不做码表 —— 那些语言用的是本项目的
/// 第三方码表之外的东西，按 UTF-8 替换处理，用户要准的写 `输出编码="gbk"`
/// 或自己拿 `编码` 模块转。
fn 本机代码页() -> u32 {
    #[cfg(windows)]
    {
        extern "system" {
            fn GetACP() -> u32;
        }
        // 安全：`GetACP` 无参数、返回本机代码页（不可能失败）。
        unsafe { GetACP() }
    }
    #[cfg(not(windows))]
    {
        65001
    }
}

/// 跑命令并收集输出（**原始字节**，由调用方决定怎么解码）。超时（秒）到就杀进程并报错。
fn run_capture(cmd: &Val, timeout: f64) -> Result<(i32, Vec<u8>, Vec<u8>), crate::JishiError> {
    let mut command = build_command(cmd)?;
    run_command(&mut command, timeout)
}

/// M344（P-13）：`并行执行` 里**单项失败**的退出码约定（与 Python 侧一致）。
const 码_启动失败: i32 = 127;   // 找不到程序 / 起不来
const 码_超时: i32 = 124;       // 超时被杀（GNU timeout 习惯）

/// 并行执行里的**单项**跑法：**不抛错** —— 失败折成 `(退出码, "", 原因)`。
fn run_capture_parts_项(形: &命令形, timeout: f64) -> (i32, Vec<u8>, Vec<u8>) {
    let mut command = 造命令(形);
    match run_command_项(&mut command, timeout) {
        Ok(v) => v,
        Err((码, 消息)) => (码, Vec::new(), 消息.into_bytes()),
    }
}

fn run_command(command: &mut Command, timeout: f64) -> Result<(i32, Vec<u8>, Vec<u8>), crate::JishiError> {
    run_command_项(command, timeout).map_err(|(_码, 消息)| err("运行期错误", 消息))
}

/// 跑命令并收集输出；失败给 `(退出码, 中文原因)`，由调用方决定抛错还是按项返回。
fn run_command_项(command: &mut Command, timeout: f64) -> Result<(i32, Vec<u8>, Vec<u8>), (i32, String)> {
    command.stdout(Stdio::piped()).stderr(Stdio::piped()).stdin(Stdio::null());
    let mut child = command
        .spawn()
        .map_err(|e| (码_启动失败, format!("执行命令失败：{e}")))?;

    // 🔴 **必须「边跑边读」**（M293 抓到的真 bug，2026-12-13）：
    //    原来是「轮询 try_wait 等它退出 → 退出后再 read_to_end 收两条流」。
    //    管道缓冲区只有 64KB：子进程写满就**堵在 write 上**，父进程又在等它退出 ——
    //    两边互锁，只能干等到超时。
    //    症状极隐蔽：小输出（判据里那些）永远正常，一碰到大输出就「命令执行超过 N 秒」，
    //    而那条命令其实 0.1 秒就跑完了（实测：`pytest --collect-only` 25 万字节 ⇒ 必挂）。
    //    ⇒ 两个流各起一个读线程，主线程只管等退出。
    let 出管 = child.stdout.take();
    let 错管 = child.stderr.take();
    let (送, 收) = std::sync::mpsc::channel::<(u8, Vec<u8>)>();
    起读线程(&送, 出管, 0);
    起读线程(&送, 错管, 1);
    drop(送);

    let deadline = Instant::now() + Duration::from_secs_f64(timeout.max(0.1));
    let status = loop {
        match child.try_wait() {
            Ok(Some(s)) => break s,
            Ok(None) => {
                if Instant::now() >= deadline {
                    let _ = child.kill();
                    let _ = child.wait();
                    return Err((码_超时, format!("命令执行超过 {timeout} 秒，已终止")));
                }
                std::thread::sleep(Duration::from_millis(5));
            }
            Err(e) => return Err((码_启动失败, format!("执行命令失败：{e}"))),
        }
    };

    // 子进程已退出 ⇒ 两个管道的写端都关了 ⇒ 读线程很快返回。
    // ⚠️ 给个上限而不是无限等：**孙进程攥着 stdout** 时管道永不 EOF
    //    （`进程` 模块为这件事专门规定「等待只等直接子进程」）——
    //    这里也不能让一句 `系统.执行` 把整台机器挂住。
    let mut out = Vec::new();
    let mut errout = Vec::new();
    for _ in 0..2 {
        match 收.recv_timeout(Duration::from_secs(10)) {
            Ok((0, v)) => out = v,
            Ok((_, v)) => errout = v,
            Err(_) => break,
        }
    }
    Ok((status.code().unwrap_or(-1), out, errout))
}

/// 给一条管道起一个读线程，读完把 `(编号, 字节)` 送回 `送`。
fn 起读线程<R: Read + Send + 'static>(
    送: &std::sync::mpsc::Sender<(u8, Vec<u8>)>,
    管: Option<R>,
    编号: u8,
) {
    let 送 = 送.clone();
    let mut 管 = 管;
    std::thread::spawn(move || {
        let mut v = Vec::new();
        if let Some(h) = 管.as_mut() {
            let _ = h.read_to_end(&mut v);
        }
        let _ = 送.send((编号, v));
    });
}

fn timeout_of(v: Option<&Val>) -> Result<f64, crate::JishiError> {
    match v {
        Some(x) => Ok(as_num(x)?.max(0.1)),
        None => Ok(10.0),
    }
}

pub(crate) fn module() -> HashMap<String, Val> {
    table! { "系统";
        // M306 + M310：事件钩子 —— 错误 / 显示 / 隐藏 / 内存告警（函数给 `空` = 取消登记）
        "当" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need("当", args, 2)?;
            let 事件 = match &args[0] {
                Val::Str(s) => s.to_string(),
                other => {
                    return Err(err(
                        "类型错误",
                        format!(
                            "「系统.当」的「事件」要文本，给的是{}",
                            crate::type_label(other)
                        ),
                    ))
                }
            };
            if !["错误", "显示", "隐藏", "内存告警"].contains(&事件.as_str()) {
                return Err(err(
                    "值错误",
                    format!(
                        "「系统.当」认不出事件「{事件}」，现在只有：错误 / 显示 / 隐藏 / 内存告警"
                    ),
                ));
            }
            let 清 = matches!(&args[1], Val::None_);
            let 可调 = matches!(
                &args[1],
                Val::Func(_)
                    | Val::WalkFn(_)
                    | Val::Builtin(_)
                    | Val::UserMethod { .. }
                    | Val::BoundMethod(_)
            );
            if !可调 && !清 {
                return Err(err(
                    "类型错误",
                    format!(
                        "「系统.当」的「函数」要函数或空，给的是{}",
                        crate::type_label(&args[1])
                    ),
                ));
            }
            if 事件 == "错误" {
                if 清 {
                    crate::frame::清错误钩子();
                } else {
                    crate::frame::设错误钩子(args[1].clone());
                }
            } else {
                super::platform::设生命周期钩子(&事件, if 清 { None } else { Some(args[1].clone()) });
            }
            Ok(Val::Bool(true))
        },
        // M310：系统.平台() —— 桌面 / 网页 / 微信小游戏 / 抖音小游戏
        "平台" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need("平台", args, 0)?;
            Ok(Val::Str(super::platform::平台名().into()))
        },
        // M310：系统.出口(名, 函数) —— 游戏注册可被宿主触发的入口（`空` 取消）
        "出口" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need("出口", args, 2)?;
            let 名 = match &args[0] {
                Val::Str(s) => s.to_string(),
                other => {
                    return Err(err(
                        "类型错误",
                        format!(
                            "「系统.出口」的「名」要文本，给的是{}",
                            crate::type_label(other)
                        ),
                    ))
                }
            };
            if 名.trim().is_empty() {
                return Err(err("值错误", "「系统.出口」的「名」不能是空文本"));
            }
            let 清 = matches!(&args[1], Val::None_);
            let 可调 = matches!(
                &args[1],
                Val::Func(_)
                    | Val::WalkFn(_)
                    | Val::Builtin(_)
                    | Val::UserMethod { .. }
                    | Val::BoundMethod(_)
            );
            if !可调 && !清 {
                return Err(err(
                    "类型错误",
                    format!(
                        "「系统.出口」的「函数」要函数或空，给的是{}",
                        crate::type_label(&args[1])
                    ),
                ));
            }
            super::platform::登记出口(&名, if 清 { None } else { Some(args[1].clone()) });
            Ok(Val::Bool(true))
        },
        // M310：系统.进口(名, 数据=空) —— 触发同名的出口回调（没登记给假）
        "进口" => |args: &[Val], vm: &mut dyn BuiltinHost| -> R {
            need_range("进口", args, 1, 2)?;
            let 名 = match &args[0] {
                Val::Str(s) => s.to_string(),
                other => {
                    return Err(err(
                        "类型错误",
                        format!(
                            "「系统.进口」的「名」要文本，给的是{}",
                            crate::type_label(other)
                        ),
                    ))
                }
            };
            if 名.trim().is_empty() {
                return Err(err("值错误", "「系统.进口」的「名」不能是空文本"));
            }
            let 数据 = match args.get(1) {
                None | Some(Val::None_) => crate::dict_new(Vec::new()),
                Some(v) => v.clone(),
            };
            super::platform::触发出口(vm, &名, 数据)
        },
        // M185：把那件东西交给**系统**去开 —— 默认程序 / 浏览器 / 文件管理器。
        //
        // 📌 与 `执行` 的区别：那个是「我起一个子进程、我要它的输出」；
        //    这个是「你替我打开」，**不等它**（用户会在那个程序里待多久都行）。
        "打开" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need("打开", args, 1)?;
            let 目标 = match &args[0] {
                Val::Str(s2) => s2.to_string(),
                other => {
                    return Err(err(
                        "类型错误",
                        format!("「系统.打开」要路径或网址（文本），给的是{}", crate::type_label(other)),
                    ))
                }
            };
            // 🔴 **四执行器一致的规矩**（Python 侧 `系统.打开` 的文档写着）：
            // 目标不存在（且不是网址）⇒ **返回假、什么都不启动**；交给系统失败
            // 也返回假，**不抛异常**。调用方自己决定怎么办。
            交给系统打开(&目标).map(Val::Bool)
        },
        "系统名" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need("系统名", args, 0)?;
            Ok(Val::Str(os_name().into()))
        },
        "系统版本" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need("系统版本", args, 0)?;
            Ok(Val::Str(ver::version().into()))
        },
        "机器架构" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need("机器架构", args, 0)?;
            Ok(Val::Str(machine().into()))
        },
        // M120：逻辑核数。用 `available_parallelism`（**不是**自己数 `/proc`）——
        // 它会尊重 cgroup / 亲和性掩码，也就是「真能并行的路数」。
        "CPU核数" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need("CPU核数", args, 0)?;
            let n = std::thread::available_parallelism()
                .map(|x| x.get())
                .unwrap_or(1);
            Ok(Val::Int(crate::jint::JInt::new(n as i128)))
        },
        "处理器" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need("处理器", args, 0)?;
            let p = processor();
            Ok(Val::Str(if p.is_empty() { "未知".to_string() } else { p }.into()))
        },
        "当前目录" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need("当前目录", args, 0)?;
            let d = std::env::current_dir()
                .map_err(|e| err("运行期错误", format!("取当前目录失败：{e}")))?;
            Ok(Val::Str(d.to_string_lossy().to_string().into()))
        },
        "改目录" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need("改目录", args, 1)?;
            let p = as_text(&args[0]);
            if !std::path::Path::new(&p).is_dir() {
                return Err(err("值错误", format!("「{p}」不是目录")));
            }
            std::env::set_current_dir(&p)
                .map_err(|e| err("运行期错误", format!("切换到「{p}」失败：{e}")))?;
            let d = std::env::current_dir()
                .map_err(|e| err("运行期错误", format!("取当前目录失败：{e}")))?;
            Ok(Val::Str(d.to_string_lossy().to_string().into()))
        },
        "环境变量" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need_range("环境变量", args, 1, 2)?;
            let name = as_text(&args[0]);
            let default = if args.len() > 1 { as_text(&args[1]) } else { String::new() };
            Ok(Val::Str(std::env::var(&name).unwrap_or(default).into()))
        },
        "设环境变量" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need("设环境变量", args, 2)?;
            std::env::set_var(as_text(&args[0]), as_text(&args[1]));
            Ok(Val::None_)
        },
        "执行" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need_range("执行", args, 1, 2)?;
            let t = timeout_of(args.get(1))?;
            let (_code, out, errout) = run_capture(&args[0], t)?;
            let 码 = 输出编码::自动;
            // Python 侧是 `(r.stdout or "") + (r.stderr or "")`
            Ok(Val::Str(format!("{}{}", 码.解码(&out), 码.解码(&errout)).into()))
        },
        // M133：**两条流分开**返回。`执行` 是老接口（stdout+stderr 拼一起），
        // 对拍要分开比 —— 「用户看到什么」是两条流加起来，合并了就只比了一半。
        //
        // M219：加了 `输出编码`（第三个位置参数）。为什么第 3 位而不是第 2 位：
        // `执行详细(命令, 超时)` 有存量调用（`tools/自测.jsh` 就是），
        // 把新参数插到第二位会**静默改掉那些调用的意思**（30 秒超时变编码名）。
        "执行详细" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need_range("执行详细", args, 1, 3)?;
            let t = timeout_of(args.get(1))?;
            let 编码 = match args.get(2) {
                None | Some(Val::None_) => 输出编码::自动,
                Some(v) => 输出编码::解析(&as_text(v))?,
            };
            let (code, out, errout) = run_capture(&args[0], t)?;
            Ok(crate::dict_new(vec![
                (Val::Str("输出".into()), Val::Str(编码.解码(&out).into())),
                (Val::Str("错误".into()), Val::Str(编码.解码(&errout).into())),
                (Val::Str("退出码".into()), Val::Int(crate::jint::JInt::new(code as i128))),
            ]))
        },
        // M134：**同时**跑一批命令，**结果顺序 = 输入顺序**（沿用 M114 那条）。
        // 复用 `concurrent::并行做` —— 它保序、首个错误胜出，wasm 上自动降级为顺序。
        "并行执行" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need_range("并行执行", args, 1, 3)?;
            let 路数 = match args.get(1) {
                Some(v) => crate::stdlib::concurrent::线程数(v)?,
                None => 4,
            };
            let t = timeout_of(args.get(2))?;
            let 项们 = crate::stdlib::concurrent::列出(
                &args[0], "「并行执行」的第一个参数（命令们）")?;
            // 🔴 **进线程前先拆成 **： 含 、不是 ，
            //    直接传进  编译都过不去（M114 的规矩：线程里不跨 Val）。
            let 形们: Vec<命令形> = 项们.iter().map(拆命令).collect::<Result<_, _>>()?;
            // M344（P-13）：单项失败**不抛错**（起不来 127 / 超时 124），其它项照常返回
            let 结果们 = crate::stdlib::concurrent::并行做(形们, 路数, |形: &命令形| {
                Ok::<(i32, Vec<u8>, Vec<u8>), crate::JishiError>(run_capture_parts_项(形, t))
            })?;
            // 回来再包成 Val（主线程）
            let 列表: Vec<Val> = 结果们.into_iter().map(|(code, out, errout)| {
                crate::dict_new(vec![
                    (Val::Str("输出".into()), Val::Str(输出编码::自动.解码(&out).into())),
                    (Val::Str("错误".into()), Val::Str(输出编码::自动.解码(&errout).into())),
                    (Val::Str("退出码".into()), Val::Int(crate::jint::JInt::new(code as i128))),
                ])
            }).collect();
            Ok(crate::list_new(列表))
        },
        "退出码" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need_range("退出码", args, 1, 2)?;
            let t = timeout_of(args.get(1))?;
            let (code, _, _) = run_capture(&args[0], t)?;
            Ok(Val::Int(crate::jint::JInt::new(code as i128)))
        },
        "主机名" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need("主机名", args, 0)?;
            Ok(Val::Str(hostname().into()))
        },
        // M373：`系统.退出(码)` —— **立即结束整个程序**（常驻 / 窗口程序的显式出口）。
        //
        // 为什么不走 `窗口.关闭` 的收尾：那是「关窗」，要问页面 / 走托盘 / 等收尾；
        // 这一条表达的是「现在就走」：`窗口.常驻(每拍)` 里接到退出指令直接退出，
        // 不管还剩几个窗口、托盘或子进程。与 Python 侧同口径（退出码 0–255；
        // 先刷 stdout / stderr 缓冲；不给码按 0）。
        "退出" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need_range("退出", args, 0, 1)?;
            let 码: i32 = match args.first() {
                None | Some(Val::None_) => 0,
                Some(Val::Int(i)) => {
                    let n = i.get();
                    if n < 0 || n > 255 {
                        return Err(err(
                            "值错误",
                            format!("「退出」的退出码要在 0–255 之间，现在是 {n}"),
                        ));
                    }
                    n as i32
                }
                Some(other) => {
                    return Err(err(
                        "类型错误",
                        format!(
                            "「退出」的退出码要给整数（0–255），给的是{}",
                            crate::type_label(other)
                        ),
                    ))
                }
            };
            #[cfg(target_arch = "wasm32")]
            {
                let _ = 码;
                Err(crate::err_with_hint(
                    "运行期错误",
                    "页面里不能结束宿主进程（浏览器 / 宿主决定什么时候收页面）",
                    "页面里要关窗用 窗口.关闭()；桌面脚本里用 系统.退出(码)".into(),
                ))
            }
            #[cfg(not(target_arch = "wasm32"))]
            {
                use std::io::Write;
                // 刚 `打印` 的那行不能丢：退出前把两条缓冲刷掉。
                let _ = std::io::stdout().flush();
                {
                    let mut e = std::io::stderr().lock();
                    let _ = e.flush();
                }
                std::process::exit(码);
            }
        },
        "打开" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need("打开", args, 1)?;
            let 目标 = as_text(&args[0]);
            Ok(Val::Bool(打开(&目标)))
        },
        "参数" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need("参数", args, 0)?;
            let items: Vec<Val> = script_args().into_iter().map(|s| Val::Str(s.into())).collect();
            Ok(crate::list_new(items))
        },
    }
}

/// M185：`系统.打开` 的实现 —— 三平台都**不用第三方 crate**。
///
/// | 平台 | 靠什么 | 注意 |
/// |---|---|---|
/// | Windows | `ShellExecuteW(NULL, "open", …)` | 返回值 **> 32** 才算成功（≤32 是错误码，0 是内存不足） |
/// | macOS | `open <目标>` | 起完就走 |
/// | Linux | `xdg-open <目标>` | 同上；桌面环境不一定装了它，装了也未必能开 |
///
/// ⚠️ **不等子进程结束**：用户可能把浏览器开一整天。所以 `spawn` 之后直接放手
/// —— 代价是 Linux 上会留一个僵尸（系统会在合适的时候回收）。用户不会为了
/// 打开文件调几千次，这个代价可以接受；真在意的话该用 double-fork，那要 `libc`。
fn 交给系统打开(目标: &str) -> Result<bool, crate::JishiError> {
    // 🔴 与另外四个执行器同一条规矩：不是网址、文件又不存在 ⇒ 直接假，
    //    连 ShellExecute / xdg-open 都不碰（「路径打错却弹个空白窗口」很难查）。
    if !目标.contains("://") && !std::path::Path::new(目标).exists() {
        return Ok(false);
    }
    #[cfg(windows)]
    {
        fn 宽(s: &str) -> Vec<u16> {
            s.encode_utf16().chain(std::iter::once(0)).collect()
        }
        #[link(name = "shell32")]
        extern "system" {
            fn ShellExecuteW(
                hwnd: isize,
                操作: *const u16,
                文件: *const u16,
                参数: *const u16,
                目录: *const u16,
                显示: i32,
            ) -> isize;
        }
        let 操 = 宽("open");
        let 文 = 宽(目标);
        let r = unsafe {
            ShellExecuteW(
                0,
                操.as_ptr(),
                文.as_ptr(),
                std::ptr::null(),
                std::ptr::null(),
                1, // SW_SHOWNORMAL
            )
        };
        // `> 32` 才是成功（≤32 是 ShellExecute 的错误码，0 还是「内存不足」）
        Ok(r > 32)
    }
    #[cfg(not(windows))]
    {
        #[cfg(target_os = "macos")]
        let 程序 = "open";
        #[cfg(not(target_os = "macos"))]
        let 程序 = "xdg-open";
        let 子 = std::process::Command::new(程序)
            .arg(目标)
            .stdin(std::process::Stdio::null())
            .stdout(std::process::Stdio::null())
            .stderr(std::process::Stdio::null())
            .spawn();
        match 子 {
            Ok(c) => {
                // 不 wait（见上）；`drop` 让它自己跑。
                drop(c);
                Ok(true)
            }
            // 起不来（没装 xdg-open 之类）也是「假」，不抛 —— 同 Python 侧的 `except: return False`
            Err(_) => Ok(false),
        }
    }
}
