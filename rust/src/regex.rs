//! 标准库 `正则`（Python 侧 `jishi/stdlib/正则.py`，6 个函数）。
//!
//! **引擎自己写**（没有 `regex` / `fancy-regex` crate）。做法是
//! 「语法树 + 回溯匹配」——不用编译成字节码，因为标准库这边用到的模式
//! 都很短，回溯法够用，代码量也小得多。
//!
//! ## 支持的范围
//!
//! | 类别 | 支持 |
//! |---|---|
//! | 字面量 / `.` | ✅（`.` 不匹配换行，与 Python 默认一致） |
//! | 字符类 | `[abc]` `[^abc]` `[a-z]`，类内可用 `\d` `\w` `\s` |
//! | 量词 | `*` `+` `?` `{m}` `{m,}` `{m,n}`，以及非贪婪 `*?` `+?` `??` `{m,n}?` |
//! | 分组 | `(...)` `(?:...)` `(?P<名>...)`（名字只作文档） |
//! | 内联标志（M321） | `(?i)` 忽略大小写、`(?m)` 多行（`^`/`$` 匹配每行）—— 可连写 `(?im)`，写在开头作用全串；`(?i:...)` / `(?-i:...)` 只作用一组 |
//! | 前后查看 | `(?=...)` `(?!...)` |
//! | 锚点 | `^` `$` `\A` `\Z` `\b` `\B` |
//! | 简写类 | `\d` `\D` `\w` `\W` `\s` `\S`（都按 Unicode 判，与 Python 3 一致） |
//! | 反向引用 | `\1`…`\9` |
//! | 转义 | `\n` `\t` `\r` `\f` `\v` `\0` `\xHH` `\uXXXX` `\\` 等 |
//!
//! **不支持**（会明确报错或按字面处理，不会静默给错）：`(?s)` / `(?x)` 等其它标志、
//! 占有量词 `*+`、条件组、`\p{...}`。
//!
//! `查找全部` 的返回形状照 Python 的 `findall`：没有分组给「整个匹配」，
//! 一个分组给「那个分组」，两个以上给元组（基石这边是列表）。
//! 分组没参与匹配时 Python 给 `None`，这里给空文本——这一点不同，见下。

use crate::BuiltinHost;
use std::cell::Cell;
use std::collections::HashMap;

// ---------------------------------------------------------------------------
// 回溯步数上限（M161）
// ---------------------------------------------------------------------------
//
// ## 为什么要有
//
// 这个引擎是**回溯**的。`(a+)+$` 配「一串 a 加一个 b」会指数爆炸：
// 实测 20 个 a 用 0.14 秒、24 个 1.02 秒、**28 个就 15 秒回不来**。
// 用户写错一条正则（或处理一段脏数据）就能把程序挂死 —— 不报错、不崩，
// 只是卡着，只能 Ctrl-C。
//
// ## 做法
//
// 每次进 `match_one` 记一步；超过上限就**放弃匹配**并立一个「超限」旗子，
// 由入口函数翻译成中文报错。这样同一个模式在正常文本上照旧（几万步就完了），
// 只有真的在爆炸时才被打断。
//
// ⚠️ **平台差异（如实记）**：Python 用 CPython 的 `re`、Node 用 JS `RegExp`，
//    那两个引擎**没有步数上限**，也没法从外面加。所以「ReDoS 保护」目前只在
//    **Rust 宿主（也就是发行版）**上成立，另两个宿主是已知边界（见
//    `docs/路线图-0.3.x.md` 的 M161 与语言卡里的提醒）。
const 步数上限: u64 = 20_000_000;

thread_local! {
    /// 本轮匹配已经走了多少步（每次调用 `正则.*` 前清零）
    static 已走步数: Cell<u64> = const { Cell::new(0) };
    /// 本轮是否已经超限（超了就不再继续试，直接把 false 往上冒）
    static 已超限: Cell<bool> = const { Cell::new(false) };
}

/// 开始一轮匹配：清零计数。
fn 重置步数() {
    已走步数.with(|c| c.set(0));
    已超限.with(|c| c.set(false));
}

/// 这一轮是否超限（入口函数在匹配失败后问它，决定报不报错）。
fn 超限了吗() -> bool {
    已超限.with(|c| c.get())
}

/// 记一步；返回 `true` 表示**还能继续**（`false` = 超限，立刻停手）。
fn 记一步() -> bool {
    if 已超限.with(|c| c.get()) {
        return false;
    }
    已走步数.with(|c| {
        let n = c.get() + 1;
        c.set(n);
        if n > 步数上限 {
            已超限.with(|x| x.set(true));
            return false;
        }
        true
    })
}

/// 超限时报的那句话（各入口共用）。
fn 太复杂了() -> String {
    format!(
        "正则太复杂：回溯超过 {} 步还没算完（多半是嵌套量词，如 (a+)+）。\
         请改写模式，别让两个量词套在一起",
        步数上限)
}

use crate::stdlib::{as_text, need, table, R};
use crate::{err, JishiError, Val};

// ---------------------------------------------------------------------------
// 语法树
// ---------------------------------------------------------------------------

#[derive(Clone, Debug)]
enum CItem {
    Ch(char),
    Range(char, char),
    /// `\d` / `\D`（`true` 表示取反）
    Digit(bool),
    /// `\w` / `\W`
    Word(bool),
    /// `\s` / `\S`
    Space(bool),
}

