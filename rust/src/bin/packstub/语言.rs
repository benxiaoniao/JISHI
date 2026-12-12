//! 安装器文案的**语言包**（M288b）：zh-CN / en-US。
//!
//! ## 为什么是「键 → 两种译文」的一张表，而不是两个语言文件
//!
//! 两个文件（`zh.ini` / `en.ini`）看着更像 Inno 的 `.isl`，但它有两个毛病：
//!
//! 1. **缺一个键只在跑到那一刻才发现** —— 用户在某个分支上撞见空字符串，
//!    而我们连「少了一句」都不知道。一张三列的表（键 / 中文 / English）
//!    把「缺译」变成**编译期就能数出来**的事。
//! 2. 文件要跟着 exe 走（安装器是**自解压单文件**，没有旁边放 ini 的地方），
//!    最后还是得塞进二进制 —— 那不如一开始就是表。
//!
//! ## 🔴 两条不许破的规矩
//!
//! - **只译界面与提示**。产品名（「基石」/ 包清单里的 `显示名`）、安装目录
//!   （`jishi`）、注册表键名、ProgID **一律不翻译** —— 它们跟着语言变的话，
//!   快捷方式名与路径一起变，**升级识别就断**（M283 那类坑的翻版）。
//! - **缺键要看得见**。找不到的键返回 `⟦缺键:xxx⟧`，**绝不回退英文** ——
//!   「静默回退」是本项目最忌讳的那种失败（M276 的教训：看着成功、其实是另一件事）。
//!   判据 `test_m288` 会逐条核「模板里的占位符都在表里」与「两种语言都不为空」。
//!
//! ## 怎么用
//!
//! ```ignore
//! 语言::选("en")?;          // 早于一切输出：装什么语言
//! println!("{}", 语言::取("已装好"));   // 取一条
//! let 网页 = 语言::填(&模板);            // 把 {{键}} 全填上
//! ```

use std::borrow::Cow;
use std::sync::atomic::{AtomicU8, Ordering};

/// 当前语言。`0` = 中文（默认），`1` = English。
static 当前: AtomicU8 = AtomicU8::new(0);

#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum 语 {
    中,
    英,
}

impl 语 {
    pub fn 代码(self) -> &'static str {
        match self {
            语::中 => "zh-CN",
            语::英 => "en-US",
        }
    }
}

pub fn 现在() -> 语 {
    if 当前.load(Ordering::Relaxed) == 1 {
        语::英
    } else {
        语::中
    }
}

pub fn 定(语: 语) {
    当前.store(
        match 语 {
            语::中 => 0,
            语::英 => 1,
        },
        Ordering::Relaxed,
    );
}

/// 从命令行取值（`zh` / `en` / `auto`）。`auto` = 跟系统界面语言。
///
/// 不认识的写法返回 `None`，调用方**报错退出**（退出码 2）——
/// 静默按中文处理会让「我明明说了 en」变成一个查不出来的问题。
pub fn 选(值: &str) -> Option<语> {
    match 值.trim().to_ascii_lowercase().as_str() {
        "zh" | "zh-cn" | "cn" | "中文" => Some(语::中),
        "en" | "en-us" | "english" => Some(语::英),
        "auto" => Some(系统语言()),
        _ => None,
    }
}

/// 系统界面语言是中文吗（`auto` 用）。
#[cfg(windows)]
fn 系统语言() -> 语 {
    #[link(name = "kernel32")]
    extern "system" {
        fn GetUserDefaultUILanguage() -> u16;
    }
    // LANGID 低 10 位是「主语言」。`LANG_CHINESE = 0x04`
    // （0x0804 简中 / 0x0404 繁中 / 0x0C04 港中 都落在这里）。
    let id = unsafe { GetUserDefaultUILanguage() };
    if id & 0x3FF == 0x04 {
        语::中
    } else {
        语::英
    }
}

#[cfg(not(windows))]
fn 系统语言() -> 语 {
    let 环 = std::env::var("LANG").unwrap_or_default().to_lowercase();
    if 环.starts_with("zh") {
        语::中
    } else if 环.is_empty() {
        语::中
    } else {
        语::英
    }
}

