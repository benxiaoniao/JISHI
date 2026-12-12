//! 自研安装向导（M200 起；**M288 改成多页**）：**不依赖 Inno** 的图形界面。
//!
//! ## 为什么复用 `native_window` 而不是自己起 tao/wry
//!
//! 窗口 + 事件循环 + WebView 这套东西，项目里已经有一份经过 M174/M178 验证的
//! 实现（含 Windows 上 WebView2 用户数据目录那个坑：默认落在 exe 旁边，
//! 装到 Program Files 时就起不来）。安装器再写一遍，等于把那些坑重踩一次，
//! 而且**两边会各自修**。
//!
//! 所以只借底层，界面和协议归安装器：`native_window::设外部处理器` 是唯一的洞
//! （语言侧永远是 `None`，见那里的说明）。
//!
//! ## M288：单页 → 多页
//!
//! 页序（`许可` 只在包里有协议文本时才出现）：
//!
//! ```text
//! 欢迎 → [许可] → 组件与任务 → 安装位置 → 安装中 → 完成
//! ```
//!
//! 🔴 **每页的默认值必须与静默安装一致**（判据盯着）：用户在界面上什么都不改、
//!    直接点「安装」，装出来的结果要等于 `setup.exe /S` 装出来的结果。
//!    这一条不是洁癖 —— 两套默认值意味着「同一台机器上，点鼠标装的和脚本装的
//!    不一样」，出了问题谁也复现不了。
//!
//! ## 🔴 页面里的 JS 标识符一律 ASCII
//!
//! 以前叫 `window.__安装` / `收到` / `进度`。M288 加英文界面之后，
//! 判据要断言「`--语言 en` 的页面里没有一个中文字符」—— 中文标识符会让那条
//! 判据永远红（而且它测的本来是**用户看得见的字**）。顺手全改成 ASCII。
//!
//! ## 自动化（`JISHI_SETUP_AUTO`）
//!
//! `JISHI_SETUP_AUTO=<目录>[|path][|desk][|all][|组=名字][|不装=a,b][|lang=zh|en]`
//!
//! 判据要能跑完**整条 UI 路径**。做法是页面**真的点一下**那个按钮（不是绕过 UI
//! 直接调安装），所以「按钮 → IPC → 安装」这整段也在判据覆盖里。
//!
//! ⚠️ **机器上没有 WebView2 时**（Win7 / 精简系统 / 被组策略禁掉）：
//! `打开` 会失败，返回 `结局::开不了窗`，主程序弹一句「请用 /S 静默安装」。

use std::path::{Path, PathBuf};
use std::sync::Mutex;

use crate::形态;
use crate::语言;

/// 用户的选择 + 装的结果 —— 页面与主线程之间就靠这一个槽。
struct 槽 {
    选择: Option<选择>,
    结果: Option<Result<(), String>>,
}

static 共享: Mutex<槽> = Mutex::new(槽 {
    选择: None,
    结果: None,
});

/// 用户在向导里做的选择。
#[derive(Debug, Clone)]
pub struct 选择 {
    pub 目录: PathBuf,
    pub 档: 形态::档,
    pub 加PATH: bool,
    pub 要桌面: bool,
    pub 要开始菜单: bool,
    /// 勾掉的组件前缀（不落盘）
    pub 跳过前缀: Vec<String>,
    /// 开始菜单里套的文件夹名（空 = 直接放「所有程序」下）
    pub 菜单组: String,
}

/// 打包好的「这个包/这台机器」的事实 —— 向导只读它，不去翻包。
#[derive(Debug, Clone, Default)]
pub struct 概况 {
    /// 界面上显示的名字（清单里的 `显示名`）
    pub 名字: String,
    pub 版本: String,
    pub 字节数: i64,
    pub 默认目录: PathBuf,
    /// 这台机器上已装的版本（`None` = 全新安装）
    pub 已装: Option<String>,
    /// 包里的许可协议全文（`None` = 不显示许可页）
    pub 许可: Option<String>,
    /// `(名字, 说明, 默认勾选, 前缀)` —— 空 = 不显示组件页
    pub 组件: Vec<(String, String, bool, String)>,
    pub 菜单组: String,
    /// 这次默认装哪一档（升级时 = 原来那一档）
    pub 档: 形态::档,
    /// 另一档已装的目录（`Some` ⇒ 要在界面上说「两档不能并存」）
    pub 另一档: Option<String>,
}

