//! 共享后端 ①（M353）：x86-64 Tier 1 基线整函数编译（JIT）。
//!
//! 契约见 `docs/执行架构.md` §5（ABI v1 / Tier 1 基线）与路径图 §26.5：
//!
//! * **整函数**：以 M351 的统一执行 IR 为输入（`ir::提升函数` + 验证器），按基本块发
//!   x86-64 机器码；不再只认旧 loop JIT 的循环形状。
//! * **基线不做类型假设**：常见语义 op 交给运行时助手（Rust 中与解释器共用同一份语义
//!   实现 `binop`/`compare`/`truthy`/`unary_neg`），机器码只做本地/全局/常量/分支/
//!   返回的调度；任何运行时类型/边界/异常可能 **在生效前** 退回解释器（`deopt`）。
//! * **只编纯函数**：函数体只用局部槽/只读全局/常量/原始值运算/比较/分支/循环控制
//!   与返回时，重跑无副作用 ⇒ 运行期一旦遇到子集外情况（未覆盖类型、越界、除零等）
//!   直接放弃本次执行，交回解释器从函数入口重跑（精确语义、含报错位置/调用链）。
//!   有调用/属性/下标/容器/异常/闭包/写全局等的函数在编译期即封存原因、退回 Tier 0。
//! * **旧 JIT 优先**：旧函数级/循环 JIT 能接的函数（`jit::认函数` 可认，或含旧 JIT
//!   能编的纯数值/列表循环）不进入 Tier 1；旧场景性能不受影响。
//! * **ABI v1**：`extern "C" fn(ctx: *mut T1Ctx) -> i32`（0 正常 / 1 去优化）；调
//!   手经 `ctx` 首字（`ExecCtx.handlers[0]` 同一思路）取函数指针，不把 Rust 地址
//!   写进将来的 `.jaot`（AOT 站改用表下标）。
//! * **未热不编**：按函数调用次数触发（默认阈值见 `T1默认阈值`；判据/排障可用
//!   `JISHI_TIER1_THRESHOLD`）。`JISHI_NO_TIER1=1` / `JISHI_JIT=0` / `--不用jit`
//!   全部回退 Tier 0 解释器。
//! * 两个后端共用同一套运行时（`rt.rs`）：x86-64（`x64.rs`，M353）与
//!   AArch64（`arm64.rs`，M355）；未支持的架构 / wasm 走 stub，恒回退解释器。
//!   AArch64 支持 Linux/macOS（Windows-on-ARM 未测，不写进支持表）。

use std::collections::HashMap;

use crate::ir::types as irt;
use crate::Module;

/// 默认函数热度阈值：调用这么多次后尝试整函数编译（M353 实测取此值）。
pub const T1默认阈值: u32 = 64;
/// M356：Tier 2 数值特化升级阈值（连续同形调用达到这么多次才编特化码）。
pub const T2默认阈值: u32 = 128;

#[cfg(all(
    feature = "jit",
    any(
        all(target_arch = "x86_64", any(target_os = "windows", target_os = "linux", target_os = "macos")),
        all(target_arch = "aarch64", any(target_os = "linux", target_os = "macos")),
    )
))]
mod rt;
#[cfg(all(
    feature = "jit",
    any(
        all(target_arch = "x86_64", any(target_os = "windows", target_os = "linux", target_os = "macos")),
        all(target_arch = "aarch64", any(target_os = "linux", target_os = "macos")),
    )
))]
mod arm64;
pub(crate) mod num;
#[cfg(all(
    feature = "jit",
    any(
        all(target_arch = "x86_64", any(target_os = "windows", target_os = "linux", target_os = "macos")),
        all(target_arch = "aarch64", any(target_os = "linux", target_os = "macos")),
    )
))]
pub(crate) use rt::数值编译为函数;
#[cfg(all(
    feature = "jit",
    target_arch = "x86_64",
    any(target_os = "windows", target_os = "linux", target_os = "macos")
))]
mod x64;

#[cfg(all(
    feature = "jit",
    any(
        all(target_arch = "x86_64", any(target_os = "windows", target_os = "linux", target_os = "macos")),
        all(target_arch = "aarch64", any(target_os = "linux", target_os = "macos")),
    )
))]
pub(crate) use rt::{
    上下文, 执行, 执行数值, 已编函数, 函数元数据, 编译产物, 元数据从IR, 新上下文, jit写允许,
    jit写禁止, 刷新指令缓存,
};

