//! JIT（M180 v0 → **M182 v1**）：把**热点循环**编成机器码。
//!
//! ## v1 编什么（v0 只编第一种）
//!
//! | 形态 | v0 | v1 |
//! |---|---|---|
//! | 整数 `当` 循环，条件是一个比较 | ✅ | ✅ |
//! | 循环体里的 `如果 / 否则 / 否则如果` | ❌ | ✅ |
//! | `中断` / `继续` | ❌ | ✅ |
//! | `遍历` **整数列表**（`范围()` 造的也算） | ❌ | ✅ |
//! | `//` `%`（**向下取整**语义，要修正 x86 的截断） | ❌ | ✅ |
//! | 浮点 / 文本 / 字典 / 函数调用 / 下标 / 属性 / `/` / `**` | ❌ | ❌ |
//!
//! ⚠️ **`/` 编不了，不是漏了**：基石里整数 `/` 的结果是**浮点**（`7 / 2` → `3.5`），
//! 一条整数循环编到一半突然出浮点，槽的类型就变了 —— 那要等 M183 的浮点 JIT。
//! 所以这一版只编 `//` 与 `%`（结果仍是整数）。
//!
//! 📌 后续各站（以本文件注释为准）：M183 浮点（SSE2/ARM 标量）· M190/M191 函数级与
//! 调用点内联 · M294 引用槽原型（下标读 / `列表.追加`）· M323 槽 4→7 / 下标写 /
//! `长度` / 方法白名单 · M324 AArch64 引用槽 · **M336 浮点列表遍历与浮点下标读**
//!（`遍历` 元素类型由被遍历列表推断、`取元素 {浮点}` 调 `读元素浮点`；含浮点的循环
//!  先把浮点槽放进槽表前 4 位以对上 `xmm0`–`xmm3`）。`当` 循环、双列表变量比较、
//!  下标写/读在 M336 口径下都已能编，判据见 `tests/test_m336_jit_coverage.py`。
//!
//! ## 为什么先抽一份 IR（M182 的第一件事）
//!
//! v0 是「边认边发」：一个 `当` 循环、一个条件跳转，跳转补丁随手就打。一旦要加
//! 块结构（`如果`）和第二种循环（`遍历`），**两个后端各维护一套补丁表必然分叉** ——
//! 而 M184 还要加 ARM64。所以先把「认形状」和「发机器码」拆开：
//!
//! ```text
//! 字节码 ──认循环(前端)──▶ 指令[]（约 16 条的栈机）──生成(后端)──▶ 机器码
//! ```
//!
//! 🔴 **IR 只做「让两个后端共享」，不做优化**：没有寄存器分配（每个变量一个槽寄存器），
//! 没有公共子表达式消除。它一旦长出「方便优化」的指令，ARM 后端就得跟着实现一遍。
//!
//! ## 正确性靠三道闸（照旧）
//!
//! 1. **类型守卫**（进 JIT 之前）：循环用到的每个槽必须是「赋过值的 `整数` / `浮点`」
//!    （整数要在 `i64` 内）；引用槽必须是列表；`遍历` 还要「剩下那些元素与编译期
//!    推断的元素类型一致」（整数全是 `i64` 整数，浮点全是 `Val::Float`）。任何一条
//!    不满足 → 不进 JIT（混合/未知类型按整数编，摊平时拒绝并退回解释器）。
//! 2. **去优化即不写回**：机器码里每条 `+ - *` 后面跟一条 `jo`，溢出就跳到出口**不写回**；
//!    `//` `%` 的除零、`i64::MIN / -1` 也走这条路（`idiv` 那两条是 **SIGFPE**，不是异常）。
//!    局部变量保持**进 JIT 之前**的样子，解释器从头再跑这个循环（它用 `i128`，不会溢出）。
//! 3. **失败即黑名单**：编不出来 / 跑不了就记成「这个循环别试了」。
//!
//! ## `遍历` 为什么能摊平（这一版的关键论证）
//!
//! `遍历 列表` 用的是 **`Val::ListIter`（活迭代器：共享列表 + 下标）**，不是快照 ——
//! 所以「先把元素拷出来」只在**循环体碰不到这个列表**时才成立。而这个条件是**编译期
//! 就能保证**的：我们的前端只认「取槽 / 取数 / 四则 / 比较 / 分支 / 存槽」，
//! **调用、下标、属性、方法一律不认** ⇒ 循环体根本没有能力改那个列表。
//!
//! 于是：进 JIT 时把 `list[idx..]` 摊平成 `[i64]`（`元素[0]` 是个数，元素从 `元素[1]`
//! 开始），机器码按索引读；跑完由**宿主**把迭代器从栈上弹掉（正常结束）或跳到
//! `SETUP_LOOP.b` 的清理块（`中断`）。迭代器的 `idx` 我们**一个字都不改** ——
//! 去优化时解释器还要从它接着走。
//! **M336**：浮点列表同样摊平，每个元素放 `f64::to_bits()`（仍是 8 字节；识别阶段
//! 已把 `压元素` 的类型栈定为 `浮点`，后续浮点运算按位模式当浮点用）。
//!
//! ## 状态放在一块 `i64` 缓冲里（照旧）
//!
//! `Val` 是带标签的枚举，机器码要按它的内存布局构造值是**耦合到崩溃级**的
//! （加一个变体就悄悄错位）。所以进 JIT 前把槽摊平成 `[i64]`，跑完再写回。

// 这个模块里有一批只在 `jit` 特征 + x86-64 下才用到的助手（比如 `RCX` 常量、
// 各平台的 `归还`），关掉那种组合时它们就是死代码 —— 不值得为它们加两打 `cfg`。
#![allow(dead_code)]

use crate::op;
use crate::Val;
use std::collections::HashMap;

mod aarch64;
mod x86_64;

/// 这个构建/平台到底有没有 JIT。
///
/// ⚠️ 返回值是**编译期**决定的：非 x86-64 一律 `false`，`编译()` 永远给 `None`。
pub fn 支持() -> bool {
    cfg!(any(
        all(
            target_arch = "x86_64",
            any(target_os = "windows", target_os = "linux", target_os = "macos")
        ),
        // M184：ARM64 后端。**Windows-on-ARM 未测**（见模块文档的「未验」清单），
        // 所以这里不写 `target_os = "windows"` —— 少一个平台就少一句谎话。
        all(
            target_arch = "aarch64",
            any(target_os = "linux", target_os = "macos")
        ),
    ))
}

// ---------------------------------------------------------------------------
// 平台相关：可执行内存
// ---------------------------------------------------------------------------

/// 一块可执行内存。`Drop` 时还回去。
struct 内存块 {
    地: *mut u8,
    长: usize,
}

impl Drop for 内存块 {
    fn drop(&mut self) {
        归还(self.地, self.长);
    }
}

/// 申请一块**可读可写可执行**的内存。
///
/// ⚠️ 这是 W^X 上的妥协：写机器码的时候要可写，跑的时候要可执行。正规做法是
/// 「先 RW 写完再 mprotect 成 RX」，但那要多一次系统调用 + 一次跨页风险；
/// 这里内存是**我们自己刚从系统拿的整页**，写和跑的窗口极短。macOS 上
/// `MAP_JIT` 是 Apple Silicon 的硬要求（见 M183），x86-64 上直接
/// `PROT_EXEC` 也能过。
#[cfg(any(
    all(
        target_arch = "x86_64",
        any(target_os = "windows", target_os = "linux", target_os = "macos")
    ),
    all(target_arch = "aarch64", any(target_os = "linux", target_os = "macos")),
))]
fn 申请(长: usize) -> Option<内存块> {
    if 长 == 0 {
        return None;
    }
    #[cfg(windows)]
    {
        // VirtualAlloc(PAGE_EXECUTE_READWRITE)
        const PAGE_EXECUTE_READWRITE: u32 = 0x40;
        const MEM_COMMIT: u32 = 0x1000;
        const MEM_RESERVE: u32 = 0x2000;
        extern "system" {
            fn VirtualAlloc(地: *mut u8, 长: usize, 型: u32, 护: u32) -> *mut u8;
        }
        let p = unsafe { VirtualAlloc(std::ptr::null_mut(), 长, MEM_COMMIT | MEM_RESERVE, PAGE_EXECUTE_READWRITE) };
        if p.is_null() {
            None
        } else {
            Some(内存块 { 地: p, 长 })
        }
    }
    #[cfg(not(windows))]
    {
        #[cfg(not(target_os = "macos"))]
        const MAP_ANON: i32 = 0x20;
        #[cfg(target_os = "macos")]
        const MAP_ANON: i32 = 0x1000;
        // 🔴 Apple Silicon 上**没有 MAP_JIT 就 mmap 不出可执行页**（返回 EPERM）。
        // x86-64 的 macOS 也认这个标志，所以两边一起带。
        #[cfg(target_os = "macos")]
        const MAP_JIT: i32 = 0x0800;
        #[cfg(not(target_os = "macos"))]
        const MAP_JIT: i32 = 0;
        const PROT_RWX: i32 = 7;      // READ | WRITE | EXEC
        const MAP_PRIVATE: i32 = 0x02;
        extern "C" {
            fn mmap(地: *mut u8, 长: usize, 护: i32, 旗: i32, 句: i32, 偏: i64) -> *mut u8;
        }
        let p = unsafe {
            mmap(std::ptr::null_mut(), 长, PROT_RWX, MAP_PRIVATE | MAP_ANON | MAP_JIT, -1, 0)
        };
        // MAP_FAILED 是 -1
        if p as isize == -1 {
            None
        } else {
            Some(内存块 { 地: p, 长 })
        }
    }
}

#[cfg(any(
    all(
        target_arch = "x86_64",
        any(target_os = "windows", target_os = "linux", target_os = "macos")
    ),
    all(target_arch = "aarch64", any(target_os = "linux", target_os = "macos")),
))]
fn 归还(地: *mut u8, 长: usize) {
    // Windows 的 `VirtualFree` 只认 MEM_RELEASE（长度必须传 0），所以那边不用它
    let _ = 长;
    #[cfg(windows)]
    {
        const MEM_RELEASE: u32 = 0x8000;
        extern "system" {
            fn VirtualFree(地: *mut u8, 长: usize, 型: u32) -> i32;
        }
        unsafe { VirtualFree(地, 0, MEM_RELEASE); }
    }
    #[cfg(not(windows))]
    {
        extern "C" {
            fn munmap(地: *mut u8, 长: usize) -> i32;
        }
        unsafe { munmap(地, 长); }
    }
}

#[cfg(not(any(
    all(
        target_arch = "x86_64",
        any(target_os = "windows", target_os = "linux", target_os = "macos")
    ),
    all(target_arch = "aarch64", any(target_os = "linux", target_os = "macos")),
)))]
fn 申请(_长: usize) -> Option<内存块> {
    None
}

#[cfg(not(any(
    all(
        target_arch = "x86_64",
        any(target_os = "windows", target_os = "linux", target_os = "macos")
    ),
    all(target_arch = "aarch64", any(target_os = "linux", target_os = "macos")),
)))]
fn 归还(_地: *mut u8, _长: usize) {}

/// 允许 / 禁止往 `MAP_JIT` 那块内存里写。
///
/// 只在 **macOS + ARM64** 上有意义：Apple Silicon 的 `MAP_JIT` 页默认是
/// 「可执行不可写」，要写机器码得先把**本线程**的 JIT 写权限打开。
///
/// ⚠️ 这是 **per-thread** 状态：在哪个线程写就在哪个线程开。我们的 VM 是
/// 单线程跑脚本的，编译与执行同线程；写成「写前开、写完关」是为了不依赖这个前提。
#[inline]
fn jit写允许() {
    #[cfg(all(target_arch = "aarch64", target_os = "macos"))]
    unsafe {
        extern "C" {
            fn pthread_jit_write_protect_np(enabled: i32);
        }
        pthread_jit_write_protect_np(0);
    }
}

#[inline]
fn jit写禁止() {
    #[cfg(all(target_arch = "aarch64", target_os = "macos"))]
    unsafe {
        extern "C" {
            fn pthread_jit_write_protect_np(enabled: i32);
        }
        pthread_jit_write_protect_np(1);
    }
}

/// 写完机器码之后刷**指令缓存**。
///
/// 🔴 ARM64 上这一步**不能省**：I-cache 与 D-cache 不保证一致，刚写进去的字节
/// 可能还没进指令流水线 —— 表现是「跑的是旧代码」或「跑到半条指令」，而且
/// 只在真机上偶发（QEMU 常常掩盖它）。x86 有硬件一致性，这里是空操作。
#[inline]
fn 刷指令缓存(地: *mut u8, 长: usize) {
    #[cfg(all(target_arch = "aarch64", target_os = "macos"))]
    unsafe {
        extern "C" {
            fn sys_icache_invalidate(start: *const u8, len: usize);
        }
        sys_icache_invalidate(地, 长);
    }
    #[cfg(all(target_arch = "aarch64", not(target_os = "macos")))]
    unsafe {
        extern "C" {
            fn __clear_cache(begin: *mut u8, end: *mut u8);
        }
        __clear_cache(地, 地.add(长));
    }
    #[cfg(not(target_arch = "aarch64"))]
    {
        let _ = (地, 长);
    }
}

// ---------------------------------------------------------------------------
// 中间表示（IR）：一台「机器栈 + 槽」的小栈机
// ---------------------------------------------------------------------------

/// 二元运算。⚠️ 没有 `**`（要快速幂）。
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub(super) enum 运算 {
    加,
    减,
    乘,
    /// **真除法**：基石里整数 `/` 也出浮点（`7 / 2 == 3.5`），所以它**永远是浮点运算**
    除法,
    /// 向下取整的整除（`-7 // 3 == -3`）—— 只有整数版
    整除,
    /// 向下取整的取模（`-7 % 3 == 2`）—— 只有整数版
    取模,
}

/// 一个槽 / 一个中间值是**整数**还是**浮点**（M183）。
///
/// 为什么必须在编译期定死：整数的加法是 `add rax, rdx` + `jo`，浮点的是
/// `addsd xmm4, xmm5` —— 两条完全不同的机器码，靠运行时判断就没意义了。
#[derive(Clone, Copy, PartialEq, Eq, Debug, Hash)]
pub enum 类型 {
    整数,
    浮点,
    /// **引用**（M294 原型）：这个槽里装的是「一个列表」，机器码里只存它在
    /// [`引用表`] 里的**位置**（下标），真正的东西（`Rc<RefCell<Vec<Val>>>`）
    /// 由宿主在整轮 `跑` 期间保活。
    ///
    /// 🔴 为什么是「位置」而不是裸指针：指针要跟 `Rc` 的生命周期绑在一起，
    /// 而机器码里没有任何地方能表达「这块内存还有人看着」；位置 + 宿主保活
    /// 是唯一不需要引用计数的写法。
    引用,
    /// **文本槽**（M357）：寄存器里放 `*const 文本节点`（宿主/TLS 保活）。
    文本,
    /// **字典槽**（M357）：寄存器里放引用表位置（句柄 = `RefCell<Dict>`）。
    字典,
    /// **实例槽**（M357）：寄存器里放引用表位置（句柄 = `RefCell<Instance>`）。
    实例,
    /// **布尔**（M357，只活在类型栈 / 比较结果上，**不进槽表**）：
    /// `列表.追加(i % 2 == 0)` 这种把比较结果直接追加的形状。
    布尔,
    /// **编译期占位**（只在类型栈里出现，**绝不进 `槽型`**）。
    ///
    /// 目前只有一处：`列表.追加(x)` 的 `LIST_APPEND` 在栈上留一个 `空`，
    /// 紧接着的 `STORE_LAST` 把它拿走。
    /// 🔴 不给它一个独立形态的话，`x = 列表.追加(1)` 这种（真的会编出来的）
    /// 写法会把「空」当成整数 `0` 存进槽 —— **静默算错**。
    占位,
}

/// M357：JIT 文本值（指向堆上 `文本节点`；哥个槽/常量/临时各自独立，避免别名）。
///
/// `s` 是当前字节（带容量，追加可原地复用）；`n` 是字符数缓存（长度 O(1)）。
#[repr(C)]
pub struct 文本节点 {
    pub s: String,
    pub n: usize,
    /// M357：ASCII 缓存（0 未知 / 1 全 ASCII / 2 含非 ASCII）。
    /// `文本_下标` / `文本_切片` 命中 ASCII 后直接按字节切，O(1)，
    /// 不再每次 `chars().nth()` 线性扫描（长文本下标会退化成 O(n)）。
    pub ascii: std::cell::Cell<u8>,
}

impl 文本节点 {
    pub fn 新(s: String, n: usize) -> Self {
        let a = if s.is_ascii() { 1 } else { 2 };
        Self { s, n, ascii: std::cell::Cell::new(a) }
    }
    pub fn 空() -> Self {
        Self { s: String::new(), n: 0, ascii: std::cell::Cell::new(1) }
    }
    #[inline]
    pub fn 是ascii(&self) -> bool {
        let c = self.ascii.get();
        if c != 0 {
            return c == 1;
        }
        let r = self.s.is_ascii();
        self.ascii.set(if r { 1 } else { 2 });
        r
    }
    #[inline]
    pub fn 置ascii(&self, v: bool) {
        self.ascii.set(if v { 1 } else { 2 });
    }
}

/// M357：引用表常量区的一项（`方案.常量项` / `已编.常量项()`）。
///
/// 常量区占引用表前 `K` 个位置；宿主在进机器码前按这个表填指针：
/// - `文本(s)`：新建独立 `文本节点`（初值 `s`），占一个位置；
/// - `文本槽`：空的 `文本节点` 草稿箱（给「某条创建文本的指令」当结果）；
/// - `实例字段`：占位（宿主按 `方案.实例方法` 解析出字段名后填 `*const JStr`）。
#[derive(Clone)]
pub enum 常量项 {
    文本(String),
    文本槽,
    实例字段,
}

/// M357：一条 `CALLM_GG` / `CALLM_FF` 实例方法调用的编译期计划。
#[derive(Clone)]
pub struct 实例方法点 {
    /// 接收者所在槽的寄存器编号（= 槽表下标；宿主按它找 `实例值`）。
    pub 槽号: usize,
    /// 要解析的方法名（如「取」）。
    pub 方法名: String,
    /// 解析出的字段名指针放进引用表哪一个位置。
    pub 常量位: usize,
}

/// M357：`文本追加槽` 右边源（常量或槽）。
#[derive(Clone, Copy, Debug)]
pub(super) enum 文本源 {
    常(u16),
    槽(u8),
}

/// 比较。顺序与字节码的 `CMPOP_*` 一致。
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub(super) enum 比较 {
    等,
    不等,
    小于,
    大于,
    小于等,
    大于等,
}

/// 一个操作数：某个槽寄存器，或者一个字面量。
#[derive(Clone, Copy, Debug)]
pub(super) enum 源 {
    槽(u8),
    数(i64),
}

