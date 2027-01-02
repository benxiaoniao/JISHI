//! `jishi` 命令行主入口（`jishi/cli.py` 的移植；R7.4）。
//!
//! 覆盖的范围（与 Python 侧 `cli.main` 逐条对应）：
//!
//! | 开关 | 说明 |
//! |---|---|
//! | `<文件>` / `--stdin` | 跑一段**源码**（位置参数从 R7.4 起是源码，不再是字节码） |
//! | `--load-bytecode` | 输入的是**字节码 JSON 或 JBC 二进制**（配合 `<文件>` / `--stdin`，按魔数自动识别；M325） |
//! | `--dump-bytecode` | 把源码编译成字节码 JSON 打印出来；加 `--二进制` 输出 JBC v1（M325） |
//! | `--ast` | 只打印语法树，不运行 |
//! | `--json-errors` | 报错以 JSON 输出（走 stderr） |
//! | `--sandbox` / `--json-result` | 沙箱执行 + 统一协议 JSON（见 `sandbox.rs`） |
//! | `--timeout N` | 沙箱超时秒数（默认 5） |
//! | `--ai-card` / `--lang-spec` / `--format json` | 语言卡 / 机器可读规格（R7.2） |
//! | `--前端 rust\|自举` | 前端实现：`rust` 默认；`自举` 用开发树 `selfhost/固定种子/编译.jbc`（M331，仅开发/判据） |
//! | `-v` / `--version` | 版本号 |
//!
//! ✅ **R8.4b 起全搬完了**：`-i/--repl`（交互式，见 `crate::repl`）与
//! 医生/新项目/教程 三个子命令（见 `crate::tools`）都在。**包管理（R7.6）不在这里** ——
//! 它是 `crate::packages`（`jishi-rs 安装/卸载/列表/发布/索引/检查`），由 `main.rs`
//! 在进本模块**之前**就分发掉了（与 Python 的 `cli.main` 同一形状）。
//!
//! ⚠️ `--dump-bytecode` 有一处**已知差异**：Python 侧编译前会展开「用基石写的
//! 标准库」（`stdlib-jishi/*.jsh` 编成外壳函数），宿主**不展开** —— 它用的是
//! 原生标准库实现（25 个模块一个不缺）。所以**只有**用到 `参数/容器/统计/迭代`
//! 这四个模块的程序，dump 出来的字节码与 Python 不同；行为一致（M52 的契约，
//! 四执行器对拍盯着）。要把这条也抹平，得把那几个 `.jsh` 嵌进二进制 ——
//! 与「分发形态」是同一件事，留到 R7.6。

use std::path::{Path, PathBuf};
use std::process::ExitCode;

use jishi_frontend::parser::{J, Node};

use crate::jsonw::{dump_compact, Jv};
use crate::sandbox::{self, SandboxOpts};
use crate::JishiError;

/// 命令行选项（与 Python 侧 `argparse` 的默认值逐条对齐）。
#[derive(Default)]
struct Opts {
    file: Option<String>,
    repl: bool,
    ast: bool,
    /// M382：`--ast-json` —— 打印 AST JSON（给 `--walk` / 工具 / 测试用）。
    ast_json: bool,
    /// M382：`--walk-src` —— 直接从源码走树遍历参考执行器（= `--ast-json` + `--walk` 一步）。
    walk_src: bool,
    /// M241：`--check` 只编译不跑（与 Python 侧 `--check` 同一口径）。
    check: bool,
    json_errors: bool,
    /// `--ai-card` 的形态（M116）：
    /// `None` = 没给；`Some("")` = 整张卡；`Some("文本")` = 那个模块的分片卡。
    ai_card: Option<String>,
    /// `--任务 X`（配 `--ai-card`）：按任务打包的分片卡。
    任务: Option<String>,
    /// `--统计`（配 `--ai-card`）：只打印各种卡片的大小对比。
    统计: bool,
    lang_spec: bool,
    sandbox: bool,
    json_result: bool,
    stdin: bool,
    load_bytecode: bool,
    dump_bytecode: bool,
    /// `--二进制`（M325）：配 `--dump-bytecode` 输出 JBC v1 二进制而非 JSON。
    二进制: bool,
    timeout: f64,
    /// `--前端 rust|自举`（M331）：默认 rust；`自举` 用开发树 selfhost/ 的固定种子字节码。
    前端: Option<String>,
    /// `--aot <文件.jaot>`（M354）：显式运行 AOT 产物（校验通过则用其中编译码）。
    aot: Option<String>,
    /// `--不用jit`：关掉 M180 的 JIT，全程走解释器。
    ///
    /// 为什么要有：① 判据要「同一条脚本、同一个二进制、只差这一个开关」的对照；
    /// ② JIT 是**内存安全级**的东西，出事是段错误 —— 排障时第一件事就是关掉它看看。
    不用jit: bool,
    /// M369：`--类型检查` —— 先做可选静态类型检查（E0401–E0405）。
    类型检查: bool,
    /// M362：`jishi 剖析` / `--剖析` —— 打开产品化剖面，跑完把报告写 stderr/文件。
    剖析: bool,
    剖析输出: Option<String>,
    报告json: bool,
    剖析间隔: u64,
    version: bool,
    rest: Vec<String>,
}