#[cfg(all(
    feature = "jit",
    target_arch = "x86_64",
    any(target_os = "windows", target_os = "linux", target_os = "macos")
))]
pub(crate) use x64::{编译, 编译字节, 编译数值字节};

#[cfg(all(
    feature = "jit",
    target_arch = "aarch64",
    any(target_os = "linux", target_os = "macos")
))]
pub(crate) use arm64::{编译, 编译字节, 编译数值字节};

#[cfg(all(
    feature = "jit",
    any(
        all(target_arch = "x86_64", any(target_os = "windows", target_os = "linux", target_os = "macos")),
        all(target_arch = "aarch64", any(target_os = "linux", target_os = "macos")),
    )
))]
pub fn 平台支持() -> bool {
    true
}

#[cfg(not(all(
    feature = "jit",
    any(
        all(target_arch = "x86_64", any(target_os = "windows", target_os = "linux", target_os = "macos")),
        all(target_arch = "aarch64", any(target_os = "linux", target_os = "macos")),
    )
)))]
mod stub {
    use crate::ir::types as irt;
    use crate::{Module, Val};

    pub fn 平台支持() -> bool {
        false
    }

    #[derive(Default)]
    pub struct 上下文 {
        pub(crate) last_guard: u64,
    }

    pub struct 已编函数;
    impl 已编函数 {
        pub fn 字节数(&self) -> usize { 0 }
        pub fn 参数数(&self) -> usize { 0 }
        pub fn 局部槽数(&self) -> usize { 0 }
        pub fn 栈映射们(&self) -> &[(u32, u32)] { &[] }
    }

    pub fn 新上下文() -> 上下文 {
        上下文::default()
    }

    pub fn 编译(
        _ir: &irt::函数,
        _module: &Module,
        _param_local: &[i64],
    ) -> Result<已编函数, String> {
        Err("这个平台没有 Tier 1 后端（回退解释器）".to_string())
    }

    pub fn 执行(
        _cf: &已编函数,
        _ctx: &mut 上下文,
        _module: &Module,
        _globals: &[Option<Val>],
        _args: &[Val],
        _code_idx: usize,
    ) -> Option<Val> {
        None
    }

    pub fn 执行数值(
        _cf: &已编函数,
        _ctx: &mut 上下文,
        _module: &Module,
        _args: &[Val],
        _code_idx: usize,
    ) -> Option<Val> {
        None
    }
}

#[cfg(not(all(
    feature = "jit",
    any(
        all(target_arch = "x86_64", any(target_os = "windows", target_os = "linux", target_os = "macos")),
        all(target_arch = "aarch64", any(target_os = "linux", target_os = "macos")),
    )
)))]
pub(crate) use stub::{编译, 上下文, 执行, 执行数值, 已编函数, 平台支持, 新上下文};
#[cfg(not(all(
    feature = "jit",
    any(
        all(target_arch = "x86_64", any(target_os = "windows", target_os = "linux", target_os = "macos")),
        all(target_arch = "aarch64", any(target_os = "linux", target_os = "macos")),
    )
)))]
pub(crate) fn 编译数值代码(
    _module: &Module,
    _code_idx: usize,
    _参数形: &[num::形],
    _守卫基: u32,
) -> Result<已编函数, String> {
    Err("这个平台没有 Tier 2 数值后端".to_string())
}

/// Tier 1 状态：热度表 / 已编缓存 / 封存原因（有界：每个代码对象一条）。
pub struct 状态 {
    环境关: bool,
    开: bool,
    阈值: u32,
    表: HashMap<usize, 项>,
    上下文: 上下文,
    /// 已编函数个数（诊断 / 判据）。
    pub 已编: usize,
    /// 已封存（编不了）的代码对象数。
    pub 已封: usize,
    // ---- M356：Tier 2 数值特化 ----
    t2环境关: bool,
    t2阈值: u32,
    t2强制: num::强制模式,
    t2表: HashMap<usize, 项2>,
    t2可能: HashMap<usize, bool>,
    t2下一守卫号: u32,
    /// 已编数值特化函数个数（诊断）。
    pub t2已编: usize,
    /// 数值特化封存个数。
    pub t2已封: usize,
}

enum 项 {
    计(u32),
    编好(std::rc::Rc<已编函数>),
    封存(String),
}

enum 项2 {
    观察(Option<Vec<num::形>>, u32),
    编好(std::rc::Rc<已编函数>),
    封存(String),
}

