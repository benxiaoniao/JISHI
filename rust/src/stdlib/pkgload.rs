//! `包`（M237 / L-8）：运行期加载本地包。
//!
//! ## 状态（M237 续三）
//!
//! **Rust 字节码执行器（`jishi-rs.exe`，发行版）已支持**，与 Python 侧
//! （树遍历 + Python VM）**逐字一致**；只剩 **Rust 树遍历 `Walker`** 与 **C VM**
//! 明确报错（后者留下一步）。
//!
//! ### 实现方式（为什么这么短）
//!
//! 直接复用 `frontend::localpkg::shell_defs` —— 那套逻辑（找包、读 `包.json`、
//! 多文件按顶层依赖排序、依赖链递归、`$造模块` 注入）已经在**编译期**被验证过。
//! 运行期再写一遍只会多一处漂移。所以这里只做三步：拿 AST → 编译 →
//! **追加进本 VM** 再跑（见 `VM::加载本地包`）。
//!
//! ### 原来的障碍已解决
//!
//! 原先卡在「指令循环长期借用 `module`，而加载包要改 `module`」。解法是让
//! 执行期的 `Code` 带 `instrs_rc: Rc<[Instr]>`，循环持有独立引用计数 ⇒
//! `Rc::make_mut` 深拷贝 Module 时旧指令堆仍活着。既不用 unsafe，也不动热循环。
//!
//! 这里必须说清楚为什么，不然下一个人会以为是漏了。
//!
//! `包.加载(名字)` 要做的事是「把一个**运行期才知道名字**的包，编进**调用者自己的**
//! 执行器，然后跑它的顶层」。Python 侧已经做到了（两条路都通）：
//!
//! | 执行器 | 怎么做的 |
//! |---|---|
//! | 树遍历 `Interpreter` | `跑源码` 共用 `self.globals`，同一条 Python 调用栈 —— 天然可行 |
//! | Python `VM` | `O.合并模块` 把新模块的四张表**追加**到本 VM，`Code` 记基址（`consts_base` 等），取表时加一次加法 |
//!
//! Rust 宿主卡在一个**热循环的借用结构**上：
//!
//! `execute_frame` 为了让几千行的指令循环能边跑边调 `&mut self` 的方法，把
//! `module` 提升成 `Rc<Module>` 并**长期借用** `instrs = &module.codes[code_idx].instrs`
//! （见那个函数里 M163 的注释）。而 `包.加载` 是内建回调，它要**改** `self.module`
//! （追加 consts / codes）—— 正好撞上这个长期借用。
//!
//! 三条出路，各有明确代价：
//! 1. `instrs` 改成每步索引访问（`self.module.codes[code_idx].instrs[ip]`）——
//!    最热的循环上多两次索引 + 一次 `Rc` 解引用，**要重新量性能基线**；
//! 2. `Module` 包 `RefCell` —— 每步一次 `borrow()`，同样落在热路径上；
//! 3. 运行期加载时**重建** `Rc<Module>` —— 但此刻 `instrs` 正借着旧的那个，
//!    只能等循环退出，等于「不能在跑的时候加载」。
//!
//! 都不是「多写 200 行」的事，是**在性能与能力之间取舍** —— 所以留到单独一轮，
//! 不在收口前顺手改热路径（M234 刚量过：一次下标取值里 81% 是字节码派发，
//! 动它就是动那 81%）。
//!
//! C VM 同理，而且更重：它的 `consts` / `instrs` 是**宿主持有的扁平数组**
//! （`jsvm_load_module` 的注释写着「各数组由宿主持有」），追加模块要么加一个
//! 要么改跨语言字节码契约（`frontend` 的产物格式是公开契约）。
//! 📌 C VM 已在 M287 退役，`cvm/bytecode.md` 随之删除 —— 契约只剩「字节码 JSON」。
//!
//! ## 现在能用什么
//!
//! **编译期的 `导入 名字 从 本地包` 完全可用**（M145 起，含依赖链、包内定位、
//! 按依赖排序 —— M235 刚修好顺序）。它覆盖绝大多数「用包」的场景；
//! `包.加载` 只多一种能力：**名字要到运行时才知道**（配置里读、命令行传）。
//!
//! 📌 这与 `串口` / `路径.监视` 在 **Python 侧**的处理是同一个口径：
//! 「另一个宿主暂时没有就把话说清楚」，而不是静默给个假值。

use crate::{JishiError, Val};

pub(crate) fn module() -> std::collections::HashMap<String, Val> {
    let mut m = std::collections::HashMap::new();
    m.insert("加载".to_string(), crate::builtin("加载", |args, vm| 加载(args, vm)));
    // **M249**：`包.列出` —— 读安装缓存目录（`.jishi/packages/`）。
    m.insert("列出".to_string(), crate::builtin("列出", |args, _vm| 列出(args)));
    m.insert("安装".to_string(), crate::builtin("安装", |args, _vm| 安装(args)));
    m
}

