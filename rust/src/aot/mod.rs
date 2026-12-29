//! M354：AOT 基线产物（`.jaot`）—— 离线编译、装载、校验、回退。
//!
//! 契约见 `docs/执行架构.md` §6（格式 v1、校验顺序、原因词表）。
//! 后端：x86-64（Windows / Linux / macOS）与 AArch64（Linux / macOS，M355）；
//! 其它架构 / wasm 走 stub：`jishi 编译` 明确报「不支持本平台」，装载恒回退解释器。

use std::io::Write;

pub const 魔数: &[u8; 4] = b"JSA1";
pub const 版本: u16 = 1;
pub const 运行时ABI: u16 = 1;
/// `.jaot` 后缀（CLI 默认输出用）。
pub const 后缀: &str = ".jaot";

#[cfg(all(
    feature = "jit",
    any(
        all(target_arch = "x86_64", any(target_os = "windows", target_os = "linux", target_os = "macos")),
        all(target_arch = "aarch64", any(target_os = "linux", target_os = "macos")),
    )
))]
mod real;
#[cfg(all(
    feature = "jit",
    any(
        all(target_arch = "x86_64", any(target_os = "windows", target_os = "linux", target_os = "macos")),
        all(target_arch = "aarch64", any(target_os = "linux", target_os = "macos")),
    )
))]
mod pgo;
#[cfg(all(
    feature = "jit",
    any(
        all(target_arch = "x86_64", any(target_os = "windows", target_os = "linux", target_os = "macos")),
        all(target_arch = "aarch64", any(target_os = "linux", target_os = "macos")),
    )
))]
pub use real::{编译产物, 装载, 已装载};
#[cfg(all(
    feature = "jit",
    any(
        all(target_arch = "x86_64", any(target_os = "windows", target_os = "linux", target_os = "macos")),
        all(target_arch = "aarch64", any(target_os = "linux", target_os = "macos")),
    )
))]
pub fn 支持() -> bool {
    true
}

#[cfg(not(all(
    feature = "jit",
    any(
        all(target_arch = "x86_64", any(target_os = "windows", target_os = "linux", target_os = "macos")),
        all(target_arch = "aarch64", any(target_os = "linux", target_os = "macos")),
    )
)))]
mod stub {
    use super::装载期望;
    use std::rc::Rc;

    pub struct 已装载;

    impl 已装载 {
        pub(crate) fn 取函数(
            &self,
            _code_idx: usize,
        ) -> Option<Rc<crate::codegen::已编函数>> {
            None
        }
        pub(crate) fn 函数数(&self) -> usize {
            0
        }
        pub(crate) fn 取数值(
            &self,
            _code_idx: usize,
        ) -> Option<Rc<crate::codegen::已编函数>> {
            None
        }
        pub(crate) fn 数值数(&self) -> usize {
            0
        }
    }

    pub fn 装载(_字节: &[u8], _期望: &装载期望) -> Result<已装载, String> {
        Err("架构或平台不匹配".to_string())
    }

    pub fn 编译产物(
        _module: &crate::Module,
        _模块键: &str,
        _模块摘要: &str,
        _字节码长: usize,
        _档案: Option<&crate::feedback::档案>,
    ) -> Result<Vec<u8>, String> {
        Err("不支持本平台：AOT 产物仅支持 x86-64 / AArch64（Linux/macOS）".to_string())
    }
}

#[cfg(not(all(
    feature = "jit",
    any(
        all(target_arch = "x86_64", any(target_os = "windows", target_os = "linux", target_os = "macos")),
        all(target_arch = "aarch64", any(target_os = "linux", target_os = "macos")),
    )
)))]
pub use stub::{编译产物, 装载, 已装载};
#[cfg(not(all(
    feature = "jit",
    any(
        all(target_arch = "x86_64", any(target_os = "windows", target_os = "linux", target_os = "macos")),
        all(target_arch = "aarch64", any(target_os = "linux", target_os = "macos")),
    )
)))]
pub fn 支持() -> bool {
    false
}

/// 装载时的期望绑定：当前入口模块的键/摘要/长度 + 运行时模块（同构校验用）。
pub struct 装载期望<'a> {
    pub 模块键: &'a str,
    pub 模块摘要: &'a str,
    pub 字节码长: usize,
    pub 模块: &'a crate::Module,
}

/// 后端平台标识（1=x86_64 2=aarch64；写进产物头与头校验）。
pub fn 当前架构() -> u8 {
    #[cfg(target_arch = "x86_64")]
    {
        1
    }
    #[cfg(target_arch = "aarch64")]
    {
        2
    }
    #[cfg(not(any(target_arch = "x86_64", target_arch = "aarch64")))]
    {
        0
    }
}