/// 向导的结局。
pub enum 结局 {
    取消,
    装好,
    失败(String),
    开不了窗(String),
}

/// 后台线程要执行的那件事：`(选择, 进度回调) -> 结果`。
///
/// `'static`：它会被 `std::thread::spawn` 送到后台线程 —— 捕获住的东西必须是
/// 自己拥有的（`Arc` 之类），不能是借用（借用活不过那个线程）。
pub type 任务 = dyn Fn(&选择, &进度报) -> Result<(), String> + Send + 'static;

/// 进度回调：`(0..=1, 一句话)`。
type 进度报<'a> = dyn Fn(f32, &str) + 'a;

/// 开向导，**阻塞**到装完 / 用户取消。
pub fn 问(概: &概况, 任务: Box<任务>) -> 结局 {
    use jishi_ffi::native_window;

    if let Ok(mut g) = 共享.lock() {
        *g = 槽 {
            选择: None,
            结果: None,
        };
    }

    let 自动 = std::env::var("JISHI_SETUP_AUTO").ok().filter(|s| !s.is_empty());
    let 网页 = 页面(概);

    // 🔴 **`with_html` 直接把页面喂给 WebView**，不走 `file://` 临时文件：
    //    2026-11-14 实测，`file://` 页面只要发一次 IPC，wry 就会在
    //    `Request::builder().uri(Source).unwrap()` 上 panic
    //    （`http::Error(InvalidUri(InvalidFormat))`）——**按钮一点就崩**，
    //    而窗口看起来完全正常（所以「截图能过」不等于「能用」）。
    //    代价：`document.URL` 是 `about:blank`（这个页面不依赖它）。
    let 标题 = format!("{} {}", 语言::取("安装"), 概.名字);
    let 号 = match native_window::打开HTML(&标题, 720.0, 620.0, &网页) {
        Ok(v) => v,
        Err(e) => {
            jishi_ffi::installer::日志(&format!("开窗失败：{e}"));
            return 结局::开不了窗(e);
        }
    };

    // 页面 → 宿主。**在主线程被调**（WebView2 的 IPC 回调就在 UI 线程），
    // 所以这里可以放心开系统对话框、执行脚本、请求关闭。
    let 任务 = Mutex::new(Some(任务));
    let 概2 = 概.clone();
    native_window::设外部处理器(Some(Box::new(move |正文: &str| -> bool {
        // 排查用：`JISHI_SETUP_LOG_IPC=1` 时把每条 IPC 与脚本执行结果写进
        // `安装.log`。「窗口开着、点了没反应」这种毛病，没有这行日志只能靠猜。
        if std::env::var_os("JISHI_SETUP_LOG_IPC").is_some() {
            jishi_ffi::installer::日志(&format!("IPC：{正文}"));
        }
        let Ok(j) = jishi_ffi::json::parse(正文) else {
            return false;
        };
        let 动作 = j.get("action").and_then(|v| v.as_str()).unwrap_or("");
        match 动作 {
            // 系统目录选择框。**必须在主线程调**（IPC 回调就在主线程）——
            // 后台线程开这种模态框在 Windows 上会挂住事件循环。
            "pick" => {
                if let Some(d) = rfd::FileDialog::new()
                    .set_title(&*语言::取("目录.装到哪儿"))
                    .pick_folder()
                {
                    let js = format!(
                        "window.__setup.recv({{\"event\":\"dir\",\"value\":{}}})",
                        引号(&d.display().to_string())
                    );
                    native_window::执行脚本(号, &js);
                }
                true
            }
            // 页面每 250ms 问一次「你在了吗」。为什么用轮询而不是页面 onload 发一次：
            // 宿主是在 `打开()` **之后**才装上处理器的，页面可能已经加载完 ——
            // 那一次就丢了，而窗口是好的、按钮也能点，只有自动化那条路径永远不触发。
            "ready" => {
                let _ = native_window::执行脚本(号, "window.__setup.ready = true;");
                if let Some(值) = &自动 {
                    // 页面自己填表 + **真的点一下**「安装」按钮：
                    // 走的是 onclick → IPC → 安装，和用户手点完全同一条路。
                    let mut 目录 = String::new();
                    let (mut path, mut desk, mut all) = (false, false, false);
                    let (mut 组, mut 不装) = (String::new(), String::new());
                    for (i, 片) in 值.split('|').enumerate() {
                        if i == 0 {
                            目录 = 片.to_string();
                        } else if 片 == "path" {
                            path = true;
                        } else if 片 == "desk" {
                            desk = true;
                        } else if 片 == "all" {
                            all = true;
                        } else if let Some(v) = 片.strip_prefix("组=") {
                            组 = v.to_string();
                        } else if let Some(v) = 片.strip_prefix("不装=") {
                            不装 = v.to_string();
                        }
                    }
                    let js = format!(
                        "window.__setup.auto({{dir:{}, path:{}, desk:{}, all:{}, group:{}, skip:{}}});",
                        引号(&目录),
                        path,
                        desk,
                        all,
                        引号(&组),
                        引号(&不装),
                    );
                    native_window::执行脚本(号, &js);
                }
                true
            }
            "install" => {
                let 目录 = j
                    .get("dir")
                    .and_then(|v| v.as_str())
                    .unwrap_or("")
                    .trim()
                    .to_string();
                if 目录.is_empty() {
                    let _ = native_window::执行脚本(
                        号,
                        &format!(
                            "window.__setup.recv({{\"event\":\"error\",\"value\":{}}})",
                            引号(&语言::取("先选目录"))
                        ),
                    );
                    return true;
                }
                let 档 = if j.get("all").and_then(|v| v.as_bool()).unwrap_or(false) {
                    形态::档::所有用户
                } else {
                    形态::档::每用户
                };
                let 跳过: Vec<String> = j
                    .get("skip")
                    .and_then(|v| v.as_array())
                    .map(|a| {
                        a.iter()
                            .filter_map(|x| x.as_str().map(|s| s.to_string()))
                            .collect()
                    })
                    .unwrap_or_default();
                let 菜单组 = j
                    .get("group")
                    .and_then(|v| v.as_str())
                    .unwrap_or("")
                    .trim()
                    .to_string();
                if let Ok(mut g) = 共享.lock() {
                    // 双击两下「安装」不该装两遍（页面也会 disable 按钮，
                    // 但两条 IPC 可能都在 disable 之前就发出去了）
                    if g.选择.is_some() {
                        return true;
                    }
                    g.选择 = Some(选择 {
                        目录: PathBuf::from(目录),
                        档,
                        加PATH: j.get("path").and_then(|v| v.as_bool()).unwrap_or(false),
                        要桌面: j.get("desk").and_then(|v| v.as_bool()).unwrap_or(false),
                        要开始菜单: j.get("menu").and_then(|v| v.as_bool()).unwrap_or(true),
                        跳过前缀: 跳过,
                        菜单组,
                    });
                }
                let 选 = {
                    let g = 共享.lock().ok();
                    g.and_then(|x| x.选择.clone())
                };
                let Some(选) = 选 else { return true };
                let Some(任务) = 任务.lock().ok().and_then(|mut g| g.take()) else {
                    return true;
                };
                let _ = native_window::执行脚本(号, "window.__setup.start();");
                // 装 —— **后台线程**（见模块文档：主线程装 = 窗口未响应）
                let 号2 = 号;
                let 概3 = 概2.clone();
                std::thread::spawn(move || {
                    let 进度 = |x: f32, s: &str| {
                        // 记一行：界面是不是真在动，事后只能靠日志看
                        // （截图只能证明「某一刻」，证明不了「走完了整条」）。
                        jishi_ffi::installer::日志(&format!("进度 {:3.0}% {s}", x * 100.0));
                        native_window::后台执行脚本(
                            号2,
                            &format!("window.__setup.progress({x}, {});", 引号(s)),
                        );
                    };
                    let r = 任务(&选, &进度);
                    let 错 = match &r {
                        Ok(()) => None,
                        Err(e) => Some(e.clone()),
                    };
                    if let Ok(mut g) = 共享.lock() {
                        g.结果 = Some(r);
                    }
                    match 错 {
                        None => {
                            // 让「✓ 装好了」停一下再关窗 —— 立刻消失用户会以为崩了
                            let _ = native_window::后台执行脚本(
                                号2,
                                &format!(
                                    "window.__setup.ok({}, {});",
                                    引号(&语言::取("装好了")),
                                    引号(&format!("{} {}", 概3.名字, 概3.版本))
                                ),
                            );
                            std::thread::sleep(std::time::Duration::from_millis(1200));
                            native_window::请求关闭(号2, false);
                        }
                        Some(e) => {
                            // 失败**不关窗**：用户得看见原因。按钮变成「关闭」。
                            let _ = native_window::后台执行脚本(
                                号2,
                                &format!("window.__setup.fail({});", 引号(&e)),
                            );
                        }
                    }
                });
                true
            }
            // 「取消」与「关闭」是同一个动作：还没装 = 取消；装完失败 = 关窗。
            "cancel" | "close" => {
                let _ = native_window::请求关闭(号, false);
                true
            }
            _ => false,
        }
    })));

    jishi_ffi::installer::日志(&format!("向导窗口已开：{号}（内嵌页面）"));
    // `等()` 阻塞到**所有**窗口关掉。安装器进程里只会开这一个。
    native_window::等简();
    jishi_ffi::installer::日志("向导窗口已关（等() 返回）");
    native_window::设外部处理器(None);

    let (选过, 结果) = match 共享.lock() {
        Ok(mut g) => (g.选择.take().is_some(), g.结果.take()),
        Err(_) => (false, None),
    };
    match (选过, 结果) {
        (false, _) => 结局::取消,
        (true, Some(Ok(()))) => 结局::装好,
        (true, Some(Err(e))) => 结局::失败(e),
        // 选了但结果还没填上 —— 只可能是窗口在安装途中被强杀（任务管理器）
        (true, None) => 结局::失败(语言::取("错.窗口被杀").to_string()),
    }
}

