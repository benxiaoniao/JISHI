//! **树遍历参考执行器**（R6 主体）—— 吃前端产的 **AST JSON**，直接遍历求值，
//! **不经过字节码**。
//!
//! ## 它是干什么用的
//!
//! 与字节码 VM **互为参考实现**：两个独立实现跑同一段源码，结果必须一致。
//! 这是本项目最看重的那条验证资产（`docs/架构迁移路径.md` §五风险 1：
//! 「失去独立实现互拍」）。字节码 VM 抓不出**编译器**的错（字节码生成错了、
//! VM 照着错的跑），而树遍历直接看 AST —— 两者的差异就是编译器的问题。
//!
//! ## 为什么吃 JSON 而不是「宿主自己 parse」
//!
//! AST 已经是**契约产物**（`docs/前端契约.md` §4.2 的 `ast` 阶段，两个前端
//! 都产它，`conformance.py emit --stage ast` 拿得到）。吃 JSON 有两层好处：
//! ① 宿主不必把 `core` 的 pyo3 依赖解耦进来（省一层麻烦）；
//! ② 与 R5「产物优先给文本」同一条思路 —— 宿主只认文本产物。
//!
//! ## ✅ 现在的进度（语料里出现过的节点**全部实现了**）
//!
//! `tests/cases/` 里的语料，树遍历执行器**全都跑得通**（`tools/check_walk.py` 的
//! 「还没实现」那一列是 **0**）。语句 / 表达式 / 赋值目标 / 函数与闭包 / 类与继承 /
//! 异常与导入 / 切片，一应俱全。具体随时可查：`python tools/check_walk.py`。
//! 语料里还没出现过的节点（`Comprehension` 推导式之类）会明确报「还没实现「X」」。
//!
//! ## ✅ 报错渲染也与字节码 VM 逐字一致（⑥）
//!
//! 源码行 / `^` / 调用链 / 提示 —— 都走**共用的** `render_error_with`（源码行
//! 从 `--walk` 的「源文件路径」参数读，AST JSON 里没有源码）。调用链由本执行器
//! 自己的 `call_stack` 拍出（只含「直接函数调用」的帧，见 `call_stack` 的注释）。
//!
//! ## 与字节码 VM 的关系
//!
//! **语义层是共用的**（`binop` / `compare` / `get_item` / `unpack_values` /
//! `make_iterator` / `display` / 内建表…都在 `lib.rs` 里），这里只新写
//! 「AST 遍历 + 作用域」那一层。这是**有意的**：要抓的是「编译器和求值」的差异，
//! 不是「两份 `+` 的实现哪里不一样」。
//!
//! ⚠️ 共用也意味着**共用的那个函数有 bug 时两边一起错** —— 但那样就只剩
//! 「树遍历 vs 字节码」比不出来，而 Python 侧（另一套实现）还能比出来。
//! 这是这套三层互拍的冗余度所在。

use crate::json::Json;
use crate::{
    as_int, bind_params, binop, call_builtin_method, compare, dict_new, display, err,
    err_with_hint, exception_matches, format_value_with, get_attr, get_item, iter_next, list_new,
    make_exception, make_iterator, name_hint, new_builtins, next_obj_id, reject_kwargs,
    set_attr, set_item, stdlib_module, truthy, type_label,
    unary_neg, unbound_hint, unbound_msg, unbound_shadow_hint, unpack_values,
    BoundMethod, BuiltinHost, Class, ExcValue, Instance, SliceVal, TraceFrame, Val,
    RecordClass, RecordVal,
    JishiError, T_NAME, T_NOT_CALLABLE,
};
use std::cell::RefCell;
use std::collections::{HashMap, HashSet};
use std::rc::Rc;
use std::sync::atomic::{AtomicUsize, Ordering};

/// 算术运算符 → `binop` 的编码。
///
/// ⚠️ 这张表**必须与 `core/src/opcodes.rs` 的 `BINOP_*` 一致** —— 那是字节码
/// 契约的一部分（`jishi/opcodes.py` 也同一套）。有测试盯着（`test_m75`）。
fn binop_code(op: &str) -> Option<i64> {
    Some(match op {
        "+" => 0,
        "-" => 1,
        "*" => 2,
        "/" => 3,
        "//" => 4,
        "%" => 5,
        "**" => 6,
        // M318：位运算
        "&" => 7,
        "|" => 8,
        "^" => 9,
        "<<" => 10,
        ">>" => 11,
        _ => return None,
    })
}

/// 比较运算符 → `compare` 的编码。
///
/// ⚠️ 同样必须与 `core/src/opcodes.rs` 的 `symbol_to_cmpop` 一致（有测试盯着）。
fn cmpop_code(op: &str) -> Option<i64> {
    Some(match op {
        "==" => 0,
        "!=" => 1,
        "<" => 2,
        ">" => 3,
        "<=" => 4,
        ">=" => 5,
        "在" => 6,
        "不在" => 7,
        "是" => 8,
        "不是" => 9,
        _ => return None,
    })
}

/// 控制流信号：**只有「跳出去」才返回非 `Normal`**，普通语句一律 `Normal`。
///
/// ⚠️ `返回` 归「函数与闭包」那一步（模块级没有 `返回`）。
enum Flow {
    Normal,
    Break,
    Continue,
    /// `返回 [值]` —— 只有函数体里会出现；`exec_body` **原样往上传**，
    /// 由 `call_walk_fn` 接住（不在函数里的 `返回` 前端会先拦下）。
    Return(Val),
}

/// 树遍历自己的函数值（`Val::WalkFn` 装的就是它）。
///
/// ⚠️ **为什么不能复用 `Val::Func`**：那里面装的是字节码的 `code_idx`，
/// 而树遍历手里是 AST、根本没有字节码 —— 「不经过字节码」正是它存在的理由。
impl WalkFn {
    /// 形参个数（M240 / W7）—— `二分查找` 那类内建要「在调用前」判断参数个数，
    /// 而 `def` 是私有的，给个访问器比把字段放开干净。
    pub(crate) fn 形参数(&self) -> usize {
        self.def.params.len()
    }
}

pub(crate) struct WalkFn {
    /// 创建序号 —— 判**同一性**（`是` / 放进集合）用，思路与 `Func.id` 同源。
    pub(crate) id: usize,
    pub(crate) name: String,
    /// **共享的函数体**：方法绑定（`甲.方法`）时只换 `self_val`，
    /// 这一份用 `Rc` 共享 —— 否则每取一次属性就整份复制 AST 与方法体信息。
    def: Rc<FnDef>,
    /// **定义处的作用域** —— 闭包就是靠它：读的时候沿这条链往上找。
    closure: Rc<RefCell<Scope>>,
    /// 非 `None` = 这是个**绑定方法**（`甲.方法` / `超().方法`）：
    /// 调用时它会被放到第一个形参（`自身`）上，与字节码侧 `BoundMethod` 同语义。
    /// 显示 / 类型 / 同一性都要跟它走（见 `lib.rs` 的那三个分支）。
    pub(crate) self_val: Option<Val>,
}

/// 函数的「不随绑定而变」的那部分。
struct FnDef {
    params: Vec<String>,
    /// 形参种类（M25）：0=普通 1=`*参数` 2=`**选项`；与 `params` 等长。
    param_kind: Vec<i64>,
    /// 与 `params` 等长；**没有默认值**的位置放 `Val::None_`
    /// （与 `bind_params` 的约定一致，见那边的 `!matches!(dv, Val::None_)`）。
    defaults: Vec<Val>,
    body: Vec<Json>,
    /// 本函数体里「赋过值的名字」（**赋值即局部**）。读一个还没赋值的 →
    /// 报「赋值之前被用到了」，**不许穿透到外层**（Python 语义）。
    /// 用 `Rc` 是为了每次调用只加一次引用计数，不整份克隆这个集合。
    locals: Rc<HashSet<String>>,
}

impl WalkFn {
    /// 绑上实例 → 一个**绑定方法**（共享函数体与闭包，只多一个 `self_val`）。
    ///
    /// 与字节码侧的 `BoundMethod::User` 同一个意思；那边用「实例 + 字节码函数」，
    /// 这边用「实例 + AST 函数」。
    pub(crate) fn bind_self(&self, inst: Val) -> WalkFn {
        WalkFn {
            id: self.id,
            name: self.name.clone(),
            def: Rc::clone(&self.def),
            closure: Rc::clone(&self.closure),
            self_val: Some(inst),
        }
    }
}

static NEXT_FN_ID: AtomicUsize = AtomicUsize::new(1);

/// 词法作用域链（模块 → 函数 → 循环体）。
///
/// ⚠️ 与字节码 VM 的「按名字预分配槽位 + 单元表」是**两套做法**：树遍历手里
/// 只有 AST，没有编译器算好的槽位。这里的规矩是 —— **读沿链往上找、写只写
/// 当前作用域**。这正是 Python 侧 `Environment`（`jishi/interpreter.py`）那套
/// 语义，也是「赋值即局部」的实现方式；两边跑同一段源码必须一样。
///
/// 📌 **M231（块级作用域）**：多了 `block` 一种层 —— 循环体每轮开一个
/// **块层**，它的写语义与函数层**故意不一样**（见 `Scope::set` 的说明）。
pub(crate) struct Scope {
    vars: HashMap<String, Val>,
    parent: Option<Rc<RefCell<Scope>>>,
    /// 这块是**循环体**吗（M231）。函数层 / 模块层是假。
    block: bool,
}

impl Scope {
    /// 开一个子作用域（父 = 定义处的作用域 → 闭包）。
    fn child(parent: Rc<RefCell<Scope>>) -> Rc<RefCell<Scope>> {
        Rc::new(RefCell::new(Scope {
            vars: HashMap::new(),
            parent: Some(parent),
            block: false,
        }))
    }

    /// **M231**：开一个**块层**（循环体每轮一个新）。
    fn block_child(parent: Rc<RefCell<Scope>>) -> Rc<RefCell<Scope>> {
        Rc::new(RefCell::new(Scope {
            vars: HashMap::new(),
            parent: Some(parent),
            block: true,
        }))
    }

    /// 写一个名字。**块层与函数层语义不同**（与 Python 侧 `Environment.set` 逐条对齐）：
    ///
    /// - **函数层 / 模块层**：只写本层（「赋值即局部」，`全局` 声明才有意义）；
    /// - **块层**（循环体）：**有就改最近那层**，否则本层新建。
    ///
    /// 为什么块层要「有就改最近」：`令 总 = 总 + 1` 是最常见的累加写法（全仓 122 处，
    /// 自测脚本自己就有）。块层若一律「只写本层」，这种写法会静默变成「块内新变量」，
    /// 循环外还是 0 —— 不报错、看着对的错最难查。
    fn set(this: &Rc<RefCell<Scope>>, name: &str, value: Val) {
        if this.borrow().block {
            // 🔴 **M231**：只在**块层链**里找「最近一个已经有这个名字的块」。
            //
            // ⚠️ 走到**非块层**（函数层 / 模块层）就停，**不再往上找** ——
            //    这是踩出来的：`函数 f()：如果 真：令 x = 5`（模块层有 x、
            //    函数层没有）时，一路找到模块层就会把**模块层的 x 改掉**，
            //    而「函数内赋值即局部」。字节码侧编译期把 `x` 当函数局部槽，
            //    模块层的 x 不变 —— 两边就对不上了。
            //
            // 停下来的地方**有**它 → 改它（`令 总 = 总 + 1` 在模块层的块里
            //   就是这条）；**没有** → 落到本块新建（`令 j = i`，每轮新格子）。
            let mut 靶层: Option<Rc<RefCell<Scope>>> = None;
            let mut cur = Some(this.clone());
            while let Some(s) = cur {
                let (命中, 是块, 上一层) = {
                    let b = s.borrow();
                    (b.vars.contains_key(name), b.block, b.parent.clone())
                };
                if 命中 {
                    靶层 = Some(s.clone());
                    break;
                }
                if !是块 {
                    break;          // 函数层 / 模块层：不再往上找
                }
                cur = 上一层;
            }
            if let Some(层) = 靶层 {
                层.borrow_mut().vars.insert(name.to_string(), value);
                return;
            }
        }
        this.borrow_mut().vars.insert(name.to_string(), value);
    }

    /// 沿链取值（**先看自己**）。
    fn lookup(&self, name: &str) -> Option<Val> {
        if let Some(v) = self.vars.get(name) {
            return Some(v.clone());
        }
        let mut cur = self.parent.clone();
        while let Some(s) = cur {
            let (found, up) = {
                let b = s.borrow();
                (b.vars.get(name).cloned(), b.parent.clone())
            };
            if found.is_some() {
                return found;
            }
            cur = up;
        }
        None
    }
    /// 链上**有没有**这个名字（不看值）—— 只用来挑「赋值前读局部」的提示语。
    fn has_name(&self, name: &str) -> bool {        if self.vars.contains_key(name) {
            return true;
        }
        let mut cur = self.parent.clone();
        while let Some(s) = cur {
            let (found, up) = {
                let b = s.borrow();
                (b.vars.contains_key(name), b.parent.clone())
            };
            if found {
                return true;
            }
            cur = up;
        }
        false
    }

