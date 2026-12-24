//! 标准库 `压缩`（Python 侧 `jishi/stdlib/压缩.py`，5 个函数）。
//!
//! **zip 容器与 deflate 解压都自己写**（没有 `zip` / `flate2` crate）。
//!
//! ## 写出：打包 / 压缩文件 / 压缩字节（M341 起是真 deflate）
//!
//! M341 之前这里写的是 **stored（不压缩）** 条目/块（合法但文件不变小：营造
//! N11 / 磐石 O-19）。现在 `deflate.rs` 有了自己的 DEFLATE 压缩器（LZ77 +
//! 左右两套霍夫曼树），于是：
//!
//! - `压缩.打包` / `压缩.打包确定` 的 ZIP 条目用 **deflate（方法 8）**；
//! - `压缩.压缩文件` / `压缩.压缩字节` 用 **gzip + deflate**；
//! - **内部发布包/安装器用的 [`build_stored`] / [`gzip_stored`] 仍是 stored**：
//!   那是「Python 侧 `packages.py` 也按 stored 打包、两边 sha256 要对得上」的口径
//!   （M129 / M313 金标准），与标准库 `压缩` 是两件事，不改。
//!
//! ⚠️ 与 Python 侧的字节**仍不完全相同**（两边 deflate 实现的选择不同：Python
//! 用 zlib，这边是自写实现）—— 口径是「同一引擎可复现 + 解压内容／互通一致」。
//!
//! ## 解压必须支持 deflate
//!
//! 别人打的包（Python 的 `zipfile` 默认 `ZIP_DEFLATED`、Node 的也是）
//! 全是压缩过的，所以**解压器躲不掉**：`inflate.rs` 里是完整的
//! DEFLATE 解码（stored / 固定霍夫曼 / 动态霍夫曼三种块都支持）。

use crate::BuiltinHost;
use std::collections::HashMap;
use std::fs;
use std::path::Path;

use crate::inflate::inflate_raw;
use crate::stdlib::{as_text, need, need_range, table, R};
use crate::{err, err_with_hint, JishiError, Val};

// ---------------------------------------------------------------------------
// CRC-32
// ---------------------------------------------------------------------------

pub(crate) fn crc32(data: &[u8]) -> u32 {
    let mut crc: u32 = 0xFFFF_FFFF;
    for &b in data {
        crc ^= b as u32;
        for _ in 0..8 {
            let mask = (crc & 1).wrapping_neg();
            crc = (crc >> 1) ^ (0xEDB8_8320 & mask);
        }
    }
    !crc
}

// ---------------------------------------------------------------------------
// 读 zip
// ---------------------------------------------------------------------------

struct Entry {
    name: String,
    method: u16,
    csize: usize,
    usize_: usize,
    crc: u32,
    local_off: usize,
}

fn u16at(b: &[u8], i: usize) -> u16 {
    u16::from_le_bytes([b[i], b[i + 1]])
}

fn u32at(b: &[u8], i: usize) -> u32 {
    u32::from_le_bytes([b[i], b[i + 1], b[i + 2], b[i + 3]])
}

/// 从中央目录读出条目表（Python 的 `namelist()` 就是这个顺序）。
fn read_entries(data: &[u8]) -> Result<Vec<Entry>, JishiError> {
    let bad = || err("运行期错误", "不是有效的 zip：找不到中央目录");
    if data.len() < 22 {
        return Err(bad());
    }
    // EOCD 在末尾，可能带着注释，所以从后往前找签名
    let mut eocd = None;
    let start = data.len().saturating_sub(22 + 65535);
    for i in (start..=data.len() - 22).rev() {
        if u32at(data, i) == 0x0605_4B50 {
            eocd = Some(i);
            break;
        }
    }
    let e = eocd.ok_or_else(bad)?;
    let total = u16at(data, e + 10) as usize;
    let cd_off = u32at(data, e + 16) as usize;
    let mut out = Vec::with_capacity(total);
    let mut p = cd_off;
    for _ in 0..total {
        if p + 46 > data.len() || u32at(data, p) != 0x0201_4B50 {
            return Err(bad());
        }
        let method = u16at(data, p + 10);
        let crc = u32at(data, p + 16);
        let csize = u32at(data, p + 20) as usize;
        let usize_ = u32at(data, p + 24) as usize;
        let nlen = u16at(data, p + 28) as usize;
        let elen = u16at(data, p + 30) as usize;
        let clen = u16at(data, p + 32) as usize;
        let local_off = u32at(data, p + 42) as usize;
        let name = String::from_utf8_lossy(&data[p + 46..p + 46 + nlen]).to_string();
        out.push(Entry { name, method, csize, usize_, crc, local_off });
        p += 46 + nlen + elen + clen;
    }
    Ok(out)
}

