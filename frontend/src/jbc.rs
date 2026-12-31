//! JBC v1 —— 基石二进制字节码（M325 · 自举地基）。
//!
//! `serialize.rs` 是 JSON 文本字节码，本文件是同一份 [`Module`] 的二进制
//! 编码：**字段一一对应、只换编码、不新增语义**。格式规范见
//! `docs/字节码格式.md`；与 Python 侧 `oracle/jishi/jbc.py` 是一对镜像 ——
//! 字段顺序、编码与报错文案都要逐字一致（`tests/test_m325_jbc.py` 对拍）。
//!
//! - 小端；头部 16 字节（魔数 `JBC1` + 版本 u16 + flags u16 + 载荷长度 u32 +
//!   保留 u32），载荷之后是 32 字节 `sha256(载荷)`；
//! - 字符串 = u32 字节长 + UTF-8；列表 = u32 个数 + 元素；
//! - 🔴 **解码不 panic**：任何越界、未知版本/标志/标签/操作码、非法 UTF-8、
//!   离谱计数都返回 `Err(中文可操作文案)`，由调用方包成「字节码加载失败：…」。

use crate::compiler::{Code, Const, Instr, Module};
use crate::opcodes;
use crate::sha256;

/// 魔数（4 字节 ASCII）。
pub const MAGIC: &[u8; 4] = b"JBC1";
/// 格式版本（u16）。与 JSON 的 `FORMAT_VERSION`（4）各管各的。
pub const VERSION: u16 = 1;
pub const HEADER_LEN: usize = 16;
pub const CHECKSUM_LEN: usize = 32;

const TAG_NONE: u8 = 0;
const TAG_FALSE: u8 = 1;
const TAG_TRUE: u8 = 2;
const TAG_INT: u8 = 3;
const TAG_FLOAT: u8 = 4;
const TAG_STR: u8 = 5;
const TAG_BIGINT: u8 = 6;

/// 一条指令的字节数：op u16 + a/b/c/line/col 五个 i64。
const INSTR_LEN: usize = 2 + 5 * 8;

// ---------------------------------------------------------------------------
// 编码：Module → bytes
// ---------------------------------------------------------------------------

fn put_u16(o: &mut Vec<u8>, v: u16) {
    o.extend_from_slice(&v.to_le_bytes());
}

fn put_u32(o: &mut Vec<u8>, v: u32) {
    o.extend_from_slice(&v.to_le_bytes());
}

fn put_i64(o: &mut Vec<u8>, v: i64) {
    o.extend_from_slice(&v.to_le_bytes());
}

fn put_f64(o: &mut Vec<u8>, v: f64) {
    o.extend_from_slice(&v.to_bits().to_le_bytes());
}

fn put_count(o: &mut Vec<u8>, n: usize, what: &str) -> Result<(), String> {
    let v = u32::try_from(n)
        .map_err(|_| format!("JBC 生成失败：{what}的个数 {n} 超出 u32 范围"))?;
    put_u32(o, v);
    Ok(())
}

fn put_str(o: &mut Vec<u8>, s: &str) -> Result<(), String> {
    let b = s.as_bytes();
    let n = u32::try_from(b.len())
        .map_err(|_| format!("JBC 生成失败：字符串长度 {} 超出 u32 范围", b.len()))?;
    put_u32(o, n);
    o.extend_from_slice(b);
    Ok(())
}

fn put_str_list(o: &mut Vec<u8>, items: &[String], what: &str) -> Result<(), String> {
    put_count(o, items.len(), what)?;
    for s in items {
        put_str(o, s)?;
    }
    Ok(())
}

fn put_i64_list(o: &mut Vec<u8>, items: &[i64], what: &str) -> Result<(), String> {
    put_count(o, items.len(), what)?;
    for v in items {
        put_i64(o, *v);
    }
    Ok(())
}

