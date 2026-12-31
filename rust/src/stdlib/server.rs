//! 标准库 `HTTP服务端`（M115）—— 起一个**只监听本机**的小服务。
//!
//! 分两半，边界如实说：
//!
//! | 一半 | 函数 | 哪些平台能跑 |
//! |---|---|---|
//! | **纯协议核心**（只是文本处理） | `解析请求` / `构造响应` | 这里全在 —— 原生 / wasm 都能跑 |
//! | **真服务端**（要 socket） | `启动` / `空闲端口` | 原生 ✅；**wasm ✗**（浏览器没有 socket） |
//!
//! ⚠️ **wasm（页面 / 窗口里的页面）起不了**：浏览器没有 socket。取舍见
//! `docs/设计决策.md` **D81**。
//!
//! ## 三条约定（跨引擎一致的前提，与 Python 侧逐条对应）
//!
//! 1. **只监听 `127.0.0.1`**（安全默认，局域网连不上）；
//! 2. **一问一答就关**（`Connection: close`）—— 一个请求 = 一次 `处理函数` 调用；
//! 3. **正文按 UTF-8**，不合法字节替换成 `U+FFFD`。
//!
//! ## 两个「只认 ASCII」的地方（跨语言必须写死，别用宿主的 Unicode 表）
//!
//! - 请求行按**空格 / 制表符**切（`split_whitespace` 各语言的 Unicode 表不一样）；
//! - 头的**名字与值**去两端空白只去**空格 / 制表符**。
//!
//! 这是 M107 `html` 那条教训的同族：`isspace` / `\s` 在 U+001C–1F、U+0085 上
//! 对不齐，所以空白集合必须自己写死。

use std::collections::HashMap;
use std::io::{Read, Write};

use super::{as_text, need, need_range, table, R};
use crate::{dict_items, dict_new, err, err_with_hint, list_new, BuiltinHost, JishiError, Val};

/// 状态码 → 原因短语。**认不得的状态码留空**（不硬编一个假的英文短语）。
fn 原因(码: i128) -> &'static str {
    match 码 {
        200 => "OK",
        201 => "Created",
        202 => "Accepted",
        204 => "No Content",
        206 => "Partial Content",
        301 => "Moved Permanently",
        302 => "Found",
        303 => "See Other",
        304 => "Not Modified",
        307 => "Temporary Redirect",
        308 => "Permanent Redirect",
        400 => "Bad Request",
        401 => "Unauthorized",
        403 => "Forbidden",
        404 => "Not Found",
        405 => "Method Not Allowed",
        408 => "Request Timeout",
        409 => "Conflict",
        413 => "Content Too Large",
        415 => "Unsupported Media Type",
        416 => "Range Not Satisfiable",
        429 => "Too Many Requests",
        500 => "Internal Server Error",
        501 => "Not Implemented",
        502 => "Bad Gateway",
        503 => "Service Unavailable",
        504 => "Gateway Timeout",
        _ => "",
    }
}

const 默认内容类型: &str = "text/plain; charset=utf-8";

/// 响应头里**不许用户自己写**的名字（框架自己填）。
fn 自填(名: &str) -> bool {
    matches!(
        名.to_ascii_lowercase().as_str(),
        "content-length" | "content-type" | "connection"
    )
}

/// 去两端空白 —— **只去空格与制表符**（不用各语言不一的 `trim`）。
fn 去空白(s: &str) -> &str {
    s.trim_matches(|c| c == ' ' || c == '\t')
}

/// 按**空格 / 制表符**切成若干段（丢掉空段）。请求行用它。
fn 切段(s: &str) -> Vec<&str> {
    去空白(s)
        .split(|c| c == ' ' || c == '\t')
        .filter(|p| !p.is_empty())
        .collect()
}

/// `%XX` 解码（UTF-8，不合法字节替换）。⚠️ **`+` 不当作空格**。
fn 百分号解码(s: &str) -> String {
    let b = s.as_bytes();
    let mut 出: Vec<u8> = Vec::with_capacity(b.len());
    let mut i = 0;
    while i < b.len() {
        if b[i] == b'%' && i + 2 < b.len() {
            let 高 = (b[i + 1] as char).to_digit(16);
            let 低 = (b[i + 2] as char).to_digit(16);
            if let (Some(h), Some(l)) = (高, 低) {
                出.push((h * 16 + l) as u8);
                i += 3;
                continue;
            }
        }
        出.push(b[i]);
        i += 1;
    }
    String::from_utf8_lossy(&出).to_string()
}

/// **只收整数**（浮点、文本都不收）—— 三宿主同一句文案。
///
/// ⚠️ 不能用 `crate::as_int`：它报的是「需要整数」（给别的内建用的），
/// 而这里要说清**是谁**要整数。
fn 要整数(v: &Val, 谁: &str) -> Result<i128, JishiError> {
    match v {
        Val::Int(i) => Ok(i.get()),
        _ => Err(err("类型错误", format!("{谁}要是整数"))),
    }
}

fn 要文本(v: &Val, 谁: &str) -> Result<String, JishiError> {
    match v {
        Val::Str(_) => Ok(as_text(v)),
        other => Err(err(
            "类型错误",
            format!("{谁}要是文本，得到了「{}」", crate::type_label(other)),
        )),
    }
}

/// 🔴 **M268：给请求字典补 `远端`（客户端地址）**。
///
/// 以前只剩 `X-Forwarded-For` 一条路 —— 直连时那个头**根本不存在**，
/// 于是「谁在访问我的服务」这件事对本地小服务来说是空的。
/// 浏览器里跑的脚本也可能没有 socket 级的地址，所以给 `"未知"` 而不是报错。
#[cfg(not(target_arch = "wasm32"))]
fn 补远端(请求: &Val, 流: &std::net::TcpStream) -> Val {
    let 地址 = match 流.peer_addr() {
        Ok(a) => a.ip().to_string(),
        Err(_) => "未知".to_string(),
    };
    if let Val::Dict(d) = 请求 {
        crate::dict_set(&mut d.borrow_mut(), Val::Str("远端".into()), Val::Str(地址.into()));
    }
    请求.clone()
}

/// `主机` 参数 → 绑定地址字符串。`空` / 不给 ⇒ `127.0.0.1`（**安全默认**）。
///
/// 🔴 **M266**：以前写死 `127.0.0.1`，于是「局域网演示 / 手机调试」第一步就卡住 ——
/// 用户在另一台设备上连不上，而服务端**一切正常**（最难查的那类）。
///
/// 认的写法：
/// - 不给 / `空` ⇒ `127.0.0.1`（只有本机能连，**默认不变**）
/// - `"0.0.0.0"` ⇒ 监听全部 IPv4（局域网/手机能连）
/// - `"::"` ⇒ 监听全部 IPv6（也通常含 IPv4，取决于系统）
/// - 其他 ⇒ 原样给 `TcpListener::bind`（写错了会得到系统的「地址不可用」）
fn 主机参数(v: Option<&Val>) -> Result<String, JishiError> {
    match v {
        None | Some(Val::None_) => Ok("127.0.0.1".to_string()),
        Some(x) => {
            let t = 要文本(x, "「主机」")?;
            if t.trim().is_empty() {
                Ok("127.0.0.1".to_string())
            } else {
                Ok(t.trim().to_string())
            }
        }
    }
}

/// 🔴 **M266：流式应答（chunked / SSE）** —— 应答字典里带 `"流": 生成函数` 时走这里。
///
/// ## 为什么是「拉」不是「推」
///
/// 写成 `{"流": 函数}`，服务端**反复调用它**，每次要一块内容；返回 `空` 就结束。
///
/// 为什么不给回调（`写(块)`）：那要给 VM 现造一个可调用对象，还得管它的生命周期，
/// 而「你自己维护状态、每次产一块」用**闭包**就够了 —— M231 之后闭包各拿各的状态，
/// 这件事已经能干净地做：
///
/// ```jishi
/// 令 i = 0
/// 函数 下一块():
///     全局 i
///     i += 1
///     如果 i > 5: 返回 空
///     返回 "data: 第" + 文本(i) + "条\n\n"
/// 返回 {"状态": 200, "内容类型": "text/event-stream", "流": 下一块}
/// ```
///
/// ## 协议
///
/// `Transfer-Encoding: chunked`（HTTP/1.1 的标准分块）—— 每块写成
/// `{长度十六进制}\r\n{内容}\r\n`，最后一块是 `0\r\n\r\n`。
/// **没有 `Content-Length`**（长度本来就不知道）。
///
/// ⚠️ **写失败就停**（客户端关了页面）—— 不要把它当错误往上报，
/// 那是 SSE 最常见的正常收场（用户关标签页）。
/// M374：一次请求的上下文（分派文件应答 / 流式 / HEAD 去正文要用）。
#[derive(Clone)]
struct 请求上下文 {
    方法: String,
    请求头: HashMap<String, String>,
}

impl 请求上下文 {
    fn 自请求(请求: &Val) -> 请求上下文 {
        let mut 上下文 = 请求上下文 {
            方法: String::new(),
            请求头: HashMap::new(),
        };
        if let Val::Dict(d) = 请求 {
            let d = d.borrow();
            if let Some(v) = crate::dict_get(&d, &Val::Str("方法".into())) {
                上下文.方法 = as_text(&v);
            }
            if let Some(Val::Dict(头)) = crate::dict_get(&d, &Val::Str("请求头".into())) {
                for (k, v) in crate::dict_items(&头.borrow()) {
                    上下文.请求头.insert(as_text(&k).to_ascii_lowercase(), as_text(&v));
                }
            }
        }
        上下文
    }

    fn 是HEAD(&self) -> bool {
        self.方法 == "HEAD"
    }

    fn 是读写方法(&self) -> bool {
        self.方法 == "GET" || self.方法 == "HEAD"
    }
}

