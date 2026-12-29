//! x86-64 后端：把 IR 发成机器码。
//!
//! 只用手写的那几十条指令，**零依赖**（没有 cranelift / llvm）。
//!
//! ## 寄存器怎么分
//!
//! | 寄存器 | 谁用 | 说明 |
//! |---|---|---|
//! | `r8`–`r11` | 变量槽前 4 个 | **caller-saved**，帮手前后要暂存 |
//! | `r13`–`r15` | 变量槽第 5–7 个（**M323**） | callee-saved ⇒ 用了才在序言/尾声压/弹；帮手按 ABI 保住 |
//! | `rax` / `rdx` / `rcx` | 临时（栈式表达式的左右操作数） | |
//! | `rbx` | `遍历` 的**索引** | callee-saved ⇒ 进场 `push`、三条出口都 `pop` |
//! | `rsi` | `遍历` 的**元素基址** | 同上（Windows 的参数 2 本来在 `rdx`，进场搬过来） |
//! | `rbp` | 栈帧（只为了「去优化时能恢复 `rsp`」） | |
//!
//! 🔴 **槽缓冲指针存在 `[rbp-8]`** 而不是留在参数寄存器里：`//` `%` 要用 `rcx`
//! 做除数（Windows 的参数 1 就是 `rcx`），留着它写回时就被踩了。
//!
//! ## 三条出口
//!
//! | 标签 | 含义 | 写回槽？ | 返回码 |
//! |---|---|---|---|
//! | 1 | 正常跑完（`当` 条件假 / `遍历` 元素耗尽） | ✅ | 0 |
//! | 3 | `中断` | ✅ | 2 |
//! | 2 | 去优化（溢出 / 除零 / `MIN / -1`） | ❌ | 1 |
//!
//! ⚠️ **去优化绝对不能写回**：写回一半，解释器再从抬头重跑，就把已经做过的加法
//! 又做了一遍。宁可整段丢掉。

use super::{方案, 指令, 内建方法, 比较, 运算, 源, 类型, 标优, 标出, 标断};
use crate::Val;

// ---------------------------------------------------------------------------
// 寄存器
// ---------------------------------------------------------------------------

#[derive(Clone, Copy)]
struct 寄 {
    /// 低 3 位
    号: u8,
    /// 是不是 r8–r15（要在 REX 里置位）
    扩: bool,
}

const RAX: 寄 = 寄 { 号: 0, 扩: false };
const RCX: 寄 = 寄 { 号: 1, 扩: false };
const RDX: 寄 = 寄 { 号: 2, 扩: false };
const RBX: 寄 = 寄 { 号: 3, 扩: false };
const RSP: 寄 = 寄 { 号: 4, 扩: false };
const RBP: 寄 = 寄 { 号: 5, 扩: false };
const RSI: 寄 = 寄 { 号: 6, 扩: false };
/// `r12`：M294 的**引用表指针**。callee-saved ⇒ 序言 push、三条出口 pop。
/// ⚠️ 不能用 `r8`–`r11`：那四个是**变量槽**。
const R12: 寄 = 寄 { 号: 4, 扩: true };
/// **M323**：槽寄存器扩到 7 个 —— `r13`–`r15` 是 callee-saved（序言/尾声配对保存），
/// 帮手调用前后**不用**暂存（Rust 函数按 ABI 会替我们保住它们）。
const R13: 寄 = 寄 { 号: 5, 扩: true };
const R14: 寄 = 寄 { 号: 6, 扩: true };
const R15: 寄 = 寄 { 号: 7, 扩: true };

/// 浮点槽用 `xmm0`–`xmm3`（Windows 与 System V 上都是 **caller-saved**，
/// 所以不用保存）。下标与整数槽一样，只是落在另一组寄存器里。
const 槽x: [u8; 4] = [0, 1, 2, 3];

/// 浮点的临时寄存器：`xmm4` / `xmm5`（左右操作数）、`xmm6`（零）。
///
/// ⚠️ 不能用 `xmm0`–`xmm3`：那是槽。也不能用 `xmm6`–`xmm15`：Windows 上
/// 它们是 **callee-saved**，用了就得多 push/pop。
const X4: u8 = 4;
const X5: u8 = 5;
const X6: u8 = 6;

/// 槽寄存器：前 4 个 `r8`–`r11`（caller-saved），**M323** 起追加
/// `r13`–`r15`（callee-saved，最多 7 个变量槽）。
///
/// ⚠️ 下标与 `槽x`（浮点最多 4 个）共用同一套编号：第 4 个以后的槽一定得是
/// 整数 / 引用（分配时 `浮点` 超过 4 个直接拒）。
const 槽寄: [寄; 7] = [
    寄 { 号: 0, 扩: true }, // r8
    寄 { 号: 1, 扩: true }, // r9
    寄 { 号: 2, 扩: true }, // r10
    寄 { 号: 3, 扩: true }, // r11
    R13,
    R14,
    R15,
];

/// 第 5 个起要保存/恢复的 callee-saved 槽寄存器（按分配顺序）。
const 多槽寄: [寄; 3] = [R13, R14, R15];

/// 参数寄存器 —— **Windows 和 System V 不一样**。
#[cfg(windows)]
const 参1: 寄 = 寄 { 号: 1, 扩: false }; // rcx
#[cfg(not(windows))]
const 参1: 寄 = 寄 { 号: 7, 扩: false }; // rdi

#[cfg(windows)]
const 参2: 寄 = 寄 { 号: 2, 扩: false }; // rdx
#[cfg(not(windows))]
const 参2: 寄 = 寄 { 号: 6, 扩: false }; // rsi

// M294：调 Rust 帮手时的三个实参寄存器 —— 与 ABI 的 1/2/3 号实参**完全一样**，
// 只是因为进场时已经把「槽缓冲 / 元素基址」搬到别处了，这几个可以现用。
const 助1_R: 寄 = 参1;
const 助2_R: 寄 = 参2;
const 助3_R: 寄 = 参3;
// M323：第 4 个帮手实参（`索引元素` 的结果草稿指针）
const 助4_R: 寄 = 参4;

// ---------------------------------------------------------------------------
// 发射器
// ---------------------------------------------------------------------------

struct 发 {
    码: Vec<u8>,
    /// 待补的 32 位相对跳转：(rel32 的起始位置, 标签号)
    补: Vec<(usize, u16)>,
    标: Vec<Option<usize>>,
}

impl 发 {
    fn new(标数: usize) -> Self {
        发 { 码: Vec::with_capacity(512), 补: Vec::new(), 标: vec![None; 标数] }
    }

    /// 临时标签（后端自己用的那种，比如除法里的两个落点）。
    fn 新标(&mut self) -> u16 {
        self.标.push(None);
        (self.标.len() - 1) as u16
    }

    fn b(&mut self, x: u8) {
        self.码.push(x);
    }

    /// REX 前缀。任何一位是 1 就要发（`0x40` 那一位是固定的）。
    fn rex(&mut self, w: bool, r: bool, x: bool, b: bool) {
        if w || r || x || b {
            self.b(0x40 | ((w as u8) << 3) | ((r as u8) << 2) | ((x as u8) << 1) | (b as u8));
        }
    }

    fn modrm(&mut self, md: u8, reg: 寄, rm: 寄) {
        self.b((md << 6) | ((reg.号 & 7) << 3) | (rm.号 & 7));
    }

    /// `mov [基 + 偏], 源`（**32 位位移**，`mod=10`）。
    ///
    /// 🔴 **M248 踩到的真 bug**：帧区加了 8 格实参区之后，偏移会超过 `i8`
    /// （±127）。`mod=01` 的位移只有 8 位，**超了会静默截断** ⇒ 写到别的栈格
    /// ⇒ **段错误**。凡是「偏移可能大」的地方（实参区）一律走这个。
    fn 存32(&mut self, 基: 寄, 偏: i32, 源: 寄) {
        self.rex(true, 源.扩, false, 基.扩);
        self.b(0x89);
        self.modrm(0b10, 源, 基);
        self.码.extend_from_slice(&偏.to_le_bytes());
    }

    /// `mov 目, [基 + 偏]`（**32 位位移**）—— 与 `存32` 对称。
    fn 取32(&mut self, 目: 寄, 基: 寄, 偏: i32) {
        self.rex(true, 目.扩, false, 基.扩);
        self.b(0x8B);
        self.modrm(0b10, 目, 基);
        self.码.extend_from_slice(&偏.to_le_bytes());
    }

    /// `lea 目, [基 + 偏]`（**32 位位移**）。
    fn 取址32(&mut self, 目: 寄, 基: 寄, 偏: i32) {
        self.rex(true, 目.扩, false, 基.扩);
        self.b(0x8D);
        self.modrm(0b10, 目, 基);
        self.码.extend_from_slice(&偏.to_le_bytes());
    }

    /// `mov 目, [基 + 偏]`（`8B /r`，mod=01 用 8 位位移）
    fn 取(&mut self, 目: 寄, 基: 寄, 偏: i8) {
        self.rex(true, 目.扩, false, 基.扩);
        self.b(0x8B);
        self.modrm(0b01, 目, 基);
        self.b(偏 as u8);
    }

    /// `mov [基 + 偏], 源`（`89 /r`）
    fn 存(&mut self, 基: 寄, 偏: i8, 源: 寄) {
        self.rex(true, 源.扩, false, 基.扩);
        self.b(0x89);
        self.modrm(0b01, 源, 基);
        self.b(偏 as u8);
    }

    /// `lea 目, [基 + 偏]`（`8D /r`）—— 取地址，不读内存。
    ///
    /// **M248**：调用点要把「实参数组」的**地址**传给被调者，
    /// 而不是数组里的第一个值 —— 这一条就是为了这个。
    fn 取址(&mut self, 目: 寄, 基: 寄, 偏: i8) {
        self.rex(true, 目.扩, false, 基.扩);
        self.b(0x8D);
        self.modrm(0b01, 目, 基);
        self.b(偏 as u8);
    }

