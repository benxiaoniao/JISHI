//! 极简 JSON 解析器（零依赖，M13.3）。
//!
//! 只解析基石字节码格式（M13.1）需要的数据类型：
//! 对象 / 数组 / 字符串 / 整数 / 浮点 / 布尔 / null。
//! 不支持数字里的科学计数法等花哨写法（字节码格式用不到）。

use std::collections::BTreeMap;

#[derive(Debug, Clone, PartialEq)]
pub enum Json {
    Null,
    Bool(bool),
    Int(i128),   // 大整数（M32）：i64 装不下 Python 的任意精度 int 字面量
    Float(f64),
    Str(String),
    Arr(Vec<Json>),
    Obj(BTreeMap<String, Json>),
}

impl Json {
    pub fn get(&self, key: &str) -> Option<&Json> {
        match self {
            Json::Obj(m) => m.get(key),
            _ => None,
        }
    }
    /// 取 128 位整数（大整数常量用，见 M32）。
    pub fn as_i128(&self) -> Option<i128> {
        match self {
            Json::Int(i) => Some(*i),
            _ => None,
        }
    }
    /// 取 64 位整数（指令流里的操作数都是小整数，装得下）。
    pub fn as_i64(&self) -> Option<i64> {
        match self {
            Json::Int(i) => i64::try_from(*i).ok(),
            _ => None,
        }
    }
    pub fn as_f64(&self) -> Option<f64> {
        match self {
            Json::Float(f) => Some(*f),
            Json::Int(i) => Some(*i as f64),
            _ => None,
        }
    }
    pub fn as_str(&self) -> Option<&str> {
        match self {
            Json::Str(s) => Some(s),
            _ => None,
        }
    }
    pub fn as_bool(&self) -> Option<bool> {
        match self {
            Json::Bool(b) => Some(*b),
            _ => None,
        }
    }
    pub fn as_array(&self) -> Option<&Vec<Json>> {
        match self {
            Json::Arr(a) => Some(a),
            _ => None,
        }
    }
    /// 取对象（`local_hints` 这种「键是字符串的映射」用，见 R6.6）。
    pub fn as_obj(&self) -> Option<&BTreeMap<String, Json>> {
        match self {
            Json::Obj(m) => Some(m),
            _ => None,
        }
    }
}

pub fn parse(text: &str) -> Result<Json, String> {
    let mut p = Parser { bytes: text.as_bytes(), text, pos: 0 };
    let v = p.parse_value()?;
    p.skip_ws();
    if p.pos != p.bytes.len() {
        return Err(format!("第 {} 字节处有多余内容", p.pos));
    }
    Ok(v)
}

/// M364：**保序** JSON 版本（对象键按原文出现顺序保存）。
///
/// 只给 `--前端 自举 --ast` 用：自举语法器的 AST 节点字段顺序就是建字典时的
/// 插入顺序（与 Rust/Python 语法器一致），而 `Json::Obj` 是 `BTreeMap` 会按
/// 字典序重排 —— 重排后 `dump_ast` 的字段顺序就和 Rust 前端对不上。
/// 其余地方仍用 [`parse`]（键序无关，`BTreeMap` 更快/可查）。
#[derive(Debug, Clone)]
pub enum 有序Json {
    Null,
    Bool(bool),
    Int(i128),
    Float(f64),
    Str(String),
    Arr(Vec<有序Json>),
    Obj(Vec<(String, 有序Json)>),
}

pub fn parse_有序(text: &str) -> Result<有序Json, String> {
    let mut p = Parser { bytes: text.as_bytes(), text, pos: 0 };
    let v = p.parse_value_有序()?;
    p.skip_ws();
    if p.pos != p.bytes.len() {
        return Err(format!("第 {} 字节处有多余内容", p.pos));
    }
    Ok(v)
}

struct Parser<'a> {
    bytes: &'a [u8],
    /// 原文（与 `bytes` 同源）。用途：**无转义的字符串可以零拷贝切片**。
    /// 是 `&str` ⇒ 任何切片都必然是合法 UTF-8（不用再验一遍）。
    text: &'a str,
    pos: usize,
}

