//! M369：可选静态类型检查（`--类型检查`）—— `oracle/jishi/typecheck.py` 的 Rust 版。
//!
//! 与 Python 侧**逐字对齐**（消息 / 提示 / 顺序 / 行列 / 两宿主 `--json` 逐字节同）：
//! * 默认关闭；不改运行语义、不动字节码；
//! * 只检查「标注 + 明显可判定的字面量/表达式」，不推导未标注代码、不猜；
//! * E0401 参数类型不符 / E0402 返回值类型不符 / E0403 字段或方法类型不符 /
//!   E0404 操作数类型不符 / E0405 标准库参数类型不符。
//!
//! 标准库类型签名来自 `stdlib_sigs.rs::type_sigof`（与 `stdlib_sigs.json` 同源、
//! 由 `tools/gen_stdlib_sigs.py` 从同一批标准库源码生成，不手抄）；容器方法名表
//! 直接读 `lib.rs` 的 `*_METHOD_NAMES`（与分派同源）。

use std::collections::{HashMap, HashSet};

use jishi_frontend::parser::{J, Node};

use crate::checker::{Issue, LEVEL_ERROR};
use crate::scope::{as_node, int_at, str_at};

const SIMPLE_TYPES: [&str; 10] = [
    "整数", "小数", "文本", "列表", "字典", "集合", "布尔", "空", "函数", "任意",
];

fn norm_ann(raw: Option<String>, records: &HashMap<String, Vec<String>>) -> Option<String> {
    let r = raw?;
    if r.is_empty() {
        return None;
    }
    if r == "任意" || r == "值" {
        return Some("任意".to_string());
    }
    if SIMPLE_TYPES.contains(&r.as_str()) {
        return Some(r);
    }
    if records.contains_key(&r) {
        return Some(r);
    }
    None
}

fn is_numeric(t: Option<&str>) -> bool {
    matches!(t, Some("整数") | Some("小数"))
}

fn compatible(expected: Option<&str>, actual: Option<&str>, nullable: bool) -> bool {
    let (Some(e), Some(a)) = (expected, actual) else {
        return true;
    };
    if e == "任意" || a == "任意" {
        return true;
    }
    if nullable && a == "空" {
        return true;
    }
    e == a
}

fn compatible_stdlib(expected: Option<&str>, actual: Option<&str>, nullable: bool) -> bool {
    if compatible(expected, actual, nullable) {
        return true;
    }
    let (Some(e), Some(a)) = (expected, actual) else {
        return true;
    };
    if e == "任意" || a == "任意" {
        return true;
    }
    if is_numeric(Some(e)) && is_numeric(Some(a)) {
        return true;
    }
    if e == "文本" && matches!(a, "整数" | "小数" | "布尔") {
        return true;
    }
    false
}

fn field<'a>(n: &'a Node, key: &str) -> Option<&'a J> {
    n.fields.iter().find(|(k, _)| *k == key).map(|(_, v)| v)
}

fn str_field(n: &Node, key: &str) -> Option<String> {
    field(n, key).and_then(str_at)
}

fn node_field<'a>(n: &'a Node, key: &str) -> Option<&'a Node> {
    field(n, key).and_then(as_node)
}

fn list_field<'a>(n: &'a Node, key: &str) -> Vec<&'a J> {
    match field(n, key) {
        Some(J::List(items)) => items.iter().collect(),
        _ => Vec::new(),
    }
}

fn node_list<'a>(n: &'a Node, key: &str) -> Vec<&'a Node> {
    list_field(n, key).into_iter().filter_map(as_node).collect()
}

fn line_col(n: &Node) -> (i64, i64) {
    let l = field(n, "line").and_then(int_at).unwrap_or(1);
    let c = field(n, "col").and_then(int_at).unwrap_or(1);
    (if l == 0 { 1 } else { l }, if c == 0 { 1 } else { c })
}

fn str_list_field(n: &Node, key: &str) -> Vec<String> {
    list_field(n, key)
        .into_iter()
        .map(|v| str_at(v).unwrap_or_default())
        .collect()
}

fn keywords_of(n: &Node) -> Vec<(String, &Node)> {
    let mut out = Vec::new();
    for kw in list_field(n, "keywords") {
        if let J::List(items) = kw {
            if items.len() == 2 {
                let name = str_at(&items[0]).unwrap_or_default();
                if let Some(val) = as_node(&items[1]) {
                    out.push((name, val));
                }
            }
        }
    }
    out
}