    /// `mov 目, 源`（`89 /r`，mod=11）
    fn 搬(&mut self, 目: 寄, 源: 寄) {
        self.rex(true, 源.扩, false, 目.扩);
        self.b(0x89);
        self.modrm(0b11, 源, 目);
    }

    /// `mov 目, imm64`（`REX.W B8+rd io`）
    fn 立即(&mut self, 目: 寄, 值: i64) {
        self.rex(true, false, false, 目.扩);
        self.b(0xB8 | (目.号 & 7));
        self.码.extend_from_slice(&值.to_le_bytes());
    }

    /// `add` / `sub` / `cmp`：`目 <运算> 源`（`01` / `29` / `39` 都是 `r/m, r`）
    fn 算(&mut self, 操作码: u8, 目: 寄, 源: 寄) {
        self.rex(true, 源.扩, false, 目.扩);
        self.b(操作码);
        self.modrm(0b11, 源, 目);
    }

    /// `cmp 目, imm8`（`83 /7 ib`，符号扩展到 64 位）
    fn 比立即(&mut self, 目: 寄, 值: i8) {
        self.rex(true, false, false, 目.扩);
        self.b(0x83);
        self.modrm(0b11, 寄 { 号: 7, 扩: false }, 目);
        self.b(值 as u8);
    }

    /// `imul 目, 源`（`REX.W 0F AF /r`，注意 reg 是**目的**）
    fn 乘(&mut self, 目: 寄, 源: 寄) {
        self.rex(true, 目.扩, false, 源.扩);
        self.b(0x0F);
        self.b(0xAF);
        self.modrm(0b11, 目, 源);
    }

    /// `sub 目, imm32`（`81 /5 id`）—— 腾栈空间用（M294）。
    fn 减(&mut self, 目: 寄, 值: i32) {
        self.rex(true, false, false, 目.扩);
        self.b(0x81);
        self.modrm(0b11, 寄 { 号: 5, 扩: false }, 目);
        self.码.extend_from_slice(&值.to_le_bytes());
    }

    /// `lea 目, [基 + 索×8]`（`8D /r` + SIB，mod=00）—— M294 拿「引用表 + 位置」。
    ///
    /// ⚠️ `基` 不能用 `rbp` / `r13`（`mod=00` 时 base=101 表示「disp32 无基址」）。
    /// 我们只拿 `r11` 当基址，安全。
    fn 取址下标(&mut self, 目: 寄, 基: 寄, 索: 寄) {
        self.rex(true, 目.扩, 索.扩, 基.扩);
        self.b(0x8D);
        self.modrm(0b00, 目, 寄 { 号: 4, 扩: false });   // rm=100 ⇒ 后面跟 SIB
        self.b((3 << 6) | ((索.号 & 7) << 3) | (基.号 & 7));
    }

    /// `call r/m64`（`FF /2`）—— 直接调一个 Rust 帮手（M294）。
    ///
    /// 目标是**绝对地址**：JIT 码就在本进程里马上执行，地址写死不会错
    /// （不受 ASLR 影响 —— 那是「重新加载进程」才有的事）。
    ///
    /// 🔴 **调用前必须对齐 `rsp`**（`mov [rbp-56], rsp` / `and rsp, -16`，
    /// 调完再恢复）：循环 JIT 的表达式栈是**边算边 push** 的，进到帮手那一条时
    /// 栈上有几个值有奇偶两种可能 —— 不对齐的话，被调者一条 `movaps` 就段错误
    /// （M294 第一版两百万次循环稳定 SEGV，就是这个）。
    fn 调(&mut self, 址: u64) {
        // mov [rbp-56], rsp
        //
        // ⚠️ **不能用 `[rbp-24 … rbp-48]`**：那是四个槽寄存器的暂存位
        // （见 `存槽们`）—— 第一版拿 `[rbp-32]` 存 rsp，正好压掉 1 号槽的值，
        // 症状是「循环条件永远成立」⇒ 追加到内存吃光（实测 25 GB 就崩）。
        self.rex(true, RSP.扩, false, RBP.扩);
        self.b(0x89);
        self.modrm(0b01, RSP, RBP);
        self.b((-56i8) as u8);
        // and rsp, -16
        self.rex(true, false, false, false);
        self.b(0x83);
        self.modrm(0b11, 寄 { 号: 4, 扩: false }, RSP);
        self.b(0xF0);
        // mov rax, 址 ; call rax
        self.立即(RAX, 址 as i64);
        self.rex(false, false, false, false);
        self.b(0xFF);
        self.modrm(0b11, 寄 { 号: 2, 扩: false }, RAX);
        // mov rsp, [rbp-56]（把栈恢复成「刚才推着的那几个值」的样子）
        self.rex(true, RSP.扩, false, RBP.扩);
        self.b(0x8B);
        self.modrm(0b01, RSP, RBP);
        self.b((-56i8) as u8);
    }

    /// `mov 目, [基 + 索×8 + 偏]`（`8B /r` + SIB）—— 只有 `遍历` 用。
    fn 载下标(&mut self, 目: 寄, 基: 寄, 索: 寄, 偏: i8) {
        self.rex(true, 目.扩, 索.扩, 基.扩);
        self.b(0x8B);
        self.modrm(0b01, 目, 寄 { 号: 4, 扩: false });      // rm=100 ⇒ 后面跟 SIB
        self.b((3 << 6) | ((索.号 & 7) << 3) | (基.号 & 7)); // scale=8, index, base
        self.b(偏 as u8);
    }

    /// `cmp 目, [基]`（`3B /r`，mod=00）—— 比 `遍历` 的索引和元素个数。
    fn 比存(&mut self, 目: 寄, 基: 寄) {
        self.rex(true, 目.扩, false, 基.扩);
        self.b(0x3B);
        self.modrm(0b00, 目, 基);
    }

    /// `test 目, 目`（`85 /r`）
    fn 测(&mut self, 目: 寄) {
        self.rex(true, 目.扩, false, 目.扩);
        self.b(0x85);
        self.modrm(0b11, 目, 目);
    }

    /// `xor 目, 源`（`31 /r`）
    fn 异或(&mut self, 目: 寄, 源: 寄) {
        self.rex(true, 源.扩, false, 目.扩);
        self.b(0x31);
        self.modrm(0b11, 源, 目);
    }

    /// `xor 目, 目`（32 位形态：顺手把高 32 位清零）
    fn 清零(&mut self, 目: 寄) {
        self.rex(false, 目.扩, false, 目.扩);
        self.b(0x31);
        self.modrm(0b11, 目, 目);
    }

    /// `inc 目`（`FF /0`）
    fn 加一(&mut self, 目: 寄) {
        self.rex(true, false, false, 目.扩);
        self.b(0xFF);
        self.modrm(0b11, 寄 { 号: 0, 扩: false }, 目);
    }

    /// `dec 目`（`FF /1`）
    fn 减一(&mut self, 目: 寄) {
        self.rex(true, false, false, 目.扩);
        self.b(0xFF);
        self.modrm(0b11, 寄 { 号: 1, 扩: false }, 目);
    }

    /// `neg 目`（`F7 /3`）
    fn 取负(&mut self, 目: 寄) {
        self.rex(true, false, false, 目.扩);
        self.b(0xF7);
        self.modrm(0b11, 寄 { 号: 3, 扩: false }, 目);
    }

    /// `idiv 目`（`F7 /7`）—— ⚠️ 除零与 `MIN / -1` 是 **SIGFPE**（进程直接死），
    /// 调用方必须先查过这两条。
    fn 除(&mut self, 目: 寄) {
        self.rex(true, false, false, 目.扩);
        self.b(0xF7);
        self.modrm(0b11, 寄 { 号: 7, 扩: false }, 目);
    }

    /// `cqo`：把 `rax` 的符号扩展到 `rdx:rax`（`idiv` 的前置）
    fn 阔号(&mut self) {
        self.b(0x48);
        self.b(0x99);
    }

    /// `setcc al` + `movzx rax, al`：把刚才那次 `cmp` 的结果变成 0 / 1 放进 `rax`。
    fn 比成(&mut self, 比: 比较) {
        self.b(0x0F);
        self.b(真条件(比));
        self.modrm(0b11, 寄 { 号: 0, 扩: false }, RAX);
        self.b(0x48);
        self.b(0x0F);
        self.b(0xB6);
        self.modrm(0b11, RAX, RAX);
    }

    /// `push reg`（`50+rd`）
    fn 压(&mut self, r: 寄) {
        if r.扩 {
            self.b(0x41);
        }
        self.b(0x50 | (r.号 & 7));
    }

    /// `pop reg`（`58+rd`）
    fn 弹(&mut self, r: 寄) {
        if r.扩 {
            self.b(0x41);
        }
        self.b(0x58 | (r.号 & 7));
    }

    /// `66 0F xx /r`：`xmm目 ← xmm目 <op> xmm源`（SSE 标量，都是 mod=11）
    fn sse(&mut self, 目: u8, 源: u8, 码: u8) {
        self.b(0x66);
        self.b(0x0F);
        self.b(码);
        self.modrm(0b11, 寄 { 号: 目, 扩: false }, 寄 { 号: 源, 扩: false });
    }

    /// `F2 0F 10 /r`：`movsd xmm, [基 + 偏]`
    fn 载x(&mut self, 目: u8, 基: 寄, 偏: i8) {
        self.b(0xF2);
        self.b(0x0F);
        self.b(0x10);
        self.modrm(0b01, 寄 { 号: 目, 扩: false }, 基);
        self.b(偏 as u8);
    }