    /// 这一层**自己**绑的名字（不含沿链的父层）—— 调试器「看变量」要的正是它。
    ///
    /// ⚠️ 只给**调试器**用（R7.5）。语言语义那边一律走 `lookup`（沿链找），
    /// 因为「赋值即局部 + 闭包读外层」就是要沿链。
    pub(crate) fn own_vars(&self) -> Vec<(String, Val)> {
        self.vars.iter().map(|(k, v)| (k.clone(), v.clone())).collect()
    }
}
/// `循环 N` 的 N —— 与 Python 的 `int(n)` 对齐（树遍历执行器就是那么做的）：
/// 整数原样、布尔当 0/1、浮点**向零截断**（`int(3.7) == 3`）、文本能解析就用。
///
/// ⚠️ 文案与其它执行器逐字一致（`类型错误（「a」不是有效的循环次数）`）。
fn loop_count(v: &Val) -> Result<i128, JishiError> {
    let bad = || err("类型错误", format!("「{}」不是有效的循环次数", display(v)));
    Ok(match v {
        Val::Int(i) => i.get(),
        Val::Bool(b) => i128::from(*b),
        Val::Float(f) if f.is_finite() => *f as i128,
        Val::Str(s) => s.trim().parse::<i128>().map_err(|_| bad())?,
        _ => return Err(bad()),
    })
}

pub(crate) struct Walker {
    /// 模块作用域（链的根）。
    globals: Rc<RefCell<Scope>>,
    /// **当前**作用域：模块级就是 `globals`，进了函数就是那个函数的作用域。
    env: Rc<RefCell<Scope>>,
    /// 当前函数体里「赋过值的名字」；模块级是 `None`（模块级没有「赋值即局部」）。
    locals: Option<Rc<HashSet<String>>>,
    /// 内建表 —— **与字节码 VM 共用同一张**（`new_builtins`）。这是「内建语义
    /// 不漂」的保证：内建只有一份实现，两个执行器都调它。
    builtins: HashMap<String, Val>,
    /// **调用栈**（R6 主体 ⑥）：从外到内，只含「直接函数调用」的帧 —— 出错时拍成
    /// `JishiError.trace`（与字节码 VM 的 `snapshot_trace` 同口径）。
    /// ⚠️ 方法调用 / 类实例化 / 内建回调**不进栈**（Python 侧 `_eval_call` 只有
    /// `UserFunction` 直接调用才 append；`UserFunction.__call__` 那条路明确
    /// 「不动 _call_stack」）—— 所以这里只有 `eval_call` 的 `Val::WalkFn`（且
    /// 未绑定）会 push，别的地方调 `call_walk_fn` 一律传 `None`。
    call_stack: Vec<TraceFrame>,
    /// 源文件名（M155）：`打印(e)` 里那个位置框（文件:行:列）要用它。
    /// ⚠️ 这里**故意不写那个框字符**：`test_m81` 用「文件里有没有自己拼框」
    /// 当判据，写进注释也会让它误报。
    /// 树遍历的输入是 AST JSON，本来不带文件名 —— 由入口 `run_walk(ast, source_path)`
    /// 设进来（Python 侧对应 `interp.filename`）。
    filename: String,
    /// **模块顶层最后一个「表达式语句」的值**（R8.4b：REPL 回显用）。
    ///
    /// 语义与 Python 侧 `Interpreter._last_value` + 哨兵 `_NO_VALUE` 对齐：
    /// `None` = 「这一段里没有顶层表达式语句」，`Some(Val::None_)` = 「顶层表达式
    /// 的值**就是 `空`**」。两者**必须分得开** —— Python 当年用 `None` 一个值同时
    /// 表示这两件事，导致输入 `空` 不回显（M27 修的就是它）。
    last_value: Option<Val>,
    /// M239（G1）：运行期加载过的包 —— **同名只建一次**（与 `包.py` 的缓存同口径）。
    ///
    /// 不缓存的话，两次 `包.加载("x")` 会各建一份门面字典；而字典里的值是**函数**，
    /// 函数按**身份**比较（W17）⇒ 两份字典 `==` 得「假」。别的执行器都缓存，
    /// 所以那边是「真」—— 这条差异是判据抓出来的。
    包缓存: HashMap<String, Val>,
    /// M335：每次执行一份的模块实例缓存（`$造模块` 的基石库模块与 IMPORT 的宿主模块）
    基石库模块缓存: HashMap<String, Val>,
    宿主模块缓存: HashMap<String, Val>,
    pub(crate) output: String,
    /// 错误流缓冲（与字节码 VM 同构；目前只有 `测试.汇总` 往里写）。
    pub(crate) output_err: String,
    /// 输出出口（R7.5）。`None` = 只攒在 `output` 缓冲里（CLI / `--walk` 就是
    /// 这样）；挂了就是**每写一次就报一次**（DAP 把每次 `write` 变成一条
    /// `output` 事件，粒度必须与 Python 的 `_StreamOut.write` 一致）。
    /// 参数 `(文本, 是不是 stderr)`。
    output_sink: Option<Box<dyn FnMut(&str, bool)>>,
    /// **是否边跑边写终端**（M150）。与 `VM.stream_output` 同一语义、同一条边界：
    /// 默认关；只有「CLI 直接跑文件」打开。DAP 那边有 `output_sink`，不能同时直写
    /// （stdio 是协议通道）。
    stream_output: bool,
    /// 调试钩子（R7.5）。`None` = 不挂调试器 —— 此时每个语句只多一次判空，
    /// 语义与性能都不变（这是「调试器不改语义」那条原则的实现方式）。
    ///
    /// ⚠️ **为什么是 `Option<Box<dyn>>` 而不是泛型**：泛型会给 `Walker` 多一个
    /// 类型参数，所有 `Walker::new()` 的调用点都要跟着写 `Walker::<NoDebug>::new()`
    /// —— 而调试只影响一个入口，不值得污染整个类型。
    debugger: Option<Box<dyn DebugHooks>>,
    /// 「调试器看到的当前作用域」——**只在类体里与 `env` 不同**。
    ///
    /// Python 侧 `_do_classdef` 是**在外层 env 里**逐句执行的（方法闭包也拿外层
    /// env，类变量另收一张表）；而 Rust 这边类体跑在**子作用域**里（方法闭包拿
    /// 子作用域，于是方法能直接读类变量）。两者的**语言语义**在语料上等价
    /// （`check_walk` / `check_engines` 全绿），但**调试器看到的变量表会不同**。
    /// 为了让 DAP 的报文与 Python 逐字节一致，这里显式记住「Python 会给哪个
    /// 作用域」，钩子优先用它。非类体时它是 `None`（= 就用 `env`）。
    debug_env: Option<Rc<RefCell<Scope>>>,
    /// 「正在处理的异常」栈（M148）：进 `捕获` 体时压、离开时弹。
    /// 与 Python `Interpreter._handling` 逐条对应（树遍历这边天然知道
    /// 自己在不在捕获体里，不需要字节码那套 ip 区间判断）。
    handling: Vec<Val>,
}

/// 调试器要执行器提供的三件事（R7.5）。
///
/// 📌 **为什么是「三件」而不是更多**：断点、单步、看变量、看调用栈、出错现场，
/// 全部可以由「每个语句执行前调一次」+「进出用户函数各调一次」推出来 ——
/// 这正是 Python 侧两条钩子（`before_stmt` / `push_frame`+`pop_frame`）的形状。
/// 钩子**只读**：它们不写作用域、不跳语句、不改控制流；唯一的例外是
/// `Err(调试退出)` 那一条信号（见 `lib.rs::DEBUG_QUIT`）。
pub(crate) trait DebugHooks {
    /// 每个语句执行前调用。`scope` = 调试器该看到的作用域。
    fn before_stmt(&mut self, walker: &mut Walker, stmt: &Json,
                   scope: &Rc<RefCell<Scope>>) -> Result<(), JishiError>;
    /// 进入一个**用户函数**（`直接函数调用`）时调用。
    fn push_frame(&mut self, name: &str, scope: &Rc<RefCell<Scope>>,
                  call_line: i64, call_col: i64);
    /// 离开那个函数时调用。
    fn pop_frame(&mut self);
}

impl Walker {
    pub(crate) fn new() -> Walker {
        let globals = Rc::new(RefCell::new(Scope {
            vars: HashMap::new(),
            parent: None,
            block: false,
        }));
        Walker {
            env: Rc::clone(&globals),
            globals,
            locals: None,
            builtins: new_builtins(),
            call_stack: Vec::new(),
            filename: "<AST>".to_string(),
            last_value: None,
            包缓存: HashMap::new(),
            基石库模块缓存: HashMap::new(),
            宿主模块缓存: HashMap::new(),
            output: String::new(),
            output_err: String::new(),
            output_sink: None,
            stream_output: false,
            debugger: None,
            debug_env: None,
            handling: Vec::new(),
        }
    }

    /// 设源文件名（M155）：`打印(e)` 的位置框要用。
    pub(crate) fn set_filename(&mut self, name: &str) {
        self.filename = name.to_string();
    }

    /// 挂上「每写一次就报一次」的输出出口（R7.5 · DAP 用）。
    /// 开/关「边跑边写终端」（M150）。边界与 `set_stream_output`（VM）完全相同。
    pub(crate) fn set_stream_output(&mut self, on: bool) {
        self.stream_output = on;
    }

    pub(crate) fn set_output_sink(&mut self, sink: Option<Box<dyn FnMut(&str, bool)>>) {
        self.output_sink = sink;
    }

    /// 挂上调试钩子（R7.5）；传 `None` 卸下。**只影响钩子调用，不改任何语义**。
    pub(crate) fn set_debugger(&mut self, dbg: Option<Box<dyn DebugHooks>>) {
        self.debugger = dbg;
    }

    /// 模块作用域（调试器看「模块顶层」那一帧要用它）。
    pub(crate) fn globals(&self) -> Rc<RefCell<Scope>> {
        Rc::clone(&self.globals)
    }

    /// 内建表的一份快照 `(名字, 值)` —— **只给调试器的「变量 全部」用**。
    ///
    /// 为什么要它：Python 把整套内建函数与异常类型装进**模块环境**，所以
    /// `变量 全部` 在模块顶层会一次列出三十多个；树遍历执行器的内建在
    /// `Walker::builtins` **另一张表**里。为了命令行会话与 Python **逐字一致**，
    /// 模块顶层那一帧要能把这批名字也列出来 —— 这是**纯显示**，不往任何作用域里
    /// 塞东西（调试器不改语义）。
    pub(crate) fn builtin_entries(&self) -> Vec<(String, Val)> {
        self.builtins.iter().map(|(k, v)| (k.clone(), v.clone())).collect()
    }

    /// 查一个名字的**当前值**（调试器「查看 名字」直接用 `eval`，这个给
    /// 「这个名字到底绑没绑」这类判断用）。
    pub(crate) fn scope_of(&self) -> Rc<RefCell<Scope>> {
        Rc::clone(self.debug_env.as_ref().unwrap_or(&self.env))
    }

    /// 在**指定作用域**里求一个表达式的值（调试器「查看 表达式」用）。
    ///
    /// 做法是临时把「当前作用域」换成它再求值、求完换回来 —— 与 Python 侧
    /// `interp.eval_expr(node, env)` 的语义一致（那边是显式传 env）。
    /// 表达式求值只读，不写作用域（`lambda` 会捕获当前 `env`，所以必须换）。
    pub(crate) fn eval_in_scope(&mut self, node: &Json,
                                scope: &Rc<RefCell<Scope>>) -> Result<Val, JishiError> {
        let saved_env = Rc::clone(&self.env);
        let saved_locals = self.locals.take();
        self.env = Rc::clone(scope);
        let out = self.eval(node);
        self.env = saved_env;
        self.locals = saved_locals;
        out
    }

    /// 把钩子取出来单独跑一会儿 —— 钩子要在 `&mut Walker` 下工作，而它自己
    /// 就存在 `Walker` 里，所以必须先「取出来」再调（Rust 的借用规则）。
    /// 无论钩子返回什么（含 `Err`）都要放回去，否则调试器会**静默失效**。
    fn with_debugger<T>(
        &mut self,
        f: impl FnOnce(&mut dyn DebugHooks, &mut Walker) -> Result<T, JishiError>,
    ) -> Result<Option<T>, JishiError> {
        let mut dbg = match self.debugger.take() {
            Some(d) => d,
            None => return Ok(None),
        };
        let r = f(dbg.as_mut(), self);
        self.debugger = Some(dbg);
        r.map(Some)
    }

    /// `exec_stmt` 开头的那个钩子调用（**每个语句执行前**，含类体里的每一句）。
    fn hook_before_stmt(&mut self, stmt: &Json) -> Result<(), JishiError> {
        if self.debugger.is_none() {
            return Ok(());      // 热路径：没挂调试器时只花一次判空
        }
        let scope = self.scope_of();
        self.with_debugger(|d, w| d.before_stmt(w, stmt, &scope))?;
        Ok(())
    }

