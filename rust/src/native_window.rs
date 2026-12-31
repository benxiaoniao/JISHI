//! M174：**原生窗口**（wry + 系统 WebView）—— `窗口.打开({原生: 真})` 走这里。
//!
//! ## 它和应用模式（M173）的关系：只换外壳
//!
//! ```text
//!   页面（html 构件） + wasm 引擎（`浏览器` 模块的事件模型）
//!          ↑ 一行不改
//!   外壳 v1：浏览器 `--app=`（M173）  →  外壳 v2：wry 原生窗口（M174，本文件）
//! ```
//!
//! 两代**共用同一个「只监听 127.0.0.1 的小服务」**（在 `stdlib/window.rs` 里），
//! 页面拿到的 URL 一模一样。差别只有外面那层：v2 的窗口标题、关闭行为都由
//! 我们说了算，而且能把页面里的命令（ABI 3）落到真窗口上。
//!
//! ## 四条硬约束（都实测过）
//!
//! 1. **一个进程只能有一个 `EventLoop`**（Windows 上建第二个会直接 panic）——
//!    但**一个 `EventLoop` 可以建多个窗口**（tao 自带的 `multiwindow` 例子就是
//!    这么干的）。所以 M174 先只做单窗口，**M178 起是「单循环 + 多窗口」**：
//!    窗口用 `u64` 编号，事件里带着号走（见下）。
//! 2. **`EventLoop` 必须在同一线程创建并 `run`**：本项目的解释器是单线程的，
//!    正好满足；这也意味着**不能**把窗口丢给子线程。
//! 3. ⚠️ **`ControlFlow::WaitUntil` 在 tao/Windows 上不按期唤醒**（实测：设了
//!    1.8 秒，程序一直不醒，靠 `timeout` 才杀掉；换 `Wait` / `Poll` 都正常）。
//!    所以这里**只用 `Wait`** —— 事件驱动、不烧 CPU、也不需要定时器。
//! 4. **窗口要用 `Rc<Window>` 放**：`tao::window::Window` 是个值类型，
//!    move 一下地址就变 ⇒ 裸指针会悬空。IPC 处理器要求 `Fn + 'static`，
//!    捕获不了 `&Window`；`Rc` 既稳定又能 clone 进闭包。（第一版用了裸指针，
//!    在「打开后、等之前就设标题」这条路上会踩空。）
//!
//! ## 为什么用 `run_return` 而不是 `run`
//!
//! `run` 的返回类型是 `!`（内部 `process::exit`）。那样 `窗口.等(窗)` 之后的
//! 清理代码就永远不跑了 —— 而用户的脚本通常还有事要做。`run_return` 会正常返回。
//!
//! ## M178：多窗口是怎么做的（三件事）
//!
//! ### 一、窗口按 `u64` 编号，每份状态各自一份
//!
//! M174 是 `static 全: Option<全局>`（进程里就一份）。现在拆成三张按号索引的表：
//!
//! | 表 | 装什么 | 为什么分开 |
//! |---|---|---|
//! | `窗们` | `Rc<Window>` + 活着 | 关窗口 = 从表里删掉（官方 `multiwindow` 例子就这么做） |
//! | `网们` | `wry::WebView` | **必须能单独 drop**：它握着 WebView2 的控制器，比窗口活得久会崩 |
//! | `待发们` / `就绪们` | 没就绪的宿主事件 / 已就绪的窗口号 | 「页面登记好没」是**每个页面**各自的事 |
//!
//! 事件循环只有一份（tao 的硬约束），所以它单独放 `循环槽`，`等` 的时候**借出来**
//! 跑 —— 借出来而不是拿着借用跑，是因为建窗口 / 建 WebView 中间可能同步回调
//! 进来，那时 `RefCell` 再被借一次就是 panic（M175 在 `全` 上踩过同款）。
//!
//! ### 二、页面 → 宿主不需要「自报窗口号」
//!
//! 路线图原本写的是「宿主往页面注入 `window.__jishiWinId`，shim 回传时带上，
//! ABI 3 → 4」。**实现时发现不用**：`with_ipc_handler` 本来就是**每个窗口一个**
//! 闭包，宿主当场就知道这条消息来自哪个 WebView —— 让页面自报一遍，等于把
//! 已知信息绕一圈，还多出「页面没报 / 报错了」两种失败模式。
//!
//! 所以 **ABI 仍是 3**，shim 与 wasm 一行没改。需要窗口号的地方（菜单 / 托盘 /
//! 单实例）都是**宿主侧**的来源，在那里带号就行。
//!
//! ### 三、`等` 等的是**所有**窗口（这是唯一一个不完美的地方）
//!
//! 一个进程只有一个事件循环，跑起来之后所有窗口一起活着。所以「等某个窗口关掉
//! 就返回」**做不到** —— 返回了循环就停，其它窗口会假死（画面还在、点了没反应），
//! 那比报错更糟。定成：
//!
//! ```text
//! 窗口.等(句柄)   →  跑到**最后一个**窗口关闭才返回（不管传的是哪个句柄）
//! 窗口.等()       →  同上
//! ```
//!
//! ⚠️ 用户得知道这一点，否则会写出「关了 A 之后后面的代码为什么不跑」的 bug
//! —— 文档（语言规格 / README / AI 卡）都写明了。


use std::cell::RefCell;
use std::collections::HashMap;
use std::rc::Rc;
use std::sync::atomic::{AtomicUsize, Ordering};
use std::sync::{Mutex, OnceLock};

use tao::{
    dpi::LogicalSize,
    event::{Event, WindowEvent},
    event_loop::{ControlFlow, EventLoop, EventLoopBuilder, EventLoopProxy},
    platform::run_return::EventLoopExtRunReturn,
    window::{Window, WindowBuilder},
};
use wry::WebViewBuilder;

/// 事件循环的自定义事件。
///
/// 「关窗口」与「要转给页面的宿主事件」两类：IPC / 菜单 / 托盘 / 拖放的回调
/// **都不在事件循环的闭包里**（它们由各自的库在别的线程或别的回调里触发），
/// 拿不到 `control_flow`，也摸不到 thread_local。所以只能发个事件，
/// 让循环自己回到主线程上来处理。
pub enum 事件 {
    /// 关掉某个窗口。`0` = 「主窗口」（托盘 / 单实例那种**进程级**来源用它，
    /// 派发时再解析成当前的主窗口 —— 它们触发时未必知道该找哪个窗口）。
    ///
    /// M221：第二个字段 = **强制关**（跳过「询问关闭」）。页面在「关闭前」的
    /// 处理函数里调 `窗口.关闭()` 时必须是强制的 —— 否则「派发 → 页面请求关
    /// → 再派发」原地打转。「关到托盘」照旧生效（那也是「关」的一种结局）。
    关窗(u64, bool),
    /// 宿主事件要转给页面：`(窗口号, 事件名, 参数)`。`0` = 主窗口。
    页面(u64, String, String),
    /// 后台线程要往页面里注入一段 JS（M200：安装进度）。
    ///
    /// 🔴 **不能让后台线程直接调 `执行脚本`**：WebView2 的 `ExecuteScript`
    /// 只能在主线程调（wry 内部会断言）。安装是后台线程跑的，进度要回页面，
    /// 所以走这里：发个事件，循环回到主线程再执行。
    脚本(u64, String),
    /// 常驻循环的「一拍」（M221）：`窗口.常驻(每拍, 间隔)` 会另起一个线程
    /// 定时发它，循环回到主线程调用户函数 —— 典型用途是 `服务.处理一轮()`。
    ///
    /// ⚠️ 为什么不用 `ControlFlow::WaitUntil`：tao 在 Windows 上**不唤醒**
    /// （M218 实测），定时器形同虚设。只能用 `Wait` + 外部事件敲门。
    拍,
    /// **M229**：页面发上来的消息（`窗口.送宿主(文本)`）—— 载荷是**原样的文本**，
    /// 宿主侧不再猜它是不是 JSON（页面想传什么都行）。
    页面消息(u64, String),
    /// M339（D17）：**页面里的 `窗口.关闭()`** —— 「同意关闭」：跳过「询问关闭」，
    /// 「关闭到托盘」仍然生效（与点 × 的闸门同一口径，只是不再回头问页面）。
    页面关窗(u64),
    /// M339（D17）：页面里的 `窗口.拖动()`（自绘标题栏在 mousedown 里调）
    /// → 回主线程 `drag_window()`。
    拖动(u64),
    /// M339（D20）：`窗口.评估JS` 的结果回执：`(窗口号, 请求号, 结果 JSON 文本)`。
    评估结果(u64, u64, String),
    /// **M373**：页面开始导航（wry `PageLoadEvent::Started`）—— 清掉这个窗口
    /// 的「页面已加载 / 已登记事件 / 就绪」标记（刷新 / 换页后新文档要重新登记）。
    页面开始(u64),
    /// **M373**：页面加载完成（wry `PageLoadEvent::Finished`）。
    ///
    /// 纯 JS 页面不发 wasm shim 的「宿主事件就绪」—— 这个信号是它的就绪口：
    /// 到了就把压着的 `调用` 补发出去（见 `补发积压`）。
    页面加载完(u64),
    /// **M373**：`窗口.调用页面(句柄, 函数名, 载荷, 回调?)` 的派发请求：
    /// `(窗口号, 函数名, 信封 JSON 文本, 回调号)`。
    ///
    /// 以前走 `事件::页面(号, "调用", 文)`，只发不等结果；磐石报过「页面还没
    /// 加载完 / 自建 HTTP 服务托的页面还没起来时，调用返回真但页面从没收到」。
    /// 现在单独一类：页面没就绪就排队；送达走 `evaluate_script_with_callback`
    /// 拿回执（`{"成功":真}` / `{"成功":假,"原因":…}`），回执再调宿主回调。
    调用(u64, String, String, Option<u64>),
    /// **M373**：`调用页面` 的送达回执：`(窗口号, 回调号, 函数名, 结果 JSON 文本)`。
    调用结果(u64, Option<u64>, String, String),
}

/// **M373**：压在一个窗口上的待发事件（页面就绪前排队的东西）。
///
/// `普通` 是菜单 / 拖放 / 托盘 / 再次启动 / 关闭这类「页面先登记才有」的事件；
/// `调用` 是宿主点名叫页面、带可选回执回调的那类（回执号指向 `调用回调` 表）。
#[derive(Clone)]
enum 待发项 {
    普通(String, String),
    调用 {
        函数名: String,
        信封: String,
        回调号: Option<u64>,
    },
}

/// 窗口里装什么：一个网址，还是一段**直接喂进去的 HTML**。
///
/// 🔴 为什么要有第二种（M200 实测）：安装向导的页面是内嵌在 exe 里的一段 HTML。
///    用 `file://` 临时文件时，「从页面发 IPC」会让 wry 在
///    `Request::builder().uri(WebView2 给的 Source).unwrap()` 上**直接 panic**
///    （`http::Error(InvalidUri(InvalidFormat))`）—— 也就是说**按钮一点就崩**，
///    而窗口看起来完全正常。走 `NavigateToString`（`with_html`）时页面地址是
///    `about:blank`，那个 Source 解析得动。
///
///    附带的好处：不写临时文件 —— 「杀软拦临时目录」「临时目录只读」
///    这两个失败模式也一起没了。
pub enum 页面来源 {
    网址(String),
    网页(String),
}

/// 一个窗口的状态。**关窗口 = 从 `窗们` 里删掉** —— tao 官方的 `multiwindow`
/// 例子就是这么做的（`windows.remove(&id)`），那一步的 `Drop` 才真正销毁 HWND。
struct 窗件 {
    窗口: Rc<Window>,
    /// M221：点 × 时先派发「关闭前」给页面，页面自己决定关不关。
    /// 存**每窗口一份** —— 「退出前确认」是某个窗口的功能，不是全局的。
    询问关闭: bool,
}

/// 事件循环 + 「跑过没」。**一个进程一份**（tao 的硬约束：一个线程只能建一个）。
///
/// `循环` 是 `Option`：`等` 要把它**借出来**才能 `run_return`（要 `&mut`），
/// 借出去期间这里是 `None`。
///
/// M338（D21）：**Windows 上跑完放回去、可再进** —— tao 的 `run_return` 末尾会
/// `reset_runner()`（状态回 `Uninitialized`），同一 EventLoop 能再次 `run_return`；
/// 「等/常驻返回后再开窗口」由此可行。macOS/Linux 的 tao 后端不保证可重入，
/// 仍保持「一个进程只跑一次」并在 `借循环` 里给人话。
struct 循环件 {
    循环: Option<EventLoop<事件>>,
    跑过: bool,
    运行中: bool,
}

/// M175：菜单栏 / 右键菜单 / 托盘必须**一直活着** —— 它们 drop 了，原生资源就没了。
///
/// 它们都不是 `Send`（原生菜单句柄、托盘图标都得在主线程用），所以只能放
/// thread_local；跨线程的那一半（菜单 id → 动作名）见 `动作表`。
///
/// M178：菜单栏 / 右键菜单改成**每窗口一份**；托盘仍然是**一个进程一个** ——
/// 系统托盘本来就没有「每个窗口一个图标」这个概念。
#[derive(Default)]
struct 桌面件 {
    /// M338（D27）：**必须 `Box` 存**！`muda::Menu::init_for_hwnd` 会把 `&self` 的
    /// 裸指针塞进窗口子类数据（`dwrefdata`）；直接放 HashMap 的话，`insert` 一搬家
    /// 这个指针就悬空了 —— 之后窗口收到 `WM_NCACTIVATE` / `WM_NCPAINT` / `WM_COMMAND`
    /// 时 muda 去解引用旧地址，偶发崩进程（exit 127，D27 实测 3~4/100）。
    /// `Box` 让 Menu 的地址在 HashMap 里搬来搬去也稳定。
    菜单栏: HashMap<u64, Box<muda::Menu>>,
    右键: HashMap<u64, Box<muda::Menu>>,
    托盘: Option<tray_icon::TrayIcon>,
}

thread_local! {
    static 循环槽: RefCell<Option<循环件>> = RefCell::new(None);
    /// **M229**：宿主侧 `窗口.当("页面消息", 函数)` 登记的回调。
    ///
    /// 为什么不塞进 `等()` 的参数里：那个签名已经带了「按拍」两个字段，再加一个
    /// 就要动 `packstub`（安装向导）—— 它没有 VM，`Val` 对它是个多余的类型。
    /// 而页面消息**只有带 VM 的主路径才用得上**，用线程局部正好。
    static 页面消息回调: RefCell<Option<crate::Val>> = const { RefCell::new(None) };
    /// 开着的窗口。关掉就从这里删 —— `Rc` 的最后一个引用没了，窗口才真的销毁。
    static 窗们: RefCell<HashMap<u64, 窗件>> = RefCell::new(HashMap::new());
    /// WebView **必须能单独 drop**（它握着 WebView2 的控制器，比窗口活得久会在
    /// 退出时崩），而且 `等` 跑循环期间回调要能摸到它 —— 所以它既不塞进 `窗件`，
    /// 也不塞进事件循环。
    static 网们: RefCell<HashMap<u64, wry::WebView>> = RefCell::new(HashMap::new());
    /// 哪些窗口的页面已经 `窗口.当` 登记过处理函数了（**每个页面各自的事**）。
    static 就绪们: RefCell<std::collections::HashSet<u64>> =
        RefCell::new(std::collections::HashSet::new());
    /// 页面还没就绪时，事件按窗口排队。键 `0` = 「还不知道是哪个窗口」的
    /// （`单实例` 在开窗之前就到了），派发时按主窗口解析。
    ///
    /// M373：值改成 `待发项`（普通事件 / `调用` 带回调号两类）。
    static 待发们: RefCell<HashMap<u64, Vec<待发项>>> = RefCell::new(HashMap::new());
    /// **M373**：哪些窗口的页面文档已经加载完（wry `PageLoadEvent::Finished`）。
    ///
    /// 与 `就绪们` 的区别：`就绪们` 是页面主动登记处理函数（wasm shim 第一次
    /// `窗口.当` 或纯 JS 页自发 `{"op":"宿主事件就绪"}`）；这里只是「文档到了」。
    /// 纯 JS 页面（Monaco 那种，不会发登记）靠它就能收 `调用`（M276 的承诺）。
    static 页面已加载: RefCell<std::collections::HashSet<u64>> =
        RefCell::new(std::collections::HashSet::new());
    static 桌面: RefCell<桌面件> = RefCell::new(桌面件::default());
    /// M221：`窗口.关闭到托盘(开)` —— **进程级**开关（「关掉 = 收到托盘」是
    /// 整个程序的行为，不是某个窗口的）。点 × / 脚本关窗都先看它。
    static 关到托盘: std::cell::Cell<bool> = const { std::cell::Cell::new(false) };
    /// M221：「正在询问关闭」的窗口。页面在「关闭前」处理函数里调 `窗口.关闭()`
    /// 时必须**直接关**，否则「派发 → 页面再请求关 → 再派发」原地打转。
    static 询问中: RefCell<std::collections::HashSet<u64>> =
        RefCell::new(std::collections::HashSet::new());
    /// M338（D27）：窗口关了、但 HWND 还没真销毁时的菜单先放这儿（见 `摘菜单`）。
    /// tao 的 `Window::drop` 只 **PostMessage** 一条销毁消息，HWND 要等消息循环再转
    /// 才真销毁；菜单如果当场 drop，muda 会 `SetMenu/DrawMenuBar` 一个正在关的窗口。
    static 退休菜单: RefCell<Vec<Box<muda::Menu>>> = RefCell::new(Vec::new());
    /// M339（D16）：**宿主侧** `窗口.当(事件名, 函数)` 登记的回调。
    ///
    /// 与 `页面消息回调` 分开存：那个是「页面 → 宿主」的自有口，这里是**原生事件**
    /// （菜单/拖放/托盘/通知点击/再次启动/关闭前/调用）也在宿主侧直接能接。
    /// 回调在主线程事件循环里调，收**一个文本载荷**（与页面 `窗口.当` 同形）。
    static 宿主事件: RefCell<HashMap<String, crate::Val>> = RefCell::new(HashMap::new());
    /// M339（D20）：**wasm shim 报上来的已登记事件名**（每窗口一份）。
    ///
    /// `窗口.调用页面` 靠它判「页面到底有没有登记『调用』处理函数」：
    /// 页面报过登记但没「调用」⇒ 直接返回 `假`（不再静默成功）；纯 JS 页面
    /// 不发登记（它没有 `窗口.当`）⇒ 没有这一项 ⇒ 照旧认为「可能能接」。
    static 已登记事件: RefCell<HashMap<u64, std::collections::HashSet<String>>> =
        RefCell::new(HashMap::new());
    /// M339（D20）：`窗口.评估JS` 的回调按请求号存（结果回执在主线程事件循环里取）。
    static 评估回调: RefCell<HashMap<u64, crate::Val>> = RefCell::new(HashMap::new());
    /// **M373**：`窗口.调用页面(..., 回调)` 登记的回调：`回调号 -> (窗口号, 函数值)`。
    ///
    /// 存窗口号是为了 `关掉` 时把这个窗口还没回来的回调一起清掉（不然表里会留
    /// 着再也响不了的函数值）。
    static 调用回调: RefCell<HashMap<u64, (u64, crate::Val)>> = RefCell::new(HashMap::new());
}

/// **M373**：`评估JS` 与 `调用页面` 共用的请求号（只增不减，进程内唯一）。
fn 下一个请求号() -> u64 {
    static 序: std::sync::atomic::AtomicU64 = std::sync::atomic::AtomicU64::new(1);
    序.fetch_add(1, Ordering::Relaxed)
}

/// M339（D17）：**已请求关闭、但事件循环还没处理到的窗口号**。
///
/// 为什么放跨线程的 static：`请求关闭` 可能从后台线程调（安装器「装完关窗」），
/// 而 `在运行` 在主线程读 —— 用 thread_local 会「后台看不到、主线程读不到」。
/// `在运行` 见到它立刻给 `假`（磐石 P3：`窗口.关闭` 后 0.3s 内仍为真）。
fn 关窗中集() -> &'static Mutex<std::collections::HashSet<u64>> {
    static 集: OnceLock<Mutex<std::collections::HashSet<u64>>> = OnceLock::new();
    集.get_or_init(|| Mutex::new(std::collections::HashSet::new()))
}

/// 菜单项 id → `(窗口号, 动作名)`。
///
/// 🔴 **必须是跨线程的 static**：`muda` 的菜单事件在它自己的线程里回调，
/// 那里摸不到 thread_local（tray-icon 同理）。id 由我们生成（`jishi0`、`jishi1`…），
/// 不用「动作名当 id」——那样同一个动作在两个菜单里出现就会撞。
///
/// M178 加窗口号的原因：**菜单是每窗口一套的**，点了必须只送到那个窗口的页面。
/// 少了这一维就是「点 A 的菜单，B 的标题变了」—— 那种 bug 看起来像随机。
fn 动作表() -> &'static Mutex<HashMap<String, (u64, String)>> {
    static 表: OnceLock<Mutex<HashMap<String, (u64, String)>>> = OnceLock::new();
    表.get_or_init(|| Mutex::new(HashMap::new()))
}

