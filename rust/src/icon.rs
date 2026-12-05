//! **给单文件应用塞图标**（M254）—— 改 PE 的资源段。
//!
//! ## 安全边界（这段先读）
//!
//! 🔴 **只在副本上做，绝不原地改 `jishi.exe`**。
//! 改 PE 资源是**不可逆地动二进制**：写坏了 exe 就跑不起来，而那个 exe 刚刚
//! 被证明「能用」。所以流程永远是「拷一份 → 改那份 → 判据验它能跑」。
//!
//! ## 为什么手写 `extern "system"` 而不用 `windows-sys`
//!
//! 本项目的原则是**零第三方依赖**（0.3.5 那一版专门清过一遍）。而这里要的只有
//! `kernel32.dll` 的三个**稳定了几十年**的 API：
//!
//! ```text
//! BeginUpdateResourceW / UpdateResourceW / EndUpdateResourceW
//! ```
//!
//! 声明它们只要 10 行，引一个 crate 反而多一层版本风险（`windows-sys` 的
//! feature 名还随版本变 —— 我们已经在 Godot 那边吃过「记错 API 名」的亏）。
//!
//! ## 图标是怎么进 PE 的
//!
//! PE 里图标是**两个资源**：
//!
//! | 资源 | 类型 | 内容 |
//! |---|---|---|
//! | `RT_ICON`（3） | 每张图一个 | **裸图像数据**（BITMAPINFOHEADER + 像素 / PNG） |
//! | `RT_GROUP_ICON`（14） | 一组 | 一张「目录表」，指着上面那几张 |
//!
//! ⇒ 所以要在 `.ico` 里**拆出每张图**，各写一个 `RT_ICON`，再写一个 `RT_GROUP_ICON`。
//! 只写 `RT_ICON` 而不写组，Windows 在资源管理器里**看不到图标**（它只认组）。
//!
//! ## `.ico` 的格式（就用得上这三个结构）
//!
//! ```text
//! ICONDIR       6 字节：reserved(2) type(2)=1 count(2)
//! ICONDIRENTRY  16 字节 × count：
//!               宽(1) 高(1) 调色板数(1) 保留(1)
//!               平面数(2) 位深(2) 数据长度(4) 数据偏移(4)
//! 图像数据      count 段，PNG 或 BMP（带 BITMAPINFOHEADER，高度是双倍）
//! ```
//!
//! ⚠️ **宽/高写 0 表示 256**（1 字节装不下 256）。这是 `.ico` 格式的老坑。
//!
//! ## 资源名
//!
//! Windows 用 `MAKEINTRESOURCE(id)` —— 即把整数当指针传。C 里是
//! `(LPWSTR)(ULONG_PTR)id`；Rust 里就是 `id as usize as *const u16`。
//! ⚠️ 别传一个真指针进去 —— 那会被当成字符串名，结果资源名是乱码。

use std::ffi::c_void;

/// 一张图（从 `.ico` 里拆出来的）。
struct 条目 {
    宽: u8,
    高: u8,
    调色板数: u8,
    平面数: u16,
    位深: u16,
    数据: Vec<u8>,
}

/// 解析 `.ico`，返回各张图。失败给一句能看懂的话。
fn 拆ico(文: &[u8]) -> Result<Vec<条目>, String> {
    if 文.len() < 6 {
        return Err("`.ico` 太短（不到 6 字节的头）".to_string());
    }
    let 保留 = u16::from_le_bytes([文[0], 文[1]]);
    let 类型 = u16::from_le_bytes([文[2], 文[3]]);
    let 张数 = u16::from_le_bytes([文[4], 文[5]]) as usize;
    if 保留 != 0 || 类型 != 1 {
        return Err("这不是一个 `.ico` 文件（头两个字段应当是 0 和 1）".to_string());
    }
    if 张数 == 0 {
        return Err("`.ico` 里一张图都没有".to_string());
    }
    if 文.len() < 6 + 张数 * 16 {
        return Err("`.ico` 的目录被截断了".to_string());
    }
    let mut 出 = Vec::with_capacity(张数);
    for i in 0..张数 {
        let p = 6 + i * 16;
        let 宽 = 文[p];
        let 高 = 文[p + 1];
        let 调色板数 = 文[p + 2];
        let 平面数 = u16::from_le_bytes([文[p + 4], 文[p + 5]]);
        let 位深 = u16::from_le_bytes([文[p + 6], 文[p + 7]]);
        let 长 = u32::from_le_bytes([文[p + 8], 文[p + 9], 文[p + 10], 文[p + 11]]) as usize;
        let 起 = u32::from_le_bytes([文[p + 12], 文[p + 13], 文[p + 14], 文[p + 15]]) as usize;
        let 末 = 起
            .checked_add(长)
            .ok_or_else(|| format!("第 {i} 张图的偏移溢出了"))?;
        if 末 > 文.len() {
            return Err(format!("第 {i} 张图的数据越界（{起}+{长} > {})", 文.len()));
        }
        出.push(条目 {
            宽,
            高,
            调色板数,
            平面数: if 平面数 == 0 { 1 } else { 平面数 },
            位深,
            数据: 文[起..末].to_vec(),
        });
    }
    Ok(出)
}

