//! 基石字节码编译器（R5）—— `jishi/compiler.py`（1151 行）的**逐行移植**。
//!
//! 编译分三步（与 Python 侧完全一致）：
//!
//! 1. **收集**：遍历 AST，为每个作用域记 `bound`（被绑定的名字）与 `used`
//!    （被读取的名字），同时建好作用域树。
//! 2. **定种**：后序遍历作用域树（最深的子作用域先算），判定哪些名字是局部变量、
//!    哪些要提升为闭包单元、哪些是全局。
//! 3. **发射**：逐节点生成指令，每条指令带源码行列。
//!
//! ⚠️ 第 2 步的**后序**顺序是关键：必须先处理内层，才能在外层发出任何指令之前
//! 确定「这个变量要变成单元」，否则会出现前半段 `STORE_FAST`、后半段
//! `LOAD_DEREF` 的分裂。
//!
//! ## 两个「按对象身份」的地方怎么搬过来的
//!
//! Python 用 `func_scopes[id(node)]` 把 **AST 节点对象**映射到它的作用域。
//! 这边 AST 是 `parser::J` 树，节点是 `Box<Node>` —— 只要树不被移动/克隆，
//! `&Node` 的**地址**就是稳定唯一的，于是用它当键（`nid()`）。
//! 收集发生在 `jishilib::expand` **之后**，那时树已经定型。

use std::collections::{BTreeSet, HashMap};

use crate::jishilib;
use crate::opcodes as op;
use crate::parser::{J, Node};

pub const MODULE_SCOPE: &str = "module";
pub const FUNC_SCOPE: &str = "function";

/// 与 `runtime.UNBOUND_SHADOW_HINT` 逐字相同（改一处必须改另一处）。
const UNBOUND_SHADOW_HINT: &str = "外层也有一个叫「{name}」的变量。在这个函数里给它赋过值，它就成了这个函数的局部变量，赋值之前不能读取";

// ---------------------------------------------------------------------------
// 常量池
// ---------------------------------------------------------------------------

#[derive(Clone, Debug)]
pub enum Const {
    None,
    Bool(bool),
    Int(i64),
    /// 超出 i64 的整数：十进制原文
    Big(String),
    Float(f64),
    Str(String),
}

/// Python 的缓存键是 `(type(v).__name__, v)`：
/// - `1` / `1.0` / `真` 三者**互不相同**（类型名不同）；
/// - `0.0` 与 `-0.0` **相同**（`==` 且 `hash` 相同）—— 所以浮点按归一化后的位比。
#[derive(Clone)]
struct ConstKey(Const);

fn norm_bits(f: f64) -> u64 {
    if f == 0.0 {
        0.0f64.to_bits()
    } else {
        f.to_bits()
    }
}

impl std::hash::Hash for ConstKey {
    fn hash<H: std::hash::Hasher>(&self, st: &mut H) {
        match &self.0 {
            Const::None => 0u8.hash(st),
            Const::Bool(b) => {
                1u8.hash(st);
                b.hash(st);
            }
            Const::Int(i) => {
                2u8.hash(st);
                i.hash(st);
            }
            Const::Big(s) => {
                2u8.hash(st);
                s.hash(st);
            }
            Const::Float(f) => {
                3u8.hash(st);
                norm_bits(*f).hash(st);
            }
            Const::Str(s) => {
                4u8.hash(st);
                s.hash(st);
            }
        }
    }
}

impl Eq for ConstKey {}

impl PartialEq for ConstKey {
    fn eq(&self, other: &Self) -> bool {
        use Const::*;
        match (&self.0, &other.0) {
            (None, None) => true,
            (Bool(a), Bool(b)) => a == b,
            (Int(a), Int(b)) => a == b,
            (Big(a), Big(b)) => a == b,
            (Float(a), Float(b)) => norm_bits(*a) == norm_bits(*b),
            (Str(a), Str(b)) => a == b,
            _ => false,
        }
    }
}

// ---------------------------------------------------------------------------
// 指令 / 代码对象 / 编译结果
// ---------------------------------------------------------------------------

#[derive(Clone, Debug, Default)]
pub struct Instr {
    pub op: i64,
    pub a: i64,
    pub b: i64,
    pub c: i64,
    pub line: i64,
    pub col: i64,
    /// 若这条指令是**某条语句的第一条指令**，这里是那条语句的行号，否则 0。
    /// 调试器靠它认出「语句边界」（`as_tuple()` 仍是 6 元组，不进序列化）。
    pub stmt_line: i64,
}

#[derive(Clone, Debug, Default)]
pub struct Code {
    pub name: String,
    pub params: Vec<String>,
    pub param_idx: Vec<i64>,
    pub param_local: Vec<i64>,
    pub param_cell: Vec<i64>,
    pub param_kind: Vec<i64>,
    pub instrs: Vec<Instr>,
    pub nlocals: i64,
    pub local_names: Vec<String>,
    pub cellvars: Vec<String>,
    pub freevars: Vec<String>,
    /// 局部槽号 → 提示文本（**不进序列化**，只给字节码执行器报错用）。
    pub local_hints: Vec<(i64, String)>,
    pub firstlineno: i64,
    /// 这段代码**来自哪个源文件**（M199 / E5）。空 = 就是模块的入口文件。
    ///
    /// 只有「从本地包展开进来」的函数才有值。不这么做的话，包里的函数抛错时
    /// 报的是 **入口脚本 + 拼接后的全局行号** —— 那个行号在入口脚本里根本
    /// 不存在，用户拿着它哪儿也找不到（`基石数据库` 的原话）。
    pub src_file: String,
    /// 该文件在「包内拼接源码」里的起始行（1 起）；0 = 不换算。
    pub src_start: i64,
    /// M369：参数类型标注（与 `params` 对齐；空串 = 没写/不认识）。
    /// **不进序列化 / JBC**（只给 AOT 的标注特化提示用）。
    pub annotations: Vec<String>,
    /// M369：返回类型标注（空串 = 没写）。
    pub returns: String,
}

#[derive(Clone, Debug, Default)]
pub struct Module {
    pub consts: Vec<Const>,
    pub names: Vec<String>,
    pub kw_names: Vec<Vec<String>>,
    pub codes: Vec<Code>,
    pub main: i64,
    pub filename: String,
    /// **M231**：编译期发现的错误 `(消息, 行, 列)`。
    ///
    /// 为什么现在才需要：以前编译期**从不报错**（假定前端已校验），所以
    /// `compile_program` 不返回 Result。但「循环外读循环体里才引入的名字」
    /// 只有编译期才知道 —— 运行期那会儿变量已经是全局的一个格子了，
    /// `LOAD_GLOBAL` 照样读得到。调用方拿到 `Module` 后先看这里空不空。
    pub errors: Vec<(String, i64, i64)>,
}

// ---------------------------------------------------------------------------
// J 树的小工具
// ---------------------------------------------------------------------------

static J_NULL: J = J::Null;

/// 按字段名取 J（缺字段当 `J::Null`）。
fn nf<'a>(n: &'a Node, name: &str) -> &'a J {
    n.fields
        .iter()
        .find(|(k, _)| *k == name)
        .map(|(_, v)| v)
        .unwrap_or(&J_NULL)
}

/// 节点身份（`Box<Node>` 的地址）—— 与 Python 的 `id(node)` 同角色。
fn nid(n: &Node) -> usize {
    n as *const Node as usize
}

fn node_of(v: &J) -> Option<&Node> {
    match v {
        J::Node(n) => Some(n),
        _ => None,
    }
}

/// 取 `J::Node` 的 `kind`（非节点给空串，调用方按 `==` 比）。
fn kd(v: &J) -> &'static str {
    match v {
        J::Node(n) => n.kind,
        _ => "",
    }
}

fn is_null(v: &J) -> bool {
    matches!(v, J::Null)
}

fn as_jstr(v: &J) -> &str {
    match v {
        J::Str(s) => s.as_str(),
        _ => "",
    }
}

fn as_int(v: &J) -> i64 {
    match v {
        J::Int(i) => *i,
        J::Bool(true) => 1,
        _ => 0,
    }
}

fn as_bool(v: &J) -> bool {
    matches!(v, J::Bool(true))
}

/// M240 / W8：内建类型名（`是实例(值, 字典)` 的第二参可以写这些名字，不带引号）。
///
/// ⚠️ **与 `oracle/jishi/compiler.py::_内建类型名` 必须逐字一致**
/// （`test_m240_w8_isinstance.py` 有判据钉着 —— 两边漂了就是「同一个程序两个前端不同结果」）。
const 内建类型名们: &[&str] = &[
    "空", "布尔", "整数", "小数", "文本", "字节", "图像", "精确小数", "datetime",
    "表格", "切片", "原样片段", "列表", "字典", "集合", "文件", "函数",
    "方法", "内建函数", "模块", "异常类型", "异常", "内建方法", "其他",
];

fn 是内建类型名(nm: &str) -> bool {
    内建类型名们.contains(&nm)
}

fn as_list(v: &J) -> &[J] {
    match v {
        J::List(l) => l.as_slice(),
        _ => &[],
    }
}

fn str_list(v: &J) -> Vec<String> {
    as_list(v).iter().map(|x| as_jstr(x).to_string()).collect()
}

fn int_list(v: &J) -> Vec<i64> {
    as_list(v).iter().map(as_int).collect()
}

/// 节点的 `line`，`or 1` 兜底（与 `getattr(node, "line", 1) or 1` 一致）。
fn jline(n: &Node) -> i64 {
    match nf(n, "line") {
        J::Int(i) if *i != 0 => *i,
        _ => 1,
    }
}

fn jpos(n: &Node) -> (i64, i64) {
    let col = match nf(n, "col") {
        J::Int(i) if *i != 0 => *i,
        _ => 1,
    };
    (jline(n), col)
}

/// `J` 版本的行号（非节点给 1）。
fn jline_v(v: &J) -> i64 {
    match node_of(v) {
        Some(n) => jline(n),
        None => 1,
    }
}

// ---------------------------------------------------------------------------
// 作用域
// ---------------------------------------------------------------------------

#[derive(Clone, Copy, PartialEq, Eq)]
enum ScopeKind {
    Module,
    Function,
}

struct Scope {
    kind: ScopeKind,
    name: String,
    bound: BTreeSet<String>,
    ///: `全局 甲` 声明的名字（M210 / A2）：收集完从 `bound` 里摘掉，
    ///: 于是本作用域对它们的读写都走 LOAD/STORE_GLOBAL。
    globals: BTreeSet<String>,
    used: BTreeSet<String>,
    /// 本作用域绑定、被内层引用
    cellvars: BTreeSet<String>,
    /// 本作用域引用、由外层绑定
    freevars: BTreeSet<String>,
    children: Vec<usize>,
    parent: Option<usize>,
    /// **M231**：本作用域里「由某个循环体引入」的名字（循环外引用要报错）。
    块绑定: BTreeSet<String>,
}

impl Scope {
    fn new(kind: ScopeKind, name: &str, parent: Option<usize>) -> Scope {
        Scope {
            kind,
            name: name.to_string(),
            bound: BTreeSet::new(),
            globals: BTreeSet::new(),
            used: BTreeSet::new(),
            cellvars: BTreeSet::new(),
            freevars: BTreeSet::new(),
            children: Vec::new(),
            parent,
            块绑定: BTreeSet::new(),
        }
    }

    fn cell_index(&self, name: &str) -> i64 {
        let cv: Vec<&String> = self.cellvars.iter().collect();
        if let Some(i) = cv.iter().position(|x| x.as_str() == name) {
            return i as i64;
        }
        let fv: Vec<&String> = self.freevars.iter().collect();
        (cv.len() + fv.iter().position(|x| x.as_str() == name).unwrap_or(0)) as i64
    }

    fn is_func(&self) -> bool {
        self.kind == ScopeKind::Function
    }

    /// **M231**：本作用域自己的单元名（按名字排序，与 `cell_index` 的布局一致）。
    fn cells_own(&self) -> Vec<String> {
        self.cellvars.iter().cloned().collect()
    }
}

struct Collector {
    scopes: Vec<Scope>,
    func_scopes: HashMap<usize, usize>,
    /// **M231**：每个循环体的 `(体内绑定, 本块引入)`。
    /// · 前者给「块栈」和 NEW_CELL 用（**含**循环变量 —— `遍历 c` 连着写两次很常见）；
    /// · 后者**只**装外层本来没有的名字 —— 「循环外引用要报错」的持久判断用它
    ///   （装多了会把「形参拿来当循环变量」判成错，`数据库.jsh` 撞过）。
    块: Vec<(BTreeSet<String>, BTreeSet<String>)>,
    /// `(行, 列)` → 块号。Rust 侧 AST 是 `J`，没有稳定节点身份 —— 用位置当键。
    节点块: HashMap<(i64, i64, i64), usize>,
}

impl Collector {
    fn add(&mut self, kind: ScopeKind, name: &str, parent: Option<usize>) -> usize {
        self.scopes.push(Scope::new(kind, name, parent));
        self.scopes.len() - 1
    }
}

// ---------------------------------------------------------------------------
// 第 1 步：收集
// ---------------------------------------------------------------------------

fn collect_stmts(stmts: &[J], scope: usize, c: &mut Collector, 块内: Option<usize>) {
    for st in stmts {
        collect_stmt(st, scope, c, 块内);
    }
}

