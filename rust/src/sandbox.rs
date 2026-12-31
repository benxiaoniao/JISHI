//! 沙箱（`jishi/sandbox.py` 的移植；R7.4）。
//!
//! 面向「**被大模型调用**」的场景 —— LLM 生成的代码可能死循环、刷屏、写文件、
//! 连网络，沙箱把这些都挡在安全边界内：
//!
//! * **导入守卫**：标准库默认只放行无副作用的 随机/数学/文本/时间/json/日期/正则/加密；
//!   文件/表格 需 `allow_write`；网络/系统 需 `allow_network`；Python 桥接默认关。
//! * **stdout 上限**（默认 10000 字符）：超了报错（`Lib.rs` 的 VM 侧实现）。
//! * **超时**（默认 5 秒）：超时返回错误，**不再要结果**。
//! * **统一协议 JSON**（`protocol.py`）：成功 / 失败都是结构化 JSON，
//!   供 agent 程序化读取 —— `--json-result` 与 MCP 共用。
//!
//! ⚠️ **超时怎么「真 kill」**：这里用「另起一条线程跑 VM + `recv_timeout`」，
//! 超时后**丢掉那条线程**（拿到不结果了）。对 CLI 来说无所谓 —— 主线程一返回
//! 进程就退出，线程跟着被系统收掉；真正「能 kill 的是子进程」那条路在 MCP
//! （`mcp.rs` 的 `run_script` 起子进程 + 到点 `kill()`），与 Python 侧同构。

use std::sync::mpsc;
use std::time::{Duration, Instant};

use crate::jsonw::{dump_compact, Jv};
use crate::{err_coded, err_coded_hint, JishiError, Val};

/// 沙箱自己报的错（`RunError`，Python 侧码是 `E2000`）。
fn run_error(msg: String, hint: Option<String>) -> JishiError {
    match hint {
        Some(h) => err_coded_hint("运行期错误", "E2000", msg, h),
        None => err_coded("运行期错误", "E2000", msg),
    }
}

/// 沙箱选项 —— 默认值与 Python `SandboxOpts` **逐条对齐**。
#[derive(Clone)]
pub struct SandboxOpts {
    /// 执行超时（秒）。
    pub timeout: f64,
    /// stdout 上限（字符）。
    pub max_stdout: usize,
    /// 允许文件写（导入 文件 / 表格 / 路径 / 压缩）。
    pub allow_write: bool,
    /// 允许网络（导入 网络 / 系统）。Python 桥接的网络模块也看这个开关。
    pub allow_network: bool,
    /// 允许 Python 桥接导入（宿主不支持，见 `导入` 那条登记）。
    pub allow_python_import: bool,
    /// **执行步数上限**（R8.1；`None` = 不限）。
    ///
    /// ⚠️ 这是给 **wasm** 那条路用的：wasm 上没有线程，`timeout` 那套（另起线程 +
    /// `recv_timeout`）用不了。默认 `None` ⇒ 与 Python 侧**逐条对齐**、不改行为。
    ///
    /// ⚠️ **只有开了 `budget` 特征才真的生效**（`jishi-wasm` 会开）：关着时
    /// `crate::set_step_limit` 是个空实现，这个字段会被**忽略**——原生宿主不需要它
    /// （那边有线程超时），而打开它会让指令循环的回跳处多一次判断（实测 +6%）。
    pub max_steps: Option<u64>,
}

impl Default for SandboxOpts {
    fn default() -> Self {
        SandboxOpts {
            timeout: 5.0,
            max_stdout: 10_000,
            allow_write: false,
            allow_network: false,
            allow_python_import: false,
            max_steps: None,
        }
    }
}

