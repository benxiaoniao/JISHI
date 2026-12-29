//! **单文件应用**（M253）：把一个 `.jsh` 程序打进 `jishi.exe` 的副本里，
//! 双击就跑 —— 用户只拿到**一个 exe**，不需要装基石、也不需要旁边放脚本。
//!
//! ## 为什么要这个
//!
//! 把程序交给别人的最短路径不是「下载安装包 → 装 → 找入口 → 跑」，
//! 而是「给你一个 exe，双击」。这条路上每一步少一次，愿意用的人就多一倍。
//!
//! ## 载荷长什么样
//!
//! ```text
//! [ jishi.exe 的字节 ][ 字节码 JSON ][ 源码字节 ][ 索引 40 字节 ][ JISHIAPP ]
//!                                    ↑                           ↑
//!                              两个 u64 + 两个 u64            8 字节魔数
//! ```
//!
//! 索引（40 字节，小端）：
//!
//! ```text
//! 字节码偏移 u64 | 字节码长度 u64 | 源码偏移 u64 | 源码长度 u64
//! ```
//!
//! 最后 8 字节是魔数 `JISHIAPP` —— **从文件末尾倒着认**，不是「在文件里
//! 搜 `{` 或 `PK`」：用户程序里随便一段字符串都可能是那类字节，正着搜会搜错。
//! （这条经验来自 `packstub`，它踩过同样的坑。）
//!
//! ## 为什么**同时**存字节码和源码
//!
//! - **字节码**：启动直接喂 VM，不用解析（单文件应用的第一印象就是「点了多久出来」）。
//! - **源码**：`我的程序.exe --解包` 能把它拿出来。
//!
//! 只存字节码的话，用户一旦丢了源码就**永远拿不回来**（那是他的程序，不是我们的）。
//! 多存一份源码的代价是体积（通常几 KB），换的是「不会把人坑死」。
//!
//! ## 为什么不用 `packstub` 那套（zip 载荷）
//!
//! `packstub` 是**安装器**：它把 zip 解压到目录，装完就退出。
//! 单文件应用是**自执行**：解压没意义（跑完就没了），要的是「直接跑」。
//! 两者共用**同一个思路**（尾部索引），但载荷与动作完全不同。
//!
//! ## 边界（写清楚，别让人误会）
//!
//! - **只管一个入口文件**。`导入 别的 从 本地包` / `包.加载` 的依赖**不打包**：
//!   单文件应用里只该有一个程序。
//! - **不加密、不签名**：源码就在尾部，`--解包` 或随便一个十六进制编辑器都能看。
//!   真要保密是另一个话题（而且「打进 exe 就安全」本身是错觉）。

use std::fs;
use std::io::Write;

/// 尾部魔数（8 字节）。与文件头那段格式说明一致。
const 魔数: &[u8; 8] = b"JISHIAPP";
/// 索引长度：四个 u64（32）+ 魔数（8）。
const 尾部长: usize = 40;

/// M360：带 AOT 产物的尾部魔数（8 字节）。
/// 索引：字节码起/长、源码起/长、AOT 起/长（六个 u64 = 48）+ 魔数 8 = 56。
const 魔数2: &[u8; 8] = b"JISHIAP2";
const 尾部长2: usize = 56;

/// 解出来的单文件载荷（M360 起可选带 AOT 产物）。
struct 全载荷<'a> {
    字节码: &'a [u8],
    源码: &'a [u8],
    aot: Option<&'a [u8]>,
}

