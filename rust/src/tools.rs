//! R8.4 前置：`医生` / `新项目` / `教程` 三个子命令搬进 Rust。
//!
//! ## 为什么这三个必须先搬
//!
//! 发行包已经改走 **cargo 单二进制**（R8.3），而这三个命令以前**只有 Python 版有**
//! —— 不补就换包 = **用户可见的功能倒退**（`jishi 医生` 正是安装说明里让用户跑的
//! 第一个命令）。REPL（`-i`）另算，见 `docs/路线图.md` §11.4。
//!
//! ## 与 Python 侧的对齐口径
//!
//! | 命令 | 口径 |
//! |---|---|
//! | `新项目` | **逐字对齐**（含产物文件的换行 —— Windows 上 Python 文本模式写 `\r\n`） |
//! | `教程` | **逐字对齐**（16 章索引） |
//! | `医生` | 🔴 **有意重写，不逐字对齐** —— 见下 |
//!
//! ### `医生` 为什么不能照搬
//!
//! Python 那版报的是「Python：3.13」「C VM：已加载」「MCP Server：可用」——
//! **单二进制世界里这三样根本不存在**。照搬等于给用户看三条假的检查项。
//! 现在它报的是**这个二进制真正该关心的事**：版本 / 可执行文件在哪 / 在不在 PATH 上 /
//! 用户目录能不能写 / 终端是不是交互式 / 包索引通不通。

use std::io::IsTerminal;
use std::path::{Path, PathBuf};
use std::process::ExitCode;

use crate::langdata::LANG_VERSION;

// ---------------------------------------------------------------------------
// 教程
// ---------------------------------------------------------------------------

/// 教程 16 章。**逐字对齐** Python 侧 `cli._cmd_tutorial`（`(编号, 标题, 说明)`）。
const CHAPTERS: [(&str, &str, &str); 17] = [
    ("01", "你好基石", "运行基石、打印、变量、注释"),
    ("02", "数与文本", "运算、字符串方法、输入、列表"),
    ("03", "判断与循环", "如果/否则、遍历/循环/当、链式比较"),
    ("04", "函数", "定义函数、作用域、递归"),
    ("05", "字典与结构化数据", "键值对、嵌套、计数器"),
    ("06", "文件与标准库", "文件读写、数学/时间/表格模块"),
    ("07", "综合实战", "记账程序：需求→设计→实现"),
    ("08", "语法糖", "多赋值解包/默认参数/推导式/文本插值"),
    ("09", "沙箱与 MCP", "沙箱三道保险/统一协议/MCP Server"),
    ("10", "包管理", "安装/卸载/列表/依赖解析"),
    ("11", "数据库", "SQLite：建表/插入/查询/汇总，钱存整数分"),
    ("12", "Excel", "导出成绩单、读别人的表做汇总"),
    ("13", "HTTP服务端", "起一个能用的接口（路由/纯函数测试/平台边界）"),
        ("14", "网页", "用 html 的页面构件拼一个带表单的真页面（M166）"),
        ("15", "建站", "用「站点」模块出一个能直接传服务器的静态站（M168）"),
        ("16", "桌面程序", "用「窗口」开成真窗口：界面是网页、逻辑用基石写，`打包` 出安装包（M173）"),
        ("17", "游戏", "画面动起来：`图形` 常驻帧循环、碰撞、声音、精灵/瓦片、存档（M186–M188）"),
];

pub fn run_tutorial() -> ExitCode {
    println!("== 基石教程（17 章）==");
    for (num, title, desc) in CHAPTERS {
        println!("  第{num}章 {title}：{desc}");
    }
    println!();
    println!("完整教程见 docs/tutorial/ 目录，或访问项目 README 的教程索引。");
    ExitCode::SUCCESS
}

// ---------------------------------------------------------------------------
// 新项目
// ---------------------------------------------------------------------------

/// 按 Python 的**文本模式**写文件：Windows 上 `\n` 要变成 `\r\n`。
///
/// ⚠️ 这一条不起眼但会让对拍红：Python 的 `open(path, "w")` 在 Windows 上是
/// 文本模式（换行翻译），Rust 的 `fs::write` 是**原样字节**。差一个 `\r`
/// 就是逐字节不一致。
fn write_text_like_python(path: &Path, content: &str) -> std::io::Result<()> {
    #[cfg(windows)]
    let content = content.replace('\n', "\r\n");
    std::fs::write(path, content)
}

/// 写一组 `(相对路径, 内容)` 并打印「建了什么 + 下一步」。三层脚手架共用。
///
/// ⚠️ 三个模板都遵守同一条规矩：**每一份生成物都要能在 CI 里真跑通**
/// （M41 的教训：48 段示例里躺着 4 段真错）。所以每个模板都带一测试文件，
/// 而判据会真的 `jishi 测试` 一遍。
fn 建骨架(name: &str, 文件们: &[(String, String)], 下一步: &[String]) -> ExitCode {
    let cwd = match std::env::current_dir() {
        Ok(d) => d,
        Err(e) => {
            eprintln!("拿不到当前目录：{e}");
            return ExitCode::from(1);
        }
    };
    let target = cwd.join(name);
    if target.exists() {
        eprintln!("目录「{name}」已存在，换个名字吧");
        return ExitCode::from(1);
    }
    if let Err(e) = std::fs::create_dir(&target) {
        eprintln!("建目录失败：{e}");
        return ExitCode::from(1);
    }
    for (文件, 内容) in 文件们 {
        if let Err(e) = write_text_like_python(&target.join(文件), 内容) {
            eprintln!("写文件失败（{文件}）：{e}");
            return ExitCode::from(1);
        }
    }
    println!("已创建「{name}」：");
    for (文件, _) in 文件们 {
        println!("  {}/{}", target.display(), 文件);
    }
    println!();
    for 行 in 下一步 {
        println!("{行}");
    }
    ExitCode::SUCCESS
}

/// `jishi 新包 <名字>` —— **库**脚手架（M255）。
///
/// 与应用的区别：**没有入口程序**，有 `包.json`（别人靠它找到你），
/// 入口文件里**导出函数**（不是打印问候）。
///
/// ```text
/// 名字/
///   包.json          包元信息（名字/版本/描述/入口/许可）
///   名字.jsh         实现（对外函数）
///   名字_test.jsh    测试
///   README.md        怎么用、怎么发
/// ```
pub fn run_new_package(name: &str) -> ExitCode {
    let 包 = r#"{
  "名字": "{名}",
  "版本": "0.1.0",
  "描述": "{名} —— 一句话说明这个包干什么",
  "入口": "{名}.jsh",
  "许可": "MIT"
}
"#;
    let 实现 = r#"# {名} —— 库（不是程序：它不打印任何东西，只导出函数）