/// 标准库白名单（**无副作用**的那些恒允许）—— 与 Python 的默认
/// `allow_modules` 同一张表。改一处要改两处。
const ALLOW_MODULES: &[&str] = &[
    "随机", "数学", "文本", "时间", "json", "日期", "正则", "加密",
    // M167 补：原来只有上面 8 个，于是 `html` / `表格` / `向量` 这些**纯计算**
    // 模块在 playground 里一律「沙箱不允许导入」—— M166 刚做的页面构件在网页上
    // 一个都用不了。这里只加无副作用的；⚠️ `表格.读表格(路径)` 确实碰文件
    // （既有问题，见路线图 §8.1 待办）。
    // M291：`字节` 全是纯计算（打包 / 解包 / 缓冲），网页里造二进制用得上。
    "html", "表格", "向量", "矩阵", "统计", "字节", "编码", "迭代", "容器",
    "对比", "参数", "标识",
    // M298：`图像` 的纯计算部分（到字节 / 缩放 / 灰度 / 二值）页面里用得上；
    // `读`/`写` 要文件系统 —— wasm 上没有，会明确报错（与 `表格.读表格` 同一条情形）。
    "图像",
    // M299：`字体` 的解析与栅格化是纯计算（`打开` 要文件；wasm 上没有文件系统，会报错）
    "字体",
    // M301：`张量` 全是纯计算（逐元素 / 矩阵乘 / 归约 / 激活 / 自带 PRNG）——
    // 页面里跑训练/推理也能用
    "张量",
    // M303：`训练` 是纯 .jsh 实现（层 / 前向 / 交叉熵 / 优化器），只借 `张量`
    "训练",
    // M306：`宿主`（声明平台/能力，纯数据）与 `资源`（wasm 上走宿主后端，原生读文件）
    "宿主", "资源", "平台",
    // M168：`站点` 里除 `写站` 之外全是纯字符串运算（布局/导航/页面/指纹/渲染/
    // sitemap），网页里拼页面用得上。`写站` 要落盘 —— wasm 上没有文件系统，
    // 它会明确报错，不会静默失败。
    "站点",
    // M174：`窗口` 在页面里只有 `设标题` 与 `关闭()` 有用（走 ABI 3 的
    // `jishi_native`，浏览器里退化成 document.title / window.close）。
    // 其余函数在 wasm 里明确报错，不是静默返回假。
    "窗口",
];

/// Python 桥接里被拦的「网络 / 危险」模块（沙箱默认拦截）。
const BLOCKED_PYTHON_MODULES: &[&str] = &[
    "socket", "urllib", "urllib2", "urllib3", "http", "requests", "httplib",
    "httplib2", "ftplib", "smtplib", "telnetlib", "subprocess", "os", "sys",
    "shutil", "ctypes", "pathlib", "email", "imaplib", "poplib",
];

/// 造导入守卫（`sandbox._make_guard` 的等价物）。
///
/// 文案**逐字**照 Python 那几条 —— `--json-errors` / MCP 会把 `message` 与
/// `hint` 原样交给调用方，差一个字就是「两边说法不一样」。
pub fn make_guard(o: &SandboxOpts) -> crate::ImportGuardFn {
    let o = o.clone();
    Box::new(move |name, from_python, from_local, _line, _col, _filename| {
        let deny = |msg: String, hint: Option<String>| -> Result<(), JishiError> {
            Err(run_error(msg, hint))
        };
        if from_local {
            if !o.allow_write {
                return deny(
                    "沙箱禁止「从 本地包」导入（涉及文件访问）".to_string(),
                    Some("如需本地包，请显式开启 allow_write".to_string()));
            }
            return Ok(());
        }
        if from_python {
            if !o.allow_python_import {
                return deny(
                    "沙箱禁止「从 python」导入模块".to_string(),
                    Some("如需 Python 桥接，请显式开启 allow_python_import".to_string()));
            }
            let root = name.split('.').next().unwrap_or("");
            if BLOCKED_PYTHON_MODULES.contains(&root) && !o.allow_network {
                return deny(
                    format!("沙箱禁止导入模块「{name}」（网络/系统访问被拦截）"),
                    None);
            }
            return Ok(());
        }
        match name {
            "文件" | "表格" => {
                // M312：wasm 上放行 `文件` —— `训练.jsh` 顶层 `导入 文件`（只给 `训练.存/载` 用），
                // 不放行的话页面里连 `导入 训练` 都起不来。wasm 上本来没有文件系统，`文件.*`
                // 调用会明确报「文件错误」；原生沙箱（MCP / --sandbox）照旧拦（test_m92 钉着）。
                #[cfg(target_arch = "wasm32")]
                if name == "文件" || name == "表格" {
                    return Ok(());
                }
                if !o.allow_write {
                    return deny(format!("沙箱禁止导入「{name}」（涉及文件读写）"),
                                Some("如需文件读写，请显式开启 allow_write".to_string()));
                }
                return Ok(());
            }
            "路径" | "压缩" => {
                if !o.allow_write {
                    return deny(format!("沙箱禁止导入「{name}」（涉及文件系统访问）"),
                                Some("如需文件系统访问，请显式开启 allow_write".to_string()));
                }
                return Ok(());
            }
            "网络" => {
                if !o.allow_network {
                    return deny("沙箱禁止导入「网络」（涉及网络访问）".to_string(),
                                Some("如需网络访问，请显式开启 allow_network".to_string()));
                }
                return Ok(());
            }
            "系统" => {
                // M306：wasm（页面 / 小游戏）上没有进程与文件系统，`系统` 里用得上的
                // 只有 `当("错误", …)` 这类钩子 —— 放行；真去调 `执行` / `打开` 在 wasm
                // 上本来就会明确报平台错。原生沙箱照旧拦（那里 `系统.执行` 真能跑命令）。
                #[cfg(target_arch = "wasm32")]
                {
                    return Ok(());
                }
                #[cfg(not(target_arch = "wasm32"))]
                {
                    if !o.allow_network {
                        return deny("沙箱禁止导入「系统」（涉及执行外部命令/系统访问）".to_string(),
                                    Some("如需系统访问，请显式开启 allow_network".to_string()));
                    }
                    return Ok(());
                }
            }
            // 🔴 M236：**永远拒**，没有开关能放行 —— FFI 能调任意动态库，
            // 那是「绕过沙箱一切限制」的总闸（读文件 / 连网 / 执行命令都能绕）。
            // 与 Python 侧 `sandbox.py` 的 `name == "外部"` 是同一处，改一处要改两处。
            "外部" => {
                return deny(
                    "沙箱禁止导入「外部」（能调用任意动态库，绕过沙箱的全部限制）".to_string(),
                    Some("`外部` 只在主路径（命令行 / 桌面 / 服务）可用；\
                          沙箱里要调原生能力请走宿主提供的具体模块".to_string()));
            }
            "浏览器" | "图形" | "声音" | "精灵" | "瓦片" | "地图" | "存档" | "场景"
            | "操控" | "粒子" | "物理" | "宿主" => {
                // 🔴 M167 / M186：**沙箱不该拦它们** —— 拦了 playground 就永远用不了
                // 交互与画布（那正是这两个模块存在的理由）。真实现只在 wasm 里；
                // 命令行 / Node 上「导入」成功、**调用时**报平台错（比「找不到模块」准确）。
                return Ok(());
            }
            _ => {}
        }
        if !ALLOW_MODULES.contains(&name) {
            return deny(format!("沙箱不允许导入模块「{name}」"), None);
        }
        Ok(())
    })
}

