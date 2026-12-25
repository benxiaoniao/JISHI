//! M343：崩溃与终止诊断（panic hook + 可捕获终止信号 + 崩溃日志）。
//!
//! ## 为什么要有这一站
//!
//! 中文字形 #1：长脚本（`校验判定.jsh` 56–62 秒）随机在第 19/25/29 秒**无任何输出**退出、
//! 退出码 −1；空睡脚本也会；计划任务起也一样 —— 用户分不清「语言崩了」还是「被外部杀了」。
//! 基石数据库 N7：0.3.7 约 50% 静默退出码 1、无 panic 信息。
//!
//! ## 能抓住什么、抓不住什么（如实说）
//!
//! | 情形 | 能不能抓 | 表现 |
//! |---|---|---|
//! | Rust panic（未 catch） | ✅ panic hook | stderr 一条诊断（消息+位置+短回溯）+ 日志；退出码 101 |
//! | Ctrl+C / Ctrl+Break（Windows）/ SIGINT（POSIX） | ✅ 信号处理 | stderr 一行原因 + 日志；退出码 **130** |
//! | 控制台关闭 / 关机（Windows）/ SIGTERM（POSIX） | ✅ 信号处理 | stderr 一行原因 + 日志；退出码 **143** |
//! | Windows `TerminateProcess` / 计划任务强杀 / POSIX `SIGKILL` | ❌ **不可捕获** | 无 stderr、无日志（退出码 Windows 常见 −1/1、POSIX 137）—— 靠阶段日志/断点续跑 |
//!
//! ## 崩溃日志
//!
//! * 默认：`$JISHI_HOME/crash.log`；`JISHI_HOME` 没设时 `~/.jishi/crash.log`
//!   （Windows `%USERPROFILE%\.jishi\crash.log`，POSIX `~/.jishi/crash.log`；没有 home 落临时目录）。
//! * `JISHI_CRASH_LOG` 直接指定文件路径（优先于默认）。
//! * 追加写，不覆盖旧记录；写不进去也不会二次崩溃，只在 stderr 注明失败原因。
//!
//! ⚠️ 环境变量 `JISHI_TEST_PANIC`（**只给判据/自检用**）：脚本正常跑完后按它的内容主动
//! `panic!`，用来验证崩溃日志链路；正常运行不设它，零影响。
//! `JISHI_TEST_SIGNAL`（同为判据用）模拟 Ctrl+C/SIGTERM/控制台事件，走同一套 `信号响应`。

use std::fmt::Write as _;
use std::fs;
use std::io::Write as _;
use std::path::PathBuf;
use std::sync::Once;

/// 未捕获 panic 的退出码（Rust 默认约定；文档写明）。
pub const 恐慌退出码: i32 = 101;
/// Ctrl+C / Ctrl+Break / SIGINT。
pub const 中断退出码: i32 = 130;
/// SIGTERM / 控制台关闭 / 关机。
pub const 终止退出码: i32 = 143;

static 已初始化: Once = Once::new();

/// 装 panic hook 与可捕获信号处理（幂等；`main` 第一件事就调它）。
pub fn 初始化() {
    已初始化.call_once(|| {
        安装恐慌钩子();
        安装信号();
    });
}

/// 崩溃日志路径（`JISHI_CRASH_LOG` → `$JISHI_HOME/crash.log` → `~/.jishi/crash.log`）。
pub fn 崩溃日志路径() -> PathBuf {
    if let Ok(v) = std::env::var("JISHI_CRASH_LOG") {
        let v = v.trim();
        if !v.is_empty() {
            return PathBuf::from(v);
        }
    }
    if let Ok(v) = std::env::var("JISHI_HOME") {
        let v = v.trim();
        if !v.is_empty() {
            return PathBuf::from(v).join("crash.log");
        }
    }
    let home = std::env::var("USERPROFILE")
        .ok()
        .filter(|s| !s.is_empty())
        .or_else(|| std::env::var("HOME").ok().filter(|s| !s.is_empty()));
    match home {
        Some(h) => PathBuf::from(h).join(".jishi").join("crash.log"),
        None => std::env::temp_dir().join("jishi").join("crash.log"),
    }
}

fn 时间戳() -> String {
    let secs = std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .map(|d| d.as_secs() as i64)
        .unwrap_or(0);
    let days = secs.div_euclid(86400);
    let rem = secs.rem_euclid(86400);
    // Howard Hinnant 的 civil_from_days（纯整数，不依赖第三方日期库）
    let z = days + 719468;
    let era = if z >= 0 { z } else { z - 146096 } / 146097;
    let doe = z - era * 146097;
    let yoe = (doe - doe / 1460 + doe / 36524 - doe / 146096) / 365;
    let y = yoe + era * 400;
    let doy = doe - (365 * yoe + yoe / 4 - yoe / 100);
    let mp = (5 * doy + 2) / 153;
    let d = doy - (153 * mp + 2) / 5 + 1;
    let m = mp + if mp < 10 { 3 } else { -9 };
    let y = y + if m <= 2 { 1 } else { 0 };
    format!(
        "{y:04}-{m:02}-{d:02} {:02}:{:02}:{:02} UTC",
        rem / 3600,
        (rem % 3600) / 60,
        rem % 60
    )
}

