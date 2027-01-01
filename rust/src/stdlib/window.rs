//! 标准库 `窗口`（Python 侧 `jishi/stdlib/窗口.py`，5 个函数）。
//!
//! 把程序**开成一个窗口**：起一个只监听 `127.0.0.1` 的小服务，用 Chromium 内核
//! 浏览器的应用模式（`--app=`）打开 —— 没有地址栏、任务栏里是独立图标。
//! 设计意图与三条边界见 Python 侧模块头（应用模式改不了标题 / 没有原生菜单 /
//! 不能拖文件；那三条正是 0.4.0 换 wry 要补的）。
//!
//! ## 这份实现的两处注意
//!
//! 1. **URL 要百分号编码**：中文文件名直接塞进请求行是**非法的**（HTTP 只认
//!    ASCII）。浏览器会自己编码，但别的东西（判据里的 urllib / 我们自己的服务端）
//!    会当场报错 —— 所以这里生成 URL 时就编好。
//! 2. **服务线程按目录复用**：同一个目录开两个窗口只起一个服务。窗口全关掉才停。
//!    停止靠一个 `AtomicBool` + 自己连一下自己（把 `accept` 从阻塞里捅出来）。

use std::collections::HashMap;
use std::io::{Read, Write};
use std::net::{TcpListener, TcpStream};
use std::path::{Path, PathBuf};
use std::process::{Child, Command, Stdio};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Mutex, OnceLock};

use crate::BuiltinHost;

use super::{need_range, table, R};
use crate::{err, err_with_hint, Val};

/// 引擎素材的挂载点（页面里写 `/__jishi/jishi-wasm.js` 就对了）。
const 引擎前缀: &str = "/__jishi/";

struct 记录 {
    子: Option<Child>,
    目录: String,
    网址: String,
    /// M174：这个窗口是**原生窗口**（wry）还是浏览器应用模式。
    ///
    /// 两者的 `子` / `目录` 语义不同：原生的 `子` 是 `None`（窗口在本进程里），
    /// 而且它的生命周期跟着**事件循环**走，不跟着子进程走。
    原生: bool,
    /// M178：原生窗口的号（`native_window` 里的编号，**非原生恒 0**）。
    ///
    /// 脚本侧的「句柄」= 这张表的下标 + 1（可以用 1、2、3… 当用户看到的号），
    /// 而这里记的是**宿主那边的号** —— 两个号不用对齐：句柄是「第几个窗口」，
    /// 窗号是「哪个原生窗口」（只增不减，关掉的不复用）。
    窗号: u64,
}

struct 服务 {
    端口: u16,
    停: Arc<AtomicBool>,
}

fn 表() -> &'static Mutex<Vec<Option<记录>>> {
    static 表: OnceLock<Mutex<Vec<Option<记录>>>> = OnceLock::new();
    表.get_or_init(|| Mutex::new(Vec::new()))
}

fn 服务表() -> &'static Mutex<HashMap<String, 服务>> {
    static 表: OnceLock<Mutex<HashMap<String, 服务>>> = OnceLock::new();
    表.get_or_init(|| Mutex::new(HashMap::new()))
}

// ---------------------------------------------------------------------------
// 引擎素材 / 浏览器
// ---------------------------------------------------------------------------

fn 找引擎() -> Option<PathBuf> {
    let mut 候选: Vec<PathBuf> = Vec::new();
    if let Ok(自己) = std::env::current_exe() {
        for 上 in 自己.ancestors().skip(1).take(5) {
            候选.push(上.join("site"));
            候选.push(上.join("wasm"));
            // M337：`--自带运行时` 桌面布局（`app/应用.exe` ↔ `bin/` 里的素材，D25）——
            // 直接双击 `app\应用.exe` 时素材在上一层的 `bin/` 里，不认这个就白窗口。
            候选.push(上.join("bin"));
        }
        if let Some(父) = 自己.parent() {
            候选.push(父.to_path_buf());
        }
    }
    for d in 候选 {
        if d.join("jishi-wasm.js").is_file() && d.join("jishi_wasm.wasm").is_file() {
            return Some(d);
        }
    }
    None
}

/// M337：页面引擎素材（`jishi-wasm.js` + `jishi_wasm.wasm`）在哪个目录。
///
/// 给 `jishi --窗口素材` 自检用（白窗口时查「素材到底被认到哪里去了」），
/// 也给判据在不真开窗的前提下验素材查找顺序。
pub fn 素材目录() -> Option<String> {
    找引擎().map(|p| p.display().to_string())
}

fn 找浏览器() -> Result<Vec<String>, crate::JishiError> {
    let mut 候选: Vec<String> = Vec::new();
    if cfg!(windows) {
        let 基 = [
            std::env::var("PROGRAMFILES").unwrap_or_else(|_| r"C:\Program Files".into()),
            std::env::var("PROGRAMFILES(X86)")
                .unwrap_or_else(|_| r"C:\Program Files (x86)".into()),
            std::env::var("LOCALAPPDATA").unwrap_or_default(),
        ];
        for b in 基.iter().filter(|s| !s.is_empty()) {
            候选.push(format!(r"{b}\Microsoft\Edge\Application\msedge.exe"));
            候选.push(format!(r"{b}\Google\Chrome\Application\chrome.exe"));
        }
    } else if cfg!(target_os = "macos") {
        for p in [
            "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
            "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
            "/Applications/Chromium.app/Contents/MacOS/Chromium",
        ] {
            候选.push(p.to_string());
        }
    } else {
        for 名 in ["google-chrome", "chromium", "chromium-browser", "microsoft-edge"] {
            if let Some(p) = which(名) {
                候选.push(p);
            }
        }
    }
    for p in 候选 {
        if Path::new(&p).is_file() {
            return Ok(vec![p]);
        }
    }
    Err(err_with_hint(
        "值错误",
        "找不到能开应用窗口的浏览器（要 Edge / Chrome / Chromium 这类）",
        "装一个 Chromium 内核的浏览器，或者用「浏览器」选项指定它的可执行文件路径".into(),
    ))
}

fn which(名: &str) -> Option<String> {
    let 路径 = std::env::var("PATH").ok()?;
    for d in 路径.split(if cfg!(windows) { ';' } else { ':' }) {
        if d.is_empty() {
            continue;
        }
        let p = Path::new(d).join(名);
        if p.is_file() {
            return Some(p.display().to_string());
        }
    }
    None
}

fn 浏览器命令(选项: Option<&Val>) -> Result<Vec<String>, crate::JishiError> {
    let Some(v) = 选项.and_then(|d| 取(d, "浏览器").ok().flatten()) else {
        return 找浏览器();
    };
    match v {
        Val::None_ => 找浏览器(),
        Val::Str(s) => {
            let p = s.to_string();
            if p.trim().is_empty() {
                return 找浏览器();
            }
            if !Path::new(&p).is_file() {
                return Err(err("值错误", format!("「浏览器」指向的文件不存在：{p}")));
            }
            Ok(vec![p])
        }
        Val::List(l) => {
            let 项们 = l.borrow().clone();
            if 项们.is_empty() {
                return Err(err("值错误", "「浏览器」给了个空列表"));
            }
            let 命令: Vec<String> = 项们.iter().map(super::as_text).collect();
            if 命令[0].trim().is_empty() {
                return Err(err("值错误", "「浏览器」的第一项不能是空的（那应该是可执行文件或命令）"));
            }
            Ok(命令)
        }
        other => Err(err(
            "类型错误",
            format!("「浏览器」要传文本或列表，给的是{}", crate::type_label(&other)),
        )),
    }
}

// ---------------------------------------------------------------------------
// 取值
// ---------------------------------------------------------------------------

fn 取(d: &Val, key: &str) -> Result<Option<Val>, crate::JishiError> {
    match d {
        Val::Dict(m) => Ok(m
            .borrow()
            .iter()
            .find(|(k, _)| matches!(k, Val::Str(s) if &**s == key))
            .map(|(_, v)| v.clone())),
        other => Err(err(
            "类型错误",
            format!("要传字典，但给的是{}", crate::type_label(other)),
        )),
    }
}

fn 取文(d: &Val, key: &str, 默认: &str) -> Result<String, crate::JishiError> {
    match 取(d, key)? {
        None | Some(Val::None_) => Ok(默认.to_string()),
        Some(Val::Str(s)) => Ok(s.to_string()),
        Some(other) => Err(err(
            "值错误",
            format!("「{key}」要传文本，给的是{}", crate::type_label(&other)),
        )),
    }
}

/// 取一个**像素数**（宽 / 高）。
///
/// M220：整数字面量之外也收**小数**，内部四舍五入。为什么 —— 比例换算
/// （`宽 = 屏宽 * 0.8`）出来一定是小数，而窗口尺寸的物理单位就是整像素；
/// 让它自己取整，比逼用户满世界写 `取整(...)` 强。与 `读几何` 那边
/// 「几何量是数」的口径一致（那边给小数是因为 DPI 缩放下确实带小数）。
fn 取数(d: &Val, key: &str, 默认: i128) -> Result<i128, crate::JishiError> {
    match 取(d, key)? {
        None | Some(Val::None_) => Ok(默认),
        Some(Val::Int(i)) => Ok(i.get()),
        Some(Val::Float(f)) => {
            if !f.is_finite() {
                return Err(err("值错误", format!("「{key}」要是有限的数，给的是 {f}")));
            }
            Ok(f.round() as i128)
        }
        Some(other) => Err(err(
            "值错误",
            format!(
                "「{key}」要传数（像素），给的是{}",
                crate::type_label(&other)
            ),
        )),
    }
}

/// M339（D17）：取「可选的屏幕坐标」（`窗口.打开` 的 x / y）。
///
/// 不给 = `None`（由系统决定位置）；整数 / 有限小数都收（贴边 / 比例换算常见）。
/// 返回的是「值是不是给了」—— 缺 `x` 或缺 `y` 的搭配由 `打开` 报错（要成对给）。
fn 取坐标(d: &Val, key: &str) -> Result<Option<f64>, crate::JishiError> {
    match 取(d, key)? {
        None | Some(Val::None_) => Ok(None),
        Some(Val::Int(i)) => Ok(Some(i.get() as f64)),
        Some(Val::Float(f)) => {
            if !f.is_finite() {
                return Err(err("值错误", format!("「{key}」要是有限的数，给的是 {f}")));
            }
            Ok(Some(f))
        }
        Some(other) => Err(err(
            "值错误",
            format!(
                "「{key}」要传数（屏幕坐标），给的是{}",
                crate::type_label(&other)
            ),
        )),
    }
}

/// 取一个真假选项。**只认真假**（不搞「非空即真」—— 那样 `"假"` 会被当成真）。
fn 取布(d: &Val, key: &str, 默认: bool) -> Result<bool, crate::JishiError> {
    match 取(d, key)? {
        None | Some(Val::None_) => Ok(默认),
        Some(Val::Bool(b)) => Ok(b),
        Some(other) => Err(err(
            "值错误",
            format!("「{key}」要传真或假，给的是{}", crate::type_label(&other)),
        )),
    }
}

// ---------------------------------------------------------------------------
// 小服务
// ---------------------------------------------------------------------------

/// URL 里的文件名编码：只留 `A-Za-z0-9-_.~`，其余按 UTF-8 逐字节 `%XX`。
fn 编码(s: &str) -> String {
    let mut out = String::with_capacity(s.len());
    for b in s.as_bytes() {
        let c = *b as char;
        if c.is_ascii_alphanumeric() || matches!(c, '-' | '_' | '.' | '~') {
            out.push(c);
        } else {
            out.push_str(&format!("%{b:02X}"));
        }
    }
    out
}

fn 解码(s: &str) -> String {
    let 字节 = s.as_bytes();
    let mut out: Vec<u8> = Vec::with_capacity(字节.len());
    let mut i = 0;
    while i < 字节.len() {
        if 字节[i] == b'%' && i + 2 < 字节.len() {
            if let Ok(v) = u8::from_str_radix(&s[i + 1..i + 3], 16) {
                out.push(v);
                i += 3;
                continue;
            }
        }
        out.push(字节[i]);
        i += 1;
    }
    String::from_utf8_lossy(&out).to_string()
}

fn 类型(路径: &Path) -> &'static str {
    match 路径
        .extension()
        .map(|e| e.to_string_lossy().to_ascii_lowercase())
        .as_deref()
    {
        Some("html") | Some("htm") => "text/html; charset=utf-8",
        Some("js") | Some("mjs") => "text/javascript; charset=utf-8",
        Some("wasm") => "application/wasm",
        Some("css") => "text/css; charset=utf-8",
        Some("json") => "application/json; charset=utf-8",
        Some("svg") => "image/svg+xml",
        Some("png") => "image/png",
        Some("jpg") | Some("jpeg") => "image/jpeg",
        Some("gif") => "image/gif",
        Some("ico") => "image/x-icon",
        Some("woff2") => "font/woff2",
        Some("txt") => "text/plain; charset=utf-8",
        _ => "application/octet-stream",
    }
}