fn collect_stmt(st: &J, scope: usize, c: &mut Collector, 块内: Option<usize>) {
    let n = match node_of(st) {
        Some(n) => n,
        None => return,
    };
    match n.kind {
        "Assign" => {
            let target = nf(n, "target");
            if kd(target) == "Name" {
                let id = as_jstr(nf(node_of(target).unwrap(), "id")).to_string();
                c.scopes[scope].bound.insert(id.clone());
                // 🔴 M231：记进「本块的绑定」—— 循环外引用它就要报错
                if let Some(块号) = 块内 {
                    c.块[块号].0.insert(id.clone());
                }
                // 复合赋值要先读旧值
                if as_jstr(nf(n, "op")) != "=" {
                    c.scopes[scope].used.insert(id);
                }
            } else if kd(target) == "TargetList" {
                let tn = node_of(target).unwrap();
                for name_node in as_list(nf(tn, "names")) {
                    if let Some(m) = node_of(name_node) {
                        if m.kind == "Name" {
                            let id = as_jstr(nf(m, "id")).to_string();
                            c.scopes[scope].bound.insert(id);
                        } else {
                            // M321：下标 / 属性目标里的名字是**读**
                            collect_expr(name_node, scope, c);
                        }
                    }
                }
            } else {
                // 🔴 M213b（W3 / W4 / W21 同一个根因）：**非「名字」的赋值目标**
                // （下标 `配置["x"] = v` / 属性 `类名.表[k] = v`）里的名字是**读**，
                // 必须进 `used`。否则：本地包与基石库层会把模块包成外壳函数
                // （`__本地包_X__()`），模块顶层名字是那个函数的**局部**，内层函数
                // 只有「被收集到 used」才会捕获成闭包单元 —— 漏了就是运行期
                // `E0301 找不到名字`，而脚本里恰好没事（顶层是真全局），很难查。
                // 下标里的**索引表达式**同理（`idx[内建_文本(id)] = 子`）。
                collect_expr(target, scope, c);
            }
            collect_expr(nf(n, "value"), scope, c);
        }
        "Global" => {
            // `全局 甲, 乙`（M210 / A2）：记下来，收集完统一从 bound 摘。
            for it in as_list(nf(n, "names")) {
                if let J::Str(x) = it {
                    c.scopes[scope].globals.insert(x.to_string());
                }
            }
        }
        "ExprStmt" => collect_expr(nf(n, "expr"), scope, c),
        "If" => {
            // 🔴 **M231 完整版**：`如果` 的**每一段**都是一个块（条件在外层求值）。
            // ⚠️ 「外层已有」必须是**进这个 `如果` 之前**的快照：段 1 收集完会把
            //    它的名字写进 bound，现取的话段 2 同名的 `令` 会被算成「改外层」。
            let 进如果前 = c.scopes[scope].bound.clone();
            let (行, 列) = jpos(n);
            let mut 段号: i64 = 0;
            // ⚠️ **不能 clone**：`func_scopes` 的键是节点**地址**（`nid`），
            //    clone 出来的副本地址不同 ⇒ 块里定义函数时发射期 `expect` 直接 panic
            //    （2026-11-25 实测：`如果 真：函数 f()：…` 就这么崩的）。
            let mut 段体们: Vec<&J> = Vec::new();
            for br in as_list(nf(n, "branches")) {
                let items = as_list(br);
                if items.len() < 2 {
                    continue;
                }
                collect_expr(&items[0], scope, c);
                段体们.push(&items[1]);
            }
            let orelse = nf(n, "orelse");
            if !is_null(orelse) {
                段体们.push(orelse);
            }
            for 体 in 段体们 {
                let 块号 = c.块.len();
                c.块.push((BTreeSet::new(), BTreeSet::new()));
                collect_stmts(as_list(体), scope, c, Some(块号));
                let 体内: BTreeSet<String> =
                    c.块[块号].0.difference(&进如果前).cloned().collect();
                for nm in &体内 {
                    c.scopes[scope].块绑定.insert(nm.clone());
                    if let Some(外) = 块内 {
                        c.块[外].0.insert(nm.clone());
                    }
                }
                c.块[块号] = (体内.clone(), 体内);
                c.节点块.insert((行, 列, 段号), 块号);
                段号 += 1;
            }
        }
        "For" => {
            collect_expr(nf(n, "iter"), scope, c);
            // 🔴 M231：循环体是一个**块** —— 记下它绑定了哪些名字。
            let 外层已有 = c.scopes[scope].bound.clone();
            let 块号 = c.块.len();
            c.块.push((BTreeSet::new(), BTreeSet::new()));
            collect_stmts(as_list(nf(n, "body")), scope, c, Some(块号));
            let target = nf(n, "target");
            let mut 体内: BTreeSet<String> = c.块[块号].0.difference(&外层已有).cloned().collect();
            let mut 引入 = 体内.clone();
            if kd(target) == "Name" {
                let id = as_jstr(nf(node_of(target).unwrap(), "id")).to_string();
                c.scopes[scope].bound.insert(id.clone());
                if !外层已有.contains(&id) {
                    引入.insert(id.clone());
                }
                // 循环变量**总是**记进体内（块栈 + NEW_CELL 用），哪怕外层有同名
                体内.insert(id);
            }
            for nm in &引入 {
                c.scopes[scope].块绑定.insert(nm.clone());
            }
            c.块[块号] = (体内, 引入);
            let (行, 列) = jpos(n);
        c.节点块.insert((行, 列, -1), 块号);
            if let Some(外) = 块内 {
                for nm in c.块[块号].0.clone() {
                    c.块[外].0.insert(nm);
                }
            }
        }
        "Loop" => {
            collect_expr(nf(n, "times"), scope, c);
            let 外层已有 = c.scopes[scope].bound.clone();
            let 块号 = c.块.len();
            c.块.push((BTreeSet::new(), BTreeSet::new()));
            collect_stmts(as_list(nf(n, "body")), scope, c, Some(块号));
            let 引入: BTreeSet<String> =
                c.块[块号].0.difference(&外层已有).cloned().collect();
            for nm in &引入 {
                c.scopes[scope].块绑定.insert(nm.clone());
            }
            c.块[块号] = (引入.clone(), 引入);
            let (行, 列) = jpos(n);
        c.节点块.insert((行, 列, -1), 块号);
            if let Some(外) = 块内 {
                for nm in c.块[块号].0.clone() {
                    c.块[外].0.insert(nm);
                }
            }
        }
        "While" => {
            collect_expr(nf(n, "test"), scope, c);
            let 外层已有 = c.scopes[scope].bound.clone();
            let 块号 = c.块.len();
            c.块.push((BTreeSet::new(), BTreeSet::new()));
            collect_stmts(as_list(nf(n, "body")), scope, c, Some(块号));
            let 引入: BTreeSet<String> =
                c.块[块号].0.difference(&外层已有).cloned().collect();
            for nm in &引入 {
                c.scopes[scope].块绑定.insert(nm.clone());
            }
            c.块[块号] = (引入.clone(), 引入);
            let (行, 列) = jpos(n);
        c.节点块.insert((行, 列, -1), 块号);
            if let Some(外) = 块内 {
                for nm in c.块[块号].0.clone() {
                    c.块[外].0.insert(nm);
                }
            }
        }
        "FuncDef" => {
            let name = as_jstr(nf(n, "name")).to_string();
            c.scopes[scope].bound.insert(name.clone());
            // 🔴 M231 完整版：块里 `函数 f()` 定义出来的 `f` 也是**块级**的
            if let Some(块号) = 块内 {
                c.块[块号].0.insert(name.clone());
            }
            for d in as_list(nf(n, "defaults")) {
                if !is_null(d) {
                    collect_expr(d, scope, c);
                }
            }
            let sub = c.add(ScopeKind::Function, &name, Some(scope));
            for p in str_list(nf(n, "params")) {
                c.scopes[sub].bound.insert(p);
            }
            c.scopes[scope].children.push(sub);
            c.func_scopes.insert(nid(n), sub);
            collect_stmts(as_list(nf(n, "body")), sub, c, None);
        }
        "RecordDef" => {
            // M320：记录类型名绑定在当前作用域；默认值表达式在定义处作用域求值
            let name = as_jstr(nf(n, "name")).to_string();
            c.scopes[scope].bound.insert(name.clone());
            if let Some(块号) = 块内 {
                c.块[块号].0.insert(name);
            }
            for f in as_list(nf(n, "fields")) {
                if let J::List(items) = f {
                    if let Some(d) = items.get(1) {
                        if !is_null(d) {
                            collect_expr(d, scope, c);
                        }
                    }
                }
            }
        }
        "ClassDef" => {
            let name = as_jstr(nf(n, "name")).to_string();
            c.scopes[scope].bound.insert(name.clone());
            if let Some(块号) = 块内 {      // 同上：块里定义的类也是块级
                c.块[块号].0.insert(name);
            }
            let base = nf(n, "base");
            if !is_null(base) {
                c.scopes[scope].used.insert(as_jstr(base).to_string());
            }
            for node in as_list(nf(n, "body")) {
                let m = match node_of(node) {
                    Some(m) => m,
                    None => continue,
                };
                match m.kind {
                    "FuncDef" => {
                        let mname = as_jstr(nf(m, "name")).to_string();
                        let sub = c.add(ScopeKind::Function, &mname, Some(scope));
                        for p in str_list(nf(m, "params")) {
                            c.scopes[sub].bound.insert(p);
                        }
                        c.scopes[scope].children.push(sub);
                        c.func_scopes.insert(nid(m), sub);
                        collect_stmts(as_list(nf(m, "body")), sub, c, None);
                    }
                    // 类变量（M23.3）：值在「定义类的外层作用域」里求值
                    "Assign" => collect_expr(nf(m, "value"), scope, c),
                    _ => {}
                }
            }
        }
        "Return" => {
            let v = nf(n, "value");
            if !is_null(v) {
                collect_expr(v, scope, c);
            }
        }
        "Import" => {
            let alias = nf(n, "alias");
            let name = if is_null(alias) || as_jstr(alias).is_empty() {
                as_jstr(nf(n, "name")).to_string()
            } else {
                as_jstr(alias).to_string()
            };
            if let Some(块号) = 块内 {      // 块里 `导入 x` 出来的名字也是块级
                c.块[块号].0.insert(name.clone());
            }
            c.scopes[scope].bound.insert(name);
        }
        "Try" => {
            // ⚠️ **这一支原先漏了**（R5 逐行移植时发现并如实复刻，R5.1 补齐）。
            // 后果比「少收集几个名字」严重得多：
            //   ① 体里**赋值**的名字进不了 bound → 编成 STORE_GLOBAL；
            //   ② 体里**读**的名字进不了 used → 闭包捕获不到 → 运行期 E0301；
            //   ③ 体里**定义函数/类**时 `func_scopes` 没登记 → 发射期 KeyError，
            //      **编译期直接崩**。
            // 只有「外层有同名变量」时才看得出来（否则全局与局部恰好等价）。
            // 与 Python 侧的 `_collect_stmt` **逐字对应**，改一处必须改另一处。
            // 🔴 **M231 完整版**：`尝试` 体 / 每个 `捕获` 体 / `最终` 体各是一个块。
            //   收集这部分（R5.1 补的）一行没动 —— 名字照样进 `bound`（要分配
            //   槽位与单元）；变的只是**可见性**。
            let 进尝试前 = c.scopes[scope].bound.clone();
            let (行, 列) = jpos(n);

            let mut 收一块 = |体: &J, c: &mut Collector, 段号: i64,
                               另有: &[String]| {
                let 块号 = c.块.len();
                c.块.push((BTreeSet::new(), BTreeSet::new()));
                for nm in 另有 {
                    c.块[块号].0.insert(nm.clone());
                }
                collect_stmts(as_list(体), scope, c, Some(块号));
                let mut 体内: BTreeSet<String> =
                    c.块[块号].0.difference(&进尝试前).cloned().collect();
                for nm in 另有 {
                    体内.insert(nm.clone());
                }
                for nm in &体内 {
                    c.scopes[scope].块绑定.insert(nm.clone());
                    if let Some(外) = 块内 {
                        c.块[外].0.insert(nm.clone());
                    }
                }
                c.块[块号] = (体内.clone(), 体内);
                c.节点块.insert((行, 列, 段号), 块号);
            };

            收一块(nf(n, "body"), c, 0, &[]);
            for (序, h) in as_list(nf(n, "handlers")).into_iter().enumerate() {
                let hm = match node_of(&h) {
                    Some(m) => m,
                    None => continue,
                };
                let ty = nf(hm, "type");
                if !is_null(ty) {
                    collect_expr(ty, scope, c);
                }
                let mut 名们: Vec<String> = Vec::new();
                let hname = nf(hm, "name");
                if !is_null(hname) && !as_jstr(hname).is_empty() {
                    // 捕获名属于**这个捕获块**（M231 完整版）。
                    // ⚠️ 仍然要进 `bound` —— 槽位/单元照旧要分配。
                    let s = as_jstr(hname).to_string();
                    c.scopes[scope].bound.insert(s.clone());
                    名们.push(s);
                }
                收一块(nf(hm, "body"), c, 1 + 序 as i64, &名们);
            }
            let fin = nf(n, "finalbody");
            if !is_null(fin) {
                收一块(fin, c, -2, &[]);
            }
        }
        "Raise" => {
            let v = nf(n, "value");
            if !is_null(v) {
                collect_expr(v, scope, c);
            }
        }
        // Break / Continue / Pass 没有子语句与子表达式 —— 显式列出来，
        // 免得下次往 AST 里加语句时又「悄悄落进 `_ => {}`」。
        "Break" | "Continue" | "Pass" => {}
        _ => {}
    }
}