#[derive(Clone, Debug)]
enum Node {
    /// `icase` 来自内联标志 `(?i)`（解析期就烘进节点，匹配期不用带状态）
    Char { c: char, icase: bool },
    Any,
    Class { neg: bool, items: Vec<CItem>, icase: bool },
    /// `^` —— `multiline` 来自 `(?m)`（行首也匹配）
    Start { multiline: bool },
    /// `$` —— `multiline` 来自 `(?m)`（行尾也匹配）
    End { multiline: bool },
    TextStart,
    TextEnd,
    WordBoundary(bool),
    Group { idx: usize, capturing: bool, inner: Box<Node> },
    Look { neg: bool, inner: Box<Node> },
    BackRef { idx: usize, icase: bool },
    Concat(Vec<Node>),
    Alt(Vec<Node>),
    Repeat { inner: Box<Node>, min: u32, max: u32, greedy: bool },
}

#[derive(Clone)]
struct Prog {
    root: Node,
    ngroups: usize,
}

type Caps = Vec<Option<(usize, usize)>>;

// ---------------------------------------------------------------------------
// 字符判定（与 Python 3 的 str 模式一致：按 Unicode）
// ---------------------------------------------------------------------------

fn is_word(c: char) -> bool {
    c.is_alphanumeric() || c == '_'
}

fn is_digit(c: char) -> bool {
    // Python 的 `\d` 是 Unicode 的 Nd；用「ASCII + 各数字区块」近似
    c.is_ascii_digit() || (c.is_numeric() && !c.is_alphabetic() && {
        // 排除 `一`、`Ⅷ` 这类「数值字符但非十进制数字」
        let u = c as u32;
        (0x0660..=0x0669).contains(&u)
            || (0x06F0..=0x06F9).contains(&u)
            || (0x0966..=0x096F).contains(&u)
            || (0x09E6..=0x09EF).contains(&u)
            || (0x0A66..=0x0A6F).contains(&u)
            || (0x0AE6..=0x0AEF).contains(&u)
            || (0x0B66..=0x0B6F).contains(&u)
            || (0x0BE6..=0x0BEF).contains(&u)
            || (0x0C66..=0x0C6F).contains(&u)
            || (0x0CE6..=0x0CEF).contains(&u)
            || (0x0D66..=0x0D6F).contains(&u)
            || (0x0E50..=0x0E59).contains(&u)
            || (0x0ED0..=0x0ED9).contains(&u)
            || (0x0F20..=0x0F29).contains(&u)
            || (0xFF10..=0xFF19).contains(&u)
    })
}

fn is_space(c: char) -> bool {
    c.is_whitespace() || matches!(c as u32, 0x1C..=0x1F)
}

// ---------------------------------------------------------------------------
// 解析
// ---------------------------------------------------------------------------

struct Parser {
    p: Vec<char>,
    i: usize,
    ngroups: usize,
    /// 当前生效的内联标志（M321）：`(?i)` 忽略大小写、`(?m)` 多行
    icase: bool,
    multiline: bool,
}

impl Parser {
    fn peek(&self) -> Option<char> {
        self.p.get(self.i).copied()
    }

    fn bad<T>(&self, msg: &str) -> Result<T, JishiError> {
        Err(err("值错误", format!("正则表达式写错了：{msg}")))
    }

    /// 解析 `(?im-...)` 里的标志字母（停在 `:` 或 `)` 上）。
    fn consume_flags(&mut self) -> Result<(bool, bool), JishiError> {
        let mut ic = self.icase;
        let mut ml = self.multiline;
        let mut neg = false;
        let mut saw = false;
        while let Some(c) = self.peek() {
            match c {
                'i' => {
                    saw = true;
                    if neg { ic = false } else { ic = true }
                    self.i += 1;
                }
                'm' => {
                    saw = true;
                    if neg { ml = false } else { ml = true }
                    self.i += 1;
                }
                '-' if !neg => {
                    neg = true;
                    self.i += 1;
                }
                '-' => return self.bad("标志组里「-」写了两次"),
                ':' | ')' => break,
                other => {
                    return self.bad(&format!(
                        "不支持的标志「{other}」（只支持 i 和 m）"));
                }
            }
        }
        if !saw {
            return self.bad("标志组里没写标志（例如 (?i) 或 (?im:...)）");
        }
        Ok((ic, ml))
    }

    fn alt(&mut self) -> Result<Node, JishiError> {
        let mut parts = vec![self.concat()?];
        while self.peek() == Some('|') {
            self.i += 1;
            parts.push(self.concat()?);
        }
        Ok(if parts.len() == 1 {
            parts.pop().unwrap()
        } else {
            Node::Alt(parts)
        })
    }

    fn concat(&mut self) -> Result<Node, JishiError> {
        let mut items = Vec::new();
        while let Some(c) = self.peek() {
            if c == '|' || c == ')' {
                break;
            }
            items.push(self.repeat()?);
        }
        Ok(if items.len() == 1 {
            items.pop().unwrap()
        } else {
            Node::Concat(items)
        })
    }

