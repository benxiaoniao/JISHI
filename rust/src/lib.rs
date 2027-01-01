//! 基石（jishi）中文编程语言的 Rust 字节码解释器（M13.3）。
//!
//! 消费 M13.1 产出的 JSON 字节码，脱离 Python 独立执行基石代码。
//! 语义与 Python VM / JS VM 对齐。

use std::any::Any;
use std::cell::{Ref, RefCell};
use std::collections::HashMap;
use std::rc::Rc;
use std::sync::atomic::{AtomicUsize, Ordering as AtomicOrdering};

mod crypto;
mod gbk_table;   // M204：GBK 码表（生成物，见 tools/gen_gbk_table.py）
// M299：TrueType 字体解析与光栅化（零依赖；`字体` 模块的实现底座）
pub mod font;
// M300：CFF / Type 2 charstring（`.otf` 的三次轮廓）
pub mod cff;
pub mod pngdec;  // M205：PNG 解码（自己的，替掉 `png` crate；托盘/窗口图标用）
pub mod pngenc;  // M207：PNG 编码（`图形.截图`；M341 起 IDAT 真 zlib deflate）
mod fasthash;   // M212：字典/集合的快哈希（FxHash 风格 + 进程随机种子）
mod jint;       // M214：整数的「对齐 8」存储壳（语义仍是 i128，Val 32 → 24）
mod jstr;       // M214b：文本的 16 字节表示（≤7B 内联 + 一次分配的堆串）
mod http;
mod inflate;
pub(crate) mod deflate; // M341：DEFLATE 压缩（LZ77 + Huffman；压缩/PNG gzip 用）
pub mod json;
mod regex;
// M194：一个够用就停的 XML 解析器（.docx 的正文是 XML）
pub mod xml;
// M188：`jishi_seed` 要给 wasm 入口用（`随机` 在 wasm 上没有时钟）
pub mod stdlib;
// M51：标准库函数签名表（由 `tools/gen_stdlib_sigs.py` 从 Python 侧
// jishi/stdlib/*.py 生成）。命名参数要按「模块.函数」查它才能映射回位置参数。
mod stdlib_sigs;
/// **树遍历参考执行器**（R6 主体）：吃 AST JSON、不经过字节码 ——
/// 与字节码 VM 互为参考实现。见它自己的文档注释。
mod walk;
/// **单文件应用**（M253）：把一个 `.jsh` 打进 `jishi.exe` 的副本，双击就跑。
pub mod singlefile;
/// **给单文件应用塞图标**（M254）：改 PE 资源段，手写 kernel32 声明。
pub mod icon;
pub mod errcodes;   // R7.1-b：错误码表 + `jishi 错误 [码]` 的渲染（工具链迁移第一件）
pub mod checker;    // R7.1-c：源码静态检查（checker.py + scope.py 的移植）
mod checker_m334;   // M334：静态检查新增规则（E0301/遮蔽模块/E0306/call.discard）
pub mod typecheck;   // M369：可选静态类型检查（--类型检查；E0401–E0405）
pub mod formatter;  // R7.1-d：代码格式化（formatter.py 的移植）
pub mod jsonw;      // R7.2 起：保序 JSON 写出器（--lang-spec 与 LSP 共用）
// M174：原生窗口（wry + 系统 WebView）。**可选特性** —— wasm 构建
// （`default-features = false`）里整个模块不存在，`窗口.打开({原生:真})` 会
// 明确报「这个构建没有原生窗口」，而不是含糊地失败。
#[cfg(feature = "native-window")]
pub mod native_window;
// M175：单实例（锁文件 + 本地端口）。挂在 `native-window` 下面 ——
// 单实例的用途是「别开第二个窗口」，没有窗口就没有意义。
#[cfg(feature = "native-window")]
pub mod single_instance;
// M174：ABI 3 —— 页面里的基石代码 → 宿主（单向命令）。
// 不依赖 `native-window`：wasm 构建里也要有（它就是给 wasm 用的）。
pub mod abi3;
/// M202b：**编进二进制的基石库模块**（`rust/build.rs` 生成的那张表）。
///
/// Rust 宿主是单二进制分发，旁边不放 `.jsh`；`数据库` 搬进 `.jsh` 之后没有
/// 原生实现了，所以把那**同一份源码**嵌进来，编译期走同一套展开逻辑。
mod 内嵌库 {
    include!(concat!(env!("OUT_DIR"), "/stdlib_embed.rs"));
}

/// 给编译入口用的那张表（见 [`内嵌库`]）。
pub(crate) fn 内嵌库模块() -> &'static [(&'static str, &'static str)] {
    内嵌库::内嵌库
}

/// M335：`name` 是不是**用基石写的标准库模块**（`stdlib-jishi/<name>.jsh` 共七个）。
/// `$造模块` 只给这类模块做「一次执行一份实例」缓存。
pub(crate) fn 是基石库模块(name: &str) -> bool {
    // ⚠️ 不能只看 `内嵌库模块()`（只有 `数据库`/`中文`/`训练` 三个）：
    //    另外四个（`参数`/`容器`/`统计`/`迭代`）在 Rust 宿主有原生实现、
    //    Rust 前端走 IMPORT 不进 `$造模块`；但 **Python 前端编译出来的字节码**
    //    仍按 `jishilib` 把七个全展开成 `$造模块(…)`。名单与
    //    `oracle/jishi/stdlib-jishi/*.jsh` 对齐（`test_m335` 钉着）。
    const 名单: &[&str] = &["数据库", "中文", "训练", "参数", "容器", "统计", "迭代"];
    名单.contains(&name)
}

/// M335：本地包搜索目录里有没有同名包（防 `$造模块` 把本地包与同名基石库模块
/// 混成同一个实例）。与 Python `runtime._有同名本地包` 同一口径。
pub(crate) fn 有同名本地包(name: &str, 脚本目录: Option<&str>) -> bool {
    jishi_frontend::localpkg::package_roots_at(脚本目录)
        .iter()
        .any(|base| std::path::Path::new(base).join(name).is_dir())
}

pub mod packcmd;    // M172：`jishi 打包`（四类产物）
pub mod brotli;     // M312：自带的 Brotli 编码器（`构建wasm` 直接产 `.wasm.br`）
pub mod wasmcmd;    // M312：`jishi 构建wasm`（按导入闭包裁剪 wasm 标准库 + 模块清单）
pub mod wasm_manifest; // M376：wasm 运行时清单（`--wasm-info`；单一来源 wasm/jishi-wasm.json）
pub mod installer;  // M200：装 / 卸 / 升的判定与回滚（静默安装与向导共用一份）
pub mod scope;      // R7.3：AST 作用域分析（scope.py 的移植，checker 与 LSP 共用）
pub mod lsp;        // R7.3：语言服务器（lsp.py 的移植，`jishi-rs lsp`）
pub mod run;        // R7.4：CLI 主入口（cli.py 的移植）
/// M343：崩溃与终止诊断（panic hook / 可捕获信号 / 崩溃日志）
#[cfg(not(target_arch = "wasm32"))]
pub mod crash;
#[cfg(feature = "vmprofile")]
pub mod vmprof;
pub mod ir;      // M351：执行 IR（提升 / 验证 / 规范 dump / IR 解释器）
pub mod feedback; // M352：类型反馈与内联缓存档案（.jip）：采集 / 读写 / 校验
pub mod codegen; // M353：共享后端 ①：x86-64 Tier 1 基线整函数编译（JIT）
pub mod aot;     // M354：AOT 基线产物 .jaot（离线编译 / 装载 / 校验 / 回退）
pub mod diag;    // M361：优化码诊断定位（状态表/栈映射 → 源 PC/行列；--diag-selftest）
pub mod profiler; // M362：`jishi 剖析` 产品化剖面（热点/去优化/内联缓存/分配/内联决策）
pub mod sandbox;    // R7.4：沙箱（sandbox.py 的移植）
pub mod frame;      // M186：常驻 VM 的帧循环登记表（D110）
                    // ⚠️ 不依赖 `native-window` / wasm：两边都要有。
#[cfg(feature = "jit")]
pub(crate) mod jit; // M180：整数循环的 JIT（x86-64；编不了就退回解释器）
                    // ⚠️ `pub(crate)` 而不是 `pub`：它的接口用 `Instr` / `Val`
                    // 这些 crate 内部的类型，`pub` 会触发 `private_interfaces`
                    // 告警（CI 上抓到的）—— 而它本来也不该对外。
pub mod mcp;        // R7.4：MCP 服务器（mcp_server.py 的移植，`jishi-rs mcp`）
pub mod debugger;   // R7.5：调试会话（debugger.py 的移植）
pub mod dap;        // R7.5：DAP 适配器（dap.py 的移植，`jishi-rs dap`）
pub mod packages;   // R7.6：包管理（packages.py + cli.py 的包命令）
mod localpkg;       // M145：本地包**加载**（`导入 图片格式转换 从 本地包` 在宿主上真能跑）
pub mod tools;      // R8.4：`医生` / `新项目` / `教程`（发行包换单二进制后不能缺）
pub mod repl;       // R8.4b：交互式 REPL（repl.py 的移植，`-i`）
pub mod selfupdate; // M110：语言本体的升级与卸载（`jishi 升级` / `jishi 卸载 --自身`）
pub mod langdata;   // R7.2：语言元数据的显式表（**生成**，见 tools/gen_langdata_rs.py）
pub mod langspec;   // R7.2：语言元数据 → JSON（`jishi --lang-spec`）
mod zip;
use json::Json;

/// 宿主认的字节码格式版本 —— **四处同步**：`jishi/serialize.py` 的
/// `FORMAT_VERSION`、`core/src/serialize.rs` 的 `FORMAT_VERSION`、
/// `node/index.js` 的 `FORMAT_VERSION`，以及这里。改一处就要改四处。
/// 3: R6.6 起 Code 增加 `local_hints`（按槽位的「赋值前读局部」提示）
pub const BYTECODE_VERSION: i64 = 4;   // 4: M231 `NEW_CELL`

/// 调用栈深度上限（M161）。
///
/// **与 Node 宿主的 `MAX_FRAMES` 取同一个值**，也与 Python 侧（`sys.setrecursionlimit`
/// 下的实际表现）对得上 —— 三处不一致的话，同一段递归在三个引擎上会有三种行为，
/// 而对拍抓不到「谁该报错」这种差异（`check_engines` 比的是同一份程序的输出）。
///
/// 📌 **1000 是「够用又不吃内存」的折中**：普通递归（树遍历、快排、表达式求值）
/// 几十层就够；而把上限放到「不设」的代价是「写错一个递归就把内存吃光」。
pub const MAX_FRAMES: usize = 1000;

mod decimal;
use decimal::{BigInt, Dec, Round};

// ---------------------------------------------------------------------------
// 值表示
// ---------------------------------------------------------------------------
//
// 列表与字典用 `Rc<RefCell<…>>` 包住（M28）：**基石里的容器是引用类型**，
// `令 b = a` 之后 `b.追加(3)` 必须让 `a` 也变（Python / JS 侧都是这个语义，
// C VM 有自己的引用计数）。
//
// 以前这里是裸 `Vec<Val>`，而 `Val` 是值类型、`Clone` 是深拷贝——于是
// `a.追加(3)` 改的是**副本**，原变量纹丝不动：不报错、结果就是错的。
// 推导式（内部走 `列表.追加`）因此返回空列表。
//
// 换成 `Rc<RefCell<…>>` 之后，`Val::clone` 只复制指针，同一份数据被共享，
// 方法内的修改就能被原变量看见。

/// 基石列表（共享可变）
pub(crate) type JList = Rc<RefCell<Vec<Val>>>;
/// 基石字典（共享可变，保持插入顺序 + O(1) 查找）。
///
/// `items` 保持插入顺序（迭代、`键()`、`值()`、显示、`==` 都依赖它）；
/// `index` 给「可哈希的键」提供 O(1) 定位。
///
/// ⚠️ 为什么不是 `HashMap<Val, _>`：`Val` 的 `==` 是**跨类型数值相等**
/// （`1 == 1.0 == 精确("1")` 都是真），而浮点 / 精确小数 / 整数的哈希天然不同——
/// 直接给 `Val` 实现 `Hash` 会「哈希与相等不一致」（两个相等的键落到不同桶，
/// 字典就查不到了）。所以哈希键单独规范化成 `DictKey`（见 `dict_key`）。
/// ⚠️ 也不能只有 `HashMap` 没有 `items`：基石字典对齐 Python 的**有序** dict，
/// 迭代顺序必须确定（同一程序两次运行输出相同）。
#[derive(Clone)]
pub(crate) struct Dict {
    /// 插入序的键值对。**删除打墓碑、不搬移**（见下面 `dead`）。
    items: Vec<(Val, Val)>,
    /// 墓碑位：`dead[i]` 为真 ⇒ `items[i]` 已被删除。
    ///
    /// 🔴 M216：**以前删除是 O(n) 的**（`Vec::remove` 搬移 + 再遍历整个 `index`
    /// 修正下标，两遍）。于是「删 n 个」= O(n²)：实测 8000 个键删一半 **91 ms**，
    /// 而这个斜率在数据库里会变成「删 100 万行要几分钟」。
    ///
    /// 现在删除是 **O(1)**（置 `dead[i]`、从 `index` 摘掉），空洞过半时压缩一次
    /// —— 与 `Set` 用的是同一套（那份注释写得细，见它）。
    ///
    /// ⚠️ 为什么不用 `Vec<Option<(Val, Val)>>`：`Option` 能不能压到 48 字节要靠
    /// 「`Val` 有没有 niche」这个**编译器实现细节**，涨到 56 就是 +17% 内存 ——
    /// 而每个数据库行都是一个字典，这个差价会被放大。`Vec<bool>` 是 1 字节/项，稳。
    dead: Vec<bool>,
    /// 墓碑个数（`len()` 要减掉它）。
    holes: usize,
    /// **M322**：整数键（整数 / 布尔 / 整数浮点归一）单独一张表 —— 表项
    /// `(JInt, usize)` 24 字节（`DictKey` 那张是 32 字节）；`dict_int_key` 与
    /// `dict_key` 的整数判定逐条一致，所以同一个键只会进其中一张表。
    int_index: fasthash::快表<jint::JInt, usize>,
    /// 其它可哈希键（空 / 文本 / 字节 / 图像 / 记录）。
    index: fasthash::快表<DictKey, usize>,
}

/// 字典键的「可哈希规范化」—— 保证 `==` 相等的两个值哈希到**同一个** `DictKey`。
#[derive(Hash, PartialEq, Eq, Clone)]
enum DictKey {
    None_,
    /// `Int` / 整数 `Float`（|f|<2^53 且 fract==0）/ **布尔**都归一到这。
    ///
    /// 归一到一起的判据是 `Val::eq`：`1 == 1.0`、`真 == 1`、`假 == 0`
    /// 都是真 → 它们的哈希键必须相同（哈希与相等必须一致）。
    ///
    /// 🔴 **M295：载荷是 `JInt`（对齐 8），不是裸 `i128`（对齐 16）**。
    /// `i128` 的 16 字节对齐会把**整个枚举**顶到 32、`HashMap` 表项 48 ——
    /// 同机实测插入 **92 ns/次**；换成 `JInt` 之后 24/32 ⇒ **46 ns/次**。
    /// 这跟 M214 给 `Val::Int` 换壳是同一个理由（见 `jint.rs` 文件头）。
    Int(jint::JInt),
    Str(jstr::JStr),
    /// 字节（M113）：与 `Val::Bytes` 一一对应，**可以当字典键 / 集合成员**。
    ///
    /// 🔴 **M295：载荷从 `Vec<u8>` 换成 `Rc<Vec<u8>>`**（与 `Val::Bytes` 同一份）。
    /// 两个好处，第二个才是关键：
    /// ① 造键不再**深拷贝整个字节串**（原来是 `b.as_ref().clone()`）；
    /// ② `Vec<u8>` 是 24 字节，把整个 `DictKey` 顶到 **32**（`size_of` 实测），
    ///    `HashMap` 的每个表项 48 字节 —— 插入实测 **92 ns/次**；
    ///    换成 `Rc` 之后 `DictKey` 24、表项 32 ⇒ **46 ns/次**（同机 A/B）。
    ///    `Val` 是 24 字节，字典又是最热的容器，这个尺寸是会被放大的。
    Bytes(Rc<Vec<u8>>),
    /// 图像（M298）：与 `Val::Image` 一一对应，按内容当键（`Rc` 只一层，撑不破 24 字节）。
    Image(Rc<crate::stdlib::image::Img>),
    /// 记录（M320）：不可变值语义，按内容当键（`RecordKey` 自己实现 Hash/Eq）。
    Record(RecordKey),
    /// 枚举变体值（M368）：不可变值语义，按内容当键。
    Variant(VariantKey),
    /// **非整数浮点**（`1.5` / `±inf`）。存 `to_bits()`，`-0.0` 已归一成正零。
    ///
    /// ⚠️ **只有集合用它**（`set_key`）—— 字典**不能**：精确小数可以做字典键，
    /// 而 `1.5 == 精确("1.5")` 为真；浮点走索引、精确小数回退线性的活，
    /// 「同一个键」会裂成两个。集合不收精确小数（`push` 就拒了），没这顾虑。
    Float(u64),
}
pub(crate) type JDict = Rc<RefCell<Dict>>;

impl Dict {
    pub(crate) fn new() -> Dict {
        Dict { items: Vec::new(), dead: Vec::new(), holes: 0,
               int_index: fasthash::快表::default(),
               index: fasthash::快表::default() }
    }
    /// 第 `i` 项是不是墓碑。
    ///
    /// 🔴 `dead` **只在第一次删除时才分配**（`get` 落空 = 全是活的）。
    /// 这个不是微优化：每个数据库行都是一个字典，20k 行就多 20k 次 `Vec<bool>`
    /// 的 malloc，而其中**一个都不会删**。
    #[inline]
    fn is_dead(&self, i: usize) -> bool {
        matches!(self.dead.get(i), Some(true))
    }
    /// 按插入顺序迭代（**跳过墓碑**）。
    fn iter(&self) -> DictIter<'_> {
        DictIter { items: self.items.iter(), dead: &self.dead, i: 0 }
    }
    fn iter_mut(&mut self) -> DictIterMut<'_> {
        DictIterMut { items: self.items.iter_mut(), dead: &self.dead, i: 0 }
    }
    fn is_empty(&self) -> bool {
        self.len() == 0
    }
    fn len(&self) -> usize {
        self.items.len() - self.holes
    }
    fn clear(&mut self) {
        self.items.clear();
        self.dead.clear();
        self.holes = 0;
        self.int_index.clear();
        self.index.clear();
    }
    /// 追加一对（**不查重**，调用方保证是新的）。
    fn push_live(&mut self, k: Val, v: Val) {
        self.items.push((k, v));
        // `dead` 空 = 「还没有墓碑」，不用跟着长；已经在跟踪时才补一格
        if !self.dead.is_empty() {
            self.dead.push(false);
        }
    }
    /// 拆出底层有序项（**放弃索引**）。调用方要对项做重排 / 消费时用——
    /// 重排之后 `index` 就失效了，不能再当字典用（所以是**消费**掉）。
    pub(crate) fn into_items(self) -> Vec<(Val, Val)> {
        let Dict { items, dead, .. } = self;
        if dead.is_empty() {
            return items;
        }
        items.into_iter().zip(dead).filter(|(_, d)| !*d).map(|(kv, _)| kv).collect()
    }
    /// 克隆出有序项（不动索引；**跳过墓碑**）。
    pub(crate) fn to_items(&self) -> Vec<(Val, Val)> {
        self.iter().cloned().collect()
    }
}

/// `for (k, v) in &字典` 也能走（按插入顺序）。
/// `&Dict` / `&mut Dict` 的迭代器 —— **跳过墓碑**。
///
/// 手写而不是 `impl Iterator`：`IntoIterator for &Dict` 需要一个**具名类型**
/// （关联类型不能是 `impl Trait`）。
pub(crate) struct DictIter<'a> {
    items: std::slice::Iter<'a, (Val, Val)>,
    dead: &'a [bool],
    i: usize,
}
impl<'a> Iterator for DictIter<'a> {
    type Item = &'a (Val, Val);
    #[inline]
    fn next(&mut self) -> Option<Self::Item> {
        loop {
            let kv = self.items.next()?;
            let i = self.i;
            self.i += 1;
            // `dead` 空 = 一个墓碑都没有（见 `Dict::is_dead` 的注释）
            if !matches!(self.dead.get(i), Some(true)) { return Some(kv); }
        }
    }
    fn size_hint(&self) -> (usize, Option<usize>) {
        (0, Some(self.items.len()))
    }
}

pub(crate) struct DictIterMut<'a> {
    items: std::slice::IterMut<'a, (Val, Val)>,
    dead: &'a [bool],
    i: usize,
}
impl<'a> Iterator for DictIterMut<'a> {
    type Item = &'a mut (Val, Val);
    #[inline]
    fn next(&mut self) -> Option<Self::Item> {
        loop {
            let kv = self.items.next()?;
            let i = self.i;
            self.i += 1;
            if !matches!(self.dead.get(i), Some(true)) { return Some(kv); }
        }
    }
}

impl<'a> IntoIterator for &'a Dict {
    type Item = &'a (Val, Val);
    type IntoIter = DictIter<'a>;
    fn into_iter(self) -> Self::IntoIter {
        DictIter { items: self.items.iter(), dead: &self.dead, i: 0 }
    }
}

impl IntoIterator for Dict {
    type Item = (Val, Val);
    type IntoIter = std::vec::IntoIter<(Val, Val)>;
    fn into_iter(self) -> Self::IntoIter {
        self.into_items().into_iter()
    }
}

/// 字典 `==` 与 Python 一致：**顺序无关**，按「键相等 + 对应值相等」判。
/// ⚠️ 旧实现直接比 `Vec<(Val,Val)>`（**顺序相关**）—— `{1:2,3:4} == {3:4,1:2}`
/// 会给出 `false`，而 Python / JS / C 侧都给 `真`。顺手修掉这个跨语言分叉。
impl PartialEq for Dict {
    fn eq(&self, other: &Self) -> bool {
        if self.len() != other.len() {
            return false;
        }
        self.iter().all(|(k, v)| {
            dict_get(other, k).map(|ov| &ov == v).unwrap_or(false)
        })
    }
}
/// 基石集合（共享可变，**按插入顺序**去重——对齐 Python 侧 JishiSet：
/// 迭代顺序必须确定，**不能依赖哈希种子**，否则同一程序两次运行输出不同）。
///
/// `items` 保序（迭代 / 显示 / `转列表` / `==` 都依赖它），`index` 让
/// `包含` / `添加` 的去重 / `移除` 的定位从 O(n) 降到 O(1)。
///
/// ⚠️ **`items` 里可能有空洞**（`None`）：保序集合删掉中间某个元素之后，
/// 其余元素的顺序不能变，把整个尾巴前移是 O(n)，于是「删 n 个」就是 O(n²)。
/// 改成**打墓碑**（置 `None`）+ **空洞过半时压缩一次** → 摊还 O(1) 一次删除。
/// 压缩会重建 `items` **和** `index`（下标全变了，两者必须一起重建）。
///
/// ⚠️ 为什么不是 `HashSet<Val>`：见 `Dict` 的同一段注释（`==` 是跨类型数值
/// 相等 → 不能给 `Val` 直接实现 `Hash`）；另外这里还多一条 **顺序必须确定**。
pub(crate) struct Set {
    items: Vec<Option<Val>>,
    /// 空洞个数（`len()` 要减掉）。
    holes: usize,
    index: fasthash::快表<DictKey, usize>,
}

impl Set {
    fn new() -> Set {
        Set { items: Vec::new(), holes: 0, index: fasthash::快表::default() }
    }
    /// 按插入顺序迭代，**跳过空洞**。
    fn iter(&self) -> impl Iterator<Item = &Val> {
        self.items.iter().filter_map(|slot| slot.as_ref())
    }
    fn len(&self) -> usize {
        self.items.len() - self.holes
    }
    fn is_empty(&self) -> bool {
        self.len() == 0
    }
    fn clear(&mut self) {
        self.items.clear();
        self.holes = 0;
        self.index.clear();
    }
    /// 元素是否在集合里。
    fn contains(&self, v: &Val) -> bool {
        self.position(v).is_some()
    }
    /// 元素在 `items` 里的下标（不在则 `None`）。索引里的下标**一定指向实体**
    /// （删除时同步摘掉索引项），所以槽位是 `Some`。
    fn position(&self, v: &Val) -> Option<usize> {
        match set_key(v) {
            Some(k) => self.index.get(&k).copied(),
            // 只有 NaN 走到这（见 `set_key`）：线性比，`NaN != NaN` → 永远找不到 ✓
            None => self.items.iter().position(|slot| slot.as_ref().is_some_and(|x| x == v)),
        }
    }
    /// 放入一个元素（已存在就忽略）。类型检查见 `set_push`。
    fn push(&mut self, v: Val) -> Result<(), JishiError> {
        set_push(self, v)
    }
    /// 删掉一个元素，返回是否真删掉了。
    fn remove(&mut self, v: &Val) -> bool {
        let pos = match self.position(v) {
            Some(p) => p,
            None => return false,
        };
        // 打墓碑：**不移动**后面的元素（保序 + O(1)）
        self.items[pos] = None;
        self.holes += 1;
        if let Some(k) = set_key(v) {
            self.index.remove(&k);
        }
        // 空洞过半才压（于是 n 次删除里大约压一次，摊还 O(1) 每次）
        if self.holes * 2 > self.items.len() {
            self.compact();
        }
        true
    }
    /// 压掉空洞：重建 `items` 与 `index`（下标全变，必须一起重建）。
    fn compact(&mut self) {
        let mut items: Vec<Option<Val>> = Vec::with_capacity(self.len());
        let mut index: fasthash::快表<DictKey, usize> = fasthash::快表::with_capacity_and_hasher(
            self.index.len(), Default::default());
        for slot in self.items.drain(..) {
            if let Some(v) = slot {
                if let Some(k) = set_key(&v) {
                    index.insert(k, items.len());
                }
                items.push(Some(v));
            }
        }
        self.items = items;
        self.holes = 0;
        self.index = index;
    }
    pub(crate) fn to_items(&self) -> Vec<Val> {
        self.iter().cloned().collect()
    }
}

pub(crate) type JSet = Rc<RefCell<Set>>;

/// 给「一堆值」建临时索引，用于集合运算（并 / 交 / 差 / 对称差）的成员判断。
///
/// 为什么不直接用 `Set`：这些运算的另一个操作数是 `as_iterable` 来的任意
/// `Vec<Val>`，**可能含容器 / 精确小数**（那些不能进集合，但**可以**参与比较——
/// 老实现就是拿 `any(|y| y == x)` 逐个比的）。直接建 `Set` 会平白多报一个
/// 「不能放进集合」的错，是**语义变更**。
///
/// 所以这里只把**可哈希**的放进 `index`，其余留在 `rest` 线性比 ——
/// 两者合起来与逐个 `==` 等价（`set_key` 与 `Val::eq` 一致），
/// 而正常输入（元素都是数字 / 文本）走全索引，O(n+m)。
struct Lookup<'a> {
    index: fasthash::快表<DictKey, usize>,
    rest: Vec<&'a Val>,
}

impl<'a> Lookup<'a> {
    fn build(vals: &'a [Val]) -> Lookup<'a> {
        let mut index = fasthash::快表::default();
        let mut rest = Vec::new();
        for (i, v) in vals.iter().enumerate() {
            match set_key(v) {
                // 重复元素保留第一个（判断「在不在」无影响，但要确定）
                Some(k) => { index.entry(k).or_insert(i); }
                None => rest.push(v),
            }
        }
        Lookup { index, rest }
    }
    fn contains(&self, v: &Val) -> bool {
        match set_key(v) {
            Some(k) => self.index.contains_key(&k),
            None => self.rest.iter().any(|y| *y == v),
        }
    }
}
/// 基石实例（共享可变）。必须是共享的：`自身.字段 = 值` 走 SET_ATTR，
/// 拿到的是 `Val` 的一份拷贝——不共享的话就等于改副本，**不报错、静默失效**。
type JInst = Rc<RefCell<Instance>>;
/// 闭包单元（共享可变，M54 修）。
///
/// ⚠️ **必须共享**，与 `JList` / `JInst` 同一个道理，但踩的坑更深：
/// Python / Node 侧 cell 是**对象**，`LOAD_CELL` 压的是它本身、
/// `STORE_DEREF` 改的是**它里面的值**；Rust 侧原先是 `Vec<Cell>`（值语义），
/// 于是 `LOAD_CELL` 克隆一份、`MAKE_FUNCTION` 把闭包单元的**值**拷进 `Func`、
/// `STORE_DEREF` 又**整体替换**帧里的那个 —— 闭包拿着的是**独立快照**。
///
/// 后果：**「先创建闭包、后给它赋值」永远失效**。最典型的写法就是
/// **嵌套的递归函数**（编译器先 `LOAD_CELL` 捕获自己的单元、再
/// `STORE_DEREF` 填入函数体），于是内层函数看不见自己 →
/// `「空」不能调用`。顶层递归没事（走 `LOAD_GLOBAL`），所以极难发现。
/// 详见 `docs/设计决策.md` D46。
pub(crate) type JCell = Rc<RefCell<Cell>>;

/// 内建的「名字 + 函数指针」打包（M165b）。
///
/// 见 `Val::Builtin` 的注释：`&'static str` 是胖指针，两个字段并排会把 `Val`
/// 顶在 32 字节；打包后 `Val` 是 24（`Int(i128)` 与 `Rc<str>` 都正好 16）。
#[derive(Clone)]
pub(crate) struct BuiltinDef {
    pub name: &'static str,
    pub f: fn(&[Val], &mut dyn BuiltinHost) -> Result<Val, JishiError>,
}

/// 标准库返回的「**宿主对象**」：自带一张方法表（M165d）。
///
/// ## 为什么需要它
///
/// `时间.计时()` 这类 API 返回的不是「一个值」而是一个**对象**：它要能被
/// `.耗时()` / `.停()` 调用，还要能当上下文管理器（`用 … 为 t：` 会去查
/// `进入` / `退出`）。
///
/// 而三个宿主的属性查找与上下文查找原来**只认「Jishi 实例」与内建容器**
/// —— 标准库直接返回的宿主对象走不通，于是 `时间.计时` 在 Node / C VM / Rust
/// 上**一直缺失**（CHANGELOG M51 就登记了，至今没修）。语言卡却照着 Python 侧
/// 列着它 ⇒ **文档说谎**。
///
/// ## 为什么做成通用的，而不是给计时器单开一个变体
///
/// 给 `Val` 加变体的代价见 M113 的教训：`cargo check` 只报得出 `display`
/// 一处，其余几十处 `_ =>` 兜底臂**一声不响**。而「标准库要返回一个带方法的
/// 东西」这件事将来还会反复出现（`数据库.连接()`、`进程.启动()`…）。
/// 所以这里一次把「方法表」做成**数据**，以后新增对象**不改 `Val` 的变体表**。
///
/// ## 状态为什么是 `dyn Any`
///
/// 每种对象的内部状态长得完全不一样（计时器是一个起点时刻 + 一个终点时刻）。
/// 用 `Rc<RefCell<dyn Any>>` 让对象自己解释，`downcast_ref::<T>()` 取回 ——
/// 免得把几十种状态塞进同一个 enum。
///
/// ⚠️ 因为 `Any` 要求 `'static`，宿主对象的状态里**不能放带引用的东西**
/// （放 `Rc` / `String` / 数值都没问题）。
pub(crate) struct NativeObj {
    /// `类型()` 给它；报错文案也用它（`「计时器」没有方法「停」`）
    pub type_name: &'static str,
    /// 方法表：名字 → 实现。**编译期常量**，运行期不分配。
    pub methods: &'static [(&'static str, NativeFn)],
    /// 对象自己的状态，由各类型解释（`state.borrow().downcast_ref::<T>()`）。
    pub state: Rc<RefCell<dyn Any>>,
}

/// 宿主对象方法的签名。
///
/// 第一个参数是 **`&Rc<NativeObj>` 而不是 `&NativeObj`** —— 因为上下文协议的
/// `进入()` 要返回**对象自身**（Python 的 `__enter__` 语义），没有 `Rc` 就
/// 克隆不出来。
///
/// 带 `&mut dyn BuiltinHost` 是为了**将来**——像 `数据库.连接.逐行(回调)` 这种
/// 「对象方法里要回调用户函数」的 API。计时器用不上，但接口一次给对，
/// 免得以后再改一遍签名、再把所有方法实现跟着改一遍。
pub(crate) type NativeFn = fn(&Rc<NativeObj>, &[Val], &mut dyn BuiltinHost)
    -> Result<Val, JishiError>;

/// 造一个宿主对象。
pub(crate) fn native_obj(
    type_name: &'static str,
    methods: &'static [(&'static str, NativeFn)],
    state: Rc<RefCell<dyn Any>>,
) -> Val {
    Val::Native(Rc::new(NativeObj { type_name, methods, state }))
}

/// 造一个内建值。所有内建表都用它 —— 免得 33 处各自写
/// `Val::Builtin(Rc::new(BuiltinDef { … }))` 时括号配错。
pub(crate) fn builtin(name: &'static str,
                      f: fn(&[Val], &mut dyn BuiltinHost) -> Result<Val, JishiError>) -> Val {
    Val::Builtin(Rc::new(BuiltinDef { name, f }))
}

/// M359：环境开关的真值写法统一（原来各层各写一遍 `1/真/true`，容易漂）。
pub(crate) fn 环境开关为真(名: &str) -> bool {
    matches!(std::env::var(名).as_deref(), Ok("1" | "真" | "true" | "yes" | "on"))
}

/// M359：`JISHI_JIT=0` 或 `JISHI_NO_TIER1=1` ⇒ **全部运行时 JIT 层关闭**
/// （旧 loop/函数 JIT + Tier 1 + Tier 2）；显式 `--aot` 产物不受影响
/// （AOT 只认 `JISHI_NO_AOT` / `JISHI_NO_TIER1`）。
/// `JISHI_NO_OLD_JIT=1` 是并轨对比用的窄开关：只关旧 loop/函数 JIT，留新引擎同场量。
pub(crate) fn 运行时JIT被环境关() -> bool {
    matches!(std::env::var("JISHI_JIT").as_deref(), Ok("0")) || 环境开关为真("JISHI_NO_TIER1")
}

#[derive(Clone)]
pub(crate) enum Val {
    None_,
    Bool(bool),
    // 语义是 i128（M32）：i64 装不下 `2 ** 62`、`2 ** 64` 这些常见写法，
    // 而且溢出会**静默回绕**（`9223372036854775807 + 1` 变成负数）——那是最
    // 危险的一类错。i128 覆盖到约 1.7e38，超出时明确报错而不是给错值。
    //
    // 🔴 M214：**存的不是裸 `i128`，而是 `JInt`**（同一份 16 字节，但对齐 8）。
    //    裸 `i128` 的对齐是 16 ⇒ 整个 `Val` 被顶到 32 字节；`JInt` 对齐 8
    //    ⇒ `Val` 24（25% 的复制量就这么省下来的，见 `jint.rs` 的说明）。
    //    语义**一点没变**（还是 i128 范围、还是超界报错），只是壳子。
    Int(jint::JInt),
    Float(f64),
    /// 🔴 M165b：**`Rc<str>` 而不是 `String`**。
    ///
    /// 原来 `String` 是 24 字节，把 `Val` 顶到 32；更糟的是 `Val::clone()`
    /// 对它**深拷贝整串** —— `LOAD_FAST` 每读一次字符串变量就 malloc + memcpy
    /// 一遍。实测读一个 5 字的串要 **387 ns**、1000 字要 **655 ns**，
    /// 而读一个整数只要 124 ns（CPython 这里几乎为 0，它只是引用计数 +1）。
    ///
    /// M165b 换成 `Rc<str>`：克隆变 O(1)，`Val` 从 32 字节降到 24。
    /// M214b 再换成 `jstr::JStr`：它也有 `Deref<Target = str>`，但多了**两层**——
    /// ≤7 字节的串直接内联在 16 字节槽里（不分配、不动引用计数），长串是
    /// **一次分配**的 thin pointer 堆串（带 ascii / 字符数缓存）。
    ///
    /// 🔴 M214 试过 `Rc<Heap>{Box<str>}` 的两层形态，堆串变两次分配 ⇒
    /// 字符串热路径全掉 20~40%，整段回退。这里的堆串**必须**保持一次分配。
    Str(jstr::JStr),
    /// 字节（M113）：**不可变的字节串**。见 `docs/设计决策.md` D79。
    ///
    /// 显示成 `字节(0C FF 00)`，`类型()` 给「字节」。**故意没有字面量**——
    /// 那样要动四种序列化实现与常量池，还会碰 M36 的语法冻结；字节只由
    /// 标准库产生（`编码.文本字节` / `编码.十六进制解码` / `文件.读字节`…）。
    ///
    /// ⚠️ 加这个变体时 **`cargo check` 只报得出 1 处**（`display` 没有兜底臂）
    /// —— 其余语义助手全走 `_ =>`，编译器一声不响。那份语义表见 D79 §三。
    Bytes(Rc<Vec<u8>>),
    /// 图像（M298）：宽 / 高 / 通道（1 灰度 或 4 RGBA）/ 逐行紧排的像素，**不可变**。
    ///
    /// 与 `Val::Bytes` 同级的**值类型**：`==` 按内容比、可以当字典键 / 集合成员
    /// （`是` 仍按对象身份，与 Python 侧 `id()` 一致）。
    /// 显示成 `<图像 64x64 4通道>`、`类型()` 给「图像」。
    /// 实现与函数在 `stdlib/image.rs`（Python 侧 `stdlib/图像.py`）。
    Image(Rc<crate::stdlib::image::Img>),
    /// 精确小数（M29）。`Rc` 只是为了让 `Val::clone` 便宜；内容不可变。
    Dec(Rc<Dec>),
    /// 日期时间（M33）：`日期.解析` 的返回值。
    ///
    /// Python 侧返回的是 `datetime`，所以这里也得是个独立类型——
    /// 显示成 `2026-09-01 00:00:00`、`类型()` 给 `datetime`。
    /// 拿 `Val::Str` 糊弄会让 `类型()` 给出「文本」，三个宿主就对不上了。
    /// 日期只到秒，且**没有时区**（与 Python 的 naive datetime 一致）。
    Date(Rc<crate::stdlib::datetime::Dt>),
    /// 切片（M33）：`a[1:3]` 编译成 BUILD_SLICE + GET_ITEM。
    ///
    /// 三个分量都可能缺省（`a[:2]` 的起点、`a[::2]` 的终点…），所以是
    /// `Option`——缺省与「显式给 0」在负步长下含义完全不同。
    Slice(Rc<SliceVal>),
    /// 表格（M33）：`表格.读表格` 的返回值。
    ///
    /// Python 侧是个 `_Table` 实例，显示 `<表格 3 行 x 2 列>`。
    /// 用字典代替的话，显示与 `类型()` 就都对不上了。
    Table(Rc<crate::stdlib::tables::Table>),
    List(JList),
    Dict(JDict),
    Set(JSet),
    File(Rc<RefCell<FileHandle>>),
    /// 标准库返回的**宿主对象**（M165d）：自带方法表，能被 `.方法()` 调、
    /// 能当上下文管理器。见 `NativeObj` 的注释。
    Native(Rc<NativeObj>),
    // 2026-10-05（D77 §三）：**装箱** —— `Func` 的内联载荷 88 字节会把 `Val` 撑大。
    /// 🔴 M165c：**`Rc<Func>` 而不是 `Box<Func>`**。
    ///
    /// `Func` 是 88 字节，里面还有 `name: String` / `cells: Vec` / `defaults: Vec`
    /// 三个要分配的东西 —— `clone()` 一次就是**三次 malloc**（字符串 + 两个 Vec）。
    /// 而 VM 每调用一次函数就要 clone 一份传进 `push_func_frame`。
    /// 改成 `Rc` 之后 clone 只是引用计数 +1。实测一次空函数调用 **407 → 145 ns**。
    Func(Rc<Func>),
    /// **树遍历参考执行器自己的函数值**（R6 主体 · 函数与闭包）。
    ///
    /// ⚠️ 为什么不能复用 `Val::Func`：那里面装的是**字节码**的 `code_idx`
    /// （`Func { code_idx, ... }`），而树遍历手里是 **AST**、根本没有字节码
    /// —— 「不经过字节码」正是它存在的理由。所以它要自己一个变体。
    ///
    /// 显示 / 类型 / 同一性 / 可调用判定都要与 `Val::Func` **完全一致**，
    /// 否则同一段源码在两个执行器上会打出不同的字（有对拍盯着）。
    WalkFn(Rc<crate::walk::WalkFn>),
    // 2026-10-05（D77 §三）：**装箱** —— `Class` 内联载荷 120 字节，是 `Val`
    // 停在 128 字节的主因（见 `--dump-val-size` 与 `test_m82_val_size.py`）。
    Class(Box<Class>),
    Instance(JInst),
    /// **记录值（M320）**：固定字段、不可变、值语义（`==` 按类 + 字段值比）。
    Record(Rc<RecordVal>),
    /// **记录类型**（`记录 点：` 声明出来的对象）：可调用（造记录值）。
    RecordClass(Rc<RecordClass>),
    /// **带载荷枚举类型**（M368，`枚举 表达式：` 脱糖出的 `$造枚举` 返回值）。
    EnumClass(Rc<EnumClass>),
    /// **枚举变体构造器**（`表达式.数字`）：可调用，造变体值；也是 `是实例` 的判据。
    VariantCtor(Rc<VariantCtor>),
    /// **枚举变体值**（`表达式.数字(3)`）：不可变、值语义（`==` 按枚举+变体+字段值）。
    Variant(Rc<VariantVal>),
    // 2026-10-05（D77 §三）：两半都**装箱**（载荷 72 字节）。
    // 📌 保留「两个字段」的形状，pattern 不用改（只是各自多一层 `Box`）。
    // 🔴 **M333：Box → Rc** —— 原来是 `Box`，`Val::clone` 会**深拷贝整张模块表**。
    //    本地包的模块字典有几百个函数（导出全部顶层名字），于是**每次
    //    `模块.函数(...)` 都要拷一遍整张 HashMap**（实测 231 项 ≈ 12 µs/次，
    //    2.25 万行基准查询因此慢 1.5 倍；内置 `数据库` 只导出 21 项才没这么惨）。
    //    换成 `Rc` 后 clone 只加引用计数；`set_attr` 用 `Rc::make_mut` 保持
    //    「写时复制」的旧语义。
    Module(Rc<String>, Rc<HashMap<String, Val>>),
    /// ⚠️ 第二个字段是 **`&mut dyn BuiltinHost`** 而不是 `&mut VM` ——
    /// 这样**树遍历参考执行器**（`walk.rs`）能跑**同一张**内建表
    /// （R6 主体；见 `BuiltinHost` 的文档注释）。内建只通过这个接口碰宿主，
    /// 于是「内建语义」只有一份实现，不会在两个执行器之间漂。
    /// 🔴 M165b：**打包成一个 `Box`**。原来是 `(&'static str, fn)` ——
    /// `&'static str` 是**胖指针**（16 字节）+ 函数指针 8 = 24，把 `Val` 顶在 32。
    /// 打包后 8 字节，`Val` 降到 24。分配只发生在**建内建表时**（每个模块导入一次），
    /// 不在每次调用上。
    Builtin(Rc<BuiltinDef>),
    ExcType(Rc<str>),
    /// `html.原样` 的标记（M50）：这段内容是**已经生成好的 HTML**，
    /// 放进标签里时不再转义。
    ///
    /// ⚠️ 为什么不是「字符串子类」：Python 侧最初用 `str` 子类实现，但 M47 把
    /// 文本改成 C 侧原生字符串之后，**子类身份在 C VM 下会丢**（`c2py` 直接
    /// 读字节再 decode 成普通 `str`）——于是 C VM 会把本该原样输出的片段
    /// **再转义一遍**，而且不报错。三个执行器 + 两个宿主都统一用「独立类型」。
    HtmlRaw(String),
    /// 循环信号（`中断`/`继续`）在「穿过 finally」时的临时载体。
    ///
    /// 与 Python 侧把 `RunBreak`/`RunContinue` 当异常对象在块栈里传递同一手法：
    /// 循环信号要先经过 finally 代码，再到外层循环，中间得能放在值栈上。
    /// 1 = 中断，2 = 继续。
    LoopSignal(i64),
    /// 🔴 M215：**用户方法内联在 `Val` 里**（`Rc<Func>` + 实例 = 16 字节，装得下）。
    ///
    /// 原来它和 `Builtin` 挤在 `Box<BoundMethod>` 里 ⇒ 每次 `实例.方法()`
    /// 都要一次 `malloc` + 一次 `free`，而方法调用本来就只是「首参预先绑定的
    /// 函数」。拆出来之后这条路径**零分配**（`Rc` 计数 +1 而已）。
    UserMethod { func: Rc<Func>, instance: JInst },
    /// **内建方法**（列表 / 文本 / 字典 / 集合 / 文件 / 精确小数的方法）。
    ///
    /// 载荷大（名字 + 接收者 + 取属性时的位置），装箱 —— 它不在这条热路径上。
    BoundMethod(Rc<BoundMethod>),
    Cell(JCell),
    /// `超()` 的返回值（M56）。见 `SuperVal`。
    Super(Rc<SuperVal>),
    /// 被 `捕获` 住的异常（M56）。见 `ExcValue`。
    Exc(Rc<ExcValue>),
    /// **列表的活迭代器**（R6 收尾·D77）：容器 + 下标，**边遍历边看当前长度**。
    ///
    /// ⚠️ 为什么不是「快照 + 弹」（那是 R6.1 的写法）：快照与规范（Python 的
    /// 列表迭代器是**按下标活迭代**的）不一致 ——
    /// `遍历 x 在 列：列.追加(99)` 规范会多打印一个 99，快照不会；
    /// `列.移除(2)` 规范会跳过被顶上来那个，快照也不会。两者都是**静默给错答案**。
    ///
    /// 现在这个是「下标 + 每步查一次 `len()`」：既**活的**（与 Python 一致），
    /// 又**每步 O(1)**（不会退回 R6.0 那个 `remove(0)` 的 O(n²)）。
    ListIter(Rc<RefCell<ListIter>>),
    /// **集合 / 字典的带护栏迭代器**（R6 收尾·D77 §二）：快照 + 原容器 + 期望大小。
    ///
    /// 为什么要它：集合 / 字典在遍历中被**改了大小**时，规范（Python 的迭代器）
    /// 会**报错**；而快照会让这件事**静默过去**（悄悄用旧数据继续跑）。
    /// 所以每步核对一次原容器的 `len()`，不一致就报同一条基石错误。
    GuardedIter(Rc<RefCell<GuardedIter>>),
    /// **文本的惰性迭代器**（M214b）：只记「串 + 下一个字符的字节位置」。
    ///
    /// 以前是 `s.chars().map(单字符).collect::<Vec<_>>()` + **整段反转**
    /// —— 遍历 2 万字符要先分配 480 KB、再反转一遍、再从尾部一个个弹。
    /// 实测 **2.13 ms vs 同长度列表 0.18 ms**（慢 11 倍），而那 11 倍里
    /// 跟字符串本身有关的只有一个字符的构造（M214b 已内联），其余全是
    /// 「materialize + 反转」的搬运。
    ///
    /// 现在每次只取一个字符：`&s[byte..].chars().next()` 是 **O(1) 摊销**
    /// （顺序迭代不需要偏移表），不进堆、不反转、不整段快照。
    ///
    /// ⚠️ 文本**不可变**，所以没有集合/字典那种「遍历中改大小」的护栏需求
    /// —— 不像 `GuardedIter` 要每步核对 `len()`。
    StrIter(Rc<RefCell<StrIter>>),
}

/// 带大小护栏的迭代器状态：快照（保序）+ 已取下标 + 原容器 + 期望大小。
pub(crate) struct GuardedIter {
    pub items: Vec<Val>,
    pub idx: usize,
    pub src: Val,
    pub expect: usize,
}

/// 列表活迭代器的状态：**借的是原列表**（不是拷贝）+ 当前下标。
pub(crate) struct ListIter {
    pub list: JList,
    pub idx: usize,
}

/// 文本迭代器的状态：串 + **下一个字符的起始字节**。
///
/// 为什么记字节位置而不是字符下标：基石的 `文本[i]` 是**按码点**下标的
/// （`"中文"[1] == "文"`），从字符下标折成字节要数前缀（O(n)）；而顺序
/// 迭代本来就知道「上一个字符到哪儿结束」，记字节位置就是 **O(1) 摊销**。
pub(crate) struct StrIter {
    pub s: jstr::JStr,
    pub byte: usize,
}

/// 造一个列表值（把裸 Vec 包成共享容器）。
pub(crate) fn list_new(items: Vec<Val>) -> Val {
    #[cfg(feature = "vmprofile")]
    crate::vmprof::记分配(crate::vmprof::类_列表, 0);
    crate::profiler::记分配(crate::profiler::类_列表);
    Val::List(Rc::new(RefCell::new(items)))
}

/// 造一个字典值。
pub(crate) fn dict_new(pairs: Vec<(Val, Val)>) -> Val {
    // 🔴 M216：**按已知容量一次建好**，不再逐对 `dict_set`。
    // 逐对走 `dict_set` 的问题：① `Vec` 按 0→4→8 多次 realloc（一个 4 字段的
    // 行就是 3 次）；② 每对都要过一遍 `dict_set` 的分支与哈希。
    // `dict_new` 是 JSON 解析的主干 —— 一个 20k 行的库要建 20k 个这样的字典。
    let n = pairs.len();
    let mut d = Dict {
        items: Vec::with_capacity(n),
        dead: Vec::new(),
        holes: 0,
        // M322：整数键与其它键分两张表，容量都按 n 上限估；超出会自然扩容
        int_index: fasthash::快表::with_capacity_and_hasher(n, Default::default()),
        index: fasthash::快表::with_capacity_and_hasher(n, Default::default()),
    };
    for (k, v) in pairs {
        if let Some(nk) = dict_int_key(&k) {
            match d.int_index.entry(nk) {
                // 重复键：**保留首次出现的位置、用最后一次的值**（Python 口径）
                std::collections::hash_map::Entry::Occupied(e) => {
                    d.items[*e.get()].1 = v;
                }
                std::collections::hash_map::Entry::Vacant(e) => {
                    e.insert(d.items.len());
                    d.items.push((k, v));
                }
            }
        } else if let Some(kk) = dict_key(&k) {
            match d.index.entry(kk) {
                std::collections::hash_map::Entry::Occupied(e) => {
                    d.items[*e.get()].1 = v;
                }
                std::collections::hash_map::Entry::Vacant(e) => {
                    e.insert(d.items.len());
                    d.items.push((k, v));
                }
            }
        } else {
            // 不可哈希的键：线性找（这种字典很小，且极少）
            let 旧 = d.items.iter().enumerate().find(|(_, (ek, _))| *ek == k)
                .map(|(i, _)| i);
            match 旧 {
                Some(i) => d.items[i].1 = v,
                None => d.items.push((k, v)),
            }
        }
    }
    #[cfg(feature = "vmprofile")]
    crate::vmprof::记分配(crate::vmprof::类_字典, 0);
    crate::profiler::记分配(crate::profiler::类_字典);
    Val::Dict(Rc::new(RefCell::new(d)))
}

/// f64 能精确表示整数的上界（2^53）。超出这个范围的 `Int`/`Float` 键
/// 在 `==` 上会因「转 f64 舍入」而不再传递，哈希表无法一致地处理它们 ——
/// 于是回退到线性扫描（正确但慢，且这种键极罕见）。
const INT_KEY_LIMIT: i128 = 1 << 53;

/// **M322**：字典的**整数键**（单独走 `Dict::int_index`，表项 24 字节）。
///
/// 判定与 `dict_key` 里的 `Val::Bool` / `Val::Int` / `Val::Float` 三支**逐条一致**
/// （`真 == 1`、`1.0 == 1` 都归到同一个整数键；超过 2^53 的整数与小数走线性扫描）。
/// 返回 `None` 时再看 `dict_key`（文本 / 字节 / 图像 / 记录 / 空）。
#[inline]
fn dict_int_key(v: &Val) -> Option<jint::JInt> {
    match v {
        Val::Bool(b) => Some(jint::JInt::new(if *b { 1 } else { 0 })),
        Val::Int(i) => {
            let n = i.get();
            if n.abs() < INT_KEY_LIMIT {
                Some(jint::JInt::new(n))
            } else {
                None
            }
        }
        Val::Float(f) => {
            let f = if *f == 0.0 { 0.0 } else { *f };
            if f.is_finite() && f.fract() == 0.0 && f.abs() < INT_KEY_LIMIT as f64 {
                Some(jint::JInt::new(f as i128))
            } else {
                None
            }
        }
        _ => None,
    }
}

/// 把字典键规范化成可哈希的 `DictKey`（非整数键；整数键走 `dict_int_key`）。
///
/// 返回 `None` 表示「不可哈希」（精确小数 / 容器 / 实例 / 超大数值 / NaN 等），
/// 这些键回退到**线性扫描**。覆盖的整数 / 浮点整数 / 文本 / 布尔 / 空
/// 才是真实程序里字典键的主体。
fn dict_key(v: &Val) -> Option<DictKey> {
    match v {
        Val::None_ => Some(DictKey::None_),
        // 布尔按数字归键：`真 == 1`、`假 == 0` 为真（见 `Val::eq`），
        // 哈希必须跟着一致，否则 `d[真]` 与 `d[1]` 会裂成两个键。
        // Node 侧的 `setKey` 一直这么做（注释里写着「Python 里 True == 1」）。
        Val::Bool(b) => Some(DictKey::Int(jint::JInt::new(if *b { 1 } else { 0 }))),
        Val::Int(i) => {
            let n = i.get();
            if n.abs() < INT_KEY_LIMIT {
                Some(DictKey::Int(jint::JInt::new(n)))
            } else {
                None
            }
        }
        Val::Float(f) => {
            // `-0.0 == 0.0` 为真，所以先归一到正零
            let f = if *f == 0.0 { 0.0 } else { *f };
            if f.is_finite() && f.fract() == 0.0 && f.abs() < INT_KEY_LIMIT as f64 {
                Some(DictKey::Int(jint::JInt::new(f as i128)))
            } else {
                None
            }
        }
        Val::Str(s) => Some(DictKey::Str(s.clone())),
        // 字节（M113）：不可变 ⇒ 可以当字典键（D79 §三）
        Val::Bytes(b) => Some(DictKey::Bytes(Rc::clone(b))),
        // 图像（M298）：不可变值类型，按内容当键
        Val::Image(im) => Some(DictKey::Image(Rc::clone(im))),
        // 记录（M320）：不可变值语义，按内容当键
        Val::Record(r) => Some(DictKey::Record(RecordKey(Rc::clone(r)))),
        // 枚举变体（M368）
        Val::Variant(v) => Some(DictKey::Variant(VariantKey(Rc::clone(v)))),
        _ => None,
    }
}

/// 集合元素的「可哈希规范化」。
///
/// 与 `dict_key` 只差一处：**非整数浮点也进索引**（`DictKey::Float`）。
/// 字典不能这么做 —— 精确小数可以做字典键，而 `1.5 == 精确("1.5")` 为真，
/// 浮点走索引、精确小数回退线性的话，「同一个键」会裂成两个。集合在 `push`
/// 里就拒收精确小数 / 容器，所以那条顾虑不存在，可以**全量走索引**。
///
/// 返回 `None` 的唯一情形是 `NaN` —— `NaN != NaN`，两个 NaN 是**不同的元素**，
/// 给它任何哈希键都会把「不相等的值」当成同一个（线性比较不会有这个问题）。
fn set_key(v: &Val) -> Option<DictKey> {
    match v {
        Val::None_ => Some(DictKey::None_),
        Val::Bool(b) => Some(DictKey::Int(jint::JInt::new(if *b { 1 } else { 0 }))),  // 见 `dict_key`
        Val::Int(i) => Some(DictKey::Int(jint::JInt::new(i.get()))),
        Val::Float(f) => {
            if f.is_nan() {
                return None;
            }
            // `-0.0 == 0.0` 为真 → 先归一到正零（否则两个「相等」的值落不同桶）
            let f = if *f == 0.0 { 0.0 } else { *f };
            if f.fract() == 0.0 && f.abs() < INT_KEY_LIMIT as f64 {
                Some(DictKey::Int(jint::JInt::new(f as i128)))     // `1.0` 与 `1` 同键
            } else {
                Some(DictKey::Float(f.to_bits()))  // `1.5` / `±inf`
            }
        }
        Val::Str(s) => Some(DictKey::Str(s.clone())),
        // 字节（M113）：与 `dict_key` 同一条
        Val::Bytes(b) => Some(DictKey::Bytes(Rc::clone(b))),
        // 图像（M298）
        Val::Image(im) => Some(DictKey::Image(Rc::clone(im))),
        // 记录（M320）
        Val::Record(r) => Some(DictKey::Record(RecordKey(Rc::clone(r)))),
        // 枚举变体（M368）
        Val::Variant(v) => Some(DictKey::Variant(VariantKey(Rc::clone(v)))),
        _ => None,
    }
}

/// 字典赋值：键已存在就**就地替换**（位置不变），否则追加。
/// 与 Python 的 dict 语义一致：插入顺序保持，重复赋值不改变位置。
pub(crate) fn dict_set(d: &mut Dict, k: Val, v: Val) {
    if let Some(nk) = dict_int_key(&k) {
        // M322：整数键走单独一张表（表项 24 字节）
        match d.int_index.entry(nk) {
            std::collections::hash_map::Entry::Occupied(e) => {
                d.items[*e.get()].1 = v;
            }
            std::collections::hash_map::Entry::Vacant(e) => {
                let pos = d.items.len();
                d.items.push((k, v));
                if !d.dead.is_empty() {
                    d.dead.push(false);
                }
                e.insert(pos);
            }
        }
    } else if let Some(key) = dict_key(&k) {
        // 🔴 M165：走 `entry` 而不是 `get` + `insert` —— 后者**每次写要算两遍哈希**
        // （一次查「有没有」、一次插）。字典写入是热路径（基准「字典写入密集」），
        // 省下的那一遍是纯赚：命中时一遍都不用插，追加时也不用再查一遍。
        match d.index.entry(key) {
            std::collections::hash_map::Entry::Occupied(e) => {
                d.items[*e.get()].1 = v;
            }
            std::collections::hash_map::Entry::Vacant(e) => {
                // ⚠️ 不能调 `d.push_live()` —— `e` 还借着 `d.index`，
                //    而同字段分离借用只对**直接字段访问**成立。
                let pos = d.items.len();
                d.items.push((k, v));
                if !d.dead.is_empty() {
                    d.dead.push(false);
                }
                e.insert(pos);
            }
        }
    } else {
        // 不可哈希的键（列表 / 字典 / NaN…）：线性找，**跳过墓碑**
        let found = d.items.iter().enumerate()
            .find(|(i, (ek, _))| !d.is_dead(*i) && ek == &k)
            .map(|(i, _)| i);
        if let Some(i) = found {
            d.items[i].1 = v;
        } else {
            d.push_live(k, v);
        }
    }
}

/// M357：整数键专用（键已由调用方校验 `|k| < 2^53`）：一次 entry 查表完成
/// 「读旧值 + 写入」，返回旧值（没有则 None）。JIT 字典写助手用它做撤销日志，
/// 避免 `dict_get` + `dict_set` 两次查表。
pub(crate) fn dict_set_int(d: &mut Dict, k: i128, v: Val) -> Option<Val> {
    let nk = crate::jint::JInt::new(k);
    match d.int_index.entry(nk) {
        std::collections::hash_map::Entry::Occupied(e) => {
            let pos = *e.get();
            Some(std::mem::replace(&mut d.items[pos].1, v))
        }
        std::collections::hash_map::Entry::Vacant(e) => {
            let pos = d.items.len();
            d.items.push((Val::Int(nk), v));
            if !d.dead.is_empty() {
                d.dead.push(false);
            }
            e.insert(pos);
            None
        }
    }
}

/// 字典取值：可哈希键走 O(1)，其余线性扫描。没找到返回 None。
pub(crate) fn dict_get(d: &Dict, k: &Val) -> Option<Val> {
    if let Some(nk) = dict_int_key(k) {
        return d.int_index.get(&nk).map(|&pos| d.items[pos].1.clone());
    }
    if let Some(key) = dict_key(k) {
        return d.index.get(&key).map(|&pos| d.items[pos].1.clone());
    }
    d.items.iter().enumerate()
        .find(|(i, (ek, _))| !d.is_dead(*i) && ek == k)
        .map(|(_, (_, v))| v.clone())
}

/// 压掉墓碑：重建 `items` 与 `index`（下标全变，必须一起重建）。
///
/// 与 `Set::compact` 同一套路。摊还：空洞过半才压一次 ⇒ n 次删除大约压一次。
fn dict_compact(d: &mut Dict) {
    let mut items: Vec<(Val, Val)> = Vec::with_capacity(d.len());
    let mut int_index: fasthash::快表<jint::JInt, usize> = fasthash::快表::with_capacity_and_hasher(
        d.int_index.len(), Default::default());
    let mut index: fasthash::快表<DictKey, usize> = fasthash::快表::with_capacity_and_hasher(
        d.index.len(), Default::default());
    for (i, kv) in std::mem::take(&mut d.items).into_iter().enumerate() {
        if !matches!(d.dead.get(i), Some(true)) {
            if let Some(nk) = dict_int_key(&kv.0) {
                int_index.insert(nk, items.len());
            } else if let Some(k) = dict_key(&kv.0) {
                index.insert(k, items.len());
            }
            items.push(kv);
        }
    }
    d.items = items;
    // 压完一个墓碑都没有 ⇒ `dead` 回到「未分配」，下次删除时才重新长出来
    d.dead.clear();
    d.holes = 0;
    d.int_index = int_index;
    d.index = index;
}

/// 字典的键值对（**按插入顺序**）—— M115 `HTTP服务端` 拼响应头要用。
///
/// ⚠️ `Dict.items` 是私有的，别的模块看不到；与其把字段开成 `pub(crate)`，
/// 不如给一个**只读拷贝**的口子 —— 免得外面绕过 `dict_set` 直接改内部结构。
pub(crate) fn dict_items(d: &Dict) -> Vec<(Val, Val)> {
    d.to_items()
}

fn dict_contains(d: &Dict, k: &Val) -> bool {
    if let Some(nk) = dict_int_key(k) {
        return d.int_index.contains_key(&nk);
    }
    if let Some(key) = dict_key(k) {
        return d.index.contains_key(&key);
    }
    d.items.iter().enumerate().any(|(i, (ek, _))| !d.is_dead(i) && ek == k)
}

/// 删一个键，返回被删的值；没有返回 None。
pub(crate) fn dict_remove(d: &mut Dict, k: &Val) -> Option<Val> {
    let pos = if let Some(nk) = dict_int_key(k) {
        let pos = *d.int_index.get(&nk)?;
        d.int_index.remove(&nk);
        pos
    } else if let Some(kk) = dict_key(k) {
        let pos = *d.index.get(&kk)?;
        d.index.remove(&kk);
        pos
    } else {
        d.items.iter().enumerate()
            .find(|(i, (ek, _))| !d.is_dead(*i) && ek == k)
            .map(|(i, _)| i)?
    };
    // 🔴 M216：**打墓碑，不搬移**。原来这里是
    //   `items.remove(pos)`（O(n) 搬移）+ 再遍历整个 `index` 修正下标（又一遍 O(n)），
    //   于是「删 n 个」= O(n²)：8000 个键删一半实测 **91 ms**。
    // 现在 O(1)（摘索引 + 置墓碑），空洞过半时压缩一次，摊还 O(1)。
    // ⚠️ 键和值都换成 `None_` —— 否则大字符串还被这个墓碑位置holding着，
    //    内存等于没释放（压缩之前一直占着）。
    if d.dead.is_empty() {
        // 第一次删除才把墓碑表长出来（空表 = 「全活」，见 `is_dead`）
        d.dead.resize(d.items.len(), false);
    }
    d.dead[pos] = true;
    d.holes += 1;
    let removed = std::mem::replace(&mut d.items[pos].1, Val::None_);
    let _旧键 = std::mem::replace(&mut d.items[pos].0, Val::None_);
    drop(_旧键);
    if d.holes * 2 > d.items.len() {
        dict_compact(d);
    }
    Some(removed)
}

/// 切片对象（M33）。
#[derive(Clone, Debug)]
pub(crate) struct SliceVal {
    pub(crate) start: Option<i128>,
    pub(crate) stop: Option<i128>,
    pub(crate) step: Option<i128>,
}

/// 把切片换算成实际下标 `(start, stop, step)`——对齐 CPython 的
/// `PySlice_AdjustIndices`：负值先加长度，再按方向裁到边界。
pub(crate) fn slice_indices(sl: &SliceVal, len: usize) -> Result<(i128, i128, i128), JishiError> {
    let step = sl.step.unwrap_or(1);
    if step == 0 {
        return Err(err("值错误", "切片的步长不能为 0"));
    }
    let len = len as i128;
    // 正步长时下界是 0、上界是 len；负步长时反着来（最容易写错的一处）
    let lower: i128 = if step > 0 { 0 } else { -1 };
    let upper: i128 = if step > 0 { len } else { len - 1 };
    let norm = |v: Option<i128>, dflt: i128| -> i128 {
        match v {
            None => dflt,
            Some(mut x) => {
                if x < 0 {
                    x += len;
                    if x < lower { x = lower; }
                } else if x > upper {
                    x = upper;
                }
                x
            }
        }
    };
    let start = norm(sl.start, if step > 0 { lower } else { upper });
    let stop = norm(sl.stop, if step > 0 { upper } else { lower });
    Ok((start, stop, step))
}

/// 切片覆盖到的下标序列。
fn slice_positions(start: i128, stop: i128, step: i128) -> Vec<i128> {
    let mut out = Vec::new();
    let mut i = start;
    if step > 0 {
        while i < stop {
            out.push(i);
            i += step;
        }
    } else {
        while i > stop {
            out.push(i);
            i += step;
        }
    }
    out
}

fn slice_repr(sl: &SliceVal) -> String {
    let f = |v: Option<i128>| match v {
        Some(x) => x.to_string(),
        None => "空".to_string(),
    };
    format!("切片({}, {}, {})", f(sl.start), f(sl.stop), f(sl.step))
}

/// 造一个集合值（按插入顺序去重，元素重复就丢掉后来的）。
pub(crate) fn set_new(items: Vec<Val>) -> Result<Val, JishiError> {
    let mut out = Set::new();
    for it in items {
        set_push(&mut out, it)?;
    }
    #[cfg(feature = "vmprofile")]
    crate::vmprof::记分配(crate::vmprof::类_集合, 0);
    crate::profiler::记分配(crate::profiler::类_集合);
    Ok(Val::Set(Rc::new(RefCell::new(out))))
}

/// 往集合里放一个元素（已存在就忽略）。
///
/// 哪些东西能进集合，对齐 Python 侧 `JishiSet._add`：内建 `set` 靠哈希，
/// 所以**列表/字典/集合放不进去**；精确小数也放不进去（Python 侧
/// `__hash__ = None`）。函数/类在 Rust 里是值类型、没有稳定身份，
/// 同样明确拒绝——静默塞进去会让 `2 在 集合` 出现「有时查得到有时查不到」。
pub(crate) fn set_push(s: &mut Set, v: Val) -> Result<(), JishiError> {
    match &v {
        Val::List(_) | Val::Dict(_) | Val::Set(_) | Val::Dec(_) => {
            // ⚠️ 文案与 Python 侧 `JishiSet._add` **逐字相同**：message 短、
            // 该怎么写放在 **hint** 里（渲染成单独一行「提示：…」）。
            // 以前这里把 hint 揉进 message、且少了后半句「列表和字典放不进去」
            // —— 同一件事三个执行器三个说法（Node 又是第三个变体）。R6 主体撞出。
            return Err(err_with_hint(
                "类型错误",
                format!("「{}」不能放进集合", display(&v)),
                "集合的元素要是不可变的（数字、文本…）；列表和字典放不进去".to_string()))
        }
        Val::Func(_) | Val::WalkFn(_) | Val::Class(_) | Val::RecordClass(_)
        | Val::Builtin(_)
        | Val::BoundMethod(_) | Val::UserMethod { .. } | Val::Cell(_) => {
            return Err(err("类型错误",
                format!("「{}」不能放进集合（Rust 宿主没有可用的身份）", display(&v))))
        }
        _ => {}
    }
    let key = set_key(&v);
    let dup = match &key {
        Some(k) => s.index.contains_key(k),
        None => s.items.iter().any(|slot| slot.as_ref().is_some_and(|x| *x == v)),
    };
    if !dup {
        s.items.push(Some(v));
        if let Some(k) = key {
            let pos = s.items.len() - 1;
            s.index.insert(k, pos);
        }
    }
    Ok(())
}

/// 列表内容的只读借用（不是列表则给中文错误）。
fn list_ro(v: &Val) -> Result<Ref<'_, Vec<Val>>, JishiError> {
    match v {
        Val::List(l) => Ok(l.borrow()),
        _ => Err(err("类型错误", "需要列表")),
    }
}

#[derive(Clone)]
struct Cell {
    value: Val,
    set: bool,
}

/// 造一个空单元（`set=false` = 还没赋过值，`LOAD_DEREF` 要报「找不到名字」）。
fn new_cell() -> JCell {
    #[cfg(feature = "vmprofile")]
    crate::vmprof::记分配(crate::vmprof::类_单元, 0);
    crate::profiler::记分配(crate::profiler::类_单元);
    Rc::new(RefCell::new(Cell { value: Val::None_, set: false }))
}

/// `n` 个各自独立的空单元（**不是** `vec![new_cell(); n]` —— 那会共享一个）。
fn new_cells(n: usize) -> Vec<JCell> {
    (0..n).map(|_| new_cell()).collect()
}

/// 类与函数的身份序号（M32）。
///
/// 它们在 Rust 里是值类型、`Clone` 是深拷贝，**没有指针身份**；但
/// `A 是 A` 该为真、`A 是 B` 该为假。所以创建时分配一个递增序号，Clone 时
/// 跟着复制——内容相同且**源自同一次创建**的两个值就有了同一个身份，
/// 正好等价于 Python 的对象身份（`id()`）。
static NEXT_OBJ_ID: AtomicUsize = AtomicUsize::new(1);

pub(crate) fn next_obj_id() -> usize {
    NEXT_OBJ_ID.fetch_add(1, AtomicOrdering::Relaxed)
}

#[derive(Clone)]
struct Func {
    name: String,
    code_idx: usize,
    /// 闭包捕获的**自由变量单元**（共享，见 `JCell`）。`Rc` 克隆 = 共享同一个。
    ///
    /// ⚠️ **M333**：从 `Vec<JCell>` 改成 `Rc<Vec<JCell>>` —— 本地包/标准库脚本模块
    /// 展开成外壳函数后，包内函数都是它的**内层函数**，每个函数捕获几十个兄弟函数名。
    /// 原来每次调用都要把这份 `Vec` 逐项 clone 进新帧（实测 **35 ns/项**，捕获 20 项
    /// 就是每次调用多 700 ns）；改成共享后一次 `Rc::clone`，包内函数调用不再随
    /// 捕获项数变慢（2.25 万行基准：本地包从慢 1.5～1.7 倍回到 ~1.0x）。
    /// 语义不变：帧里拿到的仍是同一批 `Rc<RefCell<Cell>>`，写单元改的是单元内容。
    cells: Rc<Vec<JCell>>,
    defaults: Option<Vec<Val>>,
    /// 身份序号（M32）：见 `NEXT_OBJ_ID`
    id: usize,
    /// M356：Tier 2 数值可试标记（0 未知 / 1 不可 / 2 可；避免每次调用重复扫字节码）
    t2可试: std::cell::Cell<u8>,
}

/// 类。
///
/// ⚠️ `pub(crate)`：**树遍历参考执行器（`walk.rs`）也造这个结构**
/// （方法表里放 `Val::WalkFn`）—— 这样 `是实例` / `超()` / `get_attr` /
/// `set_attr` / `display` / `type_label` 全都直接可用，不必各写一份。
#[derive(Clone)]
pub(crate) struct Class {
    pub(crate) name: String,
    /// 🔴 M215：**快表而不是默认 `HashMap`**。方法调用密集的基准里每次
    /// `实例.方法()` 要在这上面查一次，默认的 SipHash 对 3 字节的中文名字
    /// 也要走完整套算法；`fasthash` 是 M212 给字典换的那套（FxHash 风格）。
    pub(crate) methods: fasthash::快表<String, Val>,
    /// 类变量（M34 补上 M23.3）。
    ///
    /// 必须是 `Rc<RefCell<…>>`：`Instance` 里存的是 `Class` 的**值拷贝**，
    /// 用普通 `HashMap` 的话 `类名.计数 = 5` 只改到类自己那一份，已经造出来的
    /// 实例看不到（Python 侧实例持的是类引用，看得见）。共享一份才一致
    /// ——与 M28/M29 给容器、实例换 `Rc<RefCell>` 是同一个理由。
    pub(crate) class_vars: Rc<RefCell<fasthash::快表<String, Val>>>,
    /// **祖先类的身份序号**（最近的在最前），M55 补。
    ///
    /// 为什么需要：Rust 侧建类时是「**把基类的方法表展开合并**」（见
    /// `BUILD_CLASS`），基类指针**用完就丢** —— 于是 `是实例(对象, 基类)`
    /// 没法沿继承链判断。这里把链上的序号记下来（建类时算一次，之后是纯读），
    /// 就能用 `id` 做身份比较 —— 与 Python 侧 `_instance_of` 同语义。
    pub(crate) base_ids: Vec<usize>,
    /// 基类**本身**（M56 补 `超()`）。
    ///
    /// 为什么 M56 才加：`超()` 在 M55 之前**两个宿主根本没实现**（一写就报
    /// 「找不到名字「超」」），所以「基类指针丢了」一直没人发现 —— M55 建
    /// 内建漂移检测时还把它当成「编译器形式、宿主不需要有它」而**排除在比对
    /// 之外**（见 `tests/test_m51_consistency.py` 的旧 `BUILTIN_EXEMPT`）。
    /// 其实编译器把 `超().方法(x)` 脱糖成 `超(自身, "定义类名")`，字节码里
    /// 就是 `LOAD_GLOBAL 超` + `CALL` —— 它是个**货真价实的运行期内建**。
    ///
    /// `超()` 的语义是「从**定义类的基类**起查方法」，所以必须有这条链。
    /// 用 `Rc` 共享：子类与 `超` 视图拿的是同一个基类对象，不深拷贝。
    pub(crate) base: Option<Rc<Class>>,
    /// 身份序号（M32）：见 `NEXT_OBJ_ID`
    pub(crate) id: usize,
    /// **简单构造器的字段顺序**（M259）。
    ///
    /// `Some(vec)` 表示这个类的 `初始化` 是「只有 `自身.<字段> = <形参>`」那种
    /// 最简形态，`vec` 就是字段名**按形参顺序**。`None` 表示走正常建帧。
    ///
    /// 📌 为什么要这个：埋点测出对象创建 65% 的时间在「建帧跑 `初始化`」上，
    /// 而那种构造器的函数体只是几次赋值 —— 不该要一个真帧。
    pub(crate) simple_init: Option<Vec<Rc<str>>>,
}

/// `超()` 的返回值（M56）：从**定义类的基类**起查方法，方法绑定原实例。
///
/// ⚠️ 与 Python 侧 `JishiSuper` 同语义：在 `狗` 的方法里写 `超()`，
/// 只会往 `动物` 及更上层找，**不会又回到 `狗` 自己**（否则就是自递归）。
struct SuperVal {
    instance: JInst,
    /// 定义类的基类 —— 查找从这里开始
    base: Rc<Class>,
    /// 定义类的名字（只为报错文案）
    defining: String,
}

/// 被 `捕获` 住的异常（M56）。
///
/// 以前捕获时只压了一个 `Val::ExcType(类型名)`（源码注释自认是「简化为一个
/// 字符串标记」），于是：
///   · `打印(e)` 只给「类型错误」—— **消息丢了**；
///   · `e.类型` / `e.消息` **报「没有属性」**（Python 与 Node 都能读）；
///   · `类型(e)` 给「异常类型」而 Python / Node 给「异常」。
///
/// 与 Python 侧 `JishiError`、Node 侧 `JishiError` 对齐：异常在宿主里也该是
/// **带内容的对象**，而不是一个类型名字符串。
/// ⚠️ 仍与它们有差距（如实记）：Python 版渲染成多行「错误 E2002：…」+ 行列，
/// 宿主这边是单行「错误（类型）：消息」。**Rust 侧行列本来就没有**
/// （`JishiError` 只有 `type_name` / `message` 两个字段）—— 那是 M56 第 5 条
/// 「宿主错误码与行列」的活，这里只把**消息**补回来。
pub(crate) struct ExcValue {
    /// 基石异常类型名（`类型错误` / `索引错误`…）—— `捕获 X` 与 `e.类型` 都用它。
    pub(crate) type_name: String,
    pub(crate) message: String,
    /// 错误码（M56）：从抛出的 `JishiError` 带过来，`打印(e)` 时与 Python 同形。
    pub(crate) code: Option<String>,
    /// 出错位置（M148）：**起因层也要印出「哪一行」** —— 链的价值就在于
    /// 「看到根子发生在哪」，只印一句话等于没帮上忙。
    pub(crate) line: Option<i64>,
    pub(crate) col: Option<i64>,
    /// 上一层异常（M148，`e.原因`）：**正在处理某个异常时又抛出的新异常**，
    /// 会把被处理的那个挂在这里。`None` = 没有（`e.原因` 得到 `空`）。
    ///
    /// 为什么这里也要一份（`JishiError` 已经有 `cause` 了）：`JishiError` 是
    /// **宿主内部**的错误对象，而 `e.原因` 是**语言里能拿到的东西** —— 那必须是
    /// 一个 `Val::Exc`。两边各存一份，方向是「错误 → 值」单向转换（见 `from_error`）。
    pub(crate) cause: Option<Rc<ExcValue>>,
    /// 源文件名（M155）：`打印(e)` 要印 `┌─ 文件:行:列`，与 Python / Node 同形。
    /// 以前宿主只印一行「错误 E2001：不能除以零」，两个 Python 执行器与 Node
    /// 都印「头 + 位置框 + 调用链」—— 同一段程序打印出三样东西。
    pub(crate) filename: String,
    /// 提示（M155）：`render_one` 最后那行「  提示：…」。
    pub(crate) hint: Option<String>,
    /// 调用链（M155）：`打印(e)` 里的「调用链（从外到内）」那一段。
    pub(crate) trace: Vec<TraceFrame>,
    /// 机器可读的修法建议（M267）：`(旧, 新)` 对 —— `e.修正` 给出它。
    ///
    /// ⚠️ **为什么也放一份**：`JishiError.fix` 是**宿主内部**的，而 `e.修正`
    /// 是**语言里能拿到的东西** —— 同 `cause` 的道理（单向「错误 → 值」）。
    pub(crate) fix: Option<(String, String)>,
}

impl ExcValue {
    /// 从宿主错误造一个「被捕获的异常」值 —— 与 `VM::dispatch_exception` 压栈的
    /// **同一个形状**（树遍历参考执行器也要用它把 `捕获 X 为 e` 的 `e` 造出来）。
    pub(crate) fn from_error(e: &JishiError, filename: &str) -> Val {
        Val::Exc(Rc::new(ExcValue::of(e, filename)))
    }

    /// 由宿主错误造一个 `ExcValue`（带「起因」链，M148；带文件名，M155）。
    ///
    /// ⚠️ **文件名只能从外面传**（`JishiError` 里没有这个字段）——
    /// 但 `打印(e)` 的框要印 `┌─ 程序.jsh:2:13`，所以捕获那一刻就得记住。
    pub(crate) fn of(e: &JishiError, filename: &str) -> ExcValue {
        ExcValue {
            type_name: e.type_name.clone(),
            message: e.message.clone(),
            code: e.code.clone(),
            line: e.line,
            col: e.col,
            cause: e.cause.as_deref().map(|c| Rc::new(ExcValue::of(c, filename))),
            filename: filename.to_string(),
            hint: e.hint.clone(),
            trace: e.trace.clone(),
            fix: e.fix.clone(),
        }
    }

    /// `ExcValue` 反向变回宿主错误（重抛时用，M148）：消息/码/起因都带过去。
    ///
    /// ⚠️ 行号列号**带不过去**（`ExcValue` 里根本没有）：重抛的位置按新的
    /// `抛出` 点算 —— 与 Python 侧「重抛时行列指向最新抛出点」的设计一致
    /// （`runtime.make_exception` 只在 `line is None` 时补，重抛的同一个对象
    /// 反而保留旧位置……这里两边的差异在于**是否复用同一个对象**。
    /// 语料里不比较这个，`tests/test_m148_cause.py` 只比消息与链）。
    pub(crate) fn to_error(x: &ExcValue) -> JishiError {
        let mut e = err(&x.type_name, &x.message);
        e.code = x.code.clone();
        e.line = x.line;
        e.col = x.col;
        e.cause = x.cause.as_deref().map(|c| Box::new(ExcValue::to_error(c)));
        // M155：提示与调用链也要带回去 —— 否则 `打印(e)` 少了「提示」和
        // 「调用链」两段（Python / Node 都有）。
        e.hint = x.hint.clone();
        e.trace = x.trace.clone();
        e
    }
}

/// 属性访问内联缓存的槽数（M295）。直接映射、单路：512 项 = 512 个指令点。
///
/// 为什么这个数：基准里最热的属性访问点不到 100 个；512 项足够互不冲突，
/// 而一个缓存项是 `Option<属性缓存项>`（约 48 字节）⇒ 24 KB，仍在 L2 里。
const 属性缓存槽数: usize = 2048;

/// 属性访问的内联缓存项（M295）。见 `VM::attr_cache` 的注释。
pub(crate) struct 属性缓存项 {
    /// 这条缓存是给**哪个属性名**的（M328 修）。
    ///
    /// 🔴 以前缓存槽只按 `(code_idx, ip)` 哈希到 512 槽，**不记属性名**：
    /// 两个不同指令点的属性名一旦撞进同一个槽，而它们又是**同一个实例、
    /// 同一个类、版本号还没变**（纯读不改字段的一段代码里很常见），
    /// 校验三件全过 —— 于是把另一个属性的值（常见的是绑好的方法）当成
    /// 这个属性返回。自举语法器（70 多个方法、反复读 8 个字段）一跑就撞：
    /// `自身.记们` 读成了方法。现在把属性名一起记下、命中时比名字。
    名: String,
    /// 实例的**唯一身份号**（`Instance::id`，单调递增、永不复用）。
    ///
    /// 🔴 M327 修：以前存的是 `Rc::as_ptr` 的地址。实例被释放后地址会被
    /// **下一个同尺寸实例复用**，而新实例从 `版本 = 0` 开始、经过同样次数的
    /// `set_attr` 后版本号又撞回缓存记下的值 —— 校验三件全过，缓存就把
    /// **上一个实例的字段值**返回了（自举词法器批量处理时 3%–10% 偶发错
    /// 诊断，最小复现是函数里每次新建实例再读 `b.值`：2000 次错 150 次）。
    /// 改用单调唯一 id 后，地址怎么复用身份都不可能相等。
    实例: usize,
    /// 类的身份序号（`Class::id`）
    类: usize,
    /// 记这条缓存时实例的字段版本号
    版本: u32,
    /// 上次读到的值（方法的话已经绑好了这个实例）
    值: Val,
}

/// M357：内建方法（列表/字典/文本/集合/记录/…）的绑定方法缓存项。
///
/// 以前每次 `列表方法` 的 `GET_ATTR` 都 `gated_method` 现造一个 `Rc<BoundMethod>`
/// （`Rc` + `String` + `Box<Val>` 三次分配）。同一指令点、同一接收者、同一方法
/// 的绑定方法完全可复用（不可变值），缓存命中时只克隆 `Rc`。
pub(crate) struct 方法缓存项 {
    名: String,
    行: i64,
    列: i64,
    接收: Val,
    值: Val,
}

/// 两个值是不是「同一个方法接收者」（用于内建方法缓存的身份校验）。
/// 容器/对象按 `Rc` 指针；文本按内容（内联串/同一堆串都正确）。
fn 同一接收(a: &Val, b: &Val) -> bool {
    match (a, b) {
        (Val::List(x), Val::List(y)) => Rc::ptr_eq(x, y),
        (Val::Dict(x), Val::Dict(y)) => Rc::ptr_eq(x, y),
        (Val::Set(x), Val::Set(y)) => Rc::ptr_eq(x, y),
        (Val::Dec(x), Val::Dec(y)) => Rc::ptr_eq(x, y),
        (Val::File(x), Val::File(y)) => Rc::ptr_eq(x, y),
        (Val::Native(x), Val::Native(y)) => Rc::ptr_eq(x, y),
        (Val::Record(x), Val::Record(y)) => Rc::ptr_eq(x, y),
        (Val::Variant(x), Val::Variant(y)) => Rc::ptr_eq(x, y),
        (Val::Bytes(x), Val::Bytes(y)) => Rc::ptr_eq(x, y),
        (Val::Image(x), Val::Image(y)) => Rc::ptr_eq(x, y),
        (Val::Str(x), Val::Str(y)) => x == y,
        (Val::Module(_, x), Val::Module(_, y)) => Rc::ptr_eq(x, y),
        _ => false,
    }
}

#[derive(Clone)]
pub(crate) struct Instance {
    /// 实例的唯一身份号（M327，`next_obj_id()` 单调递增，**永不回绕复用**）。
    ///
    /// 给属性访问内联缓存做身份比较：**不能用 `Rc` 地址** —— 实例释放后
    /// 同一块内存会被下一个同尺寸实例拿到，地址 + 类 id + 版本号三样都可能
    /// 一模一样（见 `属性缓存项::实例` 的说明）。
    pub(crate) id: usize,
    pub(crate) class: Class,
    /// **字段表版本号**（M295）：每次 `set_attr` 改这个实例的字段就 +1。
    ///
    /// 只为了给属性访问的**内联缓存**做校验：缓存里记着「上次读到的值 + 当时的
    /// 版本」，版本一变就作废。没有它就分不清「字段没动过」和「字段被改成了
    /// 别的值」—— 那会让 `c.取 = 5` 之后的 `c.取()` 还返回旧方法（静默算错）。
    ///
    /// ⚠️ 用 `u32` 而不是 `u64`：1 个实例最多 `u32::MAX` 次赋值后回绕，
    /// 而回绕的那一刻恰好与一条**4 亿次之前**的缓存项撞上才算错 —— 缓存项里
    /// 还比了实例指针与类 id，实际不可能同一条指令点又撞回来。`u32` 让
    /// `Instance` 不多涨对齐（`fields` 之后本来就还有空位）。
    pub(crate) 版本: u32,
    /// 🔴 M215：同 `Class::methods` —— 属性读的热路径。
    ///
    /// 🔴 **M259b：键从 `String` 换成 `Rc<str>`。**
    ///
    /// 埋点测出来：20 万次创建 × 2 个字段 = **40 万次 `String` 分配**，
    /// 全花在 `set_attr` 的 `attr.to_string()` 上。换成 `Rc<str>` 之后，
    /// 简单构造器那条路可以直接 `Rc::clone` 类里预存的名字 —— **零分配**。
    ///
    /// `Rc<str>: Borrow<str>`，所以 `fields.get("x")` 这种按 `&str` 查的写法
    /// **不用改**（哈希与相等都走 `str` 的那份）。
    pub(crate) fields: fasthash::快表<Rc<str>, Val>,
}

// ---------------------------------------------------------------------------
// 记录类型（M320）
// ---------------------------------------------------------------------------

/// 记录类型定义（`记录 点：`）。不可变、共享（`Rc`）。
///
/// `fields` 按声明顺序；`defaults` 与 `fields[n_required..]` 对齐
/// （默认值在定义处求值一次 —— 与函数默认参数同一条规矩）。
pub(crate) struct RecordClass {
    pub(crate) name: Rc<str>,
    pub(crate) fields: Rc<[Rc<str>]>,
    pub(crate) n_required: usize,
    pub(crate) defaults: Vec<Val>,
    /// M357：字段名 → 下标（记录字段读 / `改` 不再逐项扫字段表）。
    pub(crate) field_index: std::collections::HashMap<Rc<str>, usize>,
}

impl RecordClass {
    pub(crate) fn new(name: Rc<str>, fields: Rc<[Rc<str>]>, n_required: usize, defaults: Vec<Val>) -> Self {
        let mut field_index = std::collections::HashMap::with_capacity(fields.len());
        for (i, f) in fields.iter().enumerate() {
            field_index.insert(Rc::clone(f), i);
        }
        RecordClass { name, fields, n_required, defaults, field_index }
    }
    #[inline]
    pub(crate) fn index_of(&self, attr: &str) -> Option<usize> {
        self.field_index.get(attr).copied()
    }
}

/// 记录值（不可变）。`values` 与 `class.fields` 等长对齐。
pub(crate) struct RecordVal {
    pub(crate) class: Rc<RecordClass>,
    pub(crate) values: Rc<[Val]>,
}

fn record_fields_text(rc: &RecordClass) -> String {
    rc.fields.iter().map(|f| f.as_ref()).collect::<Vec<_>>().join("、")
}

fn record_display(r: &RecordVal) -> String {
    let parts: Vec<String> = r.class.fields.iter().zip(r.values.iter())
        .map(|(name, v)| format!("{}={}", name, py_repr(v)))
        .collect();
    format!("{}({})", r.class.name, parts.join(", "))
}

fn records_equal(a: &RecordVal, b: &RecordVal) -> bool {
    Rc::ptr_eq(&a.class, &b.class) && a.values.len() == b.values.len()
        && a.values.iter().zip(b.values.iter()).all(|(x, y)| x == y)
}

/// 数值 → 规范化十进制键 `(负号, 有效数字串, 指数)`（去掉尾随零）。
/// 让 `1` / `1.0` / `精确("1")` 落到同一个哈希键上（与 `Val::eq` 一致）。
fn 数值规范键(d: &Dec) -> (bool, String, i32) {
    if d.coef.is_zero() {
        return (false, "0".to_string(), 0);
    }
    let mut s = d.coef.to_string();
    let neg = s.starts_with('-');
    if neg {
        s.remove(0);
    }
    let mut exp = d.exp;
    while s.len() > 1 && s.ends_with('0') {
        s.pop();
        exp += 1;
    }
    (neg, s, exp)
}

fn hash_field_val<H: std::hash::Hasher>(v: &Val, h: &mut H) {
    use std::hash::Hash;
    match v {
        Val::None_ => { 0u8.hash(h); }
        Val::Bool(b) => {
            1u8.hash(h);
            let (neg, s, exp) = 数值规范键(&Dec { coef: BigInt::from_i128(if *b { 1 } else { 0 }), exp: 0 });
            neg.hash(h); s.hash(h); exp.hash(h);
        }
        Val::Int(i) => {
            1u8.hash(h);
            let (neg, s, exp) = 数值规范键(&Dec { coef: BigInt::from_i128(i.get()), exp: 0 });
            neg.hash(h); s.hash(h); exp.hash(h);
        }
        Val::Float(f) if f.is_finite() => {
            1u8.hash(h);
            let d = Dec::from_f64(*f).unwrap_or(Dec::zero());
            let (neg, s, exp) = 数值规范键(&d);
            neg.hash(h); s.hash(h); exp.hash(h);
        }
        Val::Dec(d) => {
            1u8.hash(h);
            let (neg, s, exp) = 数值规范键(d);
            neg.hash(h); s.hash(h); exp.hash(h);
        }
        Val::Str(x) => { 2u8.hash(h); x.as_str().hash(h); }
        Val::Bytes(b) => { 3u8.hash(h); b.hash(h); }
        Val::Image(im) => { 4u8.hash(h); im.hash(h); }
        Val::Record(r) => {
            5u8.hash(h);
            r.class.name.as_ref().hash(h);
            for f in r.class.fields.iter() { f.as_ref().hash(h); }
            for x in r.values.iter() { hash_field_val(x, h); }
        }
        Val::Variant(v) => {
            6u8.hash(h);
            v.enum_cls.name.as_ref().hash(h);
            v.enum_cls.variants[v.idx].name.as_ref().hash(h);
            for f in v.enum_cls.variants[v.idx].fields.iter() { f.as_ref().hash(h); }
            for x in v.values.iter() { hash_field_val(x, h); }
        }
        _ => { 0u8.hash(h); }
    }
}

#[derive(Clone)]
pub(crate) struct RecordKey(pub(crate) Rc<RecordVal>);

impl PartialEq for RecordKey {
    fn eq(&self, other: &Self) -> bool {
        records_equal(&self.0, &other.0)
    }
}
impl Eq for RecordKey {}
impl std::hash::Hash for RecordKey {
    fn hash<H: std::hash::Hasher>(&self, h: &mut H) {
        hash_field_val(&Val::Record(Rc::clone(&self.0)), h);
    }
}

#[derive(Clone)]
pub(crate) struct VariantKey(pub(crate) Rc<VariantVal>);

impl PartialEq for VariantKey {
    fn eq(&self, other: &Self) -> bool {
        variants_equal(&self.0, &other.0)
    }
}
impl Eq for VariantKey {}
impl std::hash::Hash for VariantKey {
    fn hash<H: std::hash::Hasher>(&self, h: &mut H) {
        hash_field_val(&Val::Variant(Rc::clone(&self.0)), h);
    }
}

/// 构造记录值（M320）：位置参数按声明顺序 + 命名参数，可混用。
/// 文案与 Python 侧 `runtime.make_record` 逐字一致。
pub(crate) fn make_record(rc: &Rc<RecordClass>, args: &[Val],
                          knames: &[String], kwvals: &[Val],
                          line: i64, col: i64) -> Result<Val, JishiError> {
    let n = rc.fields.len();
    if args.len() > n {
        return Err(err_with_hint(
            "类型错误",
            format!("记录「{}」只有 {} 个字段，但传了 {} 个位置参数",
                    rc.name, n, args.len()),
            format!("记录「{}」的字段：{}", rc.name, record_fields_text(rc))));
    }
    let mut 有值: Vec<bool> = vec![false; n];
    let mut values: Vec<Val> = Vec::with_capacity(n);
    values.resize(n, Val::None_);
    for (i, a) in args.iter().enumerate() {
        values[i] = a.clone();
        有值[i] = true;
    }
    for (k, v) in knames.iter().zip(kwvals.iter()) {
        let Some(i) = rc.index_of(k) else {
            return Err(err_with_hint(
                "类型错误",
                format!("记录「{}」没有字段「{}」", rc.name, k),
                format!("记录「{}」的字段：{}", rc.name, record_fields_text(rc))));
        };
        if 有值[i] {
            return Err(err_with_hint(
                "类型错误",
                format!("字段「{}」传了两次（位置参数和命名参数）", k),
                "每个字段只传一次：按顺序传位置参数，或者写 字段名 = 值".to_string()));
        }
        values[i] = v.clone();
        有值[i] = true;
    }
    let mut miss: Vec<String> = Vec::new();
    for i in 0..rc.n_required {
        if !有值[i] {
            miss.push(rc.fields[i].to_string());
        }
    }
    if !miss.is_empty() {
        return Err(err_with_hint(
            "类型错误",
            format!("记录「{}」缺少必填字段：{}", rc.name, miss.join("、")),
            "没有默认值的字段必须传值（按顺序传，或写 字段名 = 值）".to_string()));
    }
    for i in rc.n_required..n {
        if !有值[i] {
            values[i] = rc.defaults[i - rc.n_required].clone();
        }
    }
    let _ = (line, col);
    #[cfg(feature = "vmprofile")]
    crate::vmprof::记分配(crate::vmprof::类_记录, 0);
    crate::profiler::记分配(crate::profiler::类_记录);
    Ok(Val::Record(Rc::new(RecordVal { class: Rc::clone(rc), values: values.into() })))
}

/// `甲.改(字段 = 新值)`（M320）：返回换了指定字段的新记录（原记录不动）。
pub(crate) fn record_update(rec: &Rc<RecordVal>, args: &[Val],
                            knames: &[String], kwvals: &[Val],
                            line: i64, col: i64) -> Result<Val, JishiError> {
    let _ = (line, col);
    if !args.is_empty() {
        return Err(err_with_hint(
            "类型错误",
            "「改」不收位置参数，要改哪个字段就写 字段名 = 新值",
            "例如：甲.改(行 = 2)".to_string()));
    }
    if knames.is_empty() {
        return Err(err_with_hint(
            "类型错误",
            "「改」至少要写一个字段",
            "例如：甲.改(行 = 2)".to_string()));
    }
    let rc = &rec.class;
    let mut values: Vec<Val> = rec.values.to_vec();
    for (k, v) in knames.iter().zip(kwvals.iter()) {
        let Some(i) = rc.index_of(k) else {
            return Err(err_with_hint(
                "类型错误",
                format!("记录「{}」没有字段「{}」", rc.name, k),
                format!("记录「{}」的字段：{}", rc.name, record_fields_text(rc))));
        };
        values[i] = v.clone();
    }
    Ok(Val::Record(Rc::new(RecordVal {
        class: Rc::clone(rc), values: values.into() })))
}

// ---------------------------------------------------------------------------
// 带载荷枚举（M368）
// ---------------------------------------------------------------------------

/// 枚举的单个变体定义（名字 + 字段名，保持声明顺序）。
pub(crate) struct VariantDef {
    pub(crate) name: Rc<str>,
    pub(crate) fields: Rc<[Rc<str>]>,
    pub(crate) field_index: std::collections::HashMap<Rc<str>, usize>,
}

/// 带载荷枚举类型（`枚举 表达式：`）。不可变、共享（`Rc`）。
pub(crate) struct EnumClass {
    pub(crate) name: Rc<str>,
    pub(crate) variants: Rc<[VariantDef]>,
    pub(crate) index: std::collections::HashMap<Rc<str>, usize>,
}

impl EnumClass {
    pub(crate) fn new(name: Rc<str>, raw: Vec<(String, Vec<String>)>) -> Rc<EnumClass> {
        let mut variants: Vec<VariantDef> = Vec::with_capacity(raw.len());
        let mut index = std::collections::HashMap::with_capacity(raw.len());
        for (i, (vname, fnames)) in raw.into_iter().enumerate() {
            let name_rc: Rc<str> = Rc::from(vname.as_str());
            index.insert(Rc::clone(&name_rc), i);
            let fields: Vec<Rc<str>> = fnames.into_iter().map(|f| Rc::from(f.as_str())).collect();
            let mut field_index = std::collections::HashMap::with_capacity(fields.len());
            for (j, f) in fields.iter().enumerate() {
                field_index.insert(Rc::clone(f), j);
            }
            variants.push(VariantDef {
                name: name_rc,
                fields: fields.into(),
                field_index,
            });
        }
        Rc::new(EnumClass {
            name,
            variants: variants.into(),
            index,
        })
    }
}

/// 变体构造器（`表达式.数字`）。可调用，也作 `是实例` 判据。
pub(crate) struct VariantCtor {
    pub(crate) enum_cls: Rc<EnumClass>,
    pub(crate) idx: usize,
}

/// 枚举变体值（`表达式.数字(3)`）。不可变、值语义。
pub(crate) struct VariantVal {
    pub(crate) enum_cls: Rc<EnumClass>,
    pub(crate) idx: usize,
    pub(crate) values: Rc<[Val]>,
}

pub(crate) fn variant_label(ec: &EnumClass, idx: usize) -> String {
    format!("{}.{}", ec.name, ec.variants[idx].name)
}

fn variant_fields_text(fields: &[Rc<str>]) -> String {
    fields.iter().map(|f| f.as_ref()).collect::<Vec<_>>().join("、")
}

fn 变体字段提示(label: &str, fields: &[Rc<str>]) -> String {
    if fields.is_empty() {
        format!("「{label}」没有字段（构造写 {label}()）")
    } else {
        format!("「{label}」的字段：{}", variant_fields_text(fields))
    }
}

pub(crate) fn variant_display(v: &VariantVal) -> String {
    let label = variant_label(&v.enum_cls, v.idx);
    if v.values.is_empty() {
        return format!("{label}()");
    }
    let parts: Vec<String> = v.values.iter().map(py_repr).collect();
    format!("{label}({})", parts.join(", "))
}

pub(crate) fn variants_equal(a: &VariantVal, b: &VariantVal) -> bool {
    Rc::ptr_eq(&a.enum_cls, &b.enum_cls) && a.idx == b.idx
        && a.values.len() == b.values.len()
        && a.values.iter().zip(b.values.iter()).all(|(x, y)| x == y)
}

pub(crate) fn make_variant(ctor: &Rc<VariantCtor>, args: &[Val],
                           knames: &[String], kwvals: &[Val],
                           line: i64, col: i64) -> Result<Val, JishiError> {
    let _ = (line, col);
    let ec = &ctor.enum_cls;
    let vd = &ec.variants[ctor.idx];
    let label = variant_label(ec, ctor.idx);
    let n = vd.fields.len();
    if args.len() > n {
        return Err(err_with_hint(
            "类型错误",
            format!("枚举变体「{label}」只有 {n} 个字段，但传了 {} 个位置参数", args.len()),
            variant_fields_text_hint(&label, &vd.fields)));
    }
    let mut 有值: Vec<bool> = vec![false; n];
    let mut values: Vec<Val> = Vec::with_capacity(n);
    values.resize(n, Val::None_);
    for (i, a) in args.iter().enumerate() {
        values[i] = a.clone();
        有值[i] = true;
    }
    for (k, v) in knames.iter().zip(kwvals.iter()) {
        let Some(i) = vd.field_index.get(k.as_str()).copied() else {
            return Err(err_with_hint(
                "类型错误",
                format!("枚举变体「{label}」没有字段「{k}」"),
                variant_fields_text_hint(&label, &vd.fields)));
        };
        if 有值[i] {
            return Err(err_with_hint(
                "类型错误",
                format!("字段「{k}」传了两次（位置参数和命名参数）"),
                "每个字段只传一次：按顺序传位置参数，或者写 字段名 = 值".to_string()));
        }
        values[i] = v.clone();
        有值[i] = true;
    }
    let mut miss: Vec<String> = Vec::new();
    for i in 0..n {
        if !有值[i] { miss.push(vd.fields[i].to_string()); }
    }
    if !miss.is_empty() {
        return Err(err_with_hint(
            "类型错误",
            format!("枚举变体「{label}」缺少字段：{}", miss.join("、")),
            "按声明顺序传值，或者写 字段名 = 值".to_string()));
    }
    #[cfg(feature = "vmprofile")]
    crate::vmprof::记分配(crate::vmprof::类_记录, 0);
    crate::profiler::记分配(crate::profiler::类_记录);
    Ok(Val::Variant(Rc::new(VariantVal {
        enum_cls: Rc::clone(ec), idx: ctor.idx, values: values.into() })))
}

fn variant_fields_text_hint(label: &str, fields: &[Rc<str>]) -> String {
    变体字段提示(label, fields)
}

pub(crate) fn variant_update(v: &Rc<VariantVal>, args: &[Val],
                             knames: &[String], kwvals: &[Val],
                             line: i64, col: i64) -> Result<Val, JishiError> {
    let _ = (line, col);
    if !args.is_empty() {
        return Err(err_with_hint(
            "类型错误",
            "「改」不收位置参数，要改哪个字段就写 字段名 = 新值",
            "例如：甲.改(行 = 2)".to_string()));
    }
    if knames.is_empty() {
        return Err(err_with_hint(
            "类型错误",
            "「改」至少要写一个字段",
            "例如：甲.改(行 = 2)".to_string()));
    }
    let ec = &v.enum_cls;
    let vd = &ec.variants[v.idx];
    let label = variant_label(ec, v.idx);
    let mut values: Vec<Val> = v.values.to_vec();
    for (k, val) in knames.iter().zip(kwvals.iter()) {
        let Some(i) = vd.field_index.get(k.as_str()).copied() else {
            return Err(err_with_hint(
                "类型错误",
                format!("枚举变体「{label}」没有字段「{k}」"),
                variant_fields_text_hint(&label, &vd.fields)));
        };
        values[i] = val.clone();
    }
    Ok(Val::Variant(Rc::new(VariantVal {
        enum_cls: Rc::clone(ec), idx: v.idx, values: values.into() })))
}

// ---------------------------------------------------------------------------
// 文件对象（M29）
// ---------------------------------------------------------------------------

/// `打开(路径, 模式)` 的返回值。
///
/// 刻意做成**真句柄**而不是一次读进内存：大文件能按行遍历、不必整个装进
/// 列表，而且「用完要关」这件事才有意义——这正是上下文管理器存在的理由。
///
/// 自带 `关闭` 方法（所以能当上下文管理器），也支持 `遍历 行 在 f`。
struct FileHandle {
    file: std::fs::File,
    path: String,
    /// 中文模式名（打印显示用）
    mode: String,
    closed: bool,
    /// 读缓冲：按行遍历不必逐字节去要系统调用
    rbuf: Vec<u8>,
    rpos: usize,
    /// 已消费的**字符**数（M56）—— `位置` / `定位` 的口径。
    ///
    /// 以前 `tell` 给的是**字节偏移**，于是非 ASCII 上三侧各给各的
    /// （Python 给文本 cookie、Node 给字符数、这里给字节数）。
    /// 口径按 M54 在 Node 侧定下的那个：**字符数**
    /// （`tests/test_m26_lang.py::test_file_position_and_seek` 写的就是
    /// 「读 2 个字符 → 位置 = 2」）。`读(n)` 读 n 个字符、位置数到 n，自洽。
    cpos: i64,
    readable: bool,
    writable: bool,
}

impl FileHandle {
    fn state(&self) -> String {
        if self.closed { "已关闭".to_string() } else { self.mode.clone() }
    }

    fn check(&self, name: &str) -> Result<(), JishiError> {
        if self.closed {
            return Err(err("值错误", format!(
                "文件「{}」已经关闭了，不能再「{name}」", self.path)));
        }
        Ok(())
    }

    fn check_read(&self, name: &str) -> Result<(), JishiError> {
        self.check(name)?;
        if !self.readable {
            return Err(err("值错误", format!(
                "文件「{}」是以「{}」模式打开的，不能读", self.path, self.mode)));
        }
        Ok(())
    }

    fn check_write(&self, name: &str) -> Result<(), JishiError> {
        self.check(name)?;
        if !self.writable {
            return Err(err("值错误", format!(
                "文件「{}」是以「{}」模式打开的，不能写", self.path, self.mode)));
        }
        Ok(())
    }

    /// 再读一批进缓冲（顺手把已消费的前缀丢掉）。返回读到的字节数。
    fn fill(&mut self) -> Result<usize, JishiError> {
        if self.rpos > 0 {
            self.rbuf.drain(..self.rpos);
            self.rpos = 0;
        }
        let mut chunk = [0u8; 8192];
        let n = std::io::Read::read(&mut self.file, &mut chunk)
            .map_err(|e| io_fail(&e, &self.path))?;
        self.rbuf.extend_from_slice(&chunk[..n]);
        Ok(n)
    }

    /// 读一「行」（不含行尾换行）。到末尾给 None。
    fn read_line(&mut self) -> Result<Option<String>, JishiError> {
        loop {
            if let Some(i) = self.rbuf[self.rpos..].iter().position(|b| *b == b'\n') {
                let end = self.rpos + i;
                let line = self.rbuf[self.rpos..end].to_vec();
                self.rpos = end + 1;
                let text = decode_utf8(&line)?;
                // 消费的字符数 = 这一行的字符（可能含尾部的 `\r`）+ 那个 `\n`
                self.cpos += text.chars().count() as i64 + 1;
                return Ok(Some(strip_cr(text)));
            }
            if self.fill()? == 0 {
                if self.rpos < self.rbuf.len() {
                    let rest = self.rbuf[self.rpos..].to_vec();
                    self.rpos = self.rbuf.len();
                    let text = decode_utf8(&rest)?;
                    self.cpos += text.chars().count() as i64;   // 末尾没有换行符
                    return Ok(Some(strip_cr(text)));
                }
                return Ok(None);
            }
        }
    }

    fn read_all(&mut self) -> Result<String, JishiError> {
        let mut out = self.rbuf[self.rpos..].to_vec();
        self.rbuf.clear();
        self.rpos = 0;
        std::io::Read::read_to_end(&mut self.file, &mut out)
            .map_err(|e| io_fail(&e, &self.path))?;
        let text = decode_utf8(&out)?;
        self.cpos += text.chars().count() as i64;
        Ok(text)
    }

    fn read_n(&mut self, n: i64) -> Result<String, JishiError> {
        if n < 0 { return self.read_all(); }
        // M56：n 是**字符**数，不是字节数。
        //
        // 以前这里按字节截：`读(4)` 在「abc中文」上只取到 `abc` + 汉字的前 1 个
        // 字节，再解码就报「文件内容不是 UTF-8 文本，读不出来」——
        // **而那个文件明明是合法的 UTF-8**（误导性报错）。Python 与 Node 都按字符。
        let mut out = String::new();
        let mut count = 0i64;
        while count < n {
            // 缓冲区里至少要有一个字节
            if self.rpos >= self.rbuf.len() && self.fill()? == 0 {
                break;                              // 到文件末尾
            }
            // 凑齐一个完整字符（多字节字符可能跨块边界）
            let mut need = utf8_seq_len(self.rbuf[self.rpos]);
            while self.rbuf.len() - self.rpos < need {
                if self.fill()? == 0 { break; }     // 末尾是截断的半字符：按现有字节解
                need = utf8_seq_len(self.rbuf[self.rpos]);
            }
            let end = std::cmp::min(self.rpos + need, self.rbuf.len());
            out.push_str(&String::from_utf8_lossy(&self.rbuf[self.rpos..end]));
            self.rpos = end;
            count += 1;
        }
        self.cpos += count;
        Ok(out)
    }

    fn write_text(&mut self, s: &str) -> Result<(), JishiError> {
        std::io::Write::write_all(&mut self.file, s.as_bytes())
            .map_err(|e| io_fail(&e, &self.path))
    }

    fn flush(&mut self) -> Result<(), JishiError> {
        std::io::Write::flush(&mut self.file).map_err(|e| io_fail(&e, &self.path))
    }

    /// 当前位置：**已消费的字符数**（M56，见 `cpos` 字段的说明）。
    fn tell(&mut self) -> Result<i64, JishiError> {
        Ok(self.cpos)
    }

    /// 挪到第 `pos` 个**字符**位置（M56）。
    ///
    /// 字符位置没法直接换成字节偏移（要扫全文），所以「回到开头 + 按字符走」。
    /// 越界不报错 —— 与 Node 侧 `seek` 同一取舍（后续读自然给空）。
    fn seek(&mut self, pos: i64) -> Result<(), JishiError> {
        // 定位会作废预读缓冲，否则读出来的东西对不上位置
        self.rbuf.clear();
        self.rpos = 0;
        std::io::Seek::seek(&mut self.file, std::io::SeekFrom::Start(0))
            .map_err(|e| io_fail(&e, &self.path))?;
        let pos = pos.max(0);
        if pos > 0 {
            self.read_n(pos)?;      // 读掉（会推进 cpos）
        }
        self.cpos = pos;            // 越界时位置仍记 pos，与 Node 一致
        Ok(())
    }
}

/// 打开文件（模式用中文：读 / 写 / 追加 / 读写，也认 r/w/a/r+/w+/a+）。
/// 一律 UTF-8——Windows 的默认编码是 GBK，中文会乱。
fn open_file(path: &str, mode: &str) -> Result<Rc<RefCell<FileHandle>>, JishiError> {
    let py = match mode { "读" => "r", "写" => "w", "追加" => "a", "读写" => "r+", o => o };
    let mut o = std::fs::OpenOptions::new();
    let (readable, writable) = match py {
        "r" => { o.read(true); (true, false) }
        "w" => { o.write(true).create(true).truncate(true); (false, true) }
        "a" => { o.append(true).create(true); (false, true) }
        "r+" => { o.read(true).write(true); (true, true) }
        "w+" => { o.read(true).write(true).create(true).truncate(true); (true, true) }
        "a+" => { o.read(true).append(true).create(true); (true, true) }
        _ => return Err(err("类型错误", format!(
            "不认识的打开模式「{mode}」，可用：读、写、追加、读写（也认 r/w/a/r+/w+/a+）"))),
    };
    let file = o.open(path).map_err(|e| io_fail(&e, path))?;
    Ok(Rc::new(RefCell::new(FileHandle {
        file,
        path: path.to_string(),
        mode: mode.to_string(),
        closed: false,
        rbuf: Vec::new(),
        rpos: 0,
        cpos: 0,
        readable,
        writable,
    })))
}

/// IO 错误 → 中文（对齐 Python 侧 errors.py 的翻译：
/// 找不到文件不带英文原文，路径本身才是排错要的信息）。
fn io_fail(e: &std::io::Error, path: &str) -> JishiError {
    use std::io::ErrorKind::*;
    match e.kind() {
        NotFound => err("文件错误", format!("找不到文件或目录：{path}")),
        PermissionDenied => err("文件错误", format!("没有权限，访问被拒绝：{path}")),
        _ => err("文件错误", format!("读写文件出错（{path}）：{e}")),
    }
}

fn decode_utf8(bytes: &[u8]) -> Result<String, JishiError> {
    String::from_utf8(bytes.to_vec())
        .map_err(|_| err("文件错误", "文件内容不是 UTF-8 文本，读不出来"))
}

fn strip_cr(s: String) -> String {
    s.strip_suffix('\r').map(|x| x.to_string()).unwrap_or(s)
}

/// UTF-8 首字节 → 这个字符占几个字节（1~4）。M56 起 `读(n)` 按字符读要用它。
///
/// 非法/续字节一律当 1 —— 不在切分这一层猜，交给后面的解码器去报错。
fn utf8_seq_len(b: u8) -> usize {
    if b < 0x80 { 1 }
    else if b >> 5 == 0b110 { 2 }
    else if b >> 4 == 0b1110 { 3 }
    else if b >> 3 == 0b11110 { 4 }
    else { 1 }
}

/// 文件方法分派（放进 `call_builtin_method` 的 `(Val::File, name)` 分支）。
fn file_call(name: &str, f: Rc<RefCell<FileHandle>>,
             args: &[Val]) -> Result<Val, JishiError> {
    match name {
        "读" => {
            need_args(name, args, 0, 1)?;
            let n = match args.first() {
                Some(v) => as_int(v)? as i64,     // 读几个字节，不会超过 i64
                None => -1,
            };
            let mut h = f.borrow_mut();
            h.check_read(name)?;
            Ok(Val::Str(h.read_n(n)?.into()))
        }
        "读行" => {
            need_args(name, args, 0, 0)?;
            let mut h = f.borrow_mut();
            h.check_read(name)?;
            Ok(match h.read_line()? {
                Some(l) => Val::Str(l.into()),
                None => Val::None_,      // 读到末尾给「空」，便于判断
            })
        }
        "读所有行" => {
            need_args(name, args, 0, 0)?;
            let mut h = f.borrow_mut();
            h.check_read(name)?;
            let mut out = Vec::new();
            while let Some(l) = h.read_line()? {
                out.push(Val::Str(l.into()));
            }
            Ok(list_new(out))
        }
        "写" | "写行" => {
            need_args(name, args, 1, 1)?;
            let text = match &args[0] {
                Val::Str(s) => s.to_string(),
                other => return Err(err("类型错误", format!(
                    "「{name}」需要文本，得到了「{}」", type_label(other)))),
            };
            let mut h = f.borrow_mut();
            h.check_write(name)?;
            let payload = if name == "写行" { format!("{text}\n") } else { text };
            h.write_text(&payload)?;
            Ok(Val::None_)
        }
        "关闭" => {
            need_args(name, args, 0, 0)?;
            let mut h = f.borrow_mut();
            if !h.closed {                 // 重复关闭不报错，幂等更省心
                let _ = h.flush();
                h.closed = true;
                h.rbuf.clear();
                h.rpos = 0;
            }
            Ok(Val::None_)
        }
        "刷新" => {
            need_args(name, args, 0, 0)?;
            let mut h = f.borrow_mut();
            h.check(name)?;
            h.flush()?;
            Ok(Val::None_)
        }
        "位置" => {
            need_args(name, args, 0, 0)?;
            let mut h = f.borrow_mut();
            h.check(name)?;
            Ok(Val::Int(crate::jint::JInt::new(h.tell()? as i128)))
        }
        "定位" => {
            need_args(name, args, 1, 1)?;
            let pos = as_int(&args[0])? as i64;   // 定位偏移不会超过 i64
            let mut h = f.borrow_mut();
            h.check(name)?;
            h.seek(pos)?;
            Ok(Val::None_)
        }
        _ => Err(err("类型错误", format!("「{name}」方法调用未实现"))),
    }
}

/// 值的类型名（中文），与内建「类型」一致。
/// `类型()` 可能给出的**内建**类型名（M220，给 `是实例(x, "字典")` 校验用）。
///
/// ⚠️ **与另外两个宿主逐字一致**（Python `_BUILTIN_TYPE_NAMES` / Node
/// `BUILTIN_TYPE_NAMES`）：判据会把整张表跑一遍（每个名字都得被认），
/// 少一个就红。
///
/// 📌 不含 `类 甲` / `甲 实例` / 宿主对象名（`计时器`）—— 那些是**动态**的，
/// 用户要判断就写类名本身。
pub(crate) fn 内建类型名() -> &'static [&'static str] {
    &[
        "空", "布尔", "整数", "小数", "文本", "字节", "图像", "精确小数", "datetime",
        "表格", "切片", "原样片段", "列表", "字典", "集合", "文件", "函数",
        "方法", "内建函数", "模块", "异常类型", "异常", "内建方法", "其他",
    ]
}

/// M334：局部变量遮住同名标准库模块时的运行期提示（与 Python 侧 `runtime.遮蔽模块提示`
/// 逐字相同）。
pub(crate) fn 遮蔽模块提示(名字: &str, 属性: &str, 类型: &str) -> String {
    format!(
        "局部变量「{名字}」遮住了模块「{名字}」：这里 `{名字}.{属性}` \
         访问的是局部变量（{类型}），不是模块。给局部换个名字（如「项」），\
         或给模块起别名：`导入 {名字} 为 {名字}库`")
}

fn 追加阴影提示(e: &mut JishiError, 名: &str, 属性: &str, 类型: &str) {
    let 新 = 遮蔽模块提示(名, 属性, 类型);
    e.hint = Some(match e.hint.take() {
        Some(h) if !h.is_empty() => format!("{h}\n{新}"),
        _ => 新,
    });
}

fn 全局有同名模块(names: &[String], globals: &[Option<Val>], 名: &str) -> bool {
    names.iter().zip(globals.iter()).any(|(n, v)| {
        n == 名 && matches!(v, Some(Val::Module(..)))
    })
}

pub(crate) fn 类型名(v: &Val) -> &'static str {
    match v {
        Val::None_ => "空",
        Val::Bool(_) => "布尔",
        Val::Int(_) => "整数",
        Val::Float(_) => "小数",
        Val::Str(_) => "文本",
        Val::Bytes(_) => "字节",
        Val::Image(_) => "图像",
        Val::Dec(_) => "精确小数",
        Val::Date(_) => "datetime",
        Val::Table(_) => "表格",
        Val::Slice(_) => "切片",
        Val::HtmlRaw(_) => "原样片段",
        Val::List(_) => "列表",
        Val::Dict(_) => "字典",
        Val::Set(_) => "集合",
        Val::File(_) => "文件",
        Val::Native(o) => o.type_name,
        Val::Func(_) => "函数",
        Val::WalkFn(f) => if f.self_val.is_some() { "方法" } else { "函数" },
        Val::Class(_) => "类",
        Val::Instance(_) => "实例",
        Val::Record(_) => "记录",
        Val::RecordClass(_) => "记录类型",
        Val::Variant(_) => "实例",
        Val::EnumClass(_) => "枚举类型",
        Val::VariantCtor(_) => "变体构造器",
        Val::Builtin(..) => "内建函数",
        Val::Module(..) => "模块",
        Val::ExcType(_) => "异常类型",
        Val::Exc(_) => "异常",
        Val::UserMethod { .. } => "方法",
        Val::BoundMethod(_) => "内建方法",
        _ => "其他",
    }
}

pub(crate) fn type_label(v: &Val) -> String {
    match v {
        Val::Class(c) => format!("类 {}", c.name),
        Val::Instance(inst) => format!("{} 实例", inst.borrow().class.name),
        Val::Record(r) => r.class.name.to_string(),
        Val::Variant(v) => format!("{} 实例", v.enum_cls.name),
        Val::EnumClass(ec) => format!("枚举 {}", ec.name),
        Val::VariantCtor(ctor) => "变体构造器".to_string(),
        // 字节（M113）：显式列出，保持「语义助手类型名都接上了」这条判据
        Val::Bytes(_) => "字节".to_string(),
        _ => 类型名(v).to_string(),
    }
}

#[derive(Clone)]
pub(crate) enum BoundMethod {
    /// 内建类型（列表 / 文本 / 字典 / 集合 / 文件 / 精确小数）的方法。
    /// `line`/`col` 是**取属性时**的位置（`X.方法` 那一处）—— 方法内部报错
    /// 用它，与 Python 的 `_BoundMethod.__call__` 同源（R6.6）。
    Builtin { name: String, receiver: Box<Val>, line: i64, col: i64 },
    // 🔴 M215：**`User` 变体搬出去了** —— 见 `Val::UserMethod`。
    // 它现在内联在 `Val` 里，不再走 `Box`（每次方法调用省一次 malloc + free）。
}

// ---------------------------------------------------------------------------
// 指令号
// ---------------------------------------------------------------------------

pub(crate) mod op {
    pub const LOAD_CONST: i64 = 1;
    pub const LOAD_GLOBAL: i64 = 2;
    pub const STORE_GLOBAL: i64 = 3;
    pub const LOAD_FAST: i64 = 4;
    pub const STORE_FAST: i64 = 5;
    pub const LOAD_DEREF: i64 = 6;
    pub const STORE_DEREF: i64 = 7;
    pub const LOAD_CELL: i64 = 8;
    pub const POP_TOP: i64 = 9;
    pub const DUP_TOP: i64 = 10;
    pub const ROT_TWO: i64 = 11;
    pub const BIN_OP: i64 = 13;
    pub const COMPARE: i64 = 15;
    pub const JUMP: i64 = 16;
    pub const POP_JUMP_IF_FALSE: i64 = 17;
    pub const POP_JUMP_IF_TRUE: i64 = 18;
    pub const JUMP_IF_FALSE_OR_POP: i64 = 19;
    pub const CALL: i64 = 20;
    pub const RETURN: i64 = 21;
    pub const MAKE_FUNCTION: i64 = 22;
    pub const BUILD_LIST: i64 = 23;
    pub const BUILD_DICT: i64 = 24;
    pub const GET_ATTR: i64 = 25;
    pub const SET_ATTR: i64 = 26;
    pub const GET_ITEM: i64 = 27;
    pub const SET_ITEM: i64 = 28;
    pub const GET_ITER: i64 = 29;
    pub const FOR_ITER: i64 = 30;
    pub const UNPACK: i64 = 46;
    pub const LIST_APPEND: i64 = 47;
    // 切片（M33）：与 Python 侧的 opcodes.py 对齐；`a` 是位标志
    // （1=有起点 2=有终点 4=有步长），分量按顺序压在栈上
    pub const BUILD_SLICE: i64 = 48;
    /// **M231（块级作用域）**：把单元表第 a 格换成新单元（循环体每轮开头）。
    pub const NEW_CELL: i64 = 50;
    // M247（P1 超指令）：`LOAD_FAST+LOAD_FAST+BIN_OP` / `LOAD_FAST+LOAD_CONST+BIN_OP` 合一
    pub const BIN_FF: i64 = 51;
    pub const BIN_FC: i64 = 52;
    // M247 扩展：顶层变量（`LOAD_GLOBAL`）的超指令
    pub const BIN_GG: i64 = 53;
    pub const BIN_GC: i64 = 54;
    // M295：`LOAD_x a + LOAD_x b + <压一条值> + SET_ITEM` 合一
    pub const SETITEM_FF: i64 = 55;
    pub const SETITEM_GG: i64 = 56;
    /// M320：栈 [记录名, 字段名×a, 默认值×(a-b)] → 记录类型
    pub const BUILD_RECORD: i64 = 57;
    /// M322：`LOAD_x a + GET_ATTR b + CALL 0` 合一（`c` = 取属性列）
    pub const CALLM_FF: i64 = 58;
    pub const CALLM_GG: i64 = 59;
    pub const HALT: i64 = 0;
    pub const ROT_THREE: i64 = 12;
    pub const UNARY_OP: i64 = 14;
    pub const IMPORT: i64 = 31;
    pub const STORE_LAST: i64 = 38;
    pub const BUILD_CLASS: i64 = 45;
    pub const SETUP_LOOP: i64 = 34;
    pub const POP_BLOCK: i64 = 35;
    pub const BREAK_LOOP: i64 = 36;
    pub const CONTINUE_LOOP: i64 = 37;
    pub const LOOP_SETUP: i64 = 33;
    pub const DUP_TWO: i64 = 32;
    pub const SETUP_TRY: i64 = 39;
    pub const POP_TRY: i64 = 40;
    pub const THROW: i64 = 41;
    pub const CHECK_SIGNAL: i64 = 42;
    pub const MATCH_EXC: i64 = 43;
    pub const END_FINALLY: i64 = 44;
}

// ---------------------------------------------------------------------------
// 指令
// ---------------------------------------------------------------------------

#[derive(Clone, Debug)]
pub(crate) struct Instr {
    pub(crate) op: i64,
    pub(crate) a: i64,
    pub(crate) b: i64,
    pub(crate) c: i64,
    /// 源码位置（M56）。字节码里**一直带着**（每条指令是 6 个数字：
    /// `op,a,b,c,line,col`），但这里原来只解前 4 个、把位置丢了 ——
    /// 那是「宿主报错说不出哪一行」的第二个根因（第一个是 `JishiError`
    /// 没有这两个字段）。现在解出来 + 冒泡时统一填进错误。
    line: i64,
    col: i64,
}

// ---------------------------------------------------------------------------
// 代码对象 / 模块
// ---------------------------------------------------------------------------

#[derive(Clone)]
struct Code {
    name: String,
    params: Vec<String>,
    param_local: Vec<i64>,
    /// 形参种类（M25）：0=普通 1=*参数 2=**选项
    param_kind: Vec<i64>,
    param_cell: Vec<i64>,
    instrs: Vec<Instr>,
    nlocals: usize,
    /// 局部槽位 → 名字（报「找不到名字」用；M54 起才解析）。
    local_names: Vec<String>,
    cellvars: Vec<String>,
    freevars: Vec<String>,
    /// 局部槽位 → **按槽位的报错提示**（v3，R6.6）。只给「本函数赋过值、
    /// 外层也有同名变量」的槽位 —— 报「赋值前读局部」时用它替掉通用那句，
    /// 与 Python 的 `Code.local_hints` 同源（以前这份数据**不在字节码 JSON 里**，
    /// 宿主只能说通用说法，同一个错误在两处提示不同）。
    local_hints: Vec<(i64, String)>,
    /// 这段代码来自哪个源文件（M199 / E5）。空 = 模块入口文件。
    src_file: String,
    /// 该文件在「包内拼接源码」里的起始行（1 起）；0 = 不换算。
    src_start: i64,
    /// M369：参数/返回类型标注（只给 AOT 标注特化提示用，不进字节码）。
    param_annotations: Vec<String>,
    return_annotation: String,
    /// **执行期的指令数组**（M237）：`Rc<[Instr]>` 让指令循环持有**独立的**
    /// 引用计数，不借 `Module` —— 运行期加载包（`包.加载`）要追加模块，
    /// 追加就会和「循环长期借 module」冲突。有了它，追加模块时热循环不用动。
    ///
    /// `None` = 还没填（只有 `load_module` 会填，编译路径不执行）。
    instrs_rc: Option<Rc<[Instr]>>,
    /// **表基址**（M237）：这段代码所属模块的四张表在**合并后**的总表里的起点。
    /// 单模块全是 0（行为与以前逐字节相同）；运行期加载包之后包里的是非 0。
    ///
    /// 🔴 用基址而不是重写指令下表：那要一张「每条指令 a/b/c 哪个是下标」的
    /// 语义表，没人维护它 —— 漏一个就是**静默取到别的常量**。
    consts_base: usize,
    names_base: usize,
    kw_base: usize,
    codes_base: usize,
}

/// 取这段代码的指令数组（M237）：**引用计数 +1**，不借 `Module`。
///
/// 🔴 这是「运行期加载包」能做的前提：指令循环持有一个独立的 `Rc<[Instr]>`，
/// 于是即便 `Rc::make_mut(&mut self.module)` 为了追加模块而**深拷贝整个 Module**，
/// 正在跑的那份指令堆也还活着（引用计数保证的）。没有它，追加 = 让循环里的
/// `&[Instr]` 悬垂。
fn 取指令(code: &Code) -> Rc<[Instr]> {
    match &code.instrs_rc {
        Some(rc) => Rc::clone(rc),
        // 兜底：`core/` 编译路径不填缓存（它不执行），真跑到这里就现拷一份。
        None => Rc::from(code.instrs.as_slice()),
    }
}

#[derive(Clone)]
struct Module {
    consts: Vec<Val>,
    names: Vec<String>,
    kw_names: Vec<Vec<String>>,
    /// **M237**：`Rc<Code>` —— 帧里克隆一份，指令数组借那份克隆指向的堆。
    /// 这样追加模块时不会撞「循环长期借 `Module`」的借用冲突。
    codes: Vec<Rc<Code>>,
    main: usize,
    /// 源文件名（R6.3）：报错渲染要 `  ┌─ 文件:行:列`，还要**按它去读源文件**
    /// 才能画出源码行与 `^`。字节码里一直带着（payload.filename），
    /// 以前宿主没解出来 —— 于是宿主画不出源码行。
    filename: String,
}

/// 调用链上的一帧：函数名 + **它的调用点**（第几行）。
///
/// ⚠️ 口径与 Python 侧 `vm._frames_to_trace` 逐字对齐（否则同一个错误在两个
/// 执行器里回溯长得不一样）：记的是**调用点**，不是「当前执行到第几行」；
/// 最外层那个模块主帧不进链（它的「函数名」是 `<模块>`，不是用户写的函数）。
#[derive(Debug, Clone)]
pub struct TraceFrame {
    pub func: String,
    pub line: Option<i64>,
    /// 调用点的**列号**（R7.4 补）：Python 侧的调用链是
    /// `{"func", "line", "col"}` 三项，宿主以前只带前两项 ——
    /// 于是 `--json-errors` / MCP 的 `trace` 里 `col` 恒为 `null`，
    /// 同一段程序两边 JSON 对不上（沙箱对拍照出来的）。
    pub col: Option<i64>,
}

impl Module {
    /// 源文件的行（1 起）：按需从磁盘读。
    ///
    /// 📌 **为什么不把源码塞进字节码**：那会让每个 `.json` 都背上整份源码
    /// （还和源码文件本身两份、容易不同步）。报错**只在出错那一刻**读一次，
    /// 正常路径零成本。文件读不到（嵌入场景 / 文件被删）就退回「没有源码行」——
    /// 位置那一行照样打得出来。
    fn source_line(&self, line: i64) -> Option<String> {
        if line < 1 {
            return None;
        }
        let text = std::fs::read_to_string(&self.filename).ok()?;
        text.lines().nth((line - 1) as usize).map(|s| s.to_string())
    }
}

// ---------------------------------------------------------------------------
// 异常
// ---------------------------------------------------------------------------

#[derive(Debug)]
pub struct JishiError {
    pub type_name: String,
    pub message: String,
    /// 错误码（M56）：与 Node 侧 `ERROR_CODES`、Python 侧 `errors.py` 同一张表。
    /// 见 `error_code` —— **只映射能确定的**，宽泛的「异常」给不出准确的码。
    pub code: Option<String>,
    /// 出错位置（M56）。以前**完全没有行列** —— 根因有两个：
    /// ① 这个结构体只有类型名与消息两个字段；
    /// ② 反序列化时把指令里的 `line`/`col` **丢掉了**（字节码里一直带着，
    ///    `Instr` 只解了前 4 个数字）。
    /// 两处都补齐后，位置由 `execute` 在错误冒泡时统一填（`fill_error_loc`），
    /// 而不是去改几百处 `err(...)` 调用点。
    pub line: Option<i64>,
    pub col: Option<i64>,
    /// `^` 指示行的**下划线区间**（1 基、含两端）：`(起, 止)`。
    ///
    /// 缺省（`None`）时按 `(col, col)` 只画一个 `^`；多字符区间渲染成 `~^`
    /// （与 Python 侧 `errors.JishiError.render` 同形）。
    /// 2026-10-05（R7.1-d）补：以前宿主**没有**这个字段，于是「关键字粘连」
    /// 这类**多字符**下划线的错误，Rust 渲染出来比 Python 少几个 `~`。
    pub underline: Option<(i64, i64)>,
    /// 修法 / 线索提示（M56）：宿主原来**没有**这个字段（M54 记的账），
    /// 于是 Python 侧那句「你是不是想写「长度」？」在宿主上给不出来。
    pub hint: Option<String>,
    /// 「按下就能改」的替换建议 `(旧, 新)`（R7.4 补）。
    ///
    /// ⚠️ 只有**解析器**会给它（`print` → `打印` 这类英文关键字/内建的纠正），
    /// 所以它只出现在语法错上。`--json-errors` 要把它序列化成
    /// `{"old","new","line","col"}`（Python 侧 `ai.error_to_json`）——
    /// 以前宿主没这个字段，于是**同一个错两边 JSON 长度都不一样**。
    pub fix: Option<(String, String)>,
    /// 调用链（R6.3）：**从外到内**，最外层模块帧不算。
    /// 没进过函数调用就是空（那种情况 Python 侧也不印回溯块）。
    pub trace: Vec<TraceFrame>,
    /// 出错代码**所在的源文件**（M199 / E5）。
    ///
    /// 只有「本地包展开进来的函数」才有值：入口脚本里写 `甲包.算()  ← 第 4 行`
    /// 看着没问题，但真正炸的是包里那个文件的第 4 行 —— 不给文件名，
    /// 用户拿着入口脚本的行号**哪儿也找不到**（`基石数据库` 的原话）。
    /// `None` = 就是入口脚本，与以前完全一样。
    /// ⚠️ **不进 `--json-errors`**：那是与 Python/Node 的契约，加键会让对拍红。
    pub file: Option<String>,
    /// 「起因」链（M148）：**正在处理某个异常时又抛出的新异常**，把被处理的
    /// 那个挂在这里。与 Python 侧 `JishiError.cause`、Node 侧 `cause` 同一语义。
    ///
    /// 用 `Box` 而不是直接内联：链一般只有一两层，但类型是递归的，
    /// 不装箱就没有确定大小。
    pub cause: Option<Box<JishiError>>,
}

/// 类型名 → 错误码（M56）。
///
/// 与 Node 侧 `ERROR_CODES`、Python 侧 `errors.py` 是**同一张表**的事实来源。
/// 宿主只映射「能确定的」那几个：宿主把多种语义错误（找不到名字、参数个数不对、
/// 属性不存在…）都归到「异常」，那个宽泛的名字**给不出准确的码**，宁可不给。
pub(crate) fn error_code(type_name: &str) -> Option<&'static str> {
    Some(match type_name {
        "除零错误" => "E2001",
        "类型错误" => "E2002",
        "索引错误" => "E2003",
        "键错误" => "E2004",
        "值错误" => "E2005",
        "文件错误" => "E2007",
        "断言错误" => "E2008",
        // R6.2：这三个也是**运行期真会出现**的类型名（Python 侧分别是
        // `SemanticNameError` E0301 / `SemanticFuncError` E0302 /
        // `RunNotCallableError` E2006）—— 以前宿主把它们笼统写成「异常」，
        // 于是连错误码都给不出。
        // M155：「运行期错误」在 Python 侧就是 `RunError`，**一直带 E2000**
        // （`class RunError.code = "E2000"`）。宿主这张表里却没有它 ——
        // 于是 `打印(e)` 时 Python 印「错误 E2000：运行期错误（…）」、
        // 宿主印「错误（运行期错误）：…」。以前注释写的是「故意不配码」，
        // 但那个理由只对「宁可不给码也别瞎标」的内部兜底成立；
        // 用户 `抛出 运行期错误("…")` 是**正正经经的一个码**。
        "运行期错误" => "E2000",
        "输入结束" => "E2010",
        "程序被中断" => "E2100",
        T_NAME => "E0301",
        T_FUNC => "E0302",
        T_NOT_CALLABLE => "E2006",
        // M56-5：`抛出 值` 把非异常值包成「异常」（Python 侧 `RunCustomError`，E2009）。
        // ⚠️ 以前「异常」被当成**笼统**类型（找不到名字、属性不存在…都归它），
        // 给不出码是「宁可不给码也不瞎标一个」。现在那些语义错误都改成**具体**
        // 类型名（`T_NAME`/`T_FUNC`…），剩下的「异常」只有 `抛出` 的包装这一种
        // （见 `make_exception`），可以放心给 E2009。
        "异常" => "E2009",
        _ => return None,
    })
}

type JsResult<T> = Result<T, JishiError>;

/// 类型名 → **显示用的标题**（M56）。与 Python 侧 `errors.py` 的 `title` 同一张表。
///
/// 为什么不直接显示 `type_name`：那是**捕获匹配**用的标识
/// （`捕获 断言错误 为 e`），而 Python 侧的报错标题更口语 ——
/// 「断言没通过」「不能除以零」「索引越界」。宿主对齐过去，报错才长得一样。
pub fn error_title(type_name: &str) -> &str {
    match type_name {
        "除零错误" => "不能除以零",
        "断言错误" => "断言没通过",
        "值错误" => "数值不对",
        "索引错误" => "索引越界",
        "键错误" => "找不到这个键",
        // 这几个在 Python 侧 `title` 就是类型名本身（找不到这个名字 /
        // 找不到这个函数 / 这个东西不能调用 / 类型错误 / 文件错误…）
        _ => type_name,
    }
}

pub(crate) fn err(t: &str, msg: impl Into<String>) -> JishiError {
    JishiError { type_name: t.to_string(), message: msg.into(),
                 code: error_code(t).map(|s| s.to_string()),
                 line: None, col: None, underline: None, hint: None, fix: None,
                 trace: Vec::new(), cause: None, file: None }
}

/// 带提示语的报错（M56）：`hint` 会渲染成「  提示：…」那一行。
/// 带**显式错误码**的 `err_with_hint`。
///
/// 为什么要它：`error_code` 表是「按类型名反查码」，而「运行期错误」在 Rust 侧
/// 没有配码（Python 侧是 `RunError.code = "E2000"`）。四执行器对拍要求**渲染逐字
/// 一致**，所以这条错误必须自带 E2000（D77 §二）。
pub(crate) fn err_coded_hint(t: &str, code: &str, msg: impl Into<String>,
                             hint: String) -> JishiError {
    let mut e = err_with_hint(t, msg, hint);
    e.code = Some(code.to_string());
    e
}

/// `err` 的**带显式错误码**版（沙箱那几条要用）。
///
/// 📌 为什么要它：「运行期错误」在 `error_code` 表里**故意没有配码**
/// （那张表只映射能确定的类型名），而 Python 侧的 `RunError.code` 就是 `E2000`
/// —— 沙箱的「输出超限 / 超时 / 导入被拦」都是 `RunError`。所以这几条
/// **自己带上码**，与 `err_coded_hint` 是一对（一个带提示、一个不带）。
pub(crate) fn err_coded(t: &str, code: &str, msg: impl Into<String>) -> JishiError {
    let mut e = err(t, msg);
    e.code = Some(code.to_string());
    e
}

// ---------------------------------------------------------------------------
// 调试器「退出」走的是一条**专用**信号（R7.5）
// ---------------------------------------------------------------------------
/// 「调试会话退出」用的哨兵类型名。
///
/// ⚠️ **为什么不干脆用 `JishiError` 的一种普通类型**：用户按「退出」是想要
/// **立刻结束**，而不是让程序里的 `尝试/捕获` 把它接住 —— 一句 `捕获：` 就能
/// 吞掉「退出」的话，用户会觉得调试器失灵。Python 侧为此专门定义了
/// `DebugQuit(BaseException)`，并在 `_do_try` 里显式放行它（「最终」照跑、
/// 「捕获」接不住）。Rust 这边错误通道只有 `JishiError`，所以用一个
/// **不会与用户错误重名**的哨兵名打标，再由 `exec_try` / `snapshot_trace` /
/// `fill_loc` 三处显式放行 —— 放行点与 Python 侧逐条对应。
/// （名字带 `$`，用户写不出这个名字。）
pub(crate) const DEBUG_QUIT: &str = "$调试退出";

/// 造一个「调试退出」信号。
pub(crate) fn debug_quit() -> JishiError {
    err(DEBUG_QUIT, "调试会话已结束")
}

impl JishiError {
    /// 这条错误是不是「调试退出」信号。
    pub(crate) fn is_debug_quit(&self) -> bool {
        self.type_name == DEBUG_QUIT
    }
}

/// `frontend::parser::Node` → 宿主的 AST JSON（`{"类型": …, 字段…}`）。
///
/// 📌 **为什么需要它**：树遍历执行器（`walk.rs`）吃的是 **AST JSON**。`--walk`
/// 那条路是 Python 把 AST 序列化好递进来的；而**进程内**要用树遍历（调试器
/// R7.5）就得自己转一份。字段形状照 `tools/conformance.py::jsonable`
/// （dataclass → `{"类型": 类名, 字段…}`），键顺序无所谓 —— 树遍历按名字取字段。
///
/// ⚠️ `_super_ok` 也带上：Python 侧它是 `setattr` 动态挂的，`jsonable` 会把它
/// 一起序列化出来（`--ast` 的逐字节对拍就是靠这个对齐的）。
/// AST JSON → `Node`（上面那个的**反向**，M202b 加）。
///
/// 为什么需要：`--walk`（树遍历参考执行器）吃的是 AST JSON，而 `数据库` 现在是
/// 基石库层的 `.jsh` —— 它必须**先展开**再走，否则树遍历上 `导入 数据库` 直接
/// 「没有找到标准库模块」。展开器吃 `Node`，所以要先把 Json 转回来。
///
/// 口径与 `ast_node_to_json` 对称：带 `类型` 的对象 = 节点，数组 = 列表，
/// 其余标量原样。认不出的一律 `None`（调用方回落到「不展开」）。
pub(crate) fn json_to_ast_node(v: &Json) -> Option<jishi_frontend::parser::Node> {
    use jishi_frontend::parser::{Node as FNode, J as FJ};
    let Json::Obj(m) = v else { return None };
    let 类型 = match m.get("类型") {
        Some(Json::Str(s)) => s.clone(),
        _ => return None,
    };
    let mut n = FNode::new(Box::leak(类型.into_boxed_str()), 0, 0);
    n.fields.clear();
    for (k, val) in m.iter() {
        if k == "类型" {
            continue;
        }
        if k == "_super_ok" {
            if let Json::Bool(b) = val {
                n.super_ok = *b;
            }
            continue;
        }
        n.fields.push((Box::leak(k.clone().into_boxed_str()), json_to_ast_value(val)));
    }
    Some(n)
}

fn json_to_ast_value(v: &Json) -> jishi_frontend::parser::J {
    use jishi_frontend::parser::J as FJ;
    match v {
        Json::Null => FJ::Null,
        Json::Bool(b) => FJ::Bool(*b),
        Json::Int(i) => match i64::try_from(*i) {
            Ok(x) => FJ::Int(x),
            Err(_) => FJ::Big(i.to_string()),
        },
        Json::Float(f) => FJ::Float(*f),
        Json::Str(s) => FJ::Str(s.clone()),
        Json::Arr(items) => FJ::List(items.iter().map(json_to_ast_value).collect()),
        Json::Obj(_) => match json_to_ast_node(v) {
            Some(n) => FJ::Node(Box::new(n)),
            // 认不出的对象：当空节点带过去（宁可少展开，也别 panic）
            None => FJ::Null,
        },
    }
}

pub(crate) fn ast_node_to_json(n: &jishi_frontend::parser::Node) -> Json {
    let mut m = std::collections::BTreeMap::new();
    m.insert("类型".to_string(), Json::Str(n.kind.to_string()));
    for (k, v) in &n.fields {
        m.insert((*k).to_string(), ast_value_to_json(v));
    }
    if n.super_ok {
        m.insert("_super_ok".to_string(), Json::Bool(true));
    }
    Json::Obj(m)
}

fn ast_value_to_json(v: &jishi_frontend::parser::J) -> Json {
    use jishi_frontend::parser::J as FJ;
    match v {
        FJ::Null => Json::Null,
        FJ::Bool(b) => Json::Bool(*b),
        FJ::Int(i) => Json::Int(*i as i128),
        // 超出 `i64` 的整数字面量：前端留的是十进制原文。走上游同一条口径
        // （`json.rs` 把整数解析成 `i128`），再大就只能当字符串带过去
        // —— 那种字面量在语料里还没出现过。
        FJ::Big(s) => s.parse::<i128>().map(Json::Int)
            .unwrap_or_else(|_| Json::Str(s.clone())),
        FJ::Float(f) => Json::Float(*f),
        FJ::Str(s) => Json::Str(s.clone()),
        FJ::List(items) => Json::Arr(items.iter().map(ast_value_to_json).collect()),
        FJ::Node(n) => ast_node_to_json(n),
    }
}

/// 「遍历时改了容器的大小」—— 文案与提示**只有一份**（Python 侧 `errors.py` 同名
/// 常量），四个执行器逐字一致（D77 §二）。
pub(crate) const ITER_SIZE_CHANGED: &str = "遍历的过程中改了容器的大小（这次遍历没法继续了）";
pub(crate) const ITER_SIZE_CHANGED_HINT: &str =
    "要边遍历边改，就先把元素取出来（或复制一份）再遍历";

/// `输入()` 的两条说法（M151）—— 文案与提示**只有一份**（Python 侧
/// `errors.INPUT_END_*` / `INPUT_ENCODING_*` 同名，Node 侧同字面量）。
/// ⚠️ 三个宿主必须**逐字相同**，否则同一份坏输入在三个宿主上报出三样的话。
pub(crate) const INPUT_END_MESSAGE: &str = "输入已经结束，程序没有更多内容可读了";
pub(crate) const INPUT_END_HINT: &str = "交互程序要用 `尝试` + `捕获 异常 为 e` 包住输入循环，靠 e.类型 == \"输入结束\" 判断正常退出；手动结束时 Windows 按 Ctrl+Z 再回车、macOS/Linux 按 Ctrl+D";
pub(crate) const INPUT_ENCODING_MESSAGE: &str = "标准输入不是合法的 UTF-8 文本";
pub(crate) const INPUT_ENCODING_HINT: &str = "Windows 控制台默认是 GBK（代码页 936）：先 `chcp 65001` 再运行；或者改用命令行参数 / UTF-8 文件传中文";

pub(crate) fn err_with_hint(t: &str, msg: impl Into<String>, hint: String) -> JishiError {
    JishiError { type_name: t.to_string(), message: msg.into(),
                 code: error_code(t).map(|s| s.to_string()),
                 line: None, col: None, underline: None, hint: Some(hint),
                 fix: None, trace: Vec::new(), cause: None, file: None }
}

// ---------------------------------------------------------------------------
// 「你是不是想写」的候选名（M56）
// ---------------------------------------------------------------------------
//
// 为什么要**逐字复刻** Python 的 difflib：三侧的候选名必须一样 ——
// **不一致比不给候选更糟**（用户会以为另一侧是错的）。这里照 CPython 3.13 的
// `SequenceMatcher.ratio()` 与 `get_close_matches` 写了一份，由
// `tests/test_m51_consistency.py` 的四引擎对拍钉住（Node 侧是同一份算法的 JS 版）。
//
// ⚠️ 两个最容易抄错的点（都实测踩过）：
//   ① 最长公共块要用 difflib 的 **DP 版**（`j2len`），且按 `k > bestsize`
//      **严格大于**保留先遇到的。换个等价选法（暴力取最长），同长度不同起点时
//      会选出**另一个块**，递归下去 M 就不同了。
//   ② `get_close_matches` 收集的是 `(分数, 名字)` 元组，所以**同分时按名字降序**
//      —— 不是「保持名字池原序」。抄错这点，3000 组随机对拍里有 103 组
//      候选顺序不同（例：`e文` 该给 `['文本','中文']`）。
//      ⚠️ Rust 的 `String` 比较按 UTF-8 **字节**序，恰好与 Python 的**码点**序
//      一致（UTF-8 保序），所以这里能直接用 `cmp`。

/// `difflib.SequenceMatcher.ratio()`：`2*M / (len(a)+len(b))`，M = 匹配字符总数。
pub(crate) fn sequence_ratio(s1: &str, s2: &str) -> f64 {
    if s1 == s2 {
        return 1.0;
    }
    let a: Vec<char> = s1.chars().collect();
    let b: Vec<char> = s2.chars().collect();
    let n = a.len() + b.len();
    if n == 0 {
        return 1.0;                     // difflib 的 `_calculate_ratio`
    }
    if a.is_empty() || b.is_empty() {
        return 0.0;
    }
    2.0 * matching_total(&a, &b) as f64 / n as f64
}

/// `get_matching_blocks` 的 size 之和（合并相邻块不改变和，所以直接累加）。
fn matching_total(a: &[char], b: &[char]) -> usize {
    let mut b2j: HashMap<char, Vec<usize>> = HashMap::new();
    for (i, c) in b.iter().enumerate() {
        b2j.entry(*c).or_default().push(i);
    }
    let mut total = 0usize;
    let mut queue: Vec<(usize, usize, usize, usize)> = vec![(0, a.len(), 0, b.len())];
    while let Some((alo, ahi, blo, bhi)) = queue.pop() {
        let (i, j, k) = find_longest_match(a, &b2j, alo, ahi, blo, bhi);
        if k > 0 {
            total += k;
            if alo < i && blo < j {
                queue.push((alo, i, blo, j));
            }
            if i + k < ahi && j + k < bhi {
                queue.push((i + k, ahi, j + k, bhi));
            }
        }
    }
    total
}

/// 复刻 `SequenceMatcher.find_longest_match`（DP 版 `j2len`）。
fn find_longest_match(a: &[char], b2j: &HashMap<char, Vec<usize>>,
                      alo: usize, ahi: usize, blo: usize, bhi: usize)
                      -> (usize, usize, usize) {
    let (mut besti, mut bestj, mut bestsize) = (alo, blo, 0usize);
    let mut j2len: HashMap<usize, usize> = HashMap::new();
    for i in alo..ahi {
        let mut newj2len: HashMap<usize, usize> = HashMap::new();
        if let Some(js) = b2j.get(&a[i]) {
            for &j in js {
                if j < blo {
                    continue;
                }
                if j >= bhi {
                    break;
                }
                let prev = if j == 0 { 0 } else { j2len.get(&(j - 1)).copied().unwrap_or(0) };
                let k = prev + 1;
                newj2len.insert(j, k);
                if k > bestsize {       // ⚠️ 严格大于 = 并列取先遇到的
                    besti = i - k + 1;
                    bestj = j - k + 1;
                    bestsize = k;
                }
            }
        }
        j2len = newj2len;
    }
    (besti, bestj, bestsize)
}

/// `difflib.get_close_matches(word, pool, n, cutoff)` 的等价实现。
pub(crate) fn close_matches(word: &str, pool: &[String], n: usize, cutoff: f64) -> Vec<String> {
    let mut hits: Vec<(f64, String)> = Vec::new();
    for x in pool {
        let r = sequence_ratio(x, word);
        if r >= cutoff {
            hits.push((r, x.clone()));
        }
    }
    // 元组降序：分数降，**同分时名字降**（difflib 收集的是 (分数, 名字)）
    hits.sort_by(|p, q| {
        q.0.partial_cmp(&p.0).unwrap_or(std::cmp::Ordering::Equal)
            .then_with(|| q.1.cmp(&p.1))
    });
    hits.into_iter().take(n).map(|(_, x)| x).collect()
}

/// 名字池里全是中文标识符，用英文名一般是「从 Python 抄来的」。
fn py_name_hint(name: &str) -> Option<&'static str> {
    Some(match name {
        "True" => "基石里布尔值写「真」，不是 Python 的 True",
        "False" => "基石里布尔值写「假」，不是 Python 的 False",
        "None" => "基石里空值写「空」，不是 Python 的 None",
        "null" => "基石里空值写「空」，不是 null",
        _ => return None,
    })
}

/// 「找不到名字」的提示语（M56）。算不出候选就给 None（那就只报错、不带提示）。
///
/// ⚠️ 与 Python 侧 `runtime.lookup_name` 同一顺序：**先查英文名对照表**
/// （那是确定的、比模糊候选更有用），再算相近候选。
pub(crate) fn name_hint(name: &str, pool: &[String]) -> Option<String> {
    if let Some(h) = py_name_hint(name) {
        return Some(h.to_string());
    }
    let matches = close_matches(name, pool, 3, 0.5);
    if matches.is_empty() {
        return None;
    }
    Some(format!("你是不是想写「{}」？", matches.join("」或「")))
}

// 循环信号
#[derive(Debug)]
enum Signal { Break, Continue }

// ---------------------------------------------------------------------------
// 帧
// ---------------------------------------------------------------------------

struct Frame {
    code_idx: usize,
    ip: usize,
    base: usize,
    /// **本帧是在哪被调用的**（R6.3）—— 调用链要的就是这个，不是「当前跑到哪」。
    /// 主帧没有调用点（`None`），它也不进链。
    call_line: Option<i64>,
    call_col: Option<i64>,
    /// **这帧进不进调用链**（D74 §三收口）：只有**直接函数调用**（`f()` 那种，
    /// 被调用值就是裸函数）才进；`实例.方法()` / 类实例化（`初始化`）/ 内建回调
    /// 都**不进** —— 与 Python 侧 `_eval_call` 的口径一致（只有 `UserFunction`
    /// 直接调用才 `append` 到 `_call_stack`，方法走 `UserFunction.__call__` 不动栈）。
    in_trace: bool,
    locals: Vec<Val>,
    /// 局部槽「赋过值没有」（M54）。
    ///
    /// ⚠️ 为什么不能用 `Val::None_` 当哨兵（Python 侧用 `_UNSET` 就是这个道理）：
    /// 基石里 `空` 是**合法值**，读一个尚未赋值的局部变量与读一个真的 `空`
    /// 必须分得开。Rust 侧原先不分，于是
    /// `函数 外(): 如果 假: 令 y = 1  返回 y` 在 Python 上报 E0301、
    /// 在 Rust 上**静默给出 `空`** —— 那是「不报错的错答案」，比报错难查一百倍。
    locals_set: Vec<bool>,
    /// 本帧的单元表 = `[cellvars… , freevars…]`（共享，见 `JCell`）。
    /// **M333**：只放 `cellvars` 这一段（本帧自有）；`freevars` 走 `free`，
    /// 与 `Func` 共享同一份 `Rc<Vec>` —— 不再每次调用逐项 clone。
    cells: Vec<JCell>,
    /// 本帧的 `cellvars` 个数 = `cells` 的长度；`free` 里的下标要减去它。
    own: usize,
    /// 闭包带来的 `freevars` 单元（与 `Func.cells` 共享，`Rc` 克隆零分配）。
    free: Rc<Vec<JCell>>,
    /// (记录时的栈深, 继续目标, 中断目标, 登记序号)
    loops: Vec<(usize, i64, i64, i64)>,
    handlers: Vec<Handler>,
    /// 「正在处理的异常」（M148）：`(异常值, 捕获区左界, 右界)`。
    ///
    /// 判有效性只看 ip（`左界 <= ip < 右界`），**不需要压栈/弹栈指令**；
    /// 压之前会把不包含新捕获入口的旧条目剪掉，长度最多等于嵌套深度。
    /// 与 Python `_Frame.handled`、C 侧 `JsFrame.handled` 同一套。
    handled: Vec<(Val, i64, i64)>,
    /// 被 finally 挂起的返回值（`返回` 落在 try 块里时用）。
    /// 对齐 Python 侧 `_Frame.pending_return`。
    pending_return: Option<Val>,
    /// 块栈登记序号：越大越内层。信号分发时用来判断
    /// 「最近的循环」和「最近的 try」谁更深。
    block_seq: i64,
    /// 实参绑定的**临时缓冲**（M163）。
    ///
    /// 以前 `bind_params` 每次都 `vec![None; nparams]` —— **一次函数调用一次堆分配**，
    /// 哪怕函数只有一个参数、哪怕实参一个都不缺。帧池复用后这块容量一直在，
    /// `clear` + `resize` 不重新分配 ⇒ 一次调用**零分配**。
    ///
    /// 📌 改动前实测：一次基石函数调用约 **400 ns**（纯循环迭代是 98 ns），
    /// CPython 约 50~80 ns。这 400 ns 里「一次 Vec 分配」是能直接指认的一笔。
    bind_buf: Vec<Option<Val>>,
}

impl Frame {
    /// 空帧 —— **帧池**里取不到旧帧时用它起头（见 `VM::pool`）。
    fn blank() -> Frame {
        Frame {
            code_idx: 0, ip: 0, base: 0,
            call_line: None, call_col: None,
            in_trace: false,
            locals: Vec::new(), locals_set: Vec::new(), cells: Vec::new(),
            own: 0, free: Rc::new(Vec::new()),
            loops: Vec::new(), handlers: Vec::new(), handled: Vec::new(),
            pending_return: None, block_seq: 0,
            bind_buf: Vec::new(),
        }
    }
}

#[derive(Clone)]
struct Handler {
    catch_ip: i64,
    finally_ip: i64,
    sp: usize,
    seq: i64,
    /// 捕获区右边界（M148）：整条 `尝试` 语句结束的位置（编译器写在
    /// `SETUP_TRY` 的 c 上）。`catch_ip <= ip < region_end` ⇒ 本帧此刻正在
    /// 处理这次捕获到的异常。与 Python `_Handler.region_end` 同一个字段。
    region_end: i64,
}

// ---------------------------------------------------------------------------
// 虚拟机
// ---------------------------------------------------------------------------

/// M356：单个数值调用点的单态缓存项。
#[cfg(feature = "jit")]
struct 数值调用缓存项 {
    键: u64,
    函数地址: usize,
    代码号: usize,
    已编: std::rc::Rc<crate::codegen::已编函数>,
}

#[cfg(feature = "jit")]
impl 数值调用缓存项 {
    fn 速算(&self, f: &Rc<Func>, 键: u64) -> bool {
        self.键 == 键
            && self.代码号 == f.code_idx
            && self.函数地址 == std::rc::Rc::as_ptr(f) as usize
            && f.defaults.is_none()
            && f.cells.is_empty()
    }
}

pub struct VM {
    /// ⚠️ `Rc` 而不是裸 `Module`：`execute_frame` 每次进帧都要长期借用指令数组
    /// （循环体里到处是 `&mut self` 的方法调用，直接借 `self.module` 会打架）。
    /// 以前那里的做法是**克隆整个指令数组** —— 每次调用一次堆分配 + 拷贝。
    module: Rc<Module>,
    /// 全局变量表：**按名字下标索引**（`ins.a` 就是 `module.names` 的下标）。
    ///
    /// ⚠️ 以前这里是 `HashMap<String, Val>`，而且每次 `LOAD_GLOBAL` 还先
    /// `names[a].clone()`（**分配一个 String**）再哈希查找。实测（n=500000 的
    /// `当` 循环）：同样的逻辑写在**模块级**（走这里）要 **198ms**，
    /// 放进函数内（走局部变量槽位）只要 **91ms** —— 而 C VM 两者一样
    /// （26 vs 28ms，它的 `globals` 本来就是 `JVal *globals` 数组）。
    /// 差的就是这一处：**HashMap + String 分配 vs 一次数组索引**。
    ///
    /// `None` = 这个名字**没有定义**（读它要报「找不到名字」）。内建在加载时
    /// 一次性铺进去（见 `init_globals`）。
    globals: Vec<Option<Val>>,
    /// **帧池**：帧弹出时回收，下次调用复用它的 `locals` / `locals_set`
    /// 的**容量**（这两个 Vec 每次调用都要分配一次，是「函数调用密集」场景里
    /// 比 C VM 慢的那部分）。
    ///
    /// ⚠️ 只复用**容量**、不留值：`pop_frame` 里把内容清空（见它的注释）。
    /// 池子大小 = 这棵调用树的最大帧深，有界。
    pool: Vec<Frame>,
    /// **全部内建的名字**（加载时建一次）。
    ///
    /// 报错路径要它：「找不到名字」的候选提示，池子不只是「本文件里出现过的
    /// 名字」，还包括**全部内建** —— `打印(长渡([1]))` 里根本没出现「长度」，
    /// 但提示要说「你是不是想写「长度」？」。内建全铺进池子才做得到
    /// （曾经 C VM 那套宿主桥接也是这么做的，那份代码 M287 已删）。
    /// ⚠️ 我第一版只拿「`names` 里已定义的槽位」当池子，于是**候选提示没了**
    /// —— 被 `test_m51_consistency.py` 的「宿主也给候选名」抓住。
    builtin_names: Vec<String>,
    stack: Vec<Val>,
    frames: Vec<Frame>,
    /// **实参复用缓冲**（M179）：`CALL` 每次把实参拷进来，用完还回来。
    ///
    /// 以前是 `self.stack[..].to_vec()` —— 每次调用一次 malloc + 一次 free。
    /// 递归场景每次调用实测 266 ns（同机 CPython 约 80 ns），这一对堆操作
    /// 占其中一成多。缓冲容量温了之后就是**零分配**。
    ///
    /// ⚠️ 用完必须还（`self.arg_buf = 参`）：不还只是慢一点，**不会错** ——
    /// 所以报错路径上丢了它也不算 bug，热路径都还了。
    arg_buf: Vec<Val>,
    /// M335：本次执行一份的模块实例缓存 —— `$造模块` 造出来的基石库模块
    /// （包内与脚本里 `导入 数据库` 共用同一张句柄表）与宿主层 IMPORT 的模块。
    /// 两份分开，免得同名本地包 / 宿主模块 / 基石库模块撞成一份。
    基石库模块缓存: HashMap<String, Val>,
    宿主模块缓存: HashMap<String, Val>,
    /// **属性访问的内联缓存**（M295）：按「指令点」直接映射，单路。
    ///
    /// 为什么需要：`实例.方法()` 每次都要**两趟哈希**（先查实例字段表、未命中
    /// 再查类方法表）+ 两次 `RefCell` 借用。而同一行代码在循环里读到的几乎总是
    /// 同一个实例的同一个属性 —— 缓存的正是这件事。
    ///
    /// 校验三件（任一不符就回落到原来的慢路径，**不猜**）：
    /// ① 实例身份号相同（`Instance::id`，M327 起不再用 `Rc` 地址 —— 地址会被
    /// 复用，新实例的版本号又可能撞回来，三件全过却读到上一个实例的旧值）；
    /// ② 类 id 相同；③ 实例的字段版本号没变（`Instance::版本`，任何 `set_attr`
    /// 都会 +1），而且类的 `class_vars` 是空的（一旦有类变量，「类变量优先于
    /// 方法」这条规则就可能改变结果）。
    attr_cache: Vec<Option<属性缓存项>>,
    /// M357：内建方法绑定缓存（1024 直映；见 `方法缓存项`）。
    方法缓存: Vec<Option<方法缓存项>>,
    /// M357：活迭代器对象池（`遍历 文本/列表` 每轮不再新建 `Rc<RefCell<…>>`）。
    str迭代池: Vec<Rc<RefCell<StrIter>>>,
    list迭代池: Vec<Rc<RefCell<ListIter>>>,
    /// **M322**：共享的「空单元表」—— `pop_frame` 回收帧时把 `free` 指回它
    /// （原来是 `Rc::new(Vec::new())`，**每次调用一次堆分配**）。空表不可变、
    /// 只当「没有 freevars」的占位用。
    空单元: Rc<Vec<JCell>>,
    last_value: Val,
    output: String,
    /// 错误流缓冲（目前只有 `测试.汇总` 往里写；见 `write_stderr`）。
    output_err: String,
    /// stdout 上限（字符数；沙箱用，`None` = 不限）。见 `write_output`。
    output_limit: Option<usize>,
    /// **是否边跑边把输出写到终端**（M150，默认 `false`）。
    ///
    /// 以前只有 `output` 这一个缓冲，`run.rs` 在程序**结束后**才
    /// `print!("{}", get_output(&vm))` —— 于是脚本模式根本写不了交互程序：
    /// `打印("请输入")` 加上 `输入()` 会一直等到进程退出才显示提示语
    /// （真实项目撞出来的头号问题，见 0.2.10 的 M150）。
    ///
    /// 为什么是**开关**而不是「一律直写」：有三条路必须继续「只捕获」——
    /// ① `--json-result` / `--sandbox`（输出要塞进 JSON 的 `stdout` 字段）；
    /// ② DAP（stdio 是协议通道，多写一个字节就毁协议）；
    /// ③ 库调用方（测试、`系统.执行` 之类要的是返回值）。
    /// 所以默认关，只有「CLI 直接跑一个文件」这条路打开。
    stream_output: bool,
    /// 上一次写入把上限撑爆了 —— 由 `execute_frame` 在**下一条指令前**抛错。
    output_overflow: bool,
    /// **执行步数上限**（R8.1；`u64::MAX` = 不限）—— **只在 `budget` 特征下存在**。
    ///
    /// 为什么要它：playground 在 **wasm** 里跑，而 wasm 上**没有线程** ——
    /// `sandbox.rs` 那套「另起线程 + `recv_timeout`」的超时用不了（`std::thread`
    /// 在 `wasm32-unknown-unknown` 上会 panic）。于是改成**数回跳**：
    /// 与「到点真 kill」同一精神，只是单位从「墙上时间」换成「转了多少圈」。
    ///
    /// ⚠️ **这是宿主限额、不是语言语义**；而且**默认（原生）不编译进来** ——
    /// 开了它指令循环的回跳处要多一次判断（实测循环密集负载 **+6%**），
    /// 原生宿主不需要付这个钱（那边有线程超时）。
    #[cfg(feature = "budget")]
    step_limit: u64,
    /// 已记的步数（= 回跳次数）。
    #[cfg(feature = "budget")]
    steps: u64,
    /// M180：JIT 的状态（热度计数 / 编好的循环 / 开关）。
    ///
    /// 关掉 `jit` 特征时这个字段**整个不存在** —— wasm 那边 `default-features = false`，
    /// 于是一个字节的发射器都不会进 wasm 包。
    #[cfg(feature = "jit")]
    jit: crate::jit::状态,
    /// M349：VM 剖面（**只在 `vmprofile` 特征下存在**；默认 release 没有这个字段）。
    #[cfg(feature = "vmprofile")]
    prof: Option<crate::vmprof::Profiler>,
    /// M351：IR 单步执行模式（仅 `JISHI_IR=1` 时打开；默认恒为 false）。
    ir_单步: bool,
    ir_已走: bool,
    /// M352：反馈采集器（默认 `None`；仅 `JISHI_FEEDBACK_OUT` 或 `JISHI_FEEDBACK=1` 时创建）。
    feedback: Option<Box<crate::feedback::采集器>>,
    /// M362：`jishi 剖析` 剖面器（默认 `None`；只有 CLI `剖析`/`--剖析` 打开）。
    剖面: Option<Box<crate::profiler::剖析器>>,
    /// M352：字节码摘要（`.jip` 键绑定；请求采集/载入时由加载入口计算）。
    bytecode_sha256: String,
    /// M352：`JISHI_FEEDBACK_IN` 读入并通过校验的档案（M352 只装载校验，M356 起消费）。
    loaded_feedback: Option<crate::feedback::档案>,
    /// M353：Tier 1 基线整函数 JIT（热度 / 已编 / 封存；`--不用jit`/`JISHI_JIT=0` 一并关）。
    #[cfg(feature = "jit")]
    tier1: crate::codegen::状态,
    /// M356：Tier 2 数值函数调用点的**单态直调缓存**（键=调用点，校验函数身份；
    /// 多态/换目标即未命中 → 走通用路径，不缓存错误结果）。
    #[cfg(feature = "jit")]
    t2缓存: Vec<Option<数值调用缓存项>>,
    /// M354：`--aot <产物>` 校验通过后装载的 AOT 函数（`None` = 无 / 禁用 / 校验失败回退）。
    aot: Option<Box<crate::aot::已装载>>,
}

#[cfg(feature = "vmprofile")]
impl Drop for VM {
    fn drop(&mut self) {
        if let Some(p) = self.prof.take() {
            p.finish();
        }
    }
}

/// M362：把 Tier 2 / AOT-PGO 的全局守卫号还原成 `(原因, 行, 列)`（去优化报告用）。
#[cfg(feature = "jit")]
fn 守卫原因(
    cf: &crate::codegen::已编函数,
    module: &Module,
    code_idx: usize,
    g: u64,
) -> (String, Option<i64>, Option<i64>) {
    if let Some(d) = cf.守卫描述(g as u32) {
        let (行, 列) = crate::diag::状态定位(module, code_idx, d.状态)
            .map(|(_, l, c)| (Some(l), Some(c)))
            .unwrap_or((None, None));
        (d.种类.to_string(), 行, 列)
    } else {
        (format!("守卫#{g}"), None, None)
    }
}

/// 建全局表：长度 = 名字个数，**内建按名字预填**，其余留 `None`。
/// 顺带给出「全部内建名」（报错路径的候选池用，见 `builtin_names`）。
///
/// 内建按 names 顺序预铺 —— Python VM 也是同一套形状（那边是把内建铺进
/// `globals` 字典），两个宿主的全局表就同构了。
fn init_globals(module: &Module) -> (Vec<Option<Val>>, Vec<String>) {
    let builtins = new_builtins();
    let names = builtins.keys().cloned().collect();
    let slots = module.names.iter().map(|n| builtins.get(n).cloned()).collect();
    (slots, names)
}

impl VM {
    pub fn new(module: Module) -> Self {
        let (globals, builtin_names) = init_globals(&module);
        #[cfg(feature = "vmprofile")]
        let prof = crate::vmprof::按环境建造(
            module.codes.iter().map(|c| c.name.clone()).collect());
        VM {
            module: Rc::new(module),
            globals,
            pool: Vec::new(),
            builtin_names,
            stack: Vec::new(),
            frames: Vec::new(),
            arg_buf: Vec::new(),
            基石库模块缓存: HashMap::new(),
            宿主模块缓存: HashMap::new(),
            attr_cache: (0..属性缓存槽数).map(|_| None).collect(),
            方法缓存: (0..1024).map(|_| None).collect(),
            str迭代池: Vec::new(),
            list迭代池: Vec::new(),
            空单元: Rc::new(Vec::new()),
            last_value: Val::None_,
            output: String::new(),
            output_err: String::new(),
            output_limit: None,
            stream_output: false,
            output_overflow: false,
            #[cfg(feature = "budget")]
            step_limit: u64::MAX,
            #[cfg(feature = "budget")]
            steps: 0,
            #[cfg(feature = "jit")]
            jit: crate::jit::状态::new(),
            #[cfg(feature = "vmprofile")]
            prof,
            ir_单步: false,
            ir_已走: false,
            feedback: crate::feedback::按环境造采集器().map(Box::new),
            剖面: None,
            bytecode_sha256: String::new(),
            loaded_feedback: None,
            #[cfg(feature = "jit")]
            tier1: crate::codegen::状态::新(),
            #[cfg(feature = "jit")]
            t2缓存: (0..64).map(|_| None).collect(),
            aot: None,
        }
    }

    /// 运行时开关 JIT（`--不用jit`）。
    ///
    /// 关掉之后**已经编好的也不再进** —— 判据靠它做「同一条脚本、同一个进程、
    /// 只差这一个开关」的 A/B，那份对比才说明问题。
    #[cfg(feature = "jit")]
    pub fn 设jit(&mut self, 开: bool) {
        self.jit.设开(开);
        self.tier1.设开(开);
    }

    /// M362：打开 `jishi 剖析` 剖面（默认关闭；由 CLI `剖析`/`--剖析` 调）。
    pub fn 开启剖析(&mut self, 选项: crate::profiler::选项) {
        let 名们: Vec<String> = self.module.codes.iter().map(|c| c.name.clone()).collect();
        let 脚名 = self.module.filename.clone();
        self.剖面 = Some(Box::new(crate::profiler::剖析器::新(&脚名, 名们, 选项)));
        crate::profiler::设分配计数(true);
    }

    /// M362：剖面是否开着（给主循环/缓存钩子做快速判断）。
    #[inline]
    pub fn 剖析开着(&self) -> bool {
        self.剖面.is_some()
    }

    /// M362：生成剖析报告（把剖面器收尾采样后渲染为中文文本或 JSON）。
    /// 调用后剖面关闭、类别分配计数停止；不改程序输出与退出码。
    pub fn 生成剖析报告(&mut self) -> String {
        crate::profiler::设分配计数(false);
        let Some(mut p) = self.剖面.take() else {
            return String::new();
        };
        p.设档案摘要(self.loaded_feedback.as_ref().map(crate::profiler::摘要自档案));
        let 文 = p.报告(&self.module);
        文
    }

    #[inline]
    fn 记去优化(&mut self, 函数: &str, 原因: &str, 行: Option<i64>, 列: Option<i64>) {
        if let Some(p) = self.剖面.as_mut() {
            p.记录去优化(函数, 原因, 行, 列);
        }
    }

    /// M354：装入已校验的 AOT 产物（`None` = 不启用）。
    pub(crate) fn 设aot(&mut self, a: Option<Box<crate::aot::已装载>>) {
        self.aot = a;
    }

    /// 运行时模块只读借用（AOT 装载同构校验用）。
    pub(crate) fn 模块只读(&self) -> &Module {
        &self.module
    }

    /// M354：尝试用 AOT 产物的编译码跑纯函数。`None` = 无此函数 / 去优化交回后续路径。
    #[cfg(feature = "jit")]
    fn 试aot(&mut self, f: &Rc<Func>, 实参: &[Val]) -> Option<Val> {
        if self.aot.is_none() {
            return None;
        }
        if f.defaults.is_some() || !f.cells.is_empty() {
            return None;
        }
        let 模块 = Rc::clone(&self.module);
        let code = 模块.codes.get(f.code_idx)?;
        if 实参.len() != code.params.len() {
            return None;
        }
        if code.param_kind.iter().any(|k| *k != 0) || code.param_cell.iter().any(|c| *c >= 0) {
            return None;
        }
        if code.nlocals < code.params.len() {
            return None;
        }
        // M360：PGO 数值特化码优先（带守卫；守卫失败返回 None 再走基线 AOT/解释器）
        let 数值 = self.aot.as_ref().and_then(|a| a.取数值(f.code_idx));
        if let Some(ncf) = 数值 {
            if let Some(v) = self.tier1.试跑数值任意(&ncf, &模块, 实参, f.code_idx) {
                return Some(v);
            }
            {
                let g = self.tier1.上次守卫();
                let (因, 行, 列) = 守卫原因(&ncf, &模块, f.code_idx, g);
                self.记去优化(&f.name, &因, 行, 列);
            }
            // M361：调试口径把去优化状态经状态表/栈映射还原到源码行（只诊断）
            if self.jit.调试么() {
                let g = self.tier1.上次守卫();
                if let Some(d) = ncf.守卫描述(g as u32) {
                    let 位 = match crate::diag::状态定位(&模块, f.code_idx, d.状态) {
                        Some((pc, 行, 列)) => format!(" 源PC={pc} 行={行} 列={列}"),
                        None => String::new(),
                    };
                    eprintln!(
                        "[jit] aot 数值特化 去优化：守卫#{g} 状态#{} 种类={}{}",
                        d.状态, d.种类, 位
                    );
                } else {
                    eprintln!("[jit] aot 数值特化 去优化：守卫#{g}");
                }
            }
        }
        let cf = self.aot.as_ref()?.取函数(f.code_idx)?;
        self.tier1.试跑任意(&cf, &模块, &self.globals, 实参, f.code_idx)
    }

    /// 这个 VM 编了几个循环（判据 / 统计用）。
    #[cfg(feature = "jit")]
    pub fn jit已编数(&self) -> usize {
        self.jit.已编数()
    }

    pub fn run(&mut self) -> Result<(), JishiError> {
        // M352：读入并校验 `JISHI_FEEDBACK_IN`（失败只 stderr 一行，按无档案处理）
        crate::feedback::启动准备(self);
        // M351：旁路 IR dump（不改 stdout/stderr/退出码；默认不触发）
        crate::ir::可能写转储(&self.module);
        if crate::ir::要IR() {
            // IR 解释器不用 JIT（否则 JIT 会在一步里跑完整个循环，绕开 IR 的逐条校验）
            #[cfg(feature = "jit")]
            self.jit.设开(false);
            let main_idx = self.module.main;
            self.建主帧(main_idx);
            let r = crate::ir::eval::执行(self);
            if r.is_ok() {
                crate::feedback::收尾(self);
            }
            return r;
        }
        let main_idx = self.module.main;
        self.建主帧(main_idx);
        // ⚠️ **主程序必须跑到底**（`execute(None)`）。`跑入口` 用的是
        // `execute(Some(fi))`（跑到那一帧返回就交回调用者）—— 那是给
        // 「运行期加载包」用的。两者不能混：混了之后主程序里「异常被捕获后
        // 继续执行」的那部分会被提前截断（M237 踩过，`test_m80_walk_exceptions` 抓到）。
        let r = self.execute(None);
        if r.is_ok() {
            crate::feedback::收尾(self);
        }
        r
    }

    /// M351：IR 解释器的单步入口 —— 只执行当前帧的一条字节码指令就返回。
    /// 语义仍由 `execute_frame` 的现有实现执行（不重写第二套语义）；IR 层负责
    /// 校验 CFG/栈高/后继/状态表。
    pub(crate) fn ir单步(&mut self, start_fi: usize) -> Result<Flow, JishiError> {
        if start_fi >= self.frames.len() {
            return Ok(Flow::Return);
        }
        self.ir_单步 = true;
        self.ir_已走 = false;
        let r = self.execute_frame(start_fi);
        self.ir_单步 = false;
        self.ir_已走 = false;
        r
    }

    /// 跑指定代码块（M237：运行期加载包跑的是**包的主代码**，不是本模块的）。
    ///
    /// ⚠️ 与原来 `run` 的唯一区别就是 `main_idx` 由调用方给。用 `execute(Some(fi))`
    /// 而不是 `execute(None)` —— 后者会一路跑到**所有帧都空**（把正在跑的主程序
    /// 外层也带走），而这里必须「跑到包的 main 返回就交回调用者」。
    pub(crate) fn 跑入口(&mut self, main_idx: usize) -> Result<(), JishiError> {
        let fi = self.建主帧(main_idx);
        self.execute(Some(fi))
    }

    /// 按代码块号建一个「模块级帧」并压栈，返回它的帧下标。
    fn 建主帧(&mut self, main_idx: usize) -> usize {
        let main = &self.module.codes[main_idx];
        let nlocals = main.nlocals;
        // M333：单元表拆成「自有 cellvars」+「共享 freevars」两段。
        // 主帧是最外层，理论上 `freevars` 为空；万一非空，也给独立单元（与原行为等价）。
        let own_n = main.cellvars.len();
        let free_n = main.freevars.len();
        let frame = Frame {
            code_idx: main_idx,
            ip: 0,
            base: 0,
            call_line: None,        // 模块主帧没有调用点（也不进调用链）
            call_col: None,
            in_trace: false,        // 主帧本就不进链（snapshot_trace 跳过 frames[0]）
            locals: vec![Val::None_; nlocals],
            // 模块级帧没有形参，所有槽都算「没赋过值」（首次 `STORE_FAST` / `LOOP_SETUP` 才置位）
            locals_set: vec![false; nlocals],
            cells: new_cells(own_n),
            own: own_n,
            free: Rc::new(new_cells(free_n)),
            loops: Vec::new(),
            handlers: Vec::new(),
            handled: Vec::new(),
            pending_return: None,
            block_seq: 0,
            bind_buf: Vec::new(),
        };
        let fi = self.frames.len();
        self.frames.push(frame);
        if let Some(p) = self.剖面.as_mut() {
            p.进入(main_idx, false, self.frames.len());
        }
        fi
    }

    /// **M237**：把一个模块编进本 VM（追加四张表 + 铺全局槽位），返回它的 main 下标。
    ///
    /// 🔴 为什么必须「编进来」而不是另起一个 VM：函数对象里的常量/名字下标都是
    /// **相对本模块**的，搬过去就取错（M145 老坑）。
    ///
    /// ⚠️ `Rc::make_mut` 在引用计数 >1 时会**深拷贝整个 Module** —— 这正是可接受
    /// 的做法：正在跑的指令循环持有独立的 `Rc<[Instr]>`，深拷贝只是给它 +1，
    /// 旧指令堆因此活着。加载包是罕见操作，一次深拷贝不值一提。
    pub(crate) fn 追加模块(&mut self, 新: Module) -> usize {
        let builtins = new_builtins();
        let 新码名们: Vec<String> = 新.codes.iter().map(|c| c.name.clone()).collect();
        let 主 = Rc::make_mut(&mut self.module);
        let cb = 主.consts.len();
        主.consts.extend(新.consts);
        let nb = 主.names.len();
        主.names.extend(新.names.iter().cloned());
        let kb = 主.kw_names.len();
        主.kw_names.extend(新.kw_names);
        let gb = 主.codes.len();
        for 一 in 新.codes {
            let mut 码 = 一;
            {
                let c = Rc::make_mut(&mut 码);
                c.consts_base = cb;
                c.names_base = nb;
                c.kw_base = kb;
                c.codes_base = gb;
            }
            主.codes.push(码);
        }
        if let Some(p) = self.剖面.as_mut() {
            p.加代码们(新码名们);
        }
        // 全局槽位：新模块的 names 追加在后面（`LOAD_GLOBAL` 用 `ins.a` 当槽位）
        self.globals.extend(新.names.iter().map(|n| builtins.get(n).cloned()));
        gb + 新.main
    }

    fn execute(&mut self, stop_at: Option<usize>) -> Result<(), JishiError> {
        // 帧深（stop_at 用帧索引简化）
        loop {
            if self.frames.is_empty() {
                return Ok(());
            }
            let fi = self.frames.len() - 1;
            let result = self.execute_frame(fi);
            match result {
                Ok(Flow::Return) => {
                    // 正常弹帧，继续外层
                    self.pop_frame();
                    if Some(fi) == stop_at { return Ok(()); }
                }
                Ok(Flow::Call) => {
                    // 帧已在 CALL 里压好，什么都不做、继续循环即可。
                    // （这条分支以前不存在，导致新帧被 pop 掉。）
                }
                Ok(Flow::Step) => {
                    // M351：单步模式只由 `ir::eval` 驱动；正常 `execute` 不会走到这里。
                }
                Ok(Flow::Halt) => {
                    self.pop_frame();
                    return Ok(());
                }
                Ok(Flow::Error(mut e)) => {
                    // 异常分发
                    // 🔴 M163：报错定位要用**当前最内层帧**，不能再用 `fi` ——
                    // 函数调用内部化之后，`execute_frame` 可能已经跑到很深的帧
                    // 才报错，而 `fi` 还停在「进这个函数时的帧」上。
                    let 出错帧 = self.frames.len().saturating_sub(1);
                    self.fill_error_loc(&mut e, 出错帧);
                    // 拍调用链的时机与 Python 侧一样：**错误第一次冒出来那一刻**
                    // （再往外抛的路上帧早就被弹干净了）。见 `snapshot_trace`。
                    self.snapshot_trace(&mut e);
                    if !self.dispatch_exception(&e, stop_at)? {
                        return Err(e);
                    }
                }
                Ok(Flow::Signal(s)) => {
                    if !self.dispatch_signal(s, stop_at)? {
                        return Err(err("运行期错误", "中断/继续没有对应的循环"));
                    }
                }
                Err(mut e) => {
                    // 出错（除零、类型不符、`抛出`…）也要走异常分发去找捕获/最终。
                    // 以前这里直接 `return Err(e)`，于是 try/捕获/最终 对「内置错误»
                    // 完全失效——只有 Flow::Error 才分发，而那个变体根本没人构造。
                    //
                    // M56：出错的**位置**在这里统一补 —— 不必去动几百处 `err(...)`
                    // 调用点（内建与标准库也不知道自己在第几行）。
                    let 出错帧 = self.frames.len().saturating_sub(1);
                    self.fill_error_loc(&mut e, 出错帧);
                    // 拍调用链的时机与 Python 侧一样：**错误第一次冒出来那一刻**
                    // （再往外抛的路上帧早就被弹干净了）。见 `snapshot_trace`。
                    self.snapshot_trace(&mut e);
                    if !self.dispatch_exception(&e, stop_at)? {
                        return Err(e);
                    }
                }
            }
        }
    }

    /// 给错误补上「出错位置」（M56）。
    ///
    /// 取「当前帧正跑到的那条指令」的 `line`/`col`（主循环每步把 `ip` 写回帧，
    /// 见 `execute_frame`）。**只填还没填的** —— 内层若已给出更准的位置，
    /// 不要被外层覆盖。
    fn fill_error_loc(&self, e: &mut JishiError, fi: usize) {
        let Some(frame) = self.frames.get(fi) else { return };
        let Some(code) = self.module.codes.get(frame.code_idx) else { return };
        if e.line.is_none() {
            let Some(ins) = code.instrs.get(frame.ip) else { return };
            e.line = Some(ins.line);
            e.col = Some(ins.col);
        }
        // M199 / E5：包内函数的行号是「该包拼接源码」的行号，入口脚本里不存在。
        // 换算回文件内行号，并把文件名挂上去；`file.is_none()` 挡住重复换算
        // （同一个错误会在多层帧上各 fill 一次）。
        if e.file.is_none() && !code.src_file.is_empty() && code.src_start > 0 {
            if let Some(l) = e.line {
                e.line = Some(l - code.src_start + 1);
            }
            e.file = Some(code.src_file.clone());
        }
    }

    /// 把当前帧栈拍成调用链（只拍一次；已经有链就不动）。
    ///
    /// ⚠️ 口径照 Python 的 `vm._frames_to_trace`：
    /// * **跳过 frames[0]**（模块主帧 —— 它的名字是 `<模块>`，不是用户写的函数）；
    /// * **跳过 `in_trace == false` 的帧**（方法 / 类实例化 / 内建回调）——
    ///   D74 §三收口，对齐 Python 侧「只有直接函数调用进 `_call_stack`」；
    /// * 每帧记「函数名 + **它的调用点**」（`call_line`），不是「当前跑到第几行」；
    /// * 匿名函数（`函数(x)：…` 脱糖出来的）的 code 名以 `<` 开头，
    ///   报错里显示成「匿名函数」更好认。
    fn snapshot_trace(&self, e: &mut JishiError) {
        if !e.trace.is_empty() {
            return;
        }
        let mut chain = Vec::new();
        // 🔴 `call_line` 是「**调用者**在第几行调的这个函数」，所以换算来源文件
        //    要看外层帧的 code —— 拿本帧的 code 去减，行号会变成负数
        //    （实测 `转交 ← 第 -1 行`）。M199 / E5 踩过。
        for (i, fr) in self.frames.iter().enumerate().skip(1) {
            if !fr.in_trace {
                continue;
            }
            let Some(code) = self.module.codes.get(fr.code_idx) else { continue };
            let 调用者 = self.frames.get(i - 1)
                .and_then(|f| self.module.codes.get(f.code_idx));
            let name = if code.name.starts_with('<') {
                "匿名函数".to_string()
            } else {
                code.name.clone()
            };
            // 调用点行号属于**调用者**那个文件（M199 / E5）
            let mut 行 = fr.call_line;
            if let Some(c) = 调用者 {
                if !c.src_file.is_empty() && c.src_start > 0 {
                    if let Some(l) = 行 {
                        行 = Some(l - c.src_start + 1);
                    }
                }
            }
            chain.push(TraceFrame { func: name, line: 行, col: fr.call_col });
        }
        e.trace = chain;
    }

    /// 试着用 JIT 把 `[抬头, 回跳]` 这个循环**整个跑完**（M180 v0 / M182 v1）。
    ///
    /// - `Some(出口)` = 跑完了（或撞上 `中断`），调用方把 `ip` 设成它接着解释；
    /// - `None` = 没跑（编不了 / 类型对不上 / 中途溢出），调用方照常 `ip = 抬头`
    ///   走解释器 —— **语义完全不变**，只是慢。
    ///
    /// ## 三道闸的顺序是有讲究的
    ///
    /// 1. **编**：只在这一条回边第一次到阈值时做，之后查表；
    /// 2. **类型守卫**：进来之前查一遍（`遍历` 还要把剩下的元素摊平一遍），
    ///    对不上就**原地退回**（此时什么都没改）；
    /// 3. **跑**：机器码里溢出 / 除零 / `MIN / -1` 会自己跳去「不写回」的出口
    ///    ⇒ 局部变量还是进 JIT 之前的样子，解释器从头重跑这个循环。
    ///
    /// ⚠️ **去优化时不写回**这一点是整个设计的地基：只要写回了一半，解释器
    /// 拿到的就是一个「跑到中间」的状态，而它会从抬头重跑 —— 那就把已经做过的
    /// 加法做第二遍了。宁可整段丢掉。
    ///
    /// ⚠️ **守卫失败就封存**（这个循环以后都走解释器）：编好之后
    /// `记一步` 每次都返回 `true`（M182：编好的循环要能反复进），
    /// 要是守卫每次都失败还每次都试，`遍历` 那种 O(n) 的摊平就变成 O(n²) 了。
    /// 代价是「同一段代码先拿浮点跑一次、后来都拿整数跑」那种用法吃不到 JIT
    /// —— 与 v0 的「只试一次」等价，不是新退步。
    /// 函数级 JIT（M190，设计见 D114）：能走机器码就走，返回 `Some(值)`。
    ///
    /// 三道闸：
    /// 1. **实参全整数**且在 `i64` 内（解释器用 `i128`，机器码只认 `i64`）；
    /// 2. **自递归的落点没被换掉**：`globals[k]` 必须仍然指向这个函数
    ///    （基石里函数是值，`斐波 = 别的函数` 是合法写法）；
    /// 3. **阈值到了才编**，编不了就**封存**（以后不再试）。
    ///
    /// ⚠️ 返回 `None` 一律表示「走解释器」——它永远是正确的那条路。
    /// 探针（只在 `JISHI_JIT_DEBUG=1` 时说话）：看函数级 JIT 是不是在递归里
    /// 反复"进机器码 → 去优化 → 回解释器"。`斐波(14)` 撞栈时就靠它定位。
    #[cfg(feature = "jit")]
    fn 试函数jit(&mut self, f: &Rc<Func>, 实参: &[Val]) -> Option<Val> {
        use std::sync::atomic::{AtomicUsize, Ordering::Relaxed};
        static 当前: AtomicUsize = AtomicUsize::new(0);
        static 最大: AtomicUsize = AtomicUsize::new(0);
        static 去优化次数: AtomicUsize = AtomicUsize::new(0);
        let 深 = 当前.fetch_add(1, Relaxed) + 1;
        if 深 > 最大.load(Relaxed) {
            最大.store(深, Relaxed);
            if std::env::var("JISHI_JIT_DEBUG").is_ok() && (深 == 50 || 深 % 500 == 0) {
                eprintln!(
                    "[jit-func深] Rust 侧嵌套 {} 层，去优化 {} 次",
                    深, 去优化次数.load(Relaxed)
                );
            }
        }
        let 果 = self.试函数jit_内(f, 实参, &去优化次数);
        当前.fetch_sub(1, Relaxed);
        果
    }

    #[cfg(feature = "jit")]
    fn 试函数jit_内(
        &mut self,
        f: &Rc<Func>,
        实参: &[Val],
        去优化次数: &std::sync::atomic::AtomicUsize,
    ) -> Option<Val> {
        if !self.jit.开着() {
            return None;
        }
        // — 闸 0：别在已经很深的地方进机器码 —
        //
        // 🔴 解释器的一帧（`execute_frame`）很大，跑到 1000 层时原生栈已经用得差不多；
        // 这时候再叠机器码帧就是**真撞栈（SIGSEGV）**，而不是那句「递归层数太深了」。
        // 所以只在**外层**（帧数 ≤ 200）才走机器码：里面那几百层仍然解释执行，
        // 慢一点，但 1000 层的语义与报错和关掉 JIT 时一模一样。
        if self.frames.len() > 200 {
            return None;
        }
        // — 闸 1：实参 —
        let 形参个数 = self.module.codes.get(f.code_idx)?.params.len();
        // M248：3 → 8（参数走数组指针，个数不再受寄存器限制）
        if 实参.len() != 形参个数 || 形参个数 == 0 || 形参个数 > 8 {
            return None;
        }
        let mut 值 = [0i64; 8];
        for (i, v) in 实参.iter().enumerate() {
            match v {
                Val::Int(x) if x.get() >= i64::MIN as i128 && x.get() <= i64::MAX as i128 => {
                    值[i] = x.get() as i64;
                }
                _ => return None,
            }
        }
        // — 编（只在跨阈值那一次）—
        // M358：**按 `code_idx` 缓存已编函数**（与循环 JIT 按代码号缓存同规矩）。
        // 同一份源码被重复展开/重复定义时（基准里几百段重复块、动态定义）不再
        // 每个 Func 重编一遍；自递归守卫仍按当前 `f.id` 核对 globals。
        let 函数键 = f.code_idx;
        if self.jit.函数取(函数键).is_none() {
            if self.jit.函数封存了(函数键) {
                return None;
            }
            if !self.jit.函数记一次(函数键) {
                return None;
            }
            let module = Rc::clone(&self.module);
            let 码 = module.codes.get(f.code_idx)?;
            let 结果 = match crate::jit::认函数(&码.instrs, &module.consts, 码.params.len()) {
                Ok(形) => crate::jit::编译函数(&形, &码.instrs, &module.consts),
                Err(因) => {
                    if self.jit.调试么() {
                        eprintln!("[jit-func] {} 编不了：{因}", 码.name);
                    }
                    None
                }
            };
            if self.jit.调试么() {
                let 名 = 码.name.as_str();
                match &结果 {
                    Some(_) => eprintln!("[jit-func] {名} 编好了"),
                    None => eprintln!("[jit-func] {名} 编不了（形态不认识 / 平台不支持）"),
                }
            }
            self.jit.函数存(函数键, 结果);
        }
        // — 闸 2 + 跑 —
        let x = self.jit.函数取(函数键)?;
        for &k in x.自递归全局() {
            let 还是自己 = matches!(
                self.globals.get(k).and_then(|v| v.as_ref()),
                Some(Val::Func(g)) if g.id == f.id
            );
            if !还是自己 {
                return None;
            }
        }
        let (v, 标志) = x.调用(值, self.frames.len());
        // — 闸 3：溢出等去优化 ⇒ 丢掉结果，走解释器 —
        if 标志 == 0 {
            Some(match x.返回型() {
                crate::jit::返回型::整数 => Val::Int(crate::jint::JInt::new(v as i128)),
                crate::jit::返回型::布尔 => Val::Bool(v != 0),
            })
        } else {
            let n = 去优化次数.fetch_add(1, std::sync::atomic::Ordering::Relaxed) + 1;
            if std::env::var("JISHI_JIT_DEBUG").is_ok() && n <= 10 {
                eprintln!("[jit-func] 去优化第 {n} 次（实参 {}）", 实参.len());
            }
            None
        }
    }

    /// M356：调用点单态直调缓存（命中时直接进已编数值函数；未命中/多态走通用路径）。
    #[cfg(feature = "jit")]
    fn 试tier2_调用点(
        &mut self,
        f: &Rc<Func>,
        实参: &[Val],
        源码号: usize,
        位: usize,
    ) -> Option<Val> {
        if !self.tier1.数值开着() {
            return None;
        }
        if f.t2可试.get() == 1 {
            return None;
        }
        let 键 = ((源码号 as u64) << 32) ^ (位 as u64);
        let 桶 = ((键.wrapping_mul(0x9E37_79B9_7F4A_7C15)) >> 58) as usize & 63;
        if let Some(项) = self.t2缓存[桶].as_ref() {
            if 项.速算(f, 键) {
                let cf = std::rc::Rc::clone(&项.已编);
                let 模块 = Rc::clone(&self.module);
                if let Some(v) = self.tier1.试跑数值(&cf, &模块, 实参, f.code_idx) {
                    return Some(v);
                }
                {
                    let g = self.tier1.上次守卫();
                    let (因, 行, 列) = 守卫原因(&cf, &模块, f.code_idx, g);
                    self.记去优化(&f.name, &因, 行, 列);
                }
                if self.jit.调试么() {
                    eprintln!(
                        "[jit] tier2 代码 {}（{}）去优化：守卫#{}（交回下一层）",
                        f.code_idx,
                        f.name,
                        self.tier1.上次守卫()
                    );
                }
                return None;
            }
        }
        let 值 = self.试tier2(f, 实参)?;
        if let Some(cf) = self.tier1.数值已编取(f.code_idx) {
            self.t2缓存[桶] = Some(数值调用缓存项 {
                键,
                函数地址: std::rc::Rc::as_ptr(f) as usize,
                代码号: f.code_idx,
                已编: cf,
            });
        }
        Some(值)
    }

    /// M356：Tier 2 数值特化 JIT（反馈稳定的纯数值函数 → 拆箱数值机器码）。
    /// `Some(结果)` = 特化码跑完；`None` = 非数值子集/未达升级阈值/去优化，交给后续路径。
    #[cfg(feature = "jit")]
    fn 试tier2(&mut self, f: &Rc<Func>, 实参: &[Val]) -> Option<Val> {
        if !self.tier1.数值开着() {
            return None;
        }
        if f.defaults.is_some() || !f.cells.is_empty() {
            return None;
        }
        let 模块 = Rc::clone(&self.module);
        let code = 模块.codes.get(f.code_idx)?;
        if 实参.len() != code.params.len() {
            return None;
        }
        if code.param_kind.iter().any(|k| *k != 0) || code.param_cell.iter().any(|c| *c >= 0) {
            return None;
        }
        if code.params.is_empty() {
            return None;
        }
        // 便宜的前置过滤（每个代码对象只扫一次字节码）：常见非纯数值构造直接不观察
        let 可 = match self.tier1.数值可试(f.code_idx) {
            Some(b) => b,
            None => {
                let b = !code.instrs.iter().any(|i| {
                    matches!(
                        i.op,
                        x if x == op::CALL
                            || x == op::CALLM_FF
                            || x == op::CALLM_GG
                            || x == op::LOAD_GLOBAL
                            || x == op::STORE_GLOBAL
                            || x == op::GET_ATTR
                            || x == op::SET_ATTR
                            || x == op::GET_ITEM
                            || x == op::SET_ITEM
                            || x == op::GET_ITER
                            || x == op::IMPORT
                            || x == op::MAKE_FUNCTION
                            || x == op::LOAD_DEREF
                            || x == op::STORE_DEREF
                            || x == op::LOAD_CELL
                            || x == op::NEW_CELL
                    )
                });
                self.tier1.记数值可试(f.code_idx, b);
                b
            }
        };
        f.t2可试.set(if 可 { 2 } else { 1 });
        if !可 {
            return None;
        }
        // 先无分配过滤：特殊方法/引用实参的纯函数（旧 JIT 场景）不观察数值特化
        if 实参.iter().any(|a| crate::codegen::num::形从值(a).is_none()) {
            return None;
        }
        let 形们: Vec<Option<crate::codegen::num::形>> =
            实参.iter().map(crate::codegen::num::形从值).collect();
        let cf = match self.tier1.数值查(f.code_idx, &形们) {
            crate::codegen::数值查果::不编 => return None,
            crate::codegen::数值查果::已编(cf) => cf,
            crate::codegen::数值查果::试编(签名) => {
                let 基 = self.tier1.取守卫基();
                match crate::codegen::编译数值代码(&模块, f.code_idx, &签名, 基) {
                    Ok(cf) => {
                        let n = cf.守卫们.len() as u32;
                        if self.jit.调试么() {
                            eprintln!(
                                "[jit] tier2 代码 {}（{}）：编好了（{} 字节，{} 守卫）",
                                f.code_idx, code.name, cf.字节数(), n
                            );
                        }
                        self.tier1.提交守卫数(n);
                        self.tier1.存数值编好(f.code_idx, cf);
                    }
                    Err(因) => {
                        if self.jit.调试么() {
                            eprintln!("[jit] tier2 代码 {}（{}）封存：{因}", f.code_idx, code.name);
                        }
                        self.tier1.存数值封存(f.code_idx, 因);
                        return None;
                    }
                }
                match self.tier1.数值查(f.code_idx, &形们) {
                    crate::codegen::数值查果::已编(cf) => cf,
                    _ => return None,
                }
            }
        };
        let 果 = self.tier1.试跑数值(&cf, &模块, 实参, f.code_idx);
        if 果.is_none() {
            let g = self.tier1.上次守卫();
            let (因, 行, 列) = 守卫原因(&cf, &模块, f.code_idx, g);
            self.记去优化(&code.name, &因, 行, 列);
        }
        if 果.is_none() && self.jit.调试么() {
            let g = self.tier1.上次守卫();
            let 描 = if g == 0 {
                "守卫#0".to_string()
            } else {
                cf.守卫们
                    .iter()
                    .enumerate()
                    .find(|(i, _)| cf.守卫基 + *i as u32 + 1 == g as u32)
                    .map(|(_, d)| {
                        let 位 = match crate::diag::状态定位(&模块, f.code_idx, d.状态) {
                            Some((pc, 行, 列)) => format!(" 源PC={pc} 行={行} 列={列}"),
                            None => String::new(),
                        };
                        format!("守卫#{g} 状态#{} 种类={}{}", d.状态, d.种类, 位)
                    })
                    .unwrap_or_else(|| format!("守卫#{g}"))
            };
            eprintln!(
                "[jit] tier2 代码 {}（{}）去优化：{}（交回下一层）",
                f.code_idx, code.name, 描
            );
        }
        果
    }

    /// M353：Tier 1 基线整函数 JIT。`Some(结果)` 表示已编机器码跑完；`None` 一律交回
    /// 解释器（不建帧、不改状态；纯函数所以重跑无副作用 / 报错位置与调用链都走原路）。
    #[cfg(feature = "jit")]
    fn 试tier1(&mut self, f: &Rc<Func>, 实参: &[Val]) -> Option<Val> {
        if !self.jit.开着() || !self.tier1.开着() {
            return None;
        }
        if f.defaults.is_some() || !f.cells.is_empty() {
            return None;
        }
        let 模块 = Rc::clone(&self.module);
        let code = 模块.codes.get(f.code_idx)?;
        if 实参.len() != code.params.len() {
            return None;
        }
        if code.param_kind.iter().any(|k| *k != 0) || code.param_cell.iter().any(|c| *c >= 0) {
            return None;
        }
        if code.nlocals < code.params.len() {
            return None;
        }
        let cf = match self.tier1.查(f.code_idx) {
            crate::codegen::查果::不编 => return None,
            crate::codegen::查果::已编(cf) => cf,
            crate::codegen::查果::试编 => {
                let 结果 = if crate::codegen::旧jit优先(&模块, f.code_idx) {
                    Err("旧 JIT 优先".to_string())
                } else {
                    crate::codegen::编译代码(&模块, f.code_idx)
                };
                match 结果 {
                    Ok(cf) => {
                        if self.jit.调试么() {
                            eprintln!(
                                "[jit] tier1 代码 {}（{}）：编好了（{} 字节，{} 局部槽）",
                                f.code_idx, code.name, cf.字节数(), cf.局部槽数()
                            );
                        }
                        self.tier1.存编好(f.code_idx, cf);
                    }
                    Err(因) => {
                        if self.jit.调试么() {
                            eprintln!("[jit] tier1 代码 {}（{}）封存：{因}", f.code_idx, code.name);
                        }
                        self.tier1.存封存(f.code_idx, 因);
                        return None;
                    }
                }
                match self.tier1.查(f.code_idx) {
                    crate::codegen::查果::已编(cf) => cf,
                    _ => return None,
                }
            }
        };
        let 果 = self.tier1.试跑(&cf, &模块, &self.globals, 实参, f.code_idx);
        if 果.is_none() {
            self.记去优化(&code.name, "Tier 1 守卫失败", None, None);
        }
        if 果.is_none() && self.jit.调试么() {
            eprintln!("[jit] tier1 代码 {}（{}）去优化，交回解释器", f.code_idx, code.name);
        }
        果
    }

    #[cfg(feature = "jit")]
    fn 试jit(
        &mut self,
        fi: usize,
        code_idx: usize,
        抬头: usize,
        回跳: usize,
        module: &Module,
    ) -> Result<Option<usize>, JishiError> {
        // —— 1. 编（只在这一条回边第一次到阈值时真的编）——
        if self.jit.取(code_idx, 抬头).is_none() {
            let 码 = module.codes.get(code_idx);
            // 槽的类型只有运行时才知道（`令 s = 0.0` 写在循环外面）⇒ 先把
            // 这个循环引用到的槽**当前值的类型**扫成提示，再带着它去编译。
            // 真进 JIT 之前守卫会逐槽核对，不一致就不进（宁可走解释器）。
            let (提示, 引用元素型) = {
                let mut m = std::collections::HashMap::new();
                let mut 元 = std::collections::HashMap::new();
                if let Some(c) = 码 {
                    for 位 in crate::jit::扫槽(&c.instrs, 抬头, 回跳) {
                        let v: Option<&Val> = match 位 {
                            crate::jit::槽位::局部(号) => {
                                if self.frames[fi].locals_set.get(号).copied().unwrap_or(false) {
                                    self.frames[fi].locals.get(号)
                                } else {
                                    None
                                }
                            }
                            crate::jit::槽位::全局(号) => {
                                self.globals.get(号).and_then(|x| x.as_ref())
                            }
                            // 扫槽只扫字节码里的局部/全局，出现临时槽是不可能的；
                            // 真出现就当作「拿不到提示」，让守卫去决定。
                            crate::jit::槽位::临时(_) => None,
                        };
                        match v {
                            Some(Val::Int(_)) => {
                                m.insert(位, crate::jit::类型::整数);
                            }
                            Some(Val::Float(_)) => {
                                m.insert(位, crate::jit::类型::浮点);
                            }
                            // **M294**：装列表的变量给「引用」提示 ——
                            // 循环里拿它做下标读 / 追加（见 `jit::类型::引用`）。
                            Some(Val::List(l)) => {
                                m.insert(位, crate::jit::类型::引用);
                                // **M336**：按下标读时决定调哪个帮手
                                //（纯浮点列表 → 读浮点；其余按整数编，读到
                                // 浮点由帮手返回 1 去优化）。
                                元.insert(
                                    位,
                                    crate::jit::推断元素类型(&l.borrow(), 0),
                                );
                            }
                            // M357：文本 / 字典 / 实例槽
                            Some(Val::Str(_)) => {
                                m.insert(位, crate::jit::类型::文本);
                            }
                            Some(Val::Dict(_)) => {
                                m.insert(位, crate::jit::类型::字典);
                            }
                            Some(Val::Instance(_)) => {
                                m.insert(位, crate::jit::类型::实例);
                            }
                            _ => {}
                        }
                    }
                }
                (m, 元)
            };
            // **M336**：`遍历` 的元素类型 —— 看栈顶活迭代器里**还没消费的**
            // 元素（纯浮点 → 浮点；全整数 / 空 / 混合 → 整数）。
            let 遍历元素 = {
                let 是遍历 = 码
                    .and_then(|c| c.instrs.get(抬头))
                    .map(|x| x.op == crate::op::FOR_ITER)
                    .unwrap_or(false);
                if 是遍历 {
                    match self.stack.last() {
                        Some(Val::ListIter(st)) => {
                            let st = st.borrow();
                            let 列 = st.list.borrow();
                            crate::jit::推断元素类型(&列, st.idx)
                        }
                        _ => crate::jit::类型::整数,
                    }
                } else {
                    crate::jit::类型::整数
                }
            };
            // ── M191：内联表（把「小函数」的调用点登记进来）──
            //
            // 循环 JIT 跑在**宿主栈**上，机器码里没有「函数」这种值、也没法
            // 回调解释器 ⇒ 想让 `s = 加一(s)` 进 JIT，只有一条路：**把被调者内联**。
            //
            // 这里只做「认和查」：扫循环体，遇到 `LOAD_GLOBAL k + CALL n` 就去看
            // `globals[k]` 是不是一个「一条 `返回 表达式`」的小函数。是就登记。
            // 运行期每次进循环前还要核对它**没被换掉**（单态守卫）。
            let mut 内联表 = std::collections::HashMap::new();
            if let Some(c) = 码 {
                let mut j = 抬头;
                while j < 回跳 {
                    let 本 = &c.instrs[j];
                    if 本.op == crate::op::LOAD_GLOBAL && 本.a >= 0 {
                        let 槽号 = 本.a as usize;
                        if let Some(Val::Func(f)) =
                            self.globals.get(槽号).and_then(|x| x.as_ref())
                        {
                            // 形参个数在 `Code` 上（`Func` 只带 code_idx）
                            let 实参 = module
                                .codes
                                .get(f.code_idx)
                                .map(|c| c.params.len())
                                .unwrap_or(0);
                            if 实参 == 0 || 实参 > 2 {
                                j += 1;
                                continue;
                            }
                            // 字节码顺序：`LOAD_GLOBAL f; <实参们>; CALL n`
                            // —— 实参夹在中间，所以要看**第 1 + n 条之后**那条。
                            let 位 = j + 1 + 实参;
                            let 是直接调用 = c
                                .instrs
                                .get(位)
                                .map(|跟| {
                                    跟.op == crate::op::CALL && 跟.a == 实参 as i64
                                })
                                .unwrap_or(false)
                                // 中间那几条必须是「压一个值」，不能有别的动作
                                && (j + 1..位).all(|q| {
                                    matches!(
                                        c.instrs[q].op,
                                        crate::op::LOAD_FAST
                                            | crate::op::LOAD_GLOBAL
                                            | crate::op::LOAD_CONST
                                    )
                                });
                            if 是直接调用 {
                                if let Some(被调) = module.codes.get(f.code_idx) {
                                    let 可 = crate::jit::可内联(
                                        &被调.instrs, &module.consts, 实参, f.id,
                                    );
                                    match &可 {
                                        Some(_) => {
                                            if let Some(p) = self.剖面.as_mut() {
                                                p.记录内联(&c.name, &被调.name, true, "小函数（≤64 步）");
                                            }
                                        }
                                        None => {
                                            if let Some(p) = self.剖面.as_mut() {
                                                p.记录内联(&c.name, &被调.name, false, "形态不支持/超步数/有分支");
                                            }
                                        }
                                    }
                                    if let Some(体) = 可 {
                                        if self.jit.调试么() {
                                            eprintln!(
                                                "[jit] 抬头 {抬头}：内联 `{}`（全局槽 {槽号}，{实参} 个实参）",
                                                被调.name
                                            );
                                        }
                                        内联表.insert(槽号, 体);
                                    }
                                }
                            }
                        }
                    }
                    j += 1;
                }
            }
            let r = 码.and_then(|c| {
                crate::jit::编译(
                    &c.instrs, &module.consts, &module.names, c.names_base,
                    抬头, 回跳, &提示, &引用元素型, 遍历元素, &内联表,
                )
            });
            if std::env::var_os("JISHI_JIT_DUMP_ARM").is_some() && r.is_some() {
                if let Some(c) = 码 {
                    // **M324**：ARM 探针的「哪段代码 ↔ 哪份字节」对应表（`tools/arm_jit_emu.py` 用）。
                    eprintln!("[jit-arm-id]\t{code_idx}\t{抬头}\t{}", c.name);
                }
            }
            if self.jit.调试么() {
                let 名 = 码.map(|c| c.name.as_str()).unwrap_or("?");
                eprintln!(
                    "[jit] 代码 {}（{}）抬头 {} 回跳 {}：{}",
                    code_idx, 名, 抬头, 回跳,
                    match &r {
                        Some(x) => {
                            let 整 = x.槽型().iter().filter(|t| **t == crate::jit::类型::整数).count();
                            let 引 = x.槽型().iter().filter(|t| **t == crate::jit::类型::引用).count();
                            let 浮 = x.槽型().iter().filter(|t| **t == crate::jit::类型::浮点).count();
                            let 文 = x.槽型().iter().filter(|t| **t == crate::jit::类型::文本).count();
                            let 典 = x.槽型().iter().filter(|t| **t == crate::jit::类型::字典).count();
                            let 实 = x.槽型().iter().filter(|t| **t == crate::jit::类型::实例).count();
                            let mut 附 = String::new();
                            if 文 > 0 { 附.push_str(&format!(" / {} 文本", 文)); }
                            if 典 > 0 { 附.push_str(&format!(" / {} 字典", 典)); }
                            if 实 > 0 { 附.push_str(&format!(" / {} 实例", 实)); }
                            format!(
                                "编好了（{} 个槽：{} 整数 / {} 浮点 / {} 引用{}{}{}）",
                                x.槽们().len(),
                                整,
                                浮,
                                引,
                                附,
                                if x.是遍历() { "，遍历" } else { "" },
                                if x.是遍历() { format!("，中断口 {}", x.中断口()) } else { String::new() },
                            )
                        }
                        None => "编不了（形态不认识 / 平台不支持）".to_string(),
                    }
                );
            }
            let 编好 = r.is_some();
            self.jit.存(code_idx, 抬头, r.map(std::rc::Rc::new));
            if 编好 {
                // M182：编好之后**每次回边都要进**（见 `jit::已编好` 的说明）
                self.jit.标记已编(code_idx, 回跳);
            }
        }
        if matches!(self.jit.取(code_idx, 抬头), Some(None)) {
            // 形态不认识 / 平台不支持 / 拿不到内存：**这条路以后不再走**。
            self.jit.封存(code_idx, 回跳);
            return Ok(None);
        }

        // M357：拿一份 `Rc<已编>`（只加计数）—— 不再每次进循环都克隆槽表/常量表
        let 已: std::rc::Rc<crate::jit::已编> = match self.jit.取(code_idx, 抬头) {
            Some(Some(x)) => std::rc::Rc::clone(x),
            _ => return Ok(None),
        };
        let 槽们: &[crate::jit::槽位] = 已.槽们();
        let 槽型: &[crate::jit::类型] = 已.槽型();
        let 出口 = 已.出口();
        let 中断口 = 已.中断口();
        let 是遍历 = 已.是遍历();
        let 调用点 = 已.调用点();
        let 内置点 = 已.内置点();
        let 遍历元素 = 已.遍历元素类型();
        let 只计数 = 已.只计数();
        let 常量项 = 已.常量项();
        let 实例方法 = 已.实例方法();
        if 槽们.len() > 16 {
            return Ok(None);
        }

        // —— 2a-0. 单态守卫（M191）——
        //
        // 内联是**把被调者的表达式抄进循环体**。基石里函数是值，
        // `加一 = 别的` 是合法写法 —— 抄进来的那份不是「现在这个名字指向的东西」，
        // 算出来的结果会静默出错（不报错，数字不对）。
        // ⇒ 每次进循环前核对：那个全局槽里还是不是编译期那个函数。
        for (槽号, 期望) in 调用点 {
            let 还是 = matches!(
                self.globals.get(*槽号).and_then(|x| x.as_ref()),
                Some(Val::Func(f)) if f.id == *期望
            );
            if !还是 {
                if self.jit.调试么() {
                    eprintln!("[jit] 抬头 {抬头}：内联点的函数被换掉了（全局槽 {槽号}），这个循环以后走解释器");
                }
                self.jit.封存(code_idx, 回跳);
                return Ok(None);
            }
        }

        // **M323**：内建 `长度` 的单态守卫 —— 那个全局槽必须还是内建 `长度`
        // 本身（`init_globals` 把内建预填进全局槽；用户一旦写 `长度 = ...` /
        // `函数 长度(...)` 就把它换掉，机器码里的取长度就错了）。
        for 槽号 in 内置点 {
            let 仍是长度 = matches!(
                self.globals.get(*槽号).and_then(|x| x.as_ref()),
                Some(Val::Builtin(b)) if b.name == "长度"
            );
            if !仍是长度 {
                if self.jit.调试么() {
                    eprintln!(
                        "[jit] 抬头 {抬头}：内建 `长度` 被换掉了（全局槽 {槽号}），这个循环以后走解释器"
                    );
                }
                self.jit.封存(code_idx, 回跳);
                return Ok(None);
            }
        }

        // M357：内建 `文本` 的单态守卫（同上）
        for 槽号 in 已.文本内置点() {
            let 仍是文本 = matches!(
                self.globals.get(*槽号).and_then(|x| x.as_ref()),
                Some(Val::Builtin(b)) if b.name == "文本"
            );
            if !仍是文本 {
                if self.jit.调试么() {
                    eprintln!(
                        "[jit] 抬头 {抬头}：内建 `文本` 被换掉了（全局槽 {槽号}），这个循环以后走解释器"
                    );
                }
                self.jit.封存(code_idx, 回跳);
                return Ok(None);
            }
        }

        // —— 2a. 槽的类型守卫（最多 7 个，便宜）——
        let mut 值buf = [0i64; 16];
        // **M294**：引用表 + 保活。
        //
        // 机器码里只放「引用表里的位置」，真正的东西（`Rc<RefCell<Vec<Val>>>`）
        // 由这里的 `保活` 拿着 —— 整轮 `跑` 期间那个 `Rc` 的计数 ≥1，
        // 所以机器码借看的那块内存一直有效。
        let mut 保活: Vec<JList> = Vec::new();
        let mut 引用: Vec<crate::jit::引用项> = Vec::new();
        // M357：常量区（文本常量 / 文本草稿箱 / 实例字段名占位）先占引用表前 K 位
        let mut 保活文本: Vec<Box<crate::jit::文本节点>> = Vec::new();
        let mut 保活整数: Vec<Box<i64>> = Vec::new();
        let mut 保活字典: Vec<crate::JDict> = Vec::new();
        let mut 保活实例: Vec<JInst> = Vec::new();
        let mut 实例表: Vec<Option<JInst>> = if 实例方法.is_empty() {
            Vec::new()
        } else {
            vec![None; 槽们.len()]
        };
        for 项 in 常量项 {
            match 项 {
                crate::jit::常量项::文本(t) => {
                    let b = Box::new(crate::jit::文本节点::新(
                        t.clone(),
                        t.chars().count(),
                    ));
                    let ptr = b.as_ref() as *const crate::jit::文本节点 as *const ();
                    保活文本.push(b);
                    引用.push(crate::jit::引用项::新原始(ptr));
                }
                crate::jit::常量项::文本槽 => {
                    let b = Box::new(crate::jit::文本节点::空());
                    let ptr = b.as_ref() as *const crate::jit::文本节点 as *const ();
                    保活文本.push(b);
                    引用.push(crate::jit::引用项::新原始(ptr));
                }
                crate::jit::常量项::实例字段 => {
                    引用.push(crate::jit::引用项::新原始(std::ptr::null()));
                }
            }
        }
        {
            let fr = &self.frames[fi];
            for (k, 槽) in 槽们.iter().enumerate() {
                let 计划 = 槽型[k];
                // 取值：局部槽在帧里，全局槽在 `globals` 里。
                // 两边的「有没有值」判断也要各自照原样 —— 没赋过值时解释器
                // 会报「赋值之前被用到」/「找不到名字」，那是**必须照原样发生**
                // 的错误，不能让 JIT 替它决定。
                let 取到: Option<&Val> = match 槽 {
                    crate::jit::槽位::局部(号) => {
                        if !fr.locals_set.get(*号).copied().unwrap_or(false) {
                            if self.jit.调试么() {
                                eprintln!("[jit] 抬头 {抬头}：局部槽 {号} 还没赋过值，这个循环以后走解释器");
                            }
                            self.jit.封存(code_idx, 回跳);
                            return Ok(None);
                        }
                        fr.locals.get(*号)
                    }
                    crate::jit::槽位::全局(号) => self.globals.get(*号).and_then(|x| x.as_ref()),
                    // M191：临时槽只活在机器码里（内联时存实参），不对应任何变量
                    // ⇒ 给个 0 占位，**不读 VM、也不做类型守卫**。
                    crate::jit::槽位::临时(_) => {
                        值buf[k] = 0;
                        continue;
                    }
                };
                // **M294**：引用槽单独收 —— 记下句柄、位置进 `值`。
                if 计划 == crate::jit::类型::引用 {
                    match 取到 {
                        Some(Val::List(l)) => {
                            值buf[k] = 引用.len() as i64;
                            引用.push(crate::jit::引用项::新(Rc::as_ptr(l)));
                            保活.push(Rc::clone(l));
                        }
                        _ => {
                            if self.jit.调试么() {
                                let 型 = 取到.map(crate::type_label)
                                    .unwrap_or_else(|| "未赋值".to_string());
                                eprintln!(
                                    "[jit] 抬头 {抬头}：{槽:?} 现在是「{型}」，不是列表，这个循环以后走解释器"
                                );
                            }
                            self.jit.封存(code_idx, 回跳);
                            return Ok(None);
                        }
                    }
                    continue;
                }
                // M357：文本槽 → 独立 `文本节点` 盒，槽里放原始指针
                if 计划 == crate::jit::类型::文本 {
                    match 取到 {
                        Some(Val::Str(st)) => {
                            let b = Box::new(crate::jit::文本节点::新(
                                String::from(st.as_str()),
                                st.char_count(),
                            ));
                            let ptr = b.as_ref() as *const crate::jit::文本节点 as i64;
                            保活文本.push(b);
                            值buf[k] = ptr;
                        }
                        _ => {
                            if self.jit.调试么() {
                                let 型 = 取到.map(crate::type_label)
                                    .unwrap_or_else(|| "未赋值".to_string());
                                eprintln!(
                                    "[jit] 抬头 {抬头}：{槽:?} 现在是「{型}」，不是文本，这个循环以后走解释器"
                                );
                            }
                            self.jit.封存(code_idx, 回跳);
                            return Ok(None);
                        }
                    }
                    continue;
                }
                // M357：字典槽 → 引用表位置（句柄 = `RefCell<Dict>`）
                if 计划 == crate::jit::类型::字典 {
                    match 取到 {
                        Some(Val::Dict(d)) => {
                            值buf[k] = 引用.len() as i64;
                            引用.push(crate::jit::引用项::新原始(
                                Rc::as_ptr(d) as *const (),
                            ));
                            保活字典.push(Rc::clone(d));
                        }
                        _ => {
                            if self.jit.调试么() {
                                let 型 = 取到.map(crate::type_label)
                                    .unwrap_or_else(|| "未赋值".to_string());
                                eprintln!(
                                    "[jit] 抬头 {抬头}：{槽:?} 现在是「{型}」，不是字典，这个循环以后走解释器"
                                );
                            }
                            self.jit.封存(code_idx, 回跳);
                            return Ok(None);
                        }
                    }
                    continue;
                }
                // M357：实例槽 → 引用表位置（句柄 = `RefCell<Instance>`）
                if 计划 == crate::jit::类型::实例 {
                    match 取到 {
                        Some(Val::Instance(inst)) => {
                            值buf[k] = 引用.len() as i64;
                            引用.push(crate::jit::引用项::新原始(
                                Rc::as_ptr(inst) as *const (),
                            ));
                            保活实例.push(Rc::clone(inst));
                            if !实例表.is_empty() {
                                实例表[k] = Some(Rc::clone(inst));
                            }
                        }
                        _ => {
                            if self.jit.调试么() {
                                let 型 = 取到.map(crate::type_label)
                                    .unwrap_or_else(|| "未赋值".to_string());
                                eprintln!(
                                    "[jit] 抬头 {抬头}：{槽:?} 现在是「{型}」，不是实例，这个循环以后走解释器"
                                );
                            }
                            self.jit.封存(code_idx, 回跳);
                            return Ok(None);
                        }
                    }
                    continue;
                }
                // 按**编译期定下来的类型**收值：整数进 i64，浮点进它的位模式。
                // 类型对不上就整段不进（编译时是按「当前值的类型」定型的）。
                match (计划, 取到) {
                    (crate::jit::类型::整数, Some(Val::Int(x))) => match i64::try_from(x.get()) {
                        Ok(y) => 值buf[k] = y,
                        // 超出 i64：机器码只做 64 位算术，这一圈交给解释器
                        Err(_) => {
                            if self.jit.调试么() {
                                eprintln!("[jit] 抬头 {抬头}：{槽:?} 的整数超出 i64，这个循环以后走解释器");
                            }
                            self.jit.封存(code_idx, 回跳);
                            return Ok(None);
                        }
                    },
                    (crate::jit::类型::浮点, Some(Val::Float(f))) => 值buf[k] = f.to_bits() as i64,
                    // 类型不对（整数槽里是浮点、浮点槽里是整数 / 文本 / 空）：
                    // 那说明这段代码在不同调用里换了类型 —— 这一圈交给解释器。
                    别 => {
                        if self.jit.调试么() {
                            let 型 = 别.1.map(crate::type_label).unwrap_or_else(|| "未赋值".to_string());
                            eprintln!(
                                "[jit] 抬头 {抬头}：{槽:?} 现在是「{型}」，与编译时定的类型不符，这个循环以后走解释器"
                            );
                        }
                        self.jit.封存(code_idx, 回跳);
                        return Ok(None);
                    }
                }
            }
        }

        // M357：实例 getter 解析（宿主在进机器码前核对方法形状并把字段名塞进常量区）
        for 点 in 实例方法 {
            let mut 失败原因: Option<String> = None;
            let mut 字段值: Option<i64> = None;
            if let Some(inst) = 实例表.get(点.槽号).and_then(|x| x.as_ref()) {
                let ib = inst.borrow();
                if ib.fields.contains_key(点.方法名.as_str()) {
                    失败原因 = Some("实例字段遮蔽了方法".to_string());
                } else if !ib.class.class_vars.borrow().is_empty() {
                    失败原因 = Some("类变量非空".to_string());
                } else {
                    match ib.class.methods.get(点.方法名.as_str()) {
                        Some(Val::Func(f)) if f.defaults.is_none() && f.cells.is_empty() => {
                            if let Some(code) = module.codes.get(f.code_idx) {
                                let ins = &code.instrs;
                                if ins.len() >= 3
                                    && ins[0].op == crate::op::LOAD_FAST && ins[0].a == 0
                                    && ins[1].op == crate::op::GET_ATTR
                                    && ins[2].op == crate::op::RETURN
                                {
                                    let idx = code.names_base + ins[1].a as usize;
                                    if let Some(名) = module.names.get(idx) {
                                        // M357：循环体没有 SET_ATTR / 调用，实例字段在本轮
                                        // 循环里不会变 ⇒ 入口读一次当常量（省掉每圈的哈希查表）。
                                        match ib.fields.get(名.as_str()) {
                                            Some(Val::Int(x)) => match i64::try_from(x.get()) {
                                                Ok(v) => 字段值 = Some(v),
                                                Err(_) => 失败原因 = Some("字段值超出 i64".to_string()),
                                            },
                                            _ => 失败原因 = Some("字段不是 i64 整数".to_string()),
                                        }
                                    } else {
                                        失败原因 = Some("字段名下标越界".to_string());
                                    }
                                } else {
                                    失败原因 = Some("方法体不是简单 getter".to_string());
                                }
                            } else {
                                失败原因 = Some("方法代码对象缺失".to_string());
                            }
                        }
                        _ => 失败原因 = Some("方法不是普通函数".to_string()),
                    }
                }
            } else {
                失败原因 = Some("找不到接收者实例".to_string());
            }
            if let Some(v) = 字段值 {
                let b = Box::new(v);
                let ptr = b.as_ref() as *const i64 as *const ();
                保活整数.push(b);
                if let Some(格) = 引用.get_mut(点.常量位) {
                    *格 = crate::jit::引用项::新原始(ptr);
                } else {
                    失败原因 = Some("常量位越界".to_string());
                }
            }
            if let Some(因) = 失败原因 {
                if self.jit.调试么() {
                    eprintln!(
                        "[jit] 抬头 {抬头}：实例方法「{}」不能内联（{因}），这个循环以后走解释器",
                        点.方法名
                    );
                }
                self.jit.封存(code_idx, 回跳);
                return Ok(None);
            }
        }

        // —— 2b. `遍历`：把**剩下那些**元素摊平成 `[个数, 元素…]` ——
        //
        // 为什么能摊平：`遍历 列表` 用的是**活迭代器**（共享列表 + 下标），
        // 所以「先拷出来」只在「循环体碰不到这个列表」时成立 —— 而我们的前端
        // 只认「取槽 / 取数 / 四则 / 比较 / 分支 / 存槽」，**调用、下标、属性
        // 一律不认** ⇒ 循环体没有能力改它。见 `rust/src/jit.rs` 模块文档。
        let mut 元素单 = [0i64; 1];
        let mut 元素vec: Vec<i64> = Vec::new();
        let mut 用单 = false;
        if 是遍历 && 只计数 {
            // M357：只计数遍历 —— 元素缓冲只有 `[剩余个数]`，不摊平元素
            match self.stack.last() {
                Some(Val::ListIter(st)) => {
                    let st = st.borrow();
                    let 清单 = Rc::clone(&st.list);
                    let 起点 = st.idx;
                    let 个数 = 清单.borrow().len().saturating_sub(起点);
                    // 被遍历的列表若同时是引用槽（循环体能改它）⇒ 退回解释器
                    for 保 in &保活 {
                        if Rc::ptr_eq(保, &清单) {
                            if self.jit.调试么() {
                                eprintln!(
                                    "[jit] 抬头 {抬头}：被遍历的列表同时也被引用槽装着，这个循环以后走解释器"
                                );
                            }
                            self.jit.封存(code_idx, 回跳);
                            return Ok(None);
                        }
                    }
                    元素单[0] = 个数 as i64;
                    用单 = true;
                }
                Some(Val::StrIter(st)) => {
                    let st = st.borrow();
                    let s = st.s.as_str();
                    let b = st.byte.min(s.len());
                    let 个数 = s[b..].chars().count();
                    // 剩余字符太短时不值得每轮进一次机器码（嵌套遍历文本：外层
                    // 每圈都会重建迭代器、JIT 守卫成本反超解释执行）⇒ 封存退回
                    if 个数 < 8 {
                        if self.jit.调试么() {
                            eprintln!(
                                "[jit] 抬头 {抬头}：文本遍历只剩 {个数} 个字符，太短不值得进机器码，这个循环以后走解释器"
                            );
                        }
                        self.jit.封存(code_idx, 回跳);
                        return Ok(None);
                    }
                    元素单[0] = 个数 as i64;
                    用单 = true;
                }
                _ => {
                    if self.jit.调试么() {
                        eprintln!("[jit] 抬头 {抬头}：栈顶不是列表/文本迭代器，这个循环以后走解释器");
                    }
                    self.jit.封存(code_idx, 回跳);
                    return Ok(None);
                }
            }
        } else if 是遍历 {
            let 摊 = match self.stack.last() {
                Some(Val::ListIter(st)) => {
                    let st = st.borrow();
                    Some((Rc::clone(&st.list), st.idx))
                }
                _ => None,
            };
            let (清单, 起点) = match 摊 {
                Some(x) => x,
                None => {
                    if self.jit.调试么() {
                        eprintln!("[jit] 抬头 {抬头}：栈顶不是列表迭代器，这个循环以后走解释器");
                    }
                    self.jit.封存(code_idx, 回跳);
                    return Ok(None);
                }
            };
            // 🔴 **M294**：被遍历的列表不能同时是引用槽里的那个。
            //
            // `遍历 数们：数们.追加(x)` 在解释器里**永远不终止**（每圈都重新查
            // 长度），而机器码是「进循环时把剩下的元素拷一份」—— 拷出来的那份
            // 不会变长，于是它会终止。这是**语义分叉**，不是快慢问题。
            for 保 in &保活 {
                if Rc::ptr_eq(保, &清单) {
                    if self.jit.调试么() {
                        eprintln!(
                            "[jit] 抬头 {抬头}：被遍历的列表同时也被引用槽装着，这个循环以后走解释器"
                        );
                    }
                    self.jit.封存(code_idx, 回跳);
                    return Ok(None);
                }
            }
            let 列 = 清单.borrow();
            let 个数 = 列.len().saturating_sub(起点);
            元素vec.reserve(个数 + 1);
            元素vec.push(个数 as i64);
            let 元素浮点 = 遍历元素 == crate::jit::类型::浮点;
            for v in 列.iter().skip(起点) {
                if 元素浮点 {
                    match v {
                        Val::Float(f) => 元素vec.push(f.to_bits() as i64),
                        _ => {
                            if self.jit.调试么() {
                                eprintln!("[jit] 抬头 {抬头}：元素不是浮点，这个循环以后走解释器");
                            }
                            self.jit.封存(code_idx, 回跳);
                            return Ok(None);
                        }
                    }
                    continue;
                }
                match v {
                    Val::Int(x) => match i64::try_from(x.get()) {
                        Ok(y) => 元素vec.push(y),
                        Err(_) => {
                            if self.jit.调试么() {
                                eprintln!("[jit] 抬头 {抬头}：元素超出 i64，这个循环以后走解释器");
                            }
                            self.jit.封存(code_idx, 回跳);
                            return Ok(None);
                        }
                    },
                    _ => {
                        if self.jit.调试么() {
                            eprintln!("[jit] 抬头 {抬头}：元素不是整数，这个循环以后走解释器");
                        }
                        self.jit.封存(code_idx, 回跳);
                        return Ok(None);
                    }
                }
            }
        }

        let 元素: &[i64] = if 用单 { &元素单 } else { &元素vec };

        // —— 3. 跑 ——
        //
        // ⚠️ 快照要在**进机器码之前**取：`列表.追加` 是真改那个数组的，
        // 去优化时得截回去（解释器会把整个循环重跑一遍）。
        // 入口每轮都查环境变量在 Windows 上要几微秒（嵌套循环每轮进一次 JIT
        // 时这笔钱很贵）⇒ 进程内只查一次（环境变量运行期本来也不会改）。
        static 记轨迹缓存: std::sync::OnceLock<bool> = std::sync::OnceLock::new();
        let 记轨迹 = *记轨迹缓存.get_or_init(|| std::env::var_os("JISHI_JIT_EMU_TRACE").is_some());
        let (果, 快照, 写快照) = {
            let 快照 = 已.快照追加(&引用);
            let 写快照 = 已.快照写入(&引用);
            crate::jit::字典撤销_开始();
            if 记轨迹 {
                let 型: String = 槽型.iter().map(|t| match t {
                    crate::jit::类型::整数 => "I",
                    crate::jit::类型::浮点 => "F",
                    crate::jit::类型::引用 => "R",
                    crate::jit::类型::文本 => "T",
                    crate::jit::类型::字典 => "D",
                    crate::jit::类型::实例 => "O",
                    crate::jit::类型::布尔 => "B",
                    crate::jit::类型::占位 => "P",
                }).collect();
                let 值串: Vec<String> = 值buf[..槽们.len()].iter().map(|v| v.to_string()).collect();
                let 元串: Vec<String> = 元素.iter().map(|v| v.to_string()).collect();
                let 引串: Vec<String> = 引用.iter().map(|x| x.句柄值().to_string()).collect();
                let 列串: Vec<String> = 引用.iter().map(|x| x.列表文本()).collect();
                eprintln!("[jit-emu] RUN\t{}\t{}\t{}\t{}\t{}\t{}\t{}", code_idx, 抬头, 型,
                          值串.join(","), 元串.join(","), 引串.join(","), 列串.join("\t"));
            }
            let 果 = 已.跑(&mut 值buf[..槽们.len()], 元素, &引用);
            if 记轨迹 {
                let 码 = match 果 {
                    crate::jit::结果::跑完 => 0,
                    crate::jit::结果::中断 => 2,
                    crate::jit::结果::去优化 => 1,
                };
                let 值串: Vec<String> = 值buf[..槽们.len()].iter().map(|v| v.to_string()).collect();
                let 列串: Vec<String> = 引用.iter().map(|x| x.列表文本()).collect();
                eprintln!("[jit-emu] RESULT\t{}\t{}\t{}", 码, 值串.join(","), 列串.join("\t"));
            }
            (果, 快照, 写快照)
        };

        match 果 {
            crate::jit::结果::去优化 => {
                crate::jit::字典撤销_回滚();
                if !快照.is_empty() || !写快照.is_empty() {
                    // 🔴 **不恢复就是静默多出来 / 被算两遍**：这一轮已经改过的
                    // 列表还留着改后的样子，而解释器要从抬头把整个循环再跑一遍。
                    // 下标写是就地的 ⇒ 用整份快照恢复（M323）；追加只需截回长度。
                    if !写快照.is_empty() {
                        已.回滚写入(&引用, &写快照);
                    }
                    if !快照.is_empty() {
                        已.回滚追加(&引用, &快照);
                    }
                }
                // 溢出 / 除零 / `MIN / -1`：`值` 没被写回 ⇒ 局部变量还是进 JIT
                // 之前的样子，解释器会从抬头把这个循环**重跑一遍**（它用 i128）。
                // 这个循环以后不再进 JIT —— 同一个地方卡两次只是白烧 CPU。
                if let Some(p) = self.剖面.as_mut() {
                    let 名 = module.codes.get(code_idx).map(|c| c.name.clone()).unwrap_or_default();
                    let 行 = module.codes.get(code_idx)
                        .and_then(|c| c.instrs.get(抬头))
                        .map(|i| i.line);
                    p.记录去优化(&名, "循环中途去优化（溢出/除零/类型）", 行, None);
                }
                if self.jit.调试么() {
                    eprintln!("[jit] 抬头 {抬头}：中途去优化，这个循环以后走解释器");
                }
                self.jit.封存(code_idx, 回跳);
                Ok(None)
            }
            crate::jit::结果::中断 => {
                crate::jit::字典撤销_清();
                // 写回是**必须**的：跳出循环之后那些变量还要用。
                self.写回jit槽(fi, 槽们, 槽型, &值buf[..槽们.len()]);
                self.补last_value(code_idx, 抬头, &引用, &快照);
                // `遍历` 的中断口是 `SETUP_LOOP.b` 的清理块（POP_TOP + POP_BLOCK），
                // 它自己会把迭代器弹掉；`当` 的中断口就是出口（POP_BLOCK）。
                Ok(Some(中断口))
            }
            crate::jit::结果::跑完 => {
                crate::jit::字典撤销_清();
                self.写回jit槽(fi, 槽们, 槽型, &值buf[..槽们.len()]);
                self.补last_value(code_idx, 抬头, &引用, &快照);
                if 是遍历 {
                    // 元素耗尽：解释器那边是 `FOR_ITER` 自己把迭代器弹掉，
                    // 我们替它弹（弹出的位置就是栈顶那一个）。
                    self.stack.pop();
                }
                Ok(Some(出口))
            }
        }
    }

    /// 跑完 / `中断` 之后补 `last_value`（M294）。
    ///
    /// 机器码里没有 `last_value` 这个东西，而循环体里唯一会写它的语句是
    /// `LIST_APPEND + STORE_LAST`（值恒为 `空`）—— 所以「这一轮真的追加过」
    /// 就等于「最后一条语句的值是 `空`」，一次补上就行（REPL / wasm 取
    /// 「最后值」时看得见）。
    ///
    /// ⚠️ **没追加过就别动**：一圈都没跑的循环（`当 0 < 0`）什么都没执行，
    /// 那时 `last_value` 保持原样才对。
    #[cfg(feature = "jit")]
    fn 补last_value(
        &mut self,
        code_idx: usize,
        抬头: usize,
        引用: &[crate::jit::引用项],
        快照: &[(usize, usize)],
    ) {
        if 快照.is_empty() {
            return;
        }
        let 该置空 = match self.jit.取(code_idx, 抬头) {
            Some(Some(已)) => 已.追加过(引用, 快照),
            _ => false,
        };
        if 该置空 {
            self.last_value = Val::None_;
        }
    }

    /// 把 JIT 摊平缓冲里的值写回槽（M182 从 `试jit` 里抽出来的，两条出口共用）。
    #[cfg(feature = "jit")]
    fn 写回jit槽(
        &mut self,
        fi: usize,
        槽们: &[crate::jit::槽位],
        槽型: &[crate::jit::类型],
        值: &[i64],
    ) {
        for (k, 槽) in 槽们.iter().enumerate() {
            let 新值 = match 槽型[k] {
                crate::jit::类型::整数 => Val::Int(crate::jint::JInt::new(值[k] as i128)),
                crate::jit::类型::浮点 => Val::Float(f64::from_bits(值[k] as u64)),
                // M357：文本槽 → 从最终 `文本节点` 造回不可变 JStr
                crate::jit::类型::文本 => {
                    let p = 值[k] as usize as *const crate::jit::文本节点;
                    let s = unsafe { (*p).s.clone() };
                    Val::Str(crate::jstr::JStr::new(&s))
                }
                // 🔴 **引用槽不写回**（M294）：`值[k]` 是引用表位置，写回去
                // 用户那个变量就变成一个整数了。它本来就是同一个列表，不用动。
                crate::jit::类型::引用 | crate::jit::类型::字典 | crate::jit::类型::实例
                | crate::jit::类型::布尔 | crate::jit::类型::占位 => continue,
            };
            match 槽 {
                crate::jit::槽位::局部(号) => {
                    self.frames[fi].locals[*号] = 新值;
                    self.frames[fi].locals_set[*号] = true;
                }
                crate::jit::槽位::全局(号) => {
                    if let Some(格) = self.globals.get_mut(*号) {
                        *格 = Some(新值);
                    }
                }
                // M191：临时槽是内联用的草稿纸，绝不能写回用户变量
                crate::jit::槽位::临时(_) => {}
            }
        }
    }

    /// 读一个局部槽 —— **带未绑定检查**（M247 抽出来的）。
    ///
    /// 🔴 为什么抽出来：超指令要一次读两个局部槽，而「用了没赋值的变量」这条
    /// 检查的**文案、类型、提示语**三段都不能走样 —— 复制两遍迟早改一处忘另一处。
    /// 语义与 `LOAD_FAST` 完全相同。
    /// 读一个全局名字 —— **带未绑定报错**（M247 抽出来的）。
    ///
    /// 正常路径是「一次数组索引 + 一次 clone」；只有**报错路径**才去碰名字字符串 /
    /// 候选名池（M56 的老规矩：正常路径一分钱不花）。
    ///
    /// 🔴 抽出来是因为超指令 `BIN_GG`/`BIN_GC` 要读**两遍**，而「找不到名字」的
    /// 文案 + 候选池 + 提示语三段都不能走样 —— 复制一遍迟早改一处忘另一处。
    fn 读全局(&self, slot: usize) -> Result<Val, JishiError> {
        match self.globals.get(slot).and_then(|v| v.as_ref()).cloned() {
            Some(v) => Ok(v),
            None => Err(self.缺全局(slot)),
        }
    }

    /// 「找不到这个名字」那个错（带候选池：全部内建 + 本文件已定义的用户全局）。
    fn 缺全局(&self, slot: usize) -> JishiError {
        let name = self.module.names.get(slot).cloned()
            .unwrap_or_else(|| format!("?全局{slot}"));
        // ⚠️ 不能只拿「names 里已定义的槽位」：内建里有一堆名字本文件根本没出现
        // （`长渡` 的提示要说「长度」，而 `names` 里没有「长度」）。顺序无所谓 ——
        // `close_matches` 有全序排序（分数降序 + 同分名字降序）。
        let mut pool: Vec<String> = self.builtin_names.clone();
        for (v, n) in self.globals.iter().zip(self.module.names.iter()) {
            if v.is_some() && !self.builtin_names.contains(n) {
                pool.push(n.clone());
            }
        }
        let msg = format!("找不到名字「{name}」");
        // ⚠️ 类型名要写 Python 侧那个**真名**（`SemanticNameError` 的
        // title「找不到这个名字」，E0301）：写「异常」的话 `e.类型` 与 `捕获`
        // 的匹配都对不上（R6.2 对齐）。
        match name_hint(&name, &pool) {
            Some(h) => err_with_hint(T_NAME, msg, h),
            None => err(T_NAME, msg),
        }
    }

    fn read_local(&self, fi: usize, slot: u32) -> Result<Val, JishiError> {
        let f = &self.frames[fi];
        let s = slot as usize;
        if !f.locals_set.get(s).copied().unwrap_or(false) {
            let code = &self.module.codes[f.code_idx];
            let name = code.local_names.get(s)
                .cloned().unwrap_or_else(|| format!("?局部{s}"));
            let hint = code.local_hints.iter()
                .find(|(k, _)| *k == s as i64)
                .map(|(_, v)| v.clone())
                .unwrap_or_else(|| unbound_hint(&name));
            return Err(err_with_hint(T_NAME, unbound_msg(&name), hint));
        }
        Ok(f.locals[s].clone())
    }

    /// M358：沙箱步数预算的一步（原 `budget_tick!` 宏定义在 `execute_frame` 里，
    /// 那个函数内的局部宏对本函数不可见，所以独立成小助手；只有 `budget` 特征才编）。
    #[cfg(feature = "budget")]
    #[inline]
    fn 预算一步(&mut self) -> Result<(), JishiError> {
        self.steps = self.steps.wrapping_add(1);
        if self.steps > self.step_limit {
            return Err(err_coded(
                "运行期错误", "E2000",
                format!("执行步数超过上限（{} 步）", self.step_limit)));
        }
        Ok(())
    }

    /// M358：载入局部/常量后紧接「第二个载入 + COMPARE（+ 条件跳）」或
    /// 「条件跳」的融合执行。只走标量比较（`标量比较` 返回 None 就原样交回
    /// 普通处理器，保证复杂比较/负数索引等行为一字不变）。
    #[inline]
    fn 快载比较跳(&mut self, fi: usize, cbase: usize, pc: usize, instrs: &[Instr])
        -> Result<Option<usize>, JishiError>
    {
        if self.feedback.is_some() || self.ir_单步 {
            return Ok(None);
        }
        let cur = match instrs.get(pc) { Some(x) => x, None => return Ok(None) };
        if cur.op != op::LOAD_FAST && cur.op != op::LOAD_CONST {
            return Ok(None);
        }
        let next = match instrs.get(pc + 1) { Some(x) => x, None => return Ok(None) };
        // 情况零：当前载入是第二个操作数（第一个已在栈顶，如 `类型(x) == "字典"`
        // 的 CALL 结果），后接 COMPARE（+ 条件跳）。标量比较不成不改栈。
        if next.op == op::COMPARE {
            let curval = if cur.op == op::LOAD_FAST {
                let slot = match usize::try_from(cur.a) { Ok(x) => x, Err(_) => return Ok(None) };
                let f = &self.frames[fi];
                if !f.locals_set.get(slot).copied().unwrap_or(false) {
                    return Ok(None);
                }
                f.locals[slot].clone()
            } else {
                let i = cbase + cur.a as usize;
                match self.module.consts.get(i) {
                    Some(v) => v.clone(),
                    None => return Ok(None),
                }
            };
            let 左 = match self.stack.last() {
                Some(v) => v,
                None => return Ok(None),
            };
            let Some(b) = 标量比较(next.a, 左, &curval) else {
                return Ok(None);
            };
            if let Some(j) = instrs.get(pc + 2) {
                if j.op == op::POP_JUMP_IF_FALSE || j.op == op::POP_JUMP_IF_TRUE {
                    self.stack.pop();
                    let 跳 = if j.op == op::POP_JUMP_IF_FALSE { !b } else { b };
                    if 跳 {
                        let t = j.a as usize;
                        #[cfg(feature = "budget")]
                        if t < pc + 2 { self.预算一步()?;; }
                        return Ok(Some(t));
                    }
                    return Ok(Some(pc + 3));
                }
            }
            self.stack.pop();
            self.stack.push(Val::Bool(b));
            return Ok(Some(pc + 2));
        }
        let 读局部 = |vm: &VM, slot: usize| -> Result<Val, JishiError> {
            let f = &vm.frames[fi];
            if !f.locals_set.get(slot).copied().unwrap_or(false) {
                let code = &vm.module.codes[f.code_idx];
                let name = code.local_names.get(slot)
                    .cloned().unwrap_or_else(|| format!("?局部{slot}"));
                return Err(err_with_hint(T_NAME, unbound_msg(&name), unbound_hint(&name)));
            }
            Ok(f.locals[slot].clone())
        };
        let 读常量 = |vm: &VM, idx: i64| -> Result<Val, JishiError> {
            let i = cbase + idx as usize;
            match vm.module.consts.get(i) {
                Some(v) => Ok(v.clone()),
                None => Err(err("运行期错误",
                    format!("字节码损坏：常量编号 {idx} 越界（一共 {} 个常量）",
                            vm.module.consts.len()))),
            }
        };
        // 情况一：单个载入 + 条件跳（真值判断，如 `如果 x:`）
        if next.op == op::POP_JUMP_IF_FALSE || next.op == op::POP_JUMP_IF_TRUE {
            let v = match cur.op {
                op::LOAD_FAST => match usize::try_from(cur.a) {
                    Ok(slot) => 读局部(self, slot)?,
                    Err(_) => return Ok(None),
                },
                _ => 读常量(self, cur.a)?,
            };
            let 真 = truthy(v);
            let 跳 = if next.op == op::POP_JUMP_IF_FALSE { !真 } else { 真 };
            if 跳 {
                let t = next.a as usize;
                #[cfg(feature = "budget")]
                if t < pc + 1 { self.预算一步()?;; }
                return Ok(Some(t));
            }
            return Ok(Some(pc + 2));
        }
        // 情况二：两个载入 + COMPARE + 可选条件跳
        if next.op != op::LOAD_FAST && next.op != op::LOAD_CONST {
            return Ok(None);
        }
        let cmp_ins = match instrs.get(pc + 2) {
            Some(x) if x.op == op::COMPARE => x,
            _ => return Ok(None),
        };
        let 读 = |vm: &VM, ins: &Instr, 位: usize| -> Result<Val, JishiError> {
            match ins.op {
                op::LOAD_FAST => match usize::try_from(ins.a) {
                    Ok(slot) => 读局部(vm, slot),
                    Err(_) => Err(err("运行期错误", "字节码损坏：局部槽下标为负")),
                },
                op::LOAD_CONST => 读常量(vm, ins.a),
                _ => Err(err("运行期错误", "内部：融合载入不是局部/常量")),
            }
        };
        let l = 读(self, cur, pc)?;
        let r = match 读(self, next, pc + 1) {
            Ok(v) => v,
            Err(e) => {
                self.frames[fi].ip = pc + 1;
                return Err(e);
            }
        };
        let b = match 标量比较(cmp_ins.a, &l, &r) {
            Some(b) => b,
            None => return Ok(None),
        };
        if let Some(j) = instrs.get(pc + 3) {
            if j.op == op::POP_JUMP_IF_FALSE || j.op == op::POP_JUMP_IF_TRUE {
                let 跳 = if j.op == op::POP_JUMP_IF_FALSE { !b } else { b };
                if 跳 {
                    let t = j.a as usize;
                    #[cfg(feature = "budget")]
                    if t < pc + 3 { self.预算一步()?;; }
                    return Ok(Some(t));
                }
                return Ok(Some(pc + 4));
            }
        }
        self.stack.push(Val::Bool(b));
        Ok(Some(pc + 3))
    }

    fn execute_frame(&mut self, start_fi: usize) -> Result<Flow, JishiError> {
        // 🔴 M163：**函数调用不再返回这个函数**。
        //
        // 以前 CALL 压完帧就 `return Ok(Flow::Call)`，外层 `execute` 再
        // `execute_frame(fi)` 进来 —— 一次调用要**退出并重进这个几千行的指令循环**
        // （大函数 prologue/epilogue + 重新取 module/instrs）。
        // 实测一次基石函数调用 **约 430 ns**（纯循环迭代只要 98 ns），
        // CPython 约 50~80 ns，而且「每多一层调用」都稳定付 430 ns ——
        // 说明钱就花在这条往返上，不是分配（改分配只快了 2.6%）。
        //
        // 现在 CALL / RETURN 在**同一个循环里**换帧继续（CPython 的 CALL 就是这么做的）。
        // `start_depth` 记住「进来时的帧深」：弹回到它就交回外层（外层负责 pop 与
        // `stop_at` 判断）；没弹到就继续跑调用者的下一条指令。
        let start_depth = self.frames.len();
        let mut fi = start_fi;
        let mut code_idx = self.frames[fi].code_idx;
        let mut ip = self.frames[fi].ip;
        let mut base = self.frames[fi].base;
        // ⚠️ **不再克隆整个指令数组**（原来是 `code.instrs.clone()` —— 每进一次
        // 帧就一次堆分配 + 拷贝）。`module` 是 `Rc`，克隆一次只是引用计数 +1，
        // 于是能在**不借用 `self`** 的前提下长期借用 `instrs` —— 循环体里到处
        // 是 `self.xxx()`（要 `&mut self`），直接借用 `self.module` 会打架。
        // 🔴 M237：**不再长期持有 `module` 的 Rc 克隆**。
        // 原来克隆是为了让 `instrs: &[Instr]` 不借 `self`（M163 的优化）；现在
        // `instrs` 是独立的 `Rc<[Instr]>`，克隆就没必要了 —— 而它**必须**去掉：
        // 运行期加载包要 `Rc::make_mut(&mut self.module)` 原地追加，一旦这里的
        // 引用计数 ≥2，`make_mut` 就会深拷贝，正在跑的循环便看不到新追加的代码块
        // （症状：`index out of bounds: len is 1 but index is 3`）。
        let mut instrs: Rc<[Instr]> = 取指令(&self.module.codes[code_idx]);
        // 🔴 M237：本帧的表基址。单模块全是 0（行为与以前逐字节相同）；
        // 运行期加载包之后包里的 Code 基址非 0 —— 取表处必须加它，否则会
        // 取到主程序的常量/名字（症状是「静默取错值」，比报错难查得多）。
        let mut cbase = self.module.codes[code_idx].consts_base;
        let mut nbase = self.module.codes[code_idx].names_base;
        let mut kbase = self.module.codes[code_idx].kw_base;
        let mut gbase = self.module.codes[code_idx].codes_base;

        // R8.1：**步数预算** —— 「一步」= **回跳一次**（循环走完一圈）。
        //
        // 只在**回跳**的跳转分支上调它（`op::JUMP` / 条件跳转 / `op::FOR_ITER`），
        // 于是直线代码一个字节都不多花。⚠️ 我把这个判断放在循环顶试过
        // （每条指令都过一遍）—— 实测 **1.068x**（8M 次循环迭代、交错 A/B、
        // 稳定复现，同一次里「同一份二进制的两份拷贝」只有 1.005x，所以不是噪声）。
        //
        // ⚠️ 整个宏**只在 `budget` 特征下存在**：连「回跳处多一次比较」也不想让
        // 原生宿主付（那是它的热路径）。调用点用 `#[cfg(feature = "budget")]` 包着，
        // 关掉特征时那几行**整个消失** ⇒ 生成码与加这个功能之前一致。
        //
        // ⚠️ 这条预算**兜不住没有回跳的失控**（比如无限递归）—— 那种在 wasm 上会撞
        // 栈上限、由浏览器抛 `RuntimeError`，JS 侧照样接得住（见 `jishi-wasm`）。
        #[cfg(feature = "budget")]
        macro_rules! budget_tick {
            () => {{
                self.steps = self.steps.wrapping_add(1);
                if self.steps > self.step_limit {
                    return Err(err_coded(
                        "运行期错误", "E2000",
                        format!("执行步数超过上限（{} 步）", self.step_limit)));
                }
            }};
        }

        loop {
            if ip >= instrs.len() {
                return Ok(Flow::Return);
            }
            // 沙箱：上一条指令把 stdout 撑爆了 → 就在这条边界上报错（M9.1）。
            // 位置由 `fill_error_loc` 补：那时 `frame.ip` 还指着**那条写入的指令**。
            if self.output_overflow {
                let lim = self.output_limit.unwrap_or(0);
                // ⚠️ 自带 `E2000`（Python 侧这三条沙箱错误都是 `RunError`，
                // 而 `error_code` 表里「运行期错误」故意没配码）。
                return Err(err_coded("运行期错误", "E2000",
                                     format!("输出超过上限（{lim} 字符）")));
            }
            // M351：IR 单步模式 —— 走完一条字节码指令就交回 IR 解释器校验。
            // 默认关（一个恒假分支，与原循环热路径开销可忽略）。
            if self.ir_单步 {
                if self.ir_已走 {
                    self.ir_已走 = false;
                    self.frames[fi].ip = ip;
                    return Ok(Flow::Step);
                }
                self.ir_已走 = true;
            }
            // R8.1：**步数预算**只在**回跳**处记（见 `op::JUMP` 那几个分支的调用）。
            // 直线执行的代码**一个字节都不多花** —— 这是量出来的结论，不是猜的：
            // 把这条判断放在循环顶（每条指令都过一遍）实测是 **1.068x**，
            // 8M 次循环迭代的负载上稳定复现。
            // M56：把「正跑到哪一条」写回帧 —— 出错冒泡到 `execute` 时，
            // 靠它查「第几行第几列」（见 `fill_error_loc`）。
            // 每步一次写回的代价可忽略，换来的是**全部**报错自动带位置。
            self.frames[fi].ip = ip;
            let ins = &instrs[ip];
            let pc = ip;
            ip += 1;

            // M362：`jishi 剖析` 指令/行/采样钩子（默认关闭 ⇒ 只多一次 is_some 判断）
            if self.剖面.is_some() {
                let 帧深 = self.frames.len();
                if let Some(p) = self.剖面.as_mut() {
                    p.记指令(code_idx, pc, ins.op, 帧深);
                }
            }

            // M352：反馈采集（默认 `None`，仅按需开启）—— 到达该指令点时的栈顶标签
            // （即前一条指令的结果 / 当前指令的操作数；M356–M358 的特化排序用）。
            if self.feedback.is_some() {
                if let Some(v) = self.stack.last() {
                    let 标 = crate::feedback::值标签(v);
                    if let Some(fb) = self.feedback.as_mut() {
                        fb.记操作数类型(code_idx as u32, pc as u32, 标);
                    }
                }
            }

            #[cfg(feature = "vmprofile")]
            {
                let 帧深 = self.frames.len();
                if let Some(p) = self.prof.as_mut() {
                    p.tick(code_idx, ins.op, 帧深);
                }
            }

            match ins.op {
                op::LOAD_CONST => {
                    if self.feedback.is_none() && !self.ir_单步 {
                        if let Some(新ip) = self.快载比较跳(fi, cbase, pc, &instrs)? {
                            ip = 新ip;
                            continue;
                        }
                    }
                    // M161：**边界检查**（不再直接下标）。一份被改过的字节码可以让
                    // `a` 指到常量池外面 —— 以前这里直接 panic，现在给中文报错。
                    let c = match self.module.consts.get(cbase + ins.a as usize) {
                        Some(v) => v.clone(),
                        None => return Err(err(
                            "运行期错误",
                            format!("字节码损坏：常量编号 {} 越界（一共 {} 个常量）",
                                    ins.a, self.module.consts.len()),
                        )),
                    };
                    self.stack.push(c);
                }
                // **M247 扩展**：顶层变量的超指令。`a`/`b` 是**名字下标**
                // （不是局部槽），所以基址用 `nbase + …`。
                op::BIN_GG | op::BIN_GC => {
                    let l = self.读全局(nbase + ins.a as usize)?;
                    let r = if ins.op == op::BIN_GG {
                        self.读全局(nbase + ins.b as usize)?
                    } else {
                        match self.module.consts.get(cbase + ins.b as usize) {
                            Some(v) => v.clone(),
                            None => return Err(err(T_NAME, format!(
                                "字节码里的常量下标越界（{}）", ins.b))),
                        }
                    };
                    if ins.c == 0 {
                        if let (Val::Str(a), Val::Str(b)) = (&l, &r) {
                            self.stack.push(Val::Str(jstr::JStr::拼接(a.as_str(), b.as_str())));
                            continue;
                        }
                    }
                    let out = binop(ins.c, l, r)?;
                    self.stack.push(out);
                }
                op::LOAD_GLOBAL => {
                    let slot = nbase + ins.a as usize;
                    match self.globals.get(slot).and_then(|v| v.as_ref()).cloned() {
                        Some(v) => self.stack.push(v),
                        None => {
                            // ⚠️ 只有**报错路径**才去碰名字字符串 / 候选名池：
                            // 正常路径上一分钱都不花（M56 的老规矩）。
                            let name = self.module.names.get(slot).cloned()
                                .unwrap_or_else(|| format!("?全局{slot}"));
                            // 候选池 = **全部内建** + 「本文件里已定义的用户全局」。
                            // ⚠️ 不能只拿「names 里已定义的槽位」：内建里有一堆名字
                            // 本文件根本没出现（`长渡` 的提示要说「长度」，而
                            // `names` 里没有「长度」）。顺序无所谓 —— `close_matches`
                            // 有全序排序（分数降序 + 同分名字降序）。
                            let mut pool: Vec<String> = self.builtin_names.clone();
                            for (v, n) in self.globals.iter().zip(self.module.names.iter()) {
                                if v.is_some() && !self.builtin_names.contains(n) {
                                    pool.push(n.clone());
                                }
                            }
                            let msg = format!("找不到名字「{name}」");
                            // ⚠️ 类型名要写 Python 侧那个**真名**（`SemanticNameError`
                            // 的 title「找不到这个名字」，E0301）：写「异常」的话
                            // `e.类型` 与 `捕获` 的匹配都对不上（R6.2 对齐）。
                            return Err(match name_hint(&name, &pool) {
                                Some(h) => err_with_hint(T_NAME, msg, h),
                                None => err(T_NAME, msg),
                            });
                        }
                    }
                }
                op::STORE_GLOBAL => {
                    let v = self.stack.pop().unwrap_or(Val::None_);
                    // 🔴 M237：与 `LOAD_GLOBAL` **必须同一个基址**。
                    // 少了 `nbase` 就是「写 slot 3、读 slot 9」——包里的名字永远读不到
                    // （症状：加载包时报「找不到名字 __本地包_X__」，而指令看着完全正常）。
                    if let Some(cell) = self.globals.get_mut(nbase + ins.a as usize) {
                        *cell = Some(v);
                    }
                }
                op::LOAD_FAST => {
                    if self.feedback.is_none() && !self.ir_单步 {
                        if let Some(新ip) = self.快载比较跳(fi, cbase, pc, &instrs)? {
                            ip = 新ip;
                            continue;
                        }
                        // M358：`LOAD_FAST x; GET_ATTR f` 的实例字段命中直读
                        // （属性缓存命中时省一次派发与压弹；未命中/非实例
                        // 照常压值后让 GET_ATTR 走原路，报错与缓存逻辑不变）。
                        if let Some(g) = instrs.get(pc + 1) {
                            if g.op == op::GET_ATTR {
                                let slot = ins.a as usize;
                                if self.frames[fi].locals_set.get(slot).copied().unwrap_or(false) {
                                    let 值们 = &self.frames[fi].locals[slot];
                                    if let Val::Instance(inst_rc) = 值们 {
                                        let 缓存槽 = (code_idx.wrapping_mul(0x9E37_79B1)
                                            ^ ((pc + 2) as usize))
                                            & (属性缓存槽数 - 1);
                                        if let Some(项) = &self.attr_cache[缓存槽] {
                                            let name = &self.module.names[nbase + g.a as usize];
                                            let b = inst_rc.borrow();
                                            if b.id == 项.实例 && b.class.id == 项.类
                                                && b.版本 == 项.版本
                                                && 项.名 == name.as_str()
                                                && b.class.class_vars.borrow().is_empty()
                                            {
                                                let v = 项.值.clone();
                                                self.stack.push(v);
                                                ip = pc + 2;
                                                continue;
                                            }
                                        }
                                    }
                                    self.stack.push(值们.clone());
                                    // 后续 GET_ATTR 在 ip（= pc+1）处由主循环照常执行
                                    continue;
                                }
                                // 未赋过值：让下面的原 LOAD_FAST 报同一句错
                            }
                        }
                    }
                    // 与 Python / Node 对齐：没赋过值就读 → 报「找不到名字」，
                    // **不许静默给 `空`**（M54）。`空` 是合法值，两者必须分得开。
                    // 🔴 局部槽**不加** `nbase` —— 槽位是**帧的**局部数组，与模块的名字表无关。
                    let f = &self.frames[fi];
                    let slot = ins.a as usize;
                    if !f.locals_set.get(slot).copied().unwrap_or(false) {
                        let code = &self.module.codes[f.code_idx];
                        let name = code.local_names.get(slot)
                            .cloned().unwrap_or_else(|| format!("?局部{slot}"));
                        // 文案与类型名都要照 Python 的 `runtime.unbound_local`：
                        // 「**赋值之前被用到**」而不是「找不到名字」—— 后者会让人以为
                        // 名字写错了。宿主原来两样都不一样（R6.2 对齐）。
                        // ⚠️ **提示语**：外层也有同名变量时用**按槽位**的那句
                        // （字节码 v3 的 `local_hints`，与 Python 同源）；没有就用
                        // 通用那句。R6.2 时这份数据不在格式里，只能给通用的（R6.6 收）。
                        let hint = code.local_hints.iter()
                            .find(|(k, _)| *k == slot as i64)
                            .map(|(_, v)| v.clone())
                            .unwrap_or_else(|| unbound_hint(&name));
                        return Err(err_with_hint(T_NAME, unbound_msg(&name), hint));
                    }
                    let v = f.locals[slot].clone();
                    self.stack.push(v);
                }
                op::STORE_FAST => {
                    let v = self.stack.pop().unwrap_or(Val::None_);
                    // 🔴 同上：局部槽不加基址
                    let slot = ins.a as usize;
                    self.frames[fi].locals[slot] = v;
                    self.frames[fi].locals_set[slot] = true;
                }
                op::LOAD_DEREF => {
                    // 读的是**单元里的值**（不是单元本身 —— 那是 `LOAD_CELL`）。
                    // M357：直接借帧里的单元引用（不再 clone `Rc`）。
                    let v = {
                        let f = &self.frames[fi];
                        let a = ins.a as usize;
                        let cell = if a < f.own {
                            &f.cells[a]
                        } else {
                            &f.free[a - f.own]
                        };
                        let c = cell.borrow();
                        if !c.set {
                            let name = cell_name(&self.module.codes[self.frames[fi].code_idx], a);
                            return Err(err_with_hint(
                                T_NAME, unbound_msg(&name), unbound_hint(&name)));
                        }
                        c.value.clone()
                    };
                    self.stack.push(v);
                }
                op::STORE_DEREF => {
                    let v = self.stack.pop().unwrap_or(Val::None_);
                    // ⚠️ **改单元里的值，不是换掉单元**（M54）：闭包抓走的是同一个
                    // `Rc<RefCell<Cell>>`，整体替换就断了 —— 见 `JCell` 的说明。
                    let f = &self.frames[fi];
                    let a = ins.a as usize;
                    let cell = if a < f.own {
                        &f.cells[a]
                    } else {
                        &f.free[a - f.own]
                    };
                    let mut c = cell.borrow_mut();
                    c.value = v;
                    c.set = true;
                }
                op::NEW_CELL => {
                    // **M231（块级作用域）**：把这一格换成一个**新单元** ——
                    // 这一轮造出来的闭包抓新单元，之前那些仍握着旧单元（值留在里面）。
                    // ⚠️ 只换自有单元（cellvars）那一段；自由变量那一段是外层的，
                    //    换掉等于把外层的变量割断（编译器不会给自由变量发这条）。
                    let i = ins.a as usize;
                    let f = &mut self.frames[fi];
                    if i < f.own {
                        f.cells[i] = new_cell();
                    } else {
                        // 兜底（正常不会发生）：物化一份 free 段再换，保持「只影响本帧」
                        let mut v = (*f.free).clone();
                        v[i - f.own] = new_cell();
                        f.free = Rc::new(v);
                    }
                }
                op::LOAD_CELL => {
                    // 压的是**单元本身**（共享的 `Rc`），好让 `MAKE_FUNCTION` 抓走
                    // 同一个 —— 「先捕获、后赋值」才成立（嵌套递归函数就靠这个，M54）。
                    let f = &self.frames[fi];
                    let a = ins.a as usize;
                    let cell = if a < f.own { &f.cells[a] } else { &f.free[a - f.own] };
                    self.stack.push(Val::Cell(Rc::clone(cell)));
                }
                op::BIN_OP => {
                    let r = self.stack.pop().unwrap_or(Val::None_);
                    let l = self.stack.pop().unwrap_or(Val::None_);
                    // M357：文本拼接内联快路径（一次 `JStr::拼接`）
                    if ins.a == 0 {
                        if let (Val::Str(a), Val::Str(b)) = (&l, &r) {
                            self.stack.push(Val::Str(jstr::JStr::拼接(a.as_str(), b.as_str())));
                            continue;
                        }
                    }
                    let out = binop(ins.a, l, r)?;
                    self.stack.push(out);
                }
                op::BIN_FF => {
                    // M247：`LOAD_FAST a + LOAD_FAST b + BIN_OP c` 合一。
                    // 两个操作数的未绑定检查都要做 —— 与分开的三条逐字相同。
                    let l = self.read_local(fi, ins.a as u32)?;
                    let r = self.read_local(fi, ins.b as u32)?;
                    if ins.c == 0 {
                        if let (Val::Str(a), Val::Str(b)) = (&l, &r) {
                            self.stack.push(Val::Str(jstr::JStr::拼接(a.as_str(), b.as_str())));
                            continue;
                        }
                    }
                    let out = binop(ins.c, l, r)?;
                    self.stack.push(out);
                }
                op::BIN_FC => {
                    // M247：`LOAD_FAST a + LOAD_CONST b + BIN_OP c` 合一。
                    let l = self.read_local(fi, ins.a as u32)?;
                    let r = match self.module.consts.get(cbase + ins.b as usize) {
                        Some(v) => v.clone(),
                        None => return Err(err(T_NAME, format!(
                            "字节码里的常量下标越界（{}）", ins.b))),
                    };
                    if ins.c == 0 {
                        if let (Val::Str(a), Val::Str(b)) = (&l, &r) {
                            self.stack.push(Val::Str(jstr::JStr::拼接(a.as_str(), b.as_str())));
                            continue;
                        }
                    }
                    let out = binop(ins.c, l, r)?;
                    self.stack.push(out);
                }
                op::COMPARE => {
                    let r = self.stack.pop().unwrap_or(Val::None_);
                    let l = self.stack.pop().unwrap_or(Val::None_);
                    // M357：标量比较内联快路径（文本相等 / 整数六种比较），
                    // 语义与 `compare` 逐条相同（不涉精确小数）。
                    // M358：紧接 `POP_JUMP_IF_FALSE/TRUE` 时直接判跳（省一次栈
                    // 往返与派发；反馈/IR 单步模式不融合，保持观测口径）。
                    if let Some(b) = 标量比较(ins.a, &l, &r) {
                        if self.feedback.is_none() && !self.ir_单步 {
                            if let Some(next) = instrs.get(ip) {
                                if next.op == op::POP_JUMP_IF_FALSE || next.op == op::POP_JUMP_IF_TRUE {
                                    let 跳 = if next.op == op::POP_JUMP_IF_FALSE { !b } else { b };
                                    if 跳 {
                                        let t = next.a as usize;
                                        #[cfg(feature = "budget")]
                                        if t < ip { budget_tick!(); }
                                        ip = t;
                                    } else {
                                        ip += 1;
                                    }
                                    continue;
                                }
                            }
                        }
                        self.stack.push(Val::Bool(b));
                        continue;
                    }
                    let out = compare(ins.a, l, r)?;
                    self.stack.push(out);
                }
                op::UNARY_OP => {
                    let v = self.stack.pop().unwrap_or(Val::None_);
                    let out = if ins.a == 0 { unary_neg(v)? } else { Val::Bool(!truthy(v)) };
                    self.stack.push(out);
                }
                op::JUMP => {
                    let t = ins.a as usize;
                    // M352：回边 / 分支热度（先记，JIT 接走时也不丢）
                    if self.feedback.is_some() {
                        let 回 = t < ip;
                        if let Some(fb) = self.feedback.as_mut() {
                            if 回 {
                                fb.记回边(code_idx as u32, pc as u32);
                            } else {
                                fb.记分支(code_idx as u32, pc as u32, true);
                            }
                        }
                    }
                    #[cfg(feature = "budget")]
                    if t < ip { budget_tick!(); }   // 回跳 ⇒ 记一步
                    // M180：**回边**就是唯一的「热点信号」。
                    //
                    // 为什么只认回跳：JIT 编的是「循环」，而循环在字节码里的唯一
                    // 特征就是「有一条跳回去的 `JUMP`」。函数调用次数、指令条数
                    // 那些信号都要额外的计数点（每条指令都过一遍）—— M163 量过，
                    // 那会把解释器拖慢 6%。
                    //
                    // ⚠️ 计数的**下标**是这条回跳指令本身（`ip - 1`，因为上面
                    // 已经 `ip += 1` 了），抬头就是它跳回去的地方。
                    #[cfg(feature = "jit")]
                    if t < ip && self.jit.开着() && self.jit.记一步(code_idx, ip - 1) {
                        let 曾编好 = matches!(
                            self.jit.取(code_idx, ip - 1),
                            Some(Some(_))
                        );
                        if let Some(新ip) = {
                            // 借一下 module 再交出去：`试jit` 要 `&Module` 而外层要
                            // `&mut self`。用一个**局部 Rc** 中转（只活这一句，
                            // 不会影响 `包.加载` 时的 `make_mut` 原地追加 ——
                            // JIT 只编译、不执行，期间不会触发加载）。
                            let 模 = Rc::clone(&self.module);
                            self.试jit(fi, code_idx, t, ip - 1, &模)?
                        } {
                            ip = 新ip;
                            continue;
                        }
                        if 曾编好 {
                            // M362：已编好的循环这次没进（守卫不符 / 元素类型变化）
                            if self.剖面.is_some() {
                                let 名 = self.module.codes.get(code_idx)
                                    .map(|c| c.name.clone()).unwrap_or_default();
                                let 行 = self.module.codes.get(code_idx)
                                    .and_then(|c| c.instrs.get(t)).map(|i| i.line);
                                self.记去优化(&名, "循环守卫失败（退回解释器）", 行, None);
                            }
                        }
                    }
                    ip = t;
                }
                op::POP_JUMP_IF_FALSE => {
                    let v = self.stack.pop().unwrap_or(Val::None_);
                    let 真 = truthy(v);
                    if self.feedback.is_some() {
                        if let Some(fb) = self.feedback.as_mut() {
                            fb.记分支(code_idx as u32, pc as u32, 真);
                        }
                    }
                    if !真 {
                        let t = ins.a as usize;
                        #[cfg(feature = "budget")]
                        if t < ip { budget_tick!(); }
                        ip = t;
                    }
                }
                op::POP_JUMP_IF_TRUE => {
                    let v = self.stack.pop().unwrap_or(Val::None_);
                    let 真 = truthy(v);
                    if self.feedback.is_some() {
                        if let Some(fb) = self.feedback.as_mut() {
                            fb.记分支(code_idx as u32, pc as u32, 真);
                        }
                    }
                    if 真 {
                        let t = ins.a as usize;
                        #[cfg(feature = "budget")]
                        if t < ip { budget_tick!(); }
                        ip = t;
                    }
                }
                op::JUMP_IF_FALSE_OR_POP => {
                    let top = self.stack.last().cloned().unwrap_or(Val::None_);
                    let 真 = truthy(top);
                    if self.feedback.is_some() {
                        if let Some(fb) = self.feedback.as_mut() {
                            fb.记分支(code_idx as u32, pc as u32, 真);
                        }
                    }
                    if 真 { self.stack.pop(); } else {
                        let t = ins.a as usize;
                        #[cfg(feature = "budget")]
                        if t < ip { budget_tick!(); }
                        ip = t;
                    }
                }
                op::POP_TOP => { self.stack.pop(); }
                op::DUP_TOP => {
                    let v = self.stack.last().cloned().unwrap_or(Val::None_);
                    self.stack.push(v);
                }
                op::DUP_TWO => {
                    let len = self.stack.len();
                    let a = self.stack[len - 2].clone();
                    let b = self.stack[len - 1].clone();
                    self.stack.push(a); self.stack.push(b);
                }
                op::ROT_TWO => {
                    let len = self.stack.len();
                    self.stack.swap(len - 1, len - 2);
                }
                op::ROT_THREE => {
                    let len = self.stack.len();
                    let a = self.stack[len - 3].clone();
                    let b = self.stack[len - 2].clone();
                    let c = self.stack[len - 1].clone();
                    self.stack[len - 3] = c;
                    self.stack[len - 2] = a;
                    self.stack[len - 1] = b;
                }
                // **M322**：`LOAD_x a + GET_ATTR b + CALL 0` 合一的超指令（无参方法调用）。
                // 语义与那三条完全等价：取属性报错用原 GET_ATTR 的列（`ins.c`），
                // 调用点 / 调用报错用 CALL 的列（`ins.line` / `ins.col`）。
                // 实例方法直接从类方法表拿 `Rc<Func>` 压帧，**不造中间 `Val::UserMethod`**。
                op::CALLM_FF | op::CALLM_GG => {
                    let call_line = ins.line;
                    let call_col = ins.col;
                    let attr_col = ins.c;
                    // M357：只记槽号，报错路径才取名字（原来每次 `自身.方法()` 都
                    // clone 一个 String —— 自举前端里方法调用上百万次）。
                    let 来源槽: Option<usize> = if ins.op == op::CALLM_FF {
                        Some(ins.a as usize)
                    } else {
                        None
                    };
                    let obj = if ins.op == op::CALLM_FF {
                        let slot = ins.a as usize;
                        let f = &self.frames[fi];
                        if !f.locals_set.get(slot).copied().unwrap_or(false) {
                            let code = &self.module.codes[self.frames[fi].code_idx];
                            let name = code.local_names.get(slot).cloned()
                                .unwrap_or_else(|| format!("?局部{slot}"));
                            return Err(err_with_hint(
                                T_NAME, unbound_msg(&name), unbound_hint(&name)));
                        }
                        f.locals[slot].clone()
                    } else {
                        let gi = nbase + ins.a as usize;
                        let gn = self.module.names.get(gi).cloned().unwrap_or_default();
                        match self.globals.get(gi).cloned().flatten() {
                            Some(v) => v,
                            None => return Err(err("名称错误",
                                format!("找不到名字「{gn}」"))),
                        }
                    };
                    // M352：方法调用点的接收者标签与形状
                    if self.feedback.is_some() {
                        let 标 = crate::feedback::值标签(&obj);
                        let 形 = crate::feedback::形状标签(&obj);
                        if let Some(fb) = self.feedback.as_mut() {
                            fb.记属性(code_idx as u32, pc as u32, 标, 形.as_deref());
                        }
                    }
                    let 名下标 = nbase + ins.b as usize;
                    let mut 直调: Option<(Rc<Func>, JInst)> = None;
                    let mut 属性值: Option<Val> = None;
                    // M322：复用属性访问的内联缓存（同一指令点重复调用同一实例的
                    // 同一个方法）。命中时只克隆 `Rc<Func>`，**不查两张哈希表、
                    // 也不造中间 `Val::UserMethod`**。
                    let 缓存槽 = (code_idx.wrapping_mul(0x9E37_79B1)
                                  ^ (ip as usize)) & (属性缓存槽数 - 1);
                    {
                        let name = &self.module.names[名下标];
                        match obj {
                            Val::Instance(inst_rc) => {
                                let mut 命中函数: Option<Rc<Func>> = None;
                                let mut 命中其它: Option<Val> = None;
                                if let Some(项) = &self.attr_cache[缓存槽] {
                                    let b = inst_rc.borrow();
                                    if b.id == 项.实例 && b.class.id == 项.类
                                        && b.版本 == 项.版本
                                        && 项.名 == name.as_str()
                                        && b.class.class_vars.borrow().is_empty()
                                    {
                                        match &项.值 {
                                            Val::UserMethod { func, .. } =>
                                                命中函数 = Some(Rc::clone(func)),
                                            v => 命中其它 = Some(v.clone()),
                                        }
                                    }
                                }
                                if let Some(func) = 命中函数 {
                                    #[cfg(feature = "vmprofile")]
                                    if let Some(p) = self.prof.as_mut() { p.on_ic(true); }
                                    if let Some(p) = self.剖面.as_mut() { p.记缓存(true); }
                                    直调 = Some((func, inst_rc));
                                } else if let Some(v) = 命中其它 {
                                    #[cfg(feature = "vmprofile")]
                                    if let Some(p) = self.prof.as_mut() { p.on_ic(true); }
                                    if let Some(p) = self.剖面.as_mut() { p.记缓存(true); }
                                    属性值 = Some(v);
                                } else {
                                    #[cfg(feature = "vmprofile")]
                                    if let Some(p) = self.prof.as_mut() { p.on_ic(false); }
                                    if let Some(p) = self.剖面.as_mut() { p.记缓存(false); }
                                    // 缓存未命中：字段 → 类变量 → 类方法（与 GET_ATTR 同序）
                                    let mut 找到 = false;
                                    let mut 快方法: Option<Rc<Func>> = None;
                                    let mut 缓存项: Option<属性缓存项> = None;
                                    {
                                        let b = inst_rc.borrow();
                                        if let Some(v) = b.fields.get(name.as_str()) {
                                            属性值 = Some(v.clone());
                                            找到 = true;
                                            if b.class.class_vars.borrow().is_empty() {
                                                缓存项 = Some(属性缓存项 {
                                                    名: name.to_string(),
                                                    实例: b.id, 类: b.class.id, 版本: b.版本,
                                                    值: v.clone(),
                                                });
                                            }
                                        } else {
                                            let vars = b.class.class_vars.borrow();
                                            let 类变量空 = vars.is_empty();
                                            if !类变量空 {
                                                if let Some(v) = vars.get(name.as_str()) {
                                                    属性值 = Some(v.clone());
                                                    找到 = true;
                                                }
                                            }
                                            if !找到 {
                                                if let Some(Val::Func(fu)) =
                                                    b.class.methods.get(name.as_str())
                                                {
                                                    快方法 = Some(Rc::clone(fu));
                                                    找到 = true;
                                                    if 类变量空 {
                                                        缓存项 = Some(属性缓存项 {
                                                            名: name.to_string(),
                                                            实例: b.id, 类: b.class.id,
                                                            版本: b.版本,
                                                            值: Val::UserMethod {
                                                                func: Rc::clone(fu),
                                                                instance: Rc::clone(&inst_rc),
                                                            },
                                                        });
                                                    }
                                                }
                                            }
                                        }
                                    }
                                    if let Some(项) = 缓存项 {
                                        self.attr_cache[缓存槽] = Some(项);
                                    }
                                    if let Some(fu) = 快方法 {
                                        直调 = Some((fu, inst_rc));
                                    } else if !找到 {
                                        match instance_attr_after_fields(&inst_rc, name) {
                                            Ok(v) => 属性值 = Some(v),
                                            Err(mut e) => {
                                                if e.line.is_none() {
                                                    e.line = Some(call_line);
                                                    e.col = Some(attr_col);
                                                }
                                                return Err(e);
                                            }
                                        }
                                    }
                                }
                            }
                            other => match get_attr(other.clone(), name, call_line, attr_col) {
                                Ok(v) => 属性值 = Some(v),
                                Err(mut e) => {
                                    if e.line.is_none() {
                                        e.line = Some(call_line);
                                        e.col = Some(attr_col);
                                    }
                                    if let Some(槽) = 来源槽 {
                                        let code = &self.module.codes[self.frames[fi].code_idx];
                                        if let Some(名) = code.local_names.get(槽) {
                                            if 全局有同名模块(&self.module.names, &self.globals, 名)
                                                && !matches!(other, Val::Module(..))
                                            {
                                                追加阴影提示(&mut e, 名, name,
                                                             &type_label(&other));
                                            }
                                        }
                                    }
                                    return Err(e);
                                }
                            },
                        }
                    }
                    if let Some((func, inst)) = 直调 {
                        if self.feedback.is_some() {
                            let 目标 = format!("代码#{}", func.code_idx);
                            if let Some(fb) = self.feedback.as_mut() {
                                fb.记调用(code_idx as u32, pc as u32, &目标);
                            }
                        }
                        // 不造 `Val::UserMethod`：实参就是「实例自身」一个值。
                        // M322：简单方法走 `push_method_frame_fast`（跳过通用绑定）。
                        let fn_base = self.stack.len();
                        self.push_method_frame_fast(
                            fi, ip, &func, inst, &[], fn_base, (call_line, call_col))?;
                        fi = self.frames.len() - 1;
                        code_idx = self.frames[fi].code_idx;
                        ip = self.frames[fi].ip;
                        base = self.frames[fi].base;
                        instrs = 取指令(&self.module.codes[code_idx]);
                        cbase = self.module.codes[code_idx].consts_base;
                        nbase = self.module.codes[code_idx].names_base;
                        kbase = self.module.codes[code_idx].kw_base;
                        gbase = self.module.codes[code_idx].codes_base;
                        continue;
                    }
                    let callee = 属性值.unwrap_or(Val::None_);
                    if self.feedback.is_some() {
                        let 目标 = crate::feedback::调用目标(&callee);
                        if let Some(fb) = self.feedback.as_mut() {
                            fb.记调用(code_idx as u32, pc as u32, &目标);
                        }
                    }
                    let fn_base = self.stack.len();
                    match callee {
                        Val::Func(f) => {
                            let r = self.push_func_frame(
                                Some((fi, ip)), &f, &[], &[], &[],
                                fn_base, (call_line, call_col), true);
                            r?;
                            fi = self.frames.len() - 1;
                            code_idx = self.frames[fi].code_idx;
                            ip = self.frames[fi].ip;
                            base = self.frames[fi].base;
                            instrs = 取指令(&self.module.codes[code_idx]);
                            cbase = self.module.codes[code_idx].consts_base;
                            nbase = self.module.codes[code_idx].names_base;
                            kbase = self.module.codes[code_idx].kw_base;
                            gbase = self.module.codes[code_idx].codes_base;
                            continue;
                        }
                        Val::Builtin(bd) => {
                            let out = (bd.f)(&[], self);
                            self.stack.push(out?);
                        }
                        Val::Class(c) => {
                            let inst = self.make_instance(*c, &[])?;
                            self.stack.push(Val::Instance(inst));
                        }
                        Val::RecordClass(rc) => {
                            let out = make_record(&rc, &[], &[], &[],
                                                  call_line, call_col);
                            self.stack.push(out?);
                        }
                        Val::VariantCtor(ctor) => {
                            let out = make_variant(&ctor, &[], &[], &[],
                                                   call_line, call_col);
                            self.stack.push(out?);
                        }
                        Val::UserMethod { func, instance } => {
                            let 一参 = [Val::Instance(instance)];
                            let r = self.push_func_frame(
                                Some((fi, ip)), &func, &一参, &[], &[],
                                fn_base, (call_line, call_col), false);
                            r?;
                            fi = self.frames.len() - 1;
                            code_idx = self.frames[fi].code_idx;
                            ip = self.frames[fi].ip;
                            base = self.frames[fi].base;
                            instrs = 取指令(&self.module.codes[code_idx]);
                            cbase = self.module.codes[code_idx].consts_base;
                            nbase = self.module.codes[code_idx].names_base;
                            kbase = self.module.codes[code_idx].kw_base;
                            gbase = self.module.codes[code_idx].codes_base;
                            continue;
                        }
                        Val::BoundMethod(bm) => {
                            let bm_pos = match bm.as_ref() {
                                BoundMethod::Builtin { line, col, .. } => Some((*line, *col)),
                            };
                            if let BoundMethod::Builtin { name, receiver, .. } = bm.as_ref() {
                                if name == "改" {
                                    if let Val::Variant(rv) = receiver.as_ref() {
                                        match variant_update(rv, &[], &[], &[],
                                                             call_line, call_col) {
                                            Ok(v) => self.stack.push(v),
                                            Err(mut e) => {
                                                if let Some((l, c)) = bm_pos {
                                                    if e.line.is_none() && l > 0 {
                                                        e.line = Some(l);
                                                        e.col = Some(c);
                                                    }
                                                }
                                                return Err(e);
                                            }
                                        }
                                        continue;
                                    }
                                    if let Val::Record(r) = receiver.as_ref() {
                                        match record_update(r, &[], &[], &[],
                                                            call_line, call_col) {
                                            Ok(v) => self.stack.push(v),
                                            Err(mut e) => {
                                                if let Some((l, c)) = bm_pos {
                                                    if e.line.is_none() && l > 0 {
                                                        e.line = Some(l);
                                                        e.col = Some(c);
                                                    }
                                                }
                                                return Err(e);
                                            }
                                        }
                                        continue;
                                    }
                                }
                            }
                            let bound_out = self.call_bound(bm.as_ref(), &[]);
                            match bound_out {
                                Ok(out) => self.stack.push(out),
                                Err(mut e) => {
                                    if let Some((l, c)) = bm_pos {
                                        if e.line.is_none() && l > 0 {
                                            e.line = Some(l);
                                            e.col = Some(c);
                                        }
                                    }
                                    return Err(e);
                                }
                            }
                        }
                        Val::ExcType(t) => {
                            self.stack.push(Val::Exc(Rc::new(ExcValue {
                                type_name: t.to_string(),
                                message: String::new(),
                                code: error_code(&t).map(|s| s.to_string()),
                                line: None,
                                col: None,
                                cause: None,
                                filename: self.module.filename.clone(),
                                hint: None,
                                trace: Vec::new(),
                                fix: None,
                            })));
                        }
                        Val::Module(name, _) => return Err(err_with_hint(
                            T_FUNC,
                            format!("模块「{name}」不能直接调用，要用「{name}.函数名(...)」"),
                            "模块名后面要接 `.函数名`；如果这个模块名原本是个内建函数（比如 `文本`），用别名导入：导入 文本 为 文本库".to_string())),
                        other => return Err(err_with_hint(
                            T_NOT_CALLABLE,
                            format!("「{}」不能调用", display(&other)),
                            "只有函数或带括号的对象才能调用".to_string())),
                    }
                }
                op::CALL => {
                    let nargs = ins.a as usize;
                    let kwi = ins.b;
                    // M357：单实参纯内建（类型 / 文本 / $文本 / 长度）快路径 ——
                    // 不走实参缓冲/截栈/弹函数三件套（自举前端这类调用上千万次）。
                    if nargs == 1 && kwi < 0 {
                        let fn_idx = self.stack.len().saturating_sub(2);
                        if let Some(Val::Builtin(bd)) = self.stack.get(fn_idx) {
                            let 快: Option<Val> = match bd.name {
                                "类型" => Some(match &self.stack[fn_idx + 1] {
                                    Val::Class(c) => Val::Str(format!("类 {}", c.name).as_str().into()),
                                    Val::Instance(inst) => Val::Str(
                                        format!("{} 实例", inst.borrow().class.name).as_str().into()
                                    ),
                                    Val::Record(r) => Val::Str((&*r.class.name).into()),
                                    Val::Variant(v) => Val::Str(
                                        format!("{} 实例", v.enum_cls.name).as_str().into()),
                                    Val::EnumClass(ec) => Val::Str(
                                        format!("枚举 {}", ec.name).as_str().into()),
                                    Val::VariantCtor(_) => Val::Str("变体构造器".into()),
                                    v => Val::Str(类型名(v).into()),
                                }),
                                "文本" | "$文本" => 标量转文本(&self.stack[fn_idx + 1]),
                                "长度" => match &self.stack[fn_idx + 1] {
                                    Val::Str(x) => Some(Val::Int(crate::jint::JInt::new(x.char_count() as i128))),
                                    Val::List(l) => Some(Val::Int(crate::jint::JInt::new(l.borrow().len() as i128))),
                                    Val::Dict(d) => Some(Val::Int(crate::jint::JInt::new(d.borrow().len() as i128))),
                                    Val::Set(st) => Some(Val::Int(crate::jint::JInt::new(st.borrow().len() as i128))),
                                    Val::Bytes(b) => Some(Val::Int(crate::jint::JInt::new(b.len() as i128))),
                                    _ => None,
                                },
                                _ => None,
                            };
                            if let Some(v) = 快 {
                                self.stack.truncate(fn_idx);
                                self.stack.push(v);
                                continue;
                            }
                        }
                    }
                    // M358：内建方法快路径（剖面最热的 `包含/获取/开头是/查找/…`）
                    // 与通用内建快路径（0–4 个位置实参）—— 不走 arg_buf 复用缓冲与
                    // 大 match 的通用路径；未命中一律落回原路径。
                    if kwi < 0 && nargs <= 2 {
                        let n = self.stack.len();
                        if n >= nargs + 1 {
                            let callee_idx = n - nargs - 1;
                            let 快 = match self.stack.get(callee_idx) {
                                Some(Val::BoundMethod(bm)) => match bm.as_ref() {
                                    BoundMethod::Builtin { name, receiver, line, col } => {
                                        match 快速内建方法(
                                            receiver.as_ref(), name.as_str(),
                                            &self.stack[callee_idx + 1..],
                                        ) {
                                            Some(r) => Some((r, *line, *col)),
                                            None => None,
                                        }
                                    }
                                },
                                _ => None,
                            };
                            if let Some((res, l, c)) = 快 {
                                self.stack.truncate(callee_idx);
                                match res {
                                    Ok(v) => {
                                        self.stack.push(v);
                                        continue;
                                    }
                                    Err(mut e) => {
                                        if e.line.is_none() && l > 0 {
                                            e.line = Some(l);
                                            e.col = Some(c);
                                        }
                                        return Err(e);
                                    }
                                }
                            }
                        }
                    }
                    if kwi < 0 && nargs <= 4 {
                        let fn_idx = self.stack.len().saturating_sub(nargs + 1);
                        // 通用内建方法（未被上面的热方法白名单覆盖）：仍省掉
                        // arg_buf / call_bound / reject_kwargs 的通用三件套。
                        let 快方法 = match self.stack.get(fn_idx) {
                            Some(Val::BoundMethod(bm)) => match bm.as_ref() {
                                BoundMethod::Builtin { name, receiver, line, col }
                                    if !(name.as_str() == "改"
                                        && matches!(receiver.as_ref(), Val::Record(_))) =>
                                {
                                    Some((std::rc::Rc::clone(bm), *line, *col))
                                }
                                _ => None,
                            },
                            _ => None,
                        };
                        if let Some((bm, l, c)) = 快方法 {
                            let mut arr = [Val::None_, Val::None_, Val::None_, Val::None_];
                            for j in 0..nargs {
                                arr[j] = self.stack[fn_idx + 1 + j].clone();
                            }
                            self.stack.truncate(fn_idx);
                            let BoundMethod::Builtin { name, receiver, .. } = bm.as_ref();
                            match call_builtin_method(self, name.as_str(),
                                                      (**receiver).clone(), &arr[..nargs])
                            {
                                Ok(v) => {
                                    self.stack.push(v);
                                    continue;
                                }
                                Err(mut e) => {
                                    if e.line.is_none() && l > 0 {
                                        e.line = Some(l);
                                        e.col = Some(c);
                                    }
                                    return Err(e);
                                }
                            }
                        }
                        if let Some(Val::Builtin(bd)) = self.stack.get(fn_idx) {
                            let f = bd.f;
                            let mut arr = [Val::None_, Val::None_, Val::None_, Val::None_];
                            for j in 0..nargs {
                                arr[j] = self.stack[fn_idx + 1 + j].clone();
                            }
                            self.stack.truncate(fn_idx);
                            match f(&arr[..nargs], self) {
                                Ok(v) => {
                                    self.stack.push(v);
                                    continue;
                                }
                                Err(e) => return Err(e),
                            }
                        }
                        // M358：用户方法（带实参的 `x.方法(...)`）简单形状直绑帧，
                        // 不再经 arg_buf + `insert(0, 实例)` + bind_args。
                        let 快用户方法 = match self.stack.get(fn_idx) {
                            Some(Val::UserMethod { func, instance }) => {
                                let code = &self.module.codes[func.code_idx];
                                let ok = func.defaults.is_none()
                                    && func.cells.is_empty()
                                    && code.params.len() == 1 + nargs
                                    && code.param_kind.iter().all(|k| *k == 0)
                                    && code.param_local.len() == code.params.len()
                                    && code.param_local.iter().all(|&x| x >= 0)
                                    && code.param_cell.iter().all(|&x| x < 0)
                                    && code.cellvars.is_empty()
                                    && code.freevars.is_empty();
                                if ok {
                                    Some((std::rc::Rc::clone(func),
                                          std::rc::Rc::clone(instance)))
                                } else {
                                    None
                                }
                            }
                            _ => None,
                        };
                        if let Some((func, inst)) = 快用户方法 {
                            let mut arr = [Val::None_, Val::None_, Val::None_, Val::None_];
                            for j in 0..nargs {
                                arr[j] = self.stack[fn_idx + 1 + j].clone();
                            }
                            self.stack.truncate(fn_idx);
                            self.push_method_frame_fast(
                                fi, ip, &func, inst, &arr[..nargs], fn_idx,
                                (ins.line, ins.col),
                            )?;
                            fi = self.frames.len() - 1;
                            code_idx = self.frames[fi].code_idx;
                            ip = self.frames[fi].ip;
                            base = self.frames[fi].base;
                            instrs = 取指令(&self.module.codes[code_idx]);
                            cbase = self.module.codes[code_idx].consts_base;
                            nbase = self.module.codes[code_idx].names_base;
                            kbase = self.module.codes[code_idx].kw_base;
                            gbase = self.module.codes[code_idx].codes_base;
                            continue;
                        }
                    }
                    let knames: Vec<String> = if kwi >= 0 { self.module.kw_names[kbase + kwi as usize].clone() } else { Vec::new() };
                    let nkw = knames.len();
                    let fn_base = self.stack.len() - (1 + nargs + nkw);
                    // 🔴 M179：实参拷进**复用缓冲**，不再每次 `to_vec()`。
                    //
                    // 为什么：`to_vec()` 是每次调用一次 malloc + 一次 free。
                    // 每次函数调用实测 266 ns（同机 CPython 约 80 ns），
                    // 这对堆操作占其中一成多；递归场景每次调用都摊这笔钱。
                    // 缓冲挂在 VM 上（`arg_buf`），进门 `clear()` + `extend_from_slice`
                    // —— 容量温了就**零分配**。
                    let mut 参 = std::mem::take(&mut self.arg_buf);
                    参.clear();
                    参.extend_from_slice(&self.stack[fn_base + 1 .. fn_base + 1 + nargs]);
                    let kwvals: Vec<Val> = if nkw > 0 { self.stack[fn_base + 1 + nargs ..].to_vec() } else { Vec::new() };
                    // 截栈 —— **只截到 fn 那一格**，回头把 fn 本身 `pop` 出来。
                    //
                    // 🔴 M215：原来是 `stack[fn_base].clone()` 再 `truncate(fn_base)`。
                    // 对 `Val::BoundMethod(Box<…>)` 来说那个 clone 是**深拷贝**：
                    // 一次 `Box::new` + 一次 `name: String` 分配 + 两份 memcpy。
                    // 方法调用密集的基准里，等于**每次调用白花两次 malloc**。
                    // 改成 pop 就是 move，零分配。
                    self.stack.truncate(fn_base + 1);
                    let fn_val = self.stack.pop().unwrap_or(Val::None_);
                    // M352：调用点目标集合（单态/多态/超多态）
                    if self.feedback.is_some() {
                        let 目标 = crate::feedback::调用目标(&fn_val);
                        if let Some(fb) = self.feedback.as_mut() {
                            fb.记调用(code_idx as u32, pc as u32, &目标);
                        }
                    }
                    // **M295：无参方法调用**（`c.取()`）的直路 —— 不碰实参缓冲。
                    // 原来这条路要走「take 缓冲 → clear → extend 空切片 → 再 insert(0, 实例)
                    // → 还缓冲」，全是为了 0 个实参。这里直接拿一个一元素数组建帧。
                    if nargs == 0 && nkw == 0 {
                        if let Val::UserMethod { func, instance } = &fn_val {
                            let 一参 = [Val::Instance(Rc::clone(instance))];
                            let r = self.push_func_frame(
                                Some((fi, ip)), func, &一参, &[], &[], fn_base,
                                (ins.line, ins.col), false);
                            r?;
                            fi = self.frames.len() - 1;
                            code_idx = self.frames[fi].code_idx;
                            ip = self.frames[fi].ip;
                            base = self.frames[fi].base;
                            instrs = 取指令(&self.module.codes[code_idx]);
                            cbase = self.module.codes[code_idx].consts_base;
                            nbase = self.module.codes[code_idx].names_base;
                            kbase = self.module.codes[code_idx].kw_base;
                            gbase = self.module.codes[code_idx].codes_base;
                            continue;
                        }
                    }
                    // M190：**函数级 JIT**。能走机器码就直接拿结果，不建帧。
                    // 判据见 D114 的「三道闸」——任何一条不满足都退回去走解释器。
                    //
                    // 🔴 整个 `if` 块都要 `cfg`：wasm 编译时 `jit` 特征关着，
                    // `试函数jit` 这个方法**根本不存在** —— 只给方法加 cfg 而漏了调用点，
                    // 本地 x86 编得过、wasm 那边直接 `E0599`（0.3.3 发版后 CI 三平台
                    // 全卡在「构建 wasm 引擎」上就是这么来的）。
                    // M361：带关键字实参的调用（`knames` 非空）一律不走 JIT/AOT 快路径：
                    // 那些快路径只拿到位置实参 `参`，吞掉关键字会静默算错 / 漏报
                    // 「没有叫…的参数」；交回下面的 `push_func_frame`（含 `bind_args`）。
                    #[cfg(feature = "jit")]
                    if knames.is_empty() {
                        if let Val::Func(f) = &fn_val {
                            // M354：显式 `--aot` 且校验通过的产物优先（AOT 编译码）
                            if let Some(v) = self.试aot(f, &参) {
                                self.arg_buf = 参;
                                self.stack.push(v);
                                continue;
                            }
                            if let Some(v) = self.试函数jit(f, &参) {
                                self.arg_buf = 参;
                                self.stack.push(v);
                                continue;
                            }
                            // M356：旧 JIT 接不住（或未到其阈值）的纯数值函数走 Tier 2
                            // （调用点单态直调缓存 + 拆箱快路径）
                            if let Some(v) = self.试tier2_调用点(f, &参, code_idx, pc) {
                                self.arg_buf = 参;
                                self.stack.push(v);
                                continue;
                            }
                            // M353：旧 JIT 接不住的纯函数走 Tier 1 整函数基线 JIT
                            if let Some(v) = self.试tier1(f, &参) {
                                self.arg_buf = 参;
                                self.stack.push(v);
                                continue;
                            }
                        }
                    }
                    match fn_val {
                        Val::Func(f) => {
                            let r = self.push_func_frame(Some((fi, ip)), &f, &参, &knames,
                                                         &kwvals, fn_base,
                                                         (ins.line, ins.col), true);
                            // 先把缓冲还回去再判错 —— 出错也照样复用（热路径不该丢容量）
                            self.arg_buf = 参;
                            r?;
                            // M163：**不返回**，在同一个循环里换到新帧继续跑。
                            fi = self.frames.len() - 1;
                            code_idx = self.frames[fi].code_idx;
                            ip = self.frames[fi].ip;
                            base = self.frames[fi].base;
                            instrs = 取指令(&self.module.codes[code_idx]);
                            cbase = self.module.codes[code_idx].consts_base;
                            nbase = self.module.codes[code_idx].names_base;
                            kbase = self.module.codes[code_idx].kw_base;
                            gbase = self.module.codes[code_idx].codes_base;
                            continue;
                        }
                        Val::Builtin(bd) => {
                            // 命名参数在这里映射回位置参数（M51）。以前是直接
                            // `bfn(&args, self)` —— kwargs 被**静默丢掉**：
                            // `加密.摘要("abc", 算法="md5")` 会悄悄用 sha256。
                            // M179：**没有命名参数时不要再拷一份**。
                            // `map_kwargs` 在 `knames` 为空时就是 `args.to_vec()` ——
                            // 而这份 `args` 上面刚拷过，等于每次内建调用两次堆分配。
                            // 基准「内建调用密集」实测每次内建调用 146 ns。
                            let out = if knames.is_empty() {
                                // 常见情形：没有命名参数 ⇒ **直接用实参缓冲**，
                                // 不再经 `map_kwargs` 拷一份（那原来是第二次堆分配）
                                (bd.f)(&参, self)
                            } else {
                                let mapped = map_kwargs(bd.name, &参, &knames, &kwvals)?;
                                (bd.f)(&mapped, self)
                            };
                            self.arg_buf = 参;
                            self.stack.push(out?);
                        }
                        Val::Class(c) => {
                            // M370：类构造也支持命名参数（与 Python 宿主一致：
                            // `甲(x = 1)` 按 `初始化` 形参名绑定；以前 Rust 一律
                            // 报「类「甲」暂不支持命名参数」）。
                            let inst = self.make_instance_kw(
                                *c, &参, &knames, &kwvals, ins.line, ins.col)?;
                            self.arg_buf = 参;
                            self.stack.push(Val::Instance(inst));
                        }
                        // 记录构造（M320）：位置参数按声明顺序 + 命名参数
                        Val::RecordClass(rc) => {
                            let out = make_record(&rc, &参, &knames, &kwvals,
                                                  ins.line, ins.col);
                            self.arg_buf = 参;
                            self.stack.push(out?);
                        }
                        // 枚举变体构造（M368）
                        Val::VariantCtor(ctor) => {
                            let out = make_variant(&ctor, &参, &knames, &kwvals,
                                                   ins.line, ins.col);
                            self.arg_buf = 参;
                            self.stack.push(out?);
                        }
                        // 🔴 M215：**用户方法内联**（`Val::UserMethod`），零分配。
                        // 它与下面 `Val::Func` 那条共用同一条压帧路径 —— 方法不过是
                        // 「首参预先绑定的函数」。
                        Val::UserMethod { func, instance } => {
                                    参.insert(0, Val::Instance(instance));
                                    let r = self.push_func_frame(Some((fi, ip)), &func, &参,
                                                                 &knames, &kwvals, fn_base,
                                                                 (ins.line, ins.col), false);
                                    self.arg_buf = 参;
                                    r?;
                                    fi = self.frames.len() - 1;
                                    code_idx = self.frames[fi].code_idx;
                                    ip = self.frames[fi].ip;
                                    base = self.frames[fi].base;
                                    instrs = 取指令(&self.module.codes[code_idx]);
                                    cbase = self.module.codes[code_idx].consts_base;
                                    nbase = self.module.codes[code_idx].names_base;
                                    kbase = self.module.codes[code_idx].kw_base;
                                    gbase = self.module.codes[code_idx].codes_base;
                            cbase = self.module.codes[code_idx].consts_base;
                            nbase = self.module.codes[code_idx].names_base;
                            kbase = self.module.codes[code_idx].kw_base;
                            gbase = self.module.codes[code_idx].codes_base;
                                    continue;
                        }
                        Val::BoundMethod(bm) => {
                            // ⚠️ **内建方法携带的「取属性位置」**（R6.6）：方法内部的
                            // 错要落在 `X.方法` 上（`a.追加()` 指那一列 `.`），
                            // 与 Python 的 `_BoundMethod.__call__` 同源。宿主以前
                            // 一路用指令位置（`(` 那一列），四种方法相关的错全差三列。
                            // 📌 模块属性（`数.开方`）走的是裸 `Builtin`、不是这里 ——
                            // 那边 Python 也用调用点，本来就一致。
                            let bm_pos = match bm.as_ref() {
                                BoundMethod::Builtin { line, col, .. } => Some((*line, *col)),
                            };
                            // M320：记录的「改」收命名参数 ⇒ 不走 reject_kwargs 那条路
                            if let BoundMethod::Builtin { name, receiver, .. } = bm.as_ref() {
                                if name == "改" {
                                    if let Val::Variant(rv) = receiver.as_ref() {
                                        let out = variant_update(rv, &参, &knames, &kwvals,
                                                                 0, 0);
                                        self.arg_buf = 参;
                                        match out {
                                            Ok(v) => self.stack.push(v),
                                            Err(mut e) => {
                                                if let Some((l, c)) = bm_pos {
                                                    if e.line.is_none() && l > 0 {
                                                        e.line = Some(l);
                                                        e.col = Some(c);
                                                    }
                                                }
                                                return Err(e);
                                            }
                                        }
                                        continue;
                                    }
                                    if let Val::Record(r) = receiver.as_ref() {
                                        let out = record_update(r, &参, &knames, &kwvals,
                                                                0, 0);
                                        self.arg_buf = 参;
                                        match out {
                                            Ok(v) => self.stack.push(v),
                                            Err(mut e) => {
                                                if let Some((l, c)) = bm_pos {
                                                    if e.line.is_none() && l > 0 {
                                                        e.line = Some(l);
                                                        e.col = Some(c);
                                                    }
                                                }
                                                return Err(e);
                                            }
                                        }
                                        continue;
                                    }
                                }
                            }
                            // ⚠️ **关键字参数要一起传下去**（R6.7）：`o.方法(不存在的名=1)`
                            // 的 kwargs 不许被静默丢掉（M51 修过同款）。
                            reject_kwargs("这个方法", &knames)?;
                            let bound_out = self.call_bound(bm.as_ref(), &参);
                            self.arg_buf = 参;
                            match bound_out {
                                Ok(out) => self.stack.push(out),
                                Err(mut e) => {
                                    // 只补「还没填过」的 —— 与 `fill_error_loc`
                                    // 同一条规矩（内层更准的不许被覆盖）。
                                    if let Some((l, c)) = bm_pos {
                                        if e.line.is_none() && l > 0 {
                                            e.line = Some(l);
                                            e.col = Some(c);
                                        }
                                    }
                                    return Err(e);
                                }
                            }
                        }
                        Val::ExcType(t) => {
                            reject_kwargs("异常类型", &knames)?;
                            let msg = 参.first().map(display).unwrap_or_default();
                            // ⚠️ **构造**一个异常对象，**不是**立刻抛（R7.4 修的）。
                            // Python 侧 `ExcType.__call__` 是 `self.cls(message)` —— 造出实例：
                            // `令 e = 值错误("x")` 之后 `类型(e)` 是「异常」、`e.消息` 拿得到，
                            // `捕获 值错误` 也接得住。宿主以前**直接 `Err`**，后果有两个：
                            // ① `令 e = 值错误("x")` 整个崩掉（Python 侧跑得好好的）；
                            // ② `抛出 值错误("x")` 的报错位置落在**参数那个 CALL 指令**上
                            //    （(1,7) 而不是 (1,1)）—— 三个 Python 执行器给的都是 (1,1)。
                            // 语料里没有「只构造不抛」的写法，所以这条一直是静默的
                            // （R7.4 的沙箱对拍把它照出来了）。
                            // 压栈而不是 `return` —— 与上面 `builtin =>` 那条一样，
                            // 调用完继续跑当前帧。
                            self.stack.push(Val::Exc(Rc::new(ExcValue {
                                type_name: t.to_string(),
                                message: msg,
                                code: error_code(&t).map(|s| s.to_string()),
                                // ⚠️ **不带位置**：与 Python `ExcType.__call__`
                                // （`self.cls(message)`，行列留空）一致。带上
                                // CALL 指令的行列会让 `抛出 值错误("x")` 报在
                                // 调用的括号上（8:15），而规范报在 `抛出`（8:9）。
                                line: None,
                                col: None,
                                cause: None,
                                filename: self.module.filename.clone(),
                                hint: None,
                                trace: Vec::new(),
                                fix: None,
                            })));
                        }
                        // 类型名与提示都照 Python 的 `runtime.call_value`：
                        // 「这个东西不能调用」是 `RunNotCallableError` 的 title（E2006），
                        // 写「运行期错误」会让 `e.类型` / `捕获` 都对不上（R6.2 对齐）。
                        // M152：**模块被当函数调用**是最常见的「学了个新语言」的坑
                        // （`导入 文本` 之后写 `文本(123)`）。Python 侧早就给了
                        // 「要用 文本.函数名(...)」这种能照做的说法，宿主原来只说
                        // 「「<模块 文本>」不能调用」—— 用户看不懂 `<模块 …>` 是啥。
                        // 三宿主现在同一句话、同一个码（Python `SemanticFuncError` E0302）。
                        Val::Module(name, _) => return Err(err_with_hint(
                            T_FUNC,
                            format!("模块「{name}」不能直接调用，\
要用「{name}.函数名(...)」"),
                            "模块名后面要接 `.函数名`；如果这个模块名原本是个内建函数\
（比如 `文本`），用别名导入：导入 文本 为 文本库".to_string())),
                        other => return Err(err_with_hint(
                            T_NOT_CALLABLE,
                            format!("「{}」不能调用", display(&other)),
                            "只有函数或带括号的对象才能调用".to_string())),
                    }
                }
                op::RETURN => {
                    let value = self.stack.pop().unwrap_or(Val::None_);
                    // `返回` 落在 try 块里时，先去跑最近的 finally（返回值挂起），
                    // 跑完在 END_FINALLY 处收尾。对齐 Python 侧 `_return_via_finally`。
                    match self.step_return(fi, value) {
                        ReturnStep::Jump(target) => { ip = target; }
                        ReturnStep::Done(v) => {
                            self.stack.truncate(base);
                            self.stack.push(v);
                            // M163：**弹回调用者继续跑**（不再返回外层再进来）。
                            // 只有弹到「进来时的帧深」才交回外层 —— 外层负责
                            // `pop_frame()` 与 `stop_at`（内建回调的同步调用）判断。
                            if self.frames.len() <= start_depth {
                                return Ok(Flow::Return);
                            }
                            self.frames[fi].ip = ip;
                            self.pop_frame();
                            fi = self.frames.len() - 1;
                            code_idx = self.frames[fi].code_idx;
                            ip = self.frames[fi].ip;
                            base = self.frames[fi].base;
                            instrs = 取指令(&self.module.codes[code_idx]);
                            cbase = self.module.codes[code_idx].consts_base;
                            nbase = self.module.codes[code_idx].names_base;
                            kbase = self.module.codes[code_idx].kw_base;
                            gbase = self.module.codes[code_idx].codes_base;
                        }
                    }
                }
                op::MAKE_FUNCTION => {
                    let code_idx = gbase + ins.a as usize;
                    let ncells = ins.b as usize;
                    let ndefaults = ins.c as usize;
                    let defaults = if ndefaults > 0 {
                        let n = self.stack.len();
                        // 🔴 存**紧凑尾部**，**不要** pad 成与形参表等长。
                        // 以前用 `Val::None_` 占位 → 与「默认值是 `空`」撞车
                        // （`函数 带默认(甲, 乙 = 空)` 省略乙会误报缺少参数）。
                        // 尾部这 `ndefaults` 个「普通参数」有默认值
                        // （`*参数` / `**选项` 不能有默认值、也不参与），
                        // `bind_params` 按 `first_def = npos - len` 折算即可。
                        // （2026-10-11 修；C VM 一直是这个写法。）
                        Some(self.stack.drain(n - ndefaults..).collect())
                    } else { None };
                    let cells = Rc::new(if ncells > 0 {
                        let n = self.stack.len();
                        let c: Vec<Val> = self.stack.drain(n - ncells..).collect();
                        c.into_iter().map(|v| match v {
                            // 共享**同一个**单元（`Rc` 克隆），不是拷值 —— M54 修
                            Val::Cell(rc) => rc,
                            _ => new_cell(),
                        }).collect()
                    } else { Vec::new() });
                    let name = self.module.codes[code_idx].name.clone();
                    #[cfg(feature = "vmprofile")]
                    crate::vmprof::记分配(crate::vmprof::类_闭包, 0);
                    crate::profiler::记分配(crate::profiler::类_闭包);
                    self.stack.push(Val::Func(Rc::new(Func {
                        name, code_idx, cells, defaults, id: next_obj_id(),
                        t2可试: std::cell::Cell::new(0),
                    })));
                }
                op::BUILD_LIST => {
                    let n = ins.a as usize;
                    let items = if n > 0 {
                        let l = self.stack.len();
                        self.stack.drain(l - n..).collect()
                    } else { Vec::new() };
                    self.stack.push(list_new(items));
                }
                op::BUILD_SLICE => {
                    // 分量按 起点→终点→步长 的顺序在栈上，缺省的不压栈，
                    // 所以要按位标志**倒着**弹
                    let flags = ins.a;
                    let step = if flags & 4 != 0 { Some(as_int(&self.stack.pop().unwrap())?) } else { None };
                    let stop = if flags & 2 != 0 { Some(as_int(&self.stack.pop().unwrap())?) } else { None };
                    let start = if flags & 1 != 0 { Some(as_int(&self.stack.pop().unwrap())?) } else { None };
                    if step == Some(0) {
                        return Err(err("值错误", "切片的步长不能为 0"));
                    }
                    self.stack.push(Val::Slice(Rc::new(SliceVal { start, stop, step })));
                }
                op::BUILD_DICT => {
                    let n = ins.a as usize;
                    let flat = if n > 0 {
                        let l = self.stack.len();
                        self.stack.drain(l - 2 * n..).collect()
                    } else { Vec::new() };
                    let mut pairs = Vec::new();
                    for i in (0..flat.len()).step_by(2) {
                        pairs.push((flat[i].clone(), flat[i + 1].clone()));
                    }
                    self.stack.push(dict_new(pairs));
                }
                op::GET_ATTR => {
                    // M352：属性读站点的接收者标签与形状
                    if self.feedback.is_some() {
                        if let Some(recv) = self.stack.last() {
                            let 标 = crate::feedback::值标签(recv);
                            let 形 = crate::feedback::形状标签(recv);
                            if let Some(fb) = self.feedback.as_mut() {
                                fb.记属性(code_idx as u32, pc as u32, 标, 形.as_deref());
                            }
                        }
                    }
                    // **M295：内联缓存快路径**（只认实例；别的接收者走下面的通用缓存/大分发）。
                    let 缓存槽 = (code_idx.wrapping_mul(0x9E37_79B1)
                                  ^ (ip as usize)) & (属性缓存槽数 - 1);
                    // ⚠️ 只借栈顶、**不 clone**：命中时用不到那个 `Val` 本身
                    if let Some(Val::Instance(inst_rc)) = self.stack.last() {
                        let mut 命中值: Option<Val> = None;
                        if let Some(项) = &self.attr_cache[缓存槽] {
                            let b = inst_rc.borrow();
                            if b.id == 项.实例 && b.class.id == 项.类
                                && b.版本 == 项.版本
                                && 项.名 == self.module.names[nbase + ins.a as usize].as_str()
                                && b.class.class_vars.borrow().is_empty()
                            {
                                命中值 = Some(项.值.clone());
                            }
                        }
                        if let Some(值) = 命中值 {
                            #[cfg(feature = "vmprofile")]
                            if let Some(p) = self.prof.as_mut() { p.on_ic(true); }
                            if let Some(p) = self.剖面.as_mut() { p.记缓存(true); }
                            self.stack.pop();
                            self.stack.push(值);
                            continue;
                        }
                        #[cfg(feature = "vmprofile")]
                        if let Some(p) = self.prof.as_mut() { p.on_ic(false); }
                        if let Some(p) = self.剖面.as_mut() { p.记缓存(false); }
                    }
                    // M334：记下「这个对象是不是刚从某个局部变量读出来的」——
                    // 属性查找失败时若局部变量同名于一个已导入模块，点名遮蔽。
                    // M357：只记槽号，不在这里 clone 名字（那让每次 `自己.字段`
                    // 都白做一次 String 分配）；名字只在报错路径上才取。
                    let 属性来源槽: Option<usize> = if ip > 1 {
                        let code = &self.module.codes[code_idx];
                        let prev = &code.instrs[ip - 2];
                        if prev.op == op::LOAD_FAST {
                            Some(prev.a as usize)
                        } else {
                            None
                        }
                    } else {
                        None
                    };
                    let obj = self.stack.pop().unwrap_or(Val::None_);
                    let name = &self.module.names[nbase + ins.a as usize];
                    // M357：内建类型方法 / 模块属性的绑定缓存（同一指令点、同一
                    // 接收者、同一方法名 ⇒ 复用上次结果，零分配）。
                    let 可方法缓存 = matches!(
                        &obj,
                        Val::List(_) | Val::Str(_) | Val::Dict(_) | Val::Set(_)
                            | Val::Dec(_) | Val::File(_) | Val::Native(_)
                            | Val::Record(_) | Val::Variant(_) | Val::Bytes(_) | Val::Image(_)
                            | Val::Module(..)
                    );
                    let 方法槽 = (code_idx.wrapping_mul(0x9E37_79B1) ^ (ip as usize)) & 1023;
                    if 可方法缓存 {
                        let mut 命中: Option<Val> = None;
                        if let Some(项) = &self.方法缓存[方法槽] {
                            if 项.行 == ins.line && 项.列 == ins.col
                                && 项.名 == name.as_str() && 同一接收(&项.接收, &obj)
                            {
                                命中 = Some(项.值.clone());
                            }
                        }
                        if let Some(v) = 命中 {
                            #[cfg(feature = "vmprofile")]
                            if let Some(p) = self.prof.as_mut() { p.on_ic(true); }
                            if let Some(p) = self.剖面.as_mut() { p.记缓存(true); }
                            self.stack.push(v);
                            continue;
                        }
                        if let Some(p) = self.剖面.as_mut() { p.记缓存(false); }
                    }
                    // 🔴 M215：**实例字段命中的内联快路径**。
                    let 可缓存 = if let Val::Instance(inst) = &obj {
                        let b = inst.borrow();
                        if b.class.class_vars.borrow().is_empty() {
                            Some((b.id, b.class.id, b.版本))
                        } else {
                            None
                        }
                    } else {
                        None
                    };
                    let out_res: Result<Val, JishiError> = match &obj {
                        Val::Instance(inst) => {
                            // 一层 `borrow` 同时做「查字段」和「未命中就往下走」
                            let 字段 = inst.borrow().fields.get(name.as_str()).cloned();
                            match 字段 {
                                Some(v) => Ok(v),
                                None => instance_attr_after_fields(inst, name),
                            }
                        }
                        _ => get_attr(obj.clone(), name, ins.line, ins.col),
                    };
                    let out = match out_res {
                        Ok(v) => v,
                        Err(mut e) => {
                            if let Some(槽) = 属性来源槽 {
                                let code = &self.module.codes[code_idx];
                                if let Some(名) = code.local_names.get(槽) {
                                    if 全局有同名模块(&self.module.names, &self.globals, 名) {
                                        if !matches!(obj, Val::Module(..)) {
                                            追加阴影提示(&mut e, 名, name, &type_label(&obj));
                                        }
                                    }
                                }
                            }
                            return Err(e);
                        }
                    };
                    // 把这次结果记进缓存（只记实例；类变量一旦非空就**不记**，
                    // 免得记下一个随时会被类变量盖掉的结果）
                    if let Some((实例, 类, 版本)) = 可缓存 {
                        if let Some(项) = self.attr_cache[缓存槽].as_mut() {
                            if 项.名.as_str() == name.as_str() {
                                项.实例 = 实例; 项.类 = 类; 项.版本 = 版本; 项.值 = out.clone();
                            } else {
                                项.名.clear(); 项.名.push_str(name);
                                项.实例 = 实例; 项.类 = 类; 项.版本 = 版本; 项.值 = out.clone();
                            }
                        } else {
                            self.attr_cache[缓存槽] = Some(属性缓存项 {
                                名: name.to_string(), 实例, 类, 版本, 值: out.clone(),
                            });
                        }
                    } else if 可方法缓存 {
                        if let Some(项) = self.方法缓存[方法槽].as_mut() {
                            if 项.名.as_str() == name.as_str() {
                                项.行 = ins.line; 项.列 = ins.col;
                                项.接收 = obj.clone(); 项.值 = out.clone();
                            } else {
                                项.名.clear(); 项.名.push_str(name);
                                项.行 = ins.line; 项.列 = ins.col;
                                项.接收 = obj.clone(); 项.值 = out.clone();
                            }
                        } else {
                            self.方法缓存[方法槽] = Some(方法缓存项 {
                                名: name.to_string(), 行: ins.line, 列: ins.col,
                                接收: obj.clone(), 值: out.clone(),
                            });
                        }
                    }
                    self.stack.push(out);
                }
                op::SET_ATTR => {
                    // M352：属性写站点的接收者标签与形状（栈是 [对象, 值]）
                    if self.feedback.is_some() {
                        let l = self.stack.len();
                        if l >= 2 {
                            let 标 = crate::feedback::值标签(&self.stack[l - 2]);
                            let 形 = crate::feedback::形状标签(&self.stack[l - 2]);
                            if let Some(fb) = self.feedback.as_mut() {
                                fb.记属性(code_idx as u32, pc as u32, 标, 形.as_deref());
                            }
                        }
                    }
                    let val = self.stack.pop().unwrap_or(Val::None_);
                    let obj = self.stack.pop().unwrap_or(Val::None_);
                    let name = &self.module.names[nbase + ins.a as usize];
                    set_attr(obj, name, val)?;
                }
                op::GET_ITEM => {
                    let idx = self.stack.pop().unwrap_or(Val::None_);
                    let obj = self.stack.pop().unwrap_or(Val::None_);
                    // M357：列表整数下标 / 文本整数下标 / 字典查键 内联快路径
                    let out = match (&obj, &idx) {
                        (Val::List(l), Val::Int(i)) => {
                            let l = l.borrow();
                            match norm_index(i.get(), l.len()) {
                                Some(j) => l[j].clone(),
                                None => return Err(err("索引错误", INDEX_MSG)),
                            }
                        }
                        (Val::Str(st), Val::Int(i)) => {
                            let i = i.get();
                            if i >= 0 {
                                match st.char_at(i as usize) {
                                    Some(c) => 单字符(c),
                                    None => return Err(err("索引错误", STR_INDEX_MSG)),
                                }
                            } else {
                                let n = st.char_count();
                                match norm_index(i, n) {
                                    Some(j) => 单字符(st.char_at(j).expect("已归一")),
                                    None => return Err(err("索引错误", STR_INDEX_MSG)),
                                }
                            }
                        }
                        (Val::Dict(d), k) => dict_get(&d.borrow(), k)
                            .ok_or_else(|| err("键错误", missing_key_msg(k)))?,
                        _ => get_item(obj, idx)?,
                    };
                    if self.feedback.is_some() {
                        let 标 = crate::feedback::值标签(&out);
                        if let Some(fb) = self.feedback.as_mut() {
                            fb.记元素(code_idx as u32, pc as u32, 标);
                        }
                    }
                    self.stack.push(out);
                }
                op::SET_ITEM => {
                    let val = self.stack.pop().unwrap_or(Val::None_);
                    let idx = self.stack.pop().unwrap_or(Val::None_);
                    let obj = self.stack.pop().unwrap_or(Val::None_);
                    set_item(obj, idx, val)?;
                }
                // **M295**：设值超指令 —— 容器与键从槽/名直接取，值在栈顶。
                // 省掉的是两条 `LOAD_*` 的派发（派发是这类语句的主要成本）。
                op::SETITEM_FF | op::SETITEM_GG => {
                    let val = self.stack.pop().unwrap_or(Val::None_);
                    let (obj, idx) = if ins.op == op::SETITEM_FF {
                        let a = ins.a as usize;
                        let b = ins.b as usize;
                        // 与 `LOAD_FAST` 同一条路：先看 `locals_set`，没赋过值就报
                        // 「赋值之前被用到」。融合时已保证「一定已绑定」，这里只是兜底。
                        let 取局部 = |槽: usize| -> Result<Val, crate::JishiError> {
                            let f = &self.frames[fi];
                            if !f.locals_set.get(槽).copied().unwrap_or(false) {
                                let code = &self.module.codes[f.code_idx];
                                let name = code.local_names.get(槽)
                                    .cloned().unwrap_or_else(|| format!("?局部{槽}"));
                                return Err(err_with_hint(
                                    T_NAME, unbound_msg(&name), unbound_hint(&name)));
                            }
                            Ok(f.locals[槽].clone())
                        };
                        (取局部(a)?, 取局部(b)?)
                    } else {
                        let a = self.globals.get(nbase + ins.a as usize).cloned().flatten();
                        let b = self.globals.get(nbase + ins.b as usize).cloned().flatten();
                        let 名 = |i: i64| -> String {
                            self.module.names.get(nbase + i as usize).cloned().unwrap_or_default()
                        };
                        match (a, b) {
                            (Some(x), Some(y)) => (x, y),
                            (None, _) => return Err(err("名称错误",
                                format!("找不到名字「{}」", 名(ins.a)))),
                            (_, None) => return Err(err("名称错误",
                                format!("找不到名字「{}」", 名(ins.b)))),
                        }
                    };
                    // 🔴 **M295**：`字典[整数] = 值` 这条直路（基准里最常见的一条）。
                    //  `set_item` 要先试切片、再 match 四五种容器，那几步在这里
                    //  纯属白花；类型不对就退回通用路径（报错文案由它负责）。
                    if let (Val::Dict(d), Val::Int(_)) = (&obj, &idx) {
                        dict_set(&mut d.borrow_mut(), idx, val);
                    } else {
                        set_item(obj, idx, val)?;
                    }
                }
                op::GET_ITER => {
                    let obj = self.stack.pop().unwrap_or(Val::None_);
                    let it = self.make_iter(obj)?;
                    self.stack.push(it);
                }
                op::FOR_ITER => {
                    // M357：列表活迭代器 / 文本迭代器的内联快路径（不再进
                    // `iter_next` 的大 match + RefCell 借还），自举与遍历文本都热。
                    let next = match self.stack.last_mut() {
                        Some(Val::StrIter(st)) => {
                            let mut b = st.borrow_mut();
                            let s = b.s.as_str();
                            let byte = b.byte;
                            if byte < s.len() {
                                let c = s[byte..].chars().next().unwrap();
                                b.byte = byte + c.len_utf8();
                                Some(Val::Str(jstr::JStr::from(c)))
                            } else {
                                None
                            }
                        }
                        Some(Val::ListIter(st)) => {
                            let mut b = st.borrow_mut();
                            let item = b.list.borrow().get(b.idx).cloned();
                            match item {
                                Some(v) => {
                                    b.idx += 1;
                                    Some(v)
                                }
                                None => None,
                            }
                        }
                        _ => iter_next(self.stack.last_mut().unwrap())?,
                    };
                    match next {
                        Some(v) => {
                            if self.feedback.is_some() {
                                let 标 = crate::feedback::值标签(&v);
                                if let Some(fb) = self.feedback.as_mut() {
                                    fb.记元素(code_idx as u32, pc as u32, 标);
                                    fb.记分支(code_idx as u32, pc as u32, true);
                                }
                            }
                            self.stack.push(v)
                        }
                        None => {
                            if self.feedback.is_some() {
                                if let Some(fb) = self.feedback.as_mut() {
                                    fb.记分支(code_idx as u32, pc as u32, false);
                                }
                            }
                            self.stack.pop();
                            let t = ins.a as usize;
                            #[cfg(feature = "budget")]
                            if t < ip { budget_tick!(); }
                            ip = t;
                        }
                    }
                }
                op::UNPACK => {
                    let n = ins.a as usize;
                    let v = self.stack.pop().unwrap_or(Val::None_);
                    let items = unpack_values(v, n, ins.b)?;
                    for item in items.into_iter().rev() {
                        self.stack.push(item);
                    }
                }
                op::LIST_APPEND => {
                    let val = self.stack.pop().unwrap_or(Val::None_);
                    let obj = self.stack.pop().unwrap_or(Val::None_);
                    // 🔴 M164：**列表直接 push**，不再绕一圈。
                    //
                    // 原来每次都 `get_attr(obj, "追加")` → 造 `BoundMethod` → `call_bound`：
                    // 一次方法名比较 + 一次 BoundMethod 分配 + 一次调用，为的只是 `push`。
                    // 列表推导 / `甲.追加(x)` 是最常见的写法，值得一条直路。
                    // ⚠️ 只有 `Val::List` 才走快路；用户类的 `追加` 方法（自定义对象）仍走下面那条。
                    if let Val::List(l) = &obj {
                        l.borrow_mut().push(val);
                        self.stack.push(Val::None_);
                    } else {
                        let bm = get_attr(obj, "追加", ins.line, ins.col)?;
                        if let Val::BoundMethod(bm) = bm {
                            self.call_bound(bm.as_ref(), &[val])?;
                        }
                        self.stack.push(Val::None_);
                    }
                }
                op::BUILD_CLASS => {
                    let n = ins.a as usize;
                    let has_base = ins.b != 0;
                    let name = display(&self.stack.pop().unwrap_or(Val::None_));
                    let mut methods: fasthash::快表<String, Val> = fasthash::快表::default();
                    if n > 0 {
                        let l = self.stack.len();
                        let fns: Vec<Val> = self.stack.drain(l - n..).collect();
                        for f in fns {
                            if let Val::Func(fu) = f { methods.insert(fu.name.clone(), Val::Func(fu)); }
                        }
                    }
                    // M259：认一下 `初始化` 是不是「简单构造器」（只有 自身.X = 形参）。
                    // ⚠️ **在这里认，不在编译期**：`Class` 是运行期建的，
                    //    而方法表里正好有 `Func`（带 `code_idx`），查字节码最方便。
                    let simple_init = self.认简单构造器(&methods, n);
                    // 类变量（M34）：先把基类的那份**拷进来**（不是共用同一个
                    // `Rc`）——与 Python 侧「子类持有独立的类变量表」一致；
                    // 子类自己声明的随后由 SET_ATTR 覆盖上去。
                    let mut class_vars: fasthash::快表<String, Val> = fasthash::快表::default();
                    // 祖先链的序号（M55）：最近的在最前，`是实例` 靠它走继承
                    let mut base_ids: Vec<usize> = Vec::new();
                    // 基类**本身**（M56）：`超()` 要沿链找「定义类」再取它的基类，
                    // 光有序号不够（序号没法反查回类对象）。用 `Rc` 共享。
                    let mut base_rc: Option<Rc<Class>> = None;
                    if has_base {
                        // 基类方法合并（简化：直接展开基类）
                        if let Val::Class(base) = self.stack.pop().unwrap_or(Val::None_) {
                            base_ids.push(base.id);
                            base_ids.extend(base.base_ids.iter().copied());
                            // ⚠️ 这里以前是**移动**（`for (k, v) in base.methods`）——
                            // 一旦要保留 base 本身就不能再移动，改成借用迭代 + clone。
                            for (k, v) in base.methods.iter() {
                                methods.entry(k.clone()).or_insert_with(|| v.clone());
                            }
                            for (k, v) in base.class_vars.borrow().iter() {
                                class_vars.insert(k.clone(), v.clone());
                            }
                            base_rc = Some(Rc::new(*base));
                        }
                    }
                    self.stack.push(Val::Class(Box::new(Class {
                        name,
                        methods,
                        class_vars: Rc::new(RefCell::new(class_vars)),
                        base_ids,
                        base: base_rc,
                        id: next_obj_id(),
                        simple_init,
                    })));
                }
                // M320：栈 [记录名, 字段名×a, 默认值×(a-b)] → 记录类型
                op::BUILD_RECORD => {
                    let n_fields = ins.a as usize;
                    let n_required = ins.b as usize;
                    let dcount = n_fields.saturating_sub(n_required);
                    let mut defaults: Vec<Val> = Vec::with_capacity(dcount);
                    if dcount > 0 {
                        let l = self.stack.len();
                        defaults = self.stack.drain(l - dcount..).collect();
                    }
                    let mut fnames: Vec<Rc<str>> = Vec::with_capacity(n_fields);
                    if n_fields > 0 {
                        let l = self.stack.len();
                        let raw: Vec<Val> = self.stack.drain(l - n_fields..).collect();
                        for v in raw {
                            let t = match v { Val::Str(s) => s.to_string(), o => display(&o) };
                            fnames.push(Rc::from(t.as_str()));
                        }
                    }
                    let rname = match self.stack.pop().unwrap_or(Val::None_) {
                        Val::Str(s) => s.to_string(),
                        o => display(&o),
                    };
                    self.stack.push(Val::RecordClass(Rc::new(RecordClass::new(
                        Rc::from(rname.as_str()),
                        fnames.into(),
                        n_required,
                        defaults,
                    ))));
                }
                op::IMPORT => {
                    // 🔴 **M280**：同上，名字表加基址（包里的 `导入 数学` 靠它）
                    let name = self.module.names[nbase + ins.a as usize].clone();
                    let src = ins.b;
                    // 沙箱守卫：**先问它**（与 Python 的 `do_import` 同序）。
                    // 行/列这里给 0，由 `fill_error_loc` 统一补成这条 `导入` 指令
                    // 的位置 —— 与内建报错走的是同一条路，所以位置口径一致。
                    check_import_guard(&name, src == 1, src == 2,
                                       0, 0, &self.module.filename)?;
                    if src != 0 {
                        // M145：本地包的**静态**导入在编译期就展开掉了（见
                        // `crate::localpkg` / `jishi_frontend::localpkg`），能走到
                        // 这里的只有「运行时拼出来的」动态导入
                        // （「运行时才拼出来的」导入）—— 展开只发生在编译期。
                        if src == 2 {
                            return Err(err_with_hint(
                                "运行期错误",
                                format!("运行时动态导入不支持「从 本地包」：「{name}」"),
                                format!("把 `导入 {name} 从 本地包` 直接写进源码就行\
                                         （编译期会展开成一个函数调用）；\
                                         `执行(...)` 里拼出来的字符串没经过编译器，走不了这条路"),
                            ));
                        }
                        return Err(err("运行期错误",
                            format!("Rust 引擎不支持「从 python」导入「{name}」")));
                    }
                    // M335：同一次执行里 `导入 X` 返回同一份宿主模块实例
                    let modv = if let Some(旧) = self.宿主缓存取(&name) {
                        旧
                    } else {
                        let 新 = stdlib_module(&name)?;
                        self.宿主缓存存(name.clone(), 新.clone());
                        新
                    };
                    // `ins.c` 是别名下标：`-1` = 没写 `为 别的名字` ⇒ 才可能遮蔽内建
                    if ins.c < 0 {
                        提示遮蔽内建(&name);
                    }
                    self.stack.push(modv);
                }
                op::STORE_LAST => {
                    self.last_value = self.stack.pop().unwrap_or(Val::None_);
                }
                op::SETUP_LOOP => {
                    let seq = self.frames[fi].block_seq;
                    self.frames[fi].block_seq += 1;
                    self.frames[fi].loops.push((self.stack.len(), ins.a, ins.b, seq));
                }
                op::POP_BLOCK => { self.frames[fi].loops.pop(); }
                op::BREAK_LOOP => {
                    return Ok(Flow::Signal(Signal::Break));
                }
                op::CONTINUE_LOOP => {
                    return Ok(Flow::Signal(Signal::Continue));
                }
                op::LOOP_SETUP => {
                    let v = self.stack.pop().unwrap_or(Val::None_);
                    let n = match v { Val::Int(i) => i.get(), Val::Float(f) => f as i128, _ => return Err(err("类型错误", format!("「{}」不是有效的循环次数", display(&v)))) };
                    self.frames[fi].locals[ins.a as usize] = Val::Int(crate::jint::JInt::new(n));
                    self.frames[fi].locals_set[ins.a as usize] = true;
                }
                op::SETUP_TRY => {
                    let seq = self.frames[fi].block_seq;
                    self.frames[fi].block_seq += 1;
                    self.frames[fi].handlers.push(Handler {
                        catch_ip: ins.a, finally_ip: ins.b,
                        sp: self.stack.len(), seq,
                        region_end: ins.c,      // 捕获区右边界（M148）
                    });
                }
                op::POP_TRY => { self.frames[fi].handlers.pop(); }
                // 只查看不弹出：栈顶是循环信号就跳到「未匹配路径」
                // （先跑 finally，末尾的 THROW 再把信号重新抛出）
                op::CHECK_SIGNAL => {
                    if let Some(Val::LoopSignal(_)) = self.stack.last() {
                        ip = ins.a as usize;
                    }
                }
                op::THROW => {
                    // M220：`a == 1` = **裸 `抛出`**（编译器标的）⇒ 重抛当前正在
                    // 处理的异常。**类型、消息、起因链全保住**（`make_exception`
                    // 收到的是捕获到的异常对象，它自带 `ExcValue`）。
                    //
                    // 为什么不用「弹出的是 `空`」来判断：`抛出 空` 是另一个意思
                    // （抛一个消息为「空」的通用异常，一直如此），按值判断会把
                    // 两件事搅在一起 —— 同一位置按值换意思正是 D89 禁的那种。
                    if ins.a == 1 {
                        return match self.find_handled() {
                            Some(h) => Err(make_exception(h, None)),
                            None => Err(err(
                                "运行期错误",
                                "没有正在处理的异常可以重抛 —— 裸「抛出」只能写在\
                                 「捕获」或「最终」里；要抛新错误写 抛出 值错误(\"说明\")",
                            )),
                        };
                    }
                    let v = self.stack.pop().unwrap_or(Val::None_);
                    // 循环信号借道 finally：CHECK_SIGNAL 后的 THROW 会重新抛出它，
                    // 这时要还原成「信号」而不是错误（对齐 Python 侧的块栈语义）
                    if let Val::LoopSignal(code) = &v {
                        let c = *code;
                        return Ok(Flow::Signal(if c == 1 {
                            Signal::Break
                        } else {
                            Signal::Continue
                        }));
                    }
                    // 「正在处理的异常」（M148）：`ip` 此刻已经指向这条 THROW，
                    // 拿它去比捕获区就能知道是不是在某个 `捕获` 体里。
                    let cause = self.find_handled();
                    return Err(make_exception(v, cause.as_ref()));
                }
                op::MATCH_EXC => {
                    let cond = self.stack.pop().unwrap_or(Val::None_);
                    let exc = self.stack.last().cloned().unwrap_or(Val::None_);
                    let m = exception_matches(&exc, &cond)?;
                    self.stack.push(Val::Bool(m));
                }
                op::END_FINALLY => {
                    // finally 跑完了：如果有挂起的返回，继续走「返回」流程
                    if let Some(pr) = self.frames[fi].pending_return.take() {
                        match self.step_return(fi, pr) {
                            ReturnStep::Jump(target) => { ip = target; }
                            ReturnStep::Done(v) => {
                                self.stack.truncate(base);
                                self.stack.push(v);
                                return Ok(Flow::Return);
                            }
                        }
                    }
                }
                op::HALT => return Ok(Flow::Halt),
                49 => return Err(err("运行期错误",
                    "这条字节码里有 METHOD_CALL（指令 49）—— 它是 C VM 专属的\
                     方法调用融合指令，已在 0.4 随 C VM 退役（M287）。\
                     请用当前版本重新编译这个脚本。".to_string())),
                _ => return Err(err("运行期错误", format!("未知指令 {}", ins.op))),
            }
        }
    }

    /// 记一笔「本帧正在处理 `val`」（M148）。与 Python `_note_handled` 逐条对齐。
    fn note_handled(&mut self, fi: usize, h: &Handler, val: &Val) {
        let (lo, hi) = (h.catch_ip, h.region_end);
        if hi <= 0 {
            return;      // 老字节码没写 c：宁可不记，也不挂错
        }
        self.frames[fi].handled.retain(|(_, l, hh)| {
            *l <= lo && lo < *hh && !(*l == lo && *hh == hi)
        });
        self.frames[fi].handled.push((val.clone(), lo, hi));
    }

    /// `抛出` 的那一刻，「正在被处理的异常」是谁（M148）：从最内层帧往外找。
    fn find_handled(&self) -> Option<Val> {
        for f in self.frames.iter().rev() {
            let ip = f.ip as i64;
            for (v, lo, hi) in f.handled.iter().rev() {
                if *lo <= ip && ip < *hi {
                    return Some(v.clone());
                }
            }
        }
        None
    }

    fn dispatch_exception(&mut self, e: &JishiError, stop_at: Option<usize>) -> Result<bool, JishiError> {
        // 从当前帧向外找 handler
        while !self.frames.is_empty() {
            let fi = self.frames.len() - 1;
            // 🔴 M208 修：边界应当是「**低于** stop_at 才停」，不是「等于」。
            //    旧写法（`== stop_at`）让「从宿主同步调进来的那一帧」里的
            //    `尝试/捕获` **完全不生效** —— wasm 的 `每帧` 就是这种帧
            //    （`跑一帧` → `调用值`），于是游戏每帧里的 `尝试` 形同虚设，
            //    错误直接冲出帧循环（现象：`图形.帧统计()` 在 `尝试` 里仍然
            //    报错、帧循环被停）。现在：这一帧自己的 handler 先试，
            //    没有再往外走，走到边界以下就交还给调用方（与 `execute`
            //    里那条 `Some(fi) == stop_at` 的「已经弹回调用方」是同一边界）。
            if let Some(边界) = stop_at {
                if fi < 边界 {
                    return Ok(false);
                }
            }
            let h = self.frames[fi].handlers.last().cloned();
            if let Some(h) = h {
                let sp = h.sp;
                let catch_ip = h.catch_ip;
                self.frames[fi].handlers.pop();
                self.stack.truncate(sp);
                // M56：把异常**连同消息**压栈 —— 以前只压一个 `Val::ExcType(类型名)`
                // （源码注释自认是「简化为字符串标记」），于是 `打印(e)` 只给
                // 「类型错误」、`e.消息` 直接报「没有属性」。现在 `e` 是带内容的
                // 异常对象，与 Python / Node 侧对齐。
                //
                // M148：`from_error` 把「起因」链一起带进来，`e.原因` 才读得到；
                // 同时给本帧记一笔「正在处理它」。
                let val = ExcValue::from_error(e, &self.module.filename);
                self.note_handled(fi, &h, &val);
                self.stack.push(val);
                self.frames[fi].ip = catch_ip as usize;
                return Ok(true);
            }
            let base = self.frames[fi].base;
            self.pop_frame();
            self.stack.truncate(base);
        }
        Ok(false)
    }

    /// 分发循环信号（`中断`/`继续`）：最近的循环和最近的 try 谁更内层谁先接。
    ///
    /// 与 Python 侧 `_dispatch_exception` 同一套「就近原则」：
    /// - try 内的循环里「中断」→ 循环接住，try 正常结束后才走最终；
    /// - 循环内的 try 里「中断」→ 先穿最终、再被外层循环接住。
    /// 后者靠把信号当作一个值压栈、跳到 handler 的 catch_ip（CHECK_SIGNAL
    /// 之后的 finally → THROW 重新抛出）来兑现。
    fn dispatch_signal(&mut self, s: Signal, stop_at: Option<usize>) -> Result<bool, JishiError> {
        let code = match s { Signal::Break => 1i64, Signal::Continue => 2i64 };
        while !self.frames.is_empty() {
            let fi = self.frames.len() - 1;
            // 同上（M208）：边界是「低于 stop_at」，这样宿主同步调进来的那一帧
            // 里的 `中断` / `继续` 也能被它自己的循环接住。
            if let Some(边界) = stop_at {
                if fi < 边界 {
                    return Ok(false);
                }
            }
            // M371：循环信号不受「没有最终块」的 try 处理器拦截 ——
            // 比最近循环更内层、且 finally_ip < 0 的处理器直接弹掉（不穿捕获、无收尾可跑），
            // 否则信号会被送进 catch_ip 的 CHECK_SIGNAL/THROW 路径，破坏后续名字绑定
            // （磐石 P0：循环里 尝试/捕获 内 中断）。
            loop {
                let lp_seq = self.frames[fi].loops.last().map(|l| l.3);
                let pop = match self.frames[fi].handlers.last() {
                    Some(h) => h.finally_ip < 0
                        && lp_seq.map_or(true, |s| h.seq > s),
                    None => false,
                };
                if pop {
                    self.frames[fi].handlers.pop();
                } else {
                    break;
                }
            }
            let lp = self.frames[fi].loops.last().cloned();
            let h = self.frames[fi].handlers.last().cloned();
            let loop_wins = match (&lp, &h) {
                (None, _) => false,
                (Some(_), None) => true,
                (Some(l), Some(hh)) => l.3 > hh.seq,
            };
            if loop_wins {
                let (depth, cont, brk, _) = lp.unwrap();
                // **不要在这里弹循环块**（M34 修）：`继续` 只是跳回迭代头，
                // 循环还在；弹掉的话「继续之后还要中断」就找不到循环了
                // （报「中断/继续没有对应的循环」）。弹的动作归 POP_BLOCK，
                // 与 Python 侧 `_signal_needs_dispatch` 之后只 `del stack[depth:]`
                // + 改 ip 完全一致。
                self.stack.truncate(depth);
                self.frames[fi].ip = (match s { Signal::Break => brk, Signal::Continue => cont }) as usize;
                return Ok(true);
            }
            if h.is_some() {
                let h = h.unwrap();
                self.frames[fi].handlers.pop();
                self.stack.truncate(h.sp);
                self.stack.push(Val::LoopSignal(code));
                self.frames[fi].ip = h.catch_ip as usize;
                return Ok(true);
            }
            let base = self.frames[fi].base;
            self.pop_frame();
            self.stack.truncate(base);
        }
        Ok(false)
    }

    /// `返回` 的收尾一步：如果当前帧还有带 finally 的处理器，就去跑它（返回值挂起）；
    /// 否则直接完成返回。
    fn step_return(&mut self, fi: usize, value: Val) -> ReturnStep {
        let mut value = value;
        loop {
            match self.frames[fi].handlers.pop() {
                None => return ReturnStep::Done(value),
                Some(h) if h.finally_ip >= 0 => {
                    self.stack.truncate(h.sp);
                    self.frames[fi].pending_return = Some(value);
                    return ReturnStep::Jump(h.finally_ip as usize);
                }
                // 纯捕获块：返回不走它，弹掉继续往外找
                Some(_) => {}
            }
        }
    }

    /// 压入一个函数帧（`CALL` 到用户函数/方法、内建回调用户函数，两条路共用）。
    ///
    /// `set_ip` 给 `Some((帧号, 新 ip))` 时会把调用者的 ip 写回帧里——只有从
    /// `CALL` 指令进来才需要（`execute` 靠帧里的 ip 回到调用点）。从内建里
    /// 回调（见 `call_value`）不需要：调用者的 `execute_frame` 还在 Rust 栈上、
    /// 用它自己的局部 ip 继续跑。
    /// `call_site` = 这次调用发生在哪（`ins.line` / `ins.col`）——
    /// 调用链要的是**这个**（不是新帧里跑到第几行）。
    /// 弹帧并**回收**到帧池（`push_func_frame` 会再取出来复用）。
    ///
    /// ⚠️ 回收时**清空内容**，只留容量：
    /// * `locals` / `locals_set` —— 留值会危险（`locals_set` 残留 true 就等于
    ///   「读到了上一帧的残留值」），而且残留的 `Val` 可能吊着大对象；
    /// * `cells` —— 单元是 `Rc`，留着会让**早该释放的闭包**一直活着。
    /// **M322**：无参方法调用的快速压帧（实例方法，**不造 `Val::UserMethod`**）。
    ///
    /// 只认「一个普通形参（自身）+ 无闭包 + 无默认值 + 无 *参数/**选项」的简单
    /// 方法 —— 直接写 `locals[0]`，跳过通用 `bind_args` 那一串判断与临时缓冲；
    /// 形状不满足就原样退回 `push_func_frame`（语义一字不差）。
    #[inline]
    fn push_method_frame_fast(&mut self, caller_fi: usize, caller_ip: usize,
                              func: &Func, inst: JInst, 实参们: &[Val], fn_base: usize,
                              call_site: (i64, i64)) -> Result<(), JishiError> {
        let sub_idx = func.code_idx;
        let 简单参数 = {
            let code = &self.module.codes[sub_idx];
            let 默认们: &[Val] = func.defaults.as_deref().unwrap_or(&[]);
            let 供给 = 1 + 实参们.len();
            if func.cells.is_empty()
                && 供给 <= code.params.len()
                && 供给 + 默认们.len() >= code.params.len()
                && code.param_kind.iter().all(|k| *k == 0)
                && code.param_local.len() == code.params.len()
                && code.param_local.iter().all(|&x| x >= 0)
                && code.param_cell.iter().all(|&x| x < 0)
                && code.cellvars.is_empty()
                && code.freevars.is_empty()
            {
                Some((code.param_local[0] as usize, code.nlocals as usize))
            } else {
                None
            }
        };
        let Some((slot, nlocals)) = 简单参数 else {
            if 实参们.is_empty() {
                let 一参 = [Val::Instance(inst)];
                return self.push_func_frame(Some((caller_fi, caller_ip)), func,
                                            &一参, &[], &[], fn_base, call_site, false);
            }
            let mut 全 = Vec::with_capacity(1 + 实参们.len());
            全.push(Val::Instance(inst));
            全.extend_from_slice(实参们);
            return self.push_func_frame(Some((caller_fi, caller_ip)), func,
                                        &全, &[], &[], fn_base, call_site, false);
        };
        if self.frames.len() >= MAX_FRAMES {
            return Err(err(
                "运行期错误",
                "递归层数太深了，是不是函数忘了写结束条件？",
            ));
        }
        let mut nf = self.pool.pop().unwrap_or_else(Frame::blank);
        nf.code_idx = sub_idx;
        nf.ip = 0;
        nf.base = fn_base;
        nf.block_seq = 0;
        nf.pending_return = None;
        nf.call_line = if call_site.0 > 0 { Some(call_site.0) } else { None };
        nf.call_col = if call_site.0 > 0 { Some(call_site.1) } else { None };
        nf.in_trace = false;
        // cells 在回收时已清空；free 为空（func.cells 为空 ⇒ 占位空表）不动
        nf.own = 0;
        nf.locals.clear();
        nf.locals.resize(nlocals, Val::None_);
        nf.locals_set.clear();
        nf.locals_set.resize(nlocals, false);
        if slot < nlocals {
            nf.locals[slot] = Val::Instance(inst);
            nf.locals_set[slot] = true;
        }
        // M358：带实参 / 全默认尾巴的方法（如 `看(自身, 偏=0)`、`自身.扫词(...)`）
        // 也走这条快路，实参/默认值直接写槽，不经 bind_params/arg_buf。
        {
            let code = &self.module.codes[sub_idx];
            for (i, v) in 实参们.iter().enumerate() {
                let s = code.param_local[1 + i] as usize;
                if s < nlocals {
                    nf.locals[s] = v.clone();
                    nf.locals_set[s] = true;
                }
            }
            if let Some(defs) = func.defaults.as_deref() {
                let 第一默认 = code.params.len().saturating_sub(defs.len());
                for i in (1 + 实参们.len())..code.params.len() {
                    if i >= 第一默认 {
                        let s = code.param_local[i] as usize;
                        if s < nlocals {
                            nf.locals[s] = defs[i - 第一默认].clone();
                            nf.locals_set[s] = true;
                        }
                    }
                }
            }
        }
        self.frames[caller_fi].ip = caller_ip;
        #[cfg(feature = "vmprofile")]
        if let Some(p) = self.prof.as_mut() {
            p.on_call(sub_idx, self.frames.len() + 1);
        }
        if let Some(p) = self.剖面.as_mut() {
            p.进入(sub_idx, true, self.frames.len() + 1);
        }
        self.frames.push(nf);
        Ok(())
    }

    fn pop_frame(&mut self) {
        if let Some(mut f) = self.frames.pop() {
            if let Some(p) = self.剖面.as_mut() {
                p.离开(f.code_idx);
            }
            f.locals.clear();
            f.locals_set.clear();
            f.cells.clear();
            // M333：free 段与 Func 共享 —— 回收时必须松开（否则闭包被帧池吊住）
            // M322：指回共享空表，不再每次 `Rc::new` 堆分配
            f.free = Rc::clone(&self.空单元);
            f.own = 0;
            f.loops.clear();
            f.handlers.clear();
            f.pending_return = None;
            self.pool.push(f);
        }
    }

    /// 取本帧第 `a` 个单元（M333）：`a < own` 是自有 `cellvars`，否则是共享的
    /// `freevars`（`react+free` 布局与原来一致，只是 free 段不再逐项复制）。
    #[inline]
    fn 取单元(&self, fi: usize, a: usize) -> JCell {
        let f = &self.frames[fi];
        if a < f.own {
            f.cells[a].clone()
        } else {
            f.free[a - f.own].clone()
        }
    }

    /// ⚠️ M179：`args` 改成**切片**（原来是 `Vec<Val>`）—— 调用方用复用缓冲
    /// `arg_buf` 填好再借进来，一次调用省一对 malloc/free。
    fn push_func_frame(&mut self, set_ip: Option<(usize, usize)>, func: &Func,
                       args: &[Val], knames: &[String], kwvals: &[Val],
                       base: usize, call_site: (i64, i64), in_trace: bool)
        -> Result<(), JishiError> {
        // 🔴 M161：**递归深度上限**（Python / Node / C VM 一直有，只有 Rust 缺）。
        //    缺了它，`返回 1 + f(n+1)` 这种写错的递归会一路跑到 **1500 万层**
        //    （实测 12 秒），既不报错也不崩，只是内存一直涨，直到被系统杀掉 ——
        //    用户看到的是「卡住、没输出、没报错」，最难受的一种。
        //    阈值与 Node 的 `MAX_FRAMES` 对齐（1000），文案也逐字一致。
        if self.frames.len() >= MAX_FRAMES {
            return Err(err(
                "运行期错误",
                "递归层数太深了，是不是函数忘了写结束条件？",
            ));
        }
        let sub_idx = func.code_idx;
        // 从**帧池**取一个旧帧复用（取不到就新建）—— 省掉每次调用
        // `locals` / `locals_set` 两次堆分配。
        let mut nf = self.pool.pop().unwrap_or_else(Frame::blank);
        nf.code_idx = sub_idx;
        nf.ip = 0;
        nf.base = base;
        nf.block_seq = 0;
        nf.pending_return = None;
        nf.call_line = if call_site.0 > 0 { Some(call_site.0) } else { None };
        nf.call_col = if call_site.0 > 0 { Some(call_site.1) } else { None };
        nf.in_trace = in_trace;
        // 单元表布局 `[cellvars… , freevars…]`：`cellvars` 是本帧自己的（新造，
        // **各自独立**），`freevars` 来自闭包 —— **M333 起直接共享 `Func.cells`**
        // （原来逐项 `Rc` 克隆，包内函数捕获几十个名字时每次调用白花几百纳秒）。
        // ⚠️ 顺序：**先建 cells 再绑定实参** —— 形参若是单元变量，`bind_args`
        // 直接写进单元（省掉一个「按参数顺序的值表」的分配，见它的注释）。
        nf.cells.clear();
        {
            let sub = &self.module.codes[sub_idx];
            nf.own = sub.cellvars.len();
            nf.cells.extend(new_cells(nf.own));
        }
        nf.free = Rc::clone(&func.cells);
        {
            let sub = &self.module.codes[sub_idx];
            // M358：最简单的位置参数（无默认/无单元/无关键字）直绑，跳过
            // bind_params_into 的通用校验与 bind_buf 中转。
            let 简单 = knames.is_empty()
                && func.defaults.is_none()
                && func.cells.is_empty()
                && sub.params.len() == args.len()
                && sub.param_kind.iter().all(|k| *k == 0)
                && sub.param_local.len() == sub.params.len()
                && sub.param_local.iter().all(|&x| x >= 0)
                && sub.param_cell.iter().all(|&x| x < 0)
                && sub.cellvars.is_empty()
                && sub.freevars.is_empty();
            if 简单 {
                nf.locals.clear();
                nf.locals.resize(sub.nlocals, Val::None_);
                nf.locals_set.clear();
                nf.locals_set.resize(sub.nlocals, false);
                for i in 0..sub.params.len() {
                    let slot = sub.param_local[i] as usize;
                    if slot < nf.locals.len() {
                        nf.locals[slot] = args[i].clone();
                        nf.locals_set[slot] = true;
                    }
                }
            } else {
                bind_args(sub, args, knames, kwvals, func.defaults.as_deref(),
                          &mut nf.cells, &mut nf.locals, &mut nf.locals_set,
                          &mut nf.bind_buf)?;
            }
        }
        if let Some((fi, ip)) = set_ip {
            self.frames[fi].ip = ip;
        }
        #[cfg(feature = "vmprofile")]
        if let Some(p) = self.prof.as_mut() {
            p.on_call(sub_idx, self.frames.len() + 1);
        }
        if let Some(p) = self.剖面.as_mut() {
            p.进入(sub_idx, true, self.frames.len() + 1);
        }
        self.frames.push(nf);
        Ok(())
    }

    /// 从内建/方法里**同步**调用一个基石可调用对象，拿到返回值。
    ///
    /// 这是「数据流水线」（映射/过滤/归约/排序按）、`初始化`、自定义对象打印
    /// 这些东西得以存在的前提——在这之前，内建没有任何办法回过头去跑用户函数。
    ///
    /// 实现要点：压一个帧，然后在**自己的帧深**上停下来（`stop_at`），
    /// 返回值就留在栈顶。异常不会漏到外层帧：`dispatch_exception` 见到
    /// `stop_at` 就返回，错误顺着 `?` 传回调用方。
    fn call_value(&mut self, callee: Val, args: Vec<Val>) -> Result<Val, JishiError> {
        match callee {
            Val::Builtin(b) => (b.f)(&args, self),
            Val::Func(func) => self.call_frame(&func, args, None),
            Val::UserMethod { func, instance } =>
                self.call_frame(&func, args, Some(Val::Instance(instance))),
            Val::BoundMethod(bm) => self.call_bound(bm.as_ref(), &args),
            Val::RecordClass(rc) => make_record(&rc, &args, &[], &[], 0, 0),
            Val::VariantCtor(ctor) => make_variant(&ctor, &args, &[], &[], 0, 0),
            other => Err(err("类型错误",
                format!("「{}」不能当函数调用", display(&other)))),
        }
    }

    /// 压帧跑到底，取回返回值（`self_arg` 为 Some 时插在实参最前面）。
    fn call_frame(&mut self, func: &Func, args: Vec<Val>,
                  self_arg: Option<Val>) -> Result<Val, JishiError> {
        let mut all = Vec::with_capacity(args.len() + 1);
        if let Some(s) = self_arg { all.push(s); }
        all.extend(args);
        let depth = self.frames.len();
        let base = self.stack.len();
        // 同步调用（内建里回调基石函数 / 方法 / `初始化`）没有源码位置 —— 记 (0, 0)。
        // 这一帧本来也不会出现在用户看的报错里（它没有对应的源码行）。
        self.push_func_frame(None, func, &all, &[], &[], base, (0, 0), false)?;
        self.execute(Some(depth))?;
        Ok(if self.stack.len() > base {
            self.stack.pop().unwrap_or(Val::None_)
        } else {
            Val::None_
        })
    }

    /// 认「简单构造器」：`初始化` 的字节码是不是只有
    /// `LOAD_FAST 0; LOAD_FAST k; STORE_ATTR 名; …`（k 依次是 1,2,3…）。
    ///
    /// **保守到近乎苛刻**，认不出来一律给 `None`（走正常建帧）：
    /// - 有任何别的指令（打印、条件、默认值、解包）⇒ 不认；
    /// - 形参下标必须**正好**是 1,2,3… 顺序（乱序也不认）；
    /// - 末尾必须是 `LOAD_CONST 空` + `RETURN` 或直接 `RETURN`。
    ///
    /// ⚠️ 认错的代价是**语义错**（构造器的副作用被跳过），所以宁可漏认 ——
    /// 漏认只是慢一点，认错是错的。
    fn 认简单构造器(&self, methods: &fasthash::快表<String, Val>, _n: usize)
        -> Option<Vec<Rc<str>>> {
        let Val::Func(f) = methods.get("初始化")? else { return None };
        if f.defaults.is_some() || !f.cells.is_empty() {
            return None;              // 有默认值 / 闭包捕获 ⇒ 不认
        }
        let code = self.module.codes.get(f.code_idx)?;
        let ins = &code.instrs;
        // 末尾允许 `LOAD_CONST 空; RETURN` 或者 `RETURN` 之一
        let 尾 = if ins.len() >= 2
            && ins[ins.len() - 2].op == op::LOAD_CONST
            && ins[ins.len() - 1].op == op::RETURN
        {
            ins.len() - 2
        } else if ins.last().map(|i| i.op) == Some(op::RETURN) {
            ins.len() - 1
        } else {
            return None;
        };
        if 尾 == 0 || 尾 % 3 != 0 {
            return None;
        }
        let mut 字段 = Vec::with_capacity(尾 / 3);
        for k in (0..尾).step_by(3) {
            if ins[k].op != op::LOAD_FAST || ins[k].a != 0 {
                return None;          // 必须是 `自身`
            }
            if ins[k + 1].op != op::LOAD_FAST || ins[k + 1].a != (k / 3 + 1) as i64 {
                return None;          // 必须按形参顺序取
            }
            if ins[k + 2].op != op::SET_ATTR {
                return None;
            }
            // M259b：直接存 `Rc<str>` —— 后面每次创建都 `Rc::clone` 它（零分配）
            let 名: Rc<str> = Rc::from(self.module.names.get(ins[k + 2].a as usize)?.as_str());
            字段.push(名);
        }
        Some(字段)
    }

    /// 与 `call_frame` 相同，但实参**已经含了 self**（M259）。
    ///
    /// 为什么需要：`make_instance` 本来就要造一个「self + 用户实参」的 Vec，
    /// 而 `call_frame` 拿到它之后**又**造了一个同样内容的 Vec（`push(self)` +
    /// `extend(args)`）—— 20 万次创建里这一层白复制一遍。
    fn call_frame_prebuilt(&mut self, func: &Func, all: &[Val]) -> Result<Val, JishiError> {
        let depth = self.frames.len();
        let base = self.stack.len();
        self.push_func_frame(None, func, all, &[], &[], base, (0, 0), false)?;
        self.execute(Some(depth))?;
        Ok(if self.stack.len() > base {
            self.stack.pop().unwrap_or(Val::None_)
        } else {
            Val::None_
        })
    }

    /// 造实例：先建空对象，再调它的 `初始化`（首参是实例自己）。
    fn make_instance(&mut self, class: Class, args: &[Val]) -> Result<JInst, JishiError> {
        self.make_instance_kw(class, args, &[], &[], 0, 0)
    }

    /// M370：类构造 + 命名参数（按 `初始化` 形参名绑定，与 Python 宿主一致）。
    fn make_instance_kw(&mut self, class: Class, args: &[Val],
                        knames: &[String], kwvals: &[Val],
                        line: i64, col: i64) -> Result<JInst, JishiError> {
        // ---- M259：简单构造器快路径 ----
        //
        // 埋点测出「建帧跑 `初始化`」占创建路径 65%，而那种构造器的函数体
        // 只是几次 `自身.X = 形参` —— 不需要真帧：直接把实参写进 `fields`。
        //
        // ⚠️ **只在 `simple_init` 有标记时走**（`BUILD_CLASS` 用近乎苛刻的规则
        //    认过：只有 `LOAD_FAST 0; LOAD_FAST k; STORE_ATTR` 三连，别的指令
        //    一个都不许有）。认不出来一律走下面那条老路 —— 漏认只是慢，认错是错的。
        // M370：带命名参数时不走快路径（要按形参名映射）。
        if knames.is_empty() {
            if let Some(字段们) = &class.simple_init {
                if args.len() == 字段们.len() {
                    let mut fields = fasthash::快表::with_capacity_and_hasher(
                        字段们.len().max(1), fasthash::快哈希建造者::default());
                    for (名, v) in 字段们.iter().zip(args.iter()) {
                        // 🔴 **`Rc::clone` 只加计数，不分配** —— 这正是这一步的目的。
                        fields.insert(Rc::clone(名), v.clone());
                    }
                    #[cfg(feature = "vmprofile")]
                    crate::vmprof::记分配(crate::vmprof::类_实例, 0);
                    crate::profiler::记分配(crate::profiler::类_实例);
                    return Ok(Rc::new(RefCell::new(Instance {
                        id: next_obj_id(),
                        class: class.clone(), fields, 版本: 0,
                    })));
                }
                // 实参个数对不上 ⇒ 不猜，走老路（让它按正常调用报错）
            }
        }
        #[cfg(feature = "vmprofile")]
        crate::vmprof::记分配(crate::vmprof::类_实例, 0);
        crate::profiler::记分配(crate::profiler::类_实例);
        let inst = Rc::new(RefCell::new(Instance {
            id: next_obj_id(),
            class: class.clone(), fields: fasthash::快表::default(), 版本: 0,
        }));
        if let Some(Val::Func(f)) = class.methods.get("初始化").cloned() {
            let mut all = Vec::with_capacity(args.len() + 1);
            all.push(Val::Instance(inst.clone()));
            all.extend(args.iter().cloned());
            if knames.is_empty() {
                // M259：走 `call_frame_prebuilt` —— 这个 `all` 已经含 self，
                // 而 `call_value`→`call_frame` 会**再造一个同样内容的 Vec**。
                self.call_frame_prebuilt(&f, &all)?;
            } else {
                // 带命名参数：正常建帧（`bind_args` 按形参名绑定，与用户函数同一条路）
                let depth = self.frames.len();
                let base = self.stack.len();
                self.push_func_frame(None, &f, &all, knames, kwvals, base,
                                     (line, col), false)?;
                self.execute(Some(depth))?;
                if self.stack.len() > base {
                    self.stack.pop();
                }
            }
        } else if !args.is_empty() || !knames.is_empty() {
            return Err(err("类型错误", format!(
                "类「{}」没有构造方法「初始化」，不能传参数", class.name)));
        }
        Ok(inst)
    }

    /// 取迭代器（`GET_ITER`）。
    ///
    /// 自定义对象定义了 `迭代()` 就调它，把结果当可迭代对象（对齐 Python 侧
    /// `JishiInstance.__iter__`）；其余类型转给自由函数 `make_iterator`。
    fn make_iter(&mut self, obj: Val) -> Result<Val, JishiError> {
        if let Val::Instance(inst_rc) = &obj {
            let has = inst_rc.borrow().class.methods.contains_key("迭代");
            if has {
                let got = self.get_attr_on(obj.clone(), "迭代")?;
                let out = self.call_value(got, Vec::new())?;
                // 返回自身会无限循环——Python 侧也拦（见 M24 的迭代协议）
                if let (Val::Instance(a), Val::Instance(b)) = (&out, &obj) {
                    if Rc::ptr_eq(a, b) {
                        return Err(err("运行期错误",
                            "「迭代()」返回了对象自身，这样遍历会无限循环"));
                    }
                }
                return make_iterator(out);
            }
        }
        // M357：文本/列表的活迭代器走对象池 —— `遍历` 每轮不再新建
        // `Rc<RefCell<…>>`（基准「遍历文本」每轮外层循环一次分配）。
        match obj {
            Val::Str(s) => {
                for st in &self.str迭代池 {
                    if Rc::strong_count(st) == 1 {
                        let mut b = st.borrow_mut();
                        b.s = s;
                        b.byte = 0;
                        return Ok(Val::StrIter(Rc::clone(st)));
                    }
                }
                let st = Rc::new(RefCell::new(StrIter { s, byte: 0 }));
                self.str迭代池.push(Rc::clone(&st));
                Ok(Val::StrIter(st))
            }
            Val::List(l) => {
                for st in &self.list迭代池 {
                    if Rc::strong_count(st) == 1 {
                        let mut b = st.borrow_mut();
                        b.list = l;
                        b.idx = 0;
                        return Ok(Val::ListIter(Rc::clone(st)));
                    }
                }
                let st = Rc::new(RefCell::new(ListIter { list: l, idx: 0 }));
                self.list迭代池.push(Rc::clone(&st));
                Ok(Val::ListIter(st))
            }
            other => make_iterator(other),
        }
    }

    /// 取属性（`get_attr` 的方法版：`self` 仅为将来可能需要的 VM 相关属性留位）。
    fn get_attr_on(&mut self, obj: Val, attr: &str) -> Result<Val, JishiError> {
        get_attr(obj, attr, 0, 0)
    }

    /// 调用一个「已绑定」的方法（内建方法 + 用户函数回调）。
    ///
    /// 表里的方法都先 `borrow_mut()` 改**共享容器本身**，改完原变量能看见；
    /// 需要回调用户函数的那几个（映射/过滤/排序按/归约）先**快照**再回调，
    /// 否则「拿着 RefCell 的借用去回调」会撞上运行时借用冲突。
    /// ⚠️ M215：只剩内建方法了 —— 用户方法走 `Val::UserMethod`（内联、零分配），
    /// 不再经过这里。
    fn call_bound(&mut self, bm: &BoundMethod, args: &[Val]) -> Result<Val, JishiError> {
        let BoundMethod::Builtin { name, receiver, .. } = bm;
        // 方法表是**自由函数**（树遍历也用同一份），见它的文档注释。
        // M357：借引用传下去 —— 不再 clone `BoundMethod`（那每次要两次分配）。
        call_builtin_method(self, name.as_str(), (**receiver).clone(), args)
    }
    /// 内建方法分发表（列表 / 字典 / 文本 / 集合 / 文件）。
    ///
    /// `映射`/`过滤`/`排序按`/`归约` 需要回调用户函数，所以先**快照**容器内容
    /// 再回调——拿着 `RefCell` 的借用去回调，回调里又改同一个容器就会撞上
    /// 运行时借用冲突。


    /// 值 → 文本（**唯一实现**，对齐 Python 侧 `jishi_repr`，M27/M29）。
    ///
    /// `top=true`：直接展示这个值（`打印(值)`、`文本(值)`）——文本不加引号，
    /// 用户要的就是那串字。`top=false`：嵌套在容器里——文本加引号，这样
    /// `打印(["甲", 变量])` 能看出哪个是文本。
    ///
    /// 比自由函数 `display` 强的地方是**有 VM**：自定义对象的「文本()」方法
    /// 要跑用户代码，`display` 拿不到 VM。容器里的对象也因此不再掉回
    /// `<甲 实例>`。
    fn format_value(&mut self, v: &Val, top: bool) -> Result<String, JishiError> {
        // 容器递归 + 标量显示那部分在自由函数 `format_value_with` 里
        // （**与树遍历参考执行器共用** —— 见它的注释）；只有「自定义对象怎么算
        // 文本」这一步要 VM 自己来，因为那要调用户方法。
        format_value_with(v, top, &mut |obj| self.text_hook(obj))
    }

    /// 自定义对象的「文本()」钩子（给 `format_value_with` 用）。
    /// `Ok(None)` = 没有「文本」方法，让调用方按 `display` 显示。
    fn text_hook(&mut self, v: &Val) -> Result<Option<String>, JishiError> {
        let inst_rc = match v {
            Val::Instance(inst_rc) => inst_rc,
            _ => return Ok(None),
        };
        if !inst_rc.borrow().class.methods.contains_key("文本") {
            return Ok(None);
        }
        let m = self.get_attr_on(v.clone(), "文本")?;
        match self.call_value(m, Vec::new())? {
            Val::Str(s) => Ok(Some(s.to_string())),
            other => {
                let cls = inst_rc.borrow().class.name.clone();
                Err(err("类型错误", format!(
                    "类「{cls}」的「文本」方法返回了「{}」，要返回文本",
                    type_label(&other))))
            }
        }
    }

    /// 找对象上名为 `name` 的「无参可调用」；没有则 None。
    ///
    /// 供 `进入上下文` / `退出上下文` 用（对齐 Python 侧 `_ctx_lookup`）。
    /// 只认**明确的**方法名，不做「任何名字都包一个绑定方法」那种宽松处理——
    /// 否则 `用 [1, 2] 为 x：` 会先被当成可以清理、再在调用时才报错。
    fn lookup_method(&mut self, obj: &Val, name: &str) -> Option<Val> {
        match obj {
            Val::Instance(inst_rc) => {
                if inst_rc.borrow().class.methods.contains_key(name) {
                    self.get_attr_on(obj.clone(), name).ok()
                } else {
                    None
                }
            }
            _ => match name {
                // 🔴 M165d：原来只有 `退出` / `关闭`。**`进入` 只在
                // `Val::Instance` 分支里找** —— 于是宿主对象（`时间.计时()`
                // 返回的计时器）当上下文管理器时 `用 … 为 t：` 找不到 `进入`，
                // 只能退到「有 `退出` 就把对象本身绑给 t」。
                // 补上 `进入` 之后，`t` 拿到的是 `进入()` 的**返回值**
                // （Python 的 `__enter__` 语义），本项目里计时器返回自身，两者等价；
                // 但对外来的宿主对象，「返回自身」不该是唯一可能。
                "进入" | "退出" | "关闭" => match get_attr(obj.clone(), name, 0, 0) {
                    Ok(v @ Val::BoundMethod(_)) => Some(v),
                    _ => None,
                },
                _ => None,
            },
        }
    }
}

// ---------------------------------------------------------------------------
// 内建宿主的接口（R6 主体）
// ---------------------------------------------------------------------------

/// **内建函数能看到的「宿主能力」**。
///
/// 内建表的签名原来是 `fn(&[Val], &mut VM)` —— 于是内建**只能在字节码 VM 里跑**，
/// 树遍历参考执行器（`walk.rs`）就用不上，只能另写一份（两份一定会漂）。
/// 改成 `&mut dyn BuiltinHost` 之后，`VM` 与 `Walker` 各自实现这个接口，
/// **内建语义只有一份实现**（`docs/设计决策.md` D68 §四的拍板：选 (a)）。
///
/// ⚠️ 这个接口**故意做小**：只放内建**真正用到**的那几个能力
/// （我是先把内建里出现过的 `vm.xxx` 全列出来、再照着定的这张表）。
/// 多一个方法，树遍历侧就多一处「实现不出来」的负担 —— 它现在只实现了其中两个。
pub(crate) trait BuiltinHost {
    /// 格式化一个值用于显示（顶层文本不带引号；自定义对象走「文本()」）。
    fn format_value(&mut self, v: &Val, top: bool) -> Result<String, JishiError>;
    /// 找对象上名为 `name` 的「无参可调用」；没有则 `None`（`进入/退出上下文` 用）。
    fn lookup_method(&mut self, obj: &Val, name: &str) -> Option<Val>;
    /// 取迭代器（自定义对象有「迭代()」就先调它）。
    fn make_iter(&mut self, obj: Val) -> Result<Val, JishiError>;
    /// 调用一个值（内建回调用户函数、自定义对象的「文本()」「进入()」都要它）。
    fn call_value(&mut self, callee: Val, args: Vec<Val>) -> Result<Val, JishiError>;
    /// 往输出流写文本（`打印` / `输入` 的提示语）。
    fn write_output(&mut self, s: &str);
    /// 往**错误流**写文本（2026-10-05 为 `测试.汇总` 加的）。
    ///
    /// 📌 **为什么要有这个能力**：`测试` 模块的失败明细走 stderr、汇总行走
    /// stdout（Python 侧 `print(..., file=sys.stderr)` 就是这个口径）；宿主
    /// 只有一个 stdout 缓冲的话，两边流的内容就对不上（测试比的是每个流的内容）。
    /// ⚠️ 加方法要**有意识** —— 这个接口是「先把用法列出来」再定的，别随手加。
    fn write_stderr(&mut self, s: &str);
    /// 源文件名（M155）：`测试.抛出` 接住的异常要能印出 `┌─ 文件:行:列`。
    ///
    /// 📌 为什么要加这条能力：`ExcValue` 一旦造出来就不再经过宿主，文件名
    /// 只能在「造的那一刻」记住；而 `测试.抛出` 是**内建回调**里捕获错误，
    /// 手里只有 `&mut dyn BuiltinHost`。
    fn filename(&self) -> &str;
    /// **这个值如果是函数，它有几个形参**（M240 / W7）。
    ///
    /// 📌 为什么要这条能力：`二分查找` / `二分插入点` 的第 5 参是**取键函数**
    /// （收 1 个元素），但清单里常被写成「比较函数」，于是用户传 `比较(a, b)` ——
    /// 报出来的是「函数「比较」缺少参数：b」，看着像函数本身缺参数。
    /// 要**在调用之前**说清「这里要的是取键函数」，就得知道它有几个形参，
    /// 而内建在 `&mut dyn BuiltinHost` 里看不到 `module` —— 只能问宿主。
    ///
    /// 返回 `None` = 不是函数（内建 / 类 / 普通值）。
    fn 函数形参数(&self, v: &Val) -> Option<usize>;
    /// **运行期加载本地包**（M237）：把一个已装的包编进**本执行器**并跑它的顶层，
    /// 返回它的门面值。
    ///
    /// 🔴 为什么必须在宿主的 trait 上、而不是写成 `stdlib` 里的普通函数：包导出的是
    /// **函数**，而函数绑定在创建它的执行器上（`Code` 里的常量/名字下标都相对本模块）。
    /// 换一个执行器代劳就会「拿到错误的常量表」（M145 踩过）。
    fn 加载本地包(&mut self, 名字: &str, 门面名: &str) -> Result<Val, JishiError>;
    /// M335：基石库模块实例缓存（`$造模块` 用；按名字，每次执行一份）。
    fn 基石库缓存取(&self, 名: &str) -> Option<Val>;
    fn 基石库缓存存(&mut self, 名: String, v: Val);
    /// M335：宿主层模块实例缓存（IMPORT opcode 用；与基石库缓存分开）。
    fn 宿主缓存取(&self, 名: &str) -> Option<Val>;
    fn 宿主缓存存(&mut self, 名: String, v: Val);
    /// M335：搜索目录里有没有同名本地包（`$造模块` 避免把两者混成一份）。
    fn 有同名本地包(&self, 名: &str) -> bool;
}

/// 格式化一个值 —— **与宿主无关的那部分**（容器递归 + 标量显示）。
///
/// `instance_text`：遇到自定义对象时由宿主提供「文本()」的结果；
/// `Ok(None)` = 它没有「文本」方法，按 `display` 显示。
///
/// ⚠️ 为什么抽成自由函数：`VM` 与 `Walker` 都要格式化值，**容器那部分必须共用**
/// —— 否则 `[1, {2: 3}]` 在两个执行器上可能长得不一样（正是本项目最恨的漂移）。
/// 只有「自定义对象怎么算文本」这一小步是宿主特有的。
fn format_value_with(
    v: &Val, top: bool,
    instance_text: &mut dyn FnMut(&Val) -> Result<Option<String>, JishiError>,
) -> Result<String, JishiError> {
    match v {
        Val::Instance(_) => match instance_text(v)? {
            Some(s) => Ok(s),
            None => Ok(display(v)),
        },
        Val::List(l) => {
            let items = l.borrow().clone();
            let mut parts = Vec::with_capacity(items.len());
            for x in &items { parts.push(format_value_with(x, false, instance_text)?); }
            Ok(format!("[{}]", parts.join(", ")))
        }
        Val::Dict(d) => {
            let pairs = d.borrow().clone();
            let mut parts = Vec::with_capacity(pairs.len());
            for (k, val) in &pairs {
                parts.push(format!("{}: {}",
                    format_value_with(k, false, instance_text)?,
                    format_value_with(val, false, instance_text)?));
            }
            Ok(format!("{{{}}}", parts.join(", ")))
        }
        Val::Set(s) => {
            let items = s.borrow().to_items();
            let mut parts = Vec::with_capacity(items.len());
            for x in &items { parts.push(format_value_with(x, false, instance_text)?); }
            if parts.is_empty() { Ok("集合()".to_string()) }
            else { Ok(format!("{{{}}}", parts.join(", "))) }
        }
        other => Ok(if top { display(other) } else { py_repr(other) }),
    }
}

/// `VM` 在字节码执行器上实现这套接口 —— 直接转发给它已有的那几个**固有方法**。
///
/// ⚠️ 用 `VM::xxx(self, …)` 全限定写法：`VM` 自己也有同名固有方法，
/// 全限定能钉住「调的是固有那一份」，免得读的人以为是递归。
impl BuiltinHost for VM {
    fn format_value(&mut self, v: &Val, top: bool) -> Result<String, JishiError> {
        VM::format_value(self, v, top)
    }
    fn lookup_method(&mut self, obj: &Val, name: &str) -> Option<Val> {
        VM::lookup_method(self, obj, name)
    }
    fn make_iter(&mut self, obj: Val) -> Result<Val, JishiError> {
        VM::make_iter(self, obj)
    }
    fn call_value(&mut self, callee: Val, args: Vec<Val>) -> Result<Val, JishiError> {
        VM::call_value(self, callee, args)
    }
    fn write_output(&mut self, s: &str) {
        // 沙箱的 stdout 上限（M9.1）：超了就**这次写入整个失败**（一个字都不写），
        // 并立个标记 —— 由 `execute_frame` 在**下一条指令前**抛错。
        // 为什么不在写的那一刻直接返回 Err：这个 trait 方法的签名是 `-> ()`
        // （它被内建、标准库共用），为了一个沙箱改接口会连累树遍历侧；
        // 而「在指令边界抛」对用户和 `尝试/捕获` 的可见行为与 Python 相同。
        if let Some(lim) = self.output_limit {
            if self.output.chars().count() + s.chars().count() > lim {
                self.output_overflow = true;
                return;
            }
        }
        // M150：CLI 直接跑文件时**真的写出去**（否则全攒到退出，交互程序等于死机）。
        // ⚠️ 上限判定在前：超限这次写入整个不发生 —— 不能让半句话漏到终端。
        if self.stream_output {
            write_stream_stdout(s);
        }
        self.output.push_str(s);
    }
    fn write_stderr(&mut self, s: &str) {
        if self.stream_output {
            write_stream_stderr(s);
        }
        self.output_err.push_str(s);
    }
    fn filename(&self) -> &str {
        &self.module.filename
    }

    fn 函数形参数(&self, v: &Val) -> Option<usize> {
        match v {
            Val::Func(f) => Some(self.module.codes[f.code_idx].params.len()),
            // `WalkFn` 不会出现在字节码 VM 里，但对称为妙（宿主之间不打架）
            Val::WalkFn(f) => Some(f.形参数()),
            _ => None,
        }
    }

    fn 基石库缓存取(&self, 名: &str) -> Option<Val> {
        self.基石库模块缓存.get(名).cloned()
    }
    fn 基石库缓存存(&mut self, 名: String, v: Val) {
        self.基石库模块缓存.insert(名, v);
    }
    fn 宿主缓存取(&self, 名: &str) -> Option<Val> {
        self.宿主模块缓存.get(名).cloned()
    }
    fn 宿主缓存存(&mut self, 名: String, v: Val) {
        self.宿主模块缓存.insert(名, v);
    }
    fn 有同名本地包(&self, 名: &str) -> bool {
        let 目录 = jishi_frontend::localpkg::脚本目录(&self.module.filename);
        crate::有同名本地包(名, 目录.as_deref())
    }

    /// M237：运行期加载本地包 —— **复用编译期那套 `shell_defs`**。
    ///
    /// 那套逻辑（找包、读 `包.json`、多文件按顶层依赖排序、依赖链递归、
    /// `$造模块` 注入）已经在编译期被验证过；运行期再写一遍只会多一处漂移。
    /// 这里要做的只有三步：拿 AST → 编译成本模块的字节码 → **追加进本 VM 再跑**。
    fn 加载本地包(&mut self, 名字: &str, 门面名: &str) -> Result<Val, JishiError> {
        use jishi_frontend::parser::{J as FJ, Node as FNode};

        let 转 = |e: jishi_frontend::localpkg::PkgErr| JishiError {
            type_name: "运行期错误".to_string(),
            code: e.code.map(|c| c.to_string()),
            message: e.message,
            hint: e.hint,
            line: Some(e.line),
            col: Some(e.col),
            underline: e.underline.map(|(a, b)| (a as i64, b as i64)),
            fix: e.fix,
            trace: Vec::new(),
            file: e.file,
            cause: None,
        };

        let mut stack: Vec<String> = Vec::new();
        // M335：`包.加载` 也按「脚本所在目录及向上」找包（原来传 None ⇒ 只看 cwd）
        let 脚本所在 = jishi_frontend::localpkg::脚本目录(&self.module.filename);
        let defs = jishi_frontend::localpkg::shell_defs(
            名字, 1, 1, &mut stack, 脚本所在.as_deref()).map_err(转)?;
        let 本包 = defs.last().map(|(n, _)| n.clone()).ok_or_else(|| {
            err("运行期错误", format!("包「{名字}」没有生成出外壳函数"))
        })?;

        // 造一个 Program：所有外壳函数（依赖在前）+ `门面名 = 本包()`
        let mut body: Vec<FJ> = defs.into_iter().map(|(_, n)| n.boxed()).collect();
        let 调用 = FNode::new("Call", 1, 1)
            .f("func", FNode::new("Name", 1, 1).f("id", FJ::Str(本包)).boxed())
            .f("args", FJ::List(Vec::new()))
            .f("keywords", FJ::List(Vec::new()));
        let 赋值 = FNode::new("Assign", 1, 1)
            .f("target",
               FNode::new("Name", 1, 1).f("id", FJ::Str(门面名.to_string())).boxed())
            .f("op", FJ::Str("=".to_string()))
            .f("value", 调用.boxed());
        body.push(赋值.boxed());
        let 程序 = FNode::new("Program", 1, 1).f("body", FJ::List(body));

        let 假名 = format!("<包:{名字}>");
        let cmod = jishi_frontend::compiler::compile_program_embedded(
            &程序, &假名, crate::内嵌库模块());
        if let Some((n, 行, 列)) = cmod.errors.first() {
            return Err(JishiError {
                type_name: "找不到这个名字".to_string(),
                code: Some("E0301".to_string()),
                message: format!("找不到名字「{n}」"),
                hint: Some(format!("「{n}」是在块里 `令` 的，出了那个块就没了（M231）")),
                line: Some(*行), col: Some(*列),
                underline: None, fix: None, trace: Vec::new(),
                file: Some(假名), cause: None,
            });
        }
        let json = jishi_frontend::serialize::dump_json(&cmod);
        let 模块 = crate::解析字节码(&json).map_err(|e| err("运行期错误", e))?;
        let idx = self.追加模块(模块);
        self.跑入口(idx)?;

        // 门面：跑完直接从全局按名字取（`门面名 = 本包()` 那行已经填好）
        let i = self.module.names.iter().position(|n| n == 门面名)
            .ok_or_else(|| err("运行期错误", "加载包后找不到门面名（内部错误）".to_string()))?;
        self.globals.get(i).and_then(|v| v.clone())
            .ok_or_else(|| err("运行期错误", "包的门面是空的（内部错误）".to_string()))
    }
}

// ---------------------------------------------------------------------------
// 流程控制
// ---------------------------------------------------------------------------

pub(crate) enum Flow {
    /// 本帧执行完毕（跑到指令末尾或 RETURN），**调用方应弹掉它**。
    Return,    /// 刚压入一个新帧（CALL 到用户函数），**调用方绝不能弹帧**，直接继续循环。
    ///
    /// 以前这里复用 `Return`，于是 `execute` 每次函数调用后都把新帧弹掉，
    /// 外层接着执行那个还没拿到实参的 CALL → `fn_base` 下溢 → panic。
    /// 两个语义必须分开，否则「调用函数」这件事根本跑不起来。
    Call,
    Halt,
    /// M351：IR 单步模式——刚执行完一条字节码指令，交回给 IR 解释器校验下一步。
    Step,
    Error(JishiError),
    Signal(Signal),
}

/// `返回` 的下一步（见 `VM::step_return`）。
enum ReturnStep {
    /// 还有 finally 要跑，跳到这个 ip（返回值已挂进 `frame.pending_return`）。
    Jump(usize),
    /// 没有 finally 了，可以完成返回。
    Done(Val),
}

// ---------------------------------------------------------------------------
// 语义函数
// ---------------------------------------------------------------------------

pub(crate) fn truthy(v: Val) -> bool {
    match v {
        Val::None_ => false,
        Val::Bool(b) => b,
        Val::Int(i) => i.get() != 0,
        Val::Float(f) => f != 0.0,
        Val::Str(s) => !s.is_empty(),
        // 字节（M113）：空字节是假（与 Python 的 `bool(b"")` 一致）。
        // ⚠️ 这一条**编译器不会提醒**（下面有 `_ => true` 兜底）—— 漏了的话
        // `如果 空字节:` 会被当成真。D79 §四就是拿这条当例子的。
        Val::Bytes(b) => !b.is_empty(),
        Val::Dec(d) => !d.is_zero(),
        Val::List(l) => !l.borrow().is_empty(),
        Val::Dict(d) => !d.borrow().is_empty(),
        Val::Set(s) => !s.borrow().is_empty(),
        _ => true,
    }
}

/// 字节值的显示（M113 / D79 §二）：`字节(0C FF 00)` / `字节()` / 超长的截断。
///
/// 顶层、容器内、REPL 回显**同一种写法**（§7.15 的规矩）。
/// 超过 16 个的只列前 16 个 —— 读一个 1 MB 文件不至于刷屏；⚠️ **显示是有损的**，
/// 要全量内容用 `编码.十六进制编码(…)`（那是**小写、不带空格**，两者用途不同）。
pub(crate) fn bytes_display(b: &[u8]) -> String {
    const 显示上限: usize = 16;
    if b.is_empty() {
        return "字节()".to_string();
    }
    let 头: Vec<String> = b.iter().take(显示上限).map(|x| format!("{x:02X}")).collect();
    if b.len() <= 显示上限 {
        format!("字节({})", 头.join(" "))
    } else {
        format!("字节({} … 共 {} 个字节)", 头.join(" "), b.len())
    }
}

/// **M297 / A6**：`位数` / `异或位数` 的自变量 —— **非负**整数。
///
/// 🔴 **为什么不收负数**：负数的「有几个 1」没有唯一答案 —— Python 的
/// `abs(x).bit_count()` 给 1，Rust 的 `i128::count_ones()` 给 128。两个都对，
/// 所以必须挑一个口径；挑错方向只会让「汉明距算成 128」这种错**静默发生**。
/// 位图/签名/掩码这类真实用途全是非负数，负数是上游算错了 —— 报错比假答案便宜。
fn as_count_bits(v: &Val, func: &str) -> Result<i128, JishiError> {
    let n = as_bit_int(v, func)?;
    if n < 0 {
        return Err(err_with_hint(
            "值错误",
            format!("「{func}」只接受非负整数，收到 {n}"),
            "负数的「有几个 1」有两种算法（绝对值 / 补码），说不清就无法保证结果一致；\
             先 `位与(值, 掩码)` 把范围收住，或确认上游算错了".to_string()));
    }
    Ok(n)
}

/// **M297 / B15**：`转储` 的渲染 —— 多行、缩进，专门为「看一眼整个结构」而生。
///
/// ⚠️ 与 `display` / `py_repr` 的分工：那些是**一行**、要塞进 `打印(…)`；
/// 这个是**多行**、只在调试时看。所以标量照样走 `jishi_repr`（真值渲染只有
/// 一份），容器怎么分行各自决定 —— 两宿主必须**逐字节一致**，
/// `tests/test_m297_gaps.py` 拿同一份样本对拍。
fn 转储文本(v: &Val, 深度: usize, 缩进: usize) -> String {
    let 空 = " ".repeat(缩进);
    let 内 = " ".repeat(缩进 + 2);
    match v {
        Val::List(l) => {
            let items = l.borrow();
            if items.is_empty() { return "[]".to_string() }
            if 深度 == 0 { return "[…]".to_string() }
            let 行们: Vec<String> = items.iter()
                .map(|x| format!("{内}{}", 转储文本(x, 深度 - 1, 缩进 + 2)))
                .collect();
            format!("[\n{}\n{空}]", 行们.join(",\n"))
        }
        Val::Dict(d) => {
            let d = d.borrow();
            if d.is_empty() { return "{}".to_string() }
            if 深度 == 0 { return "{…}".to_string() }
            let 行们: Vec<String> = d.iter()
                .map(|(k, x)| format!("{内}{}: {}", py_repr(k), 转储文本(x, 深度 - 1, 缩进 + 2)))
                .collect();
            format!("{{\n{}\n{空}}}", 行们.join(",\n"))
        }
        Val::Variant(v) => {
            let label = variant_label(&v.enum_cls, v.idx);
            if v.values.is_empty() { return format!("{label}()") }
            if 深度 == 0 { return format!("{label}(…)") }
            let fields = &v.enum_cls.variants[v.idx].fields;
            let 行们: Vec<String> = fields.iter().zip(v.values.iter())
                .map(|(name, x)| format!("{内}{}: {}", name,
                                        转储文本(x, 深度 - 1, 缩进 + 2)))
                .collect();
            format!("{label}(\n{}\n{空})", 行们.join(",\n"))
        }
        Val::Record(r) => {
            if r.values.is_empty() { return format!("{}()", r.class.name) }
            if 深度 == 0 { return format!("{}(…)", r.class.name) }
            let 行们: Vec<String> = r.class.fields.iter().zip(r.values.iter())
                .map(|(name, x)| format!("{内}{}: {}", name,
                                        转储文本(x, 深度 - 1, 缩进 + 2)))
                .collect();
            format!("{}(\n{}\n{空})", r.class.name, 行们.join(",\n"))
        }
        _ => py_repr(v),
    }
}

/// M357：`文本(x)` 的标量快路径（与 `format_value(top=true)` 逐字相同，省掉中间 `String`）。
fn 标量转文本(v: &Val) -> Option<Val> {
    match v {
        Val::Str(s) => Some(Val::Str(s.clone())),
        Val::Int(i) => Some(Val::Str(jstr::JStr::从整数(i.get()))),
        Val::None_ => Some(Val::Str(jstr::JStr::new("空"))),
        Val::Bool(true) => Some(Val::Str(jstr::JStr::new("真"))),
        Val::Bool(false) => Some(Val::Str(jstr::JStr::new("假"))),
        _ => None,
    }
}

pub(crate) fn display(v: &Val) -> String {
    match v {
        Val::None_ => "空".to_string(),
        Val::Bool(true) => "真".to_string(),
        Val::Bool(false) => "假".to_string(),
        Val::Int(i) => i.to_string(),
        Val::Float(f) => format_float(*f),
        Val::Str(s) => s.to_string(),
        // 字节（M113）：`字节(0C FF 00)` —— 见下面的 `bytes_display`
        Val::Bytes(b) => bytes_display(b),
        Val::Image(im) => im.显示(),
        // 原样片段显示成它本身（与 Python 侧 `_Raw.__str__` 同行为）
        Val::HtmlRaw(s) => s.clone(),
        Val::Dec(d) => d.to_string(),
        // 与 Python 的 `str(datetime)` 一致：`2026-09-01 00:00:00`
        Val::Date(d) => d.to_display(),
        Val::Table(t) => t.display(),
        Val::Slice(s) => slice_repr(s),
        // 活迭代器是**内部值**（只有 `FOR_ITER` 看得见），但 `display` 得有个分支。
        // 与 Python 侧对迭代器的处理一致：不假装它是列表。
        Val::ListIter(_) | Val::GuardedIter(_) | Val::StrIter(_) => "<迭代器>".to_string(),
        Val::List(l) => {
            let items: Vec<String> = l.borrow().iter().map(py_repr).collect();
            format!("[{}]", items.join(", "))
        }
        Val::Dict(d) => {
            let items: Vec<String> = d.borrow().iter()
                .map(|(k, v)| format!("{}: {}", py_repr(k), py_repr(v))).collect();
            format!("{{{}}}", items.join(", "))
        }
        // 空集合不写成 `{}`——那是空字典（与 Python 侧 `JishiSet.__repr__` 一致）
        Val::Set(s) => {
            let items: Vec<String> = s.borrow().iter().map(py_repr).collect();
            if items.is_empty() { "集合()".to_string() }
            else { format!("{{{}}}", items.join(", ")) }
        }
        Val::Func(f) => format!("<函数 {}>", f.name),
        // ⚠️ 绑定方法（`甲.方法`）显示成 `<方法>`，与字节码侧的 `BoundMethod`
        // 分支**逐字相同** —— 同一段源码在两个执行器上打出的字必须一样。
        Val::WalkFn(f) => if f.self_val.is_some() {
            "<方法>".to_string()
        } else {
            format!("<函数 {}>", f.name)
        },
        Val::Class(c) => format!("<类 {}>", c.name),
        Val::Record(r) => record_display(r),
        Val::RecordClass(c) => format!("<记录类型 {}>", c.name),
        Val::Variant(v) => variant_display(v),
        Val::EnumClass(ec) => format!("<枚举 {}>", ec.name),
        Val::VariantCtor(ctor) => variant_label(&ctor.enum_cls, ctor.idx),
        // 自定义的「文本」方法需要 VM 才能调用，而 display 拿不到 VM——
        // 所以这里仍是落回写法；`打印`/`文本` 在**有 VM** 的地方先问「文本()」
        // （见内建「打印」与 `format_value`）。
        Val::Instance(i) => {
            let cls = i.borrow().class.name.clone();
            format!("<{} 实例>", cls)
        }
        // 宿主对象（M165d）：`<计时器 对象>`。Python 侧是
        // `<__main__._计时器 object at 0x…>`（带地址，**不可能逐字一致**），
        // 所以两边都只保证「看得出是什么东西」——`打印(计时器)` 本来也不是
        // 正经用法，正经用法是 `.耗时()`。
        Val::Native(o) => format!("<{} 对象>", o.type_name),
        Val::File(f) => {
            let h = f.borrow();
            format!("<文件 {}（{}）>", h.path, h.state())
        }
        Val::Module(n, _) => format!("<模块 {n}>"),
        // ⚠️ 与 Python 的 `jishi_repr` **逐字**一致（`<内建 打印>`、
        // `<异常类型 值错误>`）—— 2026-10-07 修：宿主以前给 `<内建函数 打印>` /
        // 裸的 `值错误`。旧测试没覆盖到（`test_m32` 的 `_agree` 只比 Python VM
        // 与 Node，没算上 Rust），是「调试器 `变量 全部` 对拍」照出来的。
        Val::Builtin(b) => format!("<内建 {}>", b.name),
        Val::ExcType(t) => format!("<异常类型 {t}>"),
        // 只在「信号穿过 finally」的内部流程里短暂出现，用户看不到
        Val::LoopSignal(c) => if *c == 1 { "中断".to_string() } else { "继续".to_string() },
        Val::BoundMethod(_) | Val::UserMethod { .. } => "<方法>".to_string(),
        Val::Cell(_) => "<单元>".to_string(),
        // 与 Python 侧 `JishiSuper.__repr__` 一致
        Val::Super(sp) => format!("<超 {}>", sp.defining),
        // 与 Node 侧 `JishiError.render()` 同一套（M56）：
        // 有码时「错误 E2008：断言没通过（故意失败）」，没码时「错误（异常）：…」
        // M155：与 Python 的 `str(JishiError)`（= `render()`）、Node 的
        // `JishiError.render()` **同一形状**：头 + 位置框 + 调用链 + 提示。
        // 以前宿主只印一行头，另外两个执行器印四五行 —— `打印(e)` 是用户
        // 排查问题的主要手段，长得不一样就等于「同一段程序三种行为」。
        //
        // ⚠️ **没有源码行**（`┌─` 之后直接收口）：源码行只在 CLI 出口补
        // （Python 侧 `with_source`），被捕获的异常本来就拿不到它 ——
        // 三边一致，不是漏了。
        Val::Exc(e) => {
            let 错 = ExcValue::to_error(e);
            render_error_with(&错, &e.filename, &|_: i64| None)
                .trim_end_matches('\n')
                .to_string()
        },
    }
}

/// 容器内文本的引用（`jishi_repr(top=False)` 那一支）。
///
/// 与 Python 的 `repr(str)` 在**常见字符**上逐字一致：
/// 定界引号的选择（文本含 `'` 且不含 `"` 时改用 `"`）、转义 `\` 与定界引号、
/// 以及 `\n` / `\r` / `\t`。
///
/// ⚠️ **已知残留差异**（如实登记）：其余不可打印字符 Python 会写成 `\xNN` /
/// `\uNNNN`（要判 `str.isprintable()`，依赖整张 Unicode 分类表），本宿主
/// **原样输出**。这与 Node 侧 `pyRepr` 对齐（两边同一套小规则）——
/// 见 `docs/设计决策.md` 里「`repr(str)` 全套转义规则是个填不满的坑」那段。
///
/// 🔴 以前这里是 `format!("'{s}'")`：**一个字符都不转义**，于是 Windows 上
/// `打印(路径.递归列出(…))` 在 Rust 给 `['子\a.md']`、在 Python 给
/// `['子\\a.md']` —— 四个执行器不一致（2026-10-11 M108 补 `路径.按模式找`
/// 时撞出来：新函数返回的正是这种带 `\` 的相对路径）。
pub(crate) fn 引用文本(s: &str) -> String {
    let 用双引号 = s.contains('\'') && !s.contains('"');
    let 界 = if 用双引号 { '"' } else { '\'' };
    let mut out = String::with_capacity(s.len() + 2);
    out.push(界);
    for c in s.chars() {
        match c {
            '\\' => out.push_str("\\\\"),
            '\n' => out.push_str("\\n"),
            '\r' => out.push_str("\\r"),
            '\t' => out.push_str("\\t"),
            c if c == 界 => {
                out.push('\\');
                out.push(c);
            }
            c => out.push(c),
        }
    }
    out.push(界);
    out
}

pub(crate) fn py_repr(v: &Val) -> String {
    match v {
        Val::Str(s) => 引用文本(s),
        // 空/真/假 用中文——与 Python 侧 jishi_repr、JS 侧 pyRepr 一致（M27）
        Val::Bool(true) => "真".to_string(),
        Val::Bool(false) => "假".to_string(),
        Val::None_ => "空".to_string(),
        _ => display(v),
    }
}

/// 浮点 → 文本 —— **Python `repr(float)` 的规则**（M155）。
///
/// 以前这里分两句：整数就给 `{:.1}`、其余给 `to_string()`。于是
/// `打印(1e16)` 宿主给 `10000000000000000.0`、Python 给 `1e+16`；
/// `打印(1e300)` 宿主直接打 **301 位**（`to_string()` 从不用指数）。
/// 同一段程序在两个执行器上长得完全不同 —— 而数字是最常被打印的东西。
///
/// 规则（与 CPython 一致）：
/// - **科学计数法**当且仅当 `|x| >= 1e16` 或 `0 < |x| < 1e-4`（即十进制指数 ≥ 16 或 ≤ -5）；
/// - 指数写法是 `e+16` / `e-05`（**带符号、至少两位**），尾数是 `1` / `1.5`（不补 `.0`）；
/// - 普通写法下**整数值补 `.0`**（`2.0` 而不是 `2`，与 `打印(2.0)` 的既有口径一致）。
pub(crate) fn format_float(f: f64) -> String {
    if f.is_nan() {
        return "nan".to_string();
    }
    if f.is_infinite() {
        return if f < 0.0 { "-inf".to_string() } else { "inf".to_string() };
    }
    // `{:e}` 给的是**最短往返**的尾数 + 科学计数法指数（Rust 的 Display 不给指数）
    let raw = format!("{:e}", f);           // 例：`1.5e0` / `3.0000000000000004e-1` / `1e300`
    let (负, 体) = match raw.strip_prefix('-') {
        Some(rest) => (true, rest),
        None => (false, raw.as_str()),
    };
    let (尾数, 指文) = match 体.split_once('e') {
        Some((m, e)) => (m, e),
        None => (体, "0"),
    };
    let 指: i32 = 指文.parse().unwrap_or(0);
    let 数字: String = 尾数.chars().filter(|c| *c != '.').collect();
    let 数字 = if 数字.is_empty() { "0".to_string() } else { 数字 };
    let mut out = String::new();
    if 负 {
        out.push('-');
    }
    if 指 >= 16 || 指 <= -5 {
        // 指数写法：尾数 `d[.ddd]` + `e±NN`
        out.push_str(&数字[..1]);
        if 数字.len() > 1 {
            out.push('.');
            out.push_str(&数字[1..]);
        }
        out.push('e');
        out.push(if 指 < 0 { '-' } else { '+' });
        let 绝对值 = 指.unsigned_abs();
        if 绝对值 < 10 {
            out.push('0');
        }
        out.push_str(&绝对值.to_string());
        return out;
    }
    // 普通写法：按指数把小数点挪回去
    let 点位置 = 指 + 1;                     // 数字里小数点该落在第几位之后
    if 点位置 <= 0 {
        out.push_str("0.");
        for _ in 0..(-点位置) {
            out.push('0');
        }
        out.push_str(&数字);
    } else if (点位置 as usize) < 数字.len() {
        out.push_str(&数字[..点位置 as usize]);
        out.push('.');
        out.push_str(&数字[点位置 as usize..]);
    } else {
        out.push_str(&数字);
        for _ in 0..(点位置 as usize - 数字.len()) {
            out.push('0');
        }
        out.push_str(".0");                 // 整数值补 `.0`（`打印(2.0)` → `2.0`）
    }
    out
}

pub(crate) fn binop(op: i64, l: Val, r: Val) -> Result<Val, JishiError> {
    use Val::*;
    // 至少一边是精确小数 → 走十进制（0.1 + 0.2 才等于 0.3）
    if matches!(op, 0..=6) && has_dec(&l, &r) {
        return dec_binop(op, &l, &r);
    }
    let result = match op {
        // 整数加减乘用 checked：i128 也会到边界，release 模式下溢出是
        // **静默回绕**（给一个错的数）。到边界就报错——本宿主不做任意精度，
        // 但也绝不悄悄给错值（M32）。
        0 => match (l, r) { (Int(a), Int(b)) => { let (a, b) = (a.get(), b.get()); Int(crate::jint::JInt::new(big_ok(a.checked_add(b))?)) }, (a, b) => numeric_add(a, b)? },
        1 => match (l, r) { (Int(a), Int(b)) => { let (a, b) = (a.get(), b.get()); Int(crate::jint::JInt::new(big_ok(a.checked_sub(b))?)) }, (a, b) => numeric_sub(a, b)? },
        2 => match (l, r) { (Int(a), Int(b)) => { let (a, b) = (a.get(), b.get()); Int(crate::jint::JInt::new(big_ok(a.checked_mul(b))?)) }, (a, b) => numeric_mul(a, b)? },
        // ⚠️ 除零的**消息是空的**（Python 侧就是 `RunZeroDivisionError("")`）：
        // 标题已经是「不能除以零」，再来一条同义的消息会让 `e.消息` 与三个
        // Python 执行器不一样（R6.2 对齐）。渲染那边本来就会跳过空消息。
        3 => { let (a, b) = to_num_pair_op(l, r, "/")?; if b == 0.0 { return Err(err("除零错误", "")); } Float(a / b) }
        // 🔴 M165：整数 `//` `%` 走**整数路径**。原来一律转 f64 再算，两个后果：
        //   ① 判错符 —— Rust 的 `%` 是截断语义（`-7 % 3 == -1`），
        //      Python 是向下取整语义（`-7 % 3 == 2`）；`//` 靠 `.floor()` 侥幸对了；
        //   ② 丢精度 —— f64 只有 53 位尾数，`9007199254740993 // 1` 会变 ...992。
        // 顺带也快：省掉「转 f64 → 算 → 转回来」三轮转换。
        4 => match (&l, &r) {
            (Int(a), Int(b)) => {
                if b.get() == 0 { return Err(err("除零错误", "")); }
                Int(crate::jint::JInt::new(floor_div(a.get(), b.get())?))
            }
            // 有浮点参与时结果仍是浮点（Python `7.5 // 2` 是 `3.0`，不是 `3`）
            _ => {
                let (a, b) = to_num_pair_op(l, r, "//")?;
                if b == 0.0 { return Err(err("除零错误", "")); }
                Float((a / b).floor())
            }
        },
        5 => match (&l, &r) {
            (Int(a), Int(b)) => {
                if b.get() == 0 { return Err(err("除零错误", "")); }
                Int(crate::jint::JInt::new(floor_mod(a.get(), b.get())?))
            }
            _ => {
                let (a, b) = to_num_pair_op(l, r, "%")?;
                if b == 0.0 { return Err(err("除零错误", "")); }
                Float(float_mod(a, b))
            }
        },
        6 => {
            // 整数底数 + 非负整数指数 → 走整数幂：Python 里 `2 ** 64` 是 int
            // 而不是 float（M32）。用快速幂，免得 `1 ** 1000000000` 这类
            // 退化成十亿次循环；真溢出时由 big_ok 报错。
            if let (Int(a), Int(b)) = (l.clone(), r.clone()) {
                let (a, b) = (a.get(), b.get());
                if b >= 0 {
                    let mut base = a;
                    let mut e = b as u128;
                    let mut acc: i128 = 1;
                    while e > 0 {
                        if e & 1 == 1 { acc = big_ok(acc.checked_mul(base))?; }
                        e >>= 1;
                        if e > 0 { base = big_ok(base.checked_mul(base))?; }
                    }
                    return Ok(Int(crate::jint::JInt::new(acc)));
                }
            }
            let (a, b) = to_num_pair(l, r)?;
            Float(a.powf(b))
        }
        // M318：位运算（只收整数，负数按二补码；与内建 位与/左移/右移 同口径）
        7 => {
            let a = as_bit_int(&l, "&")?;
            let b = as_bit_int(&r, "&")?;
            Int(crate::jint::JInt::new(a & b))
        }
        8 => {
            let a = as_bit_int(&l, "|")?;
            let b = as_bit_int(&r, "|")?;
            Int(crate::jint::JInt::new(a | b))
        }
        9 => {
            let a = as_bit_int(&l, "^")?;
            let b = as_bit_int(&r, "^")?;
            Int(crate::jint::JInt::new(a ^ b))
        }
        10 => {
            let a = as_bit_int(&l, "<<")?;
            let n = shift_count(&r, "<<")?;
            if n >= 128 {
                return Err(err("类型错误",
                    "「<<」的结果超出整数范围（Rust 宿主整数到 i128 就到边界）"));
            }
            let v = a.checked_shl(n as u32).ok_or_else(||
                err("类型错误",
                    "「<<」的结果超出整数范围（Rust 宿主整数到 i128 就到边界）"))?;
            // checked_shl 只管位数 < 128，不管数值溢出（1 << 127 会静默变负）——
            // 用算术右移回验：溢出时回不到原值，明确报错（不静默给错值）。
            if (v >> n) != a {
                return Err(err("类型错误",
                    "「<<」的结果超出整数范围（Rust 宿主整数到 i128 就到边界）"));
            }
            Int(crate::jint::JInt::new(v))
        }
        11 => {
            let a = as_bit_int(&l, ">>")?;
            let n = shift_count(&r, ">>")?;
            if n >= 128 {
                return Ok(Int(crate::jint::JInt::new(if a < 0 { -1 } else { 0 })));
            }
            Int(crate::jint::JInt::new(a >> n))
        }
        _ => return Err(err("运行期错误", "不支持的运算符")),
    };
    Ok(result)
}

/// Python 语义的**向下取整**整除（`-7 // 3 == -3`，不是 Rust `/` 的 `-2`）。
///
/// `i128::MIN / -1` 在 Rust 里会 panic，所以走 `checked_div` —— 溢出时报中文错
/// （Python 那边是大整数不会溢出，这是 Rust 宿主有界的已登记边界）。
fn floor_div(a: i128, b: i128) -> Result<i128, JishiError> {
    let q = big_ok(a.checked_div(b))?;
    // 余数符号跟被除数一致；与被除数、除数**异号**且余数不为 0 时，真商要再小 1
    if a % b != 0 && ((a < 0) != (b < 0)) { Ok(q - 1) } else { Ok(q) }
}

/// Python 语义的取模（结果符号**跟除数一致**：`-7 % 3 == 2`、`7 % -3 == -2`）。
fn floor_mod(a: i128, b: i128) -> Result<i128, JishiError> {
    let r = big_ok(a.checked_rem(b))?;
    Ok(if r != 0 && ((r < 0) != (b < 0)) { r + b } else { r })
}

/// 浮点取模，同样按 Python 的向下取整语义（`-7.5 % 2 == 0.5`）。
///
/// `-0.0` 归一成 `0.0`：Python 里 `-4.0 % 2` 打印的是 `0.0` 而不是 `-0.0`。
fn float_mod(a: f64, b: f64) -> f64 {
    let r = a % b;
    if r == 0.0 { return 0.0; }
    if (r < 0.0) != (b < 0.0) { r + b } else { r }
}

fn numeric_add(a: Val, b: Val) -> Result<Val, JishiError> {
    // 报错分支要用到两个操作数，而 `match (a, b)` 会把它们移走 —— 先留一份
    // 副本（只在出错的那条路上才会用到）。
    let (la, lb) = (a.clone(), b.clone());
    match (a, b) {
        (Val::Int(x), Val::Float(y)) | (Val::Float(y), Val::Int(x)) => Ok(Val::Float(x.get() as f64 + y)),
        (Val::Float(x), Val::Float(y)) => Ok(Val::Float(x + y)),
        (Val::Str(x), Val::Str(y)) => Ok(Val::Str(jstr::JStr::拼接(x.as_str(), y.as_str()))),
        // 字节（M113）：只能字节拼字节 —— 与文本拼会掉到 `_` 那条报错（D79 §三）
        (Val::Bytes(x), Val::Bytes(y)) => {
            let mut out = x.as_ref().clone();
            out.extend_from_slice(&y);
            Ok(Val::Bytes(Rc::new(out)))
        }
        // `[1] + [2]` 造一个**新**列表，不改动任何一边（Python 语义）
        (Val::List(x), Val::List(y)) => {
            let mut out = x.borrow().clone();
            out.extend(y.borrow().iter().cloned());
            Ok(list_new(out))
        }
        _ => Err(err_with_hint(
            "类型错误",
            add_type_msg(&la, &lb),
            // M242 / I2-①：与 Python 侧 `apply_binop` 的 hint **逐字一致**
            // （`check_engines` 拿 `08_类型错误.jsh` 逐字比，差一个字就红）
            format!(
                "左边是 {}、右边是 {}；基石不做隐式类型转换，要显式转成同一类型\
                 （`jishi 解释 E2002` 有完整说明）",
                type_label(&la), type_label(&lb)),
        )),
    }
}

fn numeric_sub(a: Val, b: Val) -> Result<Val, JishiError> {
    match (a, b) {
        (Val::Int(x), Val::Float(y)) => Ok(Val::Float(x.get() as f64 - y)),
        (Val::Float(x), Val::Int(y)) => Ok(Val::Float(x - y.get() as f64)),
        (Val::Float(x), Val::Float(y)) => Ok(Val::Float(x - y)),
        _ => Err(err("类型错误", "不支持的减法")),
    }
}

fn numeric_mul(a: Val, b: Val) -> Result<Val, JishiError> {
    match (a, b) {
        (Val::Int(x), Val::Float(y)) | (Val::Float(y), Val::Int(x)) => Ok(Val::Float(x.get() as f64 * y)),
        (Val::Float(x), Val::Float(y)) => Ok(Val::Float(x * y)),
        (Val::Str(s), Val::Int(n)) | (Val::Int(n), Val::Str(s)) => Ok(Val::Str(s.repeat(n.get() as usize).into())),
        // 字节（M113）：重复 n 遍，n <= 0 给空字节（与 `文本 * n` 同口径）
        (Val::Bytes(b), Val::Int(n)) | (Val::Int(n), Val::Bytes(b)) => {
            let mut out: Vec<u8> = Vec::new();
            for _ in 0..n.get().max(0) { out.extend_from_slice(&b); }
            Ok(Val::Bytes(Rc::new(out)))
        }
        // `[1, 2] * 2` 同样造新列表
        (Val::List(l), Val::Int(n)) | (Val::Int(n), Val::List(l)) => {
            let src = l.borrow();
            let mut out = Vec::new();
            for _ in 0..n.get().max(0) { out.extend(src.iter().cloned()); }
            Ok(list_new(out))
        }
        // M155：**序列 × 非整数** —— 与 Python 侧同一条话
        // （`can't multiply sequence by non-int of type 'float'` 的中文翻译）。
        // 以前宿主只有一句「不支持的乘法」，另四个执行器都说「序列只能乘整数」。
        (a, b) => {
            let 左序列 = matches!(a, Val::Str(_) | Val::List(_) | Val::Bytes(_));
            let 右序列 = matches!(b, Val::Str(_) | Val::List(_) | Val::Bytes(_));
            if 左序列 != 右序列 {
                let 对方 = if 左序列 { &b } else { &a };
                Err(err("类型错误",
                        format!("序列只能乘整数，不能乘「{}」", type_label(对方))))
            } else {
                Err(err("类型错误", "不支持的乘法"))
            }
        }
    }
}

/// `不能比较「1」和「a」` —— 照 Python 的 `runtime.compare_values`
/// （它把 Python 的 `TypeError` 翻译成这条；宿主原来只有一句「需要数字」，
/// 既没说是**哪两个值**，也没说是在**比较**）。R6.3 对齐。
pub(crate) fn cmp_type_msg(a: &Val, b: &Val) -> String {
    format!("不能比较「{}」和「{}」", display(a), display(b))
}

pub(crate) fn to_num_pair(a: Val, b: Val) -> Result<(f64, f64), JishiError> {
    to_num_pair_op(a, b, "+")
}

/// 同上，但出错时的文案**带上运算符**。
///
/// 照 Python 的 `_type_error_zh` 认的那条
/// `unsupported operand type(s) for -: 'int' and 'str'` →
/// 「「整数」和「文本」不能做「-」运算」。宿主原来只有一句「需要数字」，
/// 既没说是哪两个值、也没说是在做哪个运算（R6.3 对齐）。
pub(crate) fn to_num_pair_op(a: Val, b: Val, op: &str) -> Result<(f64, f64), JishiError> {
    let la = a.clone();
    let lb = b.clone();
    let x = match a { Val::Int(i) => i.get() as f64, Val::Float(f) => f,
        _ => return Err(err("类型错误", arith_type_msg(&la, &lb, op))) };
    let y = match b { Val::Int(i) => i.get() as f64, Val::Float(f) => f,
        _ => return Err(err("类型错误", arith_type_msg(&la, &lb, op))) };
    Ok((x, y))
}

/// `「整数」和「文本」不能做「-」运算`（Python 侧 `_type_error_zh` 的那条）。
pub(crate) fn arith_type_msg(a: &Val, b: &Val, op: &str) -> String {
    format!("「{}」和「{}」不能做「{op}」运算", type_label(a), type_label(b))
}

// ---------------------------------------------------------------------------
// 精确小数（M29）
// ---------------------------------------------------------------------------

/// 把值转成精确小数（对齐 Python 侧 `_to_decimal`）。
///
/// 文本也认（`精确("1") + "2"` 在 Python 侧就是 3）；布尔不认——
/// 布尔不是数字，放进来只会让 `精确(真)` 这种写法悄悄成立。
fn to_dec(v: &Val) -> Result<Dec, JishiError> {
    match v {
        Val::Dec(d) => Ok((**d).clone()),
        Val::Bool(b) => Err(err("类型错误", format!(
            "布尔值「{}」不能当精确小数", if *b { "真" } else { "假" }))),
        Val::Int(i) => Ok(Dec { coef: BigInt::from_i128(i.get()), exp: 0 }),
        Val::Float(f) => Dec::from_f64(*f).ok_or_else(|| err("类型错误",
            format!("「{f}」不能变成精确小数（不是有限数）"))),
        Val::Str(s) => Dec::parse(s).ok_or_else(|| err("类型错误",
            format!("不能把「{s}」当作精确小数"))),
        other => Err(err("类型错误", format!(
            "不能把「{}」转成精确小数", type_label(other)))),
    }
}

fn has_dec(l: &Val, r: &Val) -> bool {
    matches!(l, Val::Dec(_)) || matches!(r, Val::Dec(_))
}

/// 至少一边是精确小数的二元运算（+ - * / // % **）。
fn dec_binop(op: i64, l: &Val, r: &Val) -> Result<Val, JishiError> {
    let a = to_dec(l)?;
    let b = to_dec(r)?;
    let zero = b.is_zero();
    let out = match op {
        0 => a.add(&b),
        1 => a.sub(&b),
        2 => a.mul(&b),
        3 | 4 | 5 => {
            if zero { return Err(err("除零错误", "")); }
            let (q, rem) = a.divmod_floor(&b).unwrap();
            if op == 4 { q } else if op == 5 { rem } else { a.div(&b).unwrap() }
        }
        6 => {
            // 只支持整数次幂。非整数指数是**近似**运算，各执行器实现细节
            // 一定会漂移，宁可不支持也不要「看起来能跑、结果对不上」。
            let n = b.to_i64().ok_or_else(|| err("类型错误",
                format!("「**」的指数要整数，但给的是 {}", b.to_string())))?;
            a.powi(n).ok_or_else(|| err("值错误", "精确小数的幂算不出来（结果太极端）"))?
        }
        _ => return Err(err("类型错误", "精确小数不支持这个运算")),
    };
    Ok(Val::Dec(Rc::new(out)))
}

/// 至少一边是精确小数的比较（== != < > <= >=）。
fn dec_compare(op: i64, l: &Val, r: &Val) -> Result<Val, JishiError> {
    let a = to_dec(l)?;
    let b = to_dec(r)?;
    let ord = a.cmp(&b);
    let out = match op {
        0 => ord == std::cmp::Ordering::Equal,
        1 => ord != std::cmp::Ordering::Equal,
        2 => ord == std::cmp::Ordering::Less,
        3 => ord == std::cmp::Ordering::Greater,
        4 => ord != std::cmp::Ordering::Greater,
        5 => ord != std::cmp::Ordering::Less,
        _ => return Err(err("运行期错误", "不支持的比较")),
    };
    Ok(Val::Bool(out))
}

/// 方法：舍入 / 绝对值 / 转文本（对齐 Python 侧 DECIMAL_METHODS）。
fn dec_call(name: &str, d: &Dec, args: &[Val]) -> Result<Val, JishiError> {
    match name {
        "舍入" => {
            need_args(name, args, 0, 1)?;
            let digits = match args.first() {
                None => 2i128,
                Some(v) => match v { Val::Int(i) => i.get(), _ => return Err(err("类型错误",
                    "「舍入」的位数要是整数")) },
            };
            // 金额场景用「四舍五入」（HalfUp），而不是默认的银行家舍入——
            // 后者更「标准」但不合用户直觉
            // 再按定点写法重新构造一遍：Python 侧最后一步是
            // `Decimal(format(rounded, "f"))`，舍到十位/百位时会得到
            // `1.2E+3`，那在金额场景里没人想看——换回 `1200`（M32）
            let r = d.quantize10(-(digits as i32), Round::HalfUp);
            let back = Dec::parse(&r.to_fixed_string()).unwrap_or(r);
            Ok(Val::Dec(Rc::new(back)))
        }
        "绝对值" => { need_args(name, args, 0, 0)?; Ok(Val::Dec(Rc::new(d.abs()))) }
        "转文本" => { need_args(name, args, 0, 0)?; Ok(Val::Str(d.to_string().into())) }
        _ => Err(err("类型错误", format!("「{name}」方法调用未实现"))),
    }
}


/// M358：标量比较快速判定（与 `compare` 的 0..=5 语义逐条一致，只覆盖
/// Str/Int/Bool 相等与 Int 六种；返回 `None` 表示走通用 `compare`）。
#[inline]
fn 标量比较(cmp: i64, l: &Val, r: &Val) -> Option<bool> {
    match (cmp, l, r) {
        (0, Val::Str(a), Val::Str(b)) => Some(a == b),
        (1, Val::Str(a), Val::Str(b)) => Some(a != b),
        (0, Val::Bool(a), Val::Bool(b)) => Some(a == b),
        (1, Val::Bool(a), Val::Bool(b)) => Some(a != b),
        (0, Val::Int(a), Val::Int(b)) => Some(a == b),
        (1, Val::Int(a), Val::Int(b)) => Some(a != b),
        (2, Val::Int(a), Val::Int(b)) => Some(a < b),
        (3, Val::Int(a), Val::Int(b)) => Some(a > b),
        (4, Val::Int(a), Val::Int(b)) => Some(a <= b),
        (5, Val::Int(a), Val::Int(b)) => Some(a >= b),
        _ => None,
    }
}

/// M358：内建方法快速路径（只处理剖面最热的几个；未命中返回 `None` 走通用
/// `call_bound`/`call_builtin_method`，语义/报错文案不一致时宁可不走）。
fn 快速内建方法(receiver: &Val, name: &str, args: &[Val]) -> Option<Result<Val, JishiError>> {
    match (receiver, name) {
        (Val::List(l), "包含") if args.len() == 1 =>
            Some(Ok(Val::Bool(l.borrow().contains(&args[0])))),
        (Val::List(l), "追加") if args.len() == 1 => {
            l.borrow_mut().push(args[0].clone());
            Some(Ok(Val::None_))
        }
        (Val::Dict(d), "包含") if args.len() == 1 =>
            Some(Ok(Val::Bool(dict_contains(&d.borrow(), &args[0])))),
        (Val::Dict(d), "获取") if (1..=2).contains(&args.len()) => {
            let dflt = if args.len() == 2 { args[1].clone() } else { Val::None_ };
            Some(Ok(dict_get(&d.borrow(), &args[0]).unwrap_or(dflt)))
        }
        (Val::Str(s), "包含") if args.len() == 1 => Some(Ok(Val::Bool(match &args[0] {
            Val::Str(n) => s.contains(n.as_str()),
            other => s.contains(&display(other)),
        }))),
        (Val::Str(s), "开头是") if args.len() == 1 => Some(Ok(Val::Bool(match &args[0] {
            Val::Str(n) => s.starts_with(n.as_str()),
            other => s.starts_with(&display(other)),
        }))),
        (Val::Str(s), "结尾是") if args.len() == 1 => Some(Ok(Val::Bool(match &args[0] {
            Val::Str(n) => s.ends_with(n.as_str()),
            other => s.ends_with(&display(other)),
        }))),
        (Val::Str(s), "查找") if args.len() == 1 => {
            if let Val::Str(n) = &args[0] {
                let r = match s.find(n.as_str()) {
                    Some(b) => s[..b].chars().count() as i128,
                    None => -1,
                };
                Some(Ok(Val::Int(crate::jint::JInt::new(r))))
            } else {
                None
            }
        }
        (Val::Set(st), "包含") if args.len() == 1 =>
            Some(Ok(Val::Bool(st.borrow().contains(&args[0])))),
        (Val::Set(st), "添加") if args.len() == 1 =>
            Some(st.borrow_mut().push(args[0].clone()).map(|_| Val::None_)),
        (Val::Set(st), "丢弃") if args.len() == 1 => {
            st.borrow_mut().remove(&args[0]);
            Some(Ok(Val::None_))
        }
        _ => None,
    }
}

pub(crate) fn compare(op: i64, l: Val, r: Val) -> Result<Val, JishiError> {
    // 算术比较里只要有一边是精确小数就走十进制（`精确("0.3") == 0.3` 为真）。
    // 成员测试/同一性（6–9）**不走**：`精确("1") 在 [1]` 该按元素比，
    // 而不是让「精确」拒绝参加（对齐 Python 侧 apply_compare 的分工）。
    if matches!(op, 0..=5) && has_dec(&l, &r) {
        return dec_compare(op, &l, &r);
    }
    let out = match op {
        0 => l == r,
        1 => l != r,
        // 6–9 是 M23.2 的语义比较，Python 侧放在 CmpOp.IN/NOT_IN/IS/IS_NOT。
        // 这几个码 C VM 不认识、回落宿主，所以在这里实现它们是纯宿主侧工作。
        6 => contains(&r, &l)?,                                    // `l 在 r`
        7 => !contains(&r, &l)?,                                   // `l 不在 r`
        8 => identity_key(&l)? == identity_key(&r)?,               // `l 是 r`
        9 => identity_key(&l)? != identity_key(&r)?,               // `l 不是 r`
        _ => {
            // ✅ **整数对整数直接用 `i128` 比**（不走 f64）。两个理由：
            //
            // ① 正确性：原来的路径是「两边都 `as f64` 再比」，超过 2^53 就开始
            //    失真 —— `2 ** 62 > 2 ** 62 - 1` 在 Rust 上曾给出**假**，
            //    而另外四个执行器都精确比较（Python 任意精度 / C VM 是 int64 /
            //    Node 用 bigint）。整数比较是最不该出错的地方。
            // ② 性能：`当 i > 0` 这种热循环正是这一支，省掉两次 `clone` 与
            //    两次 f64 转换。
            //
            // ⚠️ `==` / `!=`（op 0/1）在上面走 `Val::eq`，本来就精确，不经过这里。
            if let (Val::Int(a), Val::Int(b)) = (&l, &r) {
                return Ok(Val::Bool(match op {
                    2 => a < b,
                    3 => a > b,
                    4 => a <= b,
                    5 => a >= b,
                    _ => return Err(err("运行期错误", "不支持的比较")),
                }));
            }
            // 字节对字节按**字典序**（M113，与 Python 的 bytes 一致）。
            // ⚠️ 与文本同理，不能走下面的 `to_num_pair`（那是转数字的）；
            // 跨类型则落到 cmp_type_msg 报「不能比较」。
            if let (Val::Bytes(a), Val::Bytes(b)) = (&l, &r) {
                let (a, b) = (a.as_slice(), b.as_slice());
                return Ok(Val::Bool(match op {
                    2 => a < b,
                    3 => a > b,
                    4 => a <= b,
                    5 => a >= b,
                    _ => return Err(err("运行期错误", "不支持的比较")),
                }));
            }
            // 🔴 M199：**文本**按码点比（UTF-8 的字节序就是码点序，所以直接比
            // `str` 的字节即可）。
            //
            // 这一支原来**完全缺失** —— 而另外三个宿主早就支持了：
            // Python 的 `str < str` 天然按码点；Node 的 `orderCompare` 在 M55
            // 就改成 `Array.from` 逐码点比（JS 直接 `<` 是 UTF-16 码元序，
            // 星平面字符会错）；C VM 用 `memcmp` 比 UTF-8 字节（jsvm.c 里写着
            // 「字节序 == 码点序」）。于是同一个 `"甲" < "乙"` 在三个宿主上是
            // `真`、在 Rust 宿主上是 `E2002 类型错误` —— 下游写数据库的人只好
            // 手写逐码点比较（`值库_比较`），每个写库的人重复造一遍轮子。
            //
            // 📌 为什么不是「字符串按字典序」这种含糊说法：**必须钉死按码点**。
            //    UTF-16 码元序在 `U+E000..U+FFFF` 与星平面之间会翻个个儿
            //    （代理项 D800..DFFF 排在 E000 前面），那是另一套顺序。
            if let (Val::Str(a), Val::Str(b)) = (&l, &r) {
                let (a, b) = (a.as_bytes(), b.as_bytes());
                return Ok(Val::Bool(match op {
                    2 => a < b,
                    3 => a > b,
                    4 => a <= b,
                    5 => a >= b,
                    _ => return Err(err("运行期错误", "不支持的比较")),
                }));
            }
            // 🔴 M211：**列表**按字典序逐项比（`[1, 2] < [1, 3]` 为真）。
            //
            // 这一支和上面 TEXT 那支是同一类漏：`try_cmp_vals`（排序/最值用的
            // 那张总序表）从 M33 起就支持列表，**但 `<` 运算符没走它** ——
            // 于是 `[1, 2] < [1, 3]` 在 Python（原生 list 比较）、Node
            // （`orderCompare` 递归）、C VM（回落 Python `apply_compare`）上都是
            // `真`，只有 Rust 宿主掉进下面的 `to_num_pair` 报「E2002 类型错误」。
            // 下游写 `基石数据库` 的人为此手写了逐项比较。
            //
            // 元素不可比（`[1] < ["a"]`）时 `try_cmp_vals` 给 None ⇒ 报「不能比较」
            // —— 与 Python 抛 TypeError 后翻出来的那句同一个口径（外层两个列表）。
            if let (Val::List(_), Val::List(_)) = (&l, &r) {
                let ord = try_cmp_vals(&l, &r)
                    .ok_or_else(|| err("类型错误", cmp_type_msg(&l, &r)))?;
                return Ok(Val::Bool(match op {
                    2 => ord == std::cmp::Ordering::Less,
                    3 => ord == std::cmp::Ordering::Greater,
                    4 => ord != std::cmp::Ordering::Greater,
                    5 => ord != std::cmp::Ordering::Less,
                    _ => return Err(err("运行期错误", "不支持的比较")),
                }));
            }
            // 混了浮点 / 精确小数（精确小数上面已分流）→ 仍走 f64。
            let (la, lb) = (l.clone(), r.clone());
            let (a, b) = to_num_pair(l, r)
                .map_err(|_| err("类型错误", cmp_type_msg(&la, &lb)))?;
            match op {
                2 => a < b,
                3 => a > b,
                4 => a <= b,
                5 => a >= b,
                _ => return Err(err("运行期错误", "不支持的比较")),
            }
        }
    };
    Ok(Val::Bool(out))
}

/// 成员测试（`item 在 container`）——与 Python 侧 `runtime.contains` 同一套语义：
/// 列表按值、字典按**键**、文本找子串（range 解出来的列表同理）。
fn contains(container: &Val, item: &Val) -> Result<bool, JishiError> {
    match container {
        Val::List(l) => Ok(l.borrow().iter().any(|x| x == item)),
        // 🔴 M199：字典走**哈希索引**（`dict_contains`），不是线性扫 `items`。
        //
        // 原来这里是 `d.borrow().iter().any(|(k, _)| k == item)` —— 语义没错，但
        // `items` 是插入顺序的 `Vec`，**每查一个不存在的键就全表扫一遍**。
        // 实测（10 万键、2000 次）：未命中 0.87 秒，而 `字典.获取` 只要 0.0021 秒
        // —— **慢 408 倍**；同一个脚本在 Python 宿主上是 0.0113 秒（Python 的
        // `in dict` 本来就走哈希）。也就是说这是 **Rust 宿主独有的退化**，
        // 而「先查再写」恰恰是索引、缓存、去重表最常写的形状。
        Val::Dict(d) => Ok(dict_contains(&d.borrow(), item)),
        Val::Str(s) => {
            let needle = match item { Val::Str(t) => t.to_string(), other => display(other) };
            Ok(s.contains(&needle))
        }
        Val::Set(s) => Ok(s.borrow().contains(item)),
        // 字节（M113）：找另一串字节 = 子串；找整数 = 有没有这个字节值
        // （与 Python 的 `b"a" in b"abc"` / `97 in b"abc"` 两个用法一致）。
        // 越界的整数给「假」而不是报错 —— 也是 Python 的口径。
        Val::Bytes(b) => match item {
            // `空字节 在 任意字节` 为真（与 Python 的 `b"" in b"abc"` 一致）
            Val::Bytes(t) => Ok(t.is_empty()
                || b.windows(t.len()).any(|w| w == t.as_slice())),
            Val::Int(n) => Ok((0..=255).contains(&n.get()) && b.contains(&(n.get() as u8))),
            Val::Bool(t) => Ok(b.contains(&(if *t { 1u8 } else { 0u8 }))),
            other => Err(err("类型错误", format!(
                "不能在字节里找「{}」，只能找某个字节值（整数 0-255）或另一串字节",
                type_label(other)))),
        },
        _ => Err(err("类型错误",
            format!("「{}」不能在「{}」里找", display(item), display(container)))),
    }
}

/// 「是/不是」的同一性指纹（见 `identity_key`）。派生 `PartialEq` 即可：
/// 三个变体各自比各自的内容。
#[derive(PartialEq)]
enum IdKey {
    /// 空 / 真 / 假：单例，只和自己同一（`(是否为空, 是否真)`）
    Singleton(bool, bool),
    /// 数字 / 文本：按值比（`(类型名, 值的文本)`）
    Value(String, String),
    /// 列表 / 字典：按对象身份（同一份 `Rc` 的地址）
    Identity(usize),
}

/// 「是/不是」的同一性指纹——对齐 Python 侧 `_identity_snapshot`：
/// 空/真/假 是单例只和自己同一；数字/文本按**值**比（Python 侧也是这么定的，
/// 否则会有「有时真有时假」的随机感）；列表/字典按**对象身份**——
/// `Rc::as_ptr` 正好就是身份，两个内容相同的列表不是同一个东西。
///
/// 绑定方法（`a.方法`）仍**明确报错**：Python 里每次取属性都是一个新对象
/// （`a.方法 是 a.方法` 为假），而 Rust 侧要用「实例指针 + 方法名」判会得到
/// 真——那会给出与 Python 相反且反直觉的答案，宁可明确不支持。
fn identity_key(v: &Val) -> Result<IdKey, JishiError> {
    match v {
        // 类 / 函数 / 内建 / 异常类型 / 模块：以前一律「明确报错」，因为它们在
        // Rust 里是值类型。M32 给类与函数分配了创建序号，内建用函数指针、
        // 异常类型与模块用唯一名字——于是这几个也能像 Python 那样判同一性了。
        Val::Class(c) => Ok(IdKey::Identity(c.id)),
        Val::Func(f) => Ok(IdKey::Identity(f.id)),
        // ⚠️ **绑定方法**仍明确报错，与字节码侧的 `BoundMethod` 同口径：
        // Python 里每次取属性都是新对象（`a.方法 是 a.方法` 为假），用
        // 「实例 + 方法名」判会得到真 —— 那是与 Python 相反且反直觉的答案。
        Val::WalkFn(f) if f.self_val.is_some() => Err(err("运行期错误",
            format!("Rust 宿主暂不支持对「{}」用「是 / 不是」", display(v)))),
        Val::WalkFn(f) => Ok(IdKey::Identity(f.id)),
        Val::Builtin(b) => Ok(IdKey::Identity(b.f as usize)),
        Val::ExcType(n) => Ok(IdKey::Value("异常类型".into(), n.to_string())),
        Val::Module(n, _) => Ok(IdKey::Value("模块".into(), n.as_str().to_string())),
        Val::None_ => Ok(IdKey::Singleton(true, false)),
        Val::Bool(b) => Ok(IdKey::Singleton(false, *b)),
        Val::Int(i) => Ok(IdKey::Value("整数".into(), i.to_string())),
        Val::Float(f) => Ok(IdKey::Value("小数".into(), f.to_string())),
        Val::Str(s) => Ok(IdKey::Value("文本".into(), s.to_string())),
        // 字节按**值**比（M113）：不可变标量，与「文本」「数字」同一条规矩
        // （对齐 Python 侧 `_identity_snapshot`）
        Val::Bytes(b) => Ok(IdKey::Value("字节".into(), format!("{:?}", b))),
        // 图像（M298）：`是` 按**对象身份**（与 Python 的 `id()` 一致）——
        // 两张内容一样的图 `==` 为真，但不是同一个东西
        Val::Image(im) => Ok(IdKey::Identity(Rc::as_ptr(im) as usize)),
        Val::Dec(d) => Ok(IdKey::Value("精确小数".into(), d.to_string())),
        Val::List(l) => Ok(IdKey::Identity(Rc::as_ptr(l) as usize)),
        Val::Dict(d) => Ok(IdKey::Identity(Rc::as_ptr(d) as usize)),
        Val::Set(s) => Ok(IdKey::Identity(Rc::as_ptr(s) as usize)),
        // 日期按 `Rc` 身份（Python 侧 datetime 走 `id()`）：
        // `d 是 d` 真、两次 `解析` 出来的相同日期互不相同
        Val::Date(d) => Ok(IdKey::Identity(Rc::as_ptr(d) as usize)),
        // 表格同样是引用身份（Python 的 `_Table` 没有自定义 `==`）
        Val::Table(t) => Ok(IdKey::Identity(Rc::as_ptr(t) as usize)),
        // 切片按**值**判（Python 的 `slice(1,2) == slice(1,2)` 为真）
        Val::Slice(s) => Ok(IdKey::Value(
            "切片".into(),
            format!("{:?}|{:?}|{:?}", s.start, s.stop, s.step),
        )),
        // 实例有了 `Rc` 身份——与 Python 侧 `_identity_snapshot` 对实例
        // 用 `id(value)` 一致（`a 是 a` 真，两个 `新建` 出来的互不相同）
        Val::Instance(i) => Ok(IdKey::Identity(Rc::as_ptr(i) as usize)),
        // 记录（M320）：`是` 按对象身份（与 Python `id()` 一致）；`==` 按内容
        Val::Record(r) => Ok(IdKey::Identity(Rc::as_ptr(r) as usize)),
        Val::RecordClass(c) => Ok(IdKey::Identity(Rc::as_ptr(c) as usize)),
        Val::Variant(v) => Ok(IdKey::Identity(Rc::as_ptr(v) as usize)),
        Val::EnumClass(c) => Ok(IdKey::Identity(Rc::as_ptr(c) as usize)),
        Val::VariantCtor(c) => Ok(IdKey::Identity(Rc::as_ptr(c) as usize)),
        // 宿主对象（计时器 / 字节缓冲 / 字体 / 张量…）：按 `Rc<NativeObj>` 的身份
        // （Python 侧是 `id()`）——`a 是 a` 真，两次 `新建` 出来的互不相同。
        //
        // 🔴 **M301 补**：以前这里落到 `other` ⇒ **Rust 明确报错**，而 Python 给
        // 「假」——同一句话两宿主一个报错一个出结果。写 `张量` 的判据时撞出来的
        // （`张量.复制(a) 是 a` 就是这条）：引用语义的对象，「是不是同一个」是
        // **日常动作**，不该是「暂不支持」。
        Val::Native(o) => Ok(IdKey::Identity(Rc::as_ptr(o) as usize)),
        other => Err(err("运行期错误",
            format!("Rust 宿主暂不支持对「{}」用「是 / 不是」", display(other)))),
    }
}

impl PartialEq for Val {
    fn eq(&self, other: &Self) -> bool {
        match (self, other) {
            (Val::None_, Val::None_) => true,
            (Val::Bool(a), Val::Bool(b)) => a == b,
            // 布尔与数值：`真 == 1` / `假 == 0` / `真 == 1.0` 都是**真**。
            //
            // ⚠️ **只靠这一条就对不齐 —— 键的归一必须同时改**（见 `dict_key` /
            // `set_key`）：`==` 说「相等」而哈希键不同，字典 / 集合就会
            // 「查得到」变「查不到」。两处是一对。
            //
            // 🔴 这是 R6 主体做集合时**撞出来的既有分叉**：树遍历 / Python VM /
            // C VM / Node 四个一直给「真」（Python 里 `bool` 是 `int` 的子类，
            // 四侧都照这个语义），**只有 Rust 的 `==` 单独给「假」**——
            // 于是 `{真, 1}` 在 Rust 上是两个元素、`真 在 [1]` 是假。
            // 语料里没有这个形状，所以全语料体检一直绿的。
            (Val::Bool(a), Val::Int(b)) | (Val::Int(b), Val::Bool(a)) => {
                (*a as i128) == b.get()
            }
            (Val::Bool(a), Val::Float(b)) | (Val::Float(b), Val::Bool(a)) => {
                (if *a { 1.0 } else { 0.0 }) == *b
            }
            (Val::Int(a), Val::Int(b)) => a == b,
            (Val::Int(a), Val::Float(b)) | (Val::Float(b), Val::Int(a)) => a.get() as f64 == *b,
            (Val::Float(a), Val::Float(b)) => a == b,
            (Val::Str(a), Val::Str(b)) => a == b,
            // 字节按内容比（M113）；跨类型走到最后的 `_ => false` —— 也就是
            // `字节 == 文本` 给「假」而不报错，与 Python 的 bytes 一致（D79 §三）
            (Val::Bytes(a), Val::Bytes(b)) => a == b,
            // 图像按内容比（M298）：宽、高、通道、像素全一样才算同一张图
            (Val::Image(a), Val::Image(b)) => a == b,
            // 精确小数按**数值**比（`精确("1.0") == 1` 为真，对齐 Python）
            (Val::Dec(a), Val::Dec(b)) => a.cmp(b) == std::cmp::Ordering::Equal,
            (Val::Date(a), Val::Date(b)) => a == b,
            // 表格没有自定义 `==`，按身份比（Python 同）
            (Val::Table(a), Val::Table(b)) => Rc::ptr_eq(a, b),
            (Val::Slice(a), Val::Slice(b)) => {
                a.start == b.start && a.stop == b.stop && a.step == b.step
            }
            (Val::Dec(a), b) => to_dec(b)
                .map(|d| a.cmp(&d) == std::cmp::Ordering::Equal).unwrap_or(false),
            (a, Val::Dec(b)) => to_dec(a)
                .map(|d| d.cmp(b) == std::cmp::Ordering::Equal).unwrap_or(false),
            // 容器的 `==` 是**按值**比较（Python 语义：`[1,2] == [1,2]` 为真）。
            // `Rc<RefCell<Vec<Val>>>` 的 PartialEq 正好逐元素比，递归到 `Val::eq`。
            (Val::List(a), Val::List(b)) => a == b,
            (Val::Dict(a), Val::Dict(b)) => a == b,
            // 集合相等与**顺序无关**（对齐 Python 侧 `JishiSet.__eq__`）
            (Val::Set(a), Val::Set(b)) => {
                let (x, y) = (a.borrow(), b.borrow());
                x.len() == y.len() && x.iter().all(|v| y.contains(v))
            }
            // 实例没有自定义 `==`，按身份比（Python 同）
            (Val::Instance(a), Val::Instance(b)) => Rc::ptr_eq(a, b),
            // 记录（M320）：按「同一个记录类型 + 字段值全相等」比；`是` 才看身份
            (Val::Record(a), Val::Record(b)) => records_equal(a, b),
            (Val::RecordClass(a), Val::RecordClass(b)) => Rc::ptr_eq(a, b),
            // 枚举变体（M368）：按「同一个枚举 + 同一变体 + 字段值全相等」比
            (Val::Variant(a), Val::Variant(b)) => variants_equal(a, b),
            (Val::EnumClass(a), Val::EnumClass(b)) => Rc::ptr_eq(a, b),
            (Val::VariantCtor(a), Val::VariantCtor(b)) => {
                Rc::ptr_eq(&a.enum_cls, &b.enum_cls) && a.idx == b.idx
            }
            // 🔴 M213b（W17）：**函数值、内建、类、文件、宿主对象都按身份比**。
            // 这几支以前**统统落到 `_ => false`** —— 于是 `f == f` 给「假」，
            // 而 Python / Node 给「真」（函数是同一对象）。语料里没有「函数比函数」
            // 这个形状，所以 `check_engines` 一直没抓到。
            //
            // ⚠️ 只比**同一性**、不比「名字相同」：两个分开定义的 `函数 f()` 仍然是
            // 两个对象（Python 同）。`Val::Builtin` 同理 —— `长度 == 长度` 为真，
            // 但用户自己写的 `函数 长度()` 与内建不是同一个对象。
            (Val::Func(a), Val::Func(b)) => Rc::ptr_eq(a, b),
            (Val::WalkFn(a), Val::WalkFn(b)) => Rc::ptr_eq(a, b),
            (Val::Builtin(a), Val::Builtin(b)) => Rc::ptr_eq(a, b),
            // 类按**身份序号**比：`Class` 是 `Box`（`Val::clone` 会深拷贝），
            // 指针比会变成「同一个类也不相等」；`id` 才是身份（与 `IdKey` 同源）。
            (Val::Class(a), Val::Class(b)) => a.id == b.id,
            (Val::File(a), Val::File(b)) => Rc::ptr_eq(a, b),
            (Val::Native(a), Val::Native(b)) => Rc::ptr_eq(a, b),
            _ => false,
        }
    }
}

/// 取负号。
///
/// 🔴 **原来它返回 `Val`，非数字一律给 `空`** —— 那是个**不报错的错答案**：
/// 三个 Python 执行器对 `-「x」` 都报「类型错误（「x」不能取负号）」，
/// 而 Rust 宿主**打印出「空」**（Node 侧给 `NaN`，也错，另记一笔）。
/// R6 主体做树遍历参考执行器时撞出来的：树遍历要共用这个函数，
/// 一量才发现「共用的那一份」自己就是分叉源。
pub(crate) fn unary_neg(v: Val) -> Result<Val, JishiError> {
    match v {
        Val::Int(i) => Ok(Val::Int(crate::jint::JInt::new(-i.get()))),
        Val::Float(f) => Ok(Val::Float(-f)),
        Val::Dec(d) => Ok(Val::Dec(Rc::new(d.neg()))),
        // 布尔按整数取负：对齐 Python（`-True` 是 `-1`，bool 是 int 的子类）。
        Val::Bool(b) => Ok(Val::Int(crate::jint::JInt::new(if b { -1 } else { 0 }))),
        other => Err(err("类型错误",
            format!("「{}」不能取负号", display(&other)))),
    }
}

// ---------------------------------------------------------------------------
// 内建函数
// ---------------------------------------------------------------------------

/// 位运算参数必须是整数（M36）。
///
/// 为什么不收布尔：Python 里 `True & 1` 给 1，但基石把布尔当**独立类型**，
/// 位运算混进逻辑值只会让人困惑 —— 明确报错，与 Python / JS 侧一致。
fn as_bit_int(v: &Val, func: &str) -> Result<i128, JishiError> {
    match v {
        Val::Int(i) => Ok(i.get()),
        _ => Err(err("类型错误", format!(
            "「{}」需要整数，但收到「{}」（{}）", func, display(v), type_label(v)))),
    }
}

/// 位移位数：非负整数，且不能大到把内存撑爆（上限与 Python / JS 侧一致）。
fn shift_count(v: &Val, func: &str) -> Result<i128, JishiError> {
    let n = as_bit_int(v, func)?;
    if n < 0 {
        return Err(err("类型错误",
                       format!("「{}」的位数不能是负数（收到 {}）", func, n)));
    }
    if n > 1_000_000 {
        return Err(err("类型错误",
                       format!("「{}」的位数太大（收到 {}，上限 1000000）", func, n)));
    }
    Ok(n)
}

/// M224：`环境()` 的取值。
///
/// | 编译目标 | 返回值 | 说明 |
/// |---|---|---|
/// | wasm（页面 / 窗口里的页面） | `"页面"` | 没有文件系统、没有进程 |
/// | 原生（CLI / Node / C VM） | `"命令行"` | 有文件/进程/网络 |
///
/// ⚠️ 四个执行器**必须逐字一致**（`test_m51` / 语料对拍）。Python 与 Node 都
/// 返回 `"命令行"` —— 它们是 CLI 宿主，不是页面。
pub(crate) fn 运行环境() -> &'static str {
    // M306：脚本用 `宿主.接入({"平台": ...})` 声明过就按声明的（三宿主同一套取值：
    // 命令行 / 页面 / 小游戏）；没声明就按编译目标（wasm = 页面，其余 = 命令行）。
    if let Some(p) = crate::stdlib::host::声明平台() {
        return match p.as_str() {
            "小游戏" => "小游戏",
            "页面" => "页面",
            _ => "命令行",
        };
    }
    if cfg!(target_arch = "wasm32") {
        "页面"
    } else {
        "命令行"
    }
}

pub(crate) fn new_builtins() -> HashMap<String, Val> {
    let mut m = HashMap::new();
    m.insert("打印".to_string(), crate::builtin("打印", |args, vm| {
        // 走 format_value（不是 display）：顶层文本**不带引号**、空/真/假中文，
        // 而且自定义对象的「文本()」方法在这儿才跑得起来（需要 VM）。
        let mut parts = Vec::with_capacity(args.len());
        for a in args {
            parts.push(vm.format_value(a, true)?);
        }
        // ⚠️ **一次写出一个片段**，不要 `join(" ")` 成一次写 —— Python 侧的
        // `打印` 是 `print(*[...])`，CPython 的 `print` 对**每个**实参各写一次、
        // 分隔符与结尾各写一次。拼接结果一样，但**写出次数**不一样；
        // 而 DAP（R7.5）把每次 `write` 变成一条 `output` 事件 —— 条数不同，
        // 报文序列就对不上了。零实参时只写 `"\n"`（`print()` 就是这个行为）。
        for (i, p) in parts.iter().enumerate() {
            if i > 0 {
                vm.write_output(" ");
            }
            vm.write_output(p);
        }
        vm.write_output("\n");
        Ok(Val::None_)
    }));
    m.insert("输入".to_string(), crate::builtin("输入", |args, vm| {
        need_builtin_args("输入", args, 0, 1)?;
        // 提示语写到输出流（不换行），与 Python 的 `input(prompt)` 一致
        if let Some(p) = args.first() {
            if !matches!(p, Val::None_) {
                let text = vm.format_value(p, true)?;
                if !text.is_empty() {
                    vm.write_output(&text);
                }
            }
        }
        // M150：提示语不带换行 ⇒ 上面那次写入**不会**触发 flush（见
        // `write_stream_stdout`），读之前必须自己刷一次，否则用户盯着的是
        // 一个没有任何提示的卡屏 —— 那正是交互程序「像死机」的第二半原因。
        // 没开流式时这一句是空操作（`stdout` 上本来就没东西），照刷不误。
        crate::flush_stdout();
        let mut line = String::new();
        // M151：**三种结局要分开**。原来是一句 `read_line(...).unwrap_or(0)` 然后
        // 「读到 0 就当结束」—— 于是「不是 UTF-8」（Windows 控制台默认 GBK）
        // 也被报成「输入结束」，用户完全看不出真实原因。
        match std::io::stdin().read_line(&mut line) {
            Ok(0) => Err(err_with_hint("输入结束", INPUT_END_MESSAGE,
                                       INPUT_END_HINT.to_string())),
            Ok(_) => {
                // 只去掉行尾换行（`\n` 或 `\r\n`）
                let mut 行 = line.trim_end_matches(['\n', '\r']);
                // M151：PowerShell 5.1 通过管道喂中文时会带一个 BOM。它不可见，
                // 却会参与字符串比较 —— `三加五` 读成 `\u{feff}三加五`，
                // 于是 `如果 行 == "三加五"` 静默不成立。去掉它（只去一个）。
                if let Some(余) = 行.strip_prefix('\u{feff}') {
                    行 = 余;
                }
                Ok(Val::Str(行.to_string().into()))
            }
            Err(e) if e.kind() == std::io::ErrorKind::InvalidData => Err(
                err_coded_hint("编码错误", "E2011",
                               INPUT_ENCODING_MESSAGE,
                               INPUT_ENCODING_HINT.to_string())),
            // 其它 IO 错误（终端被关掉等）按「输入结束」处理，与以前一致。
            Err(_) => Err(err_with_hint("输入结束", INPUT_END_MESSAGE,
                                        INPUT_END_HINT.to_string())),
        }
    }));
    m.insert("整数".to_string(), crate::builtin("整数", |args, _vm| {
        need_builtin_args("整数", args, 1, 1)?;
        // 归类与 Python 侧 `_b_int` 一致（M41）：文本转不动 → **值错误**；
        // 类型本身不对（列表/字典/集合）→ **类型错误**。
        match &args[0] {
            Val::Int(i) => Ok(Val::Int(*i)),
            Val::Float(f) => Ok(Val::Int(crate::jint::JInt::new(*f as i128))),
            Val::Bool(b) => Ok(Val::Int(crate::jint::JInt::new(if *b { 1 } else { 0 }))),
            Val::Str(s) => s.parse::<i128>().map(|n| Val::Int(crate::jint::JInt::new(n)))
                .map_err(|_| err("值错误", format!("「{s}」不能转成整数"))),
            // M156：**精确小数按截断取整**（向零）—— 与 `整数(8.5)` → 8、
            // 以及 Python 的 `int(Decimal("8.5"))` 同一口径。
            // 以前落进下面那条兜底，报「不能转成整数」；另外三个执行器都给 8。
            Val::Dec(d) => d.to_i128_trunc().map(|n| Val::Int(crate::jint::JInt::new(n))).ok_or_else(|| err(
                "值错误",
                format!("「{}」太大了，放不进整数", display(&args[0])),
            )),
            other => Err(err(
                "类型错误",
                format!("「{}」不能转成整数", display(other)),
            )),
        }
    }));
    m.insert("小数".to_string(), crate::builtin("小数", |args, _vm| {
        need_builtin_args("小数", args, 1, 1)?;
        match &args[0] {
            Val::Int(i) => Ok(Val::Float(i.get() as f64)),
            Val::Float(f) => Ok(Val::Float(*f)),
            Val::Bool(b) => Ok(Val::Float(if *b { 1.0 } else { 0.0 })),
            Val::Str(s) => s.parse::<f64>().map(Val::Float)
                .map_err(|_| err("值错误", format!("「{s}」不能转成小数"))),
            // M156：精确小数按 `float(Decimal)` 转（以前落进兜底报「不能转成小数」）
            Val::Dec(d) => Ok(Val::Float(d.to_f64())),
            other => Err(err(
                "类型错误",
                format!("「{}」不能转成小数", display(other)),
            )),
        }
    }));
    m.insert("文本".to_string(), crate::builtin("文本", |args, vm| {
        need_builtin_args("文本", args, 1, 1)?;
        if let Some(v) = 标量转文本(&args[0]) {
            return Ok(v);
        }
        // 其余走 format_value：`文本(对象)` 用「文本()」方法
        let mut out = String::new();
        for a in args {
            out.push_str(&vm.format_value(a, true)?);
        }
        Ok(Val::Str(out.into()))
    }));
    // 文本插值脱糖的目标（M40）：**内部保留名**，用户写不出（Python 侧词法器
    // 不认 `$`），所以不会被 `导入 文本` 遮蔽。与 jishi/parser.py 的
    // INTERP_TO_TEXT 同名，语义与 `文本` 一致。
    m.insert("$文本".to_string(), crate::builtin("$文本", |args, vm| {
        need_builtin_args("$文本", args, 1, 1)?;
        if let Some(v) = 标量转文本(&args[0]) {
            return Ok(v);
        }
        let mut out = String::new();
        for a in args {
            out.push_str(&vm.format_value(a, true)?);
        }
        Ok(Val::Str(out.into()))
    }));
    // M368：带载荷枚举类型定义（解析期脱糖 `枚举` → `$造枚举("名字", [["变体", ["字段"…]], …])`）
    m.insert("$造枚举".to_string(), crate::builtin("$造枚举", |args, _vm| {
        need_builtin_args("$造枚举", args, 2, 2)?;
        let name = match &args[0] {
            Val::Str(s) => s.to_string(),
            _ => return Err(err("类型错误", "$造枚举 的第一个参数要是文本")),
        };
        let items = match &args[1] {
            Val::List(l) => l.borrow().clone(),
            _ => return Err(err("类型错误", "$造枚举 的第二个参数要是列表")),
        };
        let mut raw: Vec<(String, Vec<String>)> = Vec::with_capacity(items.len());
        let mut seen_v: Vec<String> = Vec::new();
        for item in items.iter() {
            let pair = match item {
                Val::List(l) if l.borrow().len() == 2 => l.borrow().clone(),
                _ => return Err(err("类型错误", "$造枚举 的变体格式不对（内部生成，不该出错）")),
            };
            let vname = match &pair[0] {
                Val::Str(s) => s.to_string(),
                _ => return Err(err("类型错误", "$造枚举 的变体名不对（内部生成，不该出错）")),
            };
            if seen_v.contains(&vname) {
                return Err(err("类型错误", format!("「{name}」里变体「{vname}」写重了")));
            }
            seen_v.push(vname.clone());
            let fitems = match &pair[1] {
                Val::List(l) => l.borrow().clone(),
                _ => return Err(err("类型错误", "$造枚举 的字段表不对（内部生成，不该出错）")),
            };
            let mut fnames: Vec<String> = Vec::with_capacity(fitems.len());
            let mut seen_f: Vec<String> = Vec::new();
            for fi in fitems.iter() {
                let fname = match fi {
                    Val::Str(s) => s.to_string(),
                    _ => return Err(err("类型错误", "$造枚举 的字段名不对（内部生成，不该出错）")),
                };
                if seen_f.contains(&fname) {
                    return Err(err("类型错误", format!("变体「{vname}」里字段「{fname}」写了两次")));
                }
                seen_f.push(fname.clone());
                fnames.push(fname);
            }
            raw.push((vname, fnames));
        }
        Ok(Val::EnumClass(EnumClass::new(Rc::from(name.as_str()), raw)))
    }));
    m.insert("长度".to_string(), crate::builtin("长度", |args, vm| {
        need_builtin_args("长度", args, 1, 1)?;
        match &args[0] {
            Val::Str(s) => Ok(Val::Int(crate::jint::JInt::new(s.char_count() as i128))),
            Val::List(l) => Ok(Val::Int(crate::jint::JInt::new(l.borrow().len() as i128))),
            Val::Dict(d) => Ok(Val::Int(crate::jint::JInt::new(d.borrow().len() as i128))),
            Val::Set(s) => Ok(Val::Int(crate::jint::JInt::new(s.borrow().len() as i128))),
            // 字节（M113）：字节个数
            Val::Bytes(b) => Ok(Val::Int(crate::jint::JInt::new(b.len() as i128))),
            // 定义了「迭代」的自定义对象也能求长度（M24.1）：既然能遍历，
            // 数一数有几个元素是自然的事，不必再要求作者额外写一个方法。
            Val::Instance(i) => {
                if i.borrow().class.methods.contains_key("迭代") {
                    let mut n = 0i128;
                    let it = vm.make_iter(args[0].clone())?;
                    let mut cur = it;
                    while iter_next(&mut cur)?.is_some() { n += 1; }
                    Ok(Val::Int(crate::jint::JInt::new(n)))
                } else {
                    // M155：**带上那个值**（Python / Node 一直带，宿主漏了）。
                    Err(err("类型错误",
                            format!("「{}」没有长度", display(&args[0]))))
                }
            }
            _ => Err(err("类型错误",
                         format!("「{}」没有长度", display(&args[0])))),
        }
    }));
    m.insert("范围".to_string(), crate::builtin("范围", |args, _vm| {
        // M56：改用统一检查 —— 以前这里自己写了一句「范围需要 1 到 3 个参数」，
        // 没书名号、也少了「但传了 N 个」，与另两个宿主对不上。
        // ⚠️ 这个内建**不走**通用的 `need_builtin_args` 文案：Python 侧
        // `range` 那条单独写的是「最多接受 3 个参数」（R6.3 对齐）。
        if args.is_empty() || args.len() > 3 {
            return Err(err("类型错误", "「范围」最多接受 3 个参数"));
        }
        let (a, b, step) = match args.len() {
            1 => (0, as_int(&args[0])?, 1i128),
            2 => (as_int(&args[0])?, as_int(&args[1])?, 1i128),
            // 前面 need_builtin_args 已保证是 1~3 个，这里就是「3 个」
            _ => (as_int(&args[0])?, as_int(&args[1])?, as_int(&args[2])?),
        };
        // M359：先按步长算出元素个数一次预留（`范围(20000)` 是 24 字节 Val × 2 万；
        // 不预留会 0→4→8→…→32768 反复 realloc 拷贝几百 KB）。只影响分配，不改语义。
        let cap = if step > 0 {
            b.checked_sub(a)
                .and_then(|d| d.checked_add(step - 1))
                .and_then(|d| usize::try_from(d / step).ok())
                .unwrap_or(0)
        } else if step < 0 {
            a.checked_sub(b)
                .and_then(|d| d.checked_add(-step - 1))
                .and_then(|d| usize::try_from(d / (-step)).ok())
                .unwrap_or(0)
        } else {
            0
        };
        let mut out = Vec::with_capacity(cap);
        if step > 0 { let mut i = a; while i < b { out.push(Val::Int(crate::jint::JInt::new(i))); i += step; } }
        else if step < 0 { let mut i = a; while i > b { out.push(Val::Int(crate::jint::JInt::new(i))); i += step; } }
        Ok(list_new(out))
    }));
    // M41：`带下标` / `配对`（Python 的 enumerate / zip 同语义）。
    // 用 `seq_of` 而不是 `to_vec`——前者认得「定义了 `迭代` 的自定义对象」，
    // 与 Python 侧 `_as_iterable` 的口径一致。
    m.insert("带下标".to_string(), crate::builtin("带下标", |args, vm| {
        if args.is_empty() || args.len() > 2 {
            return Err(err("类型错误", "「带下标」需要 1 到 2 个参数，例如 带下标(列表)"));
        }
        let seq = match seq_of(&args[..1], vm)? {
            Some(s) => s,
            None => match &args[0] {
                Val::Str(s) => s.chars().map(|c| 单字符(c)).collect(),
                other => {
                    return Err(err(
                        "类型错误",
                        format!("「{}」不能当「带下标」的内容用", display(other)),
                    ));
                }
            },
        };
        let start = if args.len() == 2 { as_int(&args[1])? } else { 0 };
        let out: Vec<Val> = seq
            .into_iter()
            .enumerate()
            .map(|(i, v)| {
                let idx = Val::Int(crate::jint::JInt::new(start + i as i128));
                list_new(vec![idx, v])
            })
            .collect();
        Ok(list_new(out))
    }));
    m.insert("配对".to_string(), crate::builtin("配对", |args, vm| {
        if args.is_empty() {
            return Err(err("类型错误", "「配对」至少要给一个可迭代对象"));
        }
        let mut seqs: Vec<Vec<Val>> = Vec::with_capacity(args.len());
        for a in args {
            let one = std::slice::from_ref(a);
            match seq_of(one, vm)? {
                Some(s) => seqs.push(s),
                None => match a {
                    Val::Str(s) => {
                        seqs.push(s.chars().map(|c| 单字符(c)).collect());
                    }
                    other => {
                        return Err(err(
                            "类型错误",
                            format!("「{}」不能当「配对」的内容用", display(other)),
                        ));
                    }
                },
            }
        }
        let n = seqs.iter().map(|s| s.len()).min().unwrap_or(0);
        let out: Vec<Val> = (0..n)
            .map(|i| list_new(seqs.iter().map(|s| s[i].clone()).collect()))
            .collect();
        Ok(list_new(out))
    }));
    // M211：`二分查找` / `二分插入点`（列表必须**已升序**，见文档）。
    // ⚠️ 不做「排序检查」：查一遍就是 O(n)，二分的意思（O(log n)）当场没了。
    //    写进说明里，比悄悄多花一个数量级更诚实。
    m.insert("二分查找".to_string(), crate::builtin("二分查找", |args, vm| {
        let (l, 目标, 起, 终, 键) = 二分参数("二分查找", args)?;
        检查取键函数("二分查找", 键.as_ref(), vm)?;
        // M228（N5）：给了键函数就按「键(元素)」比，列表要按这个键升序
        if let Some(键) = 键 {
            // ⚠️ **目标不取键**：目标本身就是「键值」（`bisect(key=…)` 的口径）——
            // 按「分」查就传 20，不是传一条记录。键函数只作用于**列表元素**。
            let 目标键 = 目标;
            let i = 二分左界带键(&l, &目标键, 起, 终, &键, vm)?;
            if i >= 终 {
                return Ok(Val::Int(crate::jint::JInt::new(-1)));
            }
            let 元素 = { l.borrow()[i].clone() };
            let 键值 = vm.call_value(键, vec![元素])?;
            let 命中 = cmp_vals(&键值, &目标键) == std::cmp::Ordering::Equal;
            return Ok(Val::Int(crate::jint::JInt::new(if 命中 {
                i as i128
            } else {
                -1
            })));
        }
        let 项 = l.borrow();
        let i = 二分左界(&项[..], &目标, 起, 终)?;
        // 命中判定用 `cmp_vals`（不是 `==`）：`1` 与 `1.0` 在基石里是相等的
        Ok(Val::Int(crate::jint::JInt::new(if i < 终 && cmp_vals(&项[i], &目标) == std::cmp::Ordering::Equal {
            i as i128
        } else {
            -1
        })))
    }));
    m.insert("二分插入点".to_string(), crate::builtin("二分插入点", |args, vm| {
        let (l, 目标, 起, 终, 键) = 二分参数("二分插入点", args)?;
        检查取键函数("二分插入点", 键.as_ref(), vm)?;
        if let Some(键) = 键 {
            let 目标键 = 目标;      // 同上：目标是键值，不取键
            let i = 二分左界带键(&l, &目标键, 起, 终, &键, vm)?;
            return Ok(Val::Int(crate::jint::JInt::new(i as i128)));
        }
        let 项 = l.borrow();
        Ok(Val::Int(crate::jint::JInt::new(二分左界(&项[..], &目标, 起, 终)? as i128)))
    }));
    // 变参：至少 1 个（M55 补检查 —— 以前 0 个参数走各自的兜底，
    // 文案与另两个引擎对不上）
    m.insert("最大".to_string(), crate::builtin("最大", |args, vm| {
        need_at_least_args("最大", args, 1)?;
        b_max(args, vm)
    }));
    m.insert("最小".to_string(), crate::builtin("最小", |args, vm| {
        need_at_least_args("最小", args, 1)?;
        b_min(args, vm)
    }));
    m.insert("总和".to_string(), crate::builtin("总和", |args, vm| {
        need_builtin_args("总和", args, 1, 1)?;
        b_sum(args, vm)
    }));
    m.insert("类型".to_string(), crate::builtin("类型", |args, _vm| {
        need_builtin_args("类型", args, 1, 1)?;
        // M357：常见静态类型名直接内联/单次分配，不经中间 String
        match &args[0] {
            Val::Class(c) => Ok(Val::Str(format!("类 {}", c.name).as_str().into())),
            Val::Instance(inst) => {
                Ok(Val::Str(format!("{} 实例", inst.borrow().class.name).as_str().into()))
            }
            Val::Record(r) => Ok(Val::Str((&*r.class.name).into())),
            Val::Variant(v) => Ok(Val::Str(
                format!("{} 实例", v.enum_cls.name).as_str().into())),
            Val::EnumClass(ec) => Ok(Val::Str(
                format!("枚举 {}", ec.name).as_str().into())),
            Val::VariantCtor(_) => Ok(Val::Str("变体构造器".into())),
            v => Ok(Val::Str(类型名(v).into())),
        }
    }));
    // M224：`环境()` —— 这段代码跑在哪儿。用户实测要的（写游戏的想在命令行跑
    // `--测试` 分流，而 `导入 系统` 在沙箱里是被拒的 —— 那个拒绝是对的：
    // `系统.执行` 能跑命令。`环境()` 零副作用，所以做成**全局内建**，
    // 不进任何模块，沙箱也就没有理由拦它）。
    m.insert("环境".to_string(), crate::builtin("环境", |args, _vm| {
        need_builtin_args("环境", args, 0, 0)?;
        Ok(Val::Str(运行环境().into()))
    }));
    // 位运算内建（M36）：Python 侧**不做 `& | ^ << >>` 语法**（日常罕见，
    // 加运算符要动三执行器 + 两宿主 + 词法器），改成一小组内建。
    m.insert("位与".to_string(), crate::builtin("位与", |args, _vm| {
        need_builtin_args("位与", args, 2, 2)?;
        Ok(Val::Int(crate::jint::JInt::new(as_bit_int(&args[0], "位与")? & as_bit_int(&args[1], "位与")?)))
    }));
    m.insert("位或".to_string(), crate::builtin("位或", |args, _vm| {
        need_builtin_args("位或", args, 2, 2)?;
        Ok(Val::Int(crate::jint::JInt::new(as_bit_int(&args[0], "位或")? | as_bit_int(&args[1], "位或")?)))
    }));
    m.insert("位异或".to_string(), crate::builtin("位异或", |args, _vm| {
        need_builtin_args("位异或", args, 2, 2)?;
        Ok(Val::Int(crate::jint::JInt::new(as_bit_int(&args[0], "位异或")? ^ as_bit_int(&args[1], "位异或")?)))
    }));
    m.insert("位取反".to_string(), crate::builtin("位取反", |args, _vm| {
        need_builtin_args("位取反", args, 1, 1)?;
        // `!a`（补码取反）= `-a - 1`，与 Python 的 `~a` 一致
        Ok(Val::Int(crate::jint::JInt::new(!as_bit_int(&args[0], "位取反")?)))
    }));
    m.insert("左移".to_string(), crate::builtin("左移", |args, _vm| {
        need_builtin_args("左移", args, 2, 2)?;
        let a = as_bit_int(&args[0], "左移")?;
        let n = shift_count(&args[1], "左移")?;
        if n >= 128 {
            // 基石在 Rust 宿主上整数到 i128 就到边界（与其它整数运算一致）：
            // 移出去就报错，**不给一个静默回绕的数**
            return Err(err("类型错误",
                           "「左移」的结果超出整数范围（Rust 宿主整数到 i128 就到边界）"));
        }
        let v = a.checked_shl(n as u32).ok_or_else(|| {
            err("类型错误", "「左移」的结果超出整数范围（Rust 宿主整数到 i128 就到边界）")
        })?;
        // M318 顺带修：`checked_shl` 不查数值溢出，`左移(1, 127)` 以前会静默回绕成
        // 负数（违反「越界明确报错，不静默截断」）。算术右移回验挡住。
        if (v >> n) != a {
            return Err(err("类型错误",
                           "「左移」的结果超出整数范围（Rust 宿主整数到 i128 就到边界）"));
        }
        Ok(Val::Int(crate::jint::JInt::new(v)))
    }));
    m.insert("右移".to_string(), crate::builtin("右移", |args, _vm| {
        need_builtin_args("右移", args, 2, 2)?;
        let a = as_bit_int(&args[0], "右移")?;
        let n = shift_count(&args[1], "右移")?;
        // 位数 ≥ 128 时 Python 给 0（或负数给 -1）——这里照做，别报错：
        // 「右移」的结果一定在范围内，没有边界问题
        if n >= 128 {
            return Ok(Val::Int(crate::jint::JInt::new(if a < 0 { -1 } else { 0 })));
        }
        Ok(Val::Int(crate::jint::JInt::new(a >> n)))
    }));
    // 类型标注的参数校验（M24.3）：编译器把校验发射成函数自己的前导字节码，
    // 宿主实现这个内建就自动获得这项能力（M32 补齐，JS 侧是 M30 补的）。
    m.insert("检查实参".to_string(), crate::builtin("检查实参", |args, _vm| {
        need_builtin_args("检查实参", args, 3, 3)?;
        check_args(&args[0], &args[1], &args[2])
    }));
    // -- M297 / A6：数「二进制里有几个 1」--
    //
    // 以前 1024 位签名的汉明距要预生成 256 项位表再逐字节查表；现在
    // `异或位数(甲, 乙)` 一句话（见 D149）。
    m.insert("位数".to_string(), crate::builtin("位数", |args, _vm| {
        need_builtin_args("位数", args, 1, 1)?;
        let n = as_count_bits(&args[0], "位数")?;
        Ok(Val::Int(crate::jint::JInt::new(n.count_ones() as i128)))
    }));
    m.insert("异或位数".to_string(), crate::builtin("异或位数", |args, _vm| {
        need_builtin_args("异或位数", args, 2, 2)?;
        let a = as_count_bits(&args[0], "异或位数")?;
        let b = as_count_bits(&args[1], "异或位数")?;
        Ok(Val::Int(crate::jint::JInt::new((a ^ b).count_ones() as i128)))
    }));
    // -- M297 / B15：把值摊开看（`断言` 早就有，缺的是「看清结构」）--
    m.insert("转储".to_string(), crate::builtin("转储", |args, _vm| {
        need_builtin_args("转储", args, 1, 2)?;
        let 深度 = match args.get(1) {
            // M297 定默认 **3**：常见结构是「记录列表 → 记录字典 → 某个字段的列表」，
            // 默认 2 会让第三层全变成 `[…]`（调试时要的正是那一层）。
            None | Some(Val::None_) => 3i128,
            Some(Val::Int(i)) => i.get(),
            Some(other) => {
                return Err(err("类型错误", format!(
                    "「转储」的深度要整数，但收到「{}」", display(other))))
            }
        };
        if 深度 < 0 {
            return Err(err("值错误", format!("「转储」的深度不能是负数（收到 {深度}）")));
        }
        Ok(Val::Str(转储文本(&args[0], 深度 as usize, 0).into()))
    }));
    m.insert("反转".to_string(), crate::builtin("反转", |args, _vm| {
        need_builtin_args("反转", args, 1, 1)?;
        match &args[0] {
            Val::Str(s) => Ok(Val::Str(s.chars().rev().collect::<String>().into())),
            Val::List(l) => { let mut x = l.borrow().clone(); x.reverse(); Ok(list_new(x)) }
            _ => Err(err("类型错误", "「反转」需要列表或文本")),
        }
    }));
    // -- 字符与码点（M55）--
    //
    // 口径：**「一个字符」= 一个 Unicode 码点**。Rust 的 `String` 是 UTF-8，
    // 所以不能按字节也不能按 `.len()` —— 一律走 `chars()`（迭代即码点）。
    m.insert("序数".to_string(), crate::builtin("序数", |args, _vm| {
        need_builtin_args("序数", args, 1, 1)?;
        let s = match &args[0] {
            Val::Str(s) => s,
            other => return Err(err("类型错误", format!(
                "「序数」要一个字符，得到了「{}」", type_label(other)))),
        };
        let mut it = s.chars();
        let first = match it.next() {
            Some(c) => c,
            None => return Err(err("值错误", "「序数」要一个字符，但给的是空文本")),
        };
        if it.next().is_some() {
            return Err(err("值错误", format!(
                "「序数」要**正好一个**字符，但给的是 {} 个：「{s}」", s.chars().count())));
        }
        Ok(Val::Int(crate::jint::JInt::new(first as i128)))
    }));
    m.insert("字符".to_string(), crate::builtin("字符", |args, _vm| {
        need_builtin_args("字符", args, 1, 1)?;
        // 不收布尔（与位运算内建同一取舍）
        let n = match &args[0] {
            Val::Int(i) => *i,
            other => return Err(err("类型错误", format!(
                "「字符」要一个整数码点，得到了「{}」", type_label(other)))),
        };
        let cp = u32::try_from(n.get()).ok()
            .and_then(char::from_u32)
            .ok_or_else(|| err("值错误", format!(
                "码点 {n} 超出范围，合法范围是 0 到 1114111")))?;
        Ok(Val::Str(cp.to_string().into()))
    }));
    // -- 精确小数（M29）--
    m.insert("精确".to_string(), crate::builtin("精确", |args, _vm| {
        // M56：改用统一检查（以前少「，但传了 N 个」）
        need_builtin_args("精确", args, 1, 1)?;
        Ok(Val::Dec(Rc::new(to_dec(&args[0])?)))
    }));
    // -- 集合 / 文件 / 上下文（M29）--
    m.insert("集合".to_string(), crate::builtin("集合", |args, _vm| {
        if args.len() > 1 {
            return Err(err("类型错误", format!(
                "「集合」最多接受 1 个参数，但传了 {} 个", args.len())));
        }
        if args.is_empty() { return set_new(Vec::new()); }
        let items = as_iterable(&args[0], "集合的初始内容")?;
        set_new(items)
    }));
    m.insert("打开".to_string(), crate::builtin("打开", |args, _vm| {
        // M55：改用统一的检查 —— 文案与 Python / Node 侧逐字对齐
        need_builtin_args("打开", args, 1, 2)?;
        let path = match &args[0] {
            Val::Str(s) => s.clone(),
            other => return Err(err("类型错误", format!(
                "「打开」的第一个参数要是文件路径，得到了「{}」", type_label(other)))),
        };
        let mode = match args.get(1) {
            None => "读".to_string(),
            Some(Val::Str(s)) => s.to_string(),
            Some(other) => return Err(err("类型错误", format!(
                "「打开」的第二个参数（模式）要是文本，得到了「{}」", type_label(other)))),
        };
        Ok(Val::File(open_file(&path, &mode)?))
    }));
    m.insert("$造模块".to_string(), crate::builtin("$造模块", |args, vm| {
        // 内部用（M52）：把「用基石写的标准库」的导出字典包成模块对象。
        // 与 Python 侧 `_b_make_module` 同义 —— `统计.求和(...)` 的语法
        // 因此一个字都不用改，`打印(统计)` 也还是 `<模块 统计>`。
        // M335：同一执行里同一基石库模块只留一份实例（包内与脚本的 `数据库`
        // 共用句柄表）；只在「基石库模块名 + 无同名本地包」时缓存。
        // 名字以 `$` 开头，用户写不出来（词法器不认这个字符）。
        if args.len() != 2 {
            return Err(err("类型错误", "$造模块 需要 2 个参数"));
        }
        let name = match &args[0] { Val::Str(s) => s.to_string(), o => display(o) };
        let 可缓存 = crate::是基石库模块(&name) && !vm.有同名本地包(&name);
        if 可缓存 {
            if let Some(旧) = vm.基石库缓存取(&name) {
                return Ok(旧);
            }
        }
        match &args[1] {
            Val::Dict(d) => {
                // 本宿主的字典是**有序 Vec**（保插入顺序），模块表要 HashMap
                let mut table: HashMap<String, Val> = HashMap::new();
                for (k, v) in d.borrow().iter() {
                    let key = match k { Val::Str(s) => s.to_string(), o => display(o) };
                    table.insert(key, v.clone());
                }
                let modv = Val::Module(Rc::new(name.clone()), Rc::new(table));
                if 可缓存 {
                    vm.基石库缓存存(name, modv.clone());
                }
                Ok(modv)
            }
            o => Err(err("类型错误",
                format!("$造模块 的第二个参数要传字典，得到了「{}」", display(o)))),
        }
    }));
    m.insert("进入上下文".to_string(), crate::builtin("进入上下文", |args, vm| {
        // M56：改用统一检查（以前是「进入上下文 需要 1 个参数」—— 有空格、无书名号）
        need_builtin_args("进入上下文", args, 1, 1)?;
        let obj = args[0].clone();
        // 有「进入」就用它的返回值绑定名字（对应 Python 的 __enter__）；
        // 否则只要它能自己收拾（有「退出」或「关闭」）就绑定对象本身。
        if let Some(enter) = vm.lookup_method(&obj, "进入") {
            return vm.call_value(enter, Vec::new());
        }
        if vm.lookup_method(&obj, "退出").is_some()
            || vm.lookup_method(&obj, "关闭").is_some()
        {
            return Ok(obj);
        }
        Err(err("类型错误", format!(
            "「{}」不能当上下文管理器用；它既没有「进入」也没有「退出/关闭」方法",
            type_label(&obj))))
    }));
    m.insert("退出上下文".to_string(), crate::builtin("退出上下文", |args, vm| {
        // M56：改用统一检查（同「进入上下文」）
        need_builtin_args("退出上下文", args, 1, 1)?;
        let obj = args[0].clone();
        // 优先「退出」，其次「关闭」。返回值忽略——不像 Python 那样能吞异常
        // （吞了会让「出问题快速找到」变难，有意不做）。
        for name in ["退出", "关闭"] {
            if let Some(f) = vm.lookup_method(&obj, name) {
                vm.call_value(f, Vec::new())?;
                return Ok(Val::None_);
            }
        }
        Ok(Val::None_)
    }));
    // 异常类型
    // ⚠️ 这份清单要与 Python 侧 `errors.py` 的异常表、Node 的 `EXCEPTION_TYPES`
    // 同宽 —— M55 补 `断言错误` 时发现它一直缺着（`捕获 断言错误` 在 Rust 上
    // 报「找不到名字」）。lang-spec 的 `exceptions` 节是权威清单。
    for t in EXCEPTION_NAMES {
        m.insert(t.to_string(), Val::ExcType(t.to_string().into()));
    }
    // -- M55 补的两个内建（以前 Rust 侧根本没有，`--dump-builtins` 抓出来的）--
    m.insert("断言".to_string(), crate::builtin("断言", |args, _vm| {
        need_builtin_args("断言", args, 1, 2)?;
        if truthy(args[0].clone()) {
            return Ok(Val::None_);
        }
        // 消息走「值→文本」的唯一实现（对齐 Python 侧 `jishi_repr(…, top=True)`）
        let msg = if args.len() > 1 { display(&args[1]) }
                  else { "条件不成立".to_string() };
        Err(err("断言错误", msg))
    }));
    m.insert("是实例".to_string(), crate::builtin("是实例", |args, _vm| {
        need_builtin_args("是实例", args, 2, 2)?;
        // M220：第二个参数也可以给**类型名文本**（`是实例(x, "字典")`）。
        //
        // 为什么加：`营造框架`（W8）里大家写的就是 `是实例(x, 字典)` —— 但那是个
        // **名字**，而基石没有叫「字典」的变量 ⇒ E0301 找不到名字，报得离现场很远。
        // 允许文本之后，`是实例(x, "字典")` 就等于 `类型(x) == "字典"`（后者一直有效）。
        //
        // ⚠️ 文本**只认内建类型名**（`内建类型名` 那张表）：错别字要给错，
        //    不能静默给假 —— 「不报错的错答案」是本项目最恨的那类。
        if let Val::Str(名) = &args[1] {
            if !内建类型名().contains(&名.as_str()) {
                return Err(err_with_hint(
                    "值错误",
                    format!("「{}」不是内建类型名", 名),
                    "判断内建类型写 `是实例(值, \"字典\")`（名字加引号），\
                     或 `类型(值) == \"字典\"`；判断**类**直接写类名：`是实例(对象, 甲)`"
                        .to_string(),
                ));
            }
            return Ok(Val::Bool(type_label(&args[0]) == 名.as_str()));
        }
        // M320：记录类型也能当 `是实例` 的第二参（对齐 Python 侧 `JishiRecordClass`）
        if let Val::RecordClass(rc) = &args[1] {
            return Ok(Val::Bool(matches!(&args[0], Val::Record(r)
                if Rc::ptr_eq(&r.class, rc))));
        }
        // M368：枚举类型 / 变体构造器
        if let Val::EnumClass(ec) = &args[1] {
            return Ok(Val::Bool(matches!(&args[0], Val::Variant(v)
                if Rc::ptr_eq(&v.enum_cls, ec))));
        }
        if let Val::VariantCtor(ctor) = &args[1] {
            return Ok(Val::Bool(matches!(&args[0], Val::Variant(v)
                if Rc::ptr_eq(&v.enum_cls, &ctor.enum_cls) && v.idx == ctor.idx)));
        }
        let cls = match &args[1] {
            Val::Class(c) => c,
            other => return Err(err("类型错误", format!(
                "「是实例」的第二个参数要是一个类或类型名（文本），但给的是「{}」",
                type_label(other)))),
        };
        Ok(Val::Bool(match &args[0] {
            // 沿**祖先链的序号**找（`base_ids` 在建类时算好）——与 Python 侧
            // `_instance_of` 同语义（那边是沿 `base` 指针走）
            Val::Instance(inst) => {
                let c = inst.borrow().class.clone();
                c.id == cls.id || c.base_ids.contains(&cls.id)
            }
            _ => false,
        }))
    }));
    // `超()`（M56 补）：编译器把 `超().方法(x)` 脱糖成 `超(自身, "定义类名")`，
    // 于是它是个**运行期内建** —— 两个宿主以前都没注册它，`超()` 在宿主上
    // 一直报「找不到名字「超」」。
    m.insert("超".to_string(), crate::builtin("超", |args, _vm| {
        need_builtin_args("超", args, 2, 2)?;
        let inst = match &args[0] {
            Val::Instance(i) => i.clone(),
            other => return Err(err("类型错误", format!(
                "「超()」只能用在自己的方法里（第一参数该是实例，现在拿到的是「{}」）",
                type_label(other)))),
        };
        let want = display(&args[1]);
        // 在继承链上按名字找「定义类」（上限 64 防环，与 Python 侧一致）
        let (defining, base) = {
            let borrowed = inst.borrow();
            let mut cur: Option<&Class> = Some(&borrowed.class);
            let mut found: Option<(&Class, Option<Rc<Class>>)> = None;
            for _ in 0..64 {
                let Some(c) = cur else { break };
                if c.name == want { found = Some((c, c.base.clone())); break; }
                cur = c.base.as_deref();
            }
            match found {
                Some((c, b)) => (c.name.clone(), b),
                None => return Err(err("类型错误", format!(
                    "「超()」找不到定义类「{want}」——它不在「{}」的继承链上",
                    borrowed.class.name))),
            }
        };
        let base = base.ok_or_else(|| err("类型错误", format!(
            "类「{defining}」没有基类，用不了「超()」——它用来调基类的方法")))?;
        Ok(Val::Super(Rc::new(SuperVal { instance: inst, base, defining })))
    }));
    // ---- M210 / F1：`内建.名字(...)` 逃生口 ---------------------------------
    //
    // 场景（磐石 IDE / 基石数据库 都撞过）：包的门面导出了一个和**内建同名**的
    // 东西 —— `基石数据库` 导出 `打开`（开数据库），于是 `打开("a.txt")` 拿到的是
    // 它的那个；想开文件就没词了，只能 import 一个别名绕。
    //
    // 这里把内建表整份再包成一个模块对象 `内建`：`内建.打开("a.txt")` 直指内建。
    // 为什么包遮不住它：`内建` 只在**这里**装一次，包能遮蔽的是普通名字。
    {
        let mut 表: HashMap<String, Val> = HashMap::with_capacity(m.len());
        for (k, v) in m.iter() {
            // `$造模块` 这类内部名字不给用户看（`$` 开头，词法器也写不出来）
            if !k.starts_with('$') {
                表.insert(k.clone(), v.clone());
            }
        }
        m.insert(
            "内建".to_string(),
            Val::Module(Rc::new("内建".to_string()), Rc::new(表)),
        );
    }
    m
}

/// 整数溢出的统一出口（M32）。
///
/// `i128` 的边界约 1.7e38。超出时**明确报错**，而不是让 release 构建回绕成
/// 一个看似合法的数——那是最危险的静默算错。Python / JS 宿主是任意精度的，
/// 所以这条边界只属于本宿主。
pub(crate) fn big_ok(r: Option<i128>) -> Result<i128, JishiError> {
    r.ok_or_else(|| err("值错误",
        "整数运算结果太大，超出了 Rust 宿主能表示的范围（约 1.7e38）"))
}

/// 类型标注里认识的类型名 → 判定（对齐 Python 侧 `_TYPE_PREDICATES`）。
///
/// 返回 `None` 表示**不认识这个名字**——调用方应当跳过：作者自定义的标注
/// （`商品`、`订单`）只作文档，不该因为名字不在表里就误报。
fn matches_annotation(tname: &str, v: &Val) -> Option<bool> {
    Some(match tname {
        "整数" => matches!(v, Val::Int(_)),
        // 精确小数也是数字（Python 侧 `float` / `Decimal` 走同一条）
        "小数" => matches!(v, Val::Float(_) | Val::Dec(_)),
        "文本" => matches!(v, Val::Str(_)),
        "列表" => matches!(v, Val::List(_)),
        "字典" => matches!(v, Val::Dict(_)),
        "集合" => matches!(v, Val::Set(_)),
        "布尔" => matches!(v, Val::Bool(_)),
        "空" => matches!(v, Val::None_),
        "函数" => matches!(v, Val::Func(_) | Val::WalkFn(_) | Val::Class(_)
                                | Val::Builtin(..)
                                | Val::ExcType(_) | Val::BoundMethod(_)
                                | Val::UserMethod { .. }),
        "任意" | "值" => true,
        _ => return None,               // 不认识的标注：只作文档
    })
}

/// 按类型标注校验实参。
///
/// `desc` 是扁平描述 `[参数名, 类型名, 参数名, 类型名, …]`，`values` 是实参
/// 列表（与 desc 里的参数一一对应）。报错文案与 Python / JS 侧逐字对齐。
fn check_args(desc: &Val, values: &Val, func_name: &Val) -> Result<Val, JishiError> {
    let (Val::List(d), Val::List(vs)) = (desc, values) else {
        return Ok(Val::None_);          // 形状不对就别拦（例如旧产物）
    };
    let d = d.borrow();
    let vs = vs.borrow();
    let fname = display(func_name);
    let mut i = 0;
    while i + 1 < d.len() {
        let idx = i / 2;
        if idx < vs.len() {
            let pname = display(&d[i]);
            let tname = display(&d[i + 1]);
            if let Some(ok) = matches_annotation(&tname, &vs[idx]) {
                if !ok {
                    return Err(err("类型错误", format!(
                        "函数「{fname}」的参数「{pname}」要求是「{tname}」，\
                         但传进来的是「{}」", type_label(&vs[idx]))));
                }
            }
        }
        i += 2;
    }
    Ok(Val::None_)
}

pub(crate) fn as_int(v: &Val) -> Result<i128, JishiError> {
    match v { Val::Int(i) => Ok(i.get()), _ => Err(err("类型错误", "需要整数")) }
}

/// 排序/最值时用的比较（没法比的键给「相等」，让调用方自己判可比性）。
pub(crate) fn cmp_vals(a: &Val, b: &Val) -> std::cmp::Ordering {
    a.partial_cmp(b).unwrap_or(std::cmp::Ordering::Equal)
}

/// 单参数时，把这个参数当成「一整个序列」取出来；不是序列则 None。
///
/// 与 Python 侧 `_single_iterable_arg` 一致：文本刻意当**标量**处理
/// （`最大("abc")` 是那一个文本，不是三个字符）。
fn seq_of(args: &[Val], vm: &mut dyn BuiltinHost) -> Result<Option<Vec<Val>>, JishiError> {
    if args.len() != 1 { return Ok(None); }
    match &args[0] {
        Val::List(l) => Ok(Some(l.borrow().clone())),
        Val::Set(s) => Ok(Some(s.borrow().to_items())),
        Val::Dict(d) => Ok(Some(d.borrow().iter().map(|(k, _)| k.clone()).collect())),
        Val::Instance(i) => {
            if i.borrow().class.methods.contains_key("迭代") {
                let mut cur = vm.make_iter(args[0].clone())?;
                let mut out = Vec::new();
                while let Some(x) = iter_next(&mut cur)? { out.push(x); }
                Ok(Some(out))
            } else {
                Ok(None)
            }
        }
        _ => Ok(None),
    }
}

/// `总和` / `最大` / `最小` **不许**吃字节（M113 / D79 §三）。
///
/// ⚠️ 为什么非要显式拦：字节**是可迭代的**（`as_iterable` 会把它摊成整数），
/// 不拦的话 `总和(字节)` 会**静默**给出「所有字节值之和」——那不是用户在问的
/// 东西，而且一点报错都没有。宁可明确说不。
fn 拒绝字节当数字(v: &Val, 名字: &str) -> Result<(), JishiError> {
    if matches!(v, Val::Bytes(_)) {
        return Err(err_with_hint(
            "类型错误",
            format!("「{名字}」不能用在字节上（字节不是数字）"),
            "要字节个数用 长度(字节)；要看内容用 编码.十六进制编码(字节)".to_string(),
        ));
    }
    Ok(())
}

/// `最大` / `最小` 单独收到**一个字节参数**时也要拦（M113 / D79 §三）。
///
/// 与 `拒绝字节当数字` 分开，是因为道理不同：`最大(字节)` 不会把它当序列
/// （字节不在 `seq_of` 的白名单里），于是退化成「**返回它自己**」—— 输入什么
/// 就吐什么，最难发现的那种错。
/// ⚠️ 只拦「单个字节参数」这一种：`最大(字节甲, 字节乙)` 或
/// `最大([字节甲, 字节乙])` 是**按字典序比大小**（`<` 本来就允许），放行。
fn 拒绝单字节当序列(v: &Val, 名字: &str) -> Result<(), JishiError> {
    if matches!(v, Val::Bytes(_)) {
        return Err(err_with_hint(
            "类型错误",
            format!("「{名字}」不能直接用在字节上"),
            "要在一串字节里比大小，把字节放进一个列表再求；要看内容用 编码.十六进制编码(字节)"
                .to_string(),
        ));
    }
    Ok(())
}

fn b_max(args: &[Val], vm: &mut dyn BuiltinHost) -> Result<Val, JishiError> {
    if args.len() == 1 { 拒绝单字节当序列(&args[0], "最大")?; }
    if let Some(seq) = seq_of(args, vm)? {
        // 照 Python 的 `_b_max`：**类型与文案都对齐**（Python 侧是
        // `RunTypeError` + 「「[]」不能求最大值，需要一个非空列表或若干数字」）。
        // ⚠️ 那条文案原来在 Python 侧是 `f"「{args}」"`（元组的 repr，单元素会
        // 多一个逗号：`「([],)」`）—— R6.3 两侧一起改成了 `_display(实参)`。
        return seq.into_iter().max_by(cmp_vals).ok_or_else(|| {
            err("类型错误", format!(
                "「{}」不能求最大值，需要一个非空列表或若干数字",
                display(&args[0])))
        });
    }
    args.iter().cloned().max_by(cmp_vals)
        .ok_or_else(|| err("类型错误", "「最大」至少要有一个参数"))
}

fn b_min(args: &[Val], vm: &mut dyn BuiltinHost) -> Result<Val, JishiError> {
    if args.len() == 1 { 拒绝单字节当序列(&args[0], "最小")?; }
    if let Some(seq) = seq_of(args, vm)? {
        return seq.into_iter().min_by(cmp_vals)
            .ok_or_else(|| err("值错误", "空序列求不了最小值"));
    }
    args.iter().cloned().min_by(cmp_vals)
        .ok_or_else(|| err("类型错误", "「最小」至少要有一个参数"))
}

/// 求和：全是整数就给整数，沾了小数就给小数，沾了精确小数就走十进制。
///
/// 精确小数那条要单独起算：`0 + Decimal` 在 Python 侧会 TypeError，
/// 而 `总和([精确("0.1"), …])` 不该因此失败（对齐 Python 侧 `_b_sum`）。
fn b_sum(args: &[Val], _vm: &mut dyn BuiltinHost) -> Result<Val, JishiError> {
    let v = args.first().ok_or_else(|| err("类型错误", "「总和」需要一个列表"))?;
    拒绝字节当数字(v, "总和")?;
    let items = as_iterable(v, "总和的参数")?;
    let has_dec = items.iter().any(|x| matches!(x, Val::Dec(_)));
    if has_dec {
        let mut acc = Dec::zero();
        for it in &items {
            acc = acc.add(&to_dec(it)?);
        }
        return Ok(Val::Dec(Rc::new(acc)));
    }
    let mut acc_int: i128 = 0;      // 大整数（M32）：整数求和不再回绕
    let mut acc_f: f64 = 0.0;
    let mut is_float = false;
    for it in &items {
        match it {
            Val::Int(i) => {
                if is_float { acc_f += i.get() as f64; }
                else { acc_int = big_ok(acc_int.checked_add(i.get()))?; }
            }
            Val::Float(f) => { if !is_float { acc_f = acc_int as f64; is_float = true; } acc_f += *f; }
            other => return Err(err("类型错误", format!(
                "「{}」不能求和，需要一个全是数字的列表", display(other)))),
        }
    }
    Ok(if is_float { Val::Float(acc_f) } else { Val::Int(crate::jint::JInt::new(acc_int)) })
}

/// 标准库模块（M33）：具体实现在 `stdlib.rs`，这里只是一个转发。
///
/// 拆出去的理由：14 个模块、一百三十多个函数，全塞进 lib.rs 会把它撑到
/// 四千多行。零依赖约束下 `正则` / `加密` / `压缩` / `网络` 各自还有几百行，
/// 干脆按模块分文件（crypto.rs / regex.rs / zip.rs / http.rs / csv.rs）。
pub(crate) fn stdlib_module(name: &str) -> Result<Val, JishiError> {
    stdlib::module(name)
}

// ---------------------------------------------------------------------------
// 导入守卫（M9.1 沙箱；R7.4 把它搬到宿主）
// ---------------------------------------------------------------------------

/// 沙箱的导入守卫：`导入 X` 在**真正加载前**先问它一次
/// （与 Python 的 `do_import` 同序 —— 守卫拒绝时连模块都不去加载）。
///
/// 参数 `(模块名, 是否从 python, 是否从本地包, 行, 列, 文件名)`；
/// 拒绝时自己返回 `Err(JishiError)`（消息就是给用户看的那句）。
/// ⚠️ 用 `Box<dyn Fn>` 而不是函数指针：守卫要**带上沙箱选项**
/// （白名单 / allow_write / allow_network / allow_python_import）。
pub type ImportGuardFn =
    Box<dyn Fn(&str, bool, bool, i64, i64, &str) -> Result<(), JishiError>>;

thread_local! {
    /// 当前线程的导入守卫（`None` = 不设防，也就是正常跑程序时的状态）。
    /// 放 thread_local 的理由与 `测试` 模块的状态一样：同一个进程里可能先后跑
    /// 多个沙箱 / 对拍好几个执行器，全局静态会串。
    static IMPORT_GUARD: RefCell<Option<ImportGuardFn>> = RefCell::new(None);
}

/// 设置 / 卸下导入守卫（`None` = 放行一切）。
pub fn set_import_guard(g: Option<ImportGuardFn>) {
    IMPORT_GUARD.with(|c| *c.borrow_mut() = g);
}

/// 问一次守卫；没设守卫就放行。
pub(crate) fn check_import_guard(name: &str, from_python: bool, from_local: bool,
                      line: i64, col: i64, filename: &str) -> Result<(), JishiError> {
    IMPORT_GUARD.with(|c| {
        let b = c.borrow();
        match b.as_ref() {
            Some(f) => f(name, from_python, from_local, line, col, filename),
            None => Ok(()),
        }
    })
}

/// `--dump-stdlib`：这个宿主**实际带的标准库模块与函数**，打成 JSON（M51）。
///
/// 用途只有一个：给 `tests/test_m51_consistency.py` 当事实源。「Python 侧有、
/// 宿主没有」这种漂移以前是**静默**的 —— M50 第一批的宿主缺失就是手工测出来的。
// ---------------------------------------------------------------------------
// 给**自解压存根**用的公开小接口（M171）
//
// 存根是独立 bin（`src/bin/packstub.rs`），编出来要能**脱离基石运行** ——
// 用户还没装基石时它得能跑。它不该把整个引擎拖进来，只要这三件事：
// 解 zip、判条目名安不安全、算 sha256。都在 lib 里，各自包一层 pub 就够。
// ---------------------------------------------------------------------------

/// 解一个 zip，返回 `(条目名, 内容)`（顺序 = 中央目录顺序）。
pub fn zip_read_all(data: &[u8]) -> Result<Vec<(String, Vec<u8>)>, String> {
    zip::read_all(data).map_err(|e| e.message)
}

/// 条目名能不能安全地当相对路径用（`..` / 绝对路径 / 盘符都要拦）。
pub fn zip_entry_name_ok(name: &str) -> Result<(), String> {
    zip::check_entry_name(name)
}

/// 字节的 sha256 十六进制串（存根按清单核对文件内容）。
pub fn sha256_hex(data: &[u8]) -> String {
    crypto::sha256(data)
}

pub fn dump_stdlib() -> String {
    stdlib::dump()
}

/// 目标不支持命名参数时**明确报错**（M51）。
///
/// 以前宿主对 kwargs 的态度是「收下、忘掉」：调用看着成功了，参数却没生效。
/// 那比报错难查一百倍 —— 宁可报错，也不要静默。
pub(crate) fn reject_kwargs(target: &str, knames: &[String]) -> Result<(), JishiError> {
    if knames.is_empty() {
        return Ok(());
    }
    Err(err("类型错误", format!(
        "{target}暂不支持命名参数（{}）—— 请改用位置参数", knames.join("、"))))
}

/// 命名参数 → 位置参数（M51）。
///
/// 以前 `Val::Builtin` 是 `bfn(&args, self)` —— **命名参数被静默丢掉**：
/// `加密.摘要("abc", 算法="md5")` 会悄悄用默认的 sha256，与 Python 侧结果不同
/// 还不报错。现在按「模块.函数」查 `stdlib_sigs`（由 `tools/gen_stdlib_sigs.py`
/// 从 Python 侧标准库源码生成，**零手抄、零漂移**）映射回位置参数；
/// 映射不了一律**明确报错**。
///
/// 异常类型统一用「类型错误」—— Python 侧也是 TypeError（`jishi/runtime.py`
/// 直接 `fn(*args, **kwargs)`），三执行器对拍才比得上。
///
/// 查不到 / 映射不了的四种情形与 Node 侧 `R.mapKwargs` 逐条对齐：
/// 名字对不上、被给两次、缺必填、**跳过了前面的可选参数**（宿主按位置调用，
/// 中间留空就得补 `空` 顶上，而 `空` 未必等价于「不给」，所以宁可报错也不猜）。
pub(crate) fn map_kwargs(qualified: &str, args: &[Val], knames: &[String], kwvals: &[Val])
    -> Result<Vec<Val>, JishiError> {
    if knames.is_empty() {
        return Ok(args.to_vec());
    }
    let (required, params, vararg) = match stdlib_sigs::sigof(qualified) {
        Some(s) => s,
        None => return Err(err("类型错误", format!(
            "「{qualified}」暂不支持命名参数（{}）—— 请改用位置参数",
            knames.join("、")))),
    };
    // ⚠️ **变参函数没有上限**（R6.4 补）：`压缩.打包(zip路径, *文件或目录)` 的
    // 参数名表里只有 `zip路径`，但合法调用可以给很多个 —— 不认这一条就会把
    // 正常的调用拦下来（比不检查更糟）。
    if vararg.is_none() && args.len() > params.len() {
        return Err(err("类型错误", format!(
            "函数「{qualified}」最多接受 {} 个参数，但传了 {} 个",
            params.len(), args.len())));
    }
    let mut slots: Vec<Option<Val>> = vec![None; params.len()];
    for (i, v) in args.iter().enumerate() {
        if i >= slots.len() {
            break;                       // 变参多出来的部分：下面拼到尾部
        }
        slots[i] = Some(v.clone());
    }
    for (k, v) in knames.iter().zip(kwvals.iter()) {
        let i = match params.iter().position(|p| p == k) {
            Some(i) => i,
            None => return Err(err("类型错误", format!(
                "函数「{qualified}」没有名为「{k}」的参数（可用：{}）",
                if params.is_empty() { "无".to_string() } else { params.join("、") }))),
        };
        if slots[i].is_some() {
            return Err(err("类型错误",
                format!("函数「{qualified}」的参数「{k}」被给了两次")));
        }
        slots[i] = Some(v.clone());
    }
    for i in 0..required {
        if slots[i].is_none() {
            return Err(err("类型错误", format!(
                "函数「{qualified}」缺少必填参数「{}」", params[i])));
        }
    }
    // 尾部的空缺截掉 —— 让宿主实现自己的默认值生效
    let mut n = params.len();
    while n > 0 && slots[n - 1].is_none() { n -= 1; }
    for i in 0..n {
        if slots[i].is_none() {
            return Err(err("类型错误", format!(
                "函数「{qualified}」的命名参数跳过了「{}」（它没有给值），\
                 而宿主是按位置调用的、中间不能留空 —— 请把「{}」也补上，\
                 或全部改用位置参数", params[i], params[i])));
        }
    }
    // 变参多出来的位置参数（`压缩.打包("a.zip", "f1", "f2")`）拼在**尾部** ——
    // 命名参数映射只覆盖前 `params.len()` 个位置槽。
    let mut out: Vec<Val> = slots[..n].iter().map(|v| v.clone().unwrap()).collect();
    if vararg.is_some() && args.len() > params.len() {
        out.extend(args[params.len()..].iter().cloned());
    }
    Ok(out)
}

/// 设置脚本收到的命令行参数（`jishi-rs 字节码.json 参数1 参数2`）。
///
/// 与 Python 侧 `系统._设参数`、Node 侧 `process.argv.slice(3)` 同一语义：
/// 不含字节码文件名本身。存成全局是因为 `Val::Builtin` 只能放**无捕获的
/// 函数指针**，闭包捕获不了参数。
pub fn set_args(args: Vec<String>) {
    stdlib::set_args(args);
}

/// M337：告诉 `窗口` 页面相对路径的基准目录（单文件应用 / 被引擎跑的单文件 exe）。
pub fn 设脚本目录(目录: &str) {
    stdlib::window::设脚本目录(目录);
}

/// M337：`窗口` 找到的 wasm 引擎素材目录（`--窗口素材` 自检用）。
pub fn 窗口素材目录() -> Option<String> {
    stdlib::window::素材目录()
}

// ---------------------------------------------------------------------------
// 属性 / 下标 / 调用
// ---------------------------------------------------------------------------

/// 方法名 → 它属于哪个类型（M121）。空串 = 不是任何类型的方法。
///
/// `langdata::METHODS` 是**生成物**（`tools/gen_langdata_rs.py`），来源是
/// Python 侧 `runtime.py` 那六张方法表 —— 所以三边看到的是同一份数据。
fn 找方法归属(名: &str) -> &'static str {
    for (类型, 方法们) in crate::langdata::METHODS {
        if 方法们.iter().any(|m| *m == 名) {
            return 类型;
        }
    }
    ""
}

/// M344（O-14）：`名` 是不是**别的模块**的函数？是就返回模块名（排序取第一个）。
///
/// 与 Python 侧 runtime.py 读 `stdlib_sigs.json` 同一口径 —— 两边都从同一张表来。
fn 跨模块归属(模块名: &str, 名: &str) -> Option<&'static str> {
    let mut 候选: Vec<&'static str> = crate::langdata::STDLIB
        .iter()
        .filter(|(m, 函数们)| *m != 模块名 && 函数们.iter().any(|(n, _, _)| *n == 名))
        .map(|(m, _)| *m)
        .collect();
    候选.sort_unstable();
    候选.first().copied()
}

/// `模块.名字` 找不到时，给一句**能照做**的话（M121 / M344）。三边**逐字一致**。
fn 模块没有这个的提示(模块名: &str, 函数们: &HashMap<String, Val>, 名: &str) -> String {
    let 归属 = 找方法归属(名);
    if !归属.is_empty() {
        return format!(
            "「{名}」是{归属}的方法，不是模块函数 —— 要写在值后面：`你的{归属}.{名}(...)`"
        );
    }
    // ⚠️ 必须**排序**：`HashMap` 的遍历序每个进程都不同，不排就三边对不上。
    //    UTF-8 的字节序与 Unicode 码点序一致，所以 Rust 的 `sort` 与 Python 的
    //    `sorted` / JS 的 `sort` 在这里给的是同一个顺序。
    let mut 全部: Vec<&str> = 函数们
        .keys()
        .map(|s| s.as_str())
        .filter(|s| !s.starts_with('_'))
        .collect();
    全部.sort_unstable();
    if 全部.is_empty() {
        return String::new();
    }
    let 相近: Vec<String> = 全部
        .iter()
        .filter(|x| **x != 名 && ((*x).contains(名) || 名.contains(**x)))
        .take(5)
        .map(|s| (*s).to_string())
        .collect();
    if let Some(他模块) = 跨模块归属(模块名, 名) {
        let mut 句 = format!("「{名}」是模块「{他模块}」的函数：`{他模块}.{名}(...)`");
        if !相近.is_empty() {
            句.push_str(&format!("；模块「{模块名}」里有相近的：{}", 相近.join("、")));
        }
        return 句;
    }
    let 头 = 全部.iter().take(20).cloned().collect::<Vec<_>>().join("、");
    let 基 = if 全部.len() > 20 {
        format!("模块「{模块名}」里有：{头} 等 {} 个", 全部.len())
    } else {
        format!("模块「{模块名}」里有：{头}")
    };
    if 相近.is_empty() {
        基
    } else {
        format!("{基}；相近的有：{}", 相近.join("、"))
    }
}

/// 实例属性查找的**后半段**：字段表没命中之后（类变量 → 类方法）。
///
/// 🔴 M215 抽出来的理由：字节码 VM 的 `GET_ATTR` 在**指令里**先试一次字段表
/// （最常见的 `自己.值` 命中就不进 `get_attr` 那个几百行的分发函数），
/// 没命中才调这里。两边共用同一份后续逻辑 —— 不许各写一份（`test_m51` 盯着）。
///
/// `inst_rc` 已经确认是**实例**，所以这里不再 match 类型。
pub(crate) fn instance_attr_after_fields(inst_rc: &JInst, attr: &str) -> Result<Val, JishiError> {
    let inst = inst_rc.borrow();
    // 类变量（M23.3）：实例上没有就看类的（构造时已把基类的并进来）。
    //
    // 🔴 M215：**空表直接跳过**。绝大多数类没有类变量，而 `get` 里那趟 hash
    // 在方法调用上是白花的（`is_empty` 是一次 len 读）。
    {
        let vars = inst.class.class_vars.borrow();
        if !vars.is_empty() {
            if let Some(v) = vars.get(attr) {
                return Ok(v.clone());
            }
        }
    }
    if let Some(f) = inst.class.methods.get(attr) {
        if let Val::Func(fu) = f {
            // 绑定时把实例一起带上——调用时它会被放进第一个形参（自身）
            return Ok(Val::UserMethod {
                func: fu.clone(), instance: inst_rc.clone() });
        }
        // 树遍历的方法值（R6 主体 ④）：同样「绑上实例」，只是用树遍历
        // 自己的函数值 —— 共享函数体、只换 `self_val`。
        if let Val::WalkFn(wf) = f {
            return Ok(Val::WalkFn(Rc::new(
                wf.bind_self(Val::Instance(inst_rc.clone())))));
        }
    }
    let cls = inst.class.name.clone();
    Err(err("类型错误", format!("「{cls}」没有属性「{attr}」")))
}

pub(crate) fn get_attr(obj: Val, attr: &str, line: i64, col: i64)
    -> Result<Val, JishiError> {
    match obj {
        // 模块属性不存在：Python 侧是 `SemanticFuncError`（E0302「找不到这个
        // 函数」），消息带**模块名**，还跟一句「怎么改」的提示（M56-5 收口）。
        Val::Module(n, attrs) => attrs.get(attr).cloned().ok_or_else(|| err_with_hint(
            T_FUNC,
            format!("模块「{n}」里没有「{attr}」"),
            // M121：以前这里写「打印(dir(模块名)) 在后续版本可用」—— `dir` 根本没实现，
            // 等于**空头承诺**。现在分两种：是对象方法就点出来；真没有就列出有什么。
            模块没有这个的提示(&n, &attrs, attr))),
        Val::Instance(inst_rc) => {
            if let Some(v) = inst_rc.borrow().fields.get(attr) { return Ok(v.clone()); }
            instance_attr_after_fields(&inst_rc, attr)
        }
        Val::Class(c) => {
            if let Some(v) = c.class_vars.borrow().get(attr) { return Ok(v.clone()); }
            c.methods.get(attr).cloned().ok_or_else(|| err("类型错误", format!("类没有方法「{attr}」")))
        }
        // 记录值（M320）：字段只读；`改` 是内置方法（返回新记录）
        Val::Record(r) => {
            if let Some(i) = r.class.index_of(attr) {
                return Ok(r.values[i].clone());
            }
            if attr == "改" {
                return Ok(Val::BoundMethod(Rc::new(BoundMethod::Builtin {
                    name: "改".to_string(),
                    receiver: Box::new(Val::Record(Rc::clone(&r))),
                    line, col,
                })));
            }
            Err(err_with_hint(
                "类型错误",
                format!("记录「{}」没有字段「{}」", r.class.name, attr),
                format!("记录「{}」的字段：{}", r.class.name, record_fields_text(&r.class))))
        }
        Val::RecordClass(c) => Err(err_with_hint(
            "类型错误",
            format!("记录类型「{}」没有属性「{}」", c.name, attr),
            format!("造一个记录：{}(…)，字段在记录值上读（甲.字段名）", c.name))),
        Val::EnumClass(ec) => {
            if let Some(idx) = ec.index.get(attr).copied() {
                return Ok(Val::VariantCtor(Rc::new(VariantCtor {
                    enum_cls: Rc::clone(&ec), idx,
                })));
            }
            let names: Vec<&str> = ec.variants.iter().map(|v| v.name.as_ref()).collect();
            Err(err_with_hint(
                "类型错误",
                format!("枚举「{}」没有变体「{}」", ec.name, attr),
                format!("枚举「{}」的变体：{}", ec.name, names.join("、"))))
        }
        Val::Variant(v) => {
            let vd = &v.enum_cls.variants[v.idx];
            if let Some(i) = vd.field_index.get(attr).copied() {
                return Ok(v.values[i].clone());
            }
            if attr == "改" {
                return Ok(Val::BoundMethod(Rc::new(BoundMethod::Builtin {
                    name: "改".to_string(),
                    receiver: Box::new(Val::Variant(Rc::clone(&v))),
                    line, col,
                })));
            }
            let label = variant_label(&v.enum_cls, v.idx);
            Err(err_with_hint(
                "类型错误",
                format!("枚举变体「{label}」没有字段「{attr}」"),
                variant_fields_text_hint(&label, &vd.fields)))
        }
        Val::VariantCtor(ctor) => {
            let label = variant_label(&ctor.enum_cls, ctor.idx);
            Err(err_with_hint(
                "类型错误",
                format!("变体构造器「{label}」没有属性「{attr}」"),
                format!("构造变体值：{label}(…)，字段在变体值上读（甲.字段名）")))
        }
        // `超()`（M56）：从**定义类的基类**起找，方法绑定**原实例**。
        // 与 Python 侧 `get_attr` 同语义（那边看 `obj.defining.base`）。
        Val::Super(sp) => {
            if let Some(Val::Func(fu)) = sp.base.methods.get(attr) {
                return Ok(Val::UserMethod {
                    func: fu.clone(), instance: sp.instance.clone() });
            }
            // 树遍历的方法值（同 Instance 分支）
            if let Some(Val::WalkFn(wf)) = sp.base.methods.get(attr) {
                return Ok(Val::WalkFn(Rc::new(
                    wf.bind_self(Val::Instance(sp.instance.clone())))));
            }
            if let Some(v) = sp.base.class_vars.borrow().get(attr) { return Ok(v.clone()); }
            Err(err("类型错误", format!("基类「{}」里没有「{attr}」", sp.base.name)))
        }
        // 被捕获的异常（M56）：`e.类型` / `e.消息` 可读 —— 与 Python 侧
        // `JishiError` 的属性、Node 侧 `getAttr` 的 `JishiError` 分支一致。
        Val::Exc(e) => match attr {
            "类型" => Ok(Val::Str(e.type_name.clone().into())),
            // 🔴 N1（0.3.9 修）：**空则退回标题** —— 内建运行期错误（除零/索引…）
            // 以前 `message` 是空的（「标题已经说了」），于是 `e.消息` 拿到空串，
            // 日志里只剩 `[]`，诊断全在 `文本(e)` 的渲染里取不出来。
            // 现在总有东西；`文本(e)` 的渲染不变（它不看这个属性）。
            "消息" => Ok(Val::Str(if e.message.is_empty() {
                error_title(&e.type_name).into()
            } else {
                e.message.clone().into()
            })),
            // M148：`e.原因`（上一层）/ `e.根因`（链最底下），与 Python 侧同名同义
            "原因" => Ok(match &e.cause {
                Some(c) => Val::Exc(c.clone()),
                None => Val::None_,
            }),
            "根因" => {
                let mut cur = e.clone();
                while let Some(c) = cur.cause.clone() {
                    cur = c;
                }
                Ok(Val::Exc(cur))
            }
            // 🔴 **M267：位置与修法做成结构化属性** —— 以前只能从 `文本(e)`
            // 里解析「文件:行:列 / 调用链」那一串，调试错误页做不了**可点击的源码定位**。
            //
            // 命名跟 `--json-errors` 的键一致（`file`/`line`/`col`/`trace`/`fix` 的中文），
            // 这样「拿 `e.行` 直接填进页面」和「解析 JSON」得到的是同一件事。
            "行" => Ok(match e.line {
                Some(n) => Val::Int(n.into()),
                None => Val::None_,
            }),
            "列" => Ok(match e.col {
                Some(n) => Val::Int(n.into()),
                None => Val::None_,
            }),
            "文件" => Ok(Val::Str(e.filename.clone().into())),
            // `e.调用链` ⇒ 列表，每项 `{"函数": …, "行": …, "列": …}`
            // ⚠️ 空链给**空列表**（不是 `空`）：`遍历 f 在 e.调用链` 直接能用，
            //    少一次「先判空」的分支。
            "调用链" => {
                let 项 = e
                    .trace
                    .iter()
                    .map(|f| {
                        dict_new(vec![
                            (Val::Str("函数".into()), Val::Str(f.func.clone().into())),
                            (
                                Val::Str("行".into()),
                                match f.line {
                                    Some(n) => Val::Int(n.into()),
                                    None => Val::None_,
                                },
                            ),
                            (
                                Val::Str("列".into()),
                                match f.col {
                                    Some(n) => Val::Int(n.into()),
                                    None => Val::None_,
                                },
                            ),
                        ])
                    })
                    .collect();
                Ok(Val::List(std::rc::Rc::new(std::cell::RefCell::new(项))))
            }
            // `e.修正` ⇒ `{"旧": …, "新": …}`（机器可读的文本替换建议）；
            // 没有建议时给 `空` —— 调用方一个 `如果` 就能判。
            "修正" => Ok(match &e.fix {
                Some((旧, 新)) => dict_new(vec![
                    (Val::Str("旧".into()), Val::Str(旧.clone().into())),
                    (Val::Str("新".into()), Val::Str(新.clone().into())),
                ]),
                None => Val::None_,
            }),
            other => Err(err("类型错误", format!("「异常」没有属性「{other}」"))),
        },
        Val::Str(s) => str_method(attr, Val::Str(s), line, col),
        Val::List(l) => list_method(attr, Val::List(l), line, col),
        Val::Dict(d) => dict_method(attr, Val::Dict(d), line, col),
        Val::Set(s) => set_method(attr, Val::Set(s), line, col),
        Val::Dec(d) => dec_method(attr, d, line, col),
        Val::File(f) => file_method(attr, Val::File(f), line, col),
        // 宿主对象（M165d）：方法表是**对象自己带的**，这里只负责包成可调用值
        Val::Native(o) => native_method(attr, o, line, col),
        // ⚠️ 显示**类型名**而不是值：Python 侧是 `type_name(obj)`，所以
        // `1.某某` 报的是「「整数」没有属性「某某」」；宿主原来打的是值
        // （「「1」没有属性…」），两个引擎连报错都不像（R6.2 对齐）。
        _ => Err(err("类型错误",
                     format!("「{}」没有属性「{attr}」", type_label(&obj)))),
    }
}

pub(crate) fn set_attr(obj: Val, attr: &str, val: Val) -> Result<(), JishiError> {
    match obj {
        Val::Module(_, mut attrs) => {
            // M333：模块表是 `Rc` 共享的 —— 写时复制，保持「只改这一份」的旧语义
            Rc::make_mut(&mut attrs).insert(attr.to_string(), val);
            Ok(())
        }
        // 改的是**共享**的字段表（`Rc<RefCell<…>>`），
        // 否则 `自身.字段 = 值` 只改到一份拷贝，调用方看不见（M29）
        // M259b：`Rc::from(attr)` 与 `attr.to_string()` 一样要分配一次 ——
        // 这条路是**慢路径**（快路径在 `make_instance` 里，直接 `Rc::clone`）。
        Val::Instance(inst) => {
            let mut b = inst.borrow_mut();
            b.fields.insert(Rc::from(attr), val);
            // M295：让属性访问的内联缓存作废（见 `Instance::版本`）
            b.版本 = b.版本.wrapping_add(1);
            Ok(())
        }
        // 类变量（M23.3）：`类名.计数 = 5`，也承接编译器发射的「类体里 x = 1」
        // （那走的就是 DUP_TOP + SET_ATTR）。写进共享表，实例才看得见（M34）。
        Val::Class(c) => {
            c.class_vars.borrow_mut().insert(attr.to_string(), val);
            Ok(())
        }
        Val::Record(r) => Err(err_with_hint(
            "类型错误",
            format!("记录「{}」不可变，不能改字段「{}」", r.class.name, attr),
            format!("要改字段用 甲.改({} = 新值) 生成一个新记录", attr))),
        Val::Variant(v) => {
            let label = variant_label(&v.enum_cls, v.idx);
            Err(err_with_hint(
                "类型错误",
                format!("枚举值「{label}」不可变，不能改字段「{attr}」"),
                format!("要改字段用 甲.改({attr} = 新值) 生成一个新值")))
        }
        Val::EnumClass(ec) => Err(err_with_hint(
            "类型错误",
            format!("枚举类型「{}」不可改，不能给变体「{attr}」赋值", ec.name),
            "变体由声明固定，构造写 名字.变体(…)".to_string())),
        _ => Err(err("类型错误", "不能给这个对象赋值属性")),
    }
}

/// 单字符的 `Val`。M214b 起是**纯内联**，不分配、不动引用计数。
///
/// ## 演进
///
/// - M179：加了 256 槽的 `thread_local` 缓存（按码点低 8 位）。
///   解决了「同一段文本反复遍历」的大部分分配，但**命中也要过一遍**
///   `RefCell::borrow_mut` + `Rc::clone`（原子增）+ 出作用域的 `Drop`（原子减）。
/// - M214 实测：遍历 2 万字符 **2.13 ms**，同样长度的列表只要 **0.18 ms** ——
///   每字符多花约 96 ns，全是那两趟引用计数与 TLS 访问。
/// - M214b：`JStr` 支持 ≤7 字节内联 ⇒ 单字符（UTF-8 ≤4 字节）**完全不需要堆**。
///   缓存表随之删掉：内联比「查表 + 原子增」还便宜，留着只是多一层开销。
///
/// ## 语义
///
/// `Val::Str` 不可变、按内容比较（M165b 起就是这样）—— 每个字符造一份新的
/// 内联值，与共享同一个 `Rc` 完全等价。
#[inline]
fn 单字符(c: char) -> Val {
    Val::Str(jstr::JStr::from(c))
}

/// **负下标折算**（R6.5）：`列[-1]` 是最后一个元素 —— 与 Python 一致。
///
/// ⚠️ 计数用的是**元素的个数**：文本要按**码点**（`chars().count()`），
/// 不是字节数、也不是 UTF-16 码元数（`"😀"[-1]` 要拿到完整的 😀）。
///
/// 折算后仍越界就返回 `None`（调用方照常报「下标越界」）——
/// `列[-9]` 在长度 3 的列表上该报越界，而不是绕回开头。
/// 三个 Python 执行器底下就是 Python 的 list/str，行为天然一致。
fn norm_index(i: i128, len: usize) -> Option<usize> {
    let n = len as i128;
    let j = if i < 0 { n + i } else { i };
    if (0..n).contains(&j) {
        Some(j as usize)
    } else {
        None
    }
}

pub(crate) fn get_item(obj: Val, idx: Val) -> Result<Val, JishiError> {
    // 切片（M33）：列表按元素切、文本按字符切（与 Python 的 str 索引一致）
    if let Val::Slice(sl) = &idx {
        return match &obj {
            Val::List(l) => {
                let items = l.borrow();
                let (a, b, st) = slice_indices(sl, items.len())?;
                Ok(list_new(
                    slice_positions(a, b, st)
                        .into_iter()
                        .filter_map(|i| items.get(i as usize).cloned())
                        .collect(),
                ))
            }
            Val::Str(text) => {
                // M357：按字符数算区间后直接切一次字节区间建串（`JStr::子串`）：
                // ASCII 与连续中文都只一次分配，不再先 `collect::<String>()` 再拷。
                let n = if text.is_ascii() { text.len() } else { text.char_count() };
                let (a, b, st) = slice_indices(sl, n)?;
                if st == 1 {
                    let s0 = a.max(0) as usize;
                    let e0 = b.max(0) as usize;
                    return Ok(Val::Str(text.子串(s0, e0.saturating_sub(s0))));
                }
                let chars: Vec<char> = text.chars().collect();
                Ok(Val::Str(
                    slice_positions(a, b, st)
                        .into_iter()
                        .filter_map(|i| chars.get(i as usize).copied())
                        .collect::<String>().into()))
            }
            Val::Bytes(b) => {
                let (a, bb, st) = slice_indices(sl, b.len())?;
                Ok(Val::Bytes(Rc::new(
                    slice_positions(a, bb, st)
                        .into_iter()
                        .filter_map(|i| b.get(i as usize).copied())
                        .collect::<Vec<u8>>(),
                )))
            }
            other => Err(err(
                "类型错误",
                format!("「{}」不能切片，切片需要列表、文本或字节", type_label(other)),
            )),
        };
    }
    match (obj, idx) {
        (Val::List(l), Val::Int(i)) => {
            let l = l.borrow();
            match norm_index(i.get(), l.len()) {
                Some(j) => Ok(l[j].clone()),
                None => Err(err("索引错误", INDEX_MSG)),
            }
        }
        // 字节（M113）：下标给**整数** 0-255（与 Python 的 `b"abc"[0]` 一致）
        (Val::Bytes(b), Val::Int(i)) => match norm_index(i.get(), b.len()) {
            Some(j) => Ok(Val::Int(crate::jint::JInt::new(b[j] as i128))),
            None => Err(err("索引错误", BYTES_INDEX_MSG)),
        },
        (Val::Dict(d), k) => dict_get(&d.borrow(), &k).ok_or_else(|| err("键错误", missing_key_msg(&k))),
        (Val::Str(s), Val::Int(i)) => {
            let i = i.get();
            // 🔴 M214b：这段现在只剩三行 —— 快路径搬进了 `jstr::JStr`。
            //
            // 演进：M164 发现「非负下标不必先数一遍」；M212 加了「前缀 `is_ascii`
            // 扫一遍」的长串快路径（1.37 → 0.55 µs），但那是**每次下标都扫**；
            // M214b 把 ascii 结论**跟着串走**（建串时懒算一次、之后读缓存），
            // 于是 ASCII 串取下标是**一次字节访问**，连阈值分支都不用了。
            //
            // 负下标仍要 `char_count()`（要从末尾折算）—— 那一步也有缓存，
            // 非 ASCII 长串不会反复数。
            // 🔴 正下标**不数总数**（M164 的结论仍然成立）：越界由 `char_at`
            // 自己返回 `None`，先 `char_count()` 等于白扫一遍。只有负下标
            // 要从末尾折算，才需要总数。
            if i >= 0 {
                return match s.char_at(i as usize) {
                    Some(c) => Ok(单字符(c)),
                    None => Err(err("索引错误", STR_INDEX_MSG)),
                };
            }
            let n = s.char_count();
            match norm_index(i, n) {
                Some(j) => Ok(单字符(s.char_at(j).expect("已按 char_count 归一"))),
                None => Err(err("索引错误", STR_INDEX_MSG)),
            }
        }
        // 照 Python 的 `_type_error_zh`：`'int' object is not subscriptable`
        // 翻成「「整数」不能取下标」——宿主原来只有一句「不能取下标」，
        // 没说清是**哪个**东西不能取下标（R6.2 对齐）。
        (o, _) => Err(err("类型错误",
                          format!("「{}」不能取下标", type_label(&o)))),
    }
}

fn set_item(obj: Val, idx: Val, val: Val) -> Result<(), JishiError> {
    // 切片赋值（M33）：步长为 1 时可以变长（替换整个区间），
    // 步长不为 1 时长度必须精确匹配——与 Python 一致
    if let Val::Slice(sl) = &idx {
        let l = match &obj {
            Val::List(l) => l.clone(),
            other => {
                return Err(err(
                    "类型错误",
                    format!("「{}」不能按下标赋值", type_label(other)),
                ))
            }
        };
        let vals = match &val {
            Val::List(v) => v.borrow().clone(),
            other => {
                return Err(err(
                    "类型错误",
                    format!("切片赋值的值要是序列，得到了「{}」", type_label(other)),
                ))
            }
        };
        let (a, b, st) = slice_indices(sl, l.borrow().len())?;
        let mut l = l.borrow_mut();
        if st == 1 {
            let a = a.max(0) as usize;
            let b = b.max(0) as usize;
            let kill = b.saturating_sub(a).min(l.len().saturating_sub(a));
            for _ in 0..kill {
                l.remove(a);
            }
            for (k, v) in vals.into_iter().enumerate() {
                l.insert(a + k, v);
            }
            return Ok(());
        }
        let idxs = slice_positions(a, b, st);
        if idxs.len() != vals.len() {
            return Err(err(
                "值错误",
                format!(
                    "切片赋值长度不匹配：目标有 {} 个位置，却给了 {} 个值",
                    idxs.len(),
                    vals.len()
                ),
            ));
        }
        for (i, v) in idxs.into_iter().zip(vals) {
            if let Some(slot) = l.get_mut(i as usize) {
                *slot = v;
            }
        }
        return Ok(());
    }
    match (obj, idx) {
        // 注意是 `borrow_mut`：改的是共享容器本身，调用者（原变量）能看见
        (Val::List(l), Val::Int(i)) => {
            let mut l = l.borrow_mut();
            // 负下标先折算（R6.5）：`列[-1] = 9` 改最后一个元素（Python 语义）
            match norm_index(i.get(), l.len()) {
                Some(j) => {
                    l[j] = val;
                    Ok(())
                }
                None => Err(err("索引错误", INDEX_MSG)),
            }
        }
        (Val::Dict(d), k) => {
            dict_set(&mut d.borrow_mut(), k, val);
            Ok(())
        }
        // ⚠️ 要说清**是哪个东西**不能按下标赋值（R6.5）：原来只有一句
        // 「不能按下标赋值」，与 Python / Node 的「「文本」不能按下标赋值」
        // 对不上（R6.2 在「不能取下标」上修过同一类问题，这处当时漏了）。
        (o, _) => Err(err(
            "类型错误",
            format!("「{}」不能按下标赋值", type_label(&o)),
        )),
    }
}


fn need_args(name: &str, args: &[Val], lo: usize, hi: usize) -> Result<(), JishiError> {
    // 文案与 Python / Node 侧逐字对齐（M55：以前少了「但传了 N 个」，
    // 而且 lo == hi 时也说「1 到 1 个」，读起来像范围）。
    if args.len() < lo || args.len() > hi {
        Err(err("类型错误", format!(
            "方法「{name}」需要 {}，但传了 {} 个", need_span(lo, hi), args.len())))
    } else { Ok(()) }
}

/// 内建的参数个数检查。
///
/// ⚠️ 与 `need_args`（对象方法）分开，因为**称呼不同**：内建说「「长度」」、
/// 方法说「方法「追加」」。这与 Node 侧 `needBuiltinArgs` / `needArgs` 那一对
/// 是同一设计（M55）。文案：`「X」需要 1 个参数，但传了 0 个`。
fn need_builtin_args(name: &str, args: &[Val], lo: usize, hi: usize)
    -> Result<(), JishiError> {
    if args.len() < lo || args.len() > hi {
        Err(err("类型错误", format!(
            "「{name}」需要 {}，但传了 {} 个", need_span(lo, hi), args.len())))
    } else { Ok(()) }
}

/// 只要下限的检查（`最大` / `最小` 是变参的）。
fn need_at_least_args(name: &str, args: &[Val], lo: usize) -> Result<(), JishiError> {
    if args.len() < lo {
        Err(err("类型错误", format!(
            "「{name}」至少要 {lo} 个参数，但传了 {} 个", args.len())))
    } else { Ok(()) }
}

/// `1 个参数` / `1 到 2 个参数`
fn need_span(lo: usize, hi: usize) -> String {
    if lo == hi { format!("{lo} 个参数") } else { format!("{lo} 到 {hi} 个参数") }
}

// 简化：字符串/列表/字典方法直接返回 BoundMethod
//
// ⚠️ **这 6 张 `*_METHOD_NAMES` 是「对象方法」在本宿主的单一事实源**（M54）：
// ① 分派时用它挡不认识的名字；② `dump_methods()` 把它报给
// `tests/test_m51_consistency.py` 做漂移检测。**两者读同一张表，所以不会各报各的**
// —— 这是「宿主自报家底」能当真的前提（M51 定的规矩）。
// 加/删方法只改这里一处，别在下面的 `match` 里偷偷多写一个分支。
const LIST_METHOD_NAMES: &[&str] = &[
    "追加", "插入", "移除", "弹出", "排序", "反转", "清空", "索引", "计数", "包含",
    "映射", "过滤", "排序按", "排序按比较", "归约", "切片", "安全取",
];
const DICT_METHOD_NAMES: &[&str] = &[
    "获取", "键", "值", "项目", "包含", "更新", "合并", "弹出", "清空",
];
const STR_METHOD_NAMES: &[&str] = &[
    "拆分", "替换", "查找", "大写", "小写", "去空白", "开头是", "结尾是", "包含",
    "转整数", "转小数",
];
const SET_METHOD_NAMES: &[&str] = &[
    "添加", "移除", "丢弃", "包含", "并集", "交集", "差集", "对称差", "清空",
    "转列表", "复制",
];
const FILE_METHOD_NAMES: &[&str] = &[
    "读", "读行", "读所有行", "写", "写行", "关闭", "刷新", "位置", "定位",
];
const DEC_METHOD_NAMES: &[&str] = &["舍入", "绝对值", "转文本"];

/// 认名字就包成 `BoundMethod`，不认识就**在取属性时**报错。
///
/// ⚠️ 为什么必须在这里挡：直接把任何名字包成 `BoundMethod`，`列表.不存在()` 就
/// 变成「运行到调用时才报错」，**位置和措辞都差**（M30 的老坑，`set_method` 的注释
/// 里记着）。以前只有 集合/文件/小数 三个有这道门，列表/字典/文本 是**到调用时**
/// 才由 `call_builtin_method` 的兜底报「方法调用未实现」—— M54 统一了。
fn gated_method(names: &[&str], kind: &str, name: &str, receiver: Val,
                line: i64, col: i64, 补充: Option<&str>)
    -> Result<Val, JishiError> {
    if !names.contains(&name) {
        // 文案与提示都照 Python 的 `runtime.get_attr`：
        // 类型名要带「」（`「列表」没有方法「排续」`），而且**要告诉用户有哪些**——
        // 拼错方法名是最常见的错，提示里直接列出可用方法最省事（R6.3 对齐）。
        let mut avail: Vec<&str> = names.to_vec();
        avail.sort_unstable();
        let mut hint = format!("可用的方法：{}", avail.join("、"));
        if let Some(补) = 补充 {
            hint.push_str("。");
            hint.push_str(补);
        }
        return Err(err_with_hint(
            "类型错误",
            format!("「{kind}」没有方法「{name}」"),
            hint));
    }
    let bm = BoundMethod::Builtin {
        name: name.to_string(), receiver: Box::new(receiver), line, col };
    Ok(Val::BoundMethod(Rc::new(bm)))
}

fn str_method(name: &str, receiver: Val, line: i64, col: i64) -> Result<Val, JishiError> {
    gated_method(STR_METHOD_NAMES, "文本", name, receiver, line, col, None)
}
fn list_method(name: &str, receiver: Val, line: i64, col: i64) -> Result<Val, JishiError> {
    gated_method(LIST_METHOD_NAMES, "列表", name, receiver, line, col, None)
}
fn dict_method(name: &str, receiver: Val, line: i64, col: i64) -> Result<Val, JishiError> {
    // 🔴 M235（D10）：`.` 在基石里是**方法引用**，不是属性读取 —— 所以
    // `字典.甲` 一定落进这条报错。不补这句提示的话，用户（写框架的尤其多）
    // 只会看到「没有方法「甲」」，然后以为是拼写问题，永远想不到该用下标。
    gated_method(DICT_METHOD_NAMES, "字典", name, receiver, line, col,
                 Some("`.` 在这里是方法不是字段：读字段用下标 `字典[\"键\"]`；\
                       不确定键在不在就用 `字典.获取(键, 默认值)`（读）或 `.包含(键)`（判）"))
}
fn set_method(name: &str, receiver: Val, line: i64, col: i64) -> Result<Val, JishiError> {
    gated_method(SET_METHOD_NAMES, "集合", name, receiver, line, col, None)
}
fn file_method(name: &str, receiver: Val, line: i64, col: i64) -> Result<Val, JishiError> {
    gated_method(FILE_METHOD_NAMES, "文件", name, receiver, line, col, None)
}

/// 宿主对象的方法分派（M165d）。
///
/// 与 `file_method` / `str_method` 那几家的**结构差别**：方法名不是这里写死的
/// 常量表，而是**对象自己带的**（`NativeObj.methods`）—— 所以新增一种宿主对象
/// **不用改这个函数**，也不用在 `dump_methods` 里补一行。
fn native_method(name: &str, obj: Rc<NativeObj>, line: i64, col: i64)
    -> Result<Val, JishiError> {
    if !obj.methods.iter().any(|(n, _)| *n == name) {
        // 文案与 `gated_method` 对齐：类型名带「」，并把**可用的方法**列出来
        let mut avail: Vec<&str> = obj.methods.iter().map(|(n, _)| *n).collect();
        avail.sort_unstable();
        return Err(err_with_hint(
            "类型错误",
            format!("「{}」没有方法「{name}」", obj.type_name),
            format!("可用的方法：{}", avail.join("、"))));
    }
    Ok(Val::BoundMethod(Rc::new(BoundMethod::Builtin {
        name: name.to_string(),
        receiver: Box::new(Val::Native(obj)),
        line,
        col,
    })))
}

/// 调用宿主对象的方法（`call_builtin_method` 的 `(Val::Native, name)` 分支）。
fn native_call(name: &str, obj: Rc<NativeObj>, host: &mut dyn BuiltinHost, args: &[Val])
    -> Result<Val, JishiError> {
    match obj.methods.iter().find(|(n, _)| *n == name) {
        Some((_, f)) => f(&obj, args, host),        // 理论上到不了这里（`native_method` 已经挡过一次），留着兜底
        None => Err(err("类型错误", format!("「{}」没有方法「{name}」", obj.type_name))),
    }
}
fn dec_method(name: &str, d: Rc<Dec>, line: i64, col: i64) -> Result<Val, JishiError> {
    gated_method(DEC_METHOD_NAMES, "精确小数", name, Val::Dec(d), line, col, None)
}

/// `--dump-methods`：本宿主**实际带的「对象方法」**，打成 JSON（M54）。
///
/// 数据源就是上面那 6 张 `*_METHOD_NAMES` —— **与分派同源**，不是另抄的清单。
/// 所以这份「自报家底」报的是真的能力，不会糊弄检测。
pub fn dump_methods() -> String {
    let mut parts: Vec<String> = Vec::new();
    for (kind, names) in [
        ("列表", LIST_METHOD_NAMES),
        ("字典", DICT_METHOD_NAMES),
        ("文本", STR_METHOD_NAMES),
        ("集合", SET_METHOD_NAMES),
        ("文件", FILE_METHOD_NAMES),
        ("小数", DEC_METHOD_NAMES),
    ] {
        let mut sorted: Vec<&str> = names.to_vec();
        sorted.sort_unstable();
        let items: Vec<String> = sorted.iter()
            .map(|n| format!("\"{n}\""))
            .collect();
        parts.push(format!("\"{kind}\":[{}]", items.join(",")));
    }
    format!("{{{}}}", parts.join(","))
}

/// 内部用内建（不该出现在用户可见清单里）。
///
/// ⚠️ Python 侧靠**说明以「内部用」开头**判定（`runtime.is_internal_builtin`），
/// 而宿主侧的内建**没有 doc 字段**，所以这里**显式列名**。
/// 漏列一个就会被 `tests/test_m51_consistency.py` 的内建漂移检测抓住
/// （报成「Python 侧没有、Rust 却有」）—— 这就是这份清单敢手写的原因。
const INTERNAL_BUILTIN_NAMES: &[&str] = &["检查实参"];

/// `--dump-builtins`：本宿主**实际带的「内建函数」**，打成 JSON（M55）。
///
/// 与 `--dump-stdlib` / `--dump-methods` 同一个模式（宿主自报家底）。
/// 补这个是因为 M55 实测发现：**内建也有漂移，而且一直没有检测** ——
/// 加一个内建要同时动 Python / Node / Rust 三处，漏一处就是
/// 「在某个引擎上「没有定义过这个名字」」，而 M51/M54 的检测只覆盖
/// 标准库函数与对象方法，**内建一条都没测**（M50 那批宿主缺失就是这么漏的）。
///
/// 过滤规则与 Python 侧 `is_internal_builtin` + `build_lang_spec` 对齐：
/// 去掉 `$` 开头的（用户写不出来）、去掉内部用的、只留真正的内建函数
/// （异常类型与 `空` 不是「函数」，不在内建函数清单里）。
/// `--dump-val-size`：报 `Val` 的**实际字节数**（"结构钉"，2026-10-05 起）。
///
/// 为什么要它：`Val` 的大小**决定值栈与局部槽的每格成本**，而加一个新变体
/// （尤其是**把大载荷内联进来**，比如 `HashMap` / 大数组）会让它悄悄膨胀 ——
/// 那是「没报错、只是变慢」的一类退化，任何对拍都抓不住。文档里写过 32 字节，
/// 但**代码里没有钉子**，所以这里把它变成机器可读的事实，由
/// `tests/test_m82_val_size.py` 钉住。
pub fn dump_val_size() -> String {
    // 顺带报**各个内联载荷**的大小 —— 谁把 `Val` 撑大了，一眼可见。
    // （2026-10-05 实测：`Val` = 128 字节，而文档里写的 32 是**错的**。）
    format!(
        "{{\"val\": {}, \"list_iter\": {}, \"func\": {}, \"class\": {}, \
         \"module_payload\": {}, \"exc_value\": {}}}",
        std::mem::size_of::<Val>(),
        std::mem::size_of::<ListIter>(),
        std::mem::size_of::<Func>(),
        std::mem::size_of::<Class>(),
        std::mem::size_of::<(String, HashMap<String, Val>)>(),
        std::mem::size_of::<ExcValue>(),
    )
}

thread_local! {
    /// 「模块名遮蔽内建」已经提示过的名字（与 Python 侧 `_warned_shadow` 同口径）。
    static 已提示遮蔽: std::cell::RefCell<std::collections::HashSet<String>> =
        std::cell::RefCell::new(std::collections::HashSet::new());
}

/// 标准库**模块名**与**内建函数名**同名时，往 stderr 打一次中文提示。
///
/// ## 为什么要有（2026-10-26，`check_cli` 报了「只有 Python 侧打」）
///
/// `导入 文本` 会把名字「文本」绑到模块上，于是内建转换函数 `文本(...)` 就**用不了**了
/// （再调它会报「模块不能直接调用」）。这条提示是提醒 + 给替代写法（别名导入）。
///
/// 命中范围极小：**模块名 ∩ 内建函数名 = {文本}**（其余 29 个模块名都不撞）。
///
/// ⚠️ **口径与 Python 侧 `runtime._warn_shadow_builtin` 逐字对齐**：
/// ① 一个进程里每个名字只打**一次**（进程内的去重计数器 —— `check_engines`
///    早就把这条提示当成「进程模型的副产物」剥掉了，所以它不参与语义对拍）；
/// ② 用了**别名**导入（`导入 文本 为 文字`）就不打 —— 那时内建没被遮蔽。
fn 提示遮蔽内建(name: &str) {
    // 与 Python 一样：先看这个名字是不是内建；是才记「提示过」。
    if !new_builtins().contains_key(name) {
        return;
    }
    let 头一次 = 已提示遮蔽.with(|s| s.borrow_mut().insert(name.to_string()));
    if !头一次 {
        return;
    }
    eprintln!(
        "提示：「{name}」既是标准库模块名，又是内建函数名。\
         导入后，内建的 {name}(...) 会被模块「{name}」遮蔽。\
         如需两者都用，建议用别名导入：导入 {name} 为 别的名字"
    );
}

/// 内建函数名（排好序）。
///
/// ⚠️ **过滤口径与 `--dump-builtins` 完全一样**（那是被
/// `test_m51_consistency` 钉住、与 Python 侧 `lang-spec` 等宽的那一份）——
/// 静态检查的「未定义名 / 遮蔽内建」就用它，免得另抄一份会漂。
pub fn builtin_names() -> Vec<String> {
    let table = new_builtins();
    let mut names: Vec<String> = table.iter()
        .filter(|(n, v)| !n.starts_with('$')
            && !INTERNAL_BUILTIN_NAMES.contains(&n.as_str())
            && matches!(v, Val::Builtin(_)))
        .map(|(n, _)| n.clone())
        .collect();
    names.sort();
    names
}

/// 基石异常类型名 —— **唯一来源**：`new_builtins()` 注册 `捕获 X` 用的就是这一份。
pub fn exception_names() -> Vec<&'static str> {
    EXCEPTION_NAMES.to_vec()
}

/// 标准库模块名（排好序）—— 与 `--dump-stdlib` 同一张表（被 m51 钉住）。
pub fn stdlib_names() -> Vec<String> {
    let mut v: Vec<String> = stdlib::all_modules().iter()
        .map(|(n, _)| (*n).to_string()).collect();
    v.sort();
    v
}

pub fn dump_builtins() -> String {
    let names = builtin_names();
    let items: Vec<String> = names.iter().map(|n| format!("\"{n}\"")).collect();
    format!("[{}]", items.join(","))
}

/// 基石异常类型名（`捕获 X` / `e.类型` / 类型名→错误码 三处共用的那 9 个）。
///
/// ⚠️ 这份清单要与 Python 侧 `errors.py` 的 `EXCEPTION_TYPES`、Node 的
/// `EXCEPTION_TYPES` **同宽** —— M55 补 `断言错误` 时发现它一直缺着。
/// `lang-spec` 的 `exceptions` 节是权威清单，有测试盯着（`test_m51`）。
pub(crate) const EXCEPTION_NAMES: [&str; 9] = [
    "异常", "运行期错误", "类型错误", "值错误", "索引错误", "键错误", "除零错误",
    "文件错误", "断言错误",
];

/// 检查一个参数确实可调用（`映射`/`过滤`/`排序按`/`归约` 的报错要说清是哪个方法）。
fn ensure_callable(v: &Val, name: &str) -> Result<Val, JishiError> {
    let ok = matches!(v, Val::Func(_) | Val::WalkFn(_) | Val::Builtin(_)
                      | Val::BoundMethod(_) | Val::UserMethod { .. });
    if !ok {
        return Err(err("类型错误", format!(
            "「{name}」需要一个函数作为参数，但给的是「{}」", type_label(v))));
    }
    Ok(v.clone())
}

/// 把一个值当成可迭代对象取元素（对齐 Python 侧 `_as_iterable`）。
fn as_iterable(v: &Val, what: &str) -> Result<Vec<Val>, JishiError> {
    match v {
        Val::List(l) => Ok(l.borrow().clone()),
        Val::Set(s) => Ok(s.borrow().to_items()),
        Val::Str(s) => Ok(s.chars().map(|c| 单字符(c)).collect()),
        // 字节（M113）：逐个给**整数** 0-255（与 Python 的 `list(b"abc")` 一致）。
        // ⚠️ 这一点务必记牢：`总和(字节)` 会因此**静默**变成「字节值之和」——
        // 所以 `b_sum` / `b_max` / `b_min` 里各有一条显式拦截（D79 §三）。
        Val::Bytes(b) => Ok(b.iter().map(|x| Val::Int(crate::jint::JInt::new(*x as i128))).collect()),
        Val::Dict(d) => Ok(d.borrow().iter().map(|(k, _)| k.clone()).collect()),
        other => Err(err("类型错误", format!(
            "「{}」不能当{what}用，需要列表、文本、集合或字典", display(other)))),
    }
}

pub(crate) fn unpack_values(v: Val, n: usize, star: i64) -> Result<Vec<Val>, JishiError> {
    // star >= 0 时是星号解包（M25）：该位置收「其余」成列表
    // 注意这里取的是**快照**（`.borrow().clone()`）：解包是只读操作，
    // 不该把原列表搬空。
    let seq: Vec<Val> = match v {
        Val::List(l) => l.borrow().clone(),
        Val::Str(s) => s.chars().map(|c| 单字符(c)).collect(),
        // 字典解出来的是键（与 Python 侧一致）
        Val::Dict(d) => d.borrow().iter().map(|(k, _)| k.clone()).collect(),
        other => return Err(err_with_hint(
            "类型错误",
            format!("解包赋值需要列表，得到了「{}」", type_label(&other)),
            "列表、文本、集合都能解包（字典解出来的是键）".to_string())),
    };
    if star < 0 {
        if seq.len() != n {
            return Err(err_with_hint(
                "值错误",
                format!("解包需要 {n} 个值，实际有 {} 个", seq.len()),
                "想「收剩下的」可以写「*余」，例如 令 甲, *余 = 列表".to_string()));
        }
        return Ok(seq);
    }
    let star_pos = star as usize;
    let nhead = star_pos;
    let ntail = n - 1 - star_pos;
    if seq.len() < nhead + ntail {
        return Err(err("值错误",
            format!("解包至少需要 {} 个值，实际有 {} 个",
                    nhead + ntail, seq.len())));
    }
    let mut out: Vec<Val> = Vec::with_capacity(n);
    out.extend_from_slice(&seq[..nhead]);
    let mid_end = seq.len() - ntail;
    out.push(list_new(seq[nhead..mid_end].to_vec()));
    if ntail > 0 {
        out.extend_from_slice(&seq[mid_end..]);
    }
    Ok(out)
}

pub(crate) fn make_exception(v: Val, cause: Option<&Val>) -> JishiError {
    let mut e = match &v {
        Val::ExcType(t) => err(t, ""),
        // 重抛一个**捕获到的**异常（`抛出 e` / `捕获 … 再 抛出`）：消息要保住，
        // 否则一路丢成「错误（类型错误）：」（M56）。
        // M148：连同它自己的「起因」链一起带过来（`ExcValue::to_error`）。
        Val::Exc(x) => ExcValue::to_error(x),
        Val::Str(s) => err("异常", s.to_string()),
        other => err("异常", display(other)),
    };
    // 挂「起因」（M148）：与 Python `runtime.make_exception` 同两条规则 ——
    // ① `抛出 e` 里 e 就是正在被处理的那个（同一个对象）→ 不挂，避免自环；
    // ② 已经挂过了（重抛一个带着链的异常）→ 保留原来的，别把中间层盖掉。
    if let Some(Val::Exc(c)) = cause {
        let self_same = matches!(&v, Val::Exc(x) if Rc::ptr_eq(x, c));
        if !self_same && e.cause.is_none() {
            e.cause = Some(Box::new(ExcValue::to_error(c)));
        }
    }
    e
}

pub(crate) fn exception_matches(exc: &Val, cond: &Val) -> Result<bool, JishiError> {
    // 右边（`捕获 X`）必须是异常**类型**；不是就报错（M56-5 收口）——
    // 以前这里 `return false` **悄悄不匹配**，于是「捕获 后名非异常类型」
    // 在宿主上不报错、直接漏到外面，而 Python 报 E2002（`捕获` 后面只能写异常类型）。
    // 「悄悄给错答案」是本项目最恨的那类 bug。
    let Val::ExcType(c) = cond else {
        return Err(err("类型错误", format!(
            "「捕获」后面只能写异常类型（比如 类型错误、值错误），不能写{}",
            type_label(cond))));
    };
    // 左边可能是类型本身，也可能是**捕获住的异常对象**（M56 起压的是后者）
    let t: &str = match exc {
        Val::ExcType(t) => t.as_ref(),
        Val::Exc(e) => &e.type_name,
        _ => return Ok(false),
    };
    if c.as_ref() == "异常" { return Ok(true); }
    let mut cur = t;
    loop {
        if cur == c.as_ref() { return Ok(true); }
        match EXC_PARENT.iter().find(|(child, _)| *child == cur) {
            Some((_, parent)) => cur = parent,
            None => return Ok(false),
        }
    }
}

/// 异常类型的**父子表**（子, 父）。R6.2 补全。
///
/// ⚠️ 这张表以前只写了三支（除零 / 类型 / 值错误），于是
/// **`捕获 运行期错误` 接不住 `键错误` / `索引错误`** —— 而语言规格 §8.9
/// 明写「基类能抓子类」，Python 侧又是拿真类继承（`isinstance`）判的，
/// 所以只有 Rust VM 一个引擎表现不同。
///
/// 📌 **这张表要跟 `jishi/errors.py` 的类继承逐项对齐**（Python 侧是
/// `RunError` 一家：除零 / 类型 / 值 / 索引 / 键 / 文件 / 断言 / 不可调用
/// 全是它的子类）。**加异常类型时两个地方都要动**，
/// `tests/test_m64_rust_vm_iter.py` 有一条对拍盯着它。
// ---------------------------------------------------------------------------
// 运行期错误的**类型名与文案**（R6.2）
// ---------------------------------------------------------------------------
//
// ⚠️ 这些字符串在 Python 侧是**错误类**，在宿主里没有类可用，只能写字面量。
// 于是它们成了一份「隐式的拷贝」—— 漂了就是「同一个程序在两个引擎里
// `e.类型` 不一样」，而 `捕获 X` 的匹配也跟着变。R6.2 实测：19 个常见运行期
// 错误形状里 **18 个**在四个引擎之间不一致（见 `build/_errshape.py` 与
// `tests/test_m65_runtime_errors.py`）。
//
// 📌 **加/改运行期错误时，Python 侧与这里要一起动。**

/// 下标越界的文案（Python 侧 `_INDEX_ZH` 那张表：列表 / 文本分开说）。
pub(crate) const INDEX_MSG: &str = "列表下标越界";
pub(crate) const STR_INDEX_MSG: &str = "文本下标越界";
pub(crate) const BYTES_INDEX_MSG: &str = "字节下标越界";

/// `字典里没有键「x」` —— 与 Python 侧 `_key_error_zh` 逐字对齐。
///
/// ⚠️ 不能用 `display(&k)` 之外的**默认字符串化**（比如 debug 格式）：文本键
/// 会多一层引号，那就成了「另一门语言的 repr」问题（R3 的教训）。
pub(crate) fn missing_key_msg(k: &Val) -> String {
    match k {
        Val::Str(x) => format!("字典里没有键「{x}」"),
        Val::Bool(true) => "字典里没有键「真」".to_string(),
        Val::Bool(false) => "字典里没有键「假」".to_string(),
        Val::None_ => "字典里没有键「空」".to_string(),
        Val::Int(i) => format!("字典里没有键「{i}」"),
        // 浮点也走 `display`（与 `打印` 同一个写法）—— 不自己拼格式，
        // 免得又出现一份「浮点怎么写」的口径
        Val::Float(_) => format!("字典里没有键「{}」", display(k)),
        _ => "字典里没有这个键".to_string(),
    }
}

/// `「列表」只能和「列表」相加，不能和「整数」相加` —— 与 Python 侧
/// `_type_error_zh` 认出的那条 `can only concatenate X (not "Y") to X` 对齐。
///
/// 📌 这是**认得出的**那一种；认不出的另一半 Python 会保留英文原文，
/// 宿主这边给不出原文，只能也走这条 —— 探针里只钉可复现的那几个形状。
pub(crate) fn add_type_msg(a: &Val, b: &Val) -> String {
    // 🔴 **M242 / I2-①「值快照」**：只说类型名（「文本」和「整数」不能相加）
    // 不如带上**这一次**是哪两个值。与 Python 侧 `apply_binop` 对齐。
    //
    // ⚠️ `format_value_with` 是**自由函数**（不依赖宿主），所以这里能直接用；
    //    `format_value` 是 `BuiltinHost` 的方法，拿不到。实例走 `display` 兜底
    //    （`Ok(None)` 就是这个意思）。
    //
    // ⚠️ **只有 `+` 走这条**：Rust 里每个运算符是独立分支（`numeric_sub` /
    //    `numeric_mul` …），全改要动七八处；而 `+` 恰恰是最常撞的那条。
    //    其余运算符保持旧文案，**两边都旧**（仍然一致）。
    let mut 无实例 = |_: &Val| -> Result<Option<String>, JishiError> { Ok(None) };
    let 左 = format_value_with(a, false, &mut 无实例).unwrap_or_else(|_| type_label(a));
    let mut 无实例2 = |_: &Val| -> Result<Option<String>, JishiError> { Ok(None) };
    let 右 = format_value_with(b, false, &mut 无实例2).unwrap_or_else(|_| type_label(b));
    format!("{左} 和 {右} 不能做「+」运算")
}

/// 「找不到这个名字」（Python 侧 `SemanticNameError.title`，E0301）。
pub(crate) const T_NAME: &str = "找不到这个名字";

/// 「找不到这个函数」（Python 侧 `SemanticFuncError.title`，E0302）。
pub(crate) const T_FUNC: &str = "找不到这个函数";
/// 「这个东西不能调用」（Python 侧 `RunNotCallableError.title`，E2006）。
pub(crate) const T_NOT_CALLABLE: &str = "这个东西不能调用";

/// 「赋值之前被用到了」的统一文案（Python 侧 `runtime.unbound_local`）。
pub(crate) fn unbound_msg(name: &str) -> String {
    format!("名字「{name}」在赋值之前被用到了")
}

/// 「外层也有同名变量」那句提示 —— **与 `core/src/compiler.rs` 的
/// `UNBOUND_SHADOW_HINT`、`jishi/runtime.py` 的 `UNBOUND_SHADOW_HINT`
/// 逐字相同**（三处，改一处必须改另外两处；有测试盯着）。
///
/// 树遍历参考执行器没有字节码的 `local_hints`，所以它**自己判断**
/// 「外层有没有同名变量」，再挑这句还是下面那句通用的。
pub(crate) fn unbound_shadow_hint(name: &str) -> String {
    format!("外层也有一个叫「{name}」的变量。在这个函数里给它赋过值，\
它就成了这个函数的局部变量，赋值之前不能读取")
}

/// 通用提示语（Python 侧同一处的兜底 hint）—— **要带名字**，
/// 逐字对齐 `runtime.unbound_local` 的 f-string。
pub(crate) fn unbound_hint(name: &str) -> String {
    format!("「{name}」在这个函数里被赋过值，所以它是局部变量；\
函数一进来它还没值。想读外层同名的那个，就换个名字。")
}

pub(crate) const EXC_PARENT: &[(&str, &str)] = &[
    ("除零错误", "运行期错误"),
    ("类型错误", "运行期错误"),
    ("值错误", "运行期错误"),
    ("索引错误", "运行期错误"),
    ("键错误", "运行期错误"),
    ("文件错误", "运行期错误"),
    ("断言错误", "运行期错误"),
    ("运行期错误", "异常"),
];

// ---------------------------------------------------------------------------
// 迭代器
// ---------------------------------------------------------------------------

/// 把一个**快照**包成迭代器：**反转**后存进列表。
///
/// ⚠️ **为什么要反转**（R6.1 修，R6.0 量出来的）：迭代器的列表是「每次取一个、
/// 取完就弹」的，而**从头部弹（`Vec::remove(0)`）是 O(n)** —— 整趟遍历就是
/// **O(n²)**。实测：n = 2500/5000/10000/20000 → 35 / 151 / 636 / 2499 ms，
/// **规模翻倍、耗时 ×4**，2 万次空循环要 2.5 秒（对照：同一份基准里 `当` 循环
/// 是 7.1x，说明不是「循环都慢」，就是这一处）。
///
/// 反转之后 `pop()` 从头到尾**每步 O(1)**，而弹出的顺序**与原顺序完全一致**。
/// 安全性：这个列表是 `GET_ITER` 造出来的**私有快照**，除了 `FOR_ITER` 与
/// 循环的清理路径（`POP_TOP`）**没有任何人看它** —— 所以「里面是反的」
/// 不可能被观察到。
fn reversed_iter(items: Vec<Val>) -> Val {
    let mut v = items;
    v.reverse();
    list_new(v)
}

pub(crate) fn make_iterator(obj: Val) -> Result<Val, JishiError> {
    // 迭代器 = 「快照列表 + 从**尾部**弹」。
    //
    // 关键：**必须做快照拷贝**。以前列表是值类型，`Val::List(l)` 天然就是
    // 独立副本，所以「遍历不消耗原列表」是白捡的；换成共享容器后如果直接把
    // `l` 递出去，`遍历 x 在 a` 会把 `a` 逐元素搬空——那是错的。
    //
    // ⚠️ 顺序：`iter_next` 从**尾部**弹，所以这里必须**反转**（见 `reversed_iter`）。
    match obj {
        // ⚠️ **列表 → 活迭代器**（容器 + 下标），不是快照：与 Python 的列表
        // 迭代器一致（见 `Val::ListIter` 的注释）。集合 / 字典 / 文本仍走快照。
        Val::List(l) => Ok(Val::ListIter(Rc::new(RefCell::new(ListIter { list: l, idx: 0 })))),
        // ⚠️ 集合 / 字典：**快照 + 大小护栏**（改大小要报错，与 Python 一致）
        Val::Set(s) => {
            let items = s.borrow().to_items();
            let expect = items.len();
            Ok(Val::GuardedIter(Rc::new(RefCell::new(GuardedIter {
                items, idx: 0, src: Val::Set(s), expect }))))
        }
        // M214b：文本改**惰性**迭代（详见 `Val::StrIter`）。以前这里要
        // `collect::<Vec<_>>()` + `reversed_iter()` 整段 materialize。
        Val::Str(s) => Ok(Val::StrIter(Rc::new(RefCell::new(StrIter { s, byte: 0 })))),
        // 字节（M113）：**快照**就行 —— 字节本来就不可变，不存在
        // 「遍历中改大小」那种问题。逐个给整数 0-255。
        Val::Bytes(b) => Ok(reversed_iter(
            b.iter().map(|x| Val::Int(crate::jint::JInt::new(*x as i128))).collect())),
        Val::Dict(d) => {
            let items: Vec<Val> = d.borrow().iter().map(|(k, _)| k.clone()).collect();
            let expect = items.len();
            Ok(Val::GuardedIter(Rc::new(RefCell::new(GuardedIter {
                items, idx: 0, src: Val::Dict(d), expect }))))
        }
        // 文件是**惰性**迭代：真句柄不能快照（那等于整读进内存），
        // 所以迭代器就是文件自己，每次 next 读一行。
        Val::File(_) => Ok(obj),
        other => Err(err("类型错误",
            format!("「{}」不能遍历，遍历需要列表、文本、集合、字典或文件",
                    display(&other)))),
    }
}

/// 取容器的**当前大小**（集合 / 字典的护栏用；认不出的类型给 `None`）。
pub(crate) fn container_len(v: &Val) -> Option<usize> {
    match v {
        Val::Set(s) => Some(s.borrow().len()),
        Val::Dict(d) => Some(d.borrow().len()),
        // 字节是不可变的，没有「遍历中改大小」的问题，但大小还是要给
        // （`长度(字节)` 走的就是它）
        Val::Bytes(b) => Some(b.len()),
        _ => None,
    }
}

/// 取下一个元素：列表迭代器弹**尾**（快照是反转的，所以顺序正确、每步 O(1)），
/// 文件迭代器读一行。
pub(crate) fn iter_next(it: &mut Val) -> Result<Option<Val>, JishiError> {
    match it {
        // **活迭代器**：每步重新查当前长度（不是拿快照）——遍历中追加的元素会被
        // 看到、被删掉的不再看到，与 Python 的列表迭代器同一条规矩。
        // 顺带：`get(idx)` 是 O(1)，所以不会退回 R6.0 那个 `remove(0)` 的 O(n²)。
        Val::ListIter(st) => {
            let mut st = st.borrow_mut();
            let item = { st.list.borrow().get(st.idx).cloned() };
            match item {
                Some(v) => {
                    st.idx += 1;
                    Ok(Some(v))
                }
                None => Ok(None),
            }
        }
        // **带护栏**：每步核对原容器大小 —— 改了大小就报错（同一条文案，四执行器一致）
        Val::GuardedIter(st) => {
            let mut st = st.borrow_mut();
            if container_len(&st.src) != Some(st.expect) {
                return Err(err_coded_hint("运行期错误", "E2000",
                                          ITER_SIZE_CHANGED, ITER_SIZE_CHANGED_HINT.to_string()));
            }
            if st.idx < st.items.len() {
                let v = st.items[st.idx].clone();
                st.idx += 1;
                Ok(Some(v))
            } else {
                Ok(None)
            }
        }
        // 文本（M214b）：每次取一个字符，**O(1) 摊销**，不分配、不反转。
        //
        // ASCII 走**字节直读**（一次读 + 一次 8 字节写入）；非 ASCII 才解码。
        // 这一条分开写不是「过早优化」：遍历英文文本是基准里的大头，
        // `chars().next()` 的解码分支在 2 万次循环里是要花钱的。
        Val::StrIter(st) => {
            let mut st = st.borrow_mut();
            let i = st.byte;
            // 借用只在这个块里活着 —— 下面要改 `st.byte`（同一块 `RefCell`）
            let mut 段 = [0u8; 4];
            let mut n = 0usize;
            {
                let b = st.s.as_str().as_bytes();
                if i >= b.len() {
                    return Ok(None);
                }
                let x = b[i];
                if x < 0x80 {
                    st.byte = i + 1;
                    return Ok(Some(Val::Str(jstr::JStr::from_ascii(x))));
                }
                // 非 ASCII：按**首字节**判长度，直接拷那段字节。
                //
                // 以前是 `chars().next()` 解码出 `char`、再 `encode_utf8` 编回去 ——
                // 一个中文字符要走两遍 UTF-8 状态机；这里只判一个首字节。
                // 安全：`byte` 恒落在字符边界上（每次 += 上一段的长度），
                // 且 `s` 本身是合法 `&str` ⇒ 取出的那一段一定合法、不会越界。
                n = if x < 0xE0 { 2 } else if x < 0xF0 { 3 } else { 4 };
                段[..n].copy_from_slice(&b[i..i + n]);
            }
            st.byte = i + n;
            Ok(Some(Val::Str(jstr::JStr::from_utf8_prefix(&段[..n]))))
        }
        Val::List(l) => {
            // ⚠️ `pop()` 而不是 `remove(0)` —— 后者每次搬移整个 Vec（O(n)），
            // 整趟遍历 O(n²)。见 `reversed_iter` 的说明与实测数据。
            // （这一支现在只剩集合 / 字典 / 文本的快照迭代器在用。）
            Ok(l.borrow_mut().pop())
        }
        Val::File(f) => {
            let mut h = f.borrow_mut();
            h.check_read("遍历")?;
            Ok(h.read_line()?.map(|s| Val::Str(s.into())))
        }
        _ => Err(err("类型错误", "迭代器错误"))
    }
}

// ---------------------------------------------------------------------------
// 参数绑定
// ---------------------------------------------------------------------------

/// 绑定实参 → 局部槽 + 单元表。
///
/// **就地填** `locals` / `locals_set`（它们来自**帧池**，复用容量）；
/// **形参若是单元变量**（被闭包捕获），直接写进传进来的 `cells`。
///
/// ⚠️ 两处「每次调用都掏钱」的地方（R6 主体·函数调用，量出来一参调用比 C VM
/// 慢 350ns、三参慢 595ns/次）：
/// * 「参数下标 → 值」原来用 `HashMap<usize, Val>` —— 参数通常只有 1~3 个，
///   一次哈希表分配 + 每次 insert 的哈希纯属浪费 → 改成 `Vec<Option<Val>>`；
/// * 中间那个「按参数顺序的值表」`Vec<Val>` 也省掉了：单元表既然在手上，
///   就直接写（以前是返回 `values` 再由 `store_cells` 搬一遍）。
/// 内建类型的方法分发表（列表 / 字典 / 文本 / 集合 / 文件 / 精确小数）。
///
/// ⚠️ **这是自由函数、宿主参数是 `&mut dyn BuiltinHost`**（R6 主体 ④）：
/// 树遍历参考执行器也要用这张表（`列.追加(…)` 那种在它那边以前是「还没实现」）。
/// 表里只用到一个宿主能力（`call_value`，给 `映射` / `过滤` / `排序按` / `归约`
/// 回调用户函数），所以从 `impl VM` 里搬出来毫不费劲 ——
/// 而**方法语义仍然只有一份实现**（两边都调它）。
pub(crate) fn call_builtin_method(host: &mut dyn BuiltinHost, name: &str,
                                  receiver: Val, args: &[Val])
    -> Result<Val, JishiError> {
        match (receiver, name) {
            // -- 列表方法 --
            // 这里全部走 `borrow_mut()`：改的是共享容器本身，
            // 所以 `a.追加(3)` 之后原变量 `a` 也会变（M28 修的就是这个）。
            (Val::List(l), "追加") => { need_args(name, args, 1, 1)?; l.borrow_mut().push(args[0].clone()); Ok(Val::None_) }
            (Val::List(l), "插入") => {
                need_args(name, args, 2, 2)?;
                let i = as_int(&args[0])?;
                let mut l = l.borrow_mut();
                // ⚠️ Python 的 `list.insert(i, v)` 的**夹取规则**（R6.5）：
                // 负数先 `i + len`，再夹到 `[0, len]` —— 所以
                // `[1,2,3].插入(-1, 9)` 给 `[1, 2, 9, 3]`。
                // 以前这里是 `as_int(...) as usize` —— 负数直接变成巨大的 usize、
                // 再被 `min(len)` 夹到**末尾**，于是同一个程序在 Rust 上给
                // `[1, 2, 3, 9]`、在其它四个执行器上给 `[1, 2, 9, 3]`。
                let n = l.len() as i128;
                let at = if i < 0 { (n + i).max(0) } else { i.min(n) } as usize;
                l.insert(at, args[1].clone());
                Ok(Val::None_)
            }
            (Val::List(l), "弹出") => {
                need_args(name, args, 0, 1)?;
                let mut l = l.borrow_mut();
                // 文案照 Python 的 `_m_list_pop`：空列表与下标越界**是两回事**
                // （`[1].弹出(9)` 里列表并不空）。R6.2 起两边都分开并逐字对齐。
                if l.is_empty() {
                    return Err(err("值错误", "列表是空的，没有东西可以弹出"));
                }
                // 负下标先折算（R6.5）：`列.弹出(-1)` 弹最后一个
                let v = if args.is_empty() {
                    l.pop()
                } else {
                    let i = as_int(&args[0])?;
                    norm_index(i, l.len()).map(|j| l.remove(j))
                };
                v.ok_or_else(|| err("索引错误", INDEX_MSG))
            }
            (Val::List(l), "排序") => { need_args(name, args, 0, 0)?; l.borrow_mut().sort_by(|a, b| a.partial_cmp(b).unwrap_or(std::cmp::Ordering::Equal)); Ok(Val::None_) }
            (Val::List(l), "反转") => { need_args(name, args, 0, 0)?; l.borrow_mut().reverse(); Ok(Val::None_) }
            (Val::List(l), "清空") => { need_args(name, args, 0, 0)?; l.borrow_mut().clear(); Ok(Val::None_) }
            (Val::List(l), "索引") => { need_args(name, args, 1, 1)?; l.borrow().iter().position(|x| *x == args[0]).map(|i| Val::Int(crate::jint::JInt::new(i as i128))).ok_or_else(|| err("值错误", "找不到元素")) }
            (Val::List(l), "计数") => { need_args(name, args, 1, 1)?; Ok(Val::Int(crate::jint::JInt::new(l.borrow().iter().filter(|x| **x == args[0]).count() as i128))) }
            (Val::List(l), "包含") => { need_args(name, args, 1, 1)?; Ok(Val::Bool(l.borrow().contains(&args[0]))) }
            (Val::List(l), "移除") => {
                need_args(name, args, 1, 1)?;
                let mut l = l.borrow_mut();
                if let Some(pos) = l.iter().position(|x| *x == args[0]) { l.remove(pos); Ok(Val::None_) }
                else {
                    // 照 Python 的 `_m_list_remove`：**要说清是哪个元素**
                    // （「列表里没有这个元素」查起来得自己猜是哪一个）
                    Err(err("值错误",
                            format!("列表里没有「{}」，没法移除", display(&args[0]))))
                }
            }
            // -- 字典方法 --
            (Val::Dict(d), "获取") => {
                need_args(name, args, 1, 2)?;
                let dflt = if args.len() == 2 { args[1].clone() } else { Val::None_ };
                Ok(dict_get(&d.borrow(), &args[0]).unwrap_or(dflt))
            }
            (Val::Dict(d), "键") => { need_args(name, args, 0, 0)?; Ok(list_new(d.borrow().iter().map(|(k, _)| k.clone()).collect())) }
            (Val::Dict(d), "值") => { need_args(name, args, 0, 0)?; Ok(list_new(d.borrow().iter().map(|(_, v)| v.clone()).collect())) }
            // M376（新官网 G3）：`项目()` 给键值对列表 `[[键, 值], …]`，顺序与 `键()` 一致
            (Val::Dict(d), "项目") => {
                need_args(name, args, 0, 0)?;
                let pairs: Vec<Val> = d.borrow().iter()
                    .map(|(k, v)| list_new(vec![k.clone(), v.clone()]))
                    .collect();
                Ok(list_new(pairs))
            }
            (Val::Dict(d), "包含") => { need_args(name, args, 1, 1)?; Ok(Val::Bool(dict_contains(&d.borrow(), &args[0]))) }
            // M36 补：`更新` / `弹出` 此前在 Rust 宿主上**根本没实现**
            // （报「方法调用未实现」——是明确报错，但确实是漏的）
            (Val::Dict(d), "更新") => {
                need_args(name, args, 1, 1)?;
                match &args[0] {
                    Val::Dict(other) => {
                        let items = other.borrow().items.clone();
                        let mut cur = d.borrow_mut();
                        for (k, v) in items { dict_set(&mut cur, k, v); }
                        Ok(Val::None_)
                    }
                    other => Err(err("类型错误", format!(
                        "「更新」需要一个字典参数，但传了「{}」（{}）",
                        display(other), type_label(other)))),
                }
            }
            (Val::Dict(d), "合并") => {
                need_args(name, args, 1, 1)?;
                match &args[0] {
                    Val::Dict(other) => {
                        // 返回**新字典**：双方都不动（与就地改的「更新」分工清楚）
                        let mut merged = d.borrow().clone();
                        let items = other.borrow().items.clone();
                        for (k, v) in items { dict_set(&mut merged, k, v); }
                        Ok(Val::Dict(Rc::new(RefCell::new(merged))))
                    }
                    other => Err(err("类型错误", format!(
                        "「合并」需要一个字典参数，但传了「{}」（{}）",
                        display(other), type_label(other)))),
                }
            }
            (Val::Dict(d), "弹出") => {
                need_args(name, args, 1, 2)?;
                let mut cur = d.borrow_mut();
                if let Some(v) = dict_remove(&mut cur, &args[0]) {
                    Ok(v)
                } else if args.len() == 2 {
                    Ok(args[1].clone())
                } else {
                    Err(err("键错误", missing_key_msg(&args[0])))
                }
            }
            (Val::Dict(d), "清空") => { need_args(name, args, 0, 0)?; d.borrow_mut().clear(); Ok(Val::None_) }
            // -- 字符串方法 --
            (Val::Str(s), "大写") => { need_args(name, args, 0, 0)?; Ok(Val::Str(s.to_uppercase().into())) }
            (Val::Str(s), "小写") => { need_args(name, args, 0, 0)?; Ok(Val::Str(s.to_lowercase().into())) }
            (Val::Str(s), "去空白") => { need_args(name, args, 0, 0)?; Ok(Val::Str(s.trim().to_string().into())) }
            (Val::Str(s), "拆分") => {
                need_args(name, args, 0, 1)?;
                let sep = args.first().map(display).unwrap_or_default();
                Ok(list_new(s.split(&sep).map(|p| Val::Str(p.to_string().into())).collect()))
            }
            (Val::Str(s), "查找") => {
                // M54 补：以前 Rust 宿主**根本没有这个方法**（`文本` 少这一个，
                // 是 M53 靠四引擎对拍偶然撞见的 —— 方法漂移检测就是为此建的）。
                need_args(name, args, 1, 1)?;
                let needle = match &args[0] {
                    Val::Str(n) => n.clone(),
                    other => return Err(err("类型错误", format!(
                        "「查找」需要文本参数，得到了「{}」", type_label(other)))),
                };
                // ⚠️ `str::find` 给的是**字节**偏移，而基石/Python 的口径是
                // **字符**偏移（`"你好吗".查找("吗") == 2`）。含中文时两者不等，
                // 得把前缀的字符数出来。
                Ok(Val::Int(crate::jint::JInt::new(match s.find(needle.as_str()) {
                    Some(b) => s[..b].chars().count() as i128,
                    None => -1,
                })))
            }
            (Val::Str(s), "替换") => { need_args(name, args, 2, 2)?; let a = display(&args[0]); let b = display(&args[1]); Ok(Val::Str(s.replace(&a, &b).into())) }
            (Val::Str(s), "包含") => { need_args(name, args, 1, 1)?; Ok(Val::Bool(s.contains(&display(&args[0])))) }
            (Val::Str(s), "开头是") => { need_args(name, args, 1, 1)?; Ok(Val::Bool(s.starts_with(&display(&args[0])))) }
            (Val::Str(s), "结尾是") => { need_args(name, args, 1, 1)?; Ok(Val::Bool(s.ends_with(&display(&args[0])))) }
            (Val::Str(s), "转整数") => { need_args(name, args, 0, 0)?; s.parse::<i128>().map(|n| Val::Int(crate::jint::JInt::new(n))).map_err(|_| err("值错误", format!("「{s}」不能转成整数"))) }
            (Val::Str(s), "转小数") => { need_args(name, args, 0, 0)?; s.parse::<f64>().map(Val::Float).map_err(|_| err("值错误", "不能转成小数")) }
            // -- 列表高阶方法（数据流水线，M29）--
            (Val::List(l), "映射") => {
                need_args(name, args, 1, 1)?;
                let f = ensure_callable(&args[0], "映射")?;
                let snapshot: Vec<Val> = l.borrow().clone();
                let mut out = Vec::with_capacity(snapshot.len());
                for x in snapshot {
                    out.push(host.call_value(f.clone(), vec![x])?);
                }
                Ok(list_new(out))
            }
            (Val::List(l), "过滤") => {
                need_args(name, args, 1, 1)?;
                let f = ensure_callable(&args[0], "过滤")?;
                let snapshot: Vec<Val> = l.borrow().clone();
                let mut out = Vec::new();
                for x in snapshot {
                    let keep = host.call_value(f.clone(), vec![x.clone()])?;
                    if truthy(keep) { out.push(x); }
                }
                Ok(list_new(out))
            }
            (Val::List(l), "排序按") => {
                // M344（W10）：第二个参数 `降序` 可选（默认 假）—— 同名对齐 `表格.排序按(t, 列, 倒序)`；
                // 同向多键直接拼复合键 + 降序，不必再回退到逐次回调的 `排序按比较`。
                need_args(name, args, 1, 2)?;
                let 降序 = match args.get(1) {
                    None => false,
                    Some(Val::Bool(b)) => *b,
                    Some(other) => {
                        return Err(err(
                            "类型错误",
                            format!("「排序按」的「降序」要 真/假，但收到「{}」", type_label(other)),
                        ))
                    }
                };
                let f = ensure_callable(&args[0], "排序按")?;
                let snapshot: Vec<Val> = l.borrow().clone();
                let mut keyed: Vec<(Val, Val)> = Vec::with_capacity(snapshot.len());
                for x in snapshot {
                    let k = host.call_value(f.clone(), vec![x.clone()])?;
                    keyed.push((k, x));
                }
                // 键之间必须两两可比：混着数字和文本时 Python 会 TypeError，
                // 我们在这儿先报中文错，别用「相等」糊过去（那会悄悄给出错顺序）。
                // 只和第一个键比一遍即可（同类型键彼此可比，这是传递的）。
                if let Some(first) = keyed.first().map(|p| p.0.clone()) {
                    for (k, _) in &keyed {
                        if k.partial_cmp(&first).is_none() {
                            return Err(err("类型错误",
                                "「排序按」算出来的排序键没法互相比较"));
                        }
                    }
                }
                keyed.sort_by(|a, b| {
                    let ord = a.0.partial_cmp(&b.0).unwrap_or(std::cmp::Ordering::Equal);
                    if 降序 { ord.reverse() } else { ord }
                });
                Ok(list_new(keyed.into_iter().map(|(_, x)| x).collect()))
            }
            // M211：按**比较函数**排（多键排序）。`排序按` 是「算一个键再比」，
            // 想要「先按甲、甲相同再按乙」就只能拼一个复合键 —— 有了比较函数
            // 就照直写 `函数(左, 右)：如果 左[0] != 右[0]：返回 …`。
            (Val::List(l), "排序按比较") => {
                need_args(name, args, 1, 1)?;
                let f = ensure_callable(&args[0], "排序按比较")?;
                let snapshot: Vec<Val> = l.borrow().clone();
                // ⚠️ 借用分开：闭包独占 `host`，`snapshot` 已经不借 `l` 了
                let mut 比 = |a: &Val, b: &Val| -> Result<std::cmp::Ordering, JishiError> {
                    比较符号(&host.call_value(f.clone(), vec![a.clone(), b.clone()])?)
                };
                Ok(list_new(归并排序(snapshot, &mut 比)?))
            }
            // M297 / B10：`列表` 补 `切片` —— 口径与 `甲[起:止]` **完全一致**
            // （含负数下标、越界夹到边界）。做法是**直接构造一个切片对象走同一条
            // 取值路径**，而不是另写一份截取逻辑：同一个含义在语言里不该有两种算法。
            // M321：`列表.安全取(下标, 默认=空)` —— 与下标读同口径，越界给默认值
            (Val::List(l), "安全取") => {
                need_args(name, args, 1, 2)?;
                let default = if args.len() == 2 { args[1].clone() } else { Val::None_ };
                let idx = match &args[0] {
                    Val::Int(i) => i.get(),
                    other => {
                        let hint = "下标从 0 开始，负数从末尾数（-1 是最后一个）；越界时返回默认值";
                        return Err(err_with_hint(
                            "类型错误",
                            format!("「安全取」的下标要整数，但传了「{}」", type_label(other)),
                            hint.to_string()));
                    }
                };
                let l = l.borrow();
                let n = l.len() as i128;
                let j = if idx < 0 { idx + n } else { idx };
                if j >= 0 && j < n {
                    Ok(l[j as usize].clone())
                } else {
                    Ok(default)
                }
            }
            (Val::List(l), "切片") => {
                need_args(name, args, 0, 2)?;
                let 数 = |v: &Val| -> Result<Option<i128>, JishiError> {
                    match v {
                        Val::None_ => Ok(None),
                        Val::Int(i) => Ok(Some(i.get())),
                        other => Err(err("类型错误", format!(
                            "「切片」的起点/止点要整数（不写到末尾就写 `空`），但收到「{}」",
                            display(other)))),
                    }
                };
                let start = match args.first() { Some(v) => 数(v)?, None => None };
                let stop = match args.get(1) { Some(v) => 数(v)?, None => None };
                let sl = Val::Slice(Rc::new(SliceVal { start, stop, step: None }));
                get_item(Val::List(l.clone()), sl)
            }
            (Val::List(l), "归约") => {
                need_args(name, args, 2, 2)?;
                let f = ensure_callable(&args[0], "归约")?;
                let mut acc = args[1].clone();
                let snapshot: Vec<Val> = l.borrow().clone();
                for x in snapshot {
                    acc = host.call_value(f.clone(), vec![acc, x])?;
                }
                Ok(acc)
            }
            // -- 集合方法（M29）--
            // 与列表一样，改的是共享容器本身；`并集` 等返回**新**集合。
            (Val::Set(s), "添加") => { need_args(name, args, 1, 1)?; s.borrow_mut().push(args[0].clone())?; Ok(Val::None_) }
            (Val::Set(s), "移除") => {
                need_args(name, args, 1, 1)?;
                if s.borrow_mut().remove(&args[0]) {
                    Ok(Val::None_)
                } else {
                    Err(err("值错误",
                        format!("集合里没有「{}」，没法移除", display(&args[0]))))
                }
            }
            (Val::Set(s), "丢弃") => {
                need_args(name, args, 1, 1)?;
                s.borrow_mut().remove(&args[0]);
                Ok(Val::None_)
            }
            (Val::Set(s), "包含") => { need_args(name, args, 1, 1)?; Ok(Val::Bool(s.borrow().contains(&args[0]))) }
            (Val::Set(s), "并集") => {
                need_args(name, args, 1, 1)?;
                let other = as_iterable(&args[0], "「并集」的另一个集合")?;
                let mut v = s.borrow().to_items(); v.extend(other); set_new(v)
            }
            (Val::Set(s), "交集") => {
                need_args(name, args, 1, 1)?;
                let other = as_iterable(&args[0], "「交集」的另一个集合")?;
                let look = Lookup::build(&other);
                let v: Vec<Val> = s.borrow().iter().filter(|x| look.contains(x)).cloned().collect();
                set_new(v)
            }
            (Val::Set(s), "差集") => {
                need_args(name, args, 1, 1)?;
                let other = as_iterable(&args[0], "「差集」的另一个集合")?;
                let look = Lookup::build(&other);
                let v: Vec<Val> = s.borrow().iter().filter(|x| !look.contains(x)).cloned().collect();
                set_new(v)
            }
            (Val::Set(s), "对称差") => {
                need_args(name, args, 1, 1)?;
                let other = as_iterable(&args[0], "「对称差」的另一个集合")?;
                let look = Lookup::build(&other);
                let a: Vec<Val> = s.borrow().iter().filter(|x| !look.contains(x)).cloned().collect();
                let b: Vec<Val> = other.iter().filter(|x| !s.borrow().contains(x)).cloned().collect();
                let mut v = a; v.extend(b); set_new(v)
            }
            (Val::Set(s), "清空") => { need_args(name, args, 0, 0)?; s.borrow_mut().clear(); Ok(Val::None_) }
            (Val::Set(s), "转列表") => { need_args(name, args, 0, 0)?; Ok(list_new(s.borrow().to_items())) }
            (Val::Set(s), "复制") => { need_args(name, args, 0, 0)?; set_new(s.borrow().to_items()) }
            // -- 文件方法（M29）--
            (Val::File(f), _) => file_call(&name, f, args),
            // -- 宿主对象的方法（M165d）：方法表在对象自己身上 --
            (Val::Native(o), _) => native_call(&name, o, host, args),
            // -- 精确小数方法（M29）--
            (Val::Dec(d), _) => dec_call(&name, &d, args),
            // -- 枚举变体的「改」（M368；命名参数走 VM CALL 的分支）--
            (Val::Variant(v), "改") => variant_update(&v, args, &[], &[], 0, 0),
            _ => Err(err("类型错误", format!("「{name}」方法调用未实现"))),
        }
    }

/// M211：`排序按比较` 的比较函数返回值 → 顺序。
///
/// 约定与 C 的 `qsort` / Python 的 `cmp_to_key` 一致：**负数 = 甲排在前、
/// 0 = 平（保持原来的先后）、正数 = 乙排在前**。
///
/// 🔴 **布尔明确拒绝**。`函数(甲, 乙)：甲 < 乙` 看着很自然，但真假会被当 0/1 用，
/// 「1」读成「甲更大」—— 用户想说的「甲在前」正好反过来，**而且排得出来、
/// 不报错**。静默反序比报错难查得多（M211 取舍，见 D117）。
fn 比较符号(v: &Val) -> Result<std::cmp::Ordering, JishiError> {
    match v {
        Val::Int(i) => Ok(i.get().cmp(&0)),
        Val::Dec(d) => Ok(d.cmp(&Dec::zero())),
        Val::Float(f) => {
            if f.is_nan() {
                return Err(err("值错误",
                    "「排序按比较」的比较函数返回了 NaN —— 排不出顺序"));
            }
            Ok(if *f < 0.0 { std::cmp::Ordering::Less }
               else if *f > 0.0 { std::cmp::Ordering::Greater }
               else { std::cmp::Ordering::Equal })
        }
        other => Err(err("类型错误", format!(
            "「排序按比较」的比较函数要返回一个数（负数排前面、0 相等、正数排后面），\
             实际返回了「{}」", type_label(other)))),
    }
}

/// M211：**稳定**归并排序，比较函数可能报错。
///
/// 为什么不用 `slice::sort_by`：它的闭包返回值必须能当 `Ordering`，错误只能
/// 塞进外层 `Option` 假装「相等」继续排 —— 那样**出错之后用户函数还会被叫**
/// （有副作用时行为不可预期），而且是排完才知道出错。
///
/// 稳定性：相等时**先取左半**，平局的先后与原列表一致（`排序按` 也是稳定的，
/// 多键排序就靠这条兜底）。
fn 归并排序(项: Vec<Val>,
            比: &mut dyn FnMut(&Val, &Val) -> Result<std::cmp::Ordering, JishiError>)
    -> Result<Vec<Val>, JishiError> {
    let n = 项.len();
    if n <= 1 { return Ok(项); }
    // ⚠️ `split_off(k)` 返回的是 **[k, len) 那一段**，自己留下 **[0, k)**。
    // M211 第一次写时把返回值当成了前半 —— 平局的项整段倒序，而「按主键排」
    // 看着完全正常，只有多键 / 全平局才露出来。
    let mut 头 = 项;
    let 尾 = 头.split_off(n / 2);
    let 头 = 归并排序(头, 比)?;
    let 尾 = 归并排序(尾, 比)?;

    let mut 出 = Vec::with_capacity(n);
    let (mut i, mut j) = (0usize, 0usize);
    while i < 头.len() && j < 尾.len() {
        // 先问「后面那个要不要排到前面那个之前」：相等时答案是否 ⇒ 取前面（稳定）
        if 比(&尾[j], &头[i])? == std::cmp::Ordering::Less {
            出.push(尾[j].clone());
            j += 1;
        } else {
            出.push(头[i].clone());
            i += 1;
        }
    }
    出.extend_from_slice(&头[i..]);
    出.extend_from_slice(&尾[j..]);
    Ok(出)
}

/// 二分查找的两个内建（M211）共用的那一段：在 `[起点, 终点)` 里找**左边界**。
///
/// 返回「不小于目标的第一项」的下标（`bisect_left` 语义）；空区间就是 `起点`。
/// 元素不可比（`[1]` 里找 `"a"`）报「不能比较」—— 与 `<` 运算符同一句话。
fn 二分左界(项: &[Val], 目标: &Val, 起点: usize, 终点: usize)
    -> Result<usize, JishiError> {
    let (mut lo, mut hi) = (起点, 终点);
    while lo < hi {
        let mid = lo + (hi - lo) / 2;
        let ord = 项[mid].partial_cmp(目标)
            .ok_or_else(|| err("类型错误", cmp_type_msg(&项[mid], 目标)))?;
        if ord == std::cmp::Ordering::Less { lo = mid + 1; } else { hi = mid; }
    }
    Ok(lo)
}

/// 把 `二分查找` / `二分插入点` 的实参摊成 `(列表, 目标, 起点, 终点, 键)`。
///
/// 全在第 4 个参数都给了才算「给了终点」—— `空` 也算没给（`终点=空` 是默认值）。
/// 📌 M228（N5）：第 5 个参数 `键` 是**取键函数**（`键(元素)` → 可比较的值），
/// 列表必须按**这个键**升序。不写就是拿元素本身比（老行为）。
/// M240 / W7：`二分查找` / `二分插入点` 的第 5 参是**取键函数**（收 1 个元素），
/// 但清单里常被写成「比较函数」⇒ 用户传 `比较(a, b)`，报的是
/// 「函数「比较」缺少参数：b」，看着像函数自己缺参数。这里把话说在前面。
///
/// ⚠️ 文案与 `oracle/jishi/runtime.py::_二分参数` **逐字一致**（四执行器对拍）。
fn 检查取键函数(name: &str, 键: Option<&Val>, vm: &mut dyn BuiltinHost)
    -> Result<(), JishiError> {
    let Some(k) = 键 else { return Ok(()) };
    let Some(n) = vm.函数形参数(k) else { return Ok(()) };
    if n == 1 {
        return Ok(());
    }
    Err(err_with_hint(
        "类型错误",
        format!("「{name}」的第 5 个参数「键」要的是**取键函数**（收 1 个元素、\
                 返回可比较的值），不是比较器 —— 给的函数有 {n} 个形参"),
        "按某个字段查，写 `键 = 函数(元素)：返回 元素[\"字段\"]`；\
         要比较两个值那是排序比较器，这里用不上".into(),
    ))
}

fn 二分参数(name: &str, args: &[Val])
    -> Result<(JList, Val, usize, usize, Option<Val>), JishiError> {
    if args.len() < 2 || args.len() > 5 {
        return Err(err("类型错误", format!(
            "「{name}」需要 2 到 5 个参数\
             （有序列表, 目标, 起点=0, 终点=空, 键=空），实际给了 {} 个", args.len())));
    }
    let l = match &args[0] {
        Val::List(l) => l.clone(),
        other => return Err(err("类型错误", format!(
            "「{name}」的第一个参数要是有序列表，得到了「{}」", type_label(other)))),
    };
    let n = l.borrow().len() as i128;
    // 起点/终点按 Python `bisect` 的口径：负数**从末尾算**，再夹到 `[0, n]`
    // ⚠️ 不用 `as_int`：它对布尔报「需要整数」，而这里要说清是**哪个参数**该是整数
    let 夹 = |v: &Val| -> Result<usize, JishiError> {
        let i = match v {
            Val::Int(i) => i.get(),
            other => return Err(err("类型错误", format!(
                "「{name}」的起点 / 终点要是整数，得到了「{}」", type_label(other)))),
        };
        let x = if i < 0 { n + i } else { i };
        Ok(x.max(0).min(n) as usize)
    };
    let 起 = match args.get(2) { Some(v) => 夹(v)?, None => 0 };
    let 终 = match args.get(3) {
        Some(Val::None_) | None => n as usize,
        Some(v) => 夹(v)?,
    };
    // M228（N5）：第 5 个参数是取键函数；`空` = 没给（与「终点=空」同一个口径）
    let 键 = match args.get(4) {
        Some(Val::None_) | None => None,
        Some(v) => Some(v.clone()),
    };
    Ok((l, args[1].clone(), 起, 终, 键))
}

/// 带「键函数」的二分左界（M228 / N5）。
///
/// 🔴 **每次比较都短借用列表**（`l.borrow()[mid].clone()`），不是整段借：
/// 键函数是**用户代码**，它完全可能在过程中改这个列表 —— 长借用会让它撞
/// `RefCell` 重入（panic）。短借用只付一次 `Val` 克隆（24 字节 + 引用计数）。
fn 二分左界带键(
    l: &JList,
    目标键: &Val,
    起点: usize,
    终点: usize,
    键: &Val,
    vm: &mut dyn BuiltinHost,
) -> Result<usize, JishiError> {
    // 目标的键由**调用方**算一次传进来（二分里目标不变，算两遍纯浪费）
    let (mut lo, mut hi) = (起点, 终点);
    while lo < hi {
        let mid = lo + (hi - lo) / 2;
        let 元素 = { l.borrow()[mid].clone() };
        let 键值 = vm.call_value(键.clone(), vec![元素])?;
        let ord = 键值
            .partial_cmp(目标键)
            .ok_or_else(|| err("类型错误", cmp_type_msg(&键值, 目标键)))?;
        if ord == std::cmp::Ordering::Less {
            lo = mid + 1;
        } else {
            hi = mid;
        }
    }
    Ok(lo)
}

/// 形参绑定里**与执行器无关**的那一半：把实参 + 关键字实参排到形参位置上，
/// 该报的错（个数太多 / 缺少 / 不认识的关键字）都在这里报。
///
/// 返回与 `params` 等长的 `Vec<Option<Val>>`（`None` = 这个形参没拿到值）。
///
/// 📌 抽出来的理由：**报错文案必须只有一份**。树遍历参考执行器（`walk.rs`）
/// 也要绑形参，而「函数「f」需要 2 个参数，但传了 3 个」这句话两边各写一遍
/// 迟早会漂 —— 而用户看到的就是这句话。
pub(crate) fn bind_params(name: &str, params: &[String], param_kind: &[i64],
                          defaults: Option<&[Val]>, args: &[Val],
                          knames: &[String], kwvals: &[Val])
    -> Result<Vec<Option<Val>>, JishiError> {
    let mut buf = Vec::new();
    bind_params_into(&mut buf, name, params, param_kind, defaults, args, knames, kwvals)?;
    Ok(buf)
}

/// 与 `bind_params` **同语义**，但把结果填进调用方给的缓冲（M163）。
///
/// ## 为什么要多这一个
///
/// `bind_params` 每次都 `vec![None; nparams]` —— **一次函数调用一次堆分配**，
/// 哪怕函数只有一个参数、哪怕一个默认值都没用到。Rust VM 的帧池里常备一块
/// `bind_buf` 之后，常见路径（无命名参数、个数对得上）**一次调用零分配**。
///
/// 📌 改动前实测：一次基石函数调用约 **400 ns**，而纯循环迭代只要 98 ns；
/// CPython 的一次调用约 50~80 ns。这 400 ns 里「一次 Vec 分配」是能直接指认的一笔。
///
/// ⚠️ 语义必须与 `bind_params` **逐字相同** —— 树遍历 / Python VM / C VM 都按同一套
/// 规矩绑参数（缺参数、多参数、命名参数、默认值、`*参数` / `**选项`）。
/// 这里只是换个**存放的地方**，任何判断都不许改。
pub(crate) fn bind_params_into(buf: &mut Vec<Option<Val>>, name: &str, params: &[String],
                               param_kind: &[i64], defaults: Option<&[Val]>, args: &[Val],
                               knames: &[String], kwvals: &[Val])
    -> Result<(), JishiError> {
    let nparams = params.len();
    // 形参种类（M25）：0=普通 1=*参数 2=**选项
    let star_pos = param_kind.iter().position(|k| *k == 1);
    let dstar_pos = param_kind.iter().position(|k| *k == 2);
    // 能吃普通位置实参的个数 = *参数 之前的那些
    let npos = star_pos.or(dstar_pos).unwrap_or(nparams);

    if args.len() > npos && star_pos.is_none() {
        return Err(err("类型错误",
            format!("函数「{name}」需要 {npos} 个参数，但传了 {} 个",
                    args.len() + knames.len())));
    }

    // 🔴 M163：复用缓冲，**不分配**（`clear` + `resize` 在容量够时是纯写入）
    buf.clear();
    buf.resize(nparams, None);
    for (i, a) in args.iter().enumerate() {
        if i < npos { buf[i] = Some(a.clone()); }
    }
    if let Some(sp) = star_pos {
        buf[sp] = Some(list_new(args[npos.min(args.len())..].to_vec()));
    }
    // 未匹配的关键字收进 **选项
    let mut extra: Vec<(Val, Val)> = Vec::new();
    for (k, v) in knames.iter().zip(kwvals.iter()) {
        if let Some(pi) = params[..npos].iter().position(|p| p == k) {
            buf[pi] = Some(v.clone());
        } else if let Some(dp) = dstar_pos {
            extra.push((Val::Str(k.clone().into()), v.clone()));
        } else {
            // 照 Python 的 `vm._bind_args`：要说清是**哪个函数**、以及
            // **它有哪些参数**（只报「没有参数」等于让用户去翻定义）。
            return Err(err_with_hint(
                "类型错误",
                format!("函数「{name}」没有叫「{k}」的参数"),
                format!("它的参数是：{}", params.join("、"))));
        }
    }
    if let Some(dp) = dstar_pos {
        buf[dp] = Some(dict_new(extra));
    }
    if let Some(d) = defaults {
        // `defaults` 是**紧凑尾部**（只有写了默认值的那些）—— 尾部
        // `d.len()` 个「普通参数」有默认值，按下标折算。
        // 🔴 **不能**写成「`!matches!(dv, Val::None_)` 才补」：默认值本身
        // 可能就是 `空`（= `Val::None_`），那样会被当成「没有默认值」
        // 而误报缺少参数（2026-10-11 修）。
        let first_def = npos.saturating_sub(d.len());
        for (k, dv) in d.iter().enumerate() {
            let i = first_def + k;
            if i < npos && buf[i].is_none() {
                buf[i] = Some(dv.clone());
            }
        }
    }
    let missing: Vec<&str> = params[..npos].iter().enumerate()
        .filter(|(i, _)| buf[*i].is_none()).map(|(_, p)| p.as_str()).collect();
    if !missing.is_empty() {
        return Err(err("类型错误", format!("函数「{name}」缺少参数：{}", missing.join("、"))));
    }
    Ok(())
}

fn bind_args(code: &Code, args: &[Val], knames: &[String], kwvals: &[Val],
             defaults: Option<&[Val]>, cells: &mut [JCell],
             locals: &mut Vec<Val>, locals_set: &mut Vec<bool>,
             bind_buf: &mut Vec<Option<Val>>)
    -> Result<(), JishiError> {
    // 绑定的**判断**在共用的 `bind_params_into` 里（树遍历也走 `bind_params`，
    // 两者语义逐字相同）；这里只管「把结果放进本执行器的存储」：单元表 + 局部槽。
    // 🔴 M163：结果填进**帧自带的缓冲**，不再每次 `vec![None; n]` 分配。
    bind_params_into(bind_buf, &code.name, &code.params, &code.param_kind,
                     defaults, args, knames, kwvals)?;
    // ⚠️ **就地填**（不再返回新 Vec）：这两个 Vec 来自帧池，容量通常够用 ——
    // `clear` + `resize` 不会重新分配。`locals_set` 必须**全部重置成 false**，
    // 否则会「读到上一帧的残留值」（比报错难查一百倍）。
    locals.clear();
    locals.resize(code.nlocals, Val::None_);
    locals_set.clear();
    locals_set.resize(code.nlocals, false);
    for i in 0..code.params.len() {
        let Some(v) = bind_buf[i].take() else { continue };
        let ci = code.param_cell[i];
        if ci >= 0 {
            // 改**单元里的值**（不是换掉单元）：形参若是单元变量（被闭包捕获），
            // 换掉单元就等于闭包看不见这次赋值了（M54）。
            let mut c = cells[ci as usize].borrow_mut();
            c.value = v.clone();
            c.set = true;
        }
        let slot = code.param_local[i];
        if slot >= 0 {
            locals[slot as usize] = v;
            locals_set[slot as usize] = true;
        }
    }
    Ok(())
}

/// 单元号 → 名字（布局是 `[cellvars… , freevars…]`，与 Python 侧
/// `VM._cell_name` / Node 侧 `_cellName` 逐条对齐）。
fn cell_name(code: &Code, idx: usize) -> String {
    if idx < code.cellvars.len() {
        return code.cellvars[idx].clone();
    }
    let j = idx - code.cellvars.len();
    if j < code.freevars.len() {
        return code.freevars[j].clone();
    }
    format!("?单元{idx}")
}

/// 值的全序比较（排序、`最大`/`最小`、`<` 这类都用它）。
///
/// **列表按字典序**逐项比（Python 的 `[1,2] < [1,3]` 就是这个规则）——
/// 这一支以前是漏的：`partial_cmp` 对列表返回 `None`，而 `列表.排序`
/// 把 `None` 当成「相等」，于是**排序静默失效**（`排名.排序()` 后顺序不变，
/// 谁也没发现，直到拿真实项目跑端到端才撞出来，M33）。
fn try_cmp_vals(a: &Val, b: &Val) -> Option<std::cmp::Ordering> {
    use std::cmp::Ordering;
    match (a, b) {
        (Val::None_, Val::None_) => Some(Ordering::Equal),
        (Val::Bool(x), Val::Bool(y)) => Some(x.cmp(y)),
        // 布尔在 Python 里就是整数（`真 == 1`），排序也要按数值
        (Val::Bool(x), Val::Int(y)) | (Val::Int(y), Val::Bool(x)) => {
            Some((*x as i128).cmp(&y.get()))
        }
        (Val::Int(x), Val::Int(y)) => Some(x.cmp(y)),
        (Val::Int(x), Val::Float(y)) => (x.get() as f64).partial_cmp(y),
        (Val::Float(x), Val::Int(y)) => x.partial_cmp(&(y.get() as f64)),
        (Val::Float(x), Val::Float(y)) => x.partial_cmp(y),
        (Val::Str(x), Val::Str(y)) => Some(x.cmp(y)),
        // 字节之间按**字典序**比（M113，与 Python 的 bytes 一致）；
        // 与其它类型混着比会落到 `_` 分支 → None → 调用方报「不能比较」
        (Val::Bytes(x), Val::Bytes(y)) => Some(x.cmp(y)),
        // 精确小数参加排序/最值：先转十进制再比（对齐 Python 侧
        // `JishiDecimal.__lt__` 等，让 `最大`/`列表.排序` 能用）
        (Val::Dec(x), Val::Dec(y)) => Some(x.cmp(y)),
        (Val::Dec(x), b) => to_dec(b).ok().map(|d| x.cmp(&d)),
        (a, Val::Dec(y)) => to_dec(a).ok().map(|d| d.cmp(y)),
        (Val::Date(x), Val::Date(y)) => Some(x.to_display().cmp(&y.to_display())),
        (Val::List(x), Val::List(y)) => {
            let (x, y) = (x.borrow(), y.borrow());
            for (p, q) in x.iter().zip(y.iter()) {
                match try_cmp_vals(p, q)? {
                    Ordering::Equal => continue,
                    ord => return Some(ord),
                }
            }
            Some(x.len().cmp(&y.len()))
        }
        // 其它组合：能判相等就给 Equal，否则「不可比」（Python 此时会抛
        // TypeError，调用方按原来的方式报错）
        _ => {
            if a == b {
                Some(Ordering::Equal)
            } else {
                None
            }
        }
    }
}

impl PartialOrd for Val {
    fn partial_cmp(&self, other: &Self) -> Option<std::cmp::Ordering> {
        try_cmp_vals(self, other)
    }
}

// ---------------------------------------------------------------------------
// 加载 JSON 字节码
// ---------------------------------------------------------------------------

/// 跑**树遍历参考执行器**：吃 **AST JSON 文本**（`conformance.py emit --stage ast`
/// 的产物）。
///
/// ⚠️ 它与字节码 VM 是**两个独立实现**，跑同一段源码必须一致 —— 差异就是
/// 「编译器 / 字节码生成」的问题（字节码 VM 自己抓不出来）。
/// 进度与边界见 `walk.rs` 的文档注释（未实现的节点**明确报错**，不静默给错值）。
///
/// 返回 `(输出, 报错渲染)`。
///
/// ⚠️ 为什么返回元组而不是 `Result`：**报错时也要把出错前已经打印的东西带回来**。
/// 字节码 VM 在 R6.2 就统一了「出错前写进输出流的内容要吐出来」，参考执行器
/// 必须一致 —— 否则互拍工具会把「少了半截输出」当成不一致（D68 §四第 ⑥ 步
/// 「报错渲染对齐」之前，这里先把输出这一半对齐）。
/// `source_path`：**源文件的路径**（可选）。树遍历的输入是 AST JSON、里面没有
/// 源码，报错渲染要打「源码行 + `^`」就得从外面给这个路径；给 `None` 时退回
/// 「没有源码行」（位置行照打，与字节码 VM 读不到源文件同一口径）。
/// JIT 端到端自检（M184）：写一条「返回 42」的机器码再真调用一次。
///
/// 判据拿它当「这台机器的 JIT 环境通不通」的唯一一句话（见 `jit::自检`）。
#[cfg(feature = "jit")]
pub fn jit_selftest() -> Result<i64, String> {
    crate::jit::自检()
}

/// M351：IR 自检（`--ir-selftest`）。
pub fn ir_自检() -> Result<String, String> {
    crate::ir::自检()
}

/// M352：反馈档案自检（`--feedback-selftest`）。
pub fn feedback_自检() -> Result<String, String> {
    crate::feedback::自检()
}

/// M353：Tier 1 自检（`--tier1-selftest`）。
pub fn tier1_自检() -> Result<String, String> {
    crate::codegen::自检()
}

#[cfg(not(feature = "jit"))]
pub fn jit_selftest() -> Result<i64, String> {
    Err("这个构建没有编进 JIT（`jit` 特性是关的）".to_string())
}

pub fn run_walk(ast_text: &str, source_path: Option<&str>) -> Result<String, (String, String)> {
    let ast = match json::parse(ast_text) {
        Ok(a) => a,
        Err(e) => return Err((String::new(), format!("AST JSON 解析失败：{e}"))),
    };
    // M202b：**先展开基石库层**再走。树遍历与字节码 VM 要比的是「同一个程序」，
    // 而 `.jsh` 标准库是编译期展开进主程序的（`数据库` 整份就是这种）。
    // 不展开的话，走 `导入 数据库` 会到运行期才发现「没有这个标准库模块」。
    let ast = match json_to_ast_node(&ast) {
        Some(node) => match jishi_frontend::jishilib::expand_embedded(
            &node,
            crate::内嵌库模块(),
            source_path.unwrap_or("<AST>"),
        ) {
            expanded => ast_node_to_json(&expanded),
        },
        None => ast,
    };
    let mut w = walk::Walker::new();
    // M155：`打印(e)` 的位置框要印文件名 —— 树遍历的输入里没有它，从入口传进去。
    w.set_filename(source_path.unwrap_or("<AST>"));
    match w.run(&ast) {
        // 成功路径：程序自己没往错误流写东西（`测试.汇总` 有失败就会抛），
        // 所以这里只回 stdout。
        Ok(()) => Ok(w.output),
        // ⚠️ **报错渲染与字节码 VM 的 `render_error` 共用同一份**（`render_error_with`）
        // —— 源码行 / `^` / 调用链 / 提示，一处都不会漂。这是 D68 §四第 ⑥ 步。
        Err(e) => {
            let rendered = match source_path {
                Some(path) => render_error_with(&e, path, &|line| {
                    // 与 `Module::source_line` 同一口径：按需从磁盘读那一行，读不到给 None。
                    std::fs::read_to_string(path).ok().and_then(|text| {
                        text.lines().nth((line - 1) as usize).map(str::to_string)
                    })
                }),
                None => render_error_with(&e, "<AST>", &|_| None),
            };
            // 错误流缓冲（`测试.汇总` 的失败明细）**排在报错块前面** ——
            // 与 Python 侧的 stderr 内容顺序一致（先 ✗ 明细、再错误块）。
            Err((w.output, format!("{}{}", w.output_err, rendered)))
        }
    }
}

/// 源码 → **字节码 JSON**（M251 嵌入层用）。
///
/// 与 `run::main_cli` 里那条路**同一套步骤**（解析 → 本地包展开 → 编译 →
/// 作用域检查 → 序列化），只是：
/// ① 不做 CLI 那堆选项分派；② **错误直接渲染成文本**（嵌入层只需要一串字）。
///
/// ⚠️ 为什么不复用 `main_cli`：那个是「读文件 / 解析 argv / 打印到 stdout /
/// 返回退出码」的完整语义 —— 嵌入层要的是「给一段字符串，拿一段字节码」，
/// 中间任何一步走 CLI 的路径都会把输出漏到宿主的标准流里。
pub fn 编译到字节码(源: &str, 名: &str) -> Result<String, String> {
    let prog = match jishi_frontend::parser::parse(源, 名) {
        Ok(p) => p,
        Err(e) => {
            let je = crate::sandbox::parse_err_to_jishi(&e);
            return Err(crate::render_error_with(&je, 名, &|n| {
                源.replace("\r\n", "\n")
                    .replace('\r', "\n")
                    .split('\n')
                    .nth((n - 1).max(0) as usize)
                    .map(|s| s.to_string())
            }));
        }
    };
    // 🔴 **M296 / B2**：函数里漏写 `令` —— 编译前先查（在展开之前，与 CLI 同序）
    if let Some(e) = crate::run::漏写令(&prog) {
        return Err(crate::render_error_with(&e, 名, &|n| {
            源.replace("\r\n", "\n")
                .replace('\r', "\n")
                .split('\n')
                .nth((n - 1).max(0) as usize)
                .map(|s| s.to_string())
        }));
    }
    // M145：本地包在编译期展开（与 CLI 同序）
    let prog = crate::localpkg::expand(&prog, 名).map_err(|e| {
        crate::render_error_with(&e, 名, &|n| {
            源.split('\n').nth((n - 1).max(0) as usize).map(|s| s.to_string())
        })
    })?;
    let module = jishi_frontend::compiler::compile_program_embedded(
        &prog, 名, crate::内嵌库模块());
    // M231：编译期错误（块外读块里的名字）—— 与 CLI 同一句文案、同一个 hint
    if let Some((错名, 行, 列)) = module.errors.first() {
        let 名们 = crate::run::顶层名字们(&prog);
        let e = JishiError {
            type_name: "找不到这个名字".to_string(),
            code: Some("E0301".to_string()),
            message: format!("找不到名字「{错名}」"),
            hint: Some(format!(
                "「{错名}」是在**块里**（循环体 / 如果分支 / 尝试体…）`令` 的 —— \
它只在那个块里有效（M231 块级作用域）。要在块外用它，就在块**之前**先 \
`令 {错名} = …` 声明一下{}",
                后续 = crate::run::名字清单hint(&名们)
            )),
            line: Some(*行),
            col: Some(*列),
            underline: None,
            fix: None,
            trace: Vec::new(),
            file: None,
            cause: None,
        };
        return Err(crate::render_error_with(&e, 名, &|n| {
            源.split('\n').nth((n - 1).max(0) as usize).map(|s| s.to_string())
        }));
    }
    Ok(jishi_frontend::serialize::dump_json(&module))
}

/// M359：**前端 `Module` 直接装进 VM**（不再 JSON 序列化→再解析一圈）。
///
/// 以前 CLI 正常跑一步是 `compile_program_embedded` → `dump_json`（几百 KB~几 MB
/// 文本）→ `解析字节码`（自己写的 JSON 解析器重建整张表）→ VM；这一步在
/// 「重复源码块」的基准里占总耗时 20~40%。这里按与 `解析字节码` 同一份结构
/// 自检直接拷贝，字节码 JSON / JBC 的装载路径仍保留给 `--load-bytecode` / 工具。
pub(crate) fn 模块从后端(m: &jishi_frontend::compiler::Module) -> Result<Module, String> {
    use jishi_frontend::compiler::Const as C;
    let mut consts = Vec::with_capacity(m.consts.len());
    for c in &m.consts {
        let v = match c {
            C::None => Val::None_,
            C::Bool(b) => Val::Bool(*b),
            C::Int(i) => Val::Int(crate::jint::JInt::new(*i as i128)),
            C::Big(raw) => Val::Int(crate::jint::JInt::new(
                raw.parse::<i128>().map_err(|_| format!(
                    "整数常量超出范围（Rust 宿主支持到 i128）：{raw}"))?)),
            C::Float(f) => Val::Float(*f),
            C::Str(s) => Val::Str(s.as_str().into()),
        };
        consts.push(v);
    }
    let mut codes: Vec<Code> = Vec::with_capacity(m.codes.len());
    for cd in &m.codes {
        let instrs: Vec<Instr> = cd.instrs.iter().map(|x| Instr {
            op: x.op, a: x.a, b: x.b, c: x.c, line: x.line, col: x.col,
        }).collect();
        let mut c = Code {
            name: cd.name.clone(),
            params: cd.params.clone(),
            param_local: cd.param_local.clone(),
            param_kind: cd.param_kind.clone(),
            param_cell: cd.param_cell.clone(),
            instrs,
            nlocals: cd.nlocals.max(0) as usize,
            local_names: cd.local_names.clone(),
            cellvars: cd.cellvars.clone(),
            freevars: cd.freevars.clone(),
            local_hints: cd.local_hints.clone(),
            src_file: cd.src_file.clone(),
            src_start: cd.src_start,
            param_annotations: cd.annotations.clone(),
            return_annotation: cd.returns.clone(),
            instrs_rc: None,
            consts_base: 0,
            names_base: 0,
            kw_base: 0,
            codes_base: 0,
        };
        let 一份: std::rc::Rc<[Instr]> = std::rc::Rc::from(c.instrs.as_slice());
        c.instrs_rc = Some(一份);
        codes.push(c);
    }
    if codes.is_empty() {
        return Err("字节码里没有任何代码块（文件损坏或被改过）".to_string());
    }
    let main = m.main.max(0) as usize;
    if main >= codes.len() {
        return Err(format!(
            "字节码的入口代码块编号 {main} 越界（一共 {} 个代码块）—— 文件损坏或被改过",
            codes.len()));
    }
    let codes: Vec<std::rc::Rc<Code>> = codes.into_iter().map(std::rc::Rc::new).collect();
    Ok(Module {
        consts,
        names: m.names.clone(),
        kw_names: m.kw_names.clone(),
        codes,
        main,
        filename: m.filename.clone(),
    })
}

pub fn load_module(json_text: &str) -> Result<VM, String> {
    let mut vm = 解析字节码(json_text).map(VM::new)?;
    if crate::feedback::需摘要() {
        // 兜底摘要：JSON 字节码文本的 sha256；CLI 源码路径稍后用规范 JBC 字节覆盖。
        vm.bytecode_sha256 = crate::crypto::sha256(json_text.as_bytes());
    }
    Ok(vm)
}

/// 按字节加载字节码（M325）：以 `JBC` 开头走 JBC v1 二进制解码，其余按 UTF-8
/// 文本当 JSON 字节码。
///
/// JBC 先解成前端 `Module` 再送回 `解析字节码` —— 两种格式共用**一条运行期
/// 装载路径**（结构自检、`instrs_rc`、表基址都在那一处），不会一份校验另一份漏。
/// M359：CLI 正常路径用 —— 前端 `Module` 直接建 VM（免 JSON 往返）。
pub fn load_module_from_frontend(m: &jishi_frontend::compiler::Module) -> Result<VM, String> {
    let mut vm = 模块从后端(m).map(VM::new)?;
    if crate::feedback::需摘要() {
        if let Ok(jbc) = jishi_frontend::jbc::dump_jbc(m) {
            vm.bytecode_sha256 = crate::crypto::sha256(&jbc);
        }
    }
    Ok(vm)
}

pub fn load_module_bytes(data: &[u8]) -> Result<VM, String> {
    if data.starts_with(b"JBC") {
        let m = jishi_frontend::jbc::loads_jbc(data)?;
        let 摘要 = if crate::feedback::需摘要() {
            // 规范 JBC 字节的摘要（与 dump_jbc 的输出一致，不受输入封装影响）
            jishi_frontend::jbc::dump_jbc(&m)
                .map(|b| crate::crypto::sha256(&b))
                .unwrap_or_default()
        } else {
            String::new()
        };
        let json = jishi_frontend::serialize::dump_json(&m);
        let mut vm = 解析字节码(&json).map(VM::new)?;
        if !摘要.is_empty() {
            vm.bytecode_sha256 = 摘要;
        }
        return Ok(vm);
    }
    let text = std::str::from_utf8(data).map_err(|_| {
        "这些字节不是 UTF-8 文本，也不是 JBC 字节码（魔数应为 JBC1）".to_string()
    })?;
    load_module(text)
}

/// 字节码 JSON → **执行期的 `Module`**（M237：运行期加载包要它，而不只是 VM）。
///
/// 与 `load_module` 是同一套解析与结构自检 —— 拆出来只是为了让「追加模块」
/// 拿得到 `Module`（`load_module` 直接把它吞进 `VM` 了）。
pub(crate) fn 解析字节码(json_text: &str) -> Result<Module, String> {
    let body = json::parse(json_text)?;
    if body.get("format").and_then(|v| v.as_str()) != Some("jishi-bytecode") {
        return Err("不是基石字节码格式".to_string());
    }
    // 字节码格式版本：**四处同步**（`jishi/serialize.py` / `core/src/serialize.rs`
    // / `node/index.js` / 这里），改一处就要改四处。
    // 3 = R6.6 起（Code 增加 local_hints）；2 = M25 起（Code 增加 param_kind）。
    // 版本不同宁可直接拒绝，也不要按旧格式错误解析（那会静默算错）。
    if body.get("version").and_then(|v| v.as_i64()) != Some(crate::BYTECODE_VERSION) {
        return Err(format!(
            "字节码版本不兼容（本引擎需要 {}）", crate::BYTECODE_VERSION));
    }
    let payload = body.get("payload").ok_or("缺少 payload")?;

    // 常量池
    let mut consts = Vec::new();
    for c in payload.get("consts").and_then(|v| v.as_array()).ok_or("常量池格式错误")? {
        let t = c.get("t").and_then(|v| v.as_str()).unwrap_or("");
        let v = match t {
            "none" => Val::None_,
            "true" => Val::Bool(true),
            "false" => Val::Bool(false),
            "int" => {
                // 两种编码都要认：小整数是 JSON 数字，超出宿主安全范围的
                // 大整数是**十进制字符串**（M32，见 jishi/serialize.py）。
                // 解不出来就报错——以前 `unwrap_or(0)` 会把大整数静默变成 0。
                let raw = c.get("v").ok_or("整数常量缺 v 字段")?;
                let parsed = match raw {
                    Json::Str(t) => t.parse::<i128>().ok(),
                    other => other.as_i128(),
                };
                Val::Int(crate::jint::JInt::new(parsed.ok_or_else(|| {
                    format!("整数常量超出范围（Rust 宿主支持到 i128）：{raw:?}")
                })?))
            }
            "float" => Val::Float(c.get("v").and_then(|x| x.as_f64()).unwrap_or(0.0)),
            "str" => Val::Str(c.get("v").and_then(|x| x.as_str()).unwrap_or("").to_string().into()),
            _ => return Err(format!("未知常量类型 {t}")),
        };
        consts.push(v);
    }

    let names: Vec<String> = payload.get("names").and_then(|v| v.as_array()).map(|a| a.iter().filter_map(|v| v.as_str().map(String::from)).collect()).unwrap_or_default();
    let kw_names: Vec<Vec<String>> = payload.get("kw_names").and_then(|v| v.as_array()).map(|a| a.iter().map(|v| v.as_array().map(|x| x.iter().filter_map(|y| y.as_str().map(String::from)).collect()).unwrap_or_default()).collect()).unwrap_or_default();

    // 代码对象
    let mut codes = Vec::new();
    for cd in payload.get("codes").and_then(|v| v.as_array()).ok_or("codes 缺失")? {
        let flat: Vec<i64> = cd.get("instrs").and_then(|v| v.as_array()).map(|a| a.iter().filter_map(|v| v.as_i64()).collect()).unwrap_or_default();
        // 🔴 M161：**长度必须是 6 的整数倍**（每条指令 6 个数）。
        //    以前 `chunks(6)` 会把尾巴悄悄丢掉 —— 一份被截断的字节码会被当成
        //    「指令更少的正常程序」**静默跑完**（什么都不打印、退出码 0），
        //    比 panic 更难查：用户以为跑成功了。
        if flat.len() % 6 != 0 {
            return Err(format!(
                "字节码指令流长度不对（{} 个数，不是 6 的整数倍）—— 文件被截断或被改过",
                flat.len()));
        }
        let mut instrs = Vec::new();
        for chunk in flat.chunks(6) {
            if chunk.len() == 6 {
                instrs.push(Instr { op: chunk[0], a: chunk[1], b: chunk[2], c: chunk[3], line: chunk[4], col: chunk[5] });
            }
        }
        codes.push(Code {
            name: cd.get("name").and_then(|v| v.as_str()).unwrap_or("<模块>").to_string(),
            params: cd.get("params").and_then(|v| v.as_array()).map(|a| a.iter().filter_map(|v| v.as_str().map(String::from)).collect()).unwrap_or_default(),
            param_local: cd.get("param_local").and_then(|v| v.as_array()).map(|a| a.iter().filter_map(|v| v.as_i64()).collect()).unwrap_or_default(),
            param_kind: cd.get("param_kind").and_then(|v| v.as_array()).map(|a| a.iter().filter_map(|v| v.as_i64()).collect()).unwrap_or_default(),
            param_cell: cd.get("param_cell").and_then(|v| v.as_array()).map(|a| a.iter().filter_map(|v| v.as_i64()).collect()).unwrap_or_default(),
            instrs,
            nlocals: cd.get("nlocals").and_then(|v| v.as_i64()).unwrap_or(0) as usize,
            local_names: cd.get("local_names").and_then(|v| v.as_array()).map(|a| a.iter().filter_map(|v| v.as_str().map(String::from)).collect()).unwrap_or_default(),
            cellvars: cd.get("cellvars").and_then(|v| v.as_array()).map(|a| a.iter().filter_map(|v| v.as_str().map(String::from)).collect()).unwrap_or_default(),
            freevars: cd.get("freevars").and_then(|v| v.as_array()).map(|a| a.iter().filter_map(|v| v.as_str().map(String::from)).collect()).unwrap_or_default(),
            // v3：`local_hints` 是 **JSON 对象**（键是槽位号的字符串形式）
            local_hints: cd.get("local_hints").and_then(|v| v.as_obj())
                .map(|o| o.iter().filter_map(|(k, v)| {
                    Some((k.parse::<i64>().ok()?, v.as_str()?.to_string()))
                }).collect())
                .unwrap_or_default(),
            // M199 / E5：老字节码没有这两个键 ⇒ 空/0，行为与以前完全一样
            src_file: cd.get("src_file").and_then(|v| v.as_str()).unwrap_or("").to_string(),
            src_start: cd.get("src_start").and_then(|v| v.as_i64()).unwrap_or(0),
            param_annotations: Vec::new(),
            return_annotation: String::new(),
            // M237：执行期缓存与基址 —— 都由加载器填，**不在字节码 JSON 里**
            instrs_rc: None,
            consts_base: 0,
            names_base: 0,
            kw_base: 0,
            codes_base: 0,
        });
    }

    let main = payload.get("main").and_then(|v| v.as_i64()).unwrap_or(0) as usize;
    // 🔴 M161：**结构自检**（加载时，不是跑起来才发现）。
    //
    // 以前的写法是「相信文件」：`codes[main]` 直接下标、常量池直接下标 ——
    // 一份结构不合法的 json（`main` 越界 / 常量池被清空）能让宿主**直接 panic**
    // （rc=101 + 英文 backtrace），用户看到的是一堆看不懂的 Rust 栈。
    //
    // ⚠️ 顺便说清一件事：**校验和挡不住恶意构造**（谁都能重算一份），
    //    它只挡「传坏了」。所以真正的防线是这里的结构校验 + 执行时的边界检查，
    //    以及文档里那句「只加载自己编译出来的字节码」。
    if codes.is_empty() {
        return Err("字节码里没有任何代码块（文件损坏或被改过）".to_string());
    }
    if main >= codes.len() {
        return Err(format!(
            "字节码的入口代码块编号 {main} 越界（一共 {} 个代码块）—— 文件损坏或被改过",
            codes.len()));
    }
    let filename = payload.get("filename").and_then(|v| v.as_str())
        .unwrap_or("<输入>").to_string();
    // 🔴 M237：给每个 Code 填一份**独立的** `Rc<[Instr]>`（启动时一次）。
    // 之后指令循环借的是它，不借 `Module` —— 运行期加载包追加模块时才不会撞借用。
    for c in codes.iter_mut() {
        let 一份: std::rc::Rc<[Instr]> = std::rc::Rc::from(c.instrs.as_slice());
        c.instrs_rc = Some(一份);
    }
    let codes: Vec<std::rc::Rc<Code>> =
        codes.into_iter().map(std::rc::Rc::new).collect();
    Ok(Module { consts, names, kw_names, codes, main, filename })
}

/// 设 stdout 上限（字符数；沙箱用，`None` = 不限）。
/// 按名字从全局表里取一个值（M186）。
///
/// 常驻模式下的事件回调拿到的只有**函数名**（从 JS 那边来），而 `call_value`
/// 要的是一个 `Val` —— 所以得先按名字查一次。查不到给 `None`，由调用方报
/// 「找不到函数」，别在这里编错误消息。
pub(crate) fn 按名字取全局(vm: &VM, name: &str) -> Option<Val> {
    let 号 = vm.module.names.iter().position(|n| n == name)?;
    vm.globals.get(号).and_then(|g| g.clone())
}

/// 调一个值（M186）：常驻 VM 里「直接调处理函数 / 调每帧」走这里。
///
/// 📌 为什么需要它：`BuiltinHost::call_value` 是 `pub(crate)` 的 —— wasm 那个
/// crate 拿不到。包一个 `pub` 的薄壳，**语义仍然是同一份实现**（不另写）。
pub(crate) fn 调用值(vm: &mut VM, callee: Val, args: Vec<Val>) -> Result<Val, JishiError> {
    vm.call_value(callee, args)
}

/// 把步数计数器清零（M186）。
///
/// 🔴 **常驻模式必须每帧调**：`set_step_limit` 只设「上限」，`steps` 是**整场累加**
/// 的 —— 不清零的话一局游戏跑到某个总圈数就会被当成死循环掐掉，而且**越玩越早踩**
/// （D110 §七）。一次性程序只跑一次，清零与不清零等价。
#[cfg(feature = "budget")]
pub fn 重置步数(vm: &mut VM) {
    vm.steps = 0;
    vm.output_overflow = false;
}

/// 没开 `budget` 特征时的空实现（原生宿主默认不编它）。
#[cfg(not(feature = "budget"))]
pub fn 重置步数(_vm: &mut VM) {}

/// 给这个 VM 设一个 JIT 热度阈值（M186）。
///
/// 常驻模式一帧最多一次回边 ⇒ 默认的 1000 要 **17 秒**才热起来，游戏等不起。
/// 只影响这一个 VM（`图形.运行` 之后由 wasm 入口设成 60），不动全局常量。
#[cfg(feature = "jit")]
pub fn 设jit阈值(vm: &mut VM, n: u32) {
    vm.jit.设阈值(n);
}

#[cfg(not(feature = "jit"))]
pub fn 设jit阈值(_vm: &mut VM, _n: u32) {}

/// 把输出缓冲**取走**（留下空缓冲）—— 常驻模式下每次事件只报这一次的输出。
///
/// 为什么不是 `get_output`（借用）：常驻 VM 要活很多轮，每轮把总缓冲重复报一遍
/// 会让人以为「打印了十次」。
pub fn 取走输出(vm: &mut VM) -> String {
    std::mem::take(&mut vm.output)
}

/// 给页面宿主发一条**没有回话**的操作（M186：`开帧` / `停帧`）。
///
/// 薄壳：实现在 `stdlib::browser`（那条通道的唯一落点）。wasm 入口拿不到
/// `stdlib`（它是私有模块），所以从这里转一手。
pub fn 通知页面宿主(op: &str) {
    crate::stdlib::browser::通知宿主(op);
}

pub fn set_output_limit(vm: &mut VM, lim: Option<usize>) {
    vm.output_limit = lim;
}

/// 开/关「边跑边写终端」（M150）。**只有「CLI 直接跑文件」这条路该打开** ——
/// `--json-result` / 沙箱 / DAP / 库调用都必须保持「只捕获」（见字段上的注释）。
pub fn set_stream_output(vm: &mut VM, on: bool) {
    vm.stream_output = on;
}

/// 把一段输出**立刻**写到 stdout（M150）。
///
/// ⚠️ **只在跨行时 flush**：`打印` 的最后一个片段一定是 `"\n"`，所以每次
/// `打印` 都刷得出去；而 `打印("a" + "b")` 这种多片段写入不会每段都做一次
/// 系统调用（flush 是要进内核的）。不带换行的提示语（`输入("> ")`）由
/// `输入` 自己在读之前刷。
pub(crate) fn write_stream_stdout(s: &str) {
    use std::io::Write;
    let out = std::io::stdout();
    let mut lock = out.lock();
    let _ = lock.write_all(s.as_bytes());
    if s.contains('\n') {
        let _ = lock.flush();
    }
}

/// 把 stdout 里还没刷出去的东西刷掉（M150）。`输入()` 读之前要用它 ——
/// 提示语不带换行，写出去也没触发 flush。
pub(crate) fn flush_stdout() {
    use std::io::Write;
    let _ = std::io::stdout().flush();
}

/// 同 `write_stream_stdout`，但走错误流（`测试.汇总` 的失败明细）。
pub(crate) fn write_stream_stderr(s: &str) {
    use std::io::Write;
    let out = std::io::stderr();
    let mut lock = out.lock();
    let _ = lock.write_all(s.as_bytes());
    if s.contains('\n') {
        let _ = lock.flush();
    }
}

/// 设**执行步数上限**（`None` = 不限）—— wasm 的 playground 防死循环用（R8.1）。
///
/// ⚠️ **只在 `budget` 特征下存在**：开了它指令循环的回跳处要多一次判断
/// （实测循环密集负载 **+6%**），所以**原生宿主默认不编译进来**。
/// 「一步」= **回跳一次**（循环走完一圈）；上限在**回跳处**判。
#[cfg(feature = "budget")]
pub fn set_step_limit(vm: &mut VM, cap: Option<u64>) {
    vm.step_limit = cap.unwrap_or(u64::MAX);
}

/// 关掉 `budget` 特征时的空实现 —— 让 `sandbox.rs` 两边都能编译，
/// 而不是把 `#[cfg]` 撒得到处都是。
#[cfg(not(feature = "budget"))]
pub fn set_step_limit(_vm: &mut VM, _cap: Option<u64>) {}

/// 取「最后一个表达式语句的值」—— `eval_expr`（MCP）与 Python 的
/// `Interpreter._last_value` 同义：`令 x = 1` 这种没有表达式语句的取到 `空`。
pub(crate) fn last_value(vm: &VM) -> &Val {
    &vm.last_value
}

/// 取**错误流**缓冲（`测试.汇总` 的失败明细）。与 `get_output` 并列。
pub fn get_output_err(vm: &VM) -> &str {
    &vm.output_err
}

/// **取走**当前攒下的输出（并清空）—— M251/M252 的嵌入场景要它。
///
/// 为什么需要「取走」而不只是 `get_output`：嵌入方（GDExtension、引擎回调）
/// 是**一次调用一个结果**的，同一个 VM 会被反复调。只读不拿，第二次调用就会
/// 把第一次的输出再带一遍。
///
/// ⚠️ 错误输出**一起并进返回值**（嵌入方只要「这次跑了什么」，
/// 分不分 stderr 由它自己决定 —— 多给一个返回值反而让人要调两次）。
pub fn take_output(vm: &mut VM) -> String {
    let mut 全 = std::mem::take(&mut vm.output);
    全.push_str(&std::mem::take(&mut vm.output_err));
    全
}

pub fn get_output(vm: &VM) -> &str {
    &vm.output
}

/// 源文件名（R6.3）—— 报错渲染要打 `  ┌─ 文件:行:列`。
pub fn module_filename(vm: &VM) -> &str {
    &vm.module.filename
}

/// 源文件第 `line` 行的内容（R6.3，1 起）。读不到就给 `None`。
pub fn source_line_of(vm: &VM, line: i64) -> Option<String> {
    vm.module.source_line(line)
}

/// 把错误渲染成**与 Python 侧 `JishiError.render()` 同形**的多行文本（R6.3）。
///
/// ⚠️ 为什么要一模一样（而不是「大致像」）：报错是**用户可见的行为**，
/// 四个执行器里三个（树遍历 / Python VM / C VM）共用 Python 的 `render()`，
/// 只有宿主是自己拼的。宿主是 R7/R8 之后**唯一的形态**，所以它必须自己长出
/// 完整的那一份 —— 否则「单二进制的报错」会比今天的体验**退步**。
///
/// 与 Python 侧的逐项对齐：
/// * 标题行：有空消息才带括号（`错误 E2001：不能除以零`）；
/// * `  ┌─ 文件:行:列` + `  │` + `行号 │ 源码` + `    │   ^` + `  │`；
/// * 调用链 `name ← 第 N 行`（最多 20 帧）；
/// * 提示语 `  提示：…`。
/// ⚠️ **`^` 的宽度固定 1**：Python 侧有时带 `underline`（多字符区间），
/// 那是**词法/语法错**才有的（解析器手里有 token 的跨度）；宿主收到的只有
/// `line/col`。运行期错误在 Python 侧走的也正是 `underline = None` 那条路
/// （`start = end = col`），所以这一处**不差分毫**。
/// 报错的**头行**（`错误 E2005：数值不对（x）`）。
///
/// ⚠️ **两个执行器共用这一份**：三条容易写歪的规则都在里面 ——
/// ① 显示的是 `error_title`（`值错误` → 「数值不对」）而不是内部类型名；
/// ② 消息**为空**（或与标题重复）时不加那对括号；
/// ③ 没有错误码时退回 `错误（类型）：消息`。
/// 树遍历参考执行器早先自己拼了一遍，于是 `抛出 值错误("x")` 在它那边渲染成
/// 「错误 E2005：值错误（x）」、字节码 VM 是「错误 E2005：数值不对（x）」——
/// 同一段源码两个宿主打出不同的字。抽成共用之后这类漂移从根上没了。
pub(crate) fn error_head(e: &JishiError) -> String {
    let title = error_title(&e.type_name);
    match &e.code {
        Some(code) => {
            let mut s = format!("错误 {code}：{title}");
            if !e.message.is_empty() && e.message != title {
                s.push_str(&format!("（{}）", e.message));
            }
            s
        }
        None => format!("错误（{}）：{}", e.type_name, e.message),
    }
}

/// 报错的**渲染正文**（不含头行）—— 源码框 + 调用链 + 提示。
///
/// ⚠️ 抽出来是因为**两个执行器都要它**，而它只差一件事：源码行从哪来。
/// 字节码 VM 从 `vm.module`（磁盘）读；树遍历参考执行器从**外部传入的源文件
/// 路径**读（它的输入是 AST JSON，里面没有源码）。渲染格式必须**只有一份**，
/// 否则「源码行 / `^` / 调用链」这些用户可见的细节会漂。
/// 「起因」链最多摊几层 —— 与 Python `errors.MAX_CAUSE_DEPTH` **同一个数**
/// （不一样的话，同一个错误的渲染长度就不一致了）。
pub(crate) const MAX_CAUSE_DEPTH: usize = 5;

pub fn render_error_with(
    e: &JishiError,
    filename: &str,
    get_line: &dyn Fn(i64) -> Option<String>,
) -> String {
    let mut out = String::new();
    let mut cur: Option<&JishiError> = Some(e);
    let mut depth = 0usize;
    let mut seen: Vec<*const JishiError> = Vec::new();
    while let Some(x) = cur {
        if !out.is_empty() {
            out.push_str("\n起因：\n");
        }
        // 只有**最外层**印调用链：起因层印位置就够了，四层链各带一遍
        // 「从外到内」会淹没真正的信息（三边都这么办）。
        out.push_str(&render_error_one(x, filename, get_line, depth == 0));
        let p = x as *const JishiError;
        if seen.contains(&p) {
            // 自环兜底：链绕回来了就别再印（Python 侧同一句话、同一位置）
            out.push_str("\n起因：（这条链绕回来了，就此打住）");
            break;
        }
        seen.push(p);
        if depth >= MAX_CAUSE_DEPTH {
            if x.cause.is_some() {
                out.push_str("\n起因：（还更深，只摊到这里）");
            }
            break;
        }
        depth += 1;
        cur = x.cause.as_deref();
    }
    out.push('\n');
    out
}

/// 库层行号带（M170）—— **必须与 Python 侧 `errors.库层行号带` 相同**（1_000_000）。
///
/// 基石库层（`stdlib-jishi/*.jsh`）在编译期展开进主程序，节点带的是**库文件**的
/// 行号；展开时它们被抬进这个带。于是「这个位置在库内部」是结构性可判定的。
/// 宿主自己编源码时走原生标准库（不展开库层），本来就不会出现带内行号；
/// 但**跑 Python 编好的字节码**（`--load-bytecode` / 对拍）时会出现 ——
/// 渲染前换回用户的调用点，两边才逐字一致。
pub const 库层行号带: i64 = 1_000_000;

/// 渲染时该显示哪个位置：落在库层带里就换成**调用点**（M170）。
///
/// 取「最后一个不在带里的帧」而不是最内层：库函数会互相调用
/// （`参数.解析` → `_逐项解析`），最内层帧的调用点也在库文件里。
/// 与 Python 侧 `JishiError._把库层位置换成调用点` 同一条规则。
fn 显示位置(e: &JishiError) -> Option<(i64, i64)> {
    let line = e.line?;
    if line < 库层行号带 {
        return Some((line, e.col.unwrap_or(1)));
    }
    for fr in e.trace.iter().rev() {
        if let Some(l) = fr.line {
            if l < 库层行号带 {
                return Some((l, fr.col.unwrap_or(1)));
            }
        }
    }
    // 连调用点都没有（库的顶层就炸了）：宁可不指，也别指错。
    None
}

/// 只渲染**这一层**（不带起因链、不带结尾换行）。与 Python `render_one` 逐字同源。
fn render_error_one(
    e: &JishiError,
    filename: &str,
    get_line: &dyn Fn(i64) -> Option<String>,
    with_trace: bool,
) -> String {
    let mut out = error_head(e);
    if let Some((line, col)) = 显示位置(e) {
        out.push_str(&format!("\n  ┌─ {filename}:{line}:{col}"));
        out.push_str("\n  │");
        // ⚠️ **源码行是空串就整段不印**（不是「印一个空的 `  2 │ ` 出来」）——
        // Python 侧是 `if self.source_line:`，空串为假，于是连 `^` 指示行一起跳过。
        // 宿主以前只看 `get_line` 有没有返回 `Some`，于是「空行上的错」
        // （`tests/error_cases/41_块首后空行.jsh`）会多印两行 —— R7.4 的
        // CLI 闸门逐字节比出来的。
        if let Some(src) = get_line(line).filter(|s| {
            !s.trim_end_matches(['\n', '\r']).is_empty()
        }) {
            let src = src.trim_end_matches(['\n', '\r']);
            out.push_str(&format!("\n{line:>3} │ {src}"));
            // 下划线区间：缺省退回 `(col, col)`（只画一个 `^`）；有区间时
            // 多出来的宽度画成 `~`（`(1, 2)` → `~^`）—— 与 Python 侧同形。
            let (ustart, uend) = e.underline.unwrap_or((col, col));
            let caret_col = ustart.max(1);
            let width = (uend.max(ustart) - ustart + 1).max(1) as usize;
            let pad = " ".repeat((caret_col - 1).max(0) as usize);
            let marker = format!("{}^", "~".repeat(width - 1));
            out.push_str(&format!("\n    │ {pad}{marker}"));
        }
        out.push_str("\n  │");
    }
    if with_trace && !e.trace.is_empty() {
        // ⚠️ **跳过调用点落在库层带里的帧**（M170）：那是库函数之间的内部调用
        // （`参数.解析` → `_逐项解析`），对用户没意义，还会把 `第 1000241 行`
        // 这种数字印出来。与 Python `_render_trace` 同一条规则。
        let 帧: Vec<&TraceFrame> = e
            .trace
            .iter()
            .rev()
            .take(20)
            .rev()
            .filter(|fr| match fr.line {
                Some(l) => l < 库层行号带,
                None => true,
            })
            .collect();
        if !帧.is_empty() {
            out.push_str("\n调用链（从外到内）：");
            for fr in 帧 {
                let where_ = match fr.line {
                    Some(l) => format!("第 {l} 行"),
                    None => "未知位置".to_string(),
                };
                out.push_str(&format!("\n  {} ← {}", fr.func, where_));
            }
        }
    }
    if let Some(hint) = &e.hint {
        out.push_str(&format!("\n  提示：{hint}"));
    }
    out
}

pub fn render_error(vm: &VM, e: &JishiError) -> String {
    render_error_with(e, &vm.module.filename, &|line| vm.module.source_line(line))
}

/// wasm 专用（M167）：JS 侧把「浏览器宿主调用」的响应写回来。
///
/// 为什么不直接让 `wasm` crate 摸 `stdlib::browser`：那是 `pub(crate)`，
/// 跨 crate 够不着。这里开一个**只有一个用途**的窄口子 —— 比把整个 stdlib
/// 提升成 `pub` 干净得多。
#[cfg(target_arch = "wasm32")]
pub fn browser_respond(bytes: &[u8]) {
    stdlib::browser::回填响应(bytes);
}

#[cfg(test)]
mod 字典探针 {
    use super::*;

    fn 整(n: i128) -> Val { Val::Int(jint::JInt::new(n)) }

    #[derive(Clone, Copy, Default)]
    struct 手工哈希建造者;
    struct 手工哈希(u64);
    impl std::hash::Hasher for 手工哈希 {
        fn finish(&self) -> u64 { self.0 }
        fn write(&mut self, b: &[u8]) { for &x in b { self.0 = self.0.rotate_left(5) ^ x as u64; self.0 = self.0.wrapping_mul(0x517c_c1b7_2722_0a95); } }
        fn write_u128(&mut self, i: u128) { self.0 = (self.0.rotate_left(5) ^ i as u64).wrapping_mul(0x517c_c1b7_2722_0a95); self.0 = (self.0.rotate_left(5) ^ (i >> 64) as u64).wrapping_mul(0x517c_c1b7_2722_0a95); }
    }
    impl std::hash::BuildHasher for 手工哈希建造者 {
        type Hasher = 手工哈希;
        fn build_hasher(&self) -> 手工哈希 { 手工哈希(0x9E37_79B9_7F4A_7C15) }
    }

    #[test]
    #[ignore]
    fn 插入成本() {
        const N: i128 = 300_000;
        // 1) 整条 dict_set
        let t = std::time::Instant::now();
        let mut d = Dict::new();
        for i in 0..N { dict_set(&mut d, 整(i), 整(i * 2)); }
        let e1 = t.elapsed();
        // 2) 只往 index 里插（不碰 items）
        let t = std::time::Instant::now();
        let mut 表: fasthash::快表<DictKey, usize> = fasthash::快表::default();
        for i in 0..N {
            if let Some(k) = dict_key(&整(i)) { 表.entry(k).or_insert(i as usize); }
        }
        let e2 = t.elapsed();
        // 3) 只往 Vec 里推
        let t = std::time::Instant::now();
        let mut v: Vec<(Val, Val)> = Vec::new();
        for i in 0..N { v.push((整(i), 整(i * 2))); }
        let e3 = t.elapsed();
        // 4) index 预分配容量再插
        let t = std::time::Instant::now();
        let mut 表2: fasthash::快表<DictKey, usize> = fasthash::快表::with_capacity_and_hasher(
            N as usize, Default::default());
        for i in 0..N {
            if let Some(k) = dict_key(&整(i)) { 表2.insert(k, i as usize); }
        }
        let e4 = t.elapsed();
        // 5) 对照组：u64 键 + 同一套快哈希
        let t = std::time::Instant::now();
        let mut 表3: fasthash::快表<u64, usize> = fasthash::快表::with_capacity_and_hasher(
            N as usize, Default::default());
        for i in 0..N { 表3.insert(i as u64, i as usize); }
        let e5 = t.elapsed();
        // 6) 对照组：u64 键 + std 默认哈希
        let t = std::time::Instant::now();
        let mut 表4: std::collections::HashMap<u64, usize> =
            std::collections::HashMap::with_capacity(N as usize);
        for i in 0..N { 表4.insert(i as u64, i as usize); }
        let e6 = t.elapsed();
        let t = std::time::Instant::now();
        let mut 表5: fasthash::快表<u128, usize> = fasthash::快表::with_capacity_and_hasher(
            N as usize, Default::default());
        for i in 0..N { 表5.insert(i as u128, i as usize); }
        let e7 = t.elapsed();
        let t = std::time::Instant::now();
        let mut 表6: fasthash::快表<(u64, u64), usize> = fasthash::快表::with_capacity_and_hasher(
            N as usize, Default::default());
        for i in 0..N { 表6.insert((i as u64, 0u64), i as usize); }
        let e8 = t.elapsed();
        // 7) DictKey 但用「手工哈希」（只混 Int 的值，不混判别标签）
        let t = std::time::Instant::now();
        let mut 表7: std::collections::HashMap<u128, usize, 手工哈希建造者> =
            std::collections::HashMap::with_capacity_and_hasher(N as usize, 手工哈希建造者);
        for i in 0..N { 表7.insert(i as u128, i as usize); }
        let e9 = t.elapsed();
        let t = std::time::Instant::now();
        let mut 表8: fasthash::快表<[u64; 3], usize> = fasthash::快表::with_capacity_and_hasher(
            N as usize, Default::default());
        for i in 0..N { 表8.insert([i as u64, 0, 0], i as usize); }
        let e10 = t.elapsed();
        eprintln!("size_of DictKey = {} · DictKey 表项 {} · [u64;3] 表项 {}",
                  std::mem::size_of::<DictKey>(),
                  std::mem::size_of::<(DictKey, usize)>(),
                  std::mem::size_of::<([u64; 3], usize)>());
        eprintln!("[u64;3]   {:>6.0} ns/次", e10.as_nanos() as f64 / N as f64);
        eprintln!("u128+快哈希{:>6.0} ns/次", e7.as_nanos() as f64 / N as f64);
        eprintln!("(u64,u64)  {:>6.0} ns/次", e8.as_nanos() as f64 / N as f64);
        eprintln!("u128+手工  {:>6.0} ns/次", e9.as_nanos() as f64 / N as f64);
        eprintln!("u64+快哈希 {:>6.0} ns/次", e5.as_nanos() as f64 / N as f64);
        eprintln!("u64+std哈希{:>6.0} ns/次", e6.as_nanos() as f64 / N as f64);
        // 8) 按基准规模：每轮新建一个 5000 键的字典，跑 60 轮
        const 轮: usize = 60;
        const 小: i128 = 5000;
        let t = std::time::Instant::now();
        let mut 合计 = 0usize;
        for _ in 0..轮 {
            let mut d = Dict::new();
            for i in 0..小 { dict_set(&mut d, 整(i), 整(i * 2)); }
            合计 += d.items.len();
        }
        let e11 = t.elapsed();
        let t = std::time::Instant::now();
        for _ in 0..轮 {
            let mut 表: fasthash::快表<DictKey, usize> = fasthash::快表::default();
            for i in 0..小 { if let Some(k) = dict_key(&整(i)) { 表.entry(k).or_insert(i as usize); } }
            合计 += 表.len();
        }
        let e12 = t.elapsed();
        let t = std::time::Instant::now();
        for _ in 0..轮 {
            let mut v: Vec<(Val, Val)> = Vec::new();
            for i in 0..小 { v.push((整(i), 整(i * 2))); }
            合计 += v.len();
        }
        let e13 = t.elapsed();
        eprintln!("5000键: dict_set {:>5.0} · index {:>5.0} · vec {:>5.0} ns/次（合计 {}）",
                  e11.as_nanos() as f64 / (轮 as f64 * 小 as f64),
                  e12.as_nanos() as f64 / (轮 as f64 * 小 as f64),
                  e13.as_nanos() as f64 / (轮 as f64 * 小 as f64), 合计 % 7);
        eprintln!("dict_set  {:>6.0} ns/次", e1.as_nanos() as f64 / N as f64);
        eprintln!("index     {:>6.0} ns/次", e2.as_nanos() as f64 / N as f64);
        eprintln!("vec push  {:>6.0} ns/次", e3.as_nanos() as f64 / N as f64);
        eprintln!("index预分 {:>6.0} ns/次", e4.as_nanos() as f64 / N as f64);
    }
}