fn collect_expr(e: &J, scope: usize, c: &mut Collector) {
    let n = match node_of(e) {
        Some(n) => n,
        None => return,
    };
    match n.kind {
        "Name" => {
            let id = as_jstr(nf(n, "id")).to_string();
            c.scopes[scope].used.insert(id);
        }
        "BinOp" => {
            collect_expr(nf(n, "left"), scope, c);
            collect_expr(nf(n, "right"), scope, c);
        }
        "UnaryOp" => collect_expr(nf(n, "operand"), scope, c),
        "BoolOp" => {
            for v in as_list(nf(n, "values")) {
                collect_expr(v, scope, c);
            }
        }
        "Lambda" => {
            let name = as_jstr(nf(n, "name")).to_string();
            let sub = c.add(ScopeKind::Function, &name, Some(scope));
            for p in str_list(nf(n, "params")) {
                c.scopes[sub].bound.insert(p);
            }
            c.scopes[scope].children.push(sub);
            c.func_scopes.insert(nid(n), sub);
            for d in as_list(nf(n, "defaults")) {
                if !is_null(d) {
                    collect_expr(d, scope, c);
                }
            }
            collect_stmts(as_list(nf(n, "body")), sub, c, None);
        }
        "Compare" => {
            collect_expr(nf(n, "left"), scope, c);
            for cmp in as_list(nf(n, "comparators")) {
                collect_expr(cmp, scope, c);
            }
        }
        "Call" => {
            collect_expr(nf(n, "func"), scope, c);
            for a in as_list(nf(n, "args")) {
                collect_expr(a, scope, c);
            }
            for kw in as_list(nf(n, "keywords")) {
                let pair = as_list(kw);
                if pair.len() >= 2 {
                    collect_expr(&pair[1], scope, c);
                }
            }
        }
        "Attr" => collect_expr(nf(n, "obj"), scope, c),
        "Subscript" => {
            collect_expr(nf(n, "obj"), scope, c);
            collect_expr(nf(n, "index"), scope, c);
        }
        "List" => {
            for el in as_list(nf(n, "elements")) {
                collect_expr(el, scope, c);
            }
        }
        "Dict" => {
            for k in as_list(nf(n, "keys")) {
                collect_expr(k, scope, c);
            }
            for v in as_list(nf(n, "values")) {
                collect_expr(v, scope, c);
            }
        }
        "Comprehension" => {
            collect_expr(nf(n, "iter"), scope, c);
            let target = nf(n, "target");
            if kd(target) == "Name" {
                let id = as_jstr(nf(node_of(target).unwrap(), "id")).to_string();
                c.scopes[scope].bound.insert(id);
            }
            for f in ["elt", "key", "value", "condition"] {
                let v = nf(n, f);
                if !is_null(v) {
                    collect_expr(v, scope, c);
                }
            }
        }
        _ => {}
    }
}

// ---------------------------------------------------------------------------
// 第 2 步：定种（后序）
// ---------------------------------------------------------------------------

fn resolve(scopes: &mut Vec<Scope>, id: usize) {
    let children = scopes[id].children.clone();
    for child in children {
        resolve(scopes, child);
    }
    if !scopes[id].is_func() && scopes[id].kind != ScopeKind::Module {
        return;
    }
    let used: Vec<String> = scopes[id].used.iter().cloned().collect();
    for name in used {
        if scopes[id].bound.contains(&name) {
            continue;
        }
        let mut chain = vec![id];
        let mut found: Option<usize> = None;
        let mut e = scopes[id].parent;
        while let Some(cur) = e {
            if scopes[cur].bound.contains(&name) || scopes[cur].cellvars.contains(&name) {
                found = Some(cur);
                break;
            }
            chain.push(cur);
            e = scopes[cur].parent;
        }
        let found = match found {
            None => continue,                       // 全局（内建、导入的名字）
            Some(f)
                if !scopes[f].is_func()
                    && !(scopes[f].kind == ScopeKind::Module
                        && scopes[f].块绑定.contains(&name)) =>
            {
                continue
            }
            Some(f) => f,
        };
        scopes[found].cellvars.insert(name.clone());
        for s in chain {
            scopes[s].freevars.insert(name.clone());
        }
    }
}

// ---------------------------------------------------------------------------
// 第 3 步：发射
// ---------------------------------------------------------------------------

struct Emitter<'a> {
    m: Module,
    scopes: &'a Vec<Scope>,
    func_scopes: &'a HashMap<usize, usize>,
    code: Code,
    scope: usize,
    const_cache: HashMap<ConstKey, usize>,
    name_cache: HashMap<String, usize>,
    tmp_seq: i64,
    /// **M231**：每个循环体的 `(体内绑定, 本块引入)`（见 `Collector` 的同名字段）
    块: &'a Vec<(BTreeSet<String>, BTreeSet<String>)>,
    /// `(行, 列, 段号)` → 块号。段号 `-1` = 整条语句（循环）；`>=0` = 第几段
    /// （`如果` 的每个分支 / `尝试` 的 0=体 1..=捕获 -2=最终），因为一条 `如果`
    /// 的多个分支共用同一个 `(行, 列)`，光靠位置分不开。
    节点块: &'a HashMap<(i64, i64, i64), usize>,
    /// 当前**活跃**的循环体块（进循环压、出循环弹）
    块栈: Vec<BTreeSet<String>>,
    /// 已经走完的循环体**引入**过的名字（循环外引用要报错）
    已退出块: BTreeSet<String>,
    /// 🔴 **M277**：本文件 `导入` 进来的**标准库模块名**（查成员表用）。
    ///
    /// 对齐 `oracle/jishi/compiler.py` 的同名字段 —— 两个前端必须给出**同一句**报错，
    /// 否则 conformance 的 `diagnostics` 阶段会不一致。
    模块名们: BTreeSet<String>,
    /// 导入之后**又被重新绑定**的模块名（`令 路径 = [1,2]`）—— 那种不是模块了，放过。
    被遮的模块: BTreeSet<String>,
}