    fn repeat(&mut self) -> Result<Node, JishiError> {
        let atom = self.atom()?;
        let (min, max) = match self.peek() {
            Some('*') => {
                self.i += 1;
                (0, u32::MAX)
            }
            Some('+') => {
                self.i += 1;
                (1, u32::MAX)
            }
            Some('?') => {
                self.i += 1;
                (0, 1)
            }
            Some('{') => {
                // `{m}` / `{m,}` / `{m,n}`；不是量词就当字面量（Python 同）
                match self.try_braces() {
                    Some(v) => v,
                    None => return Ok(atom),
                }
            }
            _ => return Ok(atom),
        };
        // 非贪婪
        let greedy = if self.peek() == Some('?') {
            self.i += 1;
            false
        } else {
            true
        };
        if self.peek() == Some('*') || self.peek() == Some('+') || self.peek() == Some('?') {
            return self.bad("量词不能连着写两次（比如 `a**`）");
        }
        Ok(Node::Repeat { inner: Box::new(atom), min, max, greedy })
    }

    fn try_braces(&mut self) -> Option<(u32, u32)> {
        let save = self.i;
        self.i += 1; // 跳过 '{'
        let mut lo = String::new();
        while matches!(self.peek(), Some(c) if c.is_ascii_digit()) {
            lo.push(self.p[self.i]);
            self.i += 1;
        }
        if lo.is_empty() {
            self.i = save;
            return None;
        }
        let lo_v: u32 = lo.parse().ok()?;
        match self.peek() {
            Some('}') => {
                self.i += 1;
                Some((lo_v, lo_v))
            }
            Some(',') => {
                self.i += 1;
                let mut hi = String::new();
                while matches!(self.peek(), Some(c) if c.is_ascii_digit()) {
                    hi.push(self.p[self.i]);
                    self.i += 1;
                }
                if self.peek() != Some('}') {
                    self.i = save;
                    return None;
                }
                self.i += 1;
                if hi.is_empty() {
                    Some((lo_v, u32::MAX))
                } else {
                    let hi_v: u32 = hi.parse().ok()?;
                    Some((lo_v, hi_v))
                }
            }
            _ => {
                self.i = save;
                None
            }
        }
    }

    fn atom(&mut self) -> Result<Node, JishiError> {
        let c = match self.peek() {
            Some(c) => c,
            None => return self.bad("表达式不该在这里结束"),
        };
        match c {
            '(' => {
                self.i += 1;
                let mut capturing = true;
                let mut look: Option<bool> = None;
                if self.peek() == Some('?') {
                    self.i += 1;
                    match self.peek() {
                        Some(':') => {
                            self.i += 1;
                            capturing = false;
                        }
                        Some('=') => {
                            self.i += 1;
                            capturing = false;
                            look = Some(false);
                        }
                        Some('!') => {
                            self.i += 1;
                            capturing = false;
                            look = Some(true);
                        }
                        Some('P') => {
                            // `(?P<名字>...)`：名字只作文档
                            self.i += 1;
                            if self.peek() != Some('<') {
                                return self.bad("`(?P` 后面要跟 `<名字>`");
                            }
                            while self.peek().is_some() && self.peek() != Some('>') {
                                self.i += 1;
                            }
                            if self.peek() != Some('>') {
                                return self.bad("组名没有收尾的 `>`");
                            }
                            self.i += 1;
                        }
                        Some(fc) if fc == 'i' || fc == 'm' || fc == '-' => {
                            // M321：内联标志。`(?i:...)` 只作用这一组；
                            // 独立的 `(?i)` 只能写在最开头（compile() 已剥掉），
                            // 写在中途与 Python 3.11+ 一样报错。
                            let (on_i, on_m) = self.consume_flags()?;
                            match self.peek() {
                                Some(':') => {
                                    self.i += 1;
                                    let save_i = self.icase;
                                    let save_m = self.multiline;
                                    self.icase = on_i;
                                    self.multiline = on_m;
                                    let inner = self.alt()?;
                                    self.icase = save_i;
                                    self.multiline = save_m;
                                    if self.peek() != Some(')') {
                                        return self.bad("括号没有配对");
                                    }
                                    self.i += 1;
                                    return Ok(inner);
                                }
                                Some(')') => {
                                    return self.bad(
                                        "全局标志（如 (?i)）只能写在表达式最开头；\
                                         只想作用一小段请写 (?i:...)");
                                }
                                _ => return self.bad("标志组写错了：`(?i)` 或 `(?i:...)`"),
                            }
                        }
                        other => {
                            if let Some(oc) = other {
                                if oc.is_ascii_alphabetic() {
                                    return self.bad(&format!(
                                        "不支持的标志或分组「{oc}」（只支持标志 i、m；\
                                         分组支持 `(?:`、`(?=`、`(?!`、`(?P<名>`）"));
                                }
                            }
                            return self.bad(&format!(
                                "不支持的分组写法 `(?{}`（目前只支持 `(?:`、`(?=`、`(?!`、`(?P<名>`、`(?i)`、`(?m)`）",
                                other.unwrap_or(' ')
                            ))
                        }
                    }
                }
                let inner = self.alt()?;
                if self.peek() != Some(')') {
                    return self.bad("括号没有配对");
                }
                self.i += 1;
                if let Some(neg) = look {
                    return Ok(Node::Look { neg, inner: Box::new(inner) });
                }
                if capturing {
                    self.ngroups += 1;
                    let idx = self.ngroups;
                    return Ok(Node::Group { idx, capturing: true, inner: Box::new(inner) });
                }
                Ok(inner)
            }
            '[' => self.class(),
            '.' => {
                self.i += 1;
                Ok(Node::Any)
            }
            '^' => {
                self.i += 1;
                Ok(Node::Start { multiline: self.multiline })
            }
            '$' => {
                self.i += 1;
                Ok(Node::End { multiline: self.multiline })
            }
            '\\' => self.escape_atom(),
            _ => {
                self.i += 1;
                Ok(Node::Char { c, icase: self.icase })
            }
        }
    }