# 对外函数：别人 `导入 {名}` 之后能直接调。
函数 求和(数们)：
    令 总 = 0
    遍历 数 在 数们：
        总 = 总 + 数
    返回 总

函数 平均(数们)：
    如果 长度(数们) == 0：
        返回 0
    返回 求和(数们) / 长度(数们)
"#;
    let 测试 = r#"# {名} 的测试
#
# ⚠️ **必须 `导入 {名} 从 本地包`** —— 测试文件是**独立的一个程序**，
#    它看不到另一个文件里的函数（直接写 `断言(求和(...))` 会报「找不到名字」）。
#
#    而 `导入` 一个**还没装**的包能成功，靠的是 `jishi 测试` 做的一件事：
#    跑测试时把这个包的**父目录**临时当成包根（M147 的 `_包根候选` / Rust 侧
#    `package_root_candidates`）。⇒ 不需要「先装一遍自己再跑测试」。
#
#    📌 这条路径在 Rust 宿主上曾经是坏的：`jishi 测试 .` 传进来的根是 `"."`，
#        `Path::new(".").parent()` 是**空串** ⇒ 候选全空 ⇒ 报「没有找到本地包」。
#        M256 修的就是它（先 `canonicalize` 再取 parent）。

导入 {名} 从 本地包

断言({名}.求和([1, 2, 3]) == 6, "求和")
断言({名}.求和([]) == 0, "空列表求和是 0")
断言({名}.平均([2, 4]) == 3, "平均")
断言({名}.平均([]) == 0, "空列表平均是 0（不是除零报错）")
打印("✓ {名} 的测试都过了")
"#;
    let 读我 = r#"# {名}

一句话说明这个包干什么。

## 装

```bash
jishi 安装 .
```

## 用

```jishi
导入 {名}

打印({名}.求和([1, 2, 3]))     # 6
```

## 发

```bash
jishi 发布 .        # 打包并生成索引条目
```

## 测

```bash
jishi 测试 .
```
"#;
    let 换 = |t: &str| t.replace("{名}", name);
    建骨架(
        name,
        &[
            ("包.json".to_string(), 换(包)),
            (format!("{name}.jsh"), 换(实现)),
            (format!("{name}_test.jsh"), 换(测试)),
            ("README.md".to_string(), 换(读我)),
        ],
        &[
            "下一步（都能直接粘）：".to_string(),
            format!("  cd {name}"),
            "  jishi 测试 .                    # 跑测试（会 `导入` 自己，测的是真实现）".to_string(),
            "  jishi 安装 .                    # 装到本机，之后别处就能 `导入 {名}`".to_string(),
            "  jishi 发布 .                    # 打包 + 生成索引条目".to_string(),
        ],
    )
}

/// `jishi 新服务 <名字>` —— **HTTP 服务**脚手架（M255）。
///
/// 生成的东西能**直接起服务**（`jishi 服务.jsh` → 浏览器开 127.0.0.1:8000）。
/// 路由用 `HTTP路由`（M122），响应构造用 `HTTP服务端`（M115）。
///
/// ⚠️ 模板里**故意只监听 127.0.0.1**：默认安全。要别人访问得自己改，那是另一件事。
pub fn run_new_service(name: &str) -> ExitCode {
    let 服务 = r#"# {名} —— HTTP 服务（M115 `HTTP服务端` + M122 `HTTP路由`）
#
# 跑：jishi 服务.jsh      然后浏览器开 http://127.0.0.1:8000/
# 停：Ctrl-C
# 看：curl http://127.0.0.1:8000/
#     curl http://127.0.0.1:8000/项目/42

导入 HTTP服务端
导入 HTTP路由
# ⚠️ `导入 文本` 会把**内建函数** `文本(...)` 遮蔽掉 —— 两个都要用就起别名。
导入 文本 为 文本库

令 页面类型 = "text/html; charset=utf-8"

函数 首页(请求, 参数)：
    返回 HTTP服务端.构造响应(200,
        "<h1>{名}</h1><p>这是首页。</p><a href=\"/项目/42\">看一个项目</a>",
        页面类型)

函数 项目页(请求, 参数)：
    令 号 = 参数["id"]
    返回 HTTP服务端.构造响应(200,
        "<h1>项目 " + 号 + "</h1><a href=\"/\">回首页</a>", 页面类型)

令 表 = HTTP路由.路由表()
HTTP路由.加路由(表, "GET", "/", 首页)
HTTP路由.加路由(表, "GET", "/项目/:id", 项目页)

函数 分发(请求)：
    令 命中 = HTTP路由.匹配 (表, 请求["方法"], 请求["路径"])
    如果 命中 == 空：
        返回 HTTP服务端.构造响应(404, "<h1>404</h1><a href=\"/\">回首页</a>", 页面类型)
    返回 命中["处理"](请求, 命中["参数"])

打印("打开 http://127.0.0.1:8000/   （Ctrl-C 停）")
HTTP服务端.启动(8000, 分发)
"#;
    let 测试 = r#"# {名} 的测试
#
# ⚠️ **不起真服务** —— 测的是「响应构造」和「路由匹配」两件纯逻辑。
#    起真服务要端口、要等、要关，测试里做那些只会不稳定（M115 的教训）。

导入 HTTP服务端
导入 HTTP路由
# ⚠️ `包含` 是**方法**（`串.包含(子串)`），不是模块函数 `文本.包含(...)` ——
#    报错会直接告诉你「要写在值后面」，照着改就行。

# `构造响应` 返回的是**拼好的 HTTP 报文**（一段文本），不是字典 ——
# 第一版我按字典取 `一个["状态"]` 报「文本不能取下标」，就是这么发现的。
令 一个 = HTTP服务端.构造响应(200, "小测", "text/plain")
断言(一个.包含("200 OK"), "状态行")
断言(一个.包含("小测"), "正文")
断言(一个.包含("text/plain"), "内容类型")

令 表 = HTTP路由.路由表()
函数 处理(请求, 参数)：
    返回 参数["id"]
HTTP路由.加路由(表, "GET", "/x/:id", 处理)

令 命中 = HTTP路由.匹配 (表, "GET", "/x/42")
断言(命中 != 空, "该匹配上")
断言(命中["参数"]["id"] == "42", "路径参数")
断言(HTTP路由.匹配 (表, "GET", "/没有") == 空, "不存在的路径该返回空")
打印("✓ {名} 的测试都过了")
"#;
    let 说明 = r#"# {名}

一个基石 HTTP 服务。

## 跑

```bash
jishi 服务.jsh
```

然后开 <http://127.0.0.1:8000/>。

⚠️ 只监听 **127.0.0.1**（本机）。要让别的机器访问，得改 `HTTP服务端.启动`
的参数 —— 默认关着是有意的（安全默认）。

## 测

```bash
jishi 测试 .
```

测试**不起真服务**：只测「响应构造」和「路由匹配」这两件纯逻辑
（起真服务要端口、要等、要关，在测试里只会不稳定）。

## 加一个路由

```jishi
函数 我的页(请求, 参数)：
    返回 HTTP服务端.构造响应(200, "<h1>我的页</h1>", 页面类型)

HTTP路由.加路由(表, "GET", "/我的页", 我的页)
```
"#;
    let 换 = |t: &str| t.replace("{名}", name);
    建骨架(
        name,
        &[
            ("服务.jsh".to_string(), 换(服务)),
            ("服务_test.jsh".to_string(), 换(测试)),
            ("说明.md".to_string(), 换(说明)),
        ],
        &[
            "下一步（都能直接粘）：".to_string(),
            format!("  cd {name}"),
            "  jishi 服务.jsh                  # 起服务（Ctrl-C 停）".to_string(),
            "  # 另开一个终端：".to_string(),
            "  curl http://127.0.0.1:8000/".to_string(),
            "  jishi 测试 .                    # 测路由与响应构造（不起真服务）".to_string(),
        ],
    )
}

