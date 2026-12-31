//! M334：静态检查新增规则（与 Python 侧 `checker.py` 逐条对齐）。
//!
//! | 问题码 | 说明 |
//! |---|---|
//! | `E0301`（块越界） | 块里 `令` 的新名字出块被读 —— 直接用运行期编译器 `Module.errors`（同一份判定） |
//! | `E0301`（先用后定义） | 模块级语句读了后面才定义的函数/类/变量（定义不提升） |
//! | `name.shadow_module` | 局部变量遮住了同名的标准库模块（`字体.打开(...)` 实际读的是局部值） |
//! | `E0306` | 函数里漏写 `令`（补上 Python 侧 M296 已有的检查） |
//! | `call.discard` | 丢弃「返回新列表」方法的返回值（补上 Python 侧 M296 已有的检查） |

use std::collections::{HashMap, HashSet};

use jishi_frontend::parser::{J, Node};

use crate::checker::{Issue, Symbols, LEVEL_ERROR, LEVEL_WARNING};
use crate::scope::{
    as_node, child_nodes, flatten, int_at, name_id, node_line_col, str_at, str_list_field,
    walk_nodes,
};

fn str_field(n: &Node, key: &str) -> Option<String> {
    n.fields.iter().find(|(k, _)| *k == key).and_then(|(_, v)| str_at(v))
}

fn list_field<'a>(n: &'a Node, key: &str) -> Vec<&'a J> {
    match n.fields.iter().find(|(k, _)| *k == key).map(|(_, v)| v) {
        Some(J::List(items)) => items.iter().collect(),
        _ => Vec::new(),
    }
}

fn field<'a>(n: &'a Node, key: &str) -> Option<&'a J> {
    n.fields.iter().find(|(k, _)| *k == key).map(|(_, v)| v)
}

// ---------------------------------------------------------------------------
// E0301 块作用域越界：复用运行期编译器的收集器
// ---------------------------------------------------------------------------

fn block_scope_errors(prog: &Node, filename: &str) -> Vec<Issue> {
    let m = jishi_frontend::compiler::compile_program_embedded(
        prog, filename, crate::内嵌库模块());
    if m.errors.is_empty() {
        return Vec::new();
    }
    let 名们 = crate::run::顶层名字们(prog);
    let 后续 = crate::run::名字清单hint(&名们);
    let mut out: Vec<Issue> = Vec::new();
    let mut seen: HashSet<(String, i64, i64)> = HashSet::new();
    for (名, 行, 列) in m.errors {
        if !seen.insert((名.clone(), 行, 列)) {
            continue;
        }
        out.push(Issue {
            code: "E0301".to_string(),
            level: LEVEL_ERROR,
            line: 行,
            col: 列,
            message: format!("找不到这个名字：找不到名字「{名}」"),
            hint: format!(
                "「{名}」是在**块里**（循环体 / 如果分支 / 尝试体…）`令` 的 —— \
                 它只在那个块里有效（M231 块级作用域）。要在块外用它，就在块**之前**\
                 先 `令 {名} = …` 声明一下{后续}"),
            name: 名,
        });
    }
    out
}

// ---------------------------------------------------------------------------
// E0301 模块级「先用后定义」（桌面营造 D26）
// ---------------------------------------------------------------------------

fn top_binding_names(st: &Node) -> Vec<String> {
    match st.kind {
        "Assign" => {
            let mut flat: Vec<&Node> = Vec::new();
            if let Some(t) = field(st, "target") {
                flatten(t, &mut flat);
            }
            flat.into_iter().filter(|n| n.kind == "Name")
                .filter_map(name_id).collect()
        }
        "FuncDef" | "ClassDef" | "RecordDef" => {
            str_field(st, "name").into_iter().collect()
        }
        "Import" => {
            let nm = str_field(st, "name").unwrap_or_default();
            let al = str_field(st, "alias").filter(|s| !s.is_empty());
            vec![al.unwrap_or(nm)]
        }
        _ => Vec::new(),
    }
}

