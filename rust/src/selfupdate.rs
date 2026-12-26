//! 语言本体的**升级**与**卸载**（M110）。
//!
//! > 先分清两个「安装 / 卸载」：
//! > * **语言本体** = 解释器自己（装在 `~/.jishi`，或 Windows 的 Inno 目录）—— 模块管这个。
//! > * **包** = `.jishi/packages/` 里的东西 —— 那是 `packages.rs` 的 `安装` / `卸载 <包>`。
//!
//! ## 一条命令升级：**不另写一套安装逻辑**
//!
//! 升级 = 「取版本清单 → 挑本平台的资产 → 下载 → **校验 SHA256** → 用这个平台
//! **本来就有**的安装方式重装一遍」：
//!
//! | 平台 / 形态 | 怎么升 |
//! |---|---|
//! | Linux / macOS（便携） | 解 tar.gz → 跑包里的 `install.sh`（它本来就是幂等的） |
//! | Windows（便携，zip） | 解 zip → 换掉 `bin/` 与 `share/`（带备份 / 回滚） |
//! | Windows 安装程序版 | 静默跑 `setup.exe`（**参数按安装器自己认的那套**，见下） |
//!
//! 🔴 **参数不是一套**（M283 踩的，0.3.10 发出去以后用户第一次从 Inno 版升级就炸了）：
//!
//! | 安装器 | 静默 | 指定目录 |
//! |---|---|---|
//! | **自研**（`jishi 打包 --目标 安装包`，0.3.4 起正式发版用的就是它） | `--静默`（也认 `/S`） | `--目标 <目录>` |
//! | **Inno 向导版**（老版本） | `/VERYSILENT` | `/DIR="<目录>"` |
//!
//! 认错会得到「不认识这个参数 `/VERYSILENT`」+ 退出码 2 —— 而那正是**升级命令
//! 自己在传的**。判法是看 setup.exe 尾部有没有 `JISHIPK1` 魔数（自研安装器
//! 在自己末尾追加了载荷索引，`packstub::找载荷` 就靠它认自己）。
//!
//! 好处：安装逻辑只有一处（`install.sh` / 自研安装器），升级只是「取包 + 校验 + 调它」。
//!
//! ## 版本清单
//!
//! 站点与 GitHub Release 各有一份 `jishi-release.json`（同一份字节，由
//! `tools/build_version_manifest.py` 生成）。
//!
//! ⚠️ 清单里**只写文件名**（不写绝对地址）—— 下载时按「镜像前缀 + 文件名」拼，
//! 于是同一份清单能同时服务自建站与 GitHub，多镜像回退也不必改清单。
//!
//! ## 环境变量（自动化与测试用）
//!
//! * `JISHI_HOME` —— 安装目录（默认 `~/.jishi`；Inno 版是 `%LOCALAPPDATA%\Programs\jishi`）
//! * `JISHI_RELEASE_INDEX` —— 版本清单地址（给了就**只用**它）
//! * `JISHI_NO_PATH` —— 传给 `install.sh` / `install.ps1`，让它们别动 PATH

use std::fs;
use std::io::{BufRead, IsTerminal, Write};
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};

use crate::json::Json;

// ---------------------------------------------------------------------------
// 常量
// ---------------------------------------------------------------------------

pub const RELEASE_FORMAT: &str = "jishi-release-index";
pub const RELEASE_VERSION: i64 = 1;

/// 版本清单的默认来源，**按顺序尝试**（自建源优先、GitHub 兜底）。
///
/// GitHub 那条走 `releases/latest/download/` —— 它**永远指向最新那一版**，
/// 所以清单地址本身不必随版本改。
///
/// 🔴 **文件名必须是纯 ASCII**：GitHub 会把**非 ASCII 的资产名改写成 `default.json`**
/// （2026-10-14 发布 v0.2.3 时踩到 —— `softprops/action-gh-release` 的源码里就写着
/// 「GitHub can rewrite uploaded asset names」，它把原名塞回 `label`）。
/// 以前叫 `版本.json` ⇒ 「GitHub 兜底」那条永远 404。现改 `jishi-release.json`。
pub const DEFAULT_RELEASE_INDEX_URLS: [&str; 3] = [
    // ① CNB 镜像（国内，2026-11-16 用户建；GitHub 那套 release 会同步过去）。
    //    资产地址由「清单自己的目录」推出来 = `…/-/releases/latest/download/<文件>`，
    //    实测可用（302 → asset.cnb.cool）。
    //    🔴 **排第一**（用户 2026-11-16 定）：官网那台服务器的**流量要省着用**
    //    —— 大多数升级请求从这里就满足了，官网只当兜底。
    CNB_RELEASE_INDEX,
    // ② GitHub：与我们发布流程同源，但国内不稳。
    "https://github.com/benxiaoniao/JISHI/releases/latest/download/jishi-release.json",
    // ③ 官网：最后兜底（流量有限，能不碰就不碰）。
    "https://xn--3jsy75e.cn/download/jishi-release.json",
];

/// CNB 镜像的清单地址（也是 `--源 cnb` 的简写目标）。
pub const CNB_RELEASE_INDEX: &str =
    "https://cnb.cool/xumijiandeshanshuo/JISHI/-/releases/latest/download/jishi-release.json";

/// `--源` 的短名 → 清单地址。用户记不住长 URL，`--源 cnb` 就该够。
pub fn 命名源(名: &str) -> Option<&'static str> {
    match 名 {
        "cnb" | "CNB" => Some(CNB_RELEASE_INDEX),
        "github" | "GitHub" | "gh" => Some(
            "https://github.com/benxiaoniao/JISHI/releases/latest/download/jishi-release.json"),
        "官网" | "站点" | "site" => Some("https://xn--3jsy75e.cn/download/jishi-release.json"),
        _ => None,
    }
}

/// 覆盖默认清单来源的环境变量名。
pub const RELEASE_INDEX_ENV_VAR: &str = "JISHI_RELEASE_INDEX";

/// 自建站的发行包镜像前缀（清单里的 `文件` 拼在它后面）。
pub const MIRROR_PREFIX: &str = "https://xn--3jsy75e.cn/download/";

/// GitHub Release 的资产地址前缀（拼 `v<版本>/<文件>`）。
pub const GITHUB_RELEASE_BASE: &str =
    "https://github.com/benxiaoniao/JISHI/releases/download";

const TIMEOUT: f64 = 60.0;

fn to_text(v: &Json) -> String {
    match v {
        Json::Str(s) => s.clone(),
        Json::Int(i) => i.to_string(),
        Json::Float(f) => {
            if f.fract() == 0.0 {
                format!("{f:.1}")
            } else {
                f.to_string()
            }
        }
        Json::Bool(b) => if *b { "真".into() } else { "假".into() },
        Json::Null => "空".into(),
        other => format!("{other:?}"),
    }
}

// ---------------------------------------------------------------------------
// 形态识别
// ---------------------------------------------------------------------------

/// 语言本体是怎么装的 —— 决定「怎么升 / 怎么卸」。
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum 形态 {
    /// Windows 的 Inno Setup 安装（目录里有 `unins000.exe`）。
    安装程序版 { 目录: PathBuf, 卸载器: PathBuf },
    /// 便携版 / POSIX：装在一个普通目录里（`bin/` + `share/` + 安装脚本）。
    便携 { 目录: PathBuf },
}

impl 形态 {
    pub fn 目录(&self) -> &Path {
        match self {
            形态::安装程序版 { 目录, .. } => 目录,
            形态::便携 { 目录 } => 目录,
        }
    }

