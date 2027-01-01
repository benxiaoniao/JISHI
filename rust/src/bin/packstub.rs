//! `jishi-pack-stub` —— **自解压安装器**（M171）。
//!
//! ## 它为什么必须是一个**原生程序**，而不是基石写的
//!
//! 用户下载 `我的程序-1.0.0-setup.exe` 时**机器上还没有装这个程序**。安装器
//! 得能独立跑起来，所以它只能是静态编出来的原生程序 —— 不依赖任何语言
//! 运行时（跟 `jishi.exe` 本身是同一类东西：**引擎级**，不是语言级）。
//!
//! 模块那一层（`打包.清单/生成/校验/安装包`）负责「事实与规则」：
//! 清单长什么样、包怎么拼、拼完怎么验。**这个程序只负责动手**。
//!
//! ## 包长什么样
//!
//! ```text
//! [ 本程序 ][ zip 包 ][ zip 偏移 u64 ][ zip 长度 u64 ][ JISHIPK1 ]
//! ```
//!
//! 尾部那 24 字节是**索引**，不是「在文件里搜 `PK\x03\x04`」—— 用户程序里
//! 随便一段数据都可能是 zip 魔数，倒着搜会搜错。
//!
//! ## 用法
//!
//! ```text
//! setup.exe                    双击 → 图形向导（选目录 / 桌面 / PATH）
//! setup.exe --目标 <目录>       装到指定目录（CI 用这个，不碰用户目录）
//! setup.exe /D=<目录>          同上（Inno 的老写法，顺手兼容）
//! setup.exe /S                 静默：不打印进度（只打印错误）
//! setup.exe --加PATH           顺手把安装目录加进用户 PATH（默认**不加**）
//! setup.exe --桌面             顺手在桌面放一个快捷方式（向导里也能勾）
//! setup.exe --查看             只打印清单与「这次会做什么」，不动盘
//! setup.exe --校验             只逐份核对 zip 里的内容，不动盘
//! setup.exe --解析快捷方式 路径  把一个 .lnk 读回来（查「点了没反应」用）
//! setup.exe --卸载             卸载（从自己的目录读清单）
//! ```
//!
//! ## 🔴 它是 **GUI 子系统**程序（M200 修）
//!
//! 双击时**不许弹黑窗**：以前它是控制台程序，双击先闪一个黑框 —— 用户第一眼
//! 看到的就是「这玩意儿好粗糙」。现在编成 `windows_subsystem = "windows"`，
//! 从命令行用时**接上父进程的控制台**（`AttachConsole`），所以
//! `--查看` / `/S` 那些输出照旧；没有控制台可接就把标准输出接到 `NUL`，
//! 让 `println!` 变成无操作而不是「写失败」。
//!
//! ## 这一版**没做**的（如实记）
//!
//! - **开始菜单快捷方式**：`.lnk` 是二进制格式，写一个「长得对」的容易，
//!   写一个「点了真能打开」的要 `IShellLink` COM。留给 M172（那时才有
//!   `jishi 打包` 的一整套产物要一起验）。
//! - **图形化向导**：这一版只有控制台进度。向导要等 `窗口` 能力（M173）落定。
//!
//! 上面两条是 M171 的历史记录，M172/M200 都补上了。

// 🔴 必须在**任何 item 之前**（inner attribute）。
//    只在「有向导」的构建里这么编：`--no-default-features` 那一档没有窗口，
//    双击就该是控制台安装 —— 那时改 GUI 子系统反而会把唯一的输出也弄没。
#![cfg_attr(all(windows, feature = "native-window"), windows_subsystem = "windows")]

use std::env;
use std::fs;
use std::path::{Path, PathBuf};
use std::process::{Command, ExitCode};

use jishi_ffi::json::Json;

/// M200：自研安装向导（图形界面）。只在开了 `native-window` 特性时编进来 ——
/// 关掉特性（小体积构建）就退化成控制台安装，功能不缺，只是没有窗口。
#[cfg(feature = "native-window")]
#[path = "packstub/向导.rs"]  // 🔴 中文模块名必须显式给路径（编译器不按中文名找文件）
mod 向导;

/// M288b：文案语言包（zh-CN / en-US）。**没有 cfg** —— 控制台那条路也要用。
#[path = "packstub/语言.rs"]
mod 语言;

/// M288c：安装档（每用户 / 所有用户）+ 提权 + 「装在哪一档」的查询。
#[path = "packstub/形态.rs"]
mod 形态;

/// 尾部索引的魔数。与 Python `打包.安装包魔数` / Node 同一串。
const 魔数: &[u8; 8] = b"JISHIPK1";
/// 尾部索引长度：偏移 u64 + 长度 u64 + 魔数 8。
const 尾部长: usize = 24;
/// 包里那份清单的名字。
const 清单名: &str = "清单.json";
/// M177：自带运行时的包根上那份「怎么启动」的说明。
///
/// **它不是清单的一部分**：`清单.json` 只说「包里有哪些文件」，
/// 「双击时该执行什么」是另一件事 —— 分成两份，清单的格式就不用动
/// （那是三个宿主都在守的契约）。
const 运行名: &str = "运行时.json";

/// M198：载荷里装着一个**别的安装器**（Inno Setup 编出来的向导）时的条目名。
///
/// ## 为什么还要这层壳
///
/// 以为「让 Inno 出安装包」就完事，实测三件事都做不到（2026-11-13 本机验过）：
///
/// 1. **静默没法从脚本里打开** —— `WizardSilent` 是只读的；`/S` 这种老开关
///    Inno 根本不认，`ShouldSkipPage` 跳完所有页也不装（`rc=0`、一个文件都不落）。
/// 2. **`--目标` 只能当「默认值」** —— 老脚本拿它当「装到这儿、别问我」。
/// 3. **自己起不来自己** —— 想「转成 `/VERYSILENT` 再拉一遍」，`Exec` 直接
///    返回错误 5；换 `cmd /c` 绕过也不成：Inno 用互斥锁挡住第二个实例，
///    父进程又在等子进程，两边死等。
///
/// 所以老参数只能在这层壳里翻译。顺带把 `--查看` / `--校验` / `--解析快捷方式`
/// 这三个查错动作也留住了 —— 纯 Inno 包里没有「载荷清单」这个概念可查。
const 子安装器名: &str = "__installer__.exe";
/// 卸载时用的程序名（安装时写进安装目录）。
const 卸载名: &str = "uninstall.exe";

// ---------------------------------------------------------------------------
// 尾部索引
// ---------------------------------------------------------------------------

/// 从自身末尾读出 zip 的 `(偏移, 长度)`。不是安装包就 `None`。
fn 找载荷(自身: &[u8]) -> Option<(usize, usize)> {
    if 自身.len() < 尾部长 {
        return None;
    }
    let t = &自身[自身.len() - 尾部长..];
    if &t[16..24] != 魔数 {
        return None;
    }
    let off = u64::from_le_bytes(t[0..8].try_into().ok()?) as usize;
    let len = u64::from_le_bytes(t[8..16].try_into().ok()?) as usize;
    if off < 尾部长 || off.saturating_add(len) > 自身.len() {
        return None;
    }
    Some((off, len))
}

// ---------------------------------------------------------------------------
// 清单
// ---------------------------------------------------------------------------

struct 包 {
    名字: String,
    /// M286：开始菜单 /「应用和功能」/ 任务栏读的**显示名**（清单里的 `显示名`）。
    /// 空 = 退回 `名字`。老包没有这个键 ⇒ 行为与以前逐字相同。
    显示名: String,
    版本: String,
    平台: String,
    入口: String,
    文件们: Vec<(String, i64, String)>, // (路径, 大小, sha256)
    条目们: Vec<(String, Vec<u8>)>,
    /// M177：引擎在包内的路径（例如 `bin/jishi.exe`）。空 = 这个包不自带运行时
    /// （老包，或者用户只打了自己的文件）。
    引擎: String,
    /// M222：文件关联 `[(扩展名, 说明)]`（来自清单，空 = 不声明）。
    关联: Vec<(String, String)>,
    /// M288：可选组件 `(名字, 说明, 默认勾选, 前缀)`（空 = 不显示组件页）
    组件: Vec<(String, String, bool, String)>,
    /// M288：许可协议**全文**（清单里给的是包内路径，这里已经读成文本）
    许可: Option<String>,
    /// M288：默认的开始菜单文件夹名（空 = 直接放在「所有程序」下）
    开始菜单组: String,
}

fn 取文(j: &Json, k: &str) -> String {
    j.get(k).and_then(|v| v.as_str()).unwrap_or("").to_string()
}

fn 读包(载荷: &[u8]) -> Result<包, String> {
    let 条目们 = jishi_ffi::zip_read_all(载荷).map_err(|e| format!("包里读不出来：{e}"))?;
    let 原文 = 条目们
        .iter()
        .find(|(n, _)| n == 清单名)
        .map(|(_, d)| d.clone())
        .ok_or_else(|| {
            format!("包里没有「{清单名}」—— 这不是「打包.生成」造的包")
        })?;
    let 文本 = String::from_utf8(原文).map_err(|e| format!("「{清单名}」不是 UTF-8：{e}"))?;
    let j = jishi_ffi::json::parse(&文本).map_err(|e| format!("「{清单名}」解析失败：{e}"))?;
    let 文件们 = j
        .get("文件们")
        .and_then(|v| v.as_array())
        .ok_or_else(|| format!("「{清单名}」格式不对：缺「文件们」"))?
        .iter()
        .filter_map(|f| {
            Some((
                f.get("路径")?.as_str()?.to_string(),
                f.get("大小")?.as_i128()? as i64,
                f.get("sha256")?.as_str()?.to_string(),
            ))
        })
        .collect();
    // M177：有 `运行时.json` 就说明这个包自带引擎 ⇒ 快捷方式要指向引擎、
    // 并把入口当**参数**传进去（不是指向 .jsh —— 那玩意儿没有文件关联）。
    // 读不动就当没有（老包照样装，只是双击开不了）。
    let 引擎 = 条目们
        .iter()
        .find(|(n, _)| n == 运行名)
        .and_then(|(_, d)| String::from_utf8(d.clone()).ok())
        .and_then(|t| jishi_ffi::json::parse(&t).ok())
        .map(|r| 取文(&r, "引擎"))
        .unwrap_or_default();
    // M222：清单里的「关联」（数组形态）。老包没有这个键 → 空表。
    let 关联 = j
        .get("关联")
        .and_then(|v| v.as_array())
        .map(|列| {
            列.iter()
                .filter_map(|x| {
                    Some((
                        x.get("扩展名")?.as_str()?.to_string(),
                        x.get("说明").and_then(|d| d.as_str()).unwrap_or("基石程序").to_string(),
                    ))
                })
                .collect()
        })
        .unwrap_or_default();
    // M288：组件（数组形态）。老包没有这个键 → 空表。
    let 组件 = j
        .get("组件")
        .and_then(|v| v.as_array())
        .map(|列| {
            列.iter()
                .filter_map(|x| {
                    Some((
                        x.get("名字")?.as_str()?.to_string(),
                        x.get("说明").and_then(|d| d.as_str()).unwrap_or("").to_string(),
                        x.get("默认").and_then(|d| d.as_bool()).unwrap_or(true),
                        x.get("前缀")?.as_str()?.to_string(),
                    ))
                })
                .collect()
        })
        .unwrap_or_default();
    // M288：许可 —— 清单里是**包内路径**，这里直接读成文本（读不到就当没有，
    // 不让「协议文件丢了」变成「装不上」）。
    let 许可 = {
        let p = 取文(&j, "许可");
        if p.is_empty() {
            None
        } else {
            条目们
                .iter()
                .find(|(n, _)| *n == p)
                .and_then(|(_, d)| String::from_utf8(d.clone()).ok())
        }
    };
    let 名字 = 取文(&j, "名字");
    let 显示名字段 = 取文(&j, "显示名");
    Ok(包 {
        显示名: if 显示名字段.is_empty() { 名字.clone() } else { 显示名字段 },
        名字,
        版本: 取文(&j, "版本"),
        平台: 取文(&j, "平台"),
        入口: 取文(&j, "入口"),
        文件们,
        条目们,
        引擎,
        关联,
        组件,
        许可,
        开始菜单组: 取文(&j, "开始菜单组"),
    })
}

impl 包 {
    /// 按清单逐份核对 zip 里的内容。**先把话说清楚，再动盘。**
    fn 核对(&self) -> Result<(), String> {
        let mut 问题们: Vec<String> = Vec::new();
        for (路径, 大小, 摘要) in &self.文件们 {
            match self.条目们.iter().find(|(n, _)| n == 路径) {
                None => 问题们.push(format!("缺文件：{路径}")),
                Some((_, 数据)) => {
                    if 数据.len() as i64 != *大小 {
                        问题们.push(format!(
                            "大小不对：{路径}（清单 {大小}，实际 {}）",
                            数据.len()
                        ));
                    } else if jishi_ffi::sha256_hex(数据) != *摘要 {
                        问题们.push(format!("内容不对：{路径}（sha256 与清单不符）"));
                    }
                }
            }
        }
        if 问题们.is_empty() {
            Ok(())
        } else {
            Err(format!(
                "这个包是坏的，什么都没装：\n  {}",
                问题们.join("\n  ")
            ))
        }
    }
}

// ---------------------------------------------------------------------------
// 注册表 / PATH（只有 Windows 有）
// ---------------------------------------------------------------------------

#[cfg(windows)]
mod reg {
    use std::ffi::c_void;

    /// 两个注册表根（M288）：每用户档写 HKCU，所有用户档写 HKLM。
    pub const HKCU: isize = 0x8000_0001u32 as isize;
    pub const HKLM: isize = 0x8000_0002u32 as isize;
    /// 保留老名字，免得几十处调用点全改（它就是 HKCU）。
    pub const HKEY_CURRENT_USER: isize = HKCU;
    const KEY_ALL_ACCESS: u32 = 0xF003F;
    pub const REG_SZ: u32 = 1;
    pub const REG_EXPAND_SZ: u32 = 2;
    pub const REG_DWORD: u32 = 4;

    #[link(name = "advapi32")]
    extern "system" {
        fn RegCreateKeyExW(
            hkey: isize,
            sub: *const u16,
            reserved: u32,
            class: *const u16,
            options: u32,
            sam: u32,
            sa: *const c_void,
            out: *mut isize,
            disp: *mut u32,
        ) -> i32;
        fn RegOpenKeyExW(hkey: isize, sub: *const u16, options: u32, sam: u32, out: *mut isize)
            -> i32;
        fn RegSetValueExW(
            hkey: isize,
            name: *const u16,
            reserved: u32,
            ty: u32,
            data: *const u8,
            len: u32,
        ) -> i32;
        fn RegQueryValueExW(
            hkey: isize,
            name: *const u16,
            reserved: *mut u32,
            ty: *mut u32,
            data: *mut u8,
            len: *mut u32,
        ) -> i32;
        fn RegCloseKey(hkey: isize) -> i32;
        fn RegDeleteTreeW(hkey: isize, sub: *const u16) -> i32;
        fn RegDeleteValueW(hkey: isize, name: *const u16) -> i32;
        fn MoveFileExW(from: *const u16, to: *const u16, flags: u32) -> i32;
    }

    fn 宽(s: &str) -> Vec<u16> {
        s.encode_utf16().chain(std::iter::once(0)).collect()
    }

    /// 在**指定根**下写一个字符串值。
    ///
    /// `根` = [`HKCU`]（每用户档）或 [`HKLM`]（所有用户档）。
    /// 写 HKLM 要管理员令牌 —— 普通权限下这里会返回「错误码 5（拒绝访问）」，
    /// 上游据此判断「该提权了」（见 `形态::要提权`）。
    pub fn 写值根(根: isize, 子键: &str, 名: &str, 值: &str, 类型: u32) -> Result<(), String> {
        let sub = 宽(子键);
        let mut h: isize = 0;
        let rc = unsafe {
            RegCreateKeyExW(
                根,
                sub.as_ptr(),
                0,
                std::ptr::null(),
                0,
                KEY_ALL_ACCESS,
                std::ptr::null(),
                &mut h,
                std::ptr::null_mut(),
            )
        };
        if rc != 0 {
            return Err(format!("打开注册表键「{子键}」失败（错误码 {rc}）"));
        }
        // 字符串值一律 UTF-16LE + 结尾 NUL（Windows 的老规矩）
        let mut 字节: Vec<u8> = 值.encode_utf16().flat_map(|u| u.to_le_bytes()).collect();
        字节.extend_from_slice(&[0, 0]);
        let nm = 宽(名);
        let rc = unsafe {
            RegSetValueExW(h, nm.as_ptr(), 0, 类型, 字节.as_ptr(), 字节.len() as u32)
        };
        unsafe { RegCloseKey(h) };
        if rc != 0 {
            return Err(format!("写注册表值「{名}」失败（错误码 {rc}）"));
        }
        Ok(())
    }

    /// 写一个 32 位整数（`REG_DWORD`）。
    ///
    /// 🔴 必须与 `写值` 分开：「应用和功能」里的 `NoModify` / `NoRepair` /
    ///    `EstimatedSize` 都是**数字**值。用字符串写进去系统读不到 ——
    ///    表现就是「明明写了，那个『修改』按钮还在」。
    pub fn 写数根(根: isize, 子键: &str, 名: &str, 值: u32) -> Result<(), String> {
        let sub = 宽(子键);
        let mut h: isize = 0;
        let rc = unsafe {
            RegCreateKeyExW(
                根,
                sub.as_ptr(),
                0,
                std::ptr::null(),
                0,
                KEY_ALL_ACCESS,
                std::ptr::null(),
                &mut h,
                std::ptr::null_mut(),
            )
        };
        if rc != 0 {
            return Err(format!("打开注册表键「{子键}」失败（错误码 {rc}）"));
        }
        let 字节 = 值.to_le_bytes();
        let nm = 宽(名);
        let rc = unsafe {
            RegSetValueExW(
                h,
                nm.as_ptr(),
                0,
                REG_DWORD,
                字节.as_ptr(),
                字节.len() as u32,
            )
        };
        unsafe { RegCloseKey(h) };
        if rc != 0 {
            return Err(format!("写注册表值「{名}」失败（错误码 {rc}）"));
        }
        Ok(())
    }

    pub fn 读值根(根: isize, 子键: &str, 名: &str) -> Option<String> {
        let sub = 宽(子键);
        let nm = 宽(名);
        let mut h: isize = 0;
        let rc = unsafe { RegOpenKeyExW(根, sub.as_ptr(), 0, KEY_ALL_ACCESS, &mut h) };
        if rc != 0 {
            return None;
        }
        let mut 类型: u32 = 0;
        let mut 长度: u32 = 0;
        let rc = unsafe {
            RegQueryValueExW(
                h,
                nm.as_ptr(),
                std::ptr::null_mut(),
                &mut 类型,
                std::ptr::null_mut(),
                &mut 长度,
            )
        };
        if rc != 0 || 长度 == 0 {
            unsafe { RegCloseKey(h) };
            return None;
        }
        let mut 缓冲 = vec![0u8; 长度 as usize];
        let rc = unsafe {
            RegQueryValueExW(
                h,
                nm.as_ptr(),
                std::ptr::null_mut(),
                &mut 类型,
                缓冲.as_mut_ptr(),
                &mut 长度,
            )
        };
        unsafe { RegCloseKey(h) };
        if rc != 0 {
            return None;
        }
        let mut u16s: Vec<u16> = 缓冲
            .chunks_exact(2)
            .map(|c| u16::from_le_bytes([c[0], c[1]]))
            .collect();
        while u16s.last() == Some(&0) {
            u16s.pop();
        }
        Some(String::from_utf16_lossy(&u16s))
    }

    /// 把文件标记成「**下次开机时删除**」。
    ///
    /// 卸载程序自己正被 Windows 锁着（运行中的 exe 删不掉），可目录得腾空
    /// 才能删掉 —— 于是先把它挪到临时目录，再挂一个「重启后删」的标记。
    /// 这是 Windows 上卸载器的老办法，不是绕路。
    pub fn 安排重启后删除(路径: &str) -> bool {
        let w = 宽(路径);
        unsafe { MoveFileExW(w.as_ptr(), std::ptr::null(), 4) != 0 } // 4 = DELAY_UNTIL_REBOOT
    }

