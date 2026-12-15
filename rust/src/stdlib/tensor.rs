//! 标准库 `张量`（M301）—— AI 训练的地基。Python 侧 `jishi/stdlib/张量.py`，16 个函数。
//!
//! ## 为什么要有它（路径图 §8.2 的实测）
//!
//! 同一台机器、同一个口径，**热点算子放在宿主里差 50 倍**：
//! `矩阵.乘`（Rust 原生）**248 MFLOP/s**，而手写下标循环（基石）只有 **4.7 M**。
//! 一个 epoch（MLP 1024→128→146，1168 条）前者 4.2 秒、后者 112 秒。
//! ⇒ **算子原生、训练逻辑写在基石里**（M303 的 `训练.jsh`）。这一站只做算子。
//!
//! ## 三条刻意的决定
//!
//! 1. 🔴 **引用语义**（像 `字节缓冲`，但不用关）：`令 乙 = 甲` 拿到的是**同一个**张量，
//!    `置` / `加自` / `减自` 就地改它。想要独立一份用 `张量.复制`。
//!    理由：训练里每步都要更新 1.4 MB 的权重，值语义会把它拷一遍再丢。
//!    ⚠️ 与 `图像` 正相反（那个是不可变值类型）—— 一个是「数据」，一个是「工作区」。
//! 2. 🔴 **自带 PRNG**（xorshift64*）：**两宿主同一序列**。不用各宿主的 `random` ——
//!    那玩意儿三平台各说各话，「同种子可复现」就成了空话（M303 的权重初始化靠它）。
//! 3. 🔴 **广播只按一条规矩**：从右往左比，每一维**要么相等、要么其中一个是 1**
//!    （与 NumPy 同一条，但只支持这条 —— 不搞「自动插轴」那种猜）。
//!
//! ## 数值口径：两宿主**逐字节相同**
//!
//! 所有运算都是 `f64`，且**两侧的运算顺序逐条镜像**（连 `矩阵乘` 的三重循环次序都一样）：
//! `矩阵乘` 用 i-k-j（内层顺着 B 的行扫，缓存友好），`+=` 的累加次序两侧相同 ⇒ 结果位相同。
//! `exp` / `ln` / `tanh` 走平台 libm（两侧都调同一个），同机上逐位一致。

use crate::jint::JInt;
use crate::{display, err, native_obj, type_label, BuiltinHost, JishiError, NativeObj, Val};
use std::cell::{Ref, RefCell, RefMut};
use std::collections::HashMap;
use std::rc::Rc;

use super::{as_num, need_range, table, to_vec, R};

// ---------------------------------------------------------------------------
// 数据
// ---------------------------------------------------------------------------

/// 一个张量：形状 + **行优先**（C 序）的 `f64` 缓冲。
///
/// `形状` 至少一维（没有 0 维张量 —— 要标量就 `归约` 全部，那个返回小数）。
pub(crate) struct 张量 {
    形状: Vec<usize>,
    数据: Vec<f64>,
}

/// `2x3` / `6` —— 报错与 `打印` 都用它。
fn 形状文本(s: &[usize]) -> String {
    s.iter().map(|d| d.to_string()).collect::<Vec<_>>().join("x")
}

fn 借<'a>(对象: &'a NativeObj) -> Ref<'a, 张量> {
    Ref::map(对象.state.borrow(), |s| {
        s.downcast_ref::<张量>().expect("NativeObj 应是张量")
    })
}

fn 借可变<'a>(对象: &'a NativeObj) -> RefMut<'a, 张量> {
    RefMut::map(对象.state.borrow_mut(), |s| {
        s.downcast_mut::<张量>().expect("NativeObj 应是张量")
    })
}

/// 取第 `i` 个参数当张量句柄（不是张量就把**收到的是什么**说出来）。
fn 取张(名: &str, args: &[Val], i: usize) -> Result<Rc<NativeObj>, JishiError> {
    let v = match args.get(i) {
        Some(v) => v,
        None => return Err(err("类型错误", format!("「{名}」要一个张量，但没给"))),
    };
    if let Val::Native(o) = v {
        if o.state.borrow().downcast_ref::<张量>().is_some() {
            return Ok(Rc::clone(o));
        }
        return Err(err(
            "类型错误",
            format!("「{名}」要一个张量，但收到「{}」（{}）", display(v), o.type_name),
        ));
    }
    Err(err(
        "类型错误",
        format!("「{名}」要一个张量，但收到「{}」（{}）", display(v), type_label(v)),
    ))
}

fn 句柄(t: 张量) -> Val {
    native_obj("张量", &[], Rc::new(RefCell::new(t)))
}

fn 要数(名: &str, v: &Val) -> Result<f64, JishiError> {
    as_num(v).map_err(|_| {
        err("类型错误", format!("「{名}」要一个数字，但收到「{}」（{}）", display(v), type_label(v)))
    })
}