    pub fn 名字(&self) -> &'static str {
        match self {
            形态::安装程序版 { 卸载器, .. } => {
                // **M283**：两代卸载器
                if 卸载器
                    .file_name()
                    .map(|n| n.eq_ignore_ascii_case("uninstall.exe"))
                    .unwrap_or(false)
                {
                    "Windows 安装程序版（自研安装器）"
                } else {
                    "Windows 安装程序版（Inno Setup）"
                }
            }
            形态::便携 { .. } => "便携版 / POSIX 版（解压安装）",
        }
    }
}

fn home_dir() -> PathBuf {
    for key in ["USERPROFILE", "HOME"] {
        if let Ok(v) = std::env::var(key) {
            if !v.trim().is_empty() {
                return PathBuf::from(v);
            }
        }
    }
    PathBuf::from(".")
}

/// 猜「语言本体装在哪」。
///
/// 顺序（前一条命中就返回）：
/// 1. `JISHI_HOME`（明确指定；自动化与「多版本并存」时用）
/// 2. 正在跑的这个可执行文件在 `<home>/bin/` 下 ⇒ home —— **这条最准**：
///    三种形态（Inno / 便携 / POSIX）都符合这个布局
/// 3. Windows Inno 的默认位置 `%LOCALAPPDATA%\Programs\jishi`（**有卸载器才算**）
/// 4. `~/.jishi`
///
/// ⚠️ 开发机上 `rust/target/release/jishi-rs.exe` 的父目录叫 `release` 不叫 `bin`，
/// 所以第 2 条不会把源码树误当安装目录 —— 这正是「按布局认」比「按名字认」稳的地方。
fn 猜安装目录() -> PathBuf {
    if let Ok(v) = std::env::var("JISHI_HOME") {
        if !v.trim().is_empty() {
            return PathBuf::from(v.trim());
        }
    }
    if let Ok(exe) = std::env::current_exe() {
        if let Some(bin) = exe.parent() {
            if bin.file_name().map(|n| n == "bin").unwrap_or(false) {
                if let Some(home) = bin.parent() {
                    return home.to_path_buf();
                }
            }
        }
    }
    if cfg!(windows) {
        if let Ok(local) = std::env::var("LOCALAPPDATA") {
            let p = PathBuf::from(local).join("Programs").join("jishi");
            // **M283**：自研安装器写的是 `uninstall.exe`
            if p.join("uninstall.exe").is_file() || p.join("unins000.exe").is_file() {
                return p;
            }
        }
    }
    home_dir().join(".jishi")
}

/// 识别安装形态。
///
/// 🔴 **M283**：卸载器有**两代**，都算「安装程序版」——
///
/// | 卸载器 | 谁写的 |
/// |---|---|
/// | `uninstall.exe` | **自研安装器**（`jishi 打包 --目标 安装包`，0.3.4 起正式发版） |
/// | `unins000.exe` | Inno 向导版（老版本） |
///
/// 只认后者的话，用自研安装器装出来的 0.3.10 会被当成「便携版」——
/// 于是 `jishi 升级` 去解 zip 就地替换、`jishi 卸载` 去找不存在的 `uninstall.sh`。
/// 自研的排前面：从 Inno 版升级过来时**两个都在**，得认对的那一个。
pub fn 安装形态() -> 形态 {
    let 目录 = 猜安装目录();
    for 名 in ["uninstall.exe", "unins000.exe"] {
        let 卸载器 = 目录.join(名);
        if 卸载器.is_file() {
            return 形态::安装程序版 { 目录, 卸载器 };
        }
    }
    形态::便携 { 目录 }
}

/// 本机现在是哪一版：先看安装目录里的 `VERSION`（`install.sh` / 升级时会写），
/// 没有就退回落**正在跑的这个二进制自己的版本**（Inno 版就是这种情况）。
pub fn 本机版本(形态: &形态) -> String {
    if let Ok(s) = fs::read_to_string(形态.目录().join("VERSION")) {
        let t = s.trim();
        if !t.is_empty() {
            return t.to_string();
        }
    }
    crate::langdata::LANG_VERSION.to_string()
}

/// 本平台的清单键。
///
/// ⚠️ 只认这三种 —— 发行流水线就产这三种（`.github/workflows/release.yml` 的 matrix）。
/// 别的平台（Intel macOS、arm64 Linux）暂时没有发行包，如实报「没有你的平台」。
pub fn 平台键() -> &'static str {
    if cfg!(windows) {
        "windows-x64"
    } else if cfg!(target_os = "macos") {
        "macos-arm64"
    } else {
        "linux-x64"
    }
}

// ---------------------------------------------------------------------------
// 版本清单
// ---------------------------------------------------------------------------

/// 一个可下载的资产（清单里的一条）。
#[derive(Debug, Clone)]
pub struct 资产 {
    pub 文件: String,
    pub 校验和: String,
    pub 大小: i64,
}

fn 取资产(v: &Json) -> Option<资产> {
    let 文件 = v.get("文件")?.as_str()?.trim().to_string();
    if 文件.is_empty() {
        return None;
    }
    Some(资产 {
        文件,
        校验和: v.get("校验和").map(to_text).unwrap_or_default().trim().to_string(),
        大小: match v.get("大小") {
            Some(Json::Int(i)) => *i as i64,
            _ => -1,
        },
    })
}

/// 某平台的可下载物：`包` 必有，`安装程序`（Windows）可选。
#[derive(Debug, Clone)]
pub struct 平台资产 {
    pub 包: 资产,
    pub 安装程序: Option<资产>,
}

fn 平台节点<'a>(清单: &'a Json, 版本: &str, 平台: &str) -> Option<&'a Json> {
    清单.get("版本")?.get(版本)?.get("平台")?.get(平台)
}

/// 从清单里挑出「某版本 × 某平台」的资产。
pub fn 挑资产(清单: &Json, 版本: &str, 平台: &str) -> Result<平台资产, String> {
    let node = 平台节点(清单, 版本, 平台)
        .ok_or_else(|| format!("版本清单里没有「{版本} / {平台}」的发行包"))?;
    let 包 = 取资产(node.get("包").unwrap_or(&Json::Null))
        .ok_or_else(|| format!("版本清单里「{版本} / {平台}」的「包」字段不完整"))?;
    Ok(平台资产 {
        包,
        安装程序: node.get("安装程序").and_then(取资产),
    })
}

/// 校验清单的格式标记与版本号（与包索引同一个套路：**格式不对就不认**）。
pub fn parse_manifest(text: &str) -> Result<Json, String> {
    let body = crate::json::parse(text).map_err(|e| format!("版本清单不是合法 JSON：{e}"))?;
    let 格式 = body.get("格式").map(to_text).unwrap_or_default();
    if 格式 != RELEASE_FORMAT {
        return Err(format!(
            "不是基石的版本清单（格式标记应为「{RELEASE_FORMAT}」，看到「{格式}」）"));
    }
    match body.get("格式版本") {
        None => return Err("版本清单里缺少「格式版本」".to_string()),
        Some(Json::Int(v)) if *v == RELEASE_VERSION as i128 => {}
        Some(v) => {
            return Err(format!(
                "版本清单的格式版本 {} 与当前支持的 {RELEASE_VERSION} 不兼容",
                to_text(v)));
        }
    }
    match body.get("最新") {
        None => Err("版本清单里缺少「最新」".to_string()),
        _ => Ok(body),
    }
}