/// `包.列出()` → `[{名字, 版本, 描述}, …]`（按名字排序）。
///
/// 📌 口径与 Python 侧 `packages.list_packages` **一致**：读的是**安装缓存目录**
/// （项目 `.jishi/packages/` 优先，其次 `~/.jishi/packages/`），不是「当前脚本
/// 能 `导入` 的那些」—— 后者还包括「就放在脚本旁边、没装进缓存」的包。
///
/// ⚠️ `包.json` 只扫 `"名字"` / `"版本"` / `"描述"` 三个键（字符串值），
/// **不引 JSON 依赖**：这个模块要读的是一份**自己写出去**的元数据，
/// 写的是固定格式，扫键比引一个解析器便宜。
fn 列出(args: &[Val]) -> Result<Val, JishiError> {
    crate::stdlib::need_range("列出", args, 0, 0)?;
    let mut 结果: Vec<Val> = Vec::new();
    for 根 in 候选包根() {
        let Ok(目录们) = std::fs::read_dir(&根) else { continue };
        let mut 名们: Vec<String> = 目录们
            .filter_map(|e| e.ok())
            .filter(|e| e.path().is_dir())
            .filter_map(|e| e.file_name().into_string().ok())
            .collect();
        名们.sort();
        for 名 in 名们 {
            let 元 = 读包元(&根.join(&名));
            let mut 条 = crate::Dict::new();
            crate::dict_set(&mut 条, Val::Str("名字".into()),
                            Val::Str(元.0.unwrap_or_else(|| 名.clone()).into()));
            crate::dict_set(&mut 条, Val::Str("版本".into()),
                            Val::Str(元.1.unwrap_or_else(|| "未知".to_string()).into()));
            crate::dict_set(&mut 条, Val::Str("描述".into()),
                            Val::Str(元.2.unwrap_or_default().into()));
            结果.push(Val::Dict(std::rc::Rc::new(std::cell::RefCell::new(条))));
        }
        // 只读**第一个**存在的根（与 Python 侧 `packages_root()` 的「优先项目」一致）
        break;
    }
    Ok(Val::List(std::rc::Rc::new(std::cell::RefCell::new(结果))))
}

/// 装了包的根目录（项目优先，其次用户目录）—— 与 `packages.packages_root` 同序。
fn 候选包根() -> Vec<std::path::PathBuf> {
    let mut v = Vec::new();
    if let Ok(cwd) = std::env::current_dir() {
        v.push(cwd.join(".jishi").join("packages"));
    }
    if let Ok(home) = std::env::var("USERPROFILE").or_else(|_| std::env::var("HOME")) {
        v.push(std::path::PathBuf::from(home).join(".jishi").join("packages"));
    }
    v.retain(|p| p.is_dir());
    v
}

/// 从 `包.json` 里扫出 (名字, 版本, 描述)。
///
/// ⚠️ 故意**不是**通用 JSON 解析：只认 `"键": "值"` 这种形状。
/// `包.json` 是我们自己写出去的，三个键都是字符串 —— 够用，且不用引依赖。
/// 扫不到就给 `None`，调用方各自兜底（不报错：一个包的元数据坏了，
/// 不该让 `包.列出` 整趟失败）。
fn 读包元(目录: &std::path::Path) -> (Option<String>, Option<String>, Option<String>) {
    let Ok(文) = std::fs::read_to_string(目录.join("包.json")) else {
        return (None, None, None);
    };
    let 取 = |键: &str| -> Option<String> {
        文.find(&format!("\"{键}\""))?;
        let 后 = &文[文.find(&format!("\"{键}\""))? + 键.len() + 2..];
        let 冒号 = 后.find(':')?;
        let 余 = 后[冒号 + 1..].trim_start();
        let 余 = 余.strip_prefix('"')?;
        let 尾 = 余.find('"')?;
        Some(余[..尾].to_string())
    };
    (取("名字"), 取("版本"), 取("描述"))
}

/// `包.安装` 在 **Rust 宿主**上的回答。
///
/// 🔴 **为什么不实现**：`packages.install_package_zip` 要解压 zip，
/// 而本项目是**零第三方依赖**的 —— 自己写 inflate 是一整站的工作量，
/// 只为一条命令行等价的能力，不划算。装包本来就该走 `jishi 安装`：
/// 它还带索引解析、依赖闭包、`jishi.lock`。
///
/// ⇒ 这里给**能照做**的话，而不是「还不支持」四个字。
fn 安装(args: &[Val]) -> Result<Val, JishiError> {
    let 名 = args.first().map(crate::stdlib::as_text).unwrap_or_default();
    Err(crate::err_with_hint(
        "运行期错误",
        format!("Rust 宿主上 `包.安装` 还不支持（想装「{名}」请用命令行）"),
        "用 `jishi 安装 <名字>` 或 `jishi 安装 <名字> --local-dir 目录` —— \
那条路带索引解析、依赖闭包，比语言里这条全。装好之后 `包.加载` / `包.列出` 照常能用。"
            .to_string(),
    ))
}

fn 加载(args: &[Val], vm: &mut dyn crate::BuiltinHost) -> Result<Val, JishiError> {
    crate::stdlib::need_range("加载", args, 1, 1)?;
    let 名 = crate::stdlib::as_text(&args[0]);
    if 名.trim().is_empty() {
        return Err(crate::err_with_hint(
            "值错误",
            "「包.加载」的包名不能是空串".to_string(),
            "写要加载的包目录名，如 `包.加载(\"我的插件\")`".into(),
        ));
    }
    // 门面名带两层下划线：用户撞不上，`_export_names` 也不会把它导出。
    let 门面名 = format!("__运行期门面_{}__", 名.trim());
    vm.加载本地包(名.trim(), &门面名)
}