fn 要整数(名: &str, v: &Val, 什么: &str) -> Result<i128, JishiError> {
    match v {
        Val::Int(n) => Ok(n.get()),
        other => Err(err(
            "类型错误",
            format!("「{名}」的「{什么}」要整数，但收到「{}」", display(other)),
        )),
    }
}

// ---------------------------------------------------------------------------
// 形状：解析 / 广播 / 下标
// ---------------------------------------------------------------------------

/// 参数 → 形状（正整数列表）。
fn 取形状(名: &str, v: &Val) -> Result<Vec<usize>, JishiError> {
    let 不能 = || {
        err(
            "类型错误",
            format!("「{名}」的「形状」要一个整数列表（如 [2, 3]），但收到「{}」（{}）",
                    display(v), type_label(v)),
        )
    };
    if let Val::Str(_) | Val::Bytes(_) = v {
        return Err(不能());
    }
    let 们 = to_vec(v).map_err(|_| 不能())?;
    if 们.is_empty() {
        return Err(err("值错误", format!("「{名}」的「形状」至少要有一维")));
    }
    let mut 出 = Vec::with_capacity(们.len());
    for (i, d) in 们.iter().enumerate() {
        let n = match d {
            Val::Int(n) => n.get(),
            other => {
                return Err(err(
                    "类型错误",
                    format!("「{名}」的「形状」第 {} 维不是整数（收到「{}」）", i + 1, display(other)),
                ))
            }
        };
        if n <= 0 {
            return Err(err(
                "值错误",
                format!("「{名}」的「形状」每一维都要大于 0（第 {} 维是 {n}）", i + 1),
            ));
        }
        if n > 100_000_000 {
            return Err(err("值错误", format!("「{名}」的「形状」第 {} 维太大了（{n}）", i + 1)));
        }
        出.push(n as usize);
    }
    // 总量上限：别让 `[100000, 100000]` 把内存吃光
    let 总: usize = 出.iter().product();
    if 总 > 200_000_000 {
        return Err(err("值错误", format!("「{名}」要 {总} 个元素，太多了（上限 2 亿）")));
    }
    Ok(出)
}

/// 广播：从右往左比，每一维要么相等、要么其中一个是 1。
fn 广播形状(名: &str, a: &[usize], b: &[usize]) -> Result<Vec<usize>, JishiError> {
    let n = a.len().max(b.len());
    let mut 出 = vec![0usize; n];
    for i in 0..n {
        let da = if i + a.len() < n { 1 } else { a[i + a.len() - n] };
        let db = if i + b.len() < n { 1 } else { b[i + b.len() - n] };
        出[i] = if da == db {
            da
        } else if da == 1 {
            db
        } else if db == 1 {
            da
        } else {
            return Err(err(
                "值错误",
                format!(
                    "「{名}」的两个张量形状对不上：{} 与 {}（从右往左比，每一维要么相等、要么其中一个是 1）",
                    形状文本(a), 形状文本(b)
                ),
            ));
        };
    }
    Ok(出)
}

/// 把 `s` 对到出形状 `出` 上：每一维在出形状里的**步长**（被广播的维给 0）。
fn 广播步长(s: &[usize], 出: &[usize]) -> Vec<usize> {
    let n = 出.len();
    let m = s.len();
    let mut st = vec![0usize; n];
    let mut stride = 1usize;
    for k in (0..m).rev() {
        st[n - m + k] = if s[k] == 1 { 0 } else { stride };
        stride *= s[k];
    }
    st
}

/// 逐元素（广播）：两侧形状可以不同，按 `广播形状` 展开。
///
/// "里程表"式进位：每步 O(1) 摊还，内层不分配。
fn 逐元素(
    a: &[f64],
    sa: &[usize],
    b: &[f64],
    sb: &[usize],
    出形状: &[usize],
    f: impl Fn(f64, f64, usize) -> Result<f64, JishiError>,
) -> Result<Vec<f64>, JishiError> {
    let 总: usize = 出形状.iter().product();
    let n = 出形状.len();
    let sta = 广播步长(sa, 出形状);
    let stb = 广播步长(sb, 出形状);
    let mut 出 = vec![0.0f64; 总];
    let mut 多 = vec![0usize; n];
    let mut ia = 0usize;
    let mut ib = 0usize;
    for 平 in 0..总 {
        出[平] = f(a[ia], b[ib], 平)?;
        let mut k = n;
        while k > 0 {
            k -= 1;
            多[k] += 1;
            ia += sta[k];
            ib += stb[k];
            if 多[k] < 出形状[k] {
                break;
            }
            多[k] = 0;
            ia -= sta[k] * 出形状[k];
            ib -= stb[k] * 出形状[k];
        }
    }
    Ok(出)
}

// ---------------------------------------------------------------------------
// 模块
// ---------------------------------------------------------------------------