fn target_names(target: Option<&Node>) -> Vec<String> {
    let Some(t) = target else { return Vec::new() };
    match t.kind {
        "Name" => str_field(t, "id").into_iter().collect(),
        "TargetList" => node_list(t, "names")
            .into_iter()
            .filter(|n| n.kind == "Name")
            .filter_map(|n| str_field(n, "id"))
            .collect(),
        _ => Vec::new(),
    }
}

fn opt_ann_at(lst: &[String], i: usize) -> Option<String> {
    lst.get(i).cloned().filter(|s| !s.is_empty())
}

fn methods_for(ty: &str) -> Option<&'static [&'static str]> {
    match ty {
        "列表" => Some(crate::LIST_METHOD_NAMES),
        "字典" => Some(crate::DICT_METHOD_NAMES),
        "文本" => Some(crate::STR_METHOD_NAMES),
        "集合" => Some(crate::SET_METHOD_NAMES),
        _ => None,
    }
}

fn builtin_ret(name: &str) -> Option<&'static str> {
    match name {
        "整数" => Some("整数"),
        "小数" => Some("小数"),
        "文本" => Some("文本"),
        "类型" => Some("文本"),
        "序数" => Some("整数"),
        "字符" => Some("文本"),
        "转储" => Some("文本"),
        "是实例" => Some("布尔"),
        "打印" => Some("空"),
        "断言" => Some("空"),
        "输入" => Some("文本"),
        "集合" => Some("集合"),
        "长度" => Some("整数"),
        _ => None,
    }
}

#[derive(Clone)]
struct FuncSig {
    name: String,
    params: Vec<String>,
    anns: Vec<Option<String>>,
    returns: Option<String>,
}

#[derive(Clone)]
enum T {
    None,
    Some(String),
}

struct Checker {
    records: HashMap<String, Vec<String>>,
    funcs: HashMap<String, FuncSig>,
    module_shadow: HashSet<String>,
    modules: HashMap<String, String>,
    issues: Vec<Issue>,
    cur_func: String,
}

type Env = HashMap<String, Option<String>>;

impl Checker {
    fn new(prog: &Node) -> Self {
        let mut c = Checker {
            records: HashMap::new(),
            funcs: HashMap::new(),
            module_shadow: HashSet::new(),
            modules: HashMap::new(),
            issues: Vec::new(),
            cur_func: String::new(),
        };
        c.collect(prog);
        c
    }

    fn collect(&mut self, prog: &Node) {
        let body = node_list(prog, "body");
        for st in &body {
            if st.kind == "RecordDef" {
                if let Some(name) = str_field(st, "name") {
                    let mut fields = Vec::new();
                    for f in list_field(st, "fields") {
                        if let J::List(items) = f {
                            if let Some(nm) = items.first().and_then(str_at) {
                                fields.push(nm);
                            }
                        }
                    }
                    self.records.insert(name, fields);
                }
            }
        }
        for st in &body {
            if matches!(st.kind, "Assign" | "For") {
                let target = node_field(st, "target");
                for n in target_names(target) {
                    self.module_shadow.insert(n);
                }
            }
        }
        for st in &body {
            if st.kind == "Import" {
                let fp = field(st, "from_python").map(|v| matches!(v, J::Bool(true))).unwrap_or(false);
                let fl = field(st, "from_local").map(|v| matches!(v, J::Bool(true))).unwrap_or(false);
                if !fp && !fl {
                    let name = str_field(st, "name").unwrap_or_default();
                    let alias = str_field(st, "alias").filter(|s| !s.is_empty());
                    let alias = alias.unwrap_or_else(|| name.clone());
                    if !alias.is_empty() && !self.module_shadow.contains(&alias) {
                        self.modules.insert(alias, name);
                    }
                }
            }
        }
        for st in &body {
            if st.kind == "FuncDef" {
                if let Some(sig) = Self::sig_of(st, &self.records) {
                    self.funcs.insert(sig.name.clone(), sig);
                }
            }
        }
    }

    fn sig_of(st: &Node, records: &HashMap<String, Vec<String>>) -> Option<FuncSig> {
        let name = str_field(st, "name")?;
        let params = str_list_field(st, "params");
        let raw_anns = str_list_field(st, "annotations");
        let mut anns = Vec::with_capacity(params.len());
        for i in 0..params.len() {
            anns.push(norm_ann(opt_ann_at(&raw_anns, i), records));
        }
        let returns = norm_ann(str_field(st, "returns"), records);
        Some(FuncSig { name, params, anns, returns })
    }