fn push_read(out: &mut Vec<(String, i64, i64)>, name: String, line: i64, col: i64,
             bound: &HashSet<String>) {
    if !bound.contains(&name) {
        out.push((name, line, col));
    }
}

fn immediate_reads_j(v: &J, out: &mut Vec<(String, i64, i64)>, bound: &HashSet<String>) {
    match v {
        J::Node(n) => immediate_reads_node(n, out, bound),
        J::List(items) => {
            for it in items {
                immediate_reads_j(it, out, bound);
            }
        }
        _ => {}
    }
}

fn immediate_reads_node(st: &Node, out: &mut Vec<(String, i64, i64)>,
                        bound: &HashSet<String>) {
    match st.kind {
        "Name" => {
            if let Some(id) = name_id(st) {
                let (line, col) = node_line_col(st);
                push_read(out, id, line, col, bound);
            }
        }
        "FuncDef" | "Lambda" => {
            for d in list_field(st, "defaults") {
                if !matches!(d, J::Null) {
                    immediate_reads_j(d, out, bound);
                }
            }
        }
        "ClassDef" => {
            for b in list_field(st, "body") {
                if let Some(n) = as_node(b) {
                    if n.kind == "FuncDef" {
                        continue;
                    }
                    immediate_reads_node(n, out, bound);
                }
            }
        }
        "RecordDef" => {
            if let Some(fields) = field(st, "fields") {
                immediate_reads_j(fields, out, bound);
            }
        }
        "If" => {
            for br in list_field(st, "branches") {
                if let J::List(items) = br {
                    if items.len() >= 2 {
                        immediate_reads_j(&items[0], out, bound);
                        immediate_reads_j(&items[1], out, bound);
                    }
                }
            }
            if let Some(v) = field(st, "orelse") {
                if !matches!(v, J::Null) {
                    immediate_reads_j(v, out, bound);
                }
            }
        }
        "For" => {
            if let Some(it) = field(st, "iter") {
                immediate_reads_j(it, out, bound);
            }
            let mut inner = bound.clone();
            let mut flat: Vec<&Node> = Vec::new();
            if let Some(t) = field(st, "target") {
                flatten(t, &mut flat);
            }
            for n in flat {
                if let Some(id) = name_id(n) {
                    inner.insert(id);
                }
            }
            if let Some(b) = field(st, "body") {
                immediate_reads_j(b, out, &inner);
            }
        }
        "Loop" | "While" => {
            for key in ["times", "test", "body"] {
                if let Some(v) = field(st, key) {
                    immediate_reads_j(v, out, bound);
                }
            }
        }
        "Try" => {
            for key in ["body", "finalbody"] {
                if let Some(v) = field(st, key) {
                    if !matches!(v, J::Null) {
                        immediate_reads_j(v, out, bound);
                    }
                }
            }
            for h in list_field(st, "handlers") {
                if let Some(hn) = as_node(h) {
                    if let Some(t) = field(hn, "type") {
                        immediate_reads_j(t, out, bound);
                    }
                    let mut inner = bound.clone();
                    if let Some(s) = str_field(hn, "name") {
                        if !s.is_empty() {
                            inner.insert(s);
                        }
                    }
                    if let Some(b) = field(hn, "body") {
                        immediate_reads_j(b, out, &inner);
                    }
                }
            }
        }
        "Assign" => {
            let op = str_field(st, "op").unwrap_or_default();
            if let Some(t) = field(st, "target") {
                if let Some(tn) = as_node(t) {
                    if tn.kind == "Name" {
                        if op != "=" {
                            if let Some(id) = name_id(tn) {
                                let (line, col) = node_line_col(tn);
                                push_read(out, id, line, col, bound);
                            }
                        }
                    } else {
                        immediate_reads_node(tn, out, bound);
                    }
                }
            }
            if let Some(v) = field(st, "value") {
                immediate_reads_j(v, out, bound);
            }
        }
        "ExprStmt" => {
            if let Some(v) = field(st, "expr") {
                immediate_reads_j(v, out, bound);
            }
        }
        "Return" | "Raise" => {
            if let Some(v) = field(st, "value") {
                if !matches!(v, J::Null) {
                    immediate_reads_j(v, out, bound);
                }
            }
        }
        "Global" | "Import" | "Break" | "Continue" | "Pass" => {}
        "Comprehension" => {
            if let Some(v) = field(st, "iter") {
                immediate_reads_j(v, out, bound);
            }
            let mut inner = bound.clone();
            if let Some(t) = field(st, "target") {
                let mut flat: Vec<&Node> = Vec::new();
                flatten(t, &mut flat);
                for n in flat {
                    if let Some(id) = name_id(n) {
                        inner.insert(id);
                    }
                }
            }
            for key in ["elt", "key", "value", "condition"] {
                if let Some(v) = field(st, key) {
                    if !matches!(v, J::Null) {
                        immediate_reads_j(v, out, &inner);
                    }
                }
            }
        }
        _ => {
            for (_, v) in &st.fields {
                match v {
                    J::Node(_) | J::List(_) => immediate_reads_j(v, out, bound),
                    _ => {}
                }
            }
        }
    }
}