fn 写常量(o: &mut Vec<u8>, c: &Const) -> Result<(), String> {
    match c {
        Const::None => o.push(TAG_NONE),
        Const::Bool(false) => o.push(TAG_FALSE),
        Const::Bool(true) => o.push(TAG_TRUE),
        Const::Int(i) => {
            o.push(TAG_INT);
            put_i64(o, *i);
        }
        Const::Float(f) => {
            o.push(TAG_FLOAT);
            put_f64(o, *f);
        }
        Const::Str(s) => {
            o.push(TAG_STR);
            put_str(o, s)?;
        }
        // 超出 i64 的整数：与 JSON 的 `{"t":"int","v":"十进制串"}` 同口径
        Const::Big(s) => {
            o.push(TAG_BIGINT);
            put_str(o, s)?;
        }
    }
    Ok(())
}

fn 写代码(o: &mut Vec<u8>, i: usize, c: &Code) -> Result<(), String> {
    put_str(o, &c.name)?;
    put_str_list(o, &c.params, &format!("代码 #{i} 的形参名"))?;
    put_i64_list(o, &c.param_idx, &format!("代码 #{i} 的 param_idx"))?;
    put_i64_list(o, &c.param_local, &format!("代码 #{i} 的 param_local"))?;
    put_i64_list(o, &c.param_cell, &format!("代码 #{i} 的 param_cell"))?;
    put_i64_list(o, &c.param_kind, &format!("代码 #{i} 的 param_kind"))?;
    put_i64(o, c.nlocals);
    put_str_list(o, &c.local_names, &format!("代码 #{i} 的 local_names"))?;
    put_str_list(o, &c.cellvars, &format!("代码 #{i} 的 cellvars"))?;
    put_str_list(o, &c.freevars, &format!("代码 #{i} 的 freevars"))?;
    put_i64(o, c.firstlineno);
    // local_hints：**按槽位升序**写（与 Python 的 sorted(code.local_hints.items()) 同序）
    let mut 提示: Vec<&(i64, String)> = c.local_hints.iter().collect();
    提示.sort_by_key(|(slot, _)| *slot);
    put_count(o, 提示.len(), &format!("代码 #{i} 的 local_hints"))?;
    for (slot, text) in 提示 {
        put_i64(o, *slot);
        put_str(o, text)?;
    }
    // 指令流：op u16 + a/b/c/line/col 五个 i64
    put_count(o, c.instrs.len(), &format!("代码 #{i} 的指令"))?;
    for (j, ins) in c.instrs.iter().enumerate() {
        if !(0..=0xFFFF).contains(&ins.op) {
            return Err(format!(
                "JBC 生成失败：代码 #{i} 第 {j} 条指令的操作码 {} 超出 u16 范围",
                ins.op
            ));
        }
        put_u16(o, ins.op as u16);
        put_i64(o, ins.a);
        put_i64(o, ins.b);
        put_i64(o, ins.c);
        put_i64(o, ins.line);
        put_i64(o, ins.col);
    }
    put_str(o, &c.src_file)?;
    put_i64(o, c.src_start);
    Ok(())
}

/// 把编译产物编成 JBC v1 字节（与 Python `jbc.dump_jbc` 逐字节相同）。
pub fn dump_jbc(m: &Module) -> Result<Vec<u8>, String> {
    let mut body: Vec<u8> = Vec::new();
    put_count(&mut body, m.consts.len(), "常量池")?;
    for c in &m.consts {
        写常量(&mut body, c)?;
    }
    put_str_list(&mut body, &m.names, "名字表")?;
    put_count(&mut body, m.kw_names.len(), "关键字名表")?;
    for kw in &m.kw_names {
        put_str_list(&mut body, kw, "关键字名表的一组")?;
    }
    put_count(&mut body, m.codes.len(), "代码段")?;
    for (i, code) in m.codes.iter().enumerate() {
        写代码(&mut body, i, code)?;
    }
    put_i64(&mut body, m.main);
    put_str(&mut body, &m.filename)?;

    let payload_len = u32::try_from(body.len())
        .map_err(|_| "JBC 生成失败：载荷超出 u32 长度范围".to_string())?;
    let digest = sha256::digest(&body);
    let mut out = Vec::with_capacity(HEADER_LEN + body.len() + CHECKSUM_LEN);
    out.extend_from_slice(MAGIC);
    put_u16(&mut out, VERSION);
    put_u16(&mut out, 0);
    put_u32(&mut out, payload_len);
    put_u32(&mut out, 0);
    out.extend_from_slice(&body);
    out.extend_from_slice(&digest);
    Ok(out)
}