    fn add(&mut self, code: &str, line: i64, col: i64, message: String,
           hint: String, name: String) {
        self.issues.push(Issue {
            code: code.to_string(),
            level: LEVEL_ERROR,
            line,
            col,
            message,
            hint,
            name,
        });
    }

    fn add_node(&mut self, code: &str, n: &Node, message: String,
                hint: String, name: String) {
        let (line, col) = line_col(n);
        self.add(code, line, col, message, hint, name);
    }

    fn expr(&mut self, node: Option<&Node>, env: &mut Env) -> Option<String> {
        let node = node?;
        match node.kind {
            "Num" => {
                let v = field(node, "value")?;
                match v {
                    J::Bool(_) => Some("布尔".to_string()),
                    J::Float(_) => Some("小数".to_string()),
                    J::Int(_) | J::Big(_) => Some("整数".to_string()),
                    J::Str(s) if s.chars().all(|c| c.is_ascii_digit()) => {
                        Some("整数".to_string())
                    }
                    _ => None,
                }
            }
            "Str" => Some("文本".to_string()),
            "Name" => {
                let id = str_field(node, "id")?;
                if let Some(t) = env.get(&id) {
                    return t.clone();
                }
                match id.as_str() {
                    "空" => Some("空".to_string()),
                    "真" | "假" => Some("布尔".to_string()),
                    _ => None,
                }
            }
            "List" => {
                for e in node_list(node, "elements") {
                    self.expr(Some(e), env);
                }
                Some("列表".to_string())
            }
            "Dict" => {
                let keys = list_field(node, "keys");
                let vals = list_field(node, "values");
                for (k, v) in keys.iter().zip(vals.iter()) {
                    self.expr(as_node(k), env);
                    self.expr(as_node(v), env);
                }
                Some("字典".to_string())
            }
            "Lambda" => {
                self.check_lambda(node, env);
                Some("函数".to_string())
            }
            "Comprehension" => {
                let iter = node_field(node, "iter");
                self.expr(iter, env);
                let mut sub = env.clone();
                if let Some(t) = node_field(node, "target") {
                    for n in target_names(Some(t)) {
                        sub.insert(n, None);
                    }
                }
                if let Some(cond) = node_field(node, "condition") {
                    self.expr(Some(cond), &mut sub);
                }
                let kind = str_field(node, "kind").unwrap_or_else(|| "list".to_string());
                if kind == "dict" {
                    if let Some(k) = node_field(node, "key") {
                        self.expr(Some(k), &mut sub);
                    }
                    if let Some(v) = node_field(node, "value") {
                        self.expr(Some(v), &mut sub);
                    }
                    Some("字典".to_string())
                } else {
                    if let Some(e) = node_field(node, "elt") {
                        self.expr(Some(e), &mut sub);
                    }
                    Some("列表".to_string())
                }
            }
            "BinOp" => self.binop(node, env),
            "UnaryOp" => self.unary(node, env),
            "BoolOp" => {
                for v in node_list(node, "values") {
                    self.expr(Some(v), env);
                }
                Some("布尔".to_string())
            }
            "Compare" => self.compare(node, env),
            "Call" => self.call(node, env),
            "Attr" => self.attr(node, env),
            "Subscript" => {
                let bt = self.expr(node_field(node, "obj"), env);
                self.expr(node_field(node, "index"), env);
                if let Some(bt) = bt {
                    if bt != "任意" && !matches!(bt.as_str(), "列表" | "字典" | "文本") {
                        self.add_node(
                            "E0404", node, format!("「{bt}」不能用下标访问"),
                            "下标只能用于 列表 / 字典 / 文本".to_string(), bt);
                    }
                }
                None
            }
            "Slice" => {
                for key in ["start", "stop", "step"] {
                    if let Some(v) = node_field(node, key) {
                        self.expr(Some(v), env);
                    }
                }
                None
            }
            "TargetList" => {
                for n in node_list(node, "names") {
                    self.expr(Some(n), env);
                }
                None
            }
            _ => None,
        }
    }