/// `jishi 新项目 <名字>` —— **应用**脚手架（M255 扩成三层：项目 / 包 / 服务）。
///
/// 生成的东西：
///
/// ```text
/// 名字/
///   hello.jsh        入口（能直接跑）
///   hello_test.jsh   测试（`jishi 测试` 会跑它）
///   打包.json        打包配置（`jishi 打包` 读它）
///   说明.md          怎么跑、怎么打包、怎么发布
/// ```
///
/// 📌 **与 0.3.8 之前的差别**：老版只给 `hello.jsh` + `说明.md` 两个文件 ——
/// 那够「跑第一个程序」，但**不够「做一个能交出去的东西」**：用户不知道怎么写
/// 测试、不知道怎么打包。三个文件补的就是这两个缺口。
pub fn run_new_project(name: &str) -> ExitCode {
    // ⚠️ 用 **raw string + 替换** 而不是 `format!`：模板里全是中文引号 `「」`
    //    和普通双引号，`format!` 里要写 `\"` 一层套一层，极易漏（第一版就漏了）。
    let hello = r#"# {名} —— 你的第一个基石项目
#
# 跑：jishi hello.jsh
# 测：jishi 测试 .
# 打包：jishi 打包 . --出 发布
# 单文件：jishi 单文件 hello.jsh -o {名}.exe

导入 文本 为 文本库

函数 问候(名字)：
    返回 "你好，" + 名字 + "！"

令 谁 = "世界"
打印(问候(谁))
打印("这是「{名}」的第一行代码。")
"#;
    let test = r#"# {名} 的测试 —— `jishi 测试 .` 会跑这个目录下所有 `*_test.jsh`
#
# ⚠️ **断言失败会抛异常**（不是打印一句话就过），所以退出码能反映对错。

导入 文本 为 文本库

函数 问候(名字)：
    返回 "你好，" + 名字 + "！"

断言(问候("甲") == "你好，甲！", "问候要带上名字")
断言(问候("") == "你好，！", "空名字也要能拼")
打印("✓ {名} 的测试都过了")
"#;
    // 🔴 **M271：`入口` 指向的是「打包时要装的那个可执行文件」**，
    // 而它**要由 `jishi 单文件` 先做出来** —— 顺序没讲清时，用户直接
    // `jishi 打包 .` 会撞上「入口不在目录里」（M188 的校验，报错本身是对的）。
    // ⇒ 入口保持 `{名}.exe`（这是**目标**），把**顺序**写进下面的 `说明.md`。
    let 打包 = r#"{
  "名字": "{名}",
  "版本": "0.1.0",
  "入口": "{名}.exe"
}
"#;
    let 说明 = r#"# {名}

一个基石项目。

## 跑

```bash
jishi hello.jsh
```

## 测

```bash
jishi 测试 .
```

测试文件名要以 `_test.jsh` 结尾，放在这个目录（或子目录）下都行。

## 变成一个 exe（单文件应用）

```bash
jishi 单文件 hello.jsh -o {名}.exe
./{名}.exe
```

一个文件、双击就跑，对方不需要装基石。

## 打包（做成能装的东西）

⚠️ **先做上面的「单文件」** —— `打包.json` 的 `入口` 指着 `{名}.exe`，
没这个文件的话 `jishi 打包` 会直接告诉你「入口不在目录里」（这是**故意的**：
入口写错时装完双击是「找不到文件」，比报错更难查）。

```bash
jishi 打包 . --出 发布
```

四类产物（按平台）：便携包 / 安装包 / 应用 / 压缩包。
配置在 `打包.json` 里（名字 / 版本 / 入口 / 关联 / 图标）。
"#;
    let 换 = |t: &str| t.replace("{名}", name);
    建骨架(
        name,
        &[
            ("hello.jsh".to_string(), 换(hello)),
            ("hello_test.jsh".to_string(), 换(test)),
            ("打包.json".to_string(), 换(打包)),
            ("说明.md".to_string(), 换(说明)),
        ],
        &[
            format!("下一步（都能直接粘）："),
            format!("  cd {name}"),
            "  jishi hello.jsh                 # 跑起来".to_string(),
            "  jishi 测试 .                    # 跑测试".to_string(),
            "  jishi 打包 . --出 发布          # 打成一个目录（带安装脚本）".to_string(),
            format!("  jishi 单文件 hello.jsh -o {name}.exe   # 打成一个 exe"),
        ],
    )
}