pub fn main_cli(args: &[String]) -> ExitCode {
    // 🔴 **M283**：升级换掉的 `bin/jishi.exe` 是**升级命令自己的映像**，
    //    那一趟删不掉（Windows 不让删正在映射的映像），只能改名让路。
    //    「它不属于任何进程了」的第一个时刻就是这里 —— 顺手清掉。
    crate::selfupdate::清升级残留();
    let mut o = Opts { timeout: 5.0, ..Default::default() };
    let 是剖析 = args.iter().any(|x| x == "--剖析" || x == "剖析");
    let mut i = 0;
    let mut seen_file = false;
    while i < args.len() {
        let a = args[i].clone();
        match a.as_str() {
            "--剖析" => o.剖析 = true,
            "--输出" | "--output" if 是剖析 || o.剖析 => {
                match args.get(i + 1) {
                    Some(v) => { o.剖析输出 = Some(v.clone()); i += 1; }
                    None => {
                        eprintln!("「--输出」后面要跟剖析报告文件路径");
                        return ExitCode::from(2);
                    }
                }
            }
            "--间隔" if 是剖析 || o.剖析 => {
                match args.get(i + 1).and_then(|v| v.parse::<u64>().ok()) {
                    Some(v) if v >= 1 => { o.剖析间隔 = v; i += 1; }
                    _ => {
                        eprintln!("「--间隔」后面要跟一个正整数（采样间隔，默认 128）");
                        return ExitCode::from(2);
                    }
                }
            }
            "--json" if 是剖析 || o.剖析 => o.报告json = true,
            "-i" | "--repl" => o.repl = true,
            "--ast" => o.ast = true,
            "--ast-json" => o.ast_json = true,
            "--walk-src" => o.walk_src = true,
            "--check" => o.check = true,
            "--类型检查" => o.类型检查 = true,
            "--json-errors" => o.json_errors = true,
            "--ai-card" => {
                o.ai_card = Some(String::new());
                // 与 Python 侧 `nargs="?"` 对齐：后面跟一个**不像选项**的词就当成模块名
                // （`--ai-card 文本`）。`--ai-card --任务 X` 里那个 `--任务` 不会被吃掉。
                if let Some(n) = args.get(i + 1) {
                    if !n.starts_with('-') {
                        o.ai_card = Some(n.clone());
                        i += 1;
                    }
                }
            }
            "--任务" => {
                if let Some(v) = args.get(i + 1) {
                    o.任务 = Some(v.clone());
                    i += 1;
                }
            }
            "--统计" => o.统计 = true,
            "--lang-spec" => o.lang_spec = true,
            "--sandbox" => o.sandbox = true,
            "--不用jit" | "--no-jit" => o.不用jit = true,
            "--aot" => {
                match args.get(i + 1) {
                    Some(v) => { o.aot = Some(v.clone()); i += 1; }
                    None => {
                        eprintln!("「--aot」后面要跟 .jaot 产物文件路径");
                        return ExitCode::from(2);
                    }
                }
            }
            "--json-result" => o.json_result = true,
            "--stdin" => o.stdin = true,
            "--load-bytecode" => o.load_bytecode = true,
            "--dump-bytecode" => o.dump_bytecode = true,
            "--二进制" => o.二进制 = true,
            "--前端" => {
                match args.get(i + 1) {
                    Some(v) => { o.前端 = Some(v.clone()); i += 1; }
                    None => {
                        eprintln!("「--前端」后面要跟一个值：rust 或 自举");
                        return ExitCode::from(2);
                    }
                }
            }
            "--no-cache" => {}          // 宿主没有 AST 缓存：接受就等于生效
            "-v" | "--version" => o.version = true,
            "--format" | "--timeout" => {
                // 这两个跟一个值。`--format` 只有 json 一种，值本身不校验。
                let val = args.get(i + 1).cloned().unwrap_or_default();
                if a == "--timeout" {
                    match val.parse::<f64>() {
                        Ok(t) => o.timeout = t,
                        Err(_) => {
                            eprintln!("--timeout 需要一个数字");
                            return ExitCode::from(2);
                        }
                    }
                }
                i += 1;
            }
            _ => {
                if let Some(v) = a.strip_prefix("--前端=") {
                    o.前端 = Some(v.to_string());
                } else if let Some(v) = a.strip_prefix("--timeout=") {
                    match v.parse::<f64>() {
                        Ok(t) => o.timeout = t,
                        Err(_) => {
                            eprintln!("--timeout 需要一个数字");
                            return ExitCode::from(2);
                        }
                    }
                } else if a.starts_with("--format=") {
                    // 忽略：只有 json 一种格式
                } else if let Some(v) = a.strip_prefix("--aot=") {
                    o.aot = Some(v.to_string());
                } else if a.starts_with('-') && a != "-" {
                    // 与 Python 侧 `parse_known_args` 同口径：认不出的参数落到 extras
                    o.rest.push(a);
                } else if !seen_file {
                    seen_file = true;
                    o.file = Some(a);
                } else {
                    o.rest.push(a);
                }
            }
        }
        i += 1;
    }

    if o.aot.is_some() && o.load_bytecode {
        eprintln!("「--aot」需要同时给入口源码（不能和 --load-bytecode 一起用）");
        return ExitCode::from(2);
    }
    if o.类型检查 && o.load_bytecode {
        eprintln!("「--类型检查」需要源码（不能和 --load-bytecode 一起用）");
        return ExitCode::from(2);
    }
    if let Err(e) = 前端选项(o.前端.as_deref()) {
        eprintln!("{e}");
        return ExitCode::from(2);
    }
    if o.version {
        println!("基石 jishi {}", crate::langdata::LANG_VERSION);
        return ExitCode::SUCCESS;
    }
    // ⚠️ 与 Python 侧同序：语言卡 / 规格**先于**字节码与运行判断。
    if let Some(模块) = o.ai_card.as_deref() {
        let 模块 = if 模块.is_empty() { None } else { Some(模块) };
        if 模块.map(|m| m.ends_with(".jsh")).unwrap_or(false) {
            // 防手滑：`--ai-card 脚本.jsh` 会被当成模块名 —— 与 Python 侧同一句话
            let m = 模块.unwrap_or("");
            eprintln!("--ai-card 后面跟的是**模块名**；要跑脚本请写 `jishi {m}`（或者把 --ai-card 放到脚本名后面）");
            return ExitCode::from(2);
        }
        if o.统计 {
            // 大小对比（**字符数**，不是精确 token）—— 与 Python 侧同一份算法
            for (名, 大小) in crate::langspec::卡统计() {
                println!("{名}\t{大小}");
            }
            return ExitCode::SUCCESS;
        }
        match crate::langspec::render_ai_card(模块, o.任务.as_deref()) {
            Ok(文) => {
                println!("{文}");
                return ExitCode::SUCCESS;
            }
            Err(e) => {
                eprintln!("{e}");
                return ExitCode::from(2);
            }
        }
    }
    if o.lang_spec {
        println!("{}", crate::langspec::lang_spec_json());
        return ExitCode::SUCCESS;
    }
    if o.file.is_none() && !o.stdin {
        // R8.4b：与 Python 同口径 —— **没给文件就进 REPL**（`jishi` 与 `jishi -i`
        // 都是这个行为），不再打用法然后退 2。
        return crate::repl::run_repl();
    }
    run_file(&o)
}

/// **M296 / B2**：函数里漏写 `令` 的赋值 —— **编译前**就查，四个宿主同一条。
///
/// 与 Python 侧 `declcheck.检查` 是同一份规则（`frontend/src/declcheck.rs`），
/// 报错文案也逐字相同：一个程序在这边报、在那边也报，句子一模一样。
///
/// ⚠️ 必须在**本地包展开之前**调（与 Python 侧同序）：展开会把包的源码包进一个
/// 外壳函数，那时再查就是「我们的展开写错了」，不是用户写错了。
pub fn 漏写令(prog: &Node) -> Option<crate::JishiError> {
    let v = jishi_frontend::declcheck::第一处(prog)?;
    Some(crate::JishiError {
        type_name: jishi_frontend::declcheck::标题.to_string(),
        message: jishi_frontend::declcheck::消息(&v),
        code: Some("E0306".to_string()),
        line: Some(v.line),
        col: Some(v.col),
        underline: None,
        hint: Some(jishi_frontend::declcheck::提示(&v)),
        fix: None,
        trace: Vec::new(),
        file: None,
        cause: None,
    })
}

/// M242 / I2-③：**文件顶层定义过的名字**（`令` / `函数` / `类`）。
///
/// 🔴 **为什么扫 AST 而不是读前端的 `bound`**：那个在两个前端上不一致
/// （`遍历 f 在 …` 的 `f` 一边有一边没有），而「四执行器文案逐字一致」是硬约束。
/// AST 是两端**逐字一致**的（conformance 的 `ast` 阶段已对拍 188/188），
/// 所以扫出来的必然相同。与 Python 侧 `interpreter.py::顶层名字们` 同一口径。
pub(crate) fn 顶层名字们(prog: &Node) -> Vec<String> {
    let mut 出: Vec<String> = Vec::new();
    let Some(J::List(body)) = prog.fields.iter().find(|(k, _)| *k == "body").map(|(_, v)| v)
    else {
        return 出;
    };
    for it in body {
        let J::Node(st) = it else { continue };
        match st.kind {
            "Assign" => {
                let Some((_, t)) = st.fields.iter().find(|(k, _)| *k == "target") else { continue };
                match t {
                    J::Node(tn) if tn.kind == "Name" => {
                        if let Some(J::Str(s)) = tn.fields.iter().find(|(k, _)| *k == "id").map(|(_, v)| v) {
                            出.push(s.clone());
                        }
                    }
                    J::Node(tn) if tn.kind == "TargetList" => {
                        if let Some(J::List(ns)) = tn.fields.iter().find(|(k, _)| *k == "names").map(|(_, v)| v) {
                            for one in ns {
                                if let J::Node(o) = one {
                                    if let Some(J::Str(s)) = o.fields.iter().find(|(k, _)| *k == "id").map(|(_, v)| v) {
                                        出.push(s.clone());
                                    }
                                }
                            }
                        }
                    }
                    _ => {}
                }
            }
            "FuncDef" | "ClassDef" | "RecordDef" => {
                if let Some(J::Str(s)) = st.fields.iter().find(|(k, _)| *k == "name").map(|(_, v)| v) {
                    出.push(s.clone());
                }
            }
            _ => {}
        }
    }
    出.retain(|x| !x.starts_with('_'));
    出.sort();
    出.dedup();
    出.truncate(12);
    出
}

/// M242 / I2-③：把「文件里定义过的名字」拼进 hint（与 Python 侧**逐字一致**）。
pub(crate) fn 名字清单hint(名们: &[String]) -> String {
    if 名们.is_empty() {
        return String::new();
    }
    format!("\n文件里定义过的名字：{}", 名们.join("、"))
}

/// M362：把 CLI 的剖析开关变成 `profiler::选项`（默认关；只有 `剖析`/`--剖析` 开）。
fn 构造剖析选项(o: &Opts) -> Option<crate::profiler::选项> {
    if !o.剖析 {
        return None;
    }
    Some(crate::profiler::选项 {
        输出: o.剖析输出.as_ref().map(PathBuf::from),
        报告json: o.报告json,
        间隔: if o.剖析间隔 == 0 { 128 } else { o.剖析间隔 },
    })
}