impl<'a> Parser<'a> {
    fn skip_ws(&mut self) {
        while self.pos < self.bytes.len() {
            match self.bytes[self.pos] {
                b' ' | b'\t' | b'\n' | b'\r' => self.pos += 1,
                _ => break,
            }
        }
    }

    fn peek(&self) -> Option<u8> {
        self.bytes.get(self.pos).copied()
    }

    fn parse_value(&mut self) -> Result<Json, String> {
        self.skip_ws();
        match self.peek() {
            Some(b'{') => self.parse_object(),
            Some(b'[') => self.parse_array(),
            Some(b'"') => self.parse_string().map(Json::Str),
            Some(b't') => self.parse_literal("true", Json::Bool(true)),
            Some(b'f') => self.parse_literal("false", Json::Bool(false)),
            Some(b'n') => self.parse_literal("null", Json::Null),
            Some(c) if c == b'-' || c.is_ascii_digit() => self.parse_number(),
            Some(c) => Err(format!("第 {} 字节处有非法字符 {}", self.pos, c as char)),
            None => Err("意外到达输入末尾".to_string()),
        }
    }

    fn parse_value_有序(&mut self) -> Result<有序Json, String> {
        self.skip_ws();
        match self.peek() {
            Some(b'{') => self.parse_object_有序(),
            Some(b'[') => self.parse_array_有序(),
            Some(b'"') => self.parse_string().map(有序Json::Str),
            Some(b't') => { self.parse_literal("true", Json::Bool(true))?; Ok(有序Json::Bool(true)) }
            Some(b'f') => { self.parse_literal("false", Json::Bool(false))?; Ok(有序Json::Bool(false)) }
            Some(b'n') => { self.parse_literal("null", Json::Null)?; Ok(有序Json::Null) }
            Some(c) if c == b'-' || c.is_ascii_digit() => match self.parse_number()? {
                Json::Int(i) => Ok(有序Json::Int(i)),
                Json::Float(f) => Ok(有序Json::Float(f)),
                _ => Err(format!("第 {} 字节处数字解析失败", self.pos)),
            },
            Some(c) => Err(format!("第 {} 字节处有非法字符 {}", self.pos, c as char)),
            None => Err("意外到达输入末尾".to_string()),
        }
    }

    fn parse_object_有序(&mut self) -> Result<有序Json, String> {
        self.pos += 1; // {
        let mut pairs: Vec<(String, 有序Json)> = Vec::new();
        self.skip_ws();
        if self.peek() == Some(b'}') {
            self.pos += 1;
            return Ok(有序Json::Obj(pairs));
        }
        loop {
            self.skip_ws();
            let key = self.parse_string()?;
            self.skip_ws();
            if self.peek() != Some(b':') {
                return Err(format!("第 {} 字节处缺冒号", self.pos));
            }
            self.pos += 1;
            let val = self.parse_value_有序()?;
            pairs.push((key, val));
            self.skip_ws();
            match self.peek() {
                Some(b',') => { self.pos += 1; }
                Some(b'}') => { self.pos += 1; return Ok(有序Json::Obj(pairs)); }
                _ => return Err(format!("第 {} 字节处对象未闭合", self.pos)),
            }
        }
    }

    fn parse_array_有序(&mut self) -> Result<有序Json, String> {
        self.pos += 1; // [
        let mut arr = Vec::new();
        self.skip_ws();
        if self.peek() == Some(b']') {
            self.pos += 1;
            return Ok(有序Json::Arr(arr));
        }
        loop {
            let val = self.parse_value_有序()?;
            arr.push(val);
            self.skip_ws();
            match self.peek() {
                Some(b',') => { self.pos += 1; }
                Some(b']') => { self.pos += 1; return Ok(有序Json::Arr(arr)); }
                _ => return Err(format!("第 {} 字节处数组未闭合", self.pos)),
            }
        }
    }

    fn parse_literal(&mut self, lit: &str, val: Json) -> Result<Json, String> {
        if self.bytes[self.pos..].starts_with(lit.as_bytes()) {
            self.pos += lit.len();
            Ok(val)
        } else {
            Err(format!("第 {} 字节处解析失败", self.pos))
        }
    }