impl<'a> Emitter<'a> {
    #[allow(clippy::too_many_arguments)]
    fn new(m: Module, scopes: &'a Vec<Scope>,
           func_scopes: &'a HashMap<usize, usize>, root: usize,
           块: &'a Vec<(BTreeSet<String>, BTreeSet<String>)>,
           节点块: &'a HashMap<(i64, i64, i64), usize>) -> Emitter<'a> {
        Emitter {
            m,
            scopes,
            func_scopes,
            code: Code::default(),
            scope: root,
            const_cache: HashMap::new(),
            name_cache: HashMap::new(),
            tmp_seq: 0,
            块,
            节点块,
            块栈: Vec::new(),
            已退出块: BTreeSet::new(),
            模块名们: BTreeSet::new(),
            被遮的模块: BTreeSet::new(),
        }
    }

    // -- 表管理 -------------------------------------------------------------

    fn const_idx(&mut self, v: Const) -> i64 {
        let key = ConstKey(v.clone());
        if let Some(hit) = self.const_cache.get(&key) {
            return *hit as i64;
        }
        self.m.consts.push(v);
        let idx = self.m.consts.len() - 1;
        self.const_cache.insert(key, idx);
        idx as i64
    }

    fn name_idx(&mut self, name: &str) -> i64 {
        if let Some(hit) = self.name_cache.get(name) {
            return *hit as i64;
        }
        self.m.names.push(name.to_string());
        let idx = self.m.names.len() - 1;
        self.name_cache.insert(name.to_string(), idx);
        idx as i64
    }

    fn kw_idx(&mut self, names: Vec<String>) -> i64 {
        self.m.kw_names.push(names);
        (self.m.kw_names.len() - 1) as i64
    }

    // -- 指令发射 -----------------------------------------------------------

    fn push_instr(&mut self, opcode: i64, a: i64, b: i64, c: i64,
                  line: i64, col: i64) -> i64 {
        self.code.instrs.push(Instr { op: opcode, a, b, c, line, col, stmt_line: 0 });
        (self.code.instrs.len() - 1) as i64
    }

    fn emit(&mut self, opcode: i64, node: Option<&Node>, a: i64, b: i64, c: i64) -> i64 {
        let (line, col) = match node {
            Some(n) => jpos(n),
            None => (1, 1),
        };
        self.push_instr(opcode, a, b, c, line, col)
    }

    fn here(&self) -> i64 {
        self.code.instrs.len() as i64
    }

    fn patch(&mut self, idx: i64, target: i64, field: char) {
        let i = idx as usize;
        match field {
            'a' => self.code.instrs[i].a = target,
            'b' => self.code.instrs[i].b = target,
            'c' => self.code.instrs[i].c = target,   // M148：`SETUP_TRY` 的捕获区右界
            _ => self.code.instrs[i].c = target,
        }
    }

    /// 在当前代码对象里申请一个隐藏局部槽（如循环计数器）。
    fn new_tmp(&mut self) -> i64 {
        let slot = self.code.nlocals;
        self.code.nlocals += 1;
        self.tmp_seq += 1;
        self.code.local_names.push(format!("$tmp{}", self.tmp_seq));
        slot
    }

    // -- 名字访问 -----------------------------------------------------------

    fn load_name(&mut self, name: &str, node: Option<&Node>) -> i64 {
        // 🔴 **M231（块级作用域）**：这个名字是不是「某个已经走完的循环体里
        // 才引入的」？是的话，循环外读它要报错 —— 与树遍历那边对齐
        // （块层随循环结束就没了 ⇒ 报「找不到这个名字」）。
        // ⚠️ 两条都要满足：① 它在某个**已退出**的块里引入过；② 它**不在**当前
        //    任何活跃块里，也**不是**外层本来就有的（`bound - 块绑定`）。
        if self.已退出块.contains(name) {
            let (非块绑定, 活跃, 是全局) = {
                let sc = &self.scopes[self.scope];
                (
                    sc.bound
                        .iter()
                        .any(|n| n == name && !sc.块绑定.contains(n)),
                    self.块栈.iter().any(|s| s.contains(name)),
                    // 🔴 **M240**：`全局 X` 声明过的名字**不是**「块内引入」。
                    // `Global` 语句会把名字记进 `scopes[scope].globals` 并从 `bound`
                    // 摘掉 —— 于是块内 `X = …` 被当成「块新引入的名」，出块后
                    // `返回 X` 就撞成 E0301。真实项目（桌面营造）撞到过，
                    // 而 `test_m231` 里 `全局` 出现 0 次（判据有洞）。
                    sc.globals.contains(name),
                )
            };
            if !非块绑定 && !活跃 && !是全局 {
                // 记一条编译期错误（`Module.errors`），字节码照样发 `LOAD_GLOBAL`
                // —— 编出来的东西是完整的，只是调用方在看到 errors 时会先报错。
                let (line, col) = match node {
                    Some(n) => jpos(n),
                    None => (1, 1),
                };
                self.m.errors.push((name.to_string(), line, col));
                let idx = self.name_idx(name);
                return self.emit(op::LOAD_GLOBAL, node, idx, 0, 0);
            }
        }
        let (is_cell, is_local) = {
            let sc = &self.scopes[self.scope];
            (
                sc.cellvars.contains(name) || sc.freevars.contains(name),
                sc.is_func() && sc.bound.contains(name),
            )
        };
        if is_cell {
            let idx = self.scopes[self.scope].cell_index(name);
            return self.emit(op::LOAD_DEREF, node, idx, 0, 0);
        }
        if is_local {
            let slot = self.local_slot(name);
            return self.emit(op::LOAD_FAST, node, slot, 0, 0);
        }
        let idx = self.name_idx(name);
        self.emit(op::LOAD_GLOBAL, node, idx, 0, 0)
    }

    fn store_name(&mut self, name: &str, node: Option<&Node>) -> i64 {
        // 🔴 **M277**：导入之后再绑同名 ⇒ 这名字不再是模块（见 `检查模块成员`）。
        //    ⚠️ `c_import` 里是**先 store_name 再进 `模块名们`**，所以导入自己那次
        //    不会跑到这儿（与 Python 前端同一个顺序，别调）。
        if self.模块名们.contains(name) {
            self.被遮的模块.insert(name.to_string());
        }
        // 🔴 M231：外层重新 `令` 了这个名字 ⇒ 它不再「只在循环体里有效」。
        self.已退出块.remove(name);
        let (is_cell, is_local) = {
            let sc = &self.scopes[self.scope];
            (
                sc.cellvars.contains(name) || sc.freevars.contains(name),
                sc.is_func() && sc.bound.contains(name),
            )
        };
        if is_cell {
            let idx = self.scopes[self.scope].cell_index(name);
            return self.emit(op::STORE_DEREF, node, idx, 0, 0);
        }
        if is_local {
            let slot = self.local_slot(name);
            return self.emit(op::STORE_FAST, node, slot, 0, 0);
        }
        let idx = self.name_idx(name);
        self.emit(op::STORE_GLOBAL, node, idx, 0, 0)
    }

    fn local_slot(&self, name: &str) -> i64 {
        self.code
            .local_names
            .iter()
            .position(|n| n == name)
            .map(|i| i as i64)
            .unwrap_or_else(|| panic!("（内部）局部变量「{}」没有分配槽位", name))
    }

    // -- 语句 ---------------------------------------------------------------

    fn compile_body(&mut self, stmts: &[J]) {
        for st in stmts {
            self.compile_stmt(st);
        }
    }

    /// 编译一条语句，顺手在它的**第一条指令**上打「语句起始」标（B5）。
    fn compile_stmt(&mut self, st: &J) {
        let start = self.code.instrs.len();
        let line = jline_v(st);
        self.compile_stmt_inner(st);
        self.mark_start(start, line);
    }

    fn mark_start(&mut self, start: usize, line: i64) {
        if self.code.instrs.len() > start {
            self.code.instrs[start].stmt_line = line;
        }
    }

    /// 发一条「空操作」（常量入栈再弹出）并就地打上语句起始标。
    fn emit_nop(&mut self, line: i64, col: i64) {
        let start = self.code.instrs.len();
        let ci = self.const_idx(Const::None);
        self.push_instr(op::LOAD_CONST, ci, 0, 0, line, col);
        self.push_instr(op::POP_TOP, 0, 0, 0, line, col);
        self.mark_start(start, line);
    }

    fn compile_stmt_inner(&mut self, st: &J) {
        let n = match node_of(st) {
            Some(n) => n,
            None => return,
        };
        match n.kind {
            "Assign" => self.c_assign(n),
            "ExprStmt" => {
                let e = nf(n, "expr");
                self.compile_expr(e);
                // 模块顶层的表达式语句要保留值给 REPL 回显
                if self.is_module_scope() {
                    self.emit(op::STORE_LAST, Some(n), 0, 0, 0);
                } else {
                    self.emit(op::POP_TOP, Some(n), 0, 0, 0);
                }
            }
            "If" => self.c_if(n),
            "For" => self.c_for(n),
            "Loop" => self.c_loop(n),
            "While" => self.c_while(n),
            "Global" => {
                // 纯声明，不产生指令（M210 / A2）
            }
            "Break" => {
                self.emit(op::BREAK_LOOP, Some(n), 0, 0, 0);
            }
            "Continue" => {
                self.emit(op::CONTINUE_LOOP, Some(n), 0, 0, 0);
            }
            "FuncDef" => self.c_funcdef(n),
            "ClassDef" => self.c_classdef(n),
            "RecordDef" => self.c_recorddef(n),
            "Return" => {
                let v = nf(n, "value");
                if !is_null(v) {
                    self.compile_expr(v);
                } else {
                    let ci = self.const_idx(Const::None);
                    self.emit(op::LOAD_CONST, Some(n), ci, 0, 0);
                }
                self.emit(op::RETURN, Some(n), 0, 0, 0);
            }
            "Import" => self.c_import(n),
            "Try" => self.c_try(n),
            "Raise" => {
                let v = nf(n, "value");
                if !is_null(v) {
                    self.compile_expr(v);
                    self.emit(op::THROW, Some(n), 0, 0, 0);
                } else {
                    // M220：**裸 `抛出`** = 重抛当前正在处理的异常。
                    // `a = 1` 是给 VM 的标记（`抛出 空` 是另一回事：那会抛一个
                    // 消息为「空」的通用异常，行为不变）。
                    let ci = self.const_idx(Const::None);
                    self.emit(op::LOAD_CONST, Some(n), ci, 0, 0);
                    self.emit(op::THROW, Some(n), 1, 0, 0);
                }
            }
            // 空块占位（`:` / `通过`）：树遍历里它是一次真实的 `exec_stmt`
            "Pass" => {
                let (l, c) = jpos(n);
                self.emit_nop(l, c);
            }
            _ => panic!("还不支持的语句：{}", n.kind),
        }
    }

    fn is_module_scope(&self) -> bool {
        self.scopes[self.scope].kind == ScopeKind::Module
    }

    fn c_assign(&mut self, n: &Node) {
        let target = nf(n, "target");
        let value = nf(n, "value");
        let opstr = as_jstr(nf(n, "op")).to_string();
        let binop = |full: &str| -> i64 {
            op::symbol_to_binop(&full[..full.len() - 1]).expect("复合赋值的运算符")
        };
        match kd(target) {
            "TargetList" => {
                let tn = node_of(target).unwrap();
                let star = nf(tn, "star_index");
                let star_i = if is_null(star) { -1 } else { as_int(star) };
                let names = as_list(nf(tn, "names"));
                let count = names.len() as i64;
                let all_names = names.iter().all(|x| {
                    matches!(node_of(x), Some(m) if m.kind == "Name")
                });
                if all_names {
                    self.compile_expr(value);
                    self.emit(op::UNPACK, Some(n), count, star_i, 0);
                    for name_node in names {
                        let id = as_jstr(nf(node_of(name_node).unwrap(), "id")).to_string();
                        self.store_name(&id, Some(n));
                    }
                } else {
                    // M321：下标 / 属性目标（或混着名字）——先解到临时槽，再从左到右
                    // 逐个求值目标并写入（RHS 只求值一次，与 Python 前端同序同指令）。
                    self.compile_expr(value);
                    self.emit(op::UNPACK, Some(n), count, star_i, 0);
                    let mut slots: Vec<i64> = Vec::new();
                    for _ in names.iter() {
                        slots.push(self.new_tmp());
                    }
                    for slot in &slots {
                        self.emit(op::STORE_FAST, Some(n), *slot, 0, 0);
                    }
                    for (tgt, slot) in names.iter().zip(slots.into_iter()) {
                        let m = match node_of(tgt) {
                            Some(m) => m,
                            None => continue,
                        };
                        match m.kind {
                            "Name" => {
                                let id = as_jstr(nf(m, "id")).to_string();
                                self.emit(op::LOAD_FAST, Some(n), slot, 0, 0);
                                self.store_name(&id, Some(n));
                            }
                            "Subscript" => {
                                self.compile_expr(nf(m, "obj"));
                                self.compile_expr(nf(m, "index"));
                                self.emit(op::LOAD_FAST, Some(n), slot, 0, 0);
                                self.emit(op::SET_ITEM, Some(n), 0, 0, 0);
                            }
                            "Attr" => {
                                let attr = as_jstr(nf(m, "attr")).to_string();
                                let name_i = self.name_idx(&attr);
                                self.compile_expr(nf(m, "obj"));
                                self.emit(op::LOAD_FAST, Some(n), slot, 0, 0);
                                self.emit(op::SET_ATTR, Some(n), name_i, 0, 0);
                            }
                            _ => panic!("不支持的赋值目标：{}", m.kind),
                        }
                    }
                }
            }
            "Name" => {
                let id = as_jstr(nf(node_of(target).unwrap(), "id")).to_string();
                if opstr == "=" {
                    self.compile_expr(value);
                    self.store_name(&id, Some(n));
                } else {
                    self.load_name(&id, Some(n));
                    self.compile_expr(value);
                    let b = binop(&opstr);
                    self.emit(op::BIN_OP, Some(n), b, 0, 0);
                    self.store_name(&id, Some(n));
                }
            }
            "Subscript" => {
                let tn = node_of(target).unwrap();
                let obj = nf(tn, "obj");
                let index = nf(tn, "index");
                self.compile_expr(obj);
                self.compile_expr(index);
                if opstr == "=" {
                    self.compile_expr(value);
                    self.emit(op::SET_ITEM, Some(n), 0, 0, 0);
                } else {
                    self.emit(op::DUP_TWO, Some(n), 0, 0, 0);
                    self.emit(op::GET_ITEM, Some(n), 0, 0, 0);
                    self.compile_expr(value);
                    let b = binop(&opstr);
                    self.emit(op::BIN_OP, Some(n), b, 0, 0);
                    self.emit(op::SET_ITEM, Some(n), 0, 0, 0);
                }
            }
            "Attr" => {
                let tn = node_of(target).unwrap();
                let attr = as_jstr(nf(tn, "attr")).to_string();
                let name_i = self.name_idx(&attr);
                let obj = nf(tn, "obj");
                self.compile_expr(obj);
                if opstr == "=" {
                    self.compile_expr(value);
                    self.emit(op::SET_ATTR, Some(n), name_i, 0, 0);
                } else {
                    self.emit(op::DUP_TOP, Some(n), 0, 0, 0);
                    self.emit(op::GET_ATTR, Some(n), name_i, 0, 0);
                    self.compile_expr(value);
                    let b = binop(&opstr);
                    self.emit(op::BIN_OP, Some(n), b, 0, 0);
                    self.emit(op::SET_ATTR, Some(n), name_i, 0, 0);
                }
            }
            _ => panic!("不支持的赋值目标"),
        }
    }

    fn c_if(&mut self, n: &Node) {
        // 🔴 **M231 完整版**：`如果` 的每一段都是一个块（条件在外层求值）。
        let (行, 列) = jpos(n);
        let mut end_jumps: Vec<i64> = Vec::new();
        let mut 段号: i64 = 0;
        for br in as_list(nf(n, "branches")) {
            let items = as_list(br);
            if items.len() < 2 {
                continue;
            }
            self.compile_expr(&items[0]);
            let jf = self.emit(op::POP_JUMP_IF_FALSE, node_of(&items[0]), 0, 0, 0);
            let 块号 = self.节点块.get(&(行, 列, 段号)).copied();
            self.进块号(块号);
            self.compile_body(as_list(&items[1]));
            self.出块号(块号);
            段号 += 1;
            end_jumps.push(self.emit(op::JUMP, Some(n), 0, 0, 0));
            let here = self.here();
            self.patch(jf, here, 'a');
        }
        let orelse = nf(n, "orelse");
        if !is_null(orelse) {
            // ⚠️ `否则` 也是**一段块**（段号 = 分支个数），与 `collect_stmt` 的
            //    `"If"` 分支逐条对应。漏了这里就会出现「`否则` 里 `令` 的名字
            //    块外还读得到」—— 而 Python 前端那边是对的（判据一比就分叉）。
            let 块号 = self.节点块.get(&(行, 列, 段号)).copied();
            self.进块号(块号);
            self.compile_body(as_list(orelse));
            self.出块号(块号);
        }
        let end = self.here();
        for j in end_jumps {
            self.patch(j, end, 'a');
        }
    }

    // -- M231：块级作用域的三个小动作 ------------------------------------

    fn 进块(&mut self, n: &Node) {
        let (行, 列) = jpos(n);
        let 块号 = self.节点块.get(&(行, 列, -1)).copied();
        self.进块号(块号);
    }

    /// **M231 完整版**：按**块号**压栈（`如果` 的分支 / `尝试` 的各段用它 ——
    /// 那几段没有自己的 AST 节点，挂不了位置）。
    fn 进块号(&mut self, 块号: Option<usize>) {
        let 体内 = 块号.map(|i| self.块[i].0.clone()).unwrap_or_default();
        self.块栈.push(体内);
    }

    /// 按块号弹栈（与 `进块号` 配对）。
    fn 出块号(&mut self, 块号: Option<usize>) {
        self.块栈.pop();
        if let Some(i) = 块号 {
            for nm in self.块[i].1.clone() {
                self.已退出块.insert(nm);
            }
        }
    }

    fn 出块(&mut self, n: &Node) {
        // 记的是「本块**引入**」的名字（只含外层本来没有的）——
        // `_块内绑定` 里还有「外层已有的循环变量」，它们循环外照样该能读。
        let (行, 列) = jpos(n);
        let 块号 = self.节点块.get(&(行, 列, -1)).copied();
        self.出块号(块号);
    }

    /// 循环体开头「重建单元」：只对**被闭包捕获的**（`cellvars` 里的）发。
    fn 发新建单元(&mut self, n: &Node) {
        let (行, 列) = jpos(n);
        let Some(i) = self.节点块.get(&(行, 列, -1)).copied() else { return };
        let 体内 = self.块[i].0.clone();
        let mut 要发: Vec<i64> = Vec::new();
        for nm in 体内 {
            let sc = &self.scopes[self.scope];
            if sc.cellvars.contains(&nm) {
                要发.push(sc.cell_index(&nm));
            }
        }
        for a in 要发 {
            self.emit(op::NEW_CELL, Some(n), a, 0, 0);
        }
    }

    fn c_for(&mut self, n: &Node) {
        let target = nf(n, "target");
        let id = as_jstr(nf(node_of(target).unwrap(), "id")).to_string();
        self.compile_expr(nf(n, "iter"));
        self.emit(op::GET_ITER, Some(n), 0, 0, 0);
        let setup = self.emit(op::SETUP_LOOP, Some(n), 0, 0, 0);
        let top = self.here();
        let patch_top = self.emit(op::FOR_ITER, Some(n), 0, 0, 0);
        // 🔴 M231：**先重建单元，再存循环变量** —— 顺序反了就把这一轮的值写进
        //    上一轮的单元，闭包抓到的还是最后一轮（改了等于没改）。
        self.发新建单元(n);
        self.store_name(&id, Some(n));
        self.进块(n);
        self.compile_body(as_list(nf(n, "body")));
        self.出块(n);
        self.emit(op::JUMP, Some(n), top, 0, 0);
        // 迭代结束：FOR_ITER 已弹出迭代器
        let exit_iter = self.here();
        self.emit(op::POP_BLOCK, Some(n), 0, 0, 0);
        let end_jump = self.emit(op::JUMP, Some(n), 0, 0, 0);
        // 中断：栈被回退到 SETUP_LOOP 处（迭代器还在），手动弹出
        let cleanup = self.here();
        self.emit(op::POP_TOP, Some(n), 0, 0, 0);
        self.emit(op::POP_BLOCK, Some(n), 0, 0, 0);
        let end = self.here();
        self.patch(patch_top, exit_iter, 'a');
        self.patch(end_jump, end, 'a');
        self.patch(setup, top, 'a');        // 继续 → 回到 FOR_ITER
        self.patch(setup, cleanup, 'b');    // 中断 → 清理后出循环
    }

    fn c_loop(&mut self, n: &Node) {
        let slot = self.new_tmp();
        self.compile_expr(nf(n, "times"));
        self.emit(op::LOOP_SETUP, Some(n), slot, 0, 0);
        let setup = self.emit(op::SETUP_LOOP, Some(n), 0, 0, 0);
        let top = self.here();
        self.emit(op::LOAD_FAST, Some(n), slot, 0, 0);
        let c0 = self.const_idx(Const::Int(0));
        self.emit(op::LOAD_CONST, Some(n), c0, 0, 0);
        self.emit(op::COMPARE, Some(n), op::CMPOP_GT, 0, 0);
        let to_exit = self.emit(op::POP_JUMP_IF_FALSE, Some(n), 0, 0, 0);
        // M231：每轮开头重建被捕获变量的单元
        self.发新建单元(n);
        self.进块(n);
        self.compile_body(as_list(nf(n, "body")));
        self.出块(n);
        let cont = self.here();
        self.emit(op::LOAD_FAST, Some(n), slot, 0, 0);
        let c1 = self.const_idx(Const::Int(1));
        self.emit(op::LOAD_CONST, Some(n), c1, 0, 0);
        self.emit(op::BIN_OP, Some(n), op::BINOP_SUB, 0, 0);
        self.emit(op::STORE_FAST, Some(n), slot, 0, 0);
        self.emit(op::JUMP, Some(n), top, 0, 0);
        let exit_at = self.here();
        self.emit(op::POP_BLOCK, Some(n), 0, 0, 0);
        self.patch(to_exit, exit_at, 'a');
        self.patch(setup, cont, 'a');
        self.patch(setup, exit_at, 'b');
    }

    fn c_while(&mut self, n: &Node) {
        let setup = self.emit(op::SETUP_LOOP, Some(n), 0, 0, 0);
        let top = self.here();
        self.compile_expr(nf(n, "test"));
        let to_exit = self.emit(op::POP_JUMP_IF_FALSE, Some(n), 0, 0, 0);
        // M231：同 c_loop
        self.发新建单元(n);
        self.进块(n);
        self.compile_body(as_list(nf(n, "body")));
        self.出块(n);
        self.emit(op::JUMP, Some(n), top, 0, 0);
        let exit_at = self.here();
        self.emit(op::POP_BLOCK, Some(n), 0, 0, 0);
        self.patch(to_exit, exit_at, 'a');
        self.patch(setup, top, 'a');
        self.patch(setup, exit_at, 'b');
    }

    /// 把 FuncDef / Lambda 编译成**一个留在栈上的函数对象**。
    fn emit_function_object(&mut self, n: &Node) {
        let sub = *self.func_scopes.get(&nid(n)).expect("函数作用域");
        let code = self.make_code(n, sub);
        let code_idx = self.m.codes.len();
        self.m.codes.push(code);

        // 闭包：按子作用域 freevars 顺序，从当前帧取单元
        let freevars = self.m.codes[code_idx].freevars.clone();
        let cur = self.scope;
        for name in &freevars {
            let idx = self.scopes[cur].cell_index(name);
            self.emit(op::LOAD_CELL, Some(n), idx, 0, 0);
        }
        // 默认参数：在定义处作用域求值，压栈（M7）
        let mut ndefaults = 0i64;
        for d in as_list(nf(n, "defaults")) {
            if !is_null(d) {
                self.compile_expr(d);
                ndefaults += 1;
            }
        }
        self.emit(op::MAKE_FUNCTION, Some(n), code_idx as i64,
                  freevars.len() as i64, ndefaults);

        // 进入函数体继续发射
        let sub_code = std::mem::take(&mut self.m.codes[code_idx]);
        let saved_code = std::mem::replace(&mut self.code, sub_code);
        let saved_scope = self.scope;
        // M231：函数是**新的块边界** —— 里面/外面的「已退出块」互不相干
        let saved_块栈 = std::mem::take(&mut self.块栈);
        let saved_已退出 = std::mem::take(&mut self.已退出块);
        self.scope = sub;
        self.c_check_annotations(n);
        self.compile_body(as_list(nf(n, "body")));
        // 隐式「返回 空」：与树遍历一致（exec_block 跑完返回 None）
        let none_i = self.const_idx(Const::None);
        self.emit(op::LOAD_CONST, Some(n), none_i, 0, 0);
        self.emit(op::RETURN, Some(n), 0, 0, 0);
        let done = std::mem::replace(&mut self.code, saved_code);
        self.m.codes[code_idx] = done;
        self.scope = saved_scope;
        self.块栈 = saved_块栈;
        self.已退出块 = saved_已退出;
    }

    fn c_funcdef(&mut self, n: &Node) {
        self.emit_function_object(n);
        let name = as_jstr(nf(n, "name")).to_string();
        self.store_name(&name, Some(n));
    }

    /// M320：`记录 点：` —— 栈 [记录名, 字段名×n, 默认值×d] → BUILD_RECORD n, 必填数
    fn c_recorddef(&mut self, n: &Node) {
        let name = as_jstr(nf(n, "name")).to_string();
        let ci = self.const_idx(Const::Str(name.clone()));
        self.emit(op::LOAD_CONST, Some(n), ci, 0, 0);
        let fields = as_list(nf(n, "fields"));
        let mut n_required = 0i64;
        let mut defaults: Vec<J> = Vec::new();
        for f in fields {
            let items = match f {
                J::List(v) => v,
                _ => continue,
            };
            let fname = items.first().map(as_jstr).unwrap_or("").to_string();
            let ci = self.const_idx(Const::Str(fname));
            self.emit(op::LOAD_CONST, Some(n), ci, 0, 0);
            match items.get(1) {
                None => n_required += 1,
                Some(J::Null) => n_required += 1,
                Some(d) => defaults.push(d.clone()),
            }
        }
        for d in &defaults {
            self.compile_expr(d);
        }
        self.emit(op::BUILD_RECORD, Some(n), fields.len() as i64, n_required, 0);
        self.store_name(&name, Some(n));
    }

    fn c_classdef(&mut self, n: &Node) {
        // 类定义本身也是一条语句，先占一条指令（见 Python 侧的长注释）
        let (nl, nc) = jpos(n);
        self.emit_nop(nl, nc);
        let base = nf(n, "base");
        if !is_null(base) {
            let b = as_jstr(base).to_string();
            self.load_name(&b, Some(n));
        }

        let mut n_methods = 0i64;
        // 类变量：(属性名, 槽位, 行, 列) —— 值先算好，最后挂上
        let mut value_slots: Vec<(String, i64, i64, i64)> = Vec::new();
        for node in as_list(nf(n, "body")) {
            let m = match node_of(node) {
                Some(m) => m,
                None => continue,
            };
            match m.kind {
                "Pass" => {
                    let (l, c) = jpos(m);
                    self.emit_nop(l, c);
                }
                "Assign" => {
                    let start = self.code.instrs.len();
                    let slot = self.new_tmp();
                    self.compile_expr(nf(m, "value"));
                    self.emit(op::STORE_FAST, Some(m), slot, 0, 0);
                    let attr = as_jstr(nf(node_of(nf(m, "target")).unwrap(), "id"))
                        .to_string();
                    let (l, c) = jpos(m);
                    value_slots.push((attr, slot, l, c));
                    self.mark_start(start, jline(m));
                }
                "FuncDef" => {
                    let start = self.code.instrs.len();
                    let sub = *self.func_scopes.get(&nid(m)).expect("方法作用域");
                    let code = self.make_code(m, sub);
                    let code_idx = self.m.codes.len();
                    self.m.codes.push(code);
                    let freevars = self.m.codes[code_idx].freevars.clone();
                    let cur = self.scope;
                    for name in &freevars {
                        let idx = self.scopes[cur].cell_index(name);
                        self.emit(op::LOAD_CELL, Some(m), idx, 0, 0);
                    }
                    let mut ndefaults = 0i64;
                    for d in as_list(nf(m, "defaults")) {
                        if !is_null(d) {
                            self.compile_expr(d);
                            ndefaults += 1;
                        }
                    }
                    self.emit(op::MAKE_FUNCTION, Some(m), code_idx as i64,
                              freevars.len() as i64, ndefaults);
                    n_methods += 1;
                    // 进入方法体继续发射
                    let sub_code = std::mem::take(&mut self.m.codes[code_idx]);
                    let saved_code = std::mem::replace(&mut self.code, sub_code);
                    let saved_scope = self.scope;
                    let saved_块栈 = std::mem::take(&mut self.块栈);
                    let saved_已退出 = std::mem::take(&mut self.已退出块);
                    self.scope = sub;
                    self.c_check_annotations(m);
                    self.compile_body(as_list(nf(m, "body")));
                    let none_i = self.const_idx(Const::None);
                    self.emit(op::LOAD_CONST, Some(m), none_i, 0, 0);
                    self.emit(op::RETURN, Some(m), 0, 0, 0);
                    let done = std::mem::replace(&mut self.code, saved_code);
                    self.m.codes[code_idx] = done;
                    self.scope = saved_scope;
                    self.块栈 = saved_块栈;
                    self.已退出块 = saved_已退出;
                    self.mark_start(start, jline(m));
                }
                _ => {}
            }
        }

        // 栈 [基类?, 方法..., 类名] → 类
        let cname = as_jstr(nf(n, "name")).to_string();
        let ci = self.const_idx(Const::Str(cname));
        self.emit(op::LOAD_CONST, Some(n), ci, 0, 0);
        let has_base = if is_null(nf(n, "base")) { 0 } else { 1 };
        self.emit(op::BUILD_CLASS, Some(n), n_methods, has_base, 0);

        // 类变量：类造好后逐个挂上
        for (attr, slot, l, c) in value_slots {
            self.push_instr(op::DUP_TOP, 0, 0, 0, l, c);
            self.push_instr(op::LOAD_FAST, slot, 0, 0, l, c);
            let ni = self.name_idx(&attr);
            self.push_instr(op::SET_ATTR, ni, 0, 0, l, c);
        }
        let name = as_jstr(nf(n, "name")).to_string();
        self.store_name(&name, Some(n));
    }

    /// 在函数体最前面发射「按类型标注校验实参」（M24.3）。
    fn c_check_annotations(&mut self, n: &Node) {
        let anns = as_list(nf(n, "annotations"));
        if anns.is_empty() {
            return;
        }
        let params = str_list(nf(n, "params"));
        let checked: Vec<(usize, String)> = anns
            .iter()
            .enumerate()
            .filter(|(_, a)| !is_null(a) && !as_jstr(a).is_empty())
            .map(|(i, a)| (i, as_jstr(a).to_string()))
            .collect();
        if checked.is_empty() {
            return;
        }

        self.load_name("检查实参", Some(n));
        // 扁平描述：[参数名, 类型名, …]
        for (i, name) in &checked {
            let p = params[*i].clone();
            let ci = self.const_idx(Const::Str(p));
            self.emit(op::LOAD_CONST, Some(n), ci, 0, 0);
            let ci2 = self.const_idx(Const::Str(name.clone()));
            self.emit(op::LOAD_CONST, Some(n), ci2, 0, 0);
        }
        self.emit(op::BUILD_LIST, Some(n), (checked.len() * 2) as i64, 0, 0);
        // 实参值列表（顺序与描述一致）
        for (i, _) in &checked {
            let p = params[*i].clone();
            self.load_name(&p, Some(n));
        }
        self.emit(op::BUILD_LIST, Some(n), checked.len() as i64, 0, 0);
        let fname = as_jstr(nf(n, "name")).to_string();
        let ci3 = self.const_idx(Const::Str(fname));
        self.emit(op::LOAD_CONST, Some(n), ci3, 0, 0);
        self.emit(op::CALL, Some(n), 3, -1, 0);
        self.emit(op::POP_TOP, Some(n), 0, 0, 0);
    }

    fn make_code(&mut self, n: &Node, scope: usize) -> Code {
        let cellnames: Vec<String> = self.scopes[scope].cellvars.iter().cloned().collect();
        let cellset: BTreeSet<String> = cellnames.iter().cloned().collect();
        let params = str_list(nf(n, "params"));

        let mut locals_ordered: Vec<String> =
            params.iter().filter(|p| !cellset.contains(*p)).cloned().collect();
        let params_set: BTreeSet<String> = params.iter().cloned().collect();
        let rest: Vec<String> = self.scopes[scope]
            .bound
            .iter()
            .filter(|b| !cellset.contains(*b) && !params_set.contains(*b))
            .cloned()
            .collect();
        locals_ordered.extend(rest);

        // 参数槽位映射：被捕获的参数进闭包单元，其余按出现顺序占局部槽
        let mut param_local: Vec<i64> = Vec::new();
        let mut param_cell: Vec<i64> = Vec::new();
        let mut slot = 0i64;
        for p in &params {
            if cellset.contains(p) {
                param_local.push(-1);
                param_cell.push(cellnames.iter().position(|x| x == p).unwrap() as i64);
            } else {
                param_local.push(slot);
                param_cell.push(-1);
                slot += 1;
            }
        }

        // 「本函数赋过值、外层也有同名变量」的槽位提示
        let slot_of: HashMap<String, i64> = locals_ordered
            .iter()
            .enumerate()
            .map(|(i, x)| (x.clone(), i as i64))
            .collect();
        let mut outer_bound: BTreeSet<String> = BTreeSet::new();
        let mut e = self.scopes[scope].parent;
        while let Some(cur) = e {
            outer_bound.extend(self.scopes[cur].bound.iter().cloned());
            outer_bound.extend(self.scopes[cur].cellvars.iter().cloned());
            e = self.scopes[cur].parent;
        }
        let mut shadowed: Vec<String> = locals_ordered
            .iter()
            .filter(|x| outer_bound.contains(*x))
            .cloned()
            .collect();
        for x in cellset.iter() {
            if outer_bound.contains(x) && !shadowed.contains(x) {
                shadowed.push(x.clone());
            }
        }
        shadowed.sort();
        let mut local_hints: Vec<(i64, String)> = Vec::new();
        for name in shadowed {
            if let Some(s) = slot_of.get(&name) {
                local_hints.push((*s, UNBOUND_SHADOW_HINT.replace("{name}", &name)));
            }
        }

        let param_kind = {
            let k = int_list(nf(n, "param_kind"));
            if k.is_empty() {
                vec![op::PARAM_NORMAL; params.len()]
            } else {
                k
            }
        };
        let firstlineno = match nf(n, "line") {
            J::Int(i) => *i,
            _ => 1,
        };
        let freevars: Vec<String> = self.scopes[scope].freevars.iter().cloned().collect();

        // ⚠️ `param_idx` 必须**在这里**登记进名字表 —— Python 的 `_make_code`
        // 就是在这个时机调 `self.name_idx(p)` 的，而它会改变 names 的**顺序**。
        // 挪到后面补算，产物就不再逐字节相同。
        let param_idx: Vec<i64> = params.iter().map(|p| self.name_idx(p)).collect();
        // M369：标注（不进序列化；AOT 标注提示用）—— 必须在 `params` 被 move 前进 Code 前算好
        let annotations_vec: Vec<String> = (0..params.len()).map(|i| {
            match as_list(nf(n, "annotations")).get(i) {
                Some(J::Str(s)) => s.clone(),
                _ => String::new(),
            }
        }).collect();
        let returns_str = match nf(n, "returns") {
            J::Str(s) => s.clone(),
            _ => String::new(),
        };

        Code {
            name: as_jstr(nf(n, "name")).to_string(),
            params,
            param_idx,
            param_local,
            param_cell,
            param_kind,
            instrs: Vec::new(),
            nlocals: locals_ordered.len() as i64,
            local_names: locals_ordered,
            cellvars: cellnames,
            freevars,
            local_hints,
            firstlineno,
            // M199 / E5：包内函数由 `localpkg` 在 AST 上打好标记，这里照抄。
            // 入口脚本的节点没有这两个字段 ⇒ 空串，渲染时退回模块文件名。
            src_file: {
                if std::env::var("JISHI_DBG_E5").is_ok() {
                    eprintln!("[E5-code] name={} 字段={:?}", as_jstr(nf(n, "name")),
                              n.fields.iter().map(|(k, _)| *k).collect::<Vec<_>>());
                }
                as_jstr(nf(n, "__src_file")).to_string()
            },
            src_start: match nf(n, "__src_start") { J::Int(i) => *i, _ => 0 },
            annotations: annotations_vec,
            returns: returns_str,
        }
    }

    fn c_import(&mut self, n: &Node) {
        let alias = as_jstr(nf(n, "alias")).to_string();
        let mut alias_i = -1i64;
        if !alias.is_empty() {
            alias_i = self.name_idx(&alias);
        }
        // b 编码导入来源：0=标准库 1=python 2=本地包
        let src = if as_bool(nf(n, "from_python")) {
            1
        } else if as_bool(nf(n, "from_local")) {
            2
        } else {
            0
        };
        let name = as_jstr(nf(n, "name")).to_string();
        let ni = self.name_idx(&name);
        self.emit(op::IMPORT, Some(n), ni, src, alias_i);
        let bind = if alias.is_empty() { name } else { alias };
        self.store_name(&bind, Some(n));
        // 🔴 **M277**：只记**标准库**（`src == 0`）—— python 模块 / 本地包的成员表
        // 编译期不可靠，查它们会误报（与 Python 前端同口径）。
        if src == 0 {
            self.模块名们.insert(bind.clone());
        }
    }

    fn c_try(&mut self, n: &Node) {
        // 🔴 **M231 完整版**：`尝试` 体 / 每个 `捕获` 体 / `最终` 体**各是一个块**。
        //    段号约定：0 = 尝试体，1..=n = 第 n 个捕获体，-2 = 最终体
        //    （与 `collect_stmt` 的 `"Try"` 分支逐条对应）。
        let (行, 列) = jpos(n);
        let setup = self.emit(op::SETUP_TRY, Some(n), 0, 0, 0);
        let 尝试块 = self.节点块.get(&(行, 列, 0)).copied();
        self.进块号(尝试块);
        self.compile_body(as_list(nf(n, "body")));
        self.出块号(尝试块);
        self.emit(op::POP_TRY, Some(n), 0, 0, 0);
        let to_fin = self.emit(op::JUMP, Some(n), 0, 0, 0);   // 正常路径 → fin_start

        let fin = nf(n, "finalbody");
        let has_fin = !is_null(fin);

        let catch_at = self.here();
        let to_reraise = self.emit(op::CHECK_SIGNAL, Some(n), 0, 0, 0);
        let mut handler_done: Vec<i64> = Vec::new();
        // ⚠️ **内层 SETUP_TRY 覆盖捕获体**（R6 收口，D73 §五，与 Python `_c_try` 逐字同源）：
        // 异常分发到 catch 时外层 SETUP_TRY 已被弹掉，捕获体里 `返回`/`中断`/`继续` 会
        // 跳过 finally；给捕获体再包一层只有 finally 的 handler（catch_ip=catch_body_err）。
        let mut inner_setups: Vec<i64> = Vec::new();
        for (捕序, h) in as_list(nf(n, "handlers")).into_iter().enumerate() {
            let hn = match node_of(&h) {
                Some(x) => x,
                None => continue,
            };
            let ty = nf(hn, "type");
            let hname = as_jstr(nf(hn, "name")).to_string();
            let mut to_next: Option<i64> = None;
            if !is_null(ty) {
                // ⚠️ 这里**不能**先 DUP_TOP（2026-09-26 修过的坑，见 Python 侧注释）
                self.compile_expr(ty);                              // [err, cond]
                self.emit(op::MATCH_EXC, Some(hn), 0, 0, 0);         // [err, bool]
                to_next = Some(self.emit(op::POP_JUMP_IF_FALSE, Some(hn), 0, 0, 0));
                if !hname.is_empty() {
                    self.store_name(&hname, Some(hn));
                } else {
                    self.emit(op::POP_TOP, Some(hn), 0, 0, 0);
                }
            } else {
                // 裸捕获：全接（信号已被 CHECK_SIGNAL 排除在 reraise）
                if !hname.is_empty() {
                    self.store_name(&hname, Some(hn));
                } else {
                    self.emit(op::POP_TOP, Some(hn), 0, 0, 0);
                }
            }
            // ⚠️ 内层 SETUP_TRY（只有带「最终」块才需要）。a/b 稍后回填。
            if has_fin {
                inner_setups.push(self.emit(op::SETUP_TRY, Some(hn), 0, 0, 0));
            }
            let 捕块 = self.节点块.get(&(行, 列, 1 + 捕序 as i64)).copied();
            self.进块号(捕块);
            self.compile_body(as_list(nf(hn, "body")));
            self.出块号(捕块);
            if has_fin {
                self.emit(op::POP_TRY, Some(hn), 0, 0, 0);
            }
            handler_done.push(self.emit(op::JUMP, Some(hn), 0, 0, 0));
            if let Some(tn) = to_next {
                let here = self.here();
                self.patch(tn, here, 'a');     // 不匹配 → 下一个捕获
            }
        }

        // 未匹配路径：执行 finally 后继续抛（栈顶的 err 由 THROW 弹出）。
        // 也是「信号（尝试体/捕获体）」的重抛入口 —— 三者都走「finally + THROW」。
        let reraise_at = self.here();
        if has_fin {
            let 终块 = self.节点块.get(&(行, 列, -2)).copied();
            self.进块号(终块);
            self.compile_body(as_list(fin));
            self.出块号(终块);
        }
        self.emit(op::THROW, Some(n), 0, 0, 0);

        // 捕获体自己抛出的新异常：直接重抛（**不跑 finally**）。只有有捕获体才有这条路。
        let mut catch_body_err: Option<i64> = None;
        let mut to_reraise2: Option<i64> = None;
        if !inner_setups.is_empty() {
            catch_body_err = Some(self.here());
            to_reraise2 = Some(self.emit(op::CHECK_SIGNAL, Some(n), 0, 0, 0));
            self.emit(op::THROW, Some(n), 0, 0, 0);   // 错误 → 直接重抛
        }

        // 正常路径的 finally
        let fin_start = self.here();
        if has_fin {
            let 终块 = self.节点块.get(&(行, 列, -2)).copied();
            self.进块号(终块);
            self.compile_body(as_list(fin));
            self.出块号(终块);
            self.emit(op::END_FINALLY, Some(n), 0, 0, 0);
        }

        // `after` = 整条 `尝试` 语句结束的位置，同时是**捕获区右边界**（M148）：
        // `catch_at <= ip < after` ⇒ 本帧此刻正在处理这次捕获到的异常。
        // 与 Python `compiler._c_try` 逐字同源（同一个 c 字段、同一条判据）。
        let after_at = self.here();

        self.patch(setup, catch_at, 'a');
        self.patch(setup, if has_fin { fin_start } else { -1 }, 'b');
        self.patch(setup, after_at, 'c');
        self.patch(to_fin, fin_start, 'a');
        self.patch(to_reraise, reraise_at, 'a');
        if let Some(j) = to_reraise2 {
            self.patch(j, reraise_at, 'a');
        }
        for j in inner_setups {
            self.patch(j, catch_body_err.unwrap(), 'a');
            self.patch(j, fin_start, 'b');
        }
        for j in handler_done {
            self.patch(j, fin_start, 'a');
        }
    }

    // -- 表达式 -------------------------------------------------------------

    fn compile_expr(&mut self, e: &J) {
        let n = match node_of(e) {
            Some(n) => n,
            None => return,
        };
        match n.kind {
            "Num" | "Str" => {
                let ci = self.const_idx(const_from_j(nf(n, "value")));
                self.emit(op::LOAD_CONST, Some(n), ci, 0, 0);
            }
            "Name" => {
                let id = as_jstr(nf(n, "id")).to_string();
                if id == "空" {
                    // 与树遍历一致：空 是常量，不走名字查找
                    let ci = self.const_idx(Const::None);
                    self.emit(op::LOAD_CONST, Some(n), ci, 0, 0);
                } else {
                    self.load_name(&id, Some(n));
                }
            }
            "List" => {
                let els = as_list(nf(n, "elements"));
                for el in els {
                    self.compile_expr(el);
                }
                self.emit(op::BUILD_LIST, Some(n), els.len() as i64, 0, 0);
            }
            "Dict" => {
                let keys = as_list(nf(n, "keys"));
                let values = as_list(nf(n, "values"));
                for (k, v) in keys.iter().zip(values.iter()) {
                    self.compile_expr(k);
                    self.compile_expr(v);
                }
                self.emit(op::BUILD_DICT, Some(n), keys.len() as i64, 0, 0);
            }
            "Comprehension" => self.c_comprehension(n),
            "BinOp" => {
                let opstr = as_jstr(nf(n, "op")).to_string();
                self.compile_expr(nf(n, "left"));
                self.compile_expr(nf(n, "right"));
                let b = op::symbol_to_binop(&opstr).expect("二元运算符");
                self.emit(op::BIN_OP, Some(n), b, 0, 0);
            }
            "UnaryOp" => {
                let opstr = as_jstr(nf(n, "op")).to_string();
                self.compile_expr(nf(n, "operand"));
                let u = op::symbol_to_unop(&opstr).expect("一元运算符");
                self.emit(op::UNARY_OP, Some(n), u, 0, 0);
            }
            "BoolOp" => self.c_boolop(n),
            // 匿名函数：函数对象直接留在栈上当表达式结果
            "Lambda" => self.emit_function_object(n),
            "Compare" => self.c_compare(n),
            "Call" => self.c_call(n),
            "Attr" => {
                let attr = as_jstr(nf(n, "attr")).to_string();
                // ⚠️ **M277 不在这一层查成员表**。
                //
                // 「模块成员拼错」的检查在 **`crate::checker`**（静态检查）和
                // `oracle/jishi/compiler.py`（`jishi check`）两处做。
                //
                // 为什么不在前端：`jishi-frontend` 是**独立 crate**，拿不到
                // `rust/src/stdlib_sigs.rs`（成员表在那儿）。硬要拿就得把
                // 整张表复制一份 —— 那正是「两份清单各自漂移」的老毛病。
                // 而这里不加也不影响：`jishi 源码静态检查` 和 `check_program`
                // 都会报，用户看到的是同一句话。
                self.compile_expr(nf(n, "obj"));
                let ni = self.name_idx(&attr);
                self.emit(op::GET_ATTR, Some(n), ni, 0, 0);
            }
            // 切片本身也是值（M24.2）：读 a[1:3] 与写 a[1:3] = … 共用这条路径
            "Slice" => self.c_slice(n, n),
            "Subscript" => {
                self.compile_expr(nf(n, "obj"));
                self.compile_expr(nf(n, "index"));
                self.emit(op::GET_ITEM, Some(n), 0, 0, 0);
            }
            _ => panic!("还不支持的表达式：{}", n.kind),
        }
    }

    fn c_slice(&mut self, s: &Node, host: &Node) {
        let mut flags = 0i64;
        let start = nf(s, "start");
        if !is_null(start) {
            self.compile_expr(start);
            flags |= 1;
        }
        let stop = nf(s, "stop");
        if !is_null(stop) {
            self.compile_expr(stop);
            flags |= 2;
        }
        let step = nf(s, "step");
        if !is_null(step) {
            self.compile_expr(step);
            flags |= 4;
        }
        self.emit(op::BUILD_SLICE, Some(host), flags, 0, 0);
    }

    fn c_boolop(&mut self, n: &Node) {
        let opstr = as_jstr(nf(n, "op")).to_string();
        // 与树遍历一致：结果一定是真/假，不是短路值本身
        let jump_op = if opstr == "与" {
            op::POP_JUMP_IF_FALSE
        } else {
            op::POP_JUMP_IF_TRUE
        };
        let values = as_list(nf(n, "values"));
        let nvals = values.len();
        let mut to_end: Vec<i64> = Vec::new();
        for v in &values[..nvals - 1] {
            self.compile_expr(v);
            to_end.push(self.emit(jump_op, node_of(v), 0, 0, 0));
        }
        self.compile_expr(&values[nvals - 1]);
        let last_jump = self.emit(jump_op, Some(n), 0, 0, 0);
        // 全部通过
        let ci = self.const_idx(Const::Bool(opstr == "与"));
        self.emit(op::LOAD_CONST, Some(n), ci, 0, 0);
        let end_jump = self.emit(op::JUMP, Some(n), 0, 0, 0);
        let short_at = self.here();
        let ci2 = self.const_idx(Const::Bool(opstr != "与"));
        self.emit(op::LOAD_CONST, Some(n), ci2, 0, 0);
        let end = self.here();
        for j in to_end {
            self.patch(j, short_at, 'a');
        }
        self.patch(last_jump, short_at, 'a');
        self.patch(end_jump, end, 'a');
    }

    fn c_compare(&mut self, n: &Node) {
        let ops = str_list(nf(n, "ops"));
        let comparators = as_list(nf(n, "comparators"));
        let nops = ops.len();
        self.compile_expr(nf(n, "left"));
        let mut short_jumps: Vec<i64> = Vec::new();
        for (i, (o, comp)) in ops.iter().zip(comparators.iter()).enumerate() {
            let last = i == nops - 1;
            self.compile_expr(comp);
            if !last {
                self.emit(op::DUP_TOP, Some(n), 0, 0, 0);
                self.emit(op::ROT_THREE, Some(n), 0, 0, 0);   // [L,R,R] → [R,L,R]
            }
            let cop = op::symbol_to_cmpop(o).expect("比较运算符");
            self.emit(op::COMPARE, Some(n), cop, 0, 0);
            if !last {
                short_jumps.push(self.emit(op::JUMP_IF_FALSE_OR_POP, Some(n), 0, 0, 0));
            }
        }
        // 走到这里说明每一对都成立，栈顶就是最终布尔值
        if !short_jumps.is_empty() {
            let end_jump = self.emit(op::JUMP, Some(n), 0, 0, 0);
            // 短路出口：栈上是 [中间值, 假] → 交换后丢掉中间值，只留「假」
            let short_at = self.here();
            self.emit(op::ROT_TWO, Some(n), 0, 0, 0);
            self.emit(op::POP_TOP, Some(n), 0, 0, 0);
            let end = self.here();
            for j in short_jumps {
                self.patch(j, short_at, 'a');
            }
            self.patch(end_jump, end, 'a');
        }
    }

    fn c_call(&mut self, n: &Node) {
        let func = nf(n, "func");
        let args = as_list(nf(n, "args"));
        let keywords = as_list(nf(n, "keywords"));
        // 🔴 **M240 / W8**：`是实例(值, 字典)` —— 第二参写**内建类型名**（不带引号）
        // 且这个名字当前**没绑定**时，编成字符串常量（等价 `是实例(值, "字典")`）。
        // 三处实现（本处 + `oracle/jishi/compiler.py::_c_call` + 树遍历 `_eval_call`），
        // 缺一处就有一个执行器报 E0301。⚠️ 已绑定的照旧（用户真写了 `令 字典 = …` 以变量为准）。
        if kd(func) == "Name" && as_jstr(nf(node_of(func).unwrap(), "id")) == "是实例"
            && args.len() == 2 && keywords.is_empty() && kd(&args[1]) == "Name"
        {
            let 名 = as_jstr(nf(node_of(&args[1]).unwrap(), "id")).to_string();
            if 是内建类型名(&名) && !self.scopes[self.scope].bound.contains(&名) {
                self.compile_expr(func);
                self.compile_expr(&args[0]);
                let ci = self.const_idx(Const::Str(名));
                self.emit(op::LOAD_CONST, node_of(&args[1]), ci, 0, 0);
                self.emit(op::CALL, Some(n), 2, -1, 0);
                return;
            }
        }
        // M11 优化：X.追加(单参数) → LIST_APPEND 指令
        if keywords.is_empty() && args.len() == 1 && kd(func) == "Attr" {
            let f = node_of(func).unwrap();
            if as_jstr(nf(f, "attr")) == "追加" {
                self.compile_expr(nf(f, "obj"));
                self.compile_expr(&args[0]);
                self.emit(op::LIST_APPEND, Some(n), 0, 0, 0);
                return;
            }
        }
        // M287：`fuse_method_call` / `METHOD_CALL` 已随 C VM 退役删掉 ——
        // `X.方法(实参)` 一律走下面的 `GET_ATTR` + `CALL`（语义相同）。
        self.compile_expr(func);
        for a in args {
            self.compile_expr(a);
        }
        let mut kw_i = -1i64;
        if !keywords.is_empty() {
            let names: Vec<String> = keywords
                .iter()
                .map(|k| {
                    let pair = as_list(k);
                    if pair.is_empty() {
                        String::new()
                    } else {
                        as_jstr(&pair[0]).to_string()
                    }
                })
                .collect();
            kw_i = self.kw_idx(names);
            for k in keywords {
                let pair = as_list(k);
                if pair.len() >= 2 {
                    self.compile_expr(&pair[1]);
                }
            }
        }
        self.emit(op::CALL, Some(n), args.len() as i64, kw_i, 0);
    }

    fn c_comprehension(&mut self, n: &Node) {
        let tmp = self.new_tmp();
        let kind = as_jstr(nf(n, "kind")).to_string();
        if kind == "list" {
            self.emit(op::BUILD_LIST, Some(n), 0, 0, 0);
        } else {
            self.emit(op::BUILD_DICT, Some(n), 0, 0, 0);
        }
        self.emit(op::STORE_FAST, Some(n), tmp, 0, 0);

        // 迭代
        self.compile_expr(nf(n, "iter"));
        self.emit(op::GET_ITER, Some(n), 0, 0, 0);
        let top = self.here();
        let patch_exit = self.emit(op::FOR_ITER, Some(n), 0, 0, 0);
        let target = nf(n, "target");
        let tname = as_jstr(nf(node_of(target).unwrap(), "id")).to_string();
        self.store_name(&tname, node_of(target));

        // 条件（可选）
        let mut skip: Option<i64> = None;
        let cond = nf(n, "condition");
        if !is_null(cond) {
            self.compile_expr(cond);
            skip = Some(self.emit(op::POP_JUMP_IF_FALSE, node_of(cond), 0, 0, 0));
        }

        // 追加元素
        if kind == "list" {
            self.emit(op::LOAD_FAST, Some(n), tmp, 0, 0);
            let ni = self.name_idx("追加");
            self.emit(op::GET_ATTR, Some(n), ni, 0, 0);
            self.compile_expr(nf(n, "elt"));
            self.emit(op::CALL, Some(n), 1, -1, 0);
            self.emit(op::POP_TOP, Some(n), 0, 0, 0);     // 追加返回 空，丢弃
        } else {
            self.emit(op::LOAD_FAST, Some(n), tmp, 0, 0);
            self.compile_expr(nf(n, "key"));
            self.compile_expr(nf(n, "value"));
            self.emit(op::SET_ITEM, Some(n), 0, 0, 0);
        }

        let cont = self.here();
        if let Some(sk) = skip {
            self.patch(sk, cont, 'a');
        }
        self.emit(op::JUMP, Some(n), top, 0, 0);

        let exit_at = self.here();
        self.patch(patch_exit, exit_at, 'a');
        self.emit(op::LOAD_FAST, Some(n), tmp, 0, 0);     // 结果入栈
    }
}

// ---------------------------------------------------------------------------
// 常量：AST 字面量 → 常量池项
// ---------------------------------------------------------------------------

fn const_from_j(v: &J) -> Const {
    match v {
        J::Null => Const::None,
        J::Bool(b) => Const::Bool(*b),
        J::Int(i) => Const::Int(*i),
        J::Big(s) => Const::Big(s.clone()),
        J::Float(f) => Const::Float(*f),
        J::Str(s) => Const::Str(s.clone()),
        // 到不了（Num/Str 的 value 一定是标量）。真到了就当场炸 ——
        // 常量池出现非标量是编译器 bug，静默塞个空值进去最难查。
        J::List(_) | J::Node(_) => panic!("常量池里出现了非标量值"),
    }
}

// ---------------------------------------------------------------------------
// 对外入口
// ---------------------------------------------------------------------------

/// AST（`parser::J` 的 Program 节点）→ `Module`。
///
/// `lib_dir` 是「用基石写的标准库」目录（`jishi/stdlib-jishi/`）—— 由 Python
/// 侧传进来（Rust 侧不该去猜包在哪）。传 `None` 表示**关掉基石库层**。
pub fn compile_program(program: &Node, filename: &str,
                       lib_dir: Option<&str>) -> Module {
    // M52：先把「用基石写的标准库」展开进本程序
    let expanded = jishilib::expand(program, lib_dir, filename);
    compile_expanded(&expanded, filename)
}

/// 同 [`compile_program`]，但基石库层的源码**是编进来的那份**（`(模块名, 源码)`）。
///
/// M202b：Rust 宿主是单二进制分发，旁边不放 `.jsh`。`数据库` 搬成 `.jsh` 之后
/// 没有原生实现了 —— 与其再写一份 Rust，不如把同一份源码嵌进二进制（`rust/build.rs`
/// 生成那张表）。展开逻辑与 Python 侧完全同一份（[`jishilib::expand_embedded`]）。
pub fn compile_program_embedded(program: &Node, filename: &str,
                                模块们: &[(&str, &str)]) -> Module {
    let expanded = jishilib::expand_embedded(program, 模块们, filename);
    compile_expanded(&expanded, filename)
}

fn compile_expanded(expanded: &Node, filename: &str) -> Module {

    let m = Module {
        filename: filename.to_string(),
        codes: vec![Code {
            name: "<模块>".to_string(),
            firstlineno: 1,
            ..Default::default()
        }],
        ..Default::default()
    };

    let mut c = Collector {
        scopes: Vec::new(),
        func_scopes: HashMap::new(),
        块: Vec::new(),
        节点块: HashMap::new(),
    };
    let root = c.add(ScopeKind::Module, "<模块>", None);
    collect_stmts(as_list(nf(&expanded, "body")), root, &mut c, None);
    // M210 / A2：`全局` 声明的名字**不进局部**（模块作用域摘不摘都一样，
    // 那里的 bound 本来就是「全局」；但摘掉也不会错，统一处理更省心）。
    for sc in c.scopes.iter_mut() {
        if !sc.globals.is_empty() {
            let g = sc.globals.clone();
            for name in g.iter() {
                sc.bound.remove(name);
                sc.cellvars.remove(name);
            }
        }
    }
    resolve(&mut c.scopes, root);

    // ⚠️ **绝不能把 body 克隆出来再编**：`func_scopes` 的键是节点地址，
    // 克隆一份就是另一批地址，`emit_function_object` 会当场找不到作用域
    // （第一版就是这么炸的）。`expanded` 必须活到编译结束。
    let mut em = Emitter::new(m, &c.scopes, &c.func_scopes, root,
                              &c.块, &c.节点块);
    // 🔴 **M231**：模块级 code 也要记单元表 —— 顶层循环体里被闭包捕获的名字
    // （D1 的原例就是顶层循环）在这边是**单元**，不是全局。
    em.m.codes[0].cellvars = c.scopes[root].cells_own();
    em.m.codes[0].freevars = c.scopes[root].freevars.iter().cloned().collect();
    let main_code = std::mem::take(&mut em.m.codes[0]);
    em.code = main_code;
    em.compile_body(as_list(nf(&expanded, "body")));
    em.emit(op::HALT, None, 0, 0, 0);
    let done = std::mem::take(&mut em.code);
    em.m.codes[0] = done;
    em.m.main = 0;
    // 🔴 **M247（P1 超指令）**：与 Python 侧 `compiler.py::_融合超指令` **同口径**。
    // conformance 的 `bytecode.checksum` 逐字比两个前端的产物 —— 只在一侧融合
    // 就是 49 条语料红（实测）。
    // ⚠️ M247 超指令**默认关**（开关见 `oracle/jishi/compiler.py::启用超指令`）：
    // JIT 的指令白名单还不认 `BIN_FF`/`BIN_FC`，开了会让那几个循环不再被 JIT 编译。
    if 启用超指令 {
        融合超指令(&mut em.m);
        // M295：设值超指令要看**融合后**的指令（值那一条常是 `BIN_GC`）——
        // 与 Python 侧 `_融合设值` 同口径（conformance 逐字比两个前端的产物）。
        for code in em.m.codes.iter_mut() {
            融合设值(code);
        }
        // M322：无参方法调用 `LOAD_x + GET_ATTR + CALL 0` 合一（与 Python 侧同口径）
        for code in em.m.codes.iter_mut() {
            融合方法调用(code);
        }
    }
    em.m
}

/// 与 `compiler.py::启用超指令` **同值**（conformance 的 `bytecode.checksum` 逐字比）。
const 启用超指令: bool = true;

/// 字段是「代码下标」的指令 —— 融合后要按映射表改。
/// ⚠️ 与 `compiler.py::_跳转字段` **必须一一对应**，漏一个就跳错地方（静默）。
fn 跳转字段(op: i64) -> &'static [usize] {
    match op {
        op::JUMP | op::POP_JUMP_IF_FALSE | op::POP_JUMP_IF_TRUE
        | op::JUMP_IF_FALSE_OR_POP | op::FOR_ITER => &[0],
        // M371：`CHECK_SIGNAL` 的 a 是信号重抛入口的代码下标（跳转目标）——
        // 漏了它，窥孔融合缩短前面指令后信号会被送到旧下标。
        // `LOOP_SETUP` 的 a 是局部槽号（不是跳转目标），原来误列在此。
        op::CHECK_SIGNAL => &[0],
        op::SETUP_LOOP | op::SETUP_TRY => &[0, 1],
        _ => &[],
    }
}