/// 一条文案。缺键给**看得见**的占位符（见模块文档第二条）。
pub fn 取(键: &str) -> Cow<'static, str> {
    match 查(键) {
        Some((中, 英)) => Cow::Borrowed(match 现在() {
            语::中 => 中,
            语::英 => 英,
        }),
        None => Cow::Owned(format!("⟦缺键:{键}⟧")),
    }
}

fn 查(键: &str) -> Option<(&'static str, &'static str)> {
    for (k, 中, 英) in 表.iter() {
        if *k == 键 {
            return Some((中, 英));
        }
    }
    None
}

/// `取` 的 `&'static str` 版（`format!` 里少一次 `Cow` 展开）。
pub fn 文(键: &str) -> Cow<'static, str> {
    取(键)
}

/// 把模板里的 `{{键}}`（表里的文案）与 `{{变量}}` 一起填上。
///
/// 🔴 **为什么动态值也走 `{{…}}`**：模板里有 CSS（`body { margin:0 }`），
///    单花括号替换会把样式表撕掉。占位符统一成双花括号，就没有这个问题。
///    表里的键先填，再填调用方给的变量 —— 两边的名字不重名（判据盯着）。
pub fn 填(模板: &str, 变量: &[(&str, String)]) -> String {
    // 🔴 **先记下模板里原本有哪些占位符**：译文自己也可能带 `{{…}}`
    //（`{{升级.说明}}` 里就有 `{{旧}}`/`{{新}}`），事后一律扫一遍会把它们撕了。
    let 原占 = 占位符们(模板);
    let mut s = 模板.to_string();
    for (k, _, _) in 表.iter() {
        let 占 = format!("{{{{{k}}}}}");
        if s.contains(&占) {
            s = s.replace(&占, &取(k));
        }
    }
    for (k, v) in 变量 {
        let 占 = format!("{{{{{k}}}}}");
        if s.contains(&占) {
            s = s.replace(&占, v);
        }
    }
    // 🔴 **再填一遍文案**：变量自己的值里也可能带占位符
    //（`{{组件区}}` 展开出来的每一行都写着 `{{组件.组}}`）—— 只填一遍的话，
    // 那些键会原样漏到界面上（实测：英文页面里就漏了 7 个）。
    for (k, _, _) in 表.iter() {
        let 占 = format!("{{{{{k}}}}}");
        if s.contains(&占) {
            s = s.replace(&占, &取(k));
        }
    }
    // 模板里写了、但表与变量里都没有的键（写错名字）：**不许原样漏给用户看** ——
    // `{{xx}}` 出现在界面上，用户只会以为这个程序坏了。
    for 键 in 原占 {
        if 查(&键).is_some() || 变量.iter().any(|(k, _)| *k == 键) {
            continue;
        }
        s = s.replace(&format!("{{{{{键}}}}}"), &format!("⟦缺键:{键}⟧"));
    }
    s
}

/// 模板里出现的每个 `{{键}}` —— 判据用（核「都在表里」）。
pub fn 占位符们(模板: &str) -> Vec<String> {
    let mut out = Vec::new();
    let 字: Vec<char> = 模板.chars().collect();
    let mut i = 0;
    while i + 1 < 字.len() {
        if 字[i] == '{' && 字[i + 1] == '{' {
            let mut j = i + 2;
            let mut 名 = String::new();
            while j + 1 < 字.len() && !(字[j] == '}' && 字[j + 1] == '}') {
                名.push(字[j]);
                j += 1;
            }
            if j + 1 < 字.len() {
                out.push(名);
                i = j + 2;
                continue;
            }
        }
        i += 1;
    }
    out
}