/// 从本地文件头拿到数据起点，并取出该条目的数据。
fn entry_data<'a>(data: &'a [u8], e: &Entry) -> Result<&'a [u8], JishiError> {
    let p = e.local_off;
    if p + 30 > data.len() || u32at(data, p) != 0x0403_4B50 {
        return Err(err("运行期错误", format!("不是有效的 zip：条目「{}」的本地头读不出来", e.name)));
    }
    let nlen = u16at(data, p + 26) as usize;
    let elen = u16at(data, p + 28) as usize;
    let start = p + 30 + nlen + elen;
    if start + e.csize > data.len() {
        return Err(err("运行期错误", format!("不是有效的 zip：条目「{}」的数据不完整", e.name)));
    }
    Ok(&data[start..start + e.csize])
}

/// 取出并（必要时）解压一个条目，顺手校验 CRC。
fn extract(data: &[u8], e: &Entry) -> Result<Vec<u8>, JishiError> {
    let raw = entry_data(data, e)?;
    let out = match e.method {
        0 => raw.to_vec(),
        8 => inflate_raw(raw).map_err(|m| {
            err("运行期错误", format!("解压「{}」失败：{m}", e.name))
        })?,
        m => {
            return Err(err(
                "运行期错误",
                format!("条目「{}」用了不支持的压缩方式（{m}）", e.name),
            ))
        }
    };
    if crc32(&out) != e.crc {
        return Err(err(
            "运行期错误",
            format!("条目「{}」的内容校验不过（CRC 不一致），压缩包可能坏了", e.name),
        ));
    }
    Ok(out)
}

// ---------------------------------------------------------------------------
// 写 zip（stored）
// ---------------------------------------------------------------------------

struct Out {
    buf: Vec<u8>,
    central: Vec<u8>,
    count: u16,
}

impl Out {
    fn new() -> Self {
        Out { buf: Vec::new(), central: Vec::new(), count: 0 }
    }

    fn push_u16(b: &mut Vec<u8>, v: u16) {
        b.extend_from_slice(&v.to_le_bytes());
    }
    fn push_u32(b: &mut Vec<u8>, v: u32) {
        b.extend_from_slice(&v.to_le_bytes());
    }

    /// 加一个 **stored** 条目（内部发布包用；`压缩.打包` 走 [`Out::add_deflated`]）。
    fn add(&mut self, arc_name: &str, data: &[u8]) {
        self.add_raw(arc_name, data, data, 0);
    }

    /// 加一个 **deflated（方法 8）** 条目（M341：标准库 `压缩.打包/打包确定`）。
    fn add_deflated(&mut self, arc_name: &str, data: &[u8]) {
        let 压 = crate::deflate::deflate_raw(data);
        self.add_raw(arc_name, data, &压, 8);
    }

