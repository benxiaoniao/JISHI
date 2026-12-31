//! 类型反馈与内联缓存档案（M352，`.jip`，`docs/执行架构.md` §4）。
//!
//! 目标：在不改变任何语义的前提下，把解释器/未来 JIT 在热点上「看到过什么」记下来：
//! 每个指令点的操作数/结果标签、每个调用点的目标集合（单态/多态/超多态）、
//! 属性访问的接收者与形状、容器元素类型、分支/回边热度、去优化触发次数。
//! 计数饱和 `u32::MAX`、每项有界（8 标签/8 目标/8 形状 + 「其他」/超多态标志），
//! 每函数 ≤4096 条目、单模块 ≤16 MB（超出截断并置 `truncated`）。
//!
//! 默认**不采集、不落盘**：只有 `JISHI_FEEDBACK_OUT=<文件.jip>` 或 `JISHI_FEEDBACK=1`
//! 才在内存里采集；正常退出时 `JISHI_FEEDBACK_OUT` 才写文件。`JISHI_FEEDBACK=0`
//! 强制关闭采集（优先于 OUT）。`JISHI_FEEDBACK_IN=<文件.jip>` 只做装载校验：
//! 不匹配/损坏时 stderr 一行中文提示后按无档案处理，绝不改变程序输出/退出码。
//!
//! `JISHI_PROFILE_OUT`（M349，`--features vmprofile`）是**另一回事**：指令/分配剖面，
//! 与这里的 `.jip` 无关。

use std::collections::{BTreeMap, HashMap};

use crate::jsonw::{dump_indent, Jv};

pub const 格式名: &str = "jishi-profile";
pub const 版本: i64 = 1;
pub const 运行时ABI: i64 = 1;
/// 单模块档案字节上限（§4.1）。
pub const 档案上限字节: usize = 16 * 1024 * 1024;
/// 每个函数最多条目数（§4.1）。
pub const 每函数站点上限: usize = 4096;
pub const 标签上限: usize = 8;
pub const 目标上限: usize = 8;
pub const 形状上限: usize = 8;

const 种_类型: u8 = 0;
const 种_调用: u8 = 1;
const 种_属性: u8 = 2;
const 种_元素: u8 = 3;
const 种_分支: u8 = 4;
const 种_回边: u8 = 5;

fn 类别名(种: u8) -> &'static str {
    match 种 {
        种_类型 => "type",
        种_调用 => "call",
        种_属性 => "attr",
        种_元素 => "element",
        种_分支 => "branch",
        种_回边 => "backedge",
        _ => "type",
    }
}

fn 类别码(名: &str) -> Option<u8> {
    match 名 {
        "type" => Some(种_类型),
        "call" => Some(种_调用),
        "attr" => Some(种_属性),
        "element" => Some(种_元素),
        "branch" => Some(种_分支),
        "backedge" => Some(种_回边),
        _ => None,
    }
}

fn 加计(x: &mut u32) {
    *x = x.saturating_add(1);
}

// ---------------------------------------------------------------------------
// 运行时标签与目标身份（只读、确定性、无地址/无分配哈希）
// ---------------------------------------------------------------------------

/// 运行时值的**规范标签**（与 `docs/执行架构.md` §4.1 的标签名一致）。
pub fn 值标签(v: &crate::Val) -> &'static str {
    use crate::Val;
    match v {
        Val::None_ => "空",
        Val::Bool(_) => "布尔",
        Val::Int(_) => "整数",
        Val::Float(_) => "浮点",
        Val::Str(_) => "文本",
        Val::Bytes(_) => "字节",
        Val::Image(_) => "图像",
        Val::Dec(_) => "精确小数",
        Val::Date(_) => "日期",
        Val::Table(_) => "表格",
        Val::Slice(_) => "切片",
        Val::HtmlRaw(_) => "原样片段",
        Val::List(_) | Val::ListIter(_) => "列表",
        Val::Dict(_) | Val::GuardedIter(_) => "字典",
        Val::Set(_) => "集合",
        Val::File(_) => "文件",
        Val::Native(_) => "原生对象",
        Val::Func(_) => "函数",
        Val::WalkFn(_) => "函数",
        Val::Class(_) => "类",
        Val::Instance(_) => "实例",
        Val::Record(_) => "记录",
        Val::RecordClass(_) => "记录类",
        Val::Variant(_) => "枚举值",
        Val::EnumClass(_) => "枚举类",
        Val::VariantCtor(_) => "变体构造器",
        Val::Module(..) => "模块",
        Val::Builtin(_) => "内建函数",
        Val::ExcType(_) => "异常类型",
        Val::Exc(_) => "异常",
        Val::LoopSignal(_) => "循环信号",
        Val::UserMethod { .. } => "方法",
        Val::BoundMethod(_) => "内建方法",
        Val::Cell(_) => "单元",
        Val::Super(_) => "超",
        Val::StrIter(_) => "文本迭代器",
    }
}