/// M362：生成并输出剖析报告（`--输出 <文件>` 写文件；否则打 stderr）。
/// 只写报告，不改程序 stdout / 退出码。
fn 输出剖析报告(vm: &mut crate::VM, o: &Opts) {
    let Some(cfg) = 构造剖析选项(o) else { return };
    let 文 = vm.生成剖析报告();
    match &cfg.输出 {
        Some(p) => {
            if let Some(父) = p.parent() {
                if !父.as_os_str().is_empty() {
                    let _ = std::fs::create_dir_all(父);
                }
            }
            if let Err(e) = std::fs::write(p, 文.as_bytes()) {
                eprintln!("剖析报告写不进「{}」：{e}", p.display());
            }
        }
        None => eprint!("{文}"),
    }
}

fn run_file(o: &Opts) -> ExitCode {
    // M177：告诉 `窗口` 脚本在哪儿 —— 装好的程序工作目录是安装目录，
    // 而页面文件跟脚本放一起（`app/`）。见 `window::绝对路径` 的说明。
    if let Some(f) = o.file.as_deref() {
        if let Some(父) = std::path::Path::new(f).parent() {
            let 父 = if 父.as_os_str().is_empty() { std::path::Path::new(".") } else { 父 };
            if let Ok(全) = std::fs::canonicalize(父) {
                let s = 全.display().to_string();
                let s = s.strip_prefix(r"\\?\").unwrap_or(&s);
                crate::stdlib::window::设脚本目录(s);
            }
        }
    }
    // `--load-bytecode`：输入的是字节码（JSON 文本或 M325 的 JBC 二进制）。
    // 必须按**字节**读：JBC 是二进制，过不了 `read_source` 的 UTF-8 校验。
    if o.load_bytecode {
        let data = if o.stdin {
            read_stdin_bytes()
        } else {
            match read_file_bytes(o.file.as_deref().unwrap_or("")) {
                Ok(b) => b,
                Err(code) => return code,
            }
        };
        return run_bytecode(&data, o);
    }

    let (text, filename) = if o.stdin {
        (read_stdin(), "<stdin>".to_string())
    } else {
        match read_source(o.file.as_deref().unwrap_or("")) {
            Ok(t) => t,
            Err(code) => return code,
        }
    };

    let lines: Vec<String> = text.replace("\r\n", "\n").replace('\r', "\n")
        .split('\n').map(|s| s.to_string()).collect();

    if 是自举(o) {
        if o.类型检查 {
                        eprintln!("自举前端不支持「--类型检查」：该模式不支持（类型检查由宿主静态检查器提供）；请用默认 rust 前端，或跑 `jishi 源码静态检查 --类型检查`");
            return ExitCode::from(2);
        }
        return run_selfhost_frontend(o, &filename, &lines, &text);
    }

    if o.dump_bytecode {
        return match sandbox::compile_module(&text, &filename) {
            Ok(m) => {
                if o.二进制 {
                    match jishi_frontend::jbc::dump_jbc(&m) {
                        Ok(bytes) => {
                            use std::io::Write;
                            let out = std::io::stdout();
                            let mut lock = out.lock();
                            if lock.write_all(&bytes).is_err() || lock.flush().is_err() {
                                return ExitCode::from(1);
                            }
                        }
                        Err(e) => {
                            eprintln!("字节码生成失败：{e}");
                            return ExitCode::from(1);
                        }
                    }
                } else {
                    println!("{}", jishi_frontend::serialize::dump_json(&m));
                }
                ExitCode::SUCCESS
            }
            Err(e) => report(&e, &filename, &text.split('\n').map(str::to_string)
                                 .collect::<Vec<_>>(), o.json_errors),
        };
    }

    // 沙箱 / 统一协议结果：走 run_sandboxed，输出 protocol JSON。
    if o.sandbox || o.json_result {
        let opts = SandboxOpts { timeout: o.timeout, ..Default::default() };
        let result = sandbox::run_sandboxed(&text, &opts, &filename);
        let ok = result.starts_with("{\"ok\": true");
        println!("{result}");
        return if ok { ExitCode::SUCCESS } else { ExitCode::from(1) };
    }

    // 先解析（解析错也当一条错误报 —— 与 Python 侧「先解析再跑」同序）
    let prog = match jishi_frontend::parser::parse(&text, &filename) {
        Ok(p) => p,
        Err(e) => return report(&sandbox::parse_err_to_jishi(&e), &filename, &lines,
                                o.json_errors),
    };

    if o.ast {
        println!("{}", dump_ast(&J::Node(Box::new(prog)), 0));
        return ExitCode::SUCCESS;
    }

    // M382：`--ast-json`（AST JSON，给 `--walk`/工具/测试）与 `--walk-src`（源码直接走
    // Rust 树遍历参考执行器——不必先落盘 AST JSON，也给 `check_engines` 省一次进程）。
    if o.ast_json {
        println!("{}", crate::json::stringify(&crate::ast_node_to_json(&prog)));
        return ExitCode::SUCCESS;
    }
    if o.walk_src {
        // M382：**与正常执行同序的编译期检查**也要做（walker 不过编译器，但「编译期就该
        // 报的错」必须与 VM 一致）：漏写 `令`（E0306）→ 本地包展开 → 编译器作用域错（E0301）。
        crate::set_args(o.rest.clone());
        if let Some(e) = crate::run::漏写令(&prog) {
            return report(&e, &filename, &lines, o.json_errors);
        }
        let prog = match crate::localpkg::expand(&prog, &filename) {
            Ok(p) => p,
            Err(e) => return report(&e, &filename, &lines, o.json_errors),
        };
        let module = jishi_frontend::compiler::compile_program_embedded(
            &prog, &filename, crate::内嵌库模块());
        if let Some((名, 行, 列)) = module.errors.first() {
            let 名们 = 顶层名字们(&prog);
            let e = crate::JishiError {
                type_name: "找不到这个名字".to_string(),
                code: Some("E0301".to_string()),
                message: format!("找不到名字「{名}」"),
                hint: Some(format!(
                    "「{名}」是在**块里**（循环体 / 如果分支 / 尝试体…）`令` 的 —— 它只在那个块里有效（M231 块级作用域）。要在块外用它，就在块**之前**先 `令 {名} = …` 声明一下{后续}",
                    后续 = 名字清单hint(&名们))),
                line: Some(*行),
                col: Some(*列),
                underline: None,
                fix: None,
                trace: Vec::new(),
                file: None,
                cause: None,
            };
            return report(&e, &filename, &lines, o.json_errors);
        }
        let ast_json = crate::json::stringify(&crate::ast_node_to_json(&prog));
        return match crate::run_walk(&ast_json, Some(&filename)) {
            Ok(out) => { print!("{out}"); ExitCode::SUCCESS }
            Err((out, e)) => { print!("{out}"); eprint!("{e}"); ExitCode::from(1) }
        };
    }

    // M369：可选静态类型检查（默认关；不改默认语义）。有错就按错误报并退 1；
    // 没错继续正常运行（`--check` 走下面的「编译 + 静态检查」统一路径，M371）。
    if o.类型检查 && !o.check {
        let issues = crate::typecheck::检查(&prog);
        if !issues.is_empty() {
            if o.json_errors {
                let mut s = String::from("{\"ok\": false, \"errors\": [");
                for (i, x) in issues.iter().enumerate() {
                    if i > 0 { s.push_str(", "); }
                    let title = crate::errcodes::title(&x.code).unwrap_or("");
                    s.push_str(&format!(
                        "{{\"code\": {}, \"title\": {}, \"message\": {}, \"line\": {}, \"col\": {}, \"hint\": {}, \"name\": {}}}",
                        crate::checker::jstr(&x.code), crate::checker::jstr(title),
                        crate::checker::jstr(&x.message), x.line, x.col,
                        crate::checker::jstr(&x.hint), crate::checker::jstr(&x.name)));
                }
                s.push_str("]}");
                eprintln!("{s}");
            } else {
                for x in &issues {
                    eprintln!("{}", x.format(&filename));
                }
            }
            return ExitCode::from(1);
        }
    }

    // 🔴 **M296 / B2**：函数里漏写 `令` 的赋值 —— 编译前先查（在**展开之前**，
    // 与 Python 侧同序）。放在 `--ast` 之后：`--ast` 只是看树，不是编译。
    if let Some(e) = crate::run::漏写令(&prog) {
        return report(&e, &filename, &lines, o.json_errors);
    }

    // M145：本地包在编译期展开（`导入 图片格式转换 从 本地包` → 一次函数调用）。
    // 放在 `--ast` 之后：`--ast` 看的是**用户写的**那棵树，不是展开后的。
    let prog = match crate::localpkg::expand(&prog, &filename) {
        Ok(p) => p,
        Err(e) => return report(&e, &filename, &lines, o.json_errors),
    };

    let module = jishi_frontend::compiler::compile_program_embedded(
        &prog, &filename, crate::内嵌库模块());
    // 🔴 **M231**：编译期错误（目前只有一种：「循环外读循环体里才引入的名字」）。
    // 运行期报不了这个 —— 模块级变量在全局里有个格子，`LOAD_GLOBAL` 照样读得到。
    if let Some((名, 行, 列)) = module.errors.first() {
        let 名们 = 顶层名字们(&prog);
        let e = crate::JishiError {
            type_name: "找不到这个名字".to_string(),
            code: Some("E0301".to_string()),
            message: format!("找不到名字「{名}」"),
            hint: Some(format!(
                "「{名}」是在**块里**（循环体 / 如果分支 / 尝试体…）`令` 的 —— 它只在那个块里有效（M231 块级作用域）。要在块外用它，就在块**之前**先 `令 {名} = …` 声明一下{后续}",
                后续 = 名字清单hint(&名们))),
            line: Some(*行),
            col: Some(*列),
            underline: None,
            fix: None,
            trace: Vec::new(),
            file: None,
            cause: None,
        };
        return report(&e, &filename, &lines, o.json_errors);
    }
    if o.check {
        // 🔴 **M241 / H4**：`jishi-rs --check` —— 只编译，不跑。
        // 到这儿说明：分词 / 语法 / 本地包展开 / 编译 / 作用域解析 全过了。
        // 运行期错误（类型、找不到文件）**不在这里报** —— 那要真跑才知道。
        // 与 Python 侧 `oracle/jishi/cli.py` 的 `--check` 同一口径。
        //
        // M371：与 Python 侧对齐 —— 编译后再跑一遍静态检查，把 **error 级**问题
        // 一起报出来（模块级先用后定义 E0301 / 未知模块成员等）；只报 error，
        // warning 不挡 `--check`。以前 Rust 宿主只编译，同样的文件 Python `--check`
        // 退 1、Rust 退 0（「同一套名字解析」没做到）。
        let sym = crate::checker::Symbols::from_host();
        let empty: std::collections::HashSet<String> = std::collections::HashSet::new();
        let errs: Vec<crate::checker::Issue> =
            crate::checker::check_source_extra_typed(
                &text, &filename, &sym, &empty, o.类型检查)
            .into_iter()
            .filter(|x| x.level == crate::checker::LEVEL_ERROR)
            .collect();
        if !errs.is_empty() {
            if o.json_errors {
                let mut s = String::from("{\"ok\": false, \"errors\": [");
                for (i, x) in errs.iter().enumerate() {
                    if i > 0 { s.push_str(", "); }
                    s.push_str(&format!(
                        "{{\"code\": {}, \"level\": {}, \"line\": {}, \"col\": {}, \"message\": {}, \"hint\": {}, \"name\": {}}}",
                        crate::checker::jstr(&x.code), crate::checker::jstr(x.level),
                        x.line, x.col, crate::checker::jstr(&x.message),
                        crate::checker::jstr(&x.hint), crate::checker::jstr(&x.name)));
                }
                s.push_str("]}");
                println!("{s}");
            } else {
                for x in &errs {
                    eprintln!("{}", x.format(&filename));
                }
            }
            return ExitCode::from(1);
        }
        if o.json_errors {
            println!("{{\"ok\": true, \"errors\": []}}");
        }
        return ExitCode::SUCCESS;
    }
    // M359：前端 `Module` 直接装进 VM（不再 `dump_json` → `解析字节码` 往返；
    // 摘要仍只在采集/载入请求时对规范 JBC 字节算）。
    crate::set_args(o.rest.clone());
    let mut vm = match crate::load_module_from_frontend(&module) {
        Ok(v) => v,
        Err(e) => {
            eprintln!("字节码加载失败：{e}");
            return ExitCode::from(1);
        }
    };
    // M150：**脚本模式边跑边写**。以前这里是「跑完再 `print!(get_output)`」——
    // 于是 `打印("请输入")` + `输入()` 在用户眼里就是死机（提示语要等进程退出才出）。
    // `--json-result` / `--sandbox` 在上面已经 return 了（它们要捕获进 JSON），
    // DAP 走 `crate::dap`，都不经过这里。
    #[cfg(feature = "jit")]
    vm.设jit(!o.不用jit);
    // M354：`--aot` 显式产物（校验通过则优先用编译码；失败一行中文后回退）
    if let Some(路径) = o.aot.as_deref() {
        crate::aot::尝试装载(&mut vm, 路径, &module, &filename);
    }
    // M362：`剖析` / `--剖析` 打开剖面（默认关；不改变程序输出与退出码）
    if let Some(opt) = 构造剖析选项(o) {
        vm.开启剖析(opt);
    }
    crate::set_stream_output(&mut vm, true);
    match vm.run() {
        // 输出已经随写随到终端，这里**不再补打**（否则会重复一遍）。
        Ok(()) => {
            输出剖析报告(&mut vm, o);
            // M343 自检口：程序正常跑完后设了 JISHI_TEST_PANIC 就主动 panic（wasm 不带 crash 模块）
            #[cfg(not(target_arch = "wasm32"))]
            crate::crash::触发测试恐慌();
            ExitCode::SUCCESS
        }
        // 出错前打印过的内容同样已经出去了，只补报错本身。
        Err(e) => {
            let 码 = report(&e, &filename, &lines, o.json_errors);
            输出剖析报告(&mut vm, o);
            码
        }
    }
}

/// `--load-bytecode`：字节码（JSON 文本 / JBC 二进制）→ VM。
fn run_bytecode(data: &[u8], o: &Opts) -> ExitCode {
    crate::set_args(o.rest.clone());
    let mut vm = match crate::load_module_bytes(data) {
        Ok(v) => v,
        Err(e) => {
            eprintln!("字节码加载失败：{e}");
            return ExitCode::from(1);
        }
    };
    #[cfg(feature = "jit")]
    vm.设jit(!o.不用jit);
    // M362：剖析（`--load-bytecode` 路径也支持；报告同样只走 stderr/文件）
    if let Some(opt) = 构造剖析选项(o) {
        vm.开启剖析(opt);
    }
    // M150：与脚本路径同一条边界（见上面那段注释）。
    crate::set_stream_output(&mut vm, true);
    match vm.run() {
        Ok(()) => {
            输出剖析报告(&mut vm, o);
            #[cfg(not(target_arch = "wasm32"))]
            crate::crash::触发测试恐慌();
            ExitCode::SUCCESS
        }
        Err(e) => {
            // 字节码里没有源码文本，源码框按 `filename` 现读（`render_error` 负责）。
            if o.json_errors {
                let payload = Jv::Obj(vec![
                    ("ok".to_string(), Jv::Bool(false)),
                    ("errors".to_string(),
                     Jv::Arr(vec![sandbox::error_json(&e)])),
                ]);
                eprintln!("{}", dump_compact(&payload));
            } else {
                eprint!("{}", crate::render_error(&vm, &e));
            }
            输出剖析报告(&mut vm, o);
            ExitCode::from(1)
        }
    }
}

/// 报错：`--json-errors` 给机器读的 JSON（**走 stderr**），否则给渲染块。
fn report(e: &JishiError, filename: &str, lines: &[String], json_errors: bool) -> ExitCode {
    if json_errors {
        let payload = Jv::Obj(vec![
            ("ok".to_string(), Jv::Bool(false)),
            ("errors".to_string(), Jv::Arr(vec![sandbox::error_json(e)])),
        ]);
        eprintln!("{}", dump_compact(&payload));
    } else {
        eprint!("{}", render_err(e, filename, lines));
    }
    ExitCode::from(1)
}

/// 渲染报错块 —— 源码行从**内存里那份**取（`--stdin` 时磁盘上没有这个文件）。
pub fn render_err(e: &JishiError, filename: &str, lines: &[String]) -> String {
    // M199 / E5：包内函数报错时 `e.file` 是包里那个文件，**不是**入口脚本。
    // 那时要换文件显示、并去读那个文件的行 —— 拿入口脚本的 `lines` 去索引
    // 只会画出另一段代码（或者越界什么都不画），比不画更误导。
    if let Some(文件) = e.file.as_deref() {
        if 文件 != filename {
            let 全 = std::fs::read_to_string(文件)
                .ok()
                .map(|t| t.replace("\r\n", "\n").replace('\r', "\n"));
            return crate::render_error_with(e, 文件, &|line| {
                if line < 1 {
                    return None;
                }
                全.as_ref()
                    .and_then(|t| t.lines().nth((line - 1) as usize))
                    .map(|s| s.to_string())
            });
        }
    }
    crate::render_error_with(e, filename, &|line| {
        if line >= 1 {
            lines.get((line - 1) as usize).cloned()
        } else {
            None
        }
    })
}

// ---------------------------------------------------------------------------
// 读文件 / 读 stdin（与 Python `_read_source` / `_read_stdin` 同口径）
// ---------------------------------------------------------------------------

fn read_stdin() -> String {
    use std::io::Read;
    let mut data: Vec<u8> = Vec::new();
    let _ = std::io::stdin().read_to_end(&mut data);
    // 字节 → UTF-8（非法字节替换成 U+FFFD，让词法器给出中文错，而不是解码处崩）
    String::from_utf8_lossy(&data).to_string()
}

/// 按字节读标准输入（M325：`--load-bytecode --stdin` 要原样拿到 JBC 字节）。
fn read_stdin_bytes() -> Vec<u8> {
    use std::io::Read;
    let mut data: Vec<u8> = Vec::new();
    let _ = std::io::stdin().read_to_end(&mut data);
    data
}

/// 按字节读文件（M325：`--load-bytecode` 用）。报错口径与 [`read_source`] 相同，
/// 只是**不做 UTF-8 校验**（JBC 是二进制）。
fn read_file_bytes(path: &str) -> Result<Vec<u8>, ExitCode> {
    use std::io::ErrorKind::*;
    if Path::new(path).is_dir() {
        eprintln!("「{path}」是个目录。要整个目录一起处理请用：\
「jishi 格式化 {path} --check」或「… --write」；只想看一个文件就把文件名写全");
        return Err(ExitCode::from(2));
    }
    match std::fs::read(path) {
        Ok(b) => Ok(b),
        Err(e) => {
            let code = match e.kind() {
                NotFound => {
                    eprintln!("找不到文件「{path}」");
                    1
                }
                PermissionDenied => {
                    eprintln!("没有权限读取「{path}」");
                    2
                }
                _ => {
                    eprintln!("读不了文件「{path}」：{e}");
                    2
                }
            };
            Err(ExitCode::from(code as u8))
        }
    }
}

/// 读源码文件。**文本模式**（`\r\n` / `\r` 都归一成 `\n`）——
/// 与 Python 的 `open(path, "r")` 一致，否则报错里的源码行会带上 `\r`。
fn read_source(path: &str) -> Result<(String, String), ExitCode> {
    use std::io::ErrorKind::*;
    if Path::new(path).is_dir() {
        eprintln!("「{path}」是个目录。要整个目录一起处理请用：\
「jishi 格式化 {path} --check」或「… --write」；只想看一个文件就把文件名写全");
        return Err(ExitCode::from(2));
    }
    match std::fs::read_to_string(path) {
        Ok(t) => Ok((t.replace("\r\n", "\n").replace('\r', "\n"), path.to_string())),
        Err(e) => {
            let code = match e.kind() {
                NotFound => {
                    eprintln!("找不到文件「{path}」");
                    1
                }
                PermissionDenied => {
                    eprintln!("没有权限读取「{path}」");
                    2
                }
                InvalidData => {
                    eprintln!("文件「{path}」不是 UTF-8 编码，无法读取");
                    1
                }
                _ => {
                    eprintln!("读不了文件「{path}」：{e}");
                    2
                }
            };
            Err(ExitCode::from(code as u8))
        }
    }
}

// ---------------------------------------------------------------------------
// `--ast`：`cli.dump_ast` 的移植
// ---------------------------------------------------------------------------

/// 把 AST 转成缩进文本（调试用）—— 输出**逐字**照 Python `cli.dump_ast`：
///
/// * 容器：元素**同级**并列（不再加一层缩进），空容器写成 `list()`；
/// * 节点：`名字(` + 每个字段一行 + `)`，`line` / `col` 不印；
/// * 字段值是节点时**内联**（`target: Name(…)`），多行只把第一行接到 `字段:` 后面
///   —— 这是 Python 那段代码的**怪但真实**的效果（`dump_ast(v, indent+1).strip()`）。
pub fn dump_ast(v: &J, indent: usize) -> String {
    match v {
        J::Node(n) => dump_node(n, indent),
        J::List(items) => items.iter()
            .map(|x| dump_ast(x, indent))
            .collect::<Vec<_>>().join("\n"),
        leaf => format!("{}{}", "  ".repeat(indent), py_repr_leaf(leaf)),
    }
}

fn dump_node(n: &Node, indent: usize) -> String {
    let pad = "  ".repeat(indent);
    let mut fields: Vec<String> = Vec::new();
    for (k, v) in &n.fields {
        if *k == "line" || *k == "col" {
            continue;
        }
        match v {
            J::List(items) => {
                if items.is_empty() {
                    fields.push(format!("{k}: list()"));
                } else {
                    let body = items.iter()
                        .map(|x| dump_ast(x, indent + 1))
                        .collect::<Vec<_>>().join("\n");
                    fields.push(format!("{k}:\n{body}"));
                }
            }
            J::Node(_) => fields.push(format!("{k}: {}", dump_ast(v, indent + 1).trim())),
            leaf => fields.push(format!("{k}: {}", py_repr_leaf(leaf))),
        }
    }
    // ⚠️ **`_super_ok` 要单独补**：Python 侧它是 `setattr(node, "_super_ok", True)`
    // 动态挂上去的，所以 `vars(node)` 里它排在**所有声明字段之后**；
    // 而 Rust 的 AST 把它做成了一个**结构体字段**（`Node.super_ok`），不在
    // `fields` 里 —— 于是 `--ast` 以前少印这一行（R7.4 的 CLI 闸门照出来的）。
    if n.super_ok {
        fields.push("_super_ok: True".to_string());
    }
    let mut body = format!("{pad}{}", n.kind);
    body.push('(');
    if !fields.is_empty() {
        let inner = fields.iter().map(|f| format!("  {f}"))
            .collect::<Vec<_>>().join("\n");
        body.push('\n');
        body.push_str(&inner);
        body.push('\n');
        body.push_str(&pad);
    }
    body.push(')');
    body
}

/// 叶子值的 `repr` —— 与 Python 的 `repr()` 同形（`'甲'` / `1` / `1.0` / `True` / `None`）。
fn py_repr_leaf(v: &J) -> String {
    match v {
        J::Null => "None".to_string(),
        J::Bool(b) => if *b { "True" } else { "False" }.to_string(),
        J::Int(i) => i.to_string(),
        // 超 i64 的整数在 AST JSON 里是**字符串**，但 Python 侧那个值还是 int
        // → `repr` 是裸数字（不带引号）。
        J::Big(s) => s.clone(),
        J::Float(f) => jishi_frontend::serialize::py_repr_float(*f),
        J::Str(s) => py_repr_str(s),
        J::List(_) | J::Node(_) => String::new(),   // 上面已分流，走不到
    }
}

/// 字符串的 `repr`：优先单引号；串里含 `'` 且不含 `"` 才改用双引号。
/// 控制字符按 Python 的写法转义（`\n` / `\t` / `\r` / `\xNN`）。
fn py_repr_str(s: &str) -> String {
    let quote = if s.contains('\'') && !s.contains('"') { '"' } else { '\'' };
    let mut out = String::with_capacity(s.len() + 2);
    out.push(quote);
    for ch in s.chars() {
        match ch {
            '\\' => out.push_str("\\\\"),
            '\n' => out.push_str("\\n"),
            '\r' => out.push_str("\\r"),
            '\t' => out.push_str("\\t"),
            c if c == quote => {
                out.push('\\');
                out.push(c);
            }
            c if (c as u32) < 0x20 || (c as u32) == 0x7f => {
                out.push_str(&format!("\\x{:02x}", c as u32));
            }
            c => out.push(c),
        }
    }
    out.push(quote);
    out
}

// ---------------------------------------------------------------------------
// M331：`--前端 自举` —— 用开发树里冻结的自举前端字节码（固定种子）编译/诊断
// ---------------------------------------------------------------------------

/// `--前端` 取值规范化：`rust`（默认）/ `自举`（别名 `selfhost`）；其余明确报错。
fn 前端选项(值: Option<&str>) -> Result<&'static str, String> {
    match 值.unwrap_or("rust") {
        "rust" => Ok("rust"),
        "自举" | "selfhost" => Ok("自举"),
        other => Err(format!("「--前端」只认 rust 或 自举，看到「{other}」")),
    }
}