    /// `存` 是写进 zip 的数据（method=0 时就是原数据，method=8 时是裸 deflate）。
    fn add_raw(&mut self, arc_name: &str, data: &[u8], 存: &[u8], method: u16) {
        // zip 规范要求条目名用 `/`（Windows 的 `\` 要换掉）
        let name = arc_name.replace('\\', "/");
        let nb = name.as_bytes();
        let crc = crc32(data);
        let off = self.buf.len();

        let b = &mut self.buf;
        Self::push_u32(b, 0x0403_4B50);
        Self::push_u16(b, 20); // 解压所需版本
        Self::push_u16(b, 0x0800); // 通用标志：文件名是 UTF-8
        Self::push_u16(b, method); // 方法 0 = stored / 8 = deflate
        Self::push_u16(b, 0); // 时间
        Self::push_u16(b, 0x21); // 日期（1980-01-01，与「不写时间」等价的占位）
        Self::push_u32(b, crc);
        Self::push_u32(b, 存.len() as u32);
        Self::push_u32(b, data.len() as u32);
        Self::push_u16(b, nb.len() as u16);
        Self::push_u16(b, 0); // extra 长度
        b.extend_from_slice(nb);
        b.extend_from_slice(存);

        let c = &mut self.central;
        Self::push_u32(c, 0x0201_4B50);
        Self::push_u16(c, 20); // 制作版本
        Self::push_u16(c, 20); // 所需版本
        Self::push_u16(c, 0x0800);
        Self::push_u16(c, method);
        Self::push_u16(c, 0);
        Self::push_u16(c, 0x21);
        Self::push_u32(c, crc);
        Self::push_u32(c, 存.len() as u32);
        Self::push_u32(c, data.len() as u32);
        Self::push_u16(c, nb.len() as u16);
        Self::push_u16(c, 0);
        Self::push_u16(c, 0);
        Self::push_u16(c, 0);
        Self::push_u16(c, 0);
        // 外部属性（M129）：以前写 0，但 **Python 的 `zipfile.writestr` 遇到 0
        // 会自动填 `0o600 << 16`**（见 CPython `zipfile.py` 的 `writestr`），
        // 绕不过去。⇒ 反过来对齐它：两边都写 `0o600 << 16`。
        // 语义上也说得通：它表示「解压出来是个 rw—— 的普通文件」。
        Self::push_u32(c, (0o600u32) << 16);
        Self::push_u32(c, off as u32);
        c.extend_from_slice(nb);

        self.count += 1;
    }

    fn finish(mut self) -> Vec<u8> {
        let cd_off = self.buf.len();
        let cd_size = self.central.len();
        self.buf.extend_from_slice(&self.central);
        let b = &mut self.buf;
        Self::push_u32(b, 0x0605_4B50);
        Self::push_u16(b, 0);
        Self::push_u16(b, 0);
        Self::push_u16(b, self.count);
        Self::push_u16(b, self.count);
        Self::push_u32(b, cd_size as u32);
        Self::push_u32(b, cd_off as u32);
        Self::push_u16(b, 0);
        self.buf
    }
}

/// 递归收集一个目录下的文件：`(磁盘路径, 归档名)`。
///
/// 与 Python 侧一致：归档名是「相对被收录目录的**父目录**」的路径
/// （`os.path.relpath(full, os.path.dirname(p))`），所以收录 `build/子`
/// 得到的是 `子/文件`。
fn walk(dir: &str, prefix: &str, out: &mut Vec<(String, String)>) {
    let entries = match fs::read_dir(dir) {
        Ok(e) => e,
        Err(_) => return,
    };
    let mut items: Vec<_> = entries.filter_map(|e| e.ok()).collect();
    items.sort_by_key(|e| e.file_name());
    for item in items {
        let full = format!("{dir}/{}", item.file_name().to_string_lossy());
        let arc = format!("{prefix}/{}", item.file_name().to_string_lossy());
        if item.path().is_dir() {
            walk(&full, &arc, out);
        } else {
            out.push((full, arc));
        }
    }
}


/// `full` 相对 `base` 的条目名（M171 用）。给不出就报错 —— 猜一个出来比报错糟。
fn 条目名(full: &str, base: &str) -> Result<String, crate::JishiError> {
    let f = full.replace('\\', "/");
    let b = base.replace('\\', "/");
    let b = b.trim_end_matches('/');
    if f == b {
        return Ok(String::new());
    }
    match f.strip_prefix(&format!("{b}/")) {
        Some(rel) => Ok(rel.to_string()),
        None => Err(err(
            "值错误",
            format!("「{full}」不在基础目录「{base}」里面 —— 算不出条目名"),
        )),
    }
}

// ---------------------------------------------------------------------------
// 包管理复用的两个底层能力（R7.6）
// ---------------------------------------------------------------------------