/// 主机系统标识（1=windows 2=linux 3=macos）。
pub fn 当前系统() -> u8 {
    #[cfg(target_os = "windows")]
    {
        1
    }
    #[cfg(target_os = "linux")]
    {
        2
    }
    #[cfg(target_os = "macos")]
    {
        3
    }
    #[cfg(not(any(target_os = "windows", target_os = "linux", target_os = "macos")))]
    {
        0
    }
}

fn 开关为真(name: &str) -> bool {
    crate::环境开关为真(name)
}

/// 当前是否禁止 AOT：`JISHI_NO_AOT=1`（仅关 AOT）、`JISHI_NO_TIER1=1`（连 AOT 编译码也禁）、
/// `JISHI_IR=1`（测试路径，忽略 `--aot`）。禁用时静默不装载、不输出。
pub fn 被禁用() -> bool {
    开关为真("JISHI_NO_AOT") || 开关为真("JISHI_NO_TIER1") || 开关为真("JISHI_IR")
}

fn 调试么() -> bool {
    matches!(std::env::var("JISHI_JIT").as_deref(), Ok("调试"))
        || std::env::var("JISHI_JIT_DEBUG").is_ok()
}

/// 运行入口：`--aot <产物>` 装载校验。成功静默装入 VM；失败 stderr 一行中文后回退解释器。
pub fn 尝试装载(
    vm: &mut crate::VM,
    路径: &str,
    前端模块: &jishi_frontend::compiler::Module,
    文件名: &str,
) {
    if 被禁用() {
        return;
    }
    let 结果 = {
        let jbc = match jishi_frontend::jbc::dump_jbc(前端模块) {
            Ok(b) => b,
            Err(_) => return,
        };
        let 键 = crate::feedback::模块键(文件名);
        let 摘要 = crate::crypto::sha256(&jbc);
        let 期望 = 装载期望 {
            模块键: &键,
            模块摘要: &摘要,
            字节码长: jbc.len(),
            模块: vm.模块只读(),
        };
        match std::fs::read(路径) {
            Ok(字节) => 装载(&字节, &期望),
            Err(_) => Err("读不到产物".to_string()),
        }
    };
    match 结果 {
        Ok(已装) => {
            if 调试么() {
                eprintln!("[jit] aot 已装载：{} 个函数", 已装.函数数());
                if 已装.数值数() > 0 {
                    eprintln!("[jit] aot 数值特化：{} 个函数", 已装.数值数());
                }
            }
            vm.设aot(Some(Box::new(已装)));
        }
        Err(因) => {
            eprintln!("AOT 产物不可用：{因}；已回退解释器");
        }
    }
}

/// M360：把嵌入在单文件应用里的 `.jaot` 字节校验后装进 VM。
///
/// 与 `--aot <文件>` 的差别：单文件运行时手里只有载荷里的**字节码 JSON**（没有
/// 前端 `Module`，也算不出 JBC 摘要），所以单文件打包时把 AOT 产物的模块摘要
/// 按「字节码 JSON 字节的 sha256 + 长度」绑定；运行时用同一口径核对，仍然做
/// 引擎版本 / 架构 / ABI / 模块键 / 同构（IR 状态表、栈映射、数值守卫表）全套校验。
/// 返回 `(基线函数数, 数值特化函数数)`；失败返回中文原因（调用方提示后回退解释器）。
pub fn 装载嵌入(
    vm: &mut crate::VM,
    字节码: &[u8],
    产物: &[u8],
) -> Result<(usize, usize), String> {
    let 摘要 = crate::crypto::sha256(字节码);
    let 键 = crate::feedback::模块键(&vm.模块只读().filename);
    let 已装 = {
        let 期望 = 装载期望 {
            模块键: &键,
            模块摘要: &摘要,
            字节码长: 字节码.len(),
            模块: vm.模块只读(),
        };
        装载(产物, &期望)?
    };
    let n = 已装.函数数();
    let m = 已装.数值数();
    if 调试么() {
        eprintln!("[jit] aot 已装载：{n} 个函数");
        if m > 0 {
            eprintln!("[jit] aot 数值特化：{m} 个函数");
        }
    }
    vm.设aot(Some(Box::new(已装)));
    Ok((n, m))
}

// ---------------------------------------------------------------------------
// CLI：`jishi 编译 <入口.jsh> [--输出 <文件.jaot>]`
// ---------------------------------------------------------------------------

fn 用法() -> &'static str {
    "用法：jishi 编译 <入口.jsh> [--输出 <文件.jaot>]\n  \
     生成当前平台的 AOT 产物（默认输出到当前目录 <入口去后缀>.jaot）"
}