pub(crate) fn module() -> HashMap<String, Val> {
    table! { "张量";
        "新建" => |args: &[Val], _h: &mut dyn BuiltinHost| -> R {
            need_range("新建", args, 1, 2)?;
            let 形状 = 取形状("新建", &args[0])?;
            let 初值 = match args.get(1) {
                None | Some(Val::None_) => 0.0,
                Some(v) => as_num(v).map_err(|_| {
                    err("类型错误", format!("「新建」的「初值」要一个数字，但收到「{}」", display(v)))
                })?,
            };
            let 总: usize = 形状.iter().product();
            Ok(句柄(张量 { 形状, 数据: vec![初值; 总] }))
        },
        "从列表" => |args: &[Val], _h: &mut dyn BuiltinHost| -> R {
            need_range("从列表", args, 1, 1)?;
            let (形状, 数据) = 扁平化(&args[0])?;
            Ok(句柄(张量 { 形状, 数据 }))
        },
        "到列表" => |args: &[Val], _h: &mut dyn BuiltinHost| -> R {
            need_range("到列表", args, 1, 1)?;
            let o = 取张("到列表", args, 0)?;
            let t = 借(&o);
            Ok(嵌套列表(&t.形状, &t.数据, 0))
        },
        "形状" => |args: &[Val], _h: &mut dyn BuiltinHost| -> R {
            need_range("形状", args, 1, 1)?;
            let o = 取张("形状", args, 0)?;
            let t = 借(&o);
            Ok(crate::list_new(
                t.形状.iter().map(|d| Val::Int(JInt::new(*d as i128))).collect(),
            ))
        },
        "元素数" => |args: &[Val], _h: &mut dyn BuiltinHost| -> R {
            need_range("元素数", args, 1, 1)?;
            let o = 取张("元素数", args, 0)?;
            let t = 借(&o);
            Ok(Val::Int(JInt::new(t.数据.len() as i128)))
        },
        "复制" => |args: &[Val], _h: &mut dyn BuiltinHost| -> R {
            need_range("复制", args, 1, 1)?;
            let o = 取张("复制", args, 0)?;
            let t = 借(&o);
            Ok(句柄(张量 { 形状: t.形状.clone(), 数据: t.数据.clone() }))
        },
        "取" => |args: &[Val], _h: &mut dyn BuiltinHost| -> R {
            need_range("取", args, 2, 2)?;
            let o = 取张("取", args, 0)?;
            let 下标 = 取下标("取", &args[1])?;
            let t = 借(&o);
            let 平 = 算平下标("取", &t.形状, &下标)?;
            Ok(Val::Float(t.数据[平]))
        },
        "置" => |args: &[Val], _h: &mut dyn BuiltinHost| -> R {
            need_range("置", args, 3, 3)?;
            let o = 取张("置", args, 0)?;
            let 下标 = 取下标("置", &args[1])?;
            let 值 = 要数("置", &args[2])?;
            let mut t = 借可变(&o);
            let 平 = 算平下标("置", &t.形状, &下标)?;
            t.数据[平] = 值;
            Ok(Val::None_)
        },
        "加" => |args: &[Val], _h: &mut dyn BuiltinHost| -> R { 二元("加", args, |a, b, _| Ok(a + b)) },
        "减" => |args: &[Val], _h: &mut dyn BuiltinHost| -> R { 二元("减", args, |a, b, _| Ok(a - b)) },
        "乘" => |args: &[Val], _h: &mut dyn BuiltinHost| -> R { 二元("乘", args, |a, b, _| Ok(a * b)) },
        "除" => |args: &[Val], _h: &mut dyn BuiltinHost| -> R {
            二元("除", args, |a, b, 平| {
                if b == 0.0 {
                    Err(err(
                        "值错误",
                        format!("「除」的第 {} 个元素要除以 0 —— 不能除以零", 平 + 1),
                    ))
                } else {
                    Ok(a / b)
                }
            })
        },
        "开方" => |args: &[Val], _h: &mut dyn BuiltinHost| -> R {
            need_range("开方", args, 1, 1)?;
            let o = 取张("开方", args, 0)?;
            let t = 借(&o);
            let mut 出 = Vec::with_capacity(t.数据.len());
            for (i, &x) in t.数据.iter().enumerate() {
                if x < 0.0 {
                    return Err(err(
                        "值错误",
                        format!("「开方」的第 {} 个元素是负数 —— 负数不能开平方", i + 1),
                    ));
                }
                出.push(x.sqrt());
            }
            Ok(句柄(张量 { 形状: t.形状.clone(), 数据: 出 }))
        },
        "加自" => |args: &[Val], _h: &mut dyn BuiltinHost| -> R { 就地("加自", args, |a, b| Ok(a + b)) },
        "减自" => |args: &[Val], _h: &mut dyn BuiltinHost| -> R { 就地("减自", args, |a, b| Ok(a - b)) },
        "矩阵乘" => |args: &[Val], _h: &mut dyn BuiltinHost| -> R {
            need_range("矩阵乘", args, 2, 2)?;
            let oa = 取张("矩阵乘", args, 0)?;
            let ob = 取张("矩阵乘", args, 1)?;
            let a = 借(&oa);
            let b = 借(&ob);
            矩阵乘(&a, &b)
        },
        "归约" => |args: &[Val], _h: &mut dyn BuiltinHost| -> R {
            need_range("归约", args, 2, 3)?;
            let o = 取张("归约", args, 0)?;
            let t = 借(&o);
            归约(&t, &args[1], args.get(2))
        },
        "激活" => |args: &[Val], _h: &mut dyn BuiltinHost| -> R {
            need_range("激活", args, 2, 3)?;
            let o = 取张("激活", args, 0)?;
            let t = 借(&o);
            激活(&t, &args[1], args.get(2))
        },
        "随机" => |args: &[Val], _h: &mut dyn BuiltinHost| -> R {
            need_range("随机", args, 1, 2)?;
            let 形状 = 取形状("随机", &args[0])?;
            let 选 = 取随机选项(args.get(1))?;
            Ok(句柄(随机张量(&形状, &选)))
        },
        "洗牌" => |args: &[Val], _h: &mut dyn BuiltinHost| -> R {
            need_range("洗牌", args, 1, 2)?;
            let o = 取张("洗牌", args, 0)?;
            let t = 借(&o);
            let 种子 = match args.get(1) {
                None | Some(Val::None_) => 0i128,
                Some(v) => 要整数("洗牌", v, "种子")?,
            };
            Ok(句柄(洗牌(&t, 种子)))
        },
        "切片" => |args: &[Val], _h: &mut dyn BuiltinHost| -> R {
            need_range("切片", args, 2, 4)?;
            let o = 取张("切片", args, 0)?;
            let t = 借(&o);
            let 轴 = 要整数("切片", &args[1], "轴")?;
            let 起 = match args.get(2) {
                None | Some(Val::None_) => None,
                Some(v) => Some(要整数("切片", v, "起")?),
            };
            let 止 = match args.get(3) {
                None | Some(Val::None_) => None,
                Some(v) => Some(要整数("切片", v, "止")?),
            };
            切片(&t, 轴, 起, 止)
        },
    }
}