/// 调用点的目标身份（字符串必须确定、不含地址/时标/主机名）。
pub fn 调用目标(v: &crate::Val) -> String {
    use crate::Val;
    match v {
        Val::Func(f) => format!("代码#{}", f.code_idx),
        Val::Builtin(b) => format!("内建#{}", b.name),
        Val::Class(c) => format!("类#{}", c.name),
        Val::RecordClass(rc) => format!("记录类#{}", rc.name),
        Val::EnumClass(ec) => format!("枚举类#{}", ec.name),
        Val::VariantCtor(ctor) => format!("变体#{}", crate::variant_label(&ctor.enum_cls, ctor.idx)),
        Val::UserMethod { func, .. } => format!("代码#{}", func.code_idx),
        Val::BoundMethod(bm) => match bm.as_ref() {
            crate::BoundMethod::Builtin { name, .. } => format!("方法#{}", name),
        },
        Val::Native(o) => format!("原生#{}", o.type_name),
        Val::Module(name, _) => format!("模块#{}", name),
        other => format!("其他#{}", 值标签(other)),
    }
}

/// 属性访问的「形状」：实例按类名、记录按记录类名、内建容器/模块按类型名。
/// 只对会被属性缓存/形状优化关心的接收者给出；其余 `None`。
pub fn 形状标签(v: &crate::Val) -> Option<String> {
    use crate::Val;
    match v {
        Val::Instance(inst) => {
            let b = inst.borrow();
            Some(format!("实例:{}", b.class.name))
        }
        Val::Record(r) => Some(format!("记录:{}", r.class.name)),
        Val::RecordClass(rc) => Some(format!("记录类:{}", rc.name)),
        Val::Variant(v) => Some(format!("枚举值:{}", crate::variant_label(&v.enum_cls, v.idx))),
        Val::List(_) => Some("列表".to_string()),
        Val::Dict(_) => Some("字典".to_string()),
        Val::Set(_) => Some("集合".to_string()),
        Val::Str(_) => Some("文本".to_string()),
        Val::Native(o) => Some(o.type_name.to_string()),
        Val::Module(name, _) => Some(format!("模块:{}", name)),
        _ => None,
    }
}

// ---------------------------------------------------------------------------
// 有界计数集 / 站点 / 采集器
// ---------------------------------------------------------------------------

#[derive(Clone, Default)]
struct 计数集 {
    /// 插入序；序列化时按名字排序（保证逐字节确定）。
    项: Vec<(String, u32)>,
}

impl 计数集 {
    /// 加一个标签/目标。`溢出名 = Some("其他")` 时超出上限归入「其他」；
    /// `None` 时超出上限返回 true（调用方置「超多态」）。
    fn 加(&mut self, 名: &str, 上限: usize, 溢出名: Option<&str>) -> bool {
        if let Some(e) = self.项.iter_mut().find(|(k, _)| k == 名) {
            加计(&mut e.1);
            return false;
        }
        if self.项.len() < 上限 {
            self.项.push((名.to_string(), 1));
            return false;
        }
        if let Some(ov) = 溢出名 {
            if let Some(e) = self.项.iter_mut().find(|(k, _)| k == ov) {
                加计(&mut e.1);
                return false;
            }
            if self.项.len() < 上限 + 1 {
                self.项.push((ov.to_string(), 1));
            } else if let Some(e) = self.项.last_mut() {
                加计(&mut e.1);
            }
            false
        } else {
            true
        }
    }

    fn 转表(&self) -> BTreeMap<String, u32> {
        let mut m = BTreeMap::new();
        for (k, v) in &self.项 {
            m.insert(k.clone(), *v);
        }
        m
    }

    fn 排序(&self) -> Vec<(String, u32)> {
        let mut v = self.项.clone();
        v.sort_by(|a, b| a.0.cmp(&b.0));
        v
    }
}

#[derive(Clone, Default)]
struct 站点 {
    types: 计数集,
    calls: 计数集,
    shapes: 计数集,
    mega: bool,
    branch: [u32; 2],
}

/// 反馈采集器。只在需要时创建（默认 `None`）。
pub struct 采集器 {
    sites: HashMap<(u32, u32, u8), 站点>,
    函数条目: HashMap<u32, usize>,
    pub 截断: bool,
    去优化: BTreeMap<u32, u32>,
}

impl Default for 采集器 {
    fn default() -> Self {
        Self::新()
    }
}

impl 采集器 {
    pub fn 新() -> Self {
        采集器 {
            sites: HashMap::new(),
            函数条目: HashMap::new(),
            截断: false,
            去优化: BTreeMap::new(),
        }
    }

    /// 在 (代码号, 源 PC, 类别) 上改一个站点；新站点超过每函数上限时截断。
    fn 改<F: FnOnce(&mut 站点)>(&mut self, code: u32, pc: u32, 种: u8, f: F) {
        let key = (code, pc, 种);
        if let Some(s) = self.sites.get_mut(&key) {
            f(s);
            return;
        }
        let cnt = self.函数条目.entry(code).or_insert(0);
        if *cnt >= 每函数站点上限 {
            self.截断 = true;
            return;
        }
        *cnt += 1;
        let mut s = 站点::default();
        f(&mut s);
        self.sites.insert(key, s);
    }