fn 清单来源() -> Vec<String> {
    if let Ok(v) = std::env::var(RELEASE_INDEX_ENV_VAR) {
        let t = v.trim();
        if !t.is_empty() {
            return vec![t.to_string()];
        }
    }
    // 🔴 **给 http(s) 清单地址带一个时间戳**（2026-10-17 实测踩到）：
    //    `/download/jishi-release.json` 文件名固定、内容每版都变，而站点给的是
    //    30 天缓存 ⇒ 发了 0.2.4，`jishi 升级` 读到的还是 CDN 里 0.2.3 的那份，
    //    于是**永远认为「已是最新」**。
    //    客户端带个 query 就必然打到源站 —— 不依赖 CDN 有没有被刷新，
    //    也不依赖运维记不记得刷。清单只有 1 KB，缓存收益本来就可忽略。
    //    ⚠️ **只给 http(s) 加**：`file://` 离线镜像带 query 会找不到本地文件。
    let 戳 = std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .map(|d| d.as_secs())
        .unwrap_or(0);
    DEFAULT_RELEASE_INDEX_URLS
        .iter()
        .map(|s| {
            if s.starts_with("http://") || s.starts_with("https://") {
                let 分隔 = if s.contains('?') { '&' } else { '?' };
                format!("{s}{分隔}t={戳}")
            } else {
                s.to_string()
            }
        })
        .collect()
}

// ---------------------------------------------------------------------------
// 下载
// ---------------------------------------------------------------------------

/// 临时目录 + **退出时自动清理**的守卫（出错也不留垃圾）。
struct 临时区(PathBuf);

impl 临时区 {
    fn 新(前缀: &str) -> Self {
        let 唯一 = format!(
            "jishi-{}-{}-{前缀}",
            std::process::id(),
            std::time::SystemTime::now()
                .duration_since(std::time::UNIX_EPOCH)
                .map(|d| d.as_nanos())
                .unwrap_or(0));
        let p = std::env::temp_dir().join(唯一);
        let _ = fs::create_dir_all(&p);
        临时区(p)
    }
    fn 路径(&self) -> &Path {
        &self.0
    }
}

impl Drop for 临时区 {
    fn drop(&mut self) {
        let _ = fs::remove_dir_all(&self.0);
    }
}

/// 该资产的所有可试地址，**按顺序**：
///
/// 1. **清单自己的目录** —— 离线镜像 / 自建镜像 / `jishi 升级 --源 <地址>` 都靠它
///    （`file:///tmp/镜像/jishi-release.json` ⇒ 资产从 `/tmp/镜像/` 取）
/// 2. 自建站 `https://基石.cn/download/`
/// 3. GitHub Release 兜底
///
/// 清单里只写文件名，地址在这里拼 —— 同一份清单能同时服务三个来源。
fn 资产地址们(清单来源: &str, 版本: &str, 文件: &str) -> Vec<String> {
    let 名 = crate::packages::encode_url(文件);
    let mut 出 = Vec::new();
    if let Some((基, _)) = 清单来源.rsplit_once('/') {
        if !基.is_empty() {
            出.push(format!("{基}/{名}"));
        }
    }
    出.push(format!("{MIRROR_PREFIX}{名}"));
    出.push(format!(
        "{GITHUB_RELEASE_BASE}/v{}/{}",
        crate::packages::encode_url(版本),
        crate::packages::encode_url(文件)));
    出
}

/// 按镜像顺序下载一个资产到 `目标`，**过 SHA256 校验**才算数。
///
/// 对不上就**不装**（删掉临时文件并报错）—— 「换个地方下」不等于
/// 「下到另一个东西」，这是那道闸门（与 `tools/fetch_release_mirror.py` 同一纪律）。
fn 下载并校验(版本: &str, 资产: &资产, 目标: &Path, 地址们: &[String]) -> Result<(), String> {
    let _ = 版本;
    let mut 失败: Vec<String> = Vec::new();
    for url in 地址们 {
        let bytes = match crate::packages::fetch(url, TIMEOUT) {
            Ok(b) => b,
            Err(e) => {
                失败.push(format!("{url}（{e}）"));
                continue;
            }
        };
        fs::write(目标, &bytes).map_err(|e| format!("写临时文件失败：{e}"))?;
        if !资产.校验和.is_empty() {
            let want = 资产.校验和
                .strip_prefix("sha256:")
                .unwrap_or(&资产.校验和)
                .to_lowercase();
            let got = crate::packages::sha256_file(&目标.to_string_lossy())?;
            if got != want {
                let _ = fs::remove_file(目标);
                let w: String = want.chars().take(16).collect();
                let g: String = got.chars().take(16).collect();
                return Err(format!(
                    "「{}」的 SHA256 对不上（清单写 {w}…，实际 {g}…）—— \
                     文件可能被改动过，已放弃安装",
                    资产.文件));
            }
        }
        if 资产.大小 >= 0 && bytes.len() as i64 != 资产.大小 && 资产.校验和.is_empty() {
            // 没给哈希时才拿大小当唯一凭据（有哈希就以哈希为准）
            let _ = fs::remove_file(目标);
            return Err(format!(
                "「{}」的大小对不上（清单写 {}，实际 {}）",
                资产.文件,
                资产.大小,
                bytes.len()));
        }
        println!("    ✓ 已下载并校验：{}", 资产.文件);
        return Ok(());
    }
    Err(format!(
        "所有镜像都下载不到「{}」：\n  {}",
        资产.文件,
        失败.join("\n  ")))
}

// ---------------------------------------------------------------------------
// 解包（zip 走 zip.rs，tar.gz 走 gunzip + 手写 tar）
// ---------------------------------------------------------------------------

/// 极简 tar 解析：只认 **普通文件 / 目录 / GNU 长名（`././@LongLink`）**。
///
/// ⚠️ 发行 tar.gz 是 Python 的 `tarfile` 打的（`tools/build_release.py`），
/// 用的是标准 ustar 头 —— 这里够用。遇到不认识的头就**跳过**，
/// 遇到头本身不合法就**明确报错**（宁可当场停，也别半解半不解地装出个坏安装）。
fn 解tar(data: &[u8]) -> Result<Vec<(String, Vec<u8>)>, String> {
    let mut 出: Vec<(String, Vec<u8>)> = Vec::new();
    let mut i = 0usize;
    let mut 挂起长名: Option<String> = None;
    while i + 512 <= data.len() {
        let 头 = &data[i..i + 512];
        if 头.iter().all(|b| *b == 0) {
            break; // 全零块 = 档案结束
        }
        let str_at = |off: usize, len: usize| -> String {
            let s = &头[off..off + len];
            let end = s.iter().position(|b| *b == 0).unwrap_or(len);
            String::from_utf8_lossy(&s[..end]).to_string()
        };
        let 名 = str_at(0, 100);
        let size_s = str_at(124, 12);
        let typeflag = 头[156];
        let size: usize = {
            let t = size_s.trim().trim_end_matches('\0').trim();
            if t.is_empty() {
                0
            } else {
                usize::from_str_radix(t, 8)
                    .map_err(|_| format!("tar 条目大小不是八进制：「{t}」"))?
            }
        };
        i += 512;
        let 内容 = &data[i..(i + size).min(data.len())];
        i += (size + 511) / 512 * 512;

        if typeflag == b'L' {
            let end = 内容.iter().position(|b| *b == 0).unwrap_or(内容.len());
            挂起长名 = Some(
                String::from_utf8_lossy(&内容[..end]).trim_end_matches('\0').to_string());
            continue;
        }
        let 名 = 挂起长名.take().unwrap_or(名);
        match typeflag {
            b'0' | b'\0' => 出.push((名, 内容.to_vec())),
            b'5' => 出.push((format!("{}/", 名.trim_end_matches('/')), Vec::new())),
            _ => { /* pax 扩展头 / 符号链接等：发行包里没有，跳过 */ }
        }
    }
    Ok(出)
}