    fn parse_object(&mut self) -> Result<Json, String> {
        self.pos += 1; // {
        let mut map = BTreeMap::new();
        self.skip_ws();
        if self.peek() == Some(b'}') {
            self.pos += 1;
            return Ok(Json::Obj(map));
        }
        loop {
            self.skip_ws();
            let key = self.parse_string()?;
            self.skip_ws();
            if self.peek() != Some(b':') {
                return Err(format!("第 {} 字节处缺冒号", self.pos));
            }
            self.pos += 1;
            let val = self.parse_value()?;
            map.insert(key, val);
            self.skip_ws();
            match self.peek() {
                Some(b',') => { self.pos += 1; }
                Some(b'}') => { self.pos += 1; return Ok(Json::Obj(map)); }
                _ => return Err(format!("第 {} 字节处对象未闭合", self.pos)),
            }
        }
    }

    fn parse_array(&mut self) -> Result<Json, String> {
        self.pos += 1; // [
        let mut arr = Vec::new();
        self.skip_ws();
        if self.peek() == Some(b']') {
            self.pos += 1;
            return Ok(Json::Arr(arr));
        }
        loop {
            let val = self.parse_value()?;
            arr.push(val);
            self.skip_ws();
            match self.peek() {
                Some(b',') => { self.pos += 1; }
                Some(b']') => { self.pos += 1; return Ok(Json::Arr(arr)); }
                _ => return Err(format!("第 {} 字节处数组未闭合", self.pos)),
            }
        }
    }

    fn parse_string(&mut self) -> Result<String, String> {
        self.pos += 1; // "
        // 🟢 M216：**无转义字符串零拷贝切片的快路径**。
        //
        // 原来是一律「逐字节 `out.push()`」—— 对 `"类别"` 这种 6 字节的键，
        // 就是 6 次 push + 一次 String 分配；一个 1.5 MB 的快照里有 8 万个
        // 这样的短串。快路径只做「扫到引号」+ 一次切片转换（`&str` 切片天然
        // 是合法 UTF-8，不用验）。
        //
        // 有转义的走下面的慢路径（`\n` / `\uXXXX` 这些必须真解）。
        {
            let 起 = self.pos;
            let mut i = 起;
            while i < self.bytes.len() {
                match self.bytes[i] {
                    b'"' => {
                        // 安全：`text` 是 `&str`，任意字节边界上的切片都合法
                        //（`bytes[i] == b'"'` 且 `i` 由逐字节推进得到，
                        //  引号本身是 1 字节 ASCII ⇒ `i` 必是字符边界）。
                        let s = unsafe { self.text.get_unchecked(起..i) };
                        self.pos = i + 1;
                        return Ok(s.to_string());
                    }
                    b'\\' => break, // 有转义，退回慢路径
                    _ => i += 1,
                }
            }
        }
        let mut out = String::new();
        loop {
            let c = match self.peek() {
                Some(c) => c,
                None => return Err("字符串未闭合".to_string()),
            };
            match c {
                b'"' => { self.pos += 1; return Ok(out); }
                b'\\' => {
                    self.pos += 1;
                    let esc = self.peek().ok_or("转义未完成")?;
                    self.pos += 1;
                    match esc {
                        b'"' => out.push('"'),
                        b'\\' => out.push('\\'),
                        b'n' => out.push('\n'),
                        b't' => out.push('\t'),
                        b'r' => out.push('\r'),
                        b'/' => out.push('/'),
                        b'b' => out.push('\u{8}'),
                        b'f' => out.push('\u{c}'),
                        b'u' => {
                            // \uXXXX
                            let hex = &self.bytes[self.pos..self.pos + 4];
                            self.pos += 4;
                            let code = u32::from_str_radix(std::str::from_utf8(hex).unwrap_or(""), 16)
                                .map_err(|_| "非法 unicode 转义".to_string())?;
                            if let Some(c) = char::from_u32(code) {
                                out.push(c);
                            } else {
                                return Err("非法 unicode 码点".to_string());
                            }
                        }
                        _ => return Err("非法转义字符".to_string()),
                    }
                }
                _ => {
                    // UTF-8 多字节
                    let len = utf8_len(c);
                    let end = self.pos + len;
                    if end > self.bytes.len() {
                        return Err("字符串 UTF-8 截断".to_string());
                    }
                    let s = std::str::from_utf8(&self.bytes[self.pos..end])
                        .map_err(|_| "非法 UTF-8".to_string())?;
                    out.push_str(s);
                    self.pos = end;
                }
            }
        }
    }