/// 打一个 **stored**（不压缩）zip，返回字节 —— `jishi 发布` / `jishi 索引` 用。
///
/// 条目按给定顺序写入。⚠️ 与 Python 的 `zipfile.ZIP_DEFLATED` 只有**内容**一样、
/// **字节**不同（stored vs deflate）——所以「包体积」与「zip 的 sha256」两边对不上，
/// 这是与标准库 `压缩.打包` 同一条已知差异（见模块头）。
pub(crate) fn build_stored(entries: &[(String, Vec<u8>)]) -> Vec<u8> {
    let mut z = Out::new();
    for (name, data) in entries {
        z.add(name, data);
    }
    z.finish()
}

/// 解一个 zip，返回 `(条目名, 内容)`，顺序 = **中央目录顺序**（Python 的
/// `namelist()` 就是这个顺序）。目录条目（名字以 `/` 结尾）内容为空。
pub(crate) fn read_all(data: &[u8]) -> Result<Vec<(String, Vec<u8>)>, JishiError> {
    let entries = read_entries(data)?;
    let mut out = Vec::with_capacity(entries.len());
    for e in &entries {
        if e.name.ends_with('/') {
            out.push((e.name.clone(), Vec::new()));
            continue;
        }
        out.push((e.name.clone(), extract(data, e)?));
    }
    Ok(out)
}

/// **条目名**安全检查：解压前必须过这一关（M160）。
///
/// ## 为什么要有它
///
/// 解压的写法是「拿条目名当相对路径拼到目标目录后面」。条目名是**包里写的**，
/// 不是用户写的 —— 一个 `../../.ssh/authorized_keys` 就能写到目标目录之外。
/// 这是包管理器里最经典的一类漏洞（PyPI 上出现过多次）。
///
/// ## 怎么判
///
/// 不靠「黑名单关键字」，靠**结构**：条目名只能是**相对路径**，且不能往上走。
///
/// - 空名 / 含 NUL ⇒ 不合法
/// - 以 `/` 或 `\` 开头 ⇒ 绝对路径，不合法
/// - 第二个字符是 `:`（`C:`）⇒ 盘符，不合法
/// - 按 `/`、`\` 切段后出现 `..` ⇒ 往上走，不合法
///
/// `.` 段无害（`a/./b` 就是 `a/b`），放行。
///
/// 返回 `Err(一句中文原因)`；调用方负责拼成带上下文的报错。
pub(crate) fn check_entry_name(name: &str) -> Result<(), String> {
    if name.is_empty() {
        return Err("条目名是空的".to_string());
    }
    if name.contains('\0') {
        return Err("条目名里有 NUL 字符".to_string());
    }
    if name.starts_with('/') || name.starts_with('\\') {
        return Err("条目名以「/」开头（绝对路径）".to_string());
    }
    let mut 字 = name.chars();
    if let (Some(首), Some(':')) = (字.next(), 字.next()) {
        if 首.is_ascii_alphabetic() {
            return Err("条目名带盘符（如「C:」）".to_string());
        }
    }
    for 段 in name.split(['/', '\\']) {
        if 段 == ".." {
            return Err("条目名里有「..」（会往上跳到目标目录之外）".to_string());
        }
    }
    Ok(())
}

/// 解压总量的上限（M160）：超过就**不解**，让人自己挑着取。
///
/// 512 MB 的来由：常见发行包里最大的单文件也就几十 MB；
/// 而「39 KB 解出 40 MB」这种压缩炸弹比例可以到 1000:1，
/// 不设上限时一个很小的包就能把内存/磁盘吃光。
pub(crate) const MAX_UNPACK_BYTES: usize = 512 * 1024 * 1024;



// ---------------------------------------------------------------------------
// gzip 单文件（`压缩文件` / `解压文件`）
// ---------------------------------------------------------------------------

