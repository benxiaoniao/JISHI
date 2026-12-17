//! `jishi 打包`（M172）—— Rust 这一份。
//!
//! 与 Python 侧 `oracle/jishi/packcmd.py` **同口径**：同样四类产物、同样的文件名、
//! 同样的 `install.sh` / `Info.plist` 文本（逐字），同样的「中间包放临时目录、
//! 成品才落 `--出`」。
//!
//! M313：目标适配器契约（`docs/打包规范.md`）—— 四类内置目标与自定义目标
//! （项目 `打包.json` / 本地注册表里的 `.jsh` 脚本或外部命令）走同一套
//! 「暂存目录 + 基线清单 + 候选出 + 结果声明」流程；全部校验通过才落 `--出`。
//!
//! ⚠️ **两次打包的字节只在「同一个引擎内」相同**（与 `压缩.打包确定` 同一条口径）：
//! Python/Node 侧 zip 用 deflate，Rust 侧 `build_stored` 只做 stored；gzip 也是
//! `gzip_stored`（合法 gzip，但不压缩 —— 见 `zip.rs::gzip_stored` 的说明，
//! `压缩.压缩文件` 一直是这个行为）。所以判据比的是「产物清单 + 解出来的内容」，
//! 不是跨引擎的字节。

use std::collections::BTreeMap;
use std::fs;
use std::path::{Path, PathBuf};
use std::process::{Command, ExitCode};

use crate::{Val, JishiError};

/// 认的产物类型，顺序 = 打印顺序。
const 全部类型: [&str; 4] = ["便携", "安装包", "应用", "压缩包"];

fn 平台(type_: &str) -> &'static str {
    match type_ {
        "安装包" => "windows-x64",
        "应用" => "macos-arm64",
        "压缩包" => "linux-x64",
        _ => "",
    }
}

/// FNV-1a 32 位（与 `站点.资源指纹`、Python `packcmd._fnv1a32` 同一个算法）。
///
/// `CFBundleIdentifier` 只认 ASCII 反向域名，而名字多半是中文 ⇒ 拿指纹当后缀。
/// **不能用随机数**：那会让两次打包的 `Info.plist` 不一样。
fn fnv1a32(文本: &str) -> String {
    let mut h: u32 = 0x811C_9DC5;
    for b in 文本.as_bytes() {
        h ^= *b as u32;
        h = h.wrapping_mul(0x0100_0193);
    }
    format!("{h:08x}")
}

fn 文件名(p: &str) -> String {
    Path::new(&p.replace('\\', "/"))
        .file_name()
        .map(|s| s.to_string_lossy().to_string())
        .unwrap_or_default()
}

/// Linux 的 `install.sh`。**逐字与 Python `packcmd.安装脚本` 相同。**
fn 安装脚本(名字: &str, 入口: &str) -> String {
    let 入口名 = 文件名(入口);
    let 链 = if 入口.is_empty() {
        "echo \"这个包没标「入口」，没有建命令\"".to_string()
    } else {
        format!(
            r#"if ln -sf "$DEST/{入口}" "$PREFIX/bin/{入口名}" 2>/dev/null; then
  :
else
  # 有些文件系统不让建软链（FAT / 受限账号 / Windows 上的 sh）——
  # 那就退化成一个两行的启动脚本，效果一样。装不上比装歪了好。
  printf '#!/bin/sh\nexec "%s" "$@"\n' "$DEST/{入口}" > "$PREFIX/bin/{入口名}"
  chmod +x "$PREFIX/bin/{入口名}"
fi"#
        )
    };
    format!(
        r#"#!/bin/sh
# 由 `jishi 打包` 生成 —— 把一个程序装到 $PREFIX/opt/{名字}，入口软链到 $PREFIX/bin。
#
#   ./install.sh                    装到 ~/.local
#   ./install.sh --前缀 /usr/local   装到别处（要写权限）
#   ./install.sh --卸载              卸掉（只删自己装的那份）
set -eu
PREFIX="${{JISHI_PREFIX:-$HOME/.local}}"
UNINSTALL=0
while [ $# -gt 0 ]; do
  case "$1" in
    --前缀|--prefix) PREFIX="$2"; shift 2 ;;
    --卸载|--uninstall) UNINSTALL=1; shift ;;
    -h|--help) sed -n '2,7p' "$0"; exit 0 ;;
    *) echo "看不懂这个参数：$1" >&2; exit 2 ;;
  esac
done
APP="{名字}"
HERE=$(cd "$(dirname "$0")" && pwd)
DEST="$PREFIX/opt/$APP"
if [ "$UNINSTALL" = 1 ]; then
  rm -f "$PREFIX/bin/{入口名}"
  rm -rf "$DEST"
  echo "已卸载：$DEST"
  exit 0