    /// 跑一棵 AST（`Program` 节点）。
    /// `run` 的 **REPL 版**：先清空 `last_value`，跑完把它取出来（R8.4b）。
    ///
    /// Python 侧每次执行前 `interp._last_value = _NO_VALUE`、跑完再看它有没有被赋值。
    /// 这里把「清 + 取」收进一个方法，免得调用方忘了清 —— 忘了就会把**上一次的值**
    /// 当成这一次的回显。
    pub(crate) fn run_capture(&mut self, ast: &Json) -> Result<Option<Val>, JishiError> {
        self.last_value = None;
        self.run(ast)?;
        Ok(self.last_value.take())
    }

    pub(crate) fn run(&mut self, ast: &Json) -> Result<(), JishiError> {
        let body = ast.get("body").and_then(|b| b.as_array())
            .ok_or_else(|| err("运行期错误", "AST 里没有 body（不是 Program 节点？）"))?;
        // 顶层不该出现 `跳出` / `继续`（前端在语法期就拦住了），返回值直接丢。
        self.exec_body(body)?;
        Ok(())
    }

    /// 把当前调用栈拍成调用链（只拍一次；已经有链就不动）。
    ///
    /// ⚠️ 口径照字节码 VM 的 `snapshot_trace`：树遍历的 `call_stack` **只含函数帧**
    /// （模块级不 push），所以不必像 VM 那样 `skip(1)` 跳过模块主帧。栈空时不拍
    /// （与 Python 侧 `_do_try` 的 `if err.trace is None and self._call_stack` 同义：
    /// 模块级没有调用链，也不该渲染「调用链」那一块）。
    fn snapshot_trace(&self, e: &mut JishiError) {
        if e.is_debug_quit() {
            return;                     // 「退出」不是错误，不拍调用链
        }
        if !e.trace.is_empty() || self.call_stack.is_empty() {
            return;
        }
        e.trace = self.call_stack.clone();
    }

    /// 错误冒泡时补「当前节点」的位置（**只补还没填过的**）。
    ///
    /// ⚠️ 对齐字节码 VM 的 `fill_error_loc`：那边用「出错指令」的 line/col，这边用
    /// 「出错节点」的 —— 同一条源码、同一处错误，两者天然一致（验证过：`1 / 0`
    /// 的 `BinOp` 节点 col 与 `BINARY_OP` 指令 col 都是 6）。共用函数（`binop` /
    /// `get_item` / `compare` …）返回的错误**不带位置**，就靠这里在递归冒泡时
    /// 由「最内层出错节点」补上（内层先补，外层不再覆盖）。
    fn fill_loc(&self, e: &mut JishiError, n: &Json) {
        if e.line.is_some() || e.is_debug_quit() {
            return;                     // 「退出」没有位置可言，别给它安一个
        }
        if let (Some(l), Some(c)) = self.at(n) {
            e.line = Some(l);
            e.col = Some(c);
        }
    }

    // -- 语句 ------------------------------------------------------------

    fn exec_stmt(&mut self, n: &Json) -> Result<Flow, JishiError> {
        // 调试钩子（R7.5）：**挂在这一处就够**——断点、单步（进/过/出）、看变量、
        // 看调用栈全都由此推出。类体里的每一句也走这里（`exec_classdef` 是逐句
        // 调 `exec_stmt` 的），所以「函数 叫(自身)：」那一行也停得住。
        self.hook_before_stmt(n)?;
        let r = match kind(n) {
            // ⚠️ 这几个 arm 用 `.map(|_| Flow::Normal)` 而不是 `{ f(n)?; Ok(..) }`：
            // `?` 会**提前 return、绕过下面的 `fill_loc`**，于是 `exec_import` 等的
            // 错误（如「不支持从 python 导入」）就没了位置、报错渲染缺源码行框。
            "Assign" => self.exec_assign(n).map(|_| Flow::Normal),
            "ExprStmt" => {
                let v = self.eval(field(n, "expr")?)?;
                // R8.4b：REPL 要回显「模块顶层最后一个表达式语句的值」。
                // ⚠️ 只在**模块级**记（`locals.is_none()`）—— 函数体里的表达式语句
                //    不该冒到 REPL 上面去（与 Python 侧 `_last_value` 同口径）。
                if self.locals.is_none() {
                    self.last_value = Some(v);
                }
                Ok(Flow::Normal)
            }
            "If" => self.exec_if(n),
            "While" => self.exec_while(n),
            "For" => self.exec_for(n),
            "Loop" => self.exec_loop(n),
            "FuncDef" => self.exec_funcdef(n).map(|_| Flow::Normal),
            "ClassDef" => self.exec_classdef(n).map(|_| Flow::Normal),
            "RecordDef" => self.exec_recorddef(n).map(|_| Flow::Normal),
            "Return" => {
                // `value` 是 JSON `null` 时表示裸 `返回`（前端就是这么编的）
                let v = match n.get("value") {
                    Some(node) if !matches!(node, Json::Null) => self.eval(node)?,
                    _ => Val::None_,
                };
                Ok(Flow::Return(v))
            }
            "Try" => self.exec_try(n),
            "Raise" => self.exec_raise(n),
            "Import" => self.exec_import(n).map(|_| Flow::Normal),
            "Break" => Ok(Flow::Break),
            "Continue" => Ok(Flow::Continue),
            "Pass" => Ok(Flow::Normal),
            other => Err(self.unimpl(other, n)),
        };
        match r {
            Err(mut e) => {
                self.fill_loc(&mut e, n);
                Err(e)
            }
            ok => ok,
        }
    }

    /// 顺序执行一串语句；`跳出` / `继续` **原样往上传**（由最近的循环接住）。
    /// **M231 完整版**：在**新块层**里跑一段语句（`如果` 分支 / `尝试` 各段）。
    ///
    /// 与循环里那三处同一个套路：换 `self.env` → 跑 → 换回来。
    /// 块的「外层已有就改外层 / 没有就本块新建」由 `Scope::set` 负责。
    fn exec_in_block(&mut self, stmts: &[Json]) -> Result<Flow, JishiError> {
        let 轮 = Scope::block_child(self.env.clone());
        let 旧 = std::mem::replace(&mut self.env, 轮);
        let 结果 = self.exec_body(stmts);
        self.env = 旧;
        结果
    }

    fn exec_body(&mut self, stmts: &[Json]) -> Result<Flow, JishiError> {
        for st in stmts {
            match self.exec_stmt(st)? {
                Flow::Normal => {}
                f => return Ok(f),
            }
        }
        Ok(Flow::Normal)
    }

    /// `如果 / 否则如果 / 否则`。
    ///
    /// ⚠️ AST 形状（`jishi/ast_nodes.py` 的 `If`）：`branches` 是
    /// `[[条件, 语句块], …]`（`否则如果` 会**多一条 branch**），最后的 `否则`
    /// 单独放在 `orelse`。
    ///
    /// ⚠️ **块不新开作用域** —— 与前端一致：这些块和外面是同一个作用域
    /// （所以 `如果` 里 `令` 的名字出去还在）。
    fn exec_if(&mut self, n: &Json) -> Result<Flow, JishiError> {
        let branches = n.get("branches").and_then(|v| v.as_array())
            .ok_or_else(|| self.bad("If 没有 branches（AST 不是前端产的？）", n))?;
        for br in branches {
            let pair = br.as_array()
                .ok_or_else(|| self.bad("If.branches 的一项不是 [条件, 块]", n))?;
            if pair.len() != 2 {
                return Err(self.bad("If.branches 的一项不是 [条件, 块]", n));
            }
            if truthy(self.eval(&pair[0])?) {
                let body = pair[1].as_array()
                    .ok_or_else(|| self.bad("If 的块不是语句列表", n))?;
                // 🔴 **M231 完整版**：`如果` 的每一段都是块（条件在外层求值）
                return self.exec_in_block(body);
            }
        }
        if let Some(orelse) = n.get("orelse").and_then(|v| v.as_array()) {
            return self.exec_in_block(orelse);
        }
        Ok(Flow::Normal)
    }

    /// `当 条件：`。
    ///
    /// ⚠️ 字段名是 **`test`** 不是 `cond`（`ast_nodes.While`）。
    fn exec_while(&mut self, n: &Json) -> Result<Flow, JishiError> {
        let test = field(n, "test")?;
        let body = stmts_of(n, "body")?;
        while truthy(self.eval(test)?) {
            // M231：同 `exec_loop`。⚠️ 条件 `test` 仍在**外层**求值，
            // 所以 `令 i = 0` + `当 i < 10：i = i + 1` 照旧能停 ——
            // 块层的 `i = …` 会「改最近那层」（见 `Scope::set`）。
            let 轮 = Scope::block_child(self.env.clone());
            let 旧 = std::mem::replace(&mut self.env, 轮);
            let 结果 = self.exec_body(body);
            self.env = 旧;
            match 结果? {
                Flow::Break => break,
                Flow::Normal | Flow::Continue => {}
                // ⚠️ `返回` 要**穿过循环**往外传 —— 只有函数体能接住它。
                // （写成 `_ => {}` 就会把 `返回` 吞掉，函数白跑一趟还回 `空`。）
                f @ Flow::Return(_) => return Ok(f),
            }
        }
        Ok(Flow::Normal)
    }

    /// `遍历 目标 在 可迭代对象：`。
    fn exec_for(&mut self, n: &Json) -> Result<Flow, JishiError> {
        let iterable = self.eval(field(n, "iter")?)?;
        let target = field(n, "target")?;
        let body = stmts_of(n, "body")?;
        // 走宿主接口的 `make_iter`：容器 / 文本 / 文件走共用的 `make_iterator`
        // （R6.1 修的那个 O(n²) 就在它里面），**自定义对象会先调它的「迭代()」**
        // —— 与字节码 VM 的 `GET_ITER` 同一条路，不能自己另写一套。
        let mut it = self.make_iter(iterable)?;
        while let Some(v) = iter_next(&mut it)? {
            // 🔴 **M231：每轮一个新块层**（D1 晚绑定的治本）。
            //   · 循环变量**强制**落在块层（不走 `Scope::set` —— 免得被外层同名吸走）；
            //   · 块层里 `令 新名字` 也落在块层 ⇒ 每轮一个新格子，
            //     所以每轮造的闭包抓到的是各自那一轮的值。
            let 轮 = Scope::block_child(self.env.clone());
            let 旧 = std::mem::replace(&mut self.env, 轮.clone());
            let 结果 = (|| -> Result<Flow, JishiError> {
                match kind(target) {
                    "Name" => {
                        let id = field(target, "id")?.as_str().unwrap_or("").to_string();
                        // ⚠️ **走 `Scope::set`**（块层语义：外层有就改它，没有才新建）
                        // —— 这样与字节码 VM 的「共享槽位」逐条对齐：外层本来就有
                        // `i` 时，循环后读到的是最后一轮（两边一样）。
                        Scope::set(&轮, &id, v);
                    }
                    // `遍历 a, b 在 …` 那种解包：走共用的 `assign_to`
                    _ => self.assign_to(target, v)?,
                }
                self.exec_body(body)
            })();
            self.env = 旧;
            match 结果? {
                Flow::Break => break,
                Flow::Normal | Flow::Continue => {}
                // ⚠️ `返回` 要**穿过循环**往外传 —— 只有函数体能接住它。
                // （写成 `_ => {}` 就会把 `返回` 吞掉，函数白跑一趟还回 `空`。）
                f @ Flow::Return(_) => return Ok(f),
            }
        }
        Ok(Flow::Normal)
    }

    /// `循环 N：` —— **跑 N 次**（不是「真就一直循环」）。
    /// 次数在**进入循环之前**算好（与树遍历的 `_do_loop` 一致）。
    fn exec_loop(&mut self, n: &Json) -> Result<Flow, JishiError> {
        let times = self.eval(field(n, "times")?)?;
        let count = loop_count(&times)?;
        let body = stmts_of(n, "body")?;
        let mut i: i128 = 0;
        while i < count {
            i += 1;
            // M231：每轮一个新块层（循环体内 `令 新名字` 每轮独立）
            let 轮 = Scope::block_child(self.env.clone());
            let 旧 = std::mem::replace(&mut self.env, 轮);
            let 结果 = self.exec_body(body);
            self.env = 旧;
            match 结果? {
                Flow::Break => break,
                Flow::Normal | Flow::Continue => {}
                // ⚠️ `返回` 要**穿过循环**往外传 —— 只有函数体能接住它。
                // （写成 `_ => {}` 就会把 `返回` 吞掉，函数白跑一趟还回 `空`。）
                f @ Flow::Return(_) => return Ok(f),
            }
        }
        Ok(Flow::Normal)
    }

    /// `函数 名(参数)：…` —— 造一个 `WalkFn` 并绑到名字上。
    fn exec_funcdef(&mut self, n: &Json) -> Result<(), JishiError> {
        let name = field(n, "name")?.as_str().unwrap_or("").to_string();
        let f = self.make_walk_fn(n, &name)?;
        self.assign_name(name, Val::WalkFn(Rc::new(f)));
        Ok(())
    }