/// Tier 2 数值特化观察/升级结果。
pub enum 数值查果 {
    不编,
    试编(Vec<num::形>),
    已编(std::rc::Rc<已编函数>),
}

/// 查热度结果。
pub enum 查果 {
    不编,
    试编,
    已编(std::rc::Rc<已编函数>),
}

impl Default for 状态 {
    fn default() -> Self {
        Self::新()
    }
}

impl 状态 {
    pub fn 新() -> Self {
        let 环境关 = crate::运行时JIT被环境关() || !平台支持();
        let 阈值 = std::env::var("JISHI_TIER1_THRESHOLD")
            .ok()
            .and_then(|s| s.trim().parse::<u32>().ok())
            .filter(|n| *n >= 1)
            .unwrap_or(T1默认阈值);
        let t2环境关 = crate::环境开关为真("JISHI_NO_TIER2");
        let t2阈值 = std::env::var("JISHI_TIER2_THRESHOLD")
            .ok()
            .and_then(|s| s.trim().parse::<u32>().ok())
            .filter(|n| *n >= 1)
            .unwrap_or(T2默认阈值);
        let t2强制 = match std::env::var("JISHI_FORCE_DEOPT") {
            Ok(v) => {
                let t = v.trim();
                match t.parse::<u32>() {
                    Ok(1) => num::强制模式::全部,
                    Ok(n) => num::强制模式::指定(n),
                    Err(_) => num::强制模式::无,
                }
            }
            Err(_) => num::强制模式::无,
        };
        状态 {
            环境关,
            开: !环境关,
            阈值,
            表: HashMap::new(),
            上下文: 上下文::default(),
            已编: 0,
            已封: 0,
            t2环境关,
            t2阈值,
            t2强制,
            t2表: HashMap::new(),
            t2可能: HashMap::new(),
            t2下一守卫号: 0,
            t2已编: 0,
            t2已封: 0,
        }
    }

    /// M356：Tier 2 数值特化是否可用（`JISHI_NO_TIER1` / `JISHI_JIT=0` / `--不用jit`
    /// 共用 `环境关`/`开`；`JISHI_NO_TIER2=1` 只关 Tier 2）。
    pub fn 数值开着(&self) -> bool {
        self.开着() && !self.t2环境关
    }

    pub fn t2强制(&self) -> num::强制模式 {
        self.t2强制
    }

    pub fn 取守卫基(&mut self) -> u32 {
        self.t2下一守卫号
    }

    pub fn 提交守卫数(&mut self, n: u32) {
        self.t2下一守卫号 = self.t2下一守卫号.saturating_add(n);
    }

    pub fn 上次守卫(&self) -> u64 {
        self.上下文.last_guard
    }

    /// M356：按代码对象的「是否可能进数值子集」缓存（只扫一次字节码）。
    pub fn 数值可试(&mut self, key: usize) -> Option<bool> {
        self.t2可能.get(&key).copied()
    }

    pub fn 记数值可试(&mut self, key: usize, 可: bool) {
        self.t2可能.insert(key, 可);
    }

    /// M356：观察一次数值调用形；连续同形达到阈值返回 `试编`。
    pub fn 数值查(&mut self, key: usize, 形们: &[Option<num::形>]) -> 数值查果 {
        if !self.数值开着() {
            return 数值查果::不编;
        }
        match self.t2表.get(&key) {
            Some(项2::编好(cf)) => return 数值查果::已编(std::rc::Rc::clone(cf)),
            Some(项2::封存(_)) => return 数值查果::不编,
            _ => {}
        }
        let mut 都 = Vec::with_capacity(形们.len());
        for x in 形们 {
            match x {
                Some(f) => 都.push(*f),
                None => return 数值查果::不编,
            }
        }
        match self.t2表.get_mut(&key) {
            None => {
                self.t2表.insert(key, 项2::观察(Some(都.clone()), 1));
                if self.t2阈值 <= 1 {
                    return 数值查果::试编(都);
                }
                数值查果::不编
            }
            Some(项2::观察(旧, n)) => {
                let 同 = 旧.as_ref().map(|s| s == &都).unwrap_or(false);
                if 同 {
                    if *n != u32::MAX {
                        *n = n.saturating_add(1);
                    }
                    if *n >= self.t2阈值 {
                        if *n != u32::MAX {
                            *n = u32::MAX;
                        }
                        return 数值查果::试编(都);
                    }
                } else {
                    *旧 = Some(都.clone());
                    *n = 1;
                    if self.t2阈值 <= 1 {
                        return 数值查果::试编(都);
                    }
                }
                数值查果::不编
            }
            _ => 数值查果::不编,
        }
    }