fn 回应(流: &mut TcpStream, 码: u16, 类型: &str, 内容: &[u8]) {
    let 头 = format!(
        "HTTP/1.1 {码} {}\r\nContent-Type: {类型}\r\nContent-Length: {}\r\nCache-Control: no-store\r\nConnection: close\r\n\r\n",
        原因(码),
        内容.len()
    );
    let _ = 流.write_all(头.as_bytes());
    let _ = 流.write_all(内容);
    let _ = 流.flush();
}

fn 原因(码: u16) -> &'static str {
    match 码 {
        200 => "OK",
        204 => "No Content",
        404 => "Not Found",
        _ => "OK",
    }
}

fn 处理一次(流: &mut TcpStream, 目录: &Path, 引擎: Option<&Path>) {
    let mut 缓冲 = [0u8; 4096];
    let n = match 流.read(&mut 缓冲) {
        Ok(n) if n > 0 => n,
        _ => return,
    };
    let 请求 = String::from_utf8_lossy(&缓冲[..n]).to_string();
    let 行 = 请求.lines().next().unwrap_or("");
    let mut 段 = 行.split_whitespace();
    let _方法 = 段.next().unwrap_or("");
    let 路径 = 段.next().unwrap_or("/");
    let 纯 = 路径.split(['?', '#']).next().unwrap_or("/");

    let 相对 = 解码(纯);
    let 文件 = if let Some(rest) = 相对.strip_prefix(引擎前缀) {
        引擎.map(|d| d.join(rest.replace('/', std::path::MAIN_SEPARATOR_STR)))
    } else {
        let 名 = 相对.trim_start_matches('/');
        if 名.is_empty() {
            Some(目录.join("index.html"))
        } else {
            Some(目录.join(名.replace('/', std::path::MAIN_SEPARATOR_STR)))
        }
    };
    // 目录穿越：只认「落在允许的两个根里面」的路径
    let Some(文件) = 文件.filter(|p| {
        let 根 = if 相对.starts_with(引擎前缀) { 引擎 } else { Some(目录) };
        根.map(|r| 规范化(p).starts_with(规范化(r))).unwrap_or(false)
    }) else {
        回应(流, 404, "text/plain; charset=utf-8", "找不到".as_bytes());
        return;
    };
    if 文件.ends_with("favicon.ico") && !文件.is_file() {
        回应(流, 204, "text/plain", b"");
        return;
    }
    match std::fs::read(&文件) {
        Ok(数据) => 回应(流, 200, 类型(&文件), &数据),
        Err(_) => 回应(流, 404, "text/plain; charset=utf-8", "找不到".as_bytes()),
    }
}

fn 规范化(p: &Path) -> PathBuf {
    // 不要求存在：先按字面削掉 `.` 与 `..`，避免用 canonicalize 对不存在路径失败
    let mut 出 = PathBuf::new();
    for c in p.components() {
        match c {
            std::path::Component::ParentDir => {
                出.pop();
            }
            std::path::Component::CurDir => {}
            other => 出.push(other),
        }
    }
    出
}

/// 这个页面目录「应该」用哪个端口（39000–40999）。
///
/// 为什么固定：`浏览器.存本地` 落在浏览器的 localStorage 里，而 localStorage 按
/// **origin**（协议 + 主机 + 端口）隔离。端口每次随机 = 每次都是个新 origin =
/// 上次存的东西读不到。固定端口让「同一个程序」永远同一个 origin。
fn 想要端口(键: &str) -> u16 {
    let 印 = crate::sha256_hex(键.as_bytes());
    let 数 = u32::from_str_radix(&印[..4], 16).unwrap_or(0) % 2000;
    (39000 + 数) as u16
}

fn 起服务(目录: &str) -> Result<u16, crate::JishiError> {
    let 键 = 目录.replace('\\', "/").to_lowercase();
    if let Some(s) = 服务表().lock().unwrap().get(&键) {
        return Ok(s.端口);
    }
    // 🔴 **端口要可预测，不能每次随机**（M176 演练抓到的真缺陷）：
    //    页面的 origin 是 `http://127.0.0.1:<端口>`，而浏览器按 **origin** 隔离
    //    localStorage —— 端口一变，`浏览器.存本地` 写进去的东西下次就读不到了。
    //    症状是「计算器每次启动都回到 0」，而用户以为程序没记住他上次算到哪。
    //    做法：按**页面目录**散列出一个固定端口（39000–40999），占了再退回系统分配
    //    （那种情况下这一次的本地存储会是空的 —— 罕见，且不会破坏已有数据）。
    let 监听 = match TcpListener::bind(("127.0.0.1", 想要端口(&键))) {
        Ok(l) => l,
        Err(_) => TcpListener::bind(("127.0.0.1", 0))
            .map_err(|e| err("运行期错误", format!("起不了本地服务：{e}")))?,
    };
    let 端口 = 监听
        .local_addr()
        .map_err(|e| err("运行期错误", format!("拿不到端口：{e}")))?
        .port();
    let 停 = Arc::new(AtomicBool::new(false));
    let 停2 = 停.clone();
    let 目录 = 目录.to_string();
    std::thread::spawn(move || {
        let 根 = PathBuf::from(&目录);
        let 引擎 = 找引擎();
        for 连接 in 监听.incoming() {
            if 停2.load(Ordering::Relaxed) {
                break;
            }
            match 连接 {
                Ok(mut 流) => {
                    let _ = 流.set_read_timeout(Some(std::time::Duration::from_secs(5)));
                    处理一次(&mut 流, &根, 引擎.as_deref());
                }
                Err(_) => break,
            }
        }
    });
    服务表().lock().unwrap().insert(
        键,
        服务 {
            端口,
            停,
        },
    );
    Ok(端口)
}

fn 停服务(目录: &str) {
    let 键 = 目录.replace('\\', "/").to_lowercase();
    let 有 = 服务表().lock().unwrap().remove(&键);
    if let Some(s) = 有 {
        s.停.store(true, Ordering::Relaxed);
        // 捅一下 accept，让它醒过来看标志位
        let _ = TcpStream::connect(("127.0.0.1", s.端口));
    }
}

fn 配置目录(键: &str) -> PathBuf {
    // 浏览器给每个 --user-data-dir 一份独立存储 ⇒ `浏览器.存本地` 按程序分开存
    let 印 = crate::sha256_hex(键.as_bytes());
    let 基 = std::env::var("USERPROFILE")
        .or_else(|_| std::env::var("HOME"))
        .unwrap_or_else(|_| ".".into());
    let d = Path::new(&基).join(".jishi").join("windows").join(&印[..16]);
    let _ = std::fs::create_dir_all(&d);
    d
}

// ---------------------------------------------------------------------------
// 五个函数
// ---------------------------------------------------------------------------

fn 打开(选项: &Val) -> Result<i128, crate::JishiError> {
    // 页面里（wasm）不能再开窗口：它自己就在一个窗口里，而且沙箱里没有
    // 进程、没有端口。要给它一句能照着改的话，不是「起服务失败」那种。
    #[cfg(target_arch = "wasm32")]
    {
        return Err(err_with_hint(
            "运行期错误",
            "页面里不能再开窗口（你已经在窗口里了）",
            "开窗要在脚本里 窗口.打开；页面里可以用 窗口.设标题 / 窗口.关闭()".into(),
        ));
    }
    // M377：headless / 无 `native-window` 构建 —— 窗口能力整个没有。
    // 在**最前面**就明确报错（不先查页面/起服务/试浏览器）：能力边界要一眼看清，
    // 不能「原生:假」时去拉起一个不存在的浏览器或卡在半路。
    #[cfg(all(not(target_arch = "wasm32"), not(feature = "native-window")))]
    {
        return Err(err_with_hint(
            "运行期错误",
            "这个构建没有窗口能力（headless / 编译时没开 `native-window` 特性），「窗口.打开」用不了",
            "CLI / 脚本 / HTTP 服务 / 数据库 / 并发照常可用；要开窗请用桌面发行版".into(),
        ));
    }
    #[cfg(not(target_arch = "wasm32"))]
    if !matches!(选项, Val::Dict(_)) {
        return Err(err_with_hint(
            "类型错误",
            "「窗口.打开」要一个字典",
            "例如 {\"标题\": \"计算器\", \"页面\": \"计算器.html\"}".into(),
        ));
    }
    let 页面 = 取文(选项, "页面", "")?;
    let 服务 = 取文(选项, "服务", "")?;
    let 宽 = 取数(选项, "宽", 900)?;
    let 高 = 取数(选项, "高", 640)?;
    // M339（D17）：初始位置——`x` / `y` 要**成对**给（只给一个没法猜另一个）；
    // 磐石 P2 报过「`窗口.打开` 的 x/y 选项被忽略，只能先打开再 `设位置`」。
    let 位置 = match (取坐标(选项, "x")?, 取坐标(选项, "y")?) {
        (Some(x), Some(y)) => Some((x, y)),
        (None, None) => None,
        _ => {
            return Err(err_with_hint(
                "值错误",
                "「窗口.打开」的「x」和「y」要一起给（只给一个没法确定位置）",
                "两个都给：{\"x\": 100, \"y\": 80}；或者打开后用 窗口.设位置(x, y, 句柄)".into(),
            ))
        }
    };

    if !页面.is_empty() && !服务.is_empty() {
        return Err(err(
            "值错误",
            "「页面」和「服务」只能给一个：页面我们自己起服务，服务是你已经有的地址",
        ));
    }
    let (网址, 目录) = if !服务.is_empty() {
        (服务.clone(), String::new())
    } else if !页面.is_empty() {
        let 全 = 绝对路径(Path::new(&页面));
        if !全.is_file() {
            return Err(err("值错误", format!("找不到页面：{页面}")));
        }
        let 目录 = 全
            .parent()
            .map(|p| p.display().to_string())
            .unwrap_or_default();
        // 🔴 起服务**之前**就把素材查清楚：找不到就别开窗。
        //
        // 素材缺失时窗口照样能打开，但页面里的 `import "/__jishi/jishi-wasm.js"`
        // 会 404 ⇒ **白窗口、一行报错都没有**。那种「看起来开了、其实什么都没跑」
        // 是最难查的故障。（M173 起就是坏的：发行包没带素材。）
        if 找引擎().is_none() {
            return Err(err_with_hint(
                "运行期错误",
                "找不到 wasm 引擎素材（jishi-wasm.js + jishi_wasm.wasm）——\
                 窗口里的基石代码跑不起来",
                "它们应当和 jishi 可执行文件在**同一目录**（发行包会自动带上）；\
                 在源码仓库里先跑 `python tools/build_wasm.py` 生成到 site/"
                    .into(),
            ));
        }
        let 端口 = 起服务(&目录)?;
        let 名 = 全
            .file_name()
            .map(|s| s.to_string_lossy().to_string())
            .unwrap_or_default();
        (format!("http://127.0.0.1:{端口}/{}", 编码(&名)), 目录)
    } else {
        return Err(err("值错误", "「窗口.打开」要指定「页面」或「服务」"));
    };

    // ── M174：原生窗口 ──────────────────────────────────────────────────
    //
    // 默认就走原生：用户装的是完整发行版，`窗口.打开` 该给他一个**真窗口**
    // （标题、任务栏、关闭都由我们说了算）。`原生: 假` 退回 M173 的应用模式
    // —— 那条路在没装 WebView2 的机器上仍然可用，也是这一站之前的全部世界。
    if 取布(选项, "原生", true)? {
        #[cfg(feature = "native-window")]
        {
            let 标题 = {
                let t = 取文(选项, "标题", "")?;
                if t.is_empty() {
                    "基石程序".to_string()
                } else {
                    t
                }
            };
            // M221：托盘常驻型程序的两个起手式。
            //   隐藏启动 = 窗口建出来就藏着（托盘先立起来，点托盘再显示）；
            //   询问关闭 = 点 × 时先问页面。
            let 隐藏启动 = 取布(选项, "隐藏启动", false)?;
            let 询问关闭 = 取布(选项, "询问关闭", false)?;
            // M223：产品化外观
            let 无边框 = 取布(选项, "无边框", false)?;
            let 可调整 = 取布(选项, "可调整", true)?;
            let 最小宽 = 取数(选项, "最小宽", 0)? as f64;
            let 最小高 = 取数(选项, "最小高", 0)? as f64;
            let 窗号 = crate::native_window::打开带外观(
                &标题,
                宽 as f64,
                高 as f64,
                &网址,
                !隐藏启动,
                询问关闭,
                crate::native_window::外观 { 无边框, 可调整, 最小宽, 最小高, 位置 },
            )
            .map_err(|e| err("运行期错误", e))?;
            let mut 表 = 表().lock().unwrap();
            let 号 = 表.len() as i128 + 1;
            表.push(Some(记录 {
                子: None,
                目录,
                网址,
                原生: true,
                窗号,
            }));
            return Ok(号);
        }
        #[cfg(not(feature = "native-window"))]
        {
            return Err(err_with_hint(
                "运行期错误",
                "这个构建没有原生窗口能力（编译时没开 `native-window` 特性）",
                "用「原生: 假」走浏览器应用模式，或换完整发行版".into(),
            ));
        }
    }

    let mut 命令 = 浏览器命令(Some(选项))?;
    let 配置 = 配置目录(if 页面.is_empty() { &网址 } else { &页面 });
    命令.push(format!("--app={网址}"));
    命令.push(format!("--window-size={宽},{高}"));
    if let Some((x, y)) = 位置 {
        // 应用模式（Chromium --app）也认初始位置；不同平台窗口管理器可能有微调。
        命令.push(format!("--window-position={x},{y}"));
    }
    命令.push(format!("--user-data-dir={}", 配置.display()));
    命令.push("--no-first-run".into());
    命令.push("--no-default-browser-check".into());
    命令.push("--disable-features=TranslateUI".into());

    let mut cmd = Command::new(&命令[0]);
    cmd.args(&命令[1..])
        .stdout(Stdio::null())
        .stderr(Stdio::null());
    let 子 = cmd
        .spawn()
        .map_err(|e| err("运行期错误", format!("起不来窗口（{}）：{e}", 命令[0])))?;

    let mut 表 = 表().lock().unwrap();
    let 号 = 表.len() as i128 + 1;
    表.push(Some(记录 {
        子: Some(子),
        目录,
        网址,
        原生: false,
        窗号: 0,
    }));
    Ok(号)
}