/// 把若干条目拼成 `RT_GROUP_ICON` 的内容（`GRPICONDIR` + `GRPICONDIRENTRY[]`）。
///
/// ⚠️ 与 `.ico` 的 `ICONDIRENTRY` **字段顺序不同**：
/// `.ico` 是「平面数、位深、长度、偏移」；组资源是「长度、平面数、位深、**资源 id**」
/// —— 第四条从「文件偏移」换成「这是第几个 `RT_ICON`」。这两个结构长得像但不一样，
/// 抄错一个字段 Windows 就会画错图标（或者干脆不画）。
fn 造图标组(条目们: &[条目], 起始id: usize) -> Vec<u8> {
    let n = 条目们.len();
    let mut 出 = Vec::with_capacity(6 + n * 14);
    出.extend_from_slice(&0u16.to_le_bytes()); // reserved
    出.extend_from_slice(&1u16.to_le_bytes()); // type = 1（图标）
    出.extend_from_slice(&(n as u16).to_le_bytes());
    for (i, e) in 条目们.iter().enumerate() {
        出.push(e.宽);
        出.push(e.高);
        出.push(e.调色板数);
        出.push(0); // reserved
        出.extend_from_slice(&e.平面数.to_le_bytes());
        出.extend_from_slice(&e.位深.to_le_bytes());
        出.extend_from_slice(&(e.数据.len() as u32).to_le_bytes());
        出.extend_from_slice(&((起始id + i) as u16).to_le_bytes()); // ← 资源 id，不是偏移
    }
    出
}

// ---------------------------------------------------------------------------
// kernel32 的三个 API（手写声明 —— 见文件头「为什么不用 windows-sys」）
// ---------------------------------------------------------------------------

#[cfg(windows)]
mod win {
    use std::ffi::c_void;

    pub const RT_ICON: usize = 3;
    pub const RT_GROUP_ICON: usize = 14;
    /// 语言 id：0 表示「中立」（不绑某一种语言）—— 这样任何系统都能读到。
    pub const 中立语言: u16 = 0;

    /// `MAKEINTRESOURCE(id)`：把整数当指针传。**不是**那个整数的地址。
    pub fn 名(id: usize) -> *const u16 {
        id as *const u16
    }

    #[link(name = "kernel32")]
    extern "system" {
        pub fn BeginUpdateResourceW(p: *const u16, 删旧的: i32) -> *mut c_void;
        pub fn UpdateResourceW(
            h: *mut c_void,
            类型: *const u16,
            名: *const u16,
            语言: u16,
            数据: *const c_void,
            字节: u32,
        ) -> i32;
        pub fn EndUpdateResourceW(h: *mut c_void, 丢弃: i32) -> i32;
    }
}

/// 把 `.ico` 塞进 `exe 路径` 的资源段（**调用方保证这是副本**）。
///
/// 返回图标里有几张图（给调用方打个数）。
#[cfg(windows)]
pub fn 塞图标(exe路径: &str, ico: &[u8]) -> Result<usize, String> {
    let 条目们 = 拆ico(ico)?;

    // UTF-16 + NUL（Windows 的 W 系列 API 要）
    let 宽路径: Vec<u16> = exe路径.encode_utf16().chain(std::iter::once(0)).collect();

    unsafe {
        // ⚠️ `false` = **保留**已有资源（不是清空）。清空会把 exe 的清单/版本信息也删掉。
        let h = win::BeginUpdateResourceW(宽路径.as_ptr(), 0);
        if h.is_null() {
            return Err(format!("打不开「{exe路径}」来改资源（可能被占用或没有写权限）"));
        }
        // 从 1 开始编号（0 是「没有」的意思，别用）
        let 起始 = 1usize;
        let mut 写坏的 = None;
        for (i, e) in 条目们.iter().enumerate() {
            let ok = win::UpdateResourceW(
                h,
                win::名(win::RT_ICON),
                win::名(起始 + i),
                win::中立语言,
                e.数据.as_ptr() as *const c_void,
                e.数据.len() as u32,
            );
            if ok == 0 {
                写坏的 = Some(format!("写第 {i} 张图失败"));
                break;
            }
        }
        if 写坏的.is_none() {
            // 组资源的 id 用**最小的那个图标 id**（Windows 取「第一个图标组」，
            // 而资源排序是按 id 数值 —— 所以组用 1、图从 1 开始，正好对上）
            let 组 = 造图标组(&条目们, 起始);
            let ok = win::UpdateResourceW(
                h,
                win::名(win::RT_GROUP_ICON),
                win::名(起始),
                win::中立语言,
                组.as_ptr() as *const c_void,
                组.len() as u32,
            );
            if ok == 0 {
                写坏的 = Some("写图标组失败".to_string());
            }
        }

        match 写坏的 {
            Some(错) => {
                // ⚠️ **丢弃**（`1`）：出错了就什么都别提交，原文件保持不动。
                win::EndUpdateResourceW(h, 1);
                Err(错)
            }
            None => {
                if win::EndUpdateResourceW(h, 0) == 0 {
                    return Err("提交资源更新失败（exe 可能只读）".to_string());
                }
                Ok(条目们.len())
            }
        }
    }
}