    fn binop(&mut self, node: &Node, env: &mut Env) -> Option<String> {
        let lt = self.expr(node_field(node, "left"), env);
        let rt = self.expr(node_field(node, "right"), env);
        let op = str_field(node, "op").unwrap_or_default();
        let (l, r) = (lt.clone(), rt.clone());
        if matches!(op.as_str(), "+" | "-" | "*" | "/" | "//" | "%" | "**") {
            let (Some(lt), Some(rt)) = (lt, rt) else { return None };
            if lt == "任意" || rt == "任意" {
                return None;
            }
            if op == "+" {
                if is_numeric(Some(&lt)) && is_numeric(Some(&rt)) {
                    return Some(if lt == "小数" || rt == "小数" {
                        "小数".to_string()
                    } else {
                        "整数".to_string()
                    });
                }
                if lt == "文本" && rt == "文本" {
                    return Some("文本".to_string());
                }
                if lt == "列表" && rt == "列表" {
                    return Some("列表".to_string());
                }
            } else {
                if op == "*" && ((lt == "文本" && rt == "整数")
                    || (lt == "整数" && rt == "文本"))
                {
                    return Some("文本".to_string());
                }
                if is_numeric(Some(&lt)) && is_numeric(Some(&rt)) {
                    if op == "/" || lt == "小数" || rt == "小数" {
                        return Some("小数".to_string());
                    }
                    return Some("整数".to_string());
                }
            }
            self.add_node(
                "E0404", node, format!("运算符「{op}」不能用于「{lt}」和「{rt}」"),
                "检查两边操作数的类型；需要拼接或转换时先显式转成同一种类型\
                 （如 `文本(...)` / `整数(...)`）".to_string(),
                op);
            return None;
        }
        if matches!(op.as_str(), "&" | "|" | "^" | "<<" | ">>") {
            let (Some(lt), Some(rt)) = (l, r) else { return None };
            if lt == "任意" || rt == "任意" {
                return None;
            }
            if lt == "整数" && rt == "整数" {
                return Some("整数".to_string());
            }
            self.add_node(
                "E0404", node, format!("运算符「{op}」不能用于「{lt}」和「{rt}」"),
                "位运算只收整数；先确认两边都是整数".to_string(), op);
            return None;
        }
        None
    }

    fn unary(&mut self, node: &Node, env: &mut Env) -> Option<String> {
        let t = self.expr(node_field(node, "operand"), env);
        let op = str_field(node, "op").unwrap_or_default();
        if op == "-" {
            let Some(t) = t else { return None };
            if t == "任意" {
                return None;
            }
            if is_numeric(Some(&t)) {
                return Some(t);
            }
            if t == "布尔" {
                return Some("整数".to_string());
            }
            self.add_node(
                "E0404", node, format!("运算符「-」不能用于「{t}」"),
                "取负号只能用于数字（整数 / 小数）".to_string(), "-".to_string());
            return None;
        }
        if op == "非" {
            return Some("布尔".to_string());
        }
        None
    }

    fn compare(&mut self, node: &Node, env: &mut Env) -> Option<String> {
        let mut lt = self.expr(node_field(node, "left"), env);
        let ops = str_list_field(node, "ops");
        let comps = node_list(node, "comparators");
        for (i, right) in comps.iter().enumerate() {
            let rt = self.expr(Some(right), env);
            let op = ops.get(i).cloned().unwrap_or_default();
            if let (Some(l), Some(r)) = (lt.clone(), rt.clone()) {
                if l != "任意" && r != "任意" {
                    if matches!(op.as_str(), "<" | ">" | "<=" | ">=") {
                        let ok = (is_numeric(Some(&l)) && is_numeric(Some(&r)))
                            || (l == "文本" && r == "文本");
                        let bad = if ok {
                            false
                        } else if is_numeric(Some(&l)) || is_numeric(Some(&r)) {
                            true
                        } else {
                            l == "文本" || r == "文本"
                        };
                        if bad {
                            self.add_node(
                                "E0404", node,
                                format!("运算符「{op}」不能比较「{l}」和「{r}」"),
                                "`< > <= >=` 只能比较两边都是数字、或两边都是文本".to_string(),
                                op.clone());
                        }
                    } else if op == "在" || op == "不在" {
                        if !matches!(r.as_str(), "列表" | "字典" | "集合" | "文本") {
                            self.add_node(
                                "E0404", node,
                                format!("「{op}」的右边要能装东西（列表 / 字典 / 集合 / 文本），但这里是「{r}」"),
                                "「在 / 不在」用于列表、字典、集合、文本".to_string(),
                                op.clone());
                        } else if r == "文本" && l != "文本" {
                            self.add_node(
                                "E0404", node,
                                format!("「{op}」的左边要求是「文本」，但这里是「{l}」"),
                                "在文本里找子串时两边都必须是文本".to_string(),
                                op.clone());
                        }
                    }
                }
            }
            lt = rt;
        }
        Some("布尔".to_string())
    }

