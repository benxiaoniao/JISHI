//! **M296 / B2**：函数里「漏写 `令` 的赋值」的检查 —— Python 侧 `declcheck.py` 的镜像。
//!
//! ## 一件事，两份实现，允许吗
//!
//! 不允许「两份规则」，但**允许两份代码**：前端本身就有两套（`oracle/jishi/parser.py`
//! 与 `frontend/src/parser.rs`），`conformance` 拿 `ast` / `bytecode` / `diagnostics`
//! 三个阶段逐字节对拍。这里的判据同样靠对拍兜着（`tests/test_m296_missing_decl.py`
//! 用 `--frontend rust` 跑同一批语料），所以两边必须**同序、同口径、同一句话**。
//!
//! ## 规则（与 Python 侧逐条对应）
//!
//! 1. 只查**函数体**（`FUNC`）；模块顶层与类体里的裸赋值都不算错。
//! 2. 只查「到这一句为止**还没出现过**」的名字（参数 / 前面的 `令` / 遍历变量都算出现过）。
//! 3. `全局 X` 声明过的不算错（那正是「我要改顶层那个」的写法）。
//!
//! ## 为什么要读 `decl` 字段
//!
//! 解析器在 `Assign` 上记了「用户写没写 `令`」（`decl`）。**内部脱糖**造出来的
//! `Assign`（`$tmp`、`__遍历项_N__`、`用` 的上下文变量、类字段兜底…）一律
//! `decl=true` —— 它们不是用户写的，不该被要求补 `令`。

use crate::parser::{J, Node};

/// 一处「函数里漏写 `令`」。
///
/// `外层` 决定提示文案（三种本意、三种改法）：`"局部"` / `"外层函数"` / `"模块"`。
#[derive(Clone, Debug)]
pub struct 违规 {
    pub name: String,
    pub line: i64,
    pub col: i64,
    pub 外层: &'static str,
}

#[derive(PartialEq, Eq, Clone, Copy)]
enum Kind {
    Module,
    Func,
    Class,
}

struct 层 {
    kind: Kind,
    bound: std::collections::HashSet<String>,
    globals: std::collections::HashSet<String>,
}

impl 层 {
    fn new(kind: Kind) -> 层 {
        层 { kind, bound: Default::default(), globals: Default::default() }
    }
}

fn 整数(j: &J) -> Option<i64> {
    match j {
        J::Int(x) => Some(*x),
        _ => None,
    }
}

fn s_of(j: &J) -> String {
    match j {
        J::Str(x) => x.clone(),
        _ => String::new(),
    }
}

fn 字段<'a>(n: &'a Node, name: &str) -> &'a J {
    n.get(name).unwrap_or(&J::Null)
}

/// 赋值目标里的名字：`Name` 自己，或 `TargetList` 里的每一个。
fn 目标名字(n: &Node) -> Vec<&Node> {
    match 字段(n, "target") {
        J::Node(t) => match t.kind {
            "Name" => vec![t.as_ref()],
            "TargetList" => match 字段(t, "names") {
                J::List(items) => items
                    .iter()
                    .filter_map(|it| match it {
                        J::Node(x) if x.kind == "Name" => Some(x.as_ref()),
                        _ => None,
                    })
                    .collect(),
                _ => vec![],
            },
            _ => vec![],
        },
        _ => vec![],
    }
}

fn 目标名(目标: &Node) -> Vec<&Node> {
    match 目标.kind {
        "Name" => vec![目标],
        "TargetList" => match 字段(目标, "names") {
            J::List(items) => items
                .iter()
                .filter_map(|it| match it {
                    J::Node(x) if x.kind == "Name" => Some(x.as_ref()),
                    _ => None,
                })
                .collect(),
            _ => vec![],
        },
        _ => vec![],
    }
}

fn 名字id(n: &Node) -> String {
    s_of(字段(n, "id"))
}

/// **整份文件**在模块顶层绑过的名字（只给提示文案用，不参与判定）。
///
/// ⚠️ 走完整份再判：函数可能写在变量**前面**，走到哪算到哪会漏掉。
pub fn 模块级名字(program: &Node) -> std::collections::HashSet<String> {
    let mut 名 = std::collections::HashSet::new();
    let body = match 字段(program, "body") {
        J::List(v) => v,
        _ => return 名,
    };
    for st in body {
        let n = match st {
            J::Node(x) => x.as_ref(),
            _ => continue,
        };
        match n.kind {
            "FuncDef" | "ClassDef" | "RecordDef" => {
                名.insert(s_of(字段(n, "name")));
            }
            "Import" => {
                let a = s_of(字段(n, "alias"));
                名.insert(if a.is_empty() { s_of(字段(n, "name")) } else { a });
            }
            "Global" => {
                if let J::List(items) = 字段(n, "names") {
                    for it in items {
                        名.insert(s_of(it));
                    }
                }
            }
            "Assign" | "For" => {
                if let J::Node(t) = 字段(n, "target") {
                    for x in 目标名(t) {
                        名.insert(名字id(x));
                    }
                }
            }
            _ => {}
        }
    }
    名
}