    pub fn 数值已编取(&self, key: usize) -> Option<std::rc::Rc<已编函数>> {
        match self.t2表.get(&key) {
            Some(项2::编好(cf)) => Some(std::rc::Rc::clone(cf)),
            _ => None,
        }
    }

    pub fn 存数值编好(&mut self, key: usize, cf: 已编函数) {
        self.t2表.insert(key, 项2::编好(std::rc::Rc::new(cf)));
        self.t2已编 += 1;
    }

    pub fn 存数值封存(&mut self, key: usize, 因: String) {
        self.t2表.insert(key, 项2::封存(因));
        self.t2已封 += 1;
    }

    /// `--不用jit` / `JISHI_JIT=0`：一并关掉新引擎（旧 JIT 也由 `设jit` 关）。
    pub fn 设开(&mut self, 开: bool) {
        self.开 = 开 && !self.环境关;
    }

    pub fn 开着(&self) -> bool {
        self.开 && !self.环境关 && 平台支持()
    }

    /// 记一次函数调用；返回是否到达阈值（只返回一次「该试编译」）。
    pub fn 查(&mut self, key: usize) -> 查果 {
        if !self.开着() {
            return 查果::不编;
        }
        match self.表.get_mut(&key) {
            Some(项::编好(cf)) => return 查果::已编(std::rc::Rc::clone(cf)),
            Some(项::封存(_)) => return 查果::不编,
            Some(项::计(_)) => {}
            None => {
                if self.阈值 <= 1 {
                    self.表.insert(key, 项::计(u32::MAX));
                    return 查果::试编;
                }
                self.表.insert(key, 项::计(1));
                return 查果::不编;
            }
        }
        if let Some(项::计(n)) = self.表.get_mut(&key) {
            if *n == u32::MAX {
                return 查果::不编;
            }
            *n = n.saturating_add(1);
            if *n >= self.阈值 {
                *n = u32::MAX;
                return 查果::试编;
            }
        }
        查果::不编
    }

    pub fn 存编好(&mut self, key: usize, cf: 已编函数) {
        self.表.insert(key, 项::编好(std::rc::Rc::new(cf)));
        self.已编 += 1;
    }

    pub fn 存封存(&mut self, key: usize, 因: String) {
        self.表.insert(key, 项::封存(因));
        self.已封 += 1;
    }

    /// M354：跑 AOT 产物里的已编函数（不受 Tier 1 开关/热度影响；产物装载时已校验）。
    /// `None` = 去优化/参数不符，交回解释器。
    pub(crate) fn 试跑任意(
        &mut self,
        cf: &已编函数,
        module: &Module,
        globals: &[Option<Val>],
        args: &[Val],
        code_idx: usize,
    ) -> Option<Val> {
        if !平台支持() {
            return None;
        }
        执行(cf, &mut self.上下文, module, globals, args, code_idx)
    }

    /// M360：跑 AOT 产物里的数值特化函数（不受 JIT 开关/热度影响；产物装载时已校验）。
    pub(crate) fn 试跑数值任意(
        &mut self,
        cf: &已编函数,
        module: &Module,
        args: &[Val],
        code_idx: usize,
    ) -> Option<Val> {
        if !平台支持() {
            return None;
        }
        执行数值(cf, &mut self.上下文, module, args, code_idx)
    }

    /// M356：跑一个 Tier 2 数值特化函数（由 VM 在调用点调用）。
    pub fn 试跑数值(
        &mut self,
        cf: &已编函数,
        module: &Module,
        args: &[Val],
        code_idx: usize,
    ) -> Option<Val> {
        执行数值(cf, &mut self.上下文, module, args, code_idx)
    }

    /// 跑一个已编函数：`None` = 去优化/参数不符，交回解释器。
    pub fn 试跑(
        &mut self,
        cf: &已编函数,
        module: &Module,
        globals: &[Option<Val>],
        args: &[Val],
        code_idx: usize,
    ) -> Option<Val> {
        if !self.开着() {
            return None;
        }
        执行(cf, &mut self.上下文, module, globals, args, code_idx)
    }
}

use crate::Val;