/// 当前**脚本文件所在目录**（M177）。
///
/// ## 为什么要有它
///
/// 用户写 `窗口.打开({"页面": "计算器.html"})` 时，脑子里想的是「跟我的脚本放一起」。
/// 而 `jishi 打包` 装出来的程序，跑起来时**工作目录是安装目录**（快捷方式定的），
/// 页面却在 `app/` 下 —— 只按 cwd 找就会「装完双击，报找不到页面」。
///
/// 解析顺序：**绝对 → 相对 cwd → 相对脚本目录**。前两者不变（不破坏现有用法），
/// 脚本目录只是**兜底**：cwd 里找到了就用 cwd 的，找不到才往脚本那边看一眼。
static 脚本目录: std::sync::OnceLock<std::sync::Mutex<Option<String>>> =
    std::sync::OnceLock::new();

fn 脚本目录槽() -> &'static std::sync::Mutex<Option<String>> {
    脚本目录.get_or_init(|| std::sync::Mutex::new(None))
}

/// 由宿主在跑脚本**之前**设置（`run::main_cli` 调的）。
pub(crate) fn 设脚本目录(目录: &str) {
    if let Ok(mut g) = 脚本目录槽().lock() {
        *g = Some(目录.to_string());
    }
}

fn 绝对路径(p: &Path) -> PathBuf {
    if let Ok(v) = std::fs::canonicalize(p) {
        let s = v.display().to_string();
        if let Some(rest) = s.strip_prefix(r"\\?\") {
            return PathBuf::from(rest);
        }
        return v;
    }
    if p.is_absolute() {
        return p.to_path_buf();
    }
    // M177：cwd 里没有 ⇒ 再看脚本所在目录（装好的程序就是这样跑的）
    if let Ok(g) = 脚本目录槽().lock() {
        if let Some(d) = g.as_deref() {
            let j = Path::new(d).join(p);
            if j.exists() {
                if let Ok(v) = std::fs::canonicalize(&j) {
                    let s = v.display().to_string();
                    if let Some(rest) = s.strip_prefix(r"\\?\") {
                        return PathBuf::from(rest);
                    }
                    return v;
                }
                return j;
            }
        }
    }
    std::env::current_dir()
        .map(|c| c.join(p))
        .unwrap_or_else(|_| p.to_path_buf())
}

fn 取记录(句柄: i128, 表: &mut Vec<Option<记录>>) -> Option<&mut 记录> {
    if 句柄 < 1 {
        return None;
    }
    表.get_mut(句柄 as usize - 1).and_then(|x| x.as_mut())
}

fn 关闭(句柄: i128) -> bool {
    let mut 表 = 表().lock().unwrap();
    let Some(记录) = 取记录(句柄, &mut 表) else {
        return false;
    };
    if 记录.原生 {
        // 原生窗口杀不了进程（它就在本进程里）—— 发个事件让事件循环**只关那个窗**。
        // 真实收尾在 `等` 里做，这里**不许** `take` 记录：`等` 还要靠它
        // 判断「这是原生窗口，该跑事件循环」。
        let 窗号 = 记录.窗号;
        drop(表);
        #[cfg(feature = "native-window")]
        {
            return crate::native_window::请求关闭(窗号, false);
        }
        #[cfg(not(feature = "native-window"))]
        {
            return false;
        }
    }
    if let Some(mut 子) = 记录.子.take() {
        let _ = 子.kill();
        let _ = 子.wait();
    }
    true
}

/// M221：强制关（**跳过「询问关闭」**）。`全部关闭` 用它。
///
/// 为什么「全部关闭」要强制：它表达的是「我要退出」—— 再问一遍页面
/// 「你确定吗」是死循环的开始（页面拒绝 → 用户再点退出 → 又问）。
/// 产品里的「确定退出」按钮就走这条。
/// M339（D17）：`窗口.强制关闭(句柄)` 的入口 —— 跳过「询问关闭 / 关闭到托盘」
/// 真关单个窗口。浏览器应用模式（子进程）关完顺手 `收尾`（停小服务）。
fn 强制关闭窗(句柄: i128) -> Result<bool, crate::JishiError> {
    #[cfg(target_arch = "wasm32")]
    {
        let _ = 句柄;
        Err(err_with_hint(
            "运行期错误",
            "页面里没有窗口句柄（你就在窗口里）",
            "页面里 窗口.关闭() 本身就是直接关（跳过询问）；强制关闭是宿主用的".into(),
        ))
    }
    #[cfg(not(target_arch = "wasm32"))]
    {
        let 原生 = 是原生(句柄);
        let 关没 = 强制关闭(句柄);
        if 关没 && !原生 {
            收尾(句柄);
        }
        Ok(关没)
    }
}

fn 强制关闭(句柄: i128) -> bool {
    let mut 表 = 表().lock().unwrap();
    let Some(记录) = 取记录(句柄, &mut 表) else {
        return false;
    };
    if 记录.原生 {
        let 窗号 = 记录.窗号;
        drop(表);
        #[cfg(feature = "native-window")]
        {
            return crate::native_window::请求关闭(窗号, true);
        }
        #[cfg(not(feature = "native-window"))]
        {
            return false;
        }
    }
    if let Some(mut 子) = 记录.子.take() {
        let _ = 子.kill();
        let _ = 子.wait();
    }
    true
}

fn 收尾(句柄: i128) {
    let mut 表 = 表().lock().unwrap();
    let Some(槽) = (if 句柄 >= 1 {
        表.get_mut(句柄 as usize - 1)
    } else {
        None
    }) else {
        return;
    };
    let Some(记录) = 槽.take() else { return };
    let 还有 = 表
        .iter()
        .flatten()
        .any(|x| x.目录 == 记录.目录 && !x.目录.is_empty());
    drop(表);
    if !记录.目录.is_empty() && !还有 {
        停服务(&记录.目录);
    }
}

/// `窗口.等(句柄)` / `窗口.等()`：**阻塞到窗口关掉**。
///
/// 🔴 **原生窗口这一支等的是「所有窗口」**，不是传进来的那个句柄 ——
/// 一个进程只有一个事件循环，它一停其它窗口就假死（画面还在、点了没反应），
/// 比报错更糟。所以「窗A 关了但窗B 还开着」时它**不返回**。
/// 这是 M178 唯一一处已知的不完美，写进语言规格 / README / AI 卡三处。
///
/// 浏览器应用模式（每个窗口一个子进程）仍然是「等那一个」，语义没变。
fn 等(句柄: Option<i128>, 按拍: Option<(Val, u64)>, vm: &mut dyn BuiltinHost) -> i128 {
    enum 等谁 {
        原生,
        子(Child),
        无,
    }
    // 把子进程 / 记录**取出来**再等：不能拿着锁阻塞（别的窗口还要用表）
    let 谁 = match 句柄 {
        None => {
            // 无参 = 等所有窗口。有原生窗口就跑事件循环；否则把所有子进程等完。
            let 有原生 = {
                let 表 = 表().lock().unwrap();
                表.iter().flatten().any(|x| x.原生)
            };
            if 有原生 {
                等谁::原生
            } else {
                let mut 表 = 表().lock().unwrap();
                let 子们: Vec<Child> =
                    表.iter_mut().flatten().filter_map(|x| x.子.take()).collect();
                for mut c in 子们 {
                    let _ = c.wait();
                }
                等谁::无
            }
        }
        Some(h) => {
            let mut 表 = 表().lock().unwrap();
            match 取记录(h, &mut 表) {
                // 已经关掉了：等一个关掉的窗口 = 立刻返回
                None => 等谁::无,
                Some(记录) if 记录.原生 => 等谁::原生,
                Some(记录) => match 记录.子.take() {
                    Some(c) => 等谁::子(c),
                    None => 等谁::无,
                },
            }
        }
    };
    let 码: i128 = match 谁 {
        等谁::原生 => {
            #[cfg(feature = "native-window")]
            {
                let 码 = crate::native_window::等(按拍, Some(vm)) as i128;
                // 事件循环退出 = **所有**原生窗口都关了 ⇒ 把这些记录全收掉
                // （停小服务、腾句柄）。只收传进来的那一个是不够的。
                收尾所有原生();
                码
            }
            #[cfg(not(feature = "native-window"))]
            {
                0
            }
        }
        等谁::子(mut c) => c.wait().map(|s| s.code().unwrap_or(0) as i128).unwrap_or(0),
        等谁::无 => 0,
    };
    if let Some(h) = 句柄 {
        收尾(h);
    }
    码
}

// -- M221：窗口生命周期 -----------------------------------------------------
//
// 五个都只在脚本里有效（页面里报「只在脚本里」）；原生构建下转发给
// `native_window`，没有原生窗口的构建报统一错误。

fn 显示(句柄: Option<i128>) -> Result<bool, crate::JishiError> {
    #[cfg(target_arch = "wasm32")]
    {
        let _ = 句柄;
        return Err(只在脚本里("显示", "要让窗口出来，在脚本里 窗口.显示()"));
    }
    #[cfg(not(target_arch = "wasm32"))]
    {
        #[cfg(feature = "native-window")]
        {
            let 号 = 原生窗号(句柄, "显示")?;
            return Ok(crate::native_window::显示(号));
        }
        #[cfg(not(feature = "native-window"))]
        {
            let _ = 句柄;
            Err(没有原生窗口("显示"))
        }
    }
}

fn 隐藏(句柄: Option<i128>) -> Result<bool, crate::JishiError> {
    #[cfg(target_arch = "wasm32")]
    {
        let _ = 句柄;
        return Err(只在脚本里("隐藏", "要藏窗口，在脚本里 窗口.隐藏()"));
    }
    #[cfg(not(target_arch = "wasm32"))]
    {
        #[cfg(feature = "native-window")]
        {
            let 号 = 原生窗号(句柄, "隐藏")?;
            return Ok(crate::native_window::隐藏(号));
        }
        #[cfg(not(feature = "native-window"))]
        {
            let _ = 句柄;
            Err(没有原生窗口("隐藏"))
        }
    }
}

/// `窗口.可见(句柄?)` —— 现在看得见吗。窗口已经不在了 ⇒ 报「没有这个句柄」
/// （和 `设标题` 同口径：拿着失效句柄操作是写法问题，不该静默给假）。
fn 可见(句柄: Option<i128>) -> Result<bool, crate::JishiError> {
    #[cfg(target_arch = "wasm32")]
    {
        let _ = 句柄;
        return Err(只在脚本里("可见", "页面里你就在窗口里，问「可见」没有意义"));
    }
    #[cfg(not(target_arch = "wasm32"))]
    {
        #[cfg(feature = "native-window")]
        {
            let 号 = 原生窗号(句柄, "可见")?;
            return Ok(crate::native_window::可见(号).unwrap_or(false));
        }
        #[cfg(not(feature = "native-window"))]
        {
            let _ = 句柄;
            Err(没有原生窗口("可见"))
        }
    }
}

/// `窗口.读标题(句柄?)` —— 当前标题（判据靠它证明「页面真收到了事件」）。
fn 读标题(句柄: Option<i128>) -> Result<String, crate::JishiError> {
    #[cfg(target_arch = "wasm32")]
    {
        let _ = 句柄;
        return Err(只在脚本里("读标题", "页面里读标题用 document.title"));
    }
    #[cfg(not(target_arch = "wasm32"))]
    {
        #[cfg(feature = "native-window")]
        {
            let 号 = 原生窗号(句柄, "读标题")?;
            return Ok(crate::native_window::读标题(号).unwrap_or_default());
        }
        #[cfg(not(feature = "native-window"))]
        {
            let _ = 句柄;
            Err(没有原生窗口("读标题"))
        }
    }
}