fn 拆全载荷(自身: &[u8]) -> Option<全载荷<'_>> {
    if 自身.len() >= 尾部长2 && &自身[自身.len() - 8..] == 魔数2 {
        let 尾 = &自身[自身.len() - 尾部长2..];
        let 读u64 = |at: usize| -> u64 {
            let mut b = [0u8; 8];
            b.copy_from_slice(&尾[at..at + 8]);
            u64::from_le_bytes(b)
        };
        let (码起, 码长) = (读u64(0) as usize, 读u64(8) as usize);
        let (源起, 源长) = (读u64(16) as usize, 读u64(24) as usize);
        let (a起, a长) = (读u64(32) as usize, 读u64(40) as usize);
        let 总 = 自身.len() - 尾部长2;
        if 码起.checked_add(码长)? > 总 || 源起.checked_add(源长)? > 总 {
            return None;
        }
        let aot = if a长 == 0 {
            None
        } else {
            if a起.checked_add(a长)? > 总 {
                return None;
            }
            Some(&自身[a起..a起 + a长])
        };
        return Some(全载荷 {
            字节码: &自身[码起..码起 + 码长],
            源码: &自身[源起..源起 + 源长],
            aot,
        });
    }
    if 自身.len() < 尾部长 {
        return None;
    }
    let 尾 = &自身[自身.len() - 尾部长..];
    if &尾[32..40] != 魔数 {
        return None;
    }
    let 读u64 = |at: usize| -> u64 {
        let mut b = [0u8; 8];
        b.copy_from_slice(&尾[at..at + 8]);
        u64::from_le_bytes(b)
    };
    let (码起, 码长) = (读u64(0) as usize, 读u64(8) as usize);
    let (源起, 源长) = (读u64(16) as usize, 读u64(24) as usize);
    let 总 = 自身.len() - 尾部长;
    if 码起.checked_add(码长)? > 总 || 源起.checked_add(源长)? > 总 {
        return None;
    }
    Some(全载荷 {
        字节码: &自身[码起..码起 + 码长],
        源码: &自身[源起..源起 + 源长],
        aot: None,
    })
}

/// 从一段字节里读出 `(字节码, 源码)`。不是单文件应用就 `None`。
///
/// ⚠️ 判据只认**文件最后 8 字节**是魔数 —— 不做「在文件里搜」。
pub fn 拆载荷(自身: &[u8]) -> Option<(&[u8], &[u8])> {
    拆全载荷(自身).map(|p| (p.字节码, p.源码))
}

/// 读**自己**尾部的载荷（M360 起附带可选 AOT 产物）。不是单文件应用就 `None`。
pub fn 读自载荷全() -> Option<(Vec<u8>, Vec<u8>, Option<Vec<u8>>)> {
    let 自己 = fs::read(std::env::current_exe().ok()?).ok()?;
    let p = 拆全载荷(&自己)?;
    Some((
        p.字节码.to_vec(),
        p.源码.to_vec(),
        p.aot.map(|x| x.to_vec()),
    ))
}

/// 读**自己**尾部的载荷。不是单文件应用就 `None`。
pub fn 读自载荷() -> Option<(Vec<u8>, Vec<u8>)> {
    读自载荷全().map(|(a, b, _)| (a, b))
}

/// 读**另一个文件**尾部的载荷（M337：`bin\jishi.exe "app\应用.exe"` —— 引擎把
/// 单文件应用当程序跑，D25）。
///
/// 先只读末尾 40 字节看魔数，再整份读 —— 普通脚本（`.jsh`）只需一次很便宜的
/// 尾部读，不会为了「看一眼是不是单文件应用」把大文件整份吞进内存。
pub fn 读文件载荷全(路径: &str) -> Option<(Vec<u8>, Vec<u8>, Option<Vec<u8>>)> {
    use std::io::{Read, Seek, SeekFrom};
    let mut f = fs::File::open(路径).ok()?;
    let 长 = f.metadata().ok()?.len() as usize;
    if 长 < 尾部长 {
        return None;
    }
    let mut 尾 = [0u8; 8];
    f.seek(SeekFrom::End(-8)).ok()?;
    f.read_exact(&mut 尾).ok()?;
    if &尾 != 魔数 && &尾 != 魔数2 {
        return None;
    }
    drop(f);
    let 全 = fs::read(路径).ok()?;
    let p = 拆全载荷(&全)?;
    Some((
        p.字节码.to_vec(),
        p.源码.to_vec(),
        p.aot.map(|x| x.to_vec()),
    ))
}

/// 读**另一个文件**尾部的载荷。不是单文件应用就 `None`。
pub fn 读文件载荷(路径: &str) -> Option<(Vec<u8>, Vec<u8>)> {
    读文件载荷全(路径).map(|(a, b, _)| (a, b))
}

/// 把 `(字节码, 源码)` 打进 `exe 字节` 的副本，返回新文件的字节。
///
/// 纯函数（不碰文件系统）—— 判据可以直接测它，不用真写 exe。
pub fn 装载荷(exe: &[u8], 字节码: &[u8], 源码: &[u8]) -> Vec<u8> {
    装载荷在(exe.len(), exe, 字节码, 源码)
}

