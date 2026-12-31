//! 标准库 `文件`（Python 侧 `jishi/stdlib/文件.py`，17 个函数）。
//!
//! **换行保真**：写 `\n` 就是 `\n`，不做平台转换。
//!
//! Python 的文本模式在 Windows 上会把 `\n` 悄悄写成 `\r\n`，于是「同一份
//! 程序在两个平台产出的文件字节不同」，也与 Node 的 `fs`（不转换）对不上。
//! M31 在 Python 侧显式 `newline=""` 定下这条规矩；本宿主天然就是字节保真
//! （`fs::write` 不转换），两边因此逐字节一致。

use crate::BuiltinHost;
use std::collections::HashMap;
use std::fs;
use std::io::Write;
use std::path::Path;

use super::path::{file_name_of, suffix_of};
use super::text::split_lines;
use super::{as_text, need, table, to_vec, R};
use crate::{err, JishiError, Val};

fn read_utf8(path: &str, on_missing: impl FnOnce() -> String) -> Result<String, JishiError> {
    if !Path::new(path).is_file() {
        return Err(err("文件错误", on_missing()));
    }
    let bytes =
        fs::read(path).map_err(|e| err("文件错误", format!("读文件「{path}」失败：{e}")))?;
    String::from_utf8(bytes)
        .map_err(|_| err("文件错误", format!("文件「{path}」不是 UTF-8 编码，没法按文本读取")))
}

/// 字节写（不做换行转换）。
fn write_bytes(path: &str, data: &[u8]) -> Result<(), JishiError> {
    fs::write(path, data).map_err(|e| err("文件错误", format!("写文件「{path}」失败：{e}")))
}

/// 文本写接口只收文本（M371）：字节/其他类型明确报类型错误，绝不静默字符串化。
fn 要文本值(v: &Val, 谁: &str) -> Result<String, JishiError> {
    match v {
        Val::Str(s) => Ok(s.to_string()),
        other => {
            let hint = if matches!(other, Val::Bytes(_)) {
                "写字节请用 文件.写字节 / 追加字节 / 原子写（不要传给文本写接口）"
            } else {
                "先用 文本(…) 显式转成文本；基石不做隐式转换"
            };
            Err(crate::err_with_hint(
                "类型错误",
                format!("「{谁}」要文本，得到的是「{}」", crate::type_label(other)),
                hint.to_string(),
            ))
        }
    }
}

/// `原子写` 收文本（UTF-8）或字节（M371）。
fn 要原子内容(v: &Val) -> Result<Vec<u8>, JishiError> {
    match v {
        Val::Str(s) => Ok(s.as_bytes().to_vec()),
        Val::Bytes(b) => Ok(b.as_ref().clone()),
        other => Err(crate::err_with_hint(
            "类型错误",
            format!("「原子写」的内容要文本或字节，得到的是「{}」", crate::type_label(other)),
            "文本直接传；字节用 文件.读字节/编码 得到；其他类型先用 文本(…) 转成文本"
                .to_string(),
        )),
    }
}

fn 要行列表(v: &Val, 谁: &str) -> Result<Vec<Val>, JishiError> {
    if matches!(v, Val::Bytes(_)) {
        return Err(crate::err_with_hint(
            "类型错误",
            format!("「{谁}」要列表，得到的是「字节」"),
            "逐行写文本传列表；写字节请用 文件.写字节 / 追加字节".to_string(),
        ));
    }
    let lines = to_vec(v)?;
    for line in &lines {
        if matches!(line, Val::Bytes(_)) {
            return Err(crate::err_with_hint(
                "类型错误",
                format!("「{谁}」的每一行不能是字节"),
                "写字节请用 文件.写字节 / 追加字节".to_string(),
            ));
        }
    }
    Ok(lines)
}

