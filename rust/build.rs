//! M174：把 `WebView2Loader.dll` 拷到可执行文件旁边。
//!
//! ## 为什么需要这个（这不是洁癖，是会当场挂）
//!
//! wry 在 Windows 上依赖 `webview2-com-sys`，而它链的是 **`WebView2Loader.dll.lib`
//! （导入库）** —— 也就是说 `jishi-rs.exe` 里有一条对 `WebView2Loader.dll` 的
//! **动态**依赖，而这个 DLL 既不在 exe 旁边、也不在 `System32`。
//!
//! 症状：同目录没有它时，exe **一启动就挂**（`0xC0000135 STATUS_DLL_NOT_FOUND`），
//! 连 `--version` 都出不来。开发机上能跑只是因为 PATH 里恰好有别的软件带了这份
//! DLL —— 那种「偶然可用」在用户机器上必然不成立。
//!
//! 判据 `test_m90::test_独立判据_没有PATH也能跑` 就是拿**清空 PATH** 的方式
//! 把这件事抓出来的（那条判据本来是为了「Rust 不 shell out」而写的，正好逮住了它）。
//!
//! ## 做法
//!
//! `webview2-com-sys` 的 build 脚本已经把三个架构的 DLL 复制到了
//! `target/<profile>/build/webview2-com-sys-*/out/<arch>/`。这里做完本 crate 的
//! 构建之后，把匹配当前架构的那份复制到 `target/<profile>/`（也就是 exe 旁边）。
//!
//! ⚠️ **发行包也要带它**：`tools/build_release.py` 会把同目录的 `*.dll` 一起收进去
//! （见那里的注释）。少了它，用户装完双击就是「没有任何反应 + 没有报错」。

use std::env;
use std::fs;
use std::path::{Path, PathBuf};

fn main() {
    // M312：wasm 按导入闭包裁剪 —— 环境变量 `JISHI_WASM_MODULES` 指定保留的模块（逗号分隔；
    // 不设 / 空 / `*` / `全部` = 全量）。影响 `all_modules()` 的登记（`jishi_keep = "模块名"` cfg）
    // 与内嵌 .jsh 模块表；裁剪态额外发 `jishi_trim`（缺模块的运行期文案更明确）。
    let (允许, 裁剪) = 模块裁剪配置();
    for m in &允许 {
        println!("cargo:rustc-cfg=jishi_keep=\"{}\"", m);
    }
    if 裁剪 {
        println!("cargo:rustc-cfg=jishi_trim");
    }
    生成内嵌库(&允许);
    生成图标资源();
    println!("cargo:rerun-if-changed=build.rs");
    // ⚠️ **别在这里写 `assets/基石.ico`**（M347 删）：图标在**仓库根**的 assets/ 下
    //    （crate 在 rust/），写相对 crate 的路径就是一份**不存在的文件** ⇒ cargo 每次
    //    都把 build 脚本判脏 ⇒ 整个 crate 连带重编（实测 rust-embed 每遍 48 秒，
    //    CI 的 rust-cache 也跟着失效）。真正的图标路径由 `生成图标资源()` 末尾
    //    按实际位置发 `rerun-if-changed`（Windows 上）。

    // 只在 Windows 上做；别的平台 wry 用的是系统框架，没有这份 DLL。
    if env::var("CARGO_CFG_TARGET_OS").as_deref() != Ok("windows") {
        return;
    }

    let 架构 = match env::var("CARGO_CFG_TARGET_ARCH").as_deref() {
        Ok("x86_64") => "x64",
        Ok("x86") => "x86",
        Ok("aarch64") => "arm64",
        _ => return, // 没见过的架构：交给 wry 自己，别猜
    };

    // OUT_DIR = target/<profile>/build/jishi-ffi-<hash>/out
    let out = PathBuf::from(env::var("OUT_DIR").expect("OUT_DIR 没有？"));
    let Some(形目标) = out.ancestors().nth(3) else {
        return;
    };
    let 目标 = 形目标.to_path_buf(); // target/<profile>/

    let 源 = 找dll(&目标, 架构);
    let Some(源) = 源 else {
        // 找不到不算错（可能是 `--no-default-features` 的构建，压根没编 wry）。
        println!("cargo:warning=没找到 WebView2Loader.dll（{架构}），若这个构建包含原生窗口，运行时会缺 DLL");
        return;
    };
    let 目的 = 目标.join("WebView2Loader.dll");
    if 目的.is_file() {
        // 已经有就不用每次盖（省一次写盘，也让增量构建不受影响）
        return;
    }
    if let Err(e) = fs::copy(&源, &目的) {
        println!("cargo:warning=复制 WebView2Loader.dll 失败：{e}");
    }
}