    fn class(&mut self) -> Result<Node, JishiError> {
        self.i += 1; // '['
        let neg = if self.peek() == Some('^') {
            self.i += 1;
            true
        } else {
            false
        };
        let mut items: Vec<CItem> = Vec::new();
        let mut first = true;
        loop {
            let c = match self.peek() {
                Some(c) => c,
                None => return self.bad("字符类没有收尾的 `]`"),
            };
            // `]` 出现在开头时是字面量
            if c == ']' && !first {
                self.i += 1;
                break;
            }
            first = false;
            let lo = self.class_item()?;
            // 区间 `a-z`（只有单个字符才能做区间端点）
            if self.peek() == Some('-')
                && matches!(self.p.get(self.i + 1), Some(&c2) if c2 != ']')
            {
                if let CItem::Ch(a) = lo {
                    self.i += 1; // '-'
                    match self.class_item()? {
                        CItem::Ch(b) => {
                            items.push(CItem::Range(a, b));
                            continue;
                        }
                        other => {
                            items.push(CItem::Ch(a));
                            items.push(CItem::Ch('-'));
                            items.push(other);
                            continue;
                        }
                    }
                }
            }
            items.push(lo);
        }
        if items.is_empty() {
            return self.bad("字符类里什么都没有");
        }
        Ok(Node::Class { neg, items, icase: self.icase })
    }

    fn class_item(&mut self) -> Result<CItem, JishiError> {
        let c = match self.peek() {
            Some(c) => c,
            None => return self.bad("字符类没有收尾的 `]`"),
        };
        if c != '\\' {
            self.i += 1;
            return Ok(CItem::Ch(c));
        }
        self.i += 1;
        let e = match self.peek() {
            Some(e) => e,
            None => return self.bad("反斜杠后面没有东西"),
        };
        self.i += 1;
        Ok(match e {
            'd' => CItem::Digit(false),
            'D' => CItem::Digit(true),
            'w' => CItem::Word(false),
            'W' => CItem::Word(true),
            's' => CItem::Space(false),
            'S' => CItem::Space(true),
            other => CItem::Ch(self.decode_escape_char(other)?),
        })
    }

    /// 把 `\按下的字符` 解成真正要匹配的字符（`\n` `\xHH` 这类）。
    fn decode_escape_char(&mut self, e: char) -> Result<char, JishiError> {
        Ok(match e {
            'n' => '\n',
            't' => '\t',
            'r' => '\r',
            'f' => '\u{c}',
            'v' => '\u{b}',
            '0' => '\0',
            'a' => '\u{7}',
            'x' => {
                let h = self.take_hex(2)?;
                char::from_u32(h).unwrap_or('\u{FFFD}')
            }
            'u' => {
                let h = self.take_hex(4)?;
                char::from_u32(h).unwrap_or('\u{FFFD}')
            }
            other => other,
        })
    }

    fn take_hex(&mut self, n: usize) -> Result<u32, JishiError> {
        let mut s = String::new();
        for _ in 0..n {
            match self.peek() {
                Some(c) if c.is_ascii_hexdigit() => {
                    s.push(c);
                    self.i += 1;
                }
                _ => return self.bad("十六进制转义位数不够"),
            }
        }
        Ok(u32::from_str_radix(&s, 16).unwrap_or(0))
    }

    fn escape_atom(&mut self) -> Result<Node, JishiError> {
        self.i += 1; // '\\'
        let e = match self.peek() {
            Some(e) => e,
            None => return self.bad("反斜杠后面没有东西"),
        };
        self.i += 1;
        let ic = self.icase;
        Ok(match e {
            'd' => Node::Class { neg: false, items: vec![CItem::Digit(false)], icase: ic },
            'D' => Node::Class { neg: false, items: vec![CItem::Digit(true)], icase: ic },
            'w' => Node::Class { neg: false, items: vec![CItem::Word(false)], icase: ic },
            'W' => Node::Class { neg: false, items: vec![CItem::Word(true)], icase: ic },
            's' => Node::Class { neg: false, items: vec![CItem::Space(false)], icase: ic },
            'S' => Node::Class { neg: false, items: vec![CItem::Space(true)], icase: ic },
            'b' => Node::WordBoundary(true),
            'B' => Node::WordBoundary(false),
            'A' => Node::TextStart,
            'Z' => Node::TextEnd,
            '1'..='9' => {
                // 反向引用：尽量多读几位数字，超出分组数就退回来
                let mut n = e.to_digit(10).unwrap() as usize;
                while let Some(c) = self.peek() {
                    if let Some(d) = c.to_digit(10) {
                        let cand = n * 10 + d as usize;
                        if cand <= self.ngroups {
                            n = cand;
                            self.i += 1;
                            continue;
                        }
                    }
                    break;
                }
                if n > self.ngroups {
                    return self.bad(&format!("引用了不存在的分组 `\\{n}`"));
                }
                Node::BackRef { idx: n, icase: ic }
            }
            other => Node::Char { c: self.decode_escape_char(other)?, icase: ic },
        })
    }
}