/// JSON 字符串字面量（带引号、转义）。
fn 引号(s: &str) -> String {
    let mut out = String::with_capacity(s.len() + 2);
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
    out
}

pub fn 人类大小(n: i64) -> String {
    const 单位: [&str; 5] = ["B", "KB", "MB", "GB", "TB"];
    let mut v = n as f64;
    let mut i = 0;
    while v >= 1024.0 && i + 1 < 单位.len() {
        v /= 1024.0;
        i += 1;
    }
    if i == 0 {
        format!("{n} B")
    } else {
        format!("{v:.1} {}", 单位[i])
    }
}

fn 转义网页(s: &str) -> String {
    s.replace('&', "&amp;")
        .replace('<', "&lt;")
        .replace('>', "&gt;")
        .replace('"', "&quot;")
}

/// 页数（含条件页）—— 页脚的「第 N 步 / 共 M 步」用。
pub fn 页数(概: &概况) -> usize {
    let mut n = 5; // 欢迎 / 组件与任务 / 位置 / 安装中 / 完成
    if 概.许可.is_some() {
        n += 1;
    }
    n
}

/// 这次是不是**往低版本装**（决定要不要多一页确认）。
fn 是降级(概: &概况) -> bool {
    match &概.已装 {
        Some(旧) => jishi_ffi::installer::比版本(&概.版本, 旧) == std::cmp::Ordering::Less,
        None => false,
    }
}