    pub fn 记操作数类型(&mut self, code: u32, pc: u32, 标签: &str) {
        self.改(code, pc, 种_类型, |s| {
            s.types.加(标签, 标签上限, Some("其他"));
        });
    }

    pub fn 记调用(&mut self, code: u32, pc: u32, 目标: &str) {
        self.改(code, pc, 种_调用, |s| {
            if s.calls.加(目标, 目标上限, None) {
                s.mega = true;
            }
        });
    }

    pub fn 记属性(&mut self, code: u32, pc: u32, 接收者标签: &str, 形状: Option<&str>) {
        self.改(code, pc, 种_属性, |s| {
            s.types.加(接收者标签, 标签上限, Some("其他"));
            if let Some(形) = 形状 {
                s.shapes.加(形, 形状上限, Some("其他"));
            }
        });
    }

    pub fn 记元素(&mut self, code: u32, pc: u32, 标签: &str) {
        self.改(code, pc, 种_元素, |s| {
            s.types.加(标签, 标签上限, Some("其他"));
        });
    }

    pub fn 记分支(&mut self, code: u32, pc: u32, 真: bool) {
        self.改(code, pc, 种_分支, |s| {
            加计(&mut s.branch[if 真 { 0 } else { 1 }]);
        });
    }

    pub fn 记回边(&mut self, code: u32, pc: u32) {
        self.改(code, pc, 种_回边, |s| {
            加计(&mut s.branch[0]);
        });
    }

    /// M352 起预留：去优化计数（M356 的真实去优化路径调用它）。
    pub fn 记去优化(&mut self, 状态id: u32) {
        let e = self.去优化.entry(状态id).or_insert(0);
        加计(e);
    }

    /// 导出成内存档案（站点按 (code, pc, kind码) 升序；计数与对象键有序）。
    pub fn 导出(&self, 字节码摘要: &str, 模块键: &str, 模块摘要: &str) -> 档案 {
        let mut keys: Vec<(u32, u32, u8)> = self.sites.keys().copied().collect();
        keys.sort_unstable();
        let mut 站点们 = Vec::with_capacity(keys.len());
        for k in &keys {
            if let Some(s) = self.sites.get(k) {
                站点们.push(站点项 {
                    代码: k.0,
                    pc: k.1,
                    类别: 类别名(k.2).to_string(),
                    types: s.types.转表(),
                    calls: s.calls.排序(),
                    shapes: s.shapes.转表(),
                    branch: s.branch,
                    mega: s.mega,
                });
            }
        }
        档案 {
            运行时abi: 运行时ABI,
            字节码摘要: 字节码摘要.to_string(),
            模块们: vec![模块项 {
                键: 模块键.to_string(),
                摘要: 模块摘要.to_string(),
                站点数: 站点们.len(),
            }],
            站点们,
            去优化: self.去优化.clone(),
            截断: self.截断,
        }
    }
}

// ---------------------------------------------------------------------------
// 档案内存结构 / 规范化 JSON
// ---------------------------------------------------------------------------

#[derive(Clone, Debug, PartialEq, Eq)]
pub struct 模块项 {
    pub 键: String,
    pub 摘要: String,
    pub 站点数: usize,
}

#[derive(Clone, Debug, PartialEq, Eq)]
pub struct 站点项 {
    pub 代码: u32,
    pub pc: u32,
    pub 类别: String,
    pub types: BTreeMap<String, u32>,
    pub calls: Vec<(String, u32)>,
    pub shapes: BTreeMap<String, u32>,
    pub branch: [u32; 2],
    pub mega: bool,
}

#[derive(Clone, Debug, PartialEq, Eq)]
pub struct 档案 {
    pub 运行时abi: i64,
    pub 字节码摘要: String,
    pub 模块们: Vec<模块项>,
    pub 站点们: Vec<站点项>,
    pub 去优化: BTreeMap<u32, u32>,
    pub 截断: bool,
}

fn 表之(t: &BTreeMap<String, u32>) -> Jv {
    Jv::Obj(t.iter().map(|(k, v)| (k.clone(), Jv::Int(*v as i64))).collect())
}

