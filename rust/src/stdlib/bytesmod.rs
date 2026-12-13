//! 标准库 `字节`（Python 侧 `jishi/stdlib/字节.py`，12 个函数 + 一个缓冲句柄）。
//!
//! M291：把数字按**宽度**与**端序**打成字节、把字节摊开成值，外加一个可变的
//! 累积器句柄。设计取舍见 `docs/路径图-0.4.x.md` §3.5 与 `CHANGELOG.md` M291：
//!
//! - 🔴 **参数，不是格式串**：`整数(值, 宽度=4, 端="小")`。`"<IH"` 那种写法要让
//!   用户背 `I` 是 2 还是 4 字节（D90 否掉的就是这种「猜缩写」）。
//! - 🔴 **越界报错，不静默截断**（与 `文件.写字节` 同口径）。
//! - **宽度只许 1/2/4/8**（小数 4/8）：别的宽度没有对应的机器整数。
//! - `字节` 本身**还是不可变值**；要攒就开 `字节.缓冲()`（`NativeObj` 句柄）。
//!
//! ⚠️ 文案与 Python 侧**逐字一致**（`check_engines` 会把错误输出也拿来逐字比）：
//! 改一句话要两边一起改。

use crate::BuiltinHost;
use std::collections::HashMap;
use std::rc::Rc;

use super::{need_range, table, R};
use crate::{display, err, native_obj, type_label, NativeObj, Val};

/// 允许的整数宽度（字节）。
const 整数宽度们: [usize; 4] = [1, 2, 4, 8];
/// 允许的小数宽度（字节）。
const 小数宽度们: [usize; 2] = [4, 8];
/// 语言的整数是 64 位有符号 ⇒ 无符号 8 字节只能读到 `i64::MAX`。
const 整数上限: i128 = i64::MAX as i128;

fn 参(args: &[Val], i: usize) -> Option<&Val> {
    args.get(i)
}

/// 「端」→ 是否**大端**。缺省小端。
fn 取端(名: &str, v: Option<&Val>) -> Result<bool, crate::JishiError> {
    match v {
        None => Ok(false),
        Some(Val::Str(s)) if &**s == "小" => Ok(false),
        Some(Val::Str(s)) if &**s == "大" => Ok(true),
        Some(Val::Str(s)) => Err(err(
            "值错误",
            format!("「{名}」的「端」只能是「小」或「大」，得到了「{s}」"),
        )),
        Some(other) => Err(err(
            "值错误",
            format!(
                "「{名}」的「端」只能是「小」或「大」，得到了「{}」",
                type_label(other)
            ),
        )),
    }
}

/// 「宽度」：必须是整数，且落在 `允许` 里。
fn 取宽度(名: &str, v: &Val, 允许: &[usize]) -> Result<usize, crate::JishiError> {
    let n = match v {
        Val::Int(i) => i.get(),
        other => {
            return Err(err(
                "值错误",
                format!(
                    "「{名}」的「宽度」要是整数（单位：字节），得到了「{}」",
                    type_label(other)
                ),
            ))
        }
    };
    match usize::try_from(n).ok().filter(|w| 允许.contains(w)) {
        Some(w) => Ok(w),
        None => Err(err(
            "值错误",
            format!(
                "「{名}」的「宽度」只能是 {} 个字节，得到了 {n}",
                允许
                    .iter()
                    .map(|w| w.to_string())
                    .collect::<Vec<_>>()
                    .join("、")
            ),
        )),
    }
}

/// 字节 / 0-255 的整数列表 → `Vec<u8>`（与 Python 侧 `_取字节` 同规则）。
fn 取字节数据(名: &str, v: &Val) -> Result<Vec<u8>, crate::JishiError> {
    match v {
        Val::Bytes(b) => Ok(b.as_ref().clone()),
        Val::List(l) => {
            let items = l.borrow().clone();
            let mut out = Vec::with_capacity(items.len());
            for (i, x) in items.iter().enumerate() {
                match x {
                    Val::Int(n) if (0..=255).contains(&n.get()) => out.push(n.get() as u8),
                    Val::Int(n) => {
                        return Err(err(
                            "值错误",
                            format!("「{名}」里第 {} 个超出范围（要 0-255）：{}", i + 1, n.get()),
                        ))
                    }
                    other => {
                        return Err(err(
                            "值错误",
                            format!(
                                "「{名}」里第 {} 个不是 0-255 的整数：{}",
                                i + 1,
                                display(other)
                            ),
                        ))
                    }
                }
            }
            Ok(out)
        }
        other => Err(err(
            "值错误",
            format!(
                "「{名}」要传字节或 0-255 的整数列表，得到了「{}」",
                type_label(other)
            ),
        )),
    }
}