    pub fn 删键根(根: isize, 子键: &str) -> Result<(), String> {
        let sub = 宽(子键);
        let rc = unsafe { RegDeleteTreeW(根, sub.as_ptr()) };
        // 2 = ERROR_FILE_NOT_FOUND：本来就没有，算成功（卸载要幂等）
        if rc != 0 && rc != 2 {
            return Err(format!("删注册表键「{子键}」失败（错误码 {rc}）"));
        }
        Ok(())
    }

    /// 删**一个值**（键留着）。回滚时用：某个值这次才第一次写进去，撤 = 删掉它。
    ///
    /// ⚠️ 与 `删键根` 分开：「键本来就有、只是多了这一个值」的时候，删整键会把
    /// 别人的东西一起删掉（升级后回滚就属这种）。
    /// 这个键在不在（回滚要知道「是不是我们新建的」）。
    pub fn 键存在根(根: isize, 子键: &str) -> bool {
        let sub = 宽(子键);
        let mut h: isize = 0;
        let rc = unsafe { RegOpenKeyExW(根, sub.as_ptr(), 0, KEY_ALL_ACCESS, &mut h) };
        if rc == 0 {
            unsafe { RegCloseKey(h) };
            true
        } else {
            false
        }
    }

    pub fn 删值根(根: isize, 子键: &str, 名: &str) -> Result<(), String> {
        let sub = 宽(子键);
        let mut h: isize = 0;
        let rc = unsafe { RegOpenKeyExW(根, sub.as_ptr(), 0, KEY_ALL_ACCESS, &mut h) };
        if rc != 0 {
            return Ok(()); // 键都没了 ⇒ 值自然也没了
        }
        let nm = 宽(名);
        let rc = unsafe { RegDeleteValueW(h, nm.as_ptr()) };
        unsafe { RegCloseKey(h) };
        // 2 = ERROR_FILE_NOT_FOUND：本来就没有
        if rc != 0 && rc != 2 {
            return Err(format!("删注册表值「{名}」失败（错误码 {rc}）"));
        }
        Ok(())
    }

    /// 读一个 `REG_DWORD`（回滚要把数字值原样写回去）。
    pub fn 读数根(根: isize, 子键: &str, 名: &str) -> Option<u32> {
        let sub = 宽(子键);
        let nm = 宽(名);
        let mut h: isize = 0;
        if unsafe { RegOpenKeyExW(根, sub.as_ptr(), 0, KEY_ALL_ACCESS, &mut h) } != 0 {
            return None;
        }
        let mut 类型: u32 = 0;
        let mut 缓冲 = [0u8; 4];
        let mut 长度: u32 = 4;
        let rc = unsafe {
            RegQueryValueExW(
                h,
                nm.as_ptr(),
                std::ptr::null_mut(),
                &mut 类型,
                缓冲.as_mut_ptr(),
                &mut 长度,
            )
        };
        unsafe { RegCloseKey(h) };
        if rc != 0 || 类型 != REG_DWORD || 长度 < 4 {
            return None;
        }
        Some(u32::from_le_bytes(缓冲))
    }

    // ---- 老名字（HKCU）：M288 之后**只留这一个**，其余一律带根写 ----
    //
    // 写/删都跟着「档」跑了（每用户 HKCU / 所有用户 HKLM），没有「默认 HKCU」
    // 这回事了 —— 留着那种默认值最容易在「所有用户」档上悄悄写错根。
    pub fn 读值(子键: &str, 名: &str) -> Option<String> {
        读值根(HKCU, 子键, 名)
    }
}

// ---------------------------------------------------------------------------
// M222：文件关联（Windows：HKCU\Software\Classes）
// ---------------------------------------------------------------------------
//
// 为什么是 HKCU 而不是 HKLM：**装一个程序不该要管理员权限**（自研安装器一直
// 装在用户目录、写 HKCU）。用户级关联对「双击这个文件」同样有效。
//
// 🔴 每个程序**自己的 ProgID**（按名字散列）：两个基石程序都声明 `.jishi` 时，
// 后装者接管「默认打开方式」，但各自的 ProgID 键都在 —— 卸载自己不会把
// 别人的删掉。系统里同一时刻只能有一个默认程序，这是 Windows 的规则，
// 不是我们能绕开的（文档里写明）。

/// 这个程序的 ProgID（`Jishi.<fnv1a32(名字)>`）。
fn progid(名字: &str) -> String {
    // FNV-1a 64 内联（packstub 是独立 bin，`packcmd` 里那份用不上）。
    let mut h: u64 = 0xcbf2_9ce4_8422_2325;
    for b in 名字.as_bytes() {
        h ^= *b as u64;
        h = h.wrapping_mul(0x100_0000_01b3);
    }
    format!("Jishi.{h:x}")
}

/// 关联要注册的完整子键（判据独立核对用：不靠安装器自己报）。
pub fn 关联键(扩展名: &str) -> String {
    format!("Software\\Classes\\{扩展名}")
}

/// M288：关联跟着**档**走 —— 每用户写 `HKCU\Software\Classes`，
/// 所有用户写 `HKLM\Software\Classes`（全机器生效）。
#[cfg(windows)]
fn 写关联根(
    根: isize,
    名字: &str,
    关联: &[(String, String)],
    命令: &str,
    图标: &str,
) -> Result<(), String> {
    let pid = progid(名字);
    let 主键 = format!("Software\\Classes\\{pid}");
    for (扩展名, 说明) in 关联 {
        // ① `.ext` 的默认值指向本程序的 ProgID
        reg::写值根(根, &关联键(扩展名), "", &pid, reg::REG_SZ)?;
        // ② ProgID 本体：说明 / 图标 / 打开命令
        reg::写值根(根, &主键, "", 说明, reg::REG_SZ)?;
        reg::写值根(根, &format!("{主键}\\DefaultIcon"), "", 图标, reg::REG_SZ)?;
        reg::写值根(根, &format!("{主键}\\shell\\open\\command"), "", 命令, reg::REG_SZ)?;
    }
    Ok(())
}

/// 卸载：只回收**自己写的**（默认值还是自己的 ProgID 才动 `.ext` 键）。
#[cfg(windows)]
fn 删关联根(根: isize, 名字: &str, 关联: &[(String, String)]) {
    let pid = progid(名字);
    for (扩展名, _) in 关联 {
        let 键 = 关联键(扩展名);
        if reg::读值根(根, &键, "").as_deref() == Some(pid.as_str()) {
            let _ = reg::删键根(根, &键);
        }
    }
    let _ = reg::删键根(根, &format!("Software\\Classes\\{pid}"));
}

#[cfg(not(windows))]
fn 写关联根(_: isize, _: &str, _: &[(String, String)], _: &str, _: &str) -> Result<(), String> {
    Err("文件关联这一版只做了 Windows（mac 的 Info.plist / Linux 的 .desktop 见 0.4.x）"
        .to_string())
}

#[cfg(not(windows))]
fn 删关联根(_: isize, _: &str, _: &[(String, String)]) {}

/// 把 `目录` 追加到用户 PATH（已存在就不重复加）。返回「是不是新加的」。
///
/// ⚠️ **`#[cfg(windows)]` 不能少**（M174 修）：下面是 `reg` 模块（也是 Windows 专用），
/// 而文件末尾还有一对 `#[cfg(not(windows))]` 的同名兜底函数。漏了这个 cfg，
/// 在 Linux/macOS 上**两个版本都参与编译** ⇒ `error[E0428] 已定义多次` ⇒
/// 整个 crate 编不过（M172 起 Linux/macOS 的 CI 一直是红的，本地只验了 Windows）。
#[cfg(windows)]
fn path键(档: 形态::档) -> (isize, &'static str) {
    // 系统 PATH 在 HKLM 的 `Session Manager\Environment` 下 —— 注意**不是**
    // `HKLM\Environment`（那是 HKCU 的形状）。写错地方 = 装了但敲不出来。
    match 档 {
        形态::档::每用户 => (reg::HKCU, "Environment"),
        形态::档::所有用户 => (
            reg::HKLM,
            r"SYSTEM\CurrentControlSet\Control\Session Manager\Environment",
        ),
    }
}

/// 告诉系统「环境变量变了」（新开的进程才会读到新的 PATH）。
///
/// 🔴 不广播的后果：用户装完立刻开一个终端，PATH 里**没有**新目录 ——
///    看起来就像「装完还是敲不出来」（M284 用户实测的那类症状）。
///    广播之后，「开始菜单 → 运行」起的进程才拿得到新值；
///    已经开着的终端仍然要重开（那是 Windows 的规矩，不是 bug）。
#[cfg(windows)]
fn 广播环境变化() {
    const HWND_BROADCAST: isize = 0xFFFF;
    const WM_SETTINGCHANGE: u32 = 0x001A;
    const SMTO_ABORTIFHUNG: u32 = 0x0002;
    #[link(name = "user32")]
    extern "system" {
        fn SendMessageTimeoutW(
            hwnd: isize,
            msg: u32,
            wp: usize,
            lp: *const u16,
            flags: u32,
            timeout: u32,
            out: *mut usize,
        ) -> isize;
    }
    let 名: Vec<u16> = "Environment".encode_utf16().chain(std::iter::once(0)).collect();
    unsafe {
        SendMessageTimeoutW(
            HWND_BROADCAST,
            WM_SETTINGCHANGE,
            0,
            名.as_ptr(),
            SMTO_ABORTIFHUNG,
            3000,
            std::ptr::null_mut(),
        );
    }
}

#[cfg(not(windows))]
fn 广播环境变化() {}

#[cfg(windows)]
fn 加path(目录: &str, 档: 形态::档) -> Result<bool, String> {
    let (根, 键) = path键(档);
    let 旧 = reg::读值根(根, 键, "Path").unwrap_or_default();
    let 项们: Vec<&str> = 旧.split(';').filter(|s| !s.is_empty()).collect();
    // **M284**：同一个目录加过就什么都不做（用户机器上实测出现过 4 条重复项：
    // 每装一次就往后面追一条）。
    if 项们.iter().any(|s| 同路径(s, 目录)) {
        return Ok(false);
    }
    let 新 = if 旧.is_empty() {
        目录.to_string()
    } else {
        format!("{};{}", 旧.trim_end_matches(';'), 目录)
    };
    reg::写值根(根, 键, "Path", &新, reg::REG_EXPAND_SZ)?;
    广播环境变化();
    Ok(true)
}

// ---------------------------------------------------------------------------
// M289：动手前的两道预检（有没有人在跑 / 盘够不够）
// ---------------------------------------------------------------------------

/// 非 Windows 上 PATH 也「有一个位置」（HKCU + `Environment`），只为让
/// `记path` / 诊断页**编得过** —— 那边的 `reg` 是空实现，读出来永远是空，
/// 于是回滚什么都不做、诊断页写「不含安装目录」。这是有意的降级，不是遗漏。
#[cfg(not(windows))]
fn path键(_档: 形态::档) -> (isize, &'static str) {
    (reg::HKCU, "Environment")
}

/// 安装目录里**正在运行的**那些程序（返回可执行文件名，给用户看）。
///
/// 为什么非查不可：安装/卸载要**覆盖或删除目录里的 exe**，而 Windows 对
/// 「正在映射的映像」只允许改名、不许删。不查就装，结果是「装完了，
/// 但 `bin/jishi.exe` 还是旧的」——用户看到的是版本号没变，然后开始怀疑人生。
///
/// 实现：`CreateToolhelp32Snapshot` 枚举进程，再 `QueryFullProcessImageNameW`
/// 取各自的可执行文件全路径。取不到（系统进程 / 权限不够）就跳过 ——
/// 那类进程本来也压不到我们的安装目录。
#[cfg(windows)]
fn 在跑的进程(目录: &Path) -> Vec<String> {
    #[repr(C)]
    struct 进程项 {
        cb: u32,
        cnt_usage: u32,
        pid: u32,
        th32_default_heap: usize,
        th32_module: u32,
        cnt_threads: u32,
        th32_parent: u32,
        pc_pri_class_base: i32,
        flags: u32,
        exe: [u16; 260],
    }
    #[link(name = "kernel32")]
    extern "system" {
        fn CreateToolhelp32Snapshot(flags: u32, pid: u32) -> isize;
        fn Process32FirstW(快照: isize, 项: *mut 进程项) -> i32;
        fn Process32NextW(快照: isize, 项: *mut 进程项) -> i32;
        fn OpenProcess(access: u32, inherit: i32, pid: u32) -> isize;
        fn QueryFullProcessImageNameW(h: isize, flags: u32, buf: *mut u16, len: *mut u32) -> i32;
        fn CloseHandle(h: isize) -> i32;
    }
    const TH32CS_SNAPPROCESS: u32 = 0x0000_0002;
    const PROCESS_QUERY_LIMITED_INFORMATION: u32 = 0x1000;

    let 前缀 = format!(
        "{}{}",
        同路径文本(&目录.display().to_string()),
        std::path::MAIN_SEPARATOR
    );
    let 自己 = std::process::id();
    // 「修改」那条路：卸载器把原安装包拉起来以后，**它自己还在目录里跑着**
    // （等着子进程结束）。那不算「用户没关程序」—— 用环境变量把它排掉。
    let 别的: Vec<u32> = std::env::var("JISHI_SETUP_SKIP_PID")
        .unwrap_or_default()
        .split(',')
        .filter_map(|s| s.trim().parse::<u32>().ok())
        .collect();
    let mut 出: Vec<String> = Vec::new();
    unsafe {
        let 快照 = CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0);
        if 快照 == -1 {
            return 出;
        }
        let mut 项: 进程项 = std::mem::zeroed();
        项.cb = std::mem::size_of::<进程项>() as u32;
        let mut 有 = Process32FirstW(快照, &mut 项) != 0;
        while 有 {
            let pid = 项.pid;
            if pid != 自己 && !别的.contains(&pid) {
                let h = OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, 0, pid);
                if h != 0 {
                    let mut 缓冲 = vec![0u16; 1024];
                    let mut 长度 = 缓冲.len() as u32;
                    if QueryFullProcessImageNameW(h, 0, 缓冲.as_mut_ptr(), &mut 长度) != 0 {
                        let 全 = String::from_utf16_lossy(&缓冲[..长度 as usize]);
                        if 同路径文本(&全).starts_with(&前缀) {
                            let 名 = Path::new(&全)
                                .file_name()
                                .map(|s| s.to_string_lossy().to_string())
                                .unwrap_or_else(|| 全.clone());
                            if !出.iter().any(|x| x.eq_ignore_ascii_case(&名)) {
                                出.push(名);
                            }
                        }
                    }
                    CloseHandle(h);
                }
            }
            有 = Process32NextW(快照, &mut 项) != 0;
        }
        CloseHandle(快照);
    }
    出
}

#[cfg(not(windows))]
fn 在跑的进程(_目录: &Path) -> Vec<String> {
    // Linux 上「正在跑」要查 `/proc/*/exe`；这一版安装器只发 Windows（见 packcmd）。
    Vec::new()
}

/// 路径的统一写法（全小写、反斜杠统一）。只用来比「在不在某目录下」。
fn 同路径文本(s: &str) -> String {
    s.replace('/', "\\").trim_end_matches('\\').to_lowercase()
}

/// 那个目录所在的盘还剩多少字节（目录不存在时往上找第一个存在的祖先）。
#[cfg(windows)]
fn 可用空间(目录: &Path) -> Option<u64> {
    #[link(name = "kernel32")]
    extern "system" {
        fn GetDiskFreeSpaceExW(
            目录: *const u16,
            可用: *mut u64,
            总: *mut u64,
            总可用: *mut u64,
        ) -> i32;
    }
    let mut p = 绝对路径(目录);
    while !p.exists() {
        match p.parent() {
            Some(q) => p = q.to_path_buf(),
            None => return None,
        }
    }
    let 宽: Vec<u16> = p.display().to_string().encode_utf16().chain(std::iter::once(0)).collect();
    let (mut 可用, mut 总, mut 总可用) = (0u64, 0u64, 0u64);
    let ok = unsafe { GetDiskFreeSpaceExW(宽.as_ptr(), &mut 可用, &mut 总, &mut 总可用) };
    if ok == 0 {
        None
    } else {
        Some(可用)
    }
}

#[cfg(not(windows))]
fn 可用空间(_目录: &Path) -> Option<u64> {
    None
}

/// 目录里现有文件加起来多大（备份要再占一份）。
fn 目录字节(目录: &Path) -> u64 {
    let mut 总 = 0u64;
    let Ok(读) = fs::read_dir(目录) else { return 0 };
    for e in 读.flatten() {
        let p = e.path();
        match e.file_type() {
            Ok(t) if t.is_dir() => 总 += 目录字节(&p),
            Ok(t) if t.is_file() => 总 += e.metadata().map(|m| m.len()).unwrap_or(0),
            _ => {}
        }
    }
    总
}

/// 这次安装**至少**要多少空间：新文件 + 旧目录的备份 + 一点余量。
fn 需要空间(包: &包, 目录: &Path) -> u64 {
    let 新 = 包.文件们.iter().map(|(_, s, _)| (*s).max(0) as u64).sum::<u64>();
    // 8 MB 余量：清单、卸载器、快捷方式、注册表都不大，但「刚好差一点点」
    // 的失败最难查 —— 宁可多报 8MB，也别让用户在 99% 卡住。
    新 + 目录字节(目录) + 8 * 1024 * 1024
}

/// 人类可读的大小（判据与提示共用一套说法）。
///
/// M377：无 `native-window` 特性时 `向导` 模块整个不编进来（console 安装器），
/// 所以这里自带一份与 `向导::人类大小` 同口径的实现（原来直接调会说找不到 `向导`）。
fn 人类大小(n: i64) -> String {
    const 单位: [&str; 5] = ["B", "KB", "MB", "GB", "TB"];
    let mut v = n as f64;
    let mut i = 0;
    while v >= 1024.0 && i + 1 < 单位.len() {
        v /= 1024.0;
        i += 1;
    }
    if i == 0 {
        format!("{n} B")
    } else {
        format!("{v:.1} {}", 单位[i])
    }
}

fn 人类大小文本(n: u64) -> String {
    人类大小(n as i64)
}

/// 盘不够就返回一句**能照做**的话：需要多少、还剩多少、装到哪儿。
fn 磁盘预检(包: &包, 目录: &Path) -> Result<(), String> {
    // 演练用：判据没法真把盘塞满，用这个把「可用空间」压小（`JISHI_SETUP_FAKE_FREE`）
    let 可用 = match std::env::var("JISHI_SETUP_FAKE_FREE")
        .ok()
        .and_then(|v| v.trim().parse::<u64>().ok())
    {
        Some(v) => Some(v),
        None => 可用空间(目录),
    };
    let Some(可用) = 可用 else { return Ok(()) };
    let 需要 = 需要空间(包, 目录);
    if 可用 < 需要 {
        return Err(语言::取("错.磁盘不够")
            .to_string()
            .replace("{0}", &人类大小文本(需要))
            .replace("{1}", &人类大小文本(可用))
            .replace("{2}", &目录.display().to_string()));
    }
    Ok(())
}

/// 两个 PATH 项是不是同一个目录（大小写、结尾的反斜杠都不算差别）。
#[cfg(windows)]
fn 同路径(a: &str, b: &str) -> bool {
    let 清 = |s: &str| s.trim().trim_end_matches(['\\', '/']).to_lowercase();
    清(a) == 清(b)
}

#[cfg(not(windows))]
fn 同路径(a: &str, b: &str) -> bool {
    a.trim() == b.trim()
}