pub fn 页面(概: &概况) -> String {
    let 升级说明 = match &概.已装 {
        Some(旧) => 语言::取("升级.说明")
            .replace("{{旧}}", &转义网页(旧))
            .replace("{{新}}", &转义网页(&概.版本)),
        None => String::new(),
    };
    // 许可页：`<pre>` 里原样显示（换行是协议的一部分），**不做 Markdown**
    let 许可区 = match &概.许可 {
        Some(文) => format!(
            r#"<div class="pane" data-pane="license">
      <h2>{{{{页.许可}}}}</h2>
      <p class="sub">{{{{许可.说明}}}}</p>
      <pre class="license">{}</pre>
      <div class="row"><label><input type="radio" name="lic" id="lic-ok" value="ok"> {{{{许可.接受}}}}</label></div>
      <div class="row"><label><input type="radio" name="lic" id="lic-no" value="no" checked> {{{{许可.不接受}}}}</label></div>
      <div class="hint">{{{{许可.必须接受}}}}</div>
    </div>"#,
            转义网页(文)
        ),
        None => String::new(),
    };
    let 组件区 = if 概.组件.is_empty() {
        String::new()
    } else {
        let mut 行 = String::new();
        for (i, (名, 说明, 默认, 前缀)) in 概.组件.iter().enumerate() {
            行.push_str(&format!(
                r#"<div class="row"><label><input type="checkbox" class="comp" data-i="{}" data-pre="{}" {}> {}<span class="hint2">{}</span></label></div>"#,
                i,
                转义网页(前缀),
                if *默认 { "checked" } else { "" },
                转义网页(名),
                转义网页(说明)
            ));
        }
        format!(
            r#"<div class="grp">{{{{组件.组}}}}</div>
      <div class="hint">{{{{组件.说明}}}}</div>
      {行}"#
        )
    };
    let 互斥提示 = match &概.另一档 {
        Some(目录) => format!(
            r#"<div class="warn">{}</div>"#,
            语言::取("档.已装另一个")
                .replace("{{名字}}", &转义网页(&概.名字))
                .replace("{{旧}}", &转义网页(目录))
        ),
        None => String::new(),
    };
    let 所有用户目录 = 形态::默认目录(&概.名字, 形态::档::所有用户)
        .display()
        .to_string();
    let 步 = |n: usize| {
        语言::取("第几步")
            .to_string()
            .replace("{0}", &n.to_string())
            .replace("{1}", &页数(概).to_string())
    };
    // 欢迎页的步号固定是 1；其余页的步号在 JS 里算（页序随「有没有许可」变）
    语言::填(
        模板,
        &[
            ("名字", 转义网页(&概.名字)),
            ("版本", 转义网页(&概.版本)),
            ("大小", 人类大小(概.字节数)),
            ("默认目录", 转义网页(&概.默认目录.display().to_string())),
            // 空 = 直接放在「开始菜单 → 所有程序」下面（老行为，不多套一层）
            ("默认菜单组", 转义网页(&概.菜单组)),
            ("所有用户目录", 转义网页(&所有用户目录)),
            // 🔴 **写进 `<script>` 的路径必须按 JS 字面量转义**（M288 收口时逮到的真 bug）：
            //    上面那个是给 HTML 用的；脚本里 `var ALL_DIR = "C:\Users\…"` 会被 JS
            //    当成 `\U` 这种**非法转义**，整个 `<script>` 直接 SyntaxError ——
            //    窗口照开、页面照显示，但**一个按钮都不work**（`ready` 也不发，
            //    `JISHI_SETUP_AUTO` 更不会触发），看起来只是「卡住了」。
            ("所有用户目录JS", 引号(&所有用户目录)),
            // M289：往低版本装要单独确认一页（默认停在「不装」）
            (
                "降级默认",
                if 是降级(概) { "true" } else { "false" }.to_string(),
            ),
            ("旧版本JS", 引号(概.已装.as_deref().unwrap_or(""))),
            ("新版本JS", 引号(&概.版本)),
            ("升级说明", 升级说明),
            ("许可区", 许可区),
            ("组件区", 组件区),
            ("互斥提示", 互斥提示),
            ("步", 步(1)),
            ("页数", 页数(概).to_string()),
            (
                "许可默认",
                if 概.许可.is_some() { "true" } else { "false" }.to_string(),
            ),
            (
                "组件默认",
                if 概.组件.is_empty() { "false" } else { "true" }.to_string(),
            ),
            (
                "所有用户默认",
                if 概.档 == 形态::档::所有用户 {
                    "true"
                } else {
                    "false"
                }
                .to_string(),
            ),
            ("语言", 语言::现在().代码().to_string()),
        ],
    )
}