/// `jishi 编译` / `jishi-rs 编译` 子命令。
pub fn run_compile(args: &[String]) -> std::process::ExitCode {
    use std::process::ExitCode;
    let mut 入口: Option<String> = None;
    let mut 输出: Option<String> = None;
    let mut 档案: Option<String> = None;
    let mut i = 0usize;
    while i < args.len() {
        let a = args[i].as_str();
        match a {
            "--输出" | "-o" | "--out" => {
                let Some(v) = args.get(i + 1) else {
                    eprintln!("「{a}」后面要跟输出文件路径\n{}", 用法());
                    return ExitCode::from(2);
                };
                输出 = Some(v.clone());
                i += 2;
            }
            "--档案" => {
                let Some(v) = args.get(i + 1) else {
                    eprintln!("「--档案」后面要跟 .jip 文件路径\n{}", 用法());
                    return ExitCode::from(2);
                };
                档案 = Some(v.clone());
                i += 2;
            }
            s if s.starts_with("--输出=") => {
                输出 = Some(s["--输出=".len()..].to_string());
                i += 1;
            }
            s if s.starts_with("--out=") => {
                输出 = Some(s["--out=".len()..].to_string());
                i += 1;
            }
            s if s.starts_with('-') && s != "-" => {
                eprintln!("不认识的选项「{s}」\n{}", 用法());
                return ExitCode::from(2);
            }
            s => {
                if 入口.is_some() {
                    eprintln!("只能给一个入口脚本（多出来「{s}」）\n{}", 用法());
                    return ExitCode::from(2);
                }
                入口 = Some(s.to_string());
                i += 1;
            }
        }
    }
    let Some(入口) = 入口 else {
        eprintln!("{}", 用法());
        return ExitCode::from(2);
    };
    if 开关为真("JISHI_NO_AOT") {
        eprintln!("AOT 已禁用（JISHI_NO_AOT=1）：不生成产物");
        return ExitCode::from(1);
    }
    if 开关为真("JISHI_NO_TIER1") {
        eprintln!("AOT 已禁用（JISHI_NO_TIER1=1）：Tier 1/2 含 AOT 编译码，不生成产物");
        return ExitCode::from(1);
    }
    if !支持() {
        eprintln!("不支持本平台：AOT 产物仅支持 x86-64（Windows/Linux/macOS）");
        return ExitCode::from(1);
    }
    let text = match std::fs::read_to_string(&入口) {
        Ok(t) => t,
        Err(e) => {
            eprintln!("读不到脚本「{入口}」：{e}");
            return ExitCode::from(1);
        }
    };
    let lines: Vec<String> = text
        .replace("\r\n", "\n")
        .replace('\r', "\n")
        .split('\n')
        .map(|s| s.to_string())
        .collect();
    let 前端模块 = match crate::sandbox::compile_module(&text, &入口) {
        Ok(m) => m,
        Err(e) => {
            eprint!("{}", crate::run::render_err(&e, &入口, &lines));
            return ExitCode::from(1);
        }
    };
    let json = jishi_frontend::serialize::dump_json(&前端模块);
    let 运行模块 = match crate::解析字节码(&json) {
        Ok(m) => m,
        Err(e) => {
            eprintln!("字节码加载失败：{e}");
            return ExitCode::from(1);
        }
    };
    let jbc = match jishi_frontend::jbc::dump_jbc(&前端模块) {
        Ok(b) => b,
        Err(e) => {
            eprintln!("JBC 生成失败：{e}");
            return ExitCode::from(1);
        }
    };
    let 键 = crate::feedback::模块键(&入口);
    let 摘要 = crate::crypto::sha256(&jbc);
    // M360：档案缺失 / 损坏 / 绑定不匹配 ⇒ stderr 一行警告，**退回基线 AOT**
    // （不生成错误特化，仍产出可用产物；契约见执行架构 §6.4）。
    let 档 = match 档案.as_deref() {
        None => None,
        Some(路径) => {
            let 结果: Result<crate::feedback::档案, String> = (|| {
                let 文本 = std::fs::read_to_string(路径)
                    .map_err(|e| format!("读不到档案「{路径}」（{e}）"))?;
                let 期望 = crate::feedback::档案键 {
                    字节码摘要: 摘要.clone(),
                    模块键: 键.clone(),
                    模块摘要: 摘要.clone(),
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
    let 字节 = match 编译产物(&运行模块, &键, &摘要, jbc.len(), 档.as_ref()) {
        Ok(b) => b,
        Err(e) => {
            eprintln!("AOT 编译失败：{e}");
            return ExitCode::from(1);
        }
    };
    let 输出路径 = match 输出 {
        Some(p) => std::path::PathBuf::from(p),
        None => {
            let stem = std::path::Path::new(&入口)
                .file_stem()
                .map(|s| s.to_string_lossy().to_string())
                .filter(|s| !s.is_empty())
                .unwrap_or_else(|| "程序".to_string());
            std::path::PathBuf::from(format!("{stem}{后缀}"))
        }
    };
    if let Err(e) = std::fs::write(&输出路径, &字节) {
        eprintln!("写不了产物「{}」：{e}", 输出路径.display());
        return ExitCode::from(1);
    }
    let mut out = std::io::stdout().lock();
    let _ = writeln!(out, "已生成 AOT 产物：{}", 输出路径.display());
    ExitCode::SUCCESS
}