fn 是自举(o: &Opts) -> bool {
    matches!(o.前端.as_deref(), Some("自举") | Some("selfhost"))
}

/// 找固定种子：环境变量 `JISHI_SELFHOST_SEED` → cwd 及祖先 → 可执行文件所在目录及祖先。
/// 找不到是**明确报错**（不是静默回退到 Rust 前端）—— 发行包默认不内置自举前端。
fn 自举种子文件() -> Result<(PathBuf, PathBuf), String> {
    if let Ok(v) = std::env::var("JISHI_SELFHOST_SEED") {
        let p = PathBuf::from(v);
        if !p.is_file() {
            return Err(format!(
                "自举前端固定种子缺失：找不到「{}」。`--前端 自举` 只在开发树里启用（发行包默认不内置）；也可以用 JISHI_SELFHOST_SEED 指向种子文件。",
                p.display()
            ));
        }
        let m = p.with_file_name("种子.json");
        return Ok((p, m));
    }
    let 候选根 = |起: Option<PathBuf>| -> Option<PathBuf> {
        let mut cur = 起?;
        loop {
            let p = cur.join("selfhost").join("固定种子").join("编译.jbc");
            if p.is_file() {
                return Some(p);
            }
            if !cur.pop() {
                break;
            }
        }
        None
    };
    if let Some(p) = 候选根(std::env::current_dir().ok()) {
        let m = p.with_file_name("种子.json");
        return Ok((p, m));
    }
    if let Some(p) = 候选根(std::env::current_exe().ok().and_then(|e| e.parent().map(|p| p.to_path_buf()))) {
        let m = p.with_file_name("种子.json");
        return Ok((p, m));
    }
    Err("找不到自举前端固定种子（selfhost/固定种子/编译.jbc）。`--前端 自举` 只在开发树里启用（发行包默认不内置）；请在仓库根运行，或用 JISHI_SELFHOST_SEED 指向种子文件。".to_string())
}