/// **HEAD 语义**（M374）：保留 GET 那套响应头（含 `Content-Length`），但不发正文。
fn 去正文(mut 文: Vec<u8>) -> Vec<u8> {
    if 文.starts_with(b"HTTP/") {
        if let Some(i) = 文.windows(4).position(|w| w == b"\r\n\r\n") {
            文.truncate(i + 4);
        }
    }
    文
}

/// 单段 `Range: bytes=…` 的解析结果。
enum 范围结果 {
    /// 不是单段 bytes= 或语法不对：忽略 Range（按整文件 200 回）。
    忽略,
    /// 语法合法但不可满足（416）。
    不可满足,
    /// 可满足的闭区间（起, 止）。
    可满足(u64, u64),
}

/// 解析单段 Range（与 Python 侧 `_解析范围` 同逻辑）。
fn 解析范围(值: &str, 大小: u64) -> 范围结果 {
    let v = 值.trim();
    if v.len() < 6 || !v.as_bytes()[..6].eq_ignore_ascii_case(b"bytes=") {
        return 范围结果::忽略;
    }
    let 段 = v[6..].trim();
    if 段.is_empty() || 段.contains(',') || !段.contains('-') {
        return 范围结果::忽略;
    }
    let (甲, 乙) = match 段.split_once('-') {
        Some((a, b)) => (a.trim(), b.trim()),
        None => return 范围结果::忽略,
    };
    if 甲.is_empty() {
        if 乙.is_empty() || !乙.bytes().all(|b| b.is_ascii_digit()) {
            return 范围结果::忽略;
        }
        let n: u64 = match 乙.parse() {
            Ok(n) => n,
            Err(_) => return 范围结果::忽略,
        };
        if n == 0 || 大小 == 0 {
            return 范围结果::不可满足;
        }
        let n = n.min(大小);
        return 范围结果::可满足(大小 - n, 大小 - 1);
    }
    if !甲.bytes().all(|b| b.is_ascii_digit()) {
        return 范围结果::忽略;
    }
    let 起: u64 = match 甲.parse() {
        Ok(n) => n,
        Err(_) => return 范围结果::忽略,
    };
    let 止 = if 乙.is_empty() {
        大小.saturating_sub(1)
    } else {
        if !乙.bytes().all(|b| b.is_ascii_digit()) {
            return 范围结果::忽略;
        }
        let e: u64 = match 乙.parse() {
            Ok(n) => n,
            Err(_) => return 范围结果::忽略,
        };
        if e < 起 {
            return 范围结果::忽略;
        }
        e
    };
    if 大小 == 0 || 起 >= 大小 {
        return 范围结果::不可满足;
    }
    let 止 = 止.min(大小 - 1);
    范围结果::可满足(起, 止)
}

/// 文件应答：文件不存在 / 不是普通文件 → 404（正文 `文件不存在：<路径>`）。
#[cfg(not(target_arch = "wasm32"))]
fn 写缺文件应答(路径: &str, 流: &mut std::net::TcpStream) -> Result<bool, JishiError> {
    use std::io::Write;
    let 文 = format!("文件不存在：{路径}");
    let 字节 = 构造响应字节(404, 文.as_bytes(), 默认内容类型, None)?;
    let _ = 流.write_all(&字节);
    let _ = 流.flush();
    Ok(true)
}

/// 文件应答（M374）：按 64 KiB 块流式发送 + ETag/304 + Range 206/416 + HEAD。
/// 与 Python 侧 `_写文件` 逐字节同口径。
#[cfg(not(target_arch = "wasm32"))]
fn 尝试文件(
    应答: &Val,
    上下文: &请求上下文,
    流: &mut std::net::TcpStream,
) -> Result<bool, JishiError> {
    use std::io::{Read, Seek, SeekFrom, Write};
    let d = match 应答 {
        Val::Dict(d) => d.clone(),
        _ => return Ok(false),
    };
    let (路径, 码, 类型, 用户头) = {
        let d = d.borrow();
        let 路径 = match crate::dict_get(&d, &Val::Str("文件".into())) {
            Some(v) => 要文本(&v, "「文件响应」的文件路径")?,
            None => return Ok(false),
        };
        if 路径.is_empty() {
            return Err(err("值错误", "「文件响应」的文件路径不能是空串"));
        }
        let 码 = match crate::dict_get(&d, &Val::Str("状态".into())) {
            Some(v) => 要整数(&v, "状态码")?,
            None => 200i128,
        };
        let 类型 = match crate::dict_get(&d, &Val::Str("内容类型".into())) {
            Some(v) => 要文本(&v, "「文件响应」的内容类型")?,
            None => "application/octet-stream".to_string(),
        };
        let 用户头 = match crate::dict_get(&d, &Val::Str("头".into())) {
            Some(v) => 头们(Some(&v))?,
            None => Vec::new(),
        };
        (路径, 码, 类型, 用户头)
    };
    if !(100..=599).contains(&码) {
        return Err(err("值错误", format!("状态码要在 100–599 之间，现在是 {码}")));
    }
    let 元 = match std::fs::metadata(&路径) {
        Ok(m) if m.is_file() => m,
        _ => return 写缺文件应答(&路径, 流),
    };
    let 大小 = 元.len();
    let 修改秒 = 元
        .modified()
        .ok()
        .and_then(|t| t.duration_since(std::time::UNIX_EPOCH).ok())
        .map(|d| d.as_secs())
        .unwrap_or(0);
    let mut 文件 = match std::fs::File::open(&路径) {
        Ok(f) => f,
        Err(_) => return 写缺文件应答(&路径, 流),
    };
    let 有用户etag = 用户头.iter().any(|(n, _)| n.eq_ignore_ascii_case("etag"));
    let 有用户ar = 用户头
        .iter()
        .any(|(n, _)| n.eq_ignore_ascii_case("accept-ranges"));
    let etag = 用户头
        .iter()
        .find(|(n, _)| n.eq_ignore_ascii_case("etag"))
        .map(|(_, v)| v.clone())
        .unwrap_or_else(|| format!("\"{大小}-{修改秒}\""));
    let mut 状态码 = 码;
    let mut 起始: u64 = 0;
    let mut 结束: u64 = 大小.saturating_sub(1);
    let mut 总长: u64 = 大小;
    let mut 体: Vec<u8> = Vec::new();
    let mut 附加头: Vec<(String, String)> = Vec::new();
    let mut 若304 = false;
    if 码 == 200 && 上下文.是读写方法() {
        if let Some(inm) = 上下文.请求头.get("if-none-match") {
            let v = inm.trim();
            if v == "*"
                || v == etag
                || v.split(',').any(|x| x.trim() == etag)
            {
                若304 = true;
            }
        }
    }
    if 若304 {
        状态码 = 304;
        总长 = 0;
    } else if 码 == 200 && 上下文.是读写方法() {
        if let Some(rng) = 上下文.请求头.get("range") {
            match 解析范围(rng, 大小) {
                范围结果::忽略 => {}
                范围结果::不可满足 => {
                    状态码 = 416;
                    体 = format!("请求范围不可满足（文件大小 {大小} 字节）").into_bytes();
                    总长 = 体.len() as u64;
                    附加头.push(("Content-Range".into(), format!("bytes */{大小}")));
                }
                范围结果::可满足(甲, 乙) => {
                    状态码 = 206;
                    起始 = 甲;
                    结束 = 乙;
                    总长 = 乙 - 甲 + 1;
                    附加头.push((
                        "Content-Range".into(),
                        format!("bytes {甲}-{乙}/{大小}"),
                    ));
                }
            }
        }
    }
    let 短语 = 原因(状态码);
    let mut 头文本 = String::new();
    头文本.push_str(&if 短语.is_empty() {
        format!("HTTP/1.1 {状态码}\r\n")
    } else {
        format!("HTTP/1.1 {状态码} {短语}\r\n")
    });
    let 类型输出 = if 状态码 == 416 { 默认内容类型 } else { 类型.as_str() };
    头文本.push_str(&format!("Content-Type: {类型输出}\r\n"));
    for (名, 值) in &用户头 {
        头文本.push_str(&format!("{名}: {值}\r\n"));
    }
    if !有用户etag {
        头文本.push_str(&format!("ETag: {etag}\r\n"));
    }
    if !有用户ar {
        头文本.push_str("Accept-Ranges: bytes\r\n");
    }
    for (名, 值) in &附加头 {
        头文本.push_str(&format!("{名}: {值}\r\n"));
    }
    头文本.push_str(&format!("Content-Length: {总长}\r\n"));
    头文本.push_str("Connection: close\r\n\r\n");
    if 流.write_all(头文本.as_bytes()).is_err() {
        return Ok(true);
    }
    if 上下文.是HEAD() || 状态码 == 304 {
        let _ = 流.flush();
        return Ok(true);
    }
    if 状态码 == 416 {
        let _ = 流.write_all(&体);
        let _ = 流.flush();
        return Ok(true);
    }
    if 起始 > 0 && 文件.seek(SeekFrom::Start(起始)).is_err() {
        return Ok(true);
    }
    let mut 剩 = 总长;
    let mut 缓 = vec![0u8; 65536];
    while 剩 > 0 {
        let 要读 = (剩 as usize).min(缓.len());
        let n = match 文件.read(&mut 缓[..要读]) {
            Ok(0) => break,
            Ok(n) => n,
            Err(_) => break,
        };
        if 流.write_all(&缓[..n]).is_err() {
            return Ok(true);
        }
        剩 -= n as u64;
    }
    let _ = 流.flush();
    Ok(true)
}