#[cfg(not(windows))]
pub fn 塞图标(_exe路径: &str, _ico: &[u8]) -> Result<usize, String> {
    Err("图标目前只在 Windows 上做（ELF 的图标由 .desktop 文件指定，\
Mach-O 的由 Info.plist 指定 —— 各有各的做法）".to_string())
}

/// 判据用：读一个 exe 里有没有图标组（`RT_GROUP_ICON`）。
///
/// 不引 `pelite` 之类的 crate —— 只做「找 `.rsrc` 段 + 看资源目录里有没有
/// 类型 14」这一件事，够用就行。
#[cfg(windows)]
pub fn 有图标组(exe路径: &str) -> bool {
    let Ok(文) = std::fs::read(exe路径) else {
        return false;
    };
    if 文.len() < 0x40 {
        return false;
    }
    // PE 头：e_lfanew 在 0x3C
    let e_lfanew = u32::from_le_bytes([文[0x3C], 文[0x3D], 文[0x3E], 文[0x3F]]) as usize;
    if e_lfanew + 0x18 > 文.len() || &文[e_lfanew..e_lfanew + 4] != b"PE\0\0" {
        return false;
    }
    // 可选头里找「资源目录」的 RVA —— 数据目录第 2 项（索引 2），偏移随 PE32/PE32+ 变
    let 可选头 = e_lfanew + 0x18;
    let 魔数 = u16::from_le_bytes([文[可选头], 文[可选头 + 1]]);
    let 目录起 = if 魔数 == 0x20b {
        可选头 + 112
    } else if 魔数 == 0x10b {
        可选头 + 96
    } else {
        return false;
    };
    if 目录起 + 16 * 3 > 文.len() {
        return false;
    }
    let 资源rva = u32::from_le_bytes([
        文[目录起 + 16 * 2],
        文[目录起 + 16 * 2 + 1],
        文[目录起 + 16 * 2 + 2],
        文[目录起 + 16 * 2 + 3],
    ]) as usize;
    let 资源长 = u32::from_le_bytes([
        文[目录起 + 16 * 2 + 4],
        文[目录起 + 16 * 2 + 5],
        文[目录起 + 16 * 2 + 6],
        文[目录起 + 16 * 2 + 7],
    ]) as usize;
    if 资源rva == 0 || 资源长 == 0 {
        return false;
    }
    // RVA → 文件偏移：找包含它的段
    let 段数 = u16::from_le_bytes([文[e_lfanew + 6], 文[e_lfanew + 7]]) as usize;
    let 段表 = 可选头 + u16::from_le_bytes([文[e_lfanew + 0x14], 文[e_lfanew + 0x15]]) as usize;
    let mut 偏移 = None;
    for i in 0..段数 {
        let s = 段表 + i * 40;
        if s + 40 > 文.len() {
            break;
        }
        let 虚址 = u32::from_le_bytes([文[s + 12], 文[s + 13], 文[s + 14], 文[s + 15]]) as usize;
        let 原长 = u32::from_le_bytes([文[s + 8], 文[s + 9], 文[s + 10], 文[s + 11]]) as usize;
        let 原址 = u32::from_le_bytes([文[s + 20], 文[s + 21], 文[s + 22], 文[s + 23]]) as usize;
        if 资源rva >= 虚址 && 资源rva < 虚址 + 原长.max(1) {
            偏移 = Some(原址 + (资源rva - 虚址));
            break;
        }
    }
    let Some(基) = 偏移 else { return false };
    if 基 + 16 > 文.len() {
        return false;
    }
    // 资源目录：头 16 字节，然后按名字/类型查。第一层就是「类型」。
    let 名字段数 = u16::from_le_bytes([文[基 + 12], 文[基 + 13]]) as usize;
    let id段数 = u16::from_le_bytes([文[基 + 14], 文[基 + 15]]) as usize;
    let 项起 = 基 + 16;
    for i in 0..(名字段数 + id段数) {
        let p = 项起 + i * 8;
        if p + 8 > 文.len() {
            break;
        }
        let 名 = u32::from_le_bytes([文[p], 文[p + 1], 文[p + 2], 文[p + 3]]);
        // 高位为 0 表示「按 id」（低位为 1 表示「按名字」）
        if 名 & 0x8000_0000 == 0 && 名 as usize == win::RT_GROUP_ICON {
            return true;
        }
    }
    false
}

#[cfg(not(windows))]
pub fn 有图标组(_exe路径: &str) -> bool {
    false
}