/// 事件循环的代理，**存成 static 而不是闭包里捕获**。
///
/// 🔴 踩过的坑（M175）：`窗口.单实例` 的正常用法是在 `窗口.打开` **之前**调用 ——
/// 那一刻还没有事件循环，闭包里捕获到的 `代理` 就是 `None`，而且**永远**是 None。
/// 于是「第二个实例来了」这条事件只能进排队，可那时页面早就就绪了，没人来冲刷它
/// ⇒ 表现成「第二个实例确实退出了，但第一个窗口毫无反应」。
fn 代理槽() -> &'static Mutex<Option<EventLoopProxy<事件>>> {
    static 槽: OnceLock<Mutex<Option<EventLoopProxy<事件>>>> = OnceLock::new();
    槽.get_or_init(|| Mutex::new(None))
}

fn 取代理() -> Result<EventLoopProxy<事件>, String> {
    代理槽()
        .lock()
        .unwrap()
        .clone()
        .ok_or_else(|| "还没有事件循环（先 窗口.打开）".to_string())
}

fn 登记动作(窗号: u64, 动作: &str) -> String {
    static 序: AtomicUsize = AtomicUsize::new(0);
    let id = format!("jishi{}", 序.fetch_add(1, Ordering::Relaxed));
    动作表()
        .lock()
        .unwrap()
        .insert(id.clone(), (窗号, 动作.to_string()));
    id
}

/// 新窗口的号。**从 1 开始、只增不减**。
///
/// 为什么不复用关掉的号：复用了「旧句柄」和「新窗口」就撞在一起 ——
/// 用户拿一个已经关掉的句柄去操作，会静默打到另一个窗口上。那种 bug
/// 比「句柄失效」难查得多。
fn 下一个号() -> u64 {
    static 序: std::sync::atomic::AtomicU64 = std::sync::atomic::AtomicU64::new(1);
    序.fetch_add(1, Ordering::Relaxed)
}

/// 主窗口 = 还活着的、号最小的那个（= 最先开的）。
///
/// 托盘点击 / 单实例 / 文件对话框这些**进程级**的东西都归它 —— 系统里这些
/// 本来就没有「每窗口一份」的概念。
fn 主窗号() -> u64 {
    窗们.with(|c| c.borrow().keys().copied().min().unwrap_or(0))
}

/// `0` 解析成主窗口；其它号原样返回。
fn 解析号(窗号: u64) -> u64 {
    if 窗号 == 0 {
        主窗号()
    } else {
        窗号
    }
}

/// 这个构建里有没有原生窗口能力（`--no-default-features` 时整个模块不存在）。
pub const 可用: bool = true;

/// 还有开着的原生窗口吗（不看具体哪一个）。
pub fn 有窗口() -> bool {
    窗们.with(|c| !c.borrow().is_empty())
}

/// 这个号的原生窗口还开着吗。
///
/// M339（D17）：**已经请求关闭**（事件循环还没处理到那条关窗事件）的窗口立刻
/// 回答 `假` —— 磐石报过「`窗口.关闭(句柄)` 之后 0.3 秒 `在运行` 还是真」。
/// 如果关窗事件最后被「关闭到托盘」拦下（只是藏起来），处理完会把标记清掉，
/// `在运行` 又回到 `真`（窗口确实还在）。
pub fn 在运行(窗号: u64) -> bool {
    if 关窗中集().lock().map(|g| g.contains(&窗号)).unwrap_or(false) {
        return false;
    }
    窗们.with(|c| c.borrow().contains_key(&窗号))
}

/// 借事件循环出来建窗口。
///
/// 为什么「借出来」而不是「拿着借用建」：建窗口 / 建 WebView 会走系统的窗口与
/// WebView2 / WKWebView 构造，中间**可能同步回调进来**。那时如果 `循环槽` 的
/// `RefCell` 正被借用，就是一个 `already borrowed` panic —— M175 在 `全` 上踩过
/// 同款（表现是「菜单点了没反应」）。借出来办事、办完放回，最坏情况只是
/// 「同时有两个开窗请求，第二个拿到一句报错」。
fn 借循环() -> Result<EventLoop<事件>, String> {
    循环槽.with(|c| {
        let mut 槽 = c.borrow_mut();
        if 槽.is_none() {
            // ⚠️ 必须带自定义事件类型：IPC 里要发 `事件::关窗`。
            //    tao 0.34 的 `build()` 不返回 `Result`（建不出来它会自己 panic）——
            //    它 panic 的唯一原因是「本线程已经有事件循环了」，这里保证只建一次。
            //
            // M338（D29）：Windows 上装消息钩子，吃掉「单按 Alt 的松键」——
            // 它是发给有焦点的 WebView2 子窗口的，只套顶层窗口子类拦不到。
            let 循环: EventLoop<事件> = {
                #[cfg(target_os = "windows")]
                {
                    use tao::platform::windows::EventLoopBuilderExtWindows;
                    let mut 建: EventLoopBuilder<事件> = EventLoopBuilder::with_user_event();
                    建.with_msg_hook(|msg| unsafe { 单按alt::消息要吃掉(msg) });
                    建.build()
                }
                #[cfg(not(target_os = "windows"))]
                {
                    EventLoopBuilder::with_user_event().build()
                }
            };
            let 代理 = 循环.create_proxy();
            *代理槽().lock().unwrap() = Some(代理.clone());
            // 菜单与托盘的点击事件在**它们自己的线程**里回调 —— 只能靠 proxy 发回循环。
            // 一个事件循环只装一次（handler 是全局的，装两次只会留最后一个）。
            装菜单事件(代理.clone());
            装托盘事件(代理.clone());
            *槽 = Some(循环件 { 循环: Some(循环), 跑过: false, 运行中: false });
        }
        let 件 = 槽.as_mut().expect("上面刚保证过不是 None");
        if 件.运行中 {
            return Err(
                "事件循环正在运行：不能在事件循环回调（常驻每拍 / 页面派发 / 菜单）里再开窗口 \
                 —— 等它返回后再开（Windows 上事件循环可重入，M338）；运行中要弹原生窗口 \
                 用页面内浮层或系统对话框（窗口.选文件 / 存文件）"
                    .to_string(),
            );
        }
        if 件.跑过 {
            return Err(
                "窗口已经全关过了（这个平台上事件循环一个进程只跑一次；Windows 可重入）—— \
                 这一次运行里不能再开窗口"
                    .to_string(),
            );
        }
        件.循环
            .take()
            .ok_or_else(|| "事件循环正忙（上一次开窗还没收尾）".to_string())
    })
}

fn 还循环(循环: EventLoop<事件>) {
    循环槽.with(|c| {
        if let Some(件) = c.borrow_mut().as_mut() {
            件.循环 = Some(循环);
        }
    });
}

/// 建一个原生窗口并把它指向 `网址`（那个地址由调用方起的小服务提供）。
///
/// 返回**窗口号**（≥1，只增不减）：脚本侧拿它当「句柄」对外的身份，
/// 事件与菜单都按它路由。
///
/// ⚠️ 返回时窗口还没开始收事件 —— 要等 `等()` 跑事件循环。这跟应用模式
/// （浏览器进程一起来就响应）不同，但**用户代码的写法一样**：
/// `打开` → 干活 → `等`，中间那段通常只有毫秒级。
pub fn 打开(标题: &str, 宽: f64, 高: f64, 网址: &str) -> Result<u64, String> {
    打开页(标题, 宽, 高, 页面来源::网址(网址.to_string()), true, false, 外观::default())
}

/// 同上，但页面内容**直接给**（`with_html`，不落盘、不用网址）。
///
/// 📌 页面的 `document.URL` 会是 `about:blank` —— 页面里要读「自己是谁」的地方
/// 不能依赖 URL（安装向导不依赖）。
pub fn 打开HTML(标题: &str, 宽: f64, 高: f64, 网页: &str) -> Result<u64, String> {
    打开页(标题, 宽, 高, 页面来源::网页(网页.to_string()), true, false, 外观::default())
}

/// 窗口外观（M223）。字段少，用普通结构体传 —— 10 个位置参数已经数不清了。
#[derive(Clone, Copy)]
pub struct 外观 {
    /// `无边框 = 真`：去掉系统标题栏（产品要自己的外观就靠它）。
    pub 无边框: bool,
    pub 可调整: bool,
    /// 最小尺寸（逻辑像素）。0 = 不限。
    pub 最小宽: f64,
    pub 最小高: f64,
    /// M339（D17）：`窗口.打开({"x":…, "y":…})` 的初始位置（逻辑像素）。
    /// `None` = 不指定（由系统决定，与老行为一致）。
    pub 位置: Option<(f64, f64)>,
}

impl Default for 外观 {
    fn default() -> Self {
        外观 { 无边框: false, 可调整: true, 最小宽: 0.0, 最小高: 0.0, 位置: None }
    }
}

/// M221：带「隐藏启动 / 询问关闭」的打开（托盘常驻型程序的起手式）。
pub fn 打开带选项(
    标题: &str,
    宽: f64,
    高: f64,
    网址: &str,
    显示: bool,
    询问关闭: bool,
) -> Result<u64, String> {
    打开带外观(标题, 宽, 高, 网址, 显示, 询问关闭, 外观::default())
}

/// M223：外观也可配的打开（`无边框` / `可调整` / 最小尺寸）。
pub fn 打开带外观(
    标题: &str,
    宽: f64,
    高: f64,
    网址: &str,
    显示: bool,
    询问关闭: bool,
    看: 外观,
) -> Result<u64, String> {
    打开页(
        标题,
        宽,
        高,
        页面来源::网址(网址.to_string()),
        显示,
        询问关闭,
        看,
    )
}

fn 打开页(
    标题: &str,
    宽: f64,
    高: f64,
    页面: 页面来源,
    显示: bool,
    询问关闭: bool,
    看: 外观,
) -> Result<u64, String> {
    let 窗号 = 下一个号();
    let 循环 = 借循环()?;
    let r = 建窗口(窗号, &循环, 标题, 宽, 高, &页面, 显示, 询问关闭, 看);
    // ⚠️ 建失败时循环还在，必须放回去 —— 否则后面再 打开 会拿到「正在忙」。
    还循环(循环);
    r.map(|_| 窗号)
}

// ---------------------------------------------------------------------------
// M338（D29）：拦「单按 Alt」的松键，别让窗口进系统菜单模态循环
// ---------------------------------------------------------------------------

/// 为什么要有它（桌面营造 D29 实测）：
/// 焦点在窗口里时单按一下 Alt 再松开，DefWindowProc 会收到 `WM_SYSKEYUP(VK_MENU)`
/// 并进入「系统菜单」模态循环 —— 之后宿主↔页面的事件被挂住 / 重复投递，看起来像
/// 应用卡死（表现间歇：跟页面前面有过事件有关，纯窗口+空页不触发）。
///
/// 做法：窗户过程**再套一层子类**（`SetWindowSubclass`），把「孤零零的 Alt 松键」吃掉：
/// 只拦 `WM_SYSKEYUP` + `wParam == VK_MENU` + `lParam` 的 context 位为 0（说明中间
/// 没按别的键）—— 直接返回 0、不交给 DefSubclassProc（也就到不了 DefWindowProc）。
/// 带修饰键的组合（`Alt+F4` / `Alt+Tab` / 菜单助记符 `Alt+F`）的按键消息不受影响。
#[cfg(target_os = "windows")]
mod 单按alt {
    type 子类过程 =
        unsafe extern "system" fn(isize, u32, usize, isize, usize, usize) -> isize;

    #[link(name = "comctl32")]
    extern "system" {
        fn SetWindowSubclass(
            hwnd: isize,
            pfn: Option<子类过程>,
            uidsubclass: usize,
            dwrefdata: usize,
        ) -> i32;
        fn RemoveWindowSubclass(hwnd: isize, pfn: Option<子类过程>, uidsubclass: usize) -> i32;
        fn DefSubclassProc(hwnd: isize, msg: u32, wparam: usize, lparam: isize) -> isize;
    }

    /// 这个子类 id（避免和 tao / 其它库的子类撞）。
    const 子类号: usize = 0x4A53_4838; // 'JSH8'
    const WM_SYSKEYUP: u32 = 0x0105;
    const VK_MENU: usize = 0x12;

    /// 纯判断（可单测）：是不是「单按 Alt 后的松键」？
    ///
    /// `WM_SYSKEYUP` 的 lParam 第 29 位（context）为 0 = 这轮 Alt 中间没夹别的键
    ///（夹了的话那个键的 up 消息 context=1；菜单助记符在各自的 WM_SYSKEYDOWN
    /// 里就处理完了）。只吃这一种，组合键照旧。
    pub(crate) fn 是单按alt松开(msg: u32, wparam: usize, lparam: isize) -> bool {
        msg == WM_SYSKEYUP && wparam == VK_MENU && ((lparam as usize) & (1 << 29)) == 0
    }

    unsafe extern "system" fn 过程(
        hwnd: isize,
        msg: u32,
        wparam: usize,
        lparam: isize,
        uidsubclass: usize,
        _dwrefdata: usize,
    ) -> isize {
        if uidsubclass == 子类号 && 是单按alt松开(msg, wparam, lparam) {
            return 0; // 吃掉：不进 DefWindowProc，也就不会进系统菜单模态循环
        }
        DefSubclassProc(hwnd, msg, wparam, lparam)
    }

    pub fn 装(hwnd: isize) {
        unsafe {
            let _ = SetWindowSubclass(hwnd, Some(过程), 子类号, 0);
        }
    }

    pub fn 卸(hwnd: isize) {
        unsafe {
            let _ = RemoveWindowSubclass(hwnd, Some(过程), 子类号);
        }
    }

    /// Win32 `MSG`（`repr(C)` 与 SDK 布局一致：64 位 `message` 后有一格对齐填充）。
    #[repr(C)]
    struct Msg {
        hwnd: isize,
        message: u32,
        wparam: usize,
        lparam: isize,
        time: u32,
        pt: [i32; 2],
        lprivate: u32,
    }

    /// tao 的**消息钩子**（`EventLoopBuilderExtWindows::with_msg_hook`）：
    /// 线程 GetMessage 拿到的每一条消息（包括 WebView2 子窗口的！）都先过这里。
    ///
    /// 为什么要它：单按 Alt 的 `WM_SYSKEYUP` 是发给**有焦点的子窗口**（WebView2 的
    /// 渲染/宿主窗口）的，只给顶层 tao 窗口套子类拦不到它；消息钩子在天还是
    /// DispatchMessage 之前，返回 `true` = 这条消息被吃掉、谁也不用看见。
    pub(crate) unsafe fn 消息要吃掉(msg: *const std::ffi::c_void) -> bool {
        if msg.is_null() {
            return false;
        }
        let m = &*(msg as *const Msg);
        是单按alt松开(m.message, m.wparam, m.lparam)
    }
}

fn 建窗口(
    窗号: u64,
    循环: &EventLoop<事件>,
    标题: &str,
    宽: f64,
    高: f64,
    页面: &页面来源,
    显示: bool,
    询问关闭: bool,
    看: 外观,
) -> Result<(), String> {
    let 代理 = 取代理()?;

    let mut 建 = WindowBuilder::new()
        .with_title(标题)
        .with_inner_size(LogicalSize::new(宽, 高))
        // M221：`隐藏启动` —— 托盘常驻程序先别闪一下窗口。
        .with_visible(显示)
        // M223：产品化外观
        .with_decorations(!看.无边框)
        .with_resizable(看.可调整);
    // M339（D17）：初始位置（`窗口.打开` 的 x/y 选项）—— 磐石 P2 报过「x/y 被忽略」。
    if let Some((x, y)) = 看.位置 {
        建 = 建.with_position(tao::dpi::LogicalPosition::new(x, y));
    }
    if 看.最小宽 > 0.0 || 看.最小高 > 0.0 {
        建 = 建.with_min_inner_size(LogicalSize::new(
            看.最小宽.max(1.0),
            看.最小高.max(1.0),
        ));
    }
    let 窗口 = Rc::new(建.build(循环).map_err(|e| format!("建窗口失败：{e}"))?);
    // M338（D29）：单按 Alt 的松键拦掉，别进系统菜单模态循环
    #[cfg(target_os = "windows")]
    {
        use tao::platform::windows::WindowExtWindows;
        单按alt::装(窗口.hwnd());
    }

    // IPC 处理器：**在主线程被调用**（WebView2 的 WebMessageReceived 就在 UI 线程），
    // 所以里面可以放心走 thread_local。
    //
    // 🔴 M178：**这个闭包是每个窗口一个**，所以「这条消息来自哪个窗口」当场就知道
    //    —— 不需要让页面自报窗口号。路线图原来打算注入 `__jishiWinId` 再让 shim
    //    回传（ABI 3 → 4），实现时发现那是把已知信息绕一圈，ABI 因此**没动**。
    //
    // 🔴 M176 演练抓到的真问题：WebView2 的**用户数据目录默认落在 exe 旁边**
    //    （`<exe>.WebView2/`）。装到 `C://Program Files\…` 时那里不可写，
    //    窗口直接起不来 —— 用户看到的是「双击没反应」。wry 的注释原话就是
    //    「useful in Windows when a bundled application can't have the webview
    //    data inside Program Files」。所以显式指到用户目录下。
    let mut 网页上下文 = wry::WebContext::new(网页数据目录());

    let 代理2 = 代理.clone();
    // ⚠️ `with_web_context` 是**关联函数**（构造函数），不是链式方法 ——
    //    `WebViewBuilder::new().with_web_context(..)` 编不过（CI 会告诉你
    //    「this is an associated function, not a method」）。
    let 构建 = WebViewBuilder::with_web_context(&mut 网页上下文)
        // M178：页面里能查到「我是几号窗口」。路由**不**靠它（IPC 闭包已经知道），
        // 主要是给页面自己写日志 / 判重时用。
        .with_initialization_script(&format!("window.__jishiWinId = {窗号};"))
        .with_ipc_handler(move |请求: wry::http::Request<String>| {
            if let Some(ev) = 处理命令(窗号, 请求.body()) {
                let _ = 代理2.send_event(ev);
            }
        })
        // M175：拖文件进窗口。wry 在三个平台都替我们接住了（Windows 的 WM_DROPFILES /
        // macOS 的拖放协议 / Linux 的 GTK），这里只把路径转给页面。
        //
        // 为什么只处理 `Drop`：`Enter`/`Over` 是拖动过程中的高频事件（鼠标每动一下
        // 就来一次），转给页面会把事件通道刷爆，而页面也做不了什么有用的事。
        .with_drag_drop_handler({
            let 代理 = 代理.clone();
            move |e: wry::DragDropEvent| {
                if let wry::DragDropEvent::Drop { paths, .. } = e {
                    let 列: Vec<String> =
                        paths.iter().map(|p| p.display().to_string()).collect();
                    调试(&format!("窗口 {窗号} 拖进来 {} 个文件", 列.len()));
                    // 🔴 M218：载荷改 **JSON 文本**（以前是换行分隔的路径串）。
                    //
                    // 为什么换：换行串「只能表达一个列表」，而且页面那边要自己
                    // split —— 路径里虽然不可能有换行，但「一个文本里塞多个值」
                    // 这件事本身就让「以后再想加字段（比如拖进来的坐标）」无处可放。
                    // 现在给 `{"路径们": [...]}`，页面 `json.解析(载荷)["路径们"]`。
                    //
                    // ⚠️ 这正是路线图 M218 ③：「`窗口.当` 载荷改 JSON 文本」——
                    // **只改结构化事件**（拖放）。菜单/托盘/再次启动的载荷是
                    // 「一个动作名」，硬套 JSON 会变成带引号的 `"打开"`，
                    // 每个处理函数第一行都得先解析一遍 —— D123 记了这条取舍。
                    let 载 = crate::dict_new(vec![(
                        crate::Val::Str("路径们".into()),
                        crate::list_new(
                            列.iter()
                                .map(|s| crate::Val::Str(s.as_str().into()))
                                .collect(),
                        ),
                    )]);
                    let 文 = crate::stdlib::jsonmod::to_text(&载, None)
                        .unwrap_or_else(|_| "{}".to_string());
                    let _ = 代理.send_event(事件::页面(窗号, "拖放".into(), 文));
                }
                true
            }
        });

    // M373：页面加载状态。两件事要用它：
    //   ① `窗口.调用页面` 对「纯 JS 页面」（不发 wasm shim 的「宿主事件就绪」）
    //      —— 文档加载完 = 可以发 `调用` 了就绪信号；
    //   ② 页面刷新 / 换页（Started）时把旧的登记清掉（新文档要重新登记）。
    // wry 的页面加载回调在**主线程**（UI 线程）跑，这里只发个事件回循环，
    // 由循环统一改 thread_local 状态（不在别的回调里直接摸表）。
    let 构建 = 构建.with_on_page_load_handler({
        let 代理 = 代理.clone();
        move |状态: wry::PageLoadEvent, _网址: String| match 状态 {
            wry::PageLoadEvent::Started => {
                let _ = 代理.send_event(事件::页面开始(窗号));
            }
            wry::PageLoadEvent::Finished => {
                let _ = 代理.send_event(事件::页面加载完(窗号));
            }
        }
    });

    // 页面来源（见 `页面来源` 的说明：`with_html` 是给「内嵌页面」那条路用的）
    let 构建 = match 页面 {
        页面来源::网址(u) => 构建.with_url(u),
        页面来源::网页(h) => 构建.with_html(h),
    };

    // ⚠️ **平台分叉在这儿**：Windows / macOS 用统一的 `build(&window)`；
    //    Linux 必须用 `build_gtk(容器)` —— wry 在 Linux 上把 webview 塞进一个
    //    GTK 容器里，`build()` 那个签名在 Linux 上根本不存在（**编译期**就挂，
    //    不是运行时）。照 `wry/examples/simple.rs` 的写法。
    //
    //    代价如实记：Linux 这条分支是照官方示例写的，CI 只能验「编得过」，
    //    **验不了「窗口真能开」**（runner 没有桌面）—— 见 CHANGELOG。
    #[cfg(any(target_os = "windows", target_os = "macos"))]
    let 网页 = 构建.build(&*窗口).map_err(|e| 建网页失败(e.to_string()))?;

    #[cfg(not(any(target_os = "windows", target_os = "macos")))]
    let 网页 = {
        use tao::platform::unix::WindowExtUnix;
        use wry::WebViewBuilderExtUnix;
        let 容器 = 窗口
            .default_vbox()
            .ok_or_else(|| "Linux 上窗口没有默认容器（GTK 没初始化？）".to_string())?
            .clone();
        构建.build_gtk(&容器).map_err(|e| 建网页失败(e.to_string()))?
    };

    // 窗口**打开时就登记**：`打开` 与 `等` 之间也可能要改标题。
    窗们.with(|c| {
        c.borrow_mut().insert(窗号, 窗件 { 窗口, 询问关闭 });
    });
    网们.with(|c| {
        c.borrow_mut().insert(窗号, 网页);
    });
    // 调试：把 URL 打出来 —— 页面空白、脚本不执行时，第一件事就是拿它 curl 一下。
    // ⚠️ 「窗口指向」这四个字是**判据在用**的（M176 的「端口两次一样」那条要靠它
    //    把 URL 抠出来）。多窗口之后加了窗口号，但把这四个字留在原地。
    let 描述 = match 页面 {
        页面来源::网址(u) => u.as_str(),
        页面来源::网页(_) => "about:blank（内嵌页面）",
    };
    调试(&format!("窗口指向 {描述}（窗口 {窗号}）"));
    Ok(())
}