fn compile(pattern: &str) -> Result<Prog, JishiError> {
    let chars: Vec<char> = pattern.chars().collect();
    // M321：剥掉表达式开头的全局内联标志 `(?i)` / `(?m)` / `(?im)`（可连写多个）。
    // 作用范围是整个表达式；只作用一小段用作用域形式 `(?i:...)`（atom 里解析）。
    let mut start = 0usize;
    let mut icase = false;
    let mut multiline = false;
    loop {
        if chars.get(start) != Some(&'(') || chars.get(start + 1) != Some(&'?') {
            break;
        }
        let mut j = start + 2;
        let mut saw = false;
        let mut neg = false;
        let (mut ic, mut ml) = (icase, multiline);
        let mut closed = false;
        while j < chars.len() {
            match chars[j] {
                'i' => {
                    saw = true;
                    if neg { ic = false } else { ic = true }
                    j += 1;
                }
                'm' => {
                    saw = true;
                    if neg { ml = false } else { ml = true }
                    j += 1;
                }
                '-' if !neg => {
                    neg = true;
                    saw = true;
                    j += 1;
                }
                ')' if saw => {
                    closed = true;
                    break;
                }
                _ => break,
            }
        }
        if closed {
            icase = ic;
            multiline = ml;
            start = j + 1;
            continue;
        }
        break;
    }
    let mut p = Parser {
        p: chars[start..].to_vec(), i: 0, ngroups: 0, icase, multiline,
    };
    let root = p.alt()?;
    if p.i < p.p.len() {
        return Err(err(
            "值错误",
            format!("正则表达式写错了：第 {} 个字符处多出来一个「{}」", p.i + 1, p.p[p.i]),
        ));
    }
    Ok(Prog { root, ngroups: p.ngroups })
}

// ---------------------------------------------------------------------------
// 匹配（回溯 + 续延）
// ---------------------------------------------------------------------------

fn eq_ci(a: char, b: char) -> bool {
    a == b || a.to_lowercase().eq(b.to_lowercase())
}

fn in_range_ci(c: char, a: char, b: char) -> bool {
    if a <= c && c <= b {
        return true;
    }
    if c.is_ascii_alphabetic() {
        let lo = c.to_ascii_lowercase();
        let hi = c.to_ascii_uppercase();
        return (a <= lo && lo <= b) || (a <= hi && hi <= b);
    }
    let lo: Vec<char> = c.to_lowercase().collect();
    let hi: Vec<char> = c.to_uppercase().collect();
    (lo.len() == 1 && a <= lo[0] && lo[0] <= b)
        || (hi.len() == 1 && a <= hi[0] && hi[0] <= b)
}