/// 从用户 PATH 里去掉 `目录`。返回「是不是真的去掉了」。
#[cfg(windows)]
fn 减path(目录: &str, 档: 形态::档) -> Result<bool, String> {
    let (根, 键) = path键(档);
    let 旧 = reg::读值根(根, 键, "Path").unwrap_or_default();
    let 项们: Vec<&str> = 旧.split(';').filter(|s| !s.is_empty()).collect();
    let 留下: Vec<&str> = 项们
        .iter()
        .copied()
        .filter(|s| !同路径(s, 目录))
        .collect();
    if 留下.len() == 项们.len() {
        return Ok(false);
    }
    reg::写值根(根, 键, "Path", &留下.join(";"), reg::REG_EXPAND_SZ)?;
    广播环境变化();
    Ok(true)
}

#[cfg(not(windows))]
mod reg {
    pub const HKCU: isize = 0x8000_0001u32 as isize;
    pub const HKLM: isize = 0x8000_0002u32 as isize;
    pub const HKEY_CURRENT_USER: isize = HKCU;
    pub const REG_SZ: u32 = 1;
    pub const REG_EXPAND_SZ: u32 = 2;
    pub const REG_DWORD: u32 = 4;
    pub fn 写值根(_: isize, _: &str, _: &str, _: &str, _: u32) -> Result<(), String> {
        Err("注册表只有 Windows 有".to_string())
    }
    pub fn 写数根(_: isize, _: &str, _: &str, _: u32) -> Result<(), String> {
        Err("注册表只有 Windows 有".to_string())
    }
    pub fn 读值根(_: isize, _: &str, _: &str) -> Option<String> {
        None
    }
    pub fn 删键根(_: isize, _: &str) -> Result<(), String> {
        Ok(())
    }
    pub fn 删值根(_: isize, _: &str, _: &str) -> Result<(), String> {
        Ok(())
    }
    pub fn 键存在根(_: isize, _: &str) -> bool {
        false
    }
    pub fn 读数根(_: isize, _: &str, _: &str) -> Option<u32> {
        None
    }
    /// 老名字（HKCU）——桌面目录那一处还在用它，两边都要有。
    pub fn 读值(_: &str, _: &str) -> Option<String> {
        None
    }
    pub fn 安排重启后删除(_: &str) -> bool {
        false
    }
}

#[cfg(not(windows))]
fn 加path(_: &str, _: 形态::档) -> Result<bool, String> {
    Ok(false)
}
#[cfg(not(windows))]
fn 减path(_: &str, _: 形态::档) -> Result<bool, String> {
    Ok(false)
}

// ---------------------------------------------------------------------------
// 开始菜单快捷方式（.lnk）
// ---------------------------------------------------------------------------

/// 写一个 `.lnk` —— **不是手拼二进制，是调系统的 `IShellLink`**。
///
/// ## 为什么不自己拼字节
///
/// `.lnk` 是「看起来简单、实际上要 oracle」的典型：网上流传的最小实现只写
/// 相对路径，能生成文件、图标也对，但**能不能双击打开要看 Explorer 的解析路径**
/// —— 而那条路径没有测试可依，坏了也只会表现为「用户点了没反应」。
/// 让系统自己写，就永远不会写出它认不出的东西。
///
/// ## 为什么零依赖也要写这段
///
/// COM 的 ABI 就是「对象指针 + 虚表」，`extern "system"` 调虚表函数不需要任何
/// crate。代价是这一小片 `unsafe`：**虚表下标写错会静默调错函数**，所以每个下标
/// 都注了名（`IShellLinkW` 的顺序见 Windows SDK 的 `shobjidl.h`）。
#[cfg(windows)]
mod lnk {
    use std::ffi::c_void;

    #[repr(C)]
    struct Guid {
        d1: u32,
        d2: u16,
        d3: u16,
        d4: [u8; 8],
    }

    const CLSID_SHELLLINK: Guid = Guid {
        d1: 0x0002_1401,
        d2: 0,
        d3: 0,
        d4: [0xC0, 0, 0, 0, 0, 0, 0, 0x46],
    };
    const IID_ISHELLLINKW: Guid = Guid {
        d1: 0x0002_14F9,
        d2: 0,
        d3: 0,
        d4: [0xC0, 0, 0, 0, 0, 0, 0, 0x46],
    };
    const IID_IPERSISTFILE: Guid = Guid {
        d1: 0x0000_010b,
        d2: 0,
        d3: 0,
        d4: [0xC0, 0, 0, 0, 0, 0, 0, 0x46],
    };
    const CLSCTX_INPROC_SERVER: u32 = 1;
    const COINIT_APARTMENTTHREADED: u32 = 2;

    /// `IShellLinkW` 的虚表下标（IUnknown 占 0–2）。
    const 取路径: usize = 3;
    /// `GetArguments`（读回参数，查「快捷方式带没带程序文件」用）。
    const 取参数: usize = 10;
    const 设说明: usize = 7;
    const 设工作目录: usize = 9;
    /// M177：**命令行参数**（`"app\\计算器.jsh"`）。
    ///
    /// 自带运行时的包里，快捷方式指向 `bin\\jishi.exe`，程序文件是**参数** ——
    /// 不能指望 `.jsh` 有文件关联（那要在注册表里抢全局，装两个基石程序就打架）。
    const 设参数: usize = 11;
    const 设图标: usize = 17;
    const 设路径: usize = 20;
    /// `IPersistFile`：IUnknown 0–2，GetClassID 3，IsDirty 4，Load 5，**Save 6**。
    const 存盘: usize = 6;

    #[link(name = "ole32")]
    extern "system" {
        fn CoInitializeEx(reserved: *mut c_void, mode: u32) -> i32;
        fn CoCreateInstance(
            clsid: *const Guid,
            outer: *mut c_void,
            ctx: u32,
            iid: *const Guid,
            out: *mut *mut c_void,
        ) -> i32;
        fn CoUninitialize();
    }

    fn 宽(s: &str) -> Vec<u16> {
        s.encode_utf16().chain(std::iter::once(0)).collect()
    }

    /// 取虚表里第 `n` 个函数指针。
    unsafe fn 虚函数(对象: *mut c_void, n: usize) -> *const usize {
        let 表 = *(对象 as *mut *const *const usize);
        *表.add(n)
    }

    pub fn 建(
        lnk路径: &str,
        目标: &str,
        工作目录: &str,
        说明: &str,
        参数: &str,
        图标: &str,
    ) -> Result<(), String> {
        unsafe {
            // 已经初始化过（RPC_E_CHANGED_MODE = 0x8001_0106）不算错
            let hr = CoInitializeEx(std::ptr::null_mut(), COINIT_APARTMENTTHREADED);
            if hr < 0 && hr as u32 != 0x8001_0106 {
                return Err(format!("COM 初始化失败（0x{:08x}）", hr as u32));
            }
            let mut 链接: *mut c_void = std::ptr::null_mut();
            let hr = CoCreateInstance(
                &CLSID_SHELLLINK,
                std::ptr::null_mut(),
                CLSCTX_INPROC_SERVER,
                &IID_ISHELLLINKW,
                &mut 链接,
            );
            if hr < 0 || 链接.is_null() {
                return Err(format!("建 ShellLink 失败（0x{:08x}）", hr as u32));
            }

            let 目标宽 = 宽(目标);
            let 目录宽 = 宽(工作目录);
            let 说明宽 = 宽(说明);
            let mut 错 = String::new();

            type 一参 = unsafe extern "system" fn(*mut c_void, *const u16) -> i32;
            type 图标参 = unsafe extern "system" fn(*mut c_void, *const u16, i32) -> i32;

            let f: 一参 = std::mem::transmute(虚函数(链接, 设路径));
            let hr = f(链接, 目标宽.as_ptr());
            if hr < 0 {
                错 = format!("设目标失败（0x{:08x}）", hr as u32);
            }
            if 错.is_empty() {
                let f: 一参 = std::mem::transmute(虚函数(链接, 设工作目录));
                let _ = f(链接, 目录宽.as_ptr());
                let f: 一参 = std::mem::transmute(虚函数(链接, 设说明));
                let _ = f(链接, 说明宽.as_ptr());
                if !参数.is_empty() {
                    let 参数宽 = 宽(参数);
                    let f: 一参 = std::mem::transmute(虚函数(链接, 设参数));
                    let hr = f(链接, 参数宽.as_ptr());
                    if hr < 0 {
                        错 = format!("设参数失败（0x{:08x}）", hr as u32);
                    }
                }
                // **M284**：有 `share/基石.ico` 就指它（`.ico` 的分辨率档位比 exe
                // 里那一份全）；没有就退回「目标 exe 的第 0 号图标」（老行为）。
                let 图标宽 = 宽(图标);
                let f: 图标参 = std::mem::transmute(虚函数(链接, 设图标));
                if 图标.is_empty() {
                    let _ = f(链接, 目标宽.as_ptr(), 0);
                } else {
                    let _ = f(链接, 图标宽.as_ptr(), 0);
                }

                let mut 文件: *mut c_void = std::ptr::null_mut();
                let qi: unsafe extern "system" fn(
                    *mut c_void,
                    *const Guid,
                    *mut *mut c_void,
                ) -> i32 = std::mem::transmute(虚函数(链接, 0));
                let hr = qi(链接, &IID_IPERSISTFILE, &mut 文件);
                if hr < 0 || 文件.is_null() {
                    错 = format!("拿 IPersistFile 失败（0x{:08x}）", hr as u32);
                } else {
                    let 路径宽 = 宽(lnk路径);
                    let 存: unsafe extern "system" fn(*mut c_void, *const u16, i32) -> i32 =
                        std::mem::transmute(虚函数(文件, 存盘));
                    let hr = 存(文件, 路径宽.as_ptr(), 1);
                    if hr < 0 {
                        错 = format!("写 .lnk 失败（0x{:08x}）", hr as u32);
                    }
                    let 释放: unsafe extern "system" fn(*mut c_void) -> u32 =
                        std::mem::transmute(虚函数(文件, 2));
                    释放(文件);
                }
            }
            let 释放: unsafe extern "system" fn(*mut c_void) -> u32 =
                std::mem::transmute(虚函数(链接, 2));
            释放(链接);
            CoUninitialize();
            if 错.is_empty() {
                Ok(())
            } else {
                Err(错)
            }
        }
    }

    /// 读回一个 `.lnk` 的 `(目标, 参数)` —— 给 `--解析快捷方式` 用。
    ///
    /// M177 起**参数也要读**：自带运行时的包里快捷方式指向引擎、程序文件是参数，
    /// 只报目标看不出「双击之后到底跑哪个程序」。
    pub fn 读(lnk路径: &str) -> Result<(String, String), String> {
        unsafe {
            let hr = CoInitializeEx(std::ptr::null_mut(), COINIT_APARTMENTTHREADED);
            if hr < 0 && hr as u32 != 0x8001_0106 {
                return Err(format!("COM 初始化失败（0x{:08x}）", hr as u32));
            }
            let mut 链接: *mut c_void = std::ptr::null_mut();
            let hr = CoCreateInstance(
                &CLSID_SHELLLINK,
                std::ptr::null_mut(),
                CLSCTX_INPROC_SERVER,
                &IID_ISHELLLINKW,
                &mut 链接,
            );
            if hr < 0 || 链接.is_null() {
                return Err(format!("建 ShellLink 失败（0x{:08x}）", hr as u32));
            }
            let mut 错 = String::new();
            let mut 目标 = String::new();
            let mut 参数 = String::new();
            let mut 文件: *mut c_void = std::ptr::null_mut();
            let qi: unsafe extern "system" fn(
                *mut c_void,
                *const Guid,
                *mut *mut c_void,
            ) -> i32 = std::mem::transmute(虚函数(链接, 0));
            let hr = qi(链接, &IID_IPERSISTFILE, &mut 文件);
            if hr < 0 || 文件.is_null() {
                错 = format!("拿 IPersistFile 失败（0x{:08x}）", hr as u32);
            } else {
                let 路径宽 = 宽(lnk路径);
                let 载: unsafe extern "system" fn(*mut c_void, *const u16, u32) -> i32 =
                    std::mem::transmute(虚函数(文件, 5));
                let hr = 载(文件, 路径宽.as_ptr(), 0);
                if hr < 0 {
                    错 = format!("读 .lnk 失败（0x{:08x}）", hr as u32);
                } else {
                    let mut 缓冲 = vec![0u16; 1024];
                    let 取: unsafe extern "system" fn(
                        *mut c_void,
                        *mut u16,
                        i32,
                        *mut c_void,
                        u32,
                    ) -> i32 = std::mem::transmute(虚函数(链接, 取路径));
                    let hr = 取(链接, 缓冲.as_mut_ptr(), 1024, std::ptr::null_mut(), 0);
                    if hr < 0 {
                        错 = format!("取目标失败（0x{:08x}）", hr as u32);
                    } else {
                        let 长 = 缓冲.iter().position(|c| *c == 0).unwrap_or(缓冲.len());
                        目标 = String::from_utf16_lossy(&缓冲[..长]);
                        // 参数（GetArguments = 10）：跟 GetPath 同一个签名
                        let mut 参缓冲 = vec![0u16; 2048];
                        let 取参: unsafe extern "system" fn(
                            *mut c_void,
                            *mut u16,
                            i32,
                            *mut c_void,
                            u32,
                        ) -> i32 = std::mem::transmute(虚函数(链接, 取参数));
                        if 取参(链接, 参缓冲.as_mut_ptr(), 2048, std::ptr::null_mut(), 0) >= 0 {
                            let 参长 =
                                参缓冲.iter().position(|c| *c == 0).unwrap_or(参缓冲.len());
                            参数 = String::from_utf16_lossy(&参缓冲[..参长]);
                        }
                    }
                }
                let 释放: unsafe extern "system" fn(*mut c_void) -> u32 =
                    std::mem::transmute(虚函数(文件, 2));
                释放(文件);
            }
            let 释放: unsafe extern "system" fn(*mut c_void) -> u32 =
                std::mem::transmute(虚函数(链接, 2));
            释放(链接);
            CoUninitialize();
            if 错.is_empty() {
                Ok((目标, 参数))
            } else {
                Err(错)
            }
        }
    }
}

/// 非 Windows 的**同签名桩**：Linux / macOS 上这两件事本来就不存在，
/// 但调用点必须编得过。
///
/// 🔴 **签名要和 Windows 那边一字不差**（M177 踩过）：给 `建` 加了「参数」
/// 那一维之后忘了改这里 ⇒ Linux / macOS 的 CI 三平台一起红，
/// 而 Windows 本地全绿。这就是 AGENTS 里「`#[cfg(windows)]` 必须配对」的意思。
#[cfg(not(windows))]
mod lnk {
    pub fn 建(_: &str, _: &str, _: &str, _: &str, _: &str, _: &str) -> Result<(), String> {
        Err("开始菜单快捷方式只有 Windows 有".to_string())
    }
    pub fn 读(_: &str) -> Result<(String, String), String> {
        Err("开始菜单快捷方式只有 Windows 有".to_string())
    }
}

/// 桌面上的那个 `.lnk`（M200 补；M288 起按档分）。
///
/// 所有用户档放 `%PUBLIC%\Desktop`（所有用户共享的那个桌面），
/// 每用户档放「当前用户的桌面」—— 这就是 Inno 两档的行为，
/// 用户装「给所有人」却只在自己桌面看到图标，会觉得没装对。
fn 桌面快捷方式路径(档: 形态::档, 名字: &str) -> PathBuf {
    let 基 = match 档 {
        形态::档::每用户 => 桌面目录(),
        形态::档::所有用户 => PathBuf::from(
            env::var("PUBLIC").unwrap_or_else(|_| r"C://Users//Public".to_string()),
        )
        .join("Desktop"),
    };
    基.join(format!("{名字}.lnk"))
}

/// 桌面目录的权威答案。
///
/// 🔴 不能写死 `%USERPROFILE%\Desktop`：
/// * OneDrive 会把桌面重定向到 `%USERPROFILE%\OneDrive\Desktop`；
/// * 中文 Windows 上物理目录名可能就叫「桌面」，而系统认知的是那个 GUID；
/// * 企业漫游配置也可能是网络路径。
///
/// 系统自己记在 `User Shell Folders` 里，值是 `%USERPROFILE%\Desktop` 这种
/// **带环境变量**的串 —— 要自己展开（`ExpandEnvironmentStrings` 也行，
/// 但只为这一处再引一个 API 不值当）。
fn 桌面目录() -> PathBuf {
    let 键 = r"Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders";
    if let Some(v) = reg::读值(键, "Desktop") {
        let v = 展开环境变量(&v);
        if !v.trim().is_empty() {
            return PathBuf::from(v);
        }
    }
    PathBuf::from(env::var("USERPROFILE").unwrap_or_else(|_| ".".to_string())).join("Desktop")
}

/// 展开 `%VAR%`（注册表里那些路径都是这种写法）。
fn 展开环境变量(s: &str) -> String {
    let 字: Vec<char> = s.chars().collect();
    let mut out = String::with_capacity(s.len());
    let mut i = 0;
    while i < 字.len() {
        if 字[i] == '%' {
            if let Some(偏) = 字[i + 1..].iter().position(|c| *c == '%') {
                let 名: String = 字[i + 1..i + 1 + 偏].iter().collect();
                if !名.is_empty() {
                    if let Ok(v) = env::var(&名) {
                        out.push_str(&v);
                        i = i + 偏 + 2;
                        continue;
                    }
                }
            }
        }
        out.push(字[i]);
        i += 1;
    }
    out
}

/// 这次安装**不该**往系统里写东西的理由（`None` = 该写）。
///
/// 只有一个触发条件：**`JISHI_SETUP_NO_SYSTEM=1`**（判据 / 自动化专用）。
///
/// ## 为什么不是「装到临时目录就不写」（第一版就是那么写的，被判据打回来了）
///
/// 那听起来很合理：装到 `%TEMP%` 的程序活不过一次清理，不该出现在
/// 「设置 → 应用」里。但它把 M171/M177 的判据全弄红了 —— 那几条**就是**
/// 在 `tmp_path` 里装一遍，然后验「开始菜单里有快捷方式」「卸载项写上了」。
/// 判据要验的正是系统集成，而规则说「临时目录不集成」—— 两边都对，冲突。
///
/// ⇒ 正确的分工：**安装器照做它该做的**（装哪儿就集成到哪儿），
///    **判据自己负责别留垃圾**（这一条给它们一个显式开关）。
///
/// ## 那用户撞见的「点不动的升级演练」怎么根治
///
/// 那是 M200 第一轮的判据**装完从不卸载**留下的（注册表项指着
/// `%TEMP%\pytest-…\装\uninstall.exe`，测试结束临时目录被删）。
/// 两条一起修：① 文件语义的判据统一带这个开关；② 要验系统集成的判据
/// 装到 `build/` 下并在 `finally` 里把目录 / 注册表 / 快捷方式全清。
fn 跳过系统集成() -> Option<String> {
    if env::var("JISHI_SETUP_NO_SYSTEM").ok().as_deref() == Some("1") {
        return Some("设了 JISHI_SETUP_NO_SYSTEM=1".to_string());
    }
    None
}

/// 开始菜单里的那个 `.lnk` 的完整路径。
///
/// M288：多了两个维度 —— **哪一档**（`%APPDATA%` vs `%ProgramData%`）与
/// **开始菜单文件夹**（`组` 非空就套一层子目录，空就直接放「所有程序」下）。
fn 快捷方式路径(档: 形态::档, 组: &str, 名字: &str) -> PathBuf {
    let 基 = 形态::开始菜单目录(档);
    let 组 = 组.trim();
    let 基 = if 组.is_empty() { 基 } else { 基.join(组) };
    基.join(format!("{名字}.lnk"))
}

// ---------------------------------------------------------------------------
// M288：组件选择 / 提权参数 / 向导概况
// ---------------------------------------------------------------------------