// ---------------------------------------------------------------------------
// 统一协议 JSON（`protocol.py` + `ai.error_to_json`）
// ---------------------------------------------------------------------------

/// 报错的位置「名字」—— 用错误码查表（那张表就是从 `errors.py` 搬来的，
/// `test_m85` 钉着不许漂）；查不到才退回类型名。
fn err_title(e: &JishiError) -> String {
    match &e.code {
        Some(c) => crate::errcodes::title(c)
            .map(|s| s.to_string())
            .unwrap_or_else(|| crate::error_title(&e.type_name).to_string()),
        None => crate::error_title(&e.type_name).to_string(),
    }
}

/// `ai.error_to_json` 的等价物。
///
/// 键顺序是 `code / title / message / line / col / hint`，后面**按需**追加
/// `trace` 与 `fix` —— Python 侧就是这么拼的（dict 保序，输出逐字节要一致）。
pub fn error_json(e: &JishiError) -> Jv {
    let mut kv: Vec<(String, Jv)> = vec![
        ("code".to_string(),
         e.code.as_ref().map(|c| Jv::Str(c.clone())).unwrap_or(Jv::Null)),
        ("title".to_string(), Jv::Str(err_title(e))),
        ("message".to_string(), Jv::Str(e.message.clone())),
        ("line".to_string(), e.line.map(Jv::Int).unwrap_or(Jv::Null)),
        ("col".to_string(), e.col.map(Jv::Int).unwrap_or(Jv::Null)),
        ("hint".to_string(),
         e.hint.as_ref().map(|h| Jv::Str(h.clone())).unwrap_or(Jv::Null)),
    ];
    if !e.trace.is_empty() {
        let arr: Vec<Jv> = e.trace.iter().map(|f| {
            Jv::Obj(vec![
                ("func".to_string(), Jv::Str(f.func.clone())),
                ("line".to_string(), f.line.map(Jv::Int).unwrap_or(Jv::Null)),
                ("col".to_string(), f.col.map(Jv::Int).unwrap_or(Jv::Null)),
            ])
        }).collect();
        kv.push(("trace".to_string(), Jv::Arr(arr)));
    }
    if let Some((old, new)) = &e.fix {
        kv.push(("fix".to_string(), Jv::Obj(vec![
            ("old".to_string(), Jv::Str(old.clone())),
            ("new".to_string(), Jv::Str(new.clone())),
            ("line".to_string(), e.line.map(Jv::Int).unwrap_or(Jv::Null)),
            ("col".to_string(), e.col.map(Jv::Int).unwrap_or(Jv::Null)),
            // M241：`length` 让修法**能精确 apply**（`old` 出现两次也不会改错地方）。
            // ⚠️ 用 `chars().count()` 不是 `len()` —— 后者是**字节数**，
            // 中文（`不在` = 6 字节 / 2 字符）会算错，而 Python 侧是字符数。
            ("length".to_string(), Jv::Int(old.chars().count() as i64)),
        ])));
    }
    Jv::Obj(kv)
}