// ---------------------------------------------------------------------------
// 解码：bytes → Module
// ---------------------------------------------------------------------------

struct 读器<'a> {
    d: &'a [u8],
    p: usize,
}

impl<'a> 读器<'a> {
    fn 要(&self, n: usize, what: &str) -> Result<(), String> {
        let rem = self.d.len().saturating_sub(self.p);
        if n > rem {
            return Err(format!(
                "JBC 载荷不完整：读{what}需要 {n} 字节，只剩 {rem} 字节（偏移 {}）—— 文件被截断",
                self.p
            ));
        }
        Ok(())
    }

    fn u8(&mut self, what: &str) -> Result<u8, String> {
        self.要(1, what)?;
        let v = self.d[self.p];
        self.p += 1;
        Ok(v)
    }

    fn u16(&mut self, what: &str) -> Result<u16, String> {
        self.要(2, what)?;
        let mut b = [0u8; 2];
        b.copy_from_slice(&self.d[self.p..self.p + 2]);
        self.p += 2;
        Ok(u16::from_le_bytes(b))
    }

    fn u32(&mut self, what: &str) -> Result<u32, String> {
        self.要(4, what)?;
        let mut b = [0u8; 4];
        b.copy_from_slice(&self.d[self.p..self.p + 4]);
        self.p += 4;
        Ok(u32::from_le_bytes(b))
    }

    fn i64(&mut self, what: &str) -> Result<i64, String> {
        self.要(8, what)?;
        let mut b = [0u8; 8];
        b.copy_from_slice(&self.d[self.p..self.p + 8]);
        self.p += 8;
        Ok(i64::from_le_bytes(b))
    }

    fn f64(&mut self, what: &str) -> Result<f64, String> {
        Ok(f64::from_bits(self.i64_raw(what)?))
    }

    fn i64_raw(&mut self, what: &str) -> Result<u64, String> {
        self.要(8, what)?;
        let mut b = [0u8; 8];
        b.copy_from_slice(&self.d[self.p..self.p + 8]);
        self.p += 8;
        Ok(u64::from_le_bytes(b))
    }

    fn 计数(&mut self, what: &str, 最小: usize) -> Result<usize, String> {
        let n = self.u32(what)? as usize;
        let rem = self.d.len().saturating_sub(self.p);
        let 最小 = 最小.max(1);
        if n > rem / 最小 {
            return Err(format!(
                "JBC 计数异常：{what} = {n}（剩余 {rem} 字节装不下）—— 文件被改过"
            ));
        }
        Ok(n)
    }

    fn 串(&mut self, what: &str) -> Result<String, String> {
        let n = self.u32(&format!("{what}的长度"))? as usize;
        self.要(n, what)?;
        let 起点 = self.p;
        let raw = &self.d[self.p..self.p + n];
        let s = match std::str::from_utf8(raw) {
            Ok(s) => s.to_string(),
            Err(e) => {
                return Err(format!(
                    "JBC 的{what}不是合法 UTF-8（第 {} 字节起）",
                    起点 + e.valid_up_to()
                ))
            }
        };
        self.p += n;
        Ok(s)
    }

    fn 串表(&mut self, what: &str) -> Result<Vec<String>, String> {
        let n = self.计数(&format!("{what}的个数"), 4)?;
        let mut out = Vec::new();
        for i in 0..n {
            out.push(self.串(&format!("{what}第 {} 项", i + 1))?);
        }
        Ok(out)
    }

    fn 整数表(&mut self, what: &str) -> Result<Vec<i64>, String> {
        let n = self.计数(&format!("{what}的个数"), 8)?;
        let mut out = Vec::new();
        for i in 0..n {
            out.push(self.i64(&format!("{what}第 {} 项", i + 1))?);
        }
        Ok(out)
    }
}

/// 合法十进制整数的形状（与 Python `jbc._是十进制整数` 同一条规则）。
fn 是十进制整数(s: &str) -> bool {
    let b = s.as_bytes();
    if b.is_empty() {
        return false;
    }
    let i = if b[0] == b'+' || b[0] == b'-' { 1 } else { 0 };
    if i >= b.len() {
        return false;
    }
    b[i..].iter().all(|c| c.is_ascii_digit())
}