/// WebView 的用户数据目录（缓存 / Cookie / localStorage）。
///
/// 放 `~/.jishi/webview`：与「应用模式」的 `~/.jishi/windows/…` 同一个家。
/// 拿不到家目录时返回 `None`（退回 wry 的默认行为 —— 至少不会因为这里失败而不开窗）。
fn 网页数据目录() -> Option<std::path::PathBuf> {
    let 基 = std::env::var("USERPROFILE")
        .or_else(|_| std::env::var("HOME"))
        .ok()?;
    if 基.trim().is_empty() {
        return None;
    }
    let d = std::path::Path::new(&基).join(".jishi").join("webview");
    std::fs::create_dir_all(&d).ok()?;
    调试(&format!("WebView 数据目录：{}", d.display()));
    Some(d)
}

/// 建 WebView 失败时给一句**能照着改**的话（三个平台的缺东西各不相同）。
fn 建网页失败(原因: String) -> String {
    format!(
        "建 WebView 失败：{原因}\n\
         （Windows 要 WebView2 运行时：Win11 自带、Win10 装过 Edge 就有；\
         Linux 要 libwebkit2gtk-4.1；macOS 自带 WKWebView）"
    )
}

/// 跑事件循环，**阻塞到所有窗口都关掉**。返回退出码（这一版恒 0）。
///
/// 🔴 **`等` 等的是「所有窗口」，不是你传的那个句柄** —— 一个进程只有一个
/// 事件循环，它一停，其它窗口就假死（画面还在、点了没反应），那比报错更糟。
/// 所以「窗A 关了但窗B 还开着」时这里**不返回**。文档三处都写明了这一点，
/// 因为用户最容易在这里写出「关了 A 之后后面的代码为什么不跑」。
/// 无回调版本（安装向导 `packstub` 用）：跑循环直到所有窗口关掉。
///
/// 📌 单独一个入口是为了不把 `Val` / `BuiltinHost` 这两个 crate 内部类型
/// 暴露给 bin —— 那个它们用不上，暴露了反而编译不过（private type）。
pub fn 等简() -> i32 {
    等(None, None)
}

/// **M229**：宿主侧登记「页面消息」的回调 —— `窗口.当("页面消息", 函数)` 调的。
///
/// ⚠️ 只登记**一个**：再调一次就是覆盖（与页面侧 `_当[事件名] = 函数名` 同一个口径，
/// 「一个事件名一个处理函数」）。
pub fn 设页面消息回调(f: crate::Val) {
    页面消息回调.with(|c| *c.borrow_mut() = Some(f));
}

/// M339（D16）：**宿主侧** `窗口.当(事件名, 函数)` 登记（回调收一个文本载荷）。
///
/// 与页面侧 `窗口.当` 互补：以前宿主脚本只能接「页面消息」，菜单/拖放/托盘/
/// 通知点击/再次启动/关闭前/调用都要页面桥转一手（桌面营造 D16）。
/// 现在宿主也能直接接 —— 原生事件来了**两边都通知**（页面登记过就送页面，
/// 宿主登记过就调宿主）。
pub fn 设宿主事件(事件: &str, f: crate::Val) {
    宿主事件.with(|c| {
        c.borrow_mut().insert(事件.to_string(), f);
    });
    调试(&format!("宿主侧登记了事件「{事件}」"));
}

/// M339（D16）：把一个宿主事件交给宿主侧登记的回调（在主线程事件循环里调）。
///
/// 返回是否调到了回调。`参` 是事件载荷文本（空载荷传空串 —— 不省略实参，
/// 与页面侧 D18 同一口径）；回调写成零参（`函数 处理():`）也能接。
fn 触发宿主事件<H: crate::BuiltinHost + ?Sized>(
    名: &str,
    参: &str,
    vm: Option<&mut H>,
) -> bool {
    let 回调 = 宿主事件.with(|c| c.borrow().get(名).cloned());
    match (回调, vm) {
        (Some(f), Some(执行器)) => {
            调一参(执行器, f, 参, &format!("宿主事件「{名}」处理函数"));
            true
        }
        (Some(_), None) => {
            调试(&format!("宿主事件「{名}」来了，但这次没有执行器"));
            false
        }
        (None, _) => false,
    }
}

/// 调一个「收一个文本」的回调（宿主事件 / `评估JS` 回调）—— 形参为 0 个时
/// 不带参数（兼容零参老处理函数）；报错只记日志，不带走事件循环。
fn 调一参<H: crate::BuiltinHost + ?Sized>(
    执行器: &mut H,
    f: crate::Val,
    参: &str,
    说明: &str,
) {
    let 零参 = matches!(执行器.函数形参数(&f), Some(0));
    let args = if 零参 {
        Vec::new()
    } else {
        vec![crate::Val::Str(参.into())]
    };
    if let Err(e) = 执行器.call_value(f, args) {
        调试(&format!("{说明}报错：{}", e.message));
    }
}

/// ⚠️ `vm` 是 `Option`：安装向导（`packstub`）也要跑这个循环，但它没有 VM。
/// 有回调就必须有 vm（上层保证同进同出）。
pub fn 等(
    按拍: Option<(crate::Val, u64)>,
    mut vm: Option<&mut dyn crate::BuiltinHost>,
) -> i32 {
    // 借出事件循环（要 `&mut` 才能 `run_return`）；借不到 = 没开过窗口 / 已经跑过。
    let Some(mut 循环) = 循环槽.with(|c| c.borrow_mut().as_mut().and_then(|件| 件.循环.take()))
    else {
        return 0;
    };
    // 从这一刻起就算「跑过」；`运行中` 用来区分「正跑着」与「跑完了（不可重入的平台）」。
    循环槽.with(|c| {
        if let Some(件) = c.borrow_mut().as_mut() {
            件.跑过 = true;
            件.运行中 = true;
        }
    });

    // M221：常驻泵 —— 另起一个线程定时敲门。tao 的 `WaitUntil` 在 Windows 上
    // 不唤醒（M218 实测），所以只能用 `Wait` + 事件。
    //
    // 🔴 **M373：拍事件要合并（coalesce），不能无条件往队列里灌。**
    //
    // 磐石 0.4.1 的三个 P1 是同一个根因：`每拍` 里调 `处理一轮(1, 20)` 在
    // 没有请求时会阻塞 20ms，而「常驻」的间隔下限是 10ms（`窗口.常驻(一拍, 8)`
    // 被夹到 10）⇒ 定时线程每 10ms 发一条 `事件::拍`，主线程每 20ms 才处理
    // 一条，队列（tao 的 mpsc 通道 + Windows 消息队列）**只增不减**。
    // 于是：
    //   · `评估JS` 的回执（WebView2 在 UI 线程回调 → 发 `事件::评估结果`）排在
    //     越来越长的 `拍` 后面，表现为「回调一次都不触发」；
    //   · `窗口.调用页面` / 自建 HTTP 服务托的页面加载同样被压住（返回真却
    //     从不派发）；
    //   · `窗口.关闭` 发的 `关窗` 事件也排在后面，表现为「每拍里关窗卡死」。
    //
    // 修法（M373）：一条「拍在途」标志 + 条件变量（`拍控`）：
    //   · 定时线程只有在**上一拍的回调完成之后**、再等满一个间隔，才发下一拍
    //     （绝不趁回调阻塞时往队列里塞新的拍）；
    //   · 循环调完用户回调（不管阻塞多久）才把「在途」清掉并 `notify_all`。
    // ⇒ 回调阻塞的 20ms 里队列里**没有**待处理的拍消息；回调一返回，先被
    //   取走的是 `关窗` / `评估结果` / 页面加载等事件；之后至少空出一个间隔
    //   （≥10ms）的 `Wait` 给 WebView2 的 UI 回调和窗口消息先走；下一次拍才到。
    //   队列始终 ≤1，不会随阻塞时间变长而积压。
    struct 拍态 {
        在途: bool,
        停: bool,
    }
    let 拍控 = std::sync::Arc::new((
        Mutex::new(拍态 { 在途: false, 停: false }),
        std::sync::Condvar::new(),
    ));
    let mut 定时器 = None;
    if let Some((_, 间隔)) = &按拍 {
        let 隔 = (*间隔).max(10);
        let 代理 = 取代理();
        if let Ok(代理) = 代理 {
            let 控 = 拍控.clone();
            定时器 = Some(std::thread::spawn(move || {
                let (锁, 等) = &*控;
                let Ok(mut g) = 锁.lock() else { return };
                let 隔时 = std::time::Duration::from_millis(隔);
                let mut 下一次 = std::time::Instant::now() + 隔时;
                loop {
                    if g.停 {
                        break;
                    }
                    if g.在途 {
                        // 回调还没结束：睡着等它通知（不占 CPU、不往队列塞东西）。
                        g = match 等.wait(g) {
                            Ok(x) => x,
                            Err(_) => return,
                        };
                        if !g.在途 && !g.停 {
                            // 回调完成时刻起再空一整个间隔给窗口消息。
                            下一次 = std::time::Instant::now() + 隔时;
                        }
                        continue;
                    }
                    let 现 = std::time::Instant::now();
                    if 现 < 下一次 {
                        let (g2, _) = match 等.wait_timeout(g, 下一次 - 现) {
                            Ok(x) => x,
                            Err(_) => return,
                        };
                        g = g2;
                        continue;
                    }
                    g.在途 = true;
                    drop(g);
                    let 成 = 代理.send_event(事件::拍).is_ok();
                    g = match 锁.lock() {
                        Ok(x) => x,
                        Err(_) => return,
                    };
                    下一次 = std::time::Instant::now() + 隔时;
                    if !成 {
                        // 循环已经停了：把标志还回去，线程也退。
                        g.在途 = false;
                        break;
                    }
                }
            }));
        }
    }

    // 🔴 **M275：最后一个窗口关掉后，先别急着 `Exit`。**
    //
    // 症状：程序退出时 stderr 多一行
    //   `[ERROR:ui\gfx\win\window_impl.cc:172] Failed to unregister class
    //    Chrome_WidgetWin_0. Error = 1411`
    // 1411 是 `ERROR_CLASS_DOES_NOT_EXIST` —— **WebView2 想注销自己的窗口类，
    // 但那个类已经没了**。
    //
    // 原因：WebView2 的 `Close()` 是**异步**的（wry 的 `Drop` 只是发起关闭），
    // 真正收尾要靠**消息循环继续转**。而 `ControlFlow::Exit` 让 `run_return`
    // 立刻返回、循环停住 ⇒ WebView2 的清理只能拖到进程退出时做，
    // 那时 Chromium 的类注册表已经失效 ⇒ 注销失败、打这一行。
    //
    // ⇒ 关掉最后一个窗口后**再转一小会儿**（最多 150 ms）把消息派发掉，
    // 让 WebView2 把收尾做完，然后才 `Exit`。
    // ⚠️ 用户感觉不到：这 150 ms 是**上限**，WebView2 收完就不再等。
    let mut 收尾期限: Option<std::time::Instant> = None;

    循环.run_return(|事件, _, 控制| {
        // 收尾期间用 `Poll` 让循环快速转（`MainEventsCleared` 才会不断来），
        // 平时还是 `Wait`（不空转、不烧 CPU）。
        *控制 = if 收尾期限.is_some() {
            ControlFlow::Poll
        } else {
            ControlFlow::Wait
        };
        match 事件 {
            // 收尾窗口：到了期限就真退。这一支**必须**在 `Poll` 下才会频繁触发。
            Event::MainEventsCleared => {
                if let Some(期限) = 收尾期限 {
                    // 保险：收尾这 150ms 里如果**又有窗口开了**（页面的 IPC 处理器
                    // 回调宿主代码、宿主代码又 `窗口.打开` 一个），就不能退 ——
                    // 「所有窗口关掉才退出」这条契约不能被收尾机制带偏。
                    if 有窗口() {
                        调试("收尾期间又开了窗口，取消退出");
                        收尾期限 = None;
                    } else if std::time::Instant::now() >= 期限 {
                        调试("收尾窗口到了，退出消息循环");
                        *控制 = ControlFlow::Exit;
                    }
                }
            }
            Event::UserEvent(事件::关窗(窗号, 强制)) => {
                let 号 = 解析号(窗号);
                // M221：关窗请求也要过「关到托盘 / 询问关闭」这道闸 ——
                // 页面的 `窗口.关闭()` 和点 × 是同一个意思。
                // M339（D17）：`强制` = 跳过「询问关闭」**并且**跳过「关闭到托盘」真关。
                let 法 = if 强制 { 关法::强制 } else { 关法::正常 };
                let 关没 = 尝试关(号, 法, vm.as_deref_mut());
                if 号 != 0 {
                    if let Ok(mut g) = 关窗中集().lock() {
                        g.remove(&号);
                    }
                }
                if 关没 && !有窗口() {
                    // M275：不是立刻 Exit —— 留 150ms 给 WebView2 收尾
                    // （见 `收尾期限` 那段注释）。
                    收尾期限 = Some(
                        std::time::Instant::now() + std::time::Duration::from_millis(150),
                    );
                }
            }
            // M339（D17）：页面里的 `窗口.关闭()` = **同意关闭** —— 不问页面
            // （否则「关闭前」处理函数里调它会原地打转），「关闭到托盘」仍生效。
            Event::UserEvent(事件::页面关窗(窗号)) => {
                let 号 = 解析号(窗号);
                let 关没 = 尝试关(号, 关法::同意, vm.as_deref_mut());
                if 号 != 0 {
                    if let Ok(mut g) = 关窗中集().lock() {
                        g.remove(&号);
                    }
                }
                if 关没 && !有窗口() {
                    收尾期限 = Some(
                        std::time::Instant::now() + std::time::Duration::from_millis(150),
                    );
                }
            }
            // M339（D17）：页面里 `窗口.拖动()`（自绘标题栏 mousedown）→ 主线程拖窗。
            Event::UserEvent(事件::拖动(窗号)) => {
                let 号 = 解析号(窗号);
                if !拖动(号) {
                    调试(&format!("窗口 {号} 的页面请求拖动，但窗口不在了"));
                }
            }
            // M339（D20）：`窗口.评估JS` 的结果回执 → 调宿主登记的回调（收一个文本）。
            Event::UserEvent(事件::评估结果(窗号, 请求号, 结果)) => {
                let 回调 = 评估回调.with(|c| c.borrow_mut().remove(&请求号));
                match (回调, vm.as_deref_mut()) {
                    (Some(f), Some(执行器)) => 调一参(
                        执行器,
                        f,
                        &结果,
                        &format!("评估JS 回调（窗口 {窗号}，请求 {请求号}）"),
                    ),
                    (Some(_), None) => {
                        调试(&format!("评估JS 结果到了，但这次没有执行器（窗口 {窗号}）"));
                    }
                    (None, _) => {
                        调试(&format!("评估JS 结果到了，但找不到回调（请求 {请求号}）"));
                    }
                }
            }
            // M373：页面开始导航 —— 旧页面的登记 / 就绪 / 「已加载」标记都失效
            // （刷新、跳到另一个页面后，新文档必须重新登记；不然 `调用页面` 会
            // 拿旧标记往还没起来的页面上发）。
            Event::UserEvent(事件::页面开始(窗号)) => {
                let 号 = 解析号(窗号);
                if 号 != 0 {
                    就绪们.with(|c| {
                        c.borrow_mut().remove(&号);
                    });
                    页面已加载.with(|c| {
                        c.borrow_mut().remove(&号);
                    });
                    已登记事件.with(|c| {
                        c.borrow_mut().remove(&号);
                    });
                    调试(&format!("窗口 {号} 的页面开始导航"));
                }
            }
            // M373：页面文档加载完 —— 纯 JS 页面的就绪信号：把压着的「调用」
            // 补发出去（其它原生事件仍等页面自己 窗口.当 登记后发 `宿主事件就绪`）。
            Event::UserEvent(事件::页面加载完(窗号)) => {
                let 号 = 解析号(窗号);
                if 号 != 0 {
                    页面已加载.with(|c| {
                        c.borrow_mut().insert(号);
                    });
                    调试(&format!("窗口 {号} 的页面加载完成"));
                    补发积压(号, true);
                }
            }
            // M373：`窗口.调用页面` 的派发（带可选回执回调）—— 页面没就绪就排队；
            // 就绪了走带回调的 `evaluate_script`，回执从 `事件::调用结果` 回来。
            Event::UserEvent(事件::调用(窗号, 函数名, 信封, 回调号)) => {
                let 号 = 解析号(窗号);
                let _ = 发调用(号, &函数名, &信封, 回调号);
                // M339（D16）：宿主侧 `窗口.当("调用", 函数)` 照旧也收一份信封
                // （以前走 `事件::页面` 统一触发；现在单独一类，这里补上）。
                let _ = 触发宿主事件("调用", &信封, vm.as_deref_mut());
            }
            // M373：`调用页面` 的送达回执 → 没接住就无条件警告（不静默）；给了
            // 回调就把结果 JSON 交给它（与 `评估JS` 同形：晚一拍、一个文本参数）。
            Event::UserEvent(事件::调用结果(窗号, 回调号, 函数名, 结果)) => {
                if let Err(原因) = 调用成功判定(&结果) {
                    eprintln!(
                        "[窗口] 警告：窗口 {窗号} 没接住宿主事件「调用」（函数：{函数名}；{原因}）"
                    );
                }
                if let Some(号) = 回调号 {
                    let 回调 = 调用回调.with(|c| c.borrow_mut().remove(&号).map(|(_, f)| f));
                    match (回调, vm.as_deref_mut()) {
                        (Some(f), Some(执行器)) => 调一参(
                            执行器,
                            f,
                            &结果,
                            &format!("调用页面回调（窗口 {窗号}）"),
                        ),
                        (Some(_), None) => {
                            调试(&format!("调用页面回执到了，但这次没有执行器（窗口 {窗号}）"));
                        }
                        (None, _) => {
                            调试(&format!("调用页面回执到了，但找不到回调（窗口 {窗号}）"));
                        }
                    }
                }
            }
            // 宿主事件（菜单/托盘/拖放/再次启动）→ 交给**对应窗口**的页面，
            // 同时（M339/D16）交给宿主侧 `窗口.当(事件名, 函数)` 登记的回调。
            // 走到这里说明**已经在主线程**了，thread_local 摸得到。
            Event::UserEvent(事件::页面(窗号, 名, 参)) => {
                派发(窗号, &名, &参);
                if 名 != "页面消息" {
                    let _ = 触发宿主事件(&名, &参, vm.as_deref_mut());
                }
            }
            Event::UserEvent(事件::脚本(窗号, js)) => {
                let 号 = 解析号(窗号);
                if !执行脚本(号, &js) {
                    调试(&format!("后台脚本没送进页面（窗口 {号} 已经不在了）"));
                }
            }
            // M221：一拍到了 —— 在主线程调用户函数（典型 `服务.处理一轮()`）。
            // ⚠️ 报错**不能**把循环带走：一拍失败只是这一拍没做事，
            //    下一拍还会来（否则服务里一个手滑就让窗口永久卡住）。
            //
            // M373：**回调返回之后**才清「在途」并叫醒定时线程（见 `拍态` 定义处）
            // —— 回调阻塞期间队列里没有待处理的拍，窗口消息 / 回执 / 关窗先走；
            // 最后一个窗口关掉后的收尾期（≤150ms）不再调用户回调。
            Event::UserEvent(事件::拍) => {
                if !有窗口() {
                    调试("窗口都关了（收尾期），这一拍不调用户回调");
                } else if let (Some((回调, _)), Some(执行器)) = (&按拍, vm.as_deref_mut()) {
                    if let Err(e) = 执行器.call_value(回调.clone(), Vec::new()) {
                        调试(&format!("常驻回调报错：{}", e.message));
                    }
                }
                let (锁, 等) = &*拍控;
                if let Ok(mut g) = 锁.lock() {
                    g.在途 = false;
                    等.notify_all();
                }
            }
            // **M229**：页面送上来一条消息 → 调宿主侧登记的处理函数（一个参数：文本）。
            // 与「一拍」同一个通道，同一条纪律：**回调报错不带走循环**。
            Event::UserEvent(事件::页面消息(窗号, 参)) => {
                let 回调 = 页面消息回调.with(|c| c.borrow().clone());
                match (回调, vm.as_deref_mut()) {
                    (Some(f), Some(执行器)) => {
                        if let Err(e) = 执行器
                            .call_value(f, vec![crate::Val::Str(参.as_str().into())])
                        {
                            调试(&format!("页面消息处理函数报错（窗口 {窗号}）：{}", e.message));
                        }
                    }
                    (None, _) => {
                        调试(&format!("收到页面消息，但没登记处理函数（窗口 {窗号}）：{参}"));
                    }
                    (_, None) => {
                        调试(&format!("收到页面消息，但这次没有执行器（窗口 {窗号}）"));
                    }
                }
            }
            // 用户点了标题栏的 ×（或 Alt+F4）：只关这一个，别的继续开着。
            Event::WindowEvent {
                event: WindowEvent::CloseRequested,
                window_id,
                ..
            } => {
                if let Some(窗号) = 号由tao(window_id) {
                    // 点 × 永远走完整闸门（关到托盘 / 询问关闭）。
                    if 尝试关(窗号, 关法::正常, vm.as_deref_mut()) && !有窗口() {
                        // M275：同上，留 150ms 给 WebView2 收尾。
                        收尾期限 = Some(
                            std::time::Instant::now() + std::time::Duration::from_millis(150),
                        );
                    }
                }
            }
            _ => {}
        }
    });

    // 停定时线程（幂等：它自己也会因 send 失败退出）。
    {
        let (锁, 等) = &*拍控;
        if let Ok(mut g) = 锁.lock() {
            g.停 = true;
            等.notify_all();
        }
    }
    if let Some(t) = 定时器 {
        let _ = t.join();
    }

    // 收尾：webview 必须先 drop（它握着 WebView2 的控制器），再 drop 窗口。
    // 这里的顺序**不能反**，也不能靠 HashMap 的遍历顺序 —— 所以分两步清。
    //
    // ⚠️ M181 收口时怀疑过「在这儿 drop 会把进程带走」，改成漏掉 → **没用**
    // （该挂还是挂），真正的触发条件是「点完菜单立刻拆窗口」。所以这里保持原样。
    调试("收尾：扔页面");
    网们.with(|c| c.borrow_mut().clear());
    调试("收尾：扔窗口");
    窗们.with(|c| c.borrow_mut().clear());
    调试("收尾：扔队列");
    就绪们.with(|c| c.borrow_mut().clear());
    待发们.with(|c| c.borrow_mut().clear());
    已登记事件.with(|c| c.borrow_mut().clear());
    页面已加载.with(|c| c.borrow_mut().clear());
    评估回调.with(|c| c.borrow_mut().clear());
    调用回调.with(|c| c.borrow_mut().clear());
    if let Ok(mut g) = 关窗中集().lock() {
        g.clear();
    }
    调试("收尾：扔菜单与托盘");
    桌面.with(|d| {
        let mut b = d.borrow_mut();
        b.菜单栏.clear();
        b.右键.clear();
        b.托盘 = None;
    });
    // M338（D27）：这时候窗口已经真销毁（收尾 150ms 让销毁消息走完了），
    // 退休菜单可以安全 drop（muda 的 Drop 对失效 hwnd 的 SetMenu/DrawMenuBar 直接失败吞掉）。
    退休菜单.with(|v| v.borrow_mut().clear());
    调试("收尾完成");
    // M338（D21）：Windows 上把事件循环**还回去**（tao 的 `run_return` 结束时会
    // reset_runner，同一 EventLoop 还能再跑）；之后可以再 `窗口.打开` 新窗口（比如
    // 主界面退出后弹一个原生对话框窗口）再 `窗口.等 / 常驻`。其它平台保持老口径
    //（路过的 EventLoop 不放回，`跑过 = true` 留一句人话）。
    #[cfg(target_os = "windows")]
    {
        循环槽.with(|c| {
            if let Some(件) = c.borrow_mut().as_mut() {
                件.循环 = Some(循环);
                件.跑过 = false;
                件.运行中 = false;
            }
        });
        调试("事件循环还回去了（Windows 可重入）");
    }
    #[cfg(not(target_os = "windows"))]
    {
        drop(循环);
        循环槽.with(|c| {
            if let Some(件) = c.borrow_mut().as_mut() {
                件.运行中 = false;
            }
        });
    }
    0
}

