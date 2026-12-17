//! M312：`jishi 构建wasm` —— 按源码导入闭包裁剪 wasm 标准库，直接产 `.wasm` + `.wasm.br` + 模块清单。
//!
//! ```text
//! jishi 构建wasm <项目目录|入口文件> [--出 目录] [--入口 文件] [--模块 a,b]
//! ```
//!
//! ## 做什么
//!
//! 1. 扫源码里的 `导入 X`（跳过注释与字符串；`导入 X 从 本地包` 不算标准库），
//!    把 `X` 加上内嵌 .jsh 模块（数据库 / 中文 / 训练）的 `导入` 做**传递闭包**；
//! 2. 把闭包传给 `cargo build`（环境变量 `JISHI_WASM_MODULES`，见 `rust/build.rs`），
//!    wasm 里只登记闭包内的模块（其余模块表项被 `#[cfg(jishi_keep = "…")]` 裁掉，
//!    wasm-ld `--gc-sections` 把代码扔掉）；
//! 3. 复制 `jishi_wasm.wasm`，用**自带的 brotli 编码器**（`crate::brotli`）压出
//!    `jishi_wasm.wasm.br`，写 `模块清单.json`（模块闭包 + 来源 + 依赖 + 函数数）。
//!
//! ## 约束
//!
//! * 本命令要在**基石源码树**里跑（要 `wasm/Cargo.toml` 与 cargo / wasm32 目标）；
//!   找不到源码树 / cargo 失败都报明确中文错；
//! * 不能引入/丢模块：源码里的 `导入` 一定进闭包；`导入` 了不存在的名字在**构建期**
//!   就报错（不静默漏模块）；万一运行期还是 `导入` 了没带的模块，裁剪过的 wasm 会报
//!   「这个 wasm 构建没包含标准库模块「X」（按源码导入闭包裁剪过）」；
//! * 未裁剪路径不受影响（`JISHI_WASM_MODULES` 不设 = 全量 64 模块）。

use std::collections::BTreeSet;
use std::fs;
use std::path::{Path, PathBuf};
use std::process::{Command, ExitCode};

/// 内嵌 .jsh 模块（与 `rust/build.rs` 的 `模块们` 一致）。
const 内嵌库: [&str; 3] = ["中文", "数据库", "训练"];

fn 用法() -> &'static str {
    "用法：jishi 构建wasm <项目目录|入口文件> [--出 目录] [--入口 文件] [--模块 a,b]\n\
     \n\
     · 项目目录：递归扫其中的 .jsh / .jishi 源码里的 `导入`；入口文件：只扫这一个文件\n\
     · --出：产物目录（默认 wasm_产物）；写 jishi_wasm.wasm / jishi_wasm.wasm.br / 模块清单.json\n\
     · --模块：额外强制带上的标准库模块（逗号分隔；源码里动态导入时用）"
}

fn 源码根() -> Option<PathBuf> {
    let 像源码树 = |p: &Path| p.join("wasm").join("Cargo.toml").is_file() && p.join("rust").join("Cargo.toml").is_file();
    // 1) 环境变量 JISHI_SRC
    if let Ok(s) = std::env::var("JISHI_SRC") {
        let p = PathBuf::from(&s);
        if 像源码树(&p) {
            return Some(p);
        }
    }
    // 2) 当前可执行文件在 <根>/rust/target/<profile>/jishi-rs(.exe)
    if let Ok(exe) = std::env::current_exe() {
        for 祖 in exe.ancestors().skip(1).take(5) {
            if 像源码树(祖) {
                return Some(祖.to_path_buf());
            }
        }
    }
    // 3) 当前目录向上找
    if let Ok(cwd) = std::env::current_dir() {
        for 祖 in cwd.ancestors() {
            if 像源码树(祖) {
                return Some(祖.to_path_buf());
            }
        }
    }
    // 4) 编译期源码路径（本机开发兜底；换了机器路径不存在就跳过）
    let 编译期 = Path::new(env!("CARGO_MANIFEST_DIR")).parent().map(|p| p.to_path_buf());
    if let Some(p) = 编译期 {
        if 像源码树(&p) {
            return Some(p);
        }
    }
    None
}