/// 打一个 **gzip** 文件（`1f 8b` 头 + deflate + CRC32 + 长度）。
///
/// ⚠️ **deflate 部分用的是 `stored`（不压缩）**，与 `打包` 同一个理由：
/// 零依赖下没有 DEFLATE **压缩器**（LZ77 + 两套霍夫曼树），而「stored 块」
/// 本来就是 deflate 的合法形式（`BFINAL|BTYPE=00` + 对齐 + LEN/NLEN + 原数据）。
/// ⇒ **压出来的字节与 Python / Node 不同**（那边用真 deflate），
/// 但**解压回来一定是同一份** —— 判据只比「解压结果」与「能不能被解压」。
/// 见 `docs/embed.md`。
///
/// 头里的 `MTIME` 写 **0**（不写当前时间）：同一份内容每次压出来字节相同，
/// 否则「内容一样」的两份产物永远不一样。
/// M341：**真 gzip**（`1f 8b` 头 + `deflate.rs` 压出来的 deflate + CRC32 + 长度）。
///
/// `压缩.压缩文件` / `压缩.压缩字节` 用它；`gzip_stored` 留给内部发布包
/// （`packcmd.rs` 的 `.tar.gz`，跟 Python 侧 stored 的金标准要对得上）。
pub(crate) fn gzip_deflate(data: &[u8]) -> Vec<u8> {
    let mut out: Vec<u8> = vec![0x1f, 0x8b, 0x08, 0x00, 0, 0, 0, 0, 0x00, 0xff];
    out.extend_from_slice(&crate::deflate::deflate_raw(data));
    out.extend_from_slice(&crc32(data).to_le_bytes());
    out.extend_from_slice(&(data.len() as u32).to_le_bytes());
    out
}

pub(crate) fn gzip_stored(data: &[u8]) -> Vec<u8> {
    // 1f 8b | CM=8(deflate) | FLG=0 | MTIME=0 | XFL=0 | OS=255(未知)
    let mut out: Vec<u8> = vec![0x1f, 0x8b, 0x08, 0x00, 0, 0, 0, 0, 0x00, 0xff];
    if data.is_empty() {
        out.extend_from_slice(&[0x01, 0x00, 0x00, 0xff, 0xff]); // 空的最后一个 stored 块
    } else {
        let mut i = 0usize;
        while i < data.len() {
            let n = (data.len() - i).min(65535);
            let last = i + n >= data.len();
            out.push(if last { 0x01 } else { 0x00 }); // BFINAL + BTYPE=00 + 5 位补齐
            out.extend_from_slice(&(n as u16).to_le_bytes());
            out.extend_from_slice(&(!(n as u16)).to_le_bytes());
            out.extend_from_slice(&data[i..i + n]);
            i += n;
        }
    }
    out.extend_from_slice(&crc32(data).to_le_bytes());
    out.extend_from_slice(&(data.len() as u32).to_le_bytes());
    out
}

/// 解开一个 gzip（别人用真 deflate 压的也认 —— 走 `inflate`），并校验 CRC32 与长度。
pub(crate) fn gunzip(data: &[u8]) -> Result<Vec<u8>, String> {
    if data.len() < 18 || data[0] != 0x1f || data[1] != 0x8b || data[2] != 0x08 {
        return Err("不是有效的 gzip 数据".to_string());
    }
    let flg = data[3];
    let mut i = 10usize;
    if flg & 0x04 != 0 {
        // FEXTRA
        if i + 2 > data.len() {
            return Err("gzip 头不完整".to_string());
        }
        let xlen = u16::from_le_bytes([data[i], data[i + 1]]) as usize;
        i += 2 + xlen;
    }
    for bit in [0x08u8, 0x10] {
        // FNAME / FCOMMENT：以 0 结尾的串
        if flg & bit != 0 {
            while i < data.len() && data[i] != 0 {
                i += 1;
            }
            i += 1;
        }
    }
    if flg & 0x02 != 0 {
        i += 2; // FHCRC
    }
    if i + 8 > data.len() {
        return Err("gzip 头不完整".to_string());
    }
    let body = &data[i..data.len() - 8];
    let want_crc = u32::from_le_bytes([
        data[data.len() - 8],
        data[data.len() - 7],
        data[data.len() - 6],
        data[data.len() - 5],
    ]);
    let want_len = u32::from_le_bytes([
        data[data.len() - 4],
        data[data.len() - 3],
        data[data.len() - 2],
        data[data.len() - 1],
    ]);
    let out = crate::inflate::inflate_raw(body)?;
    if crc32(&out) != want_crc {
        return Err("CRC32 校验不过（内容可能损坏）".to_string());
    }
    if (out.len() as u32) != want_len {
        return Err("长度校验不过（内容可能损坏）".to_string());
    }
    Ok(out)
}