/// 关掉一个窗口：先扔页面，再扔窗口（`Rc` 最后一个引用没了，HWND 才真的销毁）。
///
/// 返回「本来有没有这个窗口」。调用方靠它 + `有窗口()` 决定要不要退出循环。
fn 关掉(窗号: u64) -> bool {
    if 窗号 == 0 {
        return false;
    }
    // 页面里的排队事件跟着窗口一起扔（不然号和事件会留下来「等」新窗口 —— 但号
    // 是只增不减的，永远等不到，只是白占内存）。
    就绪们.with(|c| {
        c.borrow_mut().remove(&窗号);
    });
    页面已加载.with(|c| {
        c.borrow_mut().remove(&窗号);
    });
    // M373：排队里还没发的 `调用` 带着回调号 —— 连回调表一起清掉（窗口没了，
    // 这些回调再也不会响；留着泄露函数值）。
    let 扔的 = 待发们.with(|c| c.borrow_mut().remove(&窗号).unwrap_or_default());
    for 项 in 扔的 {
        if let 待发项::调用 { 回调号: Some(号), .. } = 项 {
            调用回调.with(|c| {
                c.borrow_mut().remove(&号);
            });
        }
    }
    调用回调.with(|c| {
        c.borrow_mut().retain(|_, (窗, _)| *窗 != 窗号);
    });
    已登记事件.with(|c| {
        c.borrow_mut().remove(&窗号);
    });
    // 🔴 **先扔页面、再摘菜单/子类、最后才扔窗口**：
    // - WebView2 控制器比窗口活得久会崩（M275 的规矩）；
    // - 菜单子类的 `dwrefdata` 指向我们的 `Box<Menu>`，必须在窗口还活着时先解绑；
    // - 菜单本身不能当场 drop（muda 的 Drop 会 SetMenu/DrawMenuBar 一个正在关闭的
    //   窗口 + 漏解绑子类），交给 `摘菜单` 放进退休区，等窗口真销毁后的 `等` 收尾再 drop
    //   （M338/D27；tao 的 `Window::drop` 只是 PostMessage 销毁消息，HWND 不是当场没的）。
    let 有页 = 网们.with(|c| c.borrow_mut().remove(&窗号).is_some());
    卸alt子类(窗号);
    摘菜单(窗号);
    let 有窗 = 窗们.with(|c| c.borrow_mut().remove(&窗号).is_some());
    调试(&format!("关掉窗口 {窗号}"));
    有页 || 有窗
}

/// M338（D29）：窗口销毁前摘掉「单按 Alt」子类（Windows 也会在 WM_NCDESTROY 自动摘，
/// 这里先摘是卫生习惯）。
fn 卸alt子类(窗号: u64) {
    #[cfg(target_os = "windows")]
    if let Some(窗) = 窗们.with(|c| c.borrow().get(&窗号).map(|x| x.窗口.clone())) {
        use tao::platform::windows::WindowExtWindows;
        单按alt::卸(窗.hwnd());
    }
    #[cfg(not(target_os = "windows"))]
    let _ = 窗号;
}

/// M338（D27）：把窗口的菜单栏 / 右键菜单从窗口上摘下来（解绑窗口子类），
/// 但**先不 drop** —— 放进 `退休菜单`，等 `等` 收尾（窗口真销毁后）再一起 drop。
fn 摘菜单(窗号: u64) {
    let 旧们 = 桌面.with(|d| {
        let mut b = d.borrow_mut();
        let mut v = Vec::new();
        if let Some(m) = b.菜单栏.remove(&窗号) {
            v.push(m);
        }
        if let Some(m) = b.右键.remove(&窗号) {
            v.push(m);
        }
        v
    });
    if 旧们.is_empty() {
        return;
    }
    #[cfg(target_os = "windows")]
    if let Some(窗) = 窗们.with(|c| c.borrow().get(&窗号).map(|x| x.窗口.clone())) {
        use muda::ContextMenu;
        use tao::platform::windows::WindowExtWindows;
        unsafe {
            for m in &旧们 {
                m.detach_menu_subclass_from_hwnd(窗.hwnd());
            }
        }
    }
    退休菜单.with(|v| v.borrow_mut().extend(旧们));
}

/// tao 的 `WindowId` → 我们的窗口号（找不到 = 不是我们的窗口）。
fn 号由tao(要找: tao::window::WindowId) -> Option<u64> {
    窗们.with(|c| {
        c.borrow()
            .iter()
            .find(|(_, 件)| 件.窗口.id() == 要找)
            .map(|(号, _)| *号)
    })
}

// ---------------------------------------------------------------------------
// M221：窗口生命周期（显示 / 隐藏 / 关到托盘 / 询问关闭）
// ---------------------------------------------------------------------------

/// 关窗的统一闸门 —— **点 × 与 `窗口.关闭()` 都走这里**。
///
/// 三档，顺序有意义：
/// 1. `关到托盘` 开着 ⇒ **隐藏**，不关（「关掉 = 收到托盘」，产品的肌肉记忆）；
/// 2. 这个窗口「询问关闭」且**不在询问中** ⇒ 派发「关闭前」，**不自动关**
///    （页面处理函数里调 `窗口.关闭()` 才真关；不调就是不关 —— 这就是
///    「取消关闭」的全部语义，不需要再加一个同名 API）；
/// 3. 其余 ⇒ 真关。
///
/// 返回「真关了没」：调用方据此决定要不要退出事件循环。
/// 关窗的三种来意（M339/D17）：
///
/// | 来意 | 谁用 | 关到托盘 | 询问关闭 |
/// |---|---|---|---|
/// | `正常` | 点 × / `CloseRequested` / `窗口.关闭(句柄)` | 生效 | 生效（派发「关闭前」） |
/// | `同意` | 页面里 `窗口.关闭()`（已经在关窗流程里点了同意） | 生效 | 跳过 |
/// | `强制` | `窗口.强制关闭(句柄)` / `窗口.全部关闭()` | **跳过** | 跳过 |
#[derive(Clone, Copy, PartialEq)]
enum 关法 {
    正常,
    同意,
    强制,
}

fn 尝试关<H: crate::BuiltinHost + ?Sized>(
    窗号: u64,
    法: 关法,
    vm: Option<&mut H>,
) -> bool {
    if 窗号 == 0 {
        return false;
    }
    // M339（D17）：`强制`（强制关闭 / 全部关闭）跳过「关闭到托盘」真关 ——
    // 「我要退出」不能被「关掉 = 收到托盘」拦成藏起来（循环就永远不结束了）。
    if 法 != 关法::强制 && 关到托盘.with(|c| c.get()) && 隐藏(窗号) {
        调试(&format!("关到托盘：窗口 {窗号} 收起来了（进程还活着）"));
        return false;
    }
    let 要询问 = 法 == 关法::正常
        && 窗们.with(|c| {
            c.borrow()
                .get(&窗号)
                .map(|件| 件.询问关闭)
                .unwrap_or(false)
        })
        && !询问中.with(|c| c.borrow().contains(&窗号));
    if 要询问 {
        // 🔴 页面**没登记处理函数**时不能靠页面回话：`派发` 只会把事件排队，
        // 没人回话就永远不关（M221 自检时页面 wasm 还没加载完就卡死到超时）。
        // 页面就绪前（且宿主也没登记「关闭前」）按「直接关」处理。
        // M339（D16）：宿主侧 `窗口.当("关闭前", 函数)` 也能接 —— 只要有一边
        // 能接，就问；两边都能接就都通知。
        let 页可接 = 就绪们.with(|c| c.borrow().contains(&窗号));
        let 宿主可接 = 宿主事件.with(|c| c.borrow().contains_key("关闭前"));
        if 页可接 || 宿主可接 {
            询问中.with(|c| {
                c.borrow_mut().insert(窗号);
            });
            调试(&format!(
                "窗口 {窗号} 要关了 —— 先问{}",
                if 页可接 && 宿主可接 { "页面与宿主" } else if 页可接 { "页面" } else { "宿主" }
            ));
            if 页可接 {
                派发(窗号, "关闭前", "");
            }
            if 宿主可接 {
                let _ = 触发宿主事件("关闭前", "", vm);
            }
            // ⚠️ 派发是**同步**的（页面 `__jishiWin` 里直接跑 wasm 函数），所以
            //    处理函数里调 `窗口.关闭()` 时上面这个标记还在 ⇒ 请求关闭会把它
            //    当成「同意关闭」（见 `请求关闭`），不打转。
            询问中.with(|c| {
                c.borrow_mut().remove(&窗号);
            });
            return false;
        }
    }
    关掉(窗号)
}

/// `窗口.显示(句柄?)` —— 显示并聚焦（托盘点一下 → 窗口跳到前面）。
pub fn 显示(窗号: u64) -> bool {
    let 号 = 解析号(窗号);
    对窗口(号, |窗| {
        窗.set_visible(true);
        // 托盘常驻程序被叫回来时，用户期望焦点就在它身上。
        窗.set_focus();
    })
    .is_some()
}

/// `窗口.隐藏(句柄?)` —— 藏起来但**不关**（页面还在，状态都留着）。
pub fn 隐藏(窗号: u64) -> bool {
    let 号 = 解析号(窗号);
    对窗口(号, |窗| 窗.set_visible(false)).is_some()
}

/// `窗口.可见(句柄?)` —— 现在看得见吗。`None` = 窗口不在了。
///
/// 📌 为什么要有这个「读」：判据要断言「托盘双击 → 窗口由隐到显」，
/// 而 `在运行` 只说明进程活着，说明不了可见性。
pub fn 可见(窗号: u64) -> Option<bool> {
    let 号 = 解析号(窗号);
    对窗口(号, |窗| 窗.is_visible())
}

/// `窗口.读标题(句柄?)` —— 当前标题。`None` = 窗口不在了。
///
/// 📌 判据靠它证明「页面**真的**收到了关闭前」（页面里 `设标题` 改过的字
/// 能从这里读回来）；产品里也常用（「文档已修改」这种标题前缀）。
pub fn 读标题(窗号: u64) -> Option<String> {
    let 号 = 解析号(窗号);
    对窗口(号, |窗| 窗.title())
}

/// `窗口.关闭到托盘(开?)` —— 进程级开关：之后所有关闭请求都变成「藏起来」。
pub fn 设关到托盘(开: bool) -> bool {
    关到托盘.with(|c| c.set(开));
    true
}

/// 当前是不是「关到托盘」模式。
pub fn 取关到托盘() -> bool {
    关到托盘.with(|c| c.get())
}

/// 从外面（脚本 / 页面）请求关窗。
///
/// 事件循环**还没跑**时也能请求 —— tao 的 `EventLoopProxy` 会把事件排住，
/// `等` 一进循环就收到并立刻关掉那个窗口。所以「打开 → 关闭 → 等」也是通的。
/// `窗号` 传 0 表示「主窗口」（脚本里 `窗口.关闭()` 省略句柄就走这条）。
pub fn 请求关闭(窗号: u64, 强制: bool) -> bool {
    // 🔴 **不要在这里用 `在运行(窗号)` 判活**（M200 实测，代价是 115 秒）：
    //    它读的是 thread_local `窗们`，从**后台线程**调时看到的是「一个窗口都没有」
    //    ⇒ 恒为 false ⇒ 「装完自动关窗」永远不生效，窗口一直挂着，
    //    而安装早就成功了（日志里「完成」到「窗口关」差了近两分钟）。
    //    `关窗` 事件对「窗口已经不在了」是幂等的，多发一次无害。
    //
    // M339（D17）：
    //   ① **立刻标记「关窗中」**（`在运行` 当场变假；哪怕从后台线程调，事件处理
    //      完把标记清掉 —— 若最后被「关闭到托盘」拦下，`在运行` 又回到真）；
    //   ② 在「关闭前」处理函数里调 `窗口.关闭(句柄)` = **同意关闭**（跳过询问
    //      再问一遍，否则「问 → 关 → 又问」打转）—— `询问中` 记着正在问的窗口。
    let 实号 = if 窗号 == 0 {
        主窗号()
    } else {
        解析号(窗号)
    };
    if 实号 != 0 {
        if !强制 && 询问中.with(|c| c.borrow().contains(&实号)) {
            调试(&format!("窗口 {实号} 在「关闭前」里同意关闭"));
            return match 取代理() {
                Ok(代理) => 代理.send_event(事件::页面关窗(实号)).is_ok(),
                Err(_) => false,
            };
        }
        if let Ok(mut g) = 关窗中集().lock() {
            g.insert(实号);
        }
    }
    let 结果 = match 取代理() {
        Ok(代理) => 代理.send_event(事件::关窗(窗号, 强制)).is_ok(),
        Err(_) => false,
    };
    if !结果 && 实号 != 0 {
        if let Ok(mut g) = 关窗中集().lock() {
            g.remove(&实号);
        }
    }
    结果
}

/// 在那个窗口的页面里执行一段 JS。
///
/// 🔴 **只能在主线程调**（WebView2 的 `ExecuteScript` 就这么要求；wry 内部会检查）。
/// 主线程 = 事件循环回调里、IPC 处理器里、`等()` 之前。后台线程要回话请先
/// `EventLoopProxy::send_event` 回主线程（M200 的安装进度就是这么回来的）。
///
/// 返回 `false`：窗口不在（还没开 / 已经关了）。**不是错误** —— 调用方
/// （比如「装完关窗」那一刻）本来就可能赶上窗口已经没了。
pub fn 执行脚本(窗号: u64, js: &str) -> bool {
    网们.with(|m| {
        let m = m.borrow();
        let Some(w) = m.get(&窗号) else {
            return false;
        };
        w.evaluate_script(js).is_ok()
    })
}

/// 从**后台线程**往页面注入一段 JS（M200：安装进度）。
///
/// 与 [`执行脚本`] 的区别只有一条：这个可以从任何线程调。做法是把 `(窗口号, js)`
/// 发成事件，回主线程再执行 —— 见 `事件::脚本` 的说明。
///
/// 返回 `false`：事件循环已经停了（窗口全关了 / `等()` 已经返回）。
/// 那时再更新页面也没有意义，调用方**不该**把它当错误（装完关窗就是这个时点）。
pub fn 后台执行脚本(窗号: u64, js: &str) -> bool {
    match 取代理() {
        Ok(代理) => 代理
            .send_event(事件::脚本(窗号, js.to_string()))
            .is_ok(),
        Err(_) => false,
    }
}

/// **宿主主动叫页面**（M218 ②）：`window.__jishiWin(事件名, 载荷)`。
///
/// ## M373：契约收紧（磐石 IDE 0.4.1 复核 P1）
///
/// 1. **页面没就绪就排队**（不再「返回真却打在空白页上」）：就绪 = 页面发过
///    `宿主事件就绪`（wasm shim / 纯 JS 自报）**或** 文档加载完
///    （wry `PageLoadEvent::Finished`，给不发登记的纯 JS 页用）。两者都没有时
///    事件进 `待发们`，等 `页面加载完` / `宿主事件就绪` 补发。自建 `HTTP服务端`
///    托的页面、内置 `页面`、`with_html` 一视同仁 —— 与谁托页面无关。
/// 2. **可选第 4 个参数 `回调`**（收一个文本）：送达走 `evaluate_script_with_callback`，
///    页面回执是 `{"成功":真}` 或 `{"成功":假,"原因":"…"}`（JSON 文本、晚一拍，
///    与 `窗口.评估JS` 同形）。没给回调时失败仍会打到 stderr（`[窗口] 警告：…`），
///    不静默。
/// 3. 返回值口径不变：`真` = 窗口在且已受理（立即发出或排队），
///    `假` = 窗口不在 / 正在关闭 / wasm 页面登记过别的宿主事件却没登记「调用」。
///    要确认**送达**用回调（或 `评估JS` 自检）。
///
/// 为什么还绕一道代理：WebView 的 `evaluate_script` **只能在主线程调**，而脚本
/// 可能在 `每拍` / `窗口.当` 处理函数里、也可能在开循环之前 —— 一律发事件回主线程。
pub fn 调用页面(
    窗号: u64,
    函数名: &str,
    载荷: &str,
    回调: Option<crate::Val>,
) -> bool {
    let 号 = 解析号(窗号);
    let 有窗 = 号 != 0 && 窗们.with(|c| c.borrow().contains_key(&号));
    if !有窗 {
        调试(&format!("窗口 {窗号} 已经不在了，`调用页面` 返回假"));
        return false;
    }
    if 关窗中集().lock().map(|g| g.contains(&号)).unwrap_or(false) {
        调试(&format!("窗口 {号} 正在关闭，`调用页面` 返回假"));
        return false;
    }
    // M339（D20）：wasm 页面报过登记事件（`已登记事件` 有条目），但没登记「调用」
    // ⇒ 页面压根没写 `窗口.当("调用", 函数)` —— 直接返回假（不再「真」却没人接）。
    // 纯 JS 页面不发登记（它没有 窗口.当）⇒ 没有条目 ⇒ 照旧投递（它可能有 __jishiWin）。
    let 没登记调用 = 已登记事件.with(|c| match c.borrow().get(&号) {
        Some(集) => !集.contains("调用"),
        None => false,
    });
    if 没登记调用 {
        调试(&format!(
            "窗口 {号} 的页面登记过别的宿主事件、但没登记「调用」—— `调用页面` 返回假"
        ));
        return false;
    }
    let 信封 = 构造调用信封(函数名, 载荷);
    let 回调号 = 回调.map(|f| {
        let id = 下一个请求号();
        调用回调.with(|c| {
            c.borrow_mut().insert(id, (号, f));
        });
        id
    });
    match 取代理() {
        Ok(代理) => {
            if 代理
                .send_event(事件::调用(窗号, 函数名.to_string(), 信封, 回调号))
                .is_ok()
            {
                return true;
            }
            if let Some(id) = 回调号 {
                调用回调.with(|c| {
                    c.borrow_mut().remove(&id);
                });
            }
            false
        }
        // 循环还没起（`窗口.等` 之前）：页面不可能已加载完 —— 直接排队，等进循环
        // 收到 `页面加载完` / `宿主事件就绪` 再补发（M373）。
        Err(_) => {
            待发们.with(|c| {
                c.borrow_mut().entry(号).or_default().push(待发项::调用 {
                    函数名: 函数名.to_string(),
                    信封,
                    回调号,
                });
            });
            true
        }
    }
}