/// 表：`(键, 中文, English)`。
///
/// 🔴 **`English` 一栏里不许出现中文字符**（产品名除外）——
///    判据 `test_m288` 逐条盯着；这一条比「译得好不好」重要，因为
///    「中文混进英文界面」正是半调子本地化最典型的样子。
pub const 表: &[(&str, &str, &str)] = &[
    // ---- 通用按钮 / 状态 ----
    ("安装", "安装", "Install"),
    ("取消", "取消", "Cancel"),
    ("上一步", "上一步", "Back"),
    ("下一步", "下一步", "Next"),
    ("继续", "继续", "Continue"),
    ("关闭", "关闭", "Close"),
    ("完成", "完成", "Finish"),
    ("浏览", "浏览…", "Browse…"),
    ("正在安装", "正在安装…", "Installing…"),
    ("准备中", "准备中…", "Preparing…"),
    ("等等", "请稍候", "Please wait"),
    ("先选目录", "先选一个安装目录", "Choose an install folder first"),
    ("装好了", "装好了。去开始菜单里找它就能打开。",
     "Done. Find it in the Start menu to open it."),
    ("没装上", "没装上", "Installation failed"),
    // ---- 页标题 ----
    ("页.欢迎", "欢迎", "Welcome"),
    ("页.许可", "许可协议", "License agreement"),
    ("页.组件", "选择组件", "Select components"),
    ("页.目录", "安装位置", "Install location"),
    ("页.安装", "正在安装", "Installing"),
    ("页.完成", "安装完成", "Finished"),
    ("第几步", "第 {0} 步 / 共 {1} 步",
     "Step {0} of {1}"),
    // ---- 欢迎页 ----
    ("欢迎.副标题", "这个向导会把 {{名字}} {{版本}}（约 {{大小}}）装到这台机器上。",
     "This wizard will install {{名字}} {{版本}} (about {{大小}}) on this computer."),
    ("欢迎.提示", "点「下一步」开始。中途想退出，点「取消」就行 —— 那时什么都没改。",
     "Click Next to begin. Cancel at any point and nothing will be changed."),
    // ---- 许可页 ----
    ("许可.说明", "请读完下面的协议。要继续安装，请选「我接受」。",
     "Please read the agreement below. Choose \"I accept\" to continue."),
    ("许可.接受", "我接受这份协议", "I accept the agreement"),
    ("许可.不接受", "我不接受", "I do not accept"),
    ("许可.必须接受", "不接受协议就没法继续。",
     "You must accept the agreement to continue."),
    // ---- 组件页 ----
    ("组件.说明", "勾掉的部分不会被装到盘上（之后想看，重跑一次安装包就行）。",
     "Anything you uncheck is not written to disk (rerun this installer to add it later)."),
    ("组件.组", "组件", "Components"),
    ("任务.组", "顺带做这些", "Additional tasks"),
    ("任务.桌面", "在桌面放一个快捷方式", "Create a desktop shortcut"),
    ("任务.开始菜单", "在开始菜单里放一个快捷方式", "Create a Start menu shortcut"),
    ("任务.PATH", "加进 PATH（新开的终端里能直接敲程序名）",
     "Add to PATH (so the command works in a new terminal)"),
    // ---- 目录页 ----
    ("目录.装到哪儿", "装到哪儿", "Install to"),
    ("档.说明", "装在谁的名下", "Install for"),
    ("档.每用户", "只有我（不需要管理员权限）", "Just me (no administrator rights needed)"),
    ("档.所有用户", "这台机器上的所有人（要管理员权限）",
     "Everyone on this computer (needs administrator rights)"),
    ("档.已装另一个", "这台机器上「{{名字}}」已经装在**另一个档**里（{{旧}}）。两档不能并存 —— 请先卸载那边的，或者这次就装到它原来那一档。",
     "{名字} is already installed for a different scope on this computer ({旧}). The two scopes cannot coexist — uninstall that one first, or install into the same scope."),
    ("目录.开始菜单夹", "开始菜单里的文件夹", "Start menu folder"),
    ("目录.开始菜单夹提示", "留空就直接放在「开始菜单 → 所有程序」下面。",
     "Leave empty to put it directly under Start → All programs."),
    ("目录.免管理员", "装在当前用户下，不需要管理员权限；不想要了就在「设置 → 应用」里卸。",
     "Installed for the current user; no administrator rights needed. Uninstall from Settings → Apps."),
    ("目录.要管理员", "会装到 {0}，装的时候系统会问一次管理员密码（UAC）。",
     "Installs to {0}; Windows will ask for administrator approval (UAC) once."),
    // ---- 安装中 ----
    ("安装中.标题", "正在安装…", "Installing…"),
    ("安装中.不要关", "别关这个窗口，几秒钟就好。",
     "Do not close this window — this only takes a few seconds."),
    // ---- 完成页 ----
    ("完成.副标题", "{名字} {版本} 已经装好了。",
     "{{名字}} {{版本}} has been installed."),
    ("完成.去哪儿", "去开始菜单里找它就能打开；不想要了就在「设置 → 应用」里卸载。",
     "Find it in the Start menu to open it; uninstall it from Settings → Apps."),
    // ---- 升级说明 ----
    ("升级.说明", "这台机器上装着 <b>{{旧}}</b>，这次会把它升到 <b>{{新}}</b>。你放在安装目录里的文件不会被删。",
     "<b>{{旧}}</b> is already installed here; this will upgrade it to <b>{{新}}</b>. Files you put in the install folder are left alone."),
    // ---- 后台进度 ----
    ("进度.检查", "检查已有安装", "Checking the existing installation"),
    ("进度.备份", "备份原安装（装砸了要能还原）", "Backing up the current installation"),
    ("进度.解包", "解包 {0}/{1}", "Extracting {0}/{1}"),
    ("进度.卸载程序", "写卸载程序", "Writing the uninstaller"),
    ("进度.收尾", "收尾", "Finishing up"),
    ("进度.完成", "完成", "Done"),
    ("进度.已最新", "已经是最新版本", "Already up to date"),
    ("提权.等待", "等待管理员授权…", "Waiting for administrator approval…"),
    // ---- 控制台：安装 ----
    ("控制台.已是最新", "已经装的就是 {0} —— 不再重复安装（要重装加 `--重装`）",
     "Version {0} is already installed — nothing to do (use `--reinstall` to force it)."),
    ("控制台.降级拒绝",
     "装着更新的版本「{0}」，这个包是「{1}」—— 默认不往下降级。\n确实要降级：加 `--允许降级`（新版本才有的功能会丢）。",
     "A newer version ({0}) is installed and this package is {1} — downgrading is refused by default.\nTo downgrade anyway, add `--allow-downgrade` (features from the newer version will be lost)."),
    ("控制台.正在装", "{0} → {1}", "{0} → {1}"),
    // 内核（`installer::动作`）给的四个动作名 —— 界面与日志共用一处口径
    ("动作.全新", "全新安装", "Fresh install"),
    ("动作.升级", "从 {0} 升级", "Upgrade from {0}"),
    ("动作.降级", "从 {0} 降级", "Downgrade from {0}"),
    ("动作.相同", "已经是这个版本", "Already this version"),
    ("控制台.清旧文件", "  清掉 {0} 个旧版本才有的文件（你自己的文件不在里面）",
     "  Removed {0} files that only the old version had (your own files are untouched)"),
    ("控制台.清残留", "  清掉 {0} 个上次升级留下的旧文件",
     "  Removed {0} leftovers from the previous upgrade"),
    ("控制台.删旧卸载器1", "  ⚠️ 删掉了旧版 Inno 的卸载器（unins000.exe）——",
     "  ⚠️ Removed the old Inno uninstaller (unins000.exe) —"),
    ("控制台.删旧卸载器2", "     「应用和功能」里会剩一条指向它的旧记录，",
     "     Settings → Apps will keep a stale entry pointing at it,"),
    ("控制台.删旧卸载器3", "     点它只会提示找不到文件（不会再删东西），去系统设置里删掉那条即可。",
     "     which now only reports a missing file (it deletes nothing). Remove that entry by hand."),
    ("控制台.装完", "{0} 完成", "{0} done"),
    ("控制台.关联失败", "⚠️  文件关联没写进去（双击 .jishi 打不开）：{0}",
     "⚠️  File association was not written (double-clicking a .jishi file will not work): {0}"),
    ("控制台.跳过集成", "  没做系统集成：{0}", "  Skipped system integration: {0}"),
    ("控制台.安装到", "安装到：{0}", "Installed to: {0}"),
    ("控制台.文件数", "  共 {0} 个文件", "  {0} files in total"),
    ("控制台.卸载项好", "  已写入卸载项（设置 → 应用 里能卸）",
     "  Registered in Settings → Apps (uninstall from there)"),
    ("控制台.卸载项坏", "  ⚠️ 卸载项没写上：{0}（文件已装好，程序能用）",
     "  ⚠️ Could not register in Settings → Apps: {0} (files are installed, the program works)"),
    ("控制台.开始菜单好", "  开始菜单里有了：{0}", "  Start menu shortcut: {0}"),
    ("控制台.开始菜单坏", "  ⚠️ 开始菜单快捷方式没建成：{0}",
     "  ⚠️ Could not create the Start menu shortcut: {0}"),
    ("控制台.桌面好", "  桌面上也有了", "  Desktop shortcut created"),
    ("控制台.桌面坏", "  ⚠️ 桌面快捷方式没建成：{0}",
     "  ⚠️ Could not create the desktop shortcut: {0}"),
    ("控制台.PATH好", "  已加入 PATH（新开的终端里能直接敲程序名）",
     "  Added to PATH (works in a newly opened terminal)"),
    ("控制台.PATH坏", "  ⚠️ PATH 没改成：{0}", "  ⚠️ Could not update PATH: {0}"),
    ("控制台.完成快捷", "完成：开始菜单里点「{0}」就能打开（引擎 {1} + 程序 {2}）",
     "Done: open it from the Start menu entry \"{0}\" (engine {1} + program {2})"),
    ("控制台.完成入口", "完成：{0}", "Done: {0}"),
    ("控制台.完成无入口", "完成（这个包没标「入口」，去安装目录里找）",
     "Done (this package declares no entry point — look inside the install folder)"),
    // ---- 控制台：卸载 ----
    ("卸载.读不到清单", "读不到「{0}」：{1}（这个目录不是打包装出来的？）",
     "Cannot read \"{0}\": {1} (was this folder produced by `jishi pack`?)"),
    ("卸载.清单解析失败", "清单解析失败：{0}", "Cannot parse the manifest: {0}"),
    ("卸载.完成待重启", "已卸载：{0}（删了 {1} 个文件；还有 {2} 个正在使用中，已安排**重启时**清掉 —— 重启后安装目录会彻底消失）",
     "Uninstalled {0} ({1} files removed; {2} were in use and will be removed on the next restart, after which the folder disappears)"),
    ("卸载.完成", "已卸载：{0}（删了 {1} 个文件）",
     "Uninstalled {0} ({1} files removed)"),
    ("卸载.自己被占用", "  ⚠️ 卸载程序自己被占用，已挂到「重启后删除」",
     "  ⚠️ The uninstaller itself was in use and is scheduled for deletion on the next restart"),
    // ---- 错误 / 提示 ----
    ("错.参数", "错误：不认识这个参数「{0}」", "Error: unknown option \"{0}\"") ,
    ("错.缺目录", "错误：「{0}」后面要跟一个目录", "Error: \"{0}\" needs a folder after it"),
    ("错.语言", "错误：「{0}」不认识。只能是 zh / en / auto。",
     "Error: \"{0}\" is not a language. Use zh / en / auto."),
    ("错.没有载荷", "错误：这个程序里没有安装内容 —— 它不是完整的 setup.exe",
     "Error: this program contains no payload — it is not a complete setup.exe"),
    ("错.读自己", "错误：读自己失败：{0}", "Error: cannot read this executable: {0}"),
    ("错.另一个在装", "另一个安装器正在运行", "Another installer is already running"),
    ("错.窗口被杀", "安装窗口被关掉了，没装完。",
     "The setup window was closed before it finished."),
    ("错.两档并存", "这台机器上「{0}」已经装在另一档里（{1}）。两档不能并存 —— 先把那边的卸掉，或者这次就装到它那一档。",
     "{0} is already installed for a different scope on this computer ({1}). The two scopes cannot coexist — uninstall that one first, or install into the same scope."),
    ("错.组件不认识", "「{0}」这个组件不在包里。包里能选的是：{1}",
     "\"{0}\" is not a component in this package. Available: {1}"),
    ("错.提权取消", "没有管理员权限，装不了「所有用户」这一档（UAC 上点了取消）。",
     "Administrator rights are required for an all-users install (approval was declined)."),
    ("警.程序在跑",
     "⚠️  这些程序正在运行：{0}\n    装会照装（正在跑的那份会改名让路），但**它们要重开一次**才用上新版本。",
     "⚠️  These programs are running: {0}\n    The install will proceed (the running copies are renamed aside), but they must be restarted to pick up the new version."),
    ("警.卸载时在跑",
     "⚠️  这些程序正在运行：{0}\n    卸载照做，但它们的文件要等重启才删得掉 —— 目录里可能留下几个带 .jishi-旧 的残渣。",
     "⚠️  These programs are running: {0}\n    Uninstall will proceed, but their files can only be deleted after a restart — expect a few `.jishi-旧` leftovers in the folder."),
    ("错.磁盘不够",
     "磁盘空间不够：装到 {2} 需要约 {0}，现在只剩 {1}。\n清一点空间再装（这个包的旧版本备份也占地方）。",
     "Not enough disk space: about {0} is needed in {2}, only {1} is free.\nFree some space and try again (the backup of the old version needs room too)."),
    ("错.原包不在",
     "找不到当初那个安装包：{0}\n「修改」要由原安装包来做 —— 只有它带着包里的文件。重新下载**同版本**的安装包，直接双击运行即可（装在同一目录就是修改）。",
     "The setup program used for this installation is gone: {0}\nModifying needs the original setup — only it carries the files. Download the same version again and run it (installing into the same folder is the modify)."),
    ("错.原包没记",
     "（这个安装项里没记下原安装包的路径 —— 多半是 0.3.x 的老版本装的）",
     "(this uninstall entry has no original setup path — most likely installed by an older 0.3.x version)"),
    ("错.原包起不来", "起不来原安装包「{0}」：{1}",
     "Could not start the original setup \"{0}\": {1}"),
    ("框.修改失败", "修改失败", "Modify failed"),
    ("修改.读不到清单", "这里没有安装记录：读不到 {0} 里的清单（{1}）",
     "No installation found here: cannot read the manifest in {0} ({1})"),
    ("修复.报告", "核对安装结果：{0} 个文件完好，{1} 个缺失，{2} 个被改过",
     "Checked the installation: {0} intact, {1} missing, {2} modified"),
    ("修复.补", "已修好：{0}", "Repaired: {0}"),
    ("修复.不用", "文件都在，不用修。要强制重装就加 `--重装`。",
     "All files are present — nothing to repair. Use `--reinstall` to force it."),
    ("页.降级", "确认降级安装", "Confirm downgrade"),
    ("降级.说明", "这个包比已经装着的版本**旧**。",
     "This package is **older** than the version already installed."),
    ("降级.后果", "往低版本装会丢掉新版才有的功能和修复。确定要装就点下面那个按钮；不装就点「取消」。",
     "Installing it will lose features and fixes from the newer version. Continue with the button below, or cancel."),
    ("降级.仍要", "仍然安装", "Install anyway"),
    ("错.另一个在装说明",
     "⚠️  已经有一个「{0}」的安装正在进行，等它装完再来（同时装会互相踩）。",
     "⚠️  Another installation of \"{0}\" is in progress; wait for it to finish (two at once would corrupt each other)."),
    ("框.安装程序", "基石安装程序", "Jishi Setup"),
    ("框.装好了", "「{0} {1}」装好了。\n\n去开始菜单里找它就能打开；\n不想要了就在「设置 → 应用」里卸载。",
     "\"{0} {1}\" was installed.\n\nFind it in the Start menu to open it;\nuninstall it from Settings → Apps."),
    ("框.没装上", "「{0} {1}」没装上。\n\n{2}", "\"{0} {1}\" was not installed.\n\n{2}"),
    ("框.卸载失败", "卸载失败", "Uninstall failed"),
    ("框.安装失败", "安装失败", "Installation failed"),
    ("框.开不了窗",
     "这台机器上没有可用的 WebView2，向导打不开。\n\n{0}\n\n可以用静默安装（不需要窗口）：\n  \"{1}\" /S",
     "This computer has no usable WebView2, so the wizard cannot open.\n\n{0}\n\nYou can install silently (no window needed):\n  \"{1}\" /S"),
    ("框.开不了窗标题", "开不了安装向导", "Cannot open the setup wizard"),
    // ---- 用法 ----
    ("用法",
     "用法：\n\
      \x20 setup.exe                 双击 → 图形向导\n\
      \x20 setup.exe --目标 <目录>    装到指定目录（不给参数就是开向导）\n\
      \x20 setup.exe --档 每用户|所有用户  装在谁的名下（默认每用户）\n\
      \x20 setup.exe --加PATH        把安装目录加进 PATH（默认不加）\n\
      \x20 setup.exe --桌面          在桌面放一个快捷方式\n\
      \x20 setup.exe --组件 名,名    只装这几个组件（默认全装）\n\
      \x20 setup.exe --开始菜单组 名  开始菜单里建的文件夹名\n\
      \x20 setup.exe --语言 zh|en|auto 界面语言（auto = 跟系统）\n\
      \x20 setup.exe /S              静默\n\
      \x20 setup.exe --查看          只打印清单与「这次会做什么」\n\
      \x20 setup.exe --校验          只核对内容\n\
      \x20 setup.exe --修复          核对已装文件，把缺失/被改坏的补回来\n\
      \x20 setup.exe --修改          按原安装包重开向导（同 uninstall.exe --修改）\n\
      \x20 setup.exe --诊断          打印这台机器上的安装现状（报问题用）\n\
      \x20 setup.exe --导出诊断      同上，写进一个 txt 并告诉你路径\n\
      \x20 setup.exe --卸载          卸载\n",
     "Usage:\n\
      \x20 setup.exe                     double-click → graphical wizard\n\
      \x20 setup.exe --target <dir>      install into <dir> (no options = wizard)\n\
      \x20 setup.exe --scope user|all    who it is installed for (default: user)\n\
      \x20 setup.exe --add-path          add the install folder to PATH (default: no)\n\
      \x20 setup.exe --desktop           create a desktop shortcut\n\
      \x20 setup.exe --components a,b    install only these components (default: all)\n\
      \x20 setup.exe --start-menu <name> folder name inside the Start menu\n\
      \x20 setup.exe --lang zh|en|auto   UI language (auto = follow the system)\n\
      \x20 setup.exe /S                  silent\n\
      \x20 setup.exe --info              print the manifest and what this run would do\n\
      \x20 setup.exe --verify            verify the payload only\n\
      \x20 setup.exe --repair            check installed files and restore missing/modified ones\n\
      \x20 setup.exe --modify            reopen the wizard via the original setup\n\
      \x20 setup.exe --diagnose          print the installation state of this machine\n\
      \x20 setup.exe --export-diagnostics  same, written to a txt file\n\
      \x20 setup.exe --uninstall         uninstall\n"),
];