/// `窗口.拖动(句柄?)` —— M223：按住自定义标题栏拖动窗口。
fn 拖动(句柄: Option<i128>) -> Result<bool, crate::JishiError> {
    #[cfg(target_arch = "wasm32")]
    {
        // M339（D17）：页面里也能拖窗（桌面营造的自绘标题栏就是页面 mousedown 里调
        // 宿主再调 —— 现在直接写 `窗口.拖动()` 就行，不再报「只在脚本里」）。
        if 句柄.is_some() {
            return Err(err_with_hint(
                "运行期错误",
                "页面里没有窗口句柄（你就在窗口里）",
                "页面里写 `窗口.拖动()`，不要传句柄".into(),
            ));
        }
        return Ok(crate::abi3::发("拖动", "") > 0);
    }
    #[cfg(not(target_arch = "wasm32"))]
    {
        #[cfg(feature = "native-window")]
        {
            let 号 = 原生窗号(句柄, "拖动")?;
            return Ok(crate::native_window::拖动(号));
        }
        #[cfg(not(feature = "native-window"))]
        {
            let _ = 句柄;
            Err(没有原生窗口("拖动"))
        }
    }
}

/// `窗口.设主题("浅"/"深"/"跟随", 句柄?)` —— M223。
fn 设主题(主题: &str, 句柄: Option<i128>) -> Result<bool, crate::JishiError> {
    // 值域先验：写错主题名不能静默（「跟随」以外的错字会被当成跟随）
    if !matches!(主题, "浅" | "深" | "跟随") {
        return Err(err_with_hint(
            "值错误",
            format!("「设主题」只认「浅」「深」「跟随」，给的是「{主题}」"),
            "页面自己的配色还可以用 CSS 的 prefers-color-scheme 媒体查询".into(),
        ));
    }
    #[cfg(target_arch = "wasm32")]
    {
        let _ = 句柄;
        return Err(只在脚本里("设主题", "主题是宿主窗口的事，写在脚本里"));
    }
    #[cfg(not(target_arch = "wasm32"))]
    {
        #[cfg(feature = "native-window")]
        {
            let 号 = 原生窗号(句柄, "设主题")?;
            return Ok(crate::native_window::设主题(号, 主题));
        }
        #[cfg(not(feature = "native-window"))]
        {
            let _ = (主题, 句柄);
            Err(没有原生窗口("设主题"))
        }
    }
}

/// `窗口.最近文件(路径)` —— M222：记进系统「最近使用」（跳转列表的原料）。
///
/// 口径与 `通知.发` 同一条：**有能力就记、没有返回假**，不报错。
fn 最近文件(路径: &str) -> bool {
    #[cfg(target_arch = "wasm32")]
    {
        let _ = 路径;
        false
    }
    #[cfg(not(target_arch = "wasm32"))]
    {
        #[cfg(feature = "native-window")]
        {
            crate::native_window::最近文件(路径)
        }
        #[cfg(not(feature = "native-window"))]
        {
            let _ = 路径;
            false
        }
    }
}

/// `窗口.徽标(文本)` —— M222：mac Dock / Linux Launcher 的角标（Windows 返回假）。
fn 设徽标(文本: &str) -> bool {
    #[cfg(target_arch = "wasm32")]
    {
        let _ = 文本;
        false
    }
    #[cfg(not(target_arch = "wasm32"))]
    {
        #[cfg(feature = "native-window")]
        {
            crate::native_window::设徽标(文本)
        }
        #[cfg(not(feature = "native-window"))]
        {
            let _ = 文本;
            false
        }
    }
}

/// `窗口.关闭到托盘(开?)` —— 进程级开关：之后的关闭请求都变成「藏起来」。
fn 关闭到托盘(开: bool) -> Result<bool, crate::JishiError> {
    #[cfg(target_arch = "wasm32")]
    {
        let _ = 开;
        return Err(只在脚本里(
            "关闭到托盘",
            "「关掉 = 收到托盘」是宿主的事，写在脚本里"
        ));
    }
    #[cfg(not(target_arch = "wasm32"))]
    {
        #[cfg(feature = "native-window")]
        {
            return Ok(crate::native_window::设关到托盘(开));
        }
        #[cfg(not(feature = "native-window"))]
        {
            let _ = 开;
            Err(没有原生窗口("关闭到托盘"))
        }
    }
}

/// `窗口.常驻(每拍, 间隔=50)` —— 进事件循环并按拍回调（窗口不白）。
fn 常驻(
    按拍: Option<(Val, u64)>,
    vm: &mut dyn BuiltinHost,
) -> Result<i128, crate::JishiError> {
    #[cfg(target_arch = "wasm32")]
    {
        let _ = (按拍, vm);
        return Err(只在脚本里(
            "常驻",
            "页面里没有事件循环；常驻泵写在脚本里（窗口.常驻(处理一轮)）"
        ));
    }
    #[cfg(not(target_arch = "wasm32"))]
    {
        #[cfg(feature = "native-window")]
        {
            // 回调必须**可调用**：现在就地验，别等第一拍才报（那样窗口已经开了，
            // 报错却在一个看不出跟谁有关的地方）。
            if let Some((f, _)) = &按拍 {
                let 可调用 = matches!(
                    f,
                    Val::Func(_)
                        | Val::WalkFn(_)
                        | Val::Builtin(_)
                        | Val::BoundMethod(_)
                        | Val::UserMethod { .. }
                );
                if !可调用 {
                    return Err(err(
                        "类型错误",
                        "「常驻」的第一个参数要一个**函数**（比如 处理一轮）",
                    ));
                }
            }
            return Ok(等(None, 按拍, vm));
        }
        #[cfg(not(feature = "native-window"))]
        {
            let _ = (按拍, vm);
            Err(没有原生窗口("常驻"))
        }
    }
}

/// 把所有原生窗口的记录收掉（事件循环退出后调用）。
///
/// 只 `take` 记录、不碰子进程：原生窗口没有子进程。目录的服务等最后一个用它的
/// 记录走了才停（`收尾` 里的判断），所以这里逐个走一遍是对的。
fn 收尾所有原生() {
    let 号们: Vec<i128> = {
        let 表 = 表().lock().unwrap();
        表.iter()
            .enumerate()
            .filter(|(_, x)| x.as_ref().is_some_and(|r| r.原生))
            .map(|(i, _)| i as i128 + 1)
            .collect()
    };
    for 号 in 号们 {
        收尾(号);
    }
}

// ---------------------------------------------------------------------------

/// 把基石的值转成 JSON 文本（菜单定义 / 托盘选项 / 对话框选项要用）。
///
/// 只支持标量 + 列表 + 字典 —— 这几样配置本来就长这样。别的类型（日期、表格、
/// 原生对象）明确报错，而不是悄悄变成 `null`（那会让菜单项莫名其妙消失）。
fn 转json(v: &Val, out: &mut String) -> Result<(), crate::JishiError> {
    match v {
        Val::None_ => out.push_str("null"),
        Val::Bool(b) => out.push_str(if *b { "true" } else { "false" }),
        Val::Int(i) => out.push_str(&i.to_string()),
        Val::Float(f) => {
            if f.is_finite() {
                out.push_str(&f.to_string());
            } else {
                out.push_str("null");
            }
        }
        // ⚠️ `jsonw::esc` **自带前后引号** —— 再加一层就成了 `""甲的""`（M175 踩过）
        Val::Str(s) => out.push_str(&crate::jsonw::esc(s)),
        Val::List(列) => {
            out.push('[');
            for (i, 项) in 列.borrow().iter().enumerate() {
                if i > 0 {
                    out.push(',');
                }
                转json(项, out)?;
            }
            out.push(']');
        }
        Val::Dict(d) => {
            out.push('{');
            for (i, (k, v)) in d.borrow().iter().enumerate() {
                if i > 0 {
                    out.push(',');
                }
                match k {
                    Val::Str(s) => out.push_str(&crate::jsonw::esc(s)),
                    other => {
                        return Err(err(
                            "类型错误",
                            format!("字典的键要传文本，给的是{}", crate::type_label(other)),
                        ))
                    }
                }
                out.push(':');
                转json(v, out)?;
            }
            out.push('}');
        }
        other => {
            return Err(err(
                "类型错误",
                format!("{}没法转成菜单/选项（要文本、数字、真假、列表、字典）", crate::type_label(other)),
            ))
        }
    }
    Ok(())
}

fn 选项json(选项: &Val, 名: &str) -> Result<String, crate::JishiError> {
    if !matches!(选项, Val::Dict(_)) {
        return Err(err_with_hint(
            "类型错误",
            format!("「窗口.{名}」要一个字典"),
            "例如 {\"标题\": \"选一个文件\", \"类型\": [[\"图片\", \"png,jpg\"]]}".into(),
        ));
    }
    let mut s = String::new();
    转json(选项, &mut s)?;
    Ok(s)
}

pub(crate) fn 菜单json(定义: &Val) -> Result<String, crate::JishiError> {
    if !matches!(定义, Val::List(_)) {
        return Err(err_with_hint(
            "类型错误",
            "菜单定义要一个列表",
            "例如 [{\"标签\": \"文件\", \"子项\": [{\"标签\": \"退出\", \"动作\": \"退出\"}]}]".into(),
        ));
    }
    let mut s = String::new();
    转json(定义, &mut s)?;
    Ok(s)
}

/// 「只能在脚本里做」的统一报错：页面（wasm）里没有窗口控制权。
///
/// `allow(dead_code)`：只有 wasm 构建才调它（原生构建走另一条分支），
/// 而反过来 `没有原生窗口` 只在关掉 `native-window` 的构建里用得上。
#[allow(dead_code)]
fn 只在脚本里(名: &str, 提示: &str) -> crate::JishiError {
    err_with_hint(
        "运行期错误",
        format!("页面里不能用「窗口.{名}」—— 它要操作宿主窗口，而页面跑在沙箱里"),
        format!("{提示}；这类调用写在脚本里（窗口.等 之前）"),
    )
}

/// 这个构建没有原生窗口能力（`--no-default-features`）时的统一报错。
#[allow(dead_code)]
fn 没有原生窗口(名: &str) -> crate::JishiError {
    err_with_hint(
        "运行期错误",
        format!("这个构建没有原生窗口能力，「窗口.{名}」用不了（编译时没开 native-window 特性）"),
        "用完整发行版；或者退回应用模式（窗口.打开({原生: 假})）—— 那条路没有菜单/托盘".into(),
    )
}

/// 把文本写成 JSON 字符串字面量（`esc` 自带引号，别再补一层 —— M175 踩过）。
#[allow(dead_code)]
fn json串(s: &str) -> String {
    crate::jsonw::esc(s)
}

// -- M175 的八个函数 --------------------------------------------------------

/// 把「可选的脚本句柄」解析成「原生窗口号」。
///
/// - 不给句柄 → `0`（= 主窗口，宿主那边解析）。**老写法一行不改还是老行为**。
/// - 给了句柄 → 查表：不存在就报错（别静默当成主窗口 —— 那样用户会以为
///   自己操作的是 3 号窗，其实改的是 1 号）。非原生（浏览器应用模式）也报错。
fn 原生窗号(句柄: Option<i128>, 干什么: &str) -> Result<u64, crate::JishiError> {
    let Some(h) = 句柄 else {
        return Ok(0);
    };
    let mut 表 = 表().lock().unwrap();
    let Some(记录) = 取记录(h, &mut 表) else {
        return Err(err_with_hint(
            "值错误",
            format!("没有窗口句柄 {h}（可能已经关掉了）"),
            "句柄是 窗口.打开 的返回值；不写句柄 = 主窗口".into(),
        ));
    };
    if !记录.原生 {
        return Err(err_with_hint(
            "运行期错误",
            format!("窗口 {h} 是浏览器应用模式（原生: 假），{干什么}只有原生窗口能做"),
            "用 窗口.打开({原生: 真})；应用模式的标题就是页面的 <title>".into(),
        ));
    }
    Ok(记录.窗号)
}

/// 取「第二个参数当句柄」（可选）—— `设标题` / `设菜单` / `设右键菜单` 共用。
///
/// 三个函数的形状一样：`(主体, 句柄?)`。句柄放**末尾**的理由见 `module` 里
/// `设标题` 那段注释（可选参数必须在末尾，否则签名表表达不了）。
/// M185：取**末尾**那个可选句柄 —— `必填` 是有几个必填参数。
///
/// 为什么不能复用 `取句柄参数`：那个固定读 `args[1]`（为 `设标题(新, 句柄)` 设计）。
/// `设大小(宽, 高, 句柄?)` 的句柄在**第 3 个**，`读几何()` 一个必填都没有 ——
/// 一律读 `args[1]` 会把「高」当成句柄，报「没有窗口句柄 540」。
fn 取末尾句柄(
    args: &[Val],
    必填: usize,
    名: &str,
) -> Result<Option<i128>, crate::JishiError> {
    match args.get(必填) {
        None | Some(Val::None_) => Ok(None),
        Some(Val::Int(i)) => Ok(Some(i.get())),
        Some(other) => Err(err(
            "类型错误",
            format!(
                "「{名}」的最后一个参数要窗口句柄（整数），给的是{}",
                crate::type_label(other)
            ),
        )),
    }
}