// ---------------------------------------------------------------------------
// 从列表 / 到列表
// ---------------------------------------------------------------------------

/// 嵌套列表 → (形状, 行优先数据)。各层长度必须一致。
fn 扁平化(v: &Val) -> Result<(Vec<usize>, Vec<f64>), JishiError> {
    fn 走(v: &Val, 形状: &mut Vec<usize>, 数据: &mut Vec<f64>, 层: usize) -> Result<(), JishiError> {
        if let Val::List(l) = v {
            let 项 = l.borrow();
            if 层 == 形状.len() {
                形状.push(项.len());
            } else if 形状[层] != 项.len() {
                return Err(err(
                    "值错误",
                    format!(
                        "「从列表」的嵌套列表每层长度要一致：第 {层} 层有 {} 个，前面是 {} 个",
                        项.len(), 形状[层]
                    ),
                ));
            }
            for x in 项.iter() {
                走(x, 形状, 数据, 层 + 1)?;
            }
            Ok(())
        } else if 层 != 形状.len() {
            Err(err(
                "值错误",
                "「从列表」的嵌套列表深度要一致（不能一层是数、一层还是列表）",
            ))
        } else {
            match v {
                Val::Int(n) => 数据.push(n.get() as f64),
                Val::Float(f) => 数据.push(*f),
                Val::Bool(b) => 数据.push(if *b { 1.0 } else { 0.0 }),
                other => {
                    return Err(err(
                        "类型错误",
                        format!("「从列表」里有元素不是数字：「{}」（{}）", display(other), type_label(other)),
                    ))
                }
            }
            Ok(())
        }
    }
    let mut 形状 = Vec::new();
    let mut 数据 = Vec::new();
    走(v, &mut 形状, &mut 数据, 0)?;
    if 形状.is_empty() {
        return Err(err("值错误", "「从列表」要一个（可以嵌套的）数字列表"));
    }
    Ok((形状, 数据))
}

/// 行优先数据 → 嵌套列表（全是小数）。
fn 嵌套列表(形状: &[usize], 数据: &[f64], 层: usize) -> Val {
    let n = 形状[层];
    let 块: usize = 形状[层 + 1..].iter().product();
    let mut 项 = Vec::with_capacity(n);
    for i in 0..n {
        if 层 + 1 == 形状.len() {
            项.push(Val::Float(数据[i]));
        } else {
            项.push(嵌套列表(形状, &数据[i * 块..(i + 1) * 块], 层 + 1));
        }
    }
    crate::list_new(项)
}

// ---------------------------------------------------------------------------
// 下标
// ---------------------------------------------------------------------------