    /// `F2 0F 11 /r`：`movsd [基 + 偏], xmm`
    fn 存x(&mut self, 基: 寄, 偏: i8, 源: u8) {
        self.b(0xF2);
        self.b(0x0F);
        self.b(0x11);
        self.modrm(0b01, 寄 { 号: 源, 扩: false }, 基);
        self.b(偏 as u8);
    }

    /// `66 REX.W 0F 6E /r`：`movq xmm, r64`（把整数寄存器里的**位**搬进 xmm）
    fn 入x(&mut self, 目: u8, 源: 寄) {
        self.b(0x66);
        self.rex(true, false, false, 源.扩);
        self.b(0x0F);
        self.b(0x6E);
        self.modrm(0b11, 寄 { 号: 目, 扩: false }, 源);
    }

    /// `66 REX.W 0F 7E /r`：`movq r64, xmm`
    fn 出x(&mut self, 目: 寄, 源: u8) {
        self.b(0x66);
        self.rex(true, false, false, 目.扩);
        self.b(0x0F);
        self.b(0x7E);
        self.modrm(0b11, 寄 { 号: 源, 扩: false }, 目);
    }

    /// `F2 REX.W 0F 2A /r`：`cvtsi2sd xmm, r64`（整数 → 浮点）
    fn 转浮(&mut self, 目: u8, 源: 寄) {
        self.b(0xF2);
        self.rex(true, false, false, 源.扩);
        self.b(0x0F);
        self.b(0x2A);
        self.modrm(0b11, 寄 { 号: 目, 扩: false }, 源);
    }

    /// `66 0F 2E /r`：`ucomisd xmm目, xmm源` —— 浮点比较（置 ZF/PF/CF）
    fn 比x(&mut self, 目: u8, 源: u8) {
        self.sse(目, 源, 0x2E);
    }

    /// `setcc r/m8`：把条件码写成一个字节（`目` 只用 AL / CL 这种低位寄存器）
    fn 设cc(&mut self, 码: u8, 目: 寄) {
        self.b(0x0F);
        self.b(码);
        self.modrm(0b11, 寄 { 号: 0, 扩: false }, 目);
    }

    /// `and al, cl` / `or al, cl`（8 位，只有低两位有意义）
    fn 字节与(&mut self, 码: u8) {
        self.b(码);
        self.b(0xC8); // modrm: al ← al <op> cl
    }

    /// 跳转：`码` 是 1 个字节（`E9`）或 2 个字节（`0F 8x`），后面跟 rel32。
    fn 跳(&mut self, 码: &[u8], 标: u16) {
        for x in 码 {
            self.b(*x);
        }
        self.补.push((self.码.len(), 标));
        self.码.extend_from_slice(&[0, 0, 0, 0]);
    }

    fn 打标(&mut self, 标: u16) {
        self.标[标 as usize] = Some(self.码.len());
    }

    /// 补齐所有 `rel32` 落点。
    ///
    /// 🔴 **有落点没打上就整段作废**（返回 `None`）。这个检查是 M182 补的：
    /// 第一版遇到「跳到一个没打过的标签」时 `continue` 跳过，那 4 个字节就留在
    /// `0` —— 而 `rel32 = 0` 的意思是「跳到自己」，也就是**这条跳转直接失效**。
    /// 症状极难查：`如果 i < 25000：s = s + 1` 会变成「每圈都加」，而程序不崩、
    /// 不报错，只是数字不对。（真因是 `当` 循环那条落在 `终` 上的标签没打。）
    fn 收尾(mut self) -> Option<Vec<u8>> {
        for (位, 标) in &self.补 {
            let 到 = self.标.get(*标 as usize).copied().flatten()?;
            let 差 = 到 as i64 - (*位 as i64 + 4);
            self.码[*位..*位 + 4].copy_from_slice(&(差 as i32).to_le_bytes());
        }
        Some(self.码)
    }
}

/// 比较成立时的 `setcc` 第二字节：0 `==`、1 `!=`、2 `<`、3 `>`、4 `<=`、5 `>=`。
fn 真条件(比: 比较) -> u8 {
    match 比 {
        比较::等 => 0x94,     // sete
        比较::不等 => 0x95,   // setne
        比较::小于 => 0x9C,   // setl
        比较::大于 => 0x9F,   // setg
        比较::小于等 => 0x9E, // setle
        比较::大于等 => 0x9D, // setge
    }
}

/// 「比较**不**成立就跳」的 `Jcc` 第二字节。
fn 假跳(比: 比较) -> u8 {
    match 比 {
        比较::等 => 0x85,     // jne
        比较::不等 => 0x84,   // je
        比较::小于 => 0x8D,   // jge
        比较::大于 => 0x8E,   // jle
        比较::小于等 => 0x8F, // jg
        比较::大于等 => 0x8C, // jl
    }
}

/// 「比较成立就跳」的 `Jcc` 第二字节。
fn 真跳(比: 比较) -> u8 {
    match 比 {
        比较::等 => 0x84,     // je
        比较::不等 => 0x85,   // jne
        比较::小于 => 0x8C,   // jl
        比较::大于 => 0x8F,   // jg
        比较::小于等 => 0x8E, // jle
        比较::大于等 => 0x8D, // jge
    }
}

/// 把一个操作数搬进指定寄存器。
fn 装(f: &mut 发, 目: 寄, x: 源) {
    match x {
        源::槽(k) => f.搬(目, 槽寄[k as usize]),
        源::数(v) => f.立即(目, v),
    }
}

/// 把四个槽寄存器（以及浮点槽）暂存到帧里（M294）。
///
/// 🔴 帮手是普通 Rust 函数：按 ABI，`r8`–`r11` 与 `xmm0`–`xmm15` 都是
/// **caller-saved** —— 调一次就可能被踩。而槽寄存器正好用的是 `r8`–`r11`。
fn 存槽们(f: &mut 发, 方案: &方案) {
    // 🔴 **M323**：只暂存前 4 个槽寄存器（`r8`–`r11` / `xmm0`–`xmm3`，全是
    // caller-saved）。第 5 个起的槽寄存器是 callee-saved 的 `r13`–`r15`
    // —— 帮手（普通 Rust 函数）按 ABI 自己会保住它们，暂存了反而占帧格。
    for (k, 型) in 方案.槽型.iter().enumerate().take(4) {
        let 偏 = -24 - (k as i8) * 8;
        match 型 {
            类型::整数 | 类型::引用 | 类型::文本 | 类型::字典 | 类型::实例 => f.存(RBP, 偏, 槽寄[k]),
            类型::浮点 => f.存x(RBP, 偏, 槽x[k]),
            类型::占位 | 类型::布尔 => {}
        }
    }
    // ⚠️ **`rsi` 不在这里存**（M294 在 CI 上被打红才改对的）。
    //
    // 它存的是「遍历 的元素基址」，而 SysV 上 `rsi` **就是第 2 个实参** ——
    // `取元素` 的第一句 `pop rsi`（索引）就把它踩了，到这里再存就是存垃圾。
    // 于是循环边界 `cmp rbx, rsi` 变成了「拿索引跟一个地址比」，一跑就越界
    // ⇒ **Linux 上 SIGSEGV（`assert -11 == 0`）**，Windows 上好好的
    // （那边第 2 个实参在 `rdx`，`rsi` 是 callee-saved，根本踩不到）。
    // 现在改成**进循环时存一次**（`[rbp-72]`，见 `生成` 第 5 步），这里只管槽。
}

/// 把暂存的槽寄存器取回来（与 [`存槽们`] 配对）。
fn 取槽们(f: &mut 发, 方案: &方案) {
    for (k, 型) in 方案.槽型.iter().enumerate().take(4) {
        let 偏 = -24 - (k as i8) * 8;
        match 型 {
            类型::整数 | 类型::引用 | 类型::文本 | 类型::字典 | 类型::实例 => f.取(槽寄[k], RBP, 偏),
            类型::浮点 => f.载x(槽x[k], RBP, 偏),
            类型::占位 | 类型::布尔 => {}
        }
    }
    if 方案.是遍历 && 方案.有引用 {
        // 进循环时存的那一份（`[rbp-72]`），不是「刚才 pop 进来的索引」
        f.取(RSI, RBP, -72);
    }
}

/// 压一个立即数进栈。
fn 压数(f: &mut 发, v: i64) {
    if i32::try_from(v).is_ok() {
        f.b(0x68);   // push imm32（符号扩展到 64 位）
        f.码.extend_from_slice(&(v as i32).to_le_bytes());
    } else {
        f.立即(RAX, v);
        f.压(RAX);
    }
}

/// 整数 `+ - *`：弹出两个、算、溢出就跳去优化、结果压回。
fn 发整数算(f: &mut 发, op: 运算) {
    f.弹(RDX);                        // 右操作数
    f.弹(RAX);                        // 左操作数
    match op {
        运算::加 => f.算(0x01, RAX, RDX),
        运算::减 => f.算(0x29, RAX, RDX),
        _ => f.乘(RAX, RDX),
    }
    f.跳(&[0x0F, 0x80], 标优);        // jo 去优化
    f.压(RAX);
}

