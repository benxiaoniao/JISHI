//! `jishi 打包`（M172）—— Rust 这一份。
//!
//! 与 Python 侧 `oracle/jishi/packcmd.py` **同口径**：同样四类产物、同样的文件名、
//! 同样的 `install.sh` / `Info.plist` 文本（逐字），同样的「中间包放临时目录、
//! 成品才落 `--出`」。
//!
//! ⚠️ **两次打包的字节只在「同一个引擎内」相同**（与 `压缩.打包确定` 同一条口径）：
//! Python/Node 侧 zip 用 deflate，Rust 侧 `build_stored` 只做 stored；gzip 也是
//! `gzip_stored`（合法 gzip，但不压缩 —— 见 `zip.rs::gzip_stored` 的说明，
//! `压缩.压缩文件` 一直是这个行为）。所以判据比的是「产物清单 + 解出来的内容」，
//! 不是跨引擎的字节。

use std::fs;
use std::path::{Path, PathBuf};
use std::process::ExitCode;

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

/// 打一个包（调语言层那份实现，`基础` = 源目录，来源 = 显式文件列表）。
#[allow(clippy::too_many_arguments)]
fn 打一个包(文件们: &[String], 源: &str, 临时: &Path, 名字: &str, 向导: &向导参,
            版本: &str, 入口: &str, 平台值: &str, 带运行时: bool,
            引擎: &str, 关联: &[(String, String)]) -> Result<String, JishiError> {
    let 列表 = crate::list_new(
        文件们.iter().map(|p| Val::Str(p.clone().into())).collect(),
    );
    let mut 对 = vec![
        (Val::Str("名字".into()), Val::Str(名字.to_string().into())),
        (Val::Str("版本".into()), Val::Str(版本.to_string().into())),
        (Val::Str("平台".into()), Val::Str(平台值.to_string().into())),
        (Val::Str("入口".into()), Val::Str(入口.to_string().into())),
        (Val::Str("基础".into()), Val::Str(源.to_string().into())),
    ];
    // M286：显示名。空不写 —— 老包清单字节不变。
    if !向导.显示名.is_empty() {
        对.push((Val::Str("显示名".into()), Val::Str(向导.显示名.clone().into())));
    }
    // M288：许可 / 组件 / 开始菜单组 —— 同样「空不写」。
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
    // M222：文件关联（`--关联 .jishi` / `打包.json` 的「关联」）——
    // 声明写进清单，安装器照着写注册表 / Info.plist / .desktop。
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
    // M177：自带运行时（包内布局 app/ + bin/ 由 `打包.生成` 负责）
    if 带运行时 {
        对.push((Val::Str("运行时".into()), Val::Bool(true)));
        if !引擎.is_empty() {
            对.push((Val::Str("引擎".into()), Val::Str(引擎.to_string().into())));
        }
    }
    let 选项 = crate::dict_new(对);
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

fn 用法() -> String {
    "用法：jishi 打包 [目录] [--出 目录] [--名字 X] [--显示名 X] [--版本 X] [--入口 X]\n\
     \x20    [--许可 路径] [--组件 名=前缀[@默认]] [--开始菜单组 名]\n\
     \x20               [--存根 路径] [--目标 便携,安装包,应用,压缩包]\n\
     \x20               [--安装器 自研] [--安静]\n"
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
    // M177：自带运行时
    let mut 带运行时 = false;
    let mut 引擎 = String::new();
    // M290：只剩「自研」一种（存根 + 自带向导）。`--安装器` 这个开关留着 ——
    // 显式写「自研」的脚本不该突然报「不认识这个参数」；写「inno」的**报错**。
    let mut 安装器 = "自研".to_string();
    // M222：`--关联 .jishi` / `--关联 .jishi,.jsh`（可多次；逗号也认）
    let mut 关联: Vec<(String, String)> = Vec::new();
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
            // M286：显示名（开始菜单 /「应用和功能」/ 任务栏读的那个）。默认 = 名字。
            "--显示名" | "--display-name" => 向导.显示名 = 取值(&mut i),
            // M288：向导用的三个键
            "--许可" | "--license" => 向导.许可 = 取值(&mut i),
            "--组件" | "--components" => 向导.组件 = 取值(&mut i),
            "--开始菜单组" | "--start-menu" => 向导.开始菜单组 = 取值(&mut i),
            "--版本" | "--version" => 版本 = 取值(&mut i),
            "--入口" | "--entry" => 入口 = 取值(&mut i),
            "--存根" | "--stub" => 存根 = 取值(&mut i),
            "--目标" | "--targets" => 目标们 = 取值(&mut i),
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
            // M177：把引擎打进包里，装到没装过基石的机器上双击就能用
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
                // `打包.json` 的「组件」是**字典列表**（带「说明」）；这里读成
                // 统一形状，`打一个包` 直接用它（缺失的字段按默认补）。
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
            // M177：`打包.json` 里也能开自带运行时（命令行优先 —— 命令行只能"打开"，
            // 没有"关掉"的开关，因为写配置的人本来就知道自己要什么）
            if !带运行时 {
                带运行时 = j.get("运行时").and_then(|v| v.as_bool()).unwrap_or(false);
            }
            if 引擎.is_empty() {
                引擎 = 取("引擎");
            }
            // M222：`打包.json` 的「关联」支持对象 `{".jishi": "基石脚本"}`，
            // 也支持数组 `[".jishi", ".jsh"]`。**命令行优先**（同名字段）。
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

    let mut 要哪些: Vec<String> = if 目标们.is_empty() {
        全部类型.iter().map(|s| s.to_string()).collect()
    } else {
        目标们.split(',').map(|s| s.trim().to_string()).filter(|s| !s.is_empty()).collect()
    };
    for t in &要哪些 {
        if !全部类型.contains(&t.as_str()) {
            eprintln!("错误：不认识的产物类型「{t}」（认：{}）", 全部类型.join("、"));
            return ExitCode::from(2);
        }
    }
    if 要哪些.iter().any(|t| t == "安装包") && 存根.is_empty() {
        eprintln!("错误：出 Windows 安装包要 `jishi-pack-stub`，没找到。\
                   用 --存根 指给它，或者 `--目标` 里去掉「安装包」。");
        return ExitCode::from(2);
    }
    // M290：`--安装器 inno` **明确报错**（退出码 2），绝不静默换成自研产物 ——
    // 静默换的代价是「作者以为拿到的是 Inno 向导版，装出来却是另一套」，
    // 那种事查起来要一整天（M198 就为它写过一大段说明）。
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
    // 🔴 入口必须在**要打包的目录里**（M188 加）：
    //    入口写错（或者忘了把那个 .jsh 放进目录）时，包照样能出，
    //    装完双击的后果是「找不到文件」—— 用户看到的是「装了个坏东西」。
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
    // 输出目录**必须绝对路径**：产物名与清单里的路径都按它拼，相对路径会在
    // 临时目录跟「用户在哪儿敲的命令」之间飘（M198 在第三方编译器上踩过，
    // 那边更糟：编完在输出目录里找不到产物，退出码还是 0）。
    let 出 = match fs::canonicalize(&出) {
        Ok(p) => {
            let s = p.display().to_string();
            s.strip_prefix(r"\\?\").unwrap_or(&s).to_string()
        }
        Err(_) => 出.clone(),
    };

    let 临时 = std::env::temp_dir().join(format!("jishi-pack-{}", std::process::id()));
    let _ = fs::remove_dir_all(&临时);
    if let Err(e) = fs::create_dir_all(&临时) {
        eprintln!("错误：建临时目录失败：{e}");
        return ExitCode::FAILURE;
    }

    let mut 成品: Vec<(String, String)> = Vec::new();
    let 结果 = (|| -> Result<(), String> {
        if 要哪些.iter().any(|t| t == "便携") {
            let 包 = 打一个包(&文件们, &源, &临时, &名字, &向导, &版本, &入口, 平台("便携"), 带运行时, &引擎, &关联)
                .map_err(|e| e.message)?;
            let 目标 = format!("{出}/{}", 文件名(&包));
            fs::copy(&包, &目标).map_err(|e| format!("复制便携包失败：{e}"))?;
            成品.push(("便携".to_string(), 目标));
        }
        if 要哪些.iter().any(|t| t == "安装包") {
            let 包 = 打一个包(&文件们, &源, &临时, &名字, &向导, &版本, &入口, 平台("安装包"), 带运行时, &引擎, &关联)
                .map_err(|e| e.message)?;
            let 目标 = format!("{出}/{名字}-{版本}-windows-x64-setup.exe");
            // M290：载荷就是这一个 zip（清单 + 文件），不再套 Inno 编出来的
            // 子安装器 —— 壳（`jishi-pack-stub`）自己就是向导。
            let 包字节 = fs::read(&包).map_err(|e| format!("读包失败：{e}"))?;
            let 存根字节 = fs::read(&存根).map_err(|e| format!("读存根失败：{e}"))?;
            // 尾部索引：`[存根][包][偏移 u64][长度 u64]["JISHIPK1"]`（与 `打包.安装包` 同格式）
            let mut 全 = Vec::with_capacity(存根字节.len() + 包字节.len() + 24);
            全.extend_from_slice(&存根字节);
            全.extend_from_slice(&包字节);
            全.extend_from_slice(&(存根字节.len() as u64).to_le_bytes());
            全.extend_from_slice(&(包字节.len() as u64).to_le_bytes());
            全.extend_from_slice(b"JISHIPK1");
            fs::write(&目标, &全).map_err(|e| format!("写安装包失败：{e}"))?;
            成品.push(("安装包".to_string(), 目标));
        }
        if 要哪些.iter().any(|t| t == "应用") {
            let 包 = 打一个包(&文件们, &源, &临时, &名字, &向导, &版本, &入口, 平台("应用"), 带运行时, &引擎, &关联)
                .map_err(|e| e.message)?;
            let 字节 = fs::read(&包).map_err(|e| format!("读包失败：{e}"))?;
            let 束 = 临时.join(format!("{名字}.app"));
            let 内容 = 束.join("Contents");
            解到(&字节, &内容.join("MacOS"))?;
            fs::write(内容.join("Info.plist"), 应用清单(&名字, &版本, &入口))
                .map_err(|e| format!("写 Info.plist 失败：{e}"))?;
            fs::write(内容.join("PkgInfo"), "APPL????")
                .map_err(|e| format!("写 PkgInfo 失败：{e}"))?;
            // `.app` 本身就是产物（macOS 上它是个目录，双击就开）⇒ 落在 `--出`
            let 成品束 = Path::new(&出).join(format!("{名字}.app"));
            if 成品束.is_dir() {
                let _ = fs::remove_dir_all(&成品束);
            }
            拷树(&束, &成品束)?;
            let tar = format!("{出}/{名字}-{版本}-macos-arm64.tar.gz");
            写tar_gz(&成品束, &format!("{名字}.app"), Path::new(&tar))?;
            成品.push(("应用".to_string(), 成品束.display().to_string()));
            成品.push(("应用".to_string(), tar));
        }
        if 要哪些.iter().any(|t| t == "压缩包") {
            let 包 = 打一个包(&文件们, &源, &临时, &名字, &向导, &版本, &入口, 平台("压缩包"), 带运行时, &引擎, &关联)
                .map_err(|e| e.message)?;
            let 字节 = fs::read(&包).map_err(|e| format!("读包失败：{e}"))?;
            let 顶层 = format!("{名字}-{版本}-linux-x64");
            let 暂存 = 临时.join(&顶层);
            解到(&字节, &暂存)?;
            fs::write(暂存.join("install.sh"), 安装脚本(&名字, &入口))
                .map_err(|e| format!("写 install.sh 失败：{e}"))?;
            let tar = format!("{出}/{顶层}.tar.gz");
            写tar_gz(&暂存, &顶层, Path::new(&tar))?;
            成品.push(("压缩包".to_string(), tar));
        }
        Ok(())
    })();

    let _ = fs::remove_dir_all(&临时);
    if let Err(e) = 结果 {
        eprintln!("错误：{e}");
        return ExitCode::FAILURE;
    }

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