/// 整数入参：整数 / 整数值的小数 / 布尔（与 Python 侧 `_取整数` 同口径）。
fn 取整数(名: &str, v: &Val) -> Result<i128, crate::JishiError> {
    match v {
        Val::Int(i) => Ok(i.get()),
        Val::Bool(b) => Ok(if *b { 1 } else { 0 }),
        Val::Float(f) if f.fract() == 0.0 => Ok(*f as i128),
        other => Err(err(
            "值错误",
            format!("「{名}」要传整数，得到了「{}」", type_label(other)),
        )),
    }
}

/// 从「数据」的「偏移」处切出「宽度」字节；越界**明确报错**并带上位置。
fn 取窗口(
    名: &str,
    数据: &[u8],
    偏移: i128,
    宽: usize,
) -> Result<std::ops::Range<usize>, crate::JishiError> {
    if 偏移 < 0 {
        return Err(err(
            "值错误",
            format!("「{名}」的「偏移」不能是负数：{偏移}"),
        ));
    }
    // 🔴 **先比再转**：`偏移 as usize` 对超出 `usize` 的值是**截断**（不是饱和），
    //    传个 2^64 会静默变成 0 —— 那就等于「越界了还照读第 0 个字节」。
    if (偏移 as u128) > 数据.len() as u128 {
        return Err(err(
            "值错误",
            format!(
                "「{名}」越界：要从第 {偏移} 个字节读 {宽} 个，而数据只有 {} 个字节",
                数据.len()
            ),
        ));
    }
    let 起 = 偏移 as usize;
    if 起 + 宽 > 数据.len() {
        return Err(err(
            "值错误",
            format!(
                "「{名}」越界：要从第 {起} 个字节读 {宽} 个，而数据只有 {} 个字节",
                数据.len()
            ),
        ));
    }
    Ok(起..起 + 宽)
}

/// 偏移参数：缺省 0，必须是整数（布尔不算）。
fn 取偏移(名: &str, v: Option<&Val>) -> Result<i128, crate::JishiError> {
    match v {
        None => Ok(0),
        Some(Val::Int(i)) => Ok(i.get()),
        Some(other) => Err(err(
            "值错误",
            format!(
                "「{名}」的「偏移」要是整数，得到了「{}」",
                type_label(other)
            ),
        )),
    }
}

/// 「起点」：非负整数；超出长度不算错（那是「找不到」）。
fn 取起点(名: &str, v: Option<&Val>) -> Result<usize, crate::JishiError> {
    match v {
        None => Ok(0),
        Some(Val::Int(i)) => {
            let n = i.get();
            if n < 0 {
                return Err(err(
                    "值错误",
                    format!("「{名}」的「起点」不能是负数：{n}"),
                ));
            }
            Ok(n as usize)
        }
        Some(other) => Err(err(
            "值错误",
            format!(
                "「{名}」的「起点」要是整数，得到了「{}」",
                type_label(other)
            ),
        )),
    }
}

/// 在 `数据[起..]` 里找 `目标` 第一次出现的位置（找不到 `None`）。
///
/// 📌 朴素滑窗：目标和数据都是内存里的短段（PNG 魔数、分隔符），没有引入
///    memchr 依赖的必要；真慢了再换（先有判据，再谈优化）。
fn 找位置(数据: &[u8], 目标: &[u8], 起: usize) -> Option<usize> {
    if 起 > 数据.len() {
        return None;
    }
    if 目标.is_empty() {
        return Some(起);
    }
    if 目标.len() > 数据.len() - 起 {
        return None;
    }
    let 末 = 数据.len() - 目标.len();
    (起..=末).find(|&i| &数据[i..i + 目标.len()] == 目标)
}