/// 「字节」这个参数收什么（M220）。
///
/// 两种都收：**真字节**（`编码.十六进制解码(...)` / `文件.读字节(...)` 给的），
/// 以及**0–255 的整数列表**。
///
/// 为什么加后一种：`营造框架` 那边（W6）手里常常就是一串整数（比如从
/// `字节[i]` 逐个攒出来的、或者协议里算出来的），以前必须先
/// `编码.十六进制解码(编码.十六进制编码(...))` 绕一圈 —— 那既是绕道，
/// 又容易在内联 `FF` / `00` 上出错。
///
/// ⚠️ **越界/非整数要逐项点名**（第几项、值是什么）：静默截断成 `&0xFF`
/// 是本项目最恨的那类「不报错的错答案」。
fn 要字节值(v: &Val, 谁: &str) -> Result<Vec<u8>, JishiError> {
    match v {
        Val::Bytes(b) => Ok(b.as_ref().clone()),
        Val::List(_) => {
            let 项们 = super::to_vec(v)?;
            let mut 出 = Vec::with_capacity(项们.len());
            for (i, 项) in 项们.iter().enumerate() {
                match 项 {
                    Val::Int(n) if (0..=255).contains(&n.get()) => 出.push(n.get() as u8),
                    other => {
                        return Err(err(
                            "文件错误",
                            format!(
                                "「{谁}」的列表里第 {} 项不是 0–255 的整数：{}",
                                i + 1,
                                crate::display(other)
                            ),
                        ))
                    }
                }
            }
            Ok(出)
        }
        other => Err(err(
            "文件错误",
            format!(
                "「{谁}」要传字节或 0–255 的整数列表，得到的是「{}」；文本请用 `{}`",
                crate::type_label(other),
                if 谁 == "写字节" { "写文本" } else { "追加文本" }
            ),
        )),
    }
}

/// 递归复制目录树（M118 / 台账 R207）。
fn 复制目录树(src: &Path, dst: &Path) -> std::io::Result<()> {
    fs::create_dir_all(dst)?;
    for entry in fs::read_dir(src)? {
        let e = entry?;
        let to = dst.join(e.file_name());
        if e.file_type()?.is_dir() {
            复制目录树(&e.path(), &to)?;
        } else {
            fs::copy(e.path(), &to)?;
        }
    }
    Ok(())
}