    fn call(&mut self, node: &Node, env: &mut Env) -> Option<String> {
        let func = node_field(node, "func")?;
        if func.kind == "Name" {
            let name = str_field(func, "id").unwrap_or_default();
            if name == "集合" && !env.contains_key("集合") {
                for a in node_list(node, "args") {
                    self.expr(Some(a), env);
                }
                for (_, v) in keywords_of(node) {
                    self.expr(Some(v), env);
                }
                return Some("集合".to_string());
            }
            if self.records.contains_key(&name) && !env.contains_key(&name)
                && !self.module_shadow.contains(&name)
            {
                self.check_record_ctor(&name, node, env);
                return Some(name);
            }
            if self.funcs.contains_key(&name) && !env.contains_key(&name)
                && !self.module_shadow.contains(&name)
            {
                let sig = self.funcs.get(&name).cloned().unwrap();
                self.check_user_call(&sig, node, env);
                return sig.returns.clone();
            }
            if let Some(ret) = builtin_ret(&name) {
                if !env.contains_key(&name) {
                    let args = node_list(node, "args");
                    let mut arg_types = Vec::new();
                    for a in &args {
                        arg_types.push(self.expr(Some(a), env));
                    }
                    for (_, v) in keywords_of(node) {
                        self.expr(Some(v), env);
                    }
                    if name == "长度" {
                        if let (Some(a0), Some(Some(t))) = (args.first(), arg_types.first()) {
                            if t != "任意"
                                && !matches!(t.as_str(), "列表" | "文本" | "字典" | "集合")
                            {
                                self.add_node(
                                    "E0404", a0,
                                    format!("「长度」需要列表 / 文本 / 字典 / 集合，但这里给的是「{t}」"),
                                    "把参数换成列表 / 文本 / 字典 / 集合，或先转换".to_string(),
                                    "长度".to_string());
                            }
                        }
                    }
                    return Some(ret.to_string());
                }
            }
            if let Some(Some(t)) = env.get(&name) {
                if t != "函数" && t != "任意" {
                    self.add_node(
                        "E0404", node, format!("「{t}」不能调用"),
                        "只有函数 / 类 / 可调用对象才能加括号调用".to_string(),
                        name.clone());
                }
            }
            for a in node_list(node, "args") {
                self.expr(Some(a), env);
            }
            for (_, v) in keywords_of(node) {
                self.expr(Some(v), env);
            }
            return None;
        }
        if func.kind == "Attr" {
            let attr = str_field(func, "attr").unwrap_or_default();
            if let Some(m) = self.module_of(node_field(func, "obj"), env) {
                let qualified = format!("{m}.{attr}");
                if let Some((params, ret)) = crate::stdlib_sigs::type_sigof(&qualified) {
                    return self.check_stdlib_call(&m, &attr, params, ret, node, env);
                }
            }
            self.attr(func, env);
            for a in node_list(node, "args") {
                self.expr(Some(a), env);
            }
            for (_, v) in keywords_of(node) {
                self.expr(Some(v), env);
            }
            return None;
        }
        self.expr(Some(func), env);
        for a in node_list(node, "args") {
            self.expr(Some(a), env);
        }
        for (_, v) in keywords_of(node) {
            self.expr(Some(v), env);
        }
        None
    }

    fn module_of(&self, obj: Option<&Node>, env: &Env) -> Option<String> {
        let obj = obj?;
        if obj.kind != "Name" {
            return None;
        }
        let id = str_field(obj, "id")?;
        if env.contains_key(&id) {
            return None;
        }
        self.modules.get(&id).cloned()
    }

    fn check_user_call(&mut self, sig: &FuncSig, node: &Node, env: &mut Env) {
        let args = node_list(node, "args");
        for (i, arg) in args.iter().enumerate() {
            let at = self.expr(Some(arg), env);
            if i < sig.params.len() {
                if let Some(expected) = sig.anns[i].clone() {
                    if !compatible(Some(&expected), at.as_deref(), false) {
                        let at_s = onone(&at);
                        let pname = sig.params[i].clone();
                        let (line, col) = line_col(arg);
                        self.add(
                            "E0401", line, col,
                            format!("调用「{}」时参数「{pname}」要求是「{expected}」，但这里给的是「{at_s}」",
                                    sig.name),
                            format!("把传给「{pname}」的值改成「{expected}」类型，或把「{}」的参数标注改成「{at_s}」",
                                    sig.name),
                            pname);
                    }
                }
            }
        }
        for (k, v) in keywords_of(node) {
            let at = self.expr(Some(v), env);
            if let Some(idx) = sig.params.iter().position(|p| *p == k) {
                if let Some(expected) = sig.anns[idx].clone() {
                    if !compatible(Some(&expected), at.as_deref(), false) {
                        let at_s = onone(&at);
                        let (line, col) = line_col(v);
                        self.add(
                            "E0401", line, col,
                            format!("调用「{}」时参数「{k}」要求是「{expected}」，但这里给的是「{at_s}」",
                                    sig.name),
                            format!("把传给「{k}」的值改成「{expected}」类型，或把「{}」的参数标注改成「{at_s}」",
                                    sig.name),
                            k);
                    }
                }
            }
        }
    }