fn 读常量(r: &mut 读器, i: usize) -> Result<Const, String> {
    let tag = r.u8(&format!("常量 #{i} 的类型标签"))?;
    match tag {
        TAG_NONE => Ok(Const::None),
        TAG_FALSE => Ok(Const::Bool(false)),
        TAG_TRUE => Ok(Const::Bool(true)),
        TAG_INT => Ok(Const::Int(r.i64(&format!("常量 #{i} 的值"))?)),
        TAG_FLOAT => Ok(Const::Float(r.f64(&format!("常量 #{i} 的值"))?)),
        TAG_STR => Ok(Const::Str(r.串(&format!("常量 #{i} 的文本"))?)),
        TAG_BIGINT => {
            let s = r.串(&format!("常量 #{i} 的大整数字符串"))?;
            if !是十进制整数(&s) {
                return Err(format!(
                    "JBC 常量 #{i} 的大整数字符串不是十进制整数：{s}"
                ));
            }
            Ok(Const::Big(s))
        }
        other => Err(format!("JBC 常量 #{i} 的类型标签 {other} 未知")),
    }
}

fn 读代码(r: &mut 读器, i: usize) -> Result<Code, String> {
    let name = r.串(&format!("代码 #{i} 的名字"))?;
    let params = r.串表(&format!("代码 #{i} 的形参名"))?;
    let param_idx = r.整数表(&format!("代码 #{i} 的 param_idx"))?;
    let param_local = r.整数表(&format!("代码 #{i} 的 param_local"))?;
    let param_cell = r.整数表(&format!("代码 #{i} 的 param_cell"))?;
    let param_kind = r.整数表(&format!("代码 #{i} 的 param_kind"))?;
    let nlocals = r.i64(&format!("代码 #{i} 的 nlocals"))?;
    let local_names = r.串表(&format!("代码 #{i} 的 local_names"))?;
    let cellvars = r.串表(&format!("代码 #{i} 的 cellvars"))?;
    let freevars = r.串表(&format!("代码 #{i} 的 freevars"))?;
    let firstlineno = r.i64(&format!("代码 #{i} 的 firstlineno"))?;
    let 提示数 = r.计数(&format!("代码 #{i} 的 local_hints 个数"), 12)?;
    let mut local_hints: Vec<(i64, String)> = Vec::new();
    for j in 0..提示数 {
        let slot = r.i64(&format!("代码 #{i} 的 local_hints 第 {} 项槽位", j + 1))?;
        let text = r.串(&format!("代码 #{i} 的 local_hints 第 {} 项文本", j + 1))?;
        local_hints.push((slot, text));
    }
    let ins数 = r.计数(&format!("代码 #{i} 的指令个数"), INSTR_LEN)?;
    let 名利 = opcodes::OP_NAMES.len();
    let mut instrs: Vec<Instr> = Vec::new();
    for j in 0..ins数 {
        let op = r.u16(&format!("代码 #{i} 第 {} 条指令的操作码", j + 1))?;
        let a = r.i64(&format!("代码 #{i} 第 {} 条指令的 a", j + 1))?;
        let b = r.i64(&format!("代码 #{i} 第 {} 条指令的 b", j + 1))?;
        let c = r.i64(&format!("代码 #{i} 第 {} 条指令的 c", j + 1))?;
        let line = r.i64(&format!("代码 #{i} 第 {} 条指令的 line", j + 1))?;
        let col = r.i64(&format!("代码 #{i} 第 {} 条指令的 col", j + 1))?;
        if op == 49 {
            return Err(format!(
                "JBC 代码 #{i} 第 {} 条指令的操作码 49（METHOD_CALL）已退役，当前引擎不再支持",
                j + 1
            ));
        }
        if op as usize >= 名利 {
            return Err(format!(
                "JBC 代码 #{i} 第 {} 条指令的操作码 {op} 未知（当前指令集共 {名利} 条：0..{}）",
                j + 1,
                名利 - 1
            ));
        }
        instrs.push(Instr {
            op: op as i64,
            a,
            b,
            c,
            line,
            col,
            stmt_line: 0,
        });
    }
    let src_file = r.串(&format!("代码 #{i} 的 src_file"))?;
    let src_start = r.i64(&format!("代码 #{i} 的 src_start"))?;
    Ok(Code {
        name,
        params,
        param_idx,
        param_local,
        param_cell,
        param_kind,
        instrs,
        nlocals,
        local_names,
        cellvars,
        freevars,
        local_hints,
        firstlineno,
        src_file,
        src_start,
        annotations: Vec::new(),
        returns: String::new(),
    })
}