/// 旧 JIT 是否应当优先：函数级可认 / 某个回边对应的循环可能被旧 loop JIT 认作纯数值
/// 循环时，Tier 1 让位（M353 的「旧 JIT 场景不退化」）。
pub fn 旧jit优先(module: &Module, code_idx: usize) -> bool {
    #[cfg(not(feature = "jit"))]
    {
        let _ = (module, code_idx);
        false
    }
    #[cfg(feature = "jit")]
    {
    let Some(code) = module.codes.get(code_idx) else { return true };
    if crate::jit::认函数(&code.instrs, &module.consts, code.params.len()).is_ok() {
        return true;
    }
    // 找所有回边（JUMP/分支回到更早位置），逐循环看有没有「旧 JIT 够不着」的影子：
    // 旧 loop JIT 完全不认文本常量/文本拼接；若某回边循环内有字符串常量，则可交
    // 给 Tier 1；否则保守让给旧 JIT。
    let mut 有回边 = false;
    for (pc, ins) in code.instrs.iter().enumerate() {
        if ins.op == crate::op::JUMP && ins.a >= 0 && (ins.a as usize) <= pc {
            有回边 = true;
            let mut 有字符串 = false;
            for q in (ins.a as usize)..=pc {
                let i = &code.instrs[q];
                let 常 = match i.op {
                    x if x == crate::op::LOAD_CONST => Some(i.a),
                    x if x == crate::op::BIN_FC || x == crate::op::BIN_GC => Some(i.b),
                    _ => None,
                };
                if let Some(k) = 常 {
                    if k >= 0 {
                        let idx = code.consts_base + k as usize;
                        if matches!(module.consts.get(idx), Some(Val::Str(_))) {
                            有字符串 = true;
                            break;
                        }
                    }
                }
            }
            if !有字符串 {
                return true;
            }
        }
    }
    let _ = 有回边;
    false
    }
}

/// 编译入口：提升 + 验证 → 基线子集检查 → 机器码。
pub fn 编译代码(
    module: &Module,
    code_idx: usize,
) -> Result<已编函数, String> {
    let code = module.codes.get(code_idx).ok_or_else(|| "代码块编号越界".to_string())?;
    let irf = crate::ir::lift::提升函数(module, code_idx, code)?;
    if let Err(e) = crate::ir::verify::验证函数(&irf) {
        return Err(format!("IR 验证失败：{}", e.join("；")));
    }
    编译(&irf, module, &code.param_local)
}

/// M356：编译 Tier 2 数值特化代码（带守卫计划；失败退回 Tier 1）。
#[cfg(all(
    feature = "jit",
    any(
        all(target_arch = "x86_64", any(target_os = "windows", target_os = "linux", target_os = "macos")),
        all(target_arch = "aarch64", any(target_os = "linux", target_os = "macos")),
    )
))]
pub fn 编译数值代码(
    module: &Module,
    code_idx: usize,
    参数形: &[num::形],
    守卫基: u32,
) -> Result<已编函数, String> {
    let code = module.codes.get(code_idx).ok_or_else(|| "代码块编号越界".to_string())?;
    let irf = crate::ir::lift::提升函数(module, code_idx, code)?;
    if let Err(e) = crate::ir::verify::验证函数(&irf) {
        return Err(format!("IR 验证失败：{}", e.join("；")));
    }
    let 常量们 = module.consts.get(code.consts_base..).unwrap_or(&[]);
    let 计划 = num::建计划(&irf, 参数形, &code.param_local, 常量们)?;
    let 强制 = 强制模式_of();
    let 码 = 编译数值字节(&计划, 守卫基, 强制)?;
    if 码.is_empty() {
        return Err("数值编译产出 0 字节".to_string());
    }
    let 元数据 = 函数元数据 {
        n_vals: 计划.n_vals,
        n_locals: 计划.n_locals,
        n_flags: 0,
        param_count: 计划.参数.len(),
        param_local: 计划.参数.iter().map(|x| x.0).collect(),
        consts_init: Vec::new(),
    };
    let 产物 = crate::codegen::编译产物 { 码, 元数据, 栈映射们: Vec::new() };
    数值编译为函数(&产物, true, 守卫基, 计划.守卫们)
        .ok_or_else(|| "申请可执行内存失败".to_string())
}

/// 当前强制去优化模式（读环境；供数值编译与 状态::t2强制 同源）。
fn 强制模式_of() -> num::强制模式 {
    match std::env::var("JISHI_FORCE_DEOPT") {
        Ok(v) => match v.trim().parse::<u32>() {
            Ok(1) => num::强制模式::全部,
            Ok(n) => num::强制模式::指定(n),
            Err(_) => num::强制模式::无,
        },
        Err(_) => num::强制模式::无,
    }
}