/// 在 `target/<profile>/build/webview2-com-sys-*/out/<arch>/` 里找那份 DLL。
///
/// 名字里带 hash（`-145475bfed389ae9`），所以只能按前缀扫。
fn 找dll(目标: &Path, 架构: &str) -> Option<PathBuf> {
    let build = 目标.join("build");
    let 条目们 = fs::read_dir(&build).ok()?;
    for 条 in 条目们.flatten() {
        let 名 = 条.file_name();
        let 名 = 名.to_string_lossy();
        if !名.starts_with("webview2-com-sys-") {
            continue;
        }
        let 候选 = 条.path().join("out").join(架构).join("WebView2Loader.dll");
        if 候选.is_file() {
            return Some(候选);
        }
    }
    None
}

// ---------------------------------------------------------------------------
// M202b：把「用基石写的标准库」里**宿主必须自带**的模块编进二进制
// ---------------------------------------------------------------------------
//
// 为什么需要：Rust 宿主是**单二进制分发**（装完就一个 exe，旁边不放源码），
// 所以它一直不展开 `stdlib-jishi/*.jsh`，靠自己的原生实现。`数据库` 在 M202b
// 整份搬成了 `.jsh`（去 rusqlite），宿主就没有它了 —— 与其在 Rust 里再写一遍
// 那个引擎（那正是「同一件事写三遍」，而且两份迟早各错一处），不如把**同一份源码**
// 编进来，编译期走同一套展开逻辑。
//
// 📌 **只嵌 `数据库`**：`参数 / 容器 / 统计 / 迭代` 有宿主原生实现，且是热路径
//    （`.jsh` 走字节码比原生慢，见 D45）。等 R7.6「分发形态」一起搬，那时再做决定。
//
// 新增一个「只有 .jsh、没有原生实现」的模块时，**必须**往下面这张表里加一行 ——
// 忘了的后果是宿主上 `导入 X` 报「没有找到标准库模块」，`check_engines` 会当场抓到。
/// M312：`JISHI_WASM_MODULES` 裁剪配置 → (保留的模块名, 是否裁剪态)。
///
/// 模块全集从 `oracle/jishi/stdlib/*.py` 与 `oracle/jishi/stdlib-jishi/*.jsh` 的文件名取
/// （与 `all_modules()` 的 64 个模块名一致）。
fn 模块裁剪配置() -> (Vec<String>, bool) {
    let 全部 = 全部模块名();
    // 让 rustc 知道 `jishi_keep = "模块名"` / `jishi_trim` 是我们自己发的 cfg
    let 值们: Vec<String> = 全部.iter().map(|n| format!("\"{}\"", n)).collect();
    println!("cargo:rustc-check-cfg=cfg(jishi_keep, values({}))", 值们.join(","));
    println!("cargo:rustc-check-cfg=cfg(jishi_trim)");
    println!("cargo:rerun-if-env-changed=JISHI_WASM_MODULES");
    let Ok(原文) = env::var("JISHI_WASM_MODULES") else {
        return (全部, false);
    };
    let 文 = 原文.trim();
    if 文.is_empty() || 文 == "*" || 文 == "全部" {
        return (全部, false);
    }
    let mut 集: Vec<String> = Vec::new();
    for 项 in 文.split(|c: char| c == ',' || c == '，' || c.is_whitespace()) {
        let m = 项.trim();
        if m.is_empty() {
            continue;
        }
        if !全部.iter().any(|x| x == m) {
            panic!("JISHI_WASM_MODULES 里有不认识的模块名「{m}」（全量模块：{}）", 全部.join(" "));
        }
        if !集.iter().any(|x| x == m) {
            集.push(m.to_string());
        }
    }
    (集, true)
}