/// **M373**：`调用页面` 的信封 JSON：`{"函数": 函数名, "载荷": 载荷}`。
///
/// 为什么不把 `函数名` 直接当事件名：页面侧的事件名有一张**白名单**
/// （`菜单/拖放/托盘/再次启动/调用`），错字会在 `窗口.当` 那一刻就报错；
/// 而宿主想叫的函数名是用户自己起的、无从枚举 ⇒ 一个入口 + 页面里按 `函数` 分发。
fn 构造调用信封(函数名: &str, 载荷: &str) -> String {
    let 包 = crate::dict_new(vec![
        (crate::Val::Str("函数".into()), crate::Val::Str(函数名.into())),
        (crate::Val::Str("载荷".into()), crate::Val::Str(载荷.into())),
    ]);
    crate::stdlib::jsonmod::to_text(&包, None).unwrap_or_else(|_| "{}".to_string())
}

/// **M373**：把失败回执做成与页面回执同形的 JSON 文本。
fn 调用失败文(原因: &str) -> String {
    let 包 = crate::dict_new(vec![
        (crate::Val::Str("成功".into()), crate::Val::Bool(false)),
        (crate::Val::Str("原因".into()), crate::Val::Str(原因.into())),
    ]);
    crate::stdlib::jsonmod::to_text(&包, None)
        .unwrap_or_else(|_| "{\"成功\":false,\"原因\":\"页面没有接住\"}".to_string())
}

/// **M373**：看 `调用` 的回执文本 —— `Ok(())` 成功；`Err(原因)` 没接住。
fn 调用成功判定(结果文: &str) -> Result<(), String> {
    let j = crate::json::parse(结果文).map_err(|_| "页面回执不是 JSON".to_string())?;
    let 成功 = j.get("成功").and_then(|v| v.as_bool()).unwrap_or(false);
    if 成功 {
        Ok(())
    } else {
        Err(j
            .get("原因")
            .and_then(|v| v.as_str())
            .unwrap_or("页面没有接住")
            .to_string())
    }
}

/// **M373**：把一条 `调用` 真正发进页面（页面没就绪就排队；就绪了走带回执的
/// `evaluate_script_with_callback`，回执从 `事件::调用结果` 回主线程）。
fn 发调用(号: u64, 函数名: &str, 信封: &str, 回调号: Option<u64>) -> bool {
    if 号 == 0 || !网们.with(|c| c.borrow().contains_key(&号)) {
        调试(&format!("窗口 {号} 已经不在了，「调用」没发出去（函数：{函数名}）"));
        return false;
    }
    let 就绪 = 就绪们.with(|c| c.borrow().contains(&号))
        || 页面已加载.with(|c| c.borrow().contains(&号));
    if !就绪 {
        调试(&format!("窗口 {号} 的页面还没就绪，先把「调用」（函数：{函数名}）排队"));
        待发们.with(|c| {
            c.borrow_mut().entry(号).or_default().push(待发项::调用 {
                函数名: 函数名.to_string(),
                信封: 信封.to_string(),
                回调号,
            });
        });
        return true;
    }
    // 🔴 **页面回执对象必须是纯 JSON 可序列化的对象**（`{"成功":…}`）：wry 把 JS
    // 返回值序列化成 JSON 文本交回来；不要返回字符串化的 JSON（那样还要再剥一层）。
    let js = format!(
        "(function(){{\n\
try {{\n\
  var ev = '调用';\n\
  var payload = {};\n\
  if (typeof window.__jishiWin !== 'function') {{\n\
    return {{\"成功\": false, \"原因\": \"页面没有定义 window.__jishiWin（纯 JS 页请先定义；wasm 页请先 窗口.当(\\\"调用\\\", 函数)）\"}};\n\
  }}\n\
  var r = window.__jishiWin(ev, payload);\n\
  if (r === false) {{\n\
    return {{\"成功\": false, \"原因\": \"window.__jishiWin 返回了假（页面没登记「调用」处理函数，或处理函数抛错）\"}};\n\
  }}\n\
  return {{\"成功\": true}};\n\
}} catch (e) {{\n\
  return {{\"成功\": false, \"原因\": String((e && e.message) || e)}};\n\
}}\n\
}})()",
        js文本(信封)
    );
    let 函数名2 = 函数名.to_string();
    let 结果 = 网们.with(|c| match c.borrow().get(&号) {
        None => Err("窗口或页面已经没了".to_string()),
        Some(w) => w
            .evaluate_script_with_callback(&js, move |回执| {
                // 与 `评估JS` 同一条路：结果回调可能在平台线程上被调 —— 发事件回
                // 主线程，由循环调宿主回调 / 打警告。
                if let Ok(代) = 取代理() {
                    let _ = 代.send_event(事件::调用结果(
                        号,
                        回调号,
                        函数名2.clone(),
                        回执,
                    ));
                }
            })
            .map_err(|e| format!("`调用页面` 送不进页面：{e}")),
    });
    match 结果 {
        Ok(()) => {
            调试(&format!("给窗口 {号} 发出「调用」（函数：{函数名}）"));
            true
        }
        Err(e) => {
            调试(&format!("窗口 {号} 发「调用」失败：{e}"));
            let 文 = 调用失败文(&e);
            match 取代理() {
                Ok(代) => {
                    let _ = 代.send_event(事件::调用结果(号, 回调号, 函数名.to_string(), 文));
                }
                Err(_) => {
                    调试(&format!("窗口 {号} 发「调用」同步失败且循环已停：{e}"));
                }
            }
            true
        }
    }
}

/// **M373**：把压在某个窗口上的待发事件补发出去。
///
/// - `只要调用 = 真`：只补发 `调用`（`页面加载完` 时用；其它原生事件仍等页面自己
///   `窗口.当` 登记后发 `宿主事件就绪`）；
/// - `只要调用 = 假`：全补（`宿主事件就绪` 时用；还捎上「窗口未知（键 0）」的
///   那些，仅主窗口）。
///
/// 补发走事件循环（`事件::页面` / `事件::调用`）—— 这样宿主侧登记的回调也能收到
/// （M339/D16）；没有代理的极端情况才退回直接派发。
fn 补发积压(窗号: u64, 只要调用: bool) {
    let mut 全部: Vec<待发项> =
        待发们.with(|c| c.borrow_mut().remove(&窗号).unwrap_or_default());
    if !只要调用 && 窗号 == 主窗号() {
        let 主的: Vec<待发项> =
            待发们.with(|c| c.borrow_mut().remove(&0).unwrap_or_default());
        全部.extend(主的);
    }
    if 全部.is_empty() {
        return;
    }
    let mut 数 = 0usize;
    let mut 留: Vec<待发项> = Vec::new();
    for 项 in 全部 {
        match 项 {
            待发项::调用 {
                函数名,
                信封,
                回调号,
            } => {
                数 += 1;
                match 取代理() {
                    Ok(代) => {
                        if 代
                            .send_event(事件::调用(窗号, 函数名, 信封, 回调号))
                            .is_err()
                        {
                            调试(&format!("窗口 {窗号} 补发「调用」失败（循环没了）"));
                        }
                    }
                    Err(_) => {
                        let _ = 发调用(窗号, &函数名, &信封, 回调号);
                    }
                }
            }
            待发项::普通(名, 参) => {
                if 只要调用 {
                    留.push(待发项::普通(名, 参));
                } else {
                    数 += 1;
                    match 取代理() {
                        Ok(代) => {
                            let _ = 代.send_event(事件::页面(窗号, 名, 参));
                        }
                        Err(_) => 派发(窗号, &名, &参),
                    }
                }
            }
        }
    }
    if !留.is_empty() {
        待发们.with(|c| {
            let mut b = c.borrow_mut();
            let 槽 = b.entry(窗号).or_default();
            let mut 新 = 留;
            新.extend(槽.drain(..));
            *槽 = 新;
        });
    }
    if 数 > 0 {
        调试(&format!("窗口 {窗号} 补发 {数} 条压住的事件"));
    }
}

/// 改某个窗口的标题（页面的 IPC 与脚本都走这里）。找不到那个窗口时返回 `false`。
///
/// 日志放在这里而不是调用方：页面发来的 IPC 和脚本里直接调**都要记**，
/// 而且记的是 `Window::title()` —— 问系统要回来的那个值（M178 多窗口后
/// 这条日志带窗口号，不然三个窗口的日志分不清谁是谁）。
pub fn 设标题(窗号: u64, 新: &str) -> bool {
    let 号 = 解析号(窗号);
    窗们.with(|c| match c.borrow().get(&号) {
        Some(件) => {
            件.窗口.set_title(新);
            调试(&format!(
                "窗口 {号} 设标题({新}) → 系统里现在是「{}」",
                件.窗口.title()
            ));
            true
        }
        None => false,
    })
}

// ---------------------------------------------------------------------------
// M185：窗口几何（三个平台都走 tao —— **零新依赖**）
// ---------------------------------------------------------------------------
//
// 📌 一律用**逻辑像素**：用户写 `设大小(800, 600)` 指的是「看起来 800×600」，
//    不是「800 个物理点」。tao 的 `LogicalSize` / `LogicalPosition` 会按这个
//    窗口的 `scale_factor` 自己换算，`读几何` 再除回去 —— 两边同一个口径，
//    才不会出现「设 800 读回 816」那种迷糊事。

/// 对某个窗口做一件事 —— 拿不到窗口就 `None`，调用方转成一句人话。
fn 对窗口<T>(窗号: u64, f: impl FnOnce(&Window) -> T) -> Option<T> {
    let 号 = 解析号(窗号);
    窗们.with(|c| c.borrow().get(&号).map(|件| f(&件.窗口)))
}

pub fn 设大小(窗号: u64, 宽: f64, 高: f64) -> bool {
    对窗口(窗号, |窗| 窗.set_inner_size(LogicalSize::new(宽, 高))).is_some()
}

pub fn 设位置(窗号: u64, x: f64, y: f64) -> bool {
    对窗口(窗号, |窗| {
        窗.set_outer_position(tao::dpi::LogicalPosition::new(x, y))
    })
    .is_some()
}

/// 居中到**当前显示器**的正中间。
///
/// 显示器给的是物理像素（`size` / `position`），窗口尺寸也取物理，最后除回
/// `scale_factor` 再 `set_outer_position` —— 混着用会让 Retina 上偏一半。
pub fn 居中(窗号: u64) -> bool {
    对窗口(窗号, |窗| {
        if let Some(监) = 窗.current_monitor() {
            let 屏 = 监.size();
            let 位 = 监.position();
            let 窗尺 = 窗.outer_size();
            let 比 = 窗.scale_factor();
            let x = 位.x as f64 + (屏.width as f64 - 窗尺.width as f64) / 2.0;
            let y = 位.y as f64 + (屏.height as f64 - 窗尺.height as f64) / 2.0;
            窗.set_outer_position(tao::dpi::LogicalPosition::new(x / 比, y / 比));
        }
    })
    .is_some()
}

pub fn 最大化(窗号: u64, 开: bool) -> bool {
    对窗口(窗号, |窗| 窗.set_maximized(开)).is_some()
}

pub fn 最小化(窗号: u64, 开: bool) -> bool {
    对窗口(窗号, |窗| 窗.set_minimized(开)).is_some()
}

/// M339（D17）：**还原窗口**（从最大化 / 最小化回到普通状态）。
///
/// 桌面营造 D17：「只有 最大化(句柄)，没有 还原」—— 以前要自己记几何再
/// `设位置 + 设大小` 顶回去。这里两个状态都退掉（最大化与最小化不会同时成立）。
pub fn 还原(窗号: u64) -> bool {
    对窗口(窗号, |窗| {
        if 窗.is_minimized() {
            窗.set_minimized(false);
        }
        if 窗.is_maximized() {
            窗.set_maximized(false);
        }
    })
    .is_some()
}

pub fn 设全屏(窗号: u64, 开: bool) -> bool {
    对窗口(窗号, |窗| {
        窗.set_fullscreen(if 开 {
            Some(tao::window::Fullscreen::Borderless(None))
        } else {
            None
        })
    })
    .is_some()
}

pub fn 设置顶(窗号: u64, 开: bool) -> bool {
    对窗口(窗号, |窗| 窗.set_always_on_top(开)).is_some()
}

/// `读几何` 读回来的东西（**逻辑像素**，与 `设大小` / `设位置` 同口径）。
pub struct 几何 {
    pub x: f64,
    pub y: f64,
    pub 宽: f64,
    pub 高: f64,
    pub 最大化: bool,
    pub 全屏: bool,
}

pub fn 读几何(窗号: u64) -> Option<几何> {
    对窗口(窗号, |窗| {
        let 比 = 窗.scale_factor();
        // ⚠️ `outer_position` 在某些平台会返回 `Err`（比如 Wayland 不给绝对位置）
        // —— 那时候 x/y 给 0，而不是整个函数失败：尺寸和状态还是有用的。
        let 位 = 窗.outer_position().ok();
        // 报**客户区**尺寸（`inner_size`）：`设大小` 设的也是它，
        // 两边同一个口径。想要「带边框的外框」是另一个函数，这一版不给。
        let 内 = 窗.inner_size();
        几何 {
            x: 位.map(|p| p.x as f64 / 比).unwrap_or(0.0),
            y: 位.map(|p| p.y as f64 / 比).unwrap_or(0.0),
            宽: 内.width as f64 / 比,
            高: 内.height as f64 / 比,
            最大化: 窗.is_maximized(),
            全屏: 窗.fullscreen().is_some(),
        }
    })
}

/// 设窗口图标（`.png`）。解码走**自己的** `pngdec`（M205：`png` crate 已删）。
///
/// 以前只收 8 位 RGBA；M205 的解码器**统一出 8 位 RGBA**（灰度 / 调色板 /
/// 16 位都在里面转好），所以现在**任何合法的 PNG 都能当图标** ——
/// 报错只剩「文件坏了 / 格式不支持」这一类。
pub fn 设图标(窗号: u64, 路径: &str) -> Result<bool, String> {
    let 数据 = std::fs::read(路径).map_err(|e| format!("读不到图标文件「{路径}」：{e}"))?;
    let 图 = crate::pngdec::解码(&数据, 路径)?;
    let 图标 = tao::window::Icon::from_rgba(图.rgba, 图.宽, 图.高)
        .map_err(|e| format!("这个 PNG 当不了窗口图标：{e}"))?;
    Ok(对窗口(窗号, |窗| 窗.set_window_icon(Some(图标))).is_some())
}

/// 解析页面发来的命令（JSON：`{"op":"标题","arg":"已改名"}`）。
///
/// `窗号` 是**发这条消息的那个窗口** —— IPC 处理器是每窗口一个，所以调用方
/// 当场就知道（见 `建窗口` 里的注释）。
///
/// ## 为什么是 JSON 而不是 `操作\0参数`
///
/// 第一版用 NUL 当分隔符（「中文不用转义、解析就一行」），**实测被 WebView2
/// 截断**：页面 `postMessage("标题\0已改名")`，宿主收到的只有 `"标题"`（6 字节），
/// NUL 和它后面的一切都没了 —— IPC 走的那层把消息当 C 字符串处理。
///
/// 教训：**跨进程/跨 FFI 的消息里不要用 NUL 当分隔符**，它太容易被当终止符。
/// JSON 虽然要解析，但自带转义、可扩展（以后加字段不用改协议形状），
/// 而且本仓库已经有 `crate::json`（零依赖自研）。
/// 宿主插进来的 IPC 处理器（M200：**安装向导**）。
///
/// ## 为什么允许外部插入
///
/// 安装器要的界面协议（`{"动作":"安装","目录":…}`）和语言侧的
/// （`{"op":"标题","arg":…}`）完全不是一回事，但「窗口 + 事件循环 + WebView +
/// 目录选择框」这套东西绝对不该写第二遍 —— 那会是本项目的第四个第三方依赖
/// （wry/tao）第二次被接进来，两边迟早各自踩一遍平台坑。
///
/// 所以只开**一个洞**：设了处理器就先问它，返回 `true` = 已处理，语言侧那条路
/// 就不走了。setup 是**独立进程**（不加载 VM），语言侧永远是 `None` ——
/// 运行期代价是一次 `Mutex` 读。
static 外部处理器: std::sync::Mutex<Option<Box<dyn Fn(&str) -> bool + Send + 'static>>> =
    std::sync::Mutex::new(None);

/// 设置 / 清除外部 IPC 处理器（见 [`外部处理器`] 的说明）。
///
/// ⚠️ 处理器**在主线程**被调用（WebView 的 IPC 回调就在 UI 线程），所以里面
/// 可以放心调 `请求关闭` / `设标题` 这些。
pub fn 设外部处理器(f: Option<Box<dyn Fn(&str) -> bool + Send + 'static>>) {
    if let Ok(mut g) = 外部处理器.lock() {
        *g = f;
    }
}

fn 处理命令(窗号: u64, 正文: &str) -> Option<事件> {
    // M200：安装器插进来的处理器优先（语言侧没设，等于多读一次锁）
    if let Ok(g) = 外部处理器.lock() {
        if let Some(f) = g.as_ref() {
            if f(正文) {
                return None;
            }
        }
    }
    let j = match crate::json::parse(正文) {
        Ok(v) => v,
        Err(_) => {
            调试(&format!("IPC 有个不是 JSON 的消息，忽略：{正文:?}"));
            return None;
        }
    };
    let 操作 = j.get("op").and_then(|v| v.as_str()).unwrap_or("");
    let 参数 = j.get("arg").and_then(|v| v.as_str()).unwrap_or("");
    match 操作 {
        "标题" => {
            设标题(窗号, 参数);
            None
        }
        // 🔴 M178：页面里的 `窗口.关闭()` 关的是**它自己那个窗口**，不是整个程序。
        //    靠的就是这里的 `窗号`（来自哪个 WebView 的 IPC）。
        // M221：页面主动关 = **同意关闭**（跳过「询问关闭」），否则页面在
        // 「关闭前」处理函数里调 `窗口.关闭()` 会「派发→请求→再派发」打转。
        // M339（D17）：改用 `页面关窗`（同意关闭）——「关闭到托盘」照旧生效，
        // 但不再走「强制」那条（强制会连托盘也跳过，那是 `强制关闭` 的语义）。
        "关闭" => {
            // M339（D17）：页面请求关窗也立刻算「关窗中」（`在运行` 马上给假）。
            if let Ok(mut g) = 关窗中集().lock() {
                g.insert(窗号);
            }
            Some(事件::页面关窗(窗号))
        }
        // M339（D17）：页面里 `窗口.拖动()`（自绘标题栏）→ 主线程拖窗。
        "拖动" => Some(事件::拖动(窗号)),
        // M339（D20）：wasm shim 登记事件（`窗口.当("拖放", …)` 时上报）——
        // `窗口.调用页面` 用它判「调用」处理函数有没有登记。
        "登记事件" => {
            已登记事件.with(|c| {
                c.borrow_mut()
                    .entry(窗号)
                    .or_default()
                    .insert(参数.to_string());
            });
            调试(&format!("窗口 {窗号} 登记了宿主事件「{参数}」"));
            None
        }
        // M339（D20）：页面没接住宿主事件（没有 `window.__jishiWin` / 它返回假 /
        // 处理函数抛错）—— **不静默**：打到 stderr（不需要调试开关，这是故障）。
        "未接住" => {
            eprintln!(
                "[窗口] 警告：窗口 {窗号} 没接住宿主事件「{参数}」\
                 （页面没有定义 window.__jishiWin，或它返回了假 / 抛了错）"
            );
            None
        }
        // M175：页面右击（页面里装了监听，见 `设右键菜单`）→ 弹原生菜单。
        // 坐标是页面里的 client 坐标，对 Windows 来说就是窗口内的坐标。
        "右键菜单" => {
            if let Some((x, y)) = 参数.split_once(',') {
                if let (Ok(x), Ok(y)) = (x.trim().parse::<i32>(), y.trim().parse::<i32>()) {
                    弹右键菜单(窗号, x, y);
                }
            }
            None
        }
        // 页面说「我登记好处理函数了」—— 把这个窗口排队的宿主事件一次送过去。
        "宿主事件就绪" => {
            就绪们.with(|c| {
                c.borrow_mut().insert(窗号);
            });
            调试(&format!("窗口 {窗号} 的页面登记好处理函数了"));
            // M373：补发逻辑收进 `补发积压`（普通事件 + 带回调的 `调用` 两类都在里面）：
            // 这个窗口自己的队列 + 「当时还不知道是哪个窗口」的（键 0，只补主窗口）。
            补发积压(窗号, false);
            None
        }
        // 页面自报状态（不算「命令」，但走同一条通道）。
        // 判据靠它断言「窗口里那一半（页面 + wasm 引擎）真的跑起来了」——
        // 只验「窗口建出来了」是半个证据。
        // 「页面已加载」与「引擎就绪」分开，是为了区分「脚本没跑」和「引擎没起来」。
        "页面已加载" => {
            调试(&format!("窗口 {窗号} 的页面到了（脚本开始执行）"));
            None
        }
        "引擎就绪" => {
            调试(&format!("窗口 {窗号} 的页面里 wasm 引擎起来了"));
            None
        }
        "引擎失败" => {
            // 把页面报上来的原因也打出来 —— 只说「失败了」等于没说，而窗口里
            // 看不到控制台，这条日志往往是人唯一的线索。
            调试(&format!("窗口 {窗号} 的 wasm 引擎失败了：{参数}"));
            None
        }
        // **M229**：页面 → 宿主。载荷原样往上传，**不解析**（页面可能传 JSON，
        // 也可能传一句中文 —— 那是页面自己的事，宿主拿到的就是这段文本）。
        // 走的是同一条 IPC 通道，没加新 ABI。
        "页面消息" => Some(事件::页面消息(窗号, 参数.to_string())),
        _ => {
            调试(&format!("不认识的命令：{操作}"));
            None
        }
    }
}