fn 读文件sha256(p: &Path) -> Result<String, String> {
    // 文本源码哈希先把 CRLF 归一成 LF（跨平台检出换行不同，内容才算数）
    let s = std::fs::read_to_string(p).map_err(|e| format!("读不了「{}」：{e}", p.display()))?;
    let b = s.replace("\r\n", "\n");
    Ok(jishi_frontend::sha256::hex(b.as_bytes()))
}

/// 校验种子清单：文件存在、sha256/字节数一致、自举源码与冻结时一致。
fn 校验自举种子(seed: &Path, manifest_path: &Path) -> Result<Vec<u8>, String> {
    let 清单文 = std::fs::read_to_string(manifest_path).map_err(|e| {
        format!(
            "自举前端固定种子清单缺失或读不了：找不到「{}」（{e}）。`--前端 自举` 需要完整的 selfhost/固定种子/（编译.jbc + 种子.json）。",
            manifest_path.display()
        )
    })?;
    let 清单 = crate::json::parse(&清单文).map_err(|e| {
        format!("自举前端固定种子清单不是合法 JSON（{}）：{e}", manifest_path.display())
    })?;
    let 种子项 = 清单
        .get("种子")
        .ok_or_else(|| "自举前端固定种子清单缺少「种子」字段".to_string())?;
    let 期望 = 种子项
        .get("sha256")
        .and_then(|v| v.as_str())
        .ok_or_else(|| "自举前端固定种子清单缺少「种子.sha256」".to_string())?;
    let bytes = std::fs::read(seed)
        .map_err(|e| format!("自举前端固定种子缺失或读不了「{}」：{e}", seed.display()))?;
    let 实际 = jishi_frontend::sha256::hex(&bytes);
    if 实际 != 期望 {
        return Err(format!(
            "自举前端固定种子已过期或被改过：sha256 期望 {期望}，实际 {实际}（{}）。\n  · 若 selfhost/ 源码在冻结后改过，请重新冻结固定点（python tools/自举固定点.py --冻结）并核对 S1==S2==S3。",
            seed.display()
        ));
    }
    if let Some(期望字节) = 种子项.get("字节").and_then(|v| v.as_i64()) {
        if 期望字节 != bytes.len() as i64 {
            return Err(format!(
                "自举前端固定种子已过期或被改过：字节数期望 {期望字节}，实际 {}",
                bytes.len()
            ));
        }
    }
    // 自举源码若在仓库里，核对哈希（源码变了 → 种子过期，不能静默继续）
    if let Some(源们) = 清单.get("自举源").and_then(|v| v.as_obj()) {
        if let Some(根) = seed
            .parent()
            .and_then(|p| p.parent())
            .and_then(|p| p.parent())
        {
            if 根.join("selfhost").is_dir() {
                for (相对, 项) in 源们 {
                    let Some(期望源) = 项.get("sha256").and_then(|v| v.as_str()) else { continue };
                    let p = 根.join(相对);
                    let 实际源 = 读文件sha256(&p)?;
                    if 实际源 != 期望源 {
                        return Err(format!(
                            "自举前端固定种子已过期：{} 与冻结时不一致（清单 {期望源}，实际 {实际源}）。请重新冻结固定点（python tools/自举固定点.py --冻结）并核对 S1==S2==S3。",
                            相对
                        ));
                    }
                }
            }
        }
    }
    Ok(bytes)
}