/// 把「勾掉哪些组件」算成**前缀表**（不落盘的那些）。
///
/// 三个来源，优先级从高到低：
/// 1. `--不装 a,b`（提权时把向导的选择原样带过来，**这层是内部用的**）；
/// 2. `--组件 名,名`（只装列出来的；不在包里的名字**报错**，不静默忽略）；
/// 3. 都不给 ⇒ 按每个组件自己的「默认」。
fn 算跳过(包: &包, 组件参: &str, 不装参: &str) -> Result<Vec<String>, String> {
    let 规整 = |x: &str| -> String {
        let t = x.trim().replace('\\', "/");
        let t = t.trim_matches('/').to_string();
        if t.is_empty() { t } else { format!("{t}/") }
    };
    if !不装参.trim().is_empty() {
        return Ok(不装参
            .split(',')
            .map(规整)
            .filter(|x| !x.is_empty())
            .collect());
    }
    if 包.组件.is_empty() {
        // 包里没声明组件：`--组件` 给了也没意义 —— 说清楚比装错好
        if !组件参.trim().is_empty() {
            return Err(语言::取("错.组件不认识")
                .to_string()
                .replace("{0}", 组件参.trim())
                .replace("{1}", "（这个包没有可选组件）"));
        }
        return Ok(Vec::new());
    }
    if 组件参.trim().is_empty() {
        return Ok(包
            .组件
            .iter()
            .filter(|c| !c.2)
            .map(|c| c.3.clone())
            .collect());
    }
    let 要: Vec<&str> = 组件参.split(',').map(str::trim).filter(|x| !x.is_empty()).collect();
    let 全部: Vec<&str> = 包.组件.iter().map(|c| c.0.as_str()).collect();
    for w in &要 {
        if !全部.contains(w) {
            return Err(语言::取("错.组件不认识")
                .to_string()
                .replace("{0}", w)
                .replace("{1}", &全部.join(" / ")));
        }
    }
    Ok(包
        .组件
        .iter()
        .filter(|c| !要.contains(&c.0.as_str()))
        .map(|c| c.3.clone())
        .collect())
}

/// 把自己**再跑一遍**时要带过去的参数：去掉旧的 `--档` / `--语言`，再加上新的。
///
/// 🔴 为什么要去重：提权链上每一层都加一遍 `--档` 的话，子进程会看到
///    `--档 所有用户 --档 所有用户`；再套一层就三个 —— 虽然解析取最后一个
///    也能跑，但日志里会越来越长，出问题没法看。
fn 造提权参(args: &[String], 档: 形态::档) -> Vec<String> {
    let mut 出 = Vec::new();
    let mut i = 0;
    while i < args.len() {
        let a = args[i].as_str();
        if a == "--档" || a == "--scope" || a == "--语言" || a == "--lang" {
            i += 2;
            continue;
        }
        if a.starts_with("--档=") || a.starts_with("--scope=") || a.starts_with("--lang=") {
            i += 1;
            continue;
        }
        出.push(args[i].clone());
        i += 1;
    }
    出.push("--档".to_string());
    出.push(档.说明().to_string());
    出.push("--语言".to_string());
    出.push(语言::现在().代码().to_string());
    出
}

/// 给向导的「这个包 / 这台机器」的事实。
#[cfg(feature = "native-window")]
fn 概况(包: &包, 档: 形态::档, 菜单组参: &str, 已装档: Option<形态::档>) -> 向导::概况 {
    let 名字 = if 包.名字.is_empty() {
        "程序".to_string()
    } else {
        包.名字.clone()
    };
    let 已装目录 = 已装档.and_then(|d| 形态::已装目录(&包.名字, d));
    let 已装 = 已装目录
        .as_ref()
        .and_then(|p| jishi_ffi::installer::读已装(p))
        .map(|x| x.版本);
    let 菜单组 = if 菜单组参.trim().is_empty() {
        包.开始菜单组.clone()
    } else {
        菜单组参.trim().to_string()
    };
    // M337（D24）：默认目录**优先装回原处**（读注册表 `InstallLocation`）——
    // 用户当初装在自定义目录，升级/重装不给 `--目标` 时不该在默认位置再装一份。
    let 默认目录 = 已装目录.unwrap_or_else(|| 形态::默认目录(&名字, 档));
    向导::概况 {
        名字: 包.显示名.clone(),
        版本: 包.版本.clone(),
        字节数: 包.文件们.iter().map(|(_, 大小, _)| *大小).sum(),
        默认目录,
        已装,
        许可: 包.许可.clone(),
        组件: 包.组件.clone(),
        菜单组,
        档,
        另一档: 形态::另一档已装(&包.名字, 档)
            .map(|p| p.display().to_string()),
    }
}

// ---------------------------------------------------------------------------
// 动作
// ---------------------------------------------------------------------------

/// 规范成绝对路径，并**去掉 `\\?\` 前缀**。
///
/// `fs::canonicalize` 在 Windows 上给的是 `\\?\D://...`（verbatim 路径）：
/// 能用来开文件，但拿去做字符串比较会失配（`D://...`.starts_with 它 = 假），
/// 塞进注册表也难看。这里统一削掉。
fn 绝对路径(p: &Path) -> PathBuf {
    if let Ok(v) = fs::canonicalize(p) {
        let s = v.display().to_string();
        if let Some(rest) = s.strip_prefix(r"\\?\") {
            return PathBuf::from(rest);
        }
        return v;
    }
    if p.is_absolute() {
        return p.to_path_buf();
    }
    env::current_dir()
        .map(|c| c.join(p))
        .unwrap_or_else(|_| p.to_path_buf())
}

/// M337（D24）：不给 `--目标` 时装到哪 —— 原来装过就**装回原处**（注册表
/// `InstallLocation` 且目录里清单还在），否则走该档默认目录。
///
/// 以前这里只写不读 `InstallLocation`：用户当初选自定义目录，升级装出第二份。
fn 默认目标目录(名字: &str, 档: 形态::档) -> PathBuf {
    let 名 = if 名字.is_empty() { "程序" } else { 名字 };
    形态::已装目录(名, 档).unwrap_or_else(|| 形态::默认目录(名, 档))
}

/// 进度回调：`(0..=1, 一句话)` —— 装到哪一步了。
///
/// 用 `&dyn` 而不是泛型：向导（经 IPC 注入页面）与控制台（打印）两条路都要传，
/// 泛型会让每处调用各单态化一份。
type 进度报<'a> = dyn Fn(f32, &str) + 'a;

/// 这个条目是不是「被勾掉的组件」里的（安装与 `校验已装` 共用同一条规则）。
///
/// 🔴 **按路径段比，不是字符串前缀**：`docs` 不该匹配 `docsx/a.txt`
///    （`打包.排除` 犯过同一个错，M281 改过）。`前缀` 进来时已经带末尾 `/`。
fn 该跳过(名: &str, 前缀们: &[String]) -> bool {
    if 前缀们.is_empty() {
        return false;
    }
    let 段们: Vec<&str> = 名.split('/').collect();
    for 前 in 前缀们 {
        let 前段: Vec<&str> = 前.split('/').filter(|x| !x.is_empty()).collect();
        if 前段.is_empty() || 前段.len() > 段们.len() {
            continue;
        }
        if 前段.iter().zip(段们.iter()).all(|(a, b)| a == b) {
            return true;
        }
    }
    false
}

/// 解包。`段` = 把「本题内部的 0..1」映射到**全局进度**的哪一段。
///
/// 为什么进度按**文件数**算而不是字节数：字节总量要先全过一遍才准，而文件数
/// 当场就有。用户看到「解包 12/30」比一个凭空估出来的百分比诚实 —— 估不准的
/// 进度条会卡在 90% 不动，那比没有更糟。
fn 解到(
    包: &包,
    目标: &Path,
    进度: Option<&进度报>,
    段: (f32, f32),
    跳过前缀: &[String],
) -> Result<(), String> {
    let 总 = 包
        .条目们
        .iter()
        .filter(|(n, _)| !n.ends_with('/') && n != 清单名 && !该跳过(n, 跳过前缀))
        .count()
        .max(1);
    // 最多报 50 次：每报一次就是一次「跨线程 → 主线程 → WebView 执行 JS」，
    // 三千个文件逐个报会把 IPC 刷爆，界面反而更卡。
    let 每 = (总 / 50).max(1);
    let mut 第 = 0usize;

    for (名, 数据) in &包.条目们 {
        if 名.ends_with('/') || 名 == 清单名 || 该跳过(名, 跳过前缀) {
            continue;
        }
        jishi_ffi::zip_entry_name_ok(名)?;
        let 相对 = 名.replace('/', std::path::MAIN_SEPARATOR_STR);
        let 全 = 目标.join(相对);
        if let Some(父) = 全.parent() {
            fs::create_dir_all(父).map_err(|e| format!("建目录「{}」失败：{e}", 父.display()))?;
        }
        // 🔴 **M283**：走 `installer::写文件` —— 目标是**正在运行的 exe** 时
        //    `fs::write` 必然 os error 32 —— 原地升级时换的往往就是它自己那个 exe。
        //    那条路会先改名让路再写。详见 `installer.rs` 顶部那张表。
        jishi_ffi::installer::写文件(&全, 数据)
            .map_err(|e| format!("写「{}」失败：{e}", 全.display()))?;
        第 += 1;
        if let Some(f) = 进度 {
            if 第 % 每 == 0 || 第 == 总 {
                let x = 段.0 + 段.1 * (第 as f32 / 总 as f32);
                f(
                    x,
                    &语言::取("进度.解包")
                        .replace("{0}", &第.to_string())
                        .replace("{1}", &总.to_string()),
                );
            }
        }
    }
    // 清单也留一份在安装目录：卸载/升级/事后核对都靠它（它不在 payload 里，
    // 所以不会被当成用户文件删掉）。
    if let Some((_, 原文)) = 包.条目们.iter().find(|(n, _)| n == 清单名) {
        jishi_ffi::installer::写文件(&目标.join(清单名), 原文)
            .map_err(|e| format!("写清单失败：{e}"))?;
    }
    Ok(())
}

// ---------------------------------------------------------------------------
// 回滚清单（M289）：「装砸了」要四处干净
// ---------------------------------------------------------------------------

/// 这一次安装**动过的东西**，失败时**倒着撤**。
///
/// 为什么文件不在清单里：文件有 `installer::备份`（整个目录一份副本，还原时
/// 连用户自己放进去的东西一起护住）。而**注册表 / PATH / 快捷方式**以前没人管 ——
/// 装到一半失败，卸载项、PATH 里那一行、`.lnk` 都会留在机器上，
/// 用户看到的是「没装上，但系统里到处是它的影子」。
///
/// 🔴 记的时机是**动手之前**（先记「原来是什么样」，再改）—— 反过来记就变成
/// 备份新值，撤回原样了。
struct 回滚 {
    项: Vec<(String, Box<dyn FnOnce()>)>,
}

impl 回滚 {
    fn 新() -> 回滚 {
        回滚 { 项: Vec::new() }
    }

    fn 记(&mut self, 说明: impl Into<String>, f: impl FnOnce() + 'static) {
        self.项.push((说明.into(), Box::new(f)));
    }

    /// 逆序执行，返回「撤掉了哪些」（写进日志，出问题时有据可查）。
    fn 撤(self) -> Vec<String> {
        let mut 撤了 = Vec::new();
        for (说明, f) in self.项.into_iter().rev() {
            f();
            撤了.push(说明);
        }
        撤了
    }
}

/// 记一个**字符串**注册表值的原值（`None` = 本来没有 ⇒ 撤 = 删掉）。
fn 记值(回滚: &mut 回滚, 根: isize, 键: &str, 名: &str) {
    let 旧 = reg::读值根(根, 键, 名);
    let (键, 名) = (键.to_string(), 名.to_string());
    let 标 = format!("注册表值 {名}");
    回滚.记(标, move || match 旧 {
        Some(v) => {
            let _ = reg::写值根(根, &键, &名, &v, reg::REG_SZ);
        }
        None => {
            let _ = reg::删值根(根, &键, &名);
        }
    });
}

/// 记一个 `REG_DWORD` 的原值。
fn 记数(回滚: &mut 回滚, 根: isize, 键: &str, 名: &str) {
    let 旧 = reg::读数根(根, 键, 名);
    let (键, 名) = (键.to_string(), 名.to_string());
    let 标 = format!("注册表数字值 {名}");
    回滚.记(标, move || match 旧 {
        Some(v) => {
            let _ = reg::写数根(根, &键, &名, v);
        }
        None => {
            let _ = reg::删值根(根, &键, &名);
        }
    });
}

/// 记 PATH 的原值（加/减 PATH 都先调它）。
///
/// ⚠️ 还原时**整个值写回去**，而不是「把加的那条减掉」：用户可能在安装期间
/// 自己改过 PATH（虽然是极小概率），整值还原才是真的回到原样。
fn 记path(回滚: &mut 回滚, 档: 形态::档) {
    let (根, 键) = path键(档);
    let 旧 = reg::读值根(根, 键, "Path").unwrap_or_default();
    let 键 = 键.to_string();
    回滚.记("PATH".to_string(), move || {
        if !旧.is_empty() {
            let _ = reg::写值根(根, &键, "Path", &旧, reg::REG_EXPAND_SZ);
        }
    });
}

/// 记「这个键原来**不存在**」：撤 = 把整键删掉。
///
/// 为什么要单独记一条：`记值` 只删自己写的那几个值，**空键壳还在** ——
/// `Uninstall\<名字>` 空壳不显示在「应用」里，但「四处干净」不该是这种干净。
/// 键本来就有（升级）时什么都不记：那时键要留着，值由 `记值` 逐个还原。
fn 记新建键(回滚: &mut 回滚, 根: isize, 键: &str) {
    if reg::键存在根(根, 键) {
        return;
    }
    let 键 = 键.to_string();
    回滚.记(format!("注册表键 {键}"), move || {
        let _ = reg::删键根(根, &键);
    });
}

/// 记一个快捷方式（`.lnk`）的原样：有就记字节，没有就记「删掉」。
fn 记快捷方式(回滚: &mut 回滚, 路径: &Path) {
    let 旧 = fs::read(路径).ok();
    let p = 路径.to_path_buf();
    let 标 = format!("快捷方式 {}", p.display());
    回滚.记(标, move || match 旧 {
        Some(字节) => {
            let _ = fs::write(&p, &字节);
        }
        None => {
            let _ = fs::remove_file(&p);
        }
    });
}