/// `查找` / `包含` 共用。`允许起点` 决定收不收第三个参数（`包含` 不收）。
fn 找位置带参(
    名: &'static str,
    args: &[Val],
    允许起点: bool,
) -> Result<Option<usize>, crate::JishiError> {
    need_range(名, args, 2, if 允许起点 { 3 } else { 2 })?;
    let 数据 = 取字节数据(名, &args[0])?;
    let 目标 = 取字节数据(名, &args[1])?;
    let 起 = if 允许起点 {
        取起点(名, 参(args, 2))?
    } else {
        0
    };
    Ok(找位置(&数据, &目标, 起))
}

// ---------------------------------------------------------------------------
// 字节缓冲（`NativeObj` 句柄）：状态就是一块 `Vec<u8>`
// ---------------------------------------------------------------------------

fn 借数据(对象: &NativeObj) -> std::cell::Ref<'_, Vec<u8>> {
    std::cell::Ref::map(对象.state.borrow(), |s| {
        s.downcast_ref::<Vec<u8>>().expect("NativeObj 应是字节缓冲")
    })
}

fn 借数据可变(对象: &NativeObj) -> std::cell::RefMut<'_, Vec<u8>> {
    std::cell::RefMut::map(对象.state.borrow_mut(), |s| {
        s.downcast_mut::<Vec<u8>>().expect("NativeObj 应是字节缓冲")
    })
}

fn 缓冲_追加(对象: &Rc<NativeObj>, args: &[Val], _h: &mut dyn BuiltinHost) -> R {
    need_range("追加", args, 1, 1)?;
    let 段 = 取字节数据("追加", &args[0])?;
    借数据可变(对象).extend_from_slice(&段);
    Ok(Val::None_)
}

fn 缓冲_长度(对象: &Rc<NativeObj>, args: &[Val], _h: &mut dyn BuiltinHost) -> R {
    need_range("长度", args, 0, 0)?;
    Ok(Val::Int(crate::jint::JInt::new(借数据(对象).len() as i128)))
}

fn 缓冲_取(对象: &Rc<NativeObj>, args: &[Val], _h: &mut dyn BuiltinHost) -> R {
    need_range("取", args, 0, 0)?;
    Ok(Val::Bytes(Rc::new(借数据(对象).clone())))
}

fn 缓冲_清空(对象: &Rc<NativeObj>, args: &[Val], _h: &mut dyn BuiltinHost) -> R {
    need_range("清空", args, 0, 0)?;
    借数据可变(对象).clear();
    Ok(Val::None_)
}

const 缓冲方法: &[(&str, crate::NativeFn)] = &[
    ("追加", 缓冲_追加),
    ("长度", 缓冲_长度),
    ("取", 缓冲_取),
    ("清空", 缓冲_清空),
];

/// `整数` / `无符号整数` 共用（相差的只有范围与补码的符号位）。
fn 打包整数(名: &'static str, args: &[Val], 有符号: bool) -> R {
    need_range(名, args, 1, 3)?;
    let 宽 = match 参(args, 1) {
        None => 4,
        Some(v) => 取宽度(名, v, &整数宽度们)?,
    };
    let 大 = 取端(名, 参(args, 2))?;
    let n = 取整数(名, &args[0])?;
    let (下限, 上限) = if 有符号 {
        上界(8 * 宽)
    } else {
        (0, 下界无符号(8 * 宽))
    };
    if n < 下限 || n > 上限 {
        let 符 = if 有符号 { "有符号" } else { "无符号" };
        return Err(err(
            "值错误",
            format!(
                "值 {n} 超出 {宽} 字节{符}整数的范围（{下限}..{上限}）—— \
                 要截断就自己先算好，本模块不静默截断"
            ),
        ));
    }
    let 位 = (n as i64) as u64;
    let 全 = if 大 { 位.to_be_bytes() } else { 位.to_le_bytes() };
    let 出 = if 大 { 全[8 - 宽..].to_vec() } else { 全[..宽].to_vec() };
    Ok(Val::Bytes(Rc::new(出)))
}