/// `jishi 建站 名字`：生成一个**能直接传服务器**的静态站（M168）。
///
/// 与 Python 侧 `_cmd_new_site` **逐字一致**（文字、顺序、退出码），
/// 差别只有一处实现细节：那边用 `run_file()`，这边用 `run::main_cli()`
/// —— 反正都是「把刚生成的脚本立刻跑一遍」。
pub fn run_new_site(name: &str) -> ExitCode {
    let cwd = match std::env::current_dir() {
        Ok(d) => d,
        Err(e) => {
            eprintln!("拿不到当前目录：{e}");
            return ExitCode::from(1);
        }
    };
    let target = cwd.join(name);
    if target.exists() {
        eprintln!("目录「{name}」已存在，换个名字吧");
        return ExitCode::from(1);
    }
    if let Err(e) = std::fs::create_dir(&target) {
        eprintln!("建目录失败：{e}");
        return ExitCode::from(1);
    }

    // ⚠️ 模板里的花括号要**原样**写进生成的文件（那是基石代码，不是 Rust 格式串），
    //    所以这里用 `__名字__` 占位再替换，不走 `format!` —— 否则满屏 `{{` `}}`。
    let site = SITE_TEMPLATE.replace("__名字__", name);
    let readme = README_TEMPLATE.replace("__名字__", name);
    for (file, text) in [("站点.jsh", site), ("说明.md", readme)] {
        if let Err(e) = write_text_like_python(&target.join(file), &text) {
            eprintln!("写文件失败：{e}");
            return ExitCode::from(1);
        }
    }

    println!("已创建站点「{name}」：");
    println!("  {}", target.join("站点.jsh").display());
    println!("  {}", target.join("说明.md").display());

    // 立刻跑一遍，让用户第一眼就看到产物（失败就把退出码带出去）
    let script = target.join("站点.jsh");
    let out = target.join("_站");
    let code = crate::run::main_cli(&[
        script.display().to_string(),
        out.display().to_string(),
    ]);
    if code != ExitCode::SUCCESS {
        eprintln!("生成失败了 —— 上面那条错误就是要改的地方。");
        return code;
    }
    println!();
    println!(
        "下一步：改 {} 里的正文，然后 jishi 站点.jsh",
        std::path::Path::new(name).join("站点.jsh").display()
    );
    ExitCode::SUCCESS
}

const SITE_TEMPLATE: &str = r#"# __名字__ —— 用基石写的站点
#
# 跑：jishi 站点.jsh          → 生成 _站/
# 传服务器：把 _站/ 里的文件整个传上去就行（纯静态，不需要后端）。

导入 站点
导入 html
导入 系统

令 布局表 = 站点.布局({
    "标题后缀": "__名字__",
    "品牌": "__名字__",
    "导航项": [["index.html", "首页"], ["关于.html", "关于"]],
    "脚注": "由基石生成",
    # 真上线时把绝对地址填上，sitemap 里才给得出完整网址：
    # "网址前缀": "https://你的域名",
})

令 页们 = [
    {"路径": "index.html", "标题": "首页", "正文":
        html.标签("h1", "你好，__名字__")
        + html.标签("p", "这一页是基石写出来的。改这里的正文，重跑一次就更新。",
                    {"类名": "lead"})},
    {"路径": "关于.html", "标题": "关于", "正文":
        html.标签("h1", "关于")
        + html.标签("p", "布局、导航高亮、样式指纹、sitemap 都由「站点」模块包了。")},
]

令 参数 = 系统.参数()
令 输出 = "_站"
如果 长度(参数) > 0：
    输出 = 参数[0]
令 统计 = 站点.写站(输出, 页们, 布局表)
打印(`已生成 {统计["页面数"]} 个页面 → {输出}`)
打印(`样式表 {统计["样式文件"]}　站点地图 {统计["sitemap"]}`)
打印("把这个目录整个传上去就能访问。")
"#;

const README_TEMPLATE: &str = r#"# __名字__

用基石写的静态站。

```bash
jishi 站点.jsh          # 生成 _站/
```

生成的 `_站/` 是纯静态文件（HTML + CSS + sitemap.xml），
丢进 Nginx / 对象存储 / GitHub Pages 都能跑。

改内容就改 `站点.jsh` 里的 `页们`（每页一个字典：路径 / 标题 / 正文）。
"#;

// ---------------------------------------------------------------------------
// 医生
// ---------------------------------------------------------------------------

fn exe_path() -> Option<PathBuf> {
    std::env::current_exe().ok()
}

/// 把混了两种分隔符的路径显示得整齐一点。
///
/// `packages::package_dirs()` 是 `join(cwd, ".jishi/packages")` —— 字符串拼接的
/// 结果在 Windows 上长这样：`D:\code\基石\.jishi/packages`。包管理那边不能动
/// （它要与 Python 的 `os.path.join` 逐字一致），**只在显示时**归一。
fn pretty_path(s: &str) -> String {
    let sep = std::path::MAIN_SEPARATOR;
    s.replace(['\\', '/'], &sep.to_string())
}

/// 在 PATH 里找 `jishi`（Windows 认 `jishi.exe`），返回命中的完整路径。
fn find_on_path() -> Option<PathBuf> {
    let path = std::env::var_os("PATH")?;
    let names: &[&str] = if cfg!(windows) {
        &["jishi.exe", "jishi.cmd", "jishi.bat"]
    } else {
        &["jishi"]
    };
    for dir in std::env::split_paths(&path) {
        for n in names {
            let cand = dir.join(n);
            if cand.is_file() {
                return Some(cand);
            }
        }
    }
    None
}