fn 取下标(名: &str, v: &Val) -> Result<Vec<i128>, JishiError> {
    let 们 = to_vec(v).map_err(|_| {
        err(
            "类型错误",
            format!("「{名}」的「下标」要一个整数列表（几维就写几个），但收到「{}」", display(v)),
        )
    })?;
    let mut 出 = Vec::with_capacity(们.len());
    for x in 们.iter() {
        match x {
            Val::Int(n) => 出.push(n.get()),
            other => {
                return Err(err(
                    "类型错误",
                    format!("「{名}」的「下标」里有个不是整数：「{}」", display(other)),
                ))
            }
        }
    }
    Ok(出)
}

fn 算平下标(名: &str, 形状: &[usize], 下标: &[i128]) -> Result<usize, JishiError> {
    if 下标.len() != 形状.len() {
        return Err(err(
            "值错误",
            format!(
                "「{名}」要 {} 个下标（这是 {} 维的），给了 {} 个",
                形状.len(), 形状文本(形状), 下标.len()
            ),
        ));
    }
    let mut 平 = 0usize;
    for (i, (&d, &k)) in 形状.iter().zip(下标.iter()).enumerate() {
        let k = if k < 0 { k + d as i128 } else { k };
        if k < 0 || k >= d as i128 {
            return Err(err(
                "值错误",
                format!("「{名}」的下标越界：第 {} 维是 {d}，给了 {}", i + 1, 下标[i]),
            ));
        }
        平 = 平 * d + k as usize;
    }
    Ok(平)
}

// ---------------------------------------------------------------------------
// 逐元素（广播）/ 就地
// ---------------------------------------------------------------------------

fn 二元(
    名: &'static str,
    args: &[Val],
    f: impl Fn(f64, f64, usize) -> Result<f64, JishiError>,
) -> R {
    need_range(名, args, 2, 2)?;
    match (&args[0], &args[1]) {
        (Val::Native(_), Val::Native(_)) => {
            let oa = 取张(名, args, 0)?;
            let ob = 取张(名, args, 1)?;
            let ta = 借(&oa);
            let tb = 借(&ob);
            let 出形状 = 广播形状(名, &ta.形状, &tb.形状)?;
            let 数据 = 逐元素(&ta.数据, &ta.形状, &tb.数据, &tb.形状, &出形状, f)?;
            Ok(句柄(张量 { 形状: 出形状, 数据 }))
        }
        (Val::Native(_), other) => {
            let oa = 取张(名, args, 0)?;
            let ta = 借(&oa);
            let k = 要数(名, other)?;
            let 数据 = 逐元素(&ta.数据, &ta.形状, &[k], &[1], &ta.形状, f)?;
            Ok(句柄(张量 { 形状: ta.形状.clone(), 数据 }))
        }
        (other, Val::Native(_)) => {
            let ob = 取张(名, args, 1)?;
            let tb = 借(&ob);
            let k = 要数(名, other)?;
            let 数据 = 逐元素(&[k], &[1], &tb.数据, &tb.形状, &tb.形状, f)?;
            Ok(句柄(张量 { 形状: tb.形状.clone(), 数据 }))
        }
        (x, y) => Err(err(
            "类型错误",
            format!(
                "「{名}」至少要有一边是张量，但收到「{}」和「{}」",
                display(x), display(y)
            ),
        )),
    }
}

/// 就地循环（`加自` / `减自` 共用）：`t` 已经借成可变了。
fn 就地循环(
    t: &mut 张量,
    b: &[f64],
    sb: &[usize],
    f: impl Fn(f64, f64) -> Result<f64, JishiError>,
) -> Result<(), JishiError> {
    let sa = t.形状.clone();
    let n = sa.len();
    let stb = 广播步长(sb, &sa);
    let 总 = t.数据.len();
    let mut 多 = vec![0usize; n];
    let mut ib = 0usize;
    for 平 in 0..总 {
        t.数据[平] = f(t.数据[平], b[ib])?;
        let mut k = n;
        while k > 0 {
            k -= 1;
            多[k] += 1;
            ib += stb[k];
            if 多[k] < sa[k] {
                break;
            }
            多[k] = 0;
            ib -= stb[k] * sa[k];
        }
    }
    Ok(())
}

