//! 基石 Rust 引擎 CLI（M13.3）。

use std::env;
use std::fs;
use std::io::Read;
use std::path::Path;
use std::process::ExitCode;

/// `jishi 格式化`（M21.1）—— 输出/退出码**逐字照** Python 侧 `cli._cmd_format`
/// （含 `--check` / `--write` / `--stdin` / `--indent` 与目录两条路）。
fn run_format(rest: &[String]) -> ExitCode {
    use jishi_ffi::formatter;

    let mut file: Option<String> = None;
    let mut write = false;
    let mut check = false;
    let mut stdin = false;
    let mut indent: usize = 4;
    let mut i = 0;
    while i < rest.len() {
        let a = rest[i].as_str();
        match a {
            "-w" | "--write" => write = true,
            "--check" => check = true,
            "--stdin" => stdin = true,
            "--indent" => {
                i += 1;
                match rest.get(i).and_then(|s| s.parse::<usize>().ok()) {
                    Some(n) => indent = n,
                    None => { eprintln!("--indent 需要一个整数"); return ExitCode::from(2); }
                }
            }
            _ => {
                if let Some(v) = a.strip_prefix("--indent=") {
                    match v.parse::<usize>() {
                        Ok(n) => indent = n,
                        Err(_) => { eprintln!("--indent 需要一个整数"); return ExitCode::from(2); }
                    }
                } else if file.is_none() {
                    file = Some(a.to_string());
                } else {
                    eprintln!("多余的参数：{a}");
                    return ExitCode::from(2);
                }
            }
        }
        i += 1;
    }

    let src: String;
    let name: String;
    if stdin {
        let mut data: Vec<u8> = Vec::new();
        let _ = std::io::stdin().read_to_end(&mut data);
        // 与 Python `_read_stdin` 同口径：字节 → UTF-8（非法字节替换成 U+FFFD，
        // 让词法器给出「无法识别的字符」的中文报错，而不是在解码处崩掉）。
        src = String::from_utf8_lossy(&data).to_string();
        name = "<stdin>".to_string();
    } else {
        let f = match &file {
            Some(f) => f.clone(),
            None => {
                eprintln!("请给出要格式化的文件，或用 --stdin 从标准输入读取");
                return ExitCode::from(2);
            }
        };
        let p = Path::new(&f);
        if p.is_dir() {
            if !(check || write) {
                eprintln!("「{f}」是目录，请说明要做什么：\n\
                           \x20 jishi 格式化 {f} --check   # 只检查（未格式化则退出码 1）\n\
                           \x20 jishi 格式化 {f} --write   # 就地改写目录里所有 .jsh");
                return ExitCode::from(2);
            }
            return format_tree(p, &f, check, write, indent);
        }
        match read_source_text(&f) {
            Ok(t) => src = t,
            Err(code) => return code,
        }
        name = f;
    }

    if write && stdin {
        eprintln!("--write 不能和 --stdin 一起用");
        return ExitCode::from(2);
    }

    let out = match formatter::format_source(&src, &name, indent) {
        Ok(o) => o,
        Err(e) => {
            eprint!("{}", formatter::render_lex_error(&e, &name, &src));
            return ExitCode::from(1);
        }
    };

    if check {
        if src == out {
            return ExitCode::SUCCESS;
        }
        eprintln!("{name} 没有按统一风格书写（跑 jishi 格式化 {} --write 可自动修）",
                  file.clone().unwrap_or_else(|| "-".to_string()));
        return ExitCode::from(1);
    }

    if write {
        let f = file.clone().unwrap();
        if let Err(e) = fs::write(&f, out.as_bytes()) {
            eprintln!("写不了文件「{f}」：{e}");
            return ExitCode::from(2);
        }
        println!("已格式化 {f}");
        return ExitCode::SUCCESS;
    }

    print!("{out}");
    ExitCode::SUCCESS
}

/// 读一个源码文件（Python 文本模式：**做换行归一**）。
///
/// ⚠️ 换行归一是**必须的**：Python 的 `open(..., "r")` 会把 `\r\n` 翻成 `\n`，
/// 于是 `--check` 里 `src == out` 的那次比较两边都是 `\n`；Rust 若照原样读，
/// 每个 CRLF 文件都会被误报成「没格式化」。
fn read_source_text(path: &str) -> Result<String, ExitCode> {
    match fs::read_to_string(path) {
        Ok(t) => Ok(t.replace("\r\n", "\n").replace('\r', "\n")),
        Err(e) => {
            use std::io::ErrorKind::*;
            match e.kind() {
                NotFound => {
                    eprintln!("找不到文件「{path}」");
                    Err(ExitCode::from(1))
                }
                PermissionDenied => {
                    eprintln!("没有权限读取「{path}」");
                    Err(ExitCode::from(2))
                }
                InvalidData => {
                    eprintln!("文件「{path}」不是 UTF-8 编码，无法读取");
                    Err(ExitCode::from(1))
                }
                _ => {
                    eprintln!("读不了文件「{path}」：{e}");
                    Err(ExitCode::from(2))
                }
            }
        }
    }
}

/// `jishi 格式化 <目录>`：递归处理目录下的 .jsh（M38 B4）。
fn format_tree(root: &Path, root_arg: &str, check: bool, write: bool,
               indent: usize) -> ExitCode {
    use jishi_ffi::formatter;

    let files = formatter::collect_jsh_sorted(root);
    if files.is_empty() {
        eprintln!("「{root_arg}」里没有 .jsh 文件");
        return ExitCode::from(2);
    }

    let mut unformatted: Vec<std::path::PathBuf> = Vec::new();
    let mut broken: Vec<String> = Vec::new();
    for p in &files {
        let shown = jishi_ffi::checker::display_path(p);
        let raw = match fs::read_to_string(p) {
            Ok(t) => t,
            Err(e) => {
                broken.push(format!("{shown}（读不了：{e}）"));
                continue;
            }
        };
        let src = raw.replace("\r\n", "\n").replace('\r', "\n");
        let out = match formatter::format_source(&src, &shown, indent) {
            Ok(o) => o,
            Err(e) => {
                let title = jishi_ffi::errcodes::title(e.code).unwrap_or("词法错误");
                broken.push(format!(
                    "{shown}（{} {title}——先修好这处词法错误，再格式化）", e.code));
                continue;
            }
        };
        if src != out {
            unformatted.push(p.clone());
            if write {
                if let Err(e) = fs::write(p, out.as_bytes()) {
                    eprintln!("写不了文件「{shown}」：{e}");
                    continue;
                }
                println!("已格式化 {shown}");
            }
        }
    }

    if check {
        if !unformatted.is_empty() {
            eprintln!("{}/{} 个文件没有按统一风格书写（跑 jishi 格式化 {root_arg} --write 可自动修）：",
                      unformatted.len(), files.len());
            for p in &unformatted {
                eprintln!("  {}", jishi_ffi::checker::display_path(p));
            }
        } else {
            println!("全部 {} 个文件都符合统一风格", files.len());
        }
    } else {
        let n = unformatted.len();
        println!("共 {} 个文件，改写了 {n} 个{}",
                 files.len(),
                 if files.len() > n { "（其余本来就符合）" } else { "" });
    }

    for b in &broken {
        eprintln!("跳过：{b}");
    }
    if check {
        if !(unformatted.is_empty() && broken.is_empty()) {
            return ExitCode::from(1);
        }
        return ExitCode::SUCCESS;
    }
    // --write：改写了是**成功**，只有「没处理掉的文件」才算失败
    if broken.is_empty() { ExitCode::SUCCESS } else { ExitCode::from(1) }
}