/// `jishi 医生` —— 环境自检。
///
/// 🔴 **有意与 Python 版不同**（见模块头）：单二进制里没有「Python 版本」「C VM」，
/// 报那两条等于给用户看假的检查项。这里只查**这个二进制真正依赖的东西**。
///
/// ⚠️ **两条判据的分寸**（都不算「环境异常」，不翻退码）：
/// * 「PATH 里没有 `jishi`」—— 直接用完整路径照样能跑，**提示即可**；
///   否则开发时从 `target/release/jishi-rs.exe` 跑一下就报警，纯噪音。
/// * 「单个索引源不通」—— 备用源在大陆常常不通，只要有一个可用就能装包。
///   把它们报成「异常」，用户会去修一个**本来就不需要修**的东西。
pub fn run_doctor(no_net: bool) -> ExitCode {
    let mut ok = true;
    println!("== 基石环境自检 ==");

    println!("  版本：{LANG_VERSION}");
    println!("  引擎：Rust 单二进制（零第三方依赖，**不需要 Python**）");

    match exe_path() {
        Some(p) => {
            println!("  可执行文件：{}", p.display());
            if let Some(dir) = p.parent() {
                println!("  安装位置：{}", dir.display());
            }
        }
        None => {
            ok = false;
            println!("  可执行文件：拿不到路径 [异常]");
        }
    }

    // PATH：装完却敲不出 `jishi`，是新手最常撞的一堵墙 —— 单独拿出来说。
    match find_on_path() {
        Some(p) => println!("  PATH：已找到 [OK]（{}）", p.display()),
        None => {
            println!("  PATH：没找到 `jishi` [提示]");
            println!("    把可执行文件所在目录加进 PATH 就能直接敲 `jishi`；\
                      不加也行，用完整路径一样跑");
        }
    }

    // 包目录：**只报告，不创建**（诊断命令不该有副作用）。
    // 顺序与 `jishi 安装` 的搜索顺序一致：项目 `.jishi/packages/` 优先，用户目录兜底。
    println!("  包目录（搜索顺序）：");
    for (i, d) in crate::packages::package_dirs().iter().enumerate() {
        let exists = Path::new(d).is_dir();
        println!("    {}. {}（{}）", i + 1, pretty_path(d),
                 if exists { "已存在" } else { "首次安装时创建" });
    }

    // 终端：交互式还是被重定向。影响的是「提示符/补全能不能用」这类体验
    let tty = std::io::stdout().is_terminal();
    println!("  标准输出：{}", if tty { "交互式终端 [OK]" } else { "被重定向（管道/文件）" });
    if cfg!(windows) && tty {
        println!("    提示：Windows 控制台若是旧代码页，中文可能显示成乱码\
                  —— 执行 `chcp 65001` 切到 UTF-8");
    }

    // 包索引可达性：`jishi 安装` 能不能用全看这一步
    if no_net {
        println!("  包索引：跳过联网检查（--no-net）");
    } else {
        let urls = crate::packages::default_index_urls();
        let mut good = 0usize;
        for (i, url) in urls.iter().enumerate() {
            match crate::packages::read_index_text(url)
                .and_then(|t| crate::packages::parse_index(&t))
            {
                Ok(idx) => {
                    good += 1;
                    let n = idx.get("包").and_then(|b| b.as_obj()).map(|m| m.len()).unwrap_or(0);
                    println!("  索引源 {}：可达 [OK]（{} 个包）", i + 1, n);
                }
                Err(e) => {
                    println!("  索引源 {}：不可达 [警告]（{}）", i + 1, e);
                }
            }
            println!("      {url}");
        }
        if good == 0 {
            ok = false;
            println!("    建议：检查网络/代理；或用 `--index <索引地址>` 指定别的源");
        } else if good < urls.len() {
            println!("    提示：{}/{} 个源可用 —— 主源不通时安装会变慢\
                      （会先等一个超时再去试下一个）", good, urls.len());
        }
    }

    println!();
    if ok {
        println!("[OK] 环境正常，可以开始写基石代码了。");
        ExitCode::SUCCESS
    } else {
        println!("[警告] 发现环境问题，请按上方建议修复。");
        ExitCode::from(1)
    }
}

// ---------------------------------------------------------------------------
// `jishi 测试`（M127）—— 扫 `*_test.jsh` 并跑
// ---------------------------------------------------------------------------
//
// ⚠️ **和 Python 侧同口径**（`oracle/jishi/cli.py::_cmd_test`）：只负责
//    「找文件 + 调度 + 总览」，**明细交给 `测试.汇总()` 自己报**（它知道每个用例的名字）。
//
// ⚠️ 两类失败必须分开：断言没通过（E2008）是**你的测试**写错；
//    别的错是**你的代码**崩了。混成一句，用户会去翻断言，可实际是代码更早就崩了。

/// 递归收集 `*_test.jsh`（跳过 `.jishi/` 装好的包）。
///
/// ⚠️ 不引 `walkdir` 这种依赖 —— 就为了一次遍历不值得；手写 20 行更省事，
///    也少一处得跟宿主的 `fs` 语义对齐的地方。
fn collect_tests(dir: &Path, out: &mut Vec<PathBuf>) {
    let Ok(rd) = std::fs::read_dir(dir) else { return };
    let mut 条目们: Vec<_> = rd.flatten().map(|e| e.path()).collect();
    条目们.sort();
    for p in 条目们 {
        let 名 = p.file_name().and_then(|s| s.to_str()).unwrap_or("");
        if p.is_dir() {
            if 名 == ".jishi" || 名 == "target" || 名 == "node_modules" {
                continue;
            }
            collect_tests(&p, out);
        } else if 名.ends_with("_test.jsh") {
            out.push(p);
        }
    }
}

/// `测试 <目录>` 时，把这些包所在的目录当成**额外包根**（M147，与 Python 侧
/// `cli._包根候选` 同口径）。
///
/// 为什么要：包自带的测试写着 `导入 自己 从 本地包`，而直接对包目录跑测试时
/// 它没装 —— 报「没有找到本地包」。跑自己的测试还要先装自己，太别扭，
/// CI 上还会往工程里写 `.jishi/`。
///
/// ⚠️ 只认 `根/包.json`、`根/*/包.json`、`根/*/*/包.json` 三种位置，
///    **不递归整棵树**（顺手 `测试 .` 时不该去翻 node_modules）。
pub(crate) fn package_root_candidates(root: &Path) -> Vec<String> {
    // 🔴 **先规范化**。`jishi 测试 .` 传来的根是 `"."`，而 `Path::new(".").parent()`
    // 是**空串** ⇒ `canonicalize("")` 失败 ⇒ 候选全空 ⇒ 包自己的测试里
    // `导入 自己 从 本地包` 报「没有找到本地包」。
    // （症状很隐蔽：`jishi 测试 我改个绝对路径` 就正常，`jishi 测试 .` 才坏。）
    let root = &match root.canonicalize() {
        Ok(p) => p,
        Err(_) => root.to_path_buf(),
    };
    let mut 候选: Vec<String> = Vec::new();
    let mut 加 = |p: &Path| {
        if let Ok(abs) = p.canonicalize() {
            let s = abs.to_string_lossy().to_string();
            if !候选.contains(&s) {
                候选.push(s);
            }
        }
    };
    if root.join("包.json").is_file() {
        if let Some(parent) = root.parent() {
            加(parent);
        }
    }
    for pat in ["*/包.json", "*/*/包.json"] {
        if let Ok(rd) = glob_manifests(root, pat) {
            for man in rd {
                if let Some(grand) = man.parent().and_then(|d| d.parent()) {
                    加(grand);
                }
            }
        }
    }
    候选
}