pub(crate) fn module() -> HashMap<String, Val> {
    table! { "文件";
        "写文本" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need("写文本", args, 2)?;
            let p = as_text(&args[0]);
            let 内容 = 要文本值(&args[1], "写文本")?;
            write_bytes(&p, 内容.as_bytes())?;
            Ok(Val::None_)
        },
        "读文本" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need("读文本", args, 1)?;
            let p = as_text(&args[0]);
            Ok(Val::Str(read_utf8(&p, || format!("找不到文件「{p}」，没法读取"))?.into()))
        },
        // M113：读整个文件成**字节**（不做任何编码转换）
        "读字节" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need("读字节", args, 1)?;
            let p = as_text(&args[0]);
            if !Path::new(&p).is_file() {
                return Err(err("文件错误", format!("找不到文件「{p}」，没法读取")));
            }
            let bytes = fs::read(&p)
                .map_err(|e| err("文件错误", format!("读文件「{p}」失败：{e}")))?;
            Ok(Val::Bytes(std::rc::Rc::new(bytes)))
        },
        "写字节" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need("写字节", args, 2)?;
            let p = as_text(&args[0]);
            let data = 要字节值(&args[1], "写字节")?;
            write_bytes(&p, &data)?;
            Ok(Val::None_)
        },
        "追加文本" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need("追加文本", args, 2)?;
            let p = as_text(&args[0]);
            let 内容 = 要文本值(&args[1], "追加文本")?;
            let mut f = fs::OpenOptions::new()
                .create(true)
                .append(true)
                .open(&p)
                .map_err(|e| err("文件错误", format!("打开「{p}」准备追加失败：{e}")))?;
            f.write_all(内容.as_bytes())
                .map_err(|e| err("文件错误", format!("往「{p}」追加内容失败：{e}")))?;
            Ok(Val::None_)
        },
        // 🔴 M118：`追加字节`。⚠️ 只收**字节**（M113 的类型）—— 文本走 `追加文本`，
        // 两者分开，免得「追加文本时字符编码由谁决定」这种模糊地带又冒出来。
        "追加字节" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need("追加字节", args, 2)?;
            let p = as_text(&args[0]);
            let 内容 = 要字节值(&args[1], "追加字节")?;
            let mut f = fs::OpenOptions::new()
                .create(true)
                .append(true)
                .open(&p)
                .map_err(|e| err("文件错误", format!("打开「{p}」准备追加失败：{e}")))?;
            f.write_all(&内容)
                .map_err(|e| err("文件错误", format!("往「{p}」追加字节失败：{e}")))?;
            Ok(Val::Int(crate::jint::JInt::new(内容.len() as i128)))
        },
        // 🔴 M199 / B1：批量追加。逐行 `追加文本` 每行**开关一次文件**
        //    （`基石数据库` 的 WAL 实测 0.2 ms/次，建索引时是主要开销）。
        //    语义与 `写行` 对称，只差开头是 append 不是 truncate。
        "追加行们" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need("追加行们", args, 2)?;
            let p = as_text(&args[0]);
            let lines = 要行列表(&args[1], "追加行们")?;
            let mut buf = String::new();
            for line in &lines {
                buf.push_str(&as_text(line));
                buf.push('\n');
            }
            let mut f = fs::OpenOptions::new()
                .create(true)
                .append(true)
                .open(&p)
                .map_err(|e| err("文件错误", format!("打开「{p}」准备追加失败：{e}")))?;
            f.write_all(buf.as_bytes())
                .map_err(|e| err("文件错误", format!("往「{p}」追加内容失败：{e}")))?;
            Ok(Val::None_)
        },
        "写行" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need("写行", args, 2)?;
            let p = as_text(&args[0]);
            let lines = 要行列表(&args[1], "写行")?;
            let mut buf = String::new();
            for line in &lines {
                buf.push_str(&as_text(line));
                buf.push('\n');
            }
            write_bytes(&p, buf.as_bytes())?;
            Ok(Val::None_)
        },
        "按行读" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need("按行读", args, 1)?;
            let p = as_text(&args[0]);
            let text = read_utf8(&p, || format!("找不到文件「{p}」，没法读取"))?;
            let items: Vec<Val> = split_lines(&text).into_iter().map(|s| Val::Str(s.into())).collect();
            Ok(crate::list_new(items))
        },
        "文件存在" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need("文件存在", args, 1)?;
            Ok(Val::Bool(Path::new(&as_text(&args[0])).exists()))
        },
        "是文件" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need("是文件", args, 1)?;
            Ok(Val::Bool(Path::new(&as_text(&args[0])).is_file()))
        },
        "是目录" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need("是目录", args, 1)?;
            Ok(Val::Bool(Path::new(&as_text(&args[0])).is_dir()))
        },
        "列出目录" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            let p = if args.is_empty() { ".".to_string() } else { as_text(&args[0]) };
            let path = Path::new(&p);
            if !path.is_dir() {
                return Err(err("文件错误", format!("目录「{p}」不存在，没法列出内容")));
            }
            let mut names: Vec<String> = Vec::new();
            for entry in fs::read_dir(path)
                .map_err(|e| err("文件错误", format!("读目录「{p}」失败：{e}")))?
            {
                let entry =
                    entry.map_err(|e| err("文件错误", format!("读目录「{p}」失败：{e}")))?;
                names.push(entry.file_name().to_string_lossy().to_string());
            }
            names.sort();
            Ok(crate::list_new(names.into_iter().map(|s| Val::Str(s.into())).collect()))
        },
        "创建目录" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need("创建目录", args, 1)?;
            let p = as_text(&args[0]);
            // 与 Python 侧一致：自动创建中间层级、已存在也不报错
            fs::create_dir_all(&p)
                .map_err(|e| err("文件错误", format!("创建目录「{p}」失败：{e}")))?;
            Ok(Val::None_)
        },
        "删除文件" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need("删除文件", args, 1)?;
            let p = as_text(&args[0]);
            let path = Path::new(&p);
            if path.is_file() {
                fs::remove_file(path)
                    .map_err(|e| err("文件错误", format!("删除「{p}」失败：{e}")))?;
                Ok(Val::None_)
            } else if path.is_dir() {
                Err(err(
                    "文件错误",
                    format!("「{p}」是目录，请先清空再删里面的文件；删目录的功能暂未提供"),
                ))
            } else {
                Err(err("文件错误", format!("找不到文件「{p}」，没法删除")))
            }
        },
        "复制" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need("复制", args, 2)?;
            let src = as_text(&args[0]);
            let dst = as_text(&args[1]);
            fs::copy(&src, &dst)
                .map_err(|_| err("文件错误", format!("无法把「{src}」复制到「{dst}」")))?;
            Ok(Val::None_)
        },
        // 🔴 M118（台账 R207）：复制**整棵目录树**。目标已存在就报错 ——
        // 自动合并/覆盖太容易把东西搞乱（与 `shutil.copytree` 同规矩）。
        "复制目录" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need("复制目录", args, 2)?;
            let src = as_text(&args[0]);
            let dst = as_text(&args[1]);
            if !Path::new(&src).is_dir() {
                return Err(err("文件错误", format!("「{src}」不是目录，没法复制")));
            }
            if Path::new(&dst).exists() {
                return Err(err(
                    "文件错误",
                    format!("「{dst}」已经存在，没法复制目录过去（先 `路径.递归删除` 它）"),
                ));
            }
            复制目录树(Path::new(&src), Path::new(&dst))
                .map_err(|e| err("文件错误", format!("复制目录「{src}」到「{dst}」失败：{e}")))?;
            Ok(Val::Str(dst.into()))
        },
        "文件大小" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need("文件大小", args, 1)?;
            let p = as_text(&args[0]);
            match fs::metadata(&p) {
                Ok(m) if m.is_file() => Ok(Val::Int(crate::jint::JInt::new(m.len() as i128))),
                _ => Err(err("文件错误", format!("找不到文件「{p}」，没法获取大小"))),
            }
        },
        "原子写" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need("原子写", args, 2)?;
            let p = as_text(&args[0]);
            // M371：先校验内容类型（错误不留下空目录/临时文件）
            let 内容 = 要原子内容(&args[1])?;
            let path = Path::new(&p);
            // 临时文件必须与目标**同目录**（同盘才能 `rename` 成原子操作）
            let dir = match path.parent() {
                Some(d) if !d.as_os_str().is_empty() => d.to_path_buf(),
                _ => std::path::PathBuf::from("."),
            };
            fs::create_dir_all(&dir)
                .map_err(|e| err("文件错误", format!("写「{p}」失败：建不了目录（{e}）")))?;
            let 本名 = path
                .file_name()
                .map(|n| n.to_string_lossy().to_string())
                .unwrap_or_else(|| "临时".to_string());
            let 临时 = dir.join(format!("{本名}.{}.tmp", super::path::唯一名()));
            fs::write(&临时, 内容)
                .map_err(|e| err("文件错误", format!("写「{p}」失败：{e}")))?;
            // 🔴 **Windows 上 `fs::rename` 不能覆盖已存在的文件**（POSIX 可以）。
            //    以前这里直接 `rename` ⇒ 「原子写一个已存在的文件」在 Windows 上
            //    **必失败**（`[WinError 5]`）。数据库 `关闭` 时要把日志临时文件
            //    rename 成 `.log`，而 `.log` 早就存在 —— 于是 Windows 上关库必崩。
            //    （Python 侧用的是 `os.replace`，它能覆盖，所以两边行为不一致。）
            //
            // ⇒ 先试 `rename`（POSIX 一步到位）；失败且目标已存在时，
            //    **先删目标再 rename**。删+rename 之间不是原子的（进程崩会丢那个文件），
            //    但这是 Windows 的固有限制 —— 而且"临时文件还在"比"半个文件"安全得多。
            match fs::rename(&临时, &p) {
                Ok(()) => Ok(Val::None_),
                Err(_) if path.exists() => {
                    // 再试几次：目标可能刚被别的句柄释放（Windows 有延迟）。
                    //
                    // 📌 **M297 更正**：2026-12-14 CI 上 `test_m217` 连红两轮，
                    //    当时以为是退避预算不够（排到 2 秒还失败）—— **判错了**。
                    //    真凶是 `数据库.关闭` 自己漏关日志柄（`.db.log` 被本进程
                    //    占着，见 `数据库.jsh` 的 `_引擎_关闭`），自己占的重试到天亮
                    //    也没用。bug 已修，这里退回原档（Python 侧同刻同改）。
                    let mut 上次 = None;
                    for ms in [0u64, 40, 80, 160, 320, 640] {
                        if ms > 0 {
                            std::thread::sleep(std::time::Duration::from_millis(ms));
                        }
                        match fs::remove_file(&p) {
                            Ok(()) => {}
                            Err(e) if e.kind() == std::io::ErrorKind::NotFound => {}
                            Err(e) => {
                                上次 = Some(e);
                                continue;
                            }
                        }
                        match fs::rename(&临时, &p) {
                            Ok(()) => return Ok(Val::None_),
                            Err(e) => 上次 = Some(e),
                        }
                    }
                    let _ = fs::remove_file(&临时);
                    let 原错 = 上次.map(|e| e.to_string())
                        .unwrap_or_else(|| "重试 6 次仍未成功".to_string());
                    // 与 Python 侧 `文件.原子写` 同一句提示（判据会比整段报错）
                    if 原错.contains("拒绝访问") || 原错.contains("Access is denied")
                        || 原错.contains("另一个程序") || 原错.contains("being used")
                    {
                        return Err(crate::err_with_hint(
                            "文件错误",
                            format!("写「{p}」失败：{原错}"),
                            "这个文件正被别的程序占着（杀毒/同步网盘/编辑器预览都可能）。\
                             关掉它再试，或换个路径".to_string()));
                    }
                    Err(err("文件错误", format!("写「{p}」失败：{原错}")))
                }
                Err(e) => {
                    let _ = fs::remove_file(&临时); // 出错清掉临时文件
                    Err(err("文件错误", format!("写「{p}」失败：{e}")))
                }
            }
        },
        "路径拼接" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            // 对齐 Python 侧：用的是 `PurePosixPath`，**总是 `/`**。
            // ⚠️ 它不只是「用 `/` 连起来」—— 见 `pure_posix_join` 的注释。
            let parts: Vec<String> = args.iter().map(as_text).collect();
            Ok(Val::Str(pure_posix_join(&parts).into()))
        },
        "文件名" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need("文件名", args, 1)?;
            Ok(Val::Str(file_name_of(&as_text(&args[0])).into()))
        },
        "扩展名" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need("扩展名", args, 1)?;
            Ok(Val::Str(suffix_of(&file_name_of(&as_text(&args[0]))).into()))
        },
    }
}