fn 档案之(档: &档案) -> Jv {
    let modules = 档
        .模块们
        .iter()
        .map(|m| {
            Jv::Obj(vec![
                ("key".to_string(), Jv::Str(m.键.clone())),
                ("sha256".to_string(), Jv::Str(m.摘要.clone())),
                ("site_count".to_string(), Jv::Int(m.站点数 as i64)),
            ])
        })
        .collect();
    let sites = 档
        .站点们
        .iter()
        .map(|s| {
            let calls = s
                .calls
                .iter()
                .map(|(t, c)| {
                    Jv::Obj(vec![
                        ("target".to_string(), Jv::Str(t.clone())),
                        ("count".to_string(), Jv::Int(*c as i64)),
                    ])
                })
                .collect();
            Jv::Obj(vec![
                ("code".to_string(), Jv::Int(s.代码 as i64)),
                ("pc".to_string(), Jv::Int(s.pc as i64)),
                ("kind".to_string(), Jv::Str(s.类别.clone())),
                ("types".to_string(), 表之(&s.types)),
                ("calls".to_string(), Jv::Arr(calls)),
                ("shapes".to_string(), 表之(&s.shapes)),
                (
                    "branch".to_string(),
                    Jv::Arr(vec![
                        Jv::Int(s.branch[0] as i64),
                        Jv::Int(s.branch[1] as i64),
                    ]),
                ),
                ("mega".to_string(), Jv::Bool(s.mega)),
            ])
        })
        .collect();
    let deopt = Jv::Obj(
        档.去优化
            .iter()
            .map(|(k, v)| (k.to_string(), Jv::Int(*v as i64)))
            .collect(),
    );
    Jv::Obj(vec![
        ("format".to_string(), Jv::Str(格式名.to_string())),
        ("version".to_string(), Jv::Int(版本)),
        ("engine_abi".to_string(), Jv::Int(档.运行时abi)),
        ("bytecode_sha256".to_string(), Jv::Str(档.字节码摘要.clone())),
        ("modules".to_string(), Jv::Arr(modules)),
        ("sites".to_string(), Jv::Arr(sites)),
        ("deopt".to_string(), deopt),
        ("meta".to_string(), Jv::Obj(vec![
            ("collector".to_string(), Jv::Int(1)),
            ("truncated".to_string(), Jv::Bool(档.截断)),
        ])),
    ])
}

pub fn 档案文本(档: &档案) -> String {
    let mut out = String::new();
    dump_indent(&档案之(档), 0, &mut out);
    out.push('\n');
    out
}

/// 导出规范 JSON 文本，保证不超过 `上限字节`（超出时按前缀截断站点并置 `truncated`）。
pub fn 导出文本(本: &采集器, 字节码摘要: &str, 模块键: &str, 模块摘要: &str, 上限字节: usize) -> (String, bool) {
    let 档 = 本.导出(字节码摘要, 模块键, 模块摘要);
    let 文 = 档案文本(&档);
    if 文.len() <= 上限字节 {
        return (文, 档.截断);
    }
    let 全站 = 档.站点们.clone();
    let mut lo = 0usize;
    let mut hi = 全站.len();
    let mut 最优: Option<String> = None;
    while lo <= hi {
        let mid = lo + (hi - lo) / 2;
        let mut 试 = 档.clone();
        试.站点们 = 全站[..mid].to_vec();
        试.截断 = true;
        for m in 试.模块们.iter_mut() {
            m.站点数 = mid;
        }
        let s = 档案文本(&试);
        if s.len() <= 上限字节 {
            最优 = Some(s);
            lo = mid + 1;
        } else if mid == 0 {
            break;
        } else {
            hi = mid - 1;
        }
    }
    let s = 最优.unwrap_or_else(|| {
        let mut 试 = 档.clone();
        试.站点们.clear();
        试.截断 = true;
        for m in 试.模块们.iter_mut() {
            m.站点数 = 0;
        }
        档案文本(&试)
    });
    (s, true)
}

// ---------------------------------------------------------------------------
// 读取 / 兼容 / 损坏规则（§4.3）
// ---------------------------------------------------------------------------

/// 读取档案时的期望绑定键。
#[derive(Clone, Debug)]
pub struct 档案键 {
    pub 字节码摘要: String,
    pub 模块键: String,
    pub 模块摘要: String,
}

fn 是十六进制64(s: &str) -> bool {
    s.len() == 64 && s.bytes().all(|b| b.is_ascii_hexdigit())
}

fn 取u32(v: &crate::json::Json, 字段: &str) -> Result<u32, String> {
    let i = v
        .as_i64()
        .ok_or_else(|| format!("站点表损坏：字段 {字段} 不是整数"))?;
    if !(0..=u32::MAX as i64).contains(&i) {
        return Err(format!("站点表损坏：字段 {字段} 超出 u32 范围"));
    }
    Ok(i as u32)
}

fn 读表(v: &crate::json::Json, 字段: &str) -> Result<BTreeMap<String, u32>, String> {
    let o = v
        .as_obj()
        .ok_or_else(|| format!("站点表损坏：字段 {字段} 不是对象"))?;
    let mut m = BTreeMap::new();
    for (k, val) in o {
        let n = val
            .as_i64()
            .ok_or_else(|| format!("站点表损坏：{字段}.{k} 不是整数"))?;
        if !(0..=u32::MAX as i64).contains(&n) {
            return Err(format!("站点表损坏：{字段}.{k} 超出 u32 范围"));
        }
        m.insert(k.clone(), n as u32);
    }
    Ok(m)
}