fn forward_refs(prog: &Node) -> Vec<Issue> {
    let body: Vec<&Node> = list_field(prog, "body").into_iter()
        .filter_map(as_node).collect();
    let mut future: Vec<HashSet<String>> = vec![HashSet::new(); body.len()];
    let mut cum: HashSet<String> = HashSet::new();
    for i in (0..body.len()).rev() {
        future[i] = cum.clone();
        for n in top_binding_names(body[i]) {
            cum.insert(n);
        }
    }
    let mut defined: HashSet<String> = HashSet::new();
    let mut seen: HashSet<(String, i64, i64)> = HashSet::new();
    let mut out: Vec<Issue> = Vec::new();
    let empty: HashSet<String> = HashSet::new();
    for (i, st) in body.iter().enumerate() {
        let mut reads: Vec<(String, i64, i64)> = Vec::new();
        immediate_reads_node(st, &mut reads, &empty);
        if st.kind == "ClassDef" {
            if let Some(base) = str_field(st, "base") {
                if !base.is_empty() && future[i].contains(&base) && !defined.contains(&base) {
                    let (line, col) = node_line_col(st);
                    if seen.insert((base.clone(), line, col)) {
                        out.push(Issue {
                            code: "E0301".to_string(), level: LEVEL_ERROR, line, col,
                            message: format!("找不到这个名字：找不到名字「{base}」"),
                            hint: format!(
                                "「{base}」在这条模块级语句里被先用了，但它要到后面才定义（函数/类定义不会提升）——把「{base}」的定义移到前面"),
                            name: base,
                        });
                    }
                }
            }
        }
        for (名, 行, 列) in reads {
            if defined.contains(&名) || !future[i].contains(&名) {
                continue;
            }
            if !seen.insert((名.clone(), 行, 列)) {
                continue;
            }
            out.push(Issue {
                code: "E0301".to_string(), level: LEVEL_ERROR, line: 行, col: 列,
                message: format!("找不到这个名字：找不到名字「{名}」"),
                hint: format!(
                    "「{名}」在这条模块级语句里被先用了，但它要到后面才定义（函数/类定义不会提升）——把「{名}」的定义移到前面再使用"),
                name: 名,
            });
        }
        for n in top_binding_names(st) {
            defined.insert(n);
        }
    }
    out
}

// ---------------------------------------------------------------------------
// name.shadow_module（中文字形数据集 #4）
// ---------------------------------------------------------------------------