/// IR 指令。
///
/// 设计口径：**跟字节码同构，但不含 `Val` / 宿主**。栈就是真的机器栈
/// （`push` / `pop`），所以「任意嵌套表达式」不需要寄存器分配。
///
/// 两条**融合**形态（`算存` / `比跳`）是给常见语句走的捷径：它们不碰栈，
/// 实测比栈式快一倍（5000 万次累加 118 ms → 59 ms）。融合由 [`压扁`] 做，
/// 坏了也只影响快慢，不影响语义。
#[derive(Clone, Copy, Debug)]
pub(super) enum 指令 {
    /// 打一个标签（落点）
    标(u16),
    /// 无条件跳
    跳(u16),
    /// 弹出栈顶，为 0 就跳（`如果` 的「假则跳」）
    零跳(u16),
    /// 弹出栈顶，非 0 就跳
    非零跳(u16),
    /// `遍历`：索引 ≥ 个数就跳（走正常出口）
    越界跳(u16),
    /// 把槽推进栈
    压槽(u8),
    /// 把整数字面量推进栈
    压数(i64),
    /// 把浮点字面量推进栈（`f64::to_bits` 的 64 位原样压进去）
    压浮点(u64),
    /// `遍历`：把「当前索引处的元素」推进栈
    压元素,
    /// `遍历`：索引 + 1
    步进,
    /// 弹出两个、算一下、把结果推回去
    ///
    /// `左转` / `右转`：这一侧的操作数是不是**整数要转成浮点**（混合运算）。
    /// 转换在机器码里做（`cvtsi2sd`），所以 IR 不用插额外的「转浮点」指令。
    二元 {
        运算: 运算,
        类型: 类型,
        左转: bool,
        右转: bool,
    },
    /// 弹出、取负、推回
    取负,
    /// 弹出、取负（浮点：`xorpd` 翻符号位）、推回
    取负浮点,
    /// 弹出、存进槽
    存槽(u8),
    /// 弹出、扔掉（表达式语句多余的值）
    丢弃,
    /// 弹出两个比较，把 `0` / `1` 推回栈
    ///
    /// 浮点的比较**不能**直接 `setcc`：`ucomisd` 在 NaN 上置 `PF=1`，而
    /// `sete`/`setb` 会把「无序」当成相等/小于。后端会按比较码补 `setnp`
    /// （`==` / `<` / `<=`）或 `setp`（`!=`）。见 `x86_64::发浮点比`。
    比压 {
        比较: 比较,
        类型: 类型,
        左转: bool,
        右转: bool,
    },
    /// `槽 = 左 <运算> 右` —— 不碰栈
    算存(源, 运算, 源, u8),
    /// `左 <比较> 右` 为**假**时跳（不碰栈）
    比跳(源, 比较, 源, u16),
    /// `左 <比较> 右` 为**真**时跳（不碰栈）
    比真跳(源, 比较, 源, u16),
    /// **下标读**（M294 / M336）：`容器[索引]`，结果压栈。
    ///
    /// 栈上是「引用位置 + 索引」，机器码去 [`引用表`] 取出句柄、调
    /// [`读元素整数`] / [`读元素浮点`] 帮一次忙。**越界 / 负下标越界 /
    /// 元素类型与编译期不一致 ⇒ 去优化**（解释器会从抬头重跑，并给出它自己
    /// 那套报错 —— 报错文案不许在这里重写一遍）。
    ///
    /// `浮点`：编译期从「这个列表槽当前装的是浮点元素」推断的（M336）；
    /// 列表都是空 / 混合 / 其它类型时按整数编（读到浮点会让帮手返回 1 ⇒ 去优化，
    /// 保持 M294 的语义：混合列表退回解释器，不会把整数当浮点位模式算）。
    取元素 {
        浮点: bool,
    },
    /// **追加**（M294）：`容器.追加(值)`，值是栈顶，下面是引用位置。
    ///
    /// 立刻真的改那个列表（不是缓一缓）—— 所以**去优化时必须回滚**
    /// （见 [`已编::回滚追加`]）。
    追加元素 {
        /// 值是不是浮点（`Val::Float`）：栈上只有位模式，得告诉帮手怎么装箱。
        浮点: bool,
    },
    /// **下标写**（M323）：`容器[索引] = 值`，栈上是「引用位置 + 索引 + 值」。
    ///
    /// 立刻真的改那个列表（与 `追加元素` 一样）—— 去优化时宿主按
    /// [`已编::回滚写入`] 把列表恢复成进循环前的快照。
    /// 越界 / 负下标越界 / 非整数索引 ⇒ 去优化（解释器重跑并给出它自己的报错）。
    存元素 {
        /// 值是不是浮点（`Val::Float`）
        浮点: bool,
    },
    /// **下标写·槽直给**（M323）：给 `SETITEM_FF/GG` 用 —— 容器与索引都是槽，
    /// 机器码直接从槽寄存器取（栈上只有值，省掉两次压栈）。
    存元素槽 {
        容器: u8,
        索引: u8,
        浮点: bool,
    },
    /// **`长度(列表)` 内建**（M323）：栈上是「引用位置」，弹掉压回列表长度。
    取长度,
    /// **真方法调用白名单**（M323）：`列表.计数(x)` / `列表.索引(x)`。
    /// 栈上是「引用位置 + 实参」，弹掉压回整数结果（`索引` 找不到就去优化）。
    方法元素 {
        方法: 内建方法,
        浮点: bool,
    },
    // ---- M357：文本 / 字典 / 实例引用快路径 ----
    /// 压入常量区的文本指针（`[r12 + pos*8]`）。
    压文本常(u16),
    /// 栈顶两文本拼接 → 写入常量区 `dst` 草稿箱，压回该指针。
    文本拼接 { dst: u16 },
    /// 槽 = 槽 + 源（**原地追加**，快路径；槽寄存器不变）。
    文本追加槽 { 槽: u8, 源: 文本源 },
    /// 栈：[文本指针, 下标] → 下标字符写入 `dst` 草稿箱并压回（越界去优化）。
    取文本下标 { dst: u16 },
    /// 栈：[文本指针, 起, 止] → 切片写入 `dst` 草稿箱并压回。
    切片文本 { dst: u16 },
    /// 栈顶文本指针 → 字符数（整数）。
    文本长度,
    /// 栈：[文本, 文本] → 比较结果 0/1。
    比文本 { 比较: 比较 },
    /// 字典整数键写入（通用形态）：栈：[字典位置, 键, 值]。
    存字典 { 浮点: bool },
    /// 字典整数键写入（槽直给）：栈：[值]，容器/键来自槽。
    存字典槽 { 容器: u8, 索引: u8, 浮点: bool },
    /// 字典整数键读：栈：[字典位置, 键] → 整数。
    取字典整数,
    /// `长度(字典)`：栈：[字典位置] → 整数。
    取长度字典,
    /// 实例简单 getter 内联：直接读实例字段到整数（栈空→压结果）。
    实例读字段 { 槽: u8, 名位: u16 },
    /// 栈顶整数 → 写成文本节点（`文本(i)` 内建；结果写入常量区 `dst` 并压回指针）。
    整数转文本 { dst: u16 },
    /// 追加布尔（栈：[引用位置, 0/1]）。
    追加元素布尔,
    /// 追加文本（栈：[引用位置, 文本指针]）。
    追加元素文本,
    /// 切片并取字符数（`长度(文本[起:止])` 融合）：栈 [文本,起,止] → 整数。
    切片文本长度,
    /// 文本下标并取长度（`长度(文本[i])` 融合）：栈 [文本,下标] → 1（越界去优化）。
    文本下标长度,
}

/// **M323**：JIT 认识的白名单方法（都收 1 个整数/浮点实参、返回整数）。
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub(super) enum 内建方法 {
    计数,
    索引,
}

// 保留标签：每个后端都认这几号，IR 里的跳转指向它们。
/// 循环头（`当` 的条件 / `遍历` 的「查个数 + 取元素」）
pub(super) const 标头: u16 = 0;
/// 正常出口（跑完整个循环）
pub(super) const 标出: u16 = 1;
/// 去优化（不写回，交回解释器重跑）
pub(super) const 标优: u16 = 2;
/// `中断` 出口（跳过循环剩下的部分，但**要写回**）
pub(super) const 标断: u16 = 3;
/// `继续` 的落点（`遍历` 要在这儿做「索引 + 1」）
pub(super) const 标续: u16 = 4;
/// 字节码下标用的标签从这一号起：`标签基 + (ip - 起)`
pub(super) const 标签基: u16 = 8;

/// 一个变量槽到底在哪儿。
///
/// 函数里的变量是**局部槽**（`LOAD_FAST`），**模块顶层**的是**全局槽**
/// （`LOAD_GLOBAL`）—— 脚本和示例里的循环大多写在顶层，只认局部的话 JIT
/// 对它们一点用都没有。
#[derive(Clone, Copy, PartialEq, Eq, Debug, Hash)]
pub enum 槽位 {
    局部(usize),
    全局(usize),
    /// **只活在机器码里**的临时槽（M191，内联小函数时用来存实参）。
    ///
    /// 🔴 它不对应任何 VM 变量：运行期**既不读也不写回**（`试jit` 的取值循环与
    /// `写回jit槽` 都要跳过）。混进写回就是把一个凭空的值塞进用户的变量。
    临时(usize),
}

/// 一个能编的循环。
pub(super) struct 方案 {
    指令们: Vec<指令>,
    /// 用到的槽（顺序 = 机器寄存器 r8/r9/r10/r11/r13/r14/r15 的顺序）。
    槽们: Vec<槽位>,
    /// 正常跑完时解释器接着跑的 ip。
    出口: usize,
    /// `中断` 时解释器跳到的 ip（`当` = 出口；`遍历` = `SETUP_LOOP.b` 的清理块）。
    中断口: usize,
    /// 是不是 `遍历` 循环（决定要不要摊平元素、要不要弹迭代器）。
    是遍历: bool,
    /// 每个槽的类型（顺序与 `槽们` 一致）。
    槽型: Vec<类型>,
    /// 标签总数（后端据此建表）。
    标数: usize,
    /// **内联调用点**：`(全局槽号, 编译期绑定的函数 id)`（M191）。
    /// 运行期每次进循环前要核对 `globals[k]` 仍指向那个函数 ——
    /// 基石里函数是值，能被重新赋值，换掉了就必须退回解释器
    /// （否则算出来的东西完全不对，而且**不会报错**）。
    调用点: Vec<(usize, usize)>,
    /// 用到了引用槽没有（M294）。后端据此决定要不要多保存一个「引用表指针」。
    有引用: bool,
    /// 这个循环**追加过**东西（M294）。两处用：
    /// ① 去优化时宿主先把引用表的列表截回进循环前的长度（不然重跑会多出来）；
    /// ② 跑完之后最后一条语句的值是 `空`，宿主据此把 `last_value` 置空。
    ///
    /// ⚠️ 保守到「追加过就快照**全部**引用」：循环体里能做的只有读元素 + 追加，
    /// 没被追加的那些列表这一轮根本没变，截回去是个空操作。
    有追加: bool,
    /// **M323**：这个循环对某个引用槽做过下标写 —— 去优化时要按进循环前的
    /// 快照把列表恢复（`快照写入` / `回滚写入`）。
    有写入: bool,
    /// **M323**：循环里用到的内建名（`长度`）的全局槽号 —— 每次进 JIT 前
    /// 核对它仍没有被用户变量遮蔽（与内联点的单态守卫同一条规矩）。
    内置点: Vec<usize>,
    文本内置点: Vec<usize>,
    /// **M336**：`遍历` 的元素类型（整数 / 浮点）。宿主据此摊平元素缓冲：
    /// 整数放原值、浮点放 `f64::to_bits()`（两种都是 8 字节，机器码的
    /// `压元素` 原样读 8 字节）；非 `遍历` 循环恒为 `整数`。
    遍历元素: 类型,
    /// M357：遍历只计数（循环变量从未被读）—— 元素缓冲只有 `[个数]`，无需摊平。
    只计数: bool,
    /// M357：引用表常量区（见 `常量项`）。
    常量项: Vec<常量项>,
    /// M357：实例方法调用点（宿主解析 getter 字段名）。
    实例方法: Vec<实例方法点>,
    /// M357：字典写不需要撤销日志（循环里没有任何字典读 ⇒ 去优化重跑幂等）。
    省字典撤销: bool,
}

/// 寄存器编号 ↔ 槽：同一个槽出现多次时复用同一个寄存器。
#[derive(Default)]
struct 分配 {
    表: Vec<槽位>,
}

impl 分配 {
    /// 给一个槽分配寄存器。
    ///
    /// **M323**：整数 / 引用槽从 4 个扩到 **7 个**（`r8`–`r11` + callee-saved 的
    /// `r13`–`r15`）；浮点槽仍只 4 个（`xmm0`–`xmm3`，Windows 的 `xmm6`–`xmm15`
    /// 是 callee-saved，不碰）。浮点槽拿不到前 4 个位置就给 `None`（宁可走解释器）。
    fn 取(&mut self, 槽: 槽位, 浮点: bool) -> Option<u8> {
        if let Some(i) = self.表.iter().position(|x| *x == 槽) {
            return Some(i as u8);
        }
        if 浮点 {
            if self.表.len() >= 4 {
                return None;
            }
        } else if self.表.len() >= 7 {
            return None;
        }
        self.表.push(槽);
        Some(self.表.len() as u8 - 1)
    }
}

fn 取整(常量们: &[Val], 下标: i64) -> Option<i64> {
    match 常量们.get(usize::try_from(下标).ok()?) {
        // `i64` 装不下就不能编：机器码只做 64 位算术，而那部分由解释器负责。
        Some(Val::Int(v)) => i64::try_from(v.get()).ok(),
        _ => None,
    }
}

/// 字节码里的二元运算码 → IR 的运算（`/` 与 `**` 不认）。
fn 认运算(码: i64) -> Option<运算> {
    match 码 {
        0 => Some(运算::加),
        1 => Some(运算::减),
        2 => Some(运算::乘),
        // ⚠️ `/` 在基石里**出浮点**（`7 / 2 == 3.5`），所以它只在浮点域里编
        3 => Some(运算::除法),
        4 => Some(运算::整除),
        5 => Some(运算::取模),
        _ => None,
    }
}

fn 认比较(码: i64) -> Option<比较> {
    match 码 {
        0 => Some(比较::等),
        1 => Some(比较::不等),
        2 => Some(比较::小于),
        3 => Some(比较::大于),
        4 => Some(比较::小于等),
        5 => Some(比较::大于等),
        _ => None,
    }
}

/// 把字节码 ip 映射成标签号。
///
/// - 跳出循环范围（`>` 终）⇒ 正常出口；
/// - `遍历` 的清理块 ⇒ `中断` 出口；
/// - 循环范围内 ⇒ `标签基 + (ip - 起)`；
/// - 其余（比如跳进别的循环、跳到函数开头）⇒ `None`（这个循环不编）。
fn 标号(ip: usize, 起: usize, 终: usize, 遍历: bool, 中断口: usize) -> Option<u16> {
    if ip > 终 {
        return Some(标出);
    }
    if 遍历 && ip == 中断口 {
        return Some(标断);
    }
    if ip >= 起 {
        return Some(标签基 + (ip - 起) as u16);
    }
    None
}

/// 尝试把 `[起, 终]` 认成一个能编的循环。认不出来就给 **为什么**。
///
/// `终` 是那条回跳 `JUMP` 的下标（含）；`起` 是它跳回去的抬头。
///
/// 📌 返回理由而不是 `None`：`JISHI_JIT=调试` 要能告诉用户「这个循环为什么没编」
/// ——「没变快」是 JIT 最难查的一类问题，光说「不支持」等于没说。
/// 前端的定型状态：**操作数栈上每一格是什么类型** + 每个槽定成什么类型。
///
/// 为什么要「栈型」：`i + 2.5` 里 `i` 是整数槽，得在机器码里 `cvtsi2sd` 转一下。
/// 光看槽的类型不够 —— 决定一条运算是什么类型的，是**它的两个操作数**。
#[derive(Clone, Copy)]
struct 栈格 {
    型: 类型,
    /// 若这一格是引用槽（装列表的变量），记下编译期推断的元素类型（M336）。
    /// 下标读靠它决定调「读整数」还是「读浮点」帮手。
    引用元素: Option<类型>,
    /// M357：这一格的文本是不是**新造出来的**（贴文本拼接/下标/切片的结果）。
    /// 只有新鲜结果才允许存进文本槽（防止两个槽共享同一块 `文本节点`，
    /// 那样原地追加会串改另一个变量）。
    新鲜: bool,
}

struct 前端 {
    出: Vec<指令>,
    栈: Vec<栈格>,
    槽型: HashMap<槽位, 类型>,
    /// M336：引用槽 → 元素类型（编译期按列表当前内容推断）。
    元素型: HashMap<槽位, 类型>,
    分配: 分配,
    /// M357：引用表常量区（文本常量 / 文本草稿箱 / 实例字段名占位）。
    常量项: Vec<常量项>,
    /// M357：实例方法调用点（按发现顺序）。
    实例方法: Vec<实例方法点>,
    /// M357：本循环里创建文本的指令各自的草稿箱位置（由 `文本槽` 增长）。
    文本槽数: u32,
}

impl 前端 {
    fn 压(&mut self, t: 类型) {
        self.栈.push(栈格 { 型: t, 引用元素: None, 新鲜: false });
    }
    fn 压新鲜(&mut self, t: 类型) {
        self.栈.push(栈格 { 型: t, 引用元素: None, 新鲜: true });
    }
    /// 压一个引用槽：带上它的元素类型（M336）。
    fn 压引用(&mut self, 位: 槽位) {
        let e = self.元素型.get(&位).copied().unwrap_or(类型::整数);
        self.栈.push(栈格 { 型: 类型::引用, 引用元素: Some(e), 新鲜: false });
    }
    fn 弹(&mut self) -> Option<类型> {
        self.栈.pop().map(|x| x.型)
    }
    /// 弹一格，连引用元素类型一起给（`GET_ITEM` 用）。
    fn 弹带元素(&mut self) -> Option<(类型, Option<类型>)> {
        self.栈.pop().map(|x| (x.型, x.引用元素))
    }
    fn 弹格(&mut self) -> Option<栈格> {
        self.栈.pop()
    }
    /// M357：新分一个「文本常量」位置（不合并；每个使用点独立节点）。
    fn 新文本常量(&mut self, s: &str) -> u16 {
        let p = self.常量项.len() as u16;
        self.常量项.push(常量项::文本(s.to_string()));
        p
    }
    /// M357：新分一个「文本结果草稿箱」位置。
    fn 新文本槽(&mut self) -> u16 {
        let p = self.常量项.len() as u16;
        self.常量项.push(常量项::文本槽);
        self.文本槽数 += 1;
        p
    }
    fn 取槽(&mut self, 位: 槽位) -> Result<u8, &'static str> {
        let 浮 = self.槽型.get(&位) == Some(&类型::浮点);
        self.分配.取(位, 浮).ok_or(if 浮 {
            "这个循环用了超过 4 个浮点变量"
        } else {
            "这个循环用了超过 7 个变量"
        })
    }
    /// 给一个槽定类型。**同一个槽在一个循环里只许一种类型** ——
    /// 一会儿整数一会儿浮点，机器码里那个寄存器就没法选了。
    fn 定槽(&mut self, 位: 槽位, t: 类型) -> Result<(), &'static str> {
        match self.槽型.get(&位) {
            Some(旧) if *旧 != t => {
                Err("同一个变量在循环里换了类型（整数 ↔ 浮点）—— 这种循环交给解释器")
            }
            _ => {
                self.槽型.insert(位, t);
                Ok(())
            }
        }
    }
}

/// 把 `[起, 终]` 里**引用到的**槽都找出来（`LOAD_*` / `STORE_*`）。
///
/// 用来给前端「喂类型提示」：编译要发生在类型守卫之前，而槽的类型只有运行时
/// 才知道（`令 s = 0.0` 写在循环外面）。所以先在宿主那边把当前值的类型扫出来，
/// 再带着提示去编译；真进 JIT 之前由守卫**逐槽核对**，不一致就不进。
pub fn 扫槽(ins: &[crate::Instr], 起: usize, 终: usize) -> Vec<槽位> {
    let mut 出: Vec<槽位> = Vec::new();
    let mut 加 = |位: 槽位| {
        if !出.contains(&位) {
            出.push(位)
        }
    };
    for x in ins.get(起..终).unwrap_or(&[]) {
        match x.op {
            op::LOAD_FAST | op::STORE_FAST if x.a >= 0 => 加(槽位::局部(x.a as usize)),
            op::LOAD_GLOBAL | op::STORE_GLOBAL if x.a >= 0 => 加(槽位::全局(x.a as usize)),
            // **M323**：超指令把槽号藏在 a/b 里（`SETITEM_FF/GG` 的容器槽就只在
            // 这里出现一次）—— 不扫它们，装列表的变量拿不到「引用」提示，
            // 循环会以「默认整数」去编然后被拒（症状：`数们[i] = x` 编不了）。
            op::BIN_FF => {
                if x.a >= 0 { 加(槽位::局部(x.a as usize)); }
                if x.b >= 0 { 加(槽位::局部(x.b as usize)); }
            }
            op::BIN_GG => {
                if x.a >= 0 { 加(槽位::全局(x.a as usize)); }
                if x.b >= 0 { 加(槽位::全局(x.b as usize)); }
            }
            op::BIN_FC if x.a >= 0 => 加(槽位::局部(x.a as usize)),
            op::BIN_GC if x.a >= 0 => 加(槽位::全局(x.a as usize)),
            op::SETITEM_FF => {
                if x.a >= 0 { 加(槽位::局部(x.a as usize)); }
                if x.b >= 0 { 加(槽位::局部(x.b as usize)); }
            }
            op::SETITEM_GG => {
                if x.a >= 0 { 加(槽位::全局(x.a as usize)); }
                if x.b >= 0 { 加(槽位::全局(x.b as usize)); }
            }
            op::CALLM_GG if x.a >= 0 => 加(槽位::全局(x.a as usize)),
            op::CALLM_FF if x.a >= 0 => 加(槽位::局部(x.a as usize)),
            _ => {}
        }
    }
    出
}

/// 尝试把 `[起, 终]` 认成一个能编的循环。认不出来就给 **为什么**。
///
/// `提示` = 这些槽**当前值的类型**（宿主在编译前扫的）。没提示到的槽按整数算
/// —— 真值若是浮点，守卫会拒掉（宁可走解释器，不许编错）。
/// 一个「可以内联进循环体」的小函数（M191）。
///
/// 只在**编译期**用：`认循环` 把它的步们直接展开成 IR，机器码里既没有 `call`
/// 也没有帧 —— 这是「函数调用密集」那个场景唯一能快到 1.5x 的办法
/// （真发一条调用要建帧、存参、判溢出、返回，比 CPython 的特化调用还贵）。
pub struct 内联体 {
    /// 编译期绑定的那个函数的 `Func.id` —— 运行期守卫拿它比
    /// 「`globals[k]` 还是不是同一个函数」。
    pub 函数id: usize,
    参数数: usize,
    步们: Vec<内联步>,
}

impl 内联体 {
    /// 形参个数（`认循环` 要拿它核对 `CALL` 的实参个数）。
    pub fn 参数数(&self) -> usize {
        self.参数数
    }
}

/// 内联体里的一步：跟 IR 的「压多少、算什么」一一对应。
#[derive(Clone, Copy)]
enum 内联步 {
    参(usize),
    数(i64),
    算(运算),
    /// M358：把栈顶存进局部槽（`令 y = ...` 的 `STORE_FAST`；槽号在临时槽表里
    /// 与形参共用 0..N）。
    存(usize),
    丢,
}