/// 极简的「一层/两层通配」：`*/包.json` 与 `*/*/包.json`。
/// 不引 `glob` crate —— 就这两种形状，手写十几行即可。
fn glob_manifests(root: &Path, pat: &str) -> Result<Vec<std::path::PathBuf>, ()> {
    let 深度 = pat.matches('/').count();          // `*/包.json` → 1
    let mut 出 = Vec::new();
    let 第一层: Vec<_> = std::fs::read_dir(root)
        .map_err(|_| ())?
        .flatten()
        .map(|e| e.path())
        .filter(|p| p.is_dir())
        .collect();
    for d in 第一层 {
        if 深度 == 1 {
            let man = d.join("包.json");
            if man.is_file() {
                出.push(man);
            }
        } else if 深度 >= 2 {
            if let Ok(rd2) = std::fs::read_dir(&d) {
                for e2 in rd2.flatten() {
                    let d2 = e2.path();
                    if d2.is_dir() {
                        let man = d2.join("包.json");
                        if man.is_file() {
                            出.push(man);
                        }
                    }
                }
            }
        }
    }
    Ok(出)
}

pub fn run_test(root: &str) -> ExitCode {
    let 根 = Path::new(root);
    if !根.is_dir() {
        eprintln!("❌ 找不到目录：{root}");
        return ExitCode::from(2);
    }

    let mut 文件们 = Vec::new();
    collect_tests(根, &mut 文件们);
    if 文件们.is_empty() {
        eprintln!("没找到 *_test.jsh（在 {root} 下）—— 测试文件名要以 `_test.jsh` 结尾。");
        return ExitCode::from(2);
    }

    // 跑包自带测试时，把这个包的父目录临时当包根（见 `package_root_candidates`）。
    // 用**环境变量**传：编译期展开（前端）、运行时导入（packages）、pyo3 三处都读得到。
    let 旧根 = std::env::var(jishi_frontend::localpkg::PKG_ROOTS_ENV).ok();
    let 候选 = package_root_candidates(根);
    if !候选.is_empty() {
        let sep = if cfg!(windows) { ';' } else { ':' };
        let mut 值 = 候选.clone();
        if let Some(old) = &旧根 {
            if !old.is_empty() {
                值.push(old.clone());
            }
        }
        let 分隔 = sep.to_string();
        std::env::set_var(jishi_frontend::localpkg::PKG_ROOTS_ENV, 值.join(分隔.as_str()));
    }

    let mut 过 = 0usize;
    let mut 断言败 = 0usize;
    let mut 崩了 = 0usize;

    for f in &文件们 {
        let 相对 = f.strip_prefix(根).unwrap_or(f);
        println!("\n{}", 相对.display());
        // flush：`测试.汇总()` 也往 stdout 打，不刷新会让「哪个文件」跑到明细后面
        use std::io::Write as _;
        let _ = std::io::stdout().flush();

        let 名 = f.to_string_lossy().to_string();
        let 结果 = run_one(&名);
        match 结果 {
            Ok(()) => 过 += 1,
            Err(Some(码)) if 码 == "E2008" => {
                断言败 += 1;
                println!("  ↑ 上面是用例的失败明细；本文件有断言没通过");
            }
            Err(_) => 崩了 += 1,
        }
    }

    println!("\n{}", "=".repeat(48));
    let mut 尾 = String::new();
    if 断言败 > 0 {
        尾.push_str(&format!("，{断言败} 个有断言没通过"));
    }
    if 崩了 > 0 {
        尾.push_str(&format!("，{崩了} 个程序出错"));
    }
    println!("汇总：{}/{} 个测试文件通过{尾}", 过, 文件们.len());

    // 还原环境变量：`jishi 测试` 结束后不该把「临时包根」留给后续动作
    if !候选.is_empty() {
        match &旧根 {
            Some(old) if !old.is_empty() => {
                std::env::set_var(jishi_frontend::localpkg::PKG_ROOTS_ENV, old)
            }
            _ => std::env::remove_var(jishi_frontend::localpkg::PKG_ROOTS_ENV),
        }
    }

    if 断言败 == 0 && 崩了 == 0 {
        ExitCode::SUCCESS
    } else {
        ExitCode::from(1)
    }
}

/// 跑一个文件。`Ok(())` 表示通过；`Err(Some(码))` 里带错误码（用来分 E2008）。
///
/// ⚠️ **不走 `run::main_cli`**：那条路渲染完错误就转成 `ExitCode`，
///    错误码丢了 —— 就没法分「断言没过」和「崩了」。
fn run_one(名: &str) -> Result<(), Option<String>> {
    let 文本 = std::fs::read_to_string(名).map_err(|e| {
        eprintln!("  ⚠️ 读不了文件：{e}");
        None::<String>
    })?;

    let prog = match jishi_frontend::parser::parse(&文本, 名) {
        Ok(p) => p,
        Err(e) => {
            let je = crate::sandbox::parse_err_to_jishi(&e);
            eprintln!("  ⚠️ 不是断言失败，是语法错误（{} {}）", je.code.as_deref().unwrap_or("?"), je.message);
            return Err(je.code);
        }
    };
    // 🔴 **M296 / B2**：函数里漏写 `令` —— 编译前先查（在展开之前）
    if let Some(je) = crate::run::漏写令(&prog) {
        eprintln!("  ⚠️ {}", je.message);
        return Err(je.code);
    }
    // M145：本地包在编译期展开（与 `run.rs` / `sandbox.rs` 同一处逻辑）
    let prog = match crate::localpkg::expand(&prog, 名) {
        Ok(p) => p,
        Err(je) => {
            eprintln!("  ⚠️ {}", je.message);
            return Err(je.code);
        }
    };
    let module = jishi_frontend::compiler::compile_program_embedded(
        &prog, 名, crate::内嵌库模块());
    if let Some((坏名, 行, 列)) = module.errors.first() {
        eprintln!("  ⚠️ 找不到名字「{坏名}」（第 {行} 行第 {列} 列）—— 它只在循环体内有效");
        return Err(None);
    }
    let bytecode = jishi_frontend::serialize::dump_json(&module);
    crate::set_args(Vec::new());
    let mut vm = match crate::load_module(&bytecode) {
        Ok(v) => v,
        Err(e) => {
            eprintln!("  ⚠️ 字节码加载失败：{e}");
            return Err(None);
        }
    };
    match vm.run() {
        Ok(()) => {
            print!("{}", crate::get_output(&vm));
            eprint!("{}", crate::get_output_err(&vm));
            Ok(())
        }
        Err(e) => {
            eprint!("{}", crate::get_output_err(&vm));
            print!("{}", crate::get_output(&vm));
            let 码 = e.code.clone();
            let 是断言 = 码.as_deref() == Some("E2008");
            if !是断言 {
                eprintln!(
                    "  ⚠️ 不是断言失败，是程序出错了（{} {}）",
                    码.as_deref().unwrap_or("?"),
                    e.message
                );
            }
            Err(码)
        }
    }
}