fn collect_scope_bindings(stmts: &[&Node], out: &mut HashSet<String>) {
    for st in stmts {
        match st.kind {
            "Assign" | "For" => {
                let mut flat: Vec<&Node> = Vec::new();
                if let Some(t) = field(st, "target") {
                    flatten(t, &mut flat);
                }
                for n in flat {
                    if let Some(id) = name_id(n) {
                        out.insert(id);
                    }
                }
                if st.kind == "For" {
                    let b: Vec<&Node> = list_field(st, "body").into_iter()
                        .filter_map(as_node).collect();
                    collect_scope_bindings(&b, out);
                }
            }
            "Loop" | "While" => {
                let b: Vec<&Node> = list_field(st, "body").into_iter()
                    .filter_map(as_node).collect();
                collect_scope_bindings(&b, out);
            }
            "If" => {
                for br in list_field(st, "branches") {
                    if let J::List(items) = br {
                        if items.len() >= 2 {
                            if let J::List(b) = &items[1] {
                                let vs: Vec<&Node> = b.iter().filter_map(as_node).collect();
                                collect_scope_bindings(&vs, out);
                            }
                        }
                    }
                }
                if let Some(J::List(items)) = field(st, "orelse") {
                    let vs: Vec<&Node> = items.iter().filter_map(as_node).collect();
                    collect_scope_bindings(&vs, out);
                }
            }
            "Try" => {
                let b: Vec<&Node> = list_field(st, "body").into_iter()
                    .filter_map(as_node).collect();
                collect_scope_bindings(&b, out);
                for h in list_field(st, "handlers") {
                    if let Some(hn) = as_node(h) {
                        if let Some(s) = str_field(hn, "name") {
                            if !s.is_empty() { out.insert(s); }
                        }
                        let hb: Vec<&Node> = list_field(hn, "body").into_iter()
                            .filter_map(as_node).collect();
                        collect_scope_bindings(&hb, out);
                    }
                }
                if let Some(J::List(items)) = field(st, "finalbody") {
                    let vs: Vec<&Node> = items.iter().filter_map(as_node).collect();
                    collect_scope_bindings(&vs, out);
                }
            }
            "FuncDef" | "ClassDef" | "RecordDef" => {
                if let Some(s) = str_field(st, "name") { out.insert(s); }
            }
            "Import" => {
                let nm = str_field(st, "name").unwrap_or_default();
                let al = str_field(st, "alias").filter(|s| !s.is_empty());
                out.insert(al.unwrap_or(nm));
            }
            _ => {}
        }
    }
}

struct ShadowCtx<'a> {
    imports: &'a HashMap<String, String>,
    out: Vec<Issue>,
    seen: HashSet<(String, i64, i64)>,
}

impl<'a> ShadowCtx<'a> {
    fn check_expr_j(&mut self, v: &J, shadow: &HashMap<String, String>) {
        match v {
            J::List(items) => {
                for it in items {
                    self.check_expr_j(it, shadow);
                }
            }
            J::Node(n) => {
                if n.kind == "Attr" {
                    if let Some(obj) = field(n, "obj").and_then(as_node) {
                        if obj.kind == "Name" {
                            if let Some(名字) = name_id(obj) {
                                if let (Some(类), Some(模块名)) =
                                    (shadow.get(&名字), self.imports.get(&名字)) {
                                    let 实 = str_field(n, "attr").unwrap_or_default();
                                    let (obj行, obj列) = node_line_col(obj);
                                    let 行 = field(n, "attr_line").and_then(int_at)
                                        .filter(|x| *x > 0).unwrap_or(obj行);
                                    let 列 = field(n, "attr_col").and_then(int_at)
                                        .filter(|x| *x > 0).unwrap_or(obj列);
                                    if self.seen.insert((名字.clone(), 行, 列)) {
                                        self.out.push(Issue {
                                            code: "name.shadow_module".to_string(),
                                            level: LEVEL_WARNING, line: 行, col: 列,
                                            message: format!("局部变量「{名字}」遮住了模块「{模块名}」"),
                                            hint: format!(
                                                "这里 `{名字}.{实}` 访问的是局部变量（{类}），不是模块「{模块名}」。给局部换个名字（如「项」），或给模块起别名：`导入 {模块名} 为 {模块名}库`，之后用 `{模块名}库.{实}(…)`"),
                                            name: 名字,
                                        });
                                    }
                                }
                            }
                        }
                    }
                }
                let mut kids: Vec<&Node> = Vec::new();
                child_nodes(n, &mut kids);
                for k in kids {
                    self.check_expr_node(k, shadow);
                }
            }
            _ => {}
        }
    }