fn 取句柄参数(args: &[Val], 名: &str) -> Result<Option<i128>, crate::JishiError> {
    match args.get(1) {
        None | Some(Val::None_) => Ok(None),
        Some(Val::Int(i)) => Ok(Some(i.get())),
        Some(other) => Err(err(
            "类型错误",
            format!(
                "「{名}」的第二个参数要窗口句柄（整数），给的是{}",
                crate::type_label(other)
            ),
        )),
    }
}

fn 设菜单(定义: &Val, 句柄: Option<i128>) -> Result<bool, crate::JishiError> {
    let 文 = 菜单json(定义)?;
    #[cfg(target_arch = "wasm32")]
    {
        let _ = 文;
        return Err(只在脚本里("设菜单", "页面里要接菜单点击，用 窗口.当(\"菜单\", 函数)"));
    }
    #[cfg(not(target_arch = "wasm32"))]
    {
        #[cfg(feature = "native-window")]
        {
            let 窗号 = 原生窗号(句柄, "设菜单")?;
            crate::native_window::设菜单(窗号, &文).map_err(|e| err("运行期错误", e))?;
            Ok(true)
        }
        #[cfg(not(feature = "native-window"))]
        Err(没有原生窗口("设菜单"))
    }
}

fn 设右键菜单(定义: &Val, 句柄: Option<i128>) -> Result<bool, crate::JishiError> {
    let 文 = 菜单json(定义)?;
    #[cfg(target_arch = "wasm32")]
    {
        let _ = 文;
        return Err(只在脚本里("设右键菜单", "页面自己的右键菜单，用网页的 contextmenu 事件就行"));
    }
    #[cfg(not(target_arch = "wasm32"))]
    {
        #[cfg(feature = "native-window")]
        {
            let 窗号 = 原生窗号(句柄, "设右键菜单")?;
            crate::native_window::设右键菜单(窗号, &文).map_err(|e| err("运行期错误", e))?;
            Ok(true)
        }
        #[cfg(not(feature = "native-window"))]
        Err(没有原生窗口("设右键菜单"))
    }
}

fn 设托盘(选项: &Val) -> Result<bool, crate::JishiError> {
    let 文 = 选项json(选项, "设托盘")?;
    #[cfg(target_arch = "wasm32")]
    {
        let _ = 文;
        return Err(只在脚本里("设托盘", "页面里要接托盘点击，用 窗口.当(\"托盘\", 函数)"));
    }
    #[cfg(not(target_arch = "wasm32"))]
    {
        #[cfg(feature = "native-window")]
        {
            crate::native_window::设托盘(&文).map_err(|e| err("运行期错误", e))?;
            Ok(true)
        }
        #[cfg(not(feature = "native-window"))]
        Err(没有原生窗口("设托盘"))
    }
}

fn 关托盘() -> Result<bool, crate::JishiError> {
    #[cfg(target_arch = "wasm32")]
    {
        return Err(只在脚本里("关托盘", "托盘归宿主管"));
    }
    #[cfg(not(target_arch = "wasm32"))]
    {
        #[cfg(feature = "native-window")]
        {
            Ok(crate::native_window::关托盘())
        }
        #[cfg(not(feature = "native-window"))]
        Err(没有原生窗口("关托盘"))
    }
}

fn 单实例(名: &str) -> Result<bool, crate::JishiError> {
    #[cfg(target_arch = "wasm32")]
    {
        let _ = 名;
        return Err(只在脚本里("单实例", "单实例是「同一台机器别开两份」，归脚本管"));
    }
    #[cfg(not(target_arch = "wasm32"))]
    {
        #[cfg(feature = "native-window")]
        {
            crate::native_window::单实例(名).map_err(|e| err("运行期错误", e))
        }
        #[cfg(not(feature = "native-window"))]
        Err(没有原生窗口("单实例"))
    }
}

fn 选文件(选项: &Val) -> Result<Val, crate::JishiError> {
    let 多选 = if matches!(选项, Val::Dict(_)) {
        取布(选项, "多选", false)?
    } else {
        false
    };
    let 文 = if matches!(选项, Val::None_) {
        "{}".to_string()
    } else {
        选项json(选项, "选文件")?
    };
    #[cfg(target_arch = "wasm32")]
    {
        let _ = 文;
        return Err(只在脚本里(
            "选文件",
            "页面里选文件用网页的 <input type=\"file\">（浏览器自己会给文件选择框）",
        ));
    }
    #[cfg(not(target_arch = "wasm32"))]
    {
        #[cfg(feature = "native-window")]
        {
            let 路们 = crate::native_window::选文件(&文).map_err(|e| err("运行期错误", e))?;
            Ok(if 多选 {
                Val::List(std::rc::Rc::new(std::cell::RefCell::new(
                    路们.into_iter().map(|p| Val::Str(p.into())).collect(),
                )))
            } else {
                路们.into_iter().next().map(|p| Val::Str(p.into())).unwrap_or(Val::None_)
            })
        }
        #[cfg(not(feature = "native-window"))]
        Err(没有原生窗口("选文件"))
    }
}

fn 存文件(选项: &Val) -> Result<Val, crate::JishiError> {
    let 文 = if matches!(选项, Val::None_) {
        "{}".to_string()
    } else {
        选项json(选项, "存文件")?
    };
    #[cfg(target_arch = "wasm32")]
    {
        let _ = 文;
        return Err(只在脚本里("存文件", "页面里存文件用网页的下载（<a download>）"));
    }
    #[cfg(not(target_arch = "wasm32"))]
    {
        #[cfg(feature = "native-window")]
        {
            let 路 = crate::native_window::存文件(&文).map_err(|e| err("运行期错误", e))?;
            Ok(路.map(|p| Val::Str(p.into())).unwrap_or(Val::None_))
        }
        #[cfg(not(feature = "native-window"))]
        Err(没有原生窗口("存文件"))
    }
}

/// 取 `窗口.当` 的第一个参数：必须是下面四个之一。
///
/// 先校验它、再去取函数名：用户把事件名写错时，应该看到「没有这个事件」
/// 而不是「函数不是具名的」（后者会把人引到错的方向）。
fn 事件名(v: &Val) -> Result<String, crate::JishiError> {
    let 名 = match v {
        Val::Str(s) => s.to_string(),
        other => {
            return Err(err(
                "类型错误",
                format!("「当」的第一个参数要事件名（文本），给的是{}", crate::type_label(other)),
            ))
        }
    };
    match 名.as_str() {
        // M221：`托盘单击` / `托盘双击`（细分）、`关闭前`（询问关闭）、`通知点击`。
        // `托盘` 是 M185 的老名字，继续有效（= 单击），别删 —— 存量程序在用它。
        "菜单" | "拖放" | "托盘" | "托盘单击" | "托盘双击" | "再次启动" | "调用"
        | "关闭前" | "通知点击" | "页面消息" => Ok(名),
        other => Err(err_with_hint(
            "值错误",
            format!("没有「{other}」这个宿主事件"),
            "能接的是：菜单 / 拖放 / 托盘 / 托盘单击 / 托盘双击 / 再次启动 / 调用 / \
             关闭前 / 通知点击（M221 起）"
                .into(),
        )),
    }
}

/// `窗口.当(事件名, 函数)`：页面里登记「宿主事件 → 基石函数」。
///
/// 事件有五个：
///
/// | 事件 | 载荷 |
/// |---|---|
/// | `菜单` | 动作名 |
/// | `拖放` | **JSON 文本**：`{"路径们": [...]}`（M218 改；以前是换行分隔的路径串） |
/// | `托盘` | `"点击"` |
/// | `再次启动` | 第二个实例的命令行参数 |
/// | `调用` | **JSON 文本**：`{"函数": 名字, "载荷": 宿主给的}`（M218：`窗口.调用页面`） |
///
/// 📌 为什么 `调用` 只有一个入口、由页面再按 `函数` 分发：自定义事件名不设白名单
/// 的话，`窗口.当("菜单栏", f)` 这种**错字永远不报错**（事件就是不来）。
/// 一个入口 + 一个分发函数，两头都保住了。
fn 当(事件: &str, 函数: &str) -> Result<bool, crate::JishiError> {
    #[cfg(target_arch = "wasm32")]
    {
        let 文 = format!("{{\"事件\":{},\"函数\":{}}}", json串(事件), json串(函数));
        Ok(crate::abi3::发("当", &文) > 0)
    }
    #[cfg(not(target_arch = "wasm32"))]
    {
        let _ = (事件, 函数);
        // 页面（wasm）里才对 `函数名` 字符串；宿主侧的 `当` 在 `当宿主事件` 里
        // 处理（要函数值，不经过这里）。
        Err(err_with_hint(
            "类型错误",
            "宿主里「窗口.当」的第二个参数要给**函数值**，不是函数名字符串",
            "宿主里写 `窗口.当(\"菜单\", 函数(动作)：…)`；只有页面（wasm）里才用名字字符串"
                .into(),
        ))
    }
}

/// M339（D16）：**宿主侧** `窗口.当(事件名, 函数值)` —— 原生事件（菜单 / 拖放 /
/// 托盘 / 通知点击 / 再次启动 / 关闭前 / 调用）也能直接接，不必经页面桥转发。
///
/// 回调在主线程事件循环里调、收**一个文本载荷**（与页面 `窗口.当` 同形；
/// 空载荷传空串；写成零参 `函数 处理():` 也兼容）。
fn 当宿主事件(事件: &str, f: crate::Val) -> Result<bool, crate::JishiError> {
    #[cfg(all(not(target_arch = "wasm32"), feature = "native-window"))]
    {
        let 可调用 = matches!(
            f,
            Val::Func(_)
                | Val::WalkFn(_)
                | Val::Builtin(_)
                | Val::BoundMethod(_)
                | Val::UserMethod { .. }
        );
        if !可调用 {
            return Err(err_with_hint(
                "类型错误",
                format!(
                    "宿主里「窗口.当」的第二个参数要给**函数值**，给的是{}",
                    crate::type_label(&f)
                ),
                "宿主里写 `窗口.当(\"菜单\", 函数(动作)：…)`；只有页面（wasm）里才用函数名字符串"
                    .into(),
            ));
        }
        crate::native_window::设宿主事件(事件, f);
        Ok(true)
    }
    #[cfg(not(all(not(target_arch = "wasm32"), feature = "native-window")))]
    {
        let _ = (事件, f);
        Err(没有原生窗口("当"))
    }
}

/// **M229**：页面 → 宿主（`窗口.送宿主(文本)`）。**只有页面里能调**。
///
/// ⚠️ 没有宿主时（比如直接用浏览器打开页面）`abi3::发` 返回 0 ⇒ 这里给 `假`，
/// **不报错**：这是「这条路径上没有宿主」，不是用户写错了。
fn 送宿主(文: &str) -> Result<bool, crate::JishiError> {
    #[cfg(target_arch = "wasm32")]
    {
        return Ok(crate::abi3::发("页面消息", 文) > 0);
    }
    #[cfg(not(target_arch = "wasm32"))]
    {
        let _ = 文;
        Err(err_with_hint(
            "运行期错误",
            "「窗口.送宿主」只在**页面里**有效 —— 宿主脚本直接调函数就行，不用给自己发消息",
            "把 `窗口.送宿主(… )` 写进页面的基石代码；宿主里要收就写 \
             `窗口.当(\"页面消息\", 函数(文本)：… )`"
                .into(),
        ))
    }
}

/// **M229**：宿主侧的 `窗口.当("页面消息", 函数)` —— 参数必须是**函数本身**。
///
/// 🔴 为什么宿主侧不能像页面那样传名字字符串：宿主的函数名→函数值要靠作用域查，
/// 而这里拿到的是一个 `Val`（已经求值过）。给字符串时报错并说清怎么改，
/// 不要静默失败（那会变成「页面上点了没反应」）。
fn 当页面消息(f: crate::Val) -> Result<bool, crate::JishiError> {
    #[cfg(not(target_arch = "wasm32"))]
    {
        #[cfg(feature = "native-window")]
        {
            if !matches!(f, crate::Val::Func(_)) {
                return Err(err_with_hint(
                    "类型错误",
                    format!("「窗口.当(\"页面消息\", …)」的第二个参数要给**函数**，给的是{}",
                            crate::type_label(&f)),
                    "宿主里写 `窗口.当(\"页面消息\", 函数(文本)：… )`（函数值），\
                     不要给名字字符串 —— 页面里才用名字"
                        .into(),
                ));
            }
            crate::native_window::设页面消息回调(f);
            Ok(true)
        }
        #[cfg(not(feature = "native-window"))]
        {
            let _ = f;
            Err(err_with_hint(
                "运行期错误",
                "这个构建没有原生窗口（`native-window` 特性没开）",
                "用发行版（自带原生窗口），或 `cargo build --features native-window`".into(),
            ))
        }
    }
    #[cfg(target_arch = "wasm32")]
    {
        let _ = f;
        Err(err_with_hint(
            "运行期错误",
            "「页面消息」是**宿主**接的事件 —— 页面里不能给自己发消息",
            "页面里改用 `窗口.送宿主(文本)` 往外发；`窗口.当(\"页面消息\", …)` 写在宿主脚本里"
                .into(),
        ))
    }
}