#[cfg(test)]
mod 测试 {
    use super::*;

    #[test]
    fn 表里没有重复键() {
        let mut 见过 = std::collections::HashSet::new();
        for (k, _, _) in 表 {
            assert!(见过.insert(*k), "键重复：{k}");
        }
    }

    #[test]
    fn 两种语言都不为空() {
        for (k, 中, 英) in 表 {
            assert!(!中.trim().is_empty(), "「{k}」中文是空的");
            assert!(!英.trim().is_empty(), "「{k}」英文是空的");
        }
    }

    #[test]
    fn 英文里没有中文字符() {
        for (k, _, 英) in 表 {
            // 占位符（`{{名字}}` / `{0}`）不算「混进中文」—— 它们是键名，
            // 渲染时会被换成实际的值。
            let mut 净 = String::new();
            let 字: Vec<char> = 英.chars().collect();
            let mut i = 0;
            while i < 字.len() {
                if i + 1 < 字.len() && 字[i] == '{' && 字[i + 1] == '{' {
                    let mut j = i + 2;
                    while j + 1 < 字.len() && !(字[j] == '}' && 字[j + 1] == '}') {
                        j += 1;
                    }
                    if j + 1 < 字.len() {
                        i = j + 2;
                        continue;
                    }
                }
                if 字[i] == '{' {
                    if let Some(偏) = 字[i..].iter().position(|c| *c == '}') {
                        i += 偏 + 1;
                        continue;
                    }
                }
                净.push(字[i]);
                i += 1;
            }
            for c in 净.chars() {
                assert!(
                    !('\u{4e00}'..='\u{9fff}').contains(&c),
                    "「{k}」的英文里混进了中文：{c} —— {}",
                    英
                );
            }
        }
    }
}