/// 流式 / 文件应答分派：返回 `Ok(true)` = 已由这里写完（调用方别再写普通字节）。
#[cfg(not(target_arch = "wasm32"))]
fn 尝试特殊应答(
    应答: &Val,
    上下文: &请求上下文,
    流: &mut std::net::TcpStream,
    vm: &mut dyn BuiltinHost,
) -> Result<bool, JishiError> {
    if let Val::Dict(d) = 应答 {
        let 是流 = {
            let d = d.borrow();
            crate::dict_get(&d, &Val::Str("流".into())).is_some()
        };
        if 是流 {
            return 尝试流式(应答, 上下文, 流, vm).map(|_| true);
        }
        let 是文件 = {
            let d = d.borrow();
            crate::dict_get(&d, &Val::Str("文件".into())).is_some()
        };
        if 是文件 {
            return 尝试文件(应答, 上下文, 流);
        }
    }
    Ok(false)
}

#[cfg(not(target_arch = "wasm32"))]
fn 尝试流式(
    应答: &Val,
    上下文: &请求上下文,
    流: &mut std::net::TcpStream,
    vm: &mut dyn BuiltinHost,
) -> Result<bool, JishiError> {
    use std::io::Write;
    let d = match 应答 {
        Val::Dict(d) => d.clone(),
        _ => return Ok(false),
    };
    let 生成 = {
        let d = d.borrow();
        match crate::dict_get(&d, &Val::Str("流".into())) {
            Some(v) => v,
            None => return Ok(false),
        }
    };
    if !matches!(
        生成,
        Val::Func(_) | Val::WalkFn(_) | Val::Builtin(_) | Val::BoundMethod(_)
    ) {
        return Err(err("类型错误", "「流」要给一个**函数**：每次调它产一块，返回 空 表示结束"));
    }
    let (码, 类型, 额外头) = {
        let d = d.borrow();
        let 码 = match crate::dict_get(&d, &Val::Str("状态".into())) {
            Some(v) => 要整数(&v, "状态码")?,
            None => 200,
        };
        let 类型 = match crate::dict_get(&d, &Val::Str("内容类型".into())) {
            Some(v) => 要文本(&v, "「内容类型」")?,
            None => 默认内容类型.to_string(),
        };
        let 额外 = match crate::dict_get(&d, &Val::Str("头".into())) {
            Some(v) => 头们(Some(&v))?,
            None => Vec::new(),
        };
        (码, 类型, 额外)
    };
    if !(100..=599).contains(&码) {
        return Err(err("值错误", format!("状态码要在 100–599 之间，现在是 {码}")));
    }

    // 头：**没有 Content-Length**，用 chunked。
    let mut 头 = format!("HTTP/1.1 {码} {}\r\n", 原因(码));
    头.push_str(&format!("Content-Type: {类型}\r\n"));
    头.push_str("Transfer-Encoding: chunked\r\n");
    头.push_str("Cache-Control: no-cache\r\n");
    头.push_str("Connection: close\r\n");
    for (名, 值) in 额外头 {
        头.push_str(&format!("{名}: {值}\r\n"));
    }
    头.push_str("\r\n");
    流.write_all(头.as_bytes()).map_err(|e| err("运行期错误", format!("写响应头失败：{e}")))?;

    // M374：HEAD 请求保留响应头但不调生成函数、不发正文（chunked 的正文也算正文）。
    if 上下文.是HEAD() {
        let _ = 流.flush();
        return Ok(true);
    }

    // 循环拉块，最多 100000 块（防「生成函数永远不返回空」把服务卡死）
    for _ in 0..100_000 {
        let 块 = match vm.call_value(生成.clone(), vec![]) {
            Ok(v) => v,
            // 生成函数抛错 ⇒ 收尾（不能重开一个 500，头已经发出去了）
            Err(_) => break,
        };
        let 内容 = match &块 {
            Val::None_ => break,
            Val::Str(_) => as_text(&块).into_bytes(),
            Val::Bytes(b) => b.as_ref().clone(),
            _ => break,
        };
        if 内容.is_empty() {
            break;
        }
        let 帧 = format!("{:x}\r\n", 内容.len());
        if 流.write_all(帧.as_bytes()).is_err() {
            return Ok(true);   // 客户端走了：正常收场
        }
        if 流.write_all(&内容).is_err() {
            return Ok(true);
        }
        if 流.write_all(b"\r\n").is_err() {
            return Ok(true);
        }
        let _ = 流.flush();
    }
    let _ = 流.write_all(b"0\r\n\r\n");
    let _ = 流.flush();
    Ok(true)
}

/// 请求文本 → 请求字典。**服务端也走这一条**（只有一份解析实现）。
///
/// 🔴 **M263：`正文字节`** —— 给了就在字典里多一个 `"正文字节"`（真字节）。
/// 以前 `正文` 那个字段是 `String::from_utf8_lossy` 出来的，**二进制在第一道关
/// 就被替换成 U+FFFD**（上传的图片/压缩包「存进去了」打开却是坏的）。
///
/// ⚠️ 给 `None` 时返回的字典**与以前逐字节相同**（不多那个键）—— 老调用方不受影响。
pub(crate) fn 解析请求字典(原始: &str, 正文字节: Option<&[u8]>) -> Result<Val, JishiError> {
    let (头部, 文本正文) = match 原始.find("\r\n\r\n") {
        Some(i) => (&原始[..i], &原始[i + 4..]),
        None => (原始, ""),
    };
    let mut 行们 = 头部.split("\r\n");
    let 首行 = 行们.next().unwrap_or("");
    if 首行.trim_matches(|c| c == ' ' || c == '\t').is_empty() {
        return Err(err("值错误", "这不是一个 HTTP 请求：第一行是空的"));
    }
    // M340（D195）：**请求行只认 ASCII**（HTTP 规范）。
    //
    // 原始非 ASCII 字节（`GET /文档 HTTP/1.1` / 0xFF 这类）以前被 `from_utf8_lossy`
    // 吞成 U+FFFD 后照样往下走 —— 磐石 O-25 报过它能把单线程服务拖死。统一口径：
    // 解析阶段直接报错（纯函数抛值错误、服务端回 400 并关连接），提示给百分号编码。
    if 首行.bytes().any(|b| b >= 0x80) {
        return Err(err_with_hint(
            "值错误",
            "请求行里有非 ASCII 字节（HTTP 请求行只认 ASCII）",
            "路径里的中文先做百分号编码（编码.url编码）再拼请求行；浏览器会自动编码".into(),
        ));
    }
    // M374：请求行有控制字符 / 格式不对 / 方法或版本不合法 → 一律值错误
    // （服务端回 400 并关连接，不拖住单线程服务）。与 Python 侧同一套句文案。
    if 首行.bytes().any(|b| (b < 0x20 && b != b'\t') || b == 0x7f) {
        return Err(err_with_hint(
            "值错误",
            "请求行里有控制字符（不是合法的 HTTP 请求行）",
            "第一行该是「方法 路径 版本」，用空格分隔，以回车换行结束".into(),
        ));
    }
    // M340（D195）：**`正文` / `正文字节` 两路统一**。
    //
    // - 给了 `正文字节`（真实 socket 恒给；纯函数给了第二参）：`正文字节` = 原样字节，
    //   `正文` = **能按严格 UTF-8 解码时给文本，否则给空串**（不再把二进制替换成
    //   U+FFFD 混在文本里；二进制请读 `正文字节`）。正文来源以字节为准 —— 服务端
    //   读到的就是字节，不再有两份「头里的正文」与「字节」打架。
    // - 没给（纯函数老调用）：`正文` 取请求文本里空行后的部分，**不加 `正文字节` 键**
    //   （与以前逐字节相同，M263 契约）。
    let 正文 = match 正文字节 {
        Some(b) => std::str::from_utf8(b).map(|t| t.to_string()).unwrap_or_default(),
        None => 文本正文.to_string(),
    };
    let 片段 = 切段(首行);
    if 片段.len() < 2 || 片段.len() > 3 {
        return Err(err(
            "值错误",
            format!("这不是一个 HTTP 请求：第一行该是「方法 路径 版本」，现在是「{首行}」"),
        ));
    }
    let 方法 = 片段[0].to_string();
    if !是头名(&方法) {
        return Err(err(
            "值错误",
            format!("请求方法「{方法}」不合法（只能是 ASCII 字母数字与 `!#$%&'*+-.^_`|~`）"),
        ));
    }
    let 目标 = 片段[1];
    if !(目标.starts_with('/')
        || 目标 == "*"
        || 目标.starts_with("http://")
        || 目标.starts_with("https://"))
    {
        return Err(err(
            "值错误",
            format!("请求目标「{目标}」不合法（路径要以 / 开头，像 GET /路径 HTTP/1.1）"),
        ));
    }
    let 版本 = if 片段.len() > 2 { 片段[2].to_string() } else { "HTTP/1.1".to_string() };
    if 片段.len() > 2 && !合法版本(&版本) {
        return Err(err("值错误", format!("HTTP 版本「{版本}」不合法（要像 HTTP/1.1）")));
    }
    let (路径, 查询串) = match 目标.find('?') {
        Some(i) => (&目标[..i], &目标[i + 1..]),
        None => (目标, ""),
    };
    let mut 查询对: Vec<(Val, Val)> = Vec::new();
    // 🔴 **M268：`?a=1&a=2` 的两个值都要能拿到**。
    // 以前同名键只留**最后一个**（字典覆盖），于是「多选复选框 / 多标签筛选」
    // 这类表单直接丢了数据 —— 而且丢得很安静（不报错，只是少了一个）。
    //
    // 口径：
    // - `查询` 保持**老行为**（同名后值覆盖）—— 不破坏已有代码；
    // - `查询多值` 是**新键**：`{"x": ["1", "2"], "y": ["3"]}`，**每个键都在**。
    let mut 查询多: Vec<(Val, Val)> = Vec::new();
    let mut 索引: Vec<(String, usize)> = Vec::new();
    for 片段 in 查询串.split('&') {
        if 片段.is_empty() {
            continue;
        }
        let (k, v) = match 片段.find('=') {
            Some(i) => (&片段[..i], &片段[i + 1..]),
            None => (片段, ""),
        };
        let 键 = 百分号解码(k);
        let 值 = 百分号解码(v);
        查询对.push((Val::Str(键.clone().into()), Val::Str(值.clone().into())));
        match 索引.iter().position(|(n, _)| n == &键) {
            Some(i) => {
                let 位 = 索引[i].1;
                if let Val::List(l) = &查询多[位].1 {
                    l.borrow_mut().push(Val::Str(值.into()));
                }
            }
            None => {
                索引.push((键.clone(), 查询多.len()));
                查询多.push((
                    Val::Str(键.into()),
                    Val::List(std::rc::Rc::new(std::cell::RefCell::new(vec![Val::Str(值.into())]))),
                ));
            }
        }
    }
    let mut 头对: Vec<(Val, Val)> = Vec::new();
    for 行 in 行们 {
        let 行 = 去空白(行);
        if 行.is_empty() {
            continue;
        }
        let (名, 值) = match 行.find(':') {
            Some(i) => (去空白(&行[..i]), 去空白(&行[i + 1..])),
            None => {
                return Err(err("值错误", format!("请求头这一行没有冒号：「{行}」")));
            }
        };
        头对.push((
            Val::Str(名.to_ascii_lowercase().into()),
            Val::Str(值.to_string().into()),
        ));
    }
    let mut 对们 = vec![
        (Val::Str("方法".into()), Val::Str(方法.clone().into())),
        // M374：原始 HTTP 方法（框架可能把 HEAD 改成 GET 去匹配路由——要看真正的方法读这个）
        (Val::Str("原始方法".into()), Val::Str(方法.into())),
        (Val::Str("路径".into()), Val::Str(百分号解码(路径).into())),
        (Val::Str("查询".into()), dict_new(查询对)),
        // 🔴 M268：同名键的**全部**值。`查询` 是「后值覆盖」的老行为，这个是完整的。
        (Val::Str("查询多值".into()), dict_new(查询多)),
        (Val::Str("版本".into()), Val::Str(版本.into())),
        (Val::Str("请求头".into()), dict_new(头对)),
        (Val::Str("正文".into()), Val::Str(正文.into())),
    ];
    // 🔴 M263：**只在调用方给了字节时才加这个键**（老调用方返回逐字节不变）。
    if let Some(b) = 正文字节 {
        对们.push((Val::Str("正文字节".into()), Val::Bytes(b.to_vec().into())));
    }
    Ok(dict_new(对们))
}