/// `读整数` / `读无符号整数` 共用。
fn 解包整数(名: &'static str, args: &[Val], 有符号: bool) -> R {
    need_range(名, args, 1, 4)?;
    // 📌 参数顺序：数据 → 宽度 → 端 → 偏移（与 Python 侧逐字一致）
    let 宽 = match 参(args, 1) {
        None => 4,
        Some(v) => 取宽度(名, v, &整数宽度们)?,
    };
    let 大 = 取端(名, 参(args, 2))?;
    let 数据 = 取字节数据(名, &args[0])?;
    let 偏移 = 取偏移(名, 参(args, 3))?;
    let 窗 = 取窗口(名, &数据, 偏移, 宽)?;
    let mut x: u64 = 0;
    for (i, b) in 数据[窗].iter().enumerate() {
        if 大 {
            x = (x << 8) | (*b as u64);
        } else {
            x |= (*b as u64) << (8 * i);
        }
    }
    let 值: i128 = if 有符号 {
        let 移 = (64 - 8 * 宽) as u32;
        (((x << 移) as i64) >> 移) as i128
    } else {
        x as i128
    };
    if !有符号 && 宽 == 8 && 值 > 整数上限 {
        return Err(err(
            "值错误",
            format!(
                "读出来的无符号 8 字节整数 {值} 超出本语言整数上限 {整数上限} —— \
                 要么用 `读整数`（得到负数），要么拆成两个 4 字节"
            ),
        ));
    }
    Ok(Val::Int(crate::jint::JInt::new(值)))
}