/// 解 zip / tar.gz 到 `目标目录`，返回**发行包根目录**（含 `bin/` 的那一层）。
fn 解包(包文件: &Path, 目标目录: &Path) -> Result<PathBuf, String> {
    fs::create_dir_all(目标目录).map_err(|e| format!("建临时目录失败：{e}"))?;
    let name = 包文件
        .file_name()
        .map(|s| s.to_string_lossy().to_string())
        .unwrap_or_default();
    let 条目们: Vec<(String, Vec<u8>)> = if name.ends_with(".zip") {
        let bytes = fs::read(包文件).map_err(|e| format!("读「{name}」失败：{e}"))?;
        crate::zip::read_all(&bytes)
            .map_err(|e| format!("解开「{name}」失败：{}", e.message))?
    } else if name.ends_with(".tar.gz") || name.ends_with(".tgz") {
        let bytes = fs::read(包文件).map_err(|e| format!("读「{name}」失败：{e}"))?;
        let 解开 = crate::zip::gunzip(&bytes)?;
        解tar(&解开)?
    } else {
        return Err(format!("不认识的发行包格式：「{name}」（只认 .zip / .tar.gz）"));
    };
    for (条目名, 数据) in &条目们 {
        if 条目名.ends_with('/') {
            continue;
        }
        let 出 = 目标目录.join(条目名);
        if let Some(p) = 出.parent() {
            let _ = fs::create_dir_all(p);
        }
        fs::write(&出, 数据).map_err(|e| format!("写「{条目名}」失败：{e}"))?;
    }
    // 目录条目也要建出来（空目录在发行包里没有，但避免万一）
    for (条目名, _) in &条目们 {
        if 条目名.ends_with('/') {
            let _ = fs::create_dir_all(目标目录.join(条目名));
        }
    }
    Ok(发行根(目标目录, &条目们))
}

/// 发行包解出来通常套一层 `jishi-<版本>-<平台>/`；返回真正含 `bin/` 的那一层。
fn 发行根(目标: &Path, 条目们: &[(String, Vec<u8>)]) -> PathBuf {
    let mut 顶层: Option<String> = None;
    let mut 有裸_bin = false;
    for (n, _) in 条目们 {
        let 首段 = n.split('/').next().unwrap_or("");
        if 首段 == "bin" {
            有裸_bin = true;
        }
        match &顶层 {
            None => 顶层 = Some(首段.to_string()),
            Some(t) if t == 首段 => {}
            _ => 顶层 = None, // 多个顶层条目 ⇒ 没有统一的那一层
        }
    }
    if 有裸_bin {
        return 目标.to_path_buf();
    }
    match 顶层 {
        Some(t) if !t.is_empty() && 目标.join(&t).is_dir() => 目标.join(t),
        _ => 目标.to_path_buf(),
    }
}

// ---------------------------------------------------------------------------
// 安装（升级的最后一步）
// ---------------------------------------------------------------------------

fn 复制树(源: &Path, 目标: &Path) -> Result<(), String> {
    fs::create_dir_all(目标).map_err(|e| format!("建目录「{}」失败：{e}", 目标.display()))?;
    for e in fs::read_dir(源).map_err(|e| format!("读目录「{}」失败：{e}", 源.display()))? {
        let e = e.map_err(|e| format!("读目录失败：{e}"))?;
        let 来源 = e.path();
        let 到 = 目标.join(e.file_name());
        let 元 = e.metadata().map_err(|e| format!("读元信息失败：{e}"))?;
        if 元.is_dir() {
            复制树(&来源, &到)?;
        } else {
            fs::copy(&来源, &到)
                .map_err(|err| format!("复制「{}」失败：{err}", 来源.display()))?;
        }
    }
    Ok(())
}

/// Windows 上「正在跑的那个 exe」删不掉 ⇒ 落一个**等本进程退出后替换**的小脚本。
fn 落延迟替换脚本(形态: &形态, 发行根: &Path, 版本: &str) -> Result<PathBuf, String> {
    let home = 形态.目录();
    let 脚本 = home.join("jishi-升级.cmd");
    let 文本 = format!(
        "@echo off\r\n\
         rem 基石升级：替换被占用中的 jishi.exe（等它退出）\r\n\
         setlocal\r\n\
         :wait\r\n\
         tasklist /fi \"PID eq {pid}\" | find \"{pid}\" >nul && (timeout /t 1 /nobreak >nul & goto wait)\r\n\
         xcopy /e /i /y \"{src}\\bin\" \"{home}\\bin\" >nul\r\n\
         if exist \"{src}\\share\" xcopy /e /i /y \"{src}\\share\" \"{home}\\share\" >nul\r\n\
         del /q \"{home}\\VERSION\" >nul 2>nul\r\n\
         > \"{home}\\VERSION\" echo {版本}\r\n\
         echo [OK] 基石 jishi 已升级到 {版本}，请重开终端\r\n\
         del /q \"%~f0\"\r\n",
        pid = std::process::id(),
        src = 发行根.display(),
        home = home.display(),
        版本 = 版本,
    );
    fs::write(&脚本, 文本).map_err(|e| format!("写延迟替换脚本失败：{e}"))?;
    Ok(脚本)
}

/// 把 `发行根/{bin,share}` 装进安装目录（**先备份、坏了换回来**）。
///
/// 返回 `Some(脚本)` 表示「正在运行的 exe 被占用，已安排退出后自动替换」。
fn 就地替换(形态: &形态, 发行根: &Path, 版本: &str) -> Result<Option<PathBuf>, String> {
    let home = 形态.目录();
    fs::create_dir_all(home).map_err(|e| format!("建安装目录失败：{e}"))?;
    let 备份 = home.join(format!("bin.old-{}", std::process::id()));
    let _ = fs::remove_dir_all(&备份);

    // 1) 备份现在的 bin（出事了要能换回来）
    if home.join("bin").is_dir() {
        fs::rename(home.join("bin"), &备份)
            .map_err(|e| format!("备份旧 bin 失败（可能被占用）：{e}"))?;
    }

    // 2) 复制新的 bin / share
    let 结果 = (|| -> Result<(), String> {
        let src_bin = 发行根.join("bin");
        if !src_bin.is_dir() {
            return Err(format!("发行包里没有 bin/ 目录（{}）", 发行根.display()));
        }
        复制树(&src_bin, &home.join("bin"))?;
        let src_share = 发行根.join("share");
        if src_share.is_dir() {
            复制树(&src_share, &home.join("share"))?;
        }
        // 安装 / 卸载脚本也一起换新（不同版本的脚本可能不同）
        for 名 in ["install.sh", "uninstall.sh", "install.ps1", "uninstall.ps1"] {
            let s = 发行根.join(名);
            if s.is_file() {
                let _ = fs::copy(&s, home.join(名));
            }
        }
        fs::write(home.join("VERSION"), format!("{版本}\n"))
            .map_err(|e| format!("写 VERSION 失败：{e}"))?;
        Ok(())
    })();

    match 结果 {
        Ok(()) => {
            let _ = fs::remove_dir_all(&备份);
            Ok(None)
        }
        Err(e) => {
            // 3) 回滚：把旧的换回来
            let _ = fs::remove_dir_all(home.join("bin"));
            if 备份.is_dir() {
                let _ = fs::rename(&备份, home.join("bin"));
            }
            if cfg!(windows) {
                // 多半是「正在跑的那个 exe 被占用了」—— 落延迟替换脚本，等它退出后自己换
                let 脚本 = 落延迟替换脚本(形态, 发行根, 版本)?;
                return Ok(Some(脚本));
            }
            Err(format!("替换失败（已回滚到旧版本）：{e}"))
        }
    }
}

