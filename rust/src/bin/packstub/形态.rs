//! **安装档**（M288c）：每用户 / 所有用户，以及「要不要提权」这件事。
//!
//! ## 两档分别动哪些地方
//!
//! | | 每用户（默认） | 所有用户 |
//! |---|---|---|
//! | 目录 | `%LOCALAPPDATA%\Programs\<名字>` | `%ProgramFiles%\<名字>` |
//! | 注册表 | `HKCU\…\Uninstall\<名字>`（含 `Software\Classes` 关联） | `HKLM\…` |
//! | PATH | `HKCU\Environment` | `HKLM\SYSTEM\…\Environment`（系统 PATH） |
//! | 开始菜单 | `%APPDATA%\…\Start Menu\Programs` | `%ProgramData%\…\Start Menu\Programs` |
//! | UAC | 不需要 | **要**（`runas` 自提权一次） |
//!
//! ## 🔴 三条硬规矩
//!
//! 1. **两档互斥**：装到一档时若发现另一档已装，**先说清楚再让用户选**
//!    （迁移 / 先卸 / 取消），**不许默默装第二份** —— M283 那个「升一次装了两份」
//!    的坑就是这么来的。
//! 2. **升级跟档**：升级前读注册表判断原来装在哪一档，**不换档**。
//!    用户双击升级包时不该被系统问一次 UAC（除非原来就是所有用户档）。
//! 3. **提权只做一次**：提权后的子进程带 `JISHI_SETUP_ELEVATED=1` 环境变量，
//!    看到它就不再提权（否则会无限套娃）。父进程**等子进程结束并回传退出码**。
//!
//! ## 为什么用 `ShellExecuteExW` 而不是 `CreateProcessW`
//!
//! `runas` 这个动作只有 Shell 认识：它走的是 AppInfo 服务（UAC 提权对话框）。
//! `CreateProcess` 拿不到提权令牌 —— 它只能继承父进程的。所以用
//! `ShellExecuteExW` + `SEE_MASK_NOCLOSEPROCESS` 拿到进程句柄，再 `Wait`。

use std::path::{Path, PathBuf};

/// 装在谁的名下。
#[derive(Clone, Copy, PartialEq, Eq, Debug, Default)]
pub enum 档 {
    /// 装在当前用户名下（免提权）—— 默认档
    #[default]
    每用户,
    所有用户,
}

impl 档 {
    pub fn 键(self) -> &'static str {
        match self {
            档::每用户 => "user",
            档::所有用户 => "all",
        }
    }

    pub fn 说明(self) -> &'static str {
        match self {
            档::每用户 => "每用户",
            档::所有用户 => "所有用户",
        }
    }

    pub fn 解析(s: &str) -> Option<档> {
        match s.trim().to_ascii_lowercase().as_str() {
            "user" | "current" | "每用户" => Some(档::每用户),
            "all" | "allusers" | "machine" | "所有用户" => Some(档::所有用户),
            _ => None,
        }
    }

    /// 这一档要不要提权（在**已经**是管理员时就不用）。
    pub fn 要提权(self) -> bool {
        self == 档::所有用户 && !是管理员()
    }
}

/// 这一档的默认安装目录。
pub fn 默认目录(名字: &str, 档: 档) -> PathBuf {
    match 档 {
        档::每用户 => {
            let 基 = env_or("LOCALAPPDATA", r"%USERPROFILE%\AppData\Local");
            Path::new(&基).join("Programs").join(名字)
        }
        // 🔴 用 `ProgramW6432` 优先：32 位进程在 64 位系统上 `ProgramFiles` 会被
        //    WOW64 重定向到 `Program Files (x86)` —— 装出来的路径和用户以为的不一样。
        档::所有用户 => {
            let 基 = env_or("ProgramW6432", r"%ProgramFiles%");
            Path::new(&基).join(名字)
        }
    }
}

/// 开始菜单 Programs 目录（`.lnk` 就落在这里面）。
pub fn 开始菜单目录(档: 档) -> PathBuf {
    let 基 = match 档 {
        档::每用户 => env_or("APPDATA", r"%USERPROFILE%\AppData\Roaming"),
        // ProgramData 是所有用户共享的，普通用户**可写**（不需要提权）
        档::所有用户 => env_or("ProgramData", r"%SystemDrive%\ProgramData"),
    };
    Path::new(&基)
        .join("Microsoft")
        .join("Windows")
        .join("Start Menu")
        .join("Programs")
}

fn env_or(名: &str, 兜底: &str) -> String {
    match std::env::var(名) {
        Ok(v) if !v.trim().is_empty() => v,
        _ => 兜底.to_string(),
    }
}

// ---------------------------------------------------------------------------
// 提权（Windows）
// ---------------------------------------------------------------------------