/// 浮点的 `+ - * /`（M183）。
///
/// 🔴 **`/` 的除零必须查**：基石里 `1.0 / 0.0` 报 `E2001 不能除以零`，
/// **不是 `inf`**（Python 的 `ZeroDivisionError` 同款）。而 `divsd` 会安安静静
/// 给一个 `inf` —— 那条语义差别肉眼看不出来，只有判据能抓。所以先 `ucomisd`
/// 跟 0 比：`±0.0` → 去优化（交给解释器报错），NaN → 放行（NaN 不是零）。
fn 发浮点算(f: &mut 发, op: 运算, 左转: bool, 右转: bool) {
    f.弹(RDX);
    f.弹(RAX);
    if 左转 {
        f.转浮(X4, RAX);
    } else {
        f.入x(X4, RAX);
    }
    if 右转 {
        f.转浮(X5, RDX);
    } else {
        f.入x(X5, RDX);
    }
    match op {
        运算::加 => f.sse(X4, X5, 0x58),   // addsd
        运算::减 => f.sse(X4, X5, 0x5C),   // subsd
        运算::乘 => f.sse(X4, X5, 0x59),   // mulsd
        运算::除法 => {
            let 跳过 = f.新标();
            f.sse(X6, X6, 0x57);           // xorpd xmm6, xmm6（0.0）
            f.比x(X5, X6);                 // ucomisd 除数, 0
            // jp 先跳：NaN 会同时置 ZF 和 PF，而 NaN **不是**除零
            f.跳(&[0x0F, 0x8A], 跳过);     // jp
            f.跳(&[0x0F, 0x84], 标优);     // je → 去优化（解释器报 E2001）
            f.打标(跳过);
            f.sse(X4, X5, 0x5E);           // divsd
        }
        _ => {}
    }
    f.出x(RAX, X4);
    f.压(RAX);
}

/// 浮点的比较 —— **NaN 是这一段的全部难点**。
///
/// `ucomisd a, b` 在「无序」（有 NaN）时置 `PF=1`、`ZF=1`、`CF=1`，于是：
///
/// | 比较 | 直接 `setcc` 会错成 | 正确做法 |
/// |---|---|---|
/// | `a == b` | `sete` 把 NaN 当「相等」 | `sete` **且** `setnp` |
/// | `a < b`  | `setb` 把 NaN 当「小于」 | `setb` **且** `setnp` |
/// | `a <= b` | `setbe` 把 NaN 当「小于等于」 | `setbe` **且** `setnp` |
/// | `a != b` | `setne` 把 NaN 当「相等」⇒ 给假 | `setne` **或** `setp`（NaN 必不相等） |
/// | `a > b`  | `seta` 在无序时本就给假 ✅ | 直接 `seta` |
/// | `a >= b` | `setae` 在无序时本就给假 ✅ | 直接 `setae` |
fn 发浮点比(f: &mut 发, 比较: 比较, 左转: bool, 右转: bool) {
    f.弹(RDX);
    f.弹(RAX);
    if 左转 {
        f.转浮(X4, RAX);
    } else {
        f.入x(X4, RAX);
    }
    if 右转 {
        f.转浮(X5, RDX);
    } else {
        f.入x(X5, RDX);
    }
    f.比x(X4, X5);
    match 比较 {
        比较::大于 => f.设cc(0x97, RAX),      // seta
        比较::大于等 => f.设cc(0x93, RAX),    // setae
        比较::小于 => {
            f.设cc(0x92, RAX);                // setb
            f.设cc(0x9B, RCX);                // setnp
            f.字节与(0x20);                    // and al, cl
        }
        比较::小于等 => {
            f.设cc(0x96, RAX);                // setbe
            f.设cc(0x9B, RCX);                // setnp
            f.字节与(0x20);
        }
        比较::等 => {
            f.设cc(0x94, RAX);                // sete
            f.设cc(0x9B, RCX);                // setnp
            f.字节与(0x20);
        }
        比较::不等 => {
            f.设cc(0x95, RAX);                // setne
            f.设cc(0x9A, RCX);                // setp
            f.字节与(0x08);                    // or al, cl
        }
    }
    // movzx rax, al
    f.b(0x48);
    f.b(0x0F);
    f.b(0xB6);
    f.modrm(0b11, RAX, RAX);
    f.压(RAX);
}

/// `//` `%`：**向下取整**语义（x86 的 `idiv` 是截断，所以要修）。
///
/// 三道检查，少一条就是进程直接死（`idiv` 出错是 **SIGFPE**，不是异常）：
/// 1. 除数为 0 → 去优化（解释器报 `E2001`）；
/// 2. 除数 `-1` → 单独走（`MIN / -1` 会溢出；`neg` 有 `jo` 兜着）；
/// 3. 余数与除数**异号**时 `商 -= 1`、`余 += 除数`（这才叫向下取整）。
fn 发除模(f: &mut 发, op: 运算) {
    let 正常 = f.新标();
    let 完成 = f.新标();

    f.弹(RDX);                        // 右（除数）
    f.弹(RAX);                        // 左（被除数）
    f.搬(RCX, RDX);
    f.测(RCX);
    f.跳(&[0x0F, 0x84], 标优);        // 除数为 0 → 去优化
    f.比立即(RCX, -1);
    f.跳(&[0x0F, 0x85], 正常);        // 除数 != -1 → 正常路
    // 除数 == -1：商 = -被除数（`MIN` 会溢出 → 去优化），余数恒为 0
    f.取负(RAX);
    f.跳(&[0x0F, 0x80], 标优);        // jo
    f.清零(RDX);
    f.跳(&[0xE9], 完成);
    f.打标(正常);
    f.阔号();
    f.除(RCX);                        // 商 → rax，余 → rdx
    f.测(RDX);
    f.跳(&[0x0F, 0x84], 完成);        // 余 0 → 不用修
    // 借栈比一下符号（`push` / `pop` 不改标志位，所以 `pop` 之后的 `jns` 还看 `xor` 的结果）
    f.压(RDX);
    f.异或(RDX, RCX);
    f.弹(RDX);
    f.跳(&[0x0F, 0x89], 完成);        // jns：同号 → 不用修
    f.减一(RAX);
    f.算(0x01, RDX, RCX);             // 余 += 除数
    f.打标(完成);
    if op == 运算::整除 {
        f.压(RAX);
    } else {
        f.压(RDX);
    }
}

/// 三条出口共用的「收尾」：恢复栈、按需写回、返回码。
fn 收(f: &mut 发, 方案: &方案, 返回码: i32, 写回: bool) {
    // 槽缓冲指针（进场时存在 [rbp-8]）——**必须在恢复 rsp 之前**取出来
    f.取(RDX, RBP, -8);
    // 🔴 **写回必须在弹回 callee-saved 槽寄存器之前**（M323 踩到的真 bug）：
    // 第 5 个起的槽在 r13–r15 里，下面 `pop` 会把它们恢复成**调用者**的旧值 ——
    // 先 pop 再写回就是把垃圾写进用户变量（症状：6 个槽的循环跑完 `t` 变成 6）。
    if 写回 {
        for (k, 型) in 方案.槽型.iter().enumerate() {
            match 型 {
                类型::整数 | 类型::文本 => f.存(RDX, (k * 8) as i8, 槽寄[k]),
                // 浮点槽最多 4 个（分配时已拒）—— 下标一定在 `槽x` 范围内
                类型::浮点 if k < 4 => f.存x(RDX, (k * 8) as i8, 槽x[k]),
                类型::浮点 => {}
                // 🔴 **引用槽绝对不能写回**：寄存器里装的是「引用表位置」，
                // 写回去用户那个变量就变成一个整数了（M294）。
                类型::引用 | 类型::字典 | 类型::实例 | 类型::布尔 | 类型::占位 | 类型::布尔 => {}
            }
        }
    }
    f.搬(RSP, RBP);
    f.弹(RBP);
    // **M323**：多出来的槽寄存器（r13–r15，callee-saved）按压入的逆序弹回
    let 多 = 方案.槽型.len().saturating_sub(4).min(3);
    for k in (0..多).rev() {
        f.弹(多槽寄[k]);
    }
    if 方案.是遍历 {
        f.弹(RSI);
        f.弹(RBX);
    }
    if 方案.有引用 {
        f.弹(R12);
    }
    f.b(0xB8);                                  // mov eax, imm32
    f.码.extend_from_slice(&返回码.to_le_bytes());
    f.b(0xC3);                                  // ret
}