fn 临时jbc路径() -> PathBuf {
    use std::sync::atomic::{AtomicU64, Ordering};
    static 序: AtomicU64 = AtomicU64::new(0);
    let n = 序.fetch_add(1, Ordering::Relaxed);
    let t = std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .map(|d| d.as_nanos())
        .unwrap_or(0);
    std::env::temp_dir().join(format!("jishi_selfhost_{}_{}_{}.jbc", std::process::id(), t, n))
}

/// M364：`--前端 自举 --stdin` 的临时源文件（带 pid/时间/序号；用完即删）。
fn 临时源路径() -> PathBuf {
    use std::sync::atomic::{AtomicU64, Ordering};
    static 序: AtomicU64 = AtomicU64::new(0);
    let n = 序.fetch_add(1, Ordering::Relaxed);
    let t = std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .map(|d| d.as_nanos())
        .unwrap_or(0);
    std::env::temp_dir().join(format!("jishi_selfhost_{}_{}_{}.jsh", std::process::id(), t, n))
}

/// 临时源文件守卫：离开作用域即删除（编译失败/早退都不留垃圾）。
struct 临时源文件(PathBuf);
impl Drop for 临时源文件 {
    fn drop(&mut self) {
        let _ = std::fs::remove_file(&self.0);
    }
}