/// 同 `装载荷`，但索引里的偏移从 **`基址`** 算起。
///
/// 🔴 需要这个是因为「**先写 exe，再 append 载荷**」（M254 的图标要改 PE，
/// 而改 PE 会把追加在后面的一切抹掉 ⇒ 图标必须先做）。
/// 那时 `exe` 参数是空的，但索引得按**文件真实长度**算 ——
/// 传 `exe.len()` 当基址就会得到「偏移 0」，读的时候读到的是 PE 头。
pub fn 装载荷在(基址: usize, exe: &[u8], 字节码: &[u8], 源码: &[u8]) -> Vec<u8> {
    装载荷全在(基址, exe, 字节码, 源码, None)
}

/// M360：带可选 AOT 产物的载荷。有 AOT 时用 `JISHIAP2` 六元组尾；否则保持旧格式。
pub fn 装载荷全在(
    基址: usize,
    exe: &[u8],
    字节码: &[u8],
    源码: &[u8],
    aot: Option<&[u8]>,
) -> Vec<u8> {
    let 加 = aot.map(|x| x.len()).unwrap_or(0);
    let mut 出 = Vec::with_capacity(exe.len() + 字节码.len() + 源码.len() + 加 + 尾部长2);
    出.extend_from_slice(exe);
    let 码起 = (基址 + 出.len()) as u64;
    出.extend_from_slice(字节码);
    let 码长 = 字节码.len() as u64;
    let 源起 = (基址 + 出.len()) as u64;
    出.extend_from_slice(源码);
    let 源长 = 源码.len() as u64;
    if let Some(abytes) = aot {
        let a起 = (基址 + 出.len()) as u64;
        出.extend_from_slice(abytes);
        let a长 = abytes.len() as u64;
        出.extend_from_slice(&码起.to_le_bytes());
        出.extend_from_slice(&码长.to_le_bytes());
        出.extend_from_slice(&源起.to_le_bytes());
        出.extend_from_slice(&源长.to_le_bytes());
        出.extend_from_slice(&a起.to_le_bytes());
        出.extend_from_slice(&a长.to_le_bytes());
        出.extend_from_slice(魔数2);
    } else {
        出.extend_from_slice(&码起.to_le_bytes());
        出.extend_from_slice(&码长.to_le_bytes());
        出.extend_from_slice(&源起.to_le_bytes());
        出.extend_from_slice(&源长.to_le_bytes());
        出.extend_from_slice(魔数);
    }
    出
}

/// M360：单文件打包时是否内嵌 AOT（可选 PGO 档案）。
pub struct AOT选项<'a> {
    pub 档案: Option<&'a str>,
}

/// 生成单文件应用：读 `入口.jsh` → 编译 → 打进 `jishi.exe` 的副本。
///
/// 返回写出去的路径。
pub fn 生成(入口: &str, 输出: &str, 越过: bool, 图标: Option<&str>) -> Result<String, String> {
    生成带AOT(入口, 输出, 越过, 图标, None)
}