const 模板: &str = r#"<!DOCTYPE html>
<html lang="{{语言}}"><head><meta charset="utf-8"><title>{{安装}}</title>
<style>
  :root { color-scheme: light; }
  * { box-sizing: border-box; }
  body { margin:0; height:100vh; display:flex; flex-direction:column;
         font-family:"Microsoft YaHei","PingFang SC",system-ui,sans-serif;
         background:#f5f6f8; color:#1a1a1a; font-size:14px; }
  header { padding:20px 28px 14px; background:#fff; border-bottom:1px solid #e5e7ea; }
  h1 { margin:0 0 4px; font-size:19px; font-weight:600; }
  h2 { margin:0 0 8px; font-size:16px; font-weight:600; }
  .sub { color:#6b7280; font-size:13px; margin:0; }
  main { flex:1; padding:18px 28px; overflow:auto; }
  .pane { display:none; }
  .pane.on { display:block; }
  .card { background:#fff; border:1px solid #e5e7ea; border-radius:10px; padding:16px 18px; }
  .up { margin-top:8px; padding:8px 10px; background:#fff7ed; border:1px solid #fed7aa;
        border-radius:6px; color:#9a3412; font-size:13px; }
  .warn { margin:10px 0; padding:9px 11px; background:#fef2f2; border:1px solid #fecaca;
          border-radius:6px; color:#b91c1c; font-size:13px; }
  .row { display:flex; gap:10px; align-items:center; margin-top:10px; }
  input[type=text] { flex:1; padding:8px 10px; border:1px solid #d1d5db; border-radius:6px;
                     font-size:13px; font-family:inherit; }
  button { padding:8px 16px; border-radius:6px; border:1px solid #d1d5db; background:#fff;
           font-size:13px; font-family:inherit; cursor:pointer; }
  button:hover { background:#f9fafb; }
  button.primary { background:#c0392b; border-color:#c0392b; color:#fff; }
  button.primary:hover { background:#a93226; }
  button:disabled { opacity:.5; cursor:default; }
  footer { padding:12px 28px; background:#fff; border-top:1px solid #e5e7ea;
           display:flex; justify-content:space-between; gap:10px; align-items:center; }
  .steps { color:#9ca3af; font-size:12px; }
  footer .right { display:flex; gap:10px; }
  label { display:flex; gap:8px; align-items:center; cursor:pointer; }
  .grp { font-weight:600; margin-top:16px; }
  .hint { color:#9ca3af; font-size:12px; margin-top:8px; }
  .hint2 { color:#9ca3af; font-size:12px; margin-left:6px; }
  .err { color:#b91c1c; font-size:13px; margin-top:10px; min-height:18px; white-space:pre-wrap; }
  pre.license { max-height:240px; overflow:auto; background:#fafafa; border:1px solid #e5e7ea;
                border-radius:6px; padding:10px 12px; font-size:12px; line-height:1.5;
                white-space:pre-wrap; word-break:break-word; margin:0; }
  #bar { height:8px; width:0%; background:#c0392b; border-radius:99px;
         transition:width .18s ease-out; }
  .barwrap { height:8px; background:#e5e7eb; border-radius:99px; overflow:hidden; margin-top:14px; }
  .ok { color:#15803d; font-weight:600; }
  .scope { border:1px solid #e5e7ea; border-radius:8px; padding:12px 14px; background:#fff; }
</style></head><body>
<header>
  <h1>{{安装}} {{名字}} {{版本}}</h1>
  <p class="sub">{{大小}}</p>
  {{升级说明}}
</header>
<main>
  <div class="card">
    {{互斥提示}}
    <div class="pane on" data-pane="welcome">
      <h2>{{页.欢迎}}</h2>
      <p class="sub">{{欢迎.副标题}}</p>
      <div class="hint">{{欢迎.提示}}</div>
    </div>
    {{许可区}}
    <div class="pane" data-pane="components">
      <h2>{{页.组件}}</h2>
      {{组件区}}
      <div class="grp">{{任务.组}}</div>
      <div class="row"><label><input type="checkbox" id="menu" checked> {{任务.开始菜单}}</label></div>
      <div class="row"><label><input type="checkbox" id="desk"> {{任务.桌面}}</label></div>
      <div class="row"><label><input type="checkbox" id="path"> {{任务.PATH}}</label></div>
    </div>
    <div class="pane" data-pane="place">
      <h2>{{页.目录}}</h2>
      <div class="grp">{{档.说明}}</div>
      <div class="row"><label><input type="radio" name="scope" id="scope-user" value="user"> {{档.每用户}}</label></div>
      <div class="row"><label><input type="radio" name="scope" id="scope-all" value="all"> {{档.所有用户}}</label></div>
      <div class="hint" id="scope-hint">{{目录.免管理员}}</div>
      <div class="grp">{{目录.装到哪儿}}</div>
      <div class="row">
        <input id="dir" type="text" value="{{默认目录}}" spellcheck="false">
        <button id="browse">{{浏览}}</button>
      </div>
      <div class="grp">{{目录.开始菜单夹}}</div>
      <div class="row"><input id="group" type="text" value="{{默认菜单组}}" spellcheck="false"></div>
      <div class="hint">{{目录.开始菜单夹提示}}</div>
    </div>
    <div class="pane" data-pane="downgrade">
      <h2>{{页.降级}}</h2>
      <p class="sub">{{降级.说明}}</p>
      <div class="warn" id="downgrade-warn"></div>
      <div class="hint">{{降级.后果}}</div>
    </div>
    <div class="pane" data-pane="progress">
      <h2 id="ptitle">{{安装中.标题}}</h2>
      <div class="barwrap"><div id="bar"></div></div>
      <div id="phase" class="hint">{{准备中}}</div>
      <div class="hint">{{安装中.不要关}}</div>
    </div>
    <div class="pane" data-pane="done">
      <h2 class="ok" id="doneTitle">{{页.完成}}</h2>
      <p class="sub">{{完成.副标题}}</p>
      <div class="hint">{{完成.去哪儿}}</div>
    </div>
    <div class="err" id="err"></div>
  </div>
</main>
<footer>
  <div class="steps" id="steps">{{步}}</div>
  <div class="right">
    <button id="back">{{上一步}}</button>
    <button id="cancel">{{取消}}</button>
    <button id="next" class="primary">{{下一步}}</button>
  </div>
</footer>
<script>
  var $ = function (id) { return document.getElementById(id); };
  var HAS_LICENSE = {{许可默认}};
  var HAS_COMPONENTS = {{组件默认}};
  var DEFAULT_ALL = {{所有用户默认}};
  var ALL_DIR = {{所有用户目录JS}};
  // M289: a downgrade asks once, on its own step (default answer: do not install).
  var HAS_DOWNGRADE = {{降级默认}};
  var OLD_VER = {{旧版本JS}};
  var NEW_VER = {{新版本JS}};

  function send(o) {
    var s = JSON.stringify(o);
    if (window.ipc && window.ipc.postMessage) window.ipc.postMessage(s);
  }

  // Page order: welcome -> [license] -> components -> place -> progress -> done
  var ORDER = ["welcome"];
  if (HAS_LICENSE) ORDER.push("license");
  ORDER.push("components", "place", "progress", "done");
  // Downgrade confirmation sits between "place" and "progress": we only stop the
  // user when they press Install. Same intent as `--allow-downgrade` on the silent path.
  if (HAS_DOWNGRADE) ORDER.splice(ORDER.indexOf("progress"), 0, "downgrade");
  var at = 0;

  function total() { return ORDER.length; }
  function cur() { return ORDER[at]; }

  function render() {
    var panes = document.querySelectorAll(".pane");
    for (var i = 0; i < panes.length; i++) {
      panes[i].className = panes[i].getAttribute("data-pane") === cur() ? "pane on" : "pane";
    }
    $("steps").textContent = (at + 1) + " / " + total();
    $("back").style.display = (at === 0 || cur() === "progress" || cur() === "done") ? "none" : "";
    $("cancel").style.display = (cur() === "progress" || cur() === "done") ? "none" : "";
    var next = $("next");
    next.style.display = (cur() === "progress") ? "none" : "";
    if (cur() === "done") { next.textContent = "{{关闭}}"; }
    else if (cur() === "place") { next.textContent = "{{安装}}"; }
    else if (cur() === "downgrade") { next.textContent = "{{降级.仍要}}"; }
    else { next.textContent = "{{下一步}}"; }
    $("err").textContent = "";
  }

  function downgradeHint() {
    var el = $("downgrade-warn");
    if (el) { el.textContent = OLD_VER + " → " + NEW_VER; }
  }

  function scopeHint() {
    if ($("scope-all").checked) {
      $("dir").value = ALL_DIR;
      $("scope-hint").textContent = "{{目录.要管理员}}".replace("{0}", ALL_DIR);
    } else {
      $("scope-hint").textContent = "{{目录.免管理员}}";
    }
  }

  function collect() {
    var skip = [];
    var boxes = document.querySelectorAll("input.comp");
    for (var i = 0; i < boxes.length; i++) {
      if (!boxes[i].checked) skip.push(boxes[i].getAttribute("data-pre"));
    }
    return {
      dir: $("dir").value.trim(),
      all: $("scope-all").checked,
      group: $("group").value.trim(),
      menu: $("menu").checked,
      desk: $("desk").checked,
      path: $("path").checked,
      skip: skip
    };
  }

  window.__setup = {
    ready: false,
    recv: function (t) {
      var d; try { d = typeof t === "string" ? JSON.parse(t) : t; } catch (e) { return; }
      if (d.event === "dir") $("dir").value = d.value;
      if (d.event === "error") $("err").textContent = d.value;
    },
    auto: function (o) {
      if (o.dir) $("dir").value = o.dir;
      if (o.all) { $("scope-all").checked = true; $("scope-user").checked = false; }
      if (o.group) $("group").value = o.group;
      $("path").checked = !!o.path;
      $("desk").checked = !!o.desk;
      if (o.skip) {
            var want = String(o.skip).split(",");
        var boxes = document.querySelectorAll("input.comp");
        for (var i = 0; i < boxes.length; i++) {
          var pre = boxes[i].getAttribute("data-pre");
          for (var k = 0; k < want.length; k++) {
            if (want[k] && pre === want[k]) boxes[i].checked = false;
          }
        }
      }
      scopeHint();
      // Click through to "Install" for real (not by bypassing the UI)
      while (cur() !== "place") {
        if (cur() === "license") {
          $("lic-ok").checked = true;
          $("lic-no").checked = false;
        }
        at++; render();
      }
      $("next").click();
    },
    start: function () {
      at = ORDER.indexOf("progress"); render();
      $("err").textContent = "";
    },
    progress: function (x, s) {
      $("bar").style.width = Math.max(2, Math.min(100, x * 100)).toFixed(1) + "%";
      $("phase").textContent = s;
    },
    ok: function (msg, ver) {
      at = ORDER.indexOf("done"); render();
      $("bar").style.width = "100%";
      $("doneTitle").textContent = "✓ " + msg;
      $("phase").textContent = "";
    },
    fail: function (e) {
      $("ptitle").textContent = "{{没装上}}";
      $("phase").textContent = "";
      $("err").textContent = e;
      $("cancel").style.display = "";
      $("cancel").textContent = "{{关闭}}";
      $("cancel").onclick = function () { send({action: "close"}); };
    }
  };

  $("browse").onclick = function () { send({action: "pick"}); };
  $("scope-user").onchange = scopeHint;
  $("scope-all").onchange = scopeHint;
  $("cancel").onclick = function () { send({action: "cancel"}); };
  $("back").onclick = function () { if (at > 0) { at--; render(); } };
  $("next").onclick = function () {
    if (cur() === "done") { send({action: "close"}); return; }
    if (cur() === "license" && !$("lic-ok").checked) {
      $("err").textContent = "{{许可.必须接受}}";
      return;
    }
    if (cur() === "place" && HAS_DOWNGRADE) { at = ORDER.indexOf("downgrade"); render(); return; }
    if (cur() !== "place" && cur() !== "downgrade") { at++; render(); return; }
    var c = collect();
    if (!c.dir) { $("err").textContent = "{{先选目录}}"; return; }
    $("next").disabled = true;
    $("next").textContent = "{{正在安装}}";
    send({action: "install", dir: c.dir, all: c.all, group: c.group,
           menu: c.menu, desk: c.desk, path: c.path, skip: c.skip});
  };

  if (DEFAULT_ALL) { $("scope-all").checked = true; $("scope-user").checked = false; }
  scopeHint();
  downgradeHint();
  render();

  // Handshake: the host installs its handler only *after* opening the window,
  // so a one-shot onload may fire too early (that message would be lost and only
  // the automation path would never trigger).
  (function handshake() {
    if (window.__setup.ready) return;
    send({action: "ready"});
    setTimeout(handshake, 250);
  })();
</script></body></html>"#;