fn 程序名() -> String {
    std::env::current_exe()
        .ok()
        .and_then(|p| p.file_name().map(|s| s.to_string_lossy().to_string()))
        .unwrap_or_else(|| "jishi".to_string())
}

/// 组一条崩溃日志记录（与 Python 宿主同一格式，判据按这些关键行核对）。
pub fn 组记录(类型: &str, 消息: &str, 位置: Option<&str>, 回溯: Option<&str>) -> String {
    let mut 文 = String::new();
    let _ = writeln!(
        文,
        "==== 基石崩溃日志 {} pid={} 程序={} ====",
        时间戳(),
        std::process::id(),
        程序名()
    );
    let _ = writeln!(文, "类型：{类型}");
    let _ = writeln!(文, "消息：{消息}");
    if let Some(l) = 位置 {
        let _ = writeln!(文, "位置：{l}");
    }
    if let Some(b) = 回溯 {
        let _ = writeln!(文, "回溯（短）：");
        let _ = writeln!(文, "{b}");
    }
    let _ = writeln!(文);
    文
}

/// 追加写崩溃日志；返回 `Ok(路径)` 或 `Err(原因)`（**绝不 panic**）。
pub fn 落盘(记录: &str) -> Result<PathBuf, String> {
    let 路径 = 崩溃日志路径();
    if let Some(父) = 路径.parent() {
        if !父.as_os_str().is_empty() {
            let _ = fs::create_dir_all(父);
        }
    }
    let mut f = fs::OpenOptions::new()
        .create(true)
        .append(true)
        .open(&路径)
        .map_err(|e| e.to_string())?;
    f.write_all(记录.as_bytes()).map_err(|e| e.to_string())?;
    f.flush().map_err(|e| e.to_string())?;
    Ok(路径)
}

fn 短回溯() -> String {
    let 全 = std::backtrace::Backtrace::force_capture().to_string();
    let 行们: Vec<&str> = 全
        .lines()
        .filter(|l| !l.trim().is_empty())
        .take(14)
        .collect();
    if 行们.is_empty() {
        "（没有回溯信息）".to_string()
    } else if 行们.iter().all(|l| l.contains("<unknown>")) {
        // release 版 `strip = "symbols"`：帧能捕获，但函数名被剥掉（如实说，不装样子）
        format!(
            "（发布版已剥离符号：捕获到 {} 层调用帧，函数名不可见；精确位置见上一行）",
            行们.len()
        )
    } else {
        行们.join("\n")
    }
}

fn 安装恐慌钩子() {
    std::panic::set_hook(Box::new(|信息| {
        let 载荷 = 信息.payload();
        let 消息 = if let Some(s) = 载荷.downcast_ref::<&str>() {
            (*s).to_string()
        } else if let Some(s) = 载荷.downcast_ref::<String>() {
            s.clone()
        } else {
            "（非文本 panic 载荷）".to_string()
        };
        let 位置 = 信息
            .location()
            .map(|l| format!("{}:{}:{}", l.file(), l.line(), l.column()))
            .unwrap_or_else(|| "未知位置".to_string());
        let 回溯 = 短回溯();
        let 记录 = 组记录("panic", &消息, Some(&位置), Some(&回溯));
        let 写结果 = 落盘(&记录);
        // 先把正常输出刷出去（不丢 panic 之前已打印的内容）
        let _ = std::io::stdout().flush();
        let 日志说明 = match &写结果 {
            Ok(p) => format!("崩溃日志：{}", p.display()),
            Err(e) => format!("崩溃日志写入失败（{}）：{e}", 崩溃日志路径().display()),
        };
        let mut e = std::io::stderr().lock();
        let _ = writeln!(
            e,
            "基石：程序内部异常（panic），退出码 {恐慌退出码}\n  消息：{消息}\n  位置：{位置}\n  回溯（短）：\n{回溯}\n  {日志说明}"
        );
        let _ = e.flush();
    }));
}