/// 「状态 + 正文 + 头」→ 完整响应文本。`Content-Length` 按**字节**算。
/// 错误的第一行，形状与宿主 `打印(e)` 一致：`错误 E2001：不能除以零`。
fn 错误首行(e: &crate::JishiError) -> String {
    let 标题 = crate::error_title(&e.type_name);
    let 头 = match &e.code {
        Some(c) => format!("错误 {c}：{标题}"),
        None => format!("错误：{标题}"),
    };
    if e.message.is_empty() || e.message == 标题 {
        头
    } else {
        format!("{头}（{}）", e.message)
    }
}

/// 正文 → 字节。**文本按 UTF-8，字节原样**（M219：二进制资产这才发得出去）。
///
/// 为什么正文要支持字节：`营造框架` 那个下游要把 **2.9 MB 的 wasm 原样发出去**，
/// 以前只能 base64（体积 +33%、还得让浏览器那边解一次）。PNG / 字体 / wasm
/// 都是这一类。
pub(crate) fn 正文字节(v: &Val, 谁: &str) -> Result<Vec<u8>, JishiError> {
    match v {
        Val::None_ => Ok(Vec::new()),
        Val::Str(_) => Ok(as_text(v).into_bytes()),
        Val::Bytes(b) => Ok(b.as_ref().clone()),
        other => Err(err(
            "类型错误",
            format!(
                "{谁}要是文本或字节，得到了「{}」",
                crate::type_label(other)
            ),
        )),
    }
}

/// 响应头 → 「名字, 值」对。**两种写法**（M219）：
///
/// ```jishi
/// {"X-A": "1"}                          # 字典：同名字不能重复
/// [["Set-Cookie", "a=1"], ["Set-Cookie", "b=2"]]   # 对列表：同名可重复、顺序即写入顺序
/// ```
///
/// 🔴 为什么非要对列表：**两个 `Set-Cookie` 塞不进字典**（键相同就覆盖了一个），
/// 而多 Cookie 是登录会话的常规做法 —— 没有它，这条路整个走不通。
fn 头们(v: Option<&Val>) -> Result<Vec<(String, String)>, JishiError> {
    let mut 出: Vec<(String, String)> = Vec::new();
    match v {
        None | Some(Val::None_) => {}
        Some(Val::Dict(d)) => {
            for (k, val) in dict_items(&d.borrow()) {
                出.push((as_text(&k), as_text(&val)));
            }
        }
        Some(Val::List(_)) => {
            for 项 in super::to_vec(v.unwrap())? {
                let 对 = match &项 {
                    Val::List(_) => super::to_vec(&项)?,
                    other => {
                        return Err(err(
                            "类型错误",
                            format!(
                                "「头」列表里每一项都要是 `[名字, 值]`，得到了「{}」",
                                crate::type_label(other)
                            ),
                        ))
                    }
                };
                if 对.len() != 2 {
                    return Err(err(
                        "值错误",
                        "「头」列表里每一项都要是 `[名字, 值]`（两项）",
                    ));
                }
                出.push((as_text(&对[0]), as_text(&对[1])));
            }
        }
        Some(other) => {
            return Err(err(
                "类型错误",
                format!(
                    "「头」要是一个字典或 `[名字, 值]` 的列表，得到了「{}」",
                    crate::type_label(other)
                ),
            ))
        }
    }
    for (名, 值) in &出 {
        if 自填(名) {
            return Err(err(
                "值错误",
                format!("「{名}」由框架自己填，不要在「头」里再写一遍"),
            ));
        }
        // 🔴 M235（W18）：**头名仍是 ASCII token，头值放开成 UTF-8**。
        //
        // 原来这一句是 `!名.is_ascii() || !值.is_ascii()`，两个问题：
        //   ① **中文头值直接报 E2002** —— 真实项目要给前端回一句中文提示头
        //      （`X-提示: 余额不足`），绕不过去，只能塞进正文再让前端拆（W18）；
        //   ② **`is_ascii()` 拦不住 `\r\n`**（它们本身就在 ASCII 范围里）⇒
        //      值里塞 `"好\r\nSet-Cookie: 偷来的=1"` 就能**伪造任意响应头**，
        //      这是响应头注入，是个真安全洞 —— 这次一并堵。
        //
        // 口径（HTTP 规范 + 实用主义）：
        //   · 头名必须是 RFC 7230 的 token（ASCII 字母数字 + `!#$%&'*+-.^_`|~`）——
        //     名字上放松没有好处，只有解析歧义；
        //   · 头值允许任意 UTF-8（**中文可用**），但**不许控制字符**
        //     （`\t` 除外）—— 换行会造头注入，NUL 会被截断。
        //     ⚠️ 严格按 RFC 7230，头值只该是 visible ASCII + obs-text，发 UTF-8 是
        //     「不合规但主流浏览器都按 UTF-8 显示」的实用取舍，写进文档。
        if !是头名(名) {
            return Err(err_with_hint(
                "值错误",
                format!("响应头名「{名}」不合法"),
                "头名只能是 ASCII 字母数字与 `!#$%&'*+-.^_`|~`（不能有空格/冒号/中文）；\
                 中文请放在头值里".into(),
            ));
        }
        if !是头值(值) {
            return Err(err_with_hint(
                "值错误",
                format!("响应头「{名}」的值里有换行或控制字符"),
                "头值可以是中文（按 UTF-8 发），但不能含 `\\r` / `\\n` / NUL —— \
                 那会造出额外的响应头".into(),
            ));
        }
    }
    Ok(出)
}

/// HTTP 版本号：`HTTP/主.次`（主次都是 ASCII 数字，如 `HTTP/1.1`）。
fn 合法版本(s: &str) -> bool {
    let Some(余) = s.strip_prefix("HTTP/") else {
        return false;
    };
    let Some((大, 小)) = 余.split_once('.') else {
        return false;
    };
    !大.is_empty()
        && !小.is_empty()
        && 大.bytes().all(|b| b.is_ascii_digit())
        && 小.bytes().all(|b| b.is_ascii_digit())
}

/// 头名是不是合法的 RFC 7230 token（`tchar`）。
fn 是头名(s: &str) -> bool {
    !s.is_empty()
        && s.bytes().all(|b| {
            b.is_ascii_alphanumeric() || b"!#$%&'*+-.^_`|~".contains(&b)
        })
}

/// 头值是否安全：允许任意 UTF-8，但**不许控制字符**（`\t` 除外）。
fn 是头值(s: &str) -> bool {
    // UTF-8 的多字节字节都 ≥ 0x80，不会误伤中文
    s.bytes().all(|b| b == b'\t' || (b >= 0x20 && b != 0x7f))
}

/// 「状态 + 正文（字节）+ 头」→ 完整响应**字节**。`Content-Length` 按**字节**算。
fn 构造响应字节(
    码: i128,
    正文: &[u8],
    内容类型: &str,
    头: Option<&Val>,
) -> Result<Vec<u8>, JishiError> {
    let mut 头文本 = String::new();
    let 短语 = 原因(码);
    头文本.push_str(&if 短语.is_empty() {
        format!("HTTP/1.1 {码}\r\n")
    } else {
        format!("HTTP/1.1 {码} {短语}\r\n")
    });
    // ⚠️ 内容类型也可能是空串：`204` 之类不该硬塞一个 `Content-Type: `
    头文本.push_str(&format!("Content-Type: {内容类型}\r\n"));
    for (名, 值) in 头们(头)? {
        头文本.push_str(&format!("{名}: {值}\r\n"));
    }
    头文本.push_str(&format!("Content-Length: {}\r\n", 正文.len()));
    头文本.push_str("Connection: close\r\n\r\n");
    let mut 出 = Vec::with_capacity(头文本.len() + 正文.len());
    出.extend_from_slice(头文本.as_bytes());
    出.extend_from_slice(正文);
    Ok(出)
}