/// 窥孔融合：同一行上 `LOAD_FAST+LOAD_FAST+BIN_OP` / `LOAD_FAST+LOAD_CONST+BIN_OP` 各合一。
///
/// 🔴 **跳转必须重映射**：融合让指令变少，而跳转目标是**绝对下标**。
/// 不做这一步的症状是「程序不报错、只是跳到错的地方」。
/// `槽` 号那一格在 `位置` 之前**一定**有值了吗（与 Python 侧 `_一定已绑定` 同口径）。
///
/// 「一定」= 形参，或前面出现过写同一个槽的 `STORE_FAST`。只看线性前缀、
/// 不建控制流图 —— 判错了只会少融合几条，**不改语义**。
/// 按操作数种类分派（M247）：`LOAD_GLOBAL` 看名字下标、其余看局部槽。
fn 查已绑定(code: &Code, 指令们: &[Instr], 位置: usize, 种类: i64, 下标: i64) -> bool {
    if 种类 == op::LOAD_GLOBAL {
        return 全局一定已绑定(指令们, 位置, 下标);
    }
    一定已绑定(code, 指令们, 位置, 下标)
}

/// 顶层名字在 `位置` 之前**一定**有值了吗（M247）。
///
/// ⚠️ 保守：只认「前面出现过 `STORE_GLOBAL` 同名」。内置名也走 `LOAD_GLOBAL`，
/// 这里判断不出来 ⇒ 它们不融合（少几条收益，语义不变）。
fn 全局一定已绑定(指令们: &[Instr], 位置: usize, 名字: i64) -> bool {
    if 名字 < 0 { return false; }
    (0..位置).rev().any(|j| 指令们[j].op == op::STORE_GLOBAL && 指令们[j].a == 名字)
}