/// 把 JBC v1 字节解成前端 [`Module`]（校验长度/校验和/UTF-8/操作码）。
pub fn loads_jbc(data: &[u8]) -> Result<Module, String> {
    let n = data.len();
    if n < HEADER_LEN {
        return Err(format!(
            "JBC 字节码太短（至少 {HEADER_LEN} 字节，实际 {n} 字节）—— 文件被截断"
        ));
    }
    if &data[0..4] != MAGIC {
        let actual = String::from_utf8_lossy(&data[0..4]);
        return Err(format!(
            "JBC 魔数不对（应为 \"JBC1\"，实际 \"{actual}\"）—— 这不是 JBC 字节码"
        ));
    }
    let version = u16::from_le_bytes([data[4], data[5]]);
    if version != VERSION {
        return Err(format!(
            "JBC 版本 v{version} 不兼容（本引擎只支持 v{VERSION}）—— 请用配套版本重新编译"
        ));
    }
    let flags = u16::from_le_bytes([data[6], data[7]]);
    if flags != 0 {
        return Err(format!(
            "JBC 头部 flags 不为 0（实际 {flags}）—— 这个版本不认这些标志，文件可能来自更新的引擎"
        ));
    }
    let payload_len = u32::from_le_bytes([data[8], data[9], data[10], data[11]]);
    let reserved = u32::from_le_bytes([data[12], data[13], data[14], data[15]]);
    if reserved != 0 {
        return Err(format!(
            "JBC 头部保留字段不为 0（实际 {reserved}）—— 文件损坏或被改过"
        ));
    }
    let expected = HEADER_LEN as u64 + payload_len as u64 + CHECKSUM_LEN as u64;
    if n as u64 != expected {
        return Err(format!(
            "JBC 长度不符：头部写载荷 {payload_len} 字节（整包应为 {expected} 字节），实际文件 {n} 字节 —— 文件被截断或被改过"
        ));
    }
    let payload_len = payload_len as usize;
    let payload = &data[HEADER_LEN..HEADER_LEN + payload_len];
    let 尾 = &data[HEADER_LEN + payload_len..];
    let digest = sha256::digest(payload);
    if 尾 != &digest[..] {
        return Err("JBC 校验和不匹配（文件已损坏）".to_string());
    }

    let mut r = 读器 { d: payload, p: 0 };
    let 常量数 = r.计数("常量池的个数", 1)?;
    let mut consts = Vec::new();
    for i in 0..常量数 {
        consts.push(读常量(&mut r, i)?);
    }
    let names = r.串表("名字表")?;
    let kw数 = r.计数("关键字名表的个数", 4)?;
    let mut kw_names = Vec::new();
    for i in 0..kw数 {
        kw_names.push(r.串表(&format!("关键字名表第 {} 组", i + 1))?);
    }
    let 码数 = r.计数("代码段的个数", 1)?;
    let mut codes = Vec::new();
    for i in 0..码数 {
        codes.push(读代码(&mut r, i)?);
    }
    let main = r.i64("入口代码块编号")?;
    let filename = r.串("文件名")?;
    if r.p != r.d.len() {
        return Err(format!(
            "JBC 载荷末尾还有 {} 字节没读完（偏移 {}）—— 文件被改过",
            r.d.len() - r.p,
            r.p
        ));
    }
    if codes.is_empty() {
        return Err("字节码里没有任何代码块（文件损坏或被改过）".to_string());
    }
    if main < 0 || main as usize >= codes.len() {
        return Err(format!(
            "字节码的入口代码块编号 {main} 越界（一共 {} 个代码块）—— 文件损坏或被改过",
            codes.len()
        ));
    }
    Ok(Module {
        consts,
        names,
        kw_names,
        codes,
        main,
        filename,
        errors: Vec::new(),
    })
}