/// M363：`自举 AOT` 本机缓存装载（固定种子同目录 `编译.jaot`；或 `JISHI_SELFHOST_AOT` 指定）。
///
/// 缓存只是**执行加速**：绑定仍是固定种子字节码（模块键/规范 JBC 摘要/字节长），
/// 平台/版本/结构由 `.jaot` 装载器逐项校验。缺失静默走虚拟机（调试模式提示一行）；
/// 存在但读不了/校验失败 → stderr 一行中文并回退虚拟机（慢但可用）。
fn 自举装aot(vm: &mut crate::VM, seed: &Path, seed_bytes: &[u8]) {
    if !crate::aot::支持() || crate::aot::被禁用() {
        return;
    }
    let 调试 = matches!(std::env::var("JISHI_JIT").as_deref(), Ok("调试"))
        || std::env::var("JISHI_JIT_DEBUG").is_ok();
    let 显式 = std::env::var("JISHI_SELFHOST_AOT")
        .ok()
        .filter(|v| !v.trim().is_empty())
        .map(PathBuf::from);
    let (路径, 是显式) = match 显式 {
        Some(p) => (p, true),
        None => {
            let p = seed.with_file_name("编译.jaot");
            if p.is_file() {
                (p, false)
            } else {
                if 调试 {
                    eprintln!("[jit] 自举 AOT 缓存：无（按虚拟机执行）");
                }
                return;
            }
        }
    };
    let 字节 = match std::fs::read(&路径) {
        Ok(b) => b,
        Err(e) => {
            if 是显式 {
                eprintln!(
                    "自举 AOT 缓存不可用：读不到「{}」（{e}）；已回退虚拟机执行",
                    路径.display()
                );
            } else if 调试 {
                eprintln!("[jit] 自举 AOT 缓存：读不到「{}」（按虚拟机执行）", 路径.display());
            }
            return;
        }
    };
    let 键 = crate::feedback::模块键("selfhost/编译.jsh");
    let 摘要 = crate::crypto::sha256(seed_bytes);
    let 期望 = crate::aot::装载期望 {
        模块键: &键,
        模块摘要: &摘要,
        字节码长: seed_bytes.len(),
        模块: vm.模块只读(),
    };
    match crate::aot::装载(&字节, &期望) {
        Ok(已装) => {
            if 调试 {
                eprintln!(
                    "[jit] 自举 AOT 已装载：{} 个函数（{} 字节）",
                    已装.函数数(),
                    字节.len()
                );
            }
            vm.设aot(Some(Box::new(已装)));
        }
        Err(因) => {
            eprintln!("自举 AOT 缓存不可用：{因}；已回退虚拟机执行");
        }
    }
}

/// 用固定种子跑一遍自举编译器（参数进 `系统.参数()`），返回它的 stdout 文本。
fn 自举以参数运行(参: &[String]) -> Result<String, ExitCode> {
    let (seed, manifest) = match 自举种子文件() {
        Ok(x) => x,
        Err(e) => {
            eprintln!("{e}");
            return Err(ExitCode::from(1));
        }
    };
    let seed_bytes = match 校验自举种子(&seed, &manifest) {
        Ok(b) => b,
        Err(e) => {
            eprintln!("{e}");
            return Err(ExitCode::from(1));
        }
    };
    let mut vm = match crate::load_module_bytes(&seed_bytes) {
        Ok(v) => v,
        Err(e) => {
            eprintln!("自举前端字节码加载失败：{e}");
            return Err(ExitCode::from(1));
        }
    };
    // M363：固定种子同目录的本机 AOT 缓存（缺失/过期/损坏明确回退虚拟机，不改语义）
    自举装aot(&mut vm, &seed, &seed_bytes);
    crate::set_args(参.to_vec());
    crate::set_stream_output(&mut vm, false);
    if let Err(e) = vm.run() {
        eprint!("{}", crate::render_error(&vm, &e));
        return Err(ExitCode::from(1));
    }
    Ok(crate::get_output(&vm).to_string())
}

fn 由诊断JSON建错误(d: &crate::json::Json) -> JishiError {
    let 取文 = |k: &str| d.get(k).and_then(|v| v.as_str()).map(|s| s.to_string());
    let 取数 = |k: &str| d.get(k).and_then(|v| v.as_i64());
    let 下划线 = d
        .get("下划线")
        .and_then(|v| v.as_array())
        .and_then(|a| {
            if a.len() == 2 {
                Some((a[0].as_i64()?, a[1].as_i64()?))
            } else {
                None
            }
        });
    let 修正 = d
        .get("修正")
        .and_then(|v| v.as_obj())
        .and_then(|m| {
            let old = m.get("old")?.as_str()?.to_string();
            let new = m.get("new")?.as_str()?.to_string();
            Some((old, new))
        });
    JishiError {
        type_name: 取文("标题").unwrap_or_default(),
        message: 取文("消息").unwrap_or_default(),
        code: 取文("码"),
        line: 取数("行"),
        col: 取数("列"),
        underline: 下划线,
        hint: 取文("提示"),
        fix: 修正,
        trace: Vec::new(),
        file: None,
        cause: None,
    }
}

/// 用自举前端编译源文件（原始结果）：`Ok(Ok(body))` 成功；`Ok(Err(e))` 自举诊断
/// 映射出的 `JishiError`（调用方决定走 `report` 还是沙箱协议 JSON）；`Err(code)` 宿主层失败。
fn 自举编译原始(源参: &[String]) -> Result<Result<String, JishiError>, ExitCode> {
    let out = match 自举以参数运行(源参) {
        Ok(s) => s,
        Err(code) => return Err(code),
    };
    let out = out.trim();
    if out.starts_with("{\"bytecode\":null") {
        let 前缀 = "{\"bytecode\":null,\"diagnostics\":";
        if let Some(rest) = out.strip_prefix(前缀) {
            if let Some(diag_text) = rest.strip_suffix('}') {
                match crate::json::parse(diag_text) {
                    Ok(d) => return Ok(Err(由诊断JSON建错误(&d))),
                    Err(e) => {
                        eprintln!("自举前端诊断 JSON 解析失败：{e}");
                        return Err(ExitCode::from(1));
                    }
                }
            }
        }
        eprintln!("自举前端输出格式异常（诊断缺包装）：{}", &out[..out.len().min(200)]);
        return Err(ExitCode::from(1));
    }
    let 前缀 = "{\"bytecode\":";
    let 后缀 = ",\"diagnostics\":null}";
    if !out.starts_with(前缀) || !out.ends_with(后缀) {
        eprintln!("自举前端输出格式异常：{}", &out[..out.len().min(200)]);
        return Err(ExitCode::from(1));
    }
    Ok(Ok(out[前缀.len()..out.len() - 后缀.len()].to_string()))
}

/// 用自举前端编译源文件：成功返回**字节码 JSON 体**（`{"format":...}`），
/// 失败时已按 `--json-errors` / 渲染框报错并返回退出码。
fn 自举编译(源参: &[String], filename: &str, o: &Opts, lines: &[String]) -> Result<String, ExitCode> {
    match 自举编译原始(源参)? {
        Ok(body) => Ok(body),
        Err(e) => Err(report(&e, filename, lines, o.json_errors)),
    }
}

/// 有序 AST JSON → Rust 语法节点（保留原字段顺序；语义与 `json_to_ast_node` 同）。
fn 有序ast节点(v: &crate::json::有序Json) -> Option<jishi_frontend::parser::Node> {
    use jishi_frontend::parser::{Node as FNode, J as FJ};
    let crate::json::有序Json::Obj(pairs) = v else { return None };
    let 类型 = match pairs.iter().find(|(k, _)| k == "类型") {
        Some((_, crate::json::有序Json::Str(s))) => s.clone(),
        _ => return None,
    };
    let mut n = FNode::new(Box::leak(类型.into_boxed_str()), 0, 0);
    n.fields.clear();
    let mut 是超名 = false;
    for (k, val) in pairs {
        if k == "类型" {
            continue;
        }
        if k == "_super_ok" {
            if let crate::json::有序Json::Bool(b) = val {
                n.super_ok = *b;
            }
            continue;
        }
        // Rust 语法器对「裸 `抛出`」不建 `value` 字段（`Raise(value: None)` 只在
        // 带参数时出现）；自举 AST JSON 带 `value: null` —— 这里对齐 dump 口径。
        if n.kind == "Raise" && k == "value" && matches!(val, crate::json::有序Json::Null) {
            continue;
        }
        if n.kind == "Name" && k == "id" {
            if let crate::json::有序Json::Str(s) = val {
                if s == "超" {
                    是超名 = true;
                }
            }
        }
        n.fields.push((Box::leak(k.clone().into_boxed_str()), 有序ast值(val)));
    }
    // 自举语法器用 `超合法们` 记录合法的 `超()` 位置（不写进 AST JSON）；
    // Rust 语法器把它做成 `Name.super_ok` → `--ast` 末尾多一行 `_super_ok: True`。
    if 是超名 {
        n.super_ok = true;
    }
    Some(n)
}