    fn check_expr_node(&mut self, n: &Node, shadow: &HashMap<String, String>) {
        if n.kind == "Attr" {
            if let Some(obj) = field(n, "obj").and_then(as_node) {
                if obj.kind == "Name" {
                    if let Some(名字) = name_id(obj) {
                        if let (Some(类), Some(模块名)) =
                            (shadow.get(&名字), self.imports.get(&名字)) {
                            let 实 = str_field(n, "attr").unwrap_or_default();
                            let (obj行, obj列) = node_line_col(obj);
                            let 行 = field(n, "attr_line").and_then(int_at)
                                .filter(|x| *x > 0).unwrap_or(obj行);
                            let 列 = field(n, "attr_col").and_then(int_at)
                                .filter(|x| *x > 0).unwrap_or(obj列);
                            if self.seen.insert((名字.clone(), 行, 列)) {
                                self.out.push(Issue {
                                    code: "name.shadow_module".to_string(),
                                    level: LEVEL_WARNING, line: 行, col: 列,
                                    message: format!("局部变量「{名字}」遮住了模块「{模块名}」"),
                                    hint: format!(
                                        "这里 `{名字}.{实}` 访问的是局部变量（{类}），不是模块「{模块名}」。给局部换个名字（如「项」），或给模块起别名：`导入 {模块名} 为 {模块名}库`，之后用 `{模块名}库.{实}(…)`"),
                                    name: 名字,
                                });
                            }
                        }
                    }
                }
            }
        }
        let mut kids: Vec<&Node> = Vec::new();
        child_nodes(n, &mut kids);
        for k in kids {
            self.check_expr_node(k, shadow);
        }
    }