fn 一定已绑定(code: &Code, 指令们: &[Instr], 位置: usize, 槽: i64) -> bool {
    if 槽 < 0 { return false; }
    let 槽 = 槽 as usize;
    if code.param_local.iter().any(|&x| x == 槽 as i64) { return true; }
    if code.param_cell.iter().any(|&x| x == 槽 as i64) { return true; }
    (0..位置).rev().any(|j| 指令们[j].op == op::STORE_FAST && 指令们[j].a == 槽 as i64)
}

/// **M295**：`LOAD_x a + LOAD_x b + <压一条值> + SET_ITEM` ⇒ 一条。
///
/// 与 `compiler.py::_融合设值` **同口径**（两个前端的字节码要逐字节相同）。
/// 必须跑在 [`融合超指令`] 之后 —— 值那一条常常是 `BIN_GC`。
fn 融合设值(code: &mut Code) {
    let old = std::mem::take(&mut code.instrs);
    if old.len() < 4 {
        code.instrs = old;
        return;
    }
    // 🔴 窗口里任何一条都不能是**跳转目标**（与 Python 侧同口径）：
    //    条件分支会跳到 `SET_ITEM` 那一条，融合之后值那条挪了位置，
    //    跳过来就没有值可弹（症状：`遍历` 里 panic / IndexError）。
    let mut 目标集: std::collections::HashSet<i64> = std::collections::HashSet::new();
    for ins0 in &old {
        for &idx in 跳转字段(ins0.op) {
            let x = if idx == 0 { ins0.a } else { ins0.b };
            if x >= 0 { 目标集.insert(x); }
        }
    }
    let 压一条 = |op: i64| -> bool {
        op == op::LOAD_CONST || op == op::LOAD_FAST || op == op::LOAD_GLOBAL
            || op == op::BIN_FF || op == op::BIN_FC || op == op::BIN_GG || op == op::BIN_GC
    };
    let mut 新: Vec<Instr> = Vec::with_capacity(old.len());
    let mut 映: Vec<usize> = vec![0; old.len()];
    let mut i = 0usize;
    while i < old.len() {
        if i + 3 < old.len() {
            let (a, b, v, s4) = (&old[i], &old[i + 1], &old[i + 2], &old[i + 3]);
            if s4.op == op::SET_ITEM
                && !(目标集.contains(&(i as i64)) || 目标集.contains(&((i + 1) as i64))
                     || 目标集.contains(&((i + 2) as i64))
                     || 目标集.contains(&((i + 3) as i64)))
                && (a.op == op::LOAD_FAST || a.op == op::LOAD_GLOBAL)
                && b.op == a.op
                && a.line == b.line && b.line == v.line && v.line == s4.line
                && 压一条(v.op)
            {
                let 值已绑 = (v.op != op::LOAD_FAST && v.op != op::LOAD_GLOBAL)
                    || 查已绑定(code, &old, i, v.op, v.a);
                if 值已绑
                    && 查已绑定(code, &old, i, a.op, a.a)
                    && 查已绑定(code, &old, i, b.op, b.a)
                {
                    // 🔴 值那条**原样留在前面**：它自己取数（读槽/常量），
                    //    不消费栈 —— 吞掉它等于少算一次值。顺序变成
                    //    「先算值，再 SETITEM 从槽里取容器与键」，4 条 → 2 条。
                    let 局 = a.op == op::LOAD_FAST;
                    新.push(old[i + 2].clone());
                    映[i + 2] = 新.len() - 1;
                    映[i] = 新.len();
                    映[i + 1] = 新.len();
                    映[i + 3] = 新.len();
                    新.push(Instr {
                        op: if 局 { op::SETITEM_FF } else { op::SETITEM_GG },
                        a: a.a, b: b.a, c: 0,
                        // 行列取 `SET_ITEM`（「不能按下标赋值」要指方括号那一列）
                        line: s4.line, col: s4.col, stmt_line: a.stmt_line,
                    });
                    i += 4;
                    continue;
                }
            }
        }
        映[i] = 新.len();
        新.push(old[i].clone());
        i += 1;
    }
    if 新.len() == old.len() {
        code.instrs = old;
        return;
    }
    let 尾 = 新.len();
    let oldlen = old.len();
    let f = |x: i64| -> i64 {
        if x < 0 { return x; }
        if x as usize >= oldlen { return 尾 as i64; }
        映[x as usize] as i64
    };
    for ins in 新.iter_mut() {
        for &idx in 跳转字段(ins.op) {
            if idx == 0 { ins.a = f(ins.a); } else { ins.b = f(ins.b); }
        }
    }
    code.instrs = 新;
}