fn 全部模块名() -> Vec<String> {
    let 根 = Path::new(env!("CARGO_MANIFEST_DIR"))
        .join("..")
        .join("oracle")
        .join("jishi");
    let mut v: Vec<String> = Vec::new();
    for (目录, 后缀) in [("stdlib", "py"), ("stdlib-jishi", "jsh")] {
        if let Ok(rd) = fs::read_dir(根.join(目录)) {
            for e in rd.flatten() {
                let p = e.path();
                if p.extension().and_then(|x| x.to_str()) != Some(后缀) {
                    continue;
                }
                let Some(stem) = p.file_stem().and_then(|x| x.to_str()) else {
                    continue;
                };
                if stem.starts_with('_') {
                    continue;
                }
                if !v.iter().any(|x| x == stem) {
                    v.push(stem.to_string());
                }
            }
        }
    }
    v.sort();
    v
}

fn 生成内嵌库(允许: &[String]) {
    use std::fmt::Write as _;

    let 库目录 = Path::new(env!("CARGO_MANIFEST_DIR")).join("..").join("oracle")
        .join("jishi").join("stdlib-jishi");
    // M246：`中文` 也只有 .jsh（没有原生实现）⇒ 同样要嵌进来。
    // M303：`训练` 也只有 .jsh（训练逻辑用基石写，热点借原生 `张量`）。
    let 模块们 = ["数据库", "中文", "训练"];
    let mut 表 = String::new();
    表.push_str("// 自动生成（`rust/build.rs`）—— 请看那边的注释。\n");
    表.push_str("pub static 内嵌库: &[(&str, &str)] = &[\n");
    for 名 in 模块们 {
        if !允许.iter().any(|x| x == 名) {
            continue; // M312：裁剪态不嵌没被导入闭包要到的 .jsh 模块
        }
        let 路径 = 库目录.join(format!("{}.jsh", 名));
        println!("cargo:rerun-if-changed={}", 路径.display());
        assert!(路径.is_file(), "缺少基石库模块：{}", 路径.display());
        let _ = writeln!(表, "    ({:?}, include_str!({:?})),", 名, 路径.display().to_string());
    }
    表.push_str("];\n");
    let 出 = Path::new(&std::env::var("OUT_DIR").unwrap()).join("stdlib_embed.rs");
    std::fs::write(&出, 表).expect("写不出 stdlib_embed.rs");
}


// ---------------------------------------------------------------------------
// M284：把 `assets/基石.ico` 与版本信息**嵌进 exe**
// ---------------------------------------------------------------------------
//
// ## 为什么非做不可
//
// cargo 编出来的 exe **没有图标资源**，也没有 VERSIONINFO —— 于是：
// * 任务栏 / 开始菜单显示一个**通用窗口图标**；
// * 「应用和属性」里没有「文件说明」，任务栏标题退回 exe 文件名（`jishi`）。
//
// 用户升到 0.3.11 后第一句话就是「新安装的基石没有 logo 了，也不显示基石这个名称」。
// Inno 那一版是 `IconFilename: {app}\share\基石.ico` + exe 自带图标，自研安装器
// 只给快捷方式指了 exe（而 exe 里没图标）⇒ 两头都空。
//
// ## 做法（不引第三方 crate）
//
// 写一个 `.rc`，用 **windres**（mingw 自带）编成 COFF 目标文件，再让链接器带上。
// 实测：windres 对**中文路径**没问题（与 gcc 那次 `list.def` 的事不一样）。
// 找不到 windres / 没有图标 ⇒ 只警告，构建照常（图标是外观，不该挡住编译）。