/// 就地：`加自` / `减自`（训练里更新权重就靠它 —— 不复制）。
fn 就地(
    名: &'static str,
    args: &[Val],
    f: impl Fn(f64, f64) -> Result<f64, JishiError> + Copy,
) -> R {
    need_range(名, args, 2, 2)?;
    let o = 取张(名, args, 0)?;
    // 🔴 `加自(甲, 甲)` 合法（自己加自己），但**同一个对象不能又借又借可变**
    //    （RefCell 会 panic）。所以先探同对象：是就先拷一份再改。
    let 同对象 = matches!(&args[1], Val::Native(ob) if Rc::ptr_eq(ob, &o));
    if 同对象 {
        let (b, sb) = {
            let t = 借(&o);
            (t.数据.clone(), t.形状.clone())
        };
        let mut t = 借可变(&o);
        if b.len() != t.数据.len() {
            return Err(err(
                "值错误",
                format!("「{名}」就地改的形状不能变：自己是 {}，右边是 {}", 形状文本(&t.形状), 形状文本(&sb)),
            ));
        }
        return 就地循环(&mut t, &b, &sb, f).map(|_| Val::None_);
    }
    // 不同对象：右边借不可变、左边借可变，两个 RefCell 互不相干
    match &args[1] {
        Val::Native(ob) => {
            let tb = 借(ob);
            let mut t = 借可变(&o);
            let 出形状 = 广播形状(名, &t.形状, &tb.形状)?;
            if 出形状 != t.形状 {
                return Err(err(
                    "值错误",
                    format!(
                        "「{名}」就地改的形状不能变：自己是 {}，右边是 {}",
                        形状文本(&t.形状), 形状文本(&tb.形状)
                    ),
                ));
            }
            就地循环(&mut t, &tb.数据, &tb.形状, f).map(|_| Val::None_)
        }
        other => {
            let k = 要数(名, other)?;
            let mut t = 借可变(&o);
            就地循环(&mut t, &[k], &[1], f).map(|_| Val::None_)
        }
    }
}

// ---------------------------------------------------------------------------
// 矩阵乘（原生核 —— 这一条就是 248 MFLOP/s 的来源）
// ---------------------------------------------------------------------------

fn 矩阵乘(a: &张量, b: &张量) -> R {
    if a.形状.len() != 2 || b.形状.len() != 2 {
        return Err(err(
            "值错误",
            format!(
                "「矩阵乘」要两个二维张量：甲是 {}（{} 维），乙是 {}（{} 维）",
                形状文本(&a.形状), a.形状.len(), 形状文本(&b.形状), b.形状.len()
            ),
        ));
    }
    let (m, k1) = (a.形状[0], a.形状[1]);
    let (k2, n) = (b.形状[0], b.形状[1]);
    if k1 != k2 {
        return Err(err(
            "值错误",
            format!(
                "「矩阵乘」的中间维对不上：甲是 {}，乙是 {}（甲的列数要等于乙的行数）",
                形状文本(&a.形状), 形状文本(&b.形状)
            ),
        ));
    }
    let mut c = vec![0.0f64; m * n];
    // i-k-j：内层顺着 B 的行扫，缓存友好；两侧同一顺序 ⇒ 结果逐位相同
    for i in 0..m {
        let 基 = i * k1;
        let 出基 = i * n;
        for p in 0..k1 {
            let x = a.数据[基 + p];
            let 行 = p * n;
            for j in 0..n {
                c[出基 + j] += x * b.数据[行 + j];
            }
        }
    }
    Ok(句柄(张量 { 形状: vec![m, n], 数据: c }))
}

// ---------------------------------------------------------------------------
// 归约 / 激活
// ---------------------------------------------------------------------------

/// 沿某一维切出 (外层数, 该维长度, 内层数)。
fn 沿轴(名: &str, 形状: &[usize], 轴: i128) -> Result<(usize, usize, usize, usize), JishiError> {
    let n = 形状.len();
    let 原 = 轴;
    let 轴 = if 轴 < 0 { 轴 + n as i128 } else { 轴 };
    if 轴 < 0 || 轴 >= n as i128 {
        return Err(err(
            "值错误",
            format!("「{名}」的「轴」越界：这是 {} 维（{}），给了 {原}", n, 形状文本(形状)),
        ));
    }
    let 轴 = 轴 as usize;
    let 外: usize = 形状[..轴].iter().product();
    let 内: usize = 形状[轴 + 1..].iter().product();
    Ok((外, 形状[轴], 内, 轴))
}

fn 整套(值们: &[f64], 方式: &str) -> f64 {
    match 方式 {
        "和" => 值们.iter().sum::<f64>(),
        "最大" => 值们.iter().cloned().fold(f64::NEG_INFINITY, f64::max),
        "最小" => 值们.iter().cloned().fold(f64::INFINITY, f64::min),
        _ => {
            if 值们.is_empty() {
                0.0
            } else {
                值们.iter().sum::<f64>() / 值们.len() as f64
            }
        }
    }
}