/// **M322**：`LOAD_x a + GET_ATTR b + CALL 0` ⇒ 一条 `CALLM_FF/GG`。
///
/// 与 `compiler.py::_融合方法调用` **同口径**（两个前端产出的字节码要逐字节相同）：
/// 只融合无参无关键字的方法调用；接收者一定已绑定；窗口内无跳转目标；同一行。
/// `c` 存原 `GET_ATTR` 的列（取属性报错定位），`line/col` 取 `CALL` 的（调用点）。
fn 融合方法调用(code: &mut Code) {
    let old = std::mem::take(&mut code.instrs);
    if old.len() < 3 {
        code.instrs = old;
        return;
    }
    let mut 目标集: std::collections::HashSet<i64> = std::collections::HashSet::new();
    for ins0 in &old {
        for &idx in 跳转字段(ins0.op) {
            let x = if idx == 0 { ins0.a } else { ins0.b };
            if x >= 0 { 目标集.insert(x); }
        }
    }
    let mut 新: Vec<Instr> = Vec::with_capacity(old.len());
    let mut 映: Vec<usize> = vec![0; old.len()];
    let mut i = 0usize;
    while i < old.len() {
        if i + 2 < old.len() {
            let (a, b, c) = (&old[i], &old[i + 1], &old[i + 2]);
            if (a.op == op::LOAD_FAST || a.op == op::LOAD_GLOBAL)
                && b.op == op::GET_ATTR
                && c.op == op::CALL && c.a == 0 && c.b == -1
                && a.line == b.line && b.line == c.line
                && !(目标集.contains(&(i as i64))
                     || 目标集.contains(&((i + 1) as i64))
                     || 目标集.contains(&((i + 2) as i64)))
                && 查已绑定(code, &old, i, a.op, a.a)
            {
                映[i] = 新.len();
                映[i + 1] = 新.len();
                映[i + 2] = 新.len();
                新.push(Instr {
                    op: if a.op == op::LOAD_FAST { op::CALLM_FF } else { op::CALLM_GG },
                    a: a.a,
                    b: b.a,
                    c: b.col,          // 原 GET_ATTR 的列（取属性报错定位）
                    line: c.line, col: c.col,   // 调用点（CALL 那一条）
                    stmt_line: a.stmt_line,
                });
                i += 3;
                continue;
            }
        }
        映[i] = 新.len();
        新.push(old[i].clone());
        i += 1;
    }
    if 新.len() == old.len() {
        code.instrs = old;
        return;
    }
    let 尾 = 新.len();
    let oldlen = old.len();
    let f = |x: i64| -> i64 {
        if x < 0 { return x; }
        if x as usize >= oldlen { return 尾 as i64; }
        映[x as usize] as i64
    };
    for ins in 新.iter_mut() {
        for &idx in 跳转字段(ins.op) {
            if idx == 0 { ins.a = f(ins.a); } else { ins.b = f(ins.b); }
        }
    }
    code.instrs = 新;
}