    fn walk_stmts(&mut self, stmts: &[&Node], shadow: &HashMap<String, String>) {
        for st in stmts {
            match st.kind {
                "FuncDef" => {
                    for d in list_field(st, "defaults") {
                        self.check_expr_j(d, shadow);
                    }
                    let body: Vec<&Node> = list_field(st, "body").into_iter()
                        .filter_map(as_node).collect();
                    let mut 局部: HashSet<String> = str_list_field(st, "params")
                        .into_iter().collect();
                    collect_scope_bindings(&body, &mut 局部);
                    for n in walk_nodes(st) {
                        if n.kind == "Global" {
                            for s in str_list_field(n, "names") {
                                局部.remove(&s);
                            }
                        }
                    }
                    let mut new_shadow = shadow.clone();
                    for 名 in &局部 {
                        if self.imports.contains_key(名) {
                            new_shadow.insert(名.clone(), "局部变量".to_string());
                        }
                    }
                    self.walk_stmts(&body, &new_shadow);
                }
                "ClassDef" => {
                    let body: Vec<&Node> = list_field(st, "body").into_iter()
                        .filter_map(as_node).collect();
                    let others: Vec<&Node> = body.into_iter()
                        .filter(|n| n.kind != "FuncDef").collect();
                    self.walk_stmts(&others, shadow);
                }
                "Lambda" => {
                    for d in list_field(st, "defaults") {
                        self.check_expr_j(d, shadow);
                    }
                    let body: Vec<&Node> = list_field(st, "body").into_iter()
                        .filter_map(as_node).collect();
                    let mut 局部: HashSet<String> = str_list_field(st, "params")
                        .into_iter().collect();
                    collect_scope_bindings(&body, &mut 局部);
                    let mut new_shadow = shadow.clone();
                    for 名 in &局部 {
                        if self.imports.contains_key(名) {
                            new_shadow.insert(名.clone(), "局部变量".to_string());
                        }
                    }
                    self.walk_stmts(&body, &new_shadow);
                }
                "Assign" => {
                    if let Some(v) = field(st, "value") {
                        self.check_expr_j(v, shadow);
                    }
                    if let Some(t) = field(st, "target") {
                        self.check_expr_j(t, shadow);
                    }
                }
                "ExprStmt" => {
                    if let Some(v) = field(st, "expr") {
                        self.check_expr_j(v, shadow);
                    }
                }
                "Return" | "Raise" => {
                    if let Some(v) = field(st, "value") {
                        if !matches!(v, J::Null) {
                            self.check_expr_j(v, shadow);
                        }
                    }
                }
                "If" => {
                    for br in list_field(st, "branches") {
                        if let J::List(items) = br {
                            if items.len() >= 2 {
                                self.check_expr_j(&items[0], shadow);
                                if let J::List(b) = &items[1] {
                                    let vs: Vec<&Node> = b.iter().filter_map(as_node).collect();
                                    self.walk_stmts(&vs, shadow);
                                }
                            }
                        }
                    }
                    if let Some(J::List(items)) = field(st, "orelse") {
                        let vs: Vec<&Node> = items.iter().filter_map(as_node).collect();
                        self.walk_stmts(&vs, shadow);
                    }
                }
                "For" => {
                    if let Some(v) = field(st, "iter") {
                        self.check_expr_j(v, shadow);
                    }
                    let mut 局部: HashSet<String> = HashSet::new();
                    if let Some(t) = field(st, "target") {
                        let mut flat: Vec<&Node> = Vec::new();
                        flatten(t, &mut flat);
                        for n in flat {
                            if let Some(id) = name_id(n) { 局部.insert(id); }
                        }
                    }
                    let mut new_shadow = shadow.clone();
                    for 名 in &局部 {
                        if self.imports.contains_key(名) {
                            new_shadow.insert(名.clone(), "循环变量".to_string());
                        }
                    }
                    let body: Vec<&Node> = list_field(st, "body").into_iter()
                        .filter_map(as_node).collect();
                    self.walk_stmts(&body, &new_shadow);
                }
                "Loop" | "While" => {
                    for key in ["times", "test"] {
                        if let Some(v) = field(st, key) {
                            self.check_expr_j(v, shadow);
                        }
                    }
                    let body: Vec<&Node> = list_field(st, "body").into_iter()
                        .filter_map(as_node).collect();
                    self.walk_stmts(&body, shadow);
                }
                "Try" => {
                    let body: Vec<&Node> = list_field(st, "body").into_iter()
                        .filter_map(as_node).collect();
                    self.walk_stmts(&body, shadow);
                    for h in list_field(st, "handlers") {
                        if let Some(hn) = as_node(h) {
                            if let Some(t) = field(hn, "type") {
                                self.check_expr_j(t, shadow);
                            }
                            let mut new_shadow = shadow.clone();
                            if let Some(s) = str_field(hn, "name") {
                                if !s.is_empty() && self.imports.contains_key(&s) {
                                    new_shadow.insert(s, "捕获变量".to_string());
                                }
                            }
                            let hb: Vec<&Node> = list_field(hn, "body").into_iter()
                                .filter_map(as_node).collect();
                            self.walk_stmts(&hb, &new_shadow);
                        }
                    }
                    if let Some(J::List(items)) = field(st, "finalbody") {
                        let vs: Vec<&Node> = items.iter().filter_map(as_node).collect();
                        self.walk_stmts(&vs, shadow);
                    }
                }
                "Import" => {}
                _ => {
                    for (_, v) in &st.fields {
                        match v {
                            J::Node(_) | J::List(_) => self.check_expr_j(v, shadow),
                            _ => {}
                        }
                    }
                }
            }
        }
    }
}