/// 沙箱计时 —— **wasm 上必须绕开**（R8.1 实测踩到）。
///
/// `wasm32-unknown-unknown` **没有时钟**：`std::time::Instant::now()` 会
/// **panic**（`time not implemented on this platform`）—— 而且 `panic = "abort"`
/// 下它表现成一句英文的 `RuntimeError: unreachable`，看着完全不像「时钟」的问题。
/// 所以 wasm 上计时恒为 0，**真实耗时由 JS shim 自己量**（那边有 `performance.now()`）。
#[cfg(not(target_arch = "wasm32"))]
pub(crate) type Clock = Instant;
#[cfg(target_arch = "wasm32")]
#[derive(Clone, Copy)]
pub(crate) struct Clock;

#[cfg(not(target_arch = "wasm32"))]
fn clock_start() -> Clock {
    Instant::now()
}
#[cfg(target_arch = "wasm32")]
fn clock_start() -> Clock {
    Clock
}

/// 已耗时（毫秒，`round(x, 2)`）。wasm 上恒 `0`（见 `Clock`）。
#[cfg(not(target_arch = "wasm32"))]
fn ms(start: Clock) -> f64 {
    let x = start.elapsed().as_secs_f64() * 1000.0;
    (x * 100.0).round() / 100.0
}
#[cfg(target_arch = "wasm32")]
fn ms(_start: Clock) -> f64 {
    0.0
}

/// `protocol.success`。
pub fn success_json(stdout: &str, value: Jv, duration: f64) -> String {
    dump_compact(&Jv::Obj(vec![
        ("ok".to_string(), Jv::Bool(true)),
        ("value".to_string(), value),
        ("stdout".to_string(), Jv::Str(stdout.to_string())),
        ("duration_ms".to_string(), Jv::Float(duration)),
    ]))
}

/// `protocol.failure`。
pub fn failure_json(e: &JishiError, duration: f64) -> String {
    dump_compact(&Jv::Obj(vec![
        ("ok".to_string(), Jv::Bool(false)),
        ("error".to_string(), error_json(e)),
        ("duration_ms".to_string(), Jv::Float(duration)),
    ]))
}

/// 超时错误（`run_sandboxed` / `eval_sandboxed` 共用一条文案）。
pub fn timeout_error(timeout: f64) -> JishiError {
    run_error(
        format!("执行超时（{} 秒）",
                jishi_frontend::serialize::py_repr_float(timeout)),
        Some("可能是有死循环，检查循环条件或递归结束条件".to_string()))
}

// ---------------------------------------------------------------------------
// 跑（自己编译 + VM）
// ---------------------------------------------------------------------------

/// 源码 → 字节码 JSON。解析错按**同一个出口**变成 `JishiError`
/// （`fix` / `underline` / `hint` 都带上 —— 少了它们 `--json-errors` 就比 Python 短）。
pub fn compile_source(text: &str, filename: &str) -> Result<String, JishiError> {
    compile_module(text, filename).map(|m| jishi_frontend::serialize::dump_json(&m))
}