    /// `类 名 [继承 基类]：…`
    ///
    /// ⚠️ **类体在一个子作用域里执行**（Python 语义）：`令 派 = 3.14` 成为类变量，
    /// 而方法（`函数 面积(自身)：…`）的**闭包就是这个类作用域** ——
    /// 所以方法体里能直接读到类变量。
    ///
    /// 📌 **不另造一套「类」**：产出的就是宿主那个 `Class`（方法表里放
    /// `Val::WalkFn`）→ `是实例` / `超()` / `get_attr` / `set_attr` 直接可用。
    fn exec_classdef(&mut self, n: &Json) -> Result<(), JishiError> {
        let name = field(n, "name")?.as_str().unwrap_or("").to_string();
        // ---- 先找基类（按名字，运行期求值 —— Python 也是这样）----
        let base_name = n.get("base").and_then(|v| v.as_str()).map(String::from);
        let base = match &base_name {
            Some(bn) => match self.env.borrow().lookup(bn) {
                Some(Val::Class(c)) => Some(c),
                Some(other) => return Err(err("类型错误", format!(
                    "「{bn}」不是类，不能继承（它是「{}」）", type_label(&other)))),
                None => return Err(err_with_hint(T_NAME,
                    format!("找不到名字「{bn}」"),
                    format!("「继承」后面要写一个**已经定义好的类**名"))),
            },
            None => None,
        };
        // ---- 类体：新开作用域跑一遍 ----
        let scope = Scope::child(Rc::clone(&self.env));
        let saved_env = Rc::clone(&self.env);
        let saved_locals = self.locals.take();
        self.env = Rc::clone(&scope);
        self.locals = None;                     // 类体不是函数体
        // ⚠️ 调试器要看到的是**外层作用域**（Python 侧 `_do_classdef` 就在外层
        // env 里逐句跑）—— 见 `debug_env` 的注释。只为「报文与 Python 一致」，
        // 与语言语义无关。
        let saved_debug_env = self.debug_env.take();
        self.debug_env = Some(Rc::clone(&saved_env));
        let mut failed = None;
        for st in stmts_of(n, "body")? {
            if let Err(e) = self.exec_stmt(st) {
                failed = Some(e);
                break;
            }
        }
        self.debug_env = saved_debug_env;
        let body_vars = {
            let mut b = scope.borrow_mut();
            std::mem::take(&mut b.vars)
        };
        self.env = saved_env;
        self.locals = saved_locals;
        if let Some(e) = failed {
            return Err(e);
        }
        // ---- 方法 / 类变量分开 ----
        let mut methods: crate::fasthash::快表<String, Val> = crate::fasthash::快表::default();
        let mut class_vars: crate::fasthash::快表<String, Val> = crate::fasthash::快表::default();
        for (k, v) in body_vars {
            if matches!(v, Val::WalkFn(_)) {
                methods.insert(k, v);
            } else {
                class_vars.insert(k, other_of(v));
            }
        }
        // ---- 继承：方法表合并（子类覆盖基类）、类变量合并 ----
        let (base_obj, base_ids) = match &base {
            Some(b) => {
                let mut merged = b.methods.clone();
                merged.extend(methods);
                methods = merged;
                let mut vars = b.class_vars.borrow().clone();
                vars.extend(class_vars);
                class_vars = vars;
                let mut ids = b.base_ids.clone();
                ids.push(b.id);
                (Some(Rc::new((**b).clone())), ids)
            }
            None => (None, Vec::new()),
        };
        let cls = Class {
            name: name.clone(),
            methods,
            class_vars: Rc::new(RefCell::new(class_vars)),
            base_ids,
            base: base_obj,
            id: next_obj_id(),
            // ⚠️ 树遍历**不做**「简单构造器」快路径（M259 只优化了字节码 VM）。
            // 留 `None` ⇒ 行为与以前完全一样，语义不变（快路径只是省时间，
            // 两条路算出来的对象**同一个形状**）。
            simple_init: None,
        };
        self.assign_name(name, Val::Class(Box::new(cls)));
        Ok(())
    }

    /// `记录 点：`（M320）：在**当前作用域**求值默认值，造记录类型并绑名。
    fn exec_recorddef(&mut self, n: &Json) -> Result<(), JishiError> {
        let name = field(n, "name")?.as_str().unwrap_or("").to_string();
        let raw = n.get("fields").and_then(|v| v.as_array())
            .ok_or_else(|| self.bad("RecordDef 没有 fields", n))?;
        let mut fields: Vec<Rc<str>> = Vec::with_capacity(raw.len());
        let mut defaults: Vec<Val> = Vec::new();
        let mut n_required = 0usize;
        for f in raw {
            let pair = f.as_array()
                .ok_or_else(|| self.bad("RecordDef 的字段不是 [名字, 默认值]", n))?;
            if pair.len() != 2 {
                return Err(self.bad("RecordDef 的字段不是 [名字, 默认值]", n));
            }
            let fname = pair[0].as_str().unwrap_or("");
            fields.push(Rc::from(fname));
            match &pair[1] {
                Json::Null => n_required += 1,
                d => defaults.push(self.eval(d)?),
            }
        }
        let rc = Rc::new(RecordClass::new(
            Rc::from(name.as_str()),
            fields.into(),
            n_required,
            defaults,
        ));
        self.assign_name(name, Val::RecordClass(rc));
        Ok(())
    }

    /// 造实例：先建空对象，再调它的 `初始化`（首参是实例自己）——
    /// 与字节码 VM 的 `make_instance` **同一套语义与同一句报错**。
    fn make_instance(&mut self, c: Class, args: Vec<Val>) -> Result<Val, JishiError> {
        let inst = Rc::new(RefCell::new(Instance {
            id: crate::next_obj_id(),
            class: c.clone(),
            fields: crate::fasthash::快表::default(),
            版本: 0,
        }));
        if c.methods.contains_key("初始化") {
            // 类上取到的是**未绑定**的函数，所以实例要自己塞到第一个实参
            let m = get_attr(Val::Class(Box::new(c.clone())), "初始化", 0, 0)?;
            let mut all = Vec::with_capacity(args.len() + 1);
            all.push(Val::Instance(inst.clone()));
            all.extend(args);
            self.call_value(m, all)?;
        } else if !args.is_empty() {
            return Err(err("类型错误",
                format!("类「{}」没有构造方法", c.name)));
        }
        Ok(Val::Instance(inst))
    }

    /// 绑一个名字到**当前**作用域（`令` / `函数` / `遍历` 的目标都走它）。
    fn assign_name(&mut self, name: String, value: Val) {
        self.env.borrow_mut().vars.insert(name, value);
    }

    /// 从 `FuncDef` / `Lambda` 节点造函数值。
    ///
    /// ⚠️ **默认值在定义处求值**（不是每次调用时求）—— 与 Python 一致：
    /// `函数 f(x=现在())` 里的 `现在()` 只在定义时算一次。
    fn make_walk_fn(&mut self, n: &Json, name: &str) -> Result<WalkFn, JishiError> {
        let params = str_list(n, "params");
        let mut param_kind = int_list(n, "param_kind");
        if param_kind.is_empty() {
            param_kind = vec![0; params.len()];      // 前端不给就全是「普通」
        }
        // 默认值存**紧凑尾部**（只留有默认值的那些）。AST JSON 里 `defaults`
        // 与形参**等长对齐**、`null` 表示「该参数没默认值」；但 `bind_params`
        // 收到的是**值**，而 `空` 就是 `Val::None_` —— 拿它当哨兵会把
        // 「默认值是空」误判成「没有默认值」（2026-10-11 修）。
        let mut defaults: Vec<Val> = Vec::new();
        if let Some(ds) = n.get("defaults").and_then(|v| v.as_array()) {
            for d in ds {
                if !matches!(d, Json::Null) {
                    defaults.push(self.eval(d)?);
                }
            }
        }
        let body = stmts_of(n, "body")?.to_vec();
        let locals = Rc::new(assigned_names(&body));
        Ok(WalkFn {
            id: NEXT_FN_ID.fetch_add(1, Ordering::Relaxed),
            name: name.to_string(),
            def: Rc::new(FnDef { params, param_kind, defaults, body, locals }),
            // 闭包 = **定义处**的作用域（不是调用处的）
            closure: Rc::clone(&self.env),
            self_val: None,             // 具名函数/匿名函数都还没绑实例
        })
    }

    /// 调用一个树遍历函数值。
    ///
    /// `call_site` = 调用点的 **(行, 列)**（`Some` 只对「直接函数调用」；`None` =
    /// 方法调用 / 类实例化 / 内建回调，这些**不进调用栈**，见 `call_stack` 的注释）。
    fn call_walk_fn(&mut self, f: Rc<WalkFn>, args: Vec<Val>,
                    knames: &[String], kwvals: &[Val],
                    call_site: Option<(i64, i64)>) -> Result<Val, JishiError> {
        // 形参绑定走**共用**的那一份（`bind_params`）—— 报错文案与字节码 VM 同源，
        // 不然「函数「f」需要 2 个参数，但传了 3 个」两边各写一遍迟早会漂。
        // 绑定方法：先把实例塞到实参最前面 —— 它落进第一个形参（`自身`），
        // 与字节码侧 `call_frame(self_arg=…)` 完全同一个做法。
        let mut all: Vec<Val> = Vec::with_capacity(args.len() + 1);
        if let Some(s) = &f.self_val {
            all.push(s.clone());
        }
        all.extend(args);
        let def = Rc::clone(&f.def);
        let bound = bind_params(&f.name, &def.params, &def.param_kind,
                                Some(&def.defaults), &all, knames, kwvals)?;
        // 新作用域：父 = **定义处**的作用域（闭包就靠这一句）
        let scope = Scope::child(Rc::clone(&f.closure));
        {
            let mut b = scope.borrow_mut();
            for (i, v) in bound.into_iter().enumerate() {
                if let Some(v) = v {
                    b.vars.insert(def.params[i].clone(), v);
                }
            }
        }
        // 进函数前**压一帧**（只对直接函数调用）—— 出错拍 trace 时它得还在栈上。
        let traced = call_site.is_some();
        if let Some((line, col)) = call_site {
            self.call_stack.push(TraceFrame { func: f.name.clone(), line: Some(line),
                                               col: Some(col) });
        }
        // 换入调用现场（**出错也要换回来**，否则递归里的错会污染外层）
        let saved_env = Rc::clone(&self.env);
        let saved_locals = self.locals.take();
        self.env = Rc::clone(&scope);
        self.locals = Some(Rc::clone(&def.locals));
        // 调试钩子（R7.5）：**只有直接函数调用才 push**（与 `traced` 同一个条件，
        // 也与 Python 侧把 `push_frame` 放在 `isinstance(fn, UserFunction)` 那一支
        // 一致）—— `实例.方法()` 走 `UserFunction.__call__`，那边**不压调试帧**，
        // 所以 `下一步` 的深度判定在方法调用前后不变，两边行为才逐字相同。
        if traced {
            let (line, col) = call_site.unwrap();
            let _ = self.with_debugger(|d, _w| {
                d.push_frame(&f.name, &scope, line, col);
                Ok(())
            });
        }
        let mut out = Val::None_;
        let mut failed = None;
        for st in &def.body {
            match self.exec_stmt(st) {
                Ok(Flow::Return(v)) => {
                    out = v;
                    break;
                }
                Ok(_) => {}                        // Normal / Break / Continue
                Err(mut e) => {
                    // ⚠️ 错误要**穿出这个函数边界**了 → 此刻拍 trace（帧还在栈上）；
                    // 若它是被本函数内的「尝试」接住，`exec_stmt` 根本不会走到这。
                    self.snapshot_trace(&mut e);
                    failed = Some(e);
                    break;
                }
            }
        }
        self.env = saved_env;
        self.locals = saved_locals;
        if traced {
            self.call_stack.pop();
            let _ = self.with_debugger(|d, _w| {
                d.pop_frame();
                Ok(())
            });
        }
        match failed {
            Some(e) => Err(e),
            None => Ok(out),
        }
    }

    /// `目标 = 值`（也管 `+=` / `-=` / `*=` / `/=` / `//=` / `%=` / `**=`）。
    fn exec_assign(&mut self, n: &Json) -> Result<(), JishiError> {
        let op = n.get("op").and_then(|o| o.as_str()).unwrap_or("=");
        let target = field(n, "target")?;
        let value = self.eval(field(n, "value")?)?;
        if op == "=" {
            return self.assign_to(target, value);
        }
        // 复合赋值 `甲 op= 乙` ≡ `甲 = 甲 op 乙`；运算符是去掉末尾那个 `=`
        // （所以 `**=` → `**`、`//=` → `//`）。
        let arith = op.strip_suffix('=').unwrap_or(op);
        let code = binop_code(arith)
            .ok_or_else(|| self.unimpl(&format!("复合赋值「{op}」"), n))?;
        // M318：复合赋值目标**只求值一次**（与 Python 解释器 / Rust VM 同口径）。
        // 以前走 `eval(target)` + `assign_to(target)`，`表[侧()] |= 8` 的下标
        // 会被求值两次（语料 61 撞出的 Walker 差异）。
        match kind(target) {
            "Subscript" => {
                let obj = self.eval(field(target, "obj")?)?;
                let idx_node = field(target, "index")?;
                let idx = if kind(idx_node) == "Slice" {
                    self.eval_slice(idx_node)?
                } else {
                    self.eval(idx_node)?
                };
                let cur = get_item(obj.clone(), idx.clone())?;
                let out = binop(code, cur, value)?;
                set_item(obj, idx, out)
            }
            "Attr" => {
                let obj = self.eval(field(target, "obj")?)?;
                let attr = field(target, "attr")?.as_str().unwrap_or("").to_string();
                let (line, col) = self.at(target);
                let cur = get_attr(obj.clone(), &attr, line.unwrap_or(0), col.unwrap_or(0))?;
                let out = binop(code, cur, value)?;
                set_attr(obj, &attr, out)
            }
            _ => {
                let cur = self.eval(target)?;
                let out = binop(code, cur, value)?;
                self.assign_to(target, out)
            }
        }
    }