/// `Val` → 字节。**文本按 UTF-8，字节原样**（与 `server::正文字节` 同口径，
/// 但那个模块是私有的，这里要一份小的）。
fn 转字节(v: &Val) -> Result<Vec<u8>, JishiError> {
    match v {
        Val::None_ => Ok(Vec::new()),
        Val::Bytes(b) => Ok(b.as_ref().clone()),
        Val::Str(s) => Ok(s.to_string().into_bytes()),
        other => Ok(as_text(other).into_bytes()),
    }
}

pub(crate) fn module() -> HashMap<String, Val> {
    table! { "压缩";
        //: **可复现**的打包（M171）：同一个目录打两次，字节完全相同。
        //:
        //: 和 `打包` 的差别：条目**排序**、时间固定（`Out::add` 里写死 1980-01-01）、
        //: 权限固定 —— 这三样只要有一处跟着磁盘走，字节就会漂。
        //: ⚠️ 跨引擎**不保证**逐字节相同（Python/Node 用 deflate，这边是 stored）。
        "打包确定" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need_range("打包确定", args, 2, 3)?;
            let zip_path = as_text(&args[0]);
            let base_arg = args.get(2).map(as_text).unwrap_or_default();
            let mut files: Vec<(String, String)> = Vec::new();
            if let Val::List(_) = &args[1] {
                if base_arg.is_empty() {
                    return Err(err_with_hint(
                        "值错误",
                        "传文件列表时必须给「基础」目录 —— 否则算不出 zip 里的条目名",
                        "例如 压缩.打包确定(\"包.zip\", [\"bin/jishi.exe\"], 基础=\"发布\")"
                            .into()));
                }
                for it in crate::stdlib::to_vec(&args[1])? {
                    let full = as_text(&it);
                    files.push((full.clone(), 条目名(&full, &base_arg)?));
                }
            } else {
                let root = as_text(&args[1]);
                if !Path::new(&root).is_dir() {
                    return Err(err(
                        "值错误",
                        format!("「{root}」既不是目录也不是列表，无法确定要打包什么"),
                    ));
                }
                let base = if base_arg.is_empty() { root.clone() } else { base_arg };
                let mut 内: Vec<(String, String)> = Vec::new();
                walk(&root, "", &mut 内);
                for (full, arc_rel) in 内 {
                    let arc = format!("{}/{}", 条目名(&root, &base)?, arc_rel)
                        .trim_start_matches('/')
                        .to_string();
                    files.push((full, arc));
                }
            }
            if files.is_empty() {
                return Err(err(
                    "值错误",
                    format!("「{}」里没有文件，打出来的包会是空的", as_text(&args[1])),
                ));
            }
            files.sort_by(|a, b| a.1.cmp(&b.1));
            let mut out = Out::new();
            for (full, arc) in &files {
                let data = fs::read(full).map_err(|e| {
                    err("运行期错误", format!("读「{full}」失败：{e}"))
                })?;
                // M341：条目用 deflate（以前 stored —— Python 那边是 ZIP_DEFLATED）
                out.add_deflated(arc, &data);
            }
            let bytes = out.finish();
            fs::write(&zip_path, &bytes).map_err(|e| {
                err("运行期错误", format!("写「{zip_path}」失败：{e}"))
            })?;
            Ok(Val::Str(zip_path.into()))
        },
        "打包" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need_range("打包", args, 2, usize::MAX)?;
            let zip_path = as_text(&args[0]);
            // 允许第一个参数是列表（基石调用常传列表）
            let items: Vec<Val> = if args.len() == 2 && matches!(args[1], Val::List(_)) {
                crate::stdlib::to_vec(&args[1])?
            } else {
                args[1..].to_vec()
            };
            if items.is_empty() {
                return Err(err("值错误", "打包至少需要提供一个文件或目录"));
            }
            let mut files: Vec<(String, String)> = Vec::new();
            for it in &items {
                let p = as_text(it);
                if Path::new(&p).is_dir() {
                    // 前缀是「被收录目录自己的名字」——等价于 Python 的
                    // `relpath(full, dirname(p))`
                    let base = p
                        .trim_end_matches(['/', '\\'])
                        .rsplit(['/', '\\'])
                        .next()
                        .unwrap_or("")
                        .to_string();
                    walk(&p, &base, &mut files);
                } else if Path::new(&p).is_file() {
                    let base = p
                        .rsplit(['/', '\\'])
                        .next()
                        .unwrap_or("")
                        .to_string();
                    files.push((p.clone(), base));
                } else {
                    return Err(err("值错误", format!("「{p}」不存在，无法打包")));
                }
            }
            let mut out = Out::new();
            for (full, arc) in &files {
                let data = fs::read(full).map_err(|e| {
                    err("运行期错误", format!("读「{full}」失败：{e}"))
                })?;
                out.add_deflated(arc, &data);
            }
            fs::write(&zip_path, out.finish())
                .map_err(|e| err("运行期错误", format!("打包到「{zip_path}」失败：{e}")))?;
            Ok(Val::Str(zip_path.into()))
        },
        "解压" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need_range("解压", args, 1, 2)?;
            let zip_path = as_text(&args[0]);
            let target = if args.len() > 1 && !matches!(args[1], Val::None_) {
                as_text(&args[1])
            } else {
                ".".to_string()
            };
            if !Path::new(&zip_path).is_file() {
                return Err(err("值错误", format!("「{zip_path}」不是文件")));
            }
            let data = fs::read(&zip_path)
                .map_err(|e| err("运行期错误", format!("读「{zip_path}」失败：{e}")))?;
            let entries = read_entries(&data)?;
            // 🔴 M160：解压前**逐条校验条目名 + 算总解开量**（三个宿主同一套规矩）。
            //    条目名是包里写的，不是用户写的 ⇒ 一个 `../../x` 就能写到目标目录外。
            let 包名 = Path::new(&zip_path)
                .file_name()
                .map(|x| x.to_string_lossy().into_owned())
                .unwrap_or_else(|| zip_path.clone());
            let mut 总量 = 0usize;
            for e in &entries {
                if let Err(原因) = check_entry_name(&e.name) {
                    return Err(err(
                        "运行期错误",
                        format!("解压「{包名}」失败：条目「{}」不合法（{原因}）", e.name),
                    ));
                }
                总量 = 总量.saturating_add(e.usize_);
            }
            if 总量 > MAX_UNPACK_BYTES {
                return Err(err(
                    "运行期错误",
                    format!(
                        "解压「{包名}」失败：解开需要 {:.1} MB，超过上限 {} MB\
                         （先用「压缩.列出内容」看看有哪些，再用「压缩.解压成员」只取需要的）",
                        总量 as f64 / (1024.0 * 1024.0),
                        MAX_UNPACK_BYTES / (1024 * 1024)
                    ),
                ));
            }
            fs::create_dir_all(&target)
                .map_err(|e| err("运行期错误", format!("创建目录「{target}」失败：{e}")))?;
            for e in &entries {
                // 目录条目（以 / 结尾）只建目录
                let dest = format!("{target}/{}", e.name);
                if e.name.ends_with('/') {
                    fs::create_dir_all(dest.trim_end_matches('/'))
                        .map_err(|x| err("运行期错误", format!("创建目录失败：{x}")))?;
                    continue;
                }
                if let Some(parent) = Path::new(&dest).parent() {
                    let _ = fs::create_dir_all(parent);
                }
                let content = extract(&data, e)?;
                fs::write(&dest, &content)
                    .map_err(|x| err("运行期错误", format!("写「{dest}」失败：{x}")))?;
            }
            Ok(Val::Str(target.into()))
        },
        // 🔴 M118（台账 R301）：只取包里**一个成员**。`解压` 会把整棵树铺到磁盘上，
        // 而「备份包里我只想要那一份配置」只需要在内存里取一件。
        "解压成员" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need_range("解压成员", args, 2, 2)?;
            let p = as_text(&args[0]);
            let 名 = as_text(&args[1]);
            let 字节 = fs::read(&p)
                .map_err(|_| err("值错误", format!("「{p}」不是文件")))?;
            let 条们 = read_all(&字节)
                .map_err(|e| err("运行错误", format!("「{p}」不是有效的 zip：{}", e.message)))?;
            match 条们.into_iter().find(|(n, _)| *n == 名) {
                Some((_, 数据)) => Ok(Val::Bytes(std::rc::Rc::new(数据))),
                // ⚠️ 只报**文件名**（与 Python / Node 逐字一致）：完整路径对用户没价值，
                //    而且临时目录带随机串、分隔符平台相关 —— 报错语料要跨引擎对拍。
                None => Err(err(
                    "值错误",
                    format!(
                        "「{}」里没有「{名}」这个成员（先用 `压缩.列出内容` 看看有哪些）",
                        std::path::Path::new(&p)
                            .file_name()
                            .map(|x| x.to_string_lossy().into_owned())
                            .unwrap_or_else(|| p.clone())
                    ),
                )),
            }
        },
        "压缩文件" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need("压缩文件", args, 2)?;
            let gz_path = as_text(&args[0]);
            let data = as_text(&args[1]).into_bytes();
            // M341：真 gzip（deflate）；旧 stored `.gz` 仍能解（gunzip 走 inflate）
            let bytes = gzip_deflate(&data);
            if let Some(dir) = Path::new(&gz_path).parent() {
                if !dir.as_os_str().is_empty() {
                    let _ = fs::create_dir_all(dir);
                }
            }
            fs::write(&gz_path, &bytes)
                .map_err(|e| err("运行错误", format!("压缩到「{gz_path}」失败：{e}")))?;
            Ok(Val::Str(gz_path.into()))
        },
        // 🔴 **M269：内存里的 gzip** —— 以前只能落临时文件再读回来。
        //
        // `压缩文件`/`解压文件` 是**文件对文件**；想把「一段字节压一下存进数据库 /
        // 塞进响应 / 发给别的进程」，以前只能先写临时文件。临时文件要清理、
        // 会被并发踩、失败时留垃圾 —— 三件都不该由用户操心。
        //
        // ⚠️ `解压字节` **返回字节，不是文本** —— 与 `解压文件`（返回文本）刻意不同：
        //    内存版的主要用途就是二进制（图片、wasm、压缩包套压缩包）。
        //    要文本自己 `编码.字节文本`。
        "压缩字节" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need_range("压缩字节", args, 1, 1)?;
            let data = 转字节(&args[0])?;
            // M341：真 gzip（deflate）；比原来小得多（营造 N11 / 磐石 O-19）
            Ok(Val::Bytes(gzip_deflate(&data).into()))
        },
        "解压字节" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need_range("解压字节", args, 1, 1)?;
            let data = 转字节(&args[0])?;
            let out = gunzip(&data)
                .map_err(|e| err("运行错误", format!("解压失败：{e}")))?;
            Ok(Val::Bytes(out.into()))
        },
        "解压文件" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need("解压文件", args, 1)?;
            let gz_path = as_text(&args[0]);
            if !Path::new(&gz_path).is_file() {
                return Err(err("值错误", format!("「{gz_path}」不是文件")));
            }
            let bytes = fs::read(&gz_path)
                .map_err(|e| err("运行错误", format!("读「{gz_path}」失败：{e}")))?;
            let out = gunzip(&bytes)
                .map_err(|e| err("运行错误", format!("解压「{gz_path}」失败：{e}")))?;
            match String::from_utf8(out) {
                Ok(s) => Ok(Val::Str(s.into())),
                Err(_) => Err(err(
                    "运行错误",
                    format!("「{gz_path}」解出来的不是 UTF-8 文本，没法按文本返回"),
                )),
            }
        },
        "列出内容" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need("列出内容", args, 1)?;
            let zip_path = as_text(&args[0]);
            if !Path::new(&zip_path).is_file() {
                return Err(err("值错误", format!("「{zip_path}」不是文件")));
            }
            let data = fs::read(&zip_path)
                .map_err(|e| err("运行期错误", format!("读「{zip_path}」失败：{e}")))?;
            let entries = read_entries(&data)?;
            Ok(crate::list_new(
                entries.into_iter().map(|e| Val::Str(e.name.into())).collect(),
            ))
        },
    }
}