/// `窗口.当` / `托盘.当` 的第二个参数：要**具名函数**。
///
/// 与 `浏览器.绑定` 同一个理由（M167）：事件来的时候是**另一次执行回合**，
/// 手里只有名字，没有上一次那个 VM 里的函数对象。
pub(crate) fn 当函数名(v: &Val) -> Result<String, crate::JishiError> {
    match v {
        Val::Str(s) if !s.is_empty() => Ok(s.to_string()),
        Val::Func(f) => Ok(f.name.clone()),
        Val::WalkFn(f) => Ok(f.name.clone()),
        _ => Err(err(
            "类型错误",
            "「窗口.当」的第二个参数要传**具名函数**（比如 `处理菜单`）—— 事件来的时候\
             是另一次执行回合，手里只有名字；匿名函数找不到。",
        )),
    }
}

pub(crate) fn module() -> HashMap<String, Val> {
    table! { "窗口";
        "打开" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need_range("打开", args, 1, 1)?;
            Ok(Val::Int(crate::jint::JInt::new(打开(&args[0])?)))
        },
        "关闭" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            // M174：**省略句柄 = 关掉「自己所在的那个窗口」**。
            // 这个形状是给**页面里的代码**用的：网页里的基石代码不知道句柄
            // （它跑在 wasm 里，窗口是宿主的事），但它确实需要「点一下就关窗」。
            if args.is_empty() {
                return Ok(Val::Bool(无参关闭()?));
            }
            // 页面里没有「句柄」这回事 —— 传个数字进来要明确报错，
            // 别让它去找一张空的表然后返回假（那看起来像「窗口不存在」，
            // 其实是「你这个参数在页面里根本没有意义」）。
            #[cfg(target_arch = "wasm32")]
            {
                return Err(err_with_hint(
                    "运行期错误",
                    "页面里没有窗口句柄（你就在窗口里）",
                    "页面里写 `窗口.关闭()`，不要传句柄".into(),
                ));
            }
            need_range("关闭", args, 1, 1)?;
            let 句柄 = match &args[0] {
                Val::Int(i) => i.get(),
                other => return Err(err("类型错误", format!("「关闭」要窗口句柄（整数），给的是{}", crate::type_label(other)))),
            };
            Ok(Val::Bool(关闭(句柄)))
        },
        // M339（D17）：`强制关闭(句柄)` —— 跳过「询问关闭」与「关闭到托盘」**真关单个窗口**。
        // 以前只有 `全部关闭()` 能跳过询问；`关闭(句柄)` 是「请求关闭」（会先问页面）。
        "强制关闭" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need_range("强制关闭", args, 1, 1)?;
            let 句柄 = match &args[0] {
                Val::Int(i) => i.get(),
                other => {
                    return Err(err(
                        "类型错误",
                        format!(
                            "「强制关闭」要窗口句柄（整数），给的是{}",
                            crate::type_label(other)
                        ),
                    ))
                }
            };
            强制关闭窗(句柄).map(Val::Bool)
        },
        // M178：`设标题(新标题)` / `设标题(新标题, 句柄)` —— **句柄在末尾且可选**。
        // 为什么不把句柄放前面（跟 关闭/等/在运行 一致）：可选参数必须在末尾，
        // 否则 `设标题("新标题")` 这一个参数既可能是标题也可能是句柄，
        // 签名表（从 Python 侧生成）就没法表达「第二个可以不给」。
        // M218 ②：**宿主主动叫页面** —— `window.__jishiWin(事件名, 载荷)`。
        //
        // 为什么不是「宿主直接调用户的基石函数」：页面里的基石代码跑在 wasm 里，
        // 宿主够不着它的函数表；页面里 `窗口.当("事件名", 函数)` 登记过之后，
        // 由页面自己的胶水去调（见 `wasm/jishi-wasm.js` 的 `__jishiWin`）。
        "调用页面" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            // M373：可选第 4 个参数 `回调`（收回执 JSON：`{"成功":真}` / `{"成功":假,"原因":…}`）。
            need_range("调用页面", args, 2, 4)?;
            let 句柄 = match &args[0] {
                Val::Int(i) => i.get(),
                other => return Err(err(
                    "类型错误",
                    format!("「调用页面」要窗口句柄（整数），给的是{}", crate::type_label(other)),
                )),
            };
            let 事件 = match &args[1] {
                Val::Str(s) => s.to_string(),
                other => return Err(err(
                    "类型错误",
                    format!("「调用页面」的事件名要文本，给的是{}", crate::type_label(other)),
                )),
            };
            // 载荷：文本原样传；字典/列表按 JSON 传（页面那边 `json.解析` 就是结构化值）
            let 载荷 = match args.get(2) {
                None | Some(Val::None_) => String::new(),
                Some(Val::Str(s)) => s.to_string(),
                Some(v) => crate::stdlib::jsonmod::to_text(v, None).map_err(|e| {
                    err("类型错误", format!("「调用页面」的载荷没法变成 JSON：{}", e.message))
                })?,
            };
            let 回调 = match args.get(3) {
                None | Some(Val::None_) => None,
                Some(f) => {
                    let 可调用 = matches!(
                        f,
                        Val::Func(_)
                            | Val::WalkFn(_)
                            | Val::Builtin(_)
                            | Val::BoundMethod(_)
                            | Val::UserMethod { .. }
                    );
                    if !可调用 {
                        return Err(err_with_hint(
                            "类型错误",
                            format!(
                                "「调用页面」的回调要给函数（或省略），给的是{}",
                                crate::type_label(f)
                            ),
                            "例如 窗口.调用页面(窗, \"事件\", \"载荷\", 函数(回执)：打印(回执))"
                                .into(),
                        ));
                    }
                    Some(f.clone())
                }
            };
            调用页面(句柄, &事件, &载荷, 回调)
        },
        // M339（D20）：`窗口.评估JS(句柄, 脚本, 回调?)` —— 在页面里跑一段 JS。
        // 回调（给函数值时）收一段 JSON 文本：`{"成功":真,"结果":…}` 或
        // `{"成功":假,"错误":"…"}`（异步，晚一拍交给宿主 —— 见 native_window::评估JS）。
        "评估JS" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need_range("评估JS", args, 2, 3)?;
            let 句柄 = match &args[0] {
                Val::Int(i) => i.get(),
                other => {
                    return Err(err(
                        "类型错误",
                        format!(
                            "「评估JS」要窗口句柄（整数），给的是{}",
                            crate::type_label(other)
                        ),
                    ))
                }
            };
            let 脚本 = match &args[1] {
                Val::Str(s) => s.to_string(),
                other => {
                    return Err(err(
                        "类型错误",
                        format!(
                            "「评估JS」的脚本要文本，给的是{}",
                            crate::type_label(other)
                        ),
                    ))
                }
            };
            let 回调 = match args.get(2) {
                None | Some(Val::None_) => None,
                Some(f) => {
                    let 可调用 = matches!(
                        f,
                        Val::Func(_)
                            | Val::WalkFn(_)
                            | Val::Builtin(_)
                            | Val::BoundMethod(_)
                            | Val::UserMethod { .. }
                    );
                    if !可调用 {
                        return Err(err_with_hint(
                            "类型错误",
                            format!(
                                "「评估JS」的回调要给函数（或省略），给的是{}",
                                crate::type_label(f)
                            ),
                            "例如 窗口.评估JS(窗, \"typeof window.__jishiWin\", 函数(结果)：打印(结果))"
                                .into(),
                        ));
                    }
                    Some(f.clone())
                }
            };
            评估JS(句柄, &脚本, 回调).map(Val::Bool)
        },
        "设标题" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need_range("设标题", args, 1, 2)?;
            let 新 = match &args[0] {
                Val::Str(s) => s.to_string(),
                other => return Err(err("类型错误", format!("「设标题」要文本，给的是{}", crate::type_label(other)))),
            };
            Ok(Val::Bool(设标题(&新, 取句柄参数(args, "设标题")?)?))
        },
        "在运行" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need_range("在运行", args, 1, 1)?;
            let 句柄 = match &args[0] {
                Val::Int(i) => *i,
                other => return Err(err("类型错误", format!("「在运行」要窗口句柄（整数），给的是{}", crate::type_label(other)))),
            };
            let mut 表 = 表().lock().unwrap();
            let 活着 = match 取记录(句柄.get(), &mut 表) {
                Some(记录) if 记录.原生 => {
                    let 窗号 = 记录.窗号;
                    drop(表);
                    #[cfg(feature = "native-window")]
                    {
                        crate::native_window::在运行(窗号)
                    }
                    #[cfg(not(feature = "native-window"))]
                    {
                        false
                    }
                }
                Some(记录) => match 记录.子.as_mut() {
                    // try_wait 会顺手把已退出的子进程状态收掉
                    Some(c) => !matches!(c.try_wait(), Ok(Some(_))),
                    None => false,
                },
                None => false,
            };
            Ok(Val::Bool(活着))
        },
        // M178：`等(句柄)` / `等()` —— 不写句柄 = 等**所有**窗口关掉。
        // M221：`等` 的实现多了一个「按拍回调」参数（`常驻` 用），这里传 None。
        "等" => |args: &[Val], vm: &mut dyn BuiltinHost| -> R {
            need_range("等", args, 0, 1)?;
            let 句柄 = match args.first() {
                None | Some(Val::None_) => None,
                Some(Val::Int(i)) => Some(*i),
                Some(other) => {
                    return Err(err("类型错误", format!(
                        "「等」要窗口句柄（整数），给的是{}", crate::type_label(other))))
                }
            };
            Ok(Val::Int(crate::jint::JInt::new(等(
                句柄.map(|v| v.get()),
                None,
                vm,
            ))))
        },
        // -- M221：窗口生命周期（显示 / 隐藏 / 关到托盘 / 常驻） --
        //
        // 这五个都只在**脚本**里有意义：页面跑在某个窗口里，藏不了自己
        // （那是宿主的事），所以 wasm 构建统一报「只在脚本里」。
        "显示" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need_range("显示", args, 0, 1)?;
            Ok(Val::Bool(显示(取末尾句柄(args, 0, "显示")?)?))
        },
        "隐藏" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need_range("隐藏", args, 0, 1)?;
            Ok(Val::Bool(隐藏(取末尾句柄(args, 0, "隐藏")?)?))
        },
        "可见" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need_range("可见", args, 0, 1)?;
            Ok(Val::Bool(可见(取末尾句柄(args, 0, "可见")?)?))
        },
        "读标题" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need_range("读标题", args, 0, 1)?;
            Ok(Val::Str(读标题(取末尾句柄(args, 0, "读标题")?)?.into()))
        },
        // M222：`窗口.最近文件(路径)` —— 记进系统「最近使用」（跳转列表的原料）。
        "最近文件" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need_range("最近文件", args, 1, 1)?;
            let 路径 = match &args[0] {
                Val::Str(s) => s.to_string(),
                other => {
                    return Err(err(
                        "类型错误",
                        format!("「最近文件」要文本路径，给的是{}", crate::type_label(other)),
                    ))
                }
            };
            Ok(Val::Bool(最近文件(&路径)))
        },
        // M223：`窗口.拖动(句柄?)` —— 按住自定义标题栏拖动。
        "拖动" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need_range("拖动", args, 0, 1)?;
            Ok(Val::Bool(拖动(取末尾句柄(args, 0, "拖动")?)?))
        },
        // M223：`窗口.设主题("浅"/"深"/"跟随", 句柄?)`。
        "设主题" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need_range("设主题", args, 1, 2)?;
            let 主题 = match &args[0] {
                Val::Str(s) => s.to_string(),
                other => {
                    return Err(err(
                        "类型错误",
                        format!("「设主题」要文本（\"浅\" / \"深\" / \"跟随\"），给的是{}", crate::type_label(other)),
                    ))
                }
            };
            Ok(Val::Bool(设主题(&主题, 取句柄参数(args, "设主题")?)?))
        },
        // M222：`窗口.徽标(文本)` —— mac Dock / Linux Launcher 的角标。
        "徽标" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need_range("徽标", args, 1, 2)?;
            let 文本 = match &args[0] {
                Val::Str(s) => s.to_string(),
                other => {
                    return Err(err(
                        "类型错误",
                        format!("「徽标」要文本（空串 = 清掉），给的是{}", crate::type_label(other)),
                    ))
                }
            };
            // 句柄参数只为签名一致（徽标是进程级），给了也用不上
            let _ = 取句柄参数(args, "徽标")?;
            Ok(Val::Bool(设徽标(&文本)))
        },
        // `关闭到托盘(开)` —— **进程级**开关，没有句柄。
        "关闭到托盘" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need_range("关闭到托盘", args, 0, 1)?;
            let 开 = match args.first() {
                None | Some(Val::None_) => true,
                Some(Val::Bool(b)) => *b,
                Some(other) => {
                    return Err(err(
                        "类型错误",
                        format!(
                            "「关闭到托盘」要真假，给的是{}",
                            crate::type_label(other)
                        ),
                    ))
                }
            };
            Ok(Val::Bool(关闭到托盘(开)?))
        },
        "最小化到托盘" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need_range("最小化到托盘", args, 0, 1)?;
            Ok(Val::Bool(隐藏(取末尾句柄(args, 0, "最小化到托盘")?)?))
        },
        // `常驻(每拍, 间隔=50)` —— 进事件循环，但**每 50ms 回调一次**用户函数。
        //
        // 这是 M218 许诺的「窗口不白」：脚本阻塞在 `等` 上时，只有按拍回调
        // 里才轮得到 `服务.处理一轮()`。形状与 `HTTP服务端` 调处理函数一样，
        // 都是「内建里回头调 VM」。
        "常驻" => |args: &[Val], vm: &mut dyn BuiltinHost| -> R {
            need_range("常驻", args, 1, 2)?;
            let 回调 = args[0].clone();
            // 间隔 10–5000 ms：小于 10 会把 UI 线程占满，大于 5 秒就不叫常驻了。
            let 间隔 = match args.get(1) {
                None | Some(Val::None_) => 50u64,
                Some(Val::Int(i)) => i.get().clamp(10, 5000) as u64,
                Some(other) => {
                    return Err(err(
                        "类型错误",
                        format!(
                            "「常驻」的间隔要整数毫秒，给的是{}",
                            crate::type_label(other)
                        ),
                    ))
                }
            };
            Ok(Val::Int(crate::jint::JInt::new(常驻(
                Some((回调, 间隔)),
                vm,
            )?)))
        },
        // -- M175：桌面集成（菜单 / 托盘 / 单实例 / 文件对话框 / 页面事件） --
        //
        // 这八个分两类：
        //   · **脚本侧**（设菜单 / 设右键菜单 / 设托盘 / 关托盘 / 单实例 /
        //     选文件 / 存文件）—— 它们操作的是宿主窗口，页面（wasm）里明确报错；
        //   · **页面侧**（当）—— 登记「宿主事件 → 基石函数」，脚本里明确报错。
        // M178：`设菜单(定义)` / `设菜单(定义, 句柄)`（右键菜单同形）
        "设菜单" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need_range("设菜单", args, 1, 2)?;
            Ok(Val::Bool(设菜单(&args[0], 取句柄参数(args, "设菜单")?)?))
        },
        "设右键菜单" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need_range("设右键菜单", args, 1, 2)?;
            Ok(Val::Bool(设右键菜单(&args[0], 取句柄参数(args, "设右键菜单")?)?))
        },
        "设托盘" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need_range("设托盘", args, 1, 1)?;
            Ok(Val::Bool(设托盘(&args[0])?))
        },
        "关托盘" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need_range("关托盘", args, 0, 0)?;
            Ok(Val::Bool(关托盘()?))
        },
        "单实例" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need_range("单实例", args, 1, 1)?;
            match &args[0] {
                Val::Str(s) if !s.trim().is_empty() => Ok(Val::Bool(单实例(s)?)),
                Val::Str(_) => Err(err("值错误", "「单实例」的名字不能是空文本")),
                other => Err(err(
                    "类型错误",
                    format!("「单实例」要名字（文本），给的是{}", crate::type_label(other)),
                )),
            }
        },
        "选文件" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need_range("选文件", args, 0, 1)?;
            let 空 = Val::None_;
            Ok(选文件(args.first().unwrap_or(&空))?)
        },
        "存文件" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need_range("存文件", args, 0, 1)?;
            let 空 = Val::None_;
            Ok(存文件(args.first().unwrap_or(&空))?)
        },
        "当" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need_range("当", args, 2, 2)?;
            let 事件 = 事件名(&args[0])?;
            // **M229**：`页面消息` 是**宿主侧**的事件（页面自己给自己发消息没有意义）——
            // 所以它的第二个参数收**函数值**，其余事件名照旧收名字字符串。
            if 事件 == "页面消息" {
                return Ok(Val::Bool(当页面消息(args[1].clone())?));
            }
            // M339（D16）：宿主侧直接接原生事件（第二个参数要给**函数值**）；
            // 页面（wasm）里照旧收**具名函数名**字符串。
            #[cfg(not(target_arch = "wasm32"))]
            {
                return Ok(Val::Bool(当宿主事件(&事件, args[1].clone())?));
            }
            #[cfg(target_arch = "wasm32")]
            {
                let 函数 = 当函数名(&args[1])?;
                Ok(Val::Bool(当(&事件, &函数)?))
            }
        },
        // **M229**：页面 → 宿主（`窗口.送宿主(文本)`）。
        // 载荷**原样**送出去 —— 不要求是 JSON，也不做任何改写。
        "送宿主" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need_range("送宿主", args, 1, 1)?;
            let 文 = match &args[0] {
                Val::Str(s) => s.to_string(),
                other => {
                    return Err(err(
                        "类型错误",
                        format!("「窗口.送宿主」的参数要文本，给的是{}",
                                crate::type_label(other)),
                    ))
                }
            };
            Ok(Val::Bool(送宿主(&文)?))
        },
        "全部关闭" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need_range("全部关闭", args, 0, 0)?;
            let 号们: Vec<i128> = {
                let 表 = 表().lock().unwrap();
                表.iter()
                    .enumerate()
                    .filter(|(_, x)| x.is_some())
                    .map(|(i, _)| i as i128 + 1)
                    .collect()
            };
            let 数 = 号们.len();
            for 号 in 号们 {
                // 原生窗口的记录**不能**在这里 take 掉：`等` 还要靠它决定
                // 「该跑事件循环」，take 早了 = 循环永远不跑 = WebView2 泄漏。
                // M221：「全部关闭」= 我要退出，跳过「询问关闭」。
                强制关闭(号);
                if !是原生(号) {
                    收尾(号);
                }
            }
            Ok(Val::Int(crate::jint::JInt::new(数 as i128)))
        },

        // ---- M185：几何 / 图标 / 进度 / 提示 -------------------------------
        //
        // 📌 参数顺序：**必填的在前面，句柄永远在末尾且可选** —— 这是 M178 定的
        //    签名表模型（「必填 N + 之后可选」），也保证老脚本一行不用改。
        //
        // ⚠️ 这里**不直接调 `native_window::*`**：wasm 构建里那个模块整个不存在
        //    （`default-features = false`），闭包体照样要过类型检查 ——
        //    M185 直接写闭包时，三平台 CI 全卡在「构建 wasm 引擎」。
        //    所以改成一个「操作」枚举，真正的调用集中在 `执行几何` 那个
        //    `#[cfg]` 函数里。
        "设大小" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need_range("设大小", args, 2, 3)?;
            let 宽 = 数参(&args[0], "设大小", "宽")?;
            let 高 = 数参(&args[1], "设大小", "高")?;
            let 号 = 取末尾句柄(args, 2, "设大小")?;
            要原生("设大小", 号, 几何操作::设大小(宽, 高))
        },
        "设位置" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need_range("设位置", args, 2, 3)?;
            let x = 数参(&args[0], "设位置", "x")?;
            let y = 数参(&args[1], "设位置", "y")?;
            let 号 = 取末尾句柄(args, 2, "设位置")?;
            要原生("设位置", 号, 几何操作::设位置(x, y))
        },
        "居中" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need_range("居中", args, 0, 1)?;
            let 号 = 取末尾句柄(args, 0, "居中")?;
            要原生("居中", 号, 几何操作::居中)
        },
        "最大化" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need_range("最大化", args, 0, 1)?;
            let 号 = 取末尾句柄(args, 0, "最大化")?;
            要原生("最大化", 号, 几何操作::最大化)
        },
        // M339（D17）：`还原(句柄?)` —— 从最大化 / 最小化退回普通窗口。
        "还原" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need_range("还原", args, 0, 1)?;
            let 号 = 取末尾句柄(args, 0, "还原")?;
            要原生("还原", 号, 几何操作::还原)
        },
        "最小化" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need_range("最小化", args, 0, 1)?;
            let 号 = 取末尾句柄(args, 0, "最小化")?;
            要原生("最小化", 号, 几何操作::最小化)
        },
        "设全屏" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need_range("设全屏", args, 1, 2)?;
            let 开 = 真假参(&args[0]);
            let 号 = 取末尾句柄(args, 1, "设全屏")?;
            要原生("设全屏", 号, 几何操作::设全屏(开))
        },
        "设置顶" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need_range("设置顶", args, 1, 2)?;
            let 开 = 真假参(&args[0]);
            let 号 = 取末尾句柄(args, 1, "设置顶")?;
            要原生("设置顶", 号, 几何操作::设置顶(开))
        },
        "读几何" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need_range("读几何", args, 0, 1)?;
            let 号 = 取末尾句柄(args, 0, "读几何")?;
            要原生("读几何", 号, 几何操作::读几何)
        },
        "设图标" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need_range("设图标", args, 1, 2)?;
            let 路径 = match &args[0] {
                Val::Str(s) => s.to_string(),
                other => {
                    return Err(err(
                        "类型错误",
                        format!("「设图标」要文件路径（文本），给的是{}", crate::type_label(other)),
                    ))
                }
            };
            let 号 = 取末尾句柄(args, 1, "设图标")?;
            要原生("设图标", 号, 几何操作::设图标(路径))
        },
        "进度" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need_range("进度", args, 1, 2)?;
            let 比例 = 数参(&args[0], "进度", "比例")?;
            let 号 = 取末尾句柄(args, 1, "进度")?;
            要原生("进度", 号, 几何操作::进度(比例))
        },
        "提示" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need_range("提示", args, 2, 3)?;
            let 标题 = match &args[0] {
                Val::Str(s) => s.to_string(),
                other => {
                    return Err(err(
                        "类型错误",
                        format!("「提示」的标题要文本，给的是{}", crate::type_label(other)),
                    ))
                }
            };
            let 内容 = match &args[1] {
                Val::Str(s) => s.to_string(),
                other => {
                    return Err(err(
                        "类型错误",
                        format!("「提示」的内容要文本，给的是{}", crate::type_label(other)),
                    ))
                }
            };
            let 号 = 取末尾句柄(args, 2, "提示")?;
            要原生("提示", 号, 几何操作::提示(标题, 内容))
        },
    }
}