/// M360：`生成` 的可选 AOT 版本 —— 打包时把本地源码编出的 `.jaot` 一起塞进载荷
/// （只从本地源码生成；运行时按「字节码 JSON 摘要」核对，不下载任何外部 native 码）。
pub fn 生成带AOT(
    入口: &str,
    输出: &str,
    越过: bool,
    图标: Option<&str>,
    aot: Option<AOT选项>,
) -> Result<String, String> {
    let 源码 = fs::read(入口).map_err(|e| format!("读不了「{入口}」：{e}"))?;
    let 源码文本 = String::from_utf8(源码.clone())
        .map_err(|_| format!("「{入口}」不是 UTF-8 文本（基石源码只认 UTF-8）"))?;

    // 编译（复用嵌入层那条路 —— 与 `jishi --check` 同一套步骤）
    let 字节码 = crate::编译到字节码(&源码文本, 入口)?;

    // M360：若要求内嵌 AOT —— 产物绑定到「字节码 JSON 字节的 sha256 + 长度」，
    // 运行时只有载荷字节码也能核对；档案仍按 JBC 摘要校验（与 CLI 同口径）。
    let 携带AOT: Option<Vec<u8>> = match &aot {
        None => None,
        Some(opt) => {
            if !crate::aot::支持() {
                return Err(
                    "不支持本平台：AOT 产物仅支持 x86-64 / AArch64（Linux/macOS）".to_string(),
                );
            }
            let 运行模块 =
                crate::解析字节码(&字节码).map_err(|e| format!("字节码加载失败：{e}"))?;
            let 键 = crate::feedback::模块键(入口);
            // 档案缺失 / 损坏 / 绑定不匹配 ⇒ 一行警告 + 退回基线 AOT（仍内嵌可用码）
            let 档 = match opt.档案 {
                None => None,
                Some(路径) => {
                    let 结果: Result<crate::feedback::档案, String> = (|| {
                        let 文本 = fs::read_to_string(路径)
                            .map_err(|e| format!("读不到档案「{路径}」（{e}）"))?;
                        let fm = crate::sandbox::compile_module(&源码文本, 入口).map_err(|e| {
                            crate::render_error_with(&e, 入口, &|n| {
                                源码文本
                                    .split('\n')
                                    .nth((n - 1).max(0) as usize)
                                    .map(|s| s.to_string())
                            })
                        })?;
                        let jbc = jishi_frontend::jbc::dump_jbc(&fm)
                            .map_err(|e| format!("JBC 生成失败：{e}"))?;
                        let 摘要 = crate::crypto::sha256(&jbc);
                        let 期望 = crate::feedback::档案键 {
                            字节码摘要: 摘要.clone(),
                            模块键: 键.clone(),
                            模块摘要: 摘要,
                        };
                        crate::feedback::读档案(&文本, &期望)
                    })();
                    match 结果 {
                        Ok(a) => Some(a),
                        Err(因) => {
                            eprintln!("档案不可用：{因}；已退回基线 AOT");
                            None
                        }
                    }
                }
            };
            let 嵌入摘要 = crate::crypto::sha256(字节码.as_bytes());
            let 字节 = crate::aot::编译产物(
                &运行模块,
                &键,
                &嵌入摘要,
                字节码.len(),
                档.as_ref(),
            )
            .map_err(|e| format!("AOT 编译失败：{e}"))?;
            Some(字节)
        }
    };

    // 自己的 exe 字节（复制一份，不是原地改自己）
    let 自身 = std::env::current_exe().map_err(|e| format!("找不到自己的路径：{e}"))?;
    // ⚠️ 如果**自己就是**一个单文件应用（二次打包），要先剥掉旧载荷 ——
    //    否则会越滚越大，而且旧程序的源码会留在里面。
    let 干净exe = {
        let 全 = fs::read(&自身).map_err(|e| format!("读不了自己的可执行文件：{e}"))?;
        match 拆载荷(&全) {
            Some(_) => {
                // 尾部索引的 40 字节之前、减去两个字载长，就是原始 exe
                let 尾 = &全[全.len() - 尾部长..];
                let 码起 = u64::from_le_bytes(尾[0..8].try_into().unwrap()) as usize;
                (&全[..码起]).to_vec()
            }
            None => 全,
        }
    };

    // 🔴 **顺序：先落盘 exe 副本 → 塞图标 → 再追加载荷**。
    //
    // 第一版是「装载荷 → 写文件 → 塞图标」，结果 `UpdateResource` **重写了整个 PE**，
    // 尾部那 40 字节索引和载荷全没了 ⇒ 打出来的 exe 不进内置程序、直接进 REPL。
    // （症状很隐蔽：`--图标` 那步报成功，跑起来却是 REPL。）
    //
    // 图标改的是 **PE 的 exe 部分**，载荷是追加在**后面的** —— 所以图标必须先做。
    if std::path::Path::new(输出).exists() && !越过 {
        return Err(format!("「{输出}」已存在（要覆盖加 `--覆盖`）"));
    }
    {
        let mut f = fs::File::create(输出).map_err(|e| format!("写不了「{输出}」：{e}"))?;
        f.write_all(&干净exe).map_err(|e| format!("写「{输出}」失败：{e}"))?;
    }

    if let Some(路径) = 图标 {
        let ico = fs::read(路径).map_err(|e| format!("读不了图标「{路径}」：{e}"))?;
        crate::icon::塞图标(输出, &ico).map_err(|e| {
            format!(
                "程序已经写到「{输出}」，但**塞图标失败**：{e}\n\
（不是致命错误：exe 能跑，只是没有图标。检查 .ico 是否有效、exe 是否被别的程序占着。）"
            )
        })?;
    }

    // 追加载荷（索引 40 字节 + 魔数）
    // ⚠️ 基址 = **当前文件的真实长度**（图标可能改过它），不是 `干净exe.len()`
    let 基址 = fs::metadata(输出)
        .map(|m| m.len() as usize)
        .map_err(|e| format!("读不了「{输出}」的大小：{e}"))?;
    let 尾 = 装载荷全在(基址, &[], 字节码.as_bytes(), &源码, 携带AOT.as_deref());
    {
        use std::io::Write as _;
        let mut f = fs::OpenOptions::new()
            .append(true)
            .open(输出)
            .map_err(|e| format!("打开「{输出}」追加失败：{e}"))?;
        f.write_all(&尾).map_err(|e| format!("追加载荷失败：{e}"))?;
    }

    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        let 位 = fs::metadata(&自身)
            .map(|m| m.permissions().mode())
            .unwrap_or(0o755);
        fs::set_permissions(输出, fs::Permissions::from_mode(位))
            .map_err(|e| format!("设可执行位失败（{输出}）：{e}"))?;
    }
    Ok(输出.to_string())
}