// ---------------------------------------------------------------------------
// M137：`自测` —— 用「固定版」跑基石自带的黑盒运行器
// ---------------------------------------------------------------------------
//
// 语义**逐条对齐** Python 侧 `cli.py::_cmd_selfrun`（判据 `test_m137_selfrun.py`
// 拿同一批参数比两边的输出）。要读「为什么需要固定版」，见那边的文档串。

/// 固定版配置放在哪：`JISHI_HOME`（默认 `~/.jishi`）下的两个纯文本文件，**一行一个词元**。
///
/// 🔴 **为什么不用 JSON**（与 Python 侧同一条理由，两边都这么写是**故意的**）：
/// ① 本 crate 没有 serde_json —— 加第三方依赖要用户拍板，不能为一个小配置破例；
/// ② Windows 路径里的反斜杠在 JSON 里**必须转义**，手写读写最容易在这里出错。
///    「一行一个词元」**没有转义问题**（路径里不可能有换行）。
const 自测_运行者文件: &str = "自测-运行者.txt";
const 自测_被测文件: &str = "自测-被测.txt";

/// 基石的用户目录：`JISHI_HOME`，没有就 `~/.jishi`。
///
/// ⚠️ **不跟 `selfupdate::猜安装目录` 那一套**：那是**安装位置**，而固定版是
/// **开发机的偏好** —— 写进安装目录会被升级冲掉，而且 Inno 目录未必可写。
fn 自测用户目录() -> PathBuf {
    if let Ok(v) = std::env::var("JISHI_HOME") {
        let v = v.trim().to_string();
        if !v.is_empty() {
            return PathBuf::from(v);
        }
    }
    let home = std::env::var("USERPROFILE")
        .or_else(|_| std::env::var("HOME"))
        .unwrap_or_default();
    PathBuf::from(home).join(".jishi")
}

fn 读命令(文件名: &str) -> Vec<String> {
    let p = 自测用户目录().join(文件名);
    match std::fs::read_to_string(&p) {
        Ok(文) => 文
            .split('\n')
            .filter(|行| !行.trim().is_empty())
            .map(|行| 行.trim_end_matches('\r').to_string())
            .collect(),
        Err(_) => Vec::new(),
    }
}

fn 写命令(文件名: &str, 命令: &[String]) -> std::io::Result<()> {
    let 目录 = 自测用户目录();
    std::fs::create_dir_all(&目录)?;
    std::fs::write(目录.join(文件名), format!("{}\n", 命令.join("\n")))
}

fn 删命令(文件名: &str) -> bool {
    let p = 自测用户目录().join(文件名);
    if p.is_file() {
        std::fs::remove_file(&p).is_ok()
    } else {
        false
    }
}

fn 自己命令() -> Vec<String> {
    match std::env::current_exe() {
        Ok(p) => vec![p.to_string_lossy().to_string()],
        Err(_) => vec!["jishi".to_string()],
    }
}

/// 在 PATH 上找可执行文件（std 没有 `which`，也不为这个引依赖）。
fn 找程序(名: &str) -> Option<PathBuf> {
    let 路径 = std::env::var_os("PATH")?;
    for 目录 in std::env::split_paths(&路径) {
        let 候选 = 目录.join(名);
        if 候选.is_file() {
            return Some(候选);
        }
        #[cfg(windows)]
        for 后缀 in ["exe", "cmd", "bat"] {
            let c = 目录.join(format!("{名}.{后缀}"));
            if c.is_file() {
                return Some(c);
            }
        }
    }
    None
}

/// 把命令里的「程序」定成绝对路径。`Err` = 找不到 —— **绝不悄悄退回当前版**。
fn 定位自测命令(命令: &[String], 谁: &str) -> Result<Vec<String>, String> {
    let 首 = &命令[0];
    let 候选 = Path::new(首);
    if 候选.is_file() {
        // ⚠️ 用 `path::absolute`，**不用 `canonicalize`**：后者在 Windows 上会加上
        //    `\\?\` 前缀（写进配置就再也别想跨机器用），而且它会解析符号链接 ——
        //    与 Python 侧 `os.path.abspath` 同一口径。
        let 绝对 = std::path::absolute(候选).unwrap_or_else(|_| 候选.to_path_buf());
        let mut 出 = vec![绝对.to_string_lossy().to_string()];
        出.extend_from_slice(&命令[1..]);
        return Ok(出);
    }
    let 不像路径 = !首.contains('/')
        && !首.contains('\\')
        && !首.to_lowercase().ends_with(".exe")
        && !首.to_lowercase().ends_with(".cmd")
        && !首.to_lowercase().ends_with(".bat");
    if 不像路径 {
        if let Some(找到) = 找程序(首) {
            let mut 出 = vec![找到.to_string_lossy().to_string()];
            出.extend_from_slice(&命令[1..]);
            return Ok(出);
        }
    }
    Err(format!("{谁}找不到这个程序：{首}"))
}

#[derive(Default)]
struct 自测参数 {
    固定版: Option<Vec<String>>,
    被测: Option<Vec<String>>,
    运行器: Option<String>,
    只看: bool,
    忘掉: bool,
    帮助: bool,
    透传: Vec<String>,
}