/// M185 这些操作要**真的碰窗口** —— 但 wasm / 无 `native-window` 的构建里
/// `native_window` 模块整个不存在，所以只能用一个枚举把调用**推后**到
/// `#[cfg]` 里（见 `执行几何`）。
///
/// 📌 为什么不用「传闭包」：闭包体在 wasm 构建里照样要过类型检查 ——
/// M185 第一版就是那么写的，三平台 CI 全卡在「构建 wasm 引擎」。
enum 几何操作 {
    设大小(f64, f64),
    设位置(f64, f64),
    居中,
    最大化,
    最小化,
    还原,
    设全屏(bool),
    设置顶(bool),
    读几何,
    设图标(String),
    进度(f64),
    提示(String, String),
}

/// M185：把「数」宽松地收下来（整数与浮点都行，统一成 `f64`）。
///
/// 几何/进度这些参数天生是小数（`设大小(800.5, 600)`、`进度(0.35)`），
/// 所以不像别的函数那样只收 `Int`。
fn 数参(v: &Val, 名: &str, 位: &str) -> Result<f64, crate::JishiError> {
    match v {
        Val::Int(i) => Ok(i.get() as f64),
        Val::Float(f) => Ok(*f),
        other => Err(err(
            "类型错误",
            format!("「{名}」的{位}要数，给的是{}", crate::type_label(other)),
        )),
    }
}

/// 开关参数：**只有 `假` 是假**，其余按真处理（与语言的 `truthy` 一致）。
fn 真假参(v: &Val) -> bool {
    !matches!(v, Val::Bool(false) | Val::None_)
}