fn 融合超指令(m: &mut Module) {
    for code in m.codes.iter_mut() {
        let old = std::mem::take(&mut code.instrs);
        if old.len() < 3 { code.instrs = old; continue; }
        let mut 新: Vec<Instr> = Vec::with_capacity(old.len());
        let mut 映: Vec<usize> = vec![0; old.len()];
        let mut i = 0usize;
        while i < old.len() {
            if i + 2 < old.len() {
                let (a, b, c) = (&old[i], &old[i + 1], &old[i + 2]);
                if c.op == op::BIN_OP
                    && (a.op == op::LOAD_FAST || a.op == op::LOAD_GLOBAL)
                    && a.line == b.line && b.line == c.line
                {
                    let 双局 = b.op == op::LOAD_FAST
                        || (b.op == op::LOAD_GLOBAL && a.op == op::LOAD_GLOBAL);
                    let 局常 = b.op == op::LOAD_CONST;
                    // 🔴 与 Python 侧 `_查已绑定` 同口径：**可能未绑定的不融合**。
                    // 理由见那边 —— `Instr` 只有一套 line/col，`BIN_OP` 的报错
                    // 要指运算符、`LOAD_FAST`/`LOAD_GLOBAL` 的要指变量，只能保一个。
                    let 同类 = (a.op == op::LOAD_FAST && b.op == op::LOAD_FAST)
                        || (a.op == op::LOAD_GLOBAL && b.op == op::LOAD_GLOBAL);
                    let 形 = if 局常 || 同类 {
                        let 右 = if 双局 { 查已绑定(code, &old, i, b.op, b.a) } else { true };
                        let 左 = 查已绑定(code, &old, i, a.op, a.a);
                        右 && 左
                    } else {
                        false
                    };
                    if (双局 || 局常) && 形 {
                        映[i] = 新.len(); 映[i + 1] = 新.len(); 映[i + 2] = 新.len();
                        let 局 = a.op == op::LOAD_FAST;
                        新.push(Instr {
                            op: if 双局 {
                                if 局 { op::BIN_FF } else { op::BIN_GG }
                            } else if 局 { op::BIN_FC } else { op::BIN_GC },
                            a: a.a, b: b.a, c: c.a,
                            // ⚠️ `stmt_line` 取**第一条**（`a`），不是最后一条 ——
                            // 调试器按它判断断点，取错了断点会落在下一行。
                            // 行列取 `BIN_OP`（`c`）—— 与 Python 侧同口径
                            line: c.line, col: c.col, stmt_line: a.stmt_line,
                        });
                        i += 3;
                        continue;
                    }
                }
            }
            映[i] = 新.len();
            新.push(old[i].clone());
            i += 1;
        }
        if 新.len() == old.len() { code.instrs = old; continue; }
        let 尾 = 新.len();
        let oldlen = old.len();
        let f = |x: i64| -> i64 {
            if x < 0 { return x; }
            if x as usize >= oldlen { return 尾 as i64; }
            映[x as usize] as i64
        };
        for ins in 新.iter_mut() {
            for &idx in 跳转字段(ins.op) {
                if idx == 0 { ins.a = f(ins.a); } else { ins.b = f(ins.b); }
            }
        }
        code.instrs = 新;
    }
}