/// 认一个函数能不能**原地内联**（M191 的第一道闸）。
///
/// ## 只认什么
///
/// 形态必须是「**一条 `返回 <纯表达式>`**」：
///
/// ```text
/// LOAD_FAST/LOAD_CONST …   ← 只允许压操作数（参数 / 整数常量）
/// BIN_OP {+ - * // %}      ← 只允许四则（不含 `/`，它在基石里出浮点）
/// RETURN
/// ```
///
/// 参数最多 **2** 个（每个占一个临时槽；槽寄存器 M323 起有 7 个，但循环自己
/// 还要用掉一两个，内联保持窄口径不动）。
///
/// ## 为什么这么窄
///
/// 内联是**把别人的字节码搬进自己的帧**，搬进来的每一条都得能在这台栈机上表达。
/// 只要出现 `STORE_FAST`（有局部变量）、跳转（有分支）、`CALL`（嵌套调用）、
/// 属性/下标（要动堆），就得先解决「槽分配 / 标签重编号 / 堆屏障」——
/// 那是另一站的事。**认不出来就不编**，退回解释器，语义一点不变。
pub fn 可内联(
    指令们: &[crate::Instr],
    常量们: &[Val],
    参数数: usize,
    函数id: usize,
) -> Option<内联体> {
    if 参数数 == 0 || 参数数 > 2 {
        return None;
    }
    let 码 = 有效指令(指令们, 常量们);
    if 码.len() < 2 || 码.last()?.op != op::RETURN {
        return None;
    }
    let mut 步们 = Vec::with_capacity(码.len() - 1);
    let mut 深度: i32 = 0;
    for x in &码[..码.len() - 1] {
        match x.op {
            op::LOAD_FAST => {
                let i = usize::try_from(x.a).ok()?;
                // M358：局部变量/形参都映射到临时槽（槽号必须装得进临时槽表）。
                if i >= 16 {
                    return None;
                }
                步们.push(内联步::参(i));
                深度 += 1;
            }
            op::STORE_FAST => {
                let i = usize::try_from(x.a).ok()?;
                if i >= 16 || 深度 < 1 {
                    return None;
                }
                步们.push(内联步::存(i));
                深度 -= 1;
            }
            op::POP_TOP => {
                if 深度 < 1 {
                    return None;
                }
                步们.push(内联步::丢);
                深度 -= 1;
            }
            op::LOAD_CONST => {
                let v = 取整(常量们, x.a)?;
                if v < i32::MIN as i64 || v > i32::MAX as i64 {
                    // 常量太大要 movz+movk 四条；理论上能编，但这一版不收
                    return None;
                }
                步们.push(内联步::数(v));
                深度 += 1;
            }
            op::BIN_OP => {
                // 只认整数四则：`/` 在基石里是浮点运算，`//` `%` 是整数
                let 算 = 认运算(x.a)?;
                if 算 == 运算::除法 {
                    return None;
                }
                if 深度 < 2 {
                    return None;
                }
                步们.push(内联步::算(算));
                深度 -= 1;
            }
            // **M247 超指令**：等价展开成「两个操作数 + 算」三步。
            // ⚠️ 展开在**识别阶段**做（而不是编译前重写字节码）——
            //    `函数方案` 里的 `出口`/`中断口`/`调用点` 都是**原字节码下标**，
            //    一旦重写数组长度，那些下标全对不上。
            op::BIN_FF => {
                let i = usize::try_from(x.a).ok()?;
                let j = usize::try_from(x.b).ok()?;
                if i >= 16 || j >= 16 {
                    return None;
                }
                let 算 = 认运算(x.c)?;
                if 算 == 运算::除法 {
                    return None;
                }
                步们.push(内联步::参(i));
                步们.push(内联步::参(j));
                步们.push(内联步::算(算));
                深度 += 1;                  // 压 2 弹 1
            }
            op::BIN_FC => {
                let i = usize::try_from(x.a).ok()?;
                if i >= 16 {
                    return None;
                }
                let v = 取整(常量们, x.b)?;
                if v < i32::MIN as i64 || v > i32::MAX as i64 {
                    return None;
                }
                let 算 = 认运算(x.c)?;
                if 算 == 运算::除法 {
                    return None;
                }
                步们.push(内联步::参(i));
                步们.push(内联步::数(v));
                步们.push(内联步::算(算));
                深度 += 1;
            }
            _ => return None,
        }
    }
    if 深度 != 1 {
        return None; // 返回值之外还有半截表达式 / 根本没返回值
    }
    // M358：内联体也要有上限（短小函数才摊得薄，正好铺回函数级 JIT 的 800 指令大函数）。
    if 步们.len() > 64 {
        return None;
    }
    Some(内联体 { 函数id, 参数数, 步们 })
}

/// `LOAD_FAST` 那一段的等价动作（`认循环` 与超指令共用）。
fn 压局部(前: &mut 前端, a: i64) -> Result<(), &'static str> {
    if a < 0 {
        return Err("变量槽下标是负数");
    }
    let 位 = 槽位::局部(a as usize);
    let t = 前.槽型.get(&位).copied().unwrap_or(类型::整数);
    let k = 前.取槽(位)?;
    前.出.push(指令::压槽(k));
    if t == 类型::引用 {
        前.压引用(位);
    } else {
        前.压(t);
    }
    Ok(())
}

/// `LOAD_GLOBAL` 那一段的等价动作（`认循环` 与顶层超指令共用，M247 扩展）。
///
/// ⚠️ 与 `压局部` 的唯一差别：槽位是 `槽位::全局(名字下标)`，
/// 取到的寄存器编号之后完全一样（全局和局部共用一张槽位表）。
fn 压全局(前: &mut 前端, a: i64) -> Result<(), &'static str> {
    if a < 0 {
        return Err("全局名字下标是负数");
    }
    let 位 = 槽位::全局(a as usize);
    let t = 前.槽型.get(&位).copied().unwrap_or(类型::整数);
    let k = 前.取槽(位)?;
    前.出.push(指令::压槽(k));
    if t == 类型::引用 {
        前.压引用(位);
    } else {
        前.压(t);
    }
    Ok(())
}

/// `LOAD_CONST` 那一段的等价动作（`认循环` 与超指令共用）。
fn 压常量(前: &mut 前端, 常量们: &[Val], a: i64) -> Result<(), &'static str> {
    let c = 常量们
        .get(usize::try_from(a).map_err(|_| "常量下标是负数")?)
        .ok_or("常量下标越界")?;
    match c {
        Val::Int(v) => {
            let v = i64::try_from(v.get()).map_err(|_| "常量不是 i64 范围内的整数")?;
            前.出.push(指令::压数(v));
            前.压(类型::整数);
        }
        Val::Float(f) => {
            前.出.push(指令::压浮点(f.to_bits()));
            前.压(类型::浮点);
        }
        // M357：文本常量 → 分配引用表常量区位置，压它的指针
        Val::Str(st) => {
            let pos = 前.新文本常量(st.as_str());
            前.出.push(指令::压文本常(pos));
            前.压(类型::文本);
        }
        _ => return Err("常量不是整数、浮点或文本（精确小数 / 空 都不编）"),
    }
    Ok(())
}

/// `BIN_OP` 那一段的等价动作（`认循环` 与超指令共用）。
///
/// 🔴 抽出来是因为超指令要复用它 —— 复制一遍的话，以后改「浮点 `/` 的规则」
/// 就会只改一处，两边悄悄分叉。
fn 二元步(前: &mut 前端, 码: i64) -> Result<(), &'static str> {
    let 右格 = 前.弹格().ok_or("二元运算前面栈不够深")?;
    let 左格 = 前.弹格().ok_or("二元运算前面栈不够深")?;
    let (右, 左) = (右格.型, 左格.型);
    let 算 = 认运算(码).ok_or("运算不支持（只编 + - * / // %）")?;
    if 左 == 类型::布尔 || 右 == 类型::布尔 {
        return Err("布尔值不参与算术");
    }
    if 左 == 类型::文本 || 右 == 类型::文本 {
        if 左 == 类型::文本 && 右 == 类型::文本 && 算 == 运算::加 {
            let dst = 前.新文本槽();
            前.出.push(指令::文本拼接 { dst });
            前.压新鲜(类型::文本);
            return Ok(());
        }
        return Err("文本只支持 `+` 拼接（且两边都得是文本）");
    }
    if matches!(左, 类型::字典 | 类型::实例 | 类型::引用)
        || matches!(右, 类型::字典 | 类型::实例 | 类型::引用)
    {
        return Err("引用类型的二元运算这一版不编");
    }
    let 整侧 = 左 == 类型::整数 && 右 == 类型::整数;
    match 算 {
        // `/` 在基石里**总是浮点**（`7 / 2 == 3.5`）—— 两边是整数也要转
        运算::除法 => {
            前.出.push(指令::二元 {
                运算: 算,
                类型: 类型::浮点,
                左转: 左 == 类型::整数,
                右转: 右 == 类型::整数,
            });
            前.压(类型::浮点);
        }
        // `//` `%` 这一版只编整数（浮点要 floor / fmod，M183 不做）
        运算::整除 | 运算::取模 => {
            if !整侧 {
                return Err("浮点的 // 和 % 还没编（这一版只编浮点的 + - * /）");
            }
            前.出.push(指令::二元 {
                运算: 算,
                类型: 类型::整数,
                左转: false,
                右转: false,
            });
            前.压(类型::整数);
        }
        _ => {
            if 整侧 {
                前.出.push(指令::二元 {
                    运算: 算,
                    类型: 类型::整数,
                    左转: false,
                    右转: false,
                });
                前.压(类型::整数);
            } else {
                前.出.push(指令::二元 {
                    运算: 算,
                    类型: 类型::浮点,
                    左转: 左 == 类型::整数,
                    右转: 右 == 类型::整数,
                });
                前.压(类型::浮点);
            }
        }
    }
    Ok(())
}


/// M357：文本原地追加模式 —— `槽 = 槽 + 文本` 的下一条指令恰好是存回同一槽。
/// 返回 `Some((槽号, 源))` 时调用方发射 `文本追加槽` 并跳过两条指令。
fn 试文本追加(
    前: &mut 前端,
    ins: &[crate::Instr],
    是目标: &[bool],
    i: usize,
    起: usize,
    左位: 槽位,
    左型: 类型,
    源: 文本源,
) -> Result<Option<(u8, 文本源)>, &'static str> {
    if 左型 != 类型::文本 {
        return Ok(None);
    }
    let 根 = match 左位 {
        槽位::全局(a) => (op::STORE_GLOBAL, a),
        槽位::局部(a) => (op::STORE_FAST, a),
        槽位::临时(_) => return Ok(None),
    };
    let 下 = match ins.get(i + 1) {
        Some(x) => x,
        None => return Ok(None),
    };
    if 下.op != 根.0 || 下.a as usize != 根.1 {
        return Ok(None);
    }
    if 是目标.get(i + 1 - 起).copied().unwrap_or(true) {
        return Ok(None);
    }
    let k = 前.取槽(左位)?;
    Ok(Some((k, 源)))
}