/// 现在是不是管理员（提权后的令牌）。
///
/// 读的是 `TOKEN_ELEVATION`：它区分「管理员组的成员」与「真的提权了」——
/// 前者在开了 UAC 的机器上**做不了** HKLM / Program Files 的写操作。
#[cfg(windows)]
pub fn 是管理员() -> bool {
    use std::ffi::c_void;
    #[link(name = "advapi32")]
    extern "system" {
        fn OpenProcessToken(proc: isize, access: u32, out: *mut isize) -> i32;
        fn GetTokenInformation(
            token: isize,
            class: u32,
            info: *mut c_void,
            len: u32,
            ret: *mut u32,
        ) -> i32;
    }
    #[link(name = "kernel32")]
    extern "system" {
        fn GetCurrentProcess() -> isize;
        fn CloseHandle(h: isize) -> i32;
    }
    const TOKEN_QUERY: u32 = 0x0008;
    const TOKEN_ELEVATION: u32 = 20;
    unsafe {
        let mut h: isize = 0;
        if OpenProcessToken(GetCurrentProcess(), TOKEN_QUERY, &mut h) == 0 {
            return false;
        }
        let mut 值: u32 = 0;
        let mut 回: u32 = 0;
        let rc = GetTokenInformation(
            h,
            TOKEN_ELEVATION,
            &mut 值 as *mut u32 as *mut c_void,
            4,
            &mut 回,
        );
        CloseHandle(h);
        rc != 0 && 值 != 0
    }
}

#[cfg(not(windows))]
pub fn 是管理员() -> bool {
    false
}

/// 本进程是不是「已经提权过的那一遍」。
pub fn 已提权过() -> bool {
    std::env::var("JISHI_SETUP_ELEVATED").ok().as_deref() == Some("1")
}

/// 提权重跑的两种失败。**分成类型、不靠文案区分**（M288 收口时改的）：
/// 调用方要据此决定「退出码 0（那是用户的选择）」还是「失败」，
/// 若靠 `e.contains("「否」")` 匹配中文文案，以后改一句提示词就静默失效 ——
/// 症状是「用户点了否，脚本以为装坏了」。
pub enum 提权错 {
    /// 用户在 UAC 对话框上点了「否」（`ERROR_CANCELLED`）。
    用户拒绝,
    其它(String),
}

/// 用 `runas` 把自己**再跑一遍**（参数原样带过去），等它结束并回传退出码。
///
/// 返回 `Ok(码)`；用户在 UAC 对话框上点「否」时是 `Err(提权错::用户拒绝)`，
/// 调用方要把它当成「用户取消」（退出码 0 那种），**不能**当成安装失败弹一堆红字。
#[cfg(all(windows, target_pointer_width = "64"))]
pub fn 以管理员重跑(参数: &[String]) -> Result<i32, 提权错> {
    use std::ffi::c_void;

    #[repr(C)]
    struct InfoW {
        cb_size: u32,
        f_mask: u32,
        hwnd: isize,
        lp_verb: *const u16,
        lp_file: *const u16,
        lp_parameters: *const u16,
        lp_directory: *const u16,
        n_show: i32,
        _pad1: i32,
        h_inst_app: isize,
        lp_id_list: *mut c_void,
        lp_class: *const u16,
        h_key_class: isize,
        dw_hot_key: u32,
        _pad2: i32,
        h_icon: isize,
        h_process: isize,
    }

    #[link(name = "shell32")]
    extern "system" {
        fn ShellExecuteExW(info: *mut InfoW) -> i32;
    }
    #[link(name = "kernel32")]
    extern "system" {
        fn WaitForSingleObject(h: isize, ms: u32) -> u32;
        fn GetExitCodeProcess(h: isize, code: *mut u32) -> i32;
        fn CloseHandle(h: isize) -> i32;
        fn GetLastError() -> u32;
    }

    fn 宽(s: &str) -> Vec<u16> {
        s.encode_utf16().chain(std::iter::once(0)).collect()
    }
    /// 命令行参数按 Windows 的规矩加引号（路径里有空格是常态）。
    fn 引号(s: &str) -> String {
        if !s.contains([' ', '\t', '"']) {
            return s.to_string();
        }
        let mut out = String::from("\"");
        for c in s.chars() {
            if c == '"' {
                out.push('\\');
            }
            out.push(c);
        }
        out.push('"');
        out
    }

    let 自己 = std::env::current_exe().map_err(|e| 提权错::其它(format!("找不到自己：{e}")))?;
    let 自己 = 自己.display().to_string();
    let 参 = 参数
        .iter()
        .map(|a| 引号(a))
        .collect::<Vec<_>>()
        .join(" ");

    let 动 = 宽("runas");
    let 文 = 宽(&自己);
    let 参宽 = 宽(&参);
    let mut info = InfoW {
        cb_size: std::mem::size_of::<InfoW>() as u32,
        // SEE_MASK_NOCLOSEPROCESS(0x40) | SEE_MASK_NOASYNC(0x100) |
        // SEE_MASK_FLAG_NO_UI(0x400)：UAC 自己的对话框照弹，但**别再叠一层**
        // 「文件找不到了」的系统框（那会让用户看到两个框、还看不懂第二个）。
        f_mask: 0x40 | 0x100 | 0x400,
        hwnd: 0,
        lp_verb: 动.as_ptr(),
        lp_file: 文.as_ptr(),
        lp_parameters: 参宽.as_ptr(),
        lp_directory: std::ptr::null(),
        n_show: 1, // SW_SHOWNORMAL
        _pad1: 0,
        h_inst_app: 0,
        lp_id_list: std::ptr::null_mut(),
        lp_class: std::ptr::null(),
        h_key_class: 0,
        dw_hot_key: 0,
        _pad2: 0,
        h_icon: 0,
        h_process: 0,
    };
    let ok = unsafe { ShellExecuteExW(&mut info) };
    if ok == 0 {
        let e = unsafe { GetLastError() };
        // 1223 = ERROR_CANCELLED：用户在 UAC 上点了「否」
        return Err(if e == 1223 {
            提权错::用户拒绝
        } else {
            提权错::其它(format!("起不来提权进程（错误码 {e}）"))
        });
    }
    if info.h_process == 0 {
        return Err(提权错::其它("提权进程起来了，但拿不到进程句柄".to_string()));
    }
    unsafe {
        WaitForSingleObject(info.h_process, u32::MAX);
        let mut 码: u32 = 1;
        let _ = GetExitCodeProcess(info.h_process, &mut 码);
        CloseHandle(info.h_process);
        Ok(码 as i32)
    }
}