/// `--查看`：只打印载荷的**元信息**，不跑程序（M254）。
///
/// 用户拿到一个 exe，想知道「这是谁给我的、多大、什么时候打的」——
/// 现在能给前三样。**时间戳**没存（要加就得改格式，而格式一变旧 exe 就认不出来；
/// 这一版不做，写在这里免得下次以为忘了）。
pub fn 查看() -> Result<String, String> {
    let (字节码, 源码, aot) = 读自载荷全()
        .ok_or_else(|| "这个可执行文件不是基石的单文件应用（尾部没有魔数）".to_string())?;
    let mut 出 = String::new();
    出.push_str("这是一个基石单文件应用\n");
    出.push_str(&format!("  引擎版本：{}\n", jishi_ffi_version()));
    出.push_str(&format!("  字节码：{} 字节\n", 字节码.len()));
    出.push_str(&format!("  源码：{} 字节（{}\u{884c}）\n", 源码.len(), 行数(&源码)));
    match &aot {
        Some(b) => 出.push_str(&format!("  AOT 产物：{} 字节（内嵌）\n", b.len())),
        None => 出.push_str("  AOT 产物：无\n"),
    }
    // 源码的第一个非空行 —— 往往是个注释，能认出来是谁的程序
    let 首行 = String::from_utf8_lossy(&源码)
        .lines()
        .find(|l| !l.trim().is_empty())
        .unwrap_or("")
        .to_string();
    if !首行.is_empty() {
        出.push_str(&format!("  第一行：{}\n", 首行));
    }
    Ok(出)
}

/// **语言版本**。
///
/// 🔴 **别用 `env!("CARGO_PKG_VERSION")`** —— 那是 `rust/Cargo.toml` 里
/// **crate 自己**的版本（0.1.0），不是语言版本（0.3.8）。
/// 第一版就这么错了， 打出来是「引擎版本：0.1.0」。
fn jishi_ffi_version() -> &'static str {
    crate::langdata::LANG_VERSION
}

fn 行数(b: &[u8]) -> usize {
    if b.is_empty() {
        return 0;
    }
    b.iter().filter(|c| **c == b'\n').count() + if b.ends_with(b"\n") { 0 } else { 1 }
}

/// `--解包`：把单文件应用里的源码写到磁盘（或打到 stdout）。
pub fn 解包(目标: Option<&str>) -> Result<String, String> {
    let (_, 源码) = 读自载荷()
        .ok_or_else(|| "这个可执行文件不是基石的单文件应用（尾部没有魔数）".to_string())?;
    let 文本 = String::from_utf8(源码).map_err(|_| "载荷里的源码不是 UTF-8".to_string())?;
    match 目标 {
        Some(p) => {
            fs::write(p, 文本.as_bytes()).map_err(|e| format!("写不了「{p}」：{e}"))?;
            Ok(format!("源码已写到「{p}」"))
        }
        None => {
            print!("{文本}");
            Ok(String::new())
        }
    }
}