#[allow(clippy::too_many_arguments)]
fn 安装(
    自身: &[u8],
    包: &包,
    目标: &Path,
    静默: bool,
    //: M288：用户在「组件」页勾掉的那些前缀（不落盘）
    跳过前缀: &[String],
    //: M288：开始菜单里套的文件夹名（空 = 直接放「所有程序」下）
    菜单组: &str,
    档: 形态::档,
    要path: bool,
    要桌面: bool,
    要开始菜单: bool,
    //: M289：这次动过的注册表 / PATH / 快捷方式（失败时倒着撤）
    回滚: &mut 回滚,
    进度: Option<&进度报>,
) -> Result<(), String> {
    包.核对()?;
    fs::create_dir_all(目标).map_err(|e| format!("建安装目录「{}」失败：{e}", 目标.display()))?;
    // 注册表里要存**绝对路径**：`--目标` 可能是相对路径，而「应用」里点卸载时
    // 工作目录完全不确定（Explorer 给的 cwd 是 system32）。
    let 目标 = &绝对路径(目标);

    // M200：**该不该做系统集成**先定下来（见 `跳过系统集成的理由`）。
    let 跳过 = 跳过系统集成();

    解到(包, 目标, 进度, (0.08, 0.84), 跳过前缀)?;
    if let Some(f) = 进度 {
        f(0.93, &语言::取("进度.卸载程序"));
    }

    // 卸载程序 = **本程序去掉载荷**（只留存根那截，几百 KB）。
    // 这样它不需要包里那些文件，也能自己知道自己是谁。
    let off = 找载荷(自身).map(|(o, _)| o).ok_or("内部错误：找不到载荷偏移")?;
    let 卸载路径 = 目标.join(卸载名);
    // 🔴 **M289**：内容一模一样就别重写。
    //    重写会撞上「它正在跑」（`--修改` 就是卸载器把安装包拉起来的场景）——
    //    `写文件` 只能把它改名让路，于是目录里多一个 `uninstall.exe.jishi-旧`，
    //    而那个文件还在跑、删不掉，得等下次。比一下字节，省掉这一整串。
    let 卸载字节 = &自身[..off];
    let 一样 = fs::read(&卸载路径)
        .map(|旧| 旧 == 卸载字节)
        .unwrap_or(false);
    if !一样 {
        jishi_ffi::installer::写文件(&卸载路径, 卸载字节)
            .map_err(|e| format!("写卸载程序「{}」失败：{e}", 卸载路径.display()))?;
    }

    let 目录文 = 目标.display().to_string();
    // M288：卸载项跟着档走 —— 每用户写 HKCU（免提权），所有用户写 HKLM（全机器）。
    let 键 = 形态::卸载键(&包.名字);
    let 根 = match 档 {
        形态::档::每用户 => reg::HKCU,
        形态::档::所有用户 => reg::HKLM,
    };
    let 卸载命令 = format!("\"{}\" --卸载", 卸载路径.display());

    // ---- 快捷方式指到哪 ----
    // M177：自带运行时的包（有 `bin/` 引擎）—— 快捷方式指**引擎**，
    // 用户的程序文件当**命令行参数**。为什么不直接指向 `.jsh`：那要注册全局
    // 文件关联，装两个基石程序就互相覆盖；而快捷方式带参数是每个程序独立的。
    let 入口盘 = 目标
        .join(包.入口.replace('/', std::path::MAIN_SEPARATOR_STR))
        .display()
        .to_string();
    let (快捷目标, 快捷参数) = if !包.引擎.is_empty() {
        (
            目标
                .join(包.引擎.replace('/', std::path::MAIN_SEPARATOR_STR))
                .display()
                .to_string(),
            if 包.入口.is_empty() {
                String::new()
            } else {
                // 带引号：安装路径里可能有空格
                format!("\"{入口盘}\"")
            },
        )
    } else if 包.入口.is_empty() {
        (卸载路径.display().to_string(), String::new())
    } else {
        (入口盘.clone(), String::new())
    };

    // ---- 注册表卸载项 ----
    let mut 注册问题: Option<String> = None;
    if 跳过.is_none() {
        // 🔴 图标只能给 `.exe`：`.jsh` 没有图标资源，拿它当 `DisplayIcon`
        //    只会在「应用和功能」里显示一个**白板** —— 用户会以为装坏了。
        //    卸载器本身也是个 exe，退回它至少有个正经图标。
        // M314：桌面目标/发行包把应用图标放在 `share/基石.ico`；有就用它
        // （快捷方式图标也读这一份），没有才退回老口径（exe 或卸载器）。
        let 共享图标 = 目标.join("share").join("基石.ico");
        let 图标 = if 共享图标.is_file() {
            共享图标.display().to_string()
        } else if 快捷目标.to_ascii_lowercase().ends_with(".exe") {
            快捷目标.clone()
        } else {
            卸载路径.display().to_string()
        };
        记新建键(回滚, 根, &键);
        for (名, 值) in [
            // M286：这里读的是**显示名**（用户要在「应用和功能」看到「基石」，
            // 而安装目录 / 注册表键名仍是 `名字`，不跟着变 —— 变了老用户升级会装第二份）
            ("DisplayName", 包.显示名.clone()),
            ("DisplayVersion", 包.版本.clone()),
            ("InstallLocation", 目录文.clone()),
            ("DisplayIcon", 图标),
            ("UninstallString", 卸载命令.clone()),
            ("QuietUninstallString", format!("{卸载命令} /S")),
        ] {
            // M289：写之前先记原值（升级时这里是「上一版写的那一套」，要能原样退回）
            记值(回滚, 根, &键, 名);
            if let Err(e) = reg::写值根(根, &键, 名, &值, reg::REG_SZ) {
                注册问题 = Some(e);
                break;
            }
        }
        // 这两个是**数字**：系统据此决定要不要显示「修改 / 修复」按钮。
        // 我们没有那两种模式（点了会把 `/MODIFY` 甩给卸载器，什么也不会发生），
        // 所以显式关掉。写不进去不算失败（文件已经装好了）。
        if 注册问题.is_none() {
            // 「应用和功能」里那一列「大小」读的是它（单位 KB）
            let kb = (包.文件们.iter().map(|(_, 大小, _)| *大小).sum::<i64>() / 1024).max(1);
            记数(回滚, 根, &键, "EstimatedSize");
            let _ = reg::写数根(根, &键, "EstimatedSize", kb as u32);
            // 🔴 **M288**：把「哪一档」记在自己键里 —— 升级时靠它**跟档**，
            //    去掉它就只能靠「哪个目录有清单」猜（猜错的代价是装第二份）。
            记值(回滚, 根, &键, "InstallScope");
            let _ = reg::写值根(根, &键, "InstallScope", 档.键(), reg::REG_SZ);
            // 同上：卸载时要知道开始菜单里套的是哪个文件夹名
            if !菜单组.trim().is_empty() {
                记值(回滚, 根, &键, "StartMenuFolder");
                let _ = reg::写值根(根, &键, "StartMenuFolder", 菜单组.trim(), reg::REG_SZ);
            }

            // ---- M289：修改 / 修复的入口 ----
            //
            // `修改` 只能由**原安装包**来做（卸载器没有载荷，它连文件都不认识）。
            // 所以安装时把「这次用的是哪个 setup.exe」记下来，卸载项的
            // `ModifyPath` 指向卸载器，卸载器再去把这个 setup 拉起来：
            //   「设置 → 应用 → 修改」→ uninstall.exe --修改 → setup.exe --目标 …（开向导）
            //
            // 🔴 这是 Inno 那套 `{srcexe}` 的等价物，但**不复制安装包**：
            //    复制一份 30MB 的东西进安装目录，用户卸载时还得记住它也是垃圾。
            //    代价是「原包被删了就不能修改」—— 那就**照实说**（见 `错.原包不在`），
            //    别让用户点了没反应。
            let 原包 = env::current_exe().ok().map(|p| 绝对路径(&p));
            if let Some(原包) = &原包 {
                记值(回滚, 根, &键, "SetupPath");
                let _ = reg::写值根(
                    根,
                    &键,
                    "SetupPath",
                    &原包.display().to_string(),
                    reg::REG_SZ,
                );
            }
            记值(回滚, 根, &键, "ModifyPath");
            let _ = reg::写值根(
                根,
                &键,
                "ModifyPath",
                &format!("\"{}\" --修改", 卸载路径.display()),
                reg::REG_SZ,
            );
            // 上次选的「任务」也记下来：`--修改` 重开向导时按它回填，
            // 用户改的是「现在这样」而不是「默认那样」。
            for (名, 值) in [
                ("TaskDesktop", if 要桌面 { "1" } else { "0" }),
                ("TaskAddPath", if 要path { "1" } else { "0" }),
                ("TaskStartMenu", if 要开始菜单 { "1" } else { "0" }),
            ] {
                记值(回滚, 根, &键, 名);
                let _ = reg::写值根(根, &键, 名, 值, reg::REG_SZ);
            }
            if !跳过前缀.is_empty() {
                记值(回滚, 根, &键, "TaskSkip");
                let _ = reg::写值根(根, &键, "TaskSkip", &跳过前缀.join(","), reg::REG_SZ);
            }
            // ⚠️ 老版本写过 `NoModify=1` / `NoRepair=1`（那时确实没有这两种模式）。
            //    现在有了 ⇒ **必须删掉**，否则升级上来的机器上按钮永远不出现 ——
            //    这种「代码改了、注册表还压着」的坑最难查。
            for 名 in ["NoModify", "NoRepair"] {
                if reg::键存在根(根, &键) && reg::读数根(根, &键, 名).is_some() {
                    记数(回滚, 根, &键, 名);
                    let _ = reg::删值根(根, &键, 名);
                }
            }
        }
    }

    // ---- M222：文件关联 ----
    //
    // 命令行的形状：`"引擎" "入口" "%1"`（不带运行时就是 `"程序.exe" "%1"`）。
    // 双击文件时系统把路径塞进 `%1`，程序用 `系统.脚本参数()` 读第一个参数。
    let mut 关联问题: Option<String> = None;
    if 跳过.is_none() && !包.关联.is_empty() && 包.引擎.is_empty() {
        // 🔴 没有引擎就没有「能执行 .jsh 的东西」—— 关联写出来是
        //    `"程序.jsh" "%1"`，双击它只会再去找一个能开 .jsh 的程序（死循环 / 报错）。
        //    显式说清楚，别让作者以为「声明了就能双击打开」。
        关联问题 = Some(
            "这个包没自带运行时（打的时候没加 `--自带运行时`），关联写不出来 —— \
             双击 .jishi 找不到能跑它的程序"
                .to_string(),
        );
    } else if 跳过.is_none() && !包.关联.is_empty() {
        let 命令 = if 快捷参数.is_empty() {
            format!("\"{快捷目标}\" \"%1\"")
        } else {
            format!("\"{快捷目标}\" {快捷参数} \"%1\"")
        };
        // 图标同样只能给 .exe（`.jsh` 没有图标资源）
        let 图标 = if 快捷目标.to_ascii_lowercase().ends_with(".exe") {
            format!("{快捷目标},0")
        } else {
            format!("{},0", 卸载路径.display())
        };
        if let Err(e) = 写关联根(根, &包.名字, &包.关联, &命令, &图标) {
            // **文件已经装好了**，关联失败只是「双击打不开」——
            // 报出来但不当失败（权限/组策略受限的机器上很常见）。
            关联问题 = Some(e);
        } else {
            // M289：关联写成之后要能撤（撤 = 把我们的 ProgID 与 .ext 默认值收掉）
            let (名, 关联) = (包.名字.clone(), 包.关联.clone());
            回滚.记(format!("文件关联 {名}"), move || {
                删关联根(根, &名, &关联);
            });
        }
    }

    let mut path问题: Option<String> = None;
    let mut 加了path = false;
    if 要path && 跳过.is_none() {
        // M177 / **M284**：PATH 要加**能敲出程序名**的那个目录。
        //
        // 三种情况，别再写死「bin/」：
        // * 自带运行时（有 `引擎`）⇒ 引擎所在目录（快捷方式就指它）；
        // * 只有 `入口`、没有 `引擎` 的包（例如 `入口: bin/程序.exe`）⇒
        //   **入口所在目录**。以前这里一律退回安装根目录，入口在子目录时
        //    PATH 里加了个**没有 exe 的目录**，升级完终端里敲不出程序名。
        // * 两个都没有 ⇒ 安装目录本身（老行为）。
        let path目录 = if !包.引擎.is_empty() {
            目标
                .join(&包.引擎)
                .parent()
                .map(|p| p.display().to_string())
                .unwrap_or_else(|| 目标.display().to_string())
        } else if !包.入口.is_empty() {
            Path::new(&入口盘)
                .parent()
                .map(|p| p.display().to_string())
                .unwrap_or_else(|| 目标.display().to_string())
        } else {
            目录文.clone()
        };
        // M289：PATH 改成什么样都要能退回原样（**动手之前**记才叫原样）
        记path(回滚, 档);
        match 加path(&path目录, 档) {
            Ok(v) => 加了path = v,
            Err(e) => path问题 = Some(e),
        }
    }

    // ---- 开始菜单 / 桌面 ----
    // M286：`.lnk` 的文件名与说明用**显示名**（「基石」），安装目录仍是 `名字`。
    // 🔴 升级过来的机器上留着旧名字那份 `jishi.lnk`（0.3.x 建的）——
    //    同名目录 = 同一个程序，直接收掉，否则开始菜单里一次出现两个。
    if 包.显示名 != 包.名字 {
        let 旧开始 = 快捷方式路径(档, 菜单组, &包.名字);
        if 旧开始.is_file() {
            let _ = fs::remove_file(&旧开始);
        }
        let 旧桌面 = 桌面快捷方式路径(档, &包.名字);
        if 旧桌面.is_file() {
            let _ = fs::remove_file(&旧桌面);
        }
    }
    let 快捷方式 = 快捷方式路径(档, 菜单组, &包.显示名);
    let mut 快捷问题: Option<String> = None;
    let mut 桌面问题: Option<String> = None;
    // M288a：用户在「任务」里可以**不**建开始菜单项（默认建 —— 与静默一致）
    if 跳过.is_none() && !包.名字.is_empty() && 要开始菜单 {
        // **M284 / M314**：包内 `share/基石.ico` 是官方约定的应用图标
        // （桌面目标/官方包把它放在这里）；快捷方式指它才是自己的图标，
        // 而不是通用窗口图标。
        let 快捷图标 = {
            let p = 目标.join("share").join("基石.ico");
            if p.is_file() {
                p.display().to_string()
            } else {
                String::new()
            }
        };
        if let Some(父) = 快捷方式.parent() {
            let _ = fs::create_dir_all(父);
        }
        // M289：先记原样（可能什么都没有 ⇒ 撤 = 删掉），再建
        记快捷方式(回滚, &快捷方式);
        if let Err(e) = lnk::建(
            &快捷方式.display().to_string(),
            &快捷目标,
            &目录文,
            &format!("{} 命令", 包.显示名),
            &快捷参数,
            &快捷图标,
        ) {
            快捷问题 = Some(e);
        }
        if 要桌面 {
            let 桌面 = 桌面快捷方式路径(档, &包.显示名);
            if let Some(父) = 桌面.parent() {
                let _ = fs::create_dir_all(父);
            }
            记快捷方式(回滚, &桌面);
            if let Err(e) = lnk::建(
                &桌面.display().to_string(),
                &快捷目标,
                &目录文,
                &format!("{} 命令", 包.显示名),
                &快捷参数,
                &快捷图标,
            ) {
                桌面问题 = Some(e);
            }
        }
    }

    if let Some(f) = 进度 {
        f(0.99, &语言::取("进度.收尾"));
    }
    // 关联问题**不受静默影响**：它是「双击打不开」这种硬信息，
    // 静默安装（CI / 脚本）同样要能看见。
    if let Some(e) = &关联问题 {
        eprintln!("{}", 语言::取("控制台.关联失败").to_string().replace("{0}", &e));
    }
    if !静默 {
        if let Some(因) = &跳过 {
            // 为什么不集成**要说出来**：否则用户装完在「应用和功能」里找不到，
            // 会以为安装器坏了（其实是它故意不往系统里写东西）。
            println!("{}", 语言::取("控制台.跳过集成").to_string().replace("{0}", &因));
        }
        println!("{}", 语言::取("控制台.安装到").to_string().replace("{0}", &目录文));
        println!("{}", 语言::取("控制台.文件数").to_string().replace("{0}", &包.文件们.len().to_string()));
        match &注册问题 {
            None if 跳过.is_some() => {}
            None => println!("{}", 语言::取("控制台.卸载项好")),
            // 注册表写不进去**不算失败**：文件已经装好了，程序能用。
            // 但必须说出来 —— 否则用户以为「装了」，却在「应用」里找不到。
            Some(e) => println!("{}", 语言::取("控制台.卸载项坏").to_string().replace("{0}", &e)),
        }
        match &快捷问题 {
            None if 跳过.is_none() && !包.名字.is_empty() => {
                println!("{}", 语言::取("控制台.开始菜单好").to_string().replace("{0}", &快捷方式.display().to_string()))
            }
            Some(e) => println!("{}", 语言::取("控制台.开始菜单坏").to_string().replace("{0}", &e)),
            _ => {}
        }
        if 要桌面 {
            match &桌面问题 {
                None if 跳过.is_none() => println!("{}", 语言::取("控制台.桌面好")),
                Some(e) => println!("{}", 语言::取("控制台.桌面坏").to_string().replace("{0}", &e)),
                _ => {}
            }
        }
        if 加了path {
            println!("{}", 语言::取("控制台.PATH好"));
        } else if let Some(e) = &path问题 {
            println!("{}", 语言::取("控制台.PATH坏").to_string().replace("{0}", &e));
        }
        if !包.引擎.is_empty() && !包.入口.is_empty() {
            // 自带运行时：告诉用户「双击开始菜单里那个就行」，别让他对着路径发呆
            println!(
                "{}",
                语言::取("控制台.完成快捷")
                    .to_string()
                    .replace("{0}", &包.显示名)
                    .replace(
                        "{1}",
                        &目标
                            .join(包.引擎.replace('/', std::path::MAIN_SEPARATOR_STR))
                            .display()
                            .to_string()
                    )
                    .replace("{2}", &入口盘)
            );
        } else if !包.入口.is_empty() {
            println!("{}", 语言::取("控制台.完成入口").to_string().replace("{0}", &入口盘));
        } else {
            println!("{}", 语言::取("控制台.完成无入口"));
        }
    }
    Ok(())
}

/// M200：装之前先判「全新 / 升级 / 降级 / 相同」，再**带备份**执行。
///
/// 四条规矩，都是「不做就会静默出事」的：
///
/// 1. **版本相同不装**（除非 `--重装`）。双击两次同一个安装包不该产生两次升级，
///    更不该把用户数据搞出新副本。
/// 2. **往低版本装要显式要**（`--允许降级`）。默认拒绝并说清「装着的是哪个版本」——
///    降级会丢掉新版本才有的功能，这不能是默认行为。
/// 3. **先备份再动手**，装砸了整个还原（`installer::备份`）。
/// 4. **升级只删「旧清单有、新清单没有」的文件** —— 用户自己放进安装目录的东西
///    不在旧清单里，一个都不碰。这是「升级保留用户数据」的全部实现。
#[allow(clippy::too_many_arguments)]
fn 装并管升级(
    自身: &[u8],
    包: &包,
    目标: &Path,
    静默: bool,
    跳过前缀: &[String],
    菜单组: &str,
    档: 形态::档,
    要path: bool,
    要桌面: bool,
    要开始菜单: bool,
    允许降级: bool,
    重装: bool,
    进度: Option<&进度报>,
) -> Result<(), String> {
    use jishi_ffi::installer as 内核;

    // ① 单实例：两个安装器同时写一个目录，轻则「文件被占用」，
    //    重则**一边回滚一边写入**，装完是个混合体。
    let _锁 = 内核::独占::抢(&包.名字);
    if _锁.is_none() {
        eprintln!("{}", 语言::取("错.另一个在装说明").to_string().replace("{0}", &包.名字));
        return Err(语言::取("错.另一个在装").to_string());
    }

    // ② 判定
    if let Some(f) = 进度 {
        f(0.02, &语言::取("进度.检查"));
    }
    let 目录 = 绝对路径(目标);
    let 已装 = 内核::读已装(&目录);
    let 动 = 内核::判断(已装.as_ref(), &包.版本, 允许降级);
    match &动 {
        内核::动作::相同 if !重装 => {
            if !静默 {
                println!("{}", 语言::取("控制台.已是最新").to_string().replace("{0}", &包.版本));
            }
            内核::日志(&format!("跳过（版本相同）：{}", 目录.display()));
            if let Some(f) = 进度 {
                f(1.0, &语言::取("进度.已最新"));
            }
            return Ok(());
        }
        内核::动作::降级 { 从 } if !允许降级 => {
            return Err(语言::取("控制台.降级拒绝").to_string().replace("{0}", &从).replace("{1}", &包.版本));
        }
        _ => {}
    }
    if !静默 {
        println!(
            "{}",
            语言::取("控制台.正在装")
                .to_string()
                .replace("{0}", &动作文(&动))
                .replace("{1}", &目录.display().to_string())
        );
    }

    // ③ M289：**目标程序正在跑要说一声**，但**不拦**。
    //    🔴 为什么不拦：M283 已经把「开着程序升级」这条路走通了
    //    （`改名让路 + 重启后删`，见 `写文件` / `让路`），拦下来等于把用户
    //    天天在做的事变成不可能 —— 那是**退回**到 M283 之前。
    //    这里要拦的是「用户以为程序没换」这种误会，所以只要说清楚：
    //    正在跑的那几个用的是旧文件，重开一次才是新版本。
    {
        let 在跑 = 在跑的进程(&目录);
        if !在跑.is_empty() {
            内核::日志(&format!("注意：目标目录里有程序在跑 —— {}", 在跑.join("、")));
            // 静默也打：这不是噪音，是「你正在用的那个还没换」的唯一提示
            eprintln!(
                "{}",
                语言::取("警.程序在跑").to_string().replace("{0}", &在跑.join("、"))
            );
        }
    }

    // ④ M289：盘不够也别动手（写一半才发现没空间，回滚都不一定写得回去）
    磁盘预检(包, &目录)?;

    // ⑤ 备份 → 装 → 成功丢弃 / 失败还原
    if let Some(f) = 进度 {
        f(0.05, &语言::取("进度.备份"));
    }
    let 备份 = 内核::备份::做(&目录, &包.名字)?;
    内核::日志(&format!("开始（{}）→ {}", 动作文(&动), 目录.display()));
    //: M289：注册表 / PATH / 快捷方式的「原样」都记在这儿，失败时倒着撤
    let mut 回滚 = 回滚::新();
    let mut 结果 = 安装(
        自身, 包, 目标, 静默, 跳过前缀, 菜单组, 档, 要path, 要桌面, 要开始菜单, &mut 回滚,
        进度,
    );
    // 🔴 **演练钩子**（`JISHI_SETUP_DRILL=1`）：装完之后故意失败一次，
    //    就是为了让判据能验「四处干净」—— 否则回滚这条路**没有任何判据覆盖**
    //    （真的装砸很难自然造出来，造出来的又未必砸在注册表之后）。
    if 结果.is_ok() && 内核::演练失败() {
        结果 = Err("演练：故意在装完之后失败（`JISHI_SETUP_DRILL=1`）".to_string());
    }
    match 结果 {
        Ok(()) => {
            备份.丢弃();
            // ④ 升级：删掉「旧清单里有、新清单里没有」的文件
            if let Some(旧) = &已装 {
                let 新文件们: Vec<String> =
                    包.文件们.iter().map(|(p, _, _)| p.clone()).collect();
                let mut 删了 = 0usize;
                for 相对 in 内核::该删的(旧, &新文件们) {
                    if let Some(p) = 内核::相对路径(&目录, &相对) {
                        if fs::remove_file(&p).is_ok() {
                            删了 += 1;
                        }
                    }
                }
                if 删了 > 0 && !静默 {
                    println!("{}", 语言::取("控制台.清旧文件").to_string().replace("{0}", &删了.to_string()));
                }
            }

            // 🔴 **M283**：升级换掉的正是**当前进程的 exe**，安装器那边删不掉
            // （还在跑），会留一个 `.jishi-旧`。这里先清一遍上一轮的；
            // 这一轮新留下的只能等进程退出后再清（由升级命令 / 下次安装处理）。
            //
            // ⚠️ 这两块**必须在 `if let Some(旧)` 之外**：从**没有清单的旧安装**
            //   升级过来时，安装目录里读不到旧清单 ⇒ `已装` 是 `None`、走的是
            //   「全新安装」分支，而那种情况恰恰最需要清理（第一版就写在里面，
            //   判据直接红了）。
            let 清了残留 = 内核::清旧残留(&目录);
            if 清了残留 > 0 && !静默 {
                println!("{}", 语言::取("控制台.清残留").to_string().replace("{0}", &清了残留.to_string()));
            }

            // 🔴 **M283**：从**旧安装包**升级过来时，安装目录里还躺着它的
            // `unins000.exe`（旧卸载器）。「应用和功能」里那条旧记录指向它 ——
            // 点一下就会按**旧版本的清单**删文件，删的正是刚装好的这些（用户会
            // 以为「卸载新版本把我搞坏了」）。它已经没用了，直接删掉；那条死记录
            // 让用户在系统设置里顺手清掉。
            let mut 删了旧卸载器 = false;
            for 名 in ["unins000.exe", "unins000.dat"] {
                let p = 目录.join(名);
                if p.is_file() && fs::remove_file(&p).is_ok() {
                    删了旧卸载器 = true;
                }
            }
            if 删了旧卸载器 && !静默 {
                println!("{}", 语言::取("控制台.删旧卸载器1"));
                println!("{}", 语言::取("控制台.删旧卸载器2"));
                println!("{}", 语言::取("控制台.删旧卸载器3"));
            }
            内核::日志("完成");
            if let Some(f) = 进度 {
                f(1.0, &语言::取("进度.完成"));
            }
            if !静默 {
                println!(
                    "{}",
                    语言::取("控制台.装完").to_string().replace("{0}", &动作文(&动))
                );
            }
            Ok(())
        }
        Err(e) => {
            // **先撤清单、再还原目录**：清单记的是「系统里那些零碎」（注册表 /
            // PATH / 快捷方式 / 关联），目录由备份整份还原。两步都做完才算干净。
            let 撤了 = 回滚.撤();
            if !撤了.is_empty() {
                内核::日志(&format!("回滚清单：撤掉 {} 项 —— {}", 撤了.len(), 撤了.join("；")));
            }
            // ⚠️ 先取备份位置再还原：`还原()` 成功时会把副本删掉
            let 位置 = 备份.备份位置();
            let 还原好 = 备份.还原();
            内核::日志(&format!(
                "失败：{e}；回滚{}",
                if 还原好 { "成功" } else { "失败" }
            ));
            if 还原好 {
                Err(format!("{e}\n（安装失败，已经把原来的安装**原样还原**）"))
            } else {
                Err(format!(
                    "{e}\n🔴 安装失败，而且**没能自动还原** —— 原来的文件在：\n  {}\n\
                     把那个目录里的东西复制回来即可。",
                    位置.map(|p| p.display().to_string()).unwrap_or_default()
                ))
            }
        }
    }
}