/// 解析并校验档案；任何不匹配/损坏都返回中文原因（**绝不 panic**）。
pub fn 读档案(文本: &str, 期望: &档案键) -> Result<档案, String> {
    if 文本.len() > 档案上限字节 {
        return Err("档案过大（超过 16 MB 上限）".to_string());
    }
    let root = crate::json::parse(文本).map_err(|e| format!("不是合法 JSON（{e}）"))?;
    let obj = root.as_obj().ok_or_else(|| "顶层不是对象".to_string())?;
    let format = obj
        .get("format")
        .and_then(|v| v.as_str())
        .ok_or_else(|| "缺少 format 字段".to_string())?;
    if format != 格式名 {
        return Err(format!("格式名不对（应为 {格式名}，实际 {format}）"));
    }
    let version = obj
        .get("version")
        .and_then(|v| v.as_i64())
        .ok_or_else(|| "缺少 version 字段".to_string())?;
    if version != 版本 {
        return Err(format!("版本不支持（需要 {版本}，实际 {version}）"));
    }
    let abi = obj
        .get("engine_abi")
        .and_then(|v| v.as_i64())
        .ok_or_else(|| "缺少 engine_abi 字段".to_string())?;
    if abi != 运行时ABI {
        return Err(format!("运行时 ABI 不匹配（需要 {运行时ABI}，实际 {abi}）"));
    }
    let sha = obj
        .get("bytecode_sha256")
        .and_then(|v| v.as_str())
        .ok_or_else(|| "缺少 bytecode_sha256 字段".to_string())?;
    if !是十六进制64(sha) {
        return Err("哈希字段格式不对（应为 64 位十六进制）".to_string());
    }
    if sha != 期望.字节码摘要 {
        return Err("字节码哈希不匹配".to_string());
    }
    // modules
    let mods_arr = obj
        .get("modules")
        .and_then(|v| v.as_array())
        .ok_or_else(|| "缺少 modules 数组".to_string())?;
    if mods_arr.is_empty() {
        return Err("模块表为空".to_string());
    }
    let mut 模块们 = Vec::with_capacity(mods_arr.len());
    let mut 命中当前 = false;
    for (i, m) in mods_arr.iter().enumerate() {
        let mo = m
            .as_obj()
            .ok_or_else(|| format!("模块表损坏：第 {i} 项不是对象"))?;
        let key = mo
            .get("key")
            .and_then(|v| v.as_str())
            .ok_or_else(|| format!("模块表损坏：第 {i} 项缺 key"))?
            .to_string();
        let msha = mo
            .get("sha256")
            .and_then(|v| v.as_str())
            .ok_or_else(|| format!("模块表损坏：第 {i} 项缺 sha256"))?;
        if !是十六进制64(msha) {
            return Err(format!("模块哈希格式不对（第 {i} 项）"));
        }
        let sc = mo
            .get("site_count")
            .and_then(|v| v.as_i64())
            .ok_or_else(|| format!("模块表损坏：第 {i} 项缺 site_count"))?;
        if sc < 0 {
            return Err("模块表损坏：site_count 超出范围".to_string());
        }
        if key == 期望.模块键 {
            if msha != 期望.模块摘要 {
                return Err(format!("模块哈希不匹配（模块 {key}）"));
            }
            命中当前 = true;
        }
        模块们.push(模块项 { 键: key, 摘要: msha.to_string(), 站点数: sc as usize });
    }
    if !命中当前 {
        return Err("模块哈希不匹配（档案不含当前模块）".to_string());
    }
    // sites
    let sites_arr = obj
        .get("sites")
        .and_then(|v| v.as_array())
        .ok_or_else(|| "缺少 sites 数组".to_string())?;
    let mut 站点们 = Vec::with_capacity(sites_arr.len());
    for (i, s) in sites_arr.iter().enumerate() {
        let so = s
            .as_obj()
            .ok_or_else(|| format!("站点表损坏：第 {i} 项不是对象"))?;
        let code = 取u32(so.get("code").ok_or_else(|| format!("站点表损坏：第 {i} 项缺 code"))?, "code")?;
        let pc = 取u32(so.get("pc").ok_or_else(|| format!("站点表损坏：第 {i} 项缺 pc"))?, "pc")?;
        let kind = so
            .get("kind")
            .and_then(|v| v.as_str())
            .ok_or_else(|| format!("站点表损坏：第 {i} 项缺 kind"))?
            .to_string();
        if 类别码(&kind).is_none() {
            return Err(format!("站点表损坏：第 {i} 项未知类别 {kind}"));
        }
        let types = 读表(so.get("types").ok_or_else(|| format!("站点表损坏：第 {i} 项缺 types"))?, "types")?;
        let shapes = match so.get("shapes") {
            Some(v) => 读表(v, "shapes")?,
            None => BTreeMap::new(),
        };
        let calls_arr = so
            .get("calls")
            .and_then(|v| v.as_array())
            .ok_or_else(|| format!("站点表损坏：第 {i} 项缺 calls"))?;
        let mut calls = Vec::with_capacity(calls_arr.len());
        for (j, c) in calls_arr.iter().enumerate() {
            let co = c
                .as_obj()
                .ok_or_else(|| format!("站点表损坏：第 {i} 项 calls[{j}] 不是对象"))?;
            let target = co
                .get("target")
                .and_then(|v| v.as_str())
                .ok_or_else(|| format!("站点表损坏：第 {i} 项 calls[{j}] 缺 target"))?
                .to_string();
            let count = 取u32(
                co.get("count")
                    .ok_or_else(|| format!("站点表损坏：第 {i} 项 calls[{j}] 缺 count"))?,
                "count",
            )?;
            calls.push((target, count));
        }
        let branch_arr = so
            .get("branch")
            .and_then(|v| v.as_array())
            .ok_or_else(|| format!("站点表损坏：第 {i} 项缺 branch"))?;
        if branch_arr.len() != 2 {
            return Err(format!("站点表损坏：第 {i} 项 branch 长度应为 2"));
        }
        let branch = [取u32(&branch_arr[0], "branch")?, 取u32(&branch_arr[1], "branch")?];
        let mega = so
            .get("mega")
            .and_then(|v| v.as_bool())
            .unwrap_or(false);
        站点们.push(站点项 { 代码: code, pc, 类别: kind, types, calls, shapes, branch, mega });
    }
    // deopt（可选）
    let mut 去优化 = BTreeMap::new();
    if let Some(d) = obj.get("deopt") {
        let dobj = d.as_obj().ok_or_else(|| "去优化表损坏".to_string())?;
        for (k, v) in dobj {
            let id: u32 = k.parse().map_err(|_| format!("去优化表损坏：状态号 {k} 不是整数"))?;
            let n = v
                .as_i64()
                .ok_or_else(|| format!("去优化表损坏：状态 {id} 的计数不是整数"))?;
            if !(0..=u32::MAX as i64).contains(&n) {
                return Err(format!("去优化表损坏：状态 {id} 的计数超出 u32 范围"));
            }
            去优化.insert(id, n as u32);
        }
    }
    // meta
    let mut 截断 = false;
    if let Some(meta) = obj.get("meta") {
        let mo = meta.as_obj().ok_or_else(|| "meta 不是对象".to_string())?;
        if let Some(t) = mo.get("truncated") {
            截断 = t.as_bool().ok_or_else(|| "meta.truncated 不是布尔".to_string())?;
        }
    }
    Ok(档案 {
        运行时abi: abi,
        字节码摘要: sha.to_string(),
        模块们,
        站点们,
        去优化,
        截断,
    })
}