fn 认循环(
    ins: &[crate::Instr],
    常量们: &[Val],
    names: &[String],
    names_base: usize,
    起: usize,
    终: usize,
    提示: &HashMap<槽位, 类型>,
    引用元素型: &HashMap<槽位, 类型>,
    遍历元素: 类型,
    内联表: &HashMap<usize, 内联体>,
) -> Result<方案, &'static str> {
    let 跳 = ins.get(终).ok_or("回跳那条指令越界")?;
    if 跳.op != op::JUMP || 跳.a < 0 || 跳.a as usize != 起 {
        return Err("这条回边不是跳回抬头的 JUMP");
    }
    if 终 <= 起 {
        return Err("循环只有一条回跳（空循环）");
    }
    let 首 = ins.get(起).ok_or("抬头越界")?;
    let 遍历 = 首.op == op::FOR_ITER;

    // **M336**：浮点槽在寄存器表里占 `xmm0`–`xmm3`（下标=槽编号，必须 <4）
    // ⇒ 先把**提示为浮点**且循环里确实用到的槽放到前 4 个位置，再按首次使用
    // 顺序排整数/引用槽。不这样做的话，`令 和 = 0.0` 这种变量若在循环体里
    // 第一个被使用（`STORE v` 先占 0 号、两个引用槽占 1/2、`k` 占 3、`目标`
    // 占 4 后才轮到 `和`）就会得到「超过 4 个浮点变量」的假拒绝 —— 其实只有
    // 两个浮点变量（DB 的浮点扫描正是 6 个槽 + 2 个浮点）。
    let mut 初始分配 = 分配::default();
    for 位 in 扫槽(ins, 起, 终) {
        if 提示.get(&位) == Some(&类型::浮点) {
            if 初始分配.表.len() >= 4 {
                return Err("这个循环用了超过 4 个浮点变量");
            }
            初始分配.表.push(位);
        }
    }
    let mut 前 = 前端 {
        出: Vec::new(),
        栈: Vec::new(),
        槽型: 提示.clone(),
        元素型: 引用元素型.clone(),
        分配: 初始分配,
        常量项: Vec::new(),
        实例方法: Vec::new(),
        文本槽数: 0,
    };
    let mut 出口: Option<usize> = None;
    let mut 有比较出口 = false;       // 出口必须来自「比较」——`当 真` 那种不编
    let mut 中断口: usize = 0;
    // M294：循环体里有没有**内部的**条件跳转（`如果` 那一类）。
    // 有它就不许 `列表.追加` —— 见 `STORE_LAST` / `末值为空` 的说明。
    let mut 有内部分支 = false;
    // M294：这个循环追加过东西没有（决定宿主跑完要不要把 `last_value` 置空）。
    let mut 有追加 = false;
    // M323：这个循环做过下标写没有（决定去优化时要不要按快照恢复列表）。
    let mut 有写入 = false;
    let mut i: usize;
    // 哪些 ip 是跳转落点（只有它们需要 `标`）
    let mut 是目标 = vec![false; 终 - 起 + 1];

    // 🔴 **只给「真的有人跳过去」的 ip 打标签**（M182 的第二个真 bug）。
    // 第一版给每条字节码都打，结果 `压扁` 的融合形态全失效 ——
    // 融合要求 `[取,取,运算,存槽]` **相邻**，中间插一个 `标` 就再也认不出来
    // （症状：正确但慢，5000 万次累加 58 ms 退到 131 ms）。
    是目标[0] = true;
    for k in 起..终 {
        let 目 = match ins.get(k) {
            Some(x) => match x.op {
                op::JUMP | op::POP_JUMP_IF_FALSE | op::POP_JUMP_IF_TRUE => x.a,
                _ => continue,
            },
            None => continue,
        };
        if 目 >= 0 && (目 as usize) <= 终 && (目 as usize) >= 起 {
            是目标[目 as usize - 起] = true;
        }
    }

    // 循环头的标签：`当` 的条件、`遍历` 的「查个数 + 取元素」，回跳都到这儿
    前.出.push(指令::标(标头));

    // M357：`遍历` 的循环变量在循环体里**从未被读** ⇒ 只计数（不摊平元素、
    // 不要求元素类型）：`遍历 v 在 列表：计数 = 计数 + 1` 这类常见形状可直接编，
    // 也覆盖文本/布尔元素的列表与 `遍历 字 在 文本`。
    let mut 只计数 = false;
    let mut 死槽位: Option<槽位> = None;
    if 遍历 {
        if let Some(首体) = ins.get(起 + 1) {
            let 候选 = match 首体.op {
                op::STORE_GLOBAL if 首体.a >= 0 => Some(槽位::全局(首体.a as usize)),
                op::STORE_FAST if 首体.a >= 0 => Some(槽位::局部(首体.a as usize)),
                _ => None,
            };
            if let Some(位) = 候选 {
                let 被读 = (起 + 2..终).any(|j| {
                    ins.get(j).map(|y| match y.op {
                        op::LOAD_GLOBAL | op::STORE_GLOBAL if y.a >= 0 => {
                            位 == 槽位::全局(y.a as usize) && y.op == op::LOAD_GLOBAL
                        }
                        op::LOAD_FAST | op::STORE_FAST if y.a >= 0 => {
                            位 == 槽位::局部(y.a as usize) && y.op == op::LOAD_FAST
                        }
                        op::BIN_GG => 位 == 槽位::全局(y.a as usize) || 位 == 槽位::全局(y.b as usize),
                        op::BIN_FF => 位 == 槽位::局部(y.a as usize) || 位 == 槽位::局部(y.b as usize),
                        op::BIN_GC => 位 == 槽位::全局(y.a as usize),
                        op::BIN_FC => 位 == 槽位::局部(y.a as usize),
                        _ => false,
                    }).unwrap_or(false)
                });
                if !被读 {
                    只计数 = true;
                    死槽位 = Some(位);
                }
            }
        }
    }

    if 遍历 {
        // `遍历` 的形状（见 `frontend/src/compiler.rs` 的 `c_for`）：
        //   GET_ITER / SETUP_LOOP <top> / top: FOR_ITER <exit> / STORE … / JUMP top
        //
        // ⚠️ 循环头**必须**在「查个数 + 取元素」之前：回跳回来要重新查一次，
        //    否则回跳就等于原地打转。
        let 设 = ins.get(起.checked_sub(1).ok_or("抬头在最前面，不可能是 遍历")?)
            .ok_or("抬头前面没有 SETUP_LOOP")?;
        if 设.op != op::SETUP_LOOP || 设.a < 0 || 设.a as usize != 起 {
            return Err("抬头前面不是指向它的 SETUP_LOOP（不是 遍历 循环）");
        }
        if 设.b < 0 {
            return Err("SETUP_LOOP 没带清理块（`中断` 无路可走）");
        }
        中断口 = 设.b as usize;
        let 出ip = usize::try_from(首.a).map_err(|_| "FOR_ITER 的出口是负数")?;
        if 出ip <= 终 {
            return Err("FOR_ITER 的出口在循环里面");
        }
        出口 = Some(出ip);
        前.出.push(指令::越界跳(标出));
        if 只计数 {
            // 只要个数（机器码不碰元素缓冲）；类型栈上占一个整数位给紧随的 STORE
            // 吃掉（不真发 `push 0`/`丢弃` 两条机器码 —— 嵌套遍历里每圈都执行）。
            前.压(类型::整数);
        } else {
            前.出.push(指令::压元素);
            // **M336**：元素类型由宿主在编译前按被遍历列表当前内容推断
            //（普通整数列表 → 整数；纯浮点列表 → 浮点；混合/未知按整数编、
            //  由守卫/摊平退回解释器）。
            前.压(遍历元素);
        }
        i = 起 + 1;
    } else {
        i = 起;
    }

    // M191：`LOAD_GLOBAL`（内联表点名）与它的 `CALL` 之间的握手。
    // 两条指令之间不能有别的动作 —— 有就说明这个「调用点」不是直接调用。
    let mut 待内联: Option<usize> = None;
    // **M323**：`LOAD_GLOBAL 长度`（内建）与它的 `CALL` 之间的握手；
    // 以及 `GET_ATTR 计数/索引` 与它的 `CALL` 之间的握手。
    // 三者在同一个位置只允许有一个（不支持嵌套/夹着别的调用）。
    let mut 待内建: Option<usize> = None;
    let mut 待方法: Option<内建方法> = None;
    // 内联点的全局槽号（运行期要核对 `globals[k]` 仍指向同一个函数 = 单态守卫）
    let mut 调用点: Vec<(usize, usize)> = Vec::new();
    // **M323**：用到 `长度` 内建的全局槽号（运行期核对没被用户变量遮蔽）
    let mut 内置点: Vec<usize> = Vec::new();
    let mut 文本内置点: Vec<usize> = Vec::new();
    let mut 待文本内建: Option<usize> = None;

    while i < 终 {
        if (待内联.is_some() || 待内建.is_some() || 待方法.is_some())
            && 是目标[i - 起]
        {
            return Err("调用参数中间有跳转落点（这种调用不编）");
        }
        if 是目标[i - 起] {
            前.出.push(指令::标(标签基 + (i - 起) as u16));
        }
        let x = ins.get(i).ok_or("循环体越界")?;
        // M357：死循环变量的 STORE：丢弃占位 0，不碰槽表
        if 只计数 {
            if let Some(位) = 死槽位 {
                let 是它 = match x.op {
                    op::STORE_GLOBAL => x.a >= 0 && 位 == 槽位::全局(x.a as usize),
                    op::STORE_FAST => x.a >= 0 && 位 == 槽位::局部(x.a as usize),
                    _ => false,
                };
                if 是它 {
                    let t = 前.弹().ok_or("死循环变量赋值前面没有值")?;
                    if t != 类型::整数 {
                        return Err("内部不一致：死循环变量占位不是整数");
                    }
                    i += 1;
                    continue;
                }
            }
        }
        match x.op {
            // ── M191：内联一个「小函数」的调用点 ──
            //
            // `加一(s)` 编译成 `LOAD_GLOBAL k; LOAD_FAST s; CALL 1`。
            // 这里**不物化函数值**（机器码里没有「函数」这种值），只在类型栈上
            // 占一个位，等下面 `CALL` 把实参搬进临时槽、把被调者的表达式展开。
            op::LOAD_GLOBAL
                if x.a >= 0 && 内联表.contains_key(&(x.a as usize)) =>
            {
                // ⚠️ **不能要求「紧跟 CALL」**：字节码的顺序是
                // `LOAD_GLOBAL f; <实参们>; CALL n` —— 实参夹在中间。
                // 这里只登记「接下来这个调用要用内联」，占一个栈位；
                // 真到 `CALL` 那一步才展开（那时才知道实参个数）。
                if 待内联.is_some() {
                    return Err("连着两个内联调用（嵌套调用这一版不编）");
                }
                待内联 = Some(x.a as usize);
                前.压(类型::整数); // 占位：与 M190 的 LOAD_GLOBAL 同理，不物化但要占栈位
                i += 1;
            }
            // **M323**：`长度(数们)` —— 名字是内建 `长度` 的 LOAD_GLOBAL。
            // 与内联同一套握手：先占一个类型位，`CALL 1` 时才落成 `取长度`。
            // M357：`文本(整数)` 内建握手（与 `长度` 同一套；结果进文本草稿箱）
            op::LOAD_GLOBAL
                if x.a >= 0
                    && names
                        .get(names_base + x.a as usize)
                        .map(String::as_str)
                        == Some("文本") =>
            {
                if 待内联.is_some() || 待内建.is_some() || 待方法.is_some() || 待文本内建.is_some() {
                    return Err("调用里又套了另一个调用（嵌套调用这一版不编）");
                }
                待文本内建 = Some(x.a as usize);
                前.压(类型::占位);
                i += 1;
            }
            op::LOAD_GLOBAL
                if x.a >= 0
                    && names
                        .get(names_base + x.a as usize)
                        .map(String::as_str)
                        == Some("长度") =>
            {
                if 待内联.is_some() || 待内建.is_some() || 待方法.is_some() {
                    return Err("调用里又套了另一个调用（嵌套调用这一版不编）");
                }
                待内建 = Some(x.a as usize);
                前.压(类型::占位);
                i += 1;
            }
            op::CALL => {
                if let Some(槽号) = 待文本内建.take() {
                    if x.a != 1 || x.b != -1 {
                        return Err("`文本` 内建只支持恰好 1 个位置实参、无关键字");
                    }
                    let t = 前.弹().ok_or("`文本` 调用前面没有实参")?;
                    if t != 类型::整数 {
                        return Err("`文本(...)` 只编整数实参（其它类型留给解释器）");
                    }
                    if 前.弹() != Some(类型::占位) {
                        return Err("内部不一致：文本调用的占位没了");
                    }
                    let dst = 前.新文本槽();
                    前.出.push(指令::整数转文本 { dst });
                    前.压新鲜(类型::文本);
                    文本内置点.push(槽号);
                    i += 1;
                    continue;
                }
                if let Some(方法) = 待方法.take() {
                    // **M323**：白名单方法 `列表.计数(x)` / `列表.索引(x)`
                    if x.a != 1 || x.b != -1 {
                        return Err("白名单方法只支持恰好 1 个位置实参、无关键字");
                    }
                    let t = 前.弹().ok_or("方法调用前面实参不够")?;
                    let 浮点 = match t {
                        类型::整数 => false,
                        类型::浮点 => true,
                        _ => return Err("白名单方法的实参只能是整数或浮点"),
                    };
                    前.出.push(指令::方法元素 { 方法, 浮点 });
                    前.压(类型::整数);
                    i += 1;
                } else if let Some(槽号) = 待内建.take() {
                    // **M323**：`长度(数们)`；M357 扩到文本 / 字典
                    if x.a != 1 || x.b != -1 {
                        return Err("`长度` 内建只支持恰好 1 个位置实参、无关键字");
                    }
                    let t = 前.弹().ok_or("`长度` 调用前面没有实参")?;
                    if 前.弹() != Some(类型::占位) {
                        return Err("内部不一致：长度调用的占位没了");
                    }
                    前.出.push(match t {
                        类型::引用 => 指令::取长度,
                        类型::文本 => 指令::文本长度,
                        类型::字典 => 指令::取长度字典,
                        _ => return Err("`长度` 的实参不是列表/文本/字典（其它类型不编）"),
                    });
                    前.压(类型::整数);
                    内置点.push(槽号);
                    i += 1;
                } else {
                let 槽号 = 待内联.take().ok_or(
                    "循环体里有 JIT 不认识的调用（只内联「一条 返回 表达式」的小函数）",
                )?;
                let 体 = 内联表.get(&槽号).ok_or("内联表的键对不上")?;
                let 实参 = usize::try_from(x.a).map_err(|_| "实参个数是负数")?;
                if 实参 != 体.参数数 {
                    return Err("实参个数和形参个数不一样（调用点与函数不匹配）");
                }
                调用点.push((槽号, 体.函数id));
                // 弹实参（栈顶是最后一个）+ 弹那个占位
                for _ in 0..实参 {
                    let t = 前.弹().ok_or("调用前面实参不够")?;
                    if t != 类型::整数 {
                        return Err("内联只支持整数实参");
                    }
                }
                if 前.弹().is_none() {
                    return Err("调用前面没有函数值");
                }
                // 实参搬到临时槽：栈顶是最后一个实参，所以要倒着搬
                for idx in (0..实参).rev() {
                    let k = 前.取槽(槽位::临时(idx))?;
                    前.出.push(指令::存槽(k));
                }
                // 展开被调者的表达式（参数 → 临时槽，常量 → 压数，运算 → 二元）
                for 步 in 体.步们.iter().copied() {
                    match 步 {
                        内联步::参(i) => {
                            let k = 前.取槽(槽位::临时(i))?;
                            前.出.push(指令::压槽(k));
                        }
                        内联步::数(v) => 前.出.push(指令::压数(v)),
                        内联步::存(i) => {
                            let k = 前.取槽(槽位::临时(i))?;
                            前.出.push(指令::存槽(k));
                        }
                        内联步::丢 => 前.出.push(指令::丢弃),
                        内联步::算(op) => 前.出.push(指令::二元 {
                            运算: op,
                            类型: 类型::整数,
                            左转: false,
                            右转: false,
                        }),
                    }
                }
                前.压(类型::整数); // 返回值已经压在栈上
                i += 1;
                }
            }
            op::LOAD_FAST | op::LOAD_GLOBAL => {
                if x.a < 0 {
                    return Err("变量槽下标是负数");
                }
                let 位 = if x.op == op::LOAD_FAST {
                    槽位::局部(x.a as usize)
                } else {
                    槽位::全局(x.a as usize)
                };
                let t = 前.槽型.get(&位).copied().unwrap_or(类型::整数);
                let k = 前.取槽(位)?;
                前.出.push(指令::压槽(k));
                if t == 类型::引用 {
                    前.压引用(位);
                } else {
                    前.压(t);
                }
                i += 1;
            }
            op::LOAD_CONST => {
                压常量(&mut 前, 常量们, x.a)?;
                i += 1;
            }
            op::BIN_OP => {
                二元步(&mut 前, x.a)?;
                i += 1;
            }
            // **M247 超指令**：等价于「压两个操作数 + 算」。
            // ⚠️ 在**识别阶段**展开，不重写字节码数组 —— `函数方案` 里的
            //    `出口`/`中断口`/`调用点` 都是原下标，长度一变全对不上。
            op::BIN_FF => {
                if x.c == 0 && x.a >= 0 && x.b >= 0 {
                    let 左位 = 槽位::局部(x.a as usize);
                    let 右位 = 槽位::局部(x.b as usize);
                    let 左型 = 前.槽型.get(&左位).copied().unwrap_or(类型::整数);
                    let 右型 = 前.槽型.get(&右位).copied().unwrap_or(类型::整数);
                    if 左型 == 类型::文本 && 右型 == 类型::文本 {
                        if let Some((k, _)) = 试文本追加(
                            &mut 前, ins, &是目标, i, 起, 左位, 左型, 文本源::常(0),
                        )? {
                            let kb = 前.取槽(右位)?;
                            前.出.push(指令::文本追加槽 { 槽: k, 源: 文本源::槽(kb) });
                            i += 2;
                            continue;
                        }
                    }
                }
                压局部(&mut 前, x.a)?;
                压局部(&mut 前, x.b)?;
                二元步(&mut 前, x.c)?;
                i += 1;
            }
            op::BIN_FC => {
                if x.c == 0 && x.a >= 0 && x.b >= 0 {
                    let 左位 = 槽位::局部(x.a as usize);
                    let 左型 = 前.槽型.get(&左位).copied().unwrap_or(类型::整数);
                    if 左型 == 类型::文本 {
                        if let Some(Val::Str(st)) = 常量们.get(x.b as usize) {
                            let pos = 前.常量项.len() as u16;
                            if let Some((k, _)) = 试文本追加(
                                &mut 前, ins, &是目标, i, 起, 左位, 左型, 文本源::常(pos),
                            )? {
                                前.常量项.push(常量项::文本(st.to_string()));
                                前.出.push(指令::文本追加槽 { 槽: k, 源: 文本源::常(pos) });
                                i += 2;
                                continue;
                            }
                        }
                    }
                }
                压局部(&mut 前, x.a)?;
                压常量(&mut 前, 常量们, x.b)?;
                二元步(&mut 前, x.c)?;
                i += 1;
            }
            // **M247 扩展**：顶层变量的超指令（`LOAD_GLOBAL` 那一对）。
            // ⚠️ 全局和局部**共用同一张槽位表**（`槽位::全局` / `槽位::局部`），
            // 所以 IR 里照样是 `压槽(k)` —— 前面少一条 `压局部/压全局` 的差别只
            // 在**怎么取到 k**，取到之后完全一样。
            op::BIN_GG => {
                if x.c == 0 && x.a >= 0 && x.b >= 0 {
                    let 左位 = 槽位::全局(x.a as usize);
                    let 右位 = 槽位::全局(x.b as usize);
                    let 左型 = 前.槽型.get(&左位).copied().unwrap_or(类型::整数);
                    let 右型 = 前.槽型.get(&右位).copied().unwrap_or(类型::整数);
                    if 左型 == 类型::文本 && 右型 == 类型::文本 {
                        // 先看模式（要用取槽分配右槽），再决定
                        if let Some((k, _)) = 试文本追加(
                            &mut 前, ins, &是目标, i, 起, 左位, 左型, 文本源::常(0),
                        )? {
                            let kb = 前.取槽(右位)?;
                            前.出.push(指令::文本追加槽 { 槽: k, 源: 文本源::槽(kb) });
                            i += 2;
                            continue;
                        }
                    }
                }
                压全局(&mut 前, x.a)?;
                压全局(&mut 前, x.b)?;
                二元步(&mut 前, x.c)?;
                i += 1;
            }
            op::BIN_GC => {
                // M357：`文本槽 = 文本槽 + 文本常量` —— 原地追加（O(1) 摊销）
                if x.c == 0 && x.a >= 0 && x.b >= 0 {
                    let 位 = 槽位::全局(x.a as usize);
                    let 左型 = 前.槽型.get(&位).copied().unwrap_or(类型::整数);
                    if 左型 == 类型::文本 {
                        if let Some(Val::Str(st)) = 常量们.get(x.b as usize) {
                            let pos = 前.常量项.len() as u16;
                            if let Some((k, _)) = 试文本追加(
                                &mut 前, ins, &是目标, i, 起, 位, 左型, 文本源::常(pos),
                            )? {
                                前.常量项.push(常量项::文本(st.to_string()));
                                前.出.push(指令::文本追加槽 { 槽: k, 源: 文本源::常(pos) });
                                i += 2;
                                continue;
                            }
                        }
                    }
                }
                压全局(&mut 前, x.a)?;
                压常量(&mut 前, 常量们, x.b)?;
                二元步(&mut 前, x.c)?;
                i += 1;
            }
            op::UNARY_OP if x.a == 0 => {
                let t = 前.弹().ok_or("取负前面没有操作数")?;
                if t == 类型::整数 {
                    前.出.push(指令::取负);
                } else {
                    前.出.push(指令::取负浮点);
                }
                前.压(t);
                i += 1;
            }
            op::STORE_FAST | op::STORE_GLOBAL => {
                if x.a < 0 {
                    return Err("变量槽下标是负数");
                }
                let 格 = 前.弹格().ok_or("赋值前面没有值")?;
                let t = 格.型;
                if t == 类型::占位 || t == 类型::布尔 {
                    return Err("把一个「空」/布尔（列表.追加 / 比较）存进变量 —— 这一版不编");
                }
                 let 位 = if x.op == op::STORE_FAST {
                    槽位::局部(x.a as usize)
                } else {
                    槽位::全局(x.a as usize)
                };
                if t == 类型::引用 || 前.槽型.get(&位) == Some(&类型::引用) {
                    // 🔴 引用槽**只读**：它的机器码值只是引用表位置，写进去就把
                    // 那个位置弄丢了；而「换一个列表」还得重建引用表 + 重新守卫。
                    return Err("循环体给「装列表的变量」重新赋值（引用槽只读）");
                }
                if matches!(t, 类型::字典 | 类型::实例)
                    || matches!(前.槽型.get(&位), Some(类型::字典 | 类型::实例))
                {
                    return Err("循环体给字典/实例槽重新赋值（引用槽只读）");
                }
                let 旧型 = 前.槽型.get(&位).copied();
                if t == 类型::文本 || 旧型 == Some(类型::文本) {
                    // M357：文本槽只接收「新鲜」结果（拼接/下标/切片/常量？常量不算）
                    if t != 类型::文本 || !格.新鲜 {
                        return Err("文本槽只能由拼接/下标/切片的新结果赋值（防止共享节点）");
                    }
                    前.定槽(位, 类型::文本)?;
                    let k = 前.取槽(位)?;
                    前.出.push(指令::存槽(k));
                    i += 1;
                    continue;
                }
                前.定槽(位, t)?;
                let k = 前.取槽(位)?;
                前.出.push(指令::存槽(k));
                i += 1;
            }
            op::POP_TOP => {
                if 前.弹().is_none() {
                    return Err("丢弃前面没有值");
                }
                前.出.push(指令::丢弃);
                i += 1;
            }
            op::COMPARE => {
                let 右 = 前.弹().ok_or("比较前面栈不够深")?;
                let 左 = 前.弹().ok_or("比较前面栈不够深")?;
                // 🔴 **比较的结果只能直接用在分支上**：`x = (a < b)` 会把布尔值
                // 存进槽，而机器码只有整数/浮点 —— 那样循环结束后槽里会变成
                // `0/1` 而不是 `真/假`（`类型()` 与 `打印` 都看得见）。
                let 跟 = ins.get(i + 1).ok_or("比较后面没指令")?;
                let 只给追加 = 跟.op == op::LIST_APPEND;
                if 跟.op != op::POP_JUMP_IF_FALSE && 跟.op != op::POP_JUMP_IF_TRUE && !只给追加 {
                    return Err("比较的结果被存起来了（布尔值不在 JIT 的类型里）");
                }
                if 左 == 类型::文本 || 右 == 类型::文本 {
                    if 左 != 类型::文本 || 右 != 类型::文本 {
                        return Err("文本只能与文本比较（这一版不编跨类型比较）");
                    }
                    前.出.push(指令::比文本 { 比较: 认比较(x.a).ok_or("比较码不认识")? });
                    前.压(类型::布尔);
                    i += 1;
                    continue;
                }
                let 浮 = 左 == 类型::浮点 || 右 == 类型::浮点;
                前.出.push(指令::比压 {
                    比较: 认比较(x.a).ok_or("比较码不认识")?,
                    类型: if 浮 { 类型::浮点 } else { 类型::整数 },
                    左转: 浮 && 左 == 类型::整数,
                    右转: 浮 && 右 == 类型::整数,
                });
                // 布尔不参与算术：只有 `零跳/非零跳` 与 `列表.追加` 认它
                前.压(类型::布尔);
                i += 1;
            }
            op::POP_JUMP_IF_FALSE | op::POP_JUMP_IF_TRUE => {
                if x.a < 0 {
                    return Err("跳转目标是负数");
                }
                if 前.弹().is_none() {
                    return Err("条件跳转前面没有值");
                }
                let 目标 = x.a as usize;
                let 标 = 标号(目标, 起, 终, 遍历, 中断口)
                    .ok_or("跳到了循环外面（不是出口也不是清理块）")?;
                if 目标 > 终 {
                    if 出口.is_some() && !遍历 {
                        return Err("出现了第二个「跳出循环」的分支");
                    }
                    if ins.get(i.wrapping_sub(1)).map(|p| p.op) != Some(op::COMPARE) {
                        return Err("循环条件不是比较（`当 真` 那种不编）");
                    }
                    出口 = Some(目标);
                    有比较出口 = true;
                } else {
                    // 跳到循环里面 = `如果` / `否则` 这类内部分支。
                    有内部分支 = true;
                }
                前.出.push(if x.op == op::POP_JUMP_IF_FALSE {
                    指令::零跳(标)
                } else {
                    指令::非零跳(标)
                });
                i += 1;
            }
            op::JUMP => {
                if x.a < 0 {
                    return Err("跳转目标是负数");
                }
                let 标 = 标号(x.a as usize, 起, 终, 遍历, 中断口)
                    .ok_or("跳到了循环外面（不是出口也不是清理块）")?;
                前.出.push(指令::跳(标));
                i += 1;
            }
            op::CONTINUE_LOOP => {
                前.出.push(指令::跳(if 遍历 { 标续 } else { 标头 }));
                i += 1;
            }
            op::BREAK_LOOP => {
                前.出.push(指令::跳(if 遍历 { 标断 } else { 标出 }));
                i += 1;
            }
            // ── M323：真方法调用白名单的「取方法」那一半 ──
            //
            // 形状：`LOAD_FAST 数们 / GET_ATTR <方法名下标> / <一个实参> / CALL 1`。
            // 这里只把接收者（引用槽）从类型栈弹掉并挂起「待方法」，
            // 真到 `CALL 1` 才落成 `方法元素`（栈上还留着接收者的引用位置）。
            op::GET_ATTR => {
                if 待内联.is_some() || 待内建.is_some() || 待方法.is_some() {
                    return Err("取属性的调用里又套了另一个调用（嵌套调用这一版不编）");
                }
                if x.a < 0 {
                    return Err("方法名下标是负数");
                }
                let 接收 = 前.弹().ok_or("取属性前面没有接收者")?;
                if 接收 != 类型::引用 {
                    return Err("方法调用的接收者不是「装列表的变量」（这一版只认列表引用槽）");
                }
                let 方法名 = names
                    .get(names_base + x.a as usize)
                    .map(String::as_str)
                    .unwrap_or("");
                let 方法 = match 方法名 {
                    "计数" => 内建方法::计数,
                    "索引" => 内建方法::索引,
                    _ => {
                        return Err(
                            "循环体里调用了 JIT 不认识的方法（白名单目前只有 列表.计数 / 列表.索引）",
                        )
                    }
                };
                待方法 = Some(方法);
                i += 1;
            }
            // ── M323：下标写 `容器[索引] = 值`（通用形态） ──
            //
            // 栈（自底向上）：引用位置 / 索引 / 值。
            op::SET_ITEM => {
                let 值 = 前.弹().ok_or("下标赋值前面没有值")?;
                let 浮点 = match 值 {
                    类型::整数 => false,
                    类型::浮点 => true,
                    _ => return Err("下标赋的值不是数（引用/空 这一版不编）"),
                };
                let 索引 = 前.弹().ok_or("下标赋值前面没有索引")?;
                if 索引 != 类型::整数 {
                    return Err("下标赋值的索引不是整数（这一版不编）");
                }
                let 容器 = 前.弹().ok_or("下标赋值前面没有容器")?;
                if 容器 == 类型::字典 {
                    // M357：字典整数键写（通用形态）
                    前.出.push(指令::存字典 { 浮点 });
                    i += 1;
                    continue;
                }
                if 容器 != 类型::引用 {
                    return Err("下标赋值的不是「装列表的变量」（文本/临时值不编）");
                }
                前.出.push(指令::存元素 { 浮点 });
                有写入 = true;
                i += 1;
            }
            // ── M323：`SETITEM_FF/GG`（M295 超指令：容器/索引都是槽，值在栈顶）──
            op::SETITEM_FF | op::SETITEM_GG => {
                let 局 = x.op == op::SETITEM_FF;
                if x.a < 0 || x.b < 0 {
                    return Err("设值超指令的槽下标是负数");
                }
                let 容器位 = if 局 {
                    槽位::局部(x.a as usize)
                } else {
                    槽位::全局(x.a as usize)
                };
                let 索引位 = if 局 {
                    槽位::局部(x.b as usize)
                } else {
                    槽位::全局(x.b as usize)
                };
                let 容器型 = 前.槽型.get(&容器位).copied();
                if 容器型 != Some(类型::引用) && 容器型 != Some(类型::字典) {
                    return Err("下标赋值的容器不是「装列表/字典的变量」（引用槽）");
                }
                if 前.槽型.get(&索引位).copied().unwrap_or(类型::整数) != 类型::整数 {
                    return Err("下标赋值的索引不是整数（这一版不编）");
                }
                let 值 = 前.弹().ok_or("设值超指令前面没有值")?;
                let 浮点 = match 值 {
                    类型::整数 => false,
                    类型::浮点 => true,
                    _ => return Err("下标赋的值不是数（引用/空 这一版不编）"),
                };
                let 容器 = 前.取槽(容器位)?;
                let 索引 = 前.取槽(索引位)?;
                if 容器型 == Some(类型::字典) {
                    前.出.push(指令::存字典槽 { 容器, 索引, 浮点 });
                } else {
                    前.出.push(指令::存元素槽 { 容器, 索引, 浮点 });
                    有写入 = true;
                }
                i += 1;
            }
            // ── M357：文本切片 `文本[起:止]`（紧接的 GET_ITEM 一并在编译期吃掉）──
            op::BUILD_SLICE => {
                if x.a != 3 {
                    return Err("只支持 `文本[起:止]` 两分量切片（step / 缺省分量不编）");
                }
                let 止 = 前.弹().ok_or("切片前面没有终点")?;
                let 起型 = 前.弹().ok_or("切片前面没有起点")?;
                if 止 != 类型::整数 || 起型 != 类型::整数 {
                    return Err("切片的起止必须是整数");
                }
                let 容 = 前.弹格().ok_or("切片前面没有容器")?;
                if 容.型 != 类型::文本 {
                    return Err("切片只支持文本值（列表切片不编）");
                }
                let 下 = ins.get(i + 1).ok_or("BUILD_SLICE 后面没有 GET_ITEM")?;
                if 下.op != op::GET_ITEM
                    || 是目标.get(i + 1 - 起).copied().unwrap_or(true)
                {
                    return Err("切片后面不是紧邻的 GET_ITEM（这一版不编）");
                }
                // M357：`长度(文本[起:止])` 融合（省一次帮手/指针周转）
                if let Some(槽号) = 待内建 {
                    if let Some(呼) = ins.get(i + 2) {
                        if 呼.op == op::CALL && 呼.a == 1 && 呼.b == -1
                            && !是目标.get(i + 2 - 起).copied().unwrap_or(true)
                        {
                            if 前.弹() != Some(类型::占位) {
                                return Err("内部不一致：长度调用的占位没了");
                            }
                            前.出.push(指令::切片文本长度);
                            前.压(类型::整数);
                            内置点.push(槽号);
                            待内建 = None;
                            i += 3;
                            continue;
                        }
                    }
                }
                let dst = 前.新文本槽();
                前.出.push(指令::切片文本 { dst });
                前.压新鲜(类型::文本);
                i += 2;
            }
            // ── M294：下标读 ──
            //
            // 形状（见 `build/tmp` 里 `数们[i]` 的字节码）：
            //   `LOAD_FAST 数们` / `<算下标的表达式>` / `GET_ITEM`
            // 容器那个槽是**引用槽**（宿主把「装列表的变量」提示成 `引用`）。
            op::GET_ITEM => {
                let (索引, 索引引用) = 前.弹带元素().ok_or("下标前面没有索引")?;
                if 索引 != 类型::整数 || 索引引用.is_some() {
                    return Err("下标不是整数（浮点/文本下标这一版不编）");
                }
                let (容器, 容器元素) =
                    前.弹带元素().ok_or("下标前面没有容器")?;
                if 容器 == 类型::文本 {
                    if let Some(槽号) = 待内建 {
                        if let Some(呼) = ins.get(i + 1) {
                            if 呼.op == op::CALL && 呼.a == 1 && 呼.b == -1
                                && !是目标.get(i + 1 - 起).copied().unwrap_or(true)
                            {
                                if 前.弹() != Some(类型::占位) {
                                    return Err("内部不一致：长度调用的占位没了");
                                }
                                前.出.push(指令::文本下标长度);
                                前.压(类型::整数);
                                内置点.push(槽号);
                                待内建 = None;
                                i += 2;
                                continue;
                            }
                        }
                    }
                    let dst = 前.新文本槽();
                    前.出.push(指令::取文本下标 { dst });
                    前.压新鲜(类型::文本);
                    i += 1;
                    continue;
                }
                if 容器 == 类型::字典 {
                    // M357：字典整数键读（`字[i]`）
                    前.出.push(指令::取字典整数);
                    前.压(类型::整数);
                    i += 1;
                    continue;
                }
                if 容器 != 类型::引用 {
                    return Err("下标读的不是「装列表/文本/字典的变量」（这一版不支持其它容器）");
                }
                let 浮点 = 容器元素 == Some(类型::浮点);
                if 浮点 {
                    // 只有「编译期看到的列表是纯浮点」才编浮点读：混合列表
                    // 按整数编、读到浮点由帮手返回 1 去优化（M294 的老语义）。
                    前.出.push(指令::取元素 { 浮点: true });
                    前.压(类型::浮点);
                } else {
                    前.出.push(指令::取元素 { 浮点: false });
                    前.压(类型::整数);
                }
                i += 1;
            }
            // ── M294：`列表.追加(x)` ──
            //
            // 编译器把它编成 `LOAD 列表 / <值> / LIST_APPEND / STORE_LAST`。
            // 值是**真的当场 push 进去**，所以去优化要回滚（宿主按 `追加们` 截回）。
            op::LIST_APPEND => {
                let 值 = 前.弹().ok_or("追加前面没有值")?;
                let 容器 = 前.弹().ok_or("追加前面没有容器")?;
                if 容器 != 类型::引用 {
                    return Err("追加的不是「装列表的变量」（文本/临时值的追加不编）");
                }
                match 值 {
                    类型::整数 | 类型::浮点 => {
                        前.出.push(指令::追加元素 { 浮点: 值 == 类型::浮点 });
                    }
                    类型::布尔 => {
                        前.出.push(指令::追加元素布尔);
                    }
                    类型::文本 => {
                        前.出.push(指令::追加元素文本);
                    }
                    _ => return Err("追加的值不是数/布尔/文本（引用/空 这一版不编）"),
                }
                前.出.push(指令::压数(0));   // 占位：`STORE_LAST` 要弹掉一个值
                前.压(类型::占位);
                有追加 = true;
                i += 1;
            }
            // `STORE_LAST` 只在 `LIST_APPEND` 后面出现（表达式语句的值）。
            // ⚠️ 它写的是宿主的 `last_value`，机器码里没有这个东西 ⇒
            //    **不逐圈写**，改成「跑完由宿主置 `空`」一次（见 `末值为空`）。
            op::STORE_LAST => {
                let t = 前.弹().ok_or("存最后值前面没有值")?;
                if t != 类型::占位 {
                    return Err("`STORE_LAST` 前面的值不是「空」（这一版只认追加那一句）");
                }
                前.出.push(指令::丢弃);
                i += 1;
            }
            // ── M357：实例无参方法 `c.取()`（CALLM_FF/GG 超指令）──
            // 只认「CALLM_GG/FF 接收者是实例槽」；方法体是不是简单 getter、
            // 名是什么，由宿主进机器码前核对（`实例方法点`）。
            op::CALLM_FF | op::CALLM_GG => {
                if 待内联.is_some() || 待内建.is_some() || 待方法.is_some() {
                    return Err("方法调用里又套了另一个调用（这一版不编）");
                }
                if x.a < 0 || x.b < 0 {
                    return Err("CALLM 的槽/名下标是负数");
                }
                let 位 = if x.op == op::CALLM_FF {
                    槽位::局部(x.a as usize)
                } else {
                    槽位::全局(x.a as usize)
                };
                if 前.槽型.get(&位) != Some(&类型::实例) {
                    return Err("CALLM 的接收者不是实例（只编实例 getter）");
                }
                let 方法名 = names
                    .get(names_base + x.b as usize)
                    .cloned()
                    .unwrap_or_default();
                let k = 前.取槽(位)?;
                let 常量位 = 前.常量项.len() as u16;
                前.常量项.push(常量项::实例字段);
                前.实例方法.push(实例方法点 {
                    槽号: k as usize,
                    方法名,
                    常量位: 常量位 as usize,
                });
                前.出.push(指令::实例读字段 { 槽: k, 名位: 常量位 });
                前.压(类型::整数);
                i += 1;
            }
            // 函数调用 / 属性 / 下标 / 嵌套循环（`SETUP_LOOP`）/ 异常 … 一律不认。
            _ => return Err("循环体里有 JIT 不认识的指令（调用 / 下标 / 属性 / 嵌套循环 / 异常…）"),
        }
    }

    if 待内联.is_some() {
        // `LOAD_GLOBAL` 挂了内联的号，但它的 `CALL` 没出现（被分支跳过去了？）
        return Err("内联调用点的 CALL 不见了");
    }
    if 待内建.is_some() || 待方法.is_some() || 待文本内建.is_some() {
        return Err("调用的 CALL 没出现（循环体里有半截表达式）");
    }
    if !前.栈.is_empty() {
        return Err("循环体结束时栈不平（有半截表达式）");
    }
    let 出口 = 出口.ok_or("没找到循环出口")?;
    if !遍历 && !有比较出口 {
        return Err("循环条件不是比较");
    }

    let 中断 = if 遍历 { 中断口 } else { 出口 };

    if 遍历 {
        前.出.push(指令::标(标签基 + (终 - 起) as u16));
        前.出.push(指令::标(标续));
        前.出.push(指令::步进);
        前.出.push(指令::跳(标头));
    } else {
        // 🔴 `如果 …:` 的假分支常常**正好落在回跳那条 `JUMP` 上**（ip == 终）——
        // 这个标签必须打，否则那条跳转没有落点。
        前.出.push(指令::标(标签基 + (终 - 起) as u16));
        前.出.push(指令::跳(标头));
    }

    let 槽们: Vec<槽位> = 前.分配.表.clone();
    let 槽型: Vec<类型> = 槽们
        .iter()
        .map(|位| 前.槽型.get(位).copied().unwrap_or(类型::整数))
        .collect();
    // M357：文本槽也走帮手（比较/下标/长度/切片），同样需要引用表/草稿区/帮手暂存。
    let 有引用 = 槽型.iter().any(|t| matches!(t, 类型::引用 | 类型::字典 | 类型::实例 | 类型::文本))
        || !前.常量项.is_empty();
    // `占位` 只该出现在类型栈里；真混进槽型就是认错了（宁可编不了）。
    if 槽型.iter().any(|t| *t == 类型::占位) {
        return Err("内部不一致：占位类型进了槽表");
    }
    if 有追加 && 有内部分支 {
        // 🔴 `如果 x > 0：列表.追加(x)` 这种：最后一条语句的「空」**不一定执行**，
        // 而机器码只能「跑完统一把 last_value 置空」。差别只在 REPL 回显那一下，
        // 但「静默不一样」正是这个项目最不想留的东西 ⇒ 干脆不编这种循环。
        return Err("循环体里有 `如果` 又有 `列表.追加`（最后一条语句的值没法还原）");
    }
    // **M323**：循环如果给内建名 `长度` 赋了值（它就成了槽位::全局 的普通槽），
    // 同一循环里的 `长度(...)` 就不能再当内建编（否则会拿改之前的内建）。
    if 内置点.iter().any(|g| {
        槽们.iter().zip(槽型.iter()).any(|(位, t)| {
            *位 == 槽位::全局(*g) && *t != 类型::占位
        })
    }) {
        return Err("循环体里给内建 `长度` 重新赋值（这个循环不编）");
    }
    let 标数 = 标签基 as usize + (终 - 起) + 1;    Ok(方案 {
        指令们: 压扁(&前.出),
        槽们,
        槽型,
        出口,
        中断口: 中断,
        是遍历: 遍历,
        标数,
        调用点,
        有引用,
        有追加,
        有写入,
        内置点,
        文本内置点,
        遍历元素: if 遍历 { 遍历元素 } else { 类型::整数 },
        只计数,
        常量项: 前.常量项,
        实例方法: 前.实例方法,
        省字典撤销: 前.出.iter().any(|x| matches!(x, 指令::存字典 { .. } | 指令::存字典槽 { .. }))
            && !前.出.iter().any(|x| matches!(x, 指令::取字典整数 | 指令::取长度字典)),
    })
}