    /// 把值赋给一个目标：`名字` / `a, b`（解包）/ `a, *余`。
    fn assign_to(&mut self, target: &Json, value: Val) -> Result<(), JishiError> {
        match kind(target) {
            "Name" => {
                let id = field(target, "id")?.as_str()
                    .ok_or_else(|| self.bad("Name 没有 id", target))?;
                // ⚠️ 写**当前**作用域（模块级 → 模块作用域；函数里 → 那个函数的
                // 局部）—— 「赋值即局部」。链上的外层同名变量**不动**。
                // 📌 M231：块层是例外，走 `Scope::set`（「有就改最近那层」，理由见那里）。
                Scope::set(&self.env, id, value);
                Ok(())
            }
            "TargetList" => {
                let names = target.get("names").and_then(|v| v.as_array())
                    .ok_or_else(|| self.bad("TargetList 没有 names", target))?;
                let star = target.get("star_index").and_then(|v| v.as_i64()).unwrap_or(-1);
                // 走**共用**的解包：星号、长度不符的中文报错都在里面。
                let vals = unpack_values(value, names.len(), star)?;
                for (nm, v) in names.iter().zip(vals.into_iter()) {
                    self.assign_to(nm, v)?;
                }
                Ok(())
            }
            "Attr" => {
                let obj = self.eval(field(target, "obj")?)?;
                let attr = field(target, "attr")?.as_str().unwrap_or("").to_string();
                set_attr(obj, &attr, value)
            }
            "Subscript" => {
                let obj = self.eval(field(target, "obj")?)?;
                let idx_node = field(target, "index")?;
                let idx = if kind(idx_node) == "Slice" {
                    self.eval_slice(idx_node)?
                } else {
                    self.eval(idx_node)?
                };
                // 切片赋值**本来就被支持**（`甲[0:1] = [9]`）—— 走共用的 `set_item`
                // 与字节码 VM 的 `STORE_SUBSCR` 同一条路。
                set_item(obj, idx, value)
            }
            other => Err(self.unimpl(&format!("赋值目标「{other}」"), target)),
        }
    }

    // -- 表达式 ----------------------------------------------------------

    fn eval(&mut self, n: &Json) -> Result<Val, JishiError> {
        let r = match kind(n) {
            "Num" => self.eval_num(n),
            "Str" => Ok(Val::Str(
                field(n, "value")?.as_str().unwrap_or("").to_string().into())),
            "Name" => self.eval_name(n),
            "BinOp" => self.eval_binop(n),
            "Compare" => self.eval_compare(n),
            "BoolOp" => self.eval_boolop(n),
            "UnaryOp" => self.eval_unaryop(n),
            "List" => self.eval_list(n),
            // 列表 / 字典推导式（M165d 补，见 `eval_comprehension` 的注释）
            "Comprehension" => self.eval_comprehension(n),
            "Dict" => self.eval_dict(n),
            "Subscript" => self.eval_subscript(n),
            "Attr" => {
                let obj_n = field(n, "obj")?;
                let obj = self.eval(obj_n)?;
                let attr = field(n, "attr")?.as_str().unwrap_or("");
                let (line, col) = self.at(n);
                // 走**共用**的 `get_attr`（实例字段 → 类变量 → 方法绑定；
                // 模块 / 内置类型的属性方法也在里面）—— 不另写一套查找顺序。
                match get_attr(obj.clone(), attr, line.unwrap_or(0), col.unwrap_or(0)) {
                    Ok(v) => Ok(v),
                    Err(mut e) => {
                        // M334：局部变量遮住同名模块 → 点名提示（与两个 VM 同一句）
                        if obj_n.get("kind").and_then(|v| v.as_str()) == Some("Name") {
                            if let Some(名) = obj_n.get("id").and_then(|v| v.as_str()) {
                                let g = self.globals.borrow().vars.get(名).cloned();
                                if matches!(g, Some(Val::Module(..)))
                                    && !matches!(obj, Val::Module(..))
                                {
                                    let 新 = crate::遮蔽模块提示(
                                        名, attr, &crate::type_label(&obj));
                                    e.hint = Some(match e.hint.take() {
                                        Some(h) if !h.is_empty() => format!("{h}\n{新}"),
                                        _ => 新,
                                    });
                                }
                            }
                        }
                        Err(e)
                    }
                }
            }
            "Lambda" => {
                let f = self.make_walk_fn(n, "匿名函数")?;
                Ok(Val::WalkFn(Rc::new(f)))
            }
            "Call" => self.eval_call(n),
            other => Err(self.unimpl(other, n)),
        };
        match r {
            Err(mut e) => {
                self.fill_loc(&mut e, n);
                Err(e)
            }
            ok => ok,
        }
    }

    /// 数字字面量。
    ///
    /// ⚠️ 这里要认**三种** `value`：`3`（整数）、`3.0`（浮点）、
    /// **`true`/`false`** —— 后者是 `真` / `假`！前端把它们也编成 **`Num`**
    /// （不是单独的 `Bool` 节点，见 `ast_nodes.Num` 与前端关键字表）。
    fn eval_num(&mut self, n: &Json) -> Result<Val, JishiError> {
        let v = field(n, "value")?;
        if let Some(b) = v.as_bool() {
            return Ok(Val::Bool(b));
        }
        if let Some(i) = v.as_i128() {
            return Ok(Val::Int(crate::jint::JInt::new(i)));
        }
        v.as_f64().map(Val::Float)
            .ok_or_else(|| self.bad("Num 的 value 不是数字", n))
    }

    /// 读名字。顺序：**当前作用域链 → 「赋值即局部」判定 → 内建 → 报 E0301**。
    fn eval_name(&mut self, n: &Json) -> Result<Val, JishiError> {
        let id = field(n, "id")?.as_str().unwrap_or("");
        // ⚠️ `空` 在 AST 里是 **`Name`**（不是字面量节点）：前端在**编译期**
        // 把它换成 `none` 常量（`jishi/parser.py` 的 `_parse_atom` 那一支），
        // 所以这里也必须认得它，否则 `打印(空)` 会被当成「找不到名字」。
        if id == "空" {
            return Ok(Val::None_);
        }
        // ⚠️ **「赋值即局部」必须先判**（在沿链找**之前**）：一个名字只要在本函数里
        // 赋过值，它在这个函数里就**只是**局部变量 —— 读它**不许**穿透到外层去找
        // 同名变量（Python 语义；`interpreter.py` 的 `_lookup` / `runtime.unbound_local`）。
        // 放错顺序的症状很隐蔽：`令 甲 = 1` + 函数里先读 `甲` 再赋 `甲 = 2`
        // → 会**静默拿到外层的 1**（不报错、答案是错的）。
        if self.locals.as_ref().is_some_and(|s| s.contains(id)) {
            // 🔴 **M231**：`env` 可能是**块层**（循环体）—— `计 = 计 + 1` 这种
            // 累加要在块层找不到时**继续走到函数层**，不能当场判「赋值之前被用到」。
            // 只走到「非块层」为止：过了函数层还找不到，那才是真的没赋值。
            {
                let mut cur = Some(self.env.clone());
                while let Some(s) = cur {
                    let (值, 是块, 上) = {
                        let b = s.borrow();
                        (b.vars.get(id).cloned(), b.block, b.parent.clone())
                    };
                    if let Some(v) = 值 {
                        return Ok(v);
                    }
                    if !是块 {
                        break;
                    }
                    cur = 上;
                }
            }
            // 还没轮到那次赋值 → 报「赋值之前被用到了」。
            // 树遍历没有字节码的 `local_hints`，所以**自己判断**外层有没有同名
            // 变量，再挑那句更具体的提示（与编译器生成的那句逐字相同）。
            let hint = if self.globals.borrow().has_name(id) {
                unbound_shadow_hint(id)
            } else {
                unbound_hint(id)
            };
            return Err(err_with_hint(T_NAME, unbound_msg(id), hint));
        }
        if let Some(v) = self.env.borrow().lookup(id) {
            return Ok(v.clone());
        }
        // 内建（与字节码 VM 的「先铺内建、用户赋值覆盖」等价：上面已先查过链）
        if let Some(v) = self.builtins.get(id) {
            return Ok(v.clone());
        }
        // 候选名池 = 已定义的名字（模块级）+ **内建名**（与字节码 VM / C VM 同一套口径）。
        // ⚠️ 内建名一定要在池子里：`长渡` 的提示要指向「长度」，而「长度」可能
        // 只作为**被调用的名字**出现过、根本没进模块作用域（R6 主体那次的教训）。
        let mut pool: Vec<String> = self.globals.borrow().vars.keys().cloned().collect();
        pool.extend(self.builtins.keys().cloned());
        let msg = format!("找不到名字「{id}」");
        Err(match name_hint(id, &pool) {
            Some(h) => err_with_hint(T_NAME, msg, h),
            None => err(T_NAME, msg),
        })
    }

    fn eval_binop(&mut self, n: &Json) -> Result<Val, JishiError> {
        let op = field(n, "op")?.as_str().unwrap_or("");
        let code = binop_code(op)
            .ok_or_else(|| self.unimpl(&format!("运算符「{op}」"), n))?;
        let l = self.eval(field(n, "left")?)?;
        let r = self.eval(field(n, "right")?)?;
        // ⚠️ 走**共用的** `binop`（不在本文件里另写一套算术）：
        // 要抓的是「编译器 vs 求值」的差异，不是两份 `+` 谁对。
        binop(code, l, r)
    }

    /// 比较（**支持链式**：`1 < x < 5`）。
    ///
    /// Python 语义：链式比较是「相邻两项都成立」，而且**短路** —— 有一节为假就停，
    /// 后面那一节的**求值根本不发生**（所以 `1 > 2 > 会报错的东西` 不会报错）。
    fn eval_compare(&mut self, n: &Json) -> Result<Val, JishiError> {
        let ops = n.get("ops").and_then(|v| v.as_array())
            .ok_or_else(|| self.bad("Compare 没有 ops", n))?;
        let comps = n.get("comparators").and_then(|v| v.as_array())
            .ok_or_else(|| self.bad("Compare 没有 comparators", n))?;
        let mut left = self.eval(field(n, "left")?)?;
        for (op, c) in ops.iter().zip(comps.iter()) {
            let sym = op.as_str().unwrap_or("");
            let code = cmpop_code(sym)
                .ok_or_else(|| self.unimpl(&format!("比较运算符「{sym}」"), n))?;
            let right = self.eval(c)?;
            // 走**共用**的 `compare`（成员测试 `在`/`是` 也在它里面）。
            let ok = compare(code, left, right.clone())?;
            if !truthy(ok) {
                return Ok(Val::Bool(false));
            }
            left = right;
        }
        Ok(Val::Bool(true))
    }

    /// `与` / `或`。
    ///
    /// ⚠️ **结果一定是真/假**（不是短路值本身）：`1 或 2` 给「真」而不是 `1`。
    /// 这与其他语言不一样，是有意的 —— 见 `interpreter._eval_boolop -> bool`
    /// 与 `core/compiler.rs` 的 `c_boolop`（那句注释就写着「与树遍历一致：
    /// 结果一定是真/假，不是短路值本身」）。短路照旧发生。
    fn eval_boolop(&mut self, n: &Json) -> Result<Val, JishiError> {
        let op = field(n, "op")?.as_str().unwrap_or("");
        if op != "与" && op != "或" {
            return Err(self.unimpl(&format!("连词「{op}」"), n));
        }
        let values = n.get("values").and_then(|v| v.as_array()).map(|v| v.as_slice()).unwrap_or(&[]);
        let mut last = op == "与";
        for v in values {
            last = truthy(self.eval(v)?);
            if op == "与" && !last {
                return Ok(Val::Bool(false));
            }
            if op == "或" && last {
                return Ok(Val::Bool(true));
            }
        }
        Ok(Val::Bool(last))
    }

    /// `-甲` / `非甲`。
    fn eval_unaryop(&mut self, n: &Json) -> Result<Val, JishiError> {
        let op = field(n, "op")?.as_str().unwrap_or("");
        let v = self.eval(field(n, "operand")?)?;
        match op {
            // 与字节码 VM 的 UNARY_OP 同源（`symbol_to_unop`：`-`→0、`非`→1）。
            "-" => unary_neg(v),
            "非" => Ok(Val::Bool(!truthy(v))),
            other => Err(self.unimpl(&format!("一元运算符「{other}」"), n)),
        }
    }