/// 处理函数的返回值 → 完整响应**字节**。
///
/// | 返回 | 意思 |
/// |---|---|
/// | 文本 | 你自己拼好的**整个响应**（`构造响应` 给的文本） |
/// | 字节 | 同上，只是二进制（`构造响应(…, 字节正文)` 给的） |
/// | 字典 | `{状态, 正文, 内容类型, 头}` ⇒ 交给 `构造响应字节` |
/// | 空 | 200 空正文 |
///
/// 📌 文本与字节**同一个意思**（都是整个响应），不是「文本=整个响应、字节=正文」：
/// 同一个位置按类型换意思正是 D89 禁的那种，人（和模型）一定会猜错一次。
fn 把应答变字节(应答: &Val) -> Result<Vec<u8>, JishiError> {
    let 出 = 把应答变字节_内(应答)?;
    // 🔴 **M264：处理函数返回的「完整响应」必须真的像响应。**
    //
    // 以前不管返回什么都原样写回 socket：`返回 "HELLO"` / `返回 字节(...)` 时，
    // 客户端收到的是一段**没有状态行**的字节 —— 浏览器/`http.client` 解析不了，
    // 表现是「连接被重置」。**比断连更难查**：服务端一行日志都没有，客户端只看到断。
    //
    // 现在：写之前先看开头是不是 `HTTP/`。不是就**报错说出来**
    // （处理函数抛错 ⇒ 走 500 那条路，客户端能看到）—— 不静默。
    //
    // ⚠️ 为什么不做「字节自动当正文包一层」：那会让**同一个返回值位置按类型
    //    换意思**（文本=完整响应、字节=正文），正是 D89 禁的那种。想发正文
    //    就用字典 `{"正文": 字节, "内容类型": "..."}` 或 `构造响应(…)`。
    // 🔴 **只对「字节」检查**（文本的直通是**既有契约**：M218 的
    //    `test_阻塞启动照旧` 就是 `返回 "旧写法还在"` 直通给客户端的）。
    //    用户反馈的是**字节**那条路 —— 收窄到这个范围，不破坏老写法。
    if matches!(应答, Val::Bytes(_)) && !出.is_empty() && !出.starts_with(b"HTTP/") {
        return Err(err(
            "值错误",
            "处理函数返回的是「完整响应」，但它没有以 `HTTP/` 开头 —— \
             想发正文请返回字典 {\"正文\": …, \"内容类型\": …}，\
             或者用 `构造响应(200, 正文)`".replace("\\", ""),
        ));
    }
    Ok(出)
}

fn 把应答变字节_内(应答: &Val) -> Result<Vec<u8>, JishiError> {
    match 应答 {
        Val::Str(_) => Ok(as_text(应答).into_bytes()),
        Val::Bytes(b) => Ok(b.as_ref().clone()),
        Val::None_ => 构造响应字节(200, b"", 默认内容类型, None),
        Val::Dict(d) => {
            let d = d.borrow();
            let 码 = match crate::dict_get(&d, &Val::Str("状态".into())) {
                Some(v) => 要整数(&v, "状态码")?,
                None => 200,
            };
            // ⚠️ 与 `构造响应` 同一条校验 —— 处理函数返回的字典**也**要过
            //    （不然「字典写法」能绕过范围检查，两边行为就不一样了）
            if !(100..=599).contains(&码) {
                return Err(err("值错误", format!("状态码要在 100–599 之间，现在是 {码}")));
            }
            let 正文 = match crate::dict_get(&d, &Val::Str("正文".into())) {
                Some(v) => 正文字节(&v, "「构造响应」的正文")?,
                None => Vec::new(),
            };
            let 类型 = match crate::dict_get(&d, &Val::Str("内容类型".into())) {
                Some(v) => 要文本(&v, "「构造响应」的内容类型")?,
                None => 默认内容类型.to_string(),
            };
            let 头 = crate::dict_get(&d, &Val::Str("头".into()));
            构造响应字节(码, &正文, &类型, 头.as_ref())
        }
        other => Err(err(
            "类型错误",
            format!(
                "处理函数要返回文本、字节或字典，得到了「{}」",
                crate::type_label(other)
            ),
        )),
    }
}

/// 从流里读出**原始请求文本**（头 + 正文）。
///
/// M374：读超时 / 不完整请求头 / 不完整正文都明确报错（上层回 400 并关连接）——
/// 一个字节都没收到就断 / 超时 ⇒ 返回空串（**空连接，不算请求**）。
#[cfg(not(target_arch = "wasm32"))]
fn 读原始请求(流: &mut std::net::TcpStream) -> Result<(String, Vec<u8>), JishiError> {
    let mut 缓冲: Vec<u8> = Vec::new();
    let mut 块 = [0u8; 4096];
    let 头末 = loop {
        if let Some(i) = 缓冲.windows(4).position(|w| w == b"\r\n\r\n") {
            break i + 4;
        }
        let n = match 流.read(&mut 块) {
            Ok(n) => n,
            Err(e) => {
                let 超时 = matches!(
                    e.kind(),
                    std::io::ErrorKind::WouldBlock | std::io::ErrorKind::TimedOut
                );
                if 超时 {
                    if 缓冲.is_empty() {
                        return Ok((String::new(), Vec::new()));
                    }
                    return Err(err(
                        "值错误",
                        "请求头不完整：2 秒内没收到空行结束（\\r\\n\\r\\n）",
                    ));
                }
                return Err(err("运行期错误", format!("读请求失败：{e}")));
            }
        };
        if n == 0 {
            if 缓冲.is_empty() {
                return Ok((String::new(), Vec::new()));
            }
            return Err(err(
                "值错误",
                "请求头不完整：连接提前关闭（没有空行结束 \\r\\n\\r\\n）",
            ));
        }
        缓冲.extend_from_slice(&块[..n]);
        if 缓冲.len() > 1_048_576 {
            return Err(err("运行期错误", "请求头超过 1 MB —— 这不是本地小服务的用法"));
        }
    };
    let 头文本 = String::from_utf8_lossy(&缓冲[..头末]).to_lowercase();
    let mut 要 = 0usize;
    for 行 in 头文本.split("\r\n") {
        if let Some(rest) = 行.strip_prefix("content-length:") {
            要 = 去空白(rest).parse::<usize>().unwrap_or(0);
        }
    }
    while 缓冲.len() < 头末 + 要 {
        let n = match 流.read(&mut 块) {
            Ok(n) => n,
            Err(e) => {
                let 超时 = matches!(
                    e.kind(),
                    std::io::ErrorKind::WouldBlock | std::io::ErrorKind::TimedOut
                );
                if 超时 {
                    return Err(err(
                        "值错误",
                        format!("请求正文不完整（2 秒内没收齐 Content-Length 要的 {要} 字节）"),
                    ));
                }
                return Err(err("运行期错误", format!("读正文失败：{e}")));
            }
        };
        if n == 0 {
            return Err(err(
                "值错误",
                format!(
                    "请求正文不完整（Content-Length 说要 {要} 字节，实际收到 {} 字节）",
                    缓冲.len() - 头末
                ),
            ));
        }
        缓冲.extend_from_slice(&块[..n]);
    }
    // 🔴 M263：**头与正文分开返回** —— 以前整段 `from_utf8_lossy`，
    //    二进制正文（上传的图片/压缩包）在这一行被替换成 U+FFFD。
    let 头 = String::from_utf8_lossy(&缓冲[..头末]).to_string();
    let 体 = 缓冲[头末..头末 + 要].to_vec();
    Ok((头, 体))
}

/// M374：调处理函数并把响应写回流（HEAD 去正文 / 流式 chunked / 文件应答）。
///
/// 阻塞 `起服务` 与非阻塞 `处理一条` 共用这一条发送路径（两宿主同口径）。
#[cfg(not(target_arch = "wasm32"))]
fn 发送一个请求(
    处理函数: &Val,
    请求: Val,
    流: &mut std::net::TcpStream,
    vm: &mut dyn BuiltinHost,
) {
    use std::io::Write;
    let 上下文 = 请求上下文::自请求(&请求);
    let 应答 = match vm.call_value(处理函数.clone(), vec![请求]) {
        Ok(v) => v,
        Err(e) => {
            // 处理函数出错 ⇒ 回 500，**服务继续**：一条坏请求不该让整个本地服务挂掉。
            let 文 = 构造响应字节(500, 错误首行(&e).as_bytes(), 默认内容类型, None)
                .unwrap_or_default();
            let _ = 流.write_all(&文);
            let _ = 流.flush();
            return;
        }
    };
    match 尝试特殊应答(&应答, &上下文, 流, vm) {
        Ok(true) => {}
        Ok(false) => {
            let mut 文 = match 把应答变字节(&应答) {
                Ok(v) => v,
                Err(e) => 构造响应字节(500, 错误首行(&e).as_bytes(), 默认内容类型, None)
                    .unwrap_or_default(),
            };
            if 上下文.是HEAD() {
                文 = 去正文(文);
            }
            let _ = 流.write_all(&文);
            let _ = 流.flush();
        }
        Err(e) => {
            // 流式 / 文件应答在**还没写头**时校验失败 ⇒ 可以回 500
            let 文 = 构造响应字节(500, 错误首行(&e).as_bytes(), 默认内容类型, None)
                .unwrap_or_default();
            let _ = 流.write_all(&文);
            let _ = 流.flush();
        }
    }
}