fn 当源(x: 指令) -> Option<源> {
    match x {
        指令::压槽(k) => Some(源::槽(k)),
        指令::压数(v) => Some(源::数(v)),
        _ => None,
    }
}

/// 局部优化：把「三个操作数 + 融合形态」压成不碰栈的指令。
///
/// 只压三种**恰好**是「整个表达式就是一个二元运算/一个比较」的形态 ——
/// 中途栈上从来没出现过第三个值，所以既不需要寄存器分配，也不用判断嵌套。
///
/// ⚠️ **只压整数**：浮点的 `算存` / `比跳` 要另写一套 XMM 的版本，而浮点的
/// 栈式开销本来就不是瓶颈（SSE 的寄存器压力比整数小得多）。少一套融合形态，
/// 就少一处 NaN 语义写错的地方。
fn 压扁(步们: &[指令]) -> Vec<指令> {
    let 取 = |k: usize| 步们.get(k).copied();
    let mut 出 = Vec::with_capacity(步们.len());
    let mut i = 0;
    while i < 步们.len() {
        if let (Some(a), Some(b)) = (当源(步们[i]), 取(i + 1).and_then(当源)) {
            if let Some(指令::二元 { 运算: op, 类型: 类型::整数, 左转: false, 右转: false }) =
                取(i + 2)
            {
                if matches!(op, 运算::加 | 运算::减 | 运算::乘) {
                    if let Some(指令::存槽(k)) = 取(i + 3) {
                        出.push(指令::算存(a, op, b, k));
                        i += 4;
                        continue;
                    }
                }
            }
            if let Some(指令::比压 { 比较: c, 类型: 类型::整数, 左转: false, 右转: false }) =
                取(i + 2)
            {
                match 取(i + 3) {
                    Some(指令::零跳(标)) => {
                        出.push(指令::比跳(a, c, b, 标));
                        i += 4;
                        continue;
                    }
                    Some(指令::非零跳(标)) => {
                        出.push(指令::比真跳(a, c, b, 标));
                        i += 4;
                        continue;
                    }
                    _ => {}
                }
            }
        }
        出.push(步们[i]);
        i += 1;
    }
    出
}

// ---------------------------------------------------------------------------
// 编好的循环
// ---------------------------------------------------------------------------

/// 跑一次的结果。**这三个值决定宿主接下来干什么**，别合并。
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum 结果 {
    /// 整个循环跑完了（`当`：条件为假；`遍历`：元素耗尽）。
    跑完,
    /// 中途去优化（溢出 / 除零 / 类型不合）—— 槽**没写回**，解释器从头重跑。
    去优化,
    /// 撞上 `中断`。
    中断,
}

/// 生成码的签名：`(槽缓冲, 元素缓冲, 引用表) -> 结果码`。
///
/// 第二个参数只有 `遍历` 用：`[个数, 元素0, 元素1, …]`（第 0 个是个数）。
/// 其它循环传 `&[]`（生成码不会碰它）。
/// 第三个参数是 **M294** 加的：引用表（`引用项` 数组），只有用到引用槽的循环才读。
/// ⚠️ 加参数**不改变已有循环的机器码**：不带引用的循环根本不碰第 3 个寄存器。
type 入口 = extern "C" fn(*mut i64, *const i64, *const 引用项) -> i64;

/// 引用表里的一项：一个**列表**句柄（M294）。
///
/// `句柄` 是 `Rc<RefCell<Vec<Val>>>` 里的 `RefCell` 裸指针。宿主在整轮 `跑`
/// 期间持有那个 `Rc`（活着的引用），所以指针一直有效；机器码自己不 clone、
/// 也不 drop —— **它只是借看一眼**。
///
/// 🔴 为什么不是「元素区首址 + 长度」：`追加` 会让 `Vec` 重新分配，首址当场失效。
/// 而句柄永远不变，读 / 追加都从它现借现用。
#[repr(C)]
pub struct 引用项 {
    句柄: *const (),
}

impl 引用项 {
    /// 宿主建表用：从一个**活着的** `Rc` 取句柄（生命期由调用方负责）。
    pub fn 新(句柄: *const std::cell::RefCell<Vec<Val>>) -> Self {
        引用项 { 句柄: 句柄 as *const () }
    }
    /// M357：任意指针（文本节点 / 字典 / 实例 / 常量文本指针）也走同一张表。
    pub fn 新原始(句柄: *const ()) -> Self {
        引用项 { 句柄 }
    }
    #[inline]
    fn 列表句柄(&self) -> *const std::cell::RefCell<Vec<Val>> {
        self.句柄 as *const std::cell::RefCell<Vec<Val>>
    }
    /// **M324 调试探针**（`JISHI_JIT_EMU_TRACE`）：把这项指着的列表按显示口径打出来。
    /// 只给「本地用模拟器对拍 ARM 机器码」的诊断用，正常路径不调。
    pub fn 列表文本(&self) -> String {
        // SAFETY: 同 `读元素整数`（句柄由宿主在整轮 `跑` 期间保活）。
        let v = unsafe { (*self.列表句柄()).borrow() };
        let items: Vec<String> = v.iter().map(crate::py_repr).collect();
        format!("[{}]", items.join(", "))
    }
    /// 句柄数值（调试探针用）：对拍时只把它当引用表项的身份。
    pub fn 句柄值(&self) -> usize {
        self.句柄 as usize
    }
}

/// 读 `容器[索引]`，要求元素是 `i64` 范围内的整数（M294）。
///
/// 返回 `0` = 读到了（写进 `出`）；`1` = 这一圈交给解释器：
/// 句柄不是列表 / 越界 / 负下标越界 / 元素是浮点、文本、`空` 或超大整数。
///
/// 🔴 **先去优化、再让解释器报错**，不在这里造错误：`数们[999]` 的报错文案
/// 带行号、带「长度是 3」这种细节，重写一遍必然分叉。
///
/// 负下标照解释器的口径（`norm_index`：`i < 0 ⇒ len + i`）在帮手这里就归一，
/// 免得 `数们[i - 1]` 这种惯用法**每次都去优化**（一去优化就黑名单）。
extern "C" fn 读元素整数(句柄: *const std::cell::RefCell<Vec<Val>>, 索引: i64, 出: *mut i64) -> i64 {
    // SAFETY: 句柄由宿主在整轮 `跑` 期间保活（见 `引用项`）；`出` 指向机器码
    // 栈帧里的一块 8 字节草稿区，调用期间没有任何别的东西读写它。
    let v = unsafe { (*句柄).borrow() };
    let n = v.len() as i64;
    let j = if 索引 < 0 { n.wrapping_add(索引) } else { 索引 };
    if j < 0 || j >= n {
        return 1;
    }
    match &v[j as usize] {
        Val::Int(x) => match i64::try_from(x.get()) {
            Ok(y) => {
                unsafe { *出 = y };
                0
            }
            Err(_) => 1,
        },
        _ => 1,
    }
}

/// **M336**：读 `容器[索引]` 的浮点元素（`取元素 { 浮点: true }` 用）。
///
/// 与 [`读元素整数`] 同一口径：`0` = 读到了（把 `f64` 的位模式写进 `出`），
/// `1` = 去优化（越界 / 负下标越界 / 元素不是浮点）。
extern "C" fn 读元素浮点(
    句柄: *const std::cell::RefCell<Vec<Val>>,
    索引: i64,
    出: *mut i64,
) -> i64 {
    // SAFETY: 同 `读元素整数`。
    let v = unsafe { (*句柄).borrow() };
    let n = v.len() as i64;
    let j = if 索引 < 0 { n.wrapping_add(索引) } else { 索引 };
    if j < 0 || j >= n {
        return 1;
    }
    match &v[j as usize] {
        Val::Float(f) => {
            unsafe { *出 = f.to_bits() as i64 };
            0
        }
        _ => 1,
    }
}

/// **M336**：按列表内容推断「元素类型」（`遍历` 与 `下标读` 的编译期提示）。
///
/// 只有「从 `起` 起剩余元素全是 `Val::Float`」才给 `浮点`；其余（全整数 /
/// 空 / 混合 / 其它类型）都给 `整数` —— 混合列表按整数编，读到浮点时帮手
/// 返回 1 去优化回解释器（保持 M294 的语义：宁可慢，不许把位模式当整数算）。
pub fn 推断元素类型(列: &[Val], 起: usize) -> 类型 {
    let mut 有浮 = false;
    let mut 有整 = false;
    let mut 有别的 = false;
    for v in 列.iter().skip(起) {
        match v {
            Val::Float(_) => 有浮 = true,
            Val::Int(x) if i64::try_from(x.get()).is_ok() => 有整 = true,
            _ => 有别的 = true,
        }
    }
    if 有浮 && !有整 && !有别的 { 类型::浮点 } else { 类型::整数 }
}

/// `容器.追加(值)`（M294）。`0` = 追加成功，`1` = 这次别在机器码里做（去优化）。
///
/// 值是**栈上的 8 字节**：`浮点` 为假就是整数，为真就是 `f64` 的位模式。
extern "C" fn 追加元素(
    句柄: *const std::cell::RefCell<Vec<Val>>,
    位: i64,
    浮点: i64,
) -> i64 {
    // SAFETY: 同 `读元素整数`。这里真的改列表 —— 去优化时由 `回滚追加` 截回去。
    let 值 = if 浮点 != 0 {
        Val::Float(f64::from_bits(位 as u64))
    } else {
        Val::Int(crate::jint::JInt::new(位 as i128))
    };
    unsafe { (*句柄).borrow_mut().push(值) };
    0
}

/// **M323**：`容器[索引] = 值`。`0` = 写好了，`1` = 去优化（越界 / 负下标越界）。
///
/// 负下标照解释器口径（`i < 0 ⇒ len + i`）先归一。越界就返回 `1`、**不在这里报错**
/// —— 解释器从抬头重跑时会给出它自己那套带行号的报错；宿主在重跑前用快照把
/// 列表恢复成进循环前的样子（见 [`已编::回滚写入`]）。
extern "C" fn 写元素(
    句柄: *const std::cell::RefCell<Vec<Val>>,
    索引: i64,
    位: i64,
    浮点: i64,
) -> i64 {
    let 值 = if 浮点 != 0 {
        Val::Float(f64::from_bits(位 as u64))
    } else {
        Val::Int(crate::jint::JInt::new(位 as i128))
    };
    let mut v = unsafe { (*句柄).borrow_mut() };
    let n = v.len() as i64;
    let j = if 索引 < 0 { n.wrapping_add(索引) } else { 索引 };
    if j < 0 || j >= n {
        return 1;
    }
    v[j as usize] = 值;
    0
}

/// **M323**：`长度(列表)` —— 直接读列表长度（没有失败路径）。
extern "C" fn 取长度列表(句柄: *const std::cell::RefCell<Vec<Val>>) -> i64 {
    unsafe { (*句柄).borrow().len() as i64 }
}

fn 实参值(位: i64, 浮点: i64) -> Val {
    if 浮点 != 0 {
        Val::Float(f64::from_bits(位 as u64))
    } else {
        Val::Int(crate::jint::JInt::new(位 as i128))
    }
}

/// **M323**：`列表.计数(值)` —— 逐元素用 `Val::eq` 比（与 `call_builtin_method`
/// 里 `计数` 的实现同一个比较式，`真==1`、`1==1.0` 这类语义不会走样）。
extern "C" fn 计数元素(句柄: *const std::cell::RefCell<Vec<Val>>, 位: i64, 浮点: i64) -> i64 {
    let 目标 = 实参值(位, 浮点);
    let v = unsafe { (*句柄).borrow() };
    v.iter().filter(|x| **x == 目标).count() as i64
}

/// **M323**：`列表.索引(值)`。`0` = 找到（写进 `出`），`1` = 找不到（去优化，
/// 由解释器给出「找不到元素」那条报错）。
extern "C" fn 索引元素(
    句柄: *const std::cell::RefCell<Vec<Val>>,
    位: i64,
    浮点: i64,
    出: *mut i64,
) -> i64 {
    let 目标 = 实参值(位, 浮点);
    let v = unsafe { (*句柄).borrow() };
    match v.iter().position(|x| *x == 目标) {
        Some(i) => {
            unsafe { *出 = i as i64 };
            0
        }
        None => 1,
    }
}