struct 扫 {
    模块名: std::collections::HashSet<String>,
    结果: Vec<违规>,
    栈: Vec<层>,
}

impl 扫 {
    fn 绑定(&mut self, name: String) {
        self.栈.last_mut().unwrap().bound.insert(name);
    }

    fn 查(&mut self, st: &Node) {
        if self.栈.last().unwrap().kind != Kind::Func {
            return;
        }
        let mut 记 = Vec::new();
        for n in 目标名字(st) {
            let id = 名字id(n);
            {
                let 顶 = self.栈.last().unwrap();
                if 顶.bound.contains(&id) || 顶.globals.contains(&id) {
                    continue;
                }
            }
            let line = 整数(字段(n, "line")).unwrap_or_else(|| 整数(字段(st, "line")).unwrap_or(0));
            let col = 整数(字段(n, "col")).unwrap_or_else(|| 整数(字段(st, "col")).unwrap_or(0));
            记.push((id, line, col));
        }
        for (id, line, col) in 记 {
            let 外层 = self.外层有(&id);
            self.结果.push(违规 { name: id.clone(), line, col, 外层 });
            // 记一条之后照样绑定：否则同名后面每赋一次就报一次
            self.绑定(id);
        }
    }

    fn 外层有(&self, name: &str) -> &'static str {
        let n = self.栈.len();
        for 层 in self.栈[..n - 1].iter().rev() {
            if 层.kind == Kind::Func && 层.bound.contains(name) {
                return "外层函数";
            }
        }
        if self.模块名.contains(name) {
            return "模块";
        }
        for 层 in self.栈[..n - 1].iter().rev() {
            if 层.kind != Kind::Func && 层.bound.contains(name) {
                return "模块";
            }
        }
        "局部"
    }

    // -- 表达式 ---------------------------------------------------------
    fn 表达式(&mut self, j: &J) {
        let n = match j {
            J::Node(x) => x.as_ref(),
            J::List(items) => {
                for it in items {
                    self.表达式(it);
                }
                return;
            }
            _ => return,
        };
        match n.kind {
            "Lambda" => {
                let params = self.参数们(n);
                self.函数体(params, 字段(n, "body"));
                return;
            }
            "Comprehension" => {
                self.栈.push(层::new(Kind::Func));
                self.表达式(字段(n, "iter"));
                if let J::Node(t) = 字段(n, "target") {
                    let ns: Vec<String> =
                        目标名(t).iter().map(|x| 名字id(x)).collect();
                    for x in ns {
                        self.绑定(x);
                    }
                }
                for f in ["elt", "key", "value", "condition"] {
                    self.表达式(字段(n, f));
                }
                self.栈.pop();
                return;
            }
            _ => {}
        }
        // 其它表达式：按字段递归（`line` / `col` / `decl` 这类标量自动被忽略）
        for (k, v) in &n.fields {
            if *k == "line" || *k == "col" {
                continue;
            }
            self.表达式(v);
        }
    }

    fn 参数们(&self, n: &Node) -> Vec<String> {
        match 字段(n, "params") {
            J::List(items) => items.iter().map(s_of).filter(|x| !x.is_empty()).collect(),
            _ => vec![],
        }
    }

    fn 函数体(&mut self, params: Vec<String>, body: &J) {
        let mut 新 = 层::new(Kind::Func);
        for p in params {
            新.bound.insert(p);
        }
        self.栈.push(新);
        self.语句们(body);
        self.栈.pop();
    }

    // -- 语句 -----------------------------------------------------------
    fn 语句们(&mut self, j: &J) {
        if let J::List(items) = j {
            for it in items {
                if let J::Node(n) = it {
                    self.语句(n);
                }
            }
        }
    }

    fn 语句(&mut self, st: &Node) {
        match st.kind {
            "Assign" => {
                self.表达式(字段(st, "value"));
                let decl = match 字段(st, "decl") {
                    J::Bool(b) => *b,
                    _ => true, // 缺字段当「内部生成」——与 Python 的默认值同口径
                };
                if !decl {
                    self.查(st);
                }
                if let J::Node(t) = 字段(st, "target") {
                    match t.kind {
                        "Name" => {
                            let ns: Vec<String> = 目标名(t).iter().map(|x| 名字id(x)).collect();
                            for x in ns {
                                self.绑定(x);
                            }
                        }
                        "TargetList" => {
                            if let J::List(items) = 字段(t, "names") {
                                for it in items.clone() {
                                    if let J::Node(sub) = it {
                                        if sub.kind == "Name" {
                                            self.绑定(名字id(&sub));
                                        } else {
                                            // M321：下标 / 属性目标底下的表达式是读
                                            self.表达式(&J::Node(sub));
                                        }
                                    }
                                }
                            }
                        }
                        _ => self.表达式(字段(st, "target")),
                    }
                }
            }
            "ExprStmt" => self.表达式(字段(st, "expr")),
            "Return" | "Raise" => self.表达式(字段(st, "value")),
            "If" => {
                if let J::List(branches) = 字段(st, "branches") {
                    for br in branches {
                        if let J::List(pair) = br {
                            if let Some(t) = pair.first() {
                                self.表达式(t);
                            }
                            if let Some(b) = pair.get(1) {
                                self.语句们(b);
                            }
                        }
                    }
                }
                self.语句们(字段(st, "orelse"));
            }
            "For" => {
                self.表达式(字段(st, "iter"));
                if let J::Node(t) = 字段(st, "target") {
                    let ns: Vec<String> = 目标名(t).iter().map(|x| 名字id(x)).collect();
                    for x in ns {
                        self.绑定(x);
                    }
                }
                self.语句们(字段(st, "body"));
            }
            "Loop" => {
                self.表达式(字段(st, "times"));
                self.语句们(字段(st, "body"));
            }
            "While" => {
                self.表达式(字段(st, "test"));
                self.语句们(字段(st, "body"));
            }
            "FuncDef" => {
                if let J::List(ds) = 字段(st, "defaults") {
                    for d in ds.clone() {
                        self.表达式(&d);
                    }
                }
                let name = s_of(字段(st, "name"));
                self.绑定(name);
                let params = self.参数们(st);
                self.函数体(params, 字段(st, "body"));
            }
            "ClassDef" => {
                let name = s_of(字段(st, "name"));
                self.绑定(name);
                self.栈.push(层::new(Kind::Class));
                self.语句们(字段(st, "body"));
                self.栈.pop();
            }
            "RecordDef" => {
                if let J::List(fs) = 字段(st, "fields") {
                    for f in fs {
                        if let J::List(items) = f {
                            if let Some(d) = items.get(1) {
                                self.表达式(d);
                            }
                        }
                    }
                }
                let name = s_of(字段(st, "name"));
                self.绑定(name);
            }
            "Try" => {
                self.语句们(字段(st, "body"));
                if let J::List(hs) = 字段(st, "handlers") {
                    for h in hs {
                        if let J::Node(h) = h {
                            self.表达式(字段(h, "type"));
                            let nm = s_of(字段(h, "name"));
                            if !nm.is_empty() {
                                self.绑定(nm);
                            }
                            self.语句们(字段(h, "body"));
                        }
                    }
                }
                self.语句们(字段(st, "finalbody"));
            }
            "Import" => {
                let a = s_of(字段(st, "alias"));
                let nm = if a.is_empty() { s_of(字段(st, "name")) } else { a };
                self.绑定(nm);
            }
            "Global" => {
                if let J::List(items) = 字段(st, "names") {
                    let ns: Vec<String> = items.iter().map(s_of).collect();
                    let 顶 = self.栈.last_mut().unwrap();
                    for x in ns {
                        顶.globals.insert(x.clone());
                        顶.bound.remove(&x);
                    }
                }
            }
            _ => {}
        }
    }
}