pub(crate) fn module() -> HashMap<String, Val> {
    table! { "字节";
        "整数" => |args: &[Val], _h: &mut dyn BuiltinHost| -> R {
            打包整数("整数", args, true)
        },
        "无符号整数" => |args: &[Val], _h: &mut dyn BuiltinHost| -> R {
            打包整数("无符号整数", args, false)
        },
        "读整数" => |args: &[Val], _h: &mut dyn BuiltinHost| -> R {
            解包整数("读整数", args, true)
        },
        "读无符号整数" => |args: &[Val], _h: &mut dyn BuiltinHost| -> R {
            解包整数("读无符号整数", args, false)
        },
        "小数" => |args: &[Val], _h: &mut dyn BuiltinHost| -> R {
            need_range("小数", args, 1, 3)?;
            let 宽 = match 参(args, 1) {
                None => 8,
                Some(v) => 取宽度("小数", v, &小数宽度们)?,
            };
            let 大 = 取端("小数", 参(args, 2))?;
            let 值 = match &args[0] {
                Val::Int(i) => i.get() as f64,
                Val::Float(f) => *f,
                other => {
                    return Err(err(
                        "值错误",
                        format!("「小数」要传数字，得到了「{}」", type_label(other)),
                    ))
                }
            };
            let 出 = if 宽 == 4 {
                let 位 = (值 as f32).to_bits();
                if 大 { 位.to_be_bytes().to_vec() } else { 位.to_le_bytes().to_vec() }
            } else {
                let 位 = 值.to_bits();
                if 大 { 位.to_be_bytes().to_vec() } else { 位.to_le_bytes().to_vec() }
            };
            Ok(Val::Bytes(Rc::new(出)))
        },
        "读小数" => |args: &[Val], _h: &mut dyn BuiltinHost| -> R {
            need_range("读小数", args, 1, 4)?;
            let 宽 = match 参(args, 1) {
                None => 8,
                Some(v) => 取宽度("读小数", v, &小数宽度们)?,
            };
            let 大 = 取端("读小数", 参(args, 2))?;
            let 数据 = 取字节数据("读小数", &args[0])?;
            let 偏移 = 取偏移("读小数", 参(args, 3))?;
            let 窗 = 取窗口("读小数", &数据, 偏移, 宽)?;
            let 片 = &数据[窗];
            let 值 = if 宽 == 4 {
                let mut a = [0u8; 4];
                a.copy_from_slice(片);
                let 位 = if 大 { u32::from_be_bytes(a) } else { u32::from_le_bytes(a) };
                f32::from_bits(位) as f64
            } else {
                let mut a = [0u8; 8];
                a.copy_from_slice(片);
                let 位 = if 大 { u64::from_be_bytes(a) } else { u64::from_le_bytes(a) };
                f64::from_bits(位)
            };
            Ok(Val::Float(值))
        },
        "连接" => |args: &[Val], _h: &mut dyn BuiltinHost| -> R {
            need_range("连接", args, 1, 1)?;
            match &args[0] {
                Val::Bytes(b) => Ok(Val::Bytes(Rc::new(b.as_ref().clone()))),
                Val::List(l) => {
                    let items = l.borrow().clone();
                    let mut 出: Vec<u8> = Vec::new();
                    for (i, 段) in items.iter().enumerate() {
                        let 字节段 = 取字节数据(&format!("连接的第 {} 段", i + 1), 段)?;
                        出.extend_from_slice(&字节段);
                    }
                    Ok(Val::Bytes(Rc::new(出)))
                }
                other => Err(err(
                    "值错误",
                    format!(
                        "「连接」要传字节或一串字节，得到了「{}」",
                        type_label(other)
                    ),
                )),
            }
        },
        "查找" => |args: &[Val], _h: &mut dyn BuiltinHost| -> R {
            match 找位置带参("查找", args, true)? {
                Some(i) => Ok(Val::Int(crate::jint::JInt::new(i as i128))),
                None => Ok(Val::Int(crate::jint::JInt::new(-1))),
            }
        },
        "包含" => |args: &[Val], _h: &mut dyn BuiltinHost| -> R {
            Ok(Val::Bool(找位置带参("包含", args, false)?.is_some()))
        },
        "拆分" => |args: &[Val], _h: &mut dyn BuiltinHost| -> R {
            need_range("拆分", args, 2, 2)?;
            let 数据 = 取字节数据("拆分", &args[0])?;
            let 分隔 = 取字节数据("拆分", &args[1])?;
            if 分隔.is_empty() {
                return Err(err(
                    "值错误",
                    "「拆分」的「分隔符」不能为空 —— 要逐个字节分开，用 `遍历` 或 `缓冲`"
                        .to_string(),
                ));
            }
            // 连续两个分隔符中间是**空段**（协议分帧要的行为，与 Python 侧一致）
            let mut 段们: Vec<Val> = Vec::new();
            let mut 起 = 0usize;
            let mut i = 0usize;
            while i + 分隔.len() <= 数据.len() {
                if &数据[i..i + 分隔.len()] == &分隔[..] {
                    段们.push(Val::Bytes(Rc::new(数据[起..i].to_vec())));
                    i += 分隔.len();
                    起 = i;
                } else {
                    i += 1;
                }
            }
            段们.push(Val::Bytes(Rc::new(数据[起..].to_vec())));
            Ok(crate::list_new(段们))
        },
        "替换" => |args: &[Val], _h: &mut dyn BuiltinHost| -> R {
            need_range("替换", args, 3, 3)?;
            let 数据 = 取字节数据("替换", &args[0])?;
            let 旧 = 取字节数据("替换", &args[1])?;
            let 新 = 取字节数据("替换", &args[2])?;
            if 旧.is_empty() {
                return Err(err(
                    "值错误",
                    "「替换」的「旧」不能为空 —— 要插入一段就用 `连接` 或 `缓冲`"
                        .to_string(),
                ));
            }
            let mut 出: Vec<u8> = Vec::with_capacity(数据.len());
            let mut 起 = 0usize;
            let mut i = 0usize;
            while i + 旧.len() <= 数据.len() {
                if &数据[i..i + 旧.len()] == &旧[..] {
                    出.extend_from_slice(&数据[起..i]);
                    出.extend_from_slice(&新);
                    i += 旧.len();
                    起 = i;
                } else {
                    i += 1;
                }
            }
            出.extend_from_slice(&数据[起..]);
            Ok(Val::Bytes(Rc::new(出)))
        },
        "缓冲" => |args: &[Val], _h: &mut dyn BuiltinHost| -> R {
            need_range("缓冲", args, 0, 0)?;
            Ok(native_obj(
                "字节缓冲",
                缓冲方法,
                Rc::new(std::cell::RefCell::new(Vec::<u8>::new())),
            ))
        },
    }
}

/// 有符号 `位数` 位的上下界 → `(下限, 上限)`。
fn 上界(位数: usize) -> (i128, i128) {
    let 半 = 1i128 << (位数 - 1);
    (-半, 半 - 1)
}

/// 无符号 `位数` 位的上限（8 字节那档再卡语言上限）。
fn 下界无符号(位数: usize) -> i128 {
    let 满 = (1i128 << 位数) - 1;
    if 位数 == 64 {
        std::cmp::min(满, 整数上限)
    } else {
        满
    }
}