/// 源码 → 前端 [`Module`]（M325：`--dump-bytecode --二进制` 要直接拿 Module 编 JBC）。
///
/// 与 [`compile_source`] 是同一套编译步骤（解析 / 漏写令 / 本地包展开 / 编译 /
/// 编译期错检查），只是**不立刻序列化**。
pub fn compile_module(
    text: &str,
    filename: &str,
) -> Result<jishi_frontend::compiler::Module, JishiError> {
    let prog = jishi_frontend::parser::parse(text, filename)
        .map_err(|e| parse_err_to_jishi(&e))?;
    // 🔴 **M296 / B2**：函数里漏写 `令` —— 编译前先查（在展开之前）。
    if let Some(e) = crate::run::漏写令(&prog) {
        return Err(e);
    }
    // M145：本地包在**编译期**展开（`导入 图片格式转换 从 本地包` → 一次函数调用）。
    // ⚠️ 放在这里而不是 `compile_program` 里面：那边不返回 Result，
    //    「包找不到 / 依赖版本不对」这类**用户错误**不能靠 panic 报。
    let prog = crate::localpkg::expand(&prog, filename)?;
    // ⚠️ `lib_dir = None`：**不展开基石库层**（`jishi/stdlib-jishi/*.jsh`）。
    // 宿主的标准库是原生实现、25 个模块一个不缺（`--dump-stdlib`），
    // 所以不需要把 `.jsh` 源码编进来 —— 单二进制也就**不依赖源码目录**。
    // 行为与「展开了基石库层」的 Python 侧一致（M52 立的规矩，对拍盯着）。
    let m = jishi_frontend::compiler::compile_program_embedded(
        &prog, filename, crate::内嵌库模块());
    // M231：编译期错误（见 `run.rs` 同一段的说明）
    if let Some((名, 行, 列)) = m.errors.first() {
        // M370：与 `run.rs` 的直接运行/Python 侧同句 —— 带上「文件里定义过的名字」
        // 一行。以前 `--dump-bytecode` / `--sandbox` / `--json-result` 的编译期
        // E0301 少了这一行，与直接跑同一程序说话不一致。
        let 名们 = crate::run::顶层名字们(&prog);
        let 后续 = crate::run::名字清单hint(&名们);
        return Err(crate::JishiError {
            type_name: "找不到这个名字".to_string(),
            code: Some("E0301".to_string()),
            message: format!("找不到名字「{名}」"),
            hint: Some(format!(
                "「{名}」是在**块里**（循环体 / 如果分支 / 尝试体…）`令` 的 —— 它只在那个块里有效（M231 块级作用域）。要在块外用它，就在块**之前**先 `令 {名} = …` 声明一下{后续}")),
            line: Some(*行),
            col: Some(*列),
            underline: None,
            fix: None,
            trace: Vec::new(),
            file: None,
            cause: None,
        });
    }
    Ok(m)
}

/// `frontend::parser::ParseErr` → 宿主错误（字段一个不落）。
pub fn parse_err_to_jishi(e: &jishi_frontend::parser::ParseErr) -> JishiError {
    let title = crate::errcodes::title(e.code).unwrap_or("").to_string();
    JishiError {
        type_name: title,
        message: e.message.clone(),
        code: Some(e.code.to_string()),
        line: Some(if e.line == 0 { 1 } else { e.line as i64 }),
        col: Some(if e.col == 0 { 1 } else { e.col as i64 }),
        underline: e.underline.map(|(a, b)| (a as i64, b as i64)),
        hint: e.hint.clone(),
        fix: e.fix.clone(),
        trace: Vec::new(),
        cause: None,        file: None,
    }
}

/// 老老实实跑一遍：编译 → VM → 收 stdout。**不带超时**（那一层在下面）。
fn run_straight(source: &str, filename: &str, max_stdout: usize,
                max_steps: Option<u64>)
    -> Result<String, JishiError> {
    let bytecode = compile_source(source, filename)?;
    let mut vm = crate::load_module(&bytecode)
        .map_err(|e| run_error(format!("字节码加载失败：{e}"), None))?;
    crate::set_output_limit(&mut vm, Some(max_stdout));
    crate::set_step_limit(&mut vm, max_steps);
    match vm.run() {
        Ok(()) => Ok(crate::get_output(&vm).to_string()),
        // ⚠️ 出错时**不交 stdout** —— 与 Python `run_sandboxed` 的 `failure()`
        // 一致（它只给错误，不给已经打印的内容）。
        Err(e) => Err(e),
    }
}

/// 求一个表达式的值（`eval_sandboxed` 的内层）：跑完取「最后一个表达式语句的值」。
fn eval_straight(expr: &str, filename: &str, max_stdout: usize,
                 max_steps: Option<u64>)
    -> Result<Jv, EvalFail> {
    let bytecode = compile_source(expr, filename).map_err(EvalFail::Err)?;
    let mut vm = crate::load_module(&bytecode)
        .map_err(|e| EvalFail::Err(run_error(format!("字节码加载失败：{e}"), None)))?;
    crate::set_output_limit(&mut vm, Some(max_stdout));
    crate::set_step_limit(&mut vm, max_steps);
    vm.run().map_err(EvalFail::Err)?;
    match val_to_jv(crate::last_value(&vm)) {
        Ok(v) => Ok(v),
        Err(name) => Err(EvalFail::NotSerializable(name)),
    }
}

/// `eval_expr` 的两种失败：**基石自己的错**，与「值没法变成 JSON」。
pub enum EvalFail {
    /// 程序自己报的错（照常给 `failure` JSON）。
    Err(JishiError),
    /// 值不是 JSON 能表达的东西 —— Python 侧在这里冒 `TypeError`
    /// （`json.dumps` 挂了），MCP 的兜底把它翻译成一句 `{"ok": false, ...}`。
    NotSerializable(String),
}