    /// 切片字面量 `[起点:终点:步长]`（三个分量都可能缺省）。
    ///
    /// ⚠️ 与字节码的 `BUILD_SLICE` **同一口径**：缺省是 `None`（不是 0）——
    /// 负步长下「缺省」与「显式给 0」含义完全不同。
    /// 步长为 0 的那句报错也照抄（`值错误`：切片的步长不能为 0）。
    fn eval_slice(&mut self, n: &Json) -> Result<Val, JishiError> {
        let mut parts: [Option<i128>; 3] = [None, None, None];
        for (i, key) in ["start", "stop", "step"].iter().enumerate() {
            if let Some(node) = n.get(key) {
                if !matches!(node, Json::Null) {
                    let v = self.eval(node)?;
                    parts[i] = Some(as_int(&v)?);
                }
            }
        }
        let [start, stop, step] = parts;
        if step == Some(0) {
            return Err(err("值错误", "切片的步长不能为 0"));
        }
        Ok(Val::Slice(Rc::new(SliceVal { start, stop, step })))
    }

    /// 列表字面量 `[甲, 乙]`。
    /// 列表 / 字典推导式（M165d 补）。
    ///
    /// 语义照字节码 VM 的那条编译路径（`python/compiler.py::_c_comprehension`）：
    /// 建空容器 → 遍历 → 绑定循环变量 → 可选条件 → 追加。
    /// **走 `make_iter` / `assign_to`**（不另写一套），所以容器、文本、
    /// 自定义对象的迭代语义与 `遍历` 语句完全一致。
    ///
    /// ⚠️ **为什么拖到 M165d 才补**：`check_walk` 的硬指标是「还不支持 0」，
    /// 而唯一用到推导式的语料（`examples/projects/排序跑分/排序.jsh`）在
    /// `时间.计时` 那一步就失败了 —— 那个函数 Node / Rust 两家都没有。
    /// M165d 补上计时器之后它才第一次跑通，于是这里立刻报「还没实现「Comprehension」」。
    /// 这正是「缺口被另一个缺口盖住」的活例子。
    fn eval_comprehension(&mut self, n: &Json) -> Result<Val, JishiError> {
        let kind = field(n, "kind")?.as_str().unwrap_or("list");
        let iterable = self.eval(field(n, "iter")?)?;
        let target = field(n, "target")?;
        // `如果` 是可选的：前端给 `null`（不是缺字段）
        let condition = n.get("condition").filter(|c| !matches!(c, Json::Null));
        let mut it = self.make_iter(iterable)?;

        if kind == "dict" {
            let mut 出: Vec<(Val, Val)> = Vec::new();
            while let Some(v) = iter_next(&mut it)? {
                self.assign_to(target, v)?;
                if let Some(c) = condition {
                    if !truthy(self.eval(c)?) {
                        continue;
                    }
                }
                let k = self.eval(field(n, "key")?)?;
                let 值 = self.eval(field(n, "value")?)?;
                出.push((k, 值));
            }
            return Ok(dict_new(出));
        }

        let mut 出: Vec<Val> = Vec::new();
        while let Some(v) = iter_next(&mut it)? {
            self.assign_to(target, v)?;
            if let Some(c) = condition {
                if !truthy(self.eval(c)?) {
                    continue;
                }
            }
            出.push(self.eval(field(n, "elt")?)?);
        }
        Ok(list_new(出))
    }

    fn eval_list(&mut self, n: &Json) -> Result<Val, JishiError> {
        let els = n.get("elements").and_then(|v| v.as_array()).map(|v| v.as_slice()).unwrap_or(&[]);
        let mut out = Vec::with_capacity(els.len());
        for e in els {
            out.push(self.eval(e)?);
        }
        Ok(list_new(out))
    }

    /// 字典字面量 `{键: 值}`。
    fn eval_dict(&mut self, n: &Json) -> Result<Val, JishiError> {
        let keys = n.get("keys").and_then(|v| v.as_array()).map(|v| v.as_slice()).unwrap_or(&[]);
        let vals = n.get("values").and_then(|v| v.as_array()).map(|v| v.as_slice()).unwrap_or(&[]);
        let mut pairs = Vec::with_capacity(keys.len());
        for (k, v) in keys.iter().zip(vals.iter()) {
            pairs.push((self.eval(k)?, self.eval(v)?));
        }
        Ok(dict_new(pairs))
    }

    /// 取下标 `甲[0]`。**切片要等「容器」那一步**（`Slice` 是另一个节点）。
    fn eval_subscript(&mut self, n: &Json) -> Result<Val, JishiError> {
        let obj = self.eval(field(n, "obj")?)?;
        let idx_node = field(n, "index")?;
        let idx = if kind(idx_node) == "Slice" {
            self.eval_slice(idx_node)?
        } else {
            self.eval(idx_node)?
        };
        // 走**共用**的 `get_item`（负索引折算、切片折算、键错误、文本按码点…都在里面）。
        get_item(obj, idx)
    }

    fn eval_call(&mut self, n: &Json) -> Result<Val, JishiError> {
        let func = field(n, "func")?;
        // 调用目标**先把表达式求出来**（`f(1)(2)`、`令 g = f; g()` 都靠这一句）。
        // `数.开方` 那种属性调用会在 `eval` 里报「还没实现「Attr」」——
        // 报错点仍然落在 `Attr` 上，与以前一样好定位。
        let callee = self.eval(func)?;
        let mut args = Vec::new();
        if let Some(list) = n.get("args").and_then(|a| a.as_array()) {
            for a in list {
                args.push(self.eval(a)?);
            }
        }
        // 关键字实参：`keywords` 是 `[[名字, 值表达式], …]`（`ast_nodes.Call`）。
        let (mut knames, mut kwvals) = (Vec::new(), Vec::new());
        if let Some(kws) = n.get("keywords").and_then(|k| k.as_array()) {
            for kw in kws {
                let pair = kw.as_array()
                    .ok_or_else(|| self.bad("keywords 的一项不是 [名字, 值]", n))?;
                if pair.len() != 2 {
                    return Err(self.bad("keywords 的一项不是 [名字, 值]", n));
                }
                knames.push(pair[0].as_str().unwrap_or("").to_string());
                kwvals.push(self.eval(&pair[1])?);
            }
        }
        match callee {
            // 用户函数：形参绑定与报错都走共用的 `bind_params`。
            // ⚠️ **调用点行号**（Call 节点的 line）只对**未绑定**的函数进调用栈：
            // `对.算()` 那种（`self_val` 有值）在 Python 侧走 `UserFunction.__call__`，
            // **不进 `_call_stack`**（trace 里没有方法帧）—— 这里传 `None` 对齐。
            Val::WalkFn(f) => {
                // ⚠️ **调用点 (行, 列)** 只对**未绑定**的函数进调用栈：
                // `对.算()` 那种（`self_val` 有值）在 Python 侧走
                // `UserFunction.__call__`，**不进 `_call_stack`**（trace 里没有
                // 方法帧）—— 这里传 `None` 对齐。列也一起带上：Python 的
                // `Frame(name, line, col)` 三个字段都在，`--json-errors` 的
                // `trace` 要原样给出去（R7.5 顺手补齐，以前这里恒为 `null`）。
                let call_site = if f.self_val.is_none() {
                    match (n.get("line").and_then(|v| v.as_i64()),
                           n.get("col").and_then(|v| v.as_i64())) {
                        (Some(l), Some(c)) => Some((l, c)),
                        (Some(l), None) => Some((l, 1)),
                        _ => None,
                    }
                } else {
                    None
                };
                self.call_walk_fn(f, args, &knames, &kwvals, call_site)
            }
            // 调用一个**类** = 造实例（`新建 甲(…)`）—— 与字节码 VM 的
            // `make_instance` 同语义：先建空对象，再调它的 `初始化`（首参是自身）。
            Val::Class(c) => self.make_instance(*c, args),
            // M320：调用记录类型 = 构造记录值（位置参数 + 命名参数）
            Val::RecordClass(rc) => {
                let (line, col) = self.at(n);
                crate::make_record(&rc, &args, &knames, &kwvals,
                                   line.unwrap_or(0), col.unwrap_or(0))
            }
            // M368：调用枚举变体构造器 = 造变体值
            Val::VariantCtor(ctor) => {
                let (line, col) = self.at(n);
                crate::make_variant(&ctor, &args, &knames, &kwvals,
                                    line.unwrap_or(0), col.unwrap_or(0))
            }
            // 内建：走**共用**的那一张表（`new_builtins`）—— 「内建调用接上」这一步的
            // 全部意义就在这里：`长度` / `范围` / `最大` / `打印` … 都只有一份实现，
            // 字节码 VM 与树遍历执行器**不能**各写一套。
            Val::Builtin(bd) => {
                // 命名参数映射回位置参数（M51/M368）—— 与字节码 VM 同一份
                // `map_kwargs`（标准库 `json.转文本(x, 缩进=2)` 这类靠它）；
                // 映射不了的照样明确报错。
                if !knames.is_empty() {
                    let mapped = crate::map_kwargs(&bd.name, &args, &knames, &kwvals)?;
                    return (bd.f)(&mapped, self);
                }
                (bd.f)(&args, self)
            }
            // 内建类型的方法（列表 / 文本 / 字典 / 集合 / 文件 / 精确小数）：
            // **走共用的那张方法表**（`call_builtin_method` 是自由函数）——
            // 与字节码 VM 逐字同一套语义，不另写一份。
            Val::BoundMethod(bm) => {
                let BoundMethod::Builtin { name, receiver, line, col } = (*bm).clone();
                // M320：记录的「改」收命名参数 ⇒ 直接走共用的 record_update
                if name == "改" {
                    if let Val::Variant(rv) = receiver.as_ref() {
                        let out = crate::variant_update(rv, &args, &knames, &kwvals, 0, 0);
                        return match out {
                            Ok(v) => Ok(v),
                            Err(mut e) => {
                                if e.line.is_none() && line > 0 {
                                    e.line = Some(line);
                                    e.col = Some(col);
                                }
                                Err(e)
                            }
                        };
                    }
                    if let Val::Record(r) = receiver.as_ref() {
                        let out = crate::record_update(r, &args, &knames, &kwvals, 0, 0);
                        return match out {
                            Ok(v) => Ok(v),
                            Err(mut e) => {
                                if e.line.is_none() && line > 0 {
                                    e.line = Some(line);
                                    e.col = Some(col);
                                }
                                Err(e)
                            }
                        };
                    }
                }
                match call_builtin_method(self, &name, *receiver, &args) {
                    Ok(v) => Ok(v),
                    Err(mut e) => {
                        // ⚠️ 方法内部报错：位置用「取属性」那处（`a.追加` 的 `a`），
                        // 与字节码 VM 的 `call_bound` 同口径（`bm_pos`）。不用 Call
                        // 节点的位置（那是 `追加()` 的 `追加`，差好几列）。
                        if e.line.is_none() && line > 0 {
                            e.line = Some(line);
                            e.col = Some(col);
                        }
                        Err(e)
                    }
                }
            }
            // 树遍历造不出字节码侧的用户方法值（它用 `Val::WalkFn`）——
            // 而 `Val::UserMethod` 里那个 `Func` 是字节码的函数，树遍历跑不了。
            Val::UserMethod { func, .. } => Err(err("运行期错误", format!(
                "树遍历参考执行器拿到了字节码的方法值「{}」（内部错误）", func.name))),
            // 调用一个**异常类型** = 抛出一个带消息的异常。
            // `抛出 值错误("x")` 走的就是这一句：`值错误` 求值成 `Val::ExcType`，
            // 加括号调用 = 造异常。与字节码 VM 的同一分支逐字同源。
            Val::ExcType(t) => {
                reject_kwargs("异常类型", &knames)?;
                let msg = args.first().map(display).unwrap_or_default();
                // ⚠️ **构造**异常对象，不是立刻抛（R7.4 修；与字节码 VM 同一分支
                // 逐字同源 —— 详见 `lib.rs` 那段注释）。
                Ok(Val::Exc(Rc::new(ExcValue {
                    type_name: t.to_string(),
                    message: msg,
                    code: crate::error_code(&t).map(|s| s.to_string()),
                    line: None,
                    col: None,
                    cause: None,
                    filename: self.filename.clone(),
                    hint: None,
                    trace: Vec::new(),
                    fix: None,
                })))
            }
            // 类型名与提示都照 Python 的 `runtime.call_value`（E2006）——
            // 以前这里报的是「还没实现」，可「不能调用一个整数」根本不是
            // 「没实现」，是**确定的语义**（拿它当没实现会掩盖真问题）。
            other => Err(err_with_hint(
                T_NOT_CALLABLE,
                format!("「{}」不能调用", display(&other)),
                "只有函数或带括号的对象才能调用".to_string())),
        }
    }