    fn check_record_ctor(&mut self, rec: &str, node: &Node, env: &mut Env) {
        let fields = self.records.get(rec).cloned().unwrap_or_default();
        for a in node_list(node, "args") {
            self.expr(Some(a), env);
        }
        for (k, v) in keywords_of(node) {
            self.expr(Some(v), env);
            if !fields.iter().any(|f| *f == k) {
                let (line, col) = line_col(node);
                self.add(
                    "E0403", line, col,
                    format!("记录「{rec}」没有字段「{k}」"),
                    format!("可用字段：{}；改字段请用「值.改(字段 = 新值)」",
                            fields.join("、")),
                    k);
            }
        }
    }

    fn check_stdlib_call(
        &mut self, m: &str, func: &str,
        params: &'static [(&'static str, &'static str, bool)],
        ret: &'static str, node: &Node, env: &mut Env,
    ) -> Option<String> {
        let args = node_list(node, "args");
        for (i, p) in params.iter().enumerate() {
            let (pname, ptype, nullable) = *p;
            if i < args.len() {
                let at = self.expr(Some(args[i]), env);
                if !ptype.is_empty()
                    && !compatible_stdlib(Some(ptype), at.as_deref(), nullable)
                {
                    let at_s = onone(&at);
                    let (line, col) = line_col(args[i]);
                    self.add(
                        "E0405", line, col,
                        format!("标准库函数「{m}.{func}」的参数「{pname}」要求是「{ptype}」，但这里给的是「{at_s}」"),
                        format!("按「{m}.{func}」的签名改这个参数（需要「{ptype}」），或把值显式转成「{ptype}」"),
                        pname.to_string());
                }
            }
        }
        for a in args.iter().skip(params.len()) {
            self.expr(Some(a), env);
        }
        for (k, v) in keywords_of(node) {
            let at = self.expr(Some(v), env);
            if let Some(p) = params.iter().find(|p| p.0 == k) {
                let (pname, ptype, nullable) = *p;
                if !ptype.is_empty()
                    && !compatible_stdlib(Some(ptype), at.as_deref(), nullable)
                {
                    let at_s = onone(&at);
                    let (line, col) = line_col(v);
                    self.add(
                        "E0405", line, col,
                        format!("标准库函数「{m}.{func}」的参数「{pname}」要求是「{ptype}」，但这里给的是「{at_s}」"),
                        format!("按「{m}.{func}」的签名改这个参数（需要「{ptype}」），或把值显式转成「{ptype}」"),
                        pname.to_string());
                }
            }
        }
        if ret.is_empty() { None } else { Some(ret.to_string()) }
    }

    fn attr(&mut self, node: &Node, env: &mut Env) -> Option<String> {
        if let Some(obj) = node_field(node, "obj") {
            if obj.kind == "Name" {
                if let Some(id) = str_field(obj, "id") {
                    if !env.contains_key(&id) && self.modules.contains_key(&id) {
                        return None;
                    }
                }
            }
        }
        let rt = self.expr(node_field(node, "obj"), env)?;
        if rt == "任意" {
            return None;
        }
        let attr = str_field(node, "attr").unwrap_or_default();
        let (mut line, mut col) = line_col(node);
        if let Some(l) = field(node, "attr_line").and_then(int_at) {
            if l > 0 {
                line = l;
            }
        }
        if let Some(c) = field(node, "attr_col").and_then(int_at) {
            if c > 0 {
                col = c;
            }
        }
        if let Some(fields) = self.records.get(&rt).cloned() {
            if fields.iter().any(|f| *f == attr) {
                return None;
            }
            if attr == "改" {
                return Some(rt);
            }
            self.add(
                "E0403", line, col,
                format!("记录「{rt}」没有字段「{attr}」"),
                format!("可用字段：{}；改字段请用「值.改(字段 = 新值)」", fields.join("、")),
                attr);
            return None;
        }
        if let Some(meths) = methods_for(&rt) {
            if meths.contains(&attr.as_str()) {
                return None;
            }
            let mut sorted: Vec<&str> = meths.to_vec();
            sorted.sort_unstable();
            self.add(
                "E0403", line, col,
                format!("「{rt}」没有方法「{attr}」"),
                format!("可用的方法：{}", sorted.join("、")),
                attr);
            return None;
        }
        self.add(
            "E0403", line, col,
            format!("「{rt}」没有属性或方法「{attr}」"),
            format!("「{rt}」没有可读字段或方法；检查名字，或先确认值的类型"),
            attr);
        None
    }