// ---------------------------------------------------------------------------
// 升级命令
// ---------------------------------------------------------------------------

fn 取值(rest: &[String], i: &mut usize, key: &str) -> Result<String, String> {
    if let Some((_, v)) = rest[*i].split_once('=') {
        if !v.is_empty() {
            return Ok(v.to_string());
        }
    }
    *i += 1;
    rest.get(*i).cloned().ok_or_else(|| format!("{key} 后面要跟一个值"))
}

/// `jishi 升级 [--演练] [--源 <地址>] [--本地包 <文件>] [--版本 <版本>]`
/// `jishi 升级 --看源 [--探] [--源 <地址>]` —— 只看源（不升级）
pub fn cmd_update(rest: &[String]) -> i32 {
    let mut 演练 = false;
    let mut 看源 = false;
    let mut 探 = false;
    let mut 本地包: Option<String> = None;
    let mut 版本参数: Option<String> = None;
    let mut 源们: Vec<String> = Vec::new();
    let mut i = 0;
    while i < rest.len() {
        let a = rest[i].clone();
        let key = a.split('=').next().unwrap_or("").to_string();
        match key.as_str() {
            "--演练" | "--dry-run" => 演练 = true,
            "--看源" | "--sources" => 看源 = true,
            // `--探` 只跟 `--看源` 一起用：真去取一遍清单，看谁通、字节一不一致
            "--探" | "--probe" => 探 = true,
            "--本地包" | "--local" => match 取值(rest, &mut i, "--本地包") {
                Ok(v) => 本地包 = Some(v),
                Err(e) => { eprintln!("{e}"); return 2; }
            },
            "--版本" => match 取值(rest, &mut i, "--版本") {
                Ok(v) => 版本参数 = Some(v),
                Err(e) => { eprintln!("{e}"); return 2; }
            },
            "--源" | "--index" => match 取值(rest, &mut i, "--源") {
                // 短名（cnb / github / 官网）→ 清单地址；其它照旧当 URL / 本地路径
                Ok(v) => 源们.push(命名源(&v).map(|u| u.to_string()).unwrap_or(v)),
                Err(e) => { eprintln!("{e}"); return 2; }
            },
            _ if a.starts_with('-') => { eprintln!("未知选项：{a}"); return 2; }
            _ => { eprintln!("多余的参数：{a}"); return 2; }
        }
        i += 1;
    }
    let 来源们 = if 源们.is_empty() { 清单来源() } else { 源们 };

    if 看源 {
        return 列源(&来源们, 探);
    }

    let 态 = 安装形态();
    let 本版 = 本机版本(&态);
    println!("== 基石 jishi 升级 ==");
    println!("  本机版本：{本版}");
    println!("  安装方式：{}", 态.名字());
    println!("  安装目录：{}", 态.目录().display());

    // 1) 取清单（多源回退）
    let (清单, 清单来处) = match 取清单(&来源们) {
        Ok((m, from)) => {
            println!("  版本清单：{from}");
            (m, from)
        }
        Err(e) => { eprintln!("{e}"); return 1; }
    };
    let 最新 = to_text(清单.get("最新").unwrap_or(&Json::Null));
    let 最新 = 版本参数.clone().unwrap_or(最新);
    println!("  最新版本：{最新}");

    // 2) 已是最新？
    if crate::packages::parse_version(&本版) >= crate::packages::parse_version(&最新) {
        println!("已是最新（{本版}），不用升级。");
        return 0;
    }

    // 3) 挑本平台的资产
    let 平 = 平台键();
    let 资产集 = match 挑资产(&清单, &最新, 平) {
        Ok(a) => a,
        Err(e) => { eprintln!("{e}"); return 1; }
    };
    println!("  平台资产：{}（{平}）", 资产集.包.文件);

    // 4) 拿包
    let 临时 = 临时区::新("update");
    let 包路径: PathBuf;
    if let Some(p) = &本地包 {
        let p = PathBuf::from(p);
        if !p.is_file() {
            eprintln!("本地包「{}」不存在", p.display());
            return 1;
        }
        if !资产集.包.校验和.is_empty() {
            let want = 资产集.包.校验和
                .strip_prefix("sha256:")
                .unwrap_or(&资产集.包.校验和)
                .to_lowercase();
            match crate::packages::sha256_file(&p.to_string_lossy()) {
                Ok(got) if got == want => println!("    ✓ 本地包 SHA256 与清单一致"),
                Ok(got) => {
                    let w: String = want.chars().take(16).collect();
                    let g: String = got.chars().take(16).collect();
                    eprintln!("本地包的 SHA256 对不上（清单写 {w}…，实际 {g}…）—— 已放弃安装");
                    return 1;
                }
                Err(e) => { eprintln!("{e}"); return 1; }
            }
        }
        println!("  使用本地包：{}", p.display());
        包路径 = p;
    } else {
        let 目标 = 临时.路径().join(&资产集.包.文件);
        let 地址们 = 资产地址们(&清单来处, &最新, &资产集.包.文件);
        if 演练 {
            println!("  [演练] 会从这些地址取包（按顺序）：");
            for u in &地址们 {
                println!("        {u}");
            }
        } else if let Err(e) = 下载并校验(&最新, &资产集.包, &目标, &地址们) {
            eprintln!("{e}");
            return 1;
        }
        包路径 = 目标;
    }

    // 5) 装
    if 演练 {
        println!("  [演练] 会执行的安装方式：{}", 安装方式说明(&态, &资产集));
        println!("  [演练] 结束 —— 什么都没动。");
        return 0;
    }
    match 安装(&态, &最新, &资产集, &包路径, 临时.路径(), &清单来处) {
        Ok(说明) => {
            println!("{说明}");
            println!("✅ 已升级到 {最新}（重开一个终端让版本 / PATH 生效）");
            0
        }
        Err(e) => {
            eprintln!("升级失败：{e}");
            1
        }
    }
}

fn 安装方式说明(态: &形态, 资产集: &平台资产) -> String {
    match 态 {
        形态::安装程序版 { .. } => match &资产集.安装程序 {
            Some(a) => format!(
                "静默运行 {}（自研安装器 `--静默 --目标 <安装目录>`；\
                 Inno 版自动换成 `/VERYSILENT /DIR=`）",
                a.文件
            ),
            None => "（这一版没有 Windows 安装程序资产，走不了静默升级）".to_string(),
        },
        形态::便携 { .. } => {
            if cfg!(windows) {
                "解压 zip → 替换 bin/ 与 share/（先备份，坏了换回来）".to_string()
            } else {
                "解压 tar.gz → 跑包里的 install.sh（JISHI_HOME 指向当前安装目录）".to_string()
            }
        }
    }
}