fn 生成图标资源() {
    if env::var("CARGO_CFG_TARGET_OS").as_deref() != Ok("windows") {
        return;
    }
    let 根 = PathBuf::from(env::var("CARGO_MANIFEST_DIR").expect("CARGO_MANIFEST_DIR 没有？"));
    // ⚠️ 图标在**仓库根**的 assets/ 下（crate 在 rust/）—— 两处都找，别写死一边
    let 图标 = [根.join("assets").join("基石.ico"), 根.join("..").join("assets").join("基石.ico")]
        .into_iter()
        .find(|p| p.is_file())
        .unwrap_or_else(|| 根.join("..").join("assets").join("基石.ico"));
    if !图标.is_file() {
        println!("cargo:warning=没找到 assets/基石.ico —— exe 不会带图标");
        return;
    }
    // ⚠️ **不能用 `CARGO_PKG_VERSION`**：那是 crate（jishi-ffi）的版本，一直是 0.1.0，
    //    而用户看的是**语言版本**（`jishi --version`）。它由 `tools/gen_langdata_rs.py`
    //    写进 `src/langdata.rs` 的 `LANG_VERSION`，这里照抄那一行。
    let 版本 = fs::read_to_string(根.join("src").join("langdata.rs"))
        .ok()
        .and_then(|文| {
            文.lines()
                .find(|l| l.contains("LANG_VERSION"))
                .and_then(|l| l.split('"').nth(1))
                .map(|v| v.to_string())
        })
        .unwrap_or_else(|| env::var("CARGO_PKG_VERSION").unwrap_or_else(|_| "0.0.0".to_string()));
    let 段: Vec<&str> = 版本.split('.').collect();
    let 取 = |i: usize| -> u16 { 段.get(i).and_then(|s| s.parse().ok()).unwrap_or(0) };
    let 四段 = format!("{},{},{},0", 取(0), 取(1), 取(2));

    let out = PathBuf::from(env::var("OUT_DIR").expect("OUT_DIR 没有？"));
    let rc = out.join("jishi-res.rc");
    let obj = out.join("jishi-res.o");
    // ⚠️ `.rc` 里的路径要写双反斜杠（windres 的字符串）。
    // 🔴 **windres 打不开中文路径**（实测：）——
    //    它内部用 ANSI 的 fopen 解析 .rc 里的文件名，中文在那一步就废了。
    //    所以把图标**复制成 OUT_DIR 里的 **，.rc 只写相对名，windres 用
    //     跑 —— 相对名不经过那次编码转换。
    let 本地图标 = out.join("logo.ico");
    if fs::copy(&图标, &本地图标).is_err() {
        println!("cargo:warning=复制图标失败 —— exe 不会带图标");
        return;
    }
    let 图标文 = "logo.ico".to_string();
    let 正文 = format!(
        "1 ICON \"{图标文}\"\n\
         1 VERSIONINFO\n\
         FILEVERSION {四段}\n\
         PRODUCTVERSION {四段}\n\
         FILEFLAGSMASK 0x3fL\n\
         FILEFLAGS 0x0L\n\
         FILEOS 0x40004L\n\
         FILETYPE 0x1L\n\
         FILESUBTYPE 0x0L\n\
         BEGIN\n\
         \x20 BLOCK \"StringFileInfo\"\n\
         \x20 BEGIN\n\
         \x20   BLOCK \"080404b0\"\n\
         \x20   BEGIN\n\
         \x20     VALUE \"FileDescription\", \"基石\"\n\
         \x20     VALUE \"ProductName\", \"基石\"\n\
         \x20     VALUE \"FileVersion\", \"{版本}\"\n\
         \x20     VALUE \"ProductVersion\", \"{版本}\"\n\
         \x20     VALUE \"OriginalFilename\", \"jishi.exe\"\n\
         \x20   END\n\
         \x20 END\n\
         \x20 BLOCK \"VarFileInfo\"\n\
         \x20 BEGIN\n\
         \x20   VALUE \"Translation\", 0x804, 1200\n\
         \x20 END\n\
         END\n"
    );
    if fs::write(&rc, 正文).is_err() {
        println!("cargo:warning=写 .rc 失败 —— exe 不会带图标");
        return;
    }

    let 结果 = std::process::Command::new("windres")
        .current_dir(&out)
        // 🔴 `.rc` 是 **UTF-8**，而 windres 默认按系统 ANSI（简体中文是 GBK）读 ⇒
        //    资源里的「基石 jishi」会变成「鍩虹煶 jishi」（实测）。
        .arg("--codepage=65001")
        .arg(&rc)
        .arg("-O")
        .arg("coff")
        .arg("-o")
        .arg(&obj)
        .output();
    match 结果 {
        Ok(o) if o.status.success() => {
            println!("cargo:rustc-link-arg={}", obj.display());
            println!("cargo:rerun-if-changed={}", 图标.display());
        }
        Ok(o) => println!(
            "cargo:warning=windres 失败（exe 不会带图标）：{}",
            String::from_utf8_lossy(&o.stderr).lines().next().unwrap_or("")
        ),
        Err(e) => println!("cargo:warning=没找到 windres（{e}）—— exe 不会带图标"),
    }
}