#[cfg(not(target_arch = "wasm32"))]
fn 起服务(
    端口: i128,
    处理函数: Val,
    上限: i128,
    vm: &mut dyn BuiltinHost,
    主机: &str,
) -> Result<Val, JishiError> {
    use std::io::Write;
    use std::net::TcpListener;
    if !(0..=65535).contains(&端口) {
        return Err(err("值错误", format!("端口要在 0–65535 之间，现在是 {端口}")));
    }
    // 只监听本机（约定 ①）
    let 监听 = TcpListener::bind((主机, 端口 as u16))
        .map_err(|e| err("运行期错误", format!("起不了服务（{主机}:{端口}）：{e}")))?;
    let 实际 = 监听
        .local_addr()
        .map_err(|e| err("运行期错误", format!("读不到端口：{e}")))?
        .port() as i128;
    let mut 收到: i128 = 0;
    loop {
        let (mut 流, _) = match 监听.accept() {
            Ok(x) => x,
            // 单个连接出问题不该把服务带走
            Err(_) => continue,
        };
        // ⚠️ 返回 `None` = **空连接**（连上就断：端口探测 / 健康检查）——
        //    **不算一个请求**（M115 的坑）。
        //
        // M374：读请求 2 秒超时 —— 半个连接 / 慢速乱发的字节不能把整台单线程服务
        //      永久占住（磐石 O-25 的「连 /ready 都不答」）。
        let _ = 流.set_nonblocking(false);
        let _ = 流.set_read_timeout(Some(std::time::Duration::from_secs(2)));
        let mut 算请求 = true;
        match 读原始请求(&mut 流) {
            Err(e) => {
                let 文 = 构造响应字节(400, e.message.as_bytes(), 默认内容类型, None)
                    .unwrap_or_default();
                let _ = 流.write_all(&文);
                let _ = 流.flush();
            }
            Ok((头文本, 体字节)) => {
                if 头文本.is_empty() {
                    算请求 = false;
                } else {
                    match 解析请求字典(&头文本, Some(&体字节)) {
                        Ok(请求) => {
                            // 🔴 M268：补 `远端`（客户端 IP）
                            let 请求 = 补远端(&请求, &流);
                            发送一个请求(&处理函数, 请求, &mut 流, vm);
                        }
                        Err(e) => {
                            let 文 = 构造响应字节(400, e.message.as_bytes(), 默认内容类型, None)
                                .unwrap_or_default();
                            let _ = 流.write_all(&文);
                            let _ = 流.flush();
                        }
                    }
                }
            }
        }
        if !算请求 {
            continue;
        }
        收到 += 1;
        if 上限 > 0 && 收到 >= 上限 {
            break;
        }
    }
    Ok(dict_new(vec![
        (Val::Str("端口".into()), Val::Int(crate::jint::JInt::new(实际))),
        (Val::Str("请求数".into()), Val::Int(crate::jint::JInt::new(收到))),
    ]))
}

#[cfg(target_arch = "wasm32")]
fn 起服务(
    _端口: i128,
    _处理函数: Val,
    _上限: i128,
    _vm: &mut dyn BuiltinHost,
    _主机: &str,
) -> Result<Val, JishiError> {
    Err(crate::err_with_hint(
        "运行期错误",
        "这个平台起不了 HTTP 服务端（浏览器里没有 socket）",
        "换桌面版/命令行版就能用 `HTTP服务端.启动` —— 单二进制里带着它；".to_string()
            + "纯的 `解析请求` / `构造响应` 在网页里照样能用",
    ))
}

// ---------------------------------------------------------------------------
// M373：空闲端口（避开系统保留 / 排除端口 + 实测绑定探测）
// ---------------------------------------------------------------------------

/// Windows 系统「排除端口范围」缓存（`netsh` 只查一次；读不到就空表，后面有绑定兜底）。
#[cfg(target_os = "windows")]
fn 排除端口范围() -> &'static Vec<(u16, u16)> {
    use std::sync::OnceLock;
    static 缓存: OnceLock<Vec<(u16, u16)>> = OnceLock::new();
    缓存.get_or_init(|| {
        let mut 表 = Vec::new();
        let Ok(输出) = std::process::Command::new("netsh")
            .args(["int", "ipv4", "show", "excludedportrange", "protocol=tcp"])
            .output()
        else {
            return 表;
        };
        let 文 = String::from_utf8_lossy(&输出.stdout);
        for 行 in 文.lines() {
            let 数们: Vec<u16> = 行
                .split_whitespace()
                .filter_map(|x| x.parse::<u16>().ok())
                .collect();
            if 数们.len() >= 2 && 数们[0] > 0 && 数们[1] >= 数们[0] {
                表.push((数们[0], 数们[1]));
            }
        }
        表
    })
}

#[cfg(not(target_os = "windows"))]
fn 排除端口范围() -> &'static Vec<(u16, u16)> {
    static 空: Vec<(u16, u16)> = Vec::new();
    &空
}

#[cfg(not(target_arch = "wasm32"))]
fn 是排除端口(端口: u16) -> bool {
    排除端口范围().iter().any(|(起, 止)| *起 <= 端口 && 端口 <= *止)
}

/// 挑一个**真的能用**的本地端口（`HTTP服务端.空闲端口()`）。
///
/// 1. 先让系统分配（`bind 127.0.0.1:0`）—— 拿到的端口已经 listen 着；
/// 2. 拒掉 0 / 系统保留（< 1024）/ Windows 排除范围内的；
/// 3. 不合（或系统分配总落保留区）就换：随机在 20000–60000 逐个**实测绑定**。
///
/// 每个候选都是真绑上监听才算数：Windows 的排除端口 `bind` 会直接失败，双保险。
#[cfg(not(target_arch = "wasm32"))]
fn 挑空闲端口() -> Result<u16, String> {
    use std::net::TcpListener;
    for _ in 0..16 {
        let l = TcpListener::bind(("127.0.0.1", 0))
            .map_err(|e| format!("问不到空闲端口：{e}"))?;
        let p = l.local_addr().map(|a| a.port()).unwrap_or(0);
        if p >= 1024 && !是排除端口(p) {
            return Ok(p);
        }
    }
    let mut 态 = std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .map(|d| d.subsec_nanos())
        .unwrap_or(0x5A17_3C91);
    for _ in 0..64 {
        态 = 态.wrapping_mul(1664525).wrapping_add(1013904223);
        let p = 20000u16 + ((态 >> 8) % 40000) as u16;
        if 是排除端口(p) {
            continue;
        }
        if let Ok(l) = TcpListener::bind(("127.0.0.1", p)) {
            return Ok(l.local_addr().map(|a| a.port()).unwrap_or(p));
        }
    }
    Err("问不到空闲端口：试了很多候选端口都绑不上".to_string())
}