/// `PurePosixPath(*parts)` 的等价物 —— Python 的 `文件.路径拼接` 就是它。
///
/// ⚠️ **它不只是「用 `/` 连起来」**：`PurePosixPath` 会**吃掉空段与 `.` 段**
/// （`("./x", "y")` → `x/y`、`(".", "x")` → `x`、`("a//b", "c")` → `a/b/c`），
/// 但**保留 `..`**（`("a", "..")` → `a/..`）；整段都空时给 `"."`（绝对路径给 `"/"`）。
///
/// 📌 宿主以前只做「拼接」，于是 `文件.路径拼接(".", "pyproject.toml")` 在宿主上
/// 给 `./pyproject.toml`、在 Python 上给 `pyproject.toml` —— 而这个串还会被塞进
/// 「找不到文件「X」，无法读取」这类**给用户看的报错**里，一眼就能看出两边不一样
/// （R7.4 的 CLI 闸门逐字节比出来的）。
fn pure_posix_join(parts: &[String]) -> String {
    // ① 先按 `posixpath.join` 拼：绝对段重置、空段不生效、非空段之间补 `/`
    let mut joined = String::new();
    for p in parts {
        if p.starts_with('/') || joined.is_empty() {
            joined = p.clone();
        } else {
            if !joined.ends_with('/') {
                joined.push('/');
            }
            joined.push_str(p);
        }
    }
    // ② 再按 `PurePath` 的解析规则分段：丢掉空段与 `.`，保留 `..`
    let abs = joined.starts_with('/');
    let segs: Vec<&str> = joined
        .split('/')
        .filter(|s| !s.is_empty() && *s != ".")
        .collect();
    if segs.is_empty() {
        return if abs { "/".to_string() } else { ".".to_string() };
    }
    let body = segs.join("/");
    if abs {
        format!("/{body}")
    } else {
        body
    }
}