// ---------------------------------------------------------------------------
// 环境开关与 VM 挂钩（收尾/装载）
// ---------------------------------------------------------------------------

fn 环境开(名: &str) -> bool {
    match std::env::var(名) {
        Ok(v) => matches!(v.as_str(), "1" | "真" | "true" | "yes" | "on"),
        Err(_) => false,
    }
}

/// `JISHI_FEEDBACK=0`（关闭一切采集）。
pub fn 采集被关() -> bool {
    std::env::var("JISHI_FEEDBACK").map(|v| v == "0").unwrap_or(false)
}

fn 出口路径() -> Option<std::ffi::OsString> {
    let p = std::env::var_os("JISHI_FEEDBACK_OUT")?;
    if p.is_empty() { None } else { Some(p) }
}

/// 是否要求采集（OUT 指定或 FEEDBACK=1）。默认**关**（按需开启，§4.1）。
pub fn 采集已请求() -> bool {
    if 采集被关() {
        return false;
    }
    出口路径().is_some() || 环境开("JISHI_FEEDBACK")
}

/// 是否要求装载输入档案（`JISHI_FEEDBACK_IN` 非空）。
pub fn 载入已请求() -> bool {
    std::env::var_os("JISHI_FEEDBACK_IN").map(|p| !p.is_empty()).unwrap_or(false)
}

/// 需要知道字节码摘要（采集或载入任一请求时）。
pub fn 需摘要() -> bool {
    采集已请求() || 载入已请求()
}

/// 按环境造采集器；没请求就 `None`（默认路径不分配）。
pub fn 按环境造采集器() -> Option<采集器> {
    if 采集已请求() { Some(采集器::新()) } else { None }
}

/// 模块逻辑键：只取文件名（basename），绝不写绝对路径（§4.2）。
pub fn 模块键(文件名: &str) -> String {
    let s = 文件名.replace('\\', "/");
    let base = s.rsplit('/').next().unwrap_or("");
    if base.is_empty() {
        "<输入>".to_string()
    } else {
        base.to_string()
    }
}

/// 设置 VM 的字节码摘要（`.jip` 键绑定）。
pub fn 设摘要(vm: &mut crate::VM, 摘要: String) {
    vm.bytecode_sha256 = 摘要;
}