fn 归约(t: &张量, 轴: &Val, 方式: Option<&Val>) -> R {
    let 方式名 = match 方式 {
        None | Some(Val::None_) => "平均".to_string(),
        Some(Val::Str(s)) => {
            let s = s.to_string();
            if !matches!(s.as_str(), "和" | "平均" | "最大" | "最小") {
                return Err(err(
                    "值错误",
                    format!("「归约」的「方式」认不出「{s}」，只有：和 / 平均 / 最大 / 最小"),
                ));
            }
            s
        }
        Some(other) => {
            return Err(err(
                "类型错误",
                format!("「归约」的「方式」要文本，但收到「{}」", display(other)),
            ))
        }
    };
    // 轴 = 空 ⇒ 全部元素 → 一个小数
    if matches!(轴, Val::None_) {
        return Ok(Val::Float(整套(&t.数据, &方式名)));
    }
    let 轴号 = 要整数("归约", 轴, "轴")?;
    let (外, 轴长, 内, 轴) = 沿轴("归约", &t.形状, 轴号)?;
    let mut 出形状 = t.形状.clone();
    出形状.remove(轴);
    let mut 出 = vec![0.0f64; 外 * 内];
    let mut 缓冲 = Vec::with_capacity(轴长);
    for o in 0..外 {
        for i in 0..内 {
            缓冲.clear();
            for a in 0..轴长 {
                缓冲.push(t.数据[(o * 轴长 + a) * 内 + i]);
            }
            出[o * 内 + i] = 整套(&缓冲, &方式名);
        }
    }
    Ok(句柄(张量 { 形状: 出形状, 数据: 出 }))
}

fn 激活(t: &张量, 名: &Val, 轴: Option<&Val>) -> R {
    let 名 = match 名 {
        Val::Str(s) => s.to_string(),
        other => {
            return Err(err(
                "类型错误",
                format!(
                    "「激活」的「名」要文本（relu / sigmoid / tanh / softmax），但收到「{}」",
                    display(other)
                ),
            ))
        }
    };
    match 名.as_str() {
        "relu" | "sigmoid" | "tanh" => {
            let mut 出 = Vec::with_capacity(t.数据.len());
            for &x in &t.数据 {
                出.push(match 名.as_str() {
                    // `x > 0` 才算（-0.0 也给 0.0，两宿主同一条）
                    "relu" => {
                        if x > 0.0 {
                            x
                        } else {
                            0.0
                        }
                    }
                    "sigmoid" => 1.0 / (1.0 + (-x).exp()),
                    _ => x.tanh(),
                });
            }
            Ok(句柄(张量 { 形状: t.形状.clone(), 数据: 出 }))
        }
        "softmax" => {
            let 轴号 = match 轴 {
                None | Some(Val::None_) => -1,
                Some(v) => 要整数("激活", v, "轴")?,
            };
            let (外, 轴长, 内, _) = 沿轴("激活", &t.形状, 轴号)?;
            let mut 出 = vec![0.0f64; t.数据.len()];
            for o in 0..外 {
                for i in 0..内 {
                    // 减最大值再 exp（数值稳定；两宿主同一条）
                    let mut 最大 = f64::NEG_INFINITY;
                    for a in 0..轴长 {
                        最大 = 最大.max(t.数据[(o * 轴长 + a) * 内 + i]);
                    }
                    let mut 和 = 0.0f64;
                    for a in 0..轴长 {
                        let e = (t.数据[(o * 轴长 + a) * 内 + i] - 最大).exp();
                        出[(o * 轴长 + a) * 内 + i] = e;
                        和 += e;
                    }
                    for a in 0..轴长 {
                        出[(o * 轴长 + a) * 内 + i] /= 和;
                    }
                }
            }
            Ok(句柄(张量 { 形状: t.形状.clone(), 数据: 出 }))
        }
        other => Err(err(
            "值错误",
            format!("「激活」认不出「{other}」，只有：relu / sigmoid / tanh / softmax"),
        )),
    }
}

// ---------------------------------------------------------------------------
// 自带 PRNG（xorshift64*）—— 两宿主同一序列
// ---------------------------------------------------------------------------

struct 随机源 {
    状态: u64,
}

impl 随机源 {
    fn 新(种子: i128) -> 随机源 {
        let mut s = 种子 as u64;
        if s == 0 {
            // 0 是 xorshift 的死点（永远 0）—— 换个固定常数
            s = 0x9E37_79B9_7F4A_7C15;
        }
        随机源 { 状态: s }
    }

    fn 下一(&mut self) -> u64 {
        let mut x = self.状态;
        x ^= x >> 12;
        x ^= x << 25;
        x ^= x >> 27;
        self.状态 = x;
        x.wrapping_mul(0x2545_F491_4F6C_DD1D)
    }

    /// `[0, 1)`：取高 53 位（`2^53` 能精确表示，所以结果**逐位可复现**）
    fn 均匀(&mut self) -> f64 {
        (self.下一() >> 11) as f64 * (1.0 / 9_007_199_254_740_992.0)
    }

    /// 标准正态：Marsaglia 极坐标法（只用 `ln` 与 `sqrt`，两者都是 libm）
    fn 正态(&mut self) -> f64 {
        loop {
            let u = 2.0 * self.均匀() - 1.0;
            let v = 2.0 * self.均匀() - 1.0;
            let s = u * u + v * v;
            if s >= 1.0 || s == 0.0 {
                continue;
            }
            return u * (-2.0 * s.ln() / s).sqrt();
        }
    }
}

