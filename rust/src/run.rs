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

use std::path::Path;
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
    /// `--不用jit`：关掉 M180 的 JIT，全程走解释器。
    ///
    /// 为什么要有：① 判据要「同一条脚本、同一个二进制、只差这一个开关」的对照；
    /// ② JIT 是**内存安全级**的东西，出事是段错误 —— 排障时第一件事就是关掉它看看。
    不用jit: bool,
    version: bool,
    rest: Vec<String>,
}

pub fn main_cli(args: &[String]) -> ExitCode {
    // 🔴 **M283**：升级换掉的 `bin/jishi.exe` 是**升级命令自己的映像**，
    //    那一趟删不掉（Windows 不让删正在映射的映像），只能改名让路。
    //    「它不属于任何进程了」的第一个时刻就是这里 —— 顺手清掉。
    crate::selfupdate::清升级残留();
    let mut o = Opts { timeout: 5.0, ..Default::default() };
    let mut i = 0;
    let mut seen_file = false;
    while i < args.len() {
        let a = args[i].clone();
        match a.as_str() {
            "-i" | "--repl" => o.repl = true,
            "--ast" => o.ast = true,
            "--check" => o.check = true,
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
            "--json-result" => o.json_result = true,
            "--stdin" => o.stdin = true,
            "--load-bytecode" => o.load_bytecode = true,
            "--dump-bytecode" => o.dump_bytecode = true,
            "--二进制" => o.二进制 = true,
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
                if let Some(v) = a.strip_prefix("--timeout=") {
                    match v.parse::<f64>() {
                        Ok(t) => o.timeout = t,
                        Err(_) => {
                            eprintln!("--timeout 需要一个数字");
                            return ExitCode::from(2);
                        }
                    }
                } else if a.starts_with("--format=") {
                    // 忽略：只有 json 一种格式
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

    let lines: Vec<String> = text.replace("\r\n", "\n").replace('\r', "\n")
        .split('\n').map(|s| s.to_string()).collect();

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
        return ExitCode::SUCCESS;
    }
    let bytecode = jishi_frontend::serialize::dump_json(&module);
    crate::set_args(o.rest.clone());
    let mut vm = match crate::load_module(&bytecode) {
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
    crate::set_stream_output(&mut vm, true);
    match vm.run() {
        // 输出已经随写随到终端，这里**不再补打**（否则会重复一遍）。
        Ok(()) => ExitCode::SUCCESS,
        // 出错前打印过的内容同样已经出去了，只补报错本身。
        Err(e) => report(&e, &filename, &lines, o.json_errors),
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
    // M150：与脚本路径同一条边界（见上面那段注释）。
    crate::set_stream_output(&mut vm, true);
    match vm.run() {
        Ok(()) => ExitCode::SUCCESS,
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