#[allow(clippy::too_many_arguments)]
fn match_one(
    node: &Node,
    inp: &[char],
    pos: usize,
    caps: &mut Caps,
    k: &mut dyn FnMut(usize, &mut Caps) -> bool,
) -> bool {
    // M161：每进一层记一步，超了立刻停（否则指数回溯会把程序挂死）
    if !记一步() {
        return false;
    }
    match node {
        Node::Char { c, icase } => {
            let hit = match inp.get(pos) {
                Some(ch) => *ch == *c || (*icase && eq_ci(*ch, *c)),
                None => false,
            };
            if hit {
                k(pos + 1, caps)
            } else {
                false
            }
        }
        Node::Any => {
            if pos < inp.len() && inp[pos] != '\n' {
                k(pos + 1, caps)
            } else {
                false
            }
        }
        Node::Class { neg, items, icase } => {
            let c = match inp.get(pos) {
                Some(c) => *c,
                None => return false,
            };
            let mut hit = false;
            for it in items {
                hit = match it {
                    CItem::Ch(x) => c == *x || (*icase && eq_ci(c, *x)),
                    CItem::Range(a, b) => {
                        if *icase { in_range_ci(c, *a, *b) } else { *a <= c && c <= *b }
                    }
                    CItem::Digit(n) => is_digit(c) != *n,
                    CItem::Word(n) => is_word(c) != *n,
                    CItem::Space(n) => is_space(c) != *n,
                };
                if hit {
                    break;
                }
            }
            if hit != *neg {
                k(pos + 1, caps)
            } else {
                false
            }
        }
        Node::Start { multiline } => {
            // `(?m)`：行首（开头或紧跟 `\n` 之后）也匹配
            let ok = pos == 0 || (*multiline && pos > 0 && inp[pos - 1] == '\n');
            if ok {
                k(pos, caps)
            } else {
                false
            }
        }
        Node::End { multiline } => {
            // Python 的 `$` 也匹配「末尾那个换行符之前」；`(?m)` 下匹配任意 `\n` 之前
            let ok = if *multiline {
                pos == inp.len() || inp[pos] == '\n'
            } else {
                pos == inp.len() || (pos + 1 == inp.len() && inp[pos] == '\n')
            };
            if ok {
                k(pos, caps)
            } else {
                false
            }
        }
        Node::TextStart => {
            if pos == 0 {
                k(pos, caps)
            } else {
                false
            }
        }
        Node::TextEnd => {
            if pos == inp.len() {
                k(pos, caps)
            } else {
                false
            }
        }
        Node::WordBoundary(want) => {
            let before = pos > 0 && is_word(inp[pos - 1]);
            let after = pos < inp.len() && is_word(inp[pos]);
            let at_boundary = before != after;
            if at_boundary == *want {
                k(pos, caps)
            } else {
                false
            }
        }
        Node::Group { idx, capturing, inner } => {
            if !*capturing {
                return match_one(inner, inp, pos, caps, k);
            }
            let start = pos;
            let idx = *idx;
            let saved = caps[idx];
            let mut cont = |end: usize, c: &mut Caps| -> bool {
                let prev = c[idx];
                c[idx] = Some((start, end));
                if k(end, c) {
                    return true;
                }
                c[idx] = prev;
                false
            };
            let ok = match_one(inner, inp, pos, caps, &mut cont);
            if !ok {
                caps[idx] = saved;
            }
            ok
        }
        Node::Look { neg, inner } => {
            let mut snapshot = caps.clone();
            let matched = match_one(inner, inp, pos, &mut snapshot, &mut |_, _| true);
            if matched != *neg {
                k(pos, caps)
            } else {
                false
            }
        }
        Node::BackRef { idx: n, icase } => match caps.get(*n).copied().flatten() {
            Some((a, b)) => {
                let text: Vec<char> = inp[a..b].to_vec();
                let hit = pos + text.len() <= inp.len() && inp[pos..pos + text.len()]
                    .iter().zip(text.iter())
                    .all(|(x, y)| x == y || (*icase && eq_ci(*x, *y)));
                if hit {
                    k(pos + text.len(), caps)
                } else {
                    false
                }
            }
            None => false,
        },
        Node::Concat(items) => match_seq(items, inp, pos, caps, k),
        Node::Alt(parts) => {
            for part in parts {
                if match_one(part, inp, pos, caps, k) {
                    return true;
                }
            }
            false
        }
        Node::Repeat { inner, min, max, greedy } => {
            repeat_match(inner, inp, pos, 0, *min, *max, *greedy, caps, k)
        }
    }
}

fn match_seq(
    seq: &[Node],
    inp: &[char],
    pos: usize,
    caps: &mut Caps,
    k: &mut dyn FnMut(usize, &mut Caps) -> bool,
) -> bool {
    match seq.split_first() {
        None => k(pos, caps),
        Some((first, rest)) => {
            let mut cont = |p: usize, c: &mut Caps| -> bool { match_seq(rest, inp, p, c, k) };
            match_one(first, inp, pos, caps, &mut cont)
        }
    }
}

#[allow(clippy::too_many_arguments)]
fn repeat_match(
    inner: &Node,
    inp: &[char],
    pos: usize,
    count: u32,
    min: u32,
    max: u32,
    greedy: bool,
    caps: &mut Caps,
    k: &mut dyn FnMut(usize, &mut Caps) -> bool,
) -> bool {
    let can_more = count < max;
    let try_more = |caps: &mut Caps, k: &mut dyn FnMut(usize, &mut Caps) -> bool| -> bool {
        if !can_more {
            return false;
        }
        match_one(inner, inp, pos, caps, &mut |p, c| {
            // 空匹配保护：否则 `(a*)*` 会原地打转
            if p == pos {
                return false;
            }
            repeat_match(inner, inp, p, count + 1, min, max, greedy, c, k)
        })
    };
    if greedy {
        if try_more(caps, k) {
            return true;
        }
        if count >= min {
            return k(pos, caps);
        }
        false
    } else {
        if count >= min && k(pos, caps) {
            return true;
        }
        try_more(caps, k)
    }
}

/// 从 `pos` 起尝试匹配，成功就把分组结果写回 `caps` 并返回结尾位置。
fn match_at(prog: &Prog, inp: &[char], pos: usize) -> Option<(usize, Caps)> {
    let mut caps: Caps = vec![None; prog.ngroups + 1];
    let mut end: Option<usize> = None;
    let ok = {
        let root = &prog.root;
        let mut cont = |p: usize, _c: &mut Caps| -> bool {
            end = Some(p);
            true
        };
        match_one(root, inp, pos, &mut caps, &mut cont)
    };
    let _ = prog;
    if ok {
        Some((end.unwrap_or(pos), caps))
    } else {
        None
    }
}

/// 整串里的第一处匹配（Python 的 `search`）。
fn search(prog: &Prog, text: &str) -> Option<(usize, usize, Caps)> {
    let inp: Vec<char> = text.chars().collect();
    for start in 0..=inp.len() {
        if let Some((end, caps)) = match_at(prog, &inp, start) {
            let mut caps = caps;
            caps[0] = Some((start, end));
            return Some((start, end, caps));
        }
    }
    None
}

/// 是否从开头就匹配（Python 的 `match`）。
fn matches_from_start(prog: &Prog, text: &str) -> bool {
    let inp: Vec<char> = text.chars().collect();
    match_at(prog, &inp, 0).is_some()
}