fn 有序ast值(v: &crate::json::有序Json) -> jishi_frontend::parser::J {
    use jishi_frontend::parser::J as FJ;
    use crate::json::有序Json as OJ;
    match v {
        OJ::Null => FJ::Null,
        OJ::Bool(b) => FJ::Bool(*b),
        OJ::Int(i) => match i64::try_from(*i) {
            Ok(x) => FJ::Int(x),
            Err(_) => FJ::Big(i.to_string()),
        },
        OJ::Float(f) => FJ::Float(*f),
        OJ::Str(s) => FJ::Str(s.clone()),
        OJ::Arr(items) => FJ::List(items.iter().map(有序ast值).collect()),
        OJ::Obj(_) => match 有序ast节点(v) {
            Some(n) => FJ::Node(Box::new(n)),
            None => FJ::Null,
        },
    }
}

/// M364：`--前端 自举 --ast` —— 自举语法器只做词法+语法出 AST JSON，宿主用同一
/// `dump_ast` 打印（解析失败走同一 `report`；不编译/不做静态检查，与 Rust 前端同序）。
fn 自举解析ast(源参: &[String], filename: &str, lines: &[String], o: &Opts) -> ExitCode {
    let mut 参们: Vec<String> = Vec::with_capacity(源参.len() + 1);
    参们.push("--ast".to_string());
    参们.extend_from_slice(源参);
    let out = match 自举以参数运行(&参们) {
        Ok(s) => s,
        Err(code) => return code,
    };
    let out = out.trim();
    if out.starts_with("{\"ast\":null") {
        let 前缀 = "{\"ast\":null,\"diagnostics\":";
        if let Some(rest) = out.strip_prefix(前缀) {
            if let Some(diag_text) = rest.strip_suffix('}') {
                match crate::json::parse(diag_text) {
                    Ok(d) => {
                        let e = 由诊断JSON建错误(&d);
                        return report(&e, filename, lines, o.json_errors);
                    }
                    Err(e) => {
                        eprintln!("自举前端诊断 JSON 解析失败：{e}");
                        return ExitCode::from(1);
                    }
                }
            }
        }
        eprintln!("自举前端输出格式异常（诊断缺包装）：{}", &out[..out.len().min(200)]);
        return ExitCode::from(1);
    }
    let 前缀 = "{\"ast\":";
    let 后缀 = ",\"diagnostics\":null}";
    if !out.starts_with(前缀) || !out.ends_with(后缀) {
        eprintln!("自举前端输出格式异常：{}", &out[..out.len().min(200)]);
        return ExitCode::from(1);
    }
    let ast_text = &out[前缀.len()..out.len() - 后缀.len()];
    // M364：用**保序**解析 —— 自举 AST 的字段顺序是建字典的插入顺序（与 Rust
    // 语法器一致）；普通 `json::parse` 的 BTreeMap 会按字典序重排，dump_ast 就对不上。
    let ast_json = match crate::json::parse_有序(ast_text) {
        Ok(v) => v,
        Err(e) => {
            eprintln!("自举前端 AST JSON 解析失败：{e}");
            return ExitCode::from(1);
        }
    };
    let node = match 有序ast节点(&ast_json) {
        Some(n) => n,
        None => {
            eprintln!("自举前端 AST 不是合法节点（缺「类型」字段）");
            return ExitCode::from(1);
        }
    };
    let j = jishi_frontend::parser::J::Node(Box::new(node));
    println!("{}", dump_ast(&j, 0));
    ExitCode::SUCCESS
}

fn run_selfhost_frontend(o: &Opts, filename: &str, lines: &[String], text: &str) -> ExitCode {
    // M364：`--stdin` 支持 —— 把源写到临时文件，用 `--显示名 <显示名>` 让自举编译器
    // 的诊断/字节码 filename 保持 `<stdin>`（与 Rust 前端逐字节同）；离开作用域删临时文件。
    let mut 源参: Vec<String> = vec![filename.to_string()];
    let mut _临时守卫: Option<临时源文件> = None;
    if o.stdin {
        let tmp = 临时源路径();
        if let Err(e) = std::fs::write(&tmp, text.as_bytes()) {
            eprintln!("写临时源文件失败：{e}");
            return ExitCode::from(1);
        }
        源参 = vec!["--显示名".to_string(), filename.to_string(), tmp.display().to_string()];
        _临时守卫 = Some(临时源文件(tmp));
    }
    if o.dump_bytecode {
        let body = match 自举编译(&源参, filename, o, lines) {
            Ok(b) => b,
            Err(code) => return code,
        };
        if o.二进制 {
            let tmp = 临时jbc路径();
            let mut 参 = vec!["--jbc文件".to_string(), tmp.display().to_string()];
            参.extend_from_slice(&源参);
            match 自举以参数运行(&参) {
                Ok(_) => {}
                Err(code) => {
                    let _ = std::fs::remove_file(&tmp);
                    return code;
                }
            }
            let bytes = std::fs::read(&tmp);
            let _ = std::fs::remove_file(&tmp);
            match bytes {
                Ok(b) => {
                    use std::io::Write;
                    let out = std::io::stdout();
                    let mut lock = out.lock();
                    if lock.write_all(&b).is_err() || lock.flush().is_err() {
                        return ExitCode::from(1);
                    }
                    return ExitCode::SUCCESS;
                }
                Err(e) => {
                    eprintln!("自举前端没有写出 JBC：{e}");
                    return ExitCode::from(1);
                }
            }
        }
        let 名们: Vec<String> = jishi_frontend::opcodes::OP_NAMES
            .iter()
            .map(|s| format!("\"{s}\""))
            .collect();
        if let Some(位) = body.find(",\"checksum\":") {
            let mut out = String::with_capacity(body.len() + 900);
            out.push_str(&body[..位]);
            out.push_str(",\"opcode_names\":[");
            out.push_str(&名们.join(","));
            out.push(']');
            out.push_str(&body[位..]);
            println!("{out}");
            return ExitCode::SUCCESS;
        }
        println!("{body}");
        return ExitCode::SUCCESS;
    }
    // M364：`--sandbox` / `--json-result` —— 自举前端编译，沙箱只装载并执行字节码
    // （导入守卫/超时/stdout 上限/协议 JSON 与 Rust 前端同一实现）。
    if o.sandbox || o.json_result {
        let 起点 = crate::sandbox::协议开始();
        let body = match 自举编译原始(&源参) {
            Ok(Ok(b)) => b,
            Ok(Err(e)) => {
                let dur = crate::sandbox::协议耗时ms(起点);
                println!("{}", crate::sandbox::failure_json(&e, dur));
                return ExitCode::from(1);
            }
            Err(code) => return code,
        };
        let opts = crate::sandbox::SandboxOpts { timeout: o.timeout, ..Default::default() };
        let result = crate::sandbox::run_sandboxed_precompiled(&body, &opts, 起点);
        let ok = result.starts_with("{\"ok\": true");
        println!("{result}");
        return if ok { ExitCode::SUCCESS } else { ExitCode::from(1) };
    }
    if o.ast {
        return 自举解析ast(&源参, filename, lines, o);
    }
    let body = match 自举编译(&源参, filename, o, lines) {
        Ok(b) => b,
        Err(code) => return code,
    };
    if o.check {
        return ExitCode::SUCCESS;
    }
    crate::set_args(o.rest.clone());
    let mut 自举机 = match crate::load_module(&body) {
        Ok(v) => v,
        Err(e) => {
            eprintln!("字节码加载失败：{e}");
            return ExitCode::from(1);
        }
    };
    #[cfg(feature = "jit")]
    自举机.设jit(!o.不用jit);
    crate::set_stream_output(&mut 自举机, true);
    match 自举机.run() {
        Ok(()) => ExitCode::SUCCESS,
        Err(e) => report(&e, filename, lines, o.json_errors),
    }
}