pub(crate) fn module() -> HashMap<String, Val> {
    table! { "HTTP服务端";
        "解析请求" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need_range("解析请求", args, 1, 2)?;
            let 原始 = 要文本(&args[0], "「解析请求」的参数")?;
            // M263：第二参可选 —— 真字节。给了就多一个 `正文字节` 字段。
            let 体 = match args.get(1) {
                None | Some(Val::None_) => None,
                Some(v) => Some(正文字节(v, "「解析请求」的第二参")?),
            };
            Ok(解析请求字典(&原始, 体.as_deref())?)
        },
        "构造响应" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need_range("构造响应", args, 0, 4)?;
            let 码 = match args.first() {
                None | Some(Val::None_) => 200,
                Some(v) => 要整数(v, "状态码")?,
            };
            if !(100..=599).contains(&码) {
                return Err(err("值错误", format!("状态码要在 100–599 之间，现在是 {码}")));
            }
            // M219：正文可以是**字节**（PNG / wasm / 字体），返回类型跟着走 ——
            // 给了字节就回字节（二进制数据用文本装不下），给了文本就回文本。
            let 原始正文 = args.get(1);
            let 正文 = 正文字节(原始正文.unwrap_or(&Val::None_), "「构造响应」的正文")?;
            let 类型 = match args.get(2) {
                None | Some(Val::None_) => 默认内容类型.to_string(),
                Some(v) => 要文本(v, "「构造响应」的内容类型")?,
            };
            let 头 = args.get(3).filter(|v| !matches!(v, Val::None_));
            let 出 = 构造响应字节(码, &正文, &类型, 头)?;
            if matches!(原始正文, Some(Val::Bytes(_))) {
                Ok(Val::Bytes(std::rc::Rc::new(出)))
            } else {
                Ok(Val::Str(String::from_utf8_lossy(&出).to_string().into()))
            }
        },
        "文件响应" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            // M374：流式文件应答 —— 返回 {"文件", "内容类型", "状态", 头?}，
            // 服务端按 64 KiB 块读出来发 + Range/206/304/416/HEAD（不整文件进内存）。
            need_range("文件响应", args, 1, 4)?;
            let 路径 = 要文本(&args[0], "「文件响应」的文件路径")?;
            if 路径.is_empty() {
                return Err(err("值错误", "「文件响应」的文件路径不能是空串"));
            }
            let 类型 = match args.get(1) {
                None | Some(Val::None_) => "application/octet-stream".to_string(),
                Some(v) => 要文本(v, "「文件响应」的内容类型")?,
            };
            let 头 = args.get(2).filter(|v| !matches!(v, Val::None_));
            if let Some(h) = 头 {
                头们(Some(h))?;
            }
            let 码 = match args.get(3) {
                None | Some(Val::None_) => 200i128,
                Some(v) => 要整数(v, "状态码")?,
            };
            if !(100..=599).contains(&码) {
                return Err(err("值错误", format!("状态码要在 100–599 之间，现在是 {码}")));
            }
            let mut 对们 = vec![
                (Val::Str("文件".into()), Val::Str(路径.into())),
                (Val::Str("内容类型".into()), Val::Str(类型.into())),
                (Val::Str("状态".into()), Val::Int(crate::jint::JInt::new(码))),
            ];
            if let Some(h) = 头 {
                对们.push((Val::Str("头".into()), h.clone()));
            }
            Ok(dict_new(对们))
        },
        "流响应" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            // M374：chunked / SSE 应答构造器（等价手写 {"流": 下一块}，当场校验参数）。
            need_range("流响应", args, 1, 4)?;
            let 生成 = args[0].clone();
            if !matches!(
                生成,
                Val::Func(_)
                    | Val::WalkFn(_)
                    | Val::Builtin(_)
                    | Val::BoundMethod(_)
                    | Val::UserMethod { .. }
            ) {
                return Err(err(
                    "类型错误",
                    "「流响应」的 `下一块` 要给一个**函数**：每次调它产一块，返回 空 表示结束",
                ));
            }
            let 码 = match args.get(1) {
                None | Some(Val::None_) => 200i128,
                Some(v) => 要整数(v, "状态码")?,
            };
            if !(100..=599).contains(&码) {
                return Err(err("值错误", format!("状态码要在 100–599 之间，现在是 {码}")));
            }
            let 类型 = match args.get(2) {
                None | Some(Val::None_) => 默认内容类型.to_string(),
                Some(v) => 要文本(v, "「流响应」的内容类型")?,
            };
            let 头 = args.get(3).filter(|v| !matches!(v, Val::None_));
            if let Some(h) = 头 {
                头们(Some(h))?;
            }
            let mut 对们 = vec![
                (Val::Str("状态".into()), Val::Int(crate::jint::JInt::new(码))),
                (Val::Str("内容类型".into()), Val::Str(类型.into())),
            ];
            if let Some(h) = 头 {
                对们.push((Val::Str("头".into()), h.clone()));
            }
            对们.push((Val::Str("流".into()), 生成));
            Ok(dict_new(对们))
        },
        "空闲端口" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need_range("空闲端口", args, 0, 0)?;
            #[cfg(not(target_arch = "wasm32"))]
            {
                // M373：避开系统保留（<1024）/ 排除端口（Windows 排除范围缓存一次，
                // 候选还必须**实测绑上监听**）。固定端口 18979/18980 那种别再写死
                // —— 可能撞本机排除范围或残留，WebView 页面会加载到一半停住。
                let p = 挑空闲端口().map_err(|e| err("运行期错误", e))?;
                return Ok(Val::Int(crate::jint::JInt::new(p as i128)));
            }
            #[cfg(target_arch = "wasm32")]
            {
                let _ = list_new(vec![]);
                Err(crate::err_with_hint(
                    "运行期错误",
                    "这个平台问不到端口（浏览器里没有 socket）",
                    "换桌面版/命令行版就能用".to_string(),
                ))
            }
        },
        "启动" => |args: &[Val], vm: &mut dyn BuiltinHost| -> R {
            need_range("启动", args, 2, 5)?;
            let 端口 = 要整数(&args[0], "端口")?;
            let 处理函数 = args[1].clone();
            if !matches!(
                处理函数,
                Val::Func(_) | Val::WalkFn(_) | Val::Builtin(_) | Val::BoundMethod(_)
            ) {
                return Err(err(
                    "类型错误",
                    "「启动」的第二个参数要一个**处理函数**：它收一个「请求」字典，\
                     返回响应（文本，或 {状态, 正文, 内容类型, 头} 字典）",
                ));
            }
            let 上限 = match args.get(2) {
                None | Some(Val::None_) => 0i128,
                Some(v) => 要整数(v, "最多请求数")?,
            };
            if 上限 < 0 {
                return Err(err("值错误", format!("最多请求数不能是负数，现在是 {上限}")));
            }
            // M218：`非阻塞=真` ⇒ 返回**服务句柄**，由用户自己的循环调 `处理一轮`
            let 非阻塞 = match args.get(3) {
                None | Some(Val::None_) => false,
                Some(v) => crate::truthy(v.clone()),
            };
            // 🔴 **M266：`主机` 参数（第 5 位，默认 127.0.0.1）**。
            // 加在最后是为了**不破坏** `启动(端口, 处理, 10)` 这种位置写法。
            let 主机 = 主机参数(args.get(4))?;
            if 非阻塞 {
                return 起非阻塞服务(端口, 处理函数, 上限, &主机);
            }
            起服务(端口, 处理函数, 上限, vm, &主机)
        },
        // `启动非阻塞(端口=8000, 处理函数, 最多请求数=0)` —— M218 的主入口。
        //
        // 为什么不让人写 `启动(0, 处理, 非阻塞=真)`：命名参数**不许跳过**中间
        // 的可选参数（三宿主一致），而 `最多请求数` 是第三位（教程里有
        // `启动(端口, 处理, 10)` 这种位置写法，不能把它挪到第四位）。
        // 与其让人写 `启动(0, 处理, 空, 非阻塞=真)`，不如给个读起来顺的名字。
        "启动非阻塞" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need_range("启动非阻塞", args, 2, 4)?;
            let 端口 = 要整数(&args[0], "端口")?;
            let 处理函数 = args[1].clone();
            if !matches!(
                处理函数,
                Val::Func(_) | Val::WalkFn(_) | Val::Builtin(_) | Val::BoundMethod(_)
            ) {
                return Err(err(
                    "类型错误",
                    "「启动非阻塞」的第二个参数要一个**处理函数**：它收一个「请求」字典",
                ));
            }
            let 上限 = match args.get(2) {
                None | Some(Val::None_) => 0i128,
                Some(v) => 要整数(v, "最多请求数")?,
            };
            if 上限 < 0 {
                return Err(err("值错误", format!("最多请求数不能是负数，现在是 {上限}")));
            }
            起非阻塞服务(端口, 处理函数, 上限, &主机参数(args.get(3))?)
        },
    }
}

// ---------------------------------------------------------------------------
// 非阻塞服务（M218）
// ---------------------------------------------------------------------------
//
// 为什么要有：阻塞的服务循环会把**同一进程里的窗口消息泵**饿死 ——
// 磐石 IDE 实测：窗口白着、页面永远加载不出来（L-3 / L-10）。
// 现在把「收一个请求」拆成一拍：用户在自己的循环里（`每帧` / `当` 循环）
// 调一次 `处理一轮`，收完就返回。
//
// 🔴 **不开线程**：单 VM 单线程，处理函数必须跑在用户脚本的线程上
// （否则「处理函数里改全局」就不是同一个世界了）。所以这里是
// 「把监听设成非阻塞 + 一次只收这么多」，不是后台线程。

#[cfg(not(target_arch = "wasm32"))]
pub(crate) struct 服务状态 {
    监听: std::net::TcpListener,
    处理函数: Val,
    上限: i128,
    收到: i128,
    端口: u16,
    关了: bool,
}

#[cfg(not(target_arch = "wasm32"))]
fn 借(对象: &crate::NativeObj) -> std::cell::Ref<'_, 服务状态> {
    std::cell::Ref::map(对象.state.borrow(), |s| {
        s.downcast_ref::<服务状态>().expect("NativeObj 应是服务")
    })
}

#[cfg(not(target_arch = "wasm32"))]
fn 借可变(对象: &crate::NativeObj) -> std::cell::RefMut<'_, 服务状态> {
    std::cell::RefMut::map(对象.state.borrow_mut(), |s| {
        s.downcast_mut::<服务状态>().expect("NativeObj 应是服务")
    })
}

/// M340（D195）：**真阻塞等监听可读**（最多 `毫秒`，被信号打断不算可读）。
///
/// 为什么不再 `sleep(1ms)` 轮询（M279 的权宜）：每秒白醒 1000 次，空闲 CPU 不是 0；
/// 而 `std` 没有 poll/select，引 `libc`/`socket2` 只为了这一处不值（D115）。
/// 于是像 `native_window.rs` 那样手工声明系统调用：Windows `WSAPoll`（ws2_32）、
/// 其它 Unix `poll`。两边都是「阻塞直到可读或超时」，超时/出错返回 `false`。
#[cfg(not(target_arch = "wasm32"))]
fn 等可读(监听: &std::net::TcpListener, 毫秒: u64) -> bool {
    let 限 = 毫秒.min(i32::MAX as u64) as i32;
    #[cfg(windows)]
    {
        use std::os::windows::io::AsRawSocket;
        #[repr(C)]
        struct Wsapollfd {
            fd: usize,
            events: i16,
            revents: i16,
        }
        #[link(name = "ws2_32")]
        extern "system" {
            fn WSAPoll(fds: *mut Wsapollfd, nfds: u32, timeout: i32) -> i32;
        }
        const POLLRDNORM: i16 = 0x0100;
        let mut p = Wsapollfd {
            fd: 监听.as_raw_socket() as usize,
            events: POLLRDNORM,
            revents: 0,
        };
        // SAFETY: 单元素缓冲，fd 有效（监听还活着）。
        unsafe { WSAPoll(&mut p, 1, 限) > 0 }
    }
    #[cfg(unix)]
    {
        use std::os::unix::io::AsRawFd;
        #[repr(C)]
        struct Pollfd {
            fd: i32,
            events: i16,
            revents: i16,
        }
        extern "C" {
            fn poll(fds: *mut Pollfd, nfds: usize, timeout: i32) -> i32;
        }
        const POLLIN: i16 = 0x0001;
        let mut p = Pollfd {
            fd: 监听.as_raw_fd(),
            events: POLLIN,
            revents: 0,
        };
        // SAFETY: 单元素缓冲，fd 有效（监听还活着）。
        unsafe { poll(&mut p, 1, 限) > 0 }
    }
    #[cfg(not(any(windows, unix)))]
    {
        let _ = 监听;
        std::thread::sleep(std::time::Duration::from_millis(毫秒));
        false
    }
}