/// 值 → JSON（`json.dumps(value)` 能表达的那些）。
///
/// ⚠️ Python 侧**只认** None / bool / int / float / str / list / dict 这几种，
/// 别的（集合、精确小数、日期、表格、文件、函数、类实例…）会抛
/// `TypeError: Object of type X is not JSON serializable`。这里同样拒 ——
/// 返回 `Err(类型名)`，由调用方翻成那句错误。
pub(crate) fn val_to_jv(v: &Val) -> Result<Jv, String> {
    Ok(match v {
        Val::None_ => Jv::Null,
        Val::Bool(b) => Jv::Bool(*b),
        Val::Int(i) => {
            if let Ok(small) = i64::try_from(i.get()) {
                Jv::Int(small)
            } else {
                Jv::Int128(i.get())
            }
        }
        Val::Float(f) => Jv::Float(*f),
        Val::Str(s) => Jv::Str(s.to_string()),
        Val::List(l) => {
            let mut out: Vec<Jv> = Vec::new();
            // 借用的活必须短：`val_to_jv` 是递归的，`borrow()` 只要还在手上
            // 就不能再借同一格（嵌套列表会 panic）。所以先克隆元素再递归。
            let items: Vec<Val> = l.borrow().clone();
            for x in &items {
                out.push(val_to_jv(x)?);
            }
            Jv::Arr(out)
        }
        Val::Dict(d) => {
            let mut out: Vec<(String, Jv)> = Vec::new();
            let items: Vec<(Val, Val)> = d.borrow().items.clone();
            for (k, x) in &items {
                out.push((dict_key_text(k)?, val_to_jv(x)?));
            }
            Jv::Obj(out)
        }
        // Python 侧这些都会让 `json.dumps` 抛 `TypeError`（不是 JSON 能表达的）。
        other => return Err(non_json_name(other).to_string()),
    })
}

/// 「这个值没法变成 JSON」时用来报的类型名 —— 尽量照 Python 侧 `json.dumps`
/// 那句话里的类名（`Object of type set is not JSON serializable`）。
///
/// ⚠️ **已知边界**：类实例 / 自定义对象那些，Python 报的是它自己的类名
/// （`_Instance` 之类），宿主这边只能给个近似的 —— `test_m92` 里两个方向都
/// 钉着，改了两边一起改。常规值（数值 / 文本 / 列表 / 字典 / 真假 / 空）
/// **完全一致**，那些才是 agent 真会传的。
fn non_json_name(v: &Val) -> &'static str {
    match v {
        Val::Set(_) => "set",
        Val::Dec(_) => "Decimal",
        Val::Date(_) => "datetime",
        Val::Table(_) => "_Table",
        Val::File(_) => "_FileHandle",
        Val::Native(o) => o.type_name,
        Val::Slice(_) => "slice",
        Val::Func(_) | Val::WalkFn(_) | Val::Builtin(_) | Val::BoundMethod(_) =>
            "function",
        Val::Class(_) => "type",
        Val::Instance(_) => "_Instance",
        Val::Module(_, _) => "Module",
        Val::ExcType(_) => "type",
        Val::Exc(_) => "Exception",
        Val::HtmlRaw(_) => "HtmlRaw",
        Val::LoopSignal(_) => "int",
        Val::Cell(_) => "cell",
        Val::Super(_) => "super",
        Val::ListIter(_) | Val::GuardedIter(_) | Val::StrIter(_) => "iterator",
        // 上面那些能把 JSON 说清楚的值走不到这里。
        _ => "object",
    }
}

/// 字典键 → JSON 对象的键文本。
///
/// Python 的 `json.dumps` 允许 str / int / float / bool / None 当键
/// （别的抛 `TypeError: keys must be str, int, float, bool or None`），
/// int/float 会把键**转成字符串**（`{1: 'a'}` → `{"1": "a"}`）。
fn dict_key_text(k: &Val) -> Result<String, String> {
    match k {
        Val::Str(s) => Ok(s.to_string()),
        Val::Int(i) => Ok(i.to_string()),
        Val::Float(f) => Ok(jishi_frontend::serialize::py_repr_float(*f)),
        Val::Bool(b) => Ok(if *b { "true" } else { "false" }.to_string()),
        Val::None_ => Ok("null".to_string()),
        other => Err(non_json_name(other).to_string()),
    }
}

// ---------------------------------------------------------------------------
// 对外：带超时的两条路
// ---------------------------------------------------------------------------