// ---------------------------------------------------------------------------
// M289：修改 / 修复
// ---------------------------------------------------------------------------

/// 上次装的时候用户选了什么（`--修改` / `--修复` 要按它来，不是按默认值来）。
struct 上次 {
    档: 形态::档,
    菜单组: String,
    跳过: Vec<String>,
    要path: bool,
    要桌面: bool,
    要开始菜单: bool,
}

/// 从**注册表里记的那几个 `Task*`** 读回上次的选择。
///
/// 读不到（老版本装的、或用户手删了）就退回流言的默认值：
/// 每用户、建开始菜单、不加 PATH、不放桌面、不跳过任何组件 ——
/// 与「双击安装包点下一步」装出来的结果一致。
fn 上次选择(目录: &Path) -> 上次 {
    let 名字 = jishi_ffi::installer::读已装(目录)
        .map(|x| x.名字)
        .unwrap_or_default();
    let 档 = 判卸载档(目录, &名字);
    if 名字.is_empty() {
        return 上次 {
            档,
            菜单组: String::new(),
            跳过: Vec::new(),
            要path: false,
            要桌面: false,
            要开始菜单: true,
        };
    }
    let 根 = match 档 {
        形态::档::每用户 => reg::HKCU,
        形态::档::所有用户 => reg::HKLM,
    };
    let 键 = 形态::卸载键(&名字);
    let 取 = |名: &str| reg::读值根(根, &键, 名).unwrap_or_default();
    上次 {
        档,
        菜单组: 取("StartMenuFolder"),
        跳过: 取("TaskSkip")
            .split(',')
            .map(|s| s.trim().to_string())
            .filter(|s| !s.is_empty())
            .collect(),
        要path: 取("TaskAddPath") == "1",
        要桌面: 取("TaskDesktop") == "1",
        要开始菜单: 取("TaskStartMenu") != "0",
    }
}

/// 核对**已经装好的**那些文件：返回 `(缺失, 被改过, 完好)`。
///
/// 与 `包.核对()` 的区别：那个核对的是**载荷**（setup.exe 里的 zip），
/// 这个核对的是**盘上的安装结果** —— 「修复」要修的是后者。
fn 校验已装(包: &包, 目录: &Path, 跳过前缀: &[String]) -> (Vec<String>, Vec<String>, usize) {
    let mut 缺 = Vec::new();
    let mut 坏 = Vec::new();
    let mut 好 = 0usize;
    for (相对, 大小, 摘要) in &包.文件们 {
        // 安装时被勾掉的组件本来就不该在盘上 —— 别把它算成「缺了」
        if 该跳过(相对, 跳过前缀) {
            continue;
        }
        let 全 = 目录.join(相对.replace('/', std::path::MAIN_SEPARATOR_STR));
        match fs::read(&全) {
            Err(_) => 缺.push(相对.clone()),
            Ok(字节) => {
                if (字节.len() as i64) != *大小 || jishi_ffi::sha256_hex(&字节) != *摘要 {
                    坏.push(相对.clone());
                } else {
                    好 += 1;
                }
            }
        }
    }
    (缺, 坏, 好)
}

/// `--修改`：把**原安装包**拉起来重跑一遍（卸载器手里没有载荷，做不了这事）。
fn 修改(目录: &Path, 静默: bool) -> Result<i32, String> {
    let 文本 = fs::read_to_string(目录.join(清单名)).map_err(|e| {
        语言::取("修改.读不到清单")
            .to_string()
            .replace("{0}", &目录.display().to_string())
            .replace("{1}", &e.to_string())
    })?;
    let j = jishi_ffi::json::parse(&文本)
        .map_err(|e| 语言::取("卸载.清单解析失败").to_string().replace("{0}", &e.to_string()))?;
    let 名字 = 取文(&j, "名字");
    if 名字.is_empty() {
        return Err(语言::取("修改.读不到清单")
            .to_string()
            .replace("{0}", &目录.display().to_string())
            .replace("{1}", "清单里没有「名字」"));
    }
    let 档 = 判卸载档(目录, &名字);
    let 根 = match 档 {
        形态::档::每用户 => reg::HKCU,
        形态::档::所有用户 => reg::HKLM,
    };
    let 键 = 形态::卸载键(&名字);
    let 原包 = reg::读值根(根, &键, "SetupPath").unwrap_or_default();
    if 原包.trim().is_empty() {
        return Err(语言::取("错.原包不在")
            .to_string()
            .replace("{0}", &语言::取("错.原包没记").to_string()));
    }
    if !Path::new(&原包).is_file() {
        return Err(语言::取("错.原包不在")
            .to_string()
            .replace("{0}", &原包));
    }
    let 选 = 上次选择(目录);
    let mut 参: Vec<String> = vec![
        "--目标".to_string(),
        目录.display().to_string(),
        "--档".to_string(),
        档.说明().to_string(),
    ];
    if !选.跳过.is_empty() {
        参.push("--不装".to_string());
        参.push(选.跳过.join(","));
    }
    if 选.要桌面 {
        参.push("--桌面".to_string());
    }
    if 选.要path {
        参.push("--加PATH".to_string());
    }
    if !选.要开始菜单 {
        参.push("--无开始菜单".to_string());
    }
    if !选.菜单组.trim().is_empty() {
        参.push("--开始菜单组".to_string());
        参.push(选.菜单组.trim().to_string());
    }
    if 静默 {
        参.push("--静默".to_string());
    }
    // 🔴 修改是**用户的明确动作**，不能被「版本相同就跳过」挡回去 ——
    //    不加重装的话，「设置 → 应用 → 修改」会一声不响地什么都不做。
    参.push("--重装".to_string());
    参.push("--语言".to_string());
    参.push(语言::现在().代码().to_string());

    jishi_ffi::installer::日志(&format!("修改：拉起原安装包 {原包}（参数 {参:?}）"));
    let 状态 = std::process::Command::new(&原包)
        .args(&参)
        // 我们自己就住在安装目录里，子进程的「在跑」检测要放过这一条
        .env("JISHI_SETUP_SKIP_PID", std::process::id().to_string())
        // 静默时把子进程的输出接到我们这儿（用户的终端要看得见）；
        // 图形模式就让原包自己开窗，别抢它的控制台。
        .stdout(if 静默 { std::process::Stdio::inherit() } else { std::process::Stdio::null() })
        .stderr(if 静默 { std::process::Stdio::inherit() } else { std::process::Stdio::null() })
        .status()
        .map_err(|e| {
            语言::取("错.原包起不来")
                .to_string()
                .replace("{0}", &原包)
                .replace("{1}", &e.to_string())
        })?;
    Ok(状态.code().unwrap_or(1))
}

/// 卸载时判断「这个目录是哪一档装的」。
///
/// 顺序：① 注册表里 `InstallLocation` 与目标目录一致的那一档；
/// ② 两边都没记录（老版本装的）⇒ 按**目录位置**猜：在 `Program Files` 下面
/// 就是所有用户档，否则每用户档。猜错的代价只是「少删一条系统 PATH 项」，
/// 卸载主体（文件、快捷方式、卸载项）不受影响。
fn 判卸载档(目标: &Path, 名字: &str) -> 形态::档 {
    if 名字.is_empty() {
        return 形态::档::每用户;
    }
    for 档 in [形态::档::每用户, 形态::档::所有用户] {
        if let Some(d) = 形态::已装目录(名字, 档) {
            if 同路径(&d.display().to_string(), &目标.display().to_string()) {
                return 档;
            }
        }
    }
    let 文 = 目标.display().to_string().to_lowercase();
    let pf = env::var("ProgramW6432")
        .or_else(|_| env::var("ProgramFiles"))
        .unwrap_or_else(|_| r"C:\Program Files".to_string())
        .to_lowercase();
    if 文.starts_with(&pf) {
        形态::档::所有用户
    } else {
        形态::档::每用户
    }
}

/// 这次卸载**非要管理员不可**吗？
///
/// 成立条件三条全满足：「所有用户」档（HKLM + `Program Files`）、当前不是管理员、
/// 也不是「已经提权过的那一遍」（`JISHI_SETUP_ELEVATED=1`，防套娃）。
/// 判不出来时一律返回 `false` —— 让 `卸载` 自己去报「读不到清单」，
/// 比在这里猜一档、然后莫名其妙弹个 UAC 强。
fn 卸载要提权(目标: &Path) -> bool {
    if 形态::是管理员() || 形态::已提权过() {
        return false;
    }
    let 绝对 = 绝对路径(目标);
    let Ok(文本) = fs::read_to_string(绝对.join(清单名)) else {
        return false;
    };
    let Ok(j) = jishi_ffi::json::parse(&文本) else {
        return false;
    };
    let 名字 = 取文(&j, "名字");
    if 名字.is_empty() {
        return false;
    }
    判卸载档(&绝对, &名字) == 形态::档::所有用户
}

fn 卸载(目标: &Path, 静默: bool) -> Result<(), String> {
    // 🔴 **先规范成绝对路径**（M288 实测的坑）：`--目标 .tmp-eval/装处7` 这种
    //    相对路径进来时，注册表里的 `InstallLocation` 是绝对的 ⇒ 判档比不中、
    //    减 PATH 也匹配不上，卸载完 PATH 里还留着一条。
    let 目标 = &绝对路径(目标);
    let 清单路径 = 目标.join(清单名);
    let 文本 = fs::read_to_string(&清单路径).map_err(|e| {
        语言::取("卸载.读不到清单")
            .to_string()
            .replace("{0}", &清单路径.display().to_string())
            .replace("{1}", &e.to_string())
    })?;
    let j = jishi_ffi::json::parse(&文本)
        .map_err(|e| 语言::取("卸载.清单解析失败").to_string().replace("{0}", &e.to_string()))?;
    let 名字 = 取文(&j, "名字");
    // M286：快捷方式按**显示名**建；老清单没有这个键 ⇒ 退回名字（老装法）。
    let 显示名字段 = 取文(&j, "显示名");
    let 显示名 = if 显示名字段.is_empty() { 名字.clone() } else { 显示名字段 };
    let 路径们: Vec<String> = j
        .get("文件们")
        .and_then(|v| v.as_array())
        .map(|a| {
            a.iter()
                .filter_map(|f| f.get("路径").and_then(|v| v.as_str()).map(|s| s.to_string()))
                .collect()
        })
        .unwrap_or_default();

    // M222：先回收文件关联（默认值还是自己的 ProgID 才动 `.ext` 键）。
    let 关联: Vec<(String, String)> = j
        .get("关联")
        .and_then(|v| v.as_array())
        .map(|列| {
            列.iter()
                .filter_map(|x| {
                    Some((
                        x.get("扩展名")?.as_str()?.to_string(),
                        x.get("说明").and_then(|d| d.as_str()).unwrap_or("").to_string(),
                    ))
                })
                .collect()
        })
        .unwrap_or_default();
    // M288：关联与卸载项都跟着**档**走（先判档，再用同一个根）。
    let 档 = 判卸载档(目标, &名字);
    let 根 = match 档 {
        形态::档::每用户 => reg::HKCU,
        形态::档::所有用户 => reg::HKLM,
    };
    if !关联.is_empty() {
        删关联根(根, &名字, &关联);
    }
    //: 开始菜单里套的那层文件夹（M288 写进卸载项的 `StartMenuFolder`）
    let 菜单组 = reg::读值根(根, &形态::卸载键(&名字), "StartMenuFolder").unwrap_or_default();

    // 🔴 **M289**：目标目录里还有程序在跑就先停下。
    //    卸载要删的正是那些文件 —— 跑着的删不掉，只能改名让路 + 重启后删，
    //    用户看到的是「卸载完了，重启之后目录里还剩东西」。先问一句比事后补强。
    //    （本进程自己不算：`在跑的进程` 会排除当前 pid。）
    {
        let 在跑 = 在跑的进程(目标);
        if !在跑.is_empty() {
            // 卸载**照做**（M283 的让路 + 重启后删），只是把后果说清楚：
            // 正在跑的那几个文件要等重启才删得掉，目录可能留一点残渣。
            eprintln!(
                "{}",
                语言::取("警.卸载时在跑").to_string().replace("{0}", &在跑.join("、"))
            );
        }
    }

    let mut 删了 = 0usize;
    //: **M283**：删不掉的（正在跑的那个 `bin/jishi.exe`）——改名让开 + 挂「重启后删」
    let mut 待重启 = 0usize;
    for 路径 in &路径们 {
        let 全 = 目标.join(路径.replace('/', std::path::MAIN_SEPARATOR_STR));
        match fs::remove_file(&全) {
            Ok(()) => 删了 += 1,
            Err(e) if jishi_ffi::installer::该让路(&全, &e) => {
                // 🔴 卸载命令自己就是从 `bin/jishi.exe` 里跑起来的，那个文件
                //    **删不掉**（Windows 不让删正在映射的映像，只让改名）。
                //    以前这里 `if let Ok(..)` 静默跳过 ⇒ 打印「✅ 已卸载」而目录还在
                //    （实测：`装/bin/jishi.exe` 留着）。改名 + 重启后删，至少是真的会没了。
                let 旧名 = jishi_ffi::installer::让路名(&全);
                if fs::rename(&全, &旧名).is_ok() {
                    待重启 += 1;
                    let _ = reg::安排重启后删除(&旧名.display().to_string());
                }
            }
            Err(_) => {}
        }
    }
    let _ = fs::remove_file(&清单路径);
    // M316：`运行时.json` 不在清单的 `文件们` 里（它是自带运行时的引擎级说明），
    //    以前漏删 ⇒ 卸载后目标目录删不空、只剩这一个文件（「卸不干净」）。
    let _ = fs::remove_file(目标.join(运行名));

    // **M283**：升级时「让路」留下的 `*.jishi-旧` 不在清单里 —— 不清掉的话
    // 最后那个 `remove_dir(目标)` 永远失败，用户会看到一个残留目录。
    // 此时旧 exe 已经不在跑了，删得掉。
    // 卸载器**不在清单里**（它是安装时额外写进目录的）：
    // * 从「设置 → 应用」点卸载 ⇒ 这个 exe 正在跑，删不掉 ⇒ 改名让开 + 重启后删
    //   （下面还会再处理一次 `自己`，那时已经改过名了，无害）；
    // * 从 `setup.exe --卸载` 直接卸 ⇒ 它没在跑，**必须在这里删掉** ——
    //   漏了这一步，卸载完目录里会孤零零剩一个 `uninstall.exe`
    //   （M288 实测：目录删不干净，看起来像「卸载失败」）。
    let 卸载器 = 目标.join(卸载名);
    let 自己就是卸载器 = env::current_exe()
        .map(|p| 同路径(&p.display().to_string(), &卸载器.display().to_string()))
        .unwrap_or(false);
    if 卸载器.is_file() && !自己就是卸载器 {
        // 从 `setup.exe --卸载` 直接卸：卸载器没在跑，删得掉。
        let _ = fs::remove_file(&卸载器);
    }
    // 卸载器**自己在跑**时不能在这里改名 —— 改出来的 `.jishi-旧` 还在目录里，
    // 而它正被映射着删不掉 ⇒ `remove_dir` 永远失败（M288 实测）。
    // 那条路交给下面「挪到临时目录（目标之外）+ 重启后删」那一段。

    jishi_ffi::installer::清旧残留(目标);

    // 卸载程序自己删不掉自己（正被锁着）。先把它挪到临时目录 —— 挪是允许的，
    // 删不行 —— 目录立刻就空了；再给它挂一个「重启后删」的标记。
    let 自己 = env::current_exe().unwrap_or_else(|_| 目标.join(卸载名));
    let mut 挪走了 = false;
    if 自己.starts_with(目标) {
        let 名 = format!(".jishi-uninst-{}.exe", std::process::id());
        // ⚠️ **`fs::rename` 不能跨卷**：安装目录在 D: 而 TEMP 在 C: 时必失败。
        // 所以先试系统临时目录（常见情形同卷、最干净），再退到**安装目录的父目录**
        // （一定同卷）。
        let mut 候选 = vec![env::temp_dir().join(&名)];
        if let Some(父) = 目标.parent() {
            候选.push(父.join(&名));
        }
        for 临时 in 候选 {
            if fs::rename(&自己, &临时).is_ok() {
                挪走了 = true;
                let _ = reg::安排重启后删除(&临时.display().to_string());
                break;
            }
        }
    }

    // 自底向上删空目录（删不掉的——比如用户在里面放了东西——就留着，不硬来）
    let mut 目录们: Vec<PathBuf> = Vec::new();
    for 路径 in &路径们 {
        let 全 = 目标.join(路径.replace('/', std::path::MAIN_SEPARATOR_STR));
        let mut 父 = 全.parent().map(|p| p.to_path_buf());
        while let Some(p) = 父 {
            if &p == 目标 || !p.starts_with(目标) {
                break;
            }
            目录们.push(p.clone());
            父 = p.parent().map(|x| x.to_path_buf());
        }
    }
    目录们.sort();
    目录们.dedup();
    for d in 目录们.iter().rev() {
        let _ = fs::remove_dir(d); // 非空就失败，正好（不去扫用户文件）
    }
    let _ = fs::remove_dir(目标);
    if !挪走了 {
        // 挪不走（跨卷之类）：至少让它别在重启后还赖着
        let _ = reg::安排重启后删除(&自己.display().to_string());
    }

    if !名字.is_empty() {
        let 键 = 形态::卸载键(&名字);
        // 🔴 **容错**：这个键可能被别的清理工具删了、也可能当初就没写成功
        //    （注册表不可写时我们只警告不失败）。以前这里是 `?`，于是
        //    「文件删得干干净净，退出码却是 1」—— 用户看到报错会以为没卸掉。
        let _ = reg::删键根(根, &键);
        // 另一档的同名键：**只有它指向的正是这个目录**才删（两档互斥，
        // 但老版本可能两边都写过一条 —— 只清自己对的那条）。
        let 另一根 = if 根 == reg::HKCU { reg::HKLM } else { reg::HKCU };
        if let Some(旧) = reg::读值根(另一根, &键, "InstallLocation") {
            if 同路径(&旧, &目标.display().to_string()) {
                let _ = reg::删键根(另一根, &键);
            }
        }
        // 快捷方式也要收走 —— 否则卸载完还留着点了没反应的图标。
        //
        // M288：要收的候选有 4 种组合（显示名/名字 × 有菜单组/无菜单组），
        // 而**升级过来的机器**上还可能留着 0.3.x 建的那份（无菜单组、旧名字）。
        // 全都试一遍 —— `remove_file` 对不存在的路径是 Err，忽略即可。
        for 组 in [菜单组.as_str(), ""] {
            for 名 in [显示名.as_str(), 名字.as_str()] {
                let _ = fs::remove_file(快捷方式路径(档, 组, 名));
                // 两档都试：老版本可能装在另一档，却在这个目录留了快捷方式
                let 别档 = match 档 {
                    形态::档::每用户 => 形态::档::所有用户,
                    形态::档::所有用户 => 形态::档::每用户,
                };
                let _ = fs::remove_file(快捷方式路径(别档, 组, 名));
                let _ = fs::remove_file(桌面快捷方式路径(档, 名));
                let _ = fs::remove_file(桌面快捷方式路径(别档, 名));
            }
        }
        // 空的菜单组文件夹也顺手收掉（非空就失败，正好 —— 不硬删）
        if !菜单组.trim().is_empty() {
            let _ = fs::remove_dir(形态::开始菜单目录(档).join(菜单组.trim()));
        }
    }
    // **M284**：PATH 里加的是**入口所在目录**（`bin/`，M284 之前是安装目录根），
    // 升级过来的老机器上两种都可能有 ⇒ 两个都尝试去掉，别只清一个。
    let _ = 减path(&目标.display().to_string(), 档);
    let _ = 减path(&目标.join("bin").display().to_string(), 档);
    // 老版本（M288 之前）一律写用户 PATH ⇒ 另一档也清一遍（幂等，清不到就返回假）
    let 别档 = match 档 {
        形态::档::每用户 => 形态::档::所有用户,
        形态::档::所有用户 => 形态::档::每用户,
    };
    let _ = 减path(&目标.display().to_string(), 别档);
    let _ = 减path(&目标.join("bin").display().to_string(), 别档);

    if !静默 {
        if 待重启 > 0 {
            println!(
                "{}",
                语言::取("卸载.完成待重启")
                    .to_string()
                    .replace("{0}", &目标.display().to_string())
                    .replace("{1}", &删了.to_string())
                    .replace("{2}", &待重启.to_string())
            );
        } else {
            println!(
                "{}",
                语言::取("卸载.完成")
                    .to_string()
                    .replace("{0}", &目标.display().to_string())
                    .replace("{1}", &删了.to_string())
            );
        }
        if !挪走了 {
            println!("{}", 语言::取("卸载.自己被占用"));
        }
    }
    Ok(())
}