/// 每次启动顺手清掉「升级让路」留下的 `*.jishi-旧`（**M283**）。
///
/// ## 为什么非得在启动时清
///
/// 升级要换掉的 `bin/jishi.exe` **正是升级命令自己的映像**。Windows 上这种文件
/// **覆盖不了、也删不掉**（`DeleteFile` 对正在映射的映像返回共享冲突），
/// **只有改名可以**。于是安装器只能把它改名成 `bin/jishi.exe.jishi-旧` 让开名字，
/// 新的写进去 —— 那个旧文件得等**它不属于任何进程**了才能删。
///
/// 下一次启动就是那个时候：这时旧映像早没了，删得掉。
/// 实测（2026-12-11）：`jishi 升级` 打印完结果的同一进程里删不掉自己
/// （判据 `test_m283_upgrade_installer` 钉着这条），所以只能推迟到这里。
///
/// ⚠️ 正常路径上这里什么也不做（目录里没有 `.jishi-旧` 直接返回），
/// 一次 `read_dir` 的量级，不影响启动。
///
/// 🔴 **M346**：这里原来直接扫 `猜安装目录()` —— 没装到时它回退到 `~/.jishi`
/// （**用户数据目录**：前端缓存 / 日志 / WebView 数据，实测本机 7 万多个文件）。
/// `清旧残留` 是**递归**扫，于是每次启动都要走一遍整棵数据目录：**白花 ~0.3 秒**
/// （实测：`~/.jishi` 73280 个文件 0.335s；`--version` 从 0.03s 涨到 0.30s）。
/// 而且升级让路残留只会出现在**装好的目录**（带 `清单.json` 或卸载器），
/// 数据目录里永远不会有。⇒ 先认「像不像装好的基石」，不是就一眼返回。
pub fn 清升级残留() {
    if !cfg!(windows) {
        return;
    }
    let 目录 = 猜安装目录();
    if !目录.is_dir() || !像安装目录(&目录) {
        return;
    }
    let _ = crate::installer::清旧残留(&目录);
}

/// M346：这个目录是不是**装好的基石**（而不是 `~/.jishi` 这类数据目录）？
///
/// 判据用「只有安装器会放的东西」：打包安装器写的 `清单.json`，或两种卸载器
/// （自研 `uninstall.exe` / 老 Inno `unins000.exe`）。三者都没有 ⇒ 不是安装目录。
fn 像安装目录(目录: &Path) -> bool {
    let 有 = |名: &str| 目录.join(名).is_file();
    有(crate::installer::清单名) || 有("uninstall.exe") || 有("unins000.exe")
}

/// 这个安装程序是**我们自己的**（`jishi 打包 --目标 安装包` 产的存根），
/// 还是 **Inno 向导版**？
///
/// 判法：自研安装器的 exe **末尾 8 字节是 `JISHIPK1`** —— 那是它自己追加的
/// 载荷索引（`packstub::找载荷` 就靠它认自己）。Inno 的 setup.exe 尾部没有这个魔数。
///
/// ⚠️ 为什么不按文件名 / 资产名猜：两者都叫 `jishi-<版本>-windows-x64-setup.exe`。
/// ⚠️ 为什么不「跑一下看它报什么错」：那要先把用户机器上的东西动一遍。
fn 是自研安装器(路径: &Path) -> bool {
    use std::io::{Read, Seek, SeekFrom};
    let Ok(mut f) = fs::File::open(路径) else {
        return false;
    };
    if f.seek(SeekFrom::End(-8)).is_err() {
        return false;
    }
    let mut 尾 = [0u8; 8];
    if f.read_exact(&mut 尾).is_err() {
        return false;
    }
    &尾 == b"JISHIPK1"
}

/// 静默安装 / 升级的参数（**按安装器种类**，两套不通用）。
///
/// 🔴 除了静默，**必须显式给安装目录**：
/// * 自研安装器不给 `--目标` 就装到它自己的默认位置 —— 用户装在 D 盘的话会被
///   装上**第二份**；
/// * Inno 不给 `/DIR=` 就用 `DefaultDirName`，同理会装到第二个地方。
fn 安装参数(自研: bool, 目录: &Path, 要path: bool) -> Vec<String> {
    let 目录 = 目录.display().to_string();
    if 自研 {
        let mut 参 = vec!["--静默".to_string(), "--目标".to_string(), 目录];
        // 🔴 **M284**：自研安装器**默认不动 PATH**（要 `--加PATH`），而老的 Inno 版
        //    `addtopath` 任务是**默认勾选**的。升级时如果不把这件事接过来，
        //    用户升完就发现 `jishi` 在终端里敲不出来 —— 他什么都没改，是升级弄丢的。
        if 要path {
            参.push("--加PATH".to_string());
        }
        参
    } else {
        // Inno 的 `/DIR` 要带引号（路径里可能有空格）
        vec![
            "/VERYSILENT".to_string(),
            "/SUPPRESSMSGBOXES".to_string(),
            "/NORESTART".to_string(),
            format!("/DIR=\"{目录}\""),
        ]
    }
}

/// 安装目录（或它的 `bin`）**现在**在不在 PATH 里。
///
/// **M284**：升级时要拿这个决定「装完还要不要再加一次 PATH」——
/// 老 Inno 版默认把 `{app}\bin` 加进 PATH，自研安装器默认**不动**。
/// 不接过来的话，用户升完级 `jishi` 就从终端里消失了（他什么都没改，是升级弄丢的）。
fn 在path里(目录: &Path) -> bool {
    let 键 = if cfg!(windows) { "PATH" } else { "PATH" };
    let Ok(路径) = std::env::var(键) else {
        return false;
    };
    let 分隔 = if cfg!(windows) { ';' } else { ':' };
    let 归一 = |s: &str| {
        s.trim()
            .trim_end_matches(['\\', '/'])
            .replace('/', "\\")
            .to_lowercase()
    };
    let 想: Vec<String> = [目录.to_path_buf(), 目录.join("bin")]
        .iter()
        .map(|p| 归一(&p.display().to_string()))
        .collect();
    路径
        .split(分隔)
        .filter(|s| !s.trim().is_empty())
        .any(|s| 想.iter().any(|w| *w == 归一(s)))
}