    fn check_lambda(&mut self, node: &Node, env: &mut Env) {
        let params = str_list_field(node, "params");
        let raw_anns = str_list_field(node, "annotations");
        let mut sub = env.clone();
        let mut anns = Vec::with_capacity(params.len());
        for i in 0..params.len() {
            let ann = norm_ann(opt_ann_at(&raw_anns, i), &self.records);
            anns.push(ann.clone());
            sub.insert(params[i].clone(), ann);
        }
        let defaults = list_field(node, "defaults");
        for (i, d) in defaults.iter().enumerate() {
            let dn = as_node(d);
            let Some(dn) = dn else { continue };
            let dt = self.expr(Some(dn), env);
            if let Some(expected) = anns.get(i).cloned().flatten() {
                if !compatible(Some(&expected), dt.as_deref(), false) {
                    let dt_s = onone(&dt);
                    let pname = params[i].clone();
                    let (line, col) = line_col(dn);
                    self.add(
                        "E0401", line, col,
                        format!("参数「{pname}」的默认值要求是「{expected}」，但默认值是「{dt_s}」"),
                        format!("把默认值改成「{expected}」类型，或把「{pname}」的标注改成「{dt_s}」"),
                        pname);
                }
            }
        }
        let body = node_list(node, "body");
        self.walk_body(&body, &mut sub, None);
    }

    fn check_program(&mut self, prog: &Node) {
        let body = node_list(prog, "body");
        let mut env: Env = HashMap::new();
        self.walk_body(&body, &mut env, None);
    }

    fn walk_body(&mut self, body: &[&Node], env: &mut Env, ret_ann: Option<&str>) {
        for st in body {
            self.walk_stmt(st, env, ret_ann);
        }
    }

    fn walk_stmt(&mut self, st: &Node, env: &mut Env, ret_ann: Option<&str>) {
        match st.kind {
            "FuncDef" => {
                self.check_func(st, env);
            }
            "ClassDef" => {
                for m in node_list(st, "body") {
                    if m.kind == "FuncDef" {
                        let mut empty = Env::new();
                        self.check_func(m, &mut empty);
                    } else {
                        self.walk_stmt(m, env, None);
                    }
                }
            }
            "RecordDef" => {
                for f in list_field(st, "fields") {
                    if let J::List(items) = f {
                        if let Some(d) = items.get(1).and_then(as_node) {
                            self.expr(Some(d), env);
                        }
                    }
                }
            }
            "Assign" => {
                self.expr(node_field(st, "value"), env);
                if let Some(t) = node_field(st, "target") {
                    match t.kind {
                        "Name" => {
                            if let Some(id) = str_field(t, "id") {
                                env.insert(id, None);
                            }
                        }
                        "TargetList" => {
                            for n in node_list(t, "names") {
                                if n.kind == "Name" {
                                    if let Some(id) = str_field(n, "id") {
                                        env.insert(id, None);
                                    }
                                } else {
                                    self.expr(Some(n), env);
                                }
                            }
                        }
                        _ => {
                            self.expr(Some(t), env);
                        }
                    }
                }
            }
            "ExprStmt" => {
                self.expr(node_field(st, "expr"), env);
            }
            "Return" => {
                let val = node_field(st, "value");
                let (actual, loc) = match val {
                    None => (Some("空".to_string()), st),
                    Some(v) => (self.expr(Some(v), env), v),
                };
                if let Some(ra) = ret_ann {
                    if !compatible(Some(ra), actual.as_deref(), false) {
                        let actual_s = onone(&actual);
                        let (line, col) = line_col(loc);
                        let fname = self.cur_func.clone();
                        self.add(
                            "E0402", line, col,
                            format!("函数「{fname}」标注返回「{ra}」，但这里的返回值是「{actual_s}」"),
                            format!("让返回值符合「{ra}」，或把「{fname}」的返回标注改成「{actual_s}」"),
                            fname);
                    }
                }
            }
            "Raise" => {
                if let Some(v) = node_field(st, "value") {
                    self.expr(Some(v), env);
                }
            }
            "If" => {
                for br in list_field(st, "branches") {
                    if let J::List(items) = br {
                        if items.len() >= 2 {
                            self.expr(as_node(&items[0]), env);
                            for b in node_list_of_value(&items[1]) {
                                self.walk_stmt(b, env, ret_ann);
                            }
                        }
                    }
                }
                if let Some(orelse) = node_field(st, "orelse") {
                    let _ = orelse;
                }
                if let Some(v) = field(st, "orelse") {
                    if let J::List(items) = v {
                        for b in items.iter().filter_map(as_node) {
                            self.walk_stmt(b, env, ret_ann);
                        }
                    }
                }
            }
            "For" => {
                self.expr(node_field(st, "iter"), env);
                for n in target_names(node_field(st, "target")) {
                    env.insert(n, None);
                }
                let body = node_list(st, "body");
                self.walk_body(&body, env, ret_ann);
            }
            "Loop" => {
                self.expr(node_field(st, "times"), env);
                let body = node_list(st, "body");
                self.walk_body(&body, env, ret_ann);
            }
            "While" => {
                self.expr(node_field(st, "test"), env);
                let body = node_list(st, "body");
                self.walk_body(&body, env, ret_ann);
            }
            "Try" => {
                let body = node_list(st, "body");
                self.walk_body(&body, env, ret_ann);
                for h in node_list(st, "handlers") {
                    if let Some(nm) = str_field(h, "name") {
                        if !nm.is_empty() {
                            env.insert(nm, None);
                        }
                    }
                    let hb = node_list(h, "body");
                    self.walk_body(&hb, env, ret_ann);
                }
                if let Some(fb) = field(st, "finalbody") {
                    if let J::List(items) = fb {
                        let v: Vec<&Node> = items.iter().filter_map(as_node).collect();
                        self.walk_body(&v, env, ret_ann);
                    }
                }
            }
            "Global" | "Import" | "Break" | "Continue" | "Pass" => {}
            _ => {}
        }
    }