/// 找出全部匹配：`(起点, 终点, 分组)`。
fn find_all(prog: &Prog, text: &str) -> Vec<(usize, usize, Caps)> {
    let inp: Vec<char> = text.chars().collect();
    let mut out = Vec::new();
    let mut pos = 0usize;
    while pos <= inp.len() {
        match match_at(prog, &inp, pos) {
            Some((end, mut caps)) => {
                caps[0] = Some((pos, end));
                out.push((pos, end, caps));
                // 空匹配要往前挪一格，否则会原地死循环（Python 也是这么做的）
                pos = if end == pos { pos + 1 } else { end };
            }
            None => pos += 1,
        }
    }
    out
}

fn slice(inp: &[char], r: Option<(usize, usize)>) -> String {
    match r {
        Some((a, b)) if b <= inp.len() && a <= b => inp[a..b].iter().collect(),
        _ => String::new(),
    }
}

fn chars_of(s: &str) -> Vec<char> {
    s.chars().collect()
}

// ---------------------------------------------------------------------------
// 替换模板（`\1` / `\g<1>` / `\\` / `\n` 这类）
// ---------------------------------------------------------------------------

fn expand(tpl: &str, inp: &[char], caps: &Caps) -> Result<String, JishiError> {
    let t: Vec<char> = tpl.chars().collect();
    let mut out = String::new();
    let mut i = 0;
    while i < t.len() {
        let c = t[i];
        // M344（O-15）：PCRE / JS / Rust `regex` 风格的组引用 `$1` / `${1}`；
        // `$$` 与 `\$` 都是字面 `$`。与 Python 侧 `_展开替换` **逐条镜像**。
        if c == '$' {
            if t.get(i + 1) == Some(&'$') {
                out.push('$');
                i += 2;
                continue;
            }
            if t.get(i + 1) == Some(&'{') {
                let mut j = i + 2;
                while j < t.len() && t[j].is_ascii_digit() {
                    j += 1;
                }
                if j > i + 2 && t.get(j) == Some(&'}') {
                    let num: String = t[i + 2..j].iter().collect();
                    let n: usize = num.parse().unwrap_or(usize::MAX);
                    if n >= caps.len() {
                        return Err(err("值错误", format!("替换模板引用了不存在的分组 `${{{num}}}`")));
                    }
                    out.push_str(&slice(inp, caps[n]));
                    i = j + 1;
                    continue;
                }
                out.push('$');
                i += 1;
                continue;
            }
            if t.get(i + 1).map_or(false, |x| x.is_ascii_digit()) {
                let mut j = i + 1;
                while j < t.len() && t[j].is_ascii_digit() {
                    j += 1;
                }
                let num: String = t[i + 1..j].iter().collect();
                let n: usize = num.parse().unwrap_or(usize::MAX);
                if n >= caps.len() {
                    return Err(err("值错误", format!("替换模板引用了不存在的分组 `${num}`")));
                }
                out.push_str(&slice(inp, caps[n]));
                i = j;
                continue;
            }
            out.push('$');
            i += 1;
            continue;
        }
        if c != '\\' {
            out.push(c);
            i += 1;
            continue;
        }
        i += 1;
        let e = match t.get(i) {
            Some(e) => *e,
            None => return Err(err("值错误", "替换模板不该以反斜杠结尾")),
        };
        i += 1;
        match e {
            '0'..='9' => {
                let n = e.to_digit(10).unwrap() as usize;
                if n >= caps.len() {
                    return Err(err("值错误", format!("替换模板引用了不存在的分组 `\\{n}`")));
                }
                out.push_str(&slice(inp, caps[n]));
            }
            'g' => {
                if t.get(i) != Some(&'<') {
                    return Err(err("值错误", "替换模板里 `\\g` 后面要跟 `<组号>`"));
                }
                i += 1;
                let mut num = String::new();
                while let Some(c) = t.get(i) {
                    if *c == '>' {
                        break;
                    }
                    num.push(*c);
                    i += 1;
                }
                if t.get(i) != Some(&'>') {
                    return Err(err("值错误", "替换模板里的 `\\g<` 没有收尾的 `>`"));
                }
                i += 1;
                let s = num.trim();
                let 有效 = !s.is_empty() && s.chars().all(|c| c.is_ascii_digit());
                match (有效, s.parse::<usize>()) {
                    (true, Ok(n)) if n < caps.len() => out.push_str(&slice(inp, caps[n])),
                    // 名字引用（`\g<名>`）这里不支持——分组名只作文档
                    _ => {
                        return Err(err(
                            "值错误",
                            format!("替换模板里的 `\\g<{num}>` 不是有效的分组号（本宿主不支持按名字引用分组）"),
                        ))
                    }
                }
            }
            'n' => out.push('\n'),
            't' => out.push('\t'),
            'r' => out.push('\r'),
            '\\' => out.push('\\'),
            '$' => out.push('$'),
            other => {
                return Err(err(
                    "值错误",
                    format!("替换模板里的 `\\{other}` 不是有效的转义（想输反斜杠就写 `\\\\`）"),
                ))
            }
        }
    }
    Ok(out)
}

// ---------------------------------------------------------------------------
// 模块
// ---------------------------------------------------------------------------