/// 真正动手装。返回一句「做了什么」给人看。
fn 安装(
    态: &形态,
    版本: &str,
    资产集: &平台资产,
    包路径: &Path,
    临时: &Path,
    清单来处: &str,
) -> Result<String, String> {
    match 态 {
        形态::安装程序版 { 目录, 卸载器 } => {
            let a = 资产集.安装程序.as_ref().ok_or_else(|| {
                format!(
                    "本机是 Windows 安装程序版（{}），但版本清单里没有「安装程序」资产 —— \
                     走不了静默升级。请手动下载安装程序重装。",
                    目录.display())
            })?;
            let 目标 = 临时.join(&a.文件);
            let 地址们 = 资产地址们(清单来处, 版本, &a.文件);
            println!("  下载安装程序：{}", a.文件);
            下载并校验(版本, a, &目标, &地址们)?;
            // 🔴 **M283**：参数要按**这个安装程序自己认的那套**给。
            //   0.3.4 起正式发版用的是自研安装器（`jishi 打包 --目标 安装包`），
            //   它只认 `--静默` / `--目标`；Inno 的 `/VERYSILENT` 会被它当成
            //   「不认识的参数」直接退出 2 —— 而升级命令以前**写死**传的就是它。
            // 从 **Inno 版**升级过来：装完会把它的 `unins000.exe` 一并清掉
            // （留着的话「应用和功能」里那条旧记录点一下就会按**旧清单**删文件，
            //  删的正是刚装好的这些）。静默安装器不会自己说这件事，这里替它说。
            if 目录.join("unins000.exe").is_file() {
                println!(
                    "  安装目录里还有旧版 Inno 的卸载器（unins000.exe）—— 装完会一并清掉，\
                     「应用和功能」里那条旧记录随之失效（去系统设置里删掉那条即可）"
                );
            }
            let 自研 = 是自研安装器(&目标);
            let 参数 = 安装参数(自研, 目录, 在path里(目录));
            println!(
                "  运行静默升级（{}）…",
                if 自研 { "自研安装器，自己会先备份再换文件" } else { "Inno 版，先卸旧再装新" }
            );
            let 状态 = Command::new(&目标)
                .args(&参数)
                .stdin(Stdio::null())
                .status()
                .map_err(|e| format!("启动安装程序失败：{e}"))?;
            if !状态.success() {
                return Err(format!(
                    "安装程序退出码 {} —— 多半是 jishi 正在运行、占着要替换的文件。\
                     关掉所有 jishi 窗口再跑一次 `jishi 升级`；\
                     或手动运行「{}」。（卸载器：{}）",
                    状态.code().unwrap_or(-1),
                    目标.display(),
                    卸载器.display()));
            }
            // 🔴 **M283**：安装器换成新 exe 时，旧的**正是本进程**在跑的那个 ——
            //   安装器那边删不掉（还在跑），会留一个 `*.jishi-旧`。
            //   这里删：本进程删自己的映像 Windows 是允许的（名字已腾开）。
            let 清了 = crate::installer::清旧残留(目录);
            Ok(if 清了 > 0 {
                format!("  ✓ 安装程序已完成静默升级（顺手清掉 {清了} 个旧文件）")
            } else {
                "  ✓ 安装程序已完成静默升级".to_string()
            })
        }
        形态::便携 { 目录 } => {
            let 发行根 = 解包(包路径, &临时.join("解开"))?;
            if cfg!(windows) {
                match 就地替换(态, &发行根, 版本)? {
                    Some(脚本) => Ok(format!(
                        "  ⚠️ 正在运行的 jishi.exe 被占用 —— 已安排**退出后自动替换**。\n     \
                         关掉所有 jishi 窗口后替换会自动完成；\n     \
                         若没生效，手动运行：{}",
                        脚本.display())),
                    None => Ok(format!("  ✓ 已替换 {}", 目录.display())),
                }
            } else {
                let 安装脚本 = 发行根.join("install.sh");
                if !安装脚本.is_file() {
                    return Err(format!("发行包里没有 install.sh（{}）", 发行根.display()));
                }
                println!("  运行包里的 install.sh …");
                let 状态 = Command::new("bash")
                    .arg(&安装脚本)
                    .env("JISHI_HOME", 目录)
                    .env("JISHI_NO_PATH", "1") // 升级不该再动 PATH（装的时候动过了）
                    .stdin(Stdio::null())
                    .stdout(Stdio::inherit())
                    .stderr(Stdio::inherit())
                    .status()
                    .map_err(|e| format!("启动 install.sh 失败：{e}"))?;
                if !状态.success() {
                    return Err(format!("install.sh 退出码 {}", 状态.code().unwrap_or(-1)));
                }
                Ok(format!("  ✓ 已重装到 {}", 目录.display()))
            }
        }
    }
}

/// 地址 → 短名（`命名源` 的反查）。给 `--看源` 用；认不出就给 `—`。
///
/// ⚠️ 要比对的是**去掉 `?t=` 的裸地址**：`清单来源()` 给 http(s) 地址带了防缓存
/// 时间戳（见那条注释），按全串比会一个都对不上（M209 第一版就栽在这儿：
/// 三个源全显示成「自定义源」）。
fn 短名(地址: &str) -> &'static str {
    let 裸 = 地址.split('?').next().unwrap_or(地址);
    if 裸 == CNB_RELEASE_INDEX {
        "cnb"
    } else if 裸.contains("github.com/benxiaoniao/JISHI") {
        "github"
    } else if 裸.contains("xn--3jsy75e.cn") {
        "官网"
    } else {
        "—"
    }
}

/// 短名的「一句话定位」（只在 `--看源` 的表里出现）。
fn 源说明(名: &str) -> &'static str {
    match 名 {
        "cnb" => "国内镜像（默认首选：带宽足、境内快）",
        "github" => "与发布流程同源，国内不稳",
        "官网" => "最后兜底（服务器流量有限，能不碰就不碰）",
        _ => "自定义源",
    }
}

/// `jishi 升级 --看源 [--探]` —— 把「取清单的顺序」摆出来。
///
/// 为什么要有这条：源顺序是**行为契约**（改一下全国用户的升级路径就变了），
/// 而它藏在代码常量里，用户和排查的人看不见。摆出来之后，
/// 「为什么我这儿升级慢」「到底先连谁」都能一眼答。
///
/// `探` 会**真去取一遍**（只取清单，不下载包），再比几份的字节数 / SHA256 ——
/// 镜像同步漏了（CNB 还是上一版）当场就能看见。
fn 列源(来源们: &[String], 探: bool) -> i32 {
    println!("== 基石 jishi 升级 · 源列表 ==");
    println!("  取清单顺序 = 从上到下，前一个失败自动试下一个：");
    for (i, u) in 来源们.iter().enumerate() {
        let 名 = 短名(u);
        let 裸 = u.split('?').next().unwrap_or(u);
        println!("  {}. {:<6} {}", i + 1, 名, 裸);
        println!("     └ {}", 源说明(名));
    }
    if !探 {
        println!();
        println!("  加 `--探` 会真去取一遍清单（只看，不下载包）");
        return 0;
    }

    println!();
    let mut 摘要们: Vec<(String, usize, String, String)> = Vec::new();
    let mut 坏 = 0;
    for (i, u) in 来源们.iter().enumerate() {
        match crate::packages::read_index_text(u) {
            Ok(t) => {
                let 和 = crate::crypto::sha256_hex(t.as_bytes());
                let 前 = 和.chars().take(12).collect::<String>();
                // 清单里那句「最新」才是升级真正用的东西 —— 也一起打出来
                let 最新 = match parse_manifest(&t) {
                    Ok(m) => to_text(m.get("最新").unwrap_or(&Json::Null)),
                    Err(e) => {
                        坏 += 1;
                        println!("  {}. {:<6} 取到了，但不是合法清单：{e}", i + 1, 短名(u));
                        continue;
                    }
                };
                println!(
                    "  {}. {:<6} 可取（{} 字节， sha256 {前}…， 最新 {最新}）",
                    i + 1,
                    短名(u),
                    t.len()
                );
                摘要们.push((u.clone(), t.len(), 和, 最新));
            }
            Err(e) => {
                坏 += 1;
                println!("  {}. {:<6} 取不到：{e}", i + 1, 短名(u));
            }
        }
    }
    if 摘要们.len() >= 2 {
        // 🔴 判「一不一致」的口径（2026-11-17 实测定，见 CHANGELOG M209）：
        //    三份**整份**不一定相同 —— 官网留了全部历史版本（12 个），
        //    镜像是发布资产（只带最新那一版）。对升级来说只要「最新」与
        //    「那一版的记录」一致，历史留档多少不影响。
        //    所以这里比 **最新版本号**；整份逐字节相同的再额外说一句。
        let 首 = &摘要们[0].3;
        let 版本同 = 摘要们.iter().all(|(_, _, _, v)| v == 首);
        let 整份同 = 摘要们.iter().all(|(_, _, h, _)| h == &摘要们[0].2);
        if 整份同 {
            println!("  逐字节一致：是（{} 份完全相同）", 摘要们.len());
        } else if 版本同 {
            println!(
                "  最新版本：三份都是 {首}（整份字节不同 —— 历史留档数量不一样，不影响升级）"
            );
        } else {
            println!("  ⚠️ 最新版本**不一致** —— 镜像没同步到同一版：");
            for (u, n, _, v) in &摘要们 {
                println!("      {:<6} 最新 {v}（{n} 字节）", 短名(u));
            }
            println!("  　· 发版时跑 `python tools/check_mirrors.py` 会把三份摆在一起比");
            return 1;
        }
    }
    if 坏 == 来源们.len() {
        println!("  全部取不到 —— 检查网络 / 代理；或 `--源 <地址>` 指一个本地文件试试");
        return 1;
    }
    0
}