    fn parse_number(&mut self) -> Result<Json, String> {
        let start = self.pos;
        if self.peek() == Some(b'-') { self.pos += 1; }
        let mut is_float = false;
        let mut seen_e = false;
        while let Some(c) = self.peek() {
            if c.is_ascii_digit() { self.pos += 1; }
            else if c == b'.' && !is_float { is_float = true; self.pos += 1; }
            // 注意 `1e+20` **没有小数点**，所以这里不能要求先见过 '.'
            else if (c == b'e' || c == b'E') && !seen_e {
                seen_e = true;
                // 科学计数法（M33 修）：Python 的 json.dumps 写浮点用的是
                // `repr`，`1e20` 会写成 `1e+20`、`1e-7` 写成 `1e-07`。
                // 以前这里不认 `e`，于是**带这类浮点常量的程序直接加载失败**
                // （报「对象未闭合」这种看不懂的错），不只是 `json` 模块的事。
                is_float = true;
                self.pos += 1;
                if matches!(self.peek(), Some(b'+') | Some(b'-')) { self.pos += 1; }
            }
            else { break; }
        }
        let s = std::str::from_utf8(&self.bytes[start..self.pos]).map_err(|_| "非法数字".to_string())?;
        if is_float {
            s.parse::<f64>().map(Json::Float).map_err(|_| "非法浮点".to_string())
        } else {
            // 用 i128：字节码里的整数常量可能超出 i64（M32）
            s.parse::<i128>().map(Json::Int).map_err(|_| "非法整数".to_string())
        }
    }
}

fn utf8_len(b: u8) -> usize {
    if b < 0x80 { 1 }
    else if b >> 5 == 0b110 { 2 }
    else if b >> 4 == 0b1110 { 3 }
    else if b >> 3 == 0b11110 { 4 }
    else { 1 }
}

/// `Json` → JSON 文本（M382：`--ast-json` 用；键按 `BTreeMap` 字典序输出，确定性）。
pub fn stringify(v: &Json) -> String {
    let mut out = String::new();
    write_json(v, &mut out);
    out
}

fn write_json(v: &Json, out: &mut String) {
    match v {
        Json::Null => out.push_str("null"),
        Json::Bool(b) => out.push_str(if *b { "true" } else { "false" }),
        Json::Int(i) => out.push_str(&i.to_string()),
        Json::Float(f) => {
            if f.is_nan() || f.is_infinite() {
                out.push_str("null");
            } else {
                let s = f.to_string();
                out.push_str(&s);
                if !s.contains('.') && !s.contains('e') && !s.contains('E') {
                    out.push_str(".0");
                }
            }
        }
        Json::Str(s) => write_json_str(s, out),
        Json::Arr(items) => {
            out.push('[');
            for (i, it) in items.iter().enumerate() {
                if i > 0 { out.push(','); }
                write_json(it, out);
            }
            out.push(']');
        }
        Json::Obj(m) => {
            out.push('{');
            for (i, (k, val)) in m.iter().enumerate() {
                if i > 0 { out.push(','); }
                write_json_str(k, out);
                out.push(':');
                write_json(val, out);
            }
            out.push('}');
        }
    }
}

fn write_json_str(s: &str, out: &mut String) {
    out.push('"');
    for c in s.chars() {
        match c {
            '"' => out.push_str("\\\""),
            '\\' => out.push_str("\\\\"),
            '\n' => out.push_str("\\n"),
            '\r' => out.push_str("\\r"),
            '\t' => out.push_str("\\t"),
            c if (c as u32) < 0x20 => out.push_str(&format!("\\u{:04x}", c as u32)),
            c => out.push(c),
        }
    }
    out.push('"');
}