#[cfg(all(windows, not(target_pointer_width = "64")))]
pub fn 以管理员重跑(_参数: &[String]) -> Result<i32, 提权错> {
    // `SHELLEXECUTEINFO` 的布局随指针宽度变，32 位那份没验过 —— 与其猜，
    // 不如明说（发行版只有 x64）。
    Err(提权错::其它(
        "32 位安装器不支持「所有用户」安装，请用 x64 的安装包".to_string(),
    ))
}

#[cfg(not(windows))]
pub fn 以管理员重跑(_参数: &[String]) -> Result<i32, 提权错> {
    Err(提权错::其它(
        "「所有用户」安装这一版只做了 Windows".to_string(),
    ))
}

// ---------------------------------------------------------------------------
// 判断「这台机器上装在哪一档」
// ---------------------------------------------------------------------------

/// 两档的卸载项键（不含根）。
pub fn 卸载键(名字: &str) -> String {
    format!("Software\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\{名字}")
}

/// 这一档的安装目录（从注册表的 `InstallLocation` 读；没有就 `None`）。
///
/// 🔴 **为什么不只看目录在不在**：`Program Files\jishi` 可能是用户自己建的
/// 文件夹，也可能是别的程序的残留。注册表里有卸载项才算「我们装的」。
pub fn 已装目录(名字: &str, 档: 档) -> Option<PathBuf> {
    let 根 = match 档 {
        档::每用户 => crate::reg::HKCU,
        档::所有用户 => crate::reg::HKLM,
    };
    let v = crate::reg::读值根(根, &卸载键(名字), "InstallLocation")?;
    if v.trim().is_empty() {
        return None;
    }
    let p = PathBuf::from(v);
    if p.join("清单.json").is_file() {
        Some(p)
    } else {
        None
    }
}

/// 这台机器上「名字」装在哪一档。两档都装着时**先报每用户**（更常见），
/// 调用方要自己再问一句「另一档也在」。
pub fn 已装档(名字: &str) -> Option<档> {
    if 已装目录(名字, 档::每用户).is_some() {
        return Some(档::每用户);
    }
    if 已装目录(名字, 档::所有用户).is_some() {
        return Some(档::所有用户);
    }
    None
}

/// 另一档的安装目录（用来判断「两档互斥」）。
pub fn 另一档已装(名字: &str, 这次: 档) -> Option<PathBuf> {
    let 另一 = match 这次 {
        档::每用户 => 档::所有用户,
        档::所有用户 => 档::每用户,
    };
    已装目录(名字, 另一)
}

#[cfg(test)]
mod 测试 {
    use super::*;

    #[test]
    fn 档的键能来回解析() {
        for 档 in [档::每用户, 档::所有用户] {
            assert_eq!(档::解析(档.键()), Some(档));
            assert_eq!(档::解析(档.说明()), Some(档));
        }
        assert_eq!(档::解析("跟系统"), None);
    }
}