struct 随机选项 {
    正态: bool,
    种子: i128,
    均值: f64,
    标准差: f64,
}

fn 取随机选项(v: Option<&Val>) -> Result<随机选项, JishiError> {
    let mut 出 = 随机选项 { 正态: false, 种子: 0, 均值: 0.0, 标准差: 1.0 };
    let d = match v {
        None | Some(Val::None_) => return Ok(出),
        Some(Val::Dict(d)) => d,
        Some(other) => {
            return Err(err(
                "类型错误",
                format!(
                    "「随机」的「选项」要字典（如 {{\"分布\": \"正态\", \"种子\": 42}}），但收到「{}」",
                    display(other)
                ),
            ))
        }
    };
    let 对: Vec<(Val, Val)> = d.borrow().iter().cloned().collect();
    for (k, x) in 对 {
        let 键 = match &k {
            Val::Str(s) => s.to_string(),
            other => display(other),
        };
        match 键.as_str() {
            "分布" => {
                let s = match &x {
                    Val::Str(s) => s.to_string(),
                    other => display(other),
                };
                if s == "正态" {
                    出.正态 = true;
                } else if s == "均匀" {
                    出.正态 = false;
                } else {
                    return Err(err(
                        "值错误",
                        format!("「随机」的「分布」认不出「{s}」，只有：均匀 / 正态"),
                    ));
                }
            }
            "种子" => 出.种子 = 要整数("随机", &x, "种子")?,
            "均值" => {
                if !出.正态 {
                    return Err(err(
                        "值错误",
                        "「随机」的「均值」只对「分布」=「正态」有用（现在是「均匀」）",
                    ));
                }
                出.均值 = 要数("随机", &x)?;
            }
            "标准差" => {
                if !出.正态 {
                    return Err(err(
                        "值错误",
                        "「随机」的「标准差」只对「分布」=「正态」有用（现在是「均匀」）",
                    ));
                }
                出.标准差 = 要数("随机", &x)?;
            }
            other => {
                return Err(err(
                    "值错误",
                    format!(
                        "「随机」的「选项」里有不认识的键「{other}」（只有：分布 / 种子 / 均值 / 标准差）"
                    ),
                ))
            }
        }
    }
    Ok(出)
}

fn 随机张量(形状: &[usize], 选: &随机选项) -> 张量 {
    let 总: usize = 形状.iter().product();
    let mut r = 随机源::新(选.种子);
    let mut 数据 = Vec::with_capacity(总);
    if 选.正态 {
        for _ in 0..总 {
            数据.push(选.均值 + 选.标准差 * r.正态());
        }
    } else {
        for _ in 0..总 {
            数据.push(r.均匀());
        }
    }
    张量 { 形状: 形状.to_vec(), 数据 }
}

// ---------------------------------------------------------------------------
// 洗牌 / 切片
// ---------------------------------------------------------------------------

/// 沿第 0 维打乱（Fisher-Yates），**返回新张量**（原张量不动）。
fn 洗牌(t: &张量, 种子: i128) -> 张量 {
    let 行数 = t.形状[0];
    let 行宽 = t.数据.len() / 行数.max(1);
    let mut 数据 = t.数据.clone();
    let mut r = 随机源::新(种子);
    let mut i = 行数;
    while i > 1 {
        i -= 1;
        // `% (i+1)` 有模偏但**完全可复现** —— 这一站要的是「同种子同结果」
        let j = (r.下一() % (i as u64 + 1)) as usize;
        if i != j {
            let (a, b) = (i * 行宽, j * 行宽);
            for k in 0..行宽 {
                数据.swap(a + k, b + k);
            }
        }
    }
    张量 { 形状: t.形状.clone(), 数据 }
}

/// 沿某一维切一段（`起`/`止` 可为空、可为负，越界夹到边界）。
fn 切片(t: &张量, 轴: i128, 起: Option<i128>, 止: Option<i128>) -> R {
    let (外, 原长, 内, 轴) = 沿轴("切片", &t.形状, 轴)?;
    let 长 = 原长 as i128;
    let 夹 = |v: i128| -> usize {
        let v = if v < 0 { v + 长 } else { v };
        v.clamp(0, 长) as usize
    };
    let 起 = match 起 {
        None => 0usize,
        Some(v) => 夹(v),
    };
    let 止 = match 止 {
        None => 原长,
        Some(v) => 夹(v),
    };
    let 取长 = if 止 > 起 { 止 - 起 } else { 0 };
    let mut 出形状 = t.形状.clone();
    出形状[轴] = 取长;
    let mut 出 = Vec::with_capacity(外 * 取长 * 内);
    for o in 0..外 {
        for a in 0..取长 {
            let 起头 = (o * 原长 + 起 + a) * 内;
            出.extend_from_slice(&t.数据[起头..起头 + 内]);
        }
    }
    Ok(句柄(张量 { 形状: 出形状, 数据: 出 }))
}