fn 取清单(来源们: &[String]) -> Result<(Json, String), String> {
    let mut 失败: Vec<String> = Vec::new();
    for url in 来源们 {
        match crate::packages::read_index_text(url) {
            Ok(t) => match parse_manifest(&t) {
                Ok(m) => return Ok((m, url.clone())),
                Err(e) => 失败.push(format!("{url}（{e}）")),
            },
            Err(e) => 失败.push(format!("{url}（{e}）")),
        }
    }
    Err(format!(
        "读不到基石的版本清单（试了 {} 个源）：\n  {}\n\
         　· 网络不通或被代理拦了 → 检查网络后重试\n\
         　· 想换别的清单地址 → jishi 升级 --源 <地址>（或设 JISHI_RELEASE_INDEX）
         　· 想指定通道 → jishi 升级 --源 cnb / github / 官网\n\
         　· 想离线升级 → 先下好发行包，再 jishi 升级 --本地包 包.zip",
        来源们.len(),
        失败.join("\n  ")))
}

// ---------------------------------------------------------------------------
// 卸载语言本体
// ---------------------------------------------------------------------------

/// 问一句「真的要卸载吗」——非交互（stdin 不是终端）时**必须** `--是`。
fn 确认(问: &str, 已确认: bool) -> bool {
    if 已确认 {
        return true;
    }
    if !std::io::stdin().is_terminal() {
        eprintln!("这会把基石语言本体从这台机器上卸掉。");
        eprintln!("非交互式运行时必须显式加 `--是` 才动手（防止脚本里误触）。");
        return false;
    }
    print!("{问} [是/否] ");
    let _ = std::io::stdout().flush();
    let mut 行 = String::new();
    if std::io::stdin().lock().read_line(&mut 行).is_err() {
        return false;
    }
    let t = 行.trim().to_lowercase();
    matches!(t.as_str(), "是" | "y" | "yes")
}

/// `jishi 卸载 [--自身] [--是] [--演练]` —— 卸**语言本体**。
///
/// ⚠️ `jishi 卸载 <包名>` 走的是另一条路（`packages.rs` 的包管理）。
/// 不带包名 = 卸语言本体，这条太容易误触 ⇒ **必须二次确认**（非交互要 `--是`）。
pub fn cmd_uninstall_self(rest: &[String]) -> i32 {
    let mut 已确认 = false;
    let mut 演练 = false;
    for a in rest {
        match a.as_str() {
            "--自身" | "--self" => {}
            "--是" | "--yes" | "-y" => 已确认 = true,
            "--演练" | "--dry-run" => 演练 = true,
            other => { eprintln!("未知选项：{other}"); return 2; }
        }
    }
    let 态 = 安装形态();
    let 目录 = 态.目录().to_path_buf();
    println!("即将卸载**基石语言本体**（安装目录 {}）", 目录.display());
    println!("  安装方式：{}", 态.名字());
    println!("  ⚠️ 卸载后 `jishi` 就不能用了；`.jishi/packages/` 里的包也会一起没。");
    if 演练 {
        println!("  [演练] 不会真的卸载。");
        return 0;
    }
    if !确认("真的要卸载吗？", 已确认) {
        println!("已取消。");
        return 1;
    }

    match 态 {
        形态::安装程序版 { 卸载器, .. } => {
            println!("  运行卸载程序（静默）…");
            // **M283**：自研安装器写的卸载器是 `uninstall.exe`（与安装器同一个
            // 参数解析器，认 `/S`、`--卸载`）；Inno 的才是 `unins000.exe`。
            let 自研 = 卸载器
                .file_name()
                .map(|n| n.eq_ignore_ascii_case("uninstall.exe"))
                .unwrap_or(false);
            let 参数: Vec<String> = if 自研 {
                vec![
                    "--静默".into(),
                    "--卸载".into(),
                    "--目标".into(),
                    目录.display().to_string(),
                ]
            } else {
                vec!["/VERYSILENT".into(), "/SUPPRESSMSGBOXES".into(), "/NORESTART".into()]
            };
            match Command::new(&卸载器)
                .args(&参数)
                .stdin(Stdio::null())
                .status()
            {
                Ok(s) if s.success() => {
                    // 卸载器是**静默**跑的，它自己不吱声；这里替它说清楚：
                    // 目录里还有东西 = 有几个文件正在使用中（就是刚跑完的
                    // `jishi` 自己），已经**挂到重启时删**（M283）。
                    let 还有 = fs::read_dir(&目录)
                        .map(|mut d| d.next().is_some())
                        .unwrap_or(false);
                    if 还有 {
                        println!(
                            "✅ 已卸载（有几个文件正在使用中，已安排**重启时**清掉 —— \
                             重启后 {} 会彻底消失）",
                            目录.display()
                        );
                    } else {
                        println!("✅ 已卸载。重开终端即可。");
                    }
                    0
                }
                Ok(s) => {
                    eprintln!("卸载程序退出码 {}。可以手动运行：{}",
                              s.code().unwrap_or(-1), 卸载器.display());
                    1
                }
                Err(e) => {
                    eprintln!("启动卸载程序失败：{e}\n可以手动运行：{}", 卸载器.display());
                    1
                }
            }
        }
        形态::便携 { .. } => {
            // 优先跑安装目录里带的卸载脚本（它顺手把 PATH 行也清了）
            let sh = 目录.join("uninstall.sh");
            let ps1 = 目录.join("uninstall.ps1");
            if cfg!(windows) && ps1.is_file() {
                println!("  运行安装目录里的 uninstall.ps1 …");
                match Command::new("powershell")
                    .args(["-NoProfile", "-ExecutionPolicy", "Bypass", "-File"])
                    .arg(&ps1)
                    .env("JISHI_HOME", &目录)
                    .env("JISHI_NO_PATH", "1")
                    .stdin(Stdio::null())
                    .status()
                {
                    Ok(s) if s.success() => {
                        println!("✅ 已卸载。重开终端即可。");
                        return 0;
                    }
                    Ok(s) => eprintln!("uninstall.ps1 退出码 {}", s.code().unwrap_or(-1)),
                    Err(e) => eprintln!("跑 uninstall.ps1 失败：{e}"),
                }
            }
            if !cfg!(windows) && sh.is_file() {
                println!("  运行安装目录里的 uninstall.sh …");
                match Command::new("bash")
                    .arg(&sh)
                    .env("JISHI_HOME", &目录)
                    .env("JISHI_NO_PATH", "1")
                    .stdin(Stdio::null())
                    .status()
                {
                    Ok(s) if s.success() => {
                        println!("✅ 已卸载。重开终端即可。");
                        return 0;
                    }
                    Ok(s) => eprintln!("uninstall.sh 退出码 {}", s.code().unwrap_or(-1)),
                    Err(e) => eprintln!("跑 uninstall.sh 失败：{e}"),
                }
            }
            // 没有脚本（或脚本没跑成）—— 直接删目录，并提示 PATH 要自己清
            match fs::remove_dir_all(&目录) {
                Ok(()) => {
                    println!("  已删除 {}", 目录.display());
                    println!("✅ 已卸载。");
                    println!("  ⚠️ 若当初安装时往 PATH 里加过 {}，记得手动删掉那一行。",
                             目录.join("bin").display());
                    0
                }
                Err(e) => {
                    eprintln!("删除「{}」失败：{e}", 目录.display());
                    1
                }
            }
        }
    }
}