/// 模块全集（与 `build.rs` 同一口径：`oracle/jishi/stdlib/*.py` + `stdlib-jishi/*.jsh` 文件名）。
fn 全部模块(根: &Path) -> Vec<String> {
    let mut v: Vec<String> = Vec::new();
    let j = 根.join("oracle").join("jishi");
    for (目录, 后缀) in [("stdlib", "py"), ("stdlib-jishi", "jsh")] {
        if let Ok(rd) = fs::read_dir(j.join(目录)) {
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

/// 去注释/字符串后的「词」列表（用来找 `导入 X`；够用且不会把注释里的字当真）。
fn 切词(行: &str) -> Vec<String> {
    let mut 词们: Vec<String> = Vec::new();
    let mut 当前 = String::new();
    let mut 字们 = 行.chars().peekable();
    let mut 串 = '\0';
    let mut 转义 = false;
    while let Some(c) = 字们.next() {
        if 串 != '\0' {
            if 转义 {
                转义 = false;
                continue;
            }
            if c == '\\' {
                转义 = true;
                continue;
            }
            if c == 串 {
                串 = '\0';
            }
            continue;
        }
        if c == '#' {
            break;
        }
        if c == '"' || c == '\'' {
            if !当前.is_empty() {
                词们.push(std::mem::take(&mut 当前));
            }
            串 = c;
            continue;
        }
        if c.is_alphanumeric() || c == '_' || c == '·' {
            当前.push(c);
        } else if !当前.is_empty() {
            词们.push(std::mem::take(&mut 当前));
        }
    }
    if !当前.is_empty() {
        词们.push(当前);
    }
    词们
}

/// 从一段源码找导入名：返回 `(行号, 名字, 是否「从 本地包」)`。
fn 找导入(源: &str) -> Vec<(usize, String, bool)> {
    let mut 出 = Vec::new();
    for (i, 行) in 源.lines().enumerate() {
        let 词 = 切词(行);
        let mut k = 0usize;
        while k < 词.len() {
            if 词[k] == "导入" && k + 1 < 词.len() {
                let 名 = 词[k + 1].clone();
                let mut 本地 = false;
                for t in 词.iter().skip(k + 2).take(3) {
                    if t == "从" {
                        本地 = true;
                        break;
                    }
                }
                出.push((i + 1, 名, 本地));
                k += 2;
            } else {
                k += 1;
            }
        }
    }
    出
}

/// 递归收集项目源文件（跳过隐藏目录与常见构建产物目录）。
fn 收集文件(路径: &Path, 出: &mut Vec<PathBuf>) {
    if 路径.is_file() {
        出.push(路径.to_path_buf());
        return;
    }
    let 跳 = [".git", "node_modules", "build", "dist", "target", "__pycache__", ".workbuddy", "发布"];
    let Ok(rd) = fs::read_dir(路径) else {
        return;
    };
    let mut 项们: Vec<PathBuf> = rd.flatten().map(|e| e.path()).collect();
    项们.sort();
    for p in 项们 {
        if p.is_dir() {
            let 名 = p.file_name().and_then(|s| s.to_str()).unwrap_or("");
            if 名.starts_with('.') || 跳.contains(&名) {
                continue;
            }
            收集文件(&p, 出);
        } else if let Some(ext) = p.extension().and_then(|s| s.to_str()) {
            if ext == "jsh" || ext == "jishi" {
                出.push(p);
            }
        }
    }
}

fn json串(s: &str) -> String {
    let mut out = String::with_capacity(s.len() + 2);
    out.push('"');
    for c in s.chars() {
        match c {
            '"' => out.push_str("\\\""),
            '\\' => out.push_str("\\\\"),
            '\n' => out.push_str("\\n"),
            '\r' => out.push_str("\\r"),
            '\t' => out.push_str("\\t"),
            c if (c as u32) < 0x20 => out.push_str(&format!("\\u{:04x}", c as u32)),
            c => out.push(c),
        }
    }
    out.push('"');
    out
}

fn mb(n: u64) -> String {
    format!("{:.2} MB", n as f64 / 1024.0 / 1024.0)
}

/// 给测试 / 别的模块用：算模块闭包（不碰 cargo）。
pub(crate) fn 算闭包(
    根: &Path,
    文件们: &[PathBuf],
    附加: &[String],
) -> Result<(Vec<String>, Vec<String>, Vec<(String, Vec<String>)>), String> {
    let 全部 = 全部模块(根);
    let mut 直接: BTreeSet<String> = BTreeSet::new();
    let 本地包名: BTreeSet<String> = 文件们
        .iter()
        .filter_map(|p| p.file_stem().and_then(|s| s.to_str()).map(|s| s.to_string()))
        .collect();
    for p in 文件们 {
        let 源 = fs::read_to_string(p).unwrap_or_default();
        for (行, 名, 本地) in 找导入(&源) {
            if 本地 {
                // `导入 X 从 本地包`：X 是本地包/模块名，不是标准库
                continue;
            }
            if 全部.iter().any(|m| m == &名) {
                直接.insert(名);
            } else if 本地包名.contains(&名) {
                // 同目录/子目录里的 .jsh 模块（本地包）—— 文件本身也在扫描集合里
                continue;
            } else {
                return Err(format!(
                    "构建失败：{} 第 {} 行 `导入 {}` —— 既不是标准库模块，也找不到本地包文件",
                    p.display(),
                    行,
                    名
                ));
            }
        }
    }
    for m in 附加 {
        if !全部.iter().any(|x| x == m) {
            return Err(format!("构建失败：`--模块 {m}` 不是标准库模块（全量：{}）", 全部.join(" ")));
        }
        直接.insert(m.clone());
    }

    // 内嵌 .jsh 模块的依赖：从它们的源码里扫 `导入`
    let mut 依赖表: Vec<(String, Vec<String>)> = Vec::new();
    for m in &全部 {
        let mut deps: BTreeSet<String> = BTreeSet::new();
        if 内嵌库.contains(&m.as_str()) {
            let p = 根.join("oracle").join("jishi").join("stdlib-jishi").join(format!("{m}.jsh"));
            if let Ok(源) = fs::read_to_string(&p) {
                for (_行, 名, 本地) in 找导入(&源) {
                    if !本地 && 全部.iter().any(|x| x == &名) && &名 != m {
                        deps.insert(名);
                    }
                }
            }
        }
        依赖表.push((m.clone(), deps.into_iter().collect()));
    }

    // 传递闭包
    let mut 集: BTreeSet<String> = 直接.clone();
    let mut 变 = true;
    while 变 {
        变 = false;
        let 现有: Vec<String> = 集.iter().cloned().collect();
        for m in 现有 {
            if let Some((_, deps)) = 依赖表.iter().find(|(n, _)| n == &m) {
                for d in deps {
                    if 集.insert(d.clone()) {
                        变 = true;
                    }
                }
            }
        }
    }
    let 用到的: Vec<String> = 直接.into_iter().collect();
    let 模块: Vec<String> = 集.into_iter().collect();
    Ok((模块, 用到的, 依赖表))
}

/// `jishi 构建wasm` 入口。
pub fn run_build_wasm(argv: &[String]) -> ExitCode {
    let mut 项目: Option<String> = None;
    let mut 出目: Option<String> = None;
    let mut 入口: Option<String> = None;
    let mut 附加: Vec<String> = Vec::new();
    let mut i = 0usize;
    while i < argv.len() {
        let a = argv[i].as_str();
        match a {
            "-h" | "--help" | "--帮助" => {
                println!("{}", 用法());
                return ExitCode::SUCCESS;
            }
            "--出" | "--out" | "--输出" => {
                i += 1;
                let Some(v) = argv.get(i) else {
                    eprintln!("--出 后面要跟目录\n{}", 用法());
                    return ExitCode::from(2);
                };
                出目 = Some(v.clone());
            }
            "--入口" | "--entry" => {
                i += 1;
                let Some(v) = argv.get(i) else {
                    eprintln!("--入口 后面要跟文件\n{}", 用法());
                    return ExitCode::from(2);
                };
                入口 = Some(v.clone());
            }
            "--模块" | "--modules" => {
                i += 1;
                let Some(v) = argv.get(i) else {
                    eprintln!("--模块 后面要跟模块名（逗号分隔）\n{}", 用法());
                    return ExitCode::from(2);
                };
                for m in v.split(|c: char| c == ',' || c == '，' || c.is_whitespace()) {
                    if !m.trim().is_empty() {
                        附加.push(m.trim().to_string());
                    }
                }
            }
            _ if a.starts_with('-') => {
                eprintln!("认不出这个参数：{a}\n{}", 用法());
                return ExitCode::from(2);
            }
            _ if 项目.is_none() => 项目 = Some(a.to_string()),
            _ => {
                eprintln!("多余的参数：{a}\n{}", 用法());
                return ExitCode::from(2);
            }
        }
        i += 1;
    }
    let Some(项目串) = 项目 else {
        eprintln!("{}", 用法());
        return ExitCode::from(2);
    };
    let 项目路 = PathBuf::from(&项目串);
    if !项目路.exists() {
        eprintln!("构建失败：找不到项目路径「{项目串}」");
        return ExitCode::from(1);
    }
    let Some(根) = 源码根() else {
        eprintln!(
            "构建失败：找不到基石源码树（要有 wasm/Cargo.toml 与 rust/Cargo.toml）。\n\
             请在有源码的目录里运行，或设环境变量 JISHI_SRC 指向源码根。"
        );
        return ExitCode::from(1);
    };

    // 收集源码文件
    let mut 文件们: Vec<PathBuf> = Vec::new();
    if 项目路.is_file() {
        文件们.push(项目路.clone());
    } else {
        收集文件(&项目路, &mut 文件们);
    }
    if let Some(e) = &入口 {
        let p = PathBuf::from(e);
        let p2 = if p.is_file() { p } else { 项目路.join(e) };
        if !p2.is_file() {
            eprintln!("构建失败：--入口 指向的文件不存在：{e}");
            return ExitCode::from(1);
        }
        if !文件们.iter().any(|x| x == &p2) {
            文件们.push(p2);
        }
    }
    if 文件们.is_empty() {
        eprintln!("构建失败：项目里没找到 .jsh / .jishi 源码（可用 --入口 指定）");
        return ExitCode::from(1);
    }

    let (模块, 用到的, 依赖表) = match 算闭包(&根, &文件们, &附加) {
        Ok(v) => v,
        Err(e) => {
            eprintln!("{e}");
            return ExitCode::from(1);
        }
    };
    let 全部 = 全部模块(&根);
    let 未包含: Vec<String> = 全部.iter().filter(|m| !模块.contains(m)).cloned().collect();

    // cargo build（wasm 模块裁剪靠 JISHI_WASM_MODULES 环境变量）
    let 环境值 = if 模块.len() == 全部.len() { String::new() } else { 模块.join(",") };
    let cargo = std::env::var("CARGO").unwrap_or_else(|_| "cargo".to_string());
    println!("基石 wasm 构建（{}）", if 环境值.is_empty() { "全量" } else { "按导入闭包裁剪" });
    println!("  项目：{}（{} 个源码文件）", 项目串, 文件们.len());
    println!("  模块：{} / {}（{}）", 模块.len(), 全部.len(), 模块.join(" "));
    let r = Command::new(&cargo)
        .args(["build", "--target", "wasm32-unknown-unknown", "--release", "--locked"])
        .current_dir(根.join("wasm"))
        .env("JISHI_WASM_MODULES", &环境值)
        .output();
    let 输出 = match r {
        Ok(o) => o,
        Err(e) => {
            eprintln!("构建失败：跑不起 cargo（{e}）。需要 Rust 工具链与 wasm32-unknown-unknown 目标");
            return ExitCode::from(1);
        }
    };
    if !输出.status.success() {
        let 信 = String::from_utf8_lossy(&输出.stderr);
        let 尾: Vec<&str> = 信.lines().rev().take(30).collect();
        eprintln!("构建失败：cargo build 返回 {}", 输出.status);
        for l in 尾.into_iter().rev() {
            eprintln!("  {l}");
        }
        if 信.contains("target may not be installed") || 信.contains("can't find crate for `std`") {
            eprintln!("提示：先装 wasm 目标 —— rustup target add wasm32-unknown-unknown");
        }
        return ExitCode::from(1);
    }
    let 产物 = 根
        .join("wasm")
        .join("target")
        .join("wasm32-unknown-unknown")
        .join("release")
        .join("jishi_wasm.wasm");
    let 字节 = match fs::read(&产物) {
        Ok(b) => b,
        Err(e) => {
            eprintln!("构建失败：cargo 说成功了但找不到产物 {}（{e}）", 产物.display());
            return ExitCode::from(1);
        }
    };

    // 输出目录
    let 出 = PathBuf::from(出目.unwrap_or_else(|| "wasm_产物".to_string()));
    if let Err(e) = fs::create_dir_all(&出) {
        eprintln!("构建失败：建不出输出目录 {}（{e}）", 出.display());
        return ExitCode::from(1);
    }
    let wasm路 = 出.join("jishi_wasm.wasm");
    let br路 = 出.join("jishi_wasm.wasm.br");
    let 清单路 = 出.join("模块清单.json");
    if let Err(e) = fs::write(&wasm路, &字节) {
        eprintln!("构建失败：写 {} 出错（{e}）", wasm路.display());
        return ExitCode::from(1);
    }
    let 压缩 = crate::brotli::压缩(&字节);
    if let Err(e) = fs::write(&br路, &压缩) {
        eprintln!("构建失败：写 {} 出错（{e}）", br路.display());
        return ExitCode::from(1);
    }

    // 模块清单（纯模块信息；同一份源码/同一组模块两次构建字节一致）
    let mut 清单 = String::new();
    清单.push_str("{\n");
    清单.push_str("  \"格式\": \"基石wasm模块清单\",\n");
    清单.push_str("  \"版\": 1,\n");
    清单.push_str(&format!("  \"版本\": {},\n", json串(crate::langdata::LANG_VERSION)));
    清单.push_str(&format!("  \"项目\": {},\n", json串(&项目串.replace('\\', "/"))));
    清单.push_str("  \"模块\": [");
    for (i, m) in 模块.iter().enumerate() {
        if i > 0 {
            清单.push_str(", ");
        }
        清单.push_str(&json串(m));
    }
    清单.push_str("],\n  \"详情\": [\n");
    for (i, m) in 模块.iter().enumerate() {
        let deps = 依赖表
            .iter()
            .find(|(n, _)| n == m)
            .map(|(_, d)| d.clone())
            .unwrap_or_default();
        let 源 = if 内嵌库.contains(&m.as_str()) { "基石库" } else { "原生" };
        let 数 = crate::stdlib_sigs::模块函数们(m).map(|f| f.len()).unwrap_or(0);
        清单.push_str(&format!(
            "    {{\"名\": {}, \"来源\": {}, \"函数数\": {}, \"依赖\": [{}]}}{}\n",
            json串(m),
            json串(源),
            数,
            deps.iter().map(|d| json串(d)).collect::<Vec<_>>().join(", "),
            if i + 1 < 模块.len() { "," } else { "" }
        ));
    }
    清单.push_str("  ],\n  \"用到的\": [");
    for (i, m) in 用到的.iter().enumerate() {
        if i > 0 {
            清单.push_str(", ");
        }
        清单.push_str(&json串(m));
    }
    清单.push_str(&format!(
        "],\n  \"总模块\": {},\n  \"包含数\": {},\n  \"未包含数\": {}\n}}\n",
        全部.len(),
        模块.len(),
        未包含.len()
    ));
    if let Err(e) = fs::write(&清单路, 清单) {
        eprintln!("构建失败：写 {} 出错（{e}）", 清单路.display());
        return ExitCode::from(1);
    }

    let 率 = if 字节.is_empty() {
        0.0
    } else {
        压缩.len() as f64 * 100.0 / 字节.len() as f64
    };
    println!("  未包含：{} 个", 未包含.len());
    println!("  wasm：{}（{} 字节 = {}）", wasm路.display(), 字节.len(), mb(字节.len() as u64));
    println!(
        "  wasm.br：{}（{} 字节 = {}，压缩率 {:.1}%）",
        br路.display(),
        压缩.len(),
        mb(压缩.len() as u64),
        率
    );
    println!("  清单：{}", 清单路.display());
    ExitCode::SUCCESS
}