/// M185：几何 / 图标 / 进度 / 提示 的统一外壳。
///
/// 三路分派，**每一路都给一句准确的话**：
/// - 页面里（wasm）：这些事没有意义 —— 你就在窗口里，几何是宿主的事；
/// - 这个构建没有 `native-window`：明确说「没有」，不静默降级；
/// - 有原生窗口：交给 `执行几何`，句柄解析（含「这个窗口是应用模式」）在那边。
fn 要原生(名: &str, 句柄: Option<i128>, 操作: 几何操作) -> Result<Val, crate::JishiError> {
    #[cfg(all(not(target_arch = "wasm32"), feature = "native-window"))]
    {
        let 窗 = 原生窗号(句柄, 名)?;
        执行几何(窗, 操作)
    }
    #[cfg(not(all(not(target_arch = "wasm32"), feature = "native-window")))]
    {
        let _ = (句柄, 操作);
        #[cfg(target_arch = "wasm32")]
        {
            Err(err_with_hint(
                "运行期错误",
                format!("「窗口.{名}」在页面里没有意义（你已经在窗口里了）"),
                "窗口几何 / 进度 / 提示要在**脚本**里调，不是页面代码里".into(),
            ))
        }
        #[cfg(not(target_arch = "wasm32"))]
        {
            Err(err_with_hint(
                "运行期错误",
                format!("这个构建没有原生窗口，「窗口.{名}」用不了"),
                "用默认构建（带 native-window）；wasm 那边这个函数没有意义".into(),
            ))
        }
    }
}

/// 真正的窗口操作 —— **只有「原生构建 + 有 native-window」才有这份实现**。
#[cfg(all(not(target_arch = "wasm32"), feature = "native-window"))]
fn 执行几何(窗: u64, 操作: 几何操作) -> Result<Val, crate::JishiError> {
    use crate::native_window as 原;
    match 操作 {
        几何操作::设大小(宽, 高) => Ok(Val::Bool(原::设大小(窗, 宽, 高))),
        几何操作::设位置(x, y) => Ok(Val::Bool(原::设位置(窗, x, y))),
        几何操作::居中 => Ok(Val::Bool(原::居中(窗))),
        几何操作::最大化 => Ok(Val::Bool(原::最大化(窗, true))),
        几何操作::最小化 => Ok(Val::Bool(原::最小化(窗, true))),
        几何操作::还原 => Ok(Val::Bool(原::还原(窗))),
        几何操作::设全屏(开) => Ok(Val::Bool(原::设全屏(窗, 开))),
        几何操作::设置顶(开) => Ok(Val::Bool(原::设置顶(窗, 开))),
        几何操作::设图标(路径) => 原::设图标(窗, &路径)
            .map(Val::Bool)
            .map_err(|e| err_with_hint("运行期错误", e, "图标要 8 位 RGBA 的 .png".into())),
        几何操作::读几何 => {
            let Some(几) = 原::读几何(窗) else {
                return Err(err_with_hint(
                    "运行期错误",
                    format!("窗口 {窗} 读不到几何（可能已经关掉了）"),
                    "句柄是 窗口.打开 的返回值；不写句柄 = 主窗口".into(),
                ));
            };
            let 键 = |s: &str| Val::Str(s.into());
            Ok(crate::dict_new(vec![
                (键("x"), Val::Float(几.x)),
                (键("y"), Val::Float(几.y)),
                (键("宽"), Val::Float(几.宽)),
                (键("高"), Val::Float(几.高)),
                (键("最大化"), Val::Bool(几.最大化)),
                (键("全屏"), Val::Bool(几.全屏)),
            ]))
        }
        几何操作::进度(比例) => 进度(窗, 比例),
        几何操作::提示(标题, 内容) => 提示(窗, &标题, &内容),
    }
}

/// M185：任务栏进度。**只有 Windows 真做**，其它平台报一句明确的平台错。
fn 进度(窗号: u64, 比例: f64) -> Result<Val, crate::JishiError> {
    // ⚠️ **两个条件都要**：`windows` 是「这个平台有这个能力」，
    // `native-window` 是「这次构建真的编了窗口层」。
    // 只写 `cfg(windows)` 的话，`--no-default-features`（无窗口构建）在
    // Windows 上会因为 `crate::native_window` 不存在而**编不过** —— M251 踩过。
    #[cfg(not(all(windows, feature = "native-window")))]
    {
        let _ = (窗号, 比例);
        return Err(没有原生窗口("任务栏进度"));
    }
    #[cfg(all(windows, feature = "native-window"))]
    {
        if crate::native_window::进度(窗号, 比例) {
            return Ok(Val::Bool(true));
        }
        // M339：COM 没起来 / 接口调用失败 ⇒ **返回假**（不抛错）—— 与 `最近文件` /
        // `徽标` 同一个口径：「做不到」的锦上添花别把业务带走（桌面营造的设计约定）。
        // 原因打到 stderr，不静默（用户能知道为什么没进度条）。
        eprintln!(
            "窗口.进度没设上：任务栏 COM 的 ITaskbarList3 没起来（或窗口不在任务栏上）\
             —— 返回假，不影响程序继续跑"
        );
        Ok(Val::Bool(false))
    }
    #[cfg(not(windows))]
    {
        let _ = (窗号, 比例);
        Err(err_with_hint(
            "运行期错误",
            "「窗口.进度」只有 Windows 能做（任务栏进度条是那边的概念）",
            "macOS 用 Dock 图标上的进度是另一套 API，这一版没做".into(),
        ))
    }
}

/// M185：系统提示（托盘气泡）。**只有 Windows 真做**。
fn 提示(窗号: u64, 标题: &str, 内容: &str) -> Result<Val, crate::JishiError> {
    // 同 `进度`：`windows` + `native-window` 两个条件缺一不可
    #[cfg(not(all(windows, feature = "native-window")))]
    {
        let _ = (窗号, 标题, 内容);
        return Err(没有原生窗口("系统提示"));
    }
    #[cfg(all(windows, feature = "native-window"))]
    {
        if crate::native_window::提示(窗号, 标题, 内容) {
            return Ok(Val::Bool(true));
        }
        Err(err_with_hint(
            "运行期错误",
            "系统提示发不出去（Shell_NotifyIcon 拒绝了）",
            "确认窗口还开着；这条功能只在 Windows 上做过".into(),
        ))
    }
    #[cfg(not(windows))]
    {
        let _ = (窗号, 标题, 内容);
        Err(err_with_hint(
            "运行期错误",
            "「窗口.提示」这一版只有 Windows 能做",
            "mac 要用 UNUserNotificationCenter、Linux 要用 libnotify —— 都要额外绑定，没做".into(),
        ))
    }
}

/// 这个句柄是不是原生窗口（已关掉 / 不存在都算「不是」）。
fn 是原生(句柄: i128) -> bool {
    let mut 表 = 表().lock().unwrap();
    取记录(句柄, &mut 表).map(|r| r.原生).unwrap_or(false)
}

/// 省略句柄的 `窗口.关闭()`：关掉「**自己所在的那个窗口**」。
///
/// - **wasm（页面里）**：走 ABI 3 的 `jishi_native("关闭")`，宿主收到就关窗。
///   浏览器应用模式下 shim 退化成 `window.close()`。
/// - **原生脚本里**：请求关掉本进程那个原生窗口。事件循环还没跑也能请求
///   （事件会被排住，`等` 一进循环就收到）。
fn 无参关闭() -> Result<bool, crate::JishiError> {
    #[cfg(target_arch = "wasm32")]
    {
        return Ok(crate::abi3::发("关闭", "") > 0);
    }
    #[cfg(not(target_arch = "wasm32"))]
    {
        #[cfg(feature = "native-window")]
        {
            // 脚本里省略句柄 = 关**主窗口**（第一个还开着的）。页面里那条路
            // 走的是 ABI，宿主按 IPC 来源认定「自己」，不经过这里。
            return Ok(crate::native_window::请求关闭(0, false));
        }
        #[cfg(not(feature = "native-window"))]
        {
            return Err(err_with_hint(
                "运行期错误",
                "这个构建没有原生窗口能力：`窗口.关闭()` 省略句柄只在原生窗口或页面里有效",
                "写全参数：窗口.关闭(句柄)".into(),
            ));
        }
    }
}

/// `窗口.设标题(新标题)`：改窗口标题。
///
/// - **wasm（页面里）**：走 ABI 3。原生窗口改真标题；浏览器应用模式下 shim
///   改 `document.title`（`--app` 窗口的标题栏显示的就是它）—— 同一句代码
///   在两代外壳下都生效，这正是 ABI 3 想要的效果。
/// - **原生脚本里**：直接改本进程那个窗口。
fn 设标题(新: &str, 句柄: Option<i128>) -> Result<bool, crate::JishiError> {
    #[cfg(target_arch = "wasm32")]
    {
        // 页面里没有「句柄」这个概念（你就在其中一个窗口里），走 ABI 3，
        // 宿主按「消息从哪个 WebView 来」决定改谁的标题。
        if 句柄.is_some() {
            return Err(err_with_hint(
                "运行期错误",
                "页面里没有窗口句柄（你就在其中一个窗口里）",
                "页面里写 窗口.设标题(\"新标题\")，不要传句柄".into(),
            ));
        }
        return Ok(crate::abi3::发("标题", 新) > 0);
    }
    #[cfg(not(target_arch = "wasm32"))]
    {
        #[cfg(feature = "native-window")]
        {
            let 窗号 = 原生窗号(句柄, "改标题")?;
            if crate::native_window::设标题(窗号, 新) {
                return Ok(true);
            }
            return Err(err_with_hint(
                "运行期错误",
                "现在没有原生窗口可以改标题",
                "先 窗口.打开({原生: 真}) 再改；不想用原生窗口的话，页面里改 document.title 就行"
                    .into(),
            ));
        }
        #[cfg(not(feature = "native-window"))]
        {
            return Err(err_with_hint(
                "运行期错误",
                "这个构建没有原生窗口能力",
                "用完整发行版，或者在页面里改 document.title".into(),
            ));
        }
    }
}

/// M218 ②：宿主主动叫页面（`窗口.调用页面(句柄, 事件名, 载荷, 回调?)`）。
///
/// M373：页面没就绪时排队（页面加载完 / `宿主事件就绪` 后补发）；送达走
/// `evaluate_script_with_callback` 拿回执 —— 给了 `回调` 就交 `{"成功":真}` /
/// `{"成功":假,"原因":…}`（异步、一个文本参数，与 `评估JS` 同形）。
///
/// 只有**原生窗口**能叫：应用模式（浏览器 `--app=`）是另一个进程里的浏览器，
/// 宿主这边没有句柄能往里执行脚本。
fn 调用页面(
    句柄: i128,
    事件名: &str,
    载荷: &str,
    回调: Option<Val>,
) -> Result<Val, crate::JishiError> {
    #[cfg(target_arch = "wasm32")]
    {
        let _ = (句柄, 事件名, 载荷, 回调);
        return Err(err_with_hint(
            "运行期错误",
            "页面里叫不了自己（你就跑在这个页面里）",
            "要「页面叫页面」直接调函数就行；`窗口.调用页面` 是给宿主用的".into(),
        ));
    }
    #[cfg(not(target_arch = "wasm32"))]
    {
        #[cfg(feature = "native-window")]
        {
            let 窗号 = 原生窗号(Some(句柄), "叫页面")?;
            if crate::native_window::调用页面(窗号, 事件名, 载荷, 回调) {
                return Ok(Val::Bool(true));
            }
            // 窗口已经不在 / 正在关闭 / 页面明确没登记「调用」处理函数（wasm 页）：
            // 返回假（不再「真」却没人接）。
            Ok(Val::Bool(false))
        }
        #[cfg(not(feature = "native-window"))]
        {
            let _ = (句柄, 事件名, 载荷, 回调);
            Err(err_with_hint(
                "运行期错误",
                "这个构建没有原生窗口（`原生窗口` 特性没开），叫不了页面",
                "发行版自带这个特性；自己编的话加 `--features native-window`".into(),
            ))
        }
    }
}

/// M339（D20）：`窗口.评估JS(句柄, 脚本, 回调?)` 的宿主转发。
///
/// 结果**异步**交回调（WebView 的 evaluate_script 在三平台都异步；真同步返回要
/// 给事件循环开嵌套消息泵，会重入 —— 取舍见 `native_window::评估JS` 的注释）。
fn 评估JS(
    句柄: i128,
    脚本: &str,
    回调: Option<Val>,
) -> Result<bool, crate::JishiError> {
    #[cfg(target_arch = "wasm32")]
    {
        let _ = (句柄, 脚本, 回调);
        Err(err_with_hint(
            "运行期错误",
            "页面里叫不了自己（你就跑在这个页面里）",
            "要「页面叫页面」直接调函数 / 用 `浏览器.运行`；`窗口.评估JS` 是给宿主用的".into(),
        ))
    }
    #[cfg(not(target_arch = "wasm32"))]
    {
        #[cfg(feature = "native-window")]
        {
            let 窗号 = 原生窗号(Some(句柄), "评估JS")?;
            crate::native_window::评估JS(窗号, 脚本, 回调).map_err(|e| {
                err_with_hint(
                    "运行期错误",
                    e,
                    "先确认窗口还开着（窗口.在运行(句柄)）；脚本会以页面的全局环境执行".into(),
                )
            })
        }
        #[cfg(not(feature = "native-window"))]
        {
            let _ = (句柄, 脚本, 回调);
            Err(err_with_hint(
                "运行期错误",
                "这个构建没有原生窗口（`原生窗口` 特性没开），评估不了页面 JS",
                "发行版自带这个特性；自己编的话加 `--features native-window`".into(),
            ))
        }
    }
}