fn shadow_module(prog: &Node, sym: &Symbols) -> Vec<Issue> {
    let mut imports: HashMap<String, String> = HashMap::new();
    for st in list_field(prog, "body").into_iter().filter_map(as_node) {
        if st.kind == "Import" {
            let flag = |k: &str| field(st, k)
                .map(|v| matches!(v, J::Bool(true))).unwrap_or(false);
            if flag("from_python") || flag("from_local") {
                continue;
            }
            let name = str_field(st, "name").unwrap_or_default();
            if !sym.stdlib.contains(&name) {
                continue;
            }
            let alias = str_field(st, "alias").filter(|s| !s.is_empty());
            imports.insert(alias.unwrap_or_else(|| name.clone()), name);
        }
    }
    if imports.is_empty() {
        return Vec::new();
    }
    let body: Vec<&Node> = list_field(prog, "body").into_iter()
        .filter_map(as_node).collect();
    let mut 模块局部: HashSet<String> = HashSet::new();
    for st in &body {
        match st.kind {
            "Assign" | "For" => {
                let mut flat: Vec<&Node> = Vec::new();
                if let Some(t) = field(st, "target") {
                    flatten(t, &mut flat);
                }
                for n in flat {
                    if let Some(id) = name_id(n) { 模块局部.insert(id); }
                }
            }
            "FuncDef" | "ClassDef" | "RecordDef" => {
                if let Some(s) = str_field(st, "name") { 模块局部.insert(s); }
            }
            _ => {}
        }
    }
    let mut 模块遮蔽: HashMap<String, String> = HashMap::new();
    for 名 in &模块局部 {
        if imports.contains_key(名) {
            模块遮蔽.insert(名.clone(), "模块级变量".to_string());
        }
    }
    let mut ctx = ShadowCtx { imports: &imports, out: Vec::new(), seen: HashSet::new() };
    ctx.walk_stmts(&body, &模块遮蔽);
    ctx.out
}

// ---------------------------------------------------------------------------
// E0306 / call.discard（补齐 Python 侧 M296 的两条，保证两宿主一致）
// ---------------------------------------------------------------------------

fn decl_errors(prog: &Node) -> Vec<Issue> {
    jishi_frontend::declcheck::扫描(prog).into_iter().map(|v| Issue {
        code: "E0306".to_string(),
        level: LEVEL_ERROR,
        line: v.line,
        col: v.col,
        message: format!("函数里漏写 `令`：给「{}」赋值前要先 `令` 一个", v.name),
        hint: jishi_frontend::declcheck::提示(&v),
        name: v.name,
    }).collect()
}