/// 整份程序扫一遍，按源码顺序返回所有违规（给静态检查用）。
pub fn 扫描(program: &Node) -> Vec<违规> {
    let mut 器 = 扫 {
        模块名: 模块级名字(program),
        结果: Vec::new(),
        栈: vec![层::new(Kind::Module)],
    };
    器.语句们(字段(program, "body"));
    器.结果
}

/// 第一条违规（编译器 / 树遍历抛错用 —— 与 `扫描()[0]` 同一件事）。
pub fn 第一处(program: &Node) -> Option<违规> {
    扫描(program).into_iter().next()
}

/// 按「这个名字在别处是什么」给修法。
///
/// 🔴 **这段文本必须与 `oracle/jishi/declcheck.py::提示` 逐字相同** ——
/// 对拍比的是用户看到的整段报错。
pub fn 提示(v: &违规) -> String {
    let 名 = &v.name;
    match v.外层 {
        "模块" => format!(
            "模块顶层已经有一个「{名}」。在这里赋值只会得到一个新局部变量，\
             顶层那个不会变 —— 想改它就先写 `全局 {名}`；想要一个新变量就写 \
             `令 {名} = …`；只是想往容器里塞东西就写 `容器[键] = 值`\
             （那不算重新绑定）。"),
        "外层函数" => format!(
            "外层函数里已经有一个「{名}」。基石没有「改外层局部变量」的写法\
             （`全局` 只管模块顶层），所以在这里赋值只会得到一个新局部变量 —— \
             想让它是自己的变量就写 `令 {名} = …`；想改外层就用返回值传出去。"),
        _ => format!(
            "这是函数里第一次出现「{名}」，而赋值没写 `令`：它会成为这个函数的\
             局部变量，出函数就没了 —— 想要局部变量就写 `令 {名} = …`；\
             只是想往已有的容器里塞东西就写 `容器[键] = 值`（不用 `令`）。"),
    }
}

/// 报错正文（与 Python 侧 `declcheck.检查` 的 `message` 一致）。
pub fn 消息(v: &违规) -> String {
    format!("给「{}」赋值前要先 `令` 一个", v.name)
}

/// 标题（Rust 宿主只有一个 `type_name` 字段，渲染时当标题用）。
pub const 标题: &str = "函数里漏写 `令`";