// ---------------------------------------------------------------------------
// M357：文本 / 字典 / 实例 引用快路径的帮手
// ---------------------------------------------------------------------------

/// M357：`文本节点` 指针（宿主/TLS 保活；整轮机器码执行期间有效）。
type 文Ptr = *const 文本节点;

#[inline]
unsafe fn 文<'a>(p: 文Ptr) -> &'a 文本节点 {
    &*p
}
#[inline]
unsafe fn 文mut<'a>(p: *mut 文本节点) -> &'a mut 文本节点 {
    &mut *p
}

extern "C" fn 文本_拼接(a: 文Ptr, b: 文Ptr, dst: *mut 文本节点) -> i64 {
    unsafe {
        let dstp = dst as *const 文本节点;
        if dstp == a || dstp == b {
            // 目标草稿箱与源重合（`t = a + t` 这一类）：先拷出来再写
            let sa = (*a).s.clone();
            let sb = (*b).s.clone();
            let (na, nb) = ((*a).n, (*b).n);
            let d = &mut *dst;
            d.s.clear();
            d.s.reserve(sa.len() + sb.len());
            d.s.push_str(&sa);
            d.s.push_str(&sb);
            d.n = na + nb;
            d.置ascii((*a).是ascii() && (*b).是ascii());
            return 0;
        }
        let (sa, sb) = (文(a), 文(b));
        let a_ascii = sa.是ascii();
        let b_ascii = sb.是ascii();
        let d = 文mut(dst);
        d.s.clear();
        d.s.reserve(sa.s.len() + sb.s.len());
        d.s.push_str(&sa.s);
        d.s.push_str(&sb.s);
        d.n = sa.n + sb.n;
        d.置ascii(a_ascii && b_ascii);
    }
    0
}

extern "C" fn 文本_追加(slot: *mut 文本节点, src: 文Ptr) -> i64 {
    unsafe {
        if slot as *const 文本节点 == src {
            // `s = s + s`：先拷一份再追加（避免同时借同一块）
            let 拷 = (*src).s.clone();
            let 拷n = (*src).n;
            let 拷ascii = (*src).是ascii();
            let d = &mut *slot;
            d.s.push_str(&拷);
            d.n += 拷n;
            d.置ascii(拷ascii);
        } else {
            // 源与目的代表不同的 `文本节点`（编译期保证）：直接追加
            let sb: &文本节点 = &*src;
            let (len, n, s_ascii) = (sb.s.len(), sb.n, sb.是ascii());
            let d: &mut 文本节点 = &mut *slot;
            let d_ascii = d.是ascii();
            d.s.reserve(len);
            d.s.push_str(&sb.s);
            d.n += n;
            d.置ascii(d_ascii && s_ascii);
        }
    }
    0
}

extern "C" fn 文本_下标(src: 文Ptr, 索引: i64, dst: *mut 文本节点) -> i64 {
    unsafe {
        let n = (*src).n as i64;
        let j = if 索引 < 0 { n.wrapping_add(索引) } else { 索引 };
        if j < 0 || j >= n {
            return 1;
        }
        let t = &*src;
        if t.是ascii() {
            let ch = t.s.as_bytes()[j as usize] as char;
            let d = &mut *dst;
            d.s.clear();
            d.s.push(ch);
            d.n = 1;
            d.置ascii(true);
            return 0;
        }
        let ch = match t.s.chars().nth(j as usize) {
            Some(c) => c,
            None => return 1,
        };
        let d = &mut *dst;
        d.s.clear();
        d.s.push(ch);
        d.n = 1;
        d.置ascii(ch.is_ascii());
    }
    0
}

extern "C" fn 文本_切片(src: 文Ptr, 起: i64, 止: i64, dst: *mut 文本节点) -> i64 {
    unsafe {
        let sl = crate::SliceVal { start: Some(起 as i128), stop: Some(止 as i128), step: None };
        let (a, b, st) = match crate::slice_indices(&sl, (*src).n) {
            Ok(x) => x,
            Err(_) => return 1,
        };
        if st != 1 {
            return 1;
        }
        let s0 = a.max(0) as usize;
        let e0 = b.max(0) as usize;
        let count = e0.saturating_sub(s0);
        let 拷;
        let 源: &str = if dst as *const 文本节点 == src {
            拷 = (*src).s.clone();
            &拷
        } else {
            &(*src).s
        };
        let 源ascii = (*src).是ascii();
        let d = 文mut(dst);
        d.s.clear();
        if 源ascii {
            let a = s0.min(源.len());
            let b = a.saturating_add(count).min(源.len());
            d.s.push_str(&源[a..b]);
            d.n = b - a;
            d.置ascii(true);
            return 0;
        }
        let mut 取 = 0usize;
        for (i, ch) in 源.chars().enumerate() {
            if i < s0 {
                continue;
            }
            if 取 >= count {
                break;
            }
            d.s.push(ch);
            取 += 1;
        }
        d.n = 取;
        d.置ascii(count == 0 || 源.is_ascii());
    }
    0
}

extern "C" fn 文本_长度(src: 文Ptr) -> i64 {
    unsafe { 文(src).n as i64 }
}

extern "C" fn 文本_切片长度(src: 文Ptr, 起: i64, 止: i64) -> i64 {
    unsafe {
        let n = (*src).n;
        let sl = crate::SliceVal { start: Some(起 as i128), stop: Some(止 as i128), step: None };
        match crate::slice_indices(&sl, n) {
            Ok((a, b, st)) if st == 1 => {
                let s0 = a.max(0) as usize;
                let e0 = b.max(0) as usize;
                e0.saturating_sub(s0) as i64
            }
            _ => -1,
        }
    }
}

extern "C" fn 文本_下标检查(src: 文Ptr, 索引: i64) -> i64 {
    unsafe {
        let n = (*src).n as i64;
        let j = if 索引 < 0 { n.wrapping_add(索引) } else { 索引 };
        if j < 0 || j >= n { 1 } else { 0 }
    }
}

extern "C" fn 文本_比较(a: 文Ptr, b: 文Ptr, 码: i64) -> i64 {
    unsafe {
        let (x, y) = (&文(a).s, &文(b).s);
        let r = match 码 {
            0 => x == y,
            1 => x != y,
            2 => x < y,
            3 => x > y,
            4 => x <= y,
            5 => x >= y,
            _ => return 0,
        };
        if r { 1 } else { 0 }
    }
}

extern "C" fn 整数_转文本(值: i64, dst: *mut 文本节点) -> i64 {
    unsafe {
        let j = crate::jstr::JStr::从整数(值 as i128);
        let d = &mut *dst;
        d.s.clear();
        d.s.push_str(j.as_str());
        d.n = j.char_count();
        d.置ascii(true);
    }
    0
}

extern "C" fn 追加元素布尔(句柄: *const std::cell::RefCell<Vec<Val>>, 位: i64) -> i64 {
    unsafe { (*句柄).borrow_mut().push(Val::Bool(位 != 0)); }
    0
}

extern "C" fn 追加元素文本(句柄: *const std::cell::RefCell<Vec<Val>>, 源: 文Ptr) -> i64 {
    unsafe {
        let s = crate::jstr::JStr::new(&(*源).s);
        (*句柄).borrow_mut().push(Val::Str(s));
    }
    0
}

// ---- 字典（整数键）----
// 写操作记撤销日志：去优化时回滚（解释器从头重跑，不能留半截写入）。
thread_local! {
    static 字典撤销: std::cell::RefCell<Vec<(usize, crate::jint::JInt, Option<Val>)>> =
        std::cell::RefCell::new(Vec::new());
}

fn 字典键合界(k: i64) -> bool {
    const 限: i64 = 1 << 53;
    k > -限 && k < 限
}

/// 进 JIT 前调用：清空上一轮残留的撤销日志。
pub fn 字典撤销_开始() {
    字典撤销.with(|c| c.borrow_mut().clear());
}

/// 正常跑完：丢弃撤销日志。
pub fn 字典撤销_清() {
    字典撤销.with(|c| c.borrow_mut().clear());
}

/// 去优化：按反序恢复所有已做的字典写入。
pub fn 字典撤销_回滚() {
    字典撤销.with(|c| {
        let mut v = c.borrow_mut();
        for (ptr, key, old) in v.drain(..).rev() {
            let d = ptr as *mut std::cell::RefCell<crate::Dict>;
            unsafe {
                let mut b = (*d).borrow_mut();
                let kv = Val::Int(crate::jint::JInt::new(key.get()));
                match old {
                    Some(ov) => crate::dict_set(&mut b, kv, ov),
                    None => { crate::dict_remove(&mut b, &kv); }
                }
            }
        }
    });
}

extern "C" fn 字典_设(dict: *mut std::cell::RefCell<crate::Dict>, 键: i64, 位: i64, 浮: i64) -> i64 {
    if !字典键合界(键) {
        return 1;
    }
    let vv = if 浮 != 0 {
        Val::Float(f64::from_bits(位 as u64))
    } else {
        Val::Int(crate::jint::JInt::new(位 as i128))
    };
    unsafe {
        // JIT 循环执行期间该字典没有别的 `RefCell` 借用（循环体不发任何
        // 会回借它的 VM 调用）⇒ 直接拿 `&mut`，省掉 RefCell 借用标记。
        let bm = &mut *(*dict).as_ptr();
        let old = crate::dict_set_int(bm, 键 as i128, vv);
        字典撤销.with(|c| {
            c.borrow_mut().push((dict as usize, crate::jint::JInt::new(键 as i128), old));
        });
    }
    0
}

/// M357：无需撤销日志的字典写（循环里不读字典 ⇒ 重跑幂等，见 `省字典撤销`）。
extern "C" fn 字典_设快(dict: *mut std::cell::RefCell<crate::Dict>, 键: i64, 位: i64, 浮: i64) -> i64 {
    if !字典键合界(键) {
        return 1;
    }
    let vv = if 浮 != 0 {
        Val::Float(f64::from_bits(位 as u64))
    } else {
        Val::Int(crate::jint::JInt::new(位 as i128))
    };
    unsafe {
        let bm = &mut *(*dict).as_ptr();
        crate::dict_set_int(bm, 键 as i128, vv);
    }
    0
}

extern "C" fn 字典_取(dict: *const std::cell::RefCell<crate::Dict>, 键: i64, 出: *mut i64) -> i64 {
    if !字典键合界(键) {
        return 1;
    }
    unsafe {
        let b = &mut *(*dict).as_ptr();
        let kv = Val::Int(crate::jint::JInt::new(键 as i128));
        match crate::dict_get(b, &kv) {
            Some(Val::Int(x)) => match i64::try_from(x.get()) {
                Ok(v) => { *出 = v; 0 }
                Err(_) => 1,
            },
            _ => 1,
        }
    }
}

extern "C" fn 字典_长度(dict: *const std::cell::RefCell<crate::Dict>) -> i64 {
    unsafe { (&*(*dict).as_ptr()).len() as i64 }
}

/// 实例简单 getter：字段名是常量区里的 `*const jstr::JStr`。
extern "C" fn 实例_读字段(
    inst: *const std::cell::RefCell<crate::Instance>,
    名: *const crate::jstr::JStr,
    出: *mut i64,
) -> i64 {
    unsafe {
        let b = &*inst;
        let 名字 = &*名;
        let ib = b.borrow();
        match ib.fields.get(名字.as_str()) {
            Some(Val::Int(x)) => match i64::try_from(x.get()) {
                Ok(v) => { *出 = v; 0 }
                Err(_) => 1,
            },
            _ => 1,
        }
    }
}

/// 一段编好的循环。
pub struct 已编 {
    槽们: Vec<槽位>,
    槽型: Vec<类型>,
    只计数: bool,
    常量项: Vec<常量项>,
    实例方法: Vec<实例方法点>,
    省字典撤销: bool,
    出口: usize,
    中断口: usize,
    是遍历: bool,
    /// 内联调用点：`(全局槽号, 编译期绑定的函数 id)`（M191 的单态守卫）。
    调用点: Vec<(usize, usize)>,
    /// 追加过东西没有（M294）—— 去优化要回滚，跑完要把 `last_value` 置空。
    有追加: bool,
    /// **M323**：下标写过没有 —— 去优化时按快照恢复引用表里的列表。
    有写入: bool,
    /// **M323**：用到的内建名（`长度`）全局槽号（运行期守卫核对没被遮蔽）。
    内置点: Vec<usize>,
    文本内置点: Vec<usize>,
    /// **M336**：`遍历` 元素类型（宿主摊平缓冲用；非遍历恒为整数）。
    遍历元素: 类型,
    入口: 入口,
    /// 只是为了让内存在 `Drop` 时还回去（`入口` 指着它）；M357 起与编译缓存共享。
    _块: std::rc::Rc<内存块>,
}

impl 已编 {
    /// 这个循环用到的槽（顺序 = 摊平缓冲里各元素的位置）。
    pub fn 槽们(&self) -> &[槽位] {
        &self.槽们
    }

    /// 每个槽的类型（顺序与 `槽们` 一致）。宿主据此摊平 / 写回。
    pub fn 槽型(&self) -> &[类型] {
        &self.槽型
    }

    /// 内联调用点：`(全局槽号, 编译期绑定的函数 id)`。
    ///
    /// 宿主每次进循环前核对 `globals[槽号]` 仍指向那个 id —— 这就是**单态守卫**。
    pub fn 调用点(&self) -> &[(usize, usize)] {
        &self.调用点
    }

    /// **M323**：用到 `长度` 内建的全局槽号（宿主核对它们仍是「没有全局值」，
    /// 也就是没被用户变量遮蔽）。
    pub fn 内置点(&self) -> &[usize] {
        &self.内置点
    }

    /// 正常跑完时解释器该接着跑的指令下标。
    pub fn 出口(&self) -> usize {
        self.出口
    }

    /// `中断` 时解释器该跳到的指令下标。
    pub fn 中断口(&self) -> usize {
        self.中断口
    }

    /// 是不是 `遍历` 循环（宿主据此摊平元素、并在正常结束时弹掉迭代器）。
    pub fn 是遍历(&self) -> bool {
        self.是遍历
    }

    /// **M336**：`遍历` 的元素类型（宿主据此决定元素缓冲里放整数还是浮点位）。
    pub fn 遍历元素类型(&self) -> 类型 {
        self.遍历元素
    }
    /// M357：遍历只计数（无元素摊平）。
    pub fn 只计数(&self) -> bool { self.只计数 }
    /// M357：引用表常量区。
    pub fn 常量项(&self) -> &[常量项] { &self.常量项 }
    /// M357：实例方法调用点。
    pub fn 实例方法(&self) -> &[实例方法点] { &self.实例方法 }
    /// M357：字典写是否省掉了撤销日志。
    pub fn 省字典撤销(&self) -> bool { self.省字典撤销 }
    /// M357：`文本(...)` 内建用到的全局槽号。
    pub fn 文本内置点(&self) -> &[usize] { &self.文本内置点 }

    /// 跑完整个循环。
    ///
    /// 返回 [`结果::去优化`] 时 `值` **保持原样**（机器码没写回），调用方应当
    /// 把循环原封不动交回解释器重跑。
    ///
    /// ⚠️ **去优化 + 追加过东西 = 必须先 `回滚追加`**：解释器会把整个循环从抬头
    /// 重跑一遍，那些已经 push 进去的元素会被**再加一遍**（静默多出来）。
    pub fn 跑(&self, 值: &mut [i64], 元素: &[i64], 引用: &[引用项]) -> 结果 {
        debug_assert_eq!(值.len(), self.槽们.len());
        if self.是遍历 {
            debug_assert!(!元素.is_empty(), "遍历 循环必须带元素缓冲（第 0 个是个数）");
        }
        match (self.入口)(值.as_mut_ptr(), 元素.as_ptr(), 引用.as_ptr()) {
            0 => 结果::跑完,
            2 => 结果::中断,
            _ => 结果::去优化,
        }
    }

    /// 这一轮**真的追加过**没有（用来决定跑完之后 `last_value` 要不要置空）。
    ///
    /// 🔴 不能只看「这个循环有 `LIST_APPEND`」：`当 0 < 0` 那种一圈都不跑的、
    /// 或者刚进门就 `中断` 的，最后一条语句**根本没执行** —— 那时 `last_value`
    /// 该保持原样。判据只有一条：有列表变长了 ⇒ 追加确实发生过。
    pub fn 追加过(&self, 引用: &[引用项], 快照: &[(usize, usize)]) -> bool {
        快照.iter().any(|&(i, 长)| {
            引用
                .get(i)
                // SAFETY: 同 `读元素整数`（句柄由宿主保活）。
                .map(|项| unsafe { (*项.列表句柄()).borrow().len() } > 长)
                .unwrap_or(false)
        })
    }

    /// 记下引用表里**每个**列表现在有多长（进循环前调一次）。
    ///
    /// 只有 [`已编::末值为空`] 为真时才需要 —— 返回的东西原样交给
    /// [`已编::回滚追加`]，就能把**这一轮**追加的全截掉。
    pub fn 快照追加(&self, 引用: &[引用项]) -> Vec<(usize, usize)> {
        if !self.有追加 {
            return Vec::new();
        }
        引用
            .iter()
            .enumerate()
            .map(|(i, 项)| {
                // SAFETY: 同 `读元素整数`（句柄由宿主保活）。
                (i, unsafe { (*项.列表句柄()).borrow().len() })
            })
            .collect()
    }

    /// 把这一轮追加进去的元素截掉（**只在去优化时调**）。
    ///
    /// 🔴 为什么截得干净：循环体里能做的事情只有「读元素 + 追加 + 整数四则」，
    /// 所以对这个列表的副作用就只有「往后 push 了几个整数/浮点」。截回原长度
    /// 就等于什么都没发生 —— 解释器可以放心地从抬头整段重跑。
    pub fn 回滚追加(&self, 引用: &[引用项], 快照: &[(usize, usize)]) {
        for &(位, 长) in 快照 {
            if let Some(项) = 引用.get(位) {
                // SAFETY: 同 `读元素整数`。
                unsafe { (*项.列表句柄()).borrow_mut().truncate(长) };
            }
        }
    }

    /// **M323**：进循环前把引用表里的每个列表整个拷一份（只在 `有写入` 时）。
    ///
    /// 下标写是**就地改**（不是追加那种只往后长），去优化时解释器要从抬头
    /// 整段重跑 —— 不恢复的话「先写后读」的循环会被算两遍（静默错）。
    /// 代价是每个列表拷贝一次；JIT 一次调用跑完整个循环，所以是**每次进入循环**
    /// 一次，不是每圈一次（`bench_jit_slots` 的三百万圈场景只有一次）。
    pub fn 快照写入(&self, 引用: &[引用项]) -> Vec<(usize, Vec<Val>)> {
        if !self.有写入 {
            return Vec::new();
        }
        引用
            .iter()
            .enumerate()
            .map(|(i, 项)| {
                // SAFETY: 同 `读元素整数`。
                (i, unsafe { (*项.列表句柄()).borrow().clone() })
            })
            .collect()
    }

    /// **M323**：把列表恢复成进循环前的样子（只在去优化时调）。
    pub fn 回滚写入(&self, 引用: &[引用项], 快照: &[(usize, Vec<Val>)]) {
        for (位, 旧) in 快照 {
            if let Some(项) = 引用.get(*位) {
                // SAFETY: 同 `读元素整数`。
                unsafe { *(*项.列表句柄()).borrow_mut() = 旧.clone() };
            }
        }
    }
}

/// 按目标架构选后端。
///
/// ⚠️ **两个模块都不加 `cfg` 门**：这样在 x86-64 的开发机上也能调
/// `aarch64::生成()` 验编码（见 `tests/test_m184_aarch64.py`）。
/// 只有「能不能跑」是分开的 —— 那由 `目标架构` 之后的 `申请()` 决定。
fn 后端生成(方案: &方案) -> Option<Vec<u8>> {
    #[cfg(target_arch = "aarch64")]
    {
        aarch64::生成(方案)
    }
    #[cfg(not(target_arch = "aarch64"))]
    {
        x86_64::生成(方案)
    }
}

/// 写一条「返回 42」的最小机器码进可执行内存，**真调用一次**（M184）。
///
/// 这是路线图 §M184 那条「开工第一件事」的常驻版：Apple Silicon 上 JIT 的失败
/// 模式是**启动即死**（缺 `MAP_JIT` / 缺 `allow-jit` 权限 / 没刷 I-cache），
/// 不是异常、没有栈、什么都没有。有了这条自检，CI 就能把
/// 「这台机器的 JIT 环境不通」和「编码器写错了」**分开** —— 少查一天。
///
/// 它验证的正是「写机器码 → 刷缓存 → 跳进去 → 拿到返回值」这条完整链：
/// `申请`（macOS 带 MAP_JIT）· `jit写允许/禁止`（`pthread_jit_write_protect_np`）
/// · `刷指令缓存`（`sys_icache_invalidate`）。
pub fn 自检() -> Result<i64, String> {
    if !支持() {
        return Err("这个架构没有 JIT 后端（只有 x86-64 与 ARM64）".to_string());
    }
    // `mov w0, #42` / `ret`
    #[cfg(target_arch = "aarch64")]
    let 码: Vec<u8> = {
        let mut v = Vec::with_capacity(8);
        v.extend_from_slice(&(0x5280_0000u32 | (42 << 5)).to_le_bytes());
        v.extend_from_slice(&0xD65F03C0u32.to_le_bytes());
        v
    };
    // `mov eax, 42` / `ret`
    #[cfg(not(target_arch = "aarch64"))]
    let 码: Vec<u8> = vec![0xB8, 42, 0, 0, 0, 0xC3];

    let 块 = 申请(码.len()).ok_or_else(|| {
        "申请可执行内存失败（macOS 上多半是缺 MAP_JIT 或没有 JIT 权限）".to_string()
    })?;
    jit写允许();
    // SAFETY: `块` 至少有 `码.len()` 字节，且刚申请、还没人用过。
    unsafe {
        std::ptr::copy_nonoverlapping(码.as_ptr(), 块.地, 码.len());
    }
    刷指令缓存(块.地, 码.len());
    jit写禁止();
    // SAFETY: 约定好的签名是 `extern "C" fn() -> i64`；上面写的正是「返回 42」。
    let f: extern "C" fn() -> i64 = unsafe { std::mem::transmute(块.地) };
    Ok(f())
}