/// 可捕获终止信号：写一行到 stderr + 落日志，然后按约定退出码退出。
fn 信号响应(名: &str, 说明: &str, 码: i32) -> ! {
    let 消息 = format!("收到终止信号 {名}（{说明}），退出码 {码}");
    let 记录 = 组记录("signal", &消息, None, None);
    let 写结果 = 落盘(&记录);
    let 日志说明 = match &写结果 {
        Ok(p) => format!("崩溃日志：{}", p.display()),
        Err(e) => format!("崩溃日志写入失败（{}）：{e}", 崩溃日志路径().display()),
    };
    let _ = std::io::stdout().flush();
    {
        let mut e = std::io::stderr().lock();
        let _ = writeln!(e, "基石：{消息}；{日志说明}");
        let _ = e.flush();
    }
    #[cfg(unix)]
    {
        extern "C" {
            fn _exit(code: i32) -> !;
        }
        // 信号处理里立刻退出（不走 atexit，避免重入）
        unsafe { _exit(码) }
    }
    #[cfg(windows)]
    {
        std::process::exit(码)
    }
    #[cfg(not(any(unix, windows)))]
    {
        std::process::exit(码)
    }
}

fn 信号信息_posix(sig: i32) -> (&'static str, &'static str, i32) {
    match sig {
        2 => ("SIGINT", "Ctrl+C / 中断", 中断退出码),
        15 => ("SIGTERM", "终止请求", 终止退出码),
        _ => ("SIG", "终止请求", 终止退出码),
    }
}

fn 信号信息_windows(事件: u32) -> (&'static str, &'static str, i32) {
    match 事件 {
        0 => ("Ctrl+C", "CTRL_C_EVENT", 中断退出码),
        1 => ("Ctrl+Break", "CTRL_BREAK_EVENT", 中断退出码),
        2 => ("控制台关闭", "CTRL_CLOSE_EVENT", 终止退出码),
        5 => ("系统关机", "CTRL_SHUTDOWN_EVENT", 终止退出码),
        6 => ("用户注销", "CTRL_LOGOFF_EVENT", 终止退出码),
        _ => ("控制台事件", "CTRL_EVENT", 终止退出码),
    }
}

/// 判据/自检用的「主动 panic」入口（`JISHI_TEST_PANIC`，在程序正常跑完后调用）。
/// 走**同一套** panic hook（stderr + 日志 + 退出码 101）；正常运行不设它，零影响。
pub fn 触发测试恐慌() {
    if let Ok(消息) = std::env::var("JISHI_TEST_PANIC") {
        if !消息.is_empty() {
            panic!("{消息}");
        }
    }
}

/// 判据/自检用的「模拟信号」入口（`JISHI_TEST_SIGNAL`）：
/// 走**同一条** `信号响应`（stderr 一行 + 日志 + 退出码），不改语言语义。
pub fn 模拟信号(名: &str) -> bool {
    let (名称, 说明, 码) = match 名 {
        "SIGINT" => 信号信息_posix(2),
        "SIGTERM" => 信号信息_posix(15),
        "CTRL_C_EVENT" => 信号信息_windows(0),
        "CTRL_BREAK_EVENT" => 信号信息_windows(1),
        "CTRL_CLOSE_EVENT" => 信号信息_windows(2),
        "CTRL_SHUTDOWN_EVENT" => 信号信息_windows(5),
        _ => return false,
    };
    信号响应(名称, 说明, 码)
}

#[cfg(unix)]
fn 安装信号() {
    extern "C" {
        fn signal(sig: i32, handler: usize) -> usize;
    }
    const SIGINT: i32 = 2;
    const SIGTERM: i32 = 15;
    const SIG_ERR: usize = usize::MAX;
    extern "C" fn 处理(sig: i32) {
        let (名, 说明, 码) = 信号信息_posix(sig);
        信号响应(名, 说明, 码);
    }
    unsafe {
        // 返回值是旧的处理器；SIG_ERR 表示装不上（不静默失败：写一句提醒）
        let r1 = signal(SIGINT, 处理 as *const () as usize);
        let r2 = signal(SIGTERM, 处理 as *const () as usize);
        if r1 == SIG_ERR || r2 == SIG_ERR {
            eprintln!("基石：装不上终止信号处理（继续运行，但 Ctrl+C/SIGTERM 只会默认退出）");
        }
    }
}

#[cfg(windows)]
fn 安装信号() {
    extern "system" {
        fn SetConsoleCtrlHandler(handler: Option<extern "system" fn(u32) -> i32>, add: i32) -> i32;
    }
    extern "system" fn 处理(事件: u32) -> i32 {
        let (名, 说明, 码) = 信号信息_windows(事件);
        信号响应(名, 说明, 码);
    }
    unsafe {
        let r = SetConsoleCtrlHandler(Some(处理), 1);
        if r == 0 {
            eprintln!("基石：装不上控制台信号处理（继续运行，但 Ctrl+C 只会默认退出）");
        }
    }
}