// ---------------------------------------------------------------------------
// 控制台（M200：双击不弹黑窗）
// ---------------------------------------------------------------------------

/// 这个进程现在有没有可用的控制台。
#[cfg(windows)]
fn 有控制台() -> bool {
    #[link(name = "kernel32")]
    extern "system" {
        fn GetConsoleWindow() -> isize;
    }
    unsafe { GetConsoleWindow() != 0 }
}

/// 把标准输出接到一个**有人看得见**的地方，返回「有没有去处」。
///
/// 三种情形，优先级从高到低：
///
/// 1. **已经有控制台**（从 cmd 直接跑、或本来就不是 GUI 子系统）→ 就用它；
/// 2. **父进程给了管道 / 文件**（pytest、CI、`> log.txt`）→ **一个字都不动**；
/// 3. **两者都没有**（双击，父进程是 Explorer）→ 先 `AttachConsole` 借父控制台，
///    借不到就指到 `NUL`，让 `println!` 变成「写进去了没人看」而不是每次写都失败。
///
/// 返回值 = 「输出有人看得见吗」。**调用方用它决定报错走 `eprintln` 还是弹框**：
/// 返回 `true` 时输出有去处（终端 / 管道 / 文件），返回 `false` 时是纯 GUI 启动，
/// 报错只能靠 `MessageBox`。
#[cfg(windows)]
fn 接上控制台() -> bool {
    const STD_OUTPUT_HANDLE: u32 = (-11i32) as u32;
    const STD_ERROR_HANDLE: u32 = (-12i32) as u32;
    const GENERIC_WRITE: u32 = 0x4000_0000;
    const FILE_SHARE_READ: u32 = 1;
    const FILE_SHARE_WRITE: u32 = 2;
    const OPEN_EXISTING: u32 = 3;
    const ATTACH_PARENT_PROCESS: u32 = (-1i32) as u32;

    #[link(name = "kernel32")]
    extern "system" {
        fn AttachConsole(pid: u32) -> i32;
        fn SetStdHandle(which: u32, h: isize) -> i32;
        fn GetStdHandle(which: u32) -> isize;
        fn CreateFileW(
            name: *const u16,
            access: u32,
            share: u32,
            sa: *mut std::ffi::c_void,
            disposition: u32,
            flags: u32,
            tmpl: isize,
        ) -> isize;
    }
    fn 宽(s: &str) -> Vec<u16> {
        s.encode_utf16().chain(std::iter::once(0)).collect()
    }

    if 有控制台() {
        return true;
    }
    // 🔴 **父进程已经给了去处就别动**（M200 第一版踩的坑）：
    //    判据 / CI / `> log.txt` 都会把 stdout 变成**管道或文件**再起进程 ——
    //    那时 `GetStdHandle` 是有效的，只是「不是控制台」。第一版无条件
    //    `SetStdHandle(NUL)` 把它们全盖掉了，于是 `--查看` 一个字都没有，
    //    而退出码还是 0（最坏的一种：看着成功、事实上什么都没输出）。
    //    这里返回 `true`：管道那头有人读 ⇒ 报错照常 `eprintln`，**不要弹框**
    //    （判据 / 脚本里弹一个模态框 = 一直挂到超时）。
    if unsafe { GetStdHandle(STD_OUTPUT_HANDLE) } > 0 {
        return true;
    }
    unsafe {
        if AttachConsole(ATTACH_PARENT_PROCESS) != 0 {
            // ⚠️ `AttachConsole` **不会**改本进程的标准句柄，得自己指过去
            let con = 宽("CONOUT$");
            let h = CreateFileW(
                con.as_ptr(),
                GENERIC_WRITE,
                FILE_SHARE_READ | FILE_SHARE_WRITE,
                std::ptr::null_mut(),
                OPEN_EXISTING,
                0,
                0,
            );
            if h != -1 {
                SetStdHandle(STD_OUTPUT_HANDLE, h);
                SetStdHandle(STD_ERROR_HANDLE, h);
                return true;
            }
        }
        let nul = 宽("NUL");
        let h = CreateFileW(
            nul.as_ptr(),
            GENERIC_WRITE,
            FILE_SHARE_READ | FILE_SHARE_WRITE,
            std::ptr::null_mut(),
            OPEN_EXISTING,
            0,
            0,
        );
        if h != -1 {
            SetStdHandle(STD_OUTPUT_HANDLE, h);
            SetStdHandle(STD_ERROR_HANDLE, h);
        }
        false
    }
}

#[cfg(not(windows))]
fn 接上控制台() -> bool {
    true
}

/// 装完给用户的那句话（M200 向导模式）。
///
/// 🔴 为什么用系统消息框：向导是**双击启动的 GUI 程序**，没有控制台 ——
///    `println` 出去的东西用户永远看不到，那等于「装完了什么都不说」。
///    换成控制台输出只在 `--参数` 那条路上有意义（那里用户本来就在终端里）。
fn 报消息(名字: &str, 版本: &str, 错误: Option<&str>) {
    let 文 = match 错误 {
        None => format!(
            "「{名字} {版本}」装好了。\n\n去开始菜单里找它就能打开；\n不想要了就在「设置 → 应用」里卸载。"
        ),
        Some(e) => format!("「{名字} {版本}」没装上。\n\n{e}"),
    };
    报框(&语言::取("框.安装程序"), &文, 错误.is_some());
}

/// 一个系统消息框（Windows），其它平台打一行。
///
/// 🔴 为什么安装器非得有它：向导是**双击启动的 GUI 程序**，没有控制台 ——
///    `println` 出去的东西用户永远看不到，那等于「装完了什么都不说」。
fn 报框(标题文: &str, 正文文: &str, 是错误: bool) {
    #[cfg(windows)]
    {
        #[link(name = "user32")]
        extern "system" {
            fn MessageBoxW(h: isize, text: *const u16, caption: *const u16, ty: u32) -> i32;
        }
        fn 宽文(s: &str) -> Vec<u16> {
            s.encode_utf16().chain(std::iter::once(0)).collect()
        }
        let 正文 = 宽文(正文文);
        let 标题 = 宽文(标题文);
        // 0 = MB_OK；0x40 = 信息图标；0x10 = 错误图标
        let 图标 = if 是错误 { 0x10 } else { 0x40 };
        unsafe {
            MessageBoxW(0, 正文.as_ptr(), 标题.as_ptr(), 图标);
        }
    }
    #[cfg(not(windows))]
    {
        let _ = 标题文;
        println!("{正文文}");
    }
}

/// 把内核的动作名翻成当前语言（内核只认一种说法，翻译在这一层做）。
fn 动作文(动: &jishi_ffi::installer::动作) -> String {
    use jishi_ffi::installer::动作;
    match 动 {
        动作::全新 => 语言::取("动作.全新").to_string(),
        动作::升级 { 从 } => 语言::取("动作.升级").to_string().replace("{0}", 从),
        动作::降级 { 从 } => 语言::取("动作.降级").to_string().replace("{0}", 从),
        动作::相同 => 语言::取("动作.相同").to_string(),
    }
}

fn 用法() -> String {
    语言::取("用法").to_string()
}

/// `--诊断` / `--导出诊断` 的正文（M289）。
///
/// 用户报「装不上 / 装坏了」时，客服最需要的就是这一页：**这台机器上发生了什么**。
/// 内容全部是本机事实（版本、档、目录、注册表、PATH、在跑的进程、磁盘、最近日志），
/// 不含用户名与路径以外的隐私；日志本身也只在这个安装器写过的行。
fn 诊断文(包: &包, 目标: &Path) -> String {
    use jishi_ffi::installer as 内核;
    let 目录 = 绝对路径(目标);
    let mut 出 = String::new();
    let mut 加 = |行: String| {
        出.push_str(&行);
        出.push('\n');
    };
    加("[基石 安装器诊断]".to_string());
    加(format!("时间：epoch {}", 内核::now_epoch()));
    加(format!("安装器：{}（本文由 setup.exe --诊断 生成）", env!("CARGO_PKG_VERSION")));
    加(format!("包：{} {}（平台 {}）", 包.名字, 包.版本, 包.平台));
    加(format!("文件数：{}", 包.文件们.len()));
    加(format!("安装目录：{}", 目录.display()));

    let 已装 = 内核::读已装(&目录);
    match &已装 {
        Some(旧) => 加(format!("目录里已装：{} {}", 旧.名字, 旧.版本)),
        None => 加("目录里已装：无（或清单读不出来）".to_string()),
    }
    // 两档都查一遍：用户报「装在哪儿」时，我们自己也常常搞不清
    for 档 in [形态::档::每用户, 形态::档::所有用户] {
        let 根 = match 档 {
            形态::档::每用户 => reg::HKCU,
            形态::档::所有用户 => reg::HKLM,
        };
        let 键 = 形态::卸载键(&包.名字);
        match reg::读值根(根, &键, "DisplayVersion") {
            Some(v) => 加(format!(
                "注册表（{}）：DisplayName={:?} DisplayVersion={v} Scope={:?}",
                档.说明(),
                reg::读值根(根, &键, "DisplayName").unwrap_or_default(),
                reg::读值根(根, &键, "InstallScope").unwrap_or_default(),
            )),
            None => 加(format!("注册表（{}）：没有卸载项", 档.说明())),
        }
    }
    let (根, 键) = path键(形态::档::每用户);
    let 用户path = reg::读值根(根, 键, "Path").unwrap_or_default();
    加(format!(
        "PATH（用户）：{}",
        if 用户path
            .split(';')
            .any(|p| 同路径(p, &目录.display().to_string()))
        {
            "已包含安装目录"
        } else {
            "不含安装目录"
        }
    ));
    let 在跑 = 在跑的进程(&目录);
    加(format!(
        "目标目录里在跑的程序：{}",
        if 在跑.is_empty() { "无".to_string() } else { 在跑.join("、") }
    ));
    加(format!(
        "磁盘：可用 {}，这次装约需 {}",
        可用空间(&目录).map(人类大小文本).unwrap_or_else(|| "读不到".to_string()),
        人类大小文本(需要空间(包, &目录)),
    ));
    加(String::new());
    加("---- 最近日志（尾 30 行）----".to_string());
    for 行 in 内核::日志尾部(30) {
        加(行);
    }
    出
}


fn 跑子安装器(包: &包, 目标: Option<&str>, 静默: bool, 透传: &[String]) -> Result<i32, String> {
    let (_, 数据) = 包
        .条目们
        .iter()
        .find(|(n, _)| n == 子安装器名)
        .ok_or("内部错误：找不到子安装器载荷")?;
    let 临时 = env::temp_dir().join(format!("jishi-setup-{}", std::process::id()));
    let _ = fs::remove_dir_all(&临时);
    fs::create_dir_all(&临时).map_err(|e| format!("建临时目录失败：{e}"))?;
    let 程序 = 临时.join("setup.exe");
    fs::write(&程序, 数据).map_err(|e| format!("写安装器失败：{e}"))?;

    let mut 命令 = Command::new(&程序);
    // 老语义：`--目标` 单独给的时候**就是静默**（存根版是控制台程序，从不问人）
    if 静默 || 目标.is_some() {
        命令.args(["/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART", "/SP-"]);
    }
    for a in 透传 {
        命令.arg(a);
    }
    if let Some(d) = 目标 {
        命令.arg(format!("/DIR={d}"));
    }
    // 等它装完再清临时目录：向导版要那份 setup.exe 一直活着
    let 状态 = 命令.status().map_err(|e| format!("起不来安装器：{e}"))?;
    let _ = fs::remove_dir_all(&临时);
    Ok(状态.code().unwrap_or(1))
}