/// 编译一个循环。编不出来（形态不认识 / 平台不支持 / 拿不到内存）给 `None`。
/// M357：认循环失败缓存 —— 同形循环（重复源码块里的未支持形状）失败一次后
/// 不再重复走一遍识别/报错（失败也按「形状」共享；不限位置，因为原因只由
/// 指令序列与类型提示决定，与行号/绝对 ip 无关）。
thread_local! {
    static 认循环失败缓存: std::cell::RefCell<HashMap<String, String>> =
        std::cell::RefCell::new(HashMap::new());
}

fn 认循环失败键(
    ins: &[crate::Instr],
    起: usize,
    终: usize,
    提示: &HashMap<槽位, 类型>,
    引用元素型: &HashMap<槽位, 类型>,
    遍历元素: 类型,
) -> String {
    use std::fmt::Write;
    let mut k = String::with_capacity(256);
    for x in ins.get(起..终).unwrap_or(&[]) {
        let _ = write!(k, "{}:{}:{}:{};", x.op, x.a, x.b, x.c);
    }
    let mut v: Vec<String> = 提示.iter().map(|(位, t)| format!("{:?}:{:?}", 位, t)).collect();
    v.sort();
    k.push_str(&v.join(","));
    k.push('|');
    let mut v: Vec<String> = 引用元素型.iter().map(|(位, t)| format!("{:?}:{:?}", 位, t)).collect();
    v.sort();
    k.push_str(&v.join(","));
    let _ = write!(k, "|{:?}", 遍历元素);
    k
}

fn 查失败缓存(键: &str) -> Option<String> {
    认循环失败缓存.with(|c| c.borrow().get(键).cloned())
}

fn 存失败缓存(键: String, 因: &str) {
    认循环失败缓存.with(|c| {
        let mut m = c.borrow_mut();
        if m.len() >= 512 {
            m.clear();
        }
        m.insert(键, 因.to_string());
    });
}

pub fn 编译(
    指令们: &[crate::Instr],
    常量们: &[Val],
    names: &[String],
    names_base: usize,
    起: usize,
    终: usize,
    提示: &HashMap<槽位, 类型>,
    引用元素型: &HashMap<槽位, 类型>,
    遍历元素: 类型,
    内联表: &HashMap<usize, 内联体>,
) -> Option<已编> {
    if !支持() {
        return None;
    }
    let 失败键 = if 内联表.is_empty() {
        Some(认循环失败键(指令们, 起, 终, 提示, 引用元素型, 遍历元素))
    } else {
        None
    };
    if let Some(键) = &失败键 {
        if let Some(因) = 查失败缓存(键) {
            if std::env::var("JISHI_JIT_DEBUG").is_ok() || std::env::var("JISHI_JIT").as_deref() == Ok("调试") {
                eprintln!("[jit] 抬头 {起} 回跳 {终} 编不了：{因}");
            }
            return None;
        }
    }
    let 方案 = match 认循环(
        指令们, 常量们, names, names_base, 起, 终, 提示, 引用元素型, 遍历元素, 内联表,
    ) {
        Ok(x) => x,
        Err(因) => {
            if let Some(键) = &失败键 {
                存失败缓存(键.clone(), 因);
            }
            if std::env::var("JISHI_JIT_DEBUG").is_ok() || std::env::var("JISHI_JIT").as_deref() == Ok("调试") {
                eprintln!("[jit] 抬头 {起} 回跳 {终} 编不了：{因}");
            }
            return None;
        }
    };
    // M357：编译缓存 —— 同形循环（重复出现的相同指令序列/槽型）复用机器码。
    // 产物里没有绝对地址/行号，键只看「机器码会读的东西」；出口/中断口等宿主
    // 元数据仍取当前 方案 的（每个循环位置不同）。
    let 探针 = std::env::var_os("JISHI_JIT_DUMP_ARM").is_some()
        || std::env::var_os("JISHI_JIT_DUMP").is_some();
    let 缓存键 = if 探针 { None } else { Some(方案键(&方案)) };
    if let Some(键) = &缓存键 {
        if let Some((入口, 块)) = 查循环码缓存(键) {
            return Some(已编::从方案(方案, 入口, 块));
        }
    }
    let 码 = match 后端生成(&方案) {
        Some(x) => x,
        None => {
            if std::env::var("JISHI_JIT_DEBUG").is_ok() || std::env::var("JISHI_JIT").as_deref() == Ok("调试") {
                eprintln!("[jit] 抬头 {起} 回跳 {终} 编不了：有跳转找不到落点");
            }
            return None;
        }
    };
    if std::env::var("JISHI_JIT_DUMP").is_ok() {
        let 十六: Vec<String> = 码.iter().map(|b| format!("{b:02X}")).collect();
        eprintln!("[jit] {} 字节：{}", 码.len(), 十六.join(" "));
    }
    // ARM64 编码探针（M184）：
    //
    // 开发机是 x86-64，**跑不了** ARM 机器码，那怎么验第二个后端的编码？
    // 让它**在这个架构上也编一遍**、把字节打出来 —— 判据就能在 x86 上检查
    // 「该发的指令发了、跳转偏移补对了」。CI 的 macos-arm64 上再拿同一份探针
    // 与**真正在跑的那份**对比，两边必须逐字节相同。
    //
    // 正常情况下没人会设这个变量；它只在判据里出现，零运行时开销（一次 getenv）。
    if std::env::var("JISHI_JIT_DUMP_ARM").is_ok() {
        // **M324**：把六个帮手的地址也打出来 —— `tools/arm_jit_emu.py`
        // （本地用 unicorn 模拟 ARM64 机器码的对拍工具）靠它给 `blr` 装桩。
        eprintln!(
            "[jit-arm-助]\t读元素整数={:#x}\t读元素浮点={:#x}\t追加元素={:#x}\t写元素={:#x}\t取长度列表={:#x}\t计数元素={:#x}\t索引元素={:#x}",
            读元素整数 as usize,
            读元素浮点 as usize,
            追加元素 as usize,
            写元素 as usize,
            取长度列表 as usize,
            计数元素 as usize,
            索引元素 as usize,
        );
        match aarch64::生成(&方案) {
            Some(码) => {
                let 十六: Vec<String> = 码.iter().map(|b| format!("{b:02X}")).collect();
                eprintln!("[jit-arm] {} 字节：{}", 码.len(), 十六.join(" "));
            }
            None => eprintln!("[jit-arm] 编不了（跳转落点缺失或超出范围）"),
        }
    }
    let 块 = std::rc::Rc::new(申请(码.len())?);
    let 地 = 块.地;
    // SAFETY: `码` 是刚发出来的机器码，`块` 至少有 `码.len()` 字节可写可执行。
    // `jit写允许` 只在 macOS + ARM64 上真的做事（见它的说明）。
    jit写允许();
    unsafe {
        std::ptr::copy_nonoverlapping(码.as_ptr(), 地, 码.len());
    }
    刷指令缓存(地, 码.len());
    jit写禁止();
    // SAFETY: 约定好的签名是 `extern "C" fn(*mut i64, *const i64) -> i64`，
    // 生成码就是这么写的（两个参数从 rcx/rdx 或 rdi/rsi 取，返回值放 rax）。
    let 入口: 入口 = unsafe { std::mem::transmute(地) };
    if let Some(键) = 缓存键 {
        存循环码缓存(键, 入口, std::rc::Rc::clone(&块));
    }
    Some(已编::从方案(方案, 入口, 块))
}

/// M357：编译缓存键（只覆盖机器码生成会读的东西：IR 指令序列、槽型、
/// 有没有引用槽、是不是遍历、标签数；不含行号/绝对 ip/常量内容）。
fn 方案键(方案: &方案) -> String {
    format!(
        "{:?}|{:?}|{}|{}|{}",
        方案.指令们, 方案.槽型, 方案.有引用 as u8, 方案.是遍历 as u8, 方案.标数
    )
}

thread_local! {
    static 循环码缓存: std::cell::RefCell<HashMap<String, (入口, std::rc::Rc<内存块>)>> =
        std::cell::RefCell::new(HashMap::new());
}

fn 查循环码缓存(键: &str) -> Option<(入口, std::rc::Rc<内存块>)> {
    循环码缓存.with(|c| c.borrow().get(键).map(|(e, b)| (*e, std::rc::Rc::clone(b))))
}

fn 存循环码缓存(键: String, 入口: 入口, 块: std::rc::Rc<内存块>) {
    循环码缓存.with(|c| {
        let mut m = c.borrow_mut();
        if m.len() >= 512 {
            m.clear();
        }
        m.insert(键, (入口, 块));
    });
}

impl 已编 {
    fn 从方案(
        方案: 方案,
        入口: 入口,
        块: std::rc::Rc<内存块>,
    ) -> 已编 {
        已编 {
            槽们: 方案.槽们,
            槽型: 方案.槽型,
            只计数: 方案.只计数,
            常量项: 方案.常量项,
            实例方法: 方案.实例方法,
            省字典撤销: 方案.省字典撤销,
            出口: 方案.出口,
            中断口: 方案.中断口,
            是遍历: 方案.是遍历,
            调用点: 方案.调用点,
            有追加: 方案.有追加,
            有写入: 方案.有写入,
            内置点: 方案.内置点,
            文本内置点: 方案.文本内置点,
            遍历元素: 方案.遍历元素,
            入口,
            _块: 块,
        }
    }
}

// ---------------------------------------------------------------------------
// 热点计数
// ---------------------------------------------------------------------------

/// 回跳多少次之后开始编。**一次编译几十微秒**，对几百次的循环不值当。
/// 默认热度阈值：一条回边转够这么多圈才试着编。
///
/// 📌 **按 VM 可改**（M186）：常驻 VM 里一帧最多一次回边 ⇒ 1000 圈要 ~17 秒
/// 才热起来，游戏等不起 ⇒ `图形.运行` 之后由 wasm 入口调 `设阈值(60)`。
/// 一次性程序用默认值（它们根本活不到 1000 圈以外）。
// 📌 M357：1000 → 64（与 Tier 1 默认阈值对齐）。合形循环有编译缓存、进入
// 守卫的元数据也改成共享 Rc，编译一次的成本摊得更薄；小循环（几百圈）也能
// 及时进机器码。语义不变，只是「何时开始编」。
pub const 默认阈值: u32 = 64;

/// M357：函数级 JIT 默认阈值 1000 → **256**。两个边界决定不能降到 64：
/// ① M190 的深递归语义（`试函数jit` 只在帧深 ≤200 时计数，256 保证它在
///    200 层内永远到不了阈值，`数(1500)` 仍由解释器报「递归层数太深」）；
/// ② M356 的 Tier 2 默认阈值 128（50 次不编、200 次编）：旧函数 JIT 在 200 次
///    内不能抢先接管纯数值函数，否则 Tier 2 的默认样本观察不到。
pub const 函数默认阈值: u32 = 256;

/// 「这个循环已经编好了」的哨兵。
///
/// 🔴 M182 修的一个真缺陷：原来是「计数到阈值 ⇒ 试一次编译」，编好之后计数停在
/// 阈值上，`记一步` 从此返回 `false` ⇒ **编好的循环再也没被进过**。
/// 后果：一个函数被调用 100 次，只有跨阈值那一次享受 JIT，另 99 次全走解释器。
/// 现在编好之后把计数钉成这个哨兵，`记一步` 每次都返回 `true`（进 JIT 之前
/// 仍要过类型守卫），而 `封存`（黑名单）还是 `u32::MAX`。
const 已编好: u32 = u32::MAX - 1;

/// JIT 的全部可变状态。挂在 `VM` 上。
pub struct 状态 {
    开: bool,
    /// 环境变量把它关掉了（`JISHI_JIT=0`）。
    ///
    /// 🔴 **优先级最高**：`--不用jit` 只是「这次别用」，而 `JISHI_JIT=0` 是
    /// 「这个环境里别用」—— 判据与 A/B 靠的正是后者，命令行再给一遍 `设开(真)`
    /// 不能把它翻回来。
    环境关: bool,
    已关: bool,
    /// `JISHI_JIT=调试` 时把「编了哪段 / 为什么没编」打到 stderr。
    调试: bool,
    /// 直接映射的热度计数（`(ip + 代码号 * 64) & 511`）。
    ///
    /// 🔴 **为什么不是 `HashMap`**：这条计数在**每一次回跳**上都要摸一次。
    /// `HashMap` 一次查找 ~20 ns，而一次循环迭代才 ~100 ns —— 那就是 20% 的税。
    /// 直接映射表是一次乘加 + 一次数组索引（~1 ns），代价是**可能撞车**：
    /// 撞了只是「某个循环少算了几次热度」（少编一个循环，慢但正确）。
    计数: [u32; 4096],
    /// `(代码号, 抬头) → 结果`。`None` = 试过了，编不出来（黑名单）。
    结果: HashMap<(usize, usize), Option<std::rc::Rc<已编>>>,
    /// M357：当前正在用的已编对象（避免每次进入都克隆元数据）。
    /// 循环热度阈值（M186 起是**每个 VM 一份**，见 `默认阈值` 的说明）。
    阈值: u32,
    /// 函数级 JIT 热度阈值（M190；与循环阈值分开，M357 起循环降到 64、函数仍 1000）。
    函数阈值: u32,
    /// **函数级 JIT 的表**（M190）：`Func.id → 状态`。
    ///
    /// 与循环那张表分开：循环的键是 `(代码号, 抬头)`，函数的键是**函数身份**
    /// （`Func.id`）—— 同一个函数可能被多个循环调用，热度该合起来算。
    函数表: HashMap<usize, 函数态>,
}

impl Default for 状态 {
    fn default() -> Self {
        Self::new()
    }
}

fn 位次(代码号: usize, 回跳ip: usize) -> usize {
    // M357：512 → 4096 槽。512 时，重复源码块里的各循环回跳下标必然互撞；
    // 一个**编不了**的外层循环（如嵌套循环）把撞到的槽钉成封存哨兵，会把
    // 同槽的内层循环一起「封死」，永远进不了机器码（实测重复块场景丢 1/3）。
    (回跳ip.wrapping_add(代码号.wrapping_mul(64))) & 4095
}

impl 状态 {
    pub fn new() -> Self {
        // 环境变量能一票关掉（判据、A/B、用户排障都用得上）
        let 原 = std::env::var("JISHI_JIT").unwrap_or_default();
        // 🔴 **ARM64 编码探针自己开**（M184）：设了 `JISHI_JIT_DUMP_ARM` 就强制打开
        // JIT 与调试输出，**不受 `JISHI_JIT=0` 影响**。
        //
        // 为什么：判据只关心「ARM 后端把这段字节码编成什么」，这件事与「这次运行
        // 用不用 JIT」无关。M184 的第一版没这么写，判据就时好时坏 —— 同一个脚本
        // 在这条判据里能编、在那条里编不了，查了很久才发现是开关状态在作怪。
        // 探针必须**确定性**，不能依赖任何运行时开关。
        let 探针 = std::env::var("JISHI_JIT_DUMP_ARM").is_ok();
        // M359：统一开关口径 —— `JISHI_JIT=0`（ARM 探针除外）与 `JISHI_NO_TIER1=1`
        // 都关闭全部 JIT 层；`JISHI_NO_OLD_JIT=1` 只关旧 loop/函数 JIT（并轨对比用）。
        let 环境关 = (原 == "0" && !探针)
            || crate::环境开关为真("JISHI_NO_TIER1")
            || crate::环境开关为真("JISHI_NO_OLD_JIT");
        let 开 = !环境关 && 支持();
        let 调试 = 探针 || 原 == "调试" || 原 == "debug" || std::env::var("JISHI_JIT_DEBUG").is_ok();
        状态 { 开, 环境关, 已关: false, 调试, 计数: [0; 4096], 结果: HashMap::new(),
               阈值: 默认阈值, 函数阈值: 函数默认阈值, 函数表: HashMap::new() }
    }

    /// 运行时开关（`--不用jit`）。关掉之后**已经编好的也不再进**。
    ///
    /// ⚠️ `JISHI_JIT=0` 时这里**永远是关**（见 `环境关` 的说明）。
    pub fn 设开(&mut self, 开: bool) {
        self.开 = 开 && !self.环境关 && 支持();
    }

    pub fn 开着(&self) -> bool {
        self.开 && !self.环境关 && !self.已关
    }

    pub fn 调试么(&self) -> bool {
        self.调试
    }

    /// 改这个 VM 的热度阈值（M186，常驻 VM 用）。
    ///
    /// ⚠️ **已经记下的计数不清零**：一个已经转了 500 圈的循环，阈值降到 60 之后
    /// 下一圈（第 501 圈）就会命中 `*c == 阈值` 吗？不会 —— 条件是 `*c < 阈值`，
    /// 500 已经不满足了，于是它**永远**停在等阈值那一步。所以降阈值必须配
    /// **把超过新阈值的计数夹回去**，否则「降阈值」在最需要它的那个循环上失效。
    pub fn 设阈值(&mut self, n: u32) {
        let n = n.max(1);
        self.阈值 = n;
        self.函数阈值 = n;
        for c in self.计数.iter_mut() {
            // `已编好` / 封存 的哨兵值原样留着（它们是 u32::MAX 与 MAX-1）
            if *c < u32::MAX - 1 && *c > n {
                *c = n;
            }
        }
    }

    /// 这个回边又转了一圈。返回 `true` = 该进 [`crate::jit::编译`] 那条路了
    /// （**跨阈值那一次**，以及**编好之后的每一次**）。
    #[inline]
    pub fn 记一步(&mut self, 代码号: usize, 回跳ip: usize) -> bool {
        let c = &mut self.计数[位次(代码号, 回跳ip)];
        if *c == 已编好 {
            return true;
        }
        if *c < self.阈值 {
            *c += 1;
            return *c == self.阈值;
        }
        false
    }

    /// 编好了：以后每次回边都进 JIT。
    pub fn 标记已编(&mut self, 代码号: usize, 回跳ip: usize) {
        self.计数[位次(代码号, 回跳ip)] = 已编好;
    }

    /// 把热度钉死（编不了 / 跑不了都走这里）—— 以后不再试。
    pub fn 封存(&mut self, 代码号: usize, 回跳ip: usize) {
        self.计数[位次(代码号, 回跳ip)] = u32::MAX;
    }

    pub fn 取(&self, 代码号: usize, 抬头: usize) -> Option<&Option<std::rc::Rc<已编>>> {
        self.结果.get(&(代码号, 抬头))
    }

    pub fn 存(&mut self, 代码号: usize, 抬头: usize, 值: Option<std::rc::Rc<已编>>) {
        self.结果.insert((代码号, 抬头), 值);
    }

    /// 编好的循环数（判据与统计用）。
    pub fn 已编数(&self) -> usize {
        self.结果.values().filter(|x| x.is_some()).count()
    }

    /// 编好的**函数**数（M190，判据与统计用）。
    pub fn 已编函数数(&self) -> usize {
        self.函数表.values().filter(|x| matches!(x, 函数态::编好(_))).count()
    }

    /// 这个函数第 N 次被调用 —— 返回 `true` 表示「该试着编了」。
    ///
    /// 🔴 与循环 JIT 同一条规矩：**编不了就封存**，以后不再试（否则每个调用点
    /// 都要走一遍「认形态 → 失败」，那比不编还慢）。
    pub fn 函数记一次(&mut self, id: usize) -> bool {
        let 阈值 = self.函数阈值;
        函数该编(&mut self.函数表, id, 阈值)
    }

    /// 取编好的函数（没编好 / 封存了都给 `None`）。
    pub fn 函数取(&self, id: usize) -> Option<&已编函数> {
        match self.函数表.get(&id) {
            Some(函数态::编好(x)) => Some(x),
            _ => None,
        }
    }

    /// 存编译结果：`None` = 编不了，封存。
    pub fn 函数存(&mut self, id: usize, 值: Option<已编函数>) {
        match 值 {
            Some(x) => {
                self.函数表.insert(id, 函数态::编好(x));
            }
            None => {
                self.函数表.insert(id, 函数态::封存);
            }
        }
    }

    /// 这个函数是不是已经封存了（编不了 / 跑不了）。
    pub fn 函数封存了(&self, id: usize) -> bool {
        matches!(self.函数表.get(&id), Some(函数态::封存))
    }
}

// ---------------------------------------------------------------------------
// 函数级 JIT（M190，见 D114）
// ---------------------------------------------------------------------------

/// 函数级 JIT 认得出来的形态。
///
/// 只有这么点信息是有意的：**认得出什么**与**怎么发码**分开写，
/// 前者在这里、后者在 `x86_64::生成函数` / （将来的）`aarch64::生成函数`。
#[derive(Clone)]
pub struct 函数方案 {
    /// 形参个数（1–8）。
    pub 参数数: usize,
    /// 用到的局部槽个数（含形参），帧大小按它算。
    pub 槽数: usize,
    /// 编译期看到的「调自己」用的全局槽号 —— **进机器码之前**宿主必须核对
    /// `globals[k]` 仍然指向这个函数（基石里函数是值，能被重新赋值）。
    pub 自递归全局: Vec<usize>,
    /// M358：返回值类别（整数或布尔；布尔让递归/谓词函数也能进函数级 JIT）。
    pub 返回型: 返回型,
}

/// M358：函数级 JIT 支持的标量类别（参数仍是整数；返回值可为布尔）。
#[derive(Clone, Copy, PartialEq, Eq)]
pub enum 返回型 {
    整数,
    布尔,
}