#[cfg(not(target_arch = "wasm32"))]
fn 服务_处理一轮(对象: &std::rc::Rc<crate::NativeObj>, args: &[Val],
                 vm: &mut dyn BuiltinHost) -> R {
    need_range("处理一轮", args, 0, 2)?;
    let mut 最多 = match args.first() {
        None | Some(Val::None_) => 1i128,
        Some(v) => 要整数(v, "最多")?,
    };
    if 最多 < 0 {
        return Err(err("值错误", format!("「处理一轮」的最多不能是负数，现在是 {最多}")));
    }
    if 最多 == 0 {
        最多 = 1;
    }
    // 🔴 **M279 / P-1**：没有连接时最多等这么久（毫秒，0 = 立刻返回）。
    //
    // 为什么值得有：宿主是单线程的，`当 真：处理一轮()` 每轮立刻返回时，
    // 要么**不停空转**（CPU 100%），要么**睡一下**（`时间.睡眠(30)`）——
    // 后者每个请求都要等最多一个间隔（磐石 IDE 实测 p50 30.4ms）。
    // 有了它：`处理一轮(1, 50)` 有请求立刻醒、没请求睡着。
    // M340：`等待毫秒` 与 Python 侧同口径 —— **只收整数**（与 `最多` 一样），
    // 负数当场报错；不再偷偷接受浮点。单位就是毫秒（`处理一轮(1, 50)` = 最多等 50ms）。
    let mut 等毫秒: u64 = match args.get(1) {
        None | Some(Val::None_) => 0,
        Some(Val::Int(i)) => {
            let n = i.get();
            if n < 0 {
                return Err(err(
                    "值错误",
                    format!("「处理一轮」的 `等待毫秒` 不能是负数，现在是 {n}"),
                ));
            }
            n.min(u64::MAX as i128) as u64
        }
        Some(other) => {
            return Err(err(
                "类型错误",
                format!(
                    "「处理一轮」的 `等待毫秒` 要给整数，给的是「{}」",
                    crate::type_label(other)
                ),
            ))
        }
    };
    let mut 做了 = 0i128;
    while 做了 < 最多 {
        // 先看配额，再看有没有连接 —— 两个都是「不阻塞」的
        let (流, 处理函数) = loop {
            let st = 借(对象);
            if st.关了 || (st.上限 > 0 && st.收到 >= st.上限) {
                return Ok(Val::Int(crate::jint::JInt::new(做了 as i128)));
            }
            match st.监听.accept() {
                Ok((流, _)) => break (流, st.处理函数.clone()),
                Err(e) if e.kind() == std::io::ErrorKind::WouldBlock => {
                    // 🔴 **这一轮一个都还没收到、又让等** ⇒ 真阻塞等第一个连接。
                    //
                    // M340（D195）：把 M279 的 `sleep(1ms)` 轮询换成**真阻塞**
                    // （Windows `WSAPoll` / POSIX `poll`，零第三方依赖 —— 与 native_window
                    // 手工 extern 同一个做法）。轮询每秒白醒 1000 次、CPU 不是零；
                    // 真阻塞时线程一直睡着，有连接由内核唤醒。
                    if 做了 == 0 && 等毫秒 > 0 {
                        let 可读 = 等可读(&st.监听, 等毫秒);
                        等毫秒 = 0;
                        if 可读 {
                            continue;
                        }
                    }
                    return Ok(Val::Int(crate::jint::JInt::new(做了 as i128)));
                }
                // 真的出错了（监听套接字关了）⇒ 这一轮到此为止
                Err(_) => return Ok(Val::Int(crate::jint::JInt::new(做了 as i128))),
            }
        };
        let 应答 = 处理一条(流, &处理函数, vm);
        if let Some(文) = 应答 {
            借可变(对象).收到 += 1;
            做了 += 1;
            let _ = 文; // 已经写回给客户端了（在 `处理一条` 里）
        }
    }
    Ok(Val::Int(crate::jint::JInt::new(做了 as i128)))
}

/// 处理**一个**连接：读完请求 → 调处理函数 → 写回响应。
///
/// 返回 `Some(())` = **算一个请求**；`None` = 空连接（连上就断/超时），**不算**。
/// 与阻塞版同一条口径（M115 的坑：端口探测把「最多请求数」吃掉了）。
#[cfg(not(target_arch = "wasm32"))]
fn 处理一条(
    流: std::net::TcpStream,
    处理函数: &Val,
    vm: &mut dyn BuiltinHost,
) -> Option<()> {
    use std::io::Write;
    // 🔴 **先把它设回阻塞**：Windows 上从非阻塞监听里 `accept` 出来的 socket
    //    会**继承非阻塞**，于是 `read()` 立刻 `WouldBlock` ⇒ 读不到请求直接关连接
    //    （客户端看到的是 `ConnectionReset`，服务端「什么都没处理」——M218 实测踩到）。
    let _ = 流.set_nonblocking(false);
    // 半个连接不许把整轮拖住：读请求设个上限
    let _ = 流.set_read_timeout(Some(std::time::Duration::from_secs(2)));
    let mut 流 = 流;
    let (头文本, 体字节) = match 读原始请求(&mut 流) {
        Ok(t) => t,
        Err(e) => {
            // M374：不完整头 / 超时 / 头太大 → 400 并关连接（与阻塞版同口径）
            let 文 = 构造响应字节(400, e.message.as_bytes(), 默认内容类型, None)
                .unwrap_or_default();
            let _ = 流.write_all(&文);
            let _ = 流.flush();
            return Some(());
        }
    };
    if 头文本.is_empty() {
        return None;
    }
    match 解析请求字典(&头文本, Some(&体字节)) {
        // 🔴 M268：补 `远端`
        Ok(请求) => {
            let 请求 = 补远端(&请求, &流);
            发送一个请求(处理函数, 请求, &mut 流, vm);
        }
        Err(e) => {
            let 文 = 构造响应字节(400, e.message.as_bytes(), 默认内容类型, None)
                .unwrap_or_default();
            let _ = 流.write_all(&文);
            let _ = 流.flush();
        }
    }
    Some(())
}

#[cfg(not(target_arch = "wasm32"))]
fn 服务_端口(对象: &std::rc::Rc<crate::NativeObj>, args: &[Val],
             _vm: &mut dyn BuiltinHost) -> R {
    need("端口", args, 0)?;
    Ok(Val::Int(crate::jint::JInt::new(借(对象).端口 as i128)))
}

#[cfg(not(target_arch = "wasm32"))]
fn 服务_请求数(对象: &std::rc::Rc<crate::NativeObj>, args: &[Val],
               _vm: &mut dyn BuiltinHost) -> R {
    need("请求数", args, 0)?;
    Ok(Val::Int(crate::jint::JInt::new(借(对象).收到 as i128)))
}

#[cfg(not(target_arch = "wasm32"))]
fn 服务_关闭(对象: &std::rc::Rc<crate::NativeObj>, args: &[Val],
             _vm: &mut dyn BuiltinHost) -> R {
    need("关闭", args, 0)?;
    let mut st = 借可变(对象);
    if st.关了 {
        return Ok(Val::Bool(false)); // 幂等
    }
    st.关了 = true;
    // `TcpListener` 没有 `close()`：把监听**换成一个空壳**（绑 127.0.0.1:0 再丢掉）
    // 是多余的 —— 直接靠 `关了` 标志停收，`Drop` 时 OS 自己关。
    // 但「关了之后端口要立刻能复用」是用户的真实期待，所以这里显式 drop：
    // 用一个临时 listener 占位，把原来的换出去 drop 掉。
    let 占位 = std::net::TcpListener::bind(("127.0.0.1", 0));
    if let Ok(新) = 占位 {
        let 旧 = std::mem::replace(&mut st.监听, 新);
        drop(旧);
    }
    Ok(Val::Bool(true))
}

#[cfg(not(target_arch = "wasm32"))]
static 服务方法: &[(&str, crate::NativeFn)] = &[
    ("处理一轮", 服务_处理一轮),
    ("端口", 服务_端口),
    ("请求数", 服务_请求数),
    ("关闭", 服务_关闭),
    // 🔴 **M266：`停止` 是 `关闭` 的别名**。`关闭` 是 0.3.x 就在用的（M218 判据里写着），
    // 而用户/框架那头很自然会说「停止」（营造框架清单第 5 条原话：「服务句柄没有 停止」）。
    // 两个都留，成本为零。
    ("停止", 服务_关闭),
];

#[cfg(not(target_arch = "wasm32"))]
fn 起非阻塞服务(端口: i128, 处理函数: Val, 上限: i128, 主机: &str) -> Result<Val, JishiError> {
    if !(0..=65535).contains(&端口) {
        return Err(err("值错误", format!("端口要在 0–65535 之间，现在是 {端口}")));
    }
    let 监听 = std::net::TcpListener::bind((主机, 端口 as u16))
        .map_err(|e| err("运行期错误", format!("起不了服务（{主机}:{端口}）：{e}")))?;
    let 实际 = 监听
        .local_addr()
        .map_err(|e| err("运行期错误", format!("读不到端口：{e}")))?
        .port();
    // 🔴 非阻塞的关键：`accept` 立刻返回 `WouldBlock`，于是「处理一轮」是**一拍**
    监听
        .set_nonblocking(true)
        .map_err(|e| err("运行期错误", format!("设不了非阻塞：{e}")))?;
    Ok(crate::native_obj(
        "服务",
        服务方法,
        std::rc::Rc::new(std::cell::RefCell::new(服务状态 {
            监听,
            处理函数,
            上限,
            收到: 0,
            端口: 实际,
            关了: false,
        })),
    ))
}

#[cfg(target_arch = "wasm32")]
fn 起非阻塞服务(_端口: i128, _处理函数: Val, _上限: i128, _主机: &str) -> Result<Val, JishiError> {
    Err(crate::err_with_hint(
        "运行期错误",
        "浏览器（wasm）里起不了本地服务：这里没有 socket",
        "要在页面里取数据用 `网络.获取`；本地服务请用命令行宿主".into(),
    ))
}