/// `jishi 检查`（源码静态检查，R7.1-c）—— 输出**逐字照** Python 侧
/// `cli._cmd_static_check`（含 `--json` 的 `indent=2` 排版与退出码约定）。
fn run_check(rest: &[String]) -> ExitCode {
    use jishi_ffi::checker;

    let mut json = false;
    let mut strict = false;
    let mut type_check = false;
    let mut paths: Vec<String> = Vec::new();
    for a in rest {
        if a == "--json" {
            json = true;
        } else if a == "--严格警告" {
            strict = true;
        } else if a == "--类型检查" {
            type_check = true;
        } else {
            paths.push(a.clone());
        }
    }
    if paths.is_empty() {
        paths.push(".".to_string());     // 与 Python 侧默认一致
    }
    let sym = checker::Symbols::from_host();
    let rows = checker::check_paths_typed(&paths, &sym, type_check);
    // M334：退出码口径 —— 有错误才非零；仅警告时 rc=0（`--严格警告` 才把警告也算失败）
    let errors_n = rows.iter().filter(|(_, i)| i.level == checker::LEVEL_ERROR).count();
    let fail = errors_n > 0 || (strict && !rows.is_empty());
    let code = if fail { ExitCode::from(1) } else { ExitCode::SUCCESS };

    if json {
        println!("{}", json_check(&rows));
        return code;
    }
    if rows.is_empty() {
        println!("检查了 {} 个路径，没发现问题。", paths.len());
        return code;
    }
    for (p, it) in &rows {
        println!("{}", it.format(&jishi_ffi::checker::display_path(p)));
    }
    let errors = rows.iter()
        .filter(|(_, i)| i.level == checker::LEVEL_ERROR).count();
    let mut files: std::collections::HashSet<String> = std::collections::HashSet::new();
    for (p, _) in &rows {
        files.insert(jishi_ffi::checker::display_path(p));
    }
    println!("\n共 {} 个问题（错误 {errors} 个 / 警告 {} 个），涉及 {} 个文件。",
             rows.len(), rows.len() - errors, files.len());
    println!("（只是提醒，不改你的代码；确认无误可以照常运行）");
    code
}

/// `--json` 的载荷 —— **排版逐字照 Python 的 `json.dumps(..., ensure_ascii=False,
/// indent=2)`**（`{` 后换行、两空格缩进、`[]` / `{}` 空容器写成一行）。
fn json_check(rows: &[(std::path::PathBuf, jishi_ffi::checker::Issue)]) -> String {
    use jishi_ffi::checker::jstr;

    let mut s = String::from("{\n  \"ok\": ");
    s.push_str(if rows.is_empty() { "true" } else { "false" });
    s.push_str(",\n  \"issues\": ");
    if rows.is_empty() {
        s.push_str("[]");
    } else {
        s.push_str("[\n");
        for (i, (p, it)) in rows.iter().enumerate() {
            if i > 0 {
                s.push_str(",\n");
            }
            s.push_str("    {\n");
            s.push_str(&format!("      \"file\": {},\n",
                                jstr(&jishi_ffi::checker::display_path(p))));
            s.push_str(&format!("      \"code\": {},\n", jstr(&it.code)));
            s.push_str(&format!("      \"level\": {},\n", jstr(it.level)));
            s.push_str(&format!("      \"line\": {},\n", it.line));
            s.push_str(&format!("      \"col\": {},\n", it.col));
            s.push_str(&format!("      \"message\": {},\n", jstr(&it.message)));
            s.push_str(&format!("      \"hint\": {},\n", jstr(&it.hint)));
            s.push_str(&format!("      \"name\": {}\n", jstr(&it.name)));
            s.push_str("    }");
        }
        s.push_str("\n  ]");
    }
    s.push_str("\n}");
    s
}

/// 临时诊断：Rust 的 spawn 在本机到底哪种 stdio 配置会失败（R7.4 排查用）。
fn spawn_probe() -> ExitCode {
    use std::process::{Command, Stdio};
    let me = std::env::current_exe().unwrap();
    let targets: Vec<(&str, std::ffi::OsString, Vec<std::ffi::OsString>)> = vec![
        ("cmd", "cmd".into(), vec!["/c".into(), "echo".into(), "hi".into()]),
        ("self", me.clone().into_os_string(), vec!["--lang-spec".into()]),
    ];
    let names = ["全 piped", "stderr=null", "stdin=null ", "stdout=null", "全 null    "];
    for (tname, prog, args) in &targets {
        for mode in 0..5usize {
            let mut c = Command::new(prog);
            c.args(args);
            match mode {
                0 => { c.stdin(Stdio::piped()).stdout(Stdio::piped()).stderr(Stdio::piped()); }
                1 => { c.stdin(Stdio::piped()).stdout(Stdio::piped()).stderr(Stdio::null()); }
                2 => { c.stdin(Stdio::null()).stdout(Stdio::piped()).stderr(Stdio::piped()); }
                3 => { c.stdin(Stdio::piped()).stdout(Stdio::null()).stderr(Stdio::piped()); }
                _ => { c.stdin(Stdio::null()).stdout(Stdio::null()).stderr(Stdio::null()); }
            }
            match c.spawn() {
                Ok(mut ch) => {
                    let _ = ch.wait();
                    println!("{tname} / {} -> OK", names[mode]);
                }
                Err(e) => println!("{tname} / {} -> {e}", names[mode]),
            }
        }
    }
    ExitCode::SUCCESS
}