/// 调试输出开关：`JISHI_WINDOW_DEBUG=1` 时把窗口事件打到 stderr。
///
/// 为什么用环境变量而不是命令行开关：`窗口` 是标准库模块，拿不到 CLI 参数；
/// 而判据要能在**不改用户脚本**的前提下开这个通道。
fn 调试(行: &str) {
    if std::env::var("JISHI_WINDOW_DEBUG").map(|v| v == "1").unwrap_or(false) {
        eprintln!("[窗口] {行}");
    }
}

// ---------------------------------------------------------------------------
// M175：桌面集成 —— 菜单 / 托盘 / 右键菜单 / 拖放 / 单实例 / 文件对话框
// ---------------------------------------------------------------------------
//
// 这一节的所有入口都是**主线程**调用的（脚本在 `窗口.等` 之前调用它们），
// 所以 thread_local 随便用；真正的点击事件在**别的线程**回来，那半边只能靠
// `EventLoopProxy` 发事件、由循环回到主线程后再派发（见 `派发`）。

/// 取某个窗口的句柄。`窗号` 传 0 = 主窗口。
fn 某窗口(窗号: u64) -> Result<Rc<Window>, String> {
    let 号 = 解析号(窗号);
    if 号 == 0 {
        return Err("现在没有原生窗口（先 窗口.打开）".to_string());
    }
    窗们.with(|c| {
        c.borrow()
            .get(&号)
            .map(|件| Rc::clone(&件.窗口))
            .ok_or_else(|| format!("窗口 {号} 已经关掉了"))
    })
}

/// 在页面里跑一小段 JS。
fn 执行(窗号: u64, js: &str) -> bool {
    let 号 = 解析号(窗号);
    网们.with(|c| match c.borrow().get(&号) {
        Some(w) => match w.evaluate_script(js) {
            Ok(()) => true,
            Err(e) => {
                调试(&format!("窗口 {号} 执行 JS 失败：{e}"));
                false
            }
        },
        None => false,
    })
}

/// 把宿主事件交给**某个窗口**的页面：`window.__jishiWin(事件名, 参数)`。
///
/// 为什么是「叫一个页面里的函数」而不是「直接调用户注册的回调」：
/// 页面里的基石代码跑在 wasm 里，宿主够不着它的函数表；而 shim 里
/// `窗口.当` 登记过「事件名 → 函数名」，由它去调（见 `wasm/jishi-wasm.js`）。
///
/// `窗号` 传 0 = 主窗口（托盘 / 单实例那种进程级来源）。**解析只在这里做一次**：
/// 关掉主窗口之后，后面来的事件会落到新主窗口身上，而不是消失。
fn 派发(窗号: u64, 事件名: &str, 参数: &str) {
    let 号 = 解析号(窗号);
    if 号 == 0 {
        调试(&format!("还没有窗口，先把「{事件名}」排队"));
        待发们.with(|c| {
            c.borrow_mut()
                .entry(0)
                .or_default()
                .push(待发项::普通(事件名.to_string(), 参数.to_string()))
        });
        return;
    }
    // 🔴 **M276：`调用` 这条不等就绪门。**
    //
    // 那道门是给**菜单 / 拖放 / 托盘 / 再次启动 / 关闭前**用的：这些事件页面必须
    // 先 `窗口.当(事件名, 函数)` **登记**才知道怎么处理，所以「没登记就别发」是对的
    // —— 错字会在登记那一刻就报错（M175 的价值）。
    //
    // 但 `调用` 不一样：它是**宿主点名要叫页面里的某个函数**。页面只要有
    // `window.__jishiWin` 就能接，**不需要登记**。
    //
    // ⚠️ **踩过的坑**（磐石 IDE 报的 L-2）：纯 JS 页面（Monaco 那种）不会发
    //    `{"op":"宿主事件就绪"}`（那是基石自己的 wasm shim 在 `窗口.当` 时发的），
    //    于是宿主推的每一条**都进 `待发们`、永远不出队、永远不报错**。
    //    表现是「文件树不刷新、诊断不推」，查半天。
    //
    // ⇒ 这一条单独放行。（窗口/WebView 真的没有时，下面照样排队 —— 那是真没处发。）
    let 要等就绪 = 事件名 != "调用";
    let 已就绪 = !要等就绪 || 就绪们.with(|c| c.borrow().contains(&号));
    if !已就绪 {
        调试(&format!("窗口 {号} 的页面还没登记处理函数，先把「{事件名}」排队"));
        待发们.with(|c| {
            c.borrow_mut()
                .entry(号)
                .or_default()
                .push(待发项::普通(事件名.to_string(), 参数.to_string()))
        });
        return;
    }
    // M339（D20）：**不再用 `a && a(…)` 这种静默短路的写法** —— 包一层：
    //   · `window.__jishiWin` 不存在 / 抛错 / 返回 `false` ⇒ 通过 IPC 报
    //     `{"op":"未接住", arg:事件名}`（宿主会打到 stderr，不再静默）；
    //   · 返回值透传（shim 里有处理函数给 true、没登记给 false）。
    let js = format!(
        "(function(){{\n\
var ev = {};\n\
var payload = {};\n\
function fail(why) {{ try {{ if (window.ipc && window.ipc.postMessage) {{ window.ipc.postMessage(JSON.stringify({{op:'未接住', arg: ev + (why ? '：' + why : '')}})); }} }} catch (_) {{}} }}\n\
if (typeof window.__jishiWin !== 'function') {{ fail(''); return false; }}\n\
try {{\n\
  var r = window.__jishiWin(ev, payload);\n\
  if (r === false) {{ fail(''); }}\n\
  return r;\n\
}} catch (e) {{ fail(String((e && e.message) || e)); return false; }}\n\
}})()",
        js文本(事件名),
        js文本(参数)
    );
    // 页面里看不到控制台，这条日志往往是人唯一的线索。
    let 情况 = 网们.with(|c| match c.borrow().get(&号) {
        None => "窗口或页面已经没了".to_string(),
        Some(w) => match w.evaluate_script(&js) {
            Ok(()) => String::new(),
            Err(e) => format!("JS 报错：{e}"),
        },
    });
    if 情况.is_empty() {
        调试(&format!(
            "给窗口 {号} 派发 {事件名}（页面若没反应，多半是没写 窗口.当 或处理函数报错）"
        ));
    } else {
        调试(&format!("窗口 {号} 没接住事件 {事件名}：{情况}"));
    }
}

/// 把一个字符串写成 JS 单引号字面量。
///
/// ⚠️ 不能只做 `format!("'{s}'")`：参数里可能有引号（文件名带 `'`）、换行
/// （拖放多文件就是换行分隔的）、反斜杠（Windows 路径全是反斜杠）。
fn js文本(s: &str) -> String {
    let mut o = String::with_capacity(s.len() + 2);
    o.push('\'');
    for c in s.chars() {
        match c {
            '\'' => o.push_str("\\'"),
            '\\' => o.push_str("\\\\"),
            '\n' => o.push_str("\\n"),
            '\r' => o.push_str("\\r"),
            '\t' => o.push_str("\\t"),
            // 防止参数里出现 `</script>` 之类的组合（这里不是 HTML，但省心）
            '<' => o.push_str("\\u003C"),
            '\u{2028}' | '\u{2029}' => o.push_str("\\n"),
            _ => o.push(c),
        }
    }
    o.push('\'');
    o
}

// -- 菜单 -------------------------------------------------------------------

/// 解析菜单定义（JSON）并建出原生菜单。
///
/// 定义是一串字典：
/// ```text
/// [{"标签": "文件", "子项": [
///     {"标签": "打开", "动作": "打开", "快捷键": "Ctrl+O"},
///     {"类型": "分隔"},
///     {"标签": "退出", "动作": "退出"}]}]
/// ```
fn 建菜单(窗号: u64, 定义: &str) -> Result<muda::Menu, String> {
    let 值 = crate::json::parse(定义).map_err(|e| format!("菜单定义不是合法 JSON：{e}"))?;
    let 项们 = 值
        .as_array()
        .ok_or("菜单定义要是一个列表，例如 [{\"标签\": \"文件\", \"子项\": [...]}]")?;
    建菜单项(窗号, 项们)
}

/// 从已经解析好的列表建菜单（托盘菜单要用 —— 它嵌在托盘选项里）。
///
/// `窗号` 会**登记进每个菜单动作**（见 `登记动作`）：点了才知道该送给哪个窗口。
/// 托盘那种进程级的传 0，派发时解析成主窗口。
fn 建菜单项(窗号: u64, 项们: &[crate::json::Json]) -> Result<muda::Menu, String> {
    let 菜单 = muda::Menu::new();
    for 项 in 项们 {
        if let Some(件) = 建项(窗号, 项)? {
            菜单.append(&*件)
                .map_err(|e| format!("菜单项加不进去：{e}"))?;
        }
    }
    Ok(菜单)
}

fn 建项(窗号: u64, 值: &crate::json::Json) -> Result<Option<Box<dyn muda::IsMenuItem>>, String> {
    let 取文 = |键: &str| -> String {
        值.get(键)
            .and_then(|v| v.as_str())
            .unwrap_or("")
            .to_string()
    };
    if 取文("类型") == "分隔" {
        return Ok(Some(Box::new(muda::PredefinedMenuItem::separator())));
    }
    let 标签 = 取文("标签");
    if 标签.is_empty() {
        return Err("菜单项缺「标签」".into());
    }
    // 有「子项」= 子菜单
    if let Some(子项) = 值.get("子项").and_then(|v| v.as_array()) {
        let 子 = muda::Submenu::new(&标签, true);
        for 项 in 子项 {
            if let Some(件) = 建项(窗号, 项)? {
                子.append(&*件)
                    .map_err(|e| format!("子菜单「{标签}」的项加不进去：{e}"))?;
            }
        }
        return Ok(Some(Box::new(子)));
    }
    let 动作 = 取文("动作");
    if 动作.is_empty() {
        return Err(format!(
            "菜单项「{标签}」缺「动作」—— 点了要通知页面哪个动作？（也可能你想写子菜单，那就给「子项」）"
        ));
    }
    // 快捷键解析不了时**不报错**，只是没有快捷键：不同平台的键名差别很大，
    // 为一个装饰性字段让整个菜单挂掉不值得。
    let 快捷键文 = 取文("快捷键");
    let 快捷键 = if 快捷键文.is_empty() {
        None
    } else {
        match 快捷键文.parse::<muda::accelerator::Accelerator>() {
            Ok(a) => Some(a),
            Err(e) => {
                调试(&format!("快捷键「{快捷键文}」解析不了（{e}），这一项就没有快捷键"));
                None
            }
        }
    };
    let id = 登记动作(窗号, &动作);
    if 取文("类型") == "勾选" {
        let 选中 = 值.get("选中").and_then(|v| v.as_bool()).unwrap_or(false);
        return Ok(Some(Box::new(muda::CheckMenuItem::with_id(
            id, 标签, true, 选中, 快捷键,
        ))));
    }
    Ok(Some(Box::new(muda::MenuItem::with_id(
        id, 标签, true, 快捷键,
    ))))
}

/// 装菜单点击的全局回调。菜单事件在 muda 自己的线程里回来，只能靠 proxy 发回循环。
fn 装菜单事件(代理: EventLoopProxy<事件>) {
    muda::MenuEvent::set_event_handler(Some(move |e: muda::MenuEvent| {
        let id = e.id().0.clone();
        let 动作 = 动作表().lock().unwrap().get(&id).cloned();
        match 动作 {
            // 🔴 M178：动作里带着**窗口号** —— 菜单是每窗口一套的，点了只能
            //    送到那个窗口的页面。少了这一维就是「点 A 的菜单，B 变标题」。
            Some((窗号, a)) => {
                调试(&format!("窗口 {窗号} 的菜单点了：{a}"));
                let _ = 代理.send_event(事件::页面(窗号, "菜单".into(), a));
            }
            // 托盘图标的菜单项也走这条路 —— 认不出来说明是别的来源，忽略
            None => 调试(&format!("菜单事件 id={id} 没登记过动作")),
        }
    }));
}

/// 给某个窗口挂菜单栏。三个平台三条路，都是 muda 的入口。
///
/// `窗号` 传 0 = 主窗口。每个窗口一套菜单（`桌面件.菜单栏` 按号存），
/// 点了也只送到那个窗口的页面（见 `动作表`）。
///
/// ⚠️ **macOS 上菜单栏归应用，不归窗口**：那里调的是 `init_for_nsapp`，
/// 再给第二个窗口设菜单就是**替换掉整个应用的菜单栏**。多窗口 + 每窗口不同菜单
/// 在 macOS 上做不到（系统就是这样），如实记在文档里。
pub fn 设菜单(窗号: u64, 定义: &str) -> Result<(), String> {
    // 🔴 **顺序有讲究：先解析定义，再报「没有窗口」**。
    // 菜单写错（少个「动作」、把列表写成字典）跟有没有窗口**无关**，而且更容易
    // 写错；先报「现在没有原生窗口」会把人引到错误的方向（M175 的判据专门钉住
    // 这条：没有窗口时也必须先看到定义本身的错）。
    let 号 = 解析号(窗号);
    let mut 菜单 = Box::new(建菜单(号, 定义)?);
    if 号 == 0 {
        return Err("现在没有原生窗口（先 窗口.打开）".to_string());
    }
    // 同一窗口重复 `设菜单`：先把旧菜单从窗口上解绑再换（否则旧菜单 drop 时
    // `SetMenu(hwnd, NULL)` 会把刚挂上的新菜单一起清掉）。
    let 旧 = 桌面.with(|d| d.borrow_mut().菜单栏.remove(&号));
    if let Some(旧) = 旧 {
        卸菜单栏(号, 旧);
    }
    挂菜单栏(号, &mut 菜单)?;
    // `菜单` 是 `Box` —— `init_for_hwnd` 记进窗口子类数据的是 `*Box` 的地址，
    // 放进 HashMap 不改变它（D27 根因见 `桌面件` 注释）。
    桌面.with(|d| d.borrow_mut().菜单栏.insert(号, 菜单));
    调试(&format!("窗口 {号} 的菜单栏挂上了"));
    Ok(())
}

/// 把菜单从还在的窗口上**干净解绑**（替换菜单 / 窗口还活着时用）。
///
/// 🔴 muda 0.17 的 `Menu::drop` 有个坑：它先 `for hwnd in hwnds { remove_for_hwnd(hwnd) }`
/// —— 而 `remove_for_hwnd` 会把 hwnd 从 `hwnds` 里删掉；紧接着 Drop 里那段
/// `RemoveWindowSubclass` 再遍历 `hwnds` 时已经是空的 ⇒ **子类过程永远解绑不掉**，
/// 留下指向已释放 `Menu` 的 `dwrefdata`。所以这里在 drop 前手动
/// `detach_menu_subclass_from_hwnd`。
#[cfg(target_os = "windows")]
fn 卸菜单栏(窗号: u64, mut 菜单: Box<muda::Menu>) {
    use muda::ContextMenu;
    use tao::platform::windows::WindowExtWindows;
    if let Ok(w) = 某窗口(窗号) {
        unsafe {
            let _ = 菜单.remove_for_hwnd(w.hwnd());
            菜单.detach_menu_subclass_from_hwnd(w.hwnd());
        }
    }
    drop(菜单);
}

#[cfg(not(target_os = "windows"))]
fn 卸菜单栏(_窗号: u64, 菜单: Box<muda::Menu>) {
    drop(菜单);
}

#[cfg(target_os = "windows")]
fn 挂菜单栏(窗号: u64, 菜单: &mut muda::Menu) -> Result<(), String> {
    use tao::platform::windows::WindowExtWindows;
    let w = 某窗口(窗号)?;
    // SAFETY: 窗口还活着（`Rc` 在我们手里），hwnd 有效；菜单是 `Box` 里的稳定地址。
    unsafe { 菜单.init_for_hwnd(w.hwnd()) }.map_err(|e| format!("挂菜单栏失败：{e}"))
}

#[cfg(target_os = "macos")]
fn 挂菜单栏(_窗号: u64, 菜单: &mut muda::Menu) -> Result<(), String> {
    // macOS 的菜单栏归**应用**（不在窗口上），所以是 init_for_nsapp。
    // ⇒ 多窗口下**最后一次设的生效**（系统的限制，不是我们的选择）。
    菜单.init_for_nsapp();
    Ok(())
}

#[cfg(not(any(target_os = "windows", target_os = "macos")))]
fn 挂菜单栏(窗号: u64, 菜单: &mut muda::Menu) -> Result<(), String> {
    use tao::platform::unix::WindowExtUnix;
    let w = 某窗口(窗号)?;
    菜单.init_for_gtk_window(w.gtk_window(), w.default_vbox())
        .map_err(|e| format!("挂菜单栏失败：{e}"))
}

/// 设右键菜单（每窗口一份）：把菜单交给宿主，并让页面把右击事件让给我们。
pub fn 设右键菜单(窗号: u64, 定义: &str) -> Result<(), String> {
    // 同 `设菜单`：定义错先报，再说窗口的事。
    let 号 = 解析号(窗号);
    let 菜单 = Box::new(建菜单(号, 定义)?);
    if 号 == 0 {
        return Err("现在没有原生窗口（先 窗口.打开）".to_string());
    }
    桌面.with(|d| d.borrow_mut().右键.insert(号, 菜单));
    // 页面里装一个监听，右击时把坐标发回来 —— 这样「右键」这件事统一由
    // 宿主弹原生菜单，而不是页面里画一个 HTML 菜单（那在桌面程序里很出戏）。
    执行(
        号,
        r#"(function(){
  if (window.__jishiCtx) return;
  window.__jishiCtx = 1;
  document.addEventListener("contextmenu", function (e) {
    e.preventDefault();
    if (window.ipc && window.ipc.postMessage) {
      window.ipc.postMessage(JSON.stringify({op: "右键菜单", arg: (e.clientX|0) + "," + (e.clientY|0)}));
    }
  });
})();"#,
    );
    Ok(())
}

/// 在**那个窗口**的 `(x, y)` 处弹出它自己的右键菜单（坐标是页面里的 client 坐标）。
fn 弹右键菜单(窗号: u64, x: i32, y: i32) {
    let 号 = 解析号(窗号);
    桌面.with(|d| {
        let b = d.borrow();
        let Some(菜单) = b.右键.get(&号) else {
            调试(&format!("窗口 {号} 收到右键，但它没设过右键菜单"));
            return;
        };
        let Ok(w) = 某窗口(号) else { return };
        调试(&format!("窗口 {号} 弹右键菜单 @({x},{y})"));
        #[cfg(target_os = "windows")]
        {
            use muda::ContextMenu;
            use tao::platform::windows::WindowExtWindows;
            // SAFETY: 窗口与菜单都还活着（都在 thread_local 里）。
            unsafe {
                菜单.show_context_menu_for_hwnd(
                    w.hwnd(),
                    Some(muda::dpi::Position::Physical(
                        muda::dpi::PhysicalPosition::new(x, y),
                    )),
                );
            }
        }
        #[cfg(target_os = "macos")]
        {
            use muda::ContextMenu;
            use tao::platform::macos::WindowExtMacOS;
            unsafe {
                菜单.show_context_menu_for_nsview(
                    w.ns_view(),
                    Some(muda::dpi::Position::Physical(
                        muda::dpi::PhysicalPosition::new(x, y),
                    )),
                );
            }
        }
        #[cfg(not(any(target_os = "windows", target_os = "macos")))]
        {
            use muda::ContextMenu;
            use tao::platform::unix::WindowExtUnix;
            // ⚠️ tao 给的是 `&gtk::ApplicationWindow`，而 muda 要 `&gtk::Window`
            //    —— gtk-rs 里前者不是后者的 Deref 目标，必须显式 `upcast_ref`
            //    （CI 的 Linux job 就是这么报的 `expected &Window, found
            //    &ApplicationWindow`）。这也是我们要在 Linux 目标段里显式依赖
            //    `gtk 0.18` 的唯一原因。
            use gtk::prelude::Cast;
            // ⚠️ 局部变量**不能叫 `窗`**：那会撞上本文件的 thread_local `static 窗们`
            //    —— Rust 在 `let` 的模式位置把它当成**常量模式**，于是报
            //    「expected &Window, found LocalKey<RefCell<...>>」（CI 抓到）。
            let gtk窗 = w.gtk_window().upcast_ref::<gtk::Window>();
            菜单.show_context_menu_for_gtk_window(
                gtk窗,
                Some(muda::dpi::Position::Physical(
                    muda::dpi::PhysicalPosition::new(x, y),
                )),
            );
        }
    });
}