/// 把 IR 发成机器码。**有任何一条跳转找不到落点就返回 `None`**（宁可不编）。
pub(super) fn 生成(方案: &方案) -> Option<Vec<u8>> {
    if 方案.槽型.len() > 7 {
        return None;
    }
    if 方案.槽型.iter().enumerate().any(|(k, t)| k >= 4 && *t == 类型::浮点) {
        return None;
    }
    let mut f = 发::new(方案.标数);

    // 1) 保存 callee-saved（`遍历` 用 rbx / rsi；引用槽用 r12；**M323** 多槽用 r13–r15）
    //
    // 🔴 **`r12` 必须在装槽之前拿**：Windows 上第 3 个实参就在 `r8`，
    //    而 `r8` 正是 0 号变量槽的寄存器 —— 装完槽它就被踩了（M294 第一版）。
    if 方案.有引用 {
        f.压(R12);
        f.搬(R12, 参3);
    }
    if 方案.是遍历 {
        f.压(RBX);
        f.压(RSI);
    }
    // **M323**：第 5 个起的槽寄存器是 callee-saved 的 r13–r15 —— 用了几个压几个
    // （只压用到的，四个槽以内的既有循环机器码一个字节都不变）。
    let 多 = 方案.槽型.len().saturating_sub(4).min(3);
    for k in 0..多 {
        f.压(多槽寄[k]);
    }
    // 2) 装槽（**必须在动参数寄存器之前**）
    //
    //    整数槽进 `r8`–`r11`，浮点槽进 `xmm0`–`xmm3`；两者在缓冲里都占 8 字节，
    //    靠 `方案.槽型` 决定怎么解释那 8 个字节（`Val::Int` 的 i64 / `Val::Float`
    //    的 f64 位模式）。
    for (k, 型) in 方案.槽型.iter().enumerate() {
        match 型 {
            // 引用槽跟整数槽一样装进寄存器：里面放的是「引用表位置」这个整数
            // （M294）。省掉一条内存读，也省掉后端分叉。
            类型::整数 | 类型::引用 | 类型::文本 | 类型::字典 | 类型::实例 => {
                f.取(槽寄[k], 参1, (k * 8) as i8)
            }
            类型::浮点 => f.载x(槽x[k], 参1, (k * 8) as i8),
            类型::占位 | 类型::布尔 => return None,   // 只该活在编译期的类型栈里
        }
    }
    // 3) 栈帧
    f.压(RBP);
    // ⚠️ 方向别写反：这里是 **mov rbp, rsp**（把当前栈顶记进 rbp）。
    //    写成 `mov rsp, rbp` 就是「把栈指针设成一个垃圾值」，下一步 push 立刻段错误。
    f.搬(RBP, RSP);
    // 4) 槽缓冲指针存到 [rbp-8]（除法要用 rcx）
    f.压(参1);
    // 4b) **M294**：腾 48 字节草稿区（`[rbp-24]` 给帮手写结果）。
    //     `48` 是 16 的倍数，也让 `[rbp-24]` 落在 Windows 的 32 字节
    //     shadow space 之外（帮手可以随便用那块）。
    if 方案.有引用 {
        // 96 = 16 的倍数；`[rbp-16]` 给帮手写结果，`[rbp-24 … rbp-48]` 暂存
        // 四个槽寄存器 —— 帮手是 Rust 函数，`r8`–`r11` 与 `xmm0`–`xmm3`
        // **它想怎么踩就怎么踩**（全是 caller-saved）。M294 第一版没暂存，
        // 循环跑了一千圈之后计数变量就被帮手踩成了别的东西。
        f.减(RSP, 96);
    }
    // 5) `遍历`：元素基址搬进 rsi、索引清零
    if 方案.是遍历 {
        #[cfg(windows)]
        f.搬(RSI, 参2);
        f.清零(RBX);
        if 方案.有引用 {
            // 🔴 **在这里存，不在帮手前后存**：SysV 上 `rsi` 就是第 2 个实参，
            // `取元素` / `追加元素` 的第一句 `pop rsi` 就把它踩了 —— 到调用前
            // 再存只能存到垃圾（Linux CI 上就是这么崩的：`assert -11 == 0`）。
            f.存(RBP, -72, RSI);
        }
    }

    for 步 in &方案.指令们 {
        match *步 {
            指令::标(标) => f.打标(标),
            指令::跳(标) => f.跳(&[0xE9], 标),
            指令::零跳(标) => {
                f.弹(RAX);
                f.测(RAX);
                f.跳(&[0x0F, 0x84], 标);
            }
            指令::非零跳(标) => {
                f.弹(RAX);
                f.测(RAX);
                f.跳(&[0x0F, 0x85], 标);
            }
            指令::越界跳(标) => {
                f.比存(RBX, RSI);
                f.跳(&[0x0F, 0x8D], 标);      // jge：索引 >= 个数
            }
            指令::压槽(k) => match 方案.槽型[k as usize] {
                类型::整数 | 类型::引用 | 类型::文本 | 类型::字典 | 类型::实例 => {
                    f.压(槽寄[k as usize])
                }
                类型::浮点 => {
                    f.出x(RAX, 槽x[k as usize]);
                    f.压(RAX);
                }
                类型::占位 | 类型::布尔 => return None,
            },
            指令::压数(v) => 压数(&mut f, v),
            指令::压浮点(位) => 压数(&mut f, 位 as i64),
            指令::压元素 => {
                // [rsi + 8 + rbx*8]：第 0 个是个数，元素从第 1 个起
                f.载下标(RAX, RSI, RBX, 8);
                f.压(RAX);
            }
            指令::步进 => f.加一(RBX),
            指令::二元 { 运算: op, 类型, 左转, 右转 } => match 类型 {
                // 引用/占位不参与算术（认循环在类型栈上就拦掉了）
                类型::引用 | 类型::文本 | 类型::字典 | 类型::实例 | 类型::布尔 | 类型::占位 | 类型::布尔 => return None,
                类型::整数 => match op {
                    运算::加 | 运算::减 | 运算::乘 => 发整数算(&mut f, op),
                    运算::除法 => {}
                    _ => 发除模(&mut f, op),
                },
                类型::浮点 => 发浮点算(&mut f, op, 左转, 右转),
            },
            指令::取负浮点 => {
                f.弹(RAX);
                f.入x(X4, RAX);
                f.立即(RAX, i64::MIN);   // 只有最高位是 1 = f64 的符号位
                f.入x(X5, RAX);
                f.sse(X4, X5, 0x57);     // xorpd：翻符号位（-0.0 也照翻）
                f.出x(RAX, X4);
                f.压(RAX);
            }
            指令::取负 => {
                f.弹(RAX);
                f.取负(RAX);
                f.跳(&[0x0F, 0x80], 标优);    // jo（-i64::MIN 会溢出）
                f.压(RAX);
            }
            指令::存槽(k) => match 方案.槽型[k as usize] {
                类型::整数 | 类型::文本 => f.弹(槽寄[k as usize]),
                类型::浮点 => {
                    f.弹(RAX);
                    f.入x(槽x[k as usize], RAX);
                }
                // 引用槽只读、占位不进槽表 —— 认循环已经把它们拦掉了。
                类型::引用 | 类型::字典 | 类型::实例 | 类型::布尔 | 类型::占位 | 类型::布尔 => return None,
            },
            指令::取元素 { 浮点 } => {
                // 栈：… 引用位置, 索引
                //
                // ⚠️ **草稿寄存器只能用 ABI 的实参寄存器**（`rcx/rdx/r8` 或
                // `rdi/rsi/rdx`）：`r8`–`r11` 是**变量槽**，`r10`/`r11` 可能正装着
                // 用户的变量 —— 踩了就是静默算错（M294 第一版差点这么写）。
                f.弹(RAX);                       // 索引
                f.弹(助2_R);                     // 引用位置
                f.搬(助1_R, R12);                // 引用表指针
                f.取址下标(助2_R, 助1_R, 助2_R); // 表项地址 = 表 + 位置×8
                f.取(助1_R, 助2_R, 0);           // 句柄 = [表项]
                存槽们(&mut f, 方案);
                f.搬(助2_R, RAX);                // 第 2 个实参 = 索引
                f.取址(助3_R, RBP, -16);         // 第 3 个实参 = &草稿
                let 帮手 = if 浮点 {
                    super::读元素浮点 as usize as u64
                } else {
                    super::读元素整数 as usize as u64
                };
                f.调(帮手);
                取槽们(&mut f, 方案);
                f.测(RAX);
                f.跳(&[0x0F, 0x85], 标优);       // 读不到（越界/类型不符）⇒ 去优化
                f.取(RAX, RBP, -16);
                f.压(RAX);
            }
            指令::追加元素 { 浮点 } => {
                // 栈：… 引用位置, 值
                f.弹(RAX);                       // 值
                f.弹(助2_R);                     // 引用位置
                f.搬(助1_R, R12);
                f.取址下标(助2_R, 助1_R, 助2_R);
                f.取(助1_R, 助2_R, 0);           // 句柄
                存槽们(&mut f, 方案);
                f.搬(助2_R, RAX);                // 值
                f.立即(助3_R, if 浮点 { 1 } else { 0 });
                f.调(super::追加元素 as usize as u64);
                取槽们(&mut f, 方案);
                // 帮手不会失败（任何值都能 push）；返回值不看。
            }
            // ── **M323**：下标写 `容器[索引] = 值`（通用形态） ──
            // 栈：… 引用位置, 索引, 值（值在栈顶）
            指令::存元素 { 浮点 } => {
                f.弹(RAX);                       // 值
                f.存(RBP, -80, RAX);             // 暂存（草稿区，下面取回来）
                f.弹(RAX);                       // 索引
                f.存(RBP, -88, RAX);
                f.弹(助2_R);                     // 引用位置
                f.搬(助1_R, R12);
                f.取址下标(助2_R, 助1_R, 助2_R); // 表项地址 = 表 + 位置×8
                f.取(助1_R, 助2_R, 0);           // 句柄
                存槽们(&mut f, 方案);
                f.取(助2_R, RBP, -88);           // 第 2 个实参 = 索引
                f.取(助3_R, RBP, -80);           // 第 3 个实参 = 值位
                f.立即(助4_R, if 浮点 { 1 } else { 0 });
                f.调(super::写元素 as usize as u64);
                取槽们(&mut f, 方案);
                f.测(RAX);
                f.跳(&[0x0F, 0x85], 标优);       // 越界 ⇒ 去优化
            }
            // ── **M323**：`SETITEM_FF/GG` —— 容器与索引都是槽，栈顶只有值 ──
            指令::存元素槽 { 容器, 索引, 浮点 } => {
                f.弹(RAX);                       // 值
                f.存(RBP, -80, RAX);
                f.搬(RAX, 槽寄[索引 as usize]);  // 索引（先存草稿，别等存槽之后）
                f.存(RBP, -88, RAX);
                f.搬(助2_R, 槽寄[容器 as usize]); // 引用位置
                f.搬(助1_R, R12);
                f.取址下标(助2_R, 助1_R, 助2_R);
                f.取(助1_R, 助2_R, 0);           // 句柄
                存槽们(&mut f, 方案);
                f.取(助2_R, RBP, -88);
                f.取(助3_R, RBP, -80);
                f.立即(助4_R, if 浮点 { 1 } else { 0 });
                f.调(super::写元素 as usize as u64);
                取槽们(&mut f, 方案);
                f.测(RAX);
                f.跳(&[0x0F, 0x85], 标优);
            }
            // ── **M323**：`长度(列表)` —— 栈：引用位置 ──
            指令::取长度 => {
                f.弹(助2_R);                     // 引用位置
                f.搬(助1_R, R12);
                f.取址下标(助2_R, 助1_R, 助2_R);
                f.取(助1_R, 助2_R, 0);           // 句柄（第 1 个实参）
                存槽们(&mut f, 方案);
                f.调(super::取长度列表 as usize as u64);
                取槽们(&mut f, 方案);
                f.压(RAX);
            }
            // ── **M323**：白名单方法 `列表.计数(x)` / `列表.索引(x)` ──
            // 栈：… 引用位置, 实参
            指令::方法元素 { 方法, 浮点 } => {
                f.弹(RAX);                       // 实参（整数或浮点位模式）
                f.存(RBP, -80, RAX);
                f.弹(助2_R);                     // 引用位置
                f.搬(助1_R, R12);
                f.取址下标(助2_R, 助1_R, 助2_R);
                f.取(助1_R, 助2_R, 0);           // 句柄
                存槽们(&mut f, 方案);
                f.取(助2_R, RBP, -80);           // 第 2 个实参 = 值位
                f.立即(助3_R, if 浮点 { 1 } else { 0 });
                match 方法 {
                    内建方法::计数 => {
                        f.调(super::计数元素 as usize as u64);
                        取槽们(&mut f, 方案);
                        f.压(RAX);
                    }
                    内建方法::索引 => {
                        f.取址(助4_R, RBP, -16); // 第 4 个实参 = 结果草稿
                        f.调(super::索引元素 as usize as u64);
                        取槽们(&mut f, 方案);
                        f.测(RAX);
                        f.跳(&[0x0F, 0x85], 标优); // 找不到 ⇒ 去优化
                        f.取(RAX, RBP, -16);
                        f.压(RAX);
                    }
                }
            }
            指令::整数转文本 { dst } => {
                f.弹(助1_R);
                存槽们(&mut f, 方案);
                f.立即(助2_R, dst as i64);
                f.取址下标(助2_R, R12, 助2_R);
                f.取(助2_R, 助2_R, 0);
                f.调(super::整数_转文本 as usize as u64);
                取槽们(&mut f, 方案);
                f.立即(RAX, dst as i64);
                f.取址下标(RAX, R12, RAX);
                f.取(RAX, RAX, 0);
                f.压(RAX);
            }
            指令::追加元素布尔 => {
                f.弹(助2_R);
                f.弹(RAX);
                f.搬(助1_R, R12);
                f.取址下标(RAX, 助1_R, RAX);
                f.取(助1_R, RAX, 0);
                存槽们(&mut f, 方案);
                f.调(super::追加元素布尔 as usize as u64);
                取槽们(&mut f, 方案);
            }
            指令::追加元素文本 => {
                f.弹(助2_R);
                f.弹(RAX);
                f.搬(助1_R, R12);
                f.取址下标(RAX, 助1_R, RAX);
                f.取(助1_R, RAX, 0);
                存槽们(&mut f, 方案);
                f.调(super::追加元素文本 as usize as u64);
                取槽们(&mut f, 方案);
            }
            指令::切片文本长度 => {
                f.弹(RAX);
                f.存(RBP, -88, RAX);
                f.弹(助2_R);
                f.弹(助1_R);
                存槽们(&mut f, 方案);
                f.取(助3_R, RBP, -88);
                f.调(super::文本_切片长度 as usize as u64);
                取槽们(&mut f, 方案);
                f.压(RAX);
            }
            指令::文本下标长度 => {
                f.弹(助2_R);
                f.弹(助1_R);
                存槽们(&mut f, 方案);
                f.调(super::文本_下标检查 as usize as u64);
                取槽们(&mut f, 方案);
                f.测(RAX);
                f.跳(&[0x0F, 0x85], 标优);
                压数(&mut f, 1);
            }
            // ---- M357：文本 / 字典 / 实例 ----
            指令::压文本常(pos) => {
                f.立即(RAX, pos as i64);
                f.取址下标(RAX, R12, RAX);
                f.取(RAX, RAX, 0);
                f.压(RAX);
            }
            指令::文本拼接 { dst } => {
                f.弹(助2_R);
                f.弹(助1_R);
                存槽们(&mut f, 方案);
                f.立即(助3_R, dst as i64);
                f.取址下标(助3_R, R12, 助3_R);
                f.取(助3_R, 助3_R, 0);
                f.调(super::文本_拼接 as usize as u64);
                取槽们(&mut f, 方案);
                f.立即(RAX, dst as i64);
                f.取址下标(RAX, R12, RAX);
                f.取(RAX, RAX, 0);
                f.压(RAX);
            }
            指令::文本追加槽 { 槽, 源 } => {
                match 源 {
                    super::文本源::常(pos) => {
                        f.立即(助2_R, pos as i64);
                        f.取址下标(助2_R, R12, 助2_R);
                        f.取(助2_R, 助2_R, 0);
                    }
                    super::文本源::槽(k) => f.搬(助2_R, 槽寄[k as usize]),
                }
                f.搬(助1_R, 槽寄[槽 as usize]);
                存槽们(&mut f, 方案);
                f.调(super::文本_追加 as usize as u64);
                取槽们(&mut f, 方案);
            }
            指令::取文本下标 { dst } => {
                f.弹(助2_R);
                f.弹(助1_R);
                存槽们(&mut f, 方案);
                f.立即(助3_R, dst as i64);
                f.取址下标(助3_R, R12, 助3_R);
                f.取(助3_R, 助3_R, 0);
                f.调(super::文本_下标 as usize as u64);
                取槽们(&mut f, 方案);
                f.测(RAX);
                f.跳(&[0x0F, 0x85], 标优);
                f.立即(RAX, dst as i64);
                f.取址下标(RAX, R12, RAX);
                f.取(RAX, RAX, 0);
                f.压(RAX);
            }
            指令::切片文本 { dst } => {
                // ⚠️ `助3_R`/`助4_R` 在 Windows 上是 r8/r9（槽 0/1）：必须在
                // `存槽们` **之前**先把 stop 暂存到草稿区，免得把槽寄存器踩了。
                f.弹(RAX);
                f.存(RBP, -88, RAX);       // 止
                f.弹(助2_R);               // 起（rdx/rsi，非槽寄存器）
                f.弹(助1_R);               // 文本指针（rcx/rdi，非槽寄存器）
                存槽们(&mut f, 方案);
                f.取(助3_R, RBP, -88);     // 止（现在槽寄存器已保存）
                f.立即(助4_R, dst as i64);
                f.取址下标(助4_R, R12, 助4_R);
                f.取(助4_R, 助4_R, 0);
                f.调(super::文本_切片 as usize as u64);
                取槽们(&mut f, 方案);
                f.测(RAX);
                f.跳(&[0x0F, 0x85], 标优);
                f.立即(RAX, dst as i64);
                f.取址下标(RAX, R12, RAX);
                f.取(RAX, RAX, 0);
                f.压(RAX);
            }
            指令::文本长度 => {
                f.弹(助1_R);
                存槽们(&mut f, 方案);
                f.调(super::文本_长度 as usize as u64);
                取槽们(&mut f, 方案);
                f.压(RAX);
            }
            指令::比文本 { 比较 } => {
                f.弹(助2_R);
                f.弹(助1_R);
                存槽们(&mut f, 方案);
                let op = match 比较 {
                    比较::等 => 0, 比较::不等 => 1, 比较::小于 => 2,
                    比较::大于 => 3, 比较::小于等 => 4, 比较::大于等 => 5,
                };
                f.立即(助3_R, op);
                f.调(super::文本_比较 as usize as u64);
                取槽们(&mut f, 方案);
                f.压(RAX);
            }
            指令::存字典 { 浮点 } => {
                f.弹(RAX); f.存(RBP, -80, RAX);
                f.弹(RAX); f.存(RBP, -88, RAX);
                f.弹(助2_R);
                f.搬(助1_R, R12);
                f.取址下标(助2_R, 助1_R, 助2_R);
                f.取(助1_R, 助2_R, 0);
                存槽们(&mut f, 方案);
                f.取(助2_R, RBP, -88);
                f.取(助3_R, RBP, -80);
                f.立即(助4_R, if 浮点 { 1 } else { 0 });
                let 帮手 = if 方案.省字典撤销 {
                    super::字典_设快 as usize as u64
                } else {
                    super::字典_设 as usize as u64
                };
                f.调(帮手);
                取槽们(&mut f, 方案);
                f.测(RAX);
                f.跳(&[0x0F, 0x85], 标优);
            }
            指令::存字典槽 { 容器, 索引, 浮点 } => {
                f.弹(RAX); f.存(RBP, -80, RAX);
                f.搬(RAX, 槽寄[索引 as usize]); f.存(RBP, -88, RAX);
                f.搬(助2_R, 槽寄[容器 as usize]);
                f.搬(助1_R, R12);
                f.取址下标(助2_R, 助1_R, 助2_R);
                f.取(助1_R, 助2_R, 0);
                存槽们(&mut f, 方案);
                f.取(助2_R, RBP, -88);
                f.取(助3_R, RBP, -80);
                f.立即(助4_R, if 浮点 { 1 } else { 0 });
                let 帮手 = if 方案.省字典撤销 {
                    super::字典_设快 as usize as u64
                } else {
                    super::字典_设 as usize as u64
                };
                f.调(帮手);
                取槽们(&mut f, 方案);
                f.测(RAX);
                f.跳(&[0x0F, 0x85], 标优);
            }
            指令::取字典整数 => {
                f.弹(RAX); f.存(RBP, -80, RAX);
                f.弹(助2_R);
                f.搬(助1_R, R12);
                f.取址下标(助2_R, 助1_R, 助2_R);
                f.取(助1_R, 助2_R, 0);
                存槽们(&mut f, 方案);
                f.取(助2_R, RBP, -80);
                f.取址(助3_R, RBP, -16);
                f.调(super::字典_取 as usize as u64);
                取槽们(&mut f, 方案);
                f.测(RAX);
                f.跳(&[0x0F, 0x85], 标优);
                f.取(RAX, RBP, -16);
                f.压(RAX);
            }
            指令::取长度字典 => {
                f.弹(助2_R);
                f.搬(助1_R, R12);
                f.取址下标(助2_R, 助1_R, 助2_R);
                f.取(助1_R, 助2_R, 0);
                存槽们(&mut f, 方案);
                f.调(super::字典_长度 as usize as u64);
                取槽们(&mut f, 方案);
                f.压(RAX);
            }
            指令::实例读字段 { 槽: _, 名位 } => {
                // 宿主在进循环前把 getter 字段值读出来装进常量位（值盒指针），
                // 这里直接两次解引用（不发帮手调用）。
                f.立即(RAX, 名位 as i64);
                f.取址下标(RAX, R12, RAX);
                f.取(RAX, RAX, 0);
                f.取(RAX, RAX, 0);
                f.压(RAX);
            }
            指令::丢弃 => f.弹(RAX),
            指令::比压 { 比较: c, 类型, 左转, 右转 } => match 类型 {
                类型::引用 | 类型::文本 | 类型::字典 | 类型::实例 | 类型::布尔 | 类型::占位 | 类型::布尔 => return None,
                类型::整数 => {
                    f.弹(RDX);
                    f.弹(RAX);
                    f.算(0x39, RAX, RDX);      // cmp rax, rdx
                    f.比成(c);                 // al = 0/1
                    f.压(RAX);
                }
                类型::浮点 => 发浮点比(&mut f, c, 左转, 右转),
            },
            指令::算存(左, op, 右, k) => {
                装(&mut f, RAX, 左);
                装(&mut f, RDX, 右);
                match op {
                    运算::加 => f.算(0x01, RAX, RDX),
                    运算::减 => f.算(0x29, RAX, RDX),
                    _ => f.乘(RAX, RDX),
                }
                f.跳(&[0x0F, 0x80], 标优);    // jo 去优化
                f.搬(槽寄[k as usize], RAX);
            }
            指令::比跳(左, c, 右, 标) => {
                装(&mut f, RAX, 左);
                装(&mut f, RDX, 右);
                f.算(0x39, RAX, RDX);
                f.跳(&[0x0F, 假跳(c)], 标);
            }
            指令::比真跳(左, c, 右, 标) => {
                装(&mut f, RAX, 左);
                装(&mut f, RDX, 右);
                f.算(0x39, RAX, RDX);
                f.跳(&[0x0F, 真跳(c)], 标);
            }
        }
    }

    // 正常出口（0）
    f.打标(标出);
    收(&mut f, 方案, 0, true);
    // `中断`（2）—— **要写回**：跳出循环之后那些变量还要用
    f.打标(标断);
    收(&mut f, 方案, 2, true);
    // 去优化（1）—— **不写回**
    f.打标(标优);
    收(&mut f, 方案, 1, false);

    f.收尾()
}