thread_local! {
    /// 模式 → 编译好的程序。
    ///
    /// 🔴 **为什么要有**（M293，批跑·基石版撞出来的）：原来 `正则.*` 的**每个入口**
    /// 都是「每次调用都 `compile(pattern)`」—— 模式却一直是那几条。逐行解析一份
    /// pytest 日志要几千次调用，重解析纯属白烧（实测：基石版批跑因此比 Python 版
    /// 慢 3~4%）。Python 宿主那边 `re.compile` **自带缓存**，两边本来就该一致。
    static 编译缓存: std::cell::RefCell<std::collections::HashMap<String, Prog>> =
        std::cell::RefCell::new(std::collections::HashMap::new());
}

fn build(pattern: &Val) -> Result<Prog, JishiError> {
    let 源 = as_text(pattern);
    if let Some(p) = 编译缓存.with(|c| c.borrow().get(&源).cloned()) {
        return Ok(p);
    }
    let p = compile(&源)?;
    编译缓存.with(|c| {
        let mut m = c.borrow_mut();
        // 上限 64 条：别让「用户用随机字符串拼模式」把内存吃光（清掉重来，
        // 不按 LRU —— 这里是缓存不是语义，清空只影响一次重编译）
        if m.len() >= 64 {
            m.clear();
        }
        m.insert(源, p.clone());
    });
    Ok(p)
}

/// 跑一次匹配并**带上步数上限**（M161）：超限就报错，而不是把程序挂死。
///
/// 每个 `正则.*` 入口都包一层 —— 忘了包哪一个，那条路就还是能被指数回溯挂死。
fn 带上限<T>(f: impl FnOnce() -> T) -> Result<T, JishiError> {
    重置步数();
    let r = f();
    if 超限了吗() {
        return Err(err("运行期错误", 太复杂了()));
    }
    Ok(r)
}

pub(crate) fn module() -> HashMap<String, Val> {
    table! { "正则";
        "匹配" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need("匹配", args, 2)?;
            let prog = build(&args[0])?;
            Ok(Val::Bool(带上限(|| matches_from_start(&prog, &as_text(&args[1])))?))
        },
        "搜索" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need("搜索", args, 2)?;
            let prog = build(&args[0])?;
            let text = as_text(&args[1]);
            Ok(Val::Str(带上限(|| match search(&prog, &text) {
                Some((a, b, _)) => text.chars().collect::<Vec<char>>()[a..b].iter().collect(),
                None => String::new(),
            })?.into()))
        },
        "查找全部" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need("查找全部", args, 2)?;
            let prog = build(&args[0])?;
            let text = as_text(&args[1]);
            let inp = chars_of(&text);
            let found = 带上限(|| find_all(&prog, &text))?;
            let n = prog.ngroups;
            let items: Vec<Val> = found
                .iter()
                .map(|(_, _, caps)| {
                    if n == 0 {
                        Val::Str(slice(&inp, caps[0]).into())
                    } else if n == 1 {
                        Val::Str(slice(&inp, caps[1]).into())
                    } else {
                        // 两个以上分组：Python 的 findall 给元组，这边给列表
                        crate::list_new(
                            (1..=n).map(|g| Val::Str(slice(&inp, caps[g]).into())).collect(),
                        )
                    }
                })
                .collect();
            Ok(crate::list_new(items))
        },
        "替换" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need("替换", args, 3)?;
            let prog = build(&args[0])?;
            let tpl = as_text(&args[1]);
            let text = as_text(&args[2]);
            let inp = chars_of(&text);
            let found = 带上限(|| find_all(&prog, &text))?;
            let mut out = String::new();
            let mut last = 0usize;
            for (a, b, caps) in &found {
                out.extend(inp[last..*a].iter());
                out.push_str(&expand(&tpl, &inp, caps)?);
                last = *b;
            }
            if last < inp.len() {
                out.extend(inp[last..].iter());
            }
            Ok(Val::Str(out.into()))
        },
        "拆分" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need("拆分", args, 2)?;
            let prog = build(&args[0])?;
            let text = as_text(&args[1]);
            let inp = chars_of(&text);
            let found = 带上限(|| find_all(&prog, &text))?;
            let mut out: Vec<Val> = Vec::new();
            let mut last = 0usize;
            for (a, b, caps) in &found {
                out.push(Val::Str(slice(&inp, Some((last, *a))).into()));
                // Python 的 `re.split` 会把捕获组的内容也放进结果里
                for g in 1..=prog.ngroups {
                    let piece = slice(&inp, caps[g]);
                    if !piece.is_empty() || caps[g].is_some() {
                        out.push(Val::Str(piece.into()));
                    }
                }
                last = *b;
            }
            out.push(Val::Str(slice(&inp, Some((last, inp.len()))).into()));
            Ok(crate::list_new(out))
        },
        "分组" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need("分组", args, 2)?;
            let prog = build(&args[0])?;
            let text = as_text(&args[1]);
            let inp = chars_of(&text);
            match 带上限(|| search(&prog, &text))? {
                Some((_, _, caps)) => Ok(crate::list_new(
                    (1..=prog.ngroups).map(|g| Val::Str(slice(&inp, caps[g]).into())).collect(),
                )),
                None => Ok(crate::list_new(Vec::new())),
            }
        },
    }
}