#[derive(Clone, Copy, PartialEq, Eq)]
enum 值型 {
    整数,
    布尔,
    函数值,
}

/// M358：函数级 JIT 的常量读取 —— 整数或布尔（布尔按 0/1）。
pub(super) fn 取函数常量(常量们: &[Val], a: i64) -> Option<(i64, 返回型)> {
    match 常量们.get(a as usize)? {
        Val::Int(x) if x.get() >= i64::MIN as i128 && x.get() <= i64::MAX as i128 => {
            Some((x.get() as i64, 返回型::整数))
        }
        Val::Bool(b) => Some((*b as i64, 返回型::布尔)),
        _ => None,
    }
}

pub(super) fn 取函数常数值(常量们: &[Val], a: i64) -> Option<i64> {
    取函数常量(常量们, a).map(|x| x.0)
}

/// 去掉编译器**自动补的那条「返回 空」尾巴**：`LOAD_CONST <非整数>; RETURN`。
///
/// 为什么必须去：每个函数末尾都有一条隐式 `返回 空`（fib 的字节码第 19–20 条），
/// 而函数级 JIT 只认整数 —— 那条尾巴会让**所有**函数都判「常量不是整数」，
/// 于是这一站对任何函数都不生效（写第一版时就撞在这上面）。
/// 它在这种函数里是**不可达**的（每条路径都显式 `返回`），去掉不影响语义；
/// 真走到那儿就由后端发 `jmp 去优化`，交给解释器。
pub fn 有效指令<'a>(指令们: &'a [crate::Instr], 常量们: &[Val]) -> &'a [crate::Instr] {
    let mut 长 = 指令们.len();
    if 长 >= 2 {
        let 倒二 = &指令们[长 - 2];
        let 倒一 = &指令们[长 - 1];
        let 是空常量 = 常量们
            .get(倒二.a as usize)
            .map(|v| !matches!(v, Val::Int(_) | Val::Bool(_)))
            .unwrap_or(false);
        if 倒二.op == crate::op::LOAD_CONST && 倒一.op == crate::op::RETURN && 是空常量 {
            长 -= 2;
        }
    }
    &指令们[..长]
}

/// M358：函数级 JIT 的逐指令栈深（CFG 数据流，BFS 不动点）。
///
/// 旧版代码gen 用线性扫描维护 `深`：一旦遇到 `如果` 的三元值汇合（两条
/// 分支压值后跳同一目标），线性栈深就和运行期对不上，之后所有栈槽偏移全错
/// （症状：布尔表达的 `或` 永远为真）。这里在编译期算好每条指令入口的真实
/// 栈深，分支汇合不一致直接拒编。
pub(super) fn 函数栈深(指令们: &[crate::Instr]) -> Option<Vec<usize>> {
    use crate::op;
    let n = 指令们.len();
    if n == 0 {
        return Some(Vec::new());
    }
    let mut 深 = vec![usize::MAX; n];
    let mut 栈: Vec<usize> = vec![0];
    深[0] = 0;
    let 设定 = |深: &mut Vec<usize>, 栈: &mut Vec<usize>, i: usize, d: usize| -> Option<()> {
        if 深[i] == usize::MAX {
            深[i] = d;
            栈.push(i);
            Some(())
        } else if 深[i] == d {
            Some(())
        } else {
            None
        }
    };
    while let Some(i) = 栈.pop() {
        let d = 深[i];
        let ins = &指令们[i];
        match ins.op {
            op::RETURN => {}
            op::JUMP => {
                if ins.a < 0 || ins.a as usize >= n {
                    return None;
                }
                设定(&mut 深, &mut 栈, ins.a as usize, d)?;
            }
            op::POP_JUMP_IF_FALSE | op::POP_JUMP_IF_TRUE => {
                if d == 0 || ins.a < 0 || ins.a as usize >= n {
                    return None;
                }
                let d2 = d - 1;
                设定(&mut 深, &mut 栈, ins.a as usize, d2)?;
                if i + 1 < n {
                    设定(&mut 深, &mut 栈, i + 1, d2)?;
                }
            }
            _ => {
                let d2 = match ins.op {
                    op::LOAD_CONST | op::LOAD_FAST | op::LOAD_GLOBAL => d + 1,
                    op::STORE_FAST | op::POP_TOP => d.checked_sub(1)?,
                    op::DUP_TOP => d + 1,
                    op::BIN_OP | op::COMPARE => d.checked_sub(1)?,
                    op::UNARY_OP => d,
                    op::BIN_FF | op::BIN_FC => d + 1,
                    op::CALL => {
                        let a = usize::try_from(ins.a).ok()?;
                        if a == 0 || d < a + 1 { return None; }
                        d - a
                    }
                    _ => return None,
                };
                if i + 1 < n {
                    设定(&mut 深, &mut 栈, i + 1, d2)?;
                }
            }
        }
    }
    // 不可达指令（如 `如果` 分支后的死 `JUMP`）：不参与栈深语义，代码gen 不会
    // 执行它们；给 0 让后续仍可发码（若不可达段里有依赖真实栈深的操作，
    // 后端自己的深度检查会拒编并回退解释器）。
    for x in 深.iter_mut() {
        if *x == usize::MAX {
            *x = 0;
        }
    }
    Some(深)
}

/// 认一个函数能不能编（M190 第一道闸；M358 扩布尔返回/谓词/递归）。
///
/// 只认这样一种函数：**参数全整数、返回整数或布尔、无闭包、无默认参数**，
/// 函数体只用 `+ - *` / 比较 / 布尔常量与 `非` / `如果` / `返回` /
/// **对自己的一次调用**。别的一律 `Err`（调用方据此把这个函数封存，以后不再试）。
/// **M248**：函数级 JIT 的指令数上限（M190 定的 200 太窄）。
///
/// 📌 实测（`build/t_bench.jsh`，100 条 `s = s + i*2` 的直线函数，外层调 20 万次）：
/// 200 时编不了、1675 ms；800 时编好了、97 ms —— **15.8 倍**。
const 指令上限: usize = 800;

fn 认函数_一种(
    指令们: &[crate::Instr],
    常量们: &[Val],
    参数数: usize,
    返回: 返回型,
) -> Result<(usize, Vec<usize>), String> {
    let 总 = 指令们.len();
    let mut 槽数 = 参数数;
    let mut 槽型: Vec<值型> = vec![值型::整数; 参数数.max(1)];
    // 值栈：`Some(k)` = 这个值来自 `LOAD_GLOBAL k`（可以当被调者），`None` = 普通值。
    let mut 种: Vec<Option<usize>> = Vec::new();
    let mut 型栈: Vec<值型> = Vec::new();
    let mut 自递归全局: Vec<usize> = Vec::new();
    let 期望返回 = match 返回 { 返回型::整数 => 值型::整数, 返回型::布尔 => 值型::布尔 };

    for ins in 指令们 {
        match ins.op {
            crate::op::LOAD_CONST => {
                let (_, t) = 取函数常量(常量们, ins.a)
                    .ok_or("常量不是整数或布尔（浮点/文本留给下一版）")?;
                种.push(None);
                型栈.push(if t == 返回型::整数 { 值型::整数 } else { 值型::布尔 });
            }
            crate::op::LOAD_FAST => {
                if !(0..16).contains(&ins.a) {
                    return Err("局部槽号越界（只认 0–15）".into());
                }
                let k = ins.a as usize;
                槽数 = 槽数.max(k + 1);
                if 槽型.len() <= k {
                    槽型.resize(k + 1, 值型::整数);
                }
                种.push(None);
                型栈.push(槽型[k]);
            }
            crate::op::STORE_FAST => {
                if !(0..16).contains(&ins.a) {
                    return Err("局部槽号越界（只认 0–15）".into());
                }
                let k = ins.a as usize;
                槽数 = 槽数.max(k + 1);
                let t = 型栈.pop().ok_or("存槽时值栈是空的")?;
                种.pop().ok_or("存槽时值栈是空的")?;
                if 槽型.len() <= k {
                    槽型.resize(k + 1, 值型::整数);
                }
                槽型[k] = t;
            }
            crate::op::POP_TOP => {
                if 种.pop().is_none() {
                    return Err("弹栈时值栈是空的".into());
                }
                型栈.pop().ok_or("弹栈时值栈是空的")?;
            }
            crate::op::DUP_TOP => {
                let t = *型栈.last().ok_or("复制栈顶时值栈是空的")?;
                let s = *种.last().ok_or("复制栈顶时值栈是空的")?;
                型栈.push(t);
                种.push(s);
            }
            crate::op::LOAD_GLOBAL => {
                if ins.a < 0 {
                    return Err("全局槽号是负数".into());
                }
                种.push(Some(ins.a as usize));
                型栈.push(值型::函数值);
            }
            crate::op::BIN_OP => {
                match 认运算(ins.a) {
                    Some(运算::加) | Some(运算::减) | Some(运算::乘) => {}
                    _ => {
                        return Err("函数级 JIT 只认 + - *（整除/取余/真除留给下一版）".into())
                    }
                }
                if 型栈.len() < 2 {
                    return Err("二元运算前面值栈不够深".into());
                }
                let r = 型栈.pop().unwrap();
                let l = 型栈.pop().unwrap();
                if l != 值型::整数 || r != 值型::整数 {
                    return Err("函数级 JIT 的算术只认整数".into());
                }
                种.pop();
                种.pop();
                种.push(None);
                型栈.push(值型::整数);
            }
            crate::op::BIN_FF | crate::op::BIN_FC => {
                match 认运算(ins.c) {
                    Some(运算::加) | Some(运算::减) | Some(运算::乘) => {}
                    _ => {
                        return Err("函数级 JIT 只认 + - *（整除/取余/真除留给下一版）".into())
                    }
                }
                if !(0..16).contains(&ins.a) {
                    return Err("局部槽号越界（只认 0–15）".into());
                }
                let k = ins.a as usize;
                槽数 = 槽数.max(k + 1);
                if 槽型.get(k).copied().unwrap_or(值型::整数) != 值型::整数 {
                    return Err("函数级 JIT 的算术只认整数".into());
                }
                if ins.op == crate::op::BIN_FF {
                    if !(0..16).contains(&ins.b) {
                        return Err("局部槽号越界（只认 0–15）".into());
                    }
                    let j = ins.b as usize;
                    槽数 = 槽数.max(j + 1);
                    if 槽型.get(j).copied().unwrap_or(值型::整数) != 值型::整数 {
                        return Err("函数级 JIT 的算术只认整数".into());
                    }
                } else {
                    let (_, t) = 取函数常量(常量们, ins.b).ok_or("常量不是整数或布尔")?;
                    if t != 返回型::整数 {
                        return Err("函数级 JIT 的算术只认整数".into());
                    }
                }
                种.push(None);
                型栈.push(值型::整数);
            }
            crate::op::COMPARE => {
                认比较(ins.a).ok_or("比较码不认识")?;
                if 型栈.len() < 2 {
                    return Err("比较前面值栈不够深".into());
                }
                let r = 型栈.pop().unwrap();
                let l = 型栈.pop().unwrap();
                if l != 值型::整数 || r != 值型::整数 {
                    return Err("函数级 JIT 的比较只认整数".into());
                }
                种.pop();
                种.pop();
                种.push(None);
                型栈.push(值型::布尔);
            }
            crate::op::UNARY_OP => {
                if ins.a != 1 {
                    return Err("函数级 JIT 的一元运算只认 `非`（取负留给下一版）".into());
                }
                let v = 型栈.pop().ok_or("一元运算前面值栈是空的")?;
                种.pop().ok_or("一元运算前面值栈是空的")?;
                if v == 值型::函数值 {
                    return Err("函数级 JIT 不能对函数值做一元运算".into());
                }
                种.push(None);
                型栈.push(值型::布尔);
            }
            crate::op::POP_JUMP_IF_FALSE | crate::op::POP_JUMP_IF_TRUE => {
                if !(0..=总 as i64).contains(&ins.a) {
                    return Err("跳转目标越界".into());
                }
                let t = 型栈.pop().ok_or("条件跳转前面没有值")?;
                种.pop().ok_or("条件跳转前面没有值")?;
                if t == 值型::函数值 {
                    return Err("条件跳转不能拿函数值当真值".into());
                }
            }
            crate::op::JUMP => {
                if !(0..=总 as i64).contains(&ins.a) {
                    return Err("跳转目标越界".into());
                }
            }
            crate::op::RETURN => {
                let t = 型栈.pop().ok_or("返回时值栈是空的")?;
                种.pop().ok_or("返回时值栈是空的")?;
                if t != 期望返回 {
                    return Err("返回值的类型与推断不一致".into());
                }
            }
            crate::op::CALL => {
                let 实参 = ins.a as usize;
                if 实参 != 参数数 {
                    return Err("调用的实参个数与形参不一致".into());
                }
                if 种.len() < 实参 + 1 || 型栈.len() < 实参 + 1 {
                    return Err("调用时值栈不够深".into());
                }
                let 起点 = 种.len() - 实参 - 1;
                for k in 0..实参 {
                    if 型栈[起点 + 1 + k] != 值型::整数 {
                        return Err("函数级 JIT 的实参只认整数".into());
                    }
                }
                match 种[起点] {
                    Some(k) => {
                        if !自递归全局.contains(&k) {
                            自递归全局.push(k);
                        }
                    }
                    None => return Err("被调者不是全局函数（闭包/局部值不认）".into()),
                }
                for _ in 0..实参 + 1 {
                    种.pop();
                    型栈.pop();
                }
                种.push(None);
                型栈.push(期望返回);
            }
            _ => {
                return Err(
                    "函数体里有 JIT 不认识的指令（下标 / 属性 / 方法 / 嵌套 / 异常…）".into(),
                )
            }
        }
    }
    Ok((槽数, 自递归全局))
}

pub fn 认函数(
    指令们: &[crate::Instr],
    常量们: &[Val],
    参数数: usize,
) -> Result<函数方案, String> {
    let 指令们 = 有效指令(指令们, 常量们);
    if 参数数 == 0 || 参数数 > 8 {
        return Err("函数级 JIT 只认 1~8 个形参".into());
    }
    if 指令们.is_empty() {
        return Err("函数体是空的".into());
    }
    if 指令们.len() > 指令上限 {
        return Err(format!("函数太长（>{指令上限} 条指令）"));
    }
    match 认函数_一种(指令们, 常量们, 参数数, 返回型::整数) {
        Ok((槽数, 自递归全局)) => Ok(函数方案 {
            参数数, 槽数, 自递归全局, 返回型: 返回型::整数,
        }),
        Err(e整数) => match 认函数_一种(指令们, 常量们, 参数数, 返回型::布尔) {
            Ok((槽数, 自递归全局)) => Ok(函数方案 {
                参数数, 槽数, 自递归全局, 返回型: 返回型::布尔,
            }),
            Err(_) => Err(e整数),
        },
    }
}

/// 编好的函数：一块可执行内存 + 调用它要的元信息。
pub struct 已编函数 {
    参数数: usize,
    自递归全局: Vec<usize>,
    返回型: 返回型,
    /// `extern "C" fn(a, b, c, 旗: *mut i64) -> i64`
    ///
    /// 🔴 **为什么不是返回 `(i64, i64)`**（第一版就是那么写的，Windows 上直接错）：
    /// Win64 上 **16 字节的返回结构体走隐藏指针（sret）**，占用第 1 个参数寄存器
    /// `rcx` —— 于是我们的 `n` 跑到 `rdx` 去，`rcx` 变成了返回缓冲的地址，
    /// 机器码拿「指针」当 `n` 算，`n < 2` 永远不成立 ⇒ **无限递归**。
    /// 症状极具迷惑性：小规模（还没到热度阈值）全对，一旦真编上就撞栈。
    /// 改成「返回值 + 一个旗指针」：参数全在寄存器里，返回值只有一个 `i64`。
    /// **M248：参数走「数组指针」，而不是逐个位置传。**
    ///
    /// 为什么不用 `fn(i64 ×8, *mut i64)`：那样 Windows 上前 4 个进寄存器、
    /// 第 5+ 压栈；System V 前 6 个进寄存器、第 7+ 压栈；ARM64 前 8 个 ——
    /// **三套序言**，分叉一次就再也没人对得上。而且「前 3 个走寄存器」
    /// 在 Windows 上会把第 4 个（本在 `r9`）当栈参数读，**不崩、值是错的**。
    ///
    /// 换成两个指针之后：**两套 ABI 都是「前 2 个参数进寄存器」**，
    /// 序言只有一份代码；实参个数也变成运行期的事（1~8 走同一条路）。
    入口: extern "C" fn(*const i64, *mut i64) -> i64,
    /// 只是为了让内存在 `Drop` 时还回去（`入口` 指着它）。
    _块: 内存块,
}

impl 已编函数 {
    /// 形参个数。
    pub fn 参数数(&self) -> usize {
        self.参数数
    }

    /// 编译期看到的「调自己」用的全局槽号（调用前要核对）。
    pub fn 自递归全局(&self) -> &[usize] {
        &self.自递归全局
    }

    /// M358：返回值类别（整数 / 布尔）。
    pub fn 返回型(&self) -> 返回型 {
        self.返回型
    }

    /// 跑一次。返回 `(值, 标志)`：标志 0 = 正常，1 = 去优化（调用方走解释器）。
    /// `起始深` = 调用点当前的解释器帧数（机器码从它接着往 1000 数）。
    pub fn 调用(&self, 实参: [i64; 8], 起始深: usize) -> (i64, i64) {
        let mut 状态: [i64; 2] = [0, 起始深 as i64];
        // **M248**：实参走数组指针（见 `入口` 的说明）—— 序言按 `+8k` 取第 k 个，
        // 「传几个」不再影响调用约定。
        let v = (self.入口)(实参.as_ptr(), 状态.as_mut_ptr());
        (v, 状态[0])
    }
}

fn 后端生成函数(
    形: &函数方案,
    指令们: &[crate::Instr],
    常量们: &[Val],
) -> Option<Vec<u8>> {
    #[cfg(target_arch = "aarch64")]
    {
        aarch64::生成函数(形, 指令们, 常量们)
    }
    #[cfg(not(target_arch = "aarch64"))]
    {
        x86_64::生成函数(形, 指令们, 常量们)
    }
}

/// 编译一个函数。编不出来（形态不认识 / 平台不支持 / 拿不到内存）给 `None`。
pub fn 编译函数(
    形: &函数方案,
    指令们: &[crate::Instr],
    常量们: &[Val],
) -> Option<已编函数> {
    if !支持() {
        return None;
    }
    let 码 = 后端生成函数(形, 指令们, 常量们)?;
    if 码.is_empty() {
        return None;
    }
    if std::env::var("JISHI_JIT_DUMP").is_ok() {
        let 十六: Vec<String> = 码.iter().map(|b| format!("{b:02X}")).collect();
        eprintln!("[jit-func] {} 字节：{}", 码.len(), 十六.join(" "));
    }
    // ARM64 探针（M190 的第二刀）—— 与循环 JIT 的 `[jit-arm]` 同一个思路：
    // 本机是 x86-64，跑不了 ARM 码，那就在这个架构上也**编一遍**把字节打出来，
    // 判据才能检查「该发的指令发了、跳转偏移补对了」。
    // CI 的 macos-arm64 上再拿同一份探针与**真正在跑的那份**对比，必须逐字节相同。
    #[cfg(not(target_arch = "aarch64"))]
    if std::env::var("JISHI_JIT_DUMP_ARM").is_ok() {
        match aarch64::生成函数(形, 指令们, 常量们) {
            Some(码) => {
                let 十六: Vec<String> = 码.iter().map(|b| format!("{b:02X}")).collect();
                eprintln!("[jit-arm-func] {} 字节：{}", 码.len(), 十六.join(" "));
            }
            None => eprintln!("[jit-arm-func] 编不了"),
        }
    }
    let 块 = 申请(码.len())?;
    jit写允许();
    // SAFETY: `块` 至少有 `码.len()` 字节，且刚申请、还没人用过。
    unsafe {
        std::ptr::copy_nonoverlapping(码.as_ptr(), 块.地, 码.len());
    }
    刷指令缓存(块.地, 码.len());
    jit写禁止();
    // SAFETY: 约定好的签名是 `extern "C" fn(i64, i64, i64) -> (i64, i64)`，
    // 正好与发射器写的序言/尾声一致（见 D114）。
    // **M248**：与循环 JIT 的 `入口`（`fn(*mut i64, *const i64)`）同构 ——
    // 两个指针，前 2 个参数在两套 ABI 上都进寄存器。见 `已编函数::入口` 的说明。
    let 入口: extern "C" fn(*const i64, *mut i64) -> i64 =
        unsafe { std::mem::transmute(块.地) };
    Some(已编函数 { 参数数: 形.参数数, 自递归全局: 形.自递归全局.clone(), 返回型: 形.返回型, 入口, _块: 块 })
}

// ---------------------------------------------------------------------------
// 函数级 JIT 的热度表（M190）
// ---------------------------------------------------------------------------

/// 一个函数在 JIT 眼里的状态。
pub enum 函数态 {
    /// 还差多少圈到阈值。
    计(u32),
    /// 编好了。
    编好(已编函数),
    /// 编不了 / 跑不了 —— 以后不再试（与循环 JIT 的「封存」同一条规矩）。
    封存,
}

/// 函数级 JIT 的函数表与热度（挂在 [`状态`] 上）。
pub fn 函数该编(表: &mut HashMap<usize, 函数态>, id: usize, 阈值: u32) -> bool {
    match 表.get_mut(&id) {
        None => {
            表.insert(id, 函数态::计(1));
            false
        }
        Some(函数态::计(n)) => {
            *n += 1;
            if *n >= 阈值 {
                true
            } else {
                false
            }
        }
        _ => false,
    }
}