fn discard_errors(prog: &Node) -> Vec<Issue> {
    const NAMES: [&str; 5] = ["映射", "过滤", "排序按", "排序按比较", "切片"];
    fn walk(stmts: &[&Node], out: &mut Vec<Issue>) {
        for st in stmts {
            if st.kind == "ExprStmt" {
                if let Some(expr) = field(st, "expr").and_then(as_node) {
                    if expr.kind == "Call" {
                        if let Some(fn_) = field(expr, "func").and_then(as_node) {
                            if fn_.kind == "Attr" {
                                let attr = str_field(fn_, "attr").unwrap_or_default();
                                let 类 = if NAMES.contains(&attr.as_str()) {
                                    Some("列表")
                                } else if attr == "合并" {
                                    Some("字典")
                                } else if matches!(attr.as_str(), "并集" | "交集" | "差集" | "对称差") {
                                    Some("集合")
                                } else {
                                    None
                                };
                                if let Some(容器) = 类 {
                                    if let Some(obj) = field(fn_, "obj").and_then(as_node) {
                                        if obj.kind == "Name" {
                                            if let Some(名) = name_id(obj) {
                                                let (line, col) = node_line_col(fn_);
                                                let 列 = field(fn_, "col").and_then(int_at)
                                                    .filter(|x| *x > 0).unwrap_or(col);
                                                let 行 = field(st, "line").and_then(int_at)
                                                    .filter(|x| *x > 0).unwrap_or(line);
                                                let (量, hint) = match 容器 {
                                                    "列表" => ("新列表（原列表不动）".to_string(),
                                                        if attr == "排序按" || attr == "排序按比较" {
                                                            format!("接住它：`结果 = {名}.{attr}(…)`；要就地排就用 `列表.排序(…)`")
                                                        } else {
                                                            format!("接住它：`结果 = {名}.{attr}(…)`")
                                                        }),
                                                    "字典" => ("新字典（原字典不动）".to_string(),
                                                        format!("接住它：`结果 = {名}.{attr}(…)`；要就地改就用 `字典.更新(…)`")),
                                                    _ => ("新集合（原集合不动）".to_string(),
                                                        format!("接住它：`结果 = {名}.{attr}(…)`")),
                                                };
                                                let message = format!("`{attr}` 返回的是{量}，这样丢掉返回值等于什么都没做");
                                                out.push(Issue {
                                                    code: "call.discard".to_string(),
                                                    level: LEVEL_WARNING,
                                                    line: 行, col: 列,
                                                    message,
                                                    hint,
                                                    name: attr,
                                                });
                                            }
                                        }
                                    }
                                }
                            }
                        }
                    }
                }
            }
            let body: Vec<&Node> = list_field(st, "body").into_iter()
                .filter_map(as_node).collect();
            if matches!(st.kind, "FuncDef" | "ClassDef" | "For" | "Loop" | "While") {
                walk(&body, out);
            }
            if st.kind == "Try" {
                let body: Vec<&Node> = list_field(st, "body").into_iter()
                    .filter_map(as_node).collect();
                walk(&body, out);
                for h in list_field(st, "handlers") {
                    if let Some(hn) = as_node(h) {
                        let hb: Vec<&Node> = list_field(hn, "body").into_iter()
                            .filter_map(as_node).collect();
                        walk(&hb, out);
                    }
                }
                let fb: Vec<&Node> = list_field(st, "finalbody").into_iter()
                    .filter_map(as_node).collect();
                walk(&fb, out);
            }
            if st.kind == "If" {
                for br in list_field(st, "branches") {
                    if let J::List(items) = br {
                        if items.len() >= 2 {
                            if let J::List(b) = &items[1] {
                                let vs: Vec<&Node> = b.iter().filter_map(as_node).collect();
                                walk(&vs, out);
                            }
                        }
                    }
                }
                if let Some(J::List(items)) = field(st, "orelse") {
                    let vs: Vec<&Node> = items.iter().filter_map(as_node).collect();
                    walk(&vs, out);
                }
            }
            if st.kind == "Try" {
                walk(&body, out);
                for h in list_field(st, "handlers") {
                    if let Some(hn) = as_node(h) {
                        let hb: Vec<&Node> = list_field(hn, "body").into_iter()
                            .filter_map(as_node).collect();
                        walk(&hb, out);
                    }
                }
                if let Some(J::List(items)) = field(st, "finalbody") {
                    let vs: Vec<&Node> = items.iter().filter_map(as_node).collect();
                    walk(&vs, out);
                }
            }
        }
    }
    let body: Vec<&Node> = list_field(prog, "body").into_iter()
        .filter_map(as_node).collect();
    let mut out: Vec<Issue> = Vec::new();
    walk(&body, &mut out);
    out
}

pub(crate) fn m334_issues(prog: &Node, sym: &Symbols, filename: &str) -> Vec<Issue> {
    let mut out: Vec<Issue> = Vec::new();
    let decls = decl_errors(prog);
    let 漏令名: HashSet<String> = decls.iter().map(|i| i.name.clone()).collect();
    out.extend(decls);
    out.extend(discard_errors(prog));
    out.extend(block_scope_errors(prog, filename).into_iter()
        .filter(|i| !漏令名.contains(&i.name)));
    out.extend(forward_refs(prog));
    out.extend(shadow_module(prog, sym));
    out
}