    /// `尝试 / 捕获 / 最终`。
    ///
    /// ⚠️ 三处口径都是照 Python 侧 `Interpreter._do_try` 定的（两个 VM 也一致）：
    ///
    /// 1. **控制信号（`返回` / `中断` / `继续`）不被捕获** —— 它们不是错误。
    ///    但「最终」**一定要跑**，跑完再把信号原样往外传。
    /// 2. **捕获体在「当前作用域」跑**（不新开子作用域）—— 这条是 R5.1 定的：
    ///    早先树遍历给「捕获 为 名字」单独建了个子作用域，于是**捕获体里的赋值
    ///    出了捕获体就没了**（全语言只有那一处那样）。所以 `捕获 为 e` 就是
    ///    「在当前作用域里赋一次值」，捕获体也在当前作用域跑。
    /// 3. **「最终」里跳出去会覆盖外层信号**（`最终: 返回 2` 压过 `尝试: 返回 1`）
    ///    —— 这就是 `run_finally` 返回 `Option<Flow>` 的原因。
    ///
    /// 另外：`捕获` 的条件求值出错、或没有处理器接住，**都以那个错为准**
    /// （「最终」照跑；若「最终」自己也出错，则由它覆盖）。
    fn exec_try(&mut self, n: &Json) -> Result<Flow, JishiError> {
        let body = stmts_of(n, "body")?;
        let handlers = n.get("handlers").and_then(|v| v.as_array())
            .map(|v| v.as_slice()).unwrap_or(&[]);
        let finalbody = n.get("finalbody").and_then(|v| v.as_array())
            .map(|v| v.as_slice());

        // 🔴 **M231 完整版**：`尝试` 体 / `捕获` 体 / `最终` 体各是一个块
        match self.exec_in_block(body) {
            Ok(flow) => {
                // 「最终」里跳出去 → **覆盖**原本的信号
                match self.run_finally(finalbody)? {
                    Some(f) => Ok(f),
                    None => Ok(flow),
                }
            }
            Err(mut e) => {
                // 🔴 **「调试退出」不让「捕获」接住，但「最终」照跑**（R7.5）——
                // 与 Python 的 `_do_try` 里那句
                // `except (RunBreak, RunContinue, _ReturnSignal, DebugQuit)`
                // 逐条对应。用户按「退出」是想要立刻结束；一句 `捕获：` 就能吞掉
                // 它的话，用户只会觉得调试器失灵。
                if e.is_debug_quit() {
                    return match self.run_finally(finalbody)? {
                        Some(f) => Ok(f),
                        None => Err(e),
                    };
                }
                // 被捕获的异常是一个**带内容的对象**（与 `dispatch_exception`
                // 压栈的同一个形状）—— `e.类型` / `e.消息` 因此可读。
                let exc = ExcValue::from_error(&e, &self.filename);
                for h in handlers {
                    let ty = h.get("type").filter(|t| !matches!(t, Json::Null));
                    let matched = match ty {
                        // 裸 `捕获：` —— 全接
                        None => true,
                        Some(t) => {
                            // ⚠️ 条件在**当前作用域**求值（与 Python 的
                            // `_handler_catches` 一致）；它自己出错就直接往外抛
                            // （此时「最终」不跑 —— Python 也是这样）。
                            let cond = self.eval(t)?;
                            // 条件不是异常类型也直接往外抛（M56-5 收口）：位置
                            // 落在**`捕获` 那一行**（Python 用 `h.line`/`h.col`）。
                            match exception_matches(&exc, &cond) {
                                Ok(m) => m,
                                Err(mut e) => {
                                    self.fill_loc(&mut e, h);
                                    return Err(e);
                                }
                            }
                        }
                    };
                    if !matched {
                        continue;
                    }
                    // ⚠️ **补拍 trace**（对齐 `_do_try` 的 R5.1）：错误在**本函数内
                    // 被「尝试」接住、不会穿出函数边界，所以 `call_walk_fn` 拍不到
                    // —— 这里补上（此刻调用栈还完整）。
                    self.snapshot_trace(&mut e);
                    // 🔴 **M231 完整版**：捕获名是**这个捕获块**里的一次赋值
                    //     （块外读它要报错）。所以先进块层，再插名字。
                    let 捕块 = Scope::block_child(self.env.clone());
                    if let Some(name) = h.get("name").and_then(|v| v.as_str()) {
                        if !name.is_empty() {
                            捕块.borrow_mut()
                                .vars.insert(name.to_string(), exc.clone());
                        }
                    }
                    let 旧env = std::mem::replace(&mut self.env, 捕块);
                    // M148：捕获体 + 最终块都在「正在处理它」的范围里 ——
                    // 与 Python `_do_try` 的 `self._handling.append(err)` 同一位置，
                    // 也与字节码那边「捕获区右边界取 after」同一口径。
                    self.handling.push(exc.clone());
                    let r = self.run_handler_body(h, finalbody);
                    self.handling.pop();
                    self.env = 旧env;
                    return r;
                }
                // 没有处理器接住：跑「最终」后继续往上抛（原错误原样带走）。
                // 「最终」块也在「正在处理它」的范围内（同 Python `_do_try`）。
                self.handling.push(exc.clone());
                let finr = self.run_finally(finalbody);
                self.handling.pop();
                match finr? {
                    Some(f) => Ok(f),
                    None => Err(e),
                }
            }
        }
    }

    /// 跑一个捕获体，然后跑「最终」块（M148 抽出来，好把 `handling`
    /// 的压/弹写成一对）。口径与 Python `_do_try` 一致：
    ///
    /// - 捕获体**自己出错** → 直接往外抛，「最终」**不跑**（既有口径，
    ///   四个字节码宿主也一样；照抄它，不照 Python 语言本身）；
    /// - 捕获体正常结束或**跳出去**（`返回`/`中断`/`继续`）→ 「最终」要跑，
    ///   它自己跳出去时**以它为准**（覆盖捕获体的信号）。
    fn run_handler_body(&mut self, h: &Json, fin: Option<&[Json]>)
        -> Result<Flow, JishiError>
    {
        let hbody = stmts_of(h, "body")?;
        match self.exec_in_block(hbody) {
            Err(he) => Err(he),
            Ok(flow) => match self.run_finally(fin)? {
                Some(f) => Ok(f),
                None => Ok(flow),
            },
        }
    }

    /// 跑「最终」块。
    ///
    /// 返回 `Some(flow)` = 这个块**自己跳出去了**（`返回` / `中断` / `继续`）——
    /// 那会**覆盖**外层正在传播的信号（Python 的 finally 就是这么定的）。
    fn run_finally(&mut self, fin: Option<&[Json]>) -> Result<Option<Flow>, JishiError> {
        let Some(stmts) = fin else { return Ok(None) };
        match self.exec_in_block(stmts)? {
            Flow::Normal => Ok(None),
            f => Ok(Some(f)),
        }
    }

    /// `抛出 值`。
    ///
    /// 包装规则走**共用**的 `make_exception`，与字节码 VM 逐字同源：
    /// 异常类型 → 无消息的异常；捕获到的异常对象 → **保住消息**重抛；其余值 →
    /// 包成「异常」。
    fn exec_raise(&mut self, n: &Json) -> Result<Flow, JishiError> {
        let v = match n.get("value") {
            Some(node) if !matches!(node, Json::Null) => self.eval(node)?,
            // M220：裸 `抛出` = **重抛当前正在处理的异常**（类型/消息/起因链都保住），
            // 与 Python `Interpreter._do_raise` / 字节码 VM 的 `THROW a=1` 逐字同源。
            // 捕获之外裸抛 ⇒ 运行期错误，文案与另外三个执行器**逐字一致**。
            _ => {
                let Some(处理中) = self.handling.last().cloned() else {
                    return Err(err(
                        "运行期错误",
                        "没有正在处理的异常可以重抛 —— 裸「抛出」只能写在「捕获」或「最终」里；\
                         要抛新错误写 抛出 值错误(\"说明\")",
                    ));
                };
                return Err(make_exception(处理中, None));
            }
        };
        // M148：正在处理某个异常时又抛 → 挂成它的「起因」
        let cause = self.handling.last().cloned();
        Err(make_exception(v, cause.as_ref()))
    }

    /// `导入 模块 [从 python/本地包] [为 别名]`。
    ///
    /// ⚠️ **两条边界，成因不同，别混为一谈**（M145 把它们分开了）：
    ///
    /// 1. `从 python` —— 单二进制里**没有 Python**，这是**语言形态**上的边界，
    ///    永久如此；报的那句话是给用户看的正确信息，登记在
    ///    `tools/check_engines.py` 的 `HOST_KNOWN_GAPS` 里。
    /// 2. `从 本地包` —— **字节码 VM 通道已经支持了**（M145，
    ///    见 `crate::localpkg`）；这里没跟上，是**树遍历通道**（调试器 DAP /
    ///    FFI 的 `--walk`）自己的欠账：它跑的是 AST JSON，而包里的 `.jsh`
    ///    只有源码，要先把前端的 `J` 树转成这套 AST JSON 才能跑。
    ///    ⇒ 这**不是**「语言不支持」，是这条通道没做，所以提示要给出可走的路。
    ///    登记在 `tools/check_engines.py` 的 `HOST_KNOWN_GAPS`（会过期报红）。
    fn exec_import(&mut self, n: &Json) -> Result<(), JishiError> {
        let name = field(n, "name")?.as_str().unwrap_or("").to_string();
        let from_python = n.get("from_python").and_then(|v| v.as_bool()).unwrap_or(false);
        let from_local = n.get("from_local").and_then(|v| v.as_bool()).unwrap_or(false);
        if from_python {
            return Err(err("运行期错误",
                format!("Rust 引擎不支持「从 python」导入「{name}」")));
        }
        if from_local {
            // M145：本地包在**编译期**就展开成函数调用了（见
            // `jishi_frontend::localpkg`），正常情况下走不到这里。能到这儿只有
            // 一种情况：这条通道吃的是**现成的 AST JSON**（`jishi-rs --walk` /
            // 调试器），那份 AST 没经过编译器 ⇒ 没有展开过。
            // ⇒ 这不是「语言不支持」，是这条通道缺一环，提示要给出可走的路。
            return Err(err_with_hint("运行期错误",
                format!("Rust 树遍历通道暂不支持「从 本地包」导入「{name}」"),
                "用 `jishi-rs 文件.jsh` 跑 —— 那条会走编译器，本地包在编译期                 就展开好了；这条通道吃的是现成 AST，没经过编译器".to_string()));
        }
        // M335：同一次执行里 `导入 X` 返回同一份宿主模块实例
        let modv = if let Some(旧) = self.宿主缓存取(&name) {
            旧
        } else {
            let 新 = stdlib_module(&name)?;
            self.宿主缓存存(name.clone(), 新.clone());
            新
        };
        // 有别名就绑别名，否则绑模块名（与编译器 `c_import` 的 `store_name` 同一口径）。
        let 别名 = n.get("alias").and_then(|v| v.as_str())
            .filter(|s| !s.is_empty()).map(|s| s.to_string());
        // 🔴 **树遍历这条路径也要提示**（2026-10-26，`check_walk` 抓到的）：
        //    「模块名遮蔽内建」是**宿主级**的提醒，不是字节码 VM 独有的。
        //    只给 VM 加，`--walk` 与 `--load-bytecode` 就会一个有一个没有
        //    —— 而这两条正是 `tools/check_walk.py` 逐字节比的对象。
        if 别名.is_none() {
            crate::提示遮蔽内建(&name);
        }
        let bind = 别名.unwrap_or(name);
        self.env.borrow_mut().vars.insert(bind, modv);
        Ok(())
    }

    /// 自定义对象的「文本()」（`format_value_with` 的钩子）。
    /// 返回 `Ok(None)` = 没有「文本」方法，按 `display` 显示。
    /// 与字节码 VM 的 `text_hook` **同一套语义与同一句报错**。
    fn instance_text(&mut self, v: &Val) -> Result<Option<String>, JishiError> {
        let inst = match v {
            Val::Instance(inst) => inst,
            _ => return Ok(None),
        };
        if !inst.borrow().class.methods.contains_key("文本") {
            return Ok(None);
        }
        let m = get_attr(v.clone(), "文本", 0, 0)?;
        match self.call_value(m, Vec::new())? {
            Val::Str(s) => Ok(Some(s.to_string())),
            other => {
                let cls = inst.borrow().class.name.clone();
                Err(err("类型错误", format!(
                    "类「{cls}」的「文本」方法返回了「{}」，要返回文本",
                    type_label(&other))))
            }
        }
    }

    // -- 报错小工具（位置从节点上取，与其它执行器同源） ----------------------

    fn at(&self, n: &Json) -> (Option<i64>, Option<i64>) {
        (n.get("line").and_then(|v| v.as_i64()),
         n.get("col").and_then(|v| v.as_i64()))
    }

    /// 明确报「还没实现」—— **绝不静默给错值**（本项目最恨「不报错的错答案」）。
    fn unimpl(&self, what: &str, n: &Json) -> JishiError {
        let (line, col) = self.at(n);
        let mut e = err("运行期错误",
            format!("树遍历参考执行器还没实现「{what}」"));
        e.line = line;
        e.col = col;
        e
    }

    fn bad(&self, msg: &str, n: &Json) -> JishiError {
        let (line, col) = self.at(n);
        let mut e = err("运行期错误", msg.to_string());
        e.line = line;
        e.col = col;
        e
    }
}