/// 用法（`-h/--help`）。⚠️ 裸命令行**不再走这里** —— 它进 REPL（R8.4b）。
fn usage() {
    eprintln!("用法：jishi-rs <文件.jsh> [选项]  # 跑源码 / --ast / --json-errors / --sandbox");
    eprintln!("      jishi-rs                  # 没给文件就进交互式 REPL（等同 -i）");
    eprintln!("      jishi-rs --stdin [选项] < 文件.jsh");
    eprintln!("      jishi-rs --load-bytecode <字节码.json|字节码.jbc>");
    eprintln!("      jishi-rs --前端 rust|自举 [文件]  # M331/M364：自举=开发树固定种子前端（支持 --ast/--stdin/--sandbox/--json-result）");
    eprintln!("      jishi-rs --ir-selftest   # M351：执行 IR 验证器/提升自检");
    eprintln!("      jishi-rs --feedback-selftest  # M352：反馈档案采集/往返/损坏矩阵自检");
    eprintln!("      jishi-rs --tier1-selftest     # M353：Tier 1 基线 JIT 自检（非法 IR 不崩）");
    eprintln!("      jishi-rs 编译 <入口.jsh> [--输出 <文件.jaot>]  # M354：AOT 离线编译（--aot <产物> 运行）");
    eprintln!("      jishi-rs 剖析 <入口.jsh> [--输出 <文件>] [--json] [--间隔 N]  # M362：热点/去优化报告");
    eprintln!("      jishi-rs --dump-stdlib / --dump-methods / --dump-builtins");
    eprintln!("      jishi-rs 错误 [码]        # 查错误码（R7.1-b）");
    eprintln!("      jishi-rs 源码静态检查 [路径...] [--json] [--类型检查]   # 源码检查（R7.1-c / M369）");
    eprintln!("      jishi-rs 格式化 [文件] [--stdin] [--check] [--write] [--indent N]");
    eprintln!("      jishi-rs 安装/卸载/列表/发布/索引/检查   # 包管理（R7.6）");
    eprintln!("      jishi-rs 升级 [--演练] [--源 <地址>] [--本地包 <文件>]   # 升级语言本体（M110）");
    eprintln!("      jishi-rs 卸载 [--自身] [--是]     # 卸语言本体（不带包名也是它，需二次确认）");
    eprintln!("      jishi-rs 医生 [--no-net]   # 环境自检（R8.4）");
    eprintln!("      jishi-rs 新项目 <名字>     # 生成脚手架（R8.4）");
    eprintln!("      jishi-rs 教程              # 教程索引（R8.4）");
    eprintln!("      jishi-rs lsp               # 语言服务器（stdio，R7.3）");
    eprintln!("      jishi-rs dap               # 调试适配器（stdio，R7.5）");
    eprintln!("      jishi-rs 调试 <文件.jsh>   # 交互式调试（R7.5 收尾）");
    eprintln!("      jishi-rs mcp               # MCP 服务器（stdio，R7.4）");
}

/// 单文件应用**自己的**开关（不是传给应用的参数）。
///
/// M337：`--查看/--解包` 只在**第一个参数**位置算自有开关；`--停顿/--不停`
/// （含英文别名）在 `--` 之前任意位置算自有开关 —— 其余参数一律交给应用。
const 单文件查看: &[&str] = &["--查看", "--info"];
const 单文件解包: &[&str] = &["--解包", "--unpack"];
const 单文件停顿开关: &[&str] = &["--停顿", "--pause", "--不停", "--no-pause"];

/// 已知的基石 CLI 子命令（出现在单文件应用第一个参数时 = 「当引擎用」）。
fn 是引擎子命令(首: &str) -> bool {
    matches!(
        首,
        "单文件" | "--single-file" | "打包单文件"
            | "打包" | "--pack"
            | "格式化" | "--format"
            | "源码静态检查" | "静态检查" | "--check"
            | "安装" | "卸载" | "列表" | "发布" | "索引" | "检查"
            | "升级" | "医生" | "--doctor"
            | "新项目" | "--new" | "新包" | "--new-package" | "新建包"
            | "新服务" | "--new-service" | "新建服务" | "建站" | "--site"
            | "教程" | "--tutorial" | "测试" | "--test" | "自测"
            | "错误" | "--errcode" | "调试" | "--debug"
            | "lsp" | "--lsp" | "dap" | "--dap" | "mcp" | "--mcp"
            | "构建wasm" | "--build-wasm" | "帮助"
    )
}

/// M337：单文件应用这次**是不是跑内置程序**（而不是当 CLI 引擎）。
///
/// 规则（写进 `docs/嵌入指南.md`；改这里必须同步文档）：
/// 1. 没有参数（双击）/ 第一个参数是 `--` / 第一个是 `--停顿` 等自有开关 → 跑应用；
/// 2. 第一个是 `--查看` / `--解包` → 不跑（交给下面那两段元信息动作）；
/// 3. 第一个是**现存 `.jsh` 文件**（`应用.后台` 之类拿自己当引擎跑脚本）或
///    **已知 CLI 子命令** → 不跑，走 CLI（旧行为，给 `--当引擎` 留的明确入口）；
///    旗标（`--help` / `--version` / …）默认交给应用，要引擎的走 `--当引擎`；
/// 4. 其余一律交给应用（DB W15：`probe.exe 甲 "乙 丙"` 不再被当脚本路径）。
fn 单文件应跑应用(余: &[String]) -> bool {
    let Some(首) = 余.first() else {
        return true; // 双击
    };
    if 首 == "--" {
        return true; // `--` 之后全是应用参数
    }
    if 首 == "--当引擎" || 首 == "--as-engine" {
        return false; // 显式要求当引擎（正常在入口就剥掉了）
    }
    if 单文件查看.contains(&首.as_str()) || 单文件解包.contains(&首.as_str()) {
        return false;
    }
    if 单文件停顿开关.contains(&首.as_str()) {
        return true;
    }
    if 首.starts_with('-') {
        // 旗标（`--help` / `--version` / 应用自己的 `--verbose` …）**默认交给应用** ——
        // 要拿引擎的版本/自检就走 `--当引擎`。只有上面那几个自有开关例外。
        return true;
    }
    if 是引擎子命令(首) {
        return false;
    }
    let 低 = 首.to_lowercase();
    if 低.ends_with(".jsh") && Path::new(首).is_file() {
        return false; // 「单文件 exe 当引擎跑脚本」的旧行为
    }
    true
}

/// 把单文件应用的参数分成 `(交给应用的, 停顿开关们)`。
///
/// `--` 之后一律交给应用（哪怕长得像 `--停顿`）；作为分隔符的那个 `--` 本身不传。
fn 分单文件参数(余: &[String]) -> (Vec<String>, Vec<String>) {
    let mut 应用 = Vec::new();
    let mut 停顿 = Vec::new();
    let mut 见到双横 = false;
    for a in 余 {
        if !见到双横 && a == "--" {
            见到双横 = true;
            continue;
        }
        if !见到双横 && 单文件停顿开关.contains(&a.as_str()) {
            停顿.push(a.clone());
        } else {
            应用.push(a.clone());
        }
    }
    (应用, 停顿)
}