// -- 托盘 -------------------------------------------------------------------

/// 内置托盘图标：32×32 的「窗口框」（一块圆角方块，中间挖空）。
///
/// 为什么要有内置的：不给图标就不给托盘，用户第一次试 `窗口.设托盘` 会因为
/// 「没准备 png」而失败 —— 那不该是首次体验。真要自己的图标再传 `图标`。
fn 内置图标() -> tray_icon::Icon {
    const 边: u32 = 32;
    let mut 像素 = vec![0u8; (边 * 边 * 4) as usize];
    for y in 0..边 {
        for x in 0..边 {
            let 边距 = 3;
            if x < 边距 || y < 边距 || x >= 边 - 边距 || y >= 边 - 边距 {
                continue;
            }
            let 心 = (边 / 2) as i32;
            let (dx, dy) = ((x as i32 - 心).abs(), (y as i32 - 心).abs());
            if dx <= 5 && dy <= 5 {
                continue; // 中间挖空 = 像个窗框
            }
            let i = ((y * 边 + x) * 4) as usize;
            像素[i] = 0x4C;
            像素[i + 1] = 0x6E;
            像素[i + 2] = 0xF5;
            像素[i + 3] = 0xFF;
        }
    }
    tray_icon::Icon::from_rgba(像素, 边, 边).expect("内置托盘图标是 32×32 RGBA，不会失败")
}

/// 读一张 PNG 当托盘图标。
///
/// 只收 PNG：ICO/BMP/JPEG 各有各的坑，而 PNG 是唯一「一个解码器就能覆盖、
/// 且带透明通道」的格式。解码器是我们自己的（`pngdec`，M205）——
/// 调色板 / 灰度 / 16 位 / 隔行都在里面转成 RGBA8，这里只管交给托盘。
fn 读图标(路径: &str) -> Result<tray_icon::Icon, String> {
    let 字节 = std::fs::read(路径).map_err(|e| format!("读不到托盘图标「{路径}」：{e}"))?;
    let 图 = crate::pngdec::解码(&字节, 路径)?;
    tray_icon::Icon::from_rgba(图.rgba, 图.宽, 图.高)
        .map_err(|e| format!("「{路径}」转不成托盘图标：{e}"))
}

/// 装托盘图标的点击回调。和菜单一样，事件在它自己的线程回来。
///
/// M221：区分**单击 / 双击**，并且**单击要等一等**。
///
/// 🔴 为什么不直接派发单击：Windows 上双击会先送两次 `Click`（Up）再送
/// `DoubleClick`。直接派发的话，用户绑「单击 = 显示/隐藏」时双击会**闪两下**
/// 再显示 —— 看起来像 bug。所以单击先记一个令牌、260 ms 后再发；双击立刻
/// 作废令牌并发「托盘双击」。260 ms 略小于 Windows 默认双击间隔（500 ms），
/// 单击的延迟人感觉不出来。
fn 装托盘事件(代理: EventLoopProxy<事件>) {
    let 单击令牌 = std::sync::Arc::new(std::sync::atomic::AtomicU64::new(0));
    tray_icon::TrayIconEvent::set_event_handler(Some(move |e: tray_icon::TrayIconEvent| {
        match e {
            tray_icon::TrayIconEvent::Click {
                button: tray_icon::MouseButton::Left,
                button_state: tray_icon::MouseButtonState::Up,
                ..
            } => {
                let 我 = 单击令牌
                    .fetch_add(1, std::sync::atomic::Ordering::SeqCst)
                    + 1;
                let 令 = 单击令牌.clone();
                let 代 = 代理.clone();
                // 托盘是**进程级**的（系统里没有「每窗口一个托盘图标」），
                // 所以事件送给主窗口 —— `0` 在 `派发` 里解析。
                std::thread::spawn(move || {
                    std::thread::sleep(std::time::Duration::from_millis(260));
                    if 令.load(std::sync::atomic::Ordering::SeqCst) != 我 {
                        return; // 这期间来了双击 —— 单击作废
                    }
                    调试("托盘被点了一下");
                    let _ = 代.send_event(事件::页面(0, "托盘".into(), "点击".into()));
                    let _ = 代.send_event(事件::页面(0, "托盘单击".into(), "点击".into()));
                });
            }
            tray_icon::TrayIconEvent::DoubleClick {
                button: tray_icon::MouseButton::Left,
                ..
            } => {
                // 作废还没发出去的那次单击
                单击令牌.fetch_add(1, std::sync::atomic::Ordering::SeqCst);
                调试("托盘被双击了");
                let _ = 代理.send_event(事件::页面(0, "托盘双击".into(), "双击".into()));
            }
            _ => {}
        }
    }));
}

/// 设托盘。`选项` 是 JSON：`{"提示": "...", "图标": "x.png", "菜单": [...]}`。
pub fn 设托盘(选项: &str) -> Result<(), String> {
    let 值 = crate::json::parse(选项).map_err(|e| format!("托盘选项不是合法 JSON：{e}"))?;
    let 提示 = 值
        .get("提示")
        .and_then(|v| v.as_str())
        .unwrap_or("基石程序")
        .to_string();
    let 图 = match 值.get("图标").and_then(|v| v.as_str()) {
        Some(p) if !p.is_empty() => 读图标(p)?,
        _ => 内置图标(),
    };
    let mut 建 = tray_icon::TrayIconBuilder::new()
        .with_tooltip(&提示)
        .with_icon(图)
        // 左键点图标 = 报个「托盘」事件给页面（不是弹菜单）。右键才是菜单 ——
        // 这是 Windows / Linux 用户的肌肉记忆。
        .with_menu_on_left_click(false);
    if let Some(菜单值) = 值.get("菜单") {
        // 直接复用菜单定义那条路：托盘菜单和菜单栏是同一套格式。
        let 项们 = 菜单值
            .as_array()
            .ok_or("托盘选项里的「菜单」要是一个列表（和 窗口.设菜单 一样）")?;
        // 托盘菜单的动作也登记在「主窗口」名下（`0` 在派发时解析）。
        let 菜单 = 建菜单项(0, 项们)?;
        建 = 建.with_menu(Box::new(菜单));
    }
    let 托盘 = 建.build().map_err(|e| {
        format!("托盘建不起来：{e}\n（Linux 要 libayatana-appindicator3；判据里可以跳过）")
    })?;
    桌面.with(|d| d.borrow_mut().托盘 = Some(托盘));
    调试("托盘挂上了");
    Ok(())
}

/// 收掉托盘图标。
pub fn 关托盘() -> bool {
    桌面.with(|d| {
        let 有 = d.borrow().托盘.is_some();
        d.borrow_mut().托盘 = None;
        有
    })
}

// ---------------------------------------------------------------------------
// M185：托盘能不能「改」（0.3.1 只能建的时候给一次）
// ---------------------------------------------------------------------------

/// `托盘.设菜单(定义)` —— 换掉托盘的右键菜单。定义格式与 `窗口.设菜单` **完全一样**。
pub fn 托盘设菜单(定义: &str) -> Result<(), String> {
    let 值 = crate::json::parse(定义).map_err(|e| format!("托盘菜单不是合法 JSON：{e}"))?;
    let 项们 = 值
        .as_array()
        .ok_or("「托盘.设菜单」要一个列表（和 窗口.设菜单 的格式一样）")?;
    // 托盘菜单的动作也登记在「主窗口」名下（`0` 在派发时解析）—— 与 `设托盘` 一致。
    let 菜单 = 建菜单项(0, 项们)?;
    桌面.with(|d| {
        let b = d.borrow();
        let Some(托) = b.托盘.as_ref() else {
            return Err("还没有托盘 —— 先 窗口.设托盘({...})".to_string());
        };
        托.set_menu(Some(Box::new(菜单)));
        Ok(())
    })
}

/// `托盘.设提示(文)` —— 改鼠标悬停时那句话。
pub fn 托盘设提示(文: &str) -> Result<(), String> {
    桌面.with(|d| {
        let b = d.borrow();
        let Some(托) = b.托盘.as_ref() else {
            return Err("还没有托盘 —— 先 窗口.设托盘({...})".to_string());
        };
        托.set_tooltip(Some(文))
            .map_err(|e| format!("改托盘提示失败：{e}"))
    })
}

// ---------------------------------------------------------------------------
// M185：任务栏进度（Windows 的 `ITaskbarList3`）—— 手写虚表，零新依赖
// ---------------------------------------------------------------------------

/// 任务栏进度条。
///
/// ## 为什么又是手写 COM
///
/// 和 M177 那个 `IShellLinkW` 一个理由：**COM 的 ABI 就是「对象指针 + 虚表」**，
/// `extern "system"` 调虚表函数不需要任何 crate。代价是虚表下标写错会**静默调错
/// 函数**（不是崩），所以每个下标都注了名，顺序照 Windows SDK 的 `shobjidl.h`。
///
/// ## 两个必须做对的地方
///
/// 1. **`HrInit` 不调，后面全返回 `E_UNEXPECTED`**（虚表 3 = `ITaskbarList::HrInit`）；
/// 2. 比例 **0 = 不显示进度条**，不是「显示 0%」—— 任务栏上不该留一条空槽。
#[cfg(windows)]
mod 任务栏 {
    use std::cell::RefCell;
    use std::ffi::c_void;

    #[repr(C)]
    struct Guid {
        d1: u32,
        d2: u16,
        d3: u16,
        d4: [u8; 8],
    }

    /// `CLSID_TaskbarList`
    const CLSID: Guid = Guid {
        d1: 0x56FD_F344,
        d2: 0xFD6D,
        d3: 0x11D0,
        d4: [0x95, 0x8A, 0x00, 0x60, 0x97, 0xC9, 0xA0, 0x90],
    };
    /// `IID_ITaskbarList3`
    const IID: Guid = Guid {
        d1: 0xEA1A_FB91,
        d2: 0x9E28,
        d3: 0x4B86,
        d4: [0x90, 0xE9, 0x9E, 0x9F, 0x8A, 0x5E, 0xEA, 0x84],
    };

    // 虚表下标。IUnknown 占 0–2；ITaskbarList 是 3–7（HrInit/AddTab/DeleteTab/
    // ActivateTab/SetActiveAlt）；ITaskbarList2 是 8（MarkFullscreenWindow）；
    // **9 才是 ITaskbarList3 的第一个方法** —— 这里最容易数错。
    const 虚_初始化: usize = 3;
    const 虚_设值: usize = 9;
    const 虚_设态: usize = 10;

    /// `TBPF_NOPROGRESS` —— 收掉进度条
    const 态_无: i32 = 0;
    /// `TBPF_NORMAL` —— 绿条
    const 态_正常: i32 = 2;

    thread_local! {
        /// COM 对象只建一次。存 `usize` 而不是裸指针：接口指针不是 `Send`，
        /// 但真正的线程约束由 `thread_local` 保证（它只在这个线程可见）。
        static 对象: RefCell<Option<usize>> = RefCell::new(None);
    }

    #[link(name = "ole32")]
    extern "system" {
        fn CoInitializeEx(保留: *mut c_void, 模式: u32) -> i32;
        fn CoCreateInstance(
            clsid: *const Guid,
            外: *mut c_void,
            上下文: u32,
            iid: *const Guid,
            出: *mut *mut c_void,
        ) -> i32;
    }

    /// 取虚表里第 `n` 个函数指针。
    ///
    /// ⚠️ 形参不能叫 `对象` —— 会撞上上面那个 `static 对象`（同名遮蔽，
    /// 编译报「non-primitive cast」，查起来还挺费劲）。
    unsafe fn 虚函数(接口: *mut c_void, n: usize) -> *const usize {
        let 表 = *(接口 as *mut *const *const usize);
        *表.add(n)
    }

    fn 取() -> Option<usize> {
        对象.with(|c| {
            let mut b = c.borrow_mut();
            if b.is_none() {
                unsafe {
                    // 失败也无妨：wry / WebView2 多半已经在这个线程上初始化过 COM
                    // （那时返回 `RPC_E_CHANGED_MODE`，对象照样能用）。
                    CoInitializeEx(std::ptr::null_mut(), 2);
                    let mut p: *mut c_void = std::ptr::null_mut();
                    if CoCreateInstance(&CLSID, std::ptr::null_mut(), 1, &IID, &mut p) != 0
                        || p.is_null()
                    {
                        return None;
                    }
                    let 初始化: extern "system" fn(*mut c_void) -> i32 =
                        std::mem::transmute(虚函数(p, 虚_初始化));
                    if 初始化(p) < 0 {
                        return None;
                    }
                    *b = Some(p as usize);
                }
            }
            *b
        })
    }

    /// `比例` 是 0.0–1.0；≤ 0 表示**把进度条收掉**。
    pub fn 设(hwnd: isize, 比例: f64) -> bool {
        let Some(地址) = 取() else { return false };
        let p = 地址 as *mut c_void;
        let 比例 = 比例.clamp(0.0, 1.0);
        unsafe {
            let 置态: extern "system" fn(*mut c_void, isize, i32) -> i32 =
                std::mem::transmute(虚函数(p, 虚_设态));
            if 比例 <= 0.0 {
                return 置态(p, hwnd, 态_无) >= 0;
            }
            let 置值: extern "system" fn(*mut c_void, isize, u64, u64) -> i32 =
                std::mem::transmute(虚函数(p, 虚_设值));
            // 先设状态再设值：Windows 的文档就是这么要求的顺序（反了会看不到条）。
            置态(p, hwnd, 态_正常) >= 0 && 置值(p, hwnd, (比例 * 10000.0) as u64, 10000) >= 0
        }
    }
}

/// `窗口.进度(比例, 句柄?)` —— 把进度画在**任务栏图标**上。
#[cfg(windows)]
pub fn 进度(窗号: u64, 比例: f64) -> bool {
    use tao::platform::windows::WindowExtWindows;
    对窗口(窗号, |窗| 任务栏::设(窗.hwnd(), 比例)).unwrap_or(false)
}

// ---------------------------------------------------------------------------
// M185：气泡提示（Windows 的 `Shell_NotifyIconW`）—— 同样是手写的
// ---------------------------------------------------------------------------

/// 系统通知（托盘气泡）。
///
/// ## 实现方式与它的代价（如实写）
///
/// `tray-icon` **没有**气泡 API，所以这里直接调 `Shell_NotifyIconW`：借某个窗口的
/// HWND 挂一个**临时的**托盘图标、带 `NIF_INFO` 让 Shell 弹气泡，然后**立刻撤掉**
/// 图标 —— 气泡已经排进队列，但图标不必常驻托盘区。
///
/// ⚠️ **两个没自动验的点**（`tests/test_m185_desktop.py` 只能验「不报错」）：
/// 1. 气泡**真的弹出来**要看屏幕 —— 判据没法断言；
/// 2. 「立刻撤图标」在个别 Windows 版本上可能把气泡一起收掉。真机上如果发现
///    气泡不出现，把 `NIM_DELETE` 挪到下一次提示之前再删即可（结构体不变）。
///
/// ⚠️ `NOTIFYICONDATAW` 的字段顺序/类型必须和 SDK 一字不差：`cbSize` 对不上时
/// Shell 会拒绝（返回 0），我们报「弹不出来」而不是崩 —— 所以错了也看得见。
#[cfg(windows)]
mod 气泡 {
    #[repr(C)]
    struct 通知 {
        cb_size: u32,
        h_wnd: isize,
        u_id: u32,
        u_flags: u32,
        u_callback: u32,
        h_icon: isize,
        sz_tip: [u16; 128],
        dw_state: u32,
        dw_state_mask: u32,
        sz_info: [u16; 256],
        u_timeout: u32,
        sz_info_title: [u16; 64],
        dw_info_flags: u32,
        guid: [u8; 16],
        h_balloon: isize,
    }

    const NIM_ADD: u32 = 0x0000_0000;
    const NIM_DELETE: u32 = 0x0000_0002;
    const NIF_INFO: u32 = 0x0000_0010;
    /// `NIIF_INFO`：信息图标（还有 WARNING / ERROR / USER 可选）
    const NIIF_INFO: u32 = 0x0000_0001;

    #[link(name = "shell32")]
    extern "system" {
        fn Shell_NotifyIconW(消息: u32, 数据: *mut 通知) -> i32;
    }

    fn 填(目: &mut [u16], 文: &str) {
        let 宽: Vec<u16> = 文.encode_utf16().take(目.len() - 1).collect();
        目[..宽.len()].copy_from_slice(&宽);
        目[宽.len()] = 0;
    }

    pub fn 提示(hwnd: isize, 标题: &str, 内容: &str) -> bool {
        unsafe {
            let mut n: 通知 = std::mem::zeroed();
            n.cb_size = std::mem::size_of::<通知>() as u32;
            n.h_wnd = hwnd;
            // 固定 uID：哪怕 NIM_DELETE 失败，托盘里也最多只留一个我们的图标。
            n.u_id = 0x4A53_4801;
            n.u_flags = NIF_INFO;
            n.dw_info_flags = NIIF_INFO;
            n.u_timeout = 8000;
            填(&mut n.sz_info_title, 标题);
            填(&mut n.sz_info, 内容);
            if Shell_NotifyIconW(NIM_ADD, &mut n) == 0 {
                return false;
            }
            Shell_NotifyIconW(NIM_DELETE, &mut n);
        }
        true
    }
}

/// `窗口.提示(标题, 内容, 句柄?)` —— Windows 上走托盘气泡。
#[cfg(windows)]
pub fn 提示(窗号: u64, 标题: &str, 内容: &str) -> bool {
    use tao::platform::windows::WindowExtWindows;
    对窗口(窗号, |窗| 气泡::提示(窗.hwnd(), 标题, 内容)).unwrap_or(false)
}

// ---------------------------------------------------------------------------
// M222：跳转列表的「最近文件」+ 徽标
// ---------------------------------------------------------------------------
//
// ## 为什么只做「最近文件」，不做「固定任务」
//
// Windows 的跳转列表（右键任务栏图标）要两样东西**同时**成立：程序有
// AppUserModelID，且**快捷方式上也写着同一个 AUMID**。后者要用
// `IPropertyStore` 往 `.lnk` 的 ExtraData 块里写 `PKEY_AppUserModel_ID`——
// 与「真 Toast」同一条依赖链（D126 三）。这一版只做**能验的那半**：
//
// * `窗口.最近文件(路径)` → `SHAddToRecentDocs`：把文件记进系统的「最近使用」，
//   附带让跳转列表的「最近」分类有东西（AUMID 对上时系统会显示）。一行 syscall，
//   可测、不依赖安装器。
// * 「固定任务」（跳转列表里自己钉的项）要 `ICustomDestinationList` +
//   AUMID 注册链 ⇒ 记 0.4.x，如实写，不假装做了。
//
// ## 徽标（Dock / Launcher）
//
// mac 是 `dockTile.badgeLabel`（ObjC 一行消息）、Linux 是 D-Bus 的
// LauncherEntry —— **本机（Windows）都验不了**，而 CI 的 mac/linux job 跑的是
// `JISHI_NO_GUI=1`。照 D126 三的先例：接口在、返回假 + 说明，真实现与
// UNUserNotificationCenter 一起记 0.4.x。Windows 上本来就有 `窗口.进度`。

/// `窗口.拖动(句柄?)` —— M223：按住自定义标题栏拖动窗口。
///
/// ⚠️ **只能在鼠标按下时调**（通常写在页面的 `mousedown` 里）：它不是
/// 「把窗口挪到某处」，而是「接下来跟着鼠标走」。这也是为什么没有 `拖动到(x, y)`
/// —— 那有 `窗口.设位置`。
///
/// Linux 上 tao 的实现可能不支持（返回 Err）⇒ 返回假，不报错。
pub fn 拖动(窗号: u64) -> bool {
    let 号 = 解析号(窗号);
    对窗口(号, |窗| 窗.drag_window().is_ok()).unwrap_or(false)
}