// ---------------------------------------------------------------------------
// 自检（`jishi-rs --tier1-selftest`）
// ---------------------------------------------------------------------------

/// 非法 IR 不崩：构造跳转越界 / 未定义值等坏 IR，`编译` 必须返回 `Err`（不 panic）；
/// 合法最小 IR 在支持平台应能编出非空字节码；子集外 op 明确拒绝。
pub fn 自检() -> Result<String, String> {
    use irt::{值, 块, 指令, 状态项, 步信息, 终结, 类, 操作, 函数};
    let mut 通过 = 0usize;

    let mk = |变异: u8| -> 函数 {
        let v0 = 值 { 号: 0, 类: 类::Dyn };
        let 常量指令 = 指令 {
            操作: 操作::常量(0),
            源pc: 0,
            行: 1,
            列: 1,
            使用: vec![],
            定义: vec![v0.clone()],
            副作用: false,
            可能抛出: true,
            状态id: Some(0),
        };
        let mut 块们 = vec![块 {
            id: 0,
            源pc: 0,
            pc们: if 变异 == 2 { vec![] } else { vec![0] },
            指令: vec![if 变异 == 3 {
                指令 { 操作: 操作::取项, ..常量指令.clone() }
            } else {
                常量指令
            }],
            终结: match 变异 {
                0 => 终结::跳(99),
                _ => 终结::返回(Some(v0.clone())),
            },
        }];
        if 变异 == 1 {
            // 第二个块的 id 不连续（坏 IR）
            块们.push(块 {
                id: 7,
                源pc: 0,
                pc们: vec![0],
                指令: vec![],
                终结: 终结::停机,
            });
        }
        函数 {
            代码号: 0,
            名称: "自检".to_string(),
            参数数: 0,
            局部槽数: 0,
            单元数: 0,
            自由变量数: 0,
            源pc数: 1,
            块: 块们,
            状态表: vec![状态项 { id: 0, 源pc: 0, 阶段: 0, 栈深: 0, 局部槽数: 0, 块: 0 }],
            pc表: vec![步信息 { 高度: 0, 后继: vec![], 块: 0, 高度多态: false }],
        }
    };

    // 1. 合法最小 IR 在支持平台可编出非空机器码
    let 空模块 = {
        // 空模块仅用于取签名里的 Module 参数；编译实际不需要它（常量索引运行期校验）
        Module {
            consts: vec![Val::Int(crate::jint::JInt::new(1))],
            names: vec![],
            kw_names: vec![],
            codes: vec![],
            main: 0,
            filename: "<自检>".to_string(),
        }
    };
    match 编译(&mk(9), &空模块, &[]) {
        Ok(cf) => {
            if cf.字节数() == 0 {
                return Err("自检失败：合法 IR 编出 0 字节".to_string());
            }
            通过 += 1;
        }
        Err(e) => {
            if 平台支持() {
                return Err(format!("自检失败：合法 IR 编不了（{e}）"));
            }
            通过 += 1;
        }
    }
    // 1b. AArch64 编码结构自检（任意宿主可跑，不执行机器码）
    #[cfg(all(
        feature = "jit",
        any(
            all(target_arch = "x86_64", any(target_os = "windows", target_os = "linux", target_os = "macos")),
            all(target_arch = "aarch64", any(target_os = "linux", target_os = "macos")),
        )
    ))]
    arm64::自检编码(&mk(9), &mk(0), &mk(1), &mk(2), &mk(3), &空模块)?;
    // 2. 跳转越界：必须 Err，不 panic
    if 编译(&mk(0), &空模块, &[]).is_ok() {
        return Err("自检失败：跳转越界的 IR 竟通过".to_string());
    }
    通过 += 1;
    // 3. 块号不连续：必须 Err
    if 编译(&mk(1), &空模块, &[]).is_ok() {
        return Err("自检失败：坏块号的 IR 竟通过".to_string());
    }
    通过 += 1;
    // 4. 空块/子集外 op：必须 Err（不 panic）
    if 编译(&mk(2), &空模块, &[]).is_ok() {
        return Err("自检失败：空块的 IR 竟通过".to_string());
    }
    if 编译(&mk(3), &空模块, &[]).is_ok() {
        return Err("自检失败：子集外 op 的 IR 竟通过".to_string());
    }
    通过 += 1;
    Ok(format!("Tier 1 自检通过：{通过} 项"))
}