fi
mkdir -p "$DEST" "$PREFIX/bin"
for f in "$HERE"/*; do
  base=$(basename "$f")
  [ "$base" = "install.sh" ] && continue
  cp -R "$f" "$DEST/"
done
{链}
echo "已安装：$DEST"
"#
    )
}

/// macOS 的 `Contents/Info.plist`。**逐字与 Python `packcmd.应用清单` 相同。**
fn 应用清单(名字: &str, 版本: &str, 入口: &str) -> String {
    let 可执行 = 文件名(入口);
    let 标识 = format!("cn.jishi.{}", fnv1a32(名字));
    format!(
        r#"<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>CFBundleDevelopmentRegion</key>
    <string>zh_CN</string>
    <key>CFBundleExecutable</key>
    <string>{可执行}</string>
    <key>CFBundleIdentifier</key>
    <string>{标识}</string>
    <key>CFBundleInfoDictionaryVersion</key>
    <string>6.0</string>
    <key>CFBundleName</key>
    <string>{名字}</string>
    <key>CFBundlePackageType</key>
    <string>APPL</string>
    <key>CFBundleShortVersionString</key>
    <string>{版本}</string>
    <key>CFBundleVersion</key>
    <string>{版本}</string>
    <key>NSHighResolutionCapable</key>
    <true/>
</dict>
</plist>
"#
    )
}

// ---------------------------------------------------------------------------
// tar（ustar）+ gzip
// ---------------------------------------------------------------------------

fn 八进制(值: u64, 宽: usize) -> Vec<u8> {
    // `宽` 个字节：前面补 0，最后一个字节写 NUL（tar 的老写法）
    let s = format!("{:0width$o}", 值, width = 宽 - 1);
    let mut v = s.into_bytes();
    v.truncate(宽 - 1);
    while v.len() < 宽 - 1 {
        v.insert(0, b'0');
    }
    v.push(0);
    v
}

fn 写头(名: &str, 大小: usize, 是目录: bool) -> Vec<u8> {
    let mut h = vec![0u8; 512];
    // 名字最长 100 字节（**按字节算**，中文一个字三字节）；超了拆成 prefix + name
    let 字节 = 名.as_bytes();
    let (前缀, 主体) = if 字节.len() > 100 {
        let mut 切 = 0;
        for i in (0..字节.len()).rev() {
            if 字节[i] == b'/' && 字节.len() - i - 1 <= 100 && i <= 155 {
                切 = i;
                break;
            }
        }
        if 切 == 0 {
            (&字节[..0], 字节)
        } else {
            (&字节[..切], &字节[切 + 1..])
        }
    } else {
        (&字节[..0], 字节)
    };
    h[..主体.len()].copy_from_slice(主体);
    h[345..345 + 前缀.len()].copy_from_slice(前缀);
    h[100..108].copy_from_slice(&八进制(if 是目录 { 0o755 } else if 名.ends_with(".sh") { 0o755 } else { 0o644 }, 8));
    h[108..116].copy_from_slice(&八进制(0, 8)); // uid
    h[116..124].copy_from_slice(&八进制(0, 8)); // gid
    h[124..136].copy_from_slice(&八进制(大小 as u64, 12));
    h[136..148].copy_from_slice(&八进制(0, 12)); // mtime 定死
    h[148..156].copy_from_slice(b"        "); // 算校验和时这 8 字节当空格
    h[156] = if 是目录 { b'5' } else { b'0' };
    h[257..263].copy_from_slice(b"ustar\0");
    h[263..265].copy_from_slice(b"00");
    // uname / gname 留空（与 Python `TarInfo` 的清零一致）
    let 和: u32 = h.iter().map(|b| *b as u32).sum();
    let 校验 = format!("{:06o}\0 ", 和);
    h[148..156].copy_from_slice(校验.as_bytes());
    h
}

fn 收集(目录: &Path, 顶层: &str) -> Result<Vec<(String, PathBuf)>, String> {
    fn 走(d: &Path, 相对: &str, 出: &mut Vec<(String, PathBuf)>) -> Result<(), String> {
        let rd = fs::read_dir(d).map_err(|e| format!("读目录「{}」失败：{e}", d.display()))?;
        let mut 子们: Vec<PathBuf> = rd.filter_map(|e| e.ok()).map(|e| e.path()).collect();
        子们.sort();
        for p in 子们 {
            let 名 = p.file_name().unwrap_or_default().to_string_lossy().to_string();
            let r = if 相对.is_empty() { 名 } else { format!("{相对}/{名}") };
            if p.is_dir() {
                走(&p, &r, 出)?;
            } else if p.is_file() {
                出.push((r, p));
            }
        }
        Ok(())
    }
    let mut 出 = Vec::new();
    走(目录, "", &mut 出)?;
    出.sort_by(|a, b| a.0.as_bytes().cmp(b.0.as_bytes()));
    let _ = 顶层;
    Ok(出)
}

/// 把 `目录` 打成 `顶层名/...` 的 tar.gz。**三样定死**才不会漂：
/// 条目按名字排序 / mtime 全 0 / uid·gid 与 uname·gname 全空。
fn 写tar_gz(目录: &Path, 顶层: &str, 输出: &Path) -> Result<(), String> {
    let mut tar: Vec<u8> = Vec::new();
    // 顶层目录条目
    tar.extend_from_slice(&写头(&format!("{顶层}/"), 0, true));
    for (相对, 全) in 收集(目录, 顶层)? {
        let 数据 = fs::read(&全).map_err(|e| format!("读「{}」失败：{e}", 全.display()))?;
        tar.extend_from_slice(&写头(&format!("{顶层}/{相对}"), 数据.len(), false));
        tar.extend_from_slice(&数据);
        let 余 = 数据.len() % 512;
        if 余 != 0 {
            tar.extend_from_slice(&vec![0u8; 512 - 余]);
        }
    }
    tar.extend_from_slice(&vec![0u8; 1024]); // 两个全零块 = 结束
    let gz = crate::zip::gzip_stored(&tar);
    fs::write(输出, gz).map_err(|e| format!("写「{}」失败：{e}", 输出.display()))?;
    Ok(())
}

// ---------------------------------------------------------------------------
// 收集 / 解包
// ---------------------------------------------------------------------------

fn 要进包(源: &Path, 出: &Path) -> Vec<String> {
    fn 走(d: &Path, 源: &Path, 出: &Path, 结果: &mut Vec<String>) {
        let rd = match fs::read_dir(d) {
            Ok(v) => v,
            Err(_) => return,
        };
        let mut 子们: Vec<PathBuf> = rd.filter_map(|e| e.ok()).map(|e| e.path()).collect();
        子们.sort();
        for p in 子们 {
            if p.is_dir() {
                // `--出` 若在源目录里，别把自己打进去（否则越打越大）
                if 同路径(&p, 出) {
                    continue;
                }
                走(&p, 源, 出, 结果);
            } else if p.is_file() {
                if p.file_name().map(|n| n == "打包.json").unwrap_or(false)
                    && 同路径(d, 源)
                {
                    continue; // 配置是打包的输入，不是程序的一部分
                }
                结果.push(p.display().to_string());
            }
        }
    }
    fn 同路径(a: &Path, b: &Path) -> bool {
        match (fs::canonicalize(a), fs::canonicalize(b)) {
            (Ok(x), Ok(y)) => x == y,
            _ => a == b,
        }
    }
    let mut 结果 = Vec::new();
    走(源, 源, 出, &mut 结果);
    结果.sort_by(|a, b| a.as_bytes().cmp(b.as_bytes()));
    结果
}

fn 解到(数据: &[u8], 目录: &Path) -> Result<(), String> {
    for (名, bytes) in crate::zip_read_all(数据)? {
        if 名.ends_with('/') {
            continue;
        }
        crate::zip_entry_name_ok(&名)?;
        let 全 = 目录.join(名.replace('/', std::path::MAIN_SEPARATOR_STR));
        if let Some(父) = 全.parent() {
            fs::create_dir_all(父).map_err(|e| format!("建目录失败：{e}"))?;
        }
        fs::write(&全, bytes).map_err(|e| format!("写「{}」失败：{e}", 全.display()))?;
    }
    Ok(())
}

fn 拷树(从: &Path, 到: &Path) -> Result<(), String> {
    fs::create_dir_all(到).map_err(|e| format!("建目录「{}」失败：{e}", 到.display()))?;
    for (相对, 全) in 收集(从, "")? {
        let 目标 = 到.join(相对.replace('/', std::path::MAIN_SEPARATOR_STR));
        if let Some(父) = 目标.parent() {
            fs::create_dir_all(父).map_err(|e| format!("建目录失败：{e}"))?;
        }
        fs::copy(&全, &目标).map_err(|e| format!("复制「{}」失败：{e}", 全.display()))?;
    }
    Ok(())
}

/// M288：清单里那三个「向导键」（许可 / 组件 / 开始菜单组）+ 显示名。
///
/// 打包成一个小结构而不是再摊成四个参数 —— `打一个包` 的参数已经 11 个了，
/// 再摊四个之后调用点会变成「第 5 个空字符串是什么」的猜谜。
#[derive(Default, Clone)]
struct 向导参 {
    显示名: String,
    许可: String,
    /// 命令行简写：`名[=前缀][@默认]`，逗号分隔（见 `解析组件简写`）
    组件: String,
    /// `打包.json` 里的完整形态：`(名字, 说明, 默认, 前缀)` —— 它比简写多一个
    /// 「说明」（界面上那一行小字），所以单独存一份，**有它就盖掉简写**。
    组件表: Vec<(String, String, bool, String)>,
    开始菜单组: String,
}

/// `--组件 文档=docs,示例=examples@否` → `[{名字, 前缀, 默认}]`。
///
/// 口径与 Python `_解析组件` 一致：不写前缀就用**名字本身**（`--组件 docs`
/// 意思是「`docs/` 这个目录可选」）—— 中文名推不出目录名，只能这么定。
fn 解析组件简写(文: &str) -> Vec<(String, String, bool)> {
    let mut 出 = Vec::new();
    for 段 in 文.split(',') {
        let mut 段 = 段.trim();
        if 段.is_empty() {
            continue;
        }
        let mut 默认 = true;
        if let Some((前, 后)) = 段.split_once('@') {
            段 = 前.trim();
            let 后 = 后.trim().to_lowercase();
            默认 = matches!(后.as_str(), "真" | "yes" | "true" | "1" | "是");
        }
        let (名, 前) = match 段.split_once('=') {
            Some((a, b)) => (a.trim(), b.trim()),
            None => (段, 段),
        };
        if 名.is_empty() {
            continue;
        }
        出.push((名.to_string(), 前.to_string(), 默认));
    }
    出
}

/// 打包的选项字典（`打一个包` 与自定义适配器的「基线清单」共用）。
#[allow(clippy::too_many_arguments)]
fn 打包选项(基础: &str, 名字: &str, 向导: &向导参, 版本: &str, 入口: &str,
            平台值: &str, 带运行时: bool, 引擎: &str, 关联: &[(String, String)]) -> Val {
    let mut 对 = vec![
        (Val::Str("名字".into()), Val::Str(名字.to_string().into())),
        (Val::Str("版本".into()), Val::Str(版本.to_string().into())),
        (Val::Str("平台".into()), Val::Str(平台值.to_string().into())),
        (Val::Str("入口".into()), Val::Str(入口.to_string().into())),
        (Val::Str("基础".into()), Val::Str(基础.to_string().into())),
    ];
    if !向导.显示名.is_empty() {
        对.push((Val::Str("显示名".into()), Val::Str(向导.显示名.clone().into())));
    }
    if !向导.许可.is_empty() {
        对.push((Val::Str("许可".into()), Val::Str(向导.许可.clone().into())));
    }
    if !向导.组件表.is_empty() {
        let 列: Vec<Val> = 向导
            .组件表
            .iter()
            .map(|(名, 说明, 默认, 前)| {
                crate::dict_new(vec![
                    (Val::Str("名字".into()), Val::Str(名.as_str().into())),
                    (Val::Str("说明".into()), Val::Str(说明.as_str().into())),
                    (Val::Str("默认".into()), Val::Bool(*默认)),
                    (Val::Str("前缀".into()), Val::Str(前.as_str().into())),
                ])
            })
            .collect();
        对.push((Val::Str("组件".into()), crate::list_new(列)));
    } else if !向导.组件.is_empty() {
        let 列: Vec<Val> = 解析组件简写(&向导.组件)
            .into_iter()
            .map(|(名, 前, 默认)| {
                crate::dict_new(vec![
                    (Val::Str("名字".into()), Val::Str(名.into())),
                    (Val::Str("前缀".into()), Val::Str(前.into())),
                    (Val::Str("默认".into()), Val::Bool(默认)),
                ])
            })
            .collect();
        对.push((Val::Str("组件".into()), crate::list_new(列)));
    }
    if !向导.开始菜单组.is_empty() {
        对.push((
            Val::Str("开始菜单组".into()),
            Val::Str(向导.开始菜单组.clone().into()),
        ));
    }
    if !关联.is_empty() {
        let 项们: Vec<Val> = 关联
            .iter()
            .map(|(e, d)| {
                crate::dict_new(vec![
                    (Val::Str("扩展名".into()), Val::Str(e.as_str().into())),
                    (Val::Str("说明".into()), Val::Str(d.as_str().into())),
                ])
            })
            .collect();
        对.push((Val::Str("关联".into()), crate::list_new(项们)));
    }
    if 带运行时 {
        对.push((Val::Str("运行时".into()), Val::Bool(true)));
        if !引擎.is_empty() {
            对.push((Val::Str("引擎".into()), Val::Str(引擎.to_string().into())));
        }
    }
    crate::dict_new(对)
}

/// 打一个包（调语言层那份实现，`基础` = 暂存目录，来源 = 暂存里的显式文件列表）。
#[allow(clippy::too_many_arguments)]
fn 打一个包(文件们: &[String], 暂存: &str, 临时: &Path, 名字: &str, 向导: &向导参,
            版本: &str, 入口: &str, 平台值: &str, 带运行时: bool,
            引擎: &str, 关联: &[(String, String)]) -> Result<String, JishiError> {
    let 列表 = crate::list_new(
        文件们.iter().map(|p| Val::Str(p.clone().into())).collect(),
    );
    let 选项 = 打包选项(暂存, 名字, 向导, 版本, 入口, 平台值, 带运行时, 引擎, 关联);
    crate::stdlib::pack::建包(&列表, &临时.display().to_string(), Some(&选项))
}

// ---------------------------------------------------------------------------
// M290：Inno Setup 这条路已经拆掉
// ---------------------------------------------------------------------------
//
// 0.3.x 的「向导版」靠第三方编译器（Inno Setup）：找它、把一份模板的占位符换成
// 真值、编出 setup.exe、再塞进存根壳当载荷。
// M200 起自研向导（`jishi-pack-stub` + `packstub/向导.rs`）已经能选目录、加 PATH、
// 升级、修改 / 修复 —— 两套并存只会「两套都不全」，M290 把 Inno 那一整段删了。
//
// 🔴 **读老包的能力保留**：0.3.8 及更早的用户装的是 Inno 版（载荷里是
//    `__installer__.exe`、卸载器叫 `unins000.exe`）。`packstub` 认这两种形态的代码
//    **一个字节都没动** —— 那是「读旧安装」，不是「用 Inno」（`test_m283` 钉着）。

fn 找存根() -> String {
    let 名 = if cfg!(windows) { "jishi-pack-stub.exe" } else { "jishi-pack-stub" };
    let mut 候选: Vec<PathBuf> = Vec::new();
    if let Ok(自己) = std::env::current_exe() {
        if let Some(父) = 自己.parent() {
            候选.push(父.join(名));
        }
    }
    // 开发时的位置（仓库里）
    if let Ok(自己) = std::env::current_exe() {
        for 上 in 自己.ancestors().skip(1).take(5) {
            候选.push(上.join("rust").join("target").join("release").join(名));
        }
    }
    for p in 候选 {
        if p.is_file() {
            return p.display().to_string();
        }
    }
    String::new()
}

// ---------------------------------------------------------------------------
// M313：目标适配器（开放打包契约）
//
// 内置四类（便携 / 安装包 / 应用 / 压缩包）与自定义目标走同一套流程：
//   · 驱动先把程序文件复制成「规范化暂存目录」、算一份基线清单.json；
//   · 每个目标适配器在临时「候选出」里产出，并声明产物相对路径；
//   · 全部成功且校验通过后，才把声明的产物落到真正的 `--出`（失败不留半成品）；
//   · 自定义适配器可越界写盘 / 改源目录 / 产不出带清单的包 —— 一律拒绝。
// ---------------------------------------------------------------------------

#[derive(Clone)]
enum 适配器形 {
    脚本(String),
    命令(Vec<String>),
}

#[derive(Clone)]
struct 自定义适配器 {
    名字: String,
    形: 适配器形,
    #[allow(dead_code)]
    说明: String,
}

/// 解析注册表（`打包.json` 的 `适配器` 或本地适配器文件；都是 `{目标名: 描述}`）。
fn 解析适配器表(
    j: &crate::json::Json,
    出处: &str,
    出: &mut BTreeMap<String, 自定义适配器>,
) -> Result<(), String> {
    let Some(tab) = j.as_obj() else {
        return Err(format!("「{出处}」里的「适配器」要是一个对象（目标名 → 适配器描述）"));
    };
    for (原名, v) in tab {
        let 名 = 原名.trim();
        if 名.is_empty() {
            return Err(format!("「{出处}」的「适配器」里有空的目标名"));
        }
        if 全部类型.contains(&名) {
            return Err(format!(
                "「{名}」是内置目标（{}），不能在「{出处}」里重定义",
                全部类型.join("、")
            ));
        }
        let Some(描) = v.as_obj() else {
            return Err(format!(
                "「{出处}」的适配器「{名}」要是一个对象（例如 {{\"脚本\": \"工具/我的目标.jsh\"}}）"
            ));
        };
        let 说明 = 描.get("说明").and_then(|x| x.as_str()).unwrap_or("").to_string();
        let 脚本 = match 描.get("脚本") {
            None => None,
            Some(x) => match x.as_str() {
                Some(t) => Some(t.trim().to_string()),
                None => {
                    return Err(format!(
                        "「{出处}」的适配器「{名}」的「脚本」要是一个文本（.jsh 相对路径）"
                    ))
                }
            },
        };
        let 命令 = match 描.get("命令") {
            None => None,
            Some(x) => match x.as_array() {
                Some(a) => {
                    let mut v2 = Vec::new();
                    for it in a {
                        match it.as_str() {
                            Some(t) => v2.push(t.to_string()),
                            None => {
                                return Err(format!(
                                    "「{出处}」的适配器「{名}」的「命令」要是一个字符串列表"
                                ))
                            }
                        }
                    }
                    Some(v2)
                }
                None => {
                    return Err(format!(
                        "「{出处}」的适配器「{名}」的「命令」要是一个字符串列表（例如 [\"python\", \"工具/x.py\"]）"
                    ))
                }
            },
        };
        let 形 = match (脚本, 命令) {
            (Some(t), None) if !t.is_empty() => 适配器形::脚本(t),
            (None, Some(c)) if !c.is_empty() => 适配器形::命令(c),
            (Some(_), Some(_)) => {
                return Err(format!("「{出处}」的适配器「{名}」不能同时写「脚本」和「命令」"))
            }
            _ => {
                return Err(format!(
                    "「{出处}」的适配器「{名}」要么写「脚本」（.jsh 相对路径），要么写「命令」（字符串列表）"
                ))
            }
        };
        出.insert(名.to_string(), 自定义适配器 { 名字: 名.to_string(), 形, 说明 });
    }
    Ok(())
}

fn 读适配器文件(路径: &Path, 出: &mut BTreeMap<String, 自定义适配器>) -> Result<(), String> {
    let 文本 = fs::read_to_string(路径)
        .map_err(|e| format!("读适配器配置「{}」失败：{e}", 路径.display()))?;
    let j = crate::json::parse(&文本)
        .map_err(|e| format!("适配器配置「{}」不是有效 JSON：{e}", 路径.display()))?;
    if j.as_obj().is_none() {
        return Err(format!(
            "适配器配置「{}」要是一个对象（目标名 → 适配器描述）",
            路径.display()
        ));
    }
    解析适配器表(&j, &路径.display().to_string(), 出)
}

fn 默认本地适配器路径() -> Option<PathBuf> {
    let home = std::env::var("HOME")
        .ok()
        .filter(|s| !s.is_empty())
        .or_else(|| std::env::var("USERPROFILE").ok().filter(|s| !s.is_empty()))?;
    let p = PathBuf::from(home).join(".jishi-pack").join("适配器.json");
    if p.is_file() { Some(p) } else { None }
}

/// 把源目录的文件复制进「规范化暂存目录」（相对路径原样保留）。
fn 造暂存(源: &str, 文件们: &[String], 暂存: &Path) -> Result<Vec<String>, String> {
    let 源斜 = 源.replace('\\', "/").trim_end_matches('/').to_string();
    let mut 出 = Vec::with_capacity(文件们.len());
    for f in 文件们 {
        let f斜 = f.replace('\\', "/");
        let rel = f斜
            .strip_prefix(&format!("{源斜}/"))
            .ok_or_else(|| format!("「{f}」不在源目录「{源}」里"))?;
        let 目标 = 暂存.join(rel.replace('/', std::path::MAIN_SEPARATOR_STR));
        if let Some(父) = 目标.parent() {
            fs::create_dir_all(父).map_err(|e| format!("建暂存目录失败：{e}"))?;
        }
        fs::copy(f, &目标).map_err(|e| format!("复制「{f}」到暂存失败：{e}"))?;
        出.push(目标.display().to_string());
    }
    Ok(出)
}

fn 树快照(根: &Path) -> BTreeMap<String, (bool, u64, u128)> {
    fn 走(d: &Path, 根: &Path, 出: &mut BTreeMap<String, (bool, u64, u128)>) {
        let Ok(rd) = fs::read_dir(d) else { return };
        let mut 子们: Vec<PathBuf> = rd.filter_map(|e| e.ok()).map(|e| e.path()).collect();
        子们.sort();
        for p in 子们 {
            let Ok(m) = fs::symlink_metadata(&p) else { continue };
            let rel = p
                .strip_prefix(根)
                .ok()
                .map(|r| r.to_string_lossy().replace('\\', "/"))
                .unwrap_or_default();
            if m.is_dir() {
                出.insert(rel, (true, 0, 0));
                走(&p, 根, 出);
            } else if m.is_file() {
                let mt = m
                    .modified()
                    .ok()
                    .and_then(|t| t.duration_since(std::time::UNIX_EPOCH).ok())
                    .map(|d| d.as_nanos())
                    .unwrap_or(0);
                出.insert(rel, (false, m.len(), mt));
            }
        }
    }
    let mut m = BTreeMap::new();
    走(根, 根, &mut m);
    m
}

fn 快照差异(
    a: &BTreeMap<String, (bool, u64, u128)>,
    b: &BTreeMap<String, (bool, u64, u128)>,
) -> Option<String> {
    for (k, va) in a {
        match b.get(k) {
            None => return Some(format!("删除了「{k}」")),
            Some(vb) if va != vb => return Some(format!("改动了「{k}」")),
            _ => {}
        }
    }
    for k in b.keys() {
        if !a.contains_key(k) {
            return Some(format!("新增了「{k}」"));
        }
    }
    None
}

fn 写选项json(
    路径: &Path,
    目标: &str,
    项目: &str,
    暂存: &str,
    清单: &str,
    出: &str,
    结果: &str,
    名字: &str,
    显示名: &str,
    版本: &str,
    入口: &str,
) -> Result<(), String> {
    let esc = crate::jsonw::esc;
    let 文 = format!(
        "{{\n  \"名字\": {},\n  \"显示名\": {},\n  \"版本\": {},\n  \"入口\": {},\n  \"平台\": \"\",\n  \"目标\": {},\n  \"项目\": {},\n  \"暂存\": {},\n  \"清单\": {},\n  \"出\": {},\n  \"结果\": {}\n}}\n",
        esc(名字), esc(显示名), esc(版本), esc(入口), esc(目标), esc(项目), esc(暂存), esc(清单), esc(出), esc(结果)
    );
    fs::write(路径, 文).map_err(|e| format!("写适配器选项失败：{e}"))
}

/// 启动自定义适配器（`.jsh` 脚本或外部命令）。协议参数原样附在末尾。
fn 跑自定义适配器(
    适配: &自定义适配器,
    源: &str,
    协议参: &[String],
    工作: &Path,
) -> Result<(), String> {
    let mut c = match &适配.形 {
        适配器形::脚本(相) => {
            if 相.is_empty() || Path::new(相).is_absolute() {
                return Err(format!(
                    "适配器「{}」的脚本要写项目目录里的相对路径：{相}",
                    适配.名字
                ));
            }
            let 源规范 = fs::canonicalize(源).map_err(|e| format!("读项目目录失败：{e}"))?;
            let 规范 = fs::canonicalize(Path::new(源).join(相))
                .map_err(|_| format!("适配器「{}」的脚本「{相}」找不到", 适配.名字))?;
            if !规范.starts_with(&源规范) {
                return Err(format!(
                    "适配器「{}」的脚本「{相}」不在项目目录里",
                    适配.名字
                ));
            }
            if !规范.is_file() {
                return Err(format!("适配器「{}」的脚本「{相}」不是文件", 适配.名字));
            }
            let 规范文 = 规范.display().to_string();
            let 规范文 = 规范文.strip_prefix(r"\\?\").unwrap_or(&规范文).to_string();
            let exe = std::env::current_exe().map_err(|e| format!("找不到当前可执行文件：{e}"))?;
            let mut cmd = Command::new(exe);
            cmd.arg(&规范文);
            cmd
        }
        适配器形::命令(命令们) => {
            let 程序 = &命令们[0];
            let 可执 = if Path::new(程序).is_absolute() {
                PathBuf::from(程序)
            } else if 程序.contains('/') || 程序.contains('\\') {
                Path::new(源).join(程序)
            } else {
                PathBuf::from(程序)
            };
            let mut cmd = Command::new(可执);
            cmd.args(&命令们[1..]);
            cmd
        }
    };
    c.args(协议参);
    c.current_dir(工作);
    let 产物 = c
        .output()
        .map_err(|e| format!("适配器「{}」起动失败：{e}", 适配.名字))?;
    if !产物.status.success() {
        let 码 = 产物
            .status
            .code()
            .map(|x| x.to_string())
            .unwrap_or_else(|| "异常终止".to_string());
        let 错文 = String::from_utf8_lossy(&产物.stderr);
        let 文 = if 错文.trim().is_empty() {
            String::from_utf8_lossy(&产物.stdout).to_string()
        } else {
            错文.trim().to_string()
        };
        let 摘: String = 文.chars().take(400).collect();
        return Err(format!("适配器「{}」失败（退出码 {码}）：{摘}", 适配.名字));
    }
    Ok(())
}

/// 自定义适配器的工作目录里只能有「候选出 / 工作 / 结果.json / 选项.json」。
fn 查越界写盘(工作根: &Path, 允许: &[&str], 名: &str) -> Result<(), String> {
    let rd = fs::read_dir(工作根).map_err(|e| format!("读工作目录失败：{e}"))?;
    let mut 多出: Vec<String> = Vec::new();
    for e in rd.flatten() {
        let n = e.file_name().to_string_lossy().to_string();
        if !允许.iter().any(|a| *a == n) {
            多出.push(n);
        }
    }
    if !多出.is_empty() {
        多出.sort();
        return Err(format!(
            "适配器「{名}」越界写盘：在「--出」之外写了「{}」—— 产物只能落在 --出 里",
            多出.join("、")
        ));
    }
    Ok(())
}

fn 规范化相对输出路径(p: &str) -> Result<String, String> {
    let s = p.trim().replace('\\', "/");
    if s.is_empty() {
        return Err("路径是空的".into());
    }
    if s.starts_with('/') || s.contains(':') {
        return Err("必须是相对 --出 的路径（不能是绝对路径或带盘符）".into());
    }
    for seg in s.split('/') {
        if seg.is_empty() || seg == "." || seg == ".." {
            return Err("不能包含「..」「.」或空路径段".into());
        }
    }
    Ok(s)
}

fn 读适配器结果(
    名: &str,
    结果路径: &Path,
    候选出: &Path,
) -> Result<Vec<(String, String, PathBuf)>, String> {
    let 文本 = fs::read_to_string(结果路径).map_err(|_| {
        format!(
            "适配器「{名}」没有写结果文件「{}」（要按协议用 --结果 写 {{\"产物\": [...]}}）",
            结果路径.display()
        )
    })?;
    let j = crate::json::parse(&文本)
        .map_err(|e| format!("适配器「{名}」的结果文件不是有效 JSON：{e}"))?;
    let Some(项们) = j.get("产物").and_then(|v| v.as_array()) else {
        return Err(format!(
            "适配器「{名}」的结果要写成 {{\"产物\": [\"相对路径\", ...]}}"
        ));
    };
    if 项们.is_empty() {
        return Err(format!("适配器「{名}」没有产出任何产物（「产物」是空的）"));
    }
    let 根canon = fs::canonicalize(候选出).map_err(|e| format!("读候选输出目录失败：{e}"))?;
    let mut 出: Vec<(String, String, PathBuf)> = Vec::new();
    let mut 通过包数 = 0usize;
    for it in 项们 {
        let (路径文, 类) = match it {
            crate::json::Json::Str(t) => (t.clone(), 名.to_string()),
            obj if obj.as_obj().is_some() => {
                let p = obj
                    .get("路径")
                    .and_then(|v| v.as_str())
                    .ok_or_else(|| format!("适配器「{名}」的结果里有一条缺「路径」"))?;
                let c = obj.get("类").and_then(|v| v.as_str()).unwrap_or(名);
                (p.to_string(), c.to_string())
            }
            _ => {
                return Err(format!(
                    "适配器「{名}」的结果里有一条不认识（要相对路径文本，或 {{\"路径\": ..., \"类\": ...}}）"
                ))
            }
        };
        let 相对 = 规范化相对输出路径(&路径文)
            .map_err(|e| format!("适配器「{名}」的产物路径「{路径文}」不合法：{e}"))?;
        let 全 = 候选出.join(相对.replace('/', std::path::MAIN_SEPARATOR_STR));
        if !全.exists() {
            return Err(format!(
                "适配器「{名}」报告了产物「{相对}」，但「--出」里没有这个文件"
            ));
        }
        let 实canon = fs::canonicalize(&全).map_err(|e| format!("读产物「{相对}」失败：{e}"))?;
        if !实canon.starts_with(&根canon) {
            return Err(format!(
                "适配器「{名}」的产物「{相对}」跑到了「--出」之外"
            ));
        }
        if 全.is_file() && 相对.to_lowercase().ends_with(".zip") {
            let (通过, 问题们, _) = crate::stdlib::pack::校验包(&全.display().to_string());
            if !通过 {
                return Err(format!(
                    "适配器「{名}」的包「{相对}」没通过打包校验：{}",
                    问题们.join("；")
                ));
            }
            通过包数 += 1;
        }
        出.push((类, 相对, 全));
    }
    if 通过包数 == 0 {
        return Err(format!(
            "适配器「{名}」没有产出带「清单.json」的合法包（无清单产物被拒）—— 自定义目标至少要产出一个 打包.校验 能过的 zip 包"
        ));
    }
    Ok(出)
}

fn 用法() -> String {
    "用法：jishi 打包 [目录] [--出 目录] [--名字 X] [--显示名 X] [--版本 X] [--入口 X]\n\
     \x20    [--许可 路径] [--组件 名=前缀[@默认]] [--开始菜单组 名]\n\
     \x20               [--存根 路径] [--目标 便携,安装包,应用,压缩包,自定义目标]\n\
     \x20               [--适配器 本地适配器文件] [--安装器 自研] [--安静]\n\
     \x20\n\
     \x20内置目标：便携、安装包、应用、压缩包；自定义目标在 打包.json 的「适配器」\n\
     \x20或本地适配器文件（--适配器 / JISHI_PACK_ADAPTERS / ~/.jishi-pack/适配器.json）里注册。\n"
        .to_string()
}

// ---------------------------------------------------------------------------

pub fn run_pack(argv: &[String]) -> ExitCode {
    let mut 目录 = ".".to_string();
    let (mut 出, mut 名字, mut 版本, mut 入口, mut 存根, mut 目标们) =
        (String::new(), String::new(), String::new(), String::new(), String::new(),
         String::new());
    let mut 向导 = 向导参::default();
    let mut 安静 = false;
    let mut 带运行时 = false;
    let mut 引擎 = String::new();
    let mut 安装器 = "自研".to_string();
    let mut 关联: Vec<(String, String)> = Vec::new();
    let mut 本地适配器 = String::new();
    let mut i = 0;
    while i < argv.len() {
        let a = argv[i].as_str();
        let 取值 = |i: &mut usize| -> String {
            *i += 1;
            argv.get(*i).cloned().unwrap_or_default()
        };
        match a {
            "--出" | "--out" => 出 = 取值(&mut i),
            "--名字" | "--name" => 名字 = 取值(&mut i),
            "--显示名" | "--display-name" => 向导.显示名 = 取值(&mut i),
            "--许可" | "--license" => 向导.许可 = 取值(&mut i),
            "--组件" | "--components" => 向导.组件 = 取值(&mut i),
            "--开始菜单组" | "--start-menu" => 向导.开始菜单组 = 取值(&mut i),
            "--版本" | "--version" => 版本 = 取值(&mut i),
            "--入口" | "--entry" => 入口 = 取值(&mut i),
            "--存根" | "--stub" => 存根 = 取值(&mut i),
            "--目标" | "--targets" => 目标们 = 取值(&mut i),
            "--适配器" | "--adapter" => 本地适配器 = 取值(&mut i),
            "--安静" | "-q" | "--quiet" => 安静 = true,
            "--安装器" | "--installer" => 安装器 = 取值(&mut i),
            "--关联" | "--assoc" => {
                let 值 = 取值(&mut i);
                for 段 in 值.split(',') {
                    let 名 = 段.trim().to_lowercase();
                    if 名.is_empty() {
                        continue;
                    }
                    let 名 = if 名.starts_with('.') { 名 } else { format!(".{名}") };
                    if !关联.iter().any(|(e, _)| *e == 名) {
                        关联.push((名, "基石程序".to_string()));
                    }
                }
            }
            "--自带运行时" | "--with-runtime" => 带运行时 = true,
            "--引擎" | "--engine" => 引擎 = 取值(&mut i),
            "-h" | "--help" => {
                print!("{}", 用法());
                return ExitCode::SUCCESS;
            }
            _ if a.starts_with('-') => {
                eprintln!("错误：不认识这个参数「{a}」\n{}", 用法());
                return ExitCode::from(2);
            }
            _ => 目录 = a.to_string(),
        }
        i += 1;
    }

    let 源 = match fs::canonicalize(&目录) {
        Ok(p) => {
            let s = p.display().to_string();
            match s.strip_prefix(r"\\?\") {
                Some(rest) => rest.to_string(),
                None => s,
            }
        }
        Err(_) => {
            eprintln!("错误：「{目录}」不是目录");
            return ExitCode::from(2);
        }
    };
    if !Path::new(&源).is_dir() {
        eprintln!("错误：「{目录}」不是目录");
        return ExitCode::from(2);
    }
    let 源 = 源.trim_end_matches(['/', '\\']).to_string();

    // 配置：`打包.json`（命令行优先）
    let mut 项目适配器: BTreeMap<String, 自定义适配器> = BTreeMap::new();
    if let Ok(文本) = fs::read_to_string(Path::new(&源).join("打包.json")) {
        if let Ok(j) = crate::json::parse(&文本) {
            let 取 = |k: &str| j.get(k).and_then(|v| v.as_str()).unwrap_or("").to_string();
            if 名字.is_empty() {
                名字 = 取("名字");
            }
            if 向导.显示名.is_empty() {
                向导.显示名 = 取("显示名");
            }
            if 向导.许可.is_empty() {
                向导.许可 = 取("许可");
            }
            if 向导.开始菜单组.is_empty() {
                向导.开始菜单组 = 取("开始菜单组");
            }
            if 向导.组件表.is_empty() {
                if let Some(列) = j.get("组件").and_then(|v| v.as_array()) {
                    向导.组件表 = 列
                        .iter()
                        .filter_map(|x| {
                            let 名 = x.get("名字").and_then(|v| v.as_str())?.trim().to_string();
                            if 名.is_empty() {
                                return None;
                            }
                            let 前 = x
                                .get("前缀")
                                .and_then(|v| v.as_str())
                                .unwrap_or(&名)
                                .trim()
                                .replace('\\', "/")
                                .trim_matches('/')
                                .to_string();
                            Some((
                                名,
                                x.get("说明").and_then(|v| v.as_str()).unwrap_or("").to_string(),
                                x.get("默认").and_then(|v| v.as_bool()).unwrap_or(true),
                                前,
                            ))
                        })
                        .collect();
                }
            }
            if 版本.is_empty() {
                版本 = 取("版本");
            }
            if 入口.is_empty() {
                入口 = 取("入口");
            }
            if !带运行时 {
                带运行时 = j.get("运行时").and_then(|v| v.as_bool()).unwrap_or(false);
            }
            if 引擎.is_empty() {
                引擎 = 取("引擎");
            }
            if 关联.is_empty() {
                if let Some(jv) = j.get("关联") {
                    match jv {
                        crate::json::Json::Obj(m) => {
                            for (k, v) in m {
                                let 说 = v.as_str().unwrap_or("基石程序").to_string();
                                关联.push((k.to_lowercase(), 说));
                            }
                        }
                        crate::json::Json::Arr(a) => {
                            for it in a {
                                if let Some(s) = it.as_str() {
                                    let 名 = s.trim().to_lowercase();
                                    if !名.is_empty() {
                                        关联.push((名, "基石程序".to_string()));
                                    }
                                }
                            }
                        }
                        _ => {}
                    }
                }
            }
            if let Some(jv) = j.get("适配器") {
                if let Err(e) = 解析适配器表(jv, &format!("{源}/打包.json"), &mut 项目适配器) {
                    eprintln!("错误：{e}");
                    return ExitCode::from(2);
                }
            }
        }
    }
    if 名字.is_empty() {
        名字 = 文件名(&源);
    }
    if 版本.is_empty() {
        版本 = "0.0.0".to_string();
    }
    if 出.is_empty() {
        出 = format!("{源}/_出");
    }
    if 存根.is_empty() {
        存根 = 找存根();
    } else if !Path::new(&存根).is_file() {
        eprintln!("错误：找不到自解压存根「{存根}」");
        return ExitCode::from(2);
    }

    // M313：自定义目标注册表（项目 `打包.json` 覆盖本地；本地文件优先级：
    // --适配器 > 环境变量 JISHI_PACK_ADAPTERS > 用户目录默认文件）
    let mut 适配器们: BTreeMap<String, 自定义适配器> = BTreeMap::new();
    let 本地加载: Result<(), String> = (|| -> Result<(), String> {
        if !本地适配器.is_empty() {
            let p = PathBuf::from(&本地适配器);
            if !p.is_file() {
                return Err(format!("找不到适配器配置文件「{}」", p.display()));
            }
            return 读适配器文件(&p, &mut 适配器们);
        }
        if let Ok(环境p) = std::env::var("JISHI_PACK_ADAPTERS") {
            let 文 = 环境p.trim();
            if !文.is_empty() {
                let p = PathBuf::from(文);
                if !p.is_file() {
                    return Err(format!("找不到适配器配置文件「{}」", p.display()));
                }
                return 读适配器文件(&p, &mut 适配器们);
            }
        }
        if let Some(p) = 默认本地适配器路径() {
            return 读适配器文件(&p, &mut 适配器们);
        }
        Ok(())
    })();
    if let Err(e) = 本地加载 {
        eprintln!("错误：{e}");
        return ExitCode::from(2);
    }
    for (k, v) in 项目适配器 {
        适配器们.insert(k, v);
    }

    let mut 要哪些: Vec<String> = if 目标们.is_empty() {
        全部类型.iter().map(|s| s.to_string()).collect()
    } else {
        目标们.split(',').map(|s| s.trim().to_string()).filter(|s| !s.is_empty()).collect()
    };
    let mut 已知们: Vec<String> = 全部类型.iter().map(|s| s.to_string()).collect();
    for k in 适配器们.keys() {
        已知们.push(k.clone());
    }
    for t in &要哪些 {
        if !已知们.iter().any(|x| x == t) {
            eprintln!("错误：不认识的产物类型「{t}」（认：{}）", 已知们.join("、"));
            return ExitCode::from(2);
        }
    }
    if 要哪些.iter().any(|t| t == "安装包") && 存根.is_empty() {
        eprintln!("错误：出 Windows 安装包要 `jishi-pack-stub`，没找到。\
                   用 --存根 指给它，或者 `--目标` 里去掉「安装包」。");
        return ExitCode::from(2);
    }
    match 安装器.as_str() {
        "自研" => {}
        "inno" => {
            eprintln!("错误：0.4 起不再支持 Inno Setup（`--安装器 inno`）——");
            eprintln!("　　 自研安装器已经自带向导（选目录 / 加 PATH / 升级 / 修改 / 修复），");
            eprintln!("　　 去掉这个开关就是它。要出安装包还得有 `jishi-pack-stub`（--存根）。");
            return ExitCode::from(2);
        }
        other => {
            eprintln!("错误：不认识的安装器「{other}」（只有「自研」一种）");
            return ExitCode::from(2);
        }
    }
    let mut 警告: Vec<String> = Vec::new();
    if 要哪些.iter().any(|t| t == "应用") && 入口.is_empty() {
        要哪些.retain(|t| t != "应用");
        警告.push("没有「入口」，出不了 .app（macOS 靠 Info.plist 里的入口启动）".to_string());
    }

    let 文件们 = 要进包(Path::new(&源), Path::new(&出));
    if 文件们.is_empty() {
        eprintln!("错误：「{源}」里没有文件");
        return ExitCode::from(2);
    }
    if !入口.is_empty() && !Path::new(&源).join(&入口).is_file() {
        eprintln!(
            "错误：入口「{入口}」不在「{源}」里 —— 装上之后双击会「找不到文件」。\n　　 \
             要么把 {入口} 放进这个目录，要么把 --入口 写成目录里真有的那个文件。");
        return ExitCode::from(2);
    }
    if let Err(e) = fs::create_dir_all(&出) {
        eprintln!("错误：建输出目录「{出}」失败：{e}");
        return ExitCode::FAILURE;
    }
    let 出 = match fs::canonicalize(&出) {
        Ok(p) => {
            let s = p.display().to_string();
            s.strip_prefix(r"\\?\").unwrap_or(&s).to_string()
        }
        Err(_) => 出.clone(),
    };

    let 临时 = std::env::temp_dir().join(format!("jishi-pack-{}", std::process::id()));
    let _ = fs::remove_dir_all(&临时);
    let 暂存 = 临时.join("暂存");
    let 内置 = 临时.join("内置");
    let 内置出 = 内置.join("出");
    let 输入 = 临时.join("输入");
    for d in [&暂存, &内置出, &输入] {
        if let Err(e) = fs::create_dir_all(d) {
            let _ = fs::remove_dir_all(&临时);
            eprintln!("错误：建临时目录失败：{e}");
            return ExitCode::FAILURE;
        }
    }
    let 暂存文件们 = match 造暂存(&源, &文件们, &暂存) {
        Ok(v) => v,
        Err(e) => {
            let _ = fs::remove_dir_all(&临时);
            eprintln!("错误：{e}");
            return ExitCode::FAILURE;
        }
    };
    let 暂存串 = 暂存.display().to_string();
    let 清单路径 = 输入.join("清单.json");
    let 清单路径串 = 清单路径.display().to_string();
    let 基准选项 = 打包选项(&暂存串, &名字, &向导, &版本, &入口, "", 带运行时, &引擎, &关联);
    match crate::stdlib::pack::清单文本从目录(&暂存串, Some(&基准选项)) {
        Ok(文) => {
            if let Err(e) = fs::write(&清单路径, 文) {
                let _ = fs::remove_dir_all(&临时);
                eprintln!("错误：写基线清单失败：{e}");
                return ExitCode::FAILURE;
            }
        }
        Err(e) => {
            let _ = fs::remove_dir_all(&临时);
            eprintln!("错误：{}", e.message);
            return ExitCode::FAILURE;
        }
    }
    let 源快照 = 树快照(Path::new(&源));

    let mut 产记录: Vec<(String, String, PathBuf)> = Vec::new();
    let 构建: Result<(), String> = (|| -> Result<(), String> {
        for (idx, t) in 要哪些.iter().enumerate() {
            match t.as_str() {
                "便携" => {
                    let 包 = 打一个包(&暂存文件们, &暂存串, &内置, &名字, &向导, &版本,
                         &入口, 平台("便携"), 带运行时, &引擎, &关联)
                        .map_err(|e| e.message)?;
                    let 名 = 文件名(&包);
                    let 目标 = 内置出.join(&名);
                    fs::copy(&包, &目标).map_err(|e| format!("复制便携包失败：{e}"))?;
                    产记录.push(("便携".to_string(), 名, 目标));
                }
                "安装包" => {
                    let 包 = 打一个包(&暂存文件们, &暂存串, &内置, &名字, &向导, &版本,
                         &入口, 平台("安装包"), 带运行时, &引擎, &关联)
                        .map_err(|e| e.message)?;
                    let 名 = format!("{名字}-{版本}-windows-x64-setup.exe");
                    let 目标 = 内置出.join(&名);
                    let 包字节 = fs::read(&包).map_err(|e| format!("读包失败：{e}"))?;
                    let 存根字节 = fs::read(&存根).map_err(|e| format!("读存根失败：{e}"))?;
                    let mut 全 = Vec::with_capacity(存根字节.len() + 包字节.len() + 24);
                    全.extend_from_slice(&存根字节);
                    全.extend_from_slice(&包字节);
                    全.extend_from_slice(&(存根字节.len() as u64).to_le_bytes());
                    全.extend_from_slice(&(包字节.len() as u64).to_le_bytes());
                    全.extend_from_slice(b"JISHIPK1");
                    fs::write(&目标, &全).map_err(|e| format!("写安装包失败：{e}"))?;
                    产记录.push(("安装包".to_string(), 名, 目标));
                }
                "应用" => {
                    let 包 = 打一个包(&暂存文件们, &暂存串, &内置, &名字, &向导, &版本,
                         &入口, 平台("应用"), 带运行时, &引擎, &关联)
                        .map_err(|e| e.message)?;
                    let 字节 = fs::read(&包).map_err(|e| format!("读包失败：{e}"))?;
                    let 束 = 内置.join(format!("{名字}.app"));
                    let 内容 = 束.join("Contents");
                    解到(&字节, &内容.join("MacOS"))?;
                    fs::write(内容.join("Info.plist"), 应用清单(&名字, &版本, &入口))
                        .map_err(|e| format!("写 Info.plist 失败：{e}"))?;
                    fs::write(内容.join("PkgInfo"), "APPL????")
                        .map_err(|e| format!("写 PkgInfo 失败：{e}"))?;
                    let 成品束 = 内置出.join(format!("{名字}.app"));
                    if 成品束.is_dir() {
                        let _ = fs::remove_dir_all(&成品束);
                    }
                    拷树(&束, &成品束)?;
                    let tar名 = format!("{名字}-{版本}-macos-arm64.tar.gz");
                    let tar = 内置出.join(&tar名);
                    写tar_gz(&成品束, &format!("{名字}.app"), &tar)?;
                    产记录.push(("应用".to_string(), format!("{名字}.app"), 成品束));
                    产记录.push(("应用".to_string(), tar名, tar));
                }
                "压缩包" => {
                    let 包 = 打一个包(&暂存文件们, &暂存串, &内置, &名字, &向导, &版本,
                         &入口, 平台("压缩包"), 带运行时, &引擎, &关联)
                        .map_err(|e| e.message)?;
                    let 字节 = fs::read(&包).map_err(|e| format!("读包失败：{e}"))?;
                    let 顶层 = format!("{名字}-{版本}-linux-x64");
                    let 暂存2 = 内置.join(&顶层);
                    解到(&字节, &暂存2)?;
                    fs::write(暂存2.join("install.sh"), 安装脚本(&名字, &入口))
                        .map_err(|e| format!("写 install.sh 失败：{e}"))?;
                    let tar名 = format!("{顶层}.tar.gz");
                    let tar = 内置出.join(&tar名);
                    写tar_gz(&暂存2, &顶层, &tar)?;
                    产记录.push(("压缩包".to_string(), tar名, tar));
                }
                _ => {
                    let 适配 = 适配器们
                        .get(t.as_str())
                        .ok_or_else(|| format!("不认识的产物类型「{t}」"))?
                        .clone();
                    let 工作根 = 临时.join(format!("自定义-{idx}"));
                    let 工作 = 工作根.join("工作");
                    let 候选出 = 工作根.join("候选出");
                    let 结果路径 = 工作根.join("结果.json");
                    let 选项路径 = 工作根.join("选项.json");
                    fs::create_dir_all(&工作).map_err(|e| format!("建适配器工作目录失败：{e}"))?;
                    fs::create_dir_all(&候选出).map_err(|e| format!("建适配器输出目录失败：{e}"))?;
                    let 候选出串 = 候选出.display().to_string();
                    let 结果串 = 结果路径.display().to_string();
                    let 选项串 = 选项路径.display().to_string();
                    写选项json(&选项路径, &适配.名字, &源, &暂存串, &清单路径串,
                         &候选出串, &结果串, &名字, &向导.显示名, &版本, &入口)?;
                    let 协议参: Vec<String> = vec![
                        "--暂存".into(), 暂存串.clone(),
                        "--清单".into(), 清单路径串.clone(),
                        "--选项".into(), 选项串,
                        "--出".into(), 候选出串,
                        "--结果".into(), 结果串,
                    ];
                    跑自定义适配器(&适配, &源, &协议参, &工作)?;
                    let 新快照 = 树快照(Path::new(&源));
                    if let Some(d) = 快照差异(&源快照, &新快照) {
                        return Err(format!(
                            "适配器「{}」修改了源目录（{d}）—— 打包禁止动源目录",
                            适配.名字
                        ));
                    }
                    查越界写盘(&工作根, &["候选出", "工作", "结果.json", "选项.json"], &适配.名字)?;
                    let 产物们 = 读适配器结果(&适配.名字, &结果路径, &候选出)?;
                    产记录.extend(产物们);
                }
            }
        }
        Ok(())
    })();

    let 落盘结果: Result<Vec<(String, String)>, String> = if let Err(e) = 构建 {
        Err(e)
    } else {
        (|| -> Result<Vec<(String, String)>, String> {
            let mut 成品: Vec<(String, String)> = Vec::new();
            for (类, 相对, 源路径) in &产记录 {
                let 目标 = Path::new(&出).join(相对.replace('/', std::path::MAIN_SEPARATOR_STR));
                if let Some(父) = 目标.parent() {
                    fs::create_dir_all(父).map_err(|e| format!("建输出目录失败：{e}"))?;
                }
                if 源路径.is_dir() {
                    if 目标.is_dir() {
                        let _ = fs::remove_dir_all(&目标);
                    } else if 目标.exists() {
                        let _ = fs::remove_file(&目标);
                    }
                    拷树(源路径, &目标)?;
                } else {
                    if 目标.is_dir() {
                        let _ = fs::remove_dir_all(&目标);
                    }
                    fs::copy(源路径, &目标)
                        .map_err(|e| format!("复制产物「{相对}」失败：{e}"))?;
                }
                成品.push((类.clone(), 目标.display().to_string()));
            }
            Ok(成品)
        })()
    };
    let _ = fs::remove_dir_all(&临时);
    let 成品 = match 落盘结果 {
        Ok(v) => v,
        Err(e) => {
            eprintln!("错误：{e}");
            return ExitCode::FAILURE;
        }
    };

    if !安静 {
        for w in &警告 {
            eprintln!("⚠️  {w}");
        }
        println!("打包「{名字} {版本}」→ {出}");
        for (类, 路径) in &成品 {
            println!("  {类}：{路径}");
        }
    } else {
        for (_, 路径) in &成品 {
            println!("{路径}");
        }
    }
    ExitCode::SUCCESS
}