fn main() -> ExitCode {
    // M200：双击**不弹黑窗**。有控制台可接就接上（命令行用法要看输出），
    // 接不上就把 stdout 指到 NUL —— 那时 `println!` 是「写进去了没人看」，
    // 而不是每次写都失败。
    let 看得见 = 接上控制台();
    let args: Vec<String> = env::args().skip(1).collect();
    let mut 静默 = false;
    //: M200：向导里勾了才建，命令行也能直接要（`--桌面`）
    let mut 要桌面 = false;
    let mut 要path = false;
    let mut 目标参数: Option<String> = None;
    let mut 快捷参数: Option<String> = None;
    let mut 动作 = "安装";
    //: M200：往低版本装要显式要（默认拦下来问一句）；版本相同也重装也要显式要
    let mut 允许降级 = false;
    let mut 重装 = false;
    //: M289：`--导出诊断` —— 同一份正文写进文件（`--诊断` 只打印）
    let mut 导出诊断 = false;
    //: M198：认不出但看着像开关的参数（要等读到载荷才知道该不该透传）
    let mut 未知: Vec<String> = Vec::new();
    //: M288c：装到哪一档（`每用户` / `所有用户`）。不给 = 升级跟档 / 全新装每用户
    let mut 档参: Option<String> = None;
    //: M288a：只装哪几个组件（逗号分隔；不给 = 按组件自己的「默认」）
    let mut 组件参: String = String::new();
    //: M288a：开始菜单里套的文件夹名
    let mut 菜单组参: String = String::new();
    //: M288b：`zh` / `en` / `auto`
    let mut 语言参: Option<String> = None;
    //: M288a：**不装**哪些组件（按前缀，逗号分隔）—— 提权时把向导的选择原样带过去
    let mut 不装参: String = String::new();
    //: M288a：不建开始菜单项（默认建）
    let mut 不要开始菜单 = false;
    let mut i = 0;
    while i < args.len() {
        let a = args[i].as_str();
        match a {
            "/S" | "-s" | "--静默" | "--silent" => 静默 = true,
            "--加PATH" | "--add-path" => 要path = true,
            "--桌面" | "--desktop" => 要桌面 = true,
            "--允许降级" | "--allow-downgrade" => 允许降级 = true,
            "--重装" | "--reinstall" => 重装 = true,
            "--档" | "--scope" => {
                i += 1;
                档参 = args.get(i).cloned();
                if 档参.is_none() {
                    eprintln!("错误：「{a}」后面要跟 每用户 或 所有用户");
                    return ExitCode::from(2);
                }
            }
            "--组件" | "--components" => {
                i += 1;
                组件参 = args.get(i).cloned().unwrap_or_default();
            }
            "--不装" | "--skip" => {
                i += 1;
                不装参 = args.get(i).cloned().unwrap_or_default();
            }
            "--无开始菜单" | "--no-start-menu" => 不要开始菜单 = true,
            "--开始菜单组" | "--start-menu" => {
                i += 1;
                菜单组参 = args.get(i).cloned().unwrap_or_default();
            }
            "--语言" | "--lang" => {
                i += 1;
                语言参 = args.get(i).cloned();
            }
            // M288b：把向导页面**打印出来**（不真开窗）—— 判据用。
            // 「英文界面里有没有中文」这件事，只有把页面拿出来看才验得了，
            // 而对着真窗口截图既慢又脆（字体、缩放、WebView2 版本都影响）。
            "--打印页面" | "--print-page" => 动作 = "打印页面",
            "--查看" | "--info" => 动作 = "查看",
            "--校验" | "--verify" => 动作 = "校验",
            // M289：把「这台机器上到底怎么了」一页打出来（客服 / 报 issue 用）。
            // `--导出诊断` 是同一个正文，只是写进文件并告诉你文件在哪。
            "--诊断" | "--diagnose" => 动作 = "诊断",
            "--导出诊断" | "--export-diagnostics" => {
                动作 = "诊断";
                导出诊断 = true;
            }
            // M289：修改走原安装包（卸载器没有载荷）；修复用**当前这个**安装包的载荷
            "--修改" | "/MODIFY" | "--modify" => 动作 = "修改",
            "--修复" | "/REPAIR" | "--repair" => 动作 = "修复",
            "--卸载" | "--uninstall" => 动作 = "卸载",
            "--解析快捷方式" | "--lnk" => {
                i += 1;
                动作 = "解析快捷方式";
                快捷参数 = args.get(i).cloned();
            }
            "--目标" | "--target" => {
                i += 1;
                目标参数 = args.get(i).cloned();
                if 目标参数.is_none() {
                    eprintln!("错误：「{a}」后面要跟一个目录");
                    return ExitCode::from(2);
                }
            }
            "-h" | "--help" | "/?" => {
                print!("{}", 用法());
                return ExitCode::SUCCESS;
            }
            _ if a.starts_with("/D=") => 目标参数 = Some(a[3..].to_string()),
            _ if a.starts_with("/DIR=") => 目标参数 = Some(a[5..].to_string()),
            _ if a.starts_with("--目标=") => 目标参数 = Some(a[6..].to_string()),
            // M198：Inno 自己的开关（`/VERYSILENT` `/SILENT` `/SP-` `/LOG=…` …）。
            // 先收着：普通包收到它们仍然是「不认识这个参数」，**只有**子安装器包才透传。
            _ if a.starts_with('/') || a.starts_with("--") => 未知.push(a.to_string()),
            _ => {
                eprintln!("错误：不认识这个参数「{a}」\n{}", 用法());
                return ExitCode::from(2);
            }
        }
        i += 1;
    }

    // 🔴 M288b：语言要**早于一切输出**定下来（包括错误信息）。
    //    `auto` = 跟系统界面语言；认不出的值直接报错退出，不静默按中文处理。
    if let Some(值) = &语言参 {
        match 语言::选(值) {
            Some(v) => 语言::定(v),
            None => {
                语言::定(语言::语::中);
                eprintln!("{}", 语言::取("错.语言").replace("{0}", 值));
                return ExitCode::from(2);
            }
        }
    } else {
        语言::定(语言::选("auto").unwrap_or(语言::语::中));
    }

    let 自身 = match env::current_exe().and_then(fs::read) {
        Ok(v) => v,
        Err(e) => {
            eprintln!("错误：读自己失败：{e}");
            return ExitCode::FAILURE;
        }
    };

    // 解析快捷方式也走早退：它跟载荷无关（用户可能拿它查一个坏掉的 .lnk）
    if 动作 == "解析快捷方式" {
        let Some(路径) = 快捷参数 else {
            eprintln!("用法：jishi-pack-stub --解析快捷方式 <路径.lnk>");
            return ExitCode::from(2);
        };
        return match lnk::读(&路径) {
            Ok((目标, 参数)) => {
                println!("目标：{目标}");
                if !参数.is_empty() {
                    println!("参数：{参数}");
                }
                ExitCode::SUCCESS
            }
            Err(e) => {
                eprintln!("错误：{e}");
                ExitCode::FAILURE
            }
        };
    }

    // M289：修改 —— 只能是「把原安装包再拉起来一遍」。
    // 卸载器没有载荷（它连包里的文件都不认识），所以这一步只能转手给安装包。
    if 动作 == "修改" {
        let 目录 = 绝对路径(&目标参数.map(PathBuf::from).unwrap_or_else(|| {
            env::current_exe()
                .ok()
                .and_then(|p| p.parent().map(|x| x.to_path_buf()))
                .unwrap_or_else(|| PathBuf::from("."))
        }));
        return match 修改(&目录, 静默) {
            Ok(码) => ExitCode::from(码.clamp(0, 255) as u8),
            Err(e) => {
                if 看得见 {
                    eprintln!("错误：{e}");
                } else {
                    报框(&语言::取("框.修改失败"), &e, true);
                }
                ExitCode::FAILURE
            }
        };
    }

    // 卸载走另一条路：它不该依赖载荷（卸载程序是截短的存根，没有 zip）
    if 动作 == "卸载" {
        // M198：子安装器包没有我们写的 uninstall.exe（卸载器是 Inno 写的
        // unins000.exe、卸载项在它自己的 AppId 下），所以这里只能指路。
        if let Some((off, len)) = 找载荷(&自身) {
            if let Ok(包) = 读包(&自身[off..off + len]) {
                if 包.条目们.iter().any(|(n, _)| n == 子安装器名) {
                    eprintln!("这个安装包装的是 Inno 向导版 —— 卸载请走：");
                    eprintln!("  设置 → 应用 → 已安装的应用 里找「{}」", 包.名字);
                    eprintln!("  或者运行安装目录里的 unins000.exe");
                    return ExitCode::FAILURE;
                }
            }
        }
        let 目标 = 目标参数
            .map(PathBuf::from)
            .or_else(|| {
                env::current_exe()
                    .ok()
                    .and_then(|p| p.parent().map(|x| x.to_path_buf()))
            })
            .unwrap_or_else(|| PathBuf::from("."));

        // 🔴 **M288c：卸载也要提权**（计划里写的是「安装 / 卸载 / 修改三处」）。
        //    「所有用户」档的东西在 HKLM 与 `Program Files` 里 —— 非管理员去删，
        //    每一个 `remove_file` / `删键根` 都会被拒，而它们是**忽略错误**的
        //    （卸载要幂等），于是症状是「点了卸载、说卸载完了、东西还在」。
        //    做法与安装那条路完全同构：`runas` 把自己再跑一遍，等它结束、回传退出码。
        if 卸载要提权(&目标) {
            let mut 参 = vec![
                "--卸载".to_string(),
                "--目标".to_string(),
                绝对路径(&目标).display().to_string(),
            ];
            if 静默 {
                参.push("--静默".to_string());
            }
            match 形态::以管理员重跑(&参) {
                Ok(0) => return ExitCode::SUCCESS,
                Ok(码) => return ExitCode::from(码.clamp(1, 255) as u8),
                Err(形态::提权错::用户拒绝) => {
                    let 文 = 语言::取("错.提权取消").to_string();
                    if 看得见 {
                        eprintln!("{文}");
                    } else {
                        报框("卸载", &文, false);
                    }
                    // 用户自己点的「否」—— 不是失败（与安装那条路同一口径）
                    return ExitCode::SUCCESS;
                }
                Err(形态::提权错::其它(e)) => {
                    if 看得见 {
                        eprintln!("错误：{e}");
                    } else {
                        报框("卸载失败", &e, true);
                    }
                    return ExitCode::FAILURE;
                }
            }
        }

        return match 卸载(&目标, 静默) {
            Ok(()) => ExitCode::SUCCESS,
            Err(e) => {
                // 从「设置 → 应用」点卸载时这是个 GUI 进程，没有控制台 ——
                // `eprintln` 出去的东西用户看不见，等于「点了没反应」。
                if 看得见 {
                    eprintln!("错误：{e}");
                } else {
                    报框("卸载失败", &e, true);
                }
                ExitCode::FAILURE
            }
        };
    }

    let Some((off, len)) = 找载荷(&自身) else {
        eprintln!("错误：这个程序里没有安装内容 —— 它不是完整的 setup.exe");
        return ExitCode::FAILURE;
    };
    let 包 = match 读包(&自身[off..off + len]) {
        Ok(v) => v,
        Err(e) => {
            eprintln!("错误：{e}");
            return ExitCode::FAILURE;
        }
    };

    match 动作 {
        "查看" => {
            println!("名字：{}", 包.名字);
            println!("版本：{}", 包.版本);
            println!("平台：{}", 包.平台);
            println!("入口：{}", 包.入口);
            if 包.条目们.iter().any(|(n, _)| n == 子安装器名) {
                println!("载荷：Inno Setup 向导安装器（M198；参数由本程序翻译）");
                println!("文件：1 个（内嵌安装器）");
            } else {
                println!("文件：{} 个", 包.文件们.len());
            }
            // M200：顺带报「这台机器上装的是哪个版本、这次会做成什么动作」。
            // 为什么放在 `--查看` 里：它是**只读**动作，脚本与判据都能安全调 ——
            // 「升级会不会覆盖 / 会不会拒绝」这种问题不该靠真装一遍才知道。
            let 查目录 = 目标参数
                .clone()
                .map(PathBuf::from)
                .unwrap_or_else(|| {
                    // M337（D24）：不给 `--目标` 时按「原来装在哪」算
                    let 档 = 形态::已装档(&包.名字).unwrap_or(形态::档::每用户);
                    默认目标目录(&包.名字, 档)
                });
            let 已装 = jishi_ffi::installer::读已装(&绝对路径(&查目录));
            match &已装 {
                Some(旧) => println!("已装：{}（{}）", 旧.版本, 绝对路径(&查目录).display()),
                None => println!("已装：无"),
            }
            println!(
                "本次会：{}",
                jishi_ffi::installer::判断(已装.as_ref(), &包.版本, false).说明()
            );
            ExitCode::SUCCESS
        }
        "打印页面" => {
            #[cfg(feature = "native-window")]
            {
                let 已装档 = 形态::已装档(&包.名字);
                let 概 = 概况(&包, 已装档.unwrap_or(形态::档::每用户), &菜单组参, 已装档);
                print!("{}", 向导::页面(&概));
                ExitCode::SUCCESS
            }
            #[cfg(not(feature = "native-window"))]
            {
                eprintln!("这个构建没有带向导（`--no-default-features`），也就没有页面可打印");
                ExitCode::FAILURE
            }
        }
        "诊断" => {
            let 目录 = 目标参数
                .map(PathBuf::from)
                .unwrap_or_else(|| {
                    let 档 = 形态::已装档(&包.名字).unwrap_or(形态::档::每用户);
                    默认目标目录(&包.名字, 档)
                });
            let 文 = 诊断文(&包, &目录);
            if !导出诊断 {
                print!("{文}");
                return ExitCode::SUCCESS;
            }
            // 导出：写到临时目录，文件名带名字与 pid（两次导出不互相覆盖）
            let 路径 = std::env::temp_dir().join(format!(
                "jishi-diag-{}-{}.txt",
                if 包.名字.is_empty() { "setup" } else { &包.名字 },
                std::process::id()
            ));
            match fs::write(&路径, &文) {
                Ok(()) => {
                    println!("{}", 路径.display());
                    ExitCode::SUCCESS
                }
                Err(e) => {
                    eprintln!("错误：写诊断文件失败：{e}");
                    ExitCode::FAILURE
                }
            }
        }
        "校验" => match 包.核对() {
            Ok(()) => {
                if !静默 {
                    println!("校验通过：{} 个文件与清单一致", 包.文件们.len());
                }
                ExitCode::SUCCESS
            }
            Err(e) => {
                eprintln!("错误：{e}");
                ExitCode::FAILURE
            }
        },
        _ => {
            // 🔴 M200：`自身` 与 `包` 都要能被**后台线程**用（向导把安装放到
            //    线程里跑，否则窗口会「未响应」）。线程要求 'static ⇒ 只能
            //    `Arc` 持有，不能借用 main 的栈。
            let 自身 = std::sync::Arc::new(自身);
            let 包 = std::sync::Arc::new(包);

            // M198：载荷是「另一个安装器」（Inno 向导）⇒ 交给它装，参数由这里翻译
            if 包.条目们.iter().any(|(n, _)| n == 子安装器名) {
                return match 跑子安装器(&包, 目标参数.as_deref(), 静默, &未知) {
                    Ok(0) => ExitCode::SUCCESS,
                    Ok(码) => ExitCode::from(码.clamp(1, 255) as u8),
                    Err(e) => {
                        eprintln!("{}", e);
                        ExitCode::FAILURE
                    }
                };
            }

            // ---- M288：先把「勾掉哪些组件 / 装哪一档」算清楚 ----
            let 跳过前缀 = match 算跳过(&包, &组件参, &不装参) {
                Ok(v) => v,
                Err(e) => {
                    eprintln!("{}", e);
                    return ExitCode::from(2);
                }
            };
            let 已装档 = 形态::已装档(&包.名字);
            let 档 = match &档参 {
                Some(v) => match 形态::档::解析(v) {
                    Some(x) => x,
                    None => {
                        eprintln!(
                            "{}",
                            语言::取("错.档不认识").to_string().replace("{0}", v)
                        );
                        return ExitCode::from(2);
                    }
                },
                // 🔴 **升级跟档**：不给 `--档` 时，原来装在哪一档就还装哪一档
                //    （用户双击升级包，不该因为「默认变成了另一档」被问一次 UAC
                //    或者在新位置装第二份）。
                None => 已装档.unwrap_or(形态::档::每用户),
            };
            // 🔴 **两档互斥**：另一档已经装着同一个程序 ⇒ 说清楚、不装。
            if let Some(另一) = 形态::另一档已装(&包.名字, 档) {
                eprintln!(
                    "{}",
                    语言::取("错.两档并存")
                        .to_string()
                        .replace("{0}", &包.显示名)
                        .replace("{1}", &另一.display().to_string())
                );
                return ExitCode::from(2);
            }

            // M200：**双击**（一个参数都没有）= 开向导。
            // 带参数（`/S`、`--目标`…）一律走控制台那条 —— 脚本不该弹出窗口，
            // 那会让「无人值守安装」卡在一个没人点的界面上（最坏的情况：
            // CI 里挂到超时，而日志只有一个空白的窗口句柄）。
            #[cfg(feature = "native-window")]
            {
                if args.is_empty() {
                    let 概 = 概况(&包, 档, &菜单组参, 已装档);
                    // 任务要跨线程 ⇒ 捕获的东西必须自己拥有（clone 的是 Arc，不是数据）
                    let 任务: Box<向导::任务> = {
                        let 自身 = 自身.clone();
                        let 包 = 包.clone();
                        Box::new(move |选: &向导::选择, 进度: &进度报| {
                            // 「所有用户」档要提权：**在后台线程里**把自己再跑一遍，
                            // 拿到子进程的退出码。界面这边显示「等待管理员授权…」。
                            if 选.档 == 形态::档::所有用户 && !形态::是管理员() {
                                进度(0.02, &语言::取("提权.等待"));
                                let mut 参 = vec![
                                    "--目标".to_string(),
                                    选.目录.display().to_string(),
                                    "--档".to_string(),
                                    选.档.说明().to_string(),
                                    "--语言".to_string(),
                                    语言::现在().代码().to_string(),
                                ];
                                if 选.加PATH {
                                    参.push("--加PATH".to_string());
                                }
                                if 选.要桌面 {
                                    参.push("--桌面".to_string());
                                }
                                if !选.要开始菜单 {
                                    参.push("--无开始菜单".to_string());
                                }
                                if !选.菜单组.trim().is_empty() {
                                    参.push("--开始菜单组".to_string());
                                    参.push(选.菜单组.trim().to_string());
                                }
                                if !选.跳过前缀.is_empty() {
                                    参.push("--不装".to_string());
                                    参.push(选.跳过前缀.join(","));
                                }
                                return match 形态::以管理员重跑(&参) {
                                    Ok(0) => {
                                        进度(1.0, &语言::取("进度.完成"));
                                        Ok(())
                                    }
                                    Ok(码) => Err(format!("退出码 {码}")),
                                    Err(形态::提权错::用户拒绝) => {
                                        Err(语言::取("错.提权取消").to_string())
                                    }
                                    Err(形态::提权错::其它(e)) => Err(e),
                                };
                            }
                            装并管升级(
                                &自身[..],
                                &包,
                                &选.目录,
                                false,
                                &选.跳过前缀,
                                &选.菜单组,
                                选.档,
                                选.加PATH,
                                选.要桌面,
                                选.要开始菜单,
                                // 降级已经在向导里让用户点过「仍然安装」了 ——
                                // 这里再拦一次等于让人点两遍（静默那条路仍要 `--允许降级`）
                                true,
                                false,
                                Some(进度),
                            )
                        })
                    };
                    let 结局 = 向导::问(&概, 任务);
                    return match 结局 {
                        向导::结局::装好 | 向导::结局::取消 => ExitCode::SUCCESS,
                        向导::结局::失败(e) => {
                            报框(&语言::取("框.安装失败"), &e, true);
                            ExitCode::FAILURE
                        }
                        向导::结局::开不了窗(e) => {
                            // 这里的用户**看得见窗口**（他在双击），所以必须用
                            // 弹框说清楚 —— 静默退出等于「双击了没反应」。
                            let 自己 = env::current_exe()
                                .map(|p| p.display().to_string())
                                .unwrap_or_default();
                            报框(
                                &语言::取("框.开不了窗标题"),
                                &语言::取("框.开不了窗")
                                    .to_string()
                                    .replace("{0}", &e)
                                    .replace("{1}", &自己),
                                true,
                            );
                            ExitCode::FAILURE
                        }
                    };
                }
            }   // #[cfg(feature = "native-window")]

            // 普通包收到 Inno 的开关 = 用户拿错了安装包类型，别装作懂
            if let Some(a) = 未知.first() {
                eprintln!(
                    "{}\n{}",
                    语言::取("错.参数").to_string().replace("{0}", a),
                    用法()
                );
                return ExitCode::from(2);
            }

            // 🔴 **M288c：提权** —— 「所有用户」档在非管理员进程里做不了
            //    （写 HKLM / Program Files 都会拒绝访问）。做法是**把自己再跑一遍**
            //    （`runas`），等子进程结束、把它的退出码当自己的退出码。
            if 档 == 形态::档::所有用户 && !形态::是管理员() {
                if args.is_empty() {
                    // 双击 + 默认档=所有用户（只能出现在「升级跟档」里，而那条路
                    // 已经在上面的向导分支里）：这里其实是不可达的兜底。
                }
                let 参 = 造提权参(&args, 档);
                match 形态::以管理员重跑(&参) {
                    Ok(0) => return ExitCode::SUCCESS,
                    Ok(码) => {
                        if 看得见 {
                            eprintln!("退出码 {码}");
                        }
                        return ExitCode::from(码.clamp(1, 255) as u8);
                    }
                    Err(e) => {
                        // 用户自己点了「否」——那不是错误，退出码 0（脚本不该以为坏了）。
                        // **按类型判，不按文案判**：文案随语言变，靠它识别会静默失效。
                        let (用户拒, 文) = match e {
                            形态::提权错::用户拒绝 => {
                                (true, 语言::取("错.提权取消").to_string())
                            }
                            形态::提权错::其它(s) => (false, s),
                        };
                        if 看得见 {
                            eprintln!("{}", 文);
                        } else {
                            报框(&语言::取("框.安装失败"), &文, true);
                        }
                        return if 用户拒 {
                            ExitCode::SUCCESS
                        } else {
                            ExitCode::FAILURE
                        };
                    }
                }
            }

            // ---- M289：修复 ----
            //
            // 与「修改」分工：修改 = 打开原安装包让你改选项；修复 = **用手里这个包**
            // 把缺失/被改坏的文件补回来（用户重下同版本、双击它选修复时走的就是这条）。
            if 动作 == "修复" {
                let 修目录 = 绝对路径(&目标参数.clone().map(PathBuf::from).unwrap_or_else(|| {
                    env::current_exe()
                        .ok()
                        .and_then(|p| p.parent().map(|x| x.to_path_buf()))
                        .unwrap_or_else(|| PathBuf::from("."))
                }));
                // 先读「上次选了什么」：勾掉的组件不该被算成「缺失」
                let 选 = 上次选择(&修目录);
                let (缺, 坏, 好) = 校验已装(&包, &修目录, &选.跳过);
                if !静默 {
                    println!(
                        "{}",
                        语言::取("修复.报告")
                            .to_string()
                            .replace("{0}", &好.to_string())
                            .replace("{1}", &缺.len().to_string())
                            .replace("{2}", &坏.len().to_string())
                    );
                }
                // 一个都不缺、也没被改过 ⇒ 老实说「不用修」，别用一次重装糊过去
                if 缺.is_empty() && 坏.is_empty() && !重装 {
                    if !静默 {
                        println!("{}", 语言::取("修复.不用"));
                    }
                    return ExitCode::SUCCESS;
                }
                // 修 = 按上次的选择把这套装的东西重写一遍（重装路径）
                let 修打进度 = |x: f32, s: &str| {
                    use std::io::Write;
                    print!("\r  {:3.0}% {s}", x * 100.0);
                    let _ = std::io::stdout().flush();
                };
                let 修进度: Option<&进度报> = if 静默 { None } else { Some(&修打进度) };
                return match 装并管升级(
                    &自身[..],
                    &包,
                    &修目录,
                    静默,
                    &选.跳过,
                    &选.菜单组,
                    选.档,
                    选.要path,
                    选.要桌面,
                    选.要开始菜单,
                    false,
                    true,
                    修进度,
                ) {
                    Ok(()) => {
                        if !静默 {
                            println!(
                                "{}",
                                语言::取("修复.补")
                                    .to_string()
                                    .replace("{0}", &(缺.len() + 坏.len()).to_string())
                            );
                        }
                        ExitCode::SUCCESS
                    }
                    Err(e) => {
                        if 看得见 {
                            eprintln!("错误：{e}");
                        } else {
                            报框(&语言::取("框.安装失败"), &e, true);
                        }
                        ExitCode::FAILURE
                    }
                };
            }

            // M337（D24）：不给 `--目标` 时 —— 升级/重装**装回原处**（读回
            // `InstallLocation`），全新安装才用该档默认目录。
            let 目标 = 目标参数
                .map(PathBuf::from)
                .unwrap_or_else(|| 默认目标目录(&包.名字, 档));
            // 命令行 > 清单里的默认（`开始菜单组`）> 空（直接放「所有程序」下）
            let 菜单组 = if 菜单组参.trim().is_empty() {
                包.开始菜单组.clone()
            } else {
                菜单组参.trim().to_string()
            };
            // 控制台进度：`\r` 覆盖同一行，装完再补一个换行。
            // 静默（`/S`）时一个字都不打 —— 脚本解析输出时会嫌它吵。
            let 打进度 = |x: f32, s: &str| {
                use std::io::Write;
                print!("\r  {:3.0}% {s}", x * 100.0);
                let _ = std::io::stdout().flush();
            };
            let 进度: Option<&进度报> = if 静默 { None } else { Some(&打进度) };
            match 装并管升级(
                &自身[..],
                &包,
                &目标,
                静默,
                &跳过前缀,
                &菜单组,
                档,
                要path,
                要桌面,
                !不要开始菜单,
                允许降级,
                重装,
                进度,
            ) {
                Ok(()) => {
                    if !静默 {
                        println!();
                    }
                    ExitCode::SUCCESS
                }
                Err(e) => {
                    if 看得见 {
                        eprintln!("\n{}", e);
                    } else {
                        报框(&语言::取("框.安装失败"), &e, true);
                    }
                    ExitCode::FAILURE
                }
            }
        }
    }
}