/// 在沙箱里跑一段源码，返回 **protocol JSON 文本**（`run_sandboxed` 的等价物）。
///
/// ⚠️ 这条路**要线程**（超时靠另起线程 + `recv_timeout`）—— 只给原生宿主用。
/// **wasm 用 [`run_sandboxed_direct`]**。
pub fn run_sandboxed(source: &str, opts: &SandboxOpts, filename: &str) -> String {
    let start = clock_start();
    let (tx, rx) = mpsc::channel::<Result<String, JishiError>>();
    let src = source.to_string();
    let fname = filename.to_string();
    let o = opts.clone();
    std::thread::spawn(move || {
        crate::set_import_guard(Some(make_guard(&o)));
        let r = run_straight(&src, &fname, o.max_stdout, o.max_steps);
        crate::set_import_guard(None);          // 跑完摘掉，别影响同一进程里的别人
        let _ = tx.send(r);
    });
    match rx.recv_timeout(secs(opts.timeout)) {
        Ok(Ok(out)) => success_json(&out, Jv::Null, ms(start)),
        Ok(Err(e)) => failure_json(&e, ms(start)),
        // 超时：丢下那条线程不管（见模块头那段说明）。
        Err(_) => failure_json(&timeout_error(opts.timeout), ms(start)),
    }
}

/// M364：协议计时起点（自举前端先编译再进沙箱时，把编译时间也算进 `duration_ms`）。
pub(crate) fn 协议开始() -> Clock {
    clock_start()
}

/// M364：从协议起点到现在的毫秒数（与 `run_sandboxed` 同一口径）。
pub(crate) fn 协议耗时ms(起点: Clock) -> f64 {
    ms(起点)
}

/// M364：用**已编好的字节码 JSON**在沙箱里跑（`--前端 自举 --sandbox/--json-result`）。
///
/// 与 [`run_sandboxed`] 同构：另起线程 + `recv_timeout` 超时 + 导入守卫 + stdout 上限；
/// 区别只是编译由调用方（自举前端）先做完，这里只装载并执行字节码。
pub(crate) fn run_sandboxed_precompiled(
    bytecode: &str,
    opts: &SandboxOpts,
    起点: Clock,
) -> String {
    let (tx, rx) = mpsc::channel::<Result<String, JishiError>>();
    let bc = bytecode.to_string();
    let o = opts.clone();
    std::thread::spawn(move || {
        crate::set_import_guard(Some(make_guard(&o)));
        let r = run_precompiled(&bc, o.max_stdout, o.max_steps);
        crate::set_import_guard(None);
        let _ = tx.send(r);
    });
    match rx.recv_timeout(secs(opts.timeout)) {
        Ok(Ok(out)) => success_json(&out, Jv::Null, ms(起点)),
        Ok(Err(e)) => failure_json(&e, ms(起点)),
        Err(_) => failure_json(&timeout_error(opts.timeout), ms(起点)),
    }
}

fn run_precompiled(
    bytecode: &str,
    max_stdout: usize,
    max_steps: Option<u64>,
) -> Result<String, JishiError> {
    let mut vm = crate::load_module(bytecode)
        .map_err(|e| run_error(format!("字节码加载失败：{e}"), None))?;
    crate::set_output_limit(&mut vm, Some(max_stdout));
    crate::set_step_limit(&mut vm, max_steps);
    match vm.run() {
        Ok(()) => Ok(crate::get_output(&vm).to_string()),
        Err(e) => Err(e),
    }
}

/// 在沙箱里求值一个表达式 —— 返回 `Ok(protocol JSON)`，
/// 或者 `Err(类型名)`（值不是 JSON 能表达的，Python 侧在这里冒 `TypeError`）。
pub fn eval_sandboxed(expr: &str, opts: &SandboxOpts, filename: &str)
    -> Result<String, String> {
    let start = clock_start();
    let (tx, rx) = mpsc::channel::<Result<Jv, EvalFail>>();
    let src = expr.to_string();
    let fname = filename.to_string();
    let o = opts.clone();
    std::thread::spawn(move || {
        crate::set_import_guard(Some(make_guard(&o)));
        let r = eval_straight(&src, &fname, o.max_stdout, o.max_steps);
        crate::set_import_guard(None);
        let _ = tx.send(r);
    });
    match rx.recv_timeout(secs(opts.timeout)) {
        Ok(Ok(v)) => Ok(success_json("", v, ms(start))),
        Ok(Err(EvalFail::Err(e))) => Ok(failure_json(&e, ms(start))),
        Ok(Err(EvalFail::NotSerializable(name))) => Err(name),
        Err(_) => Ok(failure_json(&timeout_error(opts.timeout), ms(start))),
    }
}

// ---------------------------------------------------------------------------
// 不上线程的那条路（**wasm** 用：R8.1）
// ---------------------------------------------------------------------------