/// 手工解析（**不用 clap**：`--被测 python -m ...` 里那个 `-m` 是**值**，
/// 任何正常的选项解析器都会把它当自己的参数咬掉）。规则与 `tools/自测.jsh` 一致。
fn 取自测参数(原始: &[String]) -> Result<自测参数, String> {
    let mut 参 = 自测参数::default();
    let mut i = 0usize;
    while i < 原始.len() {
        let a = 原始[i].as_str();
        if a == "--固定版" || a == "--被测" {
            i += 1;
            let mut 值: Vec<String> = Vec::new();
            while i < 原始.len() && !原始[i].starts_with("--") {
                值.push(原始[i].clone());
                i += 1;
            }
            if 值.is_empty() {
                return Err(format!("「{a}」后面要跟一个命令（比如 {a} C:/jishi/bin/jishi.exe）"));
            }
            if a == "--固定版" {
                参.固定版 = Some(值);
            } else {
                参.被测 = Some(值);
            }
        } else if a == "--运行器" {
            i += 1;
            if i >= 原始.len() {
                return Err("「--运行器」后面要跟一个 .jsh 路径".to_string());
            }
            参.运行器 = Some(原始[i].clone());
            i += 1;
        } else if a == "--看" {
            参.只看 = true;
            i += 1;
        } else if a == "--忘掉" {
            参.忘掉 = true;
            i += 1;
        } else if a == "--帮助" || a == "-h" {
            参.帮助 = true;
            i += 1;
        } else {
            参.透传 = 原始[i..].to_vec();
            break;
        }
    }
    Ok(参)
}

fn 命令文本(命令: &[String]) -> String {
    命令.join(" ")
}

pub fn run_selfrun(原始: &[String]) -> ExitCode {
    let 参 = match 取自测参数(原始) {
        Ok(p) => p,
        Err(e) => {
            eprintln!("{e}");
            return ExitCode::from(2);
        }
    };

    if 参.帮助 {
        println!("用法：jishi 自测 [--固定版 <命令…>] [--被测 <命令…>] [--运行器 <路径>] [--看] [--忘掉] [其余参数透传给运行器]");
        println!("  与 `jishi 测试` 的区别：`测试` 跑你自己项目里的 *_test.jsh；`自测` 跑基石自己的 tools/自测.jsh（开发基石时用，带固定版）。");
        return ExitCode::SUCCESS;
    }

    if 参.忘掉 {
        let 删了 = [删命令(自测_运行者文件), 删命令(自测_被测文件)];
        if 删了.iter().any(|x| *x) {
            println!("已忘掉固定版。");
        } else {
            println!("本来就没记着什么，不用忘。");
        }
        return ExitCode::SUCCESS;
    }

    let 记住的运行者 = 读命令(自测_运行者文件);
    let 记住的被测 = 读命令(自测_被测文件);
    // ⚠️ 显示用原字符串、判存在才用 PathBuf（与 Python 侧同一口径：谁输入什么就显示什么）
    let 运行器文本 = 参.运行器.clone().unwrap_or_else(|| "tools/自测.jsh".to_string());
    let 运行器 = PathBuf::from(&运行器文本);

    // `--看` **只看不写**：它是「我有记着什么吗」，不是「改成这些」。
    if 参.只看 {
        let 运行者 = if 记住的运行者.is_empty() { 自己命令() } else { 记住的运行者.clone() };
        let 被测 = if 记住的被测.is_empty() { 自己命令() } else { 记住的被测.clone() };
        println!("自测 · 现在记着：");
        println!("   运行者：{}{}", 命令文本(&运行者),
                 if 记住的运行者.is_empty() { "（没记固定版 ⇒ 用当前这个 jishi）" } else { "" });
        println!("   被测：{}{}", 命令文本(&被测),
                 if 记住的被测.is_empty() { "（没指定 ⇒ 用当前这个 jishi）" } else { "" });
        println!("   运行器：{}{}", 运行器文本,
                 if 运行器.is_file() { "" } else { " ⚠️ 不存在" });
        return ExitCode::SUCCESS;
    }

    let mut 固定版 = 参.固定版.clone();
    if let Some(v) = &固定版 {
        match 定位自测命令(v, "固定版（运行者）") {
            Ok(命令) => {
                if let Err(e) = 写命令(自测_运行者文件, &命令) {
                    eprintln!("❌ 记不住固定版（写 {} 失败：{e}）", 自测用户目录().display());
                    return ExitCode::from(2);
                }
                固定版 = Some(命令);
            }
            Err(e) => {
                eprintln!("❌ {e}");
                return ExitCode::from(2);
            }
        }
    }
    let mut 被测参 = 参.被测.clone();
    if let Some(v) = &被测参 {
        match 定位自测命令(v, "被测") {
            Ok(命令) => {
                if let Err(e) = 写命令(自测_被测文件, &命令) {
                    eprintln!("❌ 记不住被测（写 {} 失败：{e}）", 自测用户目录().display());
                    return ExitCode::from(2);
                }
                被测参 = Some(命令);
            }
            Err(e) => {
                eprintln!("❌ {e}");
                return ExitCode::from(2);
            }
        }
    }

    let 有固定版 = 固定版.is_some() || !记住的运行者.is_empty();
    let 运行者 = 固定版
        .or_else(|| if 记住的运行者.is_empty() { None } else { Some(记住的运行者) })
        .unwrap_or_else(自己命令);
    let 有指定被测 = 被测参.is_some() || !记住的被测.is_empty();
    let 被测 = 被测参
        .or_else(|| if 记住的被测.is_empty() { None } else { Some(记住的被测) })
        .unwrap_or_else(自己命令);

    if !运行器.is_file() {
        eprintln!("❌ 找不到运行器脚本：{运行器文本}");
        eprintln!("   在仓库根跑，或者用 --运行器 <另一个 .jsh> 指定。");
        return ExitCode::from(2);
    }

    println!("自测 · 运行者：{}（{}）", 命令文本(&运行者), if 有固定版 { "固定版" } else { "当前" });
    println!("       被测：{}（{}）", 命令文本(&被测), if 有指定被测 { "指定" } else { "当前" });
    println!("       运行器：{运行器文本}");
    // 必须在起子进程之前刷（否则管道里顺序会倒 —— M135 踩过同一个坑）
    use std::io::Write as _;
    let _ = std::io::stdout().flush();

    let mut 命令行 = 运行者.clone();
    命令行.push(运行器文本.clone());
    命令行.push("--被测".to_string());
    命令行.extend(被测.iter().cloned());
    命令行.extend(参.透传.iter().cloned());

    let mut cmd = std::process::Command::new(&命令行[0]);
    cmd.args(&命令行[1..]);
    match cmd.status() {
        Ok(st) => ExitCode::from(st.code().unwrap_or(1).clamp(0, 255) as u8),
        Err(_) => {
            eprintln!("❌ 起不来：{}", 命令文本(&运行者));
            ExitCode::from(2)
        }
    }
}