/// 跑尾部载荷里的字节码（M253）。
///
/// ⚠️ 与 `jishi 文件.jsh` 的差别只有一处：**输出直接进终端**（用户双击等的是
/// 控制台里的结果）。错误也照常渲染 —— 单文件应用的报错要和平时一模一样，
/// 不然用户拿着一个 exe 去问人，没人看得懂。
///
/// M337：`应用参数` 交给 `系统.参数()`（以前一个都不设 ⇒ 应用里永远是空列表）；
/// `基准目录` 交给 `窗口` 做相对页面路径的兜底（单文件 exe 旁边的 html/资源）。
fn 跑内置程序(
    字节码: &[u8],
    源码: &[u8],
    应用参数: &[String],
    停顿开关: &[String],
    基准目录: Option<&Path>,
) -> ExitCode {
    let 文本 = match std::str::from_utf8(字节码) {
        Ok(s) => s,
        Err(_) => {
            eprintln!("内置程序损坏（字节码不是 UTF-8）");
            return ExitCode::from(1);
        }
    };
    let mut vm = match jishi_ffi::load_module(文本) {
        Ok(v) => v,
        Err(e) => {
            eprintln!("内置程序损坏：{e}");
            return ExitCode::from(1);
        }
    };
    #[cfg(feature = "jit")]
    vm.设jit(true);
    // M337：传给应用的参数（之前一个都不设 ⇒ 单文件应用里 `系统.参数()` 恒空）
    jishi_ffi::set_args(应用参数.to_vec());
    if let Some(基) = 基准目录 {
        let 选 = if 基.as_os_str().is_empty() { Path::new(".") } else { 基 };
        if let Ok(全) = std::fs::canonicalize(选) {
            let s = 全.display().to_string();
            let s = s.strip_prefix(r"\\?\").unwrap_or(&s);
            jishi_ffi::设脚本目录(s);
        }
    }
    jishi_ffi::set_stream_output(&mut vm, true);
    let 码 = match vm.run() {
        Ok(()) => 0,
        Err(e) => {
            // 🔴 **源码行必须来自载荷**，不能靠磁盘。
            //
            // 单文件应用的意义就是「用户机器上没有那个 .jsh」（他可能压根没拿到过），
            // 而 `render_error` 是按文件名去磁盘读的 ⇒ 拿到的是空行。
            // 用户看到「第 3 行」却看不到第 3 行是什么 —— 那就白搭了。
            //
            // ⇒ 走 `render_error_with`，把**载荷里的源码**给它。
            let 行们: Vec<&str> = std::str::from_utf8(源码)
                .unwrap_or("")
                .split('\n')
                .collect();
            eprint!("{}", jishi_ffi::render_error_with(&e, "<内置>", &|n| {
                行们.get((n - 1).max(0) as usize).map(|s| s.to_string())
            }));
            1
        }
    };
    // 🔴 **双击跑完窗口会闪一下就关**，用户根本看不到输出 —— 那这个功能就白做了。
    //
    // 三档（M254 补了后两档）：
    //   · 默认：**只在真有终端时**才停（`is_terminal()`）——
    //     `我的程序.exe > 结果.txt` 或管道里不能卡住；
    //   · `--停顿`：**强制**停（哪怕在管道里）—— 这是**判据能验的那一档**，
    //     因为判据自己跑在管道里，`is_terminal()` 恒为 false，自动档测不出来；
    //   · `--不停`：强制不停（双击一个跑完就该走的程序时用）。
    //
    // ⚠️ **为什么「自动档」是这样判的**：Windows 双击控制台程序会**新开一个控制台**，
    // 所以 `is_terminal()` 是 true ⇒ 会停 ✓。重定向到文件时是 false ⇒ 不停 ✓。
    // 这比「检测是不是双击」可靠得多（那件事根本没法可靠判断）。
    let 停顿 = if 停顿开关.iter().any(|a| a == "--不停" || a == "--no-pause") {
        false
    } else if 停顿开关.iter().any(|a| a == "--停顿" || a == "--pause") {
        true
    } else {
        use std::io::IsTerminal;
        std::io::stdout().is_terminal()
    };
    if 停顿 {
        use std::io::Read;
        print!("\n（按回车键关闭）");
        use std::io::Write;
        let _ = std::io::stdout().flush();
        let mut _忽略 = [0u8; 1];
        let _ = std::io::stdin().read(&mut _忽略);
    }
    if 码 == 0 { ExitCode::SUCCESS } else { ExitCode::from(1) }
}

fn main() -> ExitCode {
    // M343：最先装崩溃钩子与可捕获信号处理（单文件应用 / CLI / LSP 全走这里）
    jishi_ffi::crash::初始化();
    // 内部自检口：设 JISHI_TEST_SIGNAL=SIGINT|SIGTERM|CTRL_C_EVENT|CTRL_BREAK_EVENT|
    // CTRL_CLOSE_EVENT|CTRL_SHUTDOWN_EVENT 就走同一套信号响应（判据/排查用）
    if let Ok(信号名) = env::var("JISHI_TEST_SIGNAL") {
        if !信号名.is_empty() && !jishi_ffi::crash::模拟信号(信号名.trim()) {
            eprintln!("认不出 JISHI_TEST_SIGNAL={信号名}（可用 SIGINT / SIGTERM / CTRL_C_EVENT / CTRL_BREAK_EVENT / CTRL_CLOSE_EVENT / CTRL_SHUTDOWN_EVENT）");
            return ExitCode::from(2);
        }
    }
    let mut args: Vec<String> = env::args().collect();

    // ---- M337：`--当引擎` / `--as-engine` ----
    // 单文件应用要「当完整 CLI 引擎用」时的**明确开关**（旧行为也能靠首参是
    // 已知子命令 / `.jsh` 脚本自动走到 CLI，但显式写出来最不含糊）。
    // 普通 `jishi.exe` 上写不写都一样（剥掉即可）。
    let mut 强制引擎 = false;
    if args.len() >= 2 && (args[1] == "--当引擎" || args[1] == "--as-engine") {
        args.remove(1);
        强制引擎 = true;
    }

    // ---- M253 / M337：单文件应用 ----
    // M337 改的口径（详见 `单文件应跑应用`）：**带参数启动默认把参数交给应用**
    // （DB W15：`probe.exe 甲 "乙 丙"` / 文件关联点开）；只有自有开关
    // `--查看`/`--解包` 与「当引擎用」（已知 CLI 子命令/旗标、现存 `.jsh`
    // 脚本、或显式 `--当引擎`）才走 CLI —— 旧行为留了明确入口。
    if !强制引擎 {
        if let Some((字节码, 源码)) = jishi_ffi::singlefile::读自载荷() {
            if 单文件应跑应用(&args[1..]) {
                let (应用参数, 停顿开关) = 分单文件参数(&args[1..]);
                let 自己目录 = env::current_exe()
                    .ok()
                    .and_then(|p| p.parent().map(|x| x.to_path_buf()));
                return 跑内置程序(&字节码, &源码, &应用参数, &停顿开关, 自己目录.as_deref());
            }
        }
    }

    // ---- M337：引擎把**单文件应用**当程序跑（`bin\jishi.exe "app\应用.exe"`，D25）----
    // `--自带运行时` 的安装器快捷方式就是这样起程序的；以前引擎把 `应用.exe`
    // 当 `.jsh` 源码读，报「不是 UTF-8」。这里按尾部魔数认出来，直接跑载荷并把
    // 后面的参数交给应用。
    if args.len() >= 2 && !args[1].starts_with('-') {
        if let Some((字节码, 源码)) = jishi_ffi::singlefile::读文件载荷(&args[1]) {
            let (应用参数, 停顿开关) = 分单文件参数(&args[2..]);
            let 基准 = Path::new(&args[1]).parent().map(|p| p.to_path_buf());
            return 跑内置程序(&字节码, &源码, &应用参数, &停顿开关, 基准.as_deref());
        }
    }
    // `--查看`：只打元信息，不跑程序（M254）
    if args.len() >= 2 && (args[1] == "--查看" || args[1] == "--info") {
        match jishi_ffi::singlefile::查看() {
            Ok(文) => { print!("{文}"); return ExitCode::SUCCESS; }
            Err(e) => { eprintln!("{e}"); return ExitCode::from(1); }
        }
    }
    // `--解包`：把内置的源码拿出来（用户丢了源码时的救命口）
    if args.len() >= 2 && (args[1] == "--解包" || args[1] == "--unpack") {
        match jishi_ffi::singlefile::解包(args.get(2).map(|s| s.as_str())) {
            Ok(文) => { if !文.is_empty() { println!("{文}"); } return ExitCode::SUCCESS; }
            Err(e) => { eprintln!("{e}"); return ExitCode::from(1); }
        }
    }
    // R8.4b：**裸命令行进 REPL**（与 Python 的 `jishi` 同行为）；只有显式 `-h/--help`
    // 才打用法。以前这里一律打用法退 2 —— 那是宿主还没有 REPL 时的权宜。
    if args.len() < 2 {
        return jishi_ffi::run::main_cli(&[]);
    }
    if args[1] == "-h" || args[1] == "--help" || args[1] == "帮助" {
        usage();
        return ExitCode::SUCCESS;
    }
    if args[1] == "--usage" {
        usage();
        return ExitCode::from(2);
    }
    // M51：把宿主**实际带的标准库模块与函数**打成 JSON。
    // 给 `tests/test_m51_consistency.py` 当事实源 —— 「Python 侧有、宿主没有」
    // 这种漂移以前是静默的（M50 第一批的宿主缺失是手工测出来的）。
    if args[1] == "--dump-stdlib" || args[1] == "--dump_stdlib" {
        println!("{}", jishi_ffi::dump_stdlib());
        return ExitCode::SUCCESS;
    }
    // M54：同理，报**对象方法表**（列表/字典/文本/集合/文件/小数）。
    // 以前方法表在四个引擎里各写一份却没人比对，Rust 缺 `文本.查找`、
    // Node 缺 `文件.位置/定位/刷新` 都是偶然撞见的。
    if args[1] == "--dump-methods" || args[1] == "--dump_methods" {
        println!("{}", jishi_ffi::dump_methods());
        return ExitCode::SUCCESS;
    }
    // M55：同理，报**内建函数**清单。加个内建要动三个引擎，而以前没有任何
    // 检测盯着这件事（M51/M54 只覆盖标准库函数与对象方法）。
    if args[1] == "--dump-builtins" || args[1] == "--dump_builtins" {
        println!("{}", jishi_ffi::dump_builtins());
        return ExitCode::SUCCESS;
    }
    // M337：自检「窗口用的 wasm 素材被认到哪个目录」—— 不真开窗就能查白窗口
    // （`--自带运行时` 布局 `app/应用.exe` ↔ `bin/` 素材这一条就靠它验）。
    if args[1] == "--窗口素材" || args[1] == "--window-assets" {
        return match jishi_ffi::窗口素材目录() {
            Some(d) => {
                println!("{d}");
                ExitCode::SUCCESS
            }
            None => {
                eprintln!("找不到 wasm 引擎素材（jishi-wasm.js + jishi_wasm.wasm）");
                ExitCode::from(1)
            }
        };
    }
    // 2026-10-05：报 `Val` 的实际字节数（结构钉）。加变体时若把大载荷内联进来，
    // 它就会悄悄膨胀 —— 「没报错、只是变慢」那类退化，对拍抓不住。
    // M184：JIT 端到端自检 —— 写一条「返回 42」的机器码、真跳进去。
    // Apple Silicon 上 JIT 的失败是「启动即死」，这条能把「环境不通」和
    // 「编码写错」分开（路线图 §M184 的「开工第一件事」的常驻版）。
    // M351：执行 IR 自检（验证器接受合法 IR、逐类拒绝被破坏的 IR 且不 panic）
    if args[1] == "--ir-selftest" || args[1] == "--ir_selftest" {
        return match jishi_ffi::ir_自检() {
            Ok(s) => {
                println!("{s}");
                ExitCode::SUCCESS
            }
            Err(e) => {
                eprintln!("{e}");
                ExitCode::from(1)
            }
        };
    }
    // M352：反馈档案自检（采集上界/饱和/往返/损坏矩阵，不依赖外部环境）
    if args[1] == "--feedback-selftest" || args[1] == "--feedback_selftest" {
        return match jishi_ffi::feedback_自检() {
            Ok(s) => {
                println!("{s}");
                ExitCode::SUCCESS
            }
            Err(e) => {
                eprintln!("{e}");
                ExitCode::from(1)
            }
        };
    }
    // M353：Tier 1 基线 JIT 自检（非法 IR 不崩 / 子集外 op 拒绝 / 合法 IR 可编）
    if args[1] == "--tier1-selftest" || args[1] == "--tier1_selftest" {
        return match jishi_ffi::tier1_自检() {
            Ok(s) => {
                println!("{s}");
                ExitCode::SUCCESS
            }
            Err(e) => {
                eprintln!("{e}");
                ExitCode::from(1)
            }
        };
    }
    // M361：优化码诊断定位自检（栈映射/状态表 → 源 PC/行列）
    if args[1] == "--diag-selftest" || args[1] == "--diag_selftest" {
        return match jishi_ffi::diag::自检() {
            Ok(s) => {
                println!("{s}");
                ExitCode::SUCCESS
            }
            Err(e) => {
                eprintln!("{e}");
                ExitCode::from(1)
            }
        };
    }
    if args[1] == "--jit-selftest" || args[1] == "--jit_selftest" {
        return match jishi_ffi::jit_selftest() {
            Ok(n) => {
                println!("{n}");
                ExitCode::SUCCESS
            }
            Err(e) => {
                eprintln!("{e}");
                ExitCode::from(1)
            }
        };
    }
    if args[1] == "--dump-val-size" || args[1] == "--dump_val_size" {
        println!("{}", jishi_ffi::dump_val_size());
        return ExitCode::SUCCESS;
    }
    // R6 主体：**树遍历参考执行器** —— 吃**AST JSON**（前端契约的 ast 阶段产物），
    // 不经过字节码。与字节码 VM 互为参考实现（差异就是编译器的问题）。
    // 进度见 `walk.rs`；未实现的节点会明确报错。
    if args[1] == "--walk" {
        let path = match args.get(2) {
            Some(p) => p,
            None => { eprintln!("用法：jishi-rs --walk AST.json [源文件.jsh]"); return ExitCode::from(2); }
        };
        let text = match fs::read_to_string(path) {
            Ok(t) => t,
            Err(e) => { eprintln!("读取文件失败：{e}"); return ExitCode::from(1); }
        };
        // 可选的源文件路径（R6 主体 ⑥）：报错渲染要打「源码行 + `^`」就得从外面给
        // 这个（AST JSON 里没有源码）。缺省时退回「没有源码行」，位置行照样打。
        let source = args.get(3).map(|s| s.as_str());
        // M328：`--walk AST.json 源文件.jsh 参数...` —— 第 4 个起传给脚本
        // （此前树遍历入口拿不到脚本参数，跑不了要读命令行参数的自举前端）。
        jishi_ffi::set_args(if args.len() > 4 { args[4..].to_vec() } else { Vec::new() });
        return match jishi_ffi::run_walk(&text, source) {
            Ok(out) => { print!("{out}"); ExitCode::SUCCESS }
            // ⚠️ 先把**出错前已经打印的内容**吐出来，再报错（与字节码 VM 一致）。
            Err((out, e)) => { print!("{out}"); eprint!("{e}"); ExitCode::from(1) }
        };
    }
    // R7.1-b：`jishi 错误 [码]` 搬进 Rust（工具链迁移的第一件）。
    // 输出**逐字照** Python 侧 `cli._cmd_errcode`（含「没有这个码」走 stderr + 退码 2），
    // 对拍在 `tests/test_m85_errcodes_rust.py`。
    if args[1] == "错误" || args[1] == "--errcode" {
        let want = args.get(2).map(|s| s.as_str()).unwrap_or("");
        let (out, err, code) = jishi_ffi::errcodes::render(want);
        print!("{out}");
        eprint!("{err}");
        return ExitCode::from(code as u8);
    }
    // 自报家底（两张表 → JSON 文本），给漂移检测用：Python 侧按同一结构比。
    if args[1] == "--dump-errcodes" || args[1] == "--dump_errcodes" {
        println!("{}", jishi_ffi::errcodes::dump_json());
        return ExitCode::SUCCESS;
    }
    // R7.1-c：`jishi 源码静态检查` 搬进 Rust（四条 lint，逐字对齐 Python 侧）。
    //
    // 🔴 2026-10-07（R7.6）改了命令名：以前这里叫 `检查`，但 Python 侧的 `检查`
    // 是**包依赖冲突检测**（`_run_package_cmd`），源码检查叫 `源码静态检查`
    // （别名 `静态检查`）。R7.6 把包管理搬进来时，`检查` 必须让回给包管理 ——
    // 否则 `jishi-rs 检查` 与 `jishi 检查` 是两条不同的命令，等 Rust 顶上
    // `jishi` 这个名字时脚本会**静默走错命令**（这是本项目最想避免的一类问题）。
    if args[1] == "源码静态检查" || args[1] == "静态检查" || args[1] == "--check" {
        // M370：子命令也认 `-h/--help`（以前当成路径去查，静默报「没发现问题」）
        if args[2..].iter().any(|a| a == "-h" || a == "--help") {
            println!("用法：jishi 源码静态检查 [路径...] [--json] [--严格警告] [--类型检查]");
            println!("  路径默认当前目录（递归找 .jsh）；--类型检查 开启可选静态类型检查（M369）");
            return ExitCode::SUCCESS;
        }
        return run_check(&args[2..]);
    }
    // R7.1-d：`jishi 格式化` 搬进 Rust（保留注释与字面量原样，只调排版）。
    if args[1] == "格式化" || args[1] == "--format" {
        if args[2..].iter().any(|a| a == "-h" || a == "--help") {
            println!("用法：jishi 格式化 [文件] [--stdin] [--check] [--write] [--indent N]");
            println!("  不给文件且不给 --stdin 时读标准输入；--check 未格式化退 1；--write 原地写回");
            return ExitCode::SUCCESS;
        }
        return run_format(&args[2..]);
    }
    // R7.2：语言元数据（`jishi --lang-spec`，机器可读）。输出与 Python 侧**逐字节一致**。
    if args[1] == "--lang-spec" || args[1] == "--lang_spec"
        || args[1] == "--dump-lang-spec" || args[1] == "--dump_lang_spec"
    {
        println!("{}", jishi_ffi::langspec::lang_spec_json());
        return ExitCode::SUCCESS;
    }
    // M376（新官网 G10）：`jishi --wasm-info` —— 原样打印 wasm 运行时清单
    // （ABI 版本 / 语言版本 / 导出接口 / 导出接口哈希）。与发行包 `bin/jishi-wasm.json`、
    // Python 侧 `--wasm-info` 逐字节同源（`include_str!` 的是同一份生成文件）。
    if args[1] == "--wasm-info" || args[1] == "--wasm_info" {
        print!("{}", jishi_ffi::wasm_manifest::MANIFEST_JSON);
        return ExitCode::SUCCESS;
    }
    // R7.3：语言服务器（stdio + JSON-RPC）—— 编辑器那条路。
    if args[1] == "lsp" || args[1] == "--lsp" {
        return ExitCode::from(jishi_ffi::lsp::run_lsp() as u8);
    }
    // R7.5：调试适配器（stdio + DAP）—— 编辑器那条路。
    // `--执行器 树遍历`（默认就是它）；别的值由 `run_dap` 明确拒绝（不静默降级）。
    if args[1] == "dap" || args[1] == "--dap" {
        let mut engine = "树遍历".to_string();
        let mut i = 2;
        while i < args.len() {
            if (args[i] == "--执行器" || args[i] == "--engine") && i + 1 < args.len() {
                engine = args[i + 1].clone();
                i += 2;
            } else {
                i += 1;
            }
        }
        return ExitCode::from(jishi_ffi::dap::run_dap(&engine) as u8);
    }
    // R7.5 收尾：`jishi 调试`（交互式命令行）搬进 Rust —— 会话核心在 R7.5 已就绪，
    // 这一轮补的是**命令表**（断点/变量/查看/栈/源码/帮助…）与 `LineDriver`。
    // `--执行器 vm/cvm` 明确拒绝（与 dap 同一登记）。
    if args[1] == "调试" || args[1] == "--debug" {
        return ExitCode::from(jishi_ffi::debugger::run_debug(&args[2..]) as u8);
    }
    // M362：`jishi 剖析 <入口.jsh> [--输出 <文件>] [--json] [--间隔 N] [--不用jit]`
    // 或 `jishi --剖析 脚本.jsh` —— 热点/去优化/内联缓存/分配报告（只写报告，不改输出）。
    if args[1] == "剖析" || args[1] == "--剖析" {
        if args[2..].iter().any(|a| a == "-h" || a == "--help") {
            println!("用法：jishi 剖析 <入口.jsh> [--输出 <文件>] [--json] [--间隔 N] [--不用jit]");
            println!("  跑完把热点 / 去优化 / 内联缓存 / 分配报告写到 stderr 或 --输出 文件（不改输出与退出码）");
            return ExitCode::SUCCESS;
        }
        if args[1] == "剖析" && args.len() < 3 {
            eprintln!("用法：jishi 剖析 <入口.jsh> [--输出 <文件>] [--json] [--间隔 N] [--不用jit]");
            return ExitCode::from(2);
        }
        let mut a2: Vec<String> = Vec::with_capacity(args.len());
        a2.push("--剖析".to_string());
        a2.extend_from_slice(&args[2..]);
        return jishi_ffi::run::main_cli(&a2);
    }
    // M205：PNG 解码自检（`jishi --png信息 文件`）—— 给判据用，也给人用
    // （「这个图标为什么设不上」时，先看它能不能解、解出来多大）。
    // 输出 JSON：宽 / 高 / RGBA 的 SHA-256（判据拿它逐字节对拍 PIL 的结果）。
    if args[1] == "--png信息" || args[1] == "--png-info" {
        let Some(路) = args.get(2) else {
            eprintln!("用法：jishi --png信息 <文件.png>");
            return ExitCode::from(2);
        };
        let 字节 = match std::fs::read(路) {
            Ok(b) => b,
            Err(e) => {
                eprintln!("读不到「{路}」：{e}");
                return ExitCode::from(2);
            }
        };
        match jishi_ffi::pngdec::解码摘要(&字节, 路) {
            Ok((宽, 高, 摘要)) => {
                println!("{{\"宽\": {宽}, \"高\": {高}, \"rgba_sha256\": \"{摘要}\"}}");
                return ExitCode::SUCCESS;
            }
            Err(m) => {
                eprintln!("{m}");
                return ExitCode::from(2);
            }
        }
    }
    if args[1] == "--mcp-spawn-probe" {
        return spawn_probe();
    }
    // R7.4：MCP 服务器（stdio + 换行分隔 JSON-RPC）—— agent 那条路。
    if args[1] == "mcp" || args[1] == "--mcp" {
        return ExitCode::from(jishi_ffi::mcp::run_mcp() as u8);
    }
    // R7.2：AI 语言卡（由同一份元数据渲染的 Markdown）。
    if args[1] == "--ai-card" || args[1] == "--ai_card" {
        // M116：支持 `--ai-card=模块` / `--ai-card 模块` / `--任务 X`（与 Python 侧同一套）
        let 参数们: Vec<&str> = args.iter().map(|x| x.as_str()).collect();
        let mut 模块: Option<&str> = None;
        let mut 任务: Option<&str> = None;
        for (k, a) in 参数们.iter().enumerate() {
            if let Some(rest) = a.strip_prefix("--ai-card=") {
                模块 = if rest.is_empty() { None } else { Some(rest) };
            } else if *a == "--任务" || *a == "--task" {
                任务 = 参数们.get(k + 1).copied();
            } else if *a == "--ai-card" && k + 1 < 参数们.len()
                && !参数们[k + 1].starts_with('-') && 模块.is_none() {
                模块 = Some(参数们[k + 1]);
            }
        }
        if 模块.map(|m| m.ends_with(".jsh")).unwrap_or(false) {
            let m = 模块.unwrap_or("");
            eprintln!("--ai-card 后面跟的是**模块名**；要跑脚本请写 `jishi {m}`（或者把 --ai-card 放到脚本名后面）");
            return ExitCode::from(2);
        }
        // M220：`--ai-card --统计` **只**出尺寸表（以前在 Rust 侧漏了这条分支，
        // 于是它照样打印整张卡 —— 与 Python 侧两个答案）。
        if 参数们.iter().any(|a| *a == "--统计") {
            for (名, 大小) in jishi_ffi::langspec::卡统计() {
                println!("{名}\t{大小}");
            }
            return ExitCode::SUCCESS;
        }
        match jishi_ffi::langspec::render_ai_card(模块, 任务) {
            Ok(文) => println!("{文}"),
            Err(e) => {
                eprintln!("{e}");
                return ExitCode::from(2);
            }
        }
        return ExitCode::SUCCESS;
    }
    // 静态检查用到的四个符号集合（关键字/内建/标准库模块/异常类型）自报家底。
    if args[1] == "--dump-check-symbols" || args[1] == "--dump_check_symbols" {
        let sym = jishi_ffi::checker::Symbols::from_host();
        println!("{}", jishi_ffi::checker::dump_symbols_json(&sym));
        return ExitCode::SUCCESS;
    }
    // R7.1-d：格式化器的符号集合（运算符 / 关键字 / 引号）自报家底，给漂移检测用。
    if args[1] == "--dump-format-tables" || args[1] == "--dump_format_tables" {
        println!("{}", jishi_ffi::formatter::dump_tables_json());
        return ExitCode::SUCCESS;
    }
    // R7.6：包管理子命令（安装/卸载/列表/发布/索引/检查）走独立入口 ——
    // 避免与「运行文件」的位置参数冲突（与 Python 的 `cli.main` 同口径）。
    //
    // M110 起 `卸载` 有两个含义（2026-10-11 用户拍板）：
    //   `卸载 <包名>`   → 卸**包**（老行为）
    //   `卸载` 不带包名 / `卸载 --自身` → 卸**语言本体**
    // ⚠️ 不带包名那条太容易误触 ⇒ 那边有二次确认（非交互要 `--是`）。
    if args[1] == "升级" {
        return ExitCode::from(jishi_ffi::selfupdate::cmd_update(&args[2..]) as u8);
    }
    if args[1] == "卸载" {
        let rest = &args[2..];
        let 有包名 = rest.iter().any(|a| !a.starts_with('-'));
        let 自身 = rest.iter().any(|a| a == "--自身" || a == "--self");
        if 自身 || !有包名 {
            return ExitCode::from(jishi_ffi::selfupdate::cmd_uninstall_self(rest) as u8);
        }
    }
    if matches!(args[1].as_str(),
                "安装" | "卸载" | "列表" | "发布" | "索引" | "检查") {
        return jishi_ffi::packages::run_package_cmd(&args[1..]);
    }
    // R8.4：`医生` / `新项目` / `教程` —— 发行包换成单二进制之后**不能缺**的三件
    // （`jishi 医生` 正是安装说明里让用户跑的第一个命令）。
    // ⚠️ `医生` 是**有意重写**的：Python 版报「Python 版本 / C VM / MCP Server」，
    //    那三样在单二进制里根本不存在（见 `tools.rs` 模块头）。
    if args[1] == "医生" || args[1] == "--doctor" {
        let no_net = args[2..].iter().any(|a| a == "--no-net" || a == "--no_net");
        return jishi_ffi::tools::run_doctor(no_net);
    }
    // ---- M253：`jishi 单文件 入口.jsh -o 我的程序.exe` ----
    // 把程序打进 `jishi.exe` 的副本，用户只拿到一个 exe，双击就跑。
    if args[1] == "单文件" || args[1] == "--single-file" || args[1] == "打包单文件" {
        let mut 入口: Option<String> = None;
        let mut 输出: Option<String> = None;
        let mut 覆盖 = false;
        let mut 图标: Option<String> = None;
        let mut i = 2;
        while i < args.len() {
            let a = args[i].as_str();
            match a {
                "-o" | "--out" | "--输出" => {
                    i += 1;
                    输出 = args.get(i).cloned();
                    if 输出.is_none() {
                        eprintln!("-o 后面要跟输出文件名");
                        return ExitCode::from(2);
                    }
                }
                "--覆盖" | "--force" => 覆盖 = true,
                "--图标" | "--icon" => {
                    i += 1;
                    图标 = args.get(i).cloned();
                    if 图标.is_none() {
                        eprintln!("--图标 后面要跟一个 .ico 文件");
                        return ExitCode::from(2);
                    }
                }
                _ if !a.starts_with('-') && 入口.is_none() => 入口 = Some(a.to_string()),
                _ => {
                    eprintln!("认不出这个参数：{a}");
                    return ExitCode::from(2);
                }
            }
            i += 1;
        }
        let Some(入) = 入口 else {
            eprintln!("用法：jishi 单文件 <入口.jsh> [-o <输出.exe>] [--覆盖]");
            return ExitCode::from(2);
        };
        // 没给 `-o` 就用「入口名 + 当前平台的后缀」
        let 出 = 输出.unwrap_or_else(|| {
            let 基 = std::path::Path::new(&入)
                .file_stem()
                .and_then(|s| s.to_str())
                .unwrap_or("程序");
            format!("{基}{}", if cfg!(windows) { ".exe" } else { "" })
        });
        return match jishi_ffi::singlefile::生成(&入, &出, 覆盖, 图标.as_deref()) {
            Ok(路径) => {
                println!("已生成单文件应用：{路径}");
                println!("  双击即可运行；`{路径} --解包` 能取回源码");
                ExitCode::SUCCESS
            }
            Err(e) => {
                eprintln!("{e}");
                ExitCode::from(1)
            }
        };
    }
    // ---- M255：三层脚手架 ----
    if args[1] == "新包" || args[1] == "--new-package" || args[1] == "新建包" {
        return match args.get(2) {
            Some(n) if !n.starts_with('-') => jishi_ffi::tools::run_new_package(n),
            _ => {
                eprintln!("用法：jishi 新包 <名字>");
                ExitCode::from(2)
            }
        };
    }
    if args[1] == "新服务" || args[1] == "--new-service" || args[1] == "新建服务" {
        return match args.get(2) {
            Some(n) if !n.starts_with('-') => jishi_ffi::tools::run_new_service(n),
            _ => {
                eprintln!("用法：jishi 新服务 <名字>");
                ExitCode::from(2)
            }
        };
    }
    if args[1] == "新项目" || args[1] == "--new" {
        match args.get(2) {
            Some(n) if !n.starts_with('-') => {
                return jishi_ffi::tools::run_new_project(n);
            }
            _ => {
                // Python 侧走 argparse，打的是英文 usage —— 这里给一句中文即可
                // （argparse 的换行跟终端宽度有关，照抄没意义；只对齐退码 2）。
                eprintln!("用法：jishi 新项目 <名字>");
                return ExitCode::from(2);
            }
        }
    }
    // M168：`建站` —— 生成静态站脚手架并立刻跑一遍。
    // M172：`打包` —— 一条命令出四类产物。参数**原样**交给实现（它自己解析，
    // 与 Python 侧 `cli.py` 的分派一致：中文长选项太多，不值得铺进 argparse）。
    if args[1] == "打包" || args[1] == "--pack" {
        return jishi_ffi::packcmd::run_pack(&args[2..]);
    }
    // M312：`构建wasm` —— 按源码导入闭包裁剪 wasm 标准库，直接产 .wasm + .wasm.br + 模块清单
    if args[1] == "构建wasm" || args[1] == "--build-wasm" {
        return jishi_ffi::wasmcmd::run_build_wasm(&args[2..]);
    }
    // M354：`编译` —— AOT 离线编译（`.jsh` → 本机 `.jaot`）
    if args[1] == "编译" || args[1] == "--compile-aot" {
        if args[2..].iter().any(|a| a == "-h" || a == "--help") {
            println!("用法：jishi 编译 <入口.jsh> [--输出 <文件.jaot>]");
            println!("  生成当前平台的 AOT 产物（默认输出到当前目录 <入口去后缀>.jaot）");
            return ExitCode::SUCCESS;
        }
        return jishi_ffi::aot::run_compile(&args[2..]);
    }
    if args[1] == "建站" || args[1] == "--site" {
        match args.get(2) {
            Some(n) if !n.starts_with('-') => {
                return jishi_ffi::tools::run_new_site(n);
            }
            _ => {
                eprintln!("用法：jishi 建站 <名字>");
                return ExitCode::from(2);
            }
        }
    }
    if args[1] == "教程" || args[1] == "--tutorial" {
        return jishi_ffi::tools::run_tutorial();
    }
    // M127：`测试` —— 扫 `*_test.jsh` 并跑。与 Python 侧（`cli.py::_cmd_test`）同口径。
    if args[1] == "测试" || args[1] == "--test" {
        let 目录 = args.get(2).map(|s| s.as_str()).unwrap_or(".");
        if 目录.starts_with('-') {
            eprintln!("用法：jishi 测试 [目录]");
            return ExitCode::from(2);
        }
        return jishi_ffi::tools::run_test(目录);
    }
    // M137：`自测` —— 用「固定版」跑基石自带的黑盒运行器。
    // ⚠️ 参数**原样**交过去（里面有别的程序的命令行，见 `tools::取自测参数`）。
    if args[1] == "自测" {
        return jishi_ffi::tools::run_selfrun(&args[2..]);
    }
    // 其余一律交给 CLI 主入口（R7.4）。
    //
    // ⚠️ **位置参数的语义从 R7.4 起是「源码」**（与 Python 的 `jishi <文件>` 对齐），
    // 字节码要走 `--load-bytecode`。以前这里把 `args[1]` 直接当字节码 JSON 读，
    // 于是 `jishi-rs 你好.jsh` 会得到一句莫名的「字节码加载失败」——
    // 而单二进制顶上 `jishi` 这个名字之后（R8），那条命令必须能跑。
    jishi_ffi::run::main_cli(&args[1..])
}