/// 在沙箱里跑一段源码 —— **不开线程**，用**步数预算**兜死循环。
///
/// 为什么要另开一条：`wasm32-unknown-unknown` 上**没有线程**，`std::thread::spawn`
/// 会直接 panic ⇒ 上面那条路的超时机制在浏览器里用不了。这里改成
/// **同步调用 + `opts.max_steps` 步数上限**（见 `crate::set_step_limit`）：
/// 死循环跑满预算就报「执行步数超过上限」，页面不会冻住。
///
/// 📌 **错误与成功都返回同一份协议 JSON**（与 `run_sandboxed` 同构），
/// 所以 JS 侧只有一条解析路径。
pub fn run_sandboxed_direct(source: &str, opts: &SandboxOpts, filename: &str) -> String {
    let start = clock_start();
    crate::set_import_guard(Some(make_guard(opts)));
    let r = run_straight(source, filename, opts.max_stdout, opts.max_steps);
    crate::set_import_guard(None);
    match r {
        Ok(out) => success_json(&out, Jv::Null, ms(start)),
        Err(e) => failure_json(&e, ms(start)),
    }
}

/// 跑一段源码，**把 VM 交出来**（M186 常驻模式）。
///
/// 与 [`run_sandboxed_direct`] 唯一的差别：那条路跑完就把 VM 丢掉，这条把它还给
/// 调用方 —— 帧循环要的正是「同一个 VM 活到下一帧」。
///
/// 返回 `(协议 JSON, VM)`：
/// - 跑成功 ⇒ `Some(vm)`；
/// - 程序自己报错 / 编译失败 ⇒ `None`（VM 已经被丢掉了，没什么可常驻的）。
///
/// ⚠️ **只在 wasm 里用**：它不开线程（同 `run_sandboxed_direct` 的理由）。
/// 原生宿主那边没有帧循环（`图形` 只在页面里有，见 D110）。
pub fn run_sandboxed_keep(
    source: &str,
    opts: &SandboxOpts,
    filename: &str,
) -> (String, Option<crate::VM>) {
    let start = clock_start();
    crate::set_import_guard(Some(make_guard(opts)));
    let r = run_straight_keep(source, filename, opts.max_stdout, opts.max_steps);
    crate::set_import_guard(None);
    match r {
        Ok((out, vm)) => (success_json(&out, Jv::Null, ms(start)), Some(vm)),
        Err(e) => (failure_json(&e, ms(start)), None),
    }
}

/// [`run_straight`] 的「交还 VM」版。
fn run_straight_keep(
    source: &str,
    filename: &str,
    max_stdout: usize,
    max_steps: Option<u64>,
) -> Result<(String, crate::VM), JishiError> {
    let bytecode = compile_source(source, filename)?;
    let mut vm = crate::load_module(&bytecode)
        .map_err(|e| run_error(format!("字节码加载失败：{e}"), None))?;
    crate::set_output_limit(&mut vm, Some(max_stdout));
    crate::set_step_limit(&mut vm, max_steps);
    match vm.run() {
        // 与 `run_straight` 同一条规矩：出错**不交 stdout**。
        Ok(()) => Ok((crate::get_output(&vm).to_string(), vm)),
        Err(e) => Err(e),
    }
}

/// 一份「成功」的协议 JSON（M186：wasm 的帧循环要自己拼结果时用）。
pub fn 成功json(stdout: &str) -> String {
    success_json(stdout, Jv::Null, 0.0)
}

/// 一份「失败」的协议 JSON（同上）。
///
/// 📌 `duration_ms` 给 0：wasm 里**没有时钟**（`Instant::now()` 会 panic），
/// shim 那边本来就会用 `performance.now()` 覆盖掉这个 0。
pub fn 错误json(e: &JishiError) -> String {
    failure_json(e, 0.0)
}

/// 求值一个表达式 —— 不开线程（wasm 用）。语义与 [`eval_sandboxed`] 一致。
pub fn eval_sandboxed_direct(expr: &str, opts: &SandboxOpts, filename: &str)
    -> Result<String, String> {
    let start = clock_start();
    crate::set_import_guard(Some(make_guard(opts)));
    let r = eval_straight(expr, filename, opts.max_stdout, opts.max_steps);
    crate::set_import_guard(None);
    match r {
        Ok(v) => Ok(success_json("", v, ms(start))),
        Err(EvalFail::Err(e)) => Ok(failure_json(&e, ms(start))),
        Err(EvalFail::NotSerializable(name)) => Err(name),
    }
}

/// 秒 → `Duration`（负数 / NaN 一律当 0，别让 `from_secs_f64` 直接 panic）。
fn secs(t: f64) -> Duration {
    if !t.is_finite() || t <= 0.0 {
        Duration::from_secs(0)
    } else {
        Duration::from_secs_f64(t)
    }
}