// ---------------------------------------------------------------------------
// 函数级 JIT 的 x86-64 后端（M190）
// ---------------------------------------------------------------------------

/// 第 3 个参数寄存器（1、2 在上面，紧挨着 `参1` / `参2`）。
#[cfg(windows)]
const 参3: 寄 = 寄 { 号: 0, 扩: true }; // r8
#[cfg(not(windows))]
const 参3: 寄 = 寄 { 号: 2, 扩: false }; // rdx

/// 第 4 个参数寄存器：**去优化旗的指针**（见 `已编函数::调用`）。
#[cfg(windows)]
const 参4: 寄 = 寄 { 号: 9, 扩: true }; // r9
#[cfg(not(windows))]
const 参4: 寄 = 寄 { 号: 1, 扩: false }; // rcx

/// 把一整个函数编成机器码（M190，设计见 D114）。
///
/// ## 约定
///
/// ```text
/// extern "C" fn(a: i64, b: i64, c: i64) -> (i64, i64)
///                                          ↑ rax   ↑ rdx（0 = 正常，1 = 去优化）
/// ```
///
/// 形参固定三个（用不到的不读），这样调用点不必按实参个数写分支。
///
/// ## 帧布局（`rbp` 往下）
///
/// ```text
/// [rbp-8]       第 0 个槽
/// [rbp-16]      第 1 个槽 …
/// ...           表达式栈（8 层）
/// [rsp .. +32]  给被调者的 shadow space（Windows 要，SysV 留着也无害）
/// ```
///
/// 🔴 **`sub rsp` 必须是 16 的倍数**：`call` 压 8 字节返回地址，进函数时
/// `rsp ≡ 8 (mod 16)`；`push rbp` 之后变回 0（mod 16），再减去 16 的倍数就一直是 0
/// —— 这样我们的 `call` 到被调者时，它看到的又正好是「8（mod 16）」。
/// 错一位不会立刻崩，而是**某些** SSE 指令或库函数里崩。
pub(super) fn 生成函数(
    形: &super::函数方案,
    指令们: &[crate::Instr],
    常量们: &[Val],
) -> Option<Vec<u8>> {
    use crate::op;
    macro_rules! 编不了 {
        () => {{
            if std::env::var("JISHI_JIT_DEBUG").is_ok() {
                eprintln!("[jit-func码] 第 {} 行放弃", line!());
            }
            return None;
        }};
    }

    let 指令们 = super::有效指令(指令们, 常量们);
    let 总 = 指令们.len();
    let 完标 = (总 + 1) as u16; // 正常返回
    let 去标 = (总 + 2) as u16; // 去优化
    let mut f = 发::new(总 + 3); // 0 = 函数入口，1..=总 = 各条字节码

    let 槽数 = 形.槽数;
    const 栈层: usize = 8;
    // 槽 + 表达式栈 + 旗指针 + **8 格实参区**（M248）+ 32 字节 shadow
    //
    // 📌 实参区**全函数共用一块**（不是每层一块）：`call` 之前把实参摆好、
    // 立刻 `call`，回来之后外层不再需要它们 —— 所以内层覆盖这块是安全的。
    // 每层一块要多算 `深`（运行期才知道），而这块的用途本身就没有嵌套生命周期。
    let 帧 = ((8 * (槽数 + 栈层 + 1 + 8) + 32) + 15) / 16 * 16;
    // 去优化旗的指针放在「槽 + 栈」之后那格
    let 旗偏 = -(8 * (槽数 + 栈层 + 1) as i8);
    //: 实参区第 k 格（在旗指针**下面**，共 8 格）
    let 参区 = |k: usize| -> i32 { -(8 * (槽数 + 栈层 + 2 + k) as i32) };
     let 槽偏 = |i: usize| -> i8 { -(8 * (i as i8 + 1)) };
    let 栈偏 = |j: usize| -> i8 { -(8 * (槽数 as i8 + j as i8 + 1)) };

    f.打标(0);
    f.b(0x55); // push rbp
    f.b(0x48);
    f.b(0x89);
    f.b(0xE5); // mov rbp, rsp
    f.b(0x48);
    f.b(0x81);
    f.b(0xEC); // sub rsp, imm32
    f.码.extend_from_slice(&(帧 as u32).to_le_bytes());

    // 🔴 **M248：参数走两个指针**
    //
    // 签名是 `extern "C" fn(*const i64, *mut i64) -> i64` ⇒ 两套 ABI 都是
    // 「前 2 个参数进寄存器」⇒ **参数在 `参1`（rcx / rdi）和 `参2`（rdx / rsi）里**，
    // 不在栈上。
    //
    // 🔴 **我第一版写成 `[rbp+16]` / `[rbp+24]`（从栈读），结果段错误** ——
    // 那两个位置是**调用者的影子空间**（Windows x64 的 32 字节 shadow），
    // 里面是垃圾。JIT 内部 `E8` 调用时我们自己也没分配 shadow，两边都读错。
    // 教训：**先确认 ABI 把参数放在哪，再写序言** —— 「两个指针」不等于「压栈」。
    // 🔴 **顺序要紧**：旗指针（第 2 个参数，`rdx`）必须**先存**下来。
    // 下面那个循环拿 `rdx` 当临时寄存器 —— 先循环再存旗的话，`rdx` 里已经是
    // 最后一个形参了，旗指针当场丢失 ⇒ 后面「数深度」解引用垃圾指针 ⇒
    // **访问冲突**（`0xC0000005`）。第一版就是这么崩的。
    //
    // 旗 + 深度的指针 —— 深递归时也要一路传下去。
    // 🔴 **为什么要自己数深度**：解释器有 `MAX_FRAMES`（1000）的递归上限，
    // 而机器码的递归不建解释器帧 ⇒ 不数的话「`数(1500)` 解释器报错、JIT 跑通」，
    // 那就是**改了语义**；更糟的是死递归会变成真撞栈（崩溃），而不是那句人话报错。
    f.存(RBP, 旗偏, 参2);
    for i in 0..形.参数数 {
        f.取(RDX, 参1, (i * 8) as i8);   // mov rdx, [实参数组 + 8i]
        f.存(RBP, 槽偏(i), RDX);
    }
    // 进一层：`inc qword [ptr+8]`，再与 1000 比
    f.取(RAX, RBP, 旗偏);
    f.b(0x48);
    f.b(0xFF);
    f.b(0x40);
    f.b(0x08); // inc qword [rax+8]
    f.b(0x48);
    f.b(0x81);
    f.b(0x78);
    f.b(0x08); // cmp qword [rax+8], imm32
    f.码.extend_from_slice(&1000i32.to_le_bytes());
    f.跳(&[0x0F, 0x8D], 去标); // jge：超过上限 ⇒ 去优化（交给解释器报那句人话）

    let 深表 = super::函数栈深(指令们)?;
    let mut 种: Vec<Option<usize>> = Vec::new();

    for (i, ins) in 指令们.iter().enumerate() {
        let mut 深: usize = 深表[i];
        f.打标((i + 1) as u16);
        match ins.op {
            op::LOAD_CONST => {
                let v = super::取函数常数值(常量们, ins.a)?;
                f.立即(RAX, v);
                if 深 >= 栈层 {
                    编不了!();
                }
                f.存(RBP, 栈偏(深), RAX);
                深 += 1;
                种.push(None);
            }
            op::LOAD_FAST => {
                let k = ins.a as usize;
                // 🔴 **M248**：槽在**栈**上（），不受寄存器个数限制 ——
                // 原来写死 8 是个「跟寄存器对齐」的旧约束，8 形参一进来就不够。
                // 按**实际槽数**判断才对。
                if k >= 槽数 {
                    编不了!();
                }
                f.取(RAX, RBP, 槽偏(k));
                if 深 >= 栈层 {
                    编不了!();
                }
                f.存(RBP, 栈偏(深), RAX);
                深 += 1;
                种.push(None);
            }
            op::STORE_FAST => {
                if 深 == 0 {
                    编不了!();
                }
                深 -= 1;
                种.pop();
                let k = ins.a as usize;
                // 🔴 **M248**：槽在**栈**上（），不受寄存器个数限制 ——
                // 原来写死 8 是个「跟寄存器对齐」的旧约束，8 形参一进来就不够。
                // 按**实际槽数**判断才对。
                if k >= 槽数 {
                    编不了!();
                }
                f.取(RAX, RBP, 栈偏(深));
                f.存(RBP, 槽偏(k), RAX);
            }
            op::POP_TOP => {
                if 深 == 0 {
                    编不了!();
                }
                深 -= 1;
                种.pop();
            }
            op::LOAD_GLOBAL => {
                // 🔴 **不算槽、但要算深度**：函数值不物化（`call` 直接打到自己），
                // 可它仍然占一个「表达式栈位置」—— 忘了加这一句，后面每个
                // `CALL` 的实参偏移都会差一格（第一版就是这么错的）。
                if 深 >= 栈层 {
                    编不了!();
                }
                深 += 1;
                种.push(Some(ins.a as usize));
            }
            op::BIN_OP => {
                let 算 = super::认运算(ins.a)?;
                if 深 < 2 {
                    编不了!();
                }
                深 -= 2;
                种.pop();
                种.pop();
                f.取(RCX, RBP, 栈偏(深 + 1)); // 右
                f.取(RAX, RBP, 栈偏(深)); // 左
                match 算 {
                    super::运算::加 => f.算(0x01, RAX, RCX),
                    super::运算::减 => f.算(0x29, RAX, RCX),
                    super::运算::乘 => f.乘(RAX, RCX),
                    _ => return None,
                }
                f.跳(&[0x0F, 0x80], 去标); // jo
                f.存(RBP, 栈偏(深), RAX);
                深 += 1;
                种.push(None);
            }
            // **M247 超指令**：`BIN_FF` = 压槽a + 压槽b + 算；`BIN_FC` = 压槽a + 压常量 + 算。
            // ⚠️ 不走表达式栈中转（省掉两次 `存`/`取`）—— 这就是超指令的收益。
            op::BIN_FF | op::BIN_FC => {
                let 算 = super::认运算(ins.c)?;
                f.取(RAX, RBP, 槽偏(ins.a as usize)); // 左操作数
                if ins.op == op::BIN_FF {
                    if ins.b < 0 || ins.b as usize >= 槽数 {
                        编不了!();
                    }
                    f.取(RCX, RBP, 槽偏(ins.b as usize)); // 右 = 槽
                } else {
                    let v = super::取函数常数值(常量们, ins.b)?;
                    f.立即(RCX, v);                        // 右 = 常量
                }
                match 算 {
                    super::运算::加 => f.算(0x01, RAX, RCX),
                    super::运算::减 => f.算(0x29, RAX, RCX),
                    super::运算::乘 => f.乘(RAX, RCX),
                    _ => return None,
                }
                f.跳(&[0x0F, 0x80], 去标); // jo
                if 深 >= 栈层 {
                    编不了!();
                }
                f.存(RBP, 栈偏(深), RAX);
                深 += 1;
                种.push(None);
            }
            op::COMPARE => {
                let 比 = super::认比较(ins.a)?;
                if 深 < 2 {
                    编不了!();
                }
                深 -= 2;
                种.pop();
                种.pop();
                f.取(RCX, RBP, 栈偏(深 + 1)); // 右
                f.取(RAX, RBP, 栈偏(深)); // 左
                f.算(0x39, RAX, RCX); // cmp rax, rcx
                f.比成(比);
                f.存(RBP, 栈偏(深), RAX);
                深 += 1;
                种.push(None);
            }
            op::POP_JUMP_IF_FALSE | op::POP_JUMP_IF_TRUE => {
                if 深 == 0 || ins.a < 0 || ins.a as usize > 总 {
                    编不了!();
                }
                深 -= 1;
                种.pop();
                f.取(RAX, RBP, 栈偏(深));
                f.测(RAX);
                let 码: &[u8] = if ins.op == op::POP_JUMP_IF_FALSE {
                    &[0x0F, 0x84] // jz
                } else {
                    &[0x0F, 0x85] // jnz
                };
                f.跳(码, (ins.a as usize + 1) as u16);
            }
            op::JUMP => {
                if ins.a < 0 || ins.a as usize > 总 {
                    编不了!();
                }
                f.跳(&[0xE9], (ins.a as usize + 1) as u16);
            }
            op::RETURN => {
                if 深 == 0 {
                    编不了!();
                }
                深 -= 1;
                种.pop();
                f.取(RAX, RBP, 栈偏(深));
                f.跳(&[0xE9], 完标);
            }
            op::CALL => {
                let 实参 = ins.a as usize;
                if 实参 > 8 || 深 < 实参 + 1 {
                    编不了!();
                }
                深 -= 实参 + 1;
                种.truncate(深);
                // **M248**：把实参从表达式栈搬进「实参区」，再把**它的地址**传过去。
                // 先搬后取址：两者都读 `[rbp+…]`，顺序反了会把新值当旧值。
                for k in 0..实参 {
                    f.取(RAX, RBP, 栈偏(深 + 1 + k));
                    f.存32(RBP, 参区(k), RAX);   // ⚠️ 32 位位移：参区可能超 i8
                }
                f.取址32(参1, RBP, 参区(0));    // 第 1 个参数 = 实参数组地址
                f.取(参2, RBP, 旗偏);            // 第 2 个参数 = 旗指针（原样传给内层）
                f.跳(&[0xE8], 0); // call 函数入口（自己的起点）
                // 内层把旗立起来 ⇒ 整段退出去优化（RAX 里是垃圾，别用）
                //
                // 🔴 两级间接：`[rbp+旗偏]` 存的是**指针**，旗的值在那个地址上。
                // 第一版只读了指针就 `test`（指针永远非空）⇒ 每次都判「去优化」。
                f.取(RCX, RBP, 旗偏); // rcx = 指针
                f.b(0x48);
                f.b(0x8B);
                f.b(0x09); // mov rcx, [rcx] —— 真正的旗值
                f.测(RCX);
                f.跳(&[0x0F, 0x85], 去标);
                f.存(RBP, 栈偏(深), RAX);
                深 += 1;
                种.push(None);
            }
            op::DUP_TOP => {
                if 深 == 0 || 深 >= 栈层 {
                    编不了!();
                }
                f.取(RAX, RBP, 栈偏(深 - 1));
                f.存(RBP, 栈偏(深), RAX);
                深 += 1;
                种.push(None);
            }
            op::UNARY_OP => {
                if ins.a != 1 || 深 == 0 {
                    编不了!();
                }
                f.取(RAX, RBP, 栈偏(深 - 1));
                f.测(RAX);
                f.比成(super::比较::等);
                f.存(RBP, 栈偏(深 - 1), RAX);
            }
            _ => return None,
        }
    }

    // 走到函数末尾还没 `返回` ⇒ 形态不认识（让调用方走解释器，而不是猜）
    f.跳(&[0xE9], 去标);

    f.打标(完标);
    还一层(&mut f, 旗偏);
    f.b(0xC9); // leave（值在 rax）
    f.b(0xC3); // ret

    f.打标(去标);
    if std::env::var("JISHI_JIT_DEBUG").is_ok() {
        eprintln!("[jit-func码] 总={总} 帧={帧}");
    }
    // 🔴 **M358**：`[rbp+旗偏]` 里存的是**指针**（`参2`），旗在它指向处。
    // 第一版写的是 `mov qword [rbp+旗偏], 1` —— 把指针**覆盖成 1**，紧接着
    // `还一层` 又去 `[1+8]` 做 `dec` ⇒ 访问冲突（`0xC0000005`）。
    // 正确：先取出指针到 `rcx`，再 `mov qword [rcx], 1`（AArch64 那边本来就是对的）。
    f.取(RCX, RBP, 旗偏);
    f.码.extend_from_slice(&[0x48, 0xC7, 0x01, 0x01, 0x00, 0x00, 0x00]); // mov qword [rcx], 1
    f.异或(RAX, RAX); // 值给 0（调用方会丢掉）
    还一层(&mut f, 旗偏);
    f.b(0xC9);
    f.b(0xC3);

    let r = f.收尾();
    if r.is_none() && std::env::var("JISHI_JIT_DEBUG").is_ok() {
        eprintln!("[jit-func码] 收尾失败：有跳转找不到落点");
    }
    r
}

/// `mov rcx, [rbp+旗偏]; dec qword [rcx+8]` —— 退一层递归深度。
///
/// 用 `rcx` 而不是 `rax`：正常出口时 `rax` 里正装着返回值。
fn 还一层(f: &mut 发, 旗偏: i8) {
    f.取(RCX, RBP, 旗偏);
    f.b(0x48);
    f.b(0xFF);
    f.b(0x49);
    f.b(0x08); // dec qword [rcx+8]
}