/// `窗口.设主题("浅" / "深" / "跟随", 句柄?)` —— M223。
///
/// 两件事都做：**窗口标题栏**跟着变（tao `set_theme`），**页面**
/// `prefers-color-scheme` 跟着变（wry `set_theme`，Windows 上 WebView2 支持）。
///
/// ⚠️ 页面那半只有 Windows 能做（wry 的 `WebViewExtWindows::set_theme`）；
/// mac/Linux 的 webview 只跟随系统主题，所以那边返回「只设了标题栏」—— 仍返回真
/// （标题栏确实变了），文档里写清。
pub fn 设主题(窗号: u64, 主题: &str) -> bool {
    use tao::window::Theme;
    let 号 = 解析号(窗号);
    let (窗题, 页题) = match 主题 {
        "浅" => (Some(Theme::Light), Some(wry::Theme::Light)),
        "深" => (Some(Theme::Dark), Some(wry::Theme::Dark)),
        _ => (None, Some(wry::Theme::Auto)),
    };
    let 窗行 = 对窗口(号, |窗| 窗.set_theme(窗题)).is_some();
    #[cfg(target_os = "windows")]
    let 页行 = {
        use wry::WebViewExtWindows;
        网们.with(|m| {
            m.borrow()
                .get(&号)
                .map(|w| w.set_theme(页题.unwrap_or(wry::Theme::Auto)).is_ok())
                .unwrap_or(false)
        })
    };
    #[cfg(not(target_os = "windows"))]
    let 页行 = {
        let _ = 页题;
        false
    };
    窗行 || 页行
}

/// `窗口.最近文件(路径)` —— 把一份文件记进系统「最近使用」（跳转列表的原料）。
///
/// 返回真 = 记进去了；假 = 这个平台没有这个概念 / 系统拒绝。
#[cfg(windows)]
pub fn 最近文件(路径: &str) -> bool {
    use std::ffi::c_void;

    #[link(name = "shell32")]
    extern "system" {
        fn SHAddToRecentDocs(flags: u32, item: *const c_void) -> ();
    }
    #[link(name = "shell32")]
    extern "system" {
        fn SetCurrentProcessExplicitAppUserModelID(id: *const u16) -> i32;
    }

    // AUMID 只设一次（进程级）。用固定串：**没有快捷方式配合时系统会忽略它**，
    // 但设了它至少让「同一个程序窗口」在任务栏归组正确。
    static 设过: std::sync::atomic::AtomicBool = std::sync::atomic::AtomicBool::new(false);
    if !设过.swap(true, std::sync::atomic::Ordering::Relaxed) {
        let id: Vec<u16> = "cn.jishi.app\0".encode_utf16().collect();
        unsafe {
            let _ = SetCurrentProcessExplicitAppUserModelID(id.as_ptr());
        }
    }

    let 宽: Vec<u16> = 路径.encode_utf16().chain(std::iter::once(0)).collect();
    // 🔴 3 = **SHARD_PATHW**（`SHARD_PIDL=1` 是 ITEMIDLIST —— 传字符串指针过去
    //    会被当 PIDL 解引用 ⇒ 0xC0000005 段错误，M222 全量时撞出来的）。
    unsafe { SHAddToRecentDocs(3, 宽.as_ptr() as *const c_void) };
    true
}

#[cfg(not(windows))]
pub fn 最近文件(_路径: &str) -> bool {
    false
}

/// 这个平台有没有「把文件记进最近使用」的能力（给上面那句说明用）。
pub fn 能记最近文件() -> bool {
    cfg!(windows)
}

/// `窗口.徽标(文本)` —— 任务栏图标上的角标（mac Dock / Linux Launcher）。
///
/// 本机验不了（见上面那段的说明），非 mac/Linux 一律返回假。
#[cfg(target_os = "macos")]
pub fn 设徽标(文本: &str) -> bool {
    // ⚠️ 0.4.x 才做：要 objc_msgSend 调 `NSApplication.sharedApplication` →
    //    `dockTile` → `setBadgeLabel:`，本机（Windows）一行都验不了。
    let _ = 文本;
    false
}

#[cfg(not(target_os = "macos"))]
pub fn 设徽标(_文本: &str) -> bool {
    false
}

/// 这个平台支持「徽标」吗（文档与语言卡按它说话）。
pub fn 能设徽标() -> bool {
    cfg!(target_os = "macos")
}

// ---------------------------------------------------------------------------
// M221：通知（跨平台）+ Windows 点击回调
// ---------------------------------------------------------------------------
//
// 与 M185 的 `窗口.提示` 的区别，一句话：**提示点了没回调，通知点了有回调**。
// 为了拿到回调，Windows 这一支必须有自己的**消息窗口**（`Shell_NotifyIconW`
// 的 `NIN_BALLOONUSERCLICK` 只会送到图标所属窗口的过程里，而 tao 的窗口过程
// 我们插不进手）—— 所以建一个 message-only 窗口，纯 Win32，不引新依赖。
//
// 📌 为什么不用真 Toast（`ToastNotificationManager`）：要 AppUserModelID +
//    开始菜单快捷方式，与安装器耦合 —— 路线图记在 0.4.x。气泡在 Win10/11 上
//    由系统统一显示成通知中心条目，点击一样有回调，够用。
//
// 📌 mac / Linux 这一版**只发、不回调**（如实记）：mac 走 `osascript`、
//    Linux 走 `notify-send`，两者都是「发完就不管」的外部命令。
//    UNUserNotificationCenter 的点击回调要 ObjC 运行时 + 权限申请，本机
//    （Windows）无法验证，记 0.4.x —— 判据只要求「有能力就发、没有返回假」。

#[cfg(windows)]
mod 通知窗 {
    use std::cell::Cell;

    const 类名: &str = "JishiNotifyWnd";
    /// `WM_APP + 0x21`：与其它自定义消息（如果有）隔开，纯粹是个标记。
    const 回调消息: u32 = 0x8000 + 0x21;
    /// `NIN_BALLOONUSERCLICK`：用户点了气泡/通知。
    const NIN_BALLOONUSERCLICK: u32 = 0x0405;
    /// `HWND_MESSAGE`：message-only 窗口（不进任务栏、不显示）。
    const HWND_MESSAGE: isize = -3;

    const NIM_ADD: u32 = 0x0000_0000;
    const NIM_MODIFY: u32 = 0x0000_0001;
    const NIM_DELETE: u32 = 0x0000_0002;
    const NIF_MESSAGE: u32 = 0x0000_0001;
    const NIF_ICON: u32 = 0x0000_0002;
    const NIF_TIP: u32 = 0x0000_0004;
    const NIF_INFO: u32 = 0x0000_0010;
    const NIIF_INFO: u32 = 0x0000_0001;
    const IDI_APPLICATION: usize = 32512;
    /// 我们这条通知的固定 uID（进程内唯一）。
    const 图标号: u32 = 0x4A53_4802;

    #[repr(C)]
    struct 窗类 {
        style: u32,
        wnd_proc: Option<extern "system" fn(isize, u32, usize, isize) -> isize>,
        cls_extra: i32,
        wnd_extra: i32,
        instance: isize,
        icon: isize,
        cursor: isize,
        background: isize,
        menu_name: *const u16,
        class_name: *const u16,
    }

    #[repr(C)]
    struct 图标数据 {
        cb_size: u32,
        h_wnd: isize,
        u_id: u32,
        u_flags: u32,
        u_callback: u32,
        h_icon: isize,
        sz_tip: [u16; 128],
        dw_state: u32,
        dw_state_mask: u32,
        sz_info: [u16; 256],
        u_timeout: u32,
        sz_info_title: [u16; 64],
        dw_info_flags: u32,
        guid: [u8; 16],
        h_balloon: isize,
    }

    #[link(name = "user32")]
    extern "system" {
        fn RegisterClassW(c: *const 窗类) -> u16;
        fn CreateWindowExW(
            ex: u32,
            class: *const u16,
            title: *const u16,
            style: u32,
            x: i32,
            y: i32,
            w: i32,
            h: i32,
            parent: isize,
            menu: isize,
            instance: isize,
            param: *mut std::ffi::c_void,
        ) -> isize;
        fn DefWindowProcW(h: isize, m: u32, w: usize, l: isize) -> isize;
        fn GetModuleHandleW(name: *const u16) -> isize;
        fn LoadIconW(h: isize, name: *const u16) -> isize;
    }

    #[link(name = "shell32")]
    extern "system" {
        fn Shell_NotifyIconW(消息: u32, 数据: *mut 图标数据) -> i32;
    }

    thread_local! {
        static 消息窗: Cell<isize> = const { Cell::new(0) };
    }

    /// 我们的消息窗口过程。**在主线程被调**（tao 的消息循环 dispatch 到这里）。
    extern "system" fn 过程(h: isize, m: u32, w: usize, l: isize) -> isize {
        if m == 回调消息 && (l & 0xFFFF) as u32 == NIN_BALLOONUSERCLICK {
            super::调试("通知被点了");
            // 页面派发统一走 proxy（这一步本来就是主线程，绕一下是为了
            // 和菜单/托盘同一条道，少一条特殊路径）。
            if let Ok(代) = super::取代理() {
                let _ = 代.send_event(super::事件::页面(
                    0,
                    "通知点击".into(),
                    "点击".into(),
                ));
            }
        }
        unsafe { DefWindowProcW(h, m, w, l) }
    }

    fn 建消息窗() -> Result<isize, String> {
        let 已有 = 消息窗.with(|c| c.get());
        if 已有 != 0 {
            return Ok(已有);
        }
        unsafe {
            let 实例 = GetModuleHandleW(std::ptr::null());
            let 名: Vec<u16> = 类名.encode_utf16().chain(std::iter::once(0)).collect();
            let 标题: Vec<u16> = "jishi-notify".encode_utf16().chain(std::iter::once(0)).collect();
            let mut 类: 窗类 = std::mem::zeroed();
            类.instance = 实例;
            类.class_name = 名.as_ptr();
            类.wnd_proc = Some(过程);
            // 重复注册返回 0（ERROR_CLASS_ALREADY_EXISTS）—— 不是错误。
            RegisterClassW(&类);
            let 窗 = CreateWindowExW(
                0,
                名.as_ptr(),
                标题.as_ptr(),
                0,
                0,
                0,
                0,
                0,
                HWND_MESSAGE,
                0,
                实例,
                std::ptr::null_mut(),
            );
            if 窗 == 0 {
                return Err("建通知窗口失败（message-only 窗口）".to_string());
            }
            消息窗.with(|c| c.set(窗));
            Ok(窗)
        }
    }

    fn 填(目: &mut [u16], 文: &str) {
        let 宽: Vec<u16> = 文.encode_utf16().take(目.len() - 1).collect();
        目[..宽.len()].copy_from_slice(&宽);
        目[宽.len()] = 0;
    }

    pub fn 发(标题: &str, 正文: &str) -> Result<(), String> {
        let 窗 = 建消息窗()?;
        unsafe {
            let mut d: 图标数据 = std::mem::zeroed();
            d.cb_size = std::mem::size_of::<图标数据>() as u32;
            d.h_wnd = 窗;
            d.u_id = 图标号;
            d.u_flags = NIF_MESSAGE | NIF_ICON | NIF_TIP | NIF_INFO;
            d.u_callback = 回调消息;
            d.h_icon = LoadIconW(0, IDI_APPLICATION as *const u16);
            d.u_timeout = 10_000;
            d.dw_info_flags = NIIF_INFO;
            填(&mut d.sz_info_title, 标题);
            填(&mut d.sz_info, 正文);
            填(&mut d.sz_tip, 标题);
            if Shell_NotifyIconW(NIM_ADD, &mut d) == 0 {
                // 已经挂过（上一条没关）→ 改它，而不是再加一个图标。
                if Shell_NotifyIconW(NIM_MODIFY, &mut d) == 0 {
                    return Err("通知弹不出来（Shell_NotifyIcon 拒绝了这条）".to_string());
                }
            }
        }
        Ok(())
    }

    pub fn 关() -> bool {
        let 窗 = 消息窗.with(|c| c.get());
        if 窗 == 0 {
            return false;
        }
        unsafe {
            let mut d: 图标数据 = std::mem::zeroed();
            d.cb_size = std::mem::size_of::<图标数据>() as u32;
            d.h_wnd = 窗;
            d.u_id = 图标号;
            Shell_NotifyIconW(NIM_DELETE, &mut d) != 0
        }
    }
}

/// `通知.发(标题, 正文)` 的宿主实现。
///
/// 返回 `Ok` = 发出去了；`Err` = 这个平台做不了（或系统拒绝）。上层按
/// 「有能力就发、没有返回假 + 说明」处理，**不**把它当语言错误。
#[cfg(windows)]
pub fn 通知发(标题: &str, 正文: &str) -> Result<(), String> {
    通知窗::发(标题, 正文)
}

#[cfg(target_os = "macos")]
pub fn 通知发(标题: &str, 正文: &str) -> Result<(), String> {
    fn 转义(s: &str) -> String {
        s.replace('\\', "\\\\").replace('"', "\\\"")
    }
    let 脚本 = format!(
        "display notification \"{}\" with title \"{}\"",
        转义(正文),
        转义(标题)
    );
    let 态 = std::process::Command::new("osascript")
        .arg("-e")
        .arg(&脚本)
        .status()
        .map_err(|e| format!("调 osascript 失败：{e}"))?;
    if 态.success() {
        Ok(())
    } else {
        Err("osascript 拒绝了这条通知".to_string())
    }
}

#[cfg(all(not(windows), not(target_os = "macos")))]
pub fn 通知发(标题: &str, 正文: &str) -> Result<(), String> {
    match std::process::Command::new("notify-send")
        .arg(标题)
        .arg(正文)
        .status()
    {
        Ok(s) if s.success() => Ok(()),
        Ok(_) => Err("notify-send 没发出去".to_string()),
        Err(_) => Err(
            "这台机器上没有 notify-send（装 libnotify-bin，或换个支持通知的桌面）"
                .to_string(),
        ),
    }
}

/// `通知.关闭()` —— 撤掉当前那条（Windows 上是托盘里的临时图标）。
#[cfg(windows)]
pub fn 通知关() -> bool {
    通知窗::关()
}

#[cfg(not(windows))]
pub fn 通知关() -> bool {
    false
}


// -- 单实例 -----------------------------------------------------------------

/// `窗口.单实例("名字")`：真 = 我是第一个；假 = 已经有在跑的（参数已交给它）。
pub fn 单实例(名: &str) -> Result<bool, String> {

    // 命令行参数（跳过第 0 个 = 程序自己）。第二个实例把这些交给第一个，
    // 第一个会以「再次启动」事件的形式转给页面。
    let mut 参数: Vec<String> = std::env::args().skip(1).collect();
    // 第一个参数是「正在跑的那个脚本文件」—— 交给另一个实例没有意义
    // （两边跑的是同一个程序）。剩下的才是用户真正传进来的东西。
    if 参数
        .first()
        .map(|a| a.to_lowercase().ends_with(".jsh"))
        .unwrap_or(false)
    {
        参数.remove(0);
    }
    crate::single_instance::抢(名, &参数, move |正文| {
        调试(&format!("另一个实例来了，参数：{正文}"));
        // **现场读**代理：`单实例` 通常在 `打开` 之前调用，那时槽里还是空的。
        let 代理 = 代理槽().lock().unwrap().clone();
        match 代理 {
            Some(a) => {
                let _ = a.send_event(事件::页面(0, "再次启动".into(), 正文));
            }
            // 还没有窗口：先排队，等页面登记好再送（见 `待发`）
            // 还没有窗口：先排到「0 号队列」（= 还不知道是哪个窗口），
            // 主窗口页面就绪时会被冲刷出去（见 `处理命令` 的 `宿主事件就绪`）。
            None => 待发们.with(|c| {
                c.borrow_mut()
                    .entry(0)
                    .or_default()
                    .push(待发项::普通("再次启动".into(), 正文))
            }),
        }
    })
}

// -- 文件对话框 -------------------------------------------------------------

fn 建对话框(值: &crate::json::Json) -> rfd::FileDialog {
    let mut 框 = rfd::FileDialog::new();
    if let Some(t) = 值.get("标题").and_then(|v| v.as_str()) {
        if !t.is_empty() {
            框 = 框.set_title(t);
        }
    }
    if let Some(d) = 值.get("目录").and_then(|v| v.as_str()) {
        if !d.is_empty() {
            框 = 框.set_directory(d);
        }
    }
    if let Some(n) = 值.get("默认名").and_then(|v| v.as_str()) {
        if !n.is_empty() {
            框 = 框.set_file_name(n);
        }
    }
    // 「类型」：`[["图片", "png,jpg"], ["所有文件", "*"]]`
    if let Some(组们) = 值.get("类型").and_then(|v| v.as_array()) {
        for 组 in 组们 {
            let Some(对) = 组.as_array() else { continue };
            let 名 = 对.first().and_then(|v| v.as_str()).unwrap_or("文件");
            let 扩 = 对.get(1).and_then(|v| v.as_str()).unwrap_or("*");
            let 列: Vec<&str> = 扩.split(',').map(|s| s.trim()).filter(|s| !s.is_empty()).collect();
            if !列.is_empty() {
                框 = 框.add_filter(名, &列);
            }
        }
    }
    框
}

/// `窗口.选文件(...)`：返回选中的路径（多选时是多个），取消返回空。
pub fn 选文件(选项: &str) -> Result<Vec<String>, String> {
    let 值 = crate::json::parse(选项).map_err(|e| format!("选项不是合法 JSON：{e}"))?;
    let 框 = 建对话框(&值);
    let 多选 = 值.get("多选").and_then(|v| v.as_bool()).unwrap_or(false);
    let 结果: Vec<String> = if 多选 {
        match 框.pick_files() {
            Some(列) => 列.into_iter().map(|p| p.display().to_string()).collect(),
            None => Vec::new(),
        }
    } else {
        match 框.pick_file() {
            Some(p) => vec![p.display().to_string()],
            None => Vec::new(),
        }
    };
    调试(&format!("选文件 → {} 个", 结果.len()));
    Ok(结果)
}

/// `窗口.存文件(...)`：返回用户定的路径，取消返回空。
pub fn 存文件(选项: &str) -> Result<Option<String>, String> {
    let 值 = crate::json::parse(选项).map_err(|e| format!("选项不是合法 JSON：{e}"))?;
    let 框 = 建对话框(&值);
    let 结果 = 框.save_file().map(|p| p.display().to_string());
    调试(&format!("存文件 → {结果:?}"));
    Ok(结果)
}

/// M339（D20）：`窗口.评估JS(句柄, 脚本, 回调?)` —— 在页面里跑一段 JS。
///
/// ## 为什么是「回调 / 异步」而不是直接返回结果
///
/// WebView 的 `evaluate_script` 回调在三个平台**都是异步的**（结果回到主线程
/// 消息循环里才拿得到）。真「同步返回结果」得像弹模态框那样在宿主里开嵌套消息泵
/// —— 而常驻回调就在 tao 的事件循环里跑，重入会再进一遍循环闭包（VM 的 `&mut`
/// 会被重入别名），风险远大于收益。所以做成：**传了回调 ⇒ 结果（一段 JSON 文本）
/// 之后作为单独一拍交给宿主函数**；不传回调 = 只执行不看结果（返回是否已发起）。
///
/// 结果文本形如 `{"成功":true,"结果":…}` / `{"成功":false,"错误":"…"}`。
/// `脚本` 当**表达式或语句**都行（用 `(0, eval)` 跑，返回它的完成值；
/// `undefined` 归一成 `null`）。
pub fn 评估JS(
    窗号: u64,
    脚本: &str,
    回调: Option<crate::Val>,
) -> Result<bool, String> {
    let 号 = 解析号(窗号);
    let 在 = 网们.with(|c| c.borrow().contains_key(&号));
    if !在 {
        return Err(format!(
            "窗口 {号} 已经不在了（没开 / 已经关了），评估JS 没法执行"
        ));
    }
    // 包一层：把异常变成 `{成功:false, 错误:…}`（WebView2 的 ExecuteScript 对
    // 未捕获异常不回错误；自己 catch 才能在三个平台都一样）。
    let 包装 = format!(
        "(function(){{ try {{ var v = (0, eval)({}); return {{ \"成功\": true, \"结果\": (v === undefined ? null : v) }}; }} catch (e) {{ return {{ \"成功\": false, \"错误\": String((e && e.message) || e) }}; }} }})()",
        js文本(脚本)
    );
    match 回调 {
        None => {
            let r: Result<(), String> = 网们.with(|c| match c.borrow().get(&号) {
                Some(w) => w
                    .evaluate_script(&包装)
                    .map_err(|e| format!("评估JS 送不进页面：{e}")),
                None => Err(format!("窗口 {号} 已经不在了")),
            });
            r?;
            Ok(true)
        }
        Some(f) => {
            let 请求号 = {
                static 序: std::sync::atomic::AtomicU64 =
                    std::sync::atomic::AtomicU64::new(1);
                序.fetch_add(1, Ordering::Relaxed)
            };
            评估回调.with(|c| {
                c.borrow_mut().insert(请求号, f);
            });
            let r: Result<(), String> = 网们.with(|c| match c.borrow().get(&号) {
                Some(w) => w
                    .evaluate_script_with_callback(&包装, move |结果| {
                        // 回调可能在平台自己的线程上被调（Windows 是 UI 线程）——
                        // 一律发事件回主线程，由 `等` 的循环调宿主函数。
                        if let Ok(代) = 取代理() {
                            let _ = 代.send_event(事件::评估结果(号, 请求号, 结果));
                        }
                    })
                    .map_err(|e| format!("评估JS 送不进页面：{e}")),
                None => Err(format!("窗口 {号} 已经不在了")),
            });
            if let Err(e) = r {
                评估回调.with(|c| {
                    c.borrow_mut().remove(&请求号);
                });
                return Err(e);
            }
            Ok(true)
        }
    }
}