/// 运行开始前：若 `JISHI_FEEDBACK_IN` 指定，读取并校验档案；失败只打一行中文提示，
/// 按无档案处理（不改输出、不改退出码）。
pub fn 启动准备(vm: &mut crate::VM) {
    if vm.loaded_feedback.is_some() {
        return;
    }
    let Some(路径) = std::env::var_os("JISHI_FEEDBACK_IN") else { return };
    if 路径.is_empty() {
        return;
    }
    let 结果: Result<档案, String> = (|| {
        let bytes = std::fs::read(&路径).map_err(|e| format!("读不到档案（{e}）"))?;
        if bytes.len() > 档案上限字节 {
            return Err("档案过大（超过 16 MB 上限）".to_string());
        }
        let 文本 = std::str::from_utf8(&bytes).map_err(|_| "档案不是 UTF-8 文本".to_string())?;
        let 摘要 = if vm.bytecode_sha256.is_empty() {
            "0".repeat(64)
        } else {
            vm.bytecode_sha256.clone()
        };
        let 键 = 模块键(&vm.module.filename);
        let 期望 = 档案键 { 字节码摘要: 摘要.clone(), 模块键: 键, 模块摘要: 摘要 };
        读档案(文本, &期望)
    })();
    match 结果 {
        Ok(档) => vm.loaded_feedback = Some(档),
        Err(e) => eprintln!("反馈档案不可用：{e}；按无档案处理"),
    }
}

/// 正常退出收尾：若 `JISHI_FEEDBACK_OUT` 指定且采集开启，写 `.jip`；
/// 写失败只在 stderr 提示，不改退出码。
pub fn 收尾(vm: &mut crate::VM) {
    let Some(fb) = vm.feedback.as_ref() else { return };
    let Some(路径) = 出口路径() else { return };
    let 摘要 = if vm.bytecode_sha256.is_empty() {
        "0".repeat(64)
    } else {
        vm.bytecode_sha256.clone()
    };
    let 键 = 模块键(&vm.module.filename);
    let (文本, _截断) = 导出文本(fb, &摘要, &键, &摘要, 档案上限字节);
    if let Err(e) = std::fs::write(&路径, 文本.as_bytes()) {
        eprintln!("反馈档案写入失败：{e}");
    }
}

// ---------------------------------------------------------------------------
// 自检（`jishi-rs --feedback-selftest`）
// ---------------------------------------------------------------------------