/// 树遍历执行器在这套接口上的实现。
///
/// ⚠️ **诚实报错、不静默给错值**：需要「用户函数 / 类」的能力
/// （回调用户函数、自定义对象的「文本()」）现在还没实现那两种节点，
/// 所以直接报「还没实现」；**其余类型走的是与 VM 共用的那份实现**
/// （`format_value_with` / `make_iterator`），不会漂。
impl BuiltinHost for Walker {
    fn format_value(&mut self, v: &Val, top: bool) -> Result<String, JishiError> {
        // 容器递归与 VM 共用；只有「自定义对象怎么算文本」由宿主给钩子。
        format_value_with(v, top, &mut |obj| self.instance_text(obj))
    }
    fn lookup_method(&mut self, obj: &Val, name: &str) -> Option<Val> {
        // 与字节码 VM 的 `lookup_method` 同语义：实例上有这个方法就绑上返回；
        // 其余类型只认「退出 / 关闭」（文件那类），别的名字一律 None。
        match obj {
            Val::Instance(i) => {
                if i.borrow().class.methods.contains_key(name) {
                    get_attr(obj.clone(), name, 0, 0).ok()
                } else {
                    None
                }
            }
            _ => match name {
                "退出" | "关闭" => match get_attr(obj.clone(), name, 0, 0) {
                    Ok(v @ Val::BoundMethod(_)) | Ok(v @ Val::WalkFn(_)) => Some(v),
                    _ => None,
                },
                _ => None,
            },
        }
    }
    fn make_iter(&mut self, obj: Val) -> Result<Val, JishiError> {
        // 自定义对象定义了「迭代()」就调它（与字节码 VM 的 `make_iter` 同语义）。
        if let Val::Instance(_) = &obj {
            let has = matches!(&obj, Val::Instance(i)
                               if i.borrow().class.methods.contains_key("迭代"));
            if has {
                let got = get_attr(obj.clone(), "迭代", 0, 0)?;
                let out = self.call_value(got, Vec::new())?;
                // 返回自身会无限循环 —— Python 侧也拦（与 VM 同一句文案）
                if let (Val::Instance(a), Val::Instance(b)) = (&out, &obj) {
                    if Rc::ptr_eq(a, b) {
                        return Err(err("运行期错误",
                            "「迭代()」返回了对象自身，这样遍历会无限循环"));
                    }
                }
                return make_iterator(out);
            }
        }
        make_iterator(obj)
    }
    fn call_value(&mut self, callee: Val, args: Vec<Val>) -> Result<Val, JishiError> {
        // 内建现在能**回调用户函数**了（`映射` / `过滤` / `排序按` / `归约` …）——
        // 这正是 ③ 落地后长出来的能力。
        match callee {
            Val::WalkFn(f) => self.call_walk_fn(f, args, &[], &[], None),
            Val::Class(c) => self.make_instance(*c, args),
            Val::RecordClass(rc) => crate::make_record(&rc, &args, &[], &[], 0, 0),
            Val::VariantCtor(ctor) => crate::make_variant(&ctor, &args, &[], &[], 0, 0),
            Val::BoundMethod(bm) => {
                let BoundMethod::Builtin { name, receiver, line, col } = (*bm).clone();
                match call_builtin_method(self, &name, *receiver, &args) {
                    Ok(v) => Ok(v),
                    Err(mut e) => {
                        if e.line.is_none() && line > 0 {
                            e.line = Some(line);
                            e.col = Some(col);
                        }
                        Err(e)
                    }
                }
            }
            Val::UserMethod { func, .. } => Err(err("运行期错误", format!(
                "树遍历参考执行器拿到了字节码的方法值「{}」（内部错误）", func.name))),
            Val::Builtin(b) => (b.f)(&args, self),
            other => Err(err("类型错误",
                format!("「{}」不能当函数调用", display(&other)))),
        }
    }
    fn write_output(&mut self, s: &str) {
        self.output.push_str(s);
        // 调试器（R7.5）：DAP 把每一次 `write` 变成一条 `output` 事件 —— 粒度
        // 必须与 Python 侧一致（那边 `_StreamOut.write` 就是这么干的）。
        if let Some(sink) = self.output_sink.as_mut() {
            sink(s, false);
        } else if self.stream_output {
            // M150：**没有 sink 才直写**。DAP 的 stdout 是协议通道，
            // 多写一个字节就把报文冲坏了。
            crate::write_stream_stdout(s);
        }
    }
    fn filename(&self) -> &str {
        &self.filename
    }

    /// M240 / W7：树遍历的函数值是 `Val::WalkFn`（AST 那套），形参在 `FnDef` 上。
    fn 函数形参数(&self, v: &Val) -> Option<usize> {
        match v {
            Val::WalkFn(f) => Some(f.形参数()),
            // `Func`（字节码那套）不会出现在树遍历里，同样对称为妙
            Val::Func(_) => None,
            _ => None,
        }
    }
    fn 基石库缓存取(&self, 名: &str) -> Option<Val> {
        self.基石库模块缓存.get(名).cloned()
    }
    fn 基石库缓存存(&mut self, 名: String, v: Val) {
        self.基石库模块缓存.insert(名, v);
    }
    fn 宿主缓存取(&self, 名: &str) -> Option<Val> {
        self.宿主模块缓存.get(名).cloned()
    }
    fn 宿主缓存存(&mut self, 名: String, v: Val) {
        self.宿主模块缓存.insert(名, v);
    }
    fn 有同名本地包(&self, 名: &str) -> bool {
        let 目录 = jishi_frontend::localpkg::脚本目录(&self.filename);
        crate::有同名本地包(名, 目录.as_deref())
    }

    /// M237：`包.加载` 在**树遍历**上还不支持。
    ///
    /// 树遍历本来是最容易做的（直接 `exec` 生成的 AST、共用 globals）——
    /// 这一步留到下一段，与 C VM 一起做。先把它**说清楚**：
    /// 让用户看到「这个执行器不支持」，而不是「找不到这个函数」。
    /// M239（G1）：树遍历也支持 `包.加载` —— 与字节码 VM **同一套 `shell_defs`**。
    ///
    /// 这里比 VM 那边简单得多：树遍历本来就是「执行 AST」，所以拿到外壳函数节点
    /// 直接 `exec_stmt` 就把函数定义进 `globals` 了，不存在「追加模块」的事。
    /// 两条通路共用同一份 `shell_defs`（找包、读包.json、多文件排序、依赖链、
    /// `$造模块` 注入），所以**不会漂**。
    fn 加载本地包(&mut self, 名字: &str, _门面名: &str) -> Result<Val, JishiError> {
        let 转 = |e: jishi_frontend::localpkg::PkgErr| JishiError {
            type_name: "运行期错误".to_string(),
            code: e.code.map(|c| c.to_string()),
            message: e.message,
            hint: e.hint,
            line: Some(e.line),
            col: Some(e.col),
            underline: e.underline.map(|(a, b)| (a as i64, b as i64)),
            fix: e.fix,
            trace: Vec::new(),
            file: e.file,
            cause: None,
        };

        // 同名只建一次（与 `包.py` 的缓存同口径）
        if let Some(已建) = self.包缓存.get(名字) {
            return Ok(已建.clone());
        }

        let mut stack: Vec<String> = Vec::new();
        // M335：按「脚本所在目录及向上」找包（原来传 None ⇒ 只看 cwd）
        let 脚本所在 = jishi_frontend::localpkg::脚本目录(&self.filename);
        let defs = jishi_frontend::localpkg::shell_defs(
            名字, 1, 1, &mut stack, 脚本所在.as_deref()).map_err(转)?;
        let 本包 = defs.last().map(|(n, _)| n.clone()).ok_or_else(|| {
            crate::err("运行期错误", format!("包「{名字}」没有生成出外壳函数"))
        })?;

        // 外壳函数**依赖在前**，按顺序定义进当前（模块级）作用域
        for (_, node) in defs.iter() {
            let 节点 = crate::ast_node_to_json(node);
            let _ = self.exec_stmt(&节点)?;
        }

        // 取本包的外壳函数并调用 —— 返回值就是门面
        let 函数 = self.globals.borrow().vars.get(&本包).cloned().ok_or_else(|| {
            crate::err("运行期错误", format!("包「{名字}」的外壳函数没建出来"))
        })?;
        let 门面 = self.call_value(函数, Vec::new())?;
        self.包缓存.insert(名字.to_string(), 门面.clone());
        Ok(门面)
    }
    fn write_stderr(&mut self, s: &str) {
        self.output_err.push_str(s);
        if let Some(sink) = self.output_sink.as_mut() {
            sink(s, true);
        } else if self.stream_output {
            crate::write_stream_stderr(s);
        }
    }
}

/// 恒等函数——只是让「方法 / 类变量分开」那段读起来更清楚。
fn other_of(v: Val) -> Val {
    v
}

fn kind(n: &Json) -> &str {
    n.get("类型").and_then(|k| k.as_str()).unwrap_or("?")
}

fn field<'a>(n: &'a Json, key: &str) -> Result<&'a Json, JishiError> {
    n.get(key).ok_or_else(|| err("运行期错误",
        format!("AST 节点「{}」缺字段「{key}」", kind(n))))
}

/// 取一个字符串列表字段（`params` / `names` …）。
fn str_list(n: &Json, key: &str) -> Vec<String> {
    n.get(key).and_then(|v| v.as_array())
        .map(|a| a.iter().filter_map(|x| x.as_str().map(String::from)).collect())
        .unwrap_or_default()
}

/// 取一个整数列表字段（`param_kind` / `ops` …）。
fn int_list(n: &Json, key: &str) -> Vec<i64> {
    n.get(key).and_then(|v| v.as_array())
        .map(|a| a.iter().filter_map(|x| x.as_i64()).collect())
        .unwrap_or_default()
}

/// 扫一遍函数体，收集**本函数赋过值的名字**（「赋值即局部」）。
///
/// ⚠️ **不递归进嵌套的 `FuncDef` / `Lambda` 体** —— 那是它们自己的作用域。
/// ⚠️ 这一步与编译器的名字收集同源：**漏一个分支就会静默错**
/// （「赋值前读局部」报不出来，于是穿透到外层拿到别人的值）。
/// R5 移植时就因为编译器漏了 `Try` 分支踩过一次（`docs/前端契约.md` §12.4）——
/// 所以这里把 `Try` / `捕获` 也一起收上（哪怕第 ⑤ 步才实现它们）。
fn assigned_names(stmts: &[Json]) -> HashSet<String> {
    let mut out = HashSet::new();
    for st in stmts {
        collect_assigned(st, &mut out);
    }
    out
}

fn collect_assigned(n: &Json, out: &mut HashSet<String>) {
    match kind(n) {
        "Assign" => {
            if let Some(t) = n.get("target") {
                collect_target(t, out);
            }
        }
        "For" => {
            if let Some(t) = n.get("target") {
                collect_target(t, out);
            }
        }
        "FuncDef" => {
            if let Some(id) = n.get("name").and_then(|v| v.as_str()) {
                out.insert(id.to_string());
            }
            return;                     // ⚠️ 不进去：那是另一个作用域
        }
        "Lambda" => return,             // ⚠️ 同上
        _ => {}
    }
    // 递归进各种「语句块」字段
    for key in ["body", "orelse", "finalbody"] {
        if let Some(list) = n.get(key).and_then(|v| v.as_array()) {
            for st in list {
                collect_assigned(st, out);
            }
        }
    }
    if let Some(branches) = n.get("branches").and_then(|v| v.as_array()) {
        for br in branches {
            if let Some(list) = br.as_array().and_then(|p| p.get(1)).and_then(|v| v.as_array()) {
                for st in list {
                    collect_assigned(st, out);
                }
            }
        }
    }
    if let Some(handlers) = n.get("handlers").and_then(|v| v.as_array()) {
        for h in handlers {
            if let Some(name) = h.get("name").and_then(|v| v.as_str()) {
                out.insert(name.to_string());
            }
            if let Some(list) = h.get("body").and_then(|v| v.as_array()) {
                for st in list {
                    collect_assigned(st, out);
                }
            }
        }
    }
}

/// 赋值目标里的名字（`名字` / `a, b` 解包）。下标、属性作目标**不是**名字绑定。
fn collect_target(t: &Json, out: &mut HashSet<String>) {
    match kind(t) {
        "Name" => {
            if let Some(id) = t.get("id").and_then(|v| v.as_str()) {
                out.insert(id.to_string());
            }
        }
        "TargetList" => {
            if let Some(names) = t.get("names").and_then(|v| v.as_array()) {
                for nm in names {
                    collect_target(nm, out);
                }
            }
        }
        _ => {}
    }
}

/// 取一个「语句列表」字段（`body` / `orelse` …）。
fn stmts_of<'a>(n: &'a Json, key: &str) -> Result<&'a [Json], JishiError> {
    n.get(key).and_then(|v| v.as_array()).map(|v| v.as_slice())
        .ok_or_else(|| err("运行期错误",
            format!("AST 节点「{}」的「{key}」不是语句列表", kind(n))))
}