    fn check_func(&mut self, node: &Node, outer_env: &mut Env) {
        let params = str_list_field(node, "params");
        let raw_anns = str_list_field(node, "annotations");
        let mut sub = outer_env.clone();
        let mut anns = Vec::with_capacity(params.len());
        for i in 0..params.len() {
            let ann = norm_ann(opt_ann_at(&raw_anns, i), &self.records);
            anns.push(ann.clone());
            sub.insert(params[i].clone(), ann);
        }
        let returns = norm_ann(str_field(node, "returns"), &self.records);
        let defaults = list_field(node, "defaults");
        for (i, d) in defaults.iter().enumerate() {
            let Some(dn) = as_node(d) else { continue };
            let dt = self.expr(Some(dn), outer_env);
            if let Some(expected) = anns.get(i).cloned().flatten() {
                if !compatible(Some(&expected), dt.as_deref(), false) {
                    let dt_s = onone(&dt);
                    let pname = params.get(i).cloned().unwrap_or_default();
                    let (line, col) = line_col(dn);
                    self.add(
                        "E0401", line, col,
                        format!("参数「{pname}」的默认值要求是「{expected}」，但默认值是「{dt_s}」"),
                        format!("把默认值改成「{expected}」类型，或把「{pname}」的标注改成「{dt_s}」"),
                        pname);
                }
            }
        }
        let old = self.cur_func.clone();
        self.cur_func = str_field(node, "name").unwrap_or_default();
        let body = node_list(node, "body");
        self.walk_body(&body, &mut sub, returns.as_deref());
        self.cur_func = old;
    }
}

fn onone(t: &Option<String>) -> String {
    t.clone().unwrap_or_else(|| "未知".to_string())
}

fn node_list_of_value<'a>(v: &'a J) -> Vec<&'a Node> {
    match v {
        J::List(items) => items.iter().filter_map(as_node).collect(),
        J::Node(n) => vec![n.as_ref()],
        _ => Vec::new(),
    }
}

/// M369：对一棵已解析 AST 做可选静态类型检查，返回按位置排序的 `Issue`。
pub(crate) fn 检查(prog: &Node) -> Vec<Issue> {
    let mut c = Checker::new(prog);
    c.check_program(prog);
    c.issues.sort_by(|a, b| {
        (a.line, a.col, a.code.as_str()).cmp(&(b.line, b.col, b.code.as_str()))
    });
    c.issues
}

// 消掉未使用的 T 定义（占位：保持编译无告警）
#[allow(dead_code)]
fn _unused_t(_: T) {}