pub fn 自检() -> Result<String, String> {
    let mut 通过 = 0usize;
    let 摘要 = "a".repeat(64);
    let 键 = 档案键 { 字节码摘要: 摘要.clone(), 模块键: "自检.jsh".to_string(), 模块摘要: 摘要.clone() };

    // 1. 计数饱和
    {
        let mut c = 采集器::新();
        c.记操作数类型(0, 0, "整数");
        if let Some(s) = c.sites.get_mut(&(0, 0, 种_类型)) {
            s.types.项[0].1 = u32::MAX - 1;
        }
        c.记操作数类型(0, 0, "整数");
        c.记操作数类型(0, 0, "整数");
        let s = c.sites.get(&(0, 0, 种_类型)).ok_or("饱和自检：站点丢失")?;
        let n = s.types.项.iter().find(|(k, _)| k == "整数").map(|(_, v)| *v).ok_or("饱和自检：缺整数")?;
        if n != u32::MAX {
            return Err(format!("饱和自检失败：计数 {n} != u32::MAX"));
        }
        通过 += 1;
    }
    // 2. 类型标签上界 8 + 其他
    {
        let mut c = 采集器::新();
        for i in 0..8 {
            c.记操作数类型(0, 1, &format!("标{i}"));
        }
        c.记操作数类型(0, 1, "标8");
        let s = c.sites.get(&(0, 1, 种_类型)).ok_or("标签上限自检：站点丢失")?;
        if s.types.项.len() != 9 || !s.types.项.iter().any(|(k, v)| k == "其他" && *v == 1) {
            return Err(format!("标签上限自检失败：{:?}", s.types.项));
        }
        c.记操作数类型(0, 1, "标8");
        let s = c.sites.get(&(0, 1, 种_类型)).ok_or("标签上限自检：站点丢失")?;
        if s.types.项.iter().find(|(k, _)| k == "其他").map(|(_, v)| *v) != Some(2) {
            return Err("标签上限自检失败：第 9 个标签没归入其他".to_string());
        }
        通过 += 1;
    }
    // 3. 调用目标上界 8 + 超多态
    {
        let mut c = 采集器::新();
        for i in 0..9 {
            c.记调用(0, 2, &format!("代码#{i}"));
        }
        let s = c.sites.get(&(0, 2, 种_调用)).ok_or("目标上限自检：站点丢失")?;
        if s.calls.项.len() != 8 || !s.mega {
            return Err(format!("目标上限自检失败：len={} mega={}", s.calls.项.len(), s.mega));
        }
        通过 += 1;
    }
    // 4. 形状上界 8 + 其他
    {
        let mut c = 采集器::新();
        for i in 0..9 {
            c.记属性(0, 3, "实例", Some(&format!("实例:类{i}")));
        }
        let s = c.sites.get(&(0, 3, 种_属性)).ok_or("形状上限自检：站点丢失")?;
        if s.shapes.项.len() != 9 || !s.shapes.项.iter().any(|(k, _)| k == "其他") {
            return Err(format!("形状上限自检失败：{:?}", s.shapes.项));
        }
        通过 += 1;
    }
    // 5. 每函数 4096 条目上限 + 截断标志
    {
        let mut c = 采集器::新();
        for pc in 0..每函数站点上限 {
            c.记操作数类型(7, pc as u32, "整数");
        }
        if c.截断 {
            return Err("每函数上限自检失败：未超限就截断".to_string());
        }
        c.记操作数类型(7, 99999, "整数");
        if !c.截断 || c.sites.len() != 每函数站点上限 {
            return Err(format!("每函数上限自检失败：截断={} 站点={}", c.截断, c.sites.len()));
        }
        c.记操作数类型(7, 0, "整数");
        let s = c.sites.get(&(7, 0, 种_类型)).ok_or("每函数上限自检：更新已有站点失败")?;
        if s.types.项[0].1 != 2 {
            return Err("每函数上限自检：已有站点计数未增加".to_string());
        }
        通过 += 1;
    }
    // 6. 导出/读取往返 + 去优化计数 + 规范确定性
    {
        let mut c = 采集器::新();
        c.记操作数类型(0, 5, "整数");
        c.记操作数类型(0, 5, "整数");
        c.记调用(0, 6, "代码#2");
        c.记属性(0, 7, "实例", Some("实例:点"));
        c.记元素(0, 8, "文本");
        c.记分支(0, 9, true);
        c.记分支(0, 9, false);
        c.记回边(0, 10);
        c.记去优化(5);
        c.记去优化(5);
        let (t1, tr) = 导出文本(&c, &摘要, "自检.jsh", &摘要, 档案上限字节);
        let (t2, _) = 导出文本(&c, &摘要, "自检.jsh", &摘要, 档案上限字节);
        if tr || t1 != t2 {
            return Err("往返自检失败：两次导出不一致".to_string());
        }
        let 档 = 读档案(&t1, &键).map_err(|e| format!("往返自检失败：{e}"))?;
        if 档.站点们.len() != 6 || 档.去优化.get(&5) != Some(&2) || 档.截断 {
            return Err(format!("往返自检失败：站点 {} 去优化 {:?}", 档.站点们.len(), 档.去优化));
        }
        if 档.站点们.iter().any(|s| s.类别 == "type" && s.types.get("整数") != Some(&2)) {
            return Err("往返自检失败：类型计数不对".to_string());
        }
        通过 += 1;
    }
    // 7. 上限导出：超过给定上限时截断且输出合法、标记 truncated
    {
        let mut c = 采集器::新();
        for pc in 0..200 {
            c.记操作数类型(0, pc as u32, "整数");
        }
        let (t, 断) = 导出文本(&c, &摘要, "自检.jsh", &摘要, 4096);
        if !断 || t.len() > 4096 {
            return Err(format!("上限导出失败：截断={} 长度={}", 断, t.len()));
        }
        let 档 = 读档案(&t, &键).map_err(|e| format!("上限导出后不可读：{e}"))?;
        if !档.截断 {
            return Err("上限导出失败：档案未标截断".to_string());
        }
        通过 += 1;
    }
    // 8. 损坏矩阵：截断 / 坏 JSON / 坏格式名 / 旧版本 / 错 ABI / 哈希不符 / 模块哈希不符 / 超大
    {
        let mut c = 采集器::新();
        c.记操作数类型(0, 0, "整数");
        let (good, _) = 导出文本(&c, &摘要, "自检.jsh", &摘要, 档案上限字节);
        let 例们: Vec<(&str, String, 档案键)> = vec![
            ("截断", good[..good.len() / 2].to_string(), 键.clone()),
            ("坏JSON", "{".to_string(), 键.clone()),
            ("坏格式名", good.replace("\"jishi-profile\"", "\"jishi-profilx\""), 键.clone()),
            ("旧版本", good.replace("\"version\": 1", "\"version\": 2"), 键.clone()),
            ("错ABI", good.replace("\"engine_abi\": 1", "\"engine_abi\": 2"), 键.clone()),
            ("哈希不符", good.clone(), 档案键 { 字节码摘要: "b".repeat(64), ..键.clone() }),
            ("模块哈希不符", good.clone(), 档案键 { 模块摘要: "c".repeat(64), ..键.clone() }),
            ("超大", " ".repeat(档案上限字节 + 1), 键.clone()),
        ];
        for (名, 文本, 望) in &例们 {
            if 读档案(文本, 望).is_ok() {
                return Err(format!("损坏矩阵自检失败：{名} 竟通过"));
            }
        }
        通过 += 1;
    }
    Ok(format!("反馈自检通过：{通过} 项"))
}
