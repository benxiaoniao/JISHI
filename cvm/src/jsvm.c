/* jsvm.c —— 基石 C 字节码虚拟机（M4b）
 *
 * 设计规格：cvm/bytecode.md
 * 指令号：  cvm/include/opcodes.h（由 jishi/opcodes.py 自动生成）
 *
 * 本文件不链接 libpython：一切复杂语义（打印/文本/列表/字典/导入/
 * Python 生态/报错文案）经 JsHost 回调桥回 Python，由 jishi/cvm_bind.py
 * 实现，与树遍历解释器共用 jishi/runtime.py 的措辞，
 * 由 tests/test_cvm.py 的对拍测试保证三执行器逐字节一致。
 *
 * C 侧保留的热路径（无回调）：
 *   整数/浮点算术（+ - * / 与整数的 // %，含 Python 语义修正与溢出回落）、
 *   比较、跳转、局部槽/全局槽读写、栈操作、基石函数调用与返回、
 *   「循环 n 次」计数循环、闭包单元读写、
 *   **原生字符串的拼接与比较（M47 阶段二①，见下面的 JsStr）**。
 */

#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "jsvm.h"

/* 值表示 JVal / 宿主回调 JsHost / 导出函数声明见 jsvm.h（M9.4 公开 ABI） */

static JVal make_unset(void) {
    JVal x; memset(&x, 0, sizeof x); x.tag = JS_TAG_UNSET; return x;
}
static JVal make_int(int64_t i) {
    JVal x; memset(&x, 0, sizeof x); x.tag = JS_TAG_INT; x.v.i = i; return x;
}
static JVal make_float(double d) {
    JVal x; memset(&x, 0, sizeof x); x.tag = JS_TAG_FLOAT; x.v.d = d; return x;
}
static JVal make_bool(int b) {
    JVal x; memset(&x, 0, sizeof x); x.tag = b ? JS_TAG_TRUE : JS_TAG_FALSE;
    return x;
}
static JVal make_null(void) {
    JVal x; memset(&x, 0, sizeof x); x.tag = JS_TAG_NULL; return x;
}
static JVal make_cell(struct JsCell *c) {
    JVal x; memset(&x, 0, sizeof x); x.tag = JS_TAG_CELL;
    x.v.u = (uint64_t)(uintptr_t)c; return x;
}
static JVal make_func(struct JsFunc *f) {
    JVal x; memset(&x, 0, sizeof x); x.tag = JS_TAG_FUNC;
    x.v.u = (uint64_t)(uintptr_t)f; return x;
}

/* ------------------------------------------------------------------ */
/* 原生字符串（M47 阶段二①）                                            */
/* ------------------------------------------------------------------ */

/* 不可变 UTF-8 字符串 + 引用计数。字节数据**紧跟头部**（一次 malloc），
 * 所以 `(char *)s + sizeof(JsStr)` 就是首字节。
 *
 * ⚠️ 这个布局是**跨语言契约**：jishi/cvm_bind.py 的 `_JsStr` 按同一布局
 * 直读头部（为了省掉每次转换的 FFI 往返）。改这里必须同步改那边，
 * tests/test_cvm.py 有一次性往返测试钉住它。
 *
 * 为什么不复用 HOST 句柄：句柄背后是 Python 对象，C 侧看不见内容，于是
 * 每次拼接都要一次 FFI 往返（固定 ~2.4µs），而树遍历直接调 Python 的
 * C 级 str.__add__（~0.05µs）—— 差 48 倍，永远追不上。
 * 字符串**不可变**，所以没有容器那种「别名 + 逃逸」的坑（M46 ③④ 就是被
 * 那个坑逼着换了方案），这是它与列表/字典最关键的区别。 */
typedef struct JsStr {
    int32_t refcnt;
    int32_t blen;      /* UTF-8 字节数（码点数 C 侧暂时用不到，故不缓存） */
} JsStr;

static char *str_bytes(JsStr *s) { return (char *)s + sizeof(JsStr); }

/* 分配一块 n 字节的原生字符串（内容未初始化），refcnt = 1。 */
static JsStr *str_alloc(int32_t n) {
    JsStr *s = (JsStr *)malloc(sizeof(JsStr) + (size_t)n + 1);
    if (!s) return NULL;
    s->refcnt = 1;
    s->blen = n;
    str_bytes(s)[n] = '\0';   /* 结尾补 0：方便调试，不参与语义 */
    return s;
}

static JVal make_str(JsStr *s) {
    JVal x; memset(&x, 0, sizeof x); x.tag = JS_TAG_STR;
    x.v.u = (uint64_t)(uintptr_t)s; return x;
}

static JsStr *as_str(JVal v) { return (JsStr *)(uintptr_t)v.v.u; }

static void str_release(JsStr *s) { if (s && --s->refcnt <= 0) free(s); }

/* 逐字节比较。UTF-8 的性质：字节序 == 码点序，所以 `memcmp` 的结果与
 * Python（按码点比较）完全一致——包括中文、emoji 与代理项。 */
static int str_cmp(JsStr *a, JsStr *b) {
    int32_t n = a->blen < b->blen ? a->blen : b->blen;
    int c = n ? memcmp(str_bytes(a), str_bytes(b), (size_t)n) : 0;
    if (c) return c < 0 ? -1 : 1;
    if (a->blen == b->blen) return 0;
    return a->blen < b->blen ? -1 : 1;
}

/* ------------------------------------------------------------------ */
/* 闭包单元 / 函数对象                                                  */
/* ------------------------------------------------------------------ */

typedef struct JsCell {
    JVal v;       /* JS_TAG_UNSET 表示未初始化 */
    int refcnt;
} JsCell;

typedef struct JsFunc {
    int code_idx;
    int ncells;
    JsCell **cells;   /* 与代码对象 freevars 顺序一致 */
    int ndefaults;
    JVal *defaults;   /* 默认参数值（定义处求值，M7）；归函数对象持有 */
    int refcnt;
} JsFunc;

/* C 侧迭代器：批量预取缓冲 + 宿主迭代器句柄 */
#define JS_ITER_BUF 256
typedef struct JsIterC {
    int refcnt;
    uint32_t host_id;      /* 宿主侧迭代器对象（_Iter）的句柄 */
    JVal buf[JS_ITER_BUF];
    int nbuf, pos;
    int exhausted;
    int batchable;         /* 0：逐个向宿主要；1：批量取 */
    /* ---- 「变更即失效」（B2，设计决策 D77 §二）---- */
    /*: 已经交付给程序的元素个数 = 宿主下次取批的**绝对起点**（`from`）。
     * 缓冲被丢掉后按它重取，拿到的就是容器改动**之后**的活值。
     * 📌 它记的是「交付了多少」，不是「取了多少」—— 正是这个差把
     * 「预取超前一截」和「容器被改了」两件事解耦了。 */
    int consumed;
    /*: 活跃迭代器双向链表（见 `iters_link`）。宿主判定「被遍历的容器被改了」
     * 时，用 `jsvm_iter_invalidate(vm, host_id)` 找过来丢缓冲。 */
    struct JsIterC *prev, *next;
} JsIterC;

static JVal make_iter(JsIterC *it) {
    JVal x; memset(&x, 0, sizeof x); x.tag = JS_TAG_ITER;
    x.v.u = (uint64_t)(uintptr_t)it; return x;
}

/* ------------------------------------------------------------------ */
/* 宿主回调表（全部返回 0 成功 / -1 出错；出错细节由宿主存 pending）      */
/* ------------------------------------------------------------------ */



/* ------------------------------------------------------------------ */
/* 代码对象（load 时从扁平数组构建）                                     */
/* ------------------------------------------------------------------ */

typedef struct {
    int instr_off;    /* 在扁平 instrs 里的起始（以指令计） */
    int ninstrs;
    int nlocals;
    int ncellvars;    /* 本作用域绑定、被内层引用 */
    int nfreevars;    /* 引用外层 */
    int nparams;
    int params_off;   /* 在 code_params 里的起始（3*nparams 个 int32） */
    /* M237：**表基址**。运行期加载包（`包.加载`）把新模块的四张表追加到
     * 宿主持有的数组后面，取表时加上这个起点。单模块时全是 0（行为不变）。
     * 🔴 用基址而不是重写指令里的下标：那要一张「每条指令 a/b/c 哪个是下标」
     * 的语义表，没人维护它 —— 漏一个就是静默取到别的常量。 */
    int consts_base;
    int names_base;
    int kw_base;
    int codes_base;
} JsCode;

/* ------------------------------------------------------------------ */
/* 帧与虚拟机                                                           */
/* ------------------------------------------------------------------ */

#define JS_MAX_LOOPS 64
#define JS_STACK_CAP (1 << 16)

typedef struct {
    int depth, cont, brk;
    int seq;             /* 与处理器共用登记序号（越大越内层） */
} JsLoop;

/* 异常处理器（SETUP_TRY 登记）。seq 越大越内层（越近）。 */
typedef struct {
    int catch_ip;      /* 异常分发入口（栈顶压异常对象后跳转） */
    int finally_ip;    /* finally 代码入口（-1 表示无 finally） */
    int sp;            /* 登记时的栈深度（分发时截栈用） */
    int seq;
    int region_end;    /* 捕获区右边界（M148）：整条「尝试」语句结束的位置 */
} JsHandler;

#define JS_MAX_HANDLERS 64

/* 「本帧正在处理哪个异常」（M148 异常链）。
 *
 * 分发到某个 `捕获` 时记一条 `[lo, hi)` = 该捕获区；`抛出` 时若当前 ip 落在
 * 某条区间里，就把那条的异常挂成新错误的「起因」。
 *
 * 为什么用区间判断而不是压/弹：弹出需要一个「捕获区结束」的指令，那要改字节码；
 * 区间判断**零指令开销**，只有异常路径才多走几步（与 vm.py / Rust 同一套）。
 *
 * 深度给 16：正常代码不会嵌套这么深；真超了就把最外层挤掉（链只缺最外层，
 * 不会挂错），绝不允许越界。 */
#define JS_MAX_HANDLED 16

typedef struct {
    JVal exc;          /* 本帧持有引用 */
    int lo, hi;        /* 捕获区 [lo, hi) */
} JsHandled;

typedef struct {
    int code_idx;
    int ip;
    int base;              /* 帧在值栈上的栈底 */
    /* M237：本帧的四张表基址（建帧时从 `vm->codes[code_idx]` 抄一份）。
     * 缓存在帧里是**为了热路径**：`LOAD_CONST` / `LOAD_GLOBAL` 每步都要用，
     * 现查 `vm->codes[f->code_idx].consts_base` 就是每步一次索引 + 一次乘法。 */
    int consts_base;
    int names_base;
    int kw_base;
    int codes_base;
    JVal *locals;
    int nlocals;
    JsCell **cells;        /* cellvars 部分自建，freevars 部分借用（各自持引用） */
    int ncells;
    JsLoop loops[JS_MAX_LOOPS];
    int nloops;
    JsHandler handlers[JS_MAX_HANDLERS];
    int nhandlers;
    JsHandled handled[JS_MAX_HANDLED];
    int nhandled;
    int block_seq;         /* 循环/处理器共用登记序号 */
    int pending_return;    /* 被 finally 挂起的返回值：0=无，1=有 */
    JVal ret_val;          /* 挂起的返回值 */
    int call_line;         /* 本帧**被调进来**的位置（1 基；主帧为 0）——
                              报错的「调用链」与调试器都要它（M40） */
    int call_col;
} JsFrame;

/* 待冲刷的「追加」批次（M46 阶段一③）：见 JsVm.pa 的注释。 */
typedef struct JsAppendBatch {
    uint32_t handle;   /* 目标列表的宿主句柄 */
    JVal holder;       /* 批次持有的对象引用（落盘前句柄不能死） */
    JVal *vals;        /* 攒着的追加值（按序；所有权归本批次） */
    int n, cap;
} JsAppendBatch;

/* 待冲刷的「字典写入」批次（M46 阶段一④）：见 JsVm.pd 的注释。 */
typedef struct JsDictBatch {
    uint32_t handle;   /* 目标字典的宿主句柄 */
    JVal holder;
    JVal *kvs;         /* 每项 2 个：键、值（按序） */
    int32_t *lc;       /* 每项 2 个：行、列——落盘时要按项报错，行号不能糊 */
    int n, cap;
} JsDictBatch;

/* 句柄「种类」标记（M46 ③④）：只有宿主在 build_list / build_dict 里造出来的
 * 容器才置位。**只对确定是纯 list / 纯 dict 的目标做「延迟合并写」**——
 * 那种目标的落盘操作不会失败（list.extend）/ 失败也能按项报准行号，
 * 而别的目标照旧同步回调，语义一模一样。 */
enum { HK_UNKNOWN = 0, HK_LIST = 1, HK_DICT = 2 };

typedef struct JsVm {
    JsHost *host;
    JVal *consts; int nconsts;
    int nnames;
    JVal *globals;         /* 按名字下标索引；UNSET = 未定义 */
    JsCode *codes; int ncodes;
    int32_t *instrs;       /* 扁平：每指令 6 个 int32 */
    int32_t *code_params;  /* 扁平：每参数 3 个 int32（idx/local/cell） */
    int32_t *kw_flat;      /* 关键字名表（名字下标） */
    int32_t *kw_off;       /* 前缀和，长度 nkw+1 */
    int nkw;
    int main_idx;
    JVal *stack; int sp;   /* 预分配 JS_STACK_CAP，不再扩容 */
    JsFrame *frames; int nframes;
    /* 语句起始表（M40）：与 instrs 等长，非 0 表示该指令是某语句的第一条。
     * 调试器靠它认出「语句边界」；NULL = 没设（不调试）。 */
    int32_t *stmt_marks; int nstmt_marks;
    /* 语句钩子（M40）：每条语句首指令执行前回调；NULL = 不回调。 */
    JsStmtHook stmt_hook; void *stmt_hook_ud;
    uint32_t *hrefcnt; int hcap;   /* HOST 句柄引用计数 */
    /* 每个句柄的「种类」（M46 ③④）：见 HK_* 枚举。与 hrefcnt 同步扩容 / 释放。 */
    uint8_t *hkind;
    JVal last_value;
    JVal pending_err;      /* 宿主回调构造的异常对象（HOST 句柄），UNSET=无 */
    int halted;
    /* run_loop 的帧边界：RETURN/HALT 弹到这一层就停（重入支持）。
     * jsvm_run 设 0；jsvm_call_function 设为进入时的帧深。 */
    int stop_depth;
    /* 待冲刷的「追加」批次（M46 阶段一③）——**延迟合并写**。
     * 每个表项 = 一个 HOST 句柄 + 它攒着还没落盘的追加值（按序）。
     * 目的：把「循环里追加 N 次」的 N 次宿主回调压成 1 次——实测每次宿主
     * 回调固定约 2.4µs（C↔Python 的 FFI 往返），是 C VM 最大的固定开销。
     * ⚠️ **不变式：任何宿主回调之前必须 flush_pending()**，否则宿主会看到
     * 一个「少了最后几条」的列表（静默算错）。见 HC() 宏：全部宿主调用点
     * 都套了它，就是为这条。 */
    JsAppendBatch *pa; int pa_n, pa_cap;
    /* 待冲刷的「字典写入」批次（M46 阶段一④）：与 pa 同一套思路，
     * 把「循环里 字[键] = 值 N 次」压成 1 次。同上，靠 HC() 宏保证冲刷。 */
    JsDictBatch *pd; int pd_n, pd_cap;
    /* 活跃迭代器链表（B2，设计决策 D77 §二）：宿主发现「被遍历的容器被改了」
     * 时靠它找到对应的 C 侧迭代器丢缓冲。见 `jsvm_iter_invalidate`。 */
    JsIterC *iters_head;
} JsVm;

/* ------------------------------------------------------------------ */
/* 引用计数                                                             */
/* ------------------------------------------------------------------ */

static int ensure_hcap(JsVm *vm, uint32_t id) {
    if ((int)id < vm->hcap) return 0;
    int ncap = vm->hcap ? vm->hcap : 64;
    while (ncap <= (int)id) ncap *= 2;
    uint32_t *p = (uint32_t *)realloc(vm->hrefcnt,
                                      (size_t)ncap * sizeof *p);
    if (!p) return -1;
    memset(p + vm->hcap, 0, (size_t)(ncap - vm->hcap) * sizeof *p);
    vm->hrefcnt = p;
    /* M46 ③④：hkind 与 hrefcnt 同步扩容（两者同生命周期） */
    uint8_t *q = (uint8_t *)realloc(vm->hkind, (size_t)ncap);
    if (!q) return -1;
    memset(q + vm->hcap, 0, (size_t)(ncap - vm->hcap));
    vm->hkind = q;
    vm->hcap = ncap;
    return 0;
}

/* 新句柄登记（宿主刚创建对象，refcnt = 1，所有权即将交给 C 侧某个槽位） */
JSVM_API int jsvm_track_handle(JsVm *vm, uint32_t id) {
    if (ensure_hcap(vm, id) != 0) return -1;
    vm->hrefcnt[id] = 1;
    return 0;
}

/* -- 原生字符串（M47 阶段二①）：宿主侧入口，见 jsvm.h 的说明 ---------- */

JSVM_API int jsvm_str_new(JsVm *vm, const char *utf8, int32_t blen, JVal *out) {
    (void)vm;                     /* 预留：将来做常量驻留（interning）用 */
    if (blen < 0) return -1;
    if (blen > 0 && !utf8) return -1;
    JsStr *s = str_alloc(blen);
    if (!s) return -1;
    if (blen > 0) memcpy(str_bytes(s), utf8, (size_t)blen);
    *out = make_str(s);
    return 0;
}

JSVM_API int32_t jsvm_str_len(const JVal *v) {
    if (!v || v->tag != JS_TAG_STR) return -1;
    return as_str(*v)->blen;
}

JSVM_API const char *jsvm_str_bytes(const JVal *v) {
    if (!v || v->tag != JS_TAG_STR) return NULL;
    return str_bytes(as_str(*v));
}

JSVM_API int jsvm_str_new_batch(JsVm *vm, const char *buf,
                                const int32_t *offsets, int n, JVal *out) {
    (void)vm;
    if (n < 0 || (n > 0 && (!buf || !offsets || !out))) return -1;
    for (int i = 0; i < n; i++) {
        int32_t a = offsets[i], b = offsets[i + 1];
        JsStr *s = (a >= 0 && b >= a) ? str_alloc(b - a) : NULL;
        if (!s) {
            /* 半途失败：把这一批已建的**全部**释放，不留半成品给调用方 */
            for (int k = 0; k < i; k++) str_release(as_str(out[k]));
            return -1;
        }
        if (b > a) memcpy(str_bytes(s), buf + a, (size_t)(b - a));
        out[i] = make_str(s);
    }
    return 0;
}

static void retain_val(JsVm *vm, JVal v);
static void release_val(JsVm *vm, JVal v);

static void retain_cell(JsCell *c) { if (c) c->refcnt++; }

static void release_cell(JsVm *vm, JsCell *c) {
    if (!c || --c->refcnt > 0) return;
    release_val(vm, c->v);
    free(c);
}

static void retain_func(JsFunc *f) { if (f) f->refcnt++; }

static void release_func(JsVm *vm, JsFunc *f) {
    if (!f || --f->refcnt > 0) return;
    for (int i = 0; i < f->ncells; i++) release_cell(vm, f->cells[i]);
    free(f->cells);
    for (int i = 0; i < f->ndefaults; i++)
        release_val(vm, f->defaults[i]);
    free(f->defaults);
    free(f);
}

static void retain_val(JsVm *vm, JVal v) {
    (void)vm;
    switch (v.tag) {
    case JS_TAG_HOST: {
        uint32_t id = (uint32_t)v.v.u;
        if ((int)id < vm->hcap && vm->hrefcnt[id] > 0)
            vm->hrefcnt[id]++;
        break;
    }
    case JS_TAG_CELL:  retain_cell((JsCell *)(uintptr_t)v.v.u); break;
    case JS_TAG_FUNC:  retain_func((JsFunc *)(uintptr_t)v.v.u); break;
    case JS_TAG_ITER:  ((JsIterC *)(uintptr_t)v.v.u)->refcnt++; break;
    case JS_TAG_STR:   as_str(v)->refcnt++; break;   /* M47 阶段二① */
    default: break;   /* 数值/UNSET 无需计数 */
    }
}

/* 把迭代器预取缓冲里的**全部**槽位放掉并清空。
 *
 * ⚠️ 不变式（M47 修正的漏引用 bug）：`it->buf[0 .. nbuf-1]` 每一个都由缓冲区
 * **持有引用**，消费时额外 retain 一次给栈。所以「换批前」与「销毁时」都必须
 * 整段释放——**不能**只从 `it->pos` 开始放（那等于假定「消费即转移所有权」，
 * 与消费处的 retain 配不上，每消费一个元素漏一份引用）。
 *
 * 症状很不显眼：不报错、对拍全绿，只是长跑进程（LSP / MCP / REPL）内存一直涨
 * ——遍历 1000 个文本一次就漏约 33KB。由 `.tmp-probe/leak_probe.py` 量出来。 */
static void release_buf(JsVm *vm, JsIterC *it) {
    for (int i = 0; i < it->nbuf; i++)
        release_val(vm, it->buf[i]);
    it->nbuf = 0;
    it->pos = 0;
}

/* ------------------------------------------------------------------ */
/* 「变更即失效」（B2，设计决策 D77 §二）                                */
/* ------------------------------------------------------------------ */

/* 把迭代器挂进 / 摘出「活跃」双向链表。
 *
 * 为什么需要这张链表：C 侧为了省 FFI 往返会**预取超前一截**，而 `遍历` 期间
 * 改了被遍历的容器，缓冲里还没交付的元素就作废了。要丢缓冲就得先能**找到**
 * 正在遍历某个容器的 C 侧迭代器 —— 宿主只会告诉我们「哪个宿主迭代器脏了」
 * （`jsvm_iter_invalidate` 收的是宿主句柄号），所以这里按 `host_id` 找。
 *
 * ⚠️ **谁判定「脏」**：**宿主**（`jishi/cvm_bind.py`）。理由是全在宿主那边才判得准：
 * C 侧句柄号**不是对象身份**（宿主每次 `py2c` 都发新号），而 `对象.属性` /
 * `列[0]` 这类**重新求值**拿到的容器会有新号 —— 按号比对必然漏判。
 * 宿主手里有真正的 Python 对象，按对象身份认容器，一个也漏不掉。 */
static void iters_link(JsVm *vm, JsIterC *it) {
    it->prev = NULL;
    it->next = vm->iters_head;
    if (vm->iters_head) vm->iters_head->prev = it;
    vm->iters_head = it;
}

static void iters_unlink(JsVm *vm, JsIterC *it) {
    if (it->prev) it->prev->next = it->next;
    else vm->iters_head = it->next;
    if (it->next) it->next->prev = it->prev;
    it->prev = it->next = NULL;
}

static void release_val(JsVm *vm, JVal v) {
    switch (v.tag) {
    case JS_TAG_HOST: {
        uint32_t id = (uint32_t)v.v.u;
        if ((int)id >= vm->hcap || vm->hrefcnt[id] == 0) break; /* 防御 */
        if (--vm->hrefcnt[id] == 0)
            vm->host->release_handle(id);
        break;
    }
    case JS_TAG_CELL:  release_cell(vm, (JsCell *)(uintptr_t)v.v.u); break;
    case JS_TAG_FUNC:  release_func(vm, (JsFunc *)(uintptr_t)v.v.u); break;
    case JS_TAG_ITER: {
        JsIterC *it = (JsIterC *)(uintptr_t)v.v.u;
        if (--it->refcnt > 0) break;
        /* 缓冲里的**每一个**槽位都由它自己持有引用，这里必须整段放掉（M47 修正，
         * 见 FOR_ITER 处的不变式说明）。原先只从 `it->pos` 开始放，等于假定
         * 「消费即转移所有权」，与消费处的 retain 配不上——每消费一个元素漏一份。 */
        release_buf(vm, it);
        iters_unlink(vm, it);      /* B2：从「活跃」链上摘掉 */
        vm->host->release_handle(it->host_id);
        free(it);
        break;
    }
    case JS_TAG_STR:   str_release(as_str(v)); break;   /* M47 阶段二① */
    default: break;
    }
}

/* ------------------------------------------------------------------ */
/* 「追加」延迟合并写（M46 阶段一③）                                      */
/* ------------------------------------------------------------------ */

/* 把一条追加记进目标句柄的批次（**接管 obj 与 val 的所有权**）。
 * 返回 0 成功；-1 = 内存不足（调用方原地回退成同步落盘，行为不变）。 */
static int pa_push(JsVm *vm, JVal obj, JVal val) {
    uint32_t h = (uint32_t)obj.v.u;
    JsAppendBatch *b = NULL;
    for (int i = 0; i < vm->pa_n; i++)
        if (vm->pa[i].handle == h) { b = &vm->pa[i]; break; }

    if (b == NULL) {
        /* 先把值数组备好、**最后才提交**（pa_n++）——失败要能原地退出，
         * 不然调用方没法干净回退（obj/val 的所有权还没真交出去）。 */
        if (vm->pa_n == vm->pa_cap) {
            int nc = vm->pa_cap ? vm->pa_cap * 2 : 4;
            JsAppendBatch *p = (JsAppendBatch *)realloc(
                vm->pa, (size_t)nc * sizeof *p);
            if (!p) return -1;
            vm->pa = p; vm->pa_cap = nc;
        }
        b = &vm->pa[vm->pa_n];
        b->handle = h; b->vals = NULL; b->n = 0; b->cap = 0;
    }
    if (b->n == b->cap) {
        int nc = b->cap ? b->cap * 2 : 16;
        JVal *p = (JVal *)realloc(b->vals, (size_t)nc * sizeof *p);
        if (!p) return -1;
        b->vals = p; b->cap = nc;
    }
    if (b->n == 0) {
        b->holder = obj;        /* 新批次：存下对象引用（句柄落盘前不能死） */
        b->vals[b->n++] = val;
        vm->pa_n++;             /* 提交 */
        return 0;
    }
    release_val(vm, obj);       /* 已有批次：这一份 obj 用不上 */
    b->vals[b->n++] = val;
    return 0;
}

/* 把一条「字[键] = 值」记进目标句柄的批次（**接管 obj/key/val 的所有权**）。
 * line/col **按项存**：字典写入可能失败（键不可哈希），落盘时要按项报准行号。
 * 返回 0 成功；-1 = 内存不足（调用方原地回退成同步落盘，行为不变）。 */
static int pd_push(JsVm *vm, JVal obj, JVal key, JVal val,
                   int line, int col) {
    uint32_t h = (uint32_t)obj.v.u;
    JsDictBatch *b = NULL;
    for (int i = 0; i < vm->pd_n; i++)
        if (vm->pd[i].handle == h) { b = &vm->pd[i]; break; }

    if (b == NULL) {
        if (vm->pd_n == vm->pd_cap) {
            int nc = vm->pd_cap ? vm->pd_cap * 2 : 4;
            JsDictBatch *p = (JsDictBatch *)realloc(
                vm->pd, (size_t)nc * sizeof *p);
            if (!p) return -1;
            vm->pd = p; vm->pd_cap = nc;
        }
        b = &vm->pd[vm->pd_n];
        b->handle = h; b->kvs = NULL; b->lc = NULL; b->n = 0; b->cap = 0;
    }
    if (b->n == b->cap) {
        int nc = b->cap ? b->cap * 2 : 8;
        JVal *pk = (JVal *)realloc(b->kvs, (size_t)nc * 2 * sizeof *pk);
        if (!pk) return -1;
        b->kvs = pk;
        int32_t *pl = (int32_t *)realloc(b->lc, (size_t)nc * 2 * sizeof *pl);
        if (!pl) return -1;
        b->lc = pl; b->cap = nc;
    }
    b->kvs[b->n * 2] = key;
    b->kvs[b->n * 2 + 1] = val;
    b->lc[b->n * 2] = (int32_t)line;
    b->lc[b->n * 2 + 1] = (int32_t)col;
    if (b->n == 0) {
        b->holder = obj;        /* 新批次：存下对象引用（落盘前句柄不能死） */
        b->n++;
        vm->pd_n++;             /* 提交 */
        return 0;
    }
    release_val(vm, obj);       /* 已有批次：这一份 obj 用不上 */
    b->n++;
    return 0;
}

/* 把攒下的追加与字典写入一次性交给宿主落盘。
 * ⚠️ **任何宿主回调之前都必须先跑它**（见 HC 宏）——否则宿主会看到一个
 * 「少了最后几条」的容器。
 * 做法上先把 pa/pd 整体摘下来：落盘时释放值会回调宿主（release_handle），
 * 重入进来看到计数为 0，不会递归。 */
static int flush_pending(JsVm *vm) {
    int rc = 0;
    if (vm->pa_n > 0) {
        JsAppendBatch *batches = vm->pa;
        int n = vm->pa_n;
        vm->pa = NULL; vm->pa_n = 0; vm->pa_cap = 0;
        for (int i = 0; i < n; i++) {
            JsAppendBatch *b = &batches[i];
            if (b->n > 0 && rc == 0)
                rc = vm->host->list_append_many(b->handle, b->vals, b->n);
            for (int k = 0; k < b->n; k++)
                release_val(vm, b->vals[k]);
            free(b->vals);
            release_val(vm, b->holder);   /* 放掉批次持有的那份对象引用 */
        }
        free(batches);
    }
    if (vm->pd_n > 0) {
        JsDictBatch *batches = vm->pd;
        int n = vm->pd_n;
        vm->pd = NULL; vm->pd_n = 0; vm->pd_cap = 0;
        for (int i = 0; i < n; i++) {
            JsDictBatch *b = &batches[i];
            if (b->n > 0 && rc == 0)
                rc = vm->host->dict_setitem_many(b->handle, b->kvs, b->lc,
                                                 b->n);
            for (int k = 0; k < b->n * 2; k++)
                release_val(vm, b->kvs[k]);
            free(b->kvs); free(b->lc);
            release_val(vm, b->holder);
        }
        free(batches);
    }
    return rc;
}

/* ⚠️ **所有宿主回调调用点都必须经由本宏**（M46 阶段一③）。
 * 它保证「待冲刷的追加」一定在宿主看到列表**之前**落盘——
 * 漏掉任何一处，都会变成「列表少了最后几条」的静默算错。 */
#define HC(vm, m) (flush_pending(vm), (vm)->host->m)

/* ------------------------------------------------------------------ */
/* 创建 / 装载 / 销毁                                                    */
/* ------------------------------------------------------------------ */

JsVm *jsvm_create(void) {
    JsVm *vm = (JsVm *)calloc(1, sizeof *vm);
    if (!vm) return NULL;
    vm->stack = (JVal *)malloc((size_t)JS_STACK_CAP * sizeof(JVal));
    vm->frames = (JsFrame *)malloc(
        (size_t)JS_MAX_FRAMES * sizeof(JsFrame));
    if (!vm->stack || !vm->frames) {
        free(vm->stack); free(vm->frames); free(vm);
        return NULL;
    }
    vm->last_value = make_unset();
    vm->pending_err = make_unset();
    return vm;
}

JSVM_API void jsvm_set_host(JsVm *vm, JsHost *host) { vm->host = host; }

JSVM_API int jsvm_abi_version(void) { return JSVM_ABI_VERSION; }

/* 「变更即失效」（B2，设计决策 D77 §二）——**由宿主调**：它发现「某个宿主
 * 迭代器正在遍历的容器被改了」，就让 C 侧把那个迭代器的预取缓冲丢掉。
 *
 * 之后下一次 FOR_ITER 会用**同一个 `consumed`** 重新取批（见 FOR_ITER 的
 * `iter_next_batch(&hj, it->consumed, ...)`），于是拿到的必然是改动**之后**
 * 的元素 —— 这正是「预取超前一截」与「容器被改」的解耦点。
 *
 * ⚠️ 为什么判定权在宿主：C 侧句柄号**不是对象身份**（宿主每次 `py2c` 都发新
 * 号），`对象.属性` / `列[0]` 这类重新求值拿到的又是新号 —— 按号比对会**漏判**，
 * 而漏判就是静默算错。宿主手里有真正的对象身份，按它认一个也漏不掉。
 *
 * 返回丢掉的缓冲个数（给宿主/测试核对用）。 */
JSVM_API int jsvm_iter_invalidate(JsVm *vm, uint32_t host_id) {
    int dropped = 0;
    JsIterC *it = vm->iters_head;
    while (it) {
        JsIterC *next = it->next;   /* 先取 next：release_buf 可能跑宿主回调 */
        if (it->host_id == host_id && it->nbuf > 0) {
            release_buf(vm, it);
            dropped++;
        }
        it = next;
    }
    return dropped;
}

JSVM_API void jsvm_set_stmt_marks(JsVm *vm, int32_t *marks, int nmarks) {
    vm->stmt_marks = marks;
    vm->nstmt_marks = nmarks;
}

JSVM_API void jsvm_set_stmt_hook(JsVm *vm, JsStmtHook hook, void *ud) {
    vm->stmt_hook = hook;
    vm->stmt_hook_ud = ud;
}

/*
 * 装载模块。code_meta 每个代码对象 6 个 int32：
 *   instr_off, ninstrs, nlocals, ncellvars, nparams, params_off
 * code_params 每个参数 3 个 int32：param_idx, param_local, param_cell
 * globals_in：初始全局（内建函数），长度 nnames，UNSET 表示无；
 *   值所有权转移给 C（句柄引用计数归 C 管）。
 * consts 值所有权转移给 C；数组本身的内存仍归宿主持有，
 *   宿主必须保证这些数组在 jsvm_destroy 之前存活。
 */
JSVM_API int jsvm_load_module(JsVm *vm,
                     JVal *consts, int nconsts,
                     int nnames,
                     JVal *globals_in,
                     int32_t *instrs, int ninstrs,
                     int32_t *code_meta, int ncodes,
                     int32_t *code_params,
                     int32_t *kw_flat, int32_t *kw_off, int nkw,
                     int main_idx) {
    (void)ninstrs;
    vm->consts = consts; vm->nconsts = nconsts;
    vm->nnames = nnames;
    vm->globals = globals_in;   /* 长度 nnames */
    vm->instrs = instrs;
    vm->code_params = code_params;
    vm->kw_flat = kw_flat; vm->kw_off = kw_off; vm->nkw = nkw;
    vm->main_idx = main_idx;

    vm->codes = (JsCode *)calloc((size_t)ncodes, sizeof(JsCode));
    if (!vm->codes) return -1;
    vm->ncodes = ncodes;
    for (int i = 0; i < ncodes; i++) {
        const int32_t *m = code_meta + (size_t)i * 6;
        vm->codes[i].instr_off = m[0];
        vm->codes[i].ninstrs   = m[1];
        vm->codes[i].nlocals   = m[2];
        vm->codes[i].ncellvars = m[3];
        vm->codes[i].nparams   = m[4];
        vm->codes[i].params_off = m[5];
    }
    return 0;
}

static void frame_teardown(JsVm *vm, JsFrame *f) {
    /* 清值栈：帧内残留（RETURN/HALT 已自行清完的不会重复） */
    while (vm->sp > f->base) {
        release_val(vm, vm->stack[--vm->sp]);
    }
    if (f->locals) {
        for (int i = 0; i < f->nlocals; i++) {
            if (f->locals[i].tag != JS_TAG_UNSET)
                release_val(vm, f->locals[i]);
        }
        free(f->locals);
    }
    if (f->cells) {
        for (int i = 0; i < f->ncells; i++)
            release_cell(vm, f->cells[i]);
        free(f->cells);
    }
}

JSVM_API void jsvm_destroy(JsVm *vm) {
    if (!vm) return;
    /* M46 阶段一③：兜底把攒下的追加落盘（正常路径 jsvm_run 收尾已经冲过；
       这里防的是「run 被中断 / 直接 destroy」的路径，避免泄漏批次内存）。 */
    flush_pending(vm);
    for (int i = 0; i < vm->nframes; i++)
        frame_teardown(vm, &vm->frames[i]);
    while (vm->sp > 0)
        release_val(vm, vm->stack[--vm->sp]);
    for (int i = 0; i < vm->nconsts; i++)
        if (vm->consts && vm->consts[i].tag != JS_TAG_UNSET)
            release_val(vm, vm->consts[i]);
    for (int i = 0; i < vm->nnames; i++)
        if (vm->globals && vm->globals[i].tag != JS_TAG_UNSET)
            release_val(vm, vm->globals[i]);
    if (vm->last_value.tag != JS_TAG_UNSET)
        release_val(vm, vm->last_value);
    if (vm->pending_err.tag != JS_TAG_UNSET)
        release_val(vm, vm->pending_err);
    /* consts/globals/instrs/code_params/kw_flat/kw_off 由宿主（Python）
     * 分配并持有，这里绝不 free —— 跨运行时释放会损坏堆。 */
    free(vm->codes); free(vm->stack); free(vm->frames);
    free(vm->hrefcnt);
    free(vm->hkind);        /* M46 ③④：与 hrefcnt 同生命周期 */
    free(vm);
}

/* ------------------------------------------------------------------ */
/* 栈操作                                                               */
/* ------------------------------------------------------------------ */

#define PUSH(vm, val) do { \
        if ((vm)->sp >= JS_STACK_CAP) { \
            (vm)->host->raise_internal("值栈溢出"); \
            return -1; \
        } \
        (vm)->stack[(vm)->sp++] = (val); \
    } while (0)

/* 转移语义：POP 取出的值由调用者负责（写槽 / DECREF） */
#define POP(vm) ((vm)->stack[--(vm)->sp])

/* ------------------------------------------------------------------ */
/* 帧创建                                                               */
/* ------------------------------------------------------------------ */

static int push_frame(JsVm *vm, int code_idx, int base,
                      JVal *locals, int nlocals,
                      int call_line, int call_col) {
    if (vm->nframes >= JS_MAX_FRAMES) return -1;
    JsFrame *f = &vm->frames[vm->nframes++];
    memset(f, 0, sizeof *f);
    f->code_idx = code_idx;
    /* M237：把基址抄进帧（单模块全 0） */
    f->consts_base = (code_idx >= 0 && code_idx < vm->ncodes)
                     ? vm->codes[code_idx].consts_base : 0;
    f->names_base  = (code_idx >= 0 && code_idx < vm->ncodes)
                     ? vm->codes[code_idx].names_base : 0;
    f->kw_base     = (code_idx >= 0 && code_idx < vm->ncodes)
                     ? vm->codes[code_idx].kw_base : 0;
    f->codes_base  = (code_idx >= 0 && code_idx < vm->ncodes)
                     ? vm->codes[code_idx].codes_base : 0;
    f->ip = 0;
    f->base = base;
    f->locals = locals;
    f->nlocals = nlocals;
    f->call_line = call_line;
    f->call_col = call_col;
    /* cells 由调用者随后填充（f->cells / f->ncells） */
    return 0;
}

/* 把当前帧栈（除主帧）拍成扁平数组交给宿主，供报错印「调用链」（M40）。
 * 必须在**弹帧之前**调：调用点信息随帧一起消失。
 * flat 布局：每层 3 个 int32 —— code_idx / call_line / call_col。 */
static void note_frames(JsVm *vm) {
    if (!vm->host || !HC(vm, note_frames)) return;
    int depth = vm->nframes - 1 - vm->stop_depth;
    if (depth < 0) depth = 0;
    if (depth > JS_MAX_FRAMES) depth = JS_MAX_FRAMES;
    /* 末尾多留两个槽：**最外层（主）帧当前指令的 line/col**（M202b）。
     * 用途：出错点在**基石库层**（`.jsh` 标准库，行号落在保留带里）时，
     * 宿主只能拿「用户那行」来显示 —— 而主帧正停在调用它的那条语句上。
     * 代价两个 int，换来「库层报错也能指到用户的调用行」。 */
    int32_t flat[JS_MAX_FRAMES * 3 + 2];
    int n = 0;
    for (int i = vm->stop_depth + 1; i < vm->nframes; i++) {
        JsFrame *f = &vm->frames[i];
        flat[n++] = f->code_idx;
        flat[n++] = f->call_line;
        flat[n++] = f->call_col;
    }
    int 主行 = 0, 主列 = 0;
    if (vm->nframes > 0) {
        JsFrame *f0 = &vm->frames[0];
        int ip = f0->ip - 1;               /* 出错的就是刚跑过的那条 */
        if (f0->code_idx >= 0 && f0->code_idx < vm->ncodes) {
            JsCode *c = &vm->codes[f0->code_idx];
            if (ip >= 0 && ip < c->ninstrs) {
                const int32_t *ins = &vm->instrs[(c->instr_off + ip) * 6];
                主行 = ins[4];
                主列 = ins[5];
            }
        }
    }
    flat[n] = 主行;
    flat[n + 1] = 主列;
    /* depth 为 0 也要通知：宿主拿它当「这次没有调用链」，否则会留着上一次的旧值 */
    HC(vm, note_frames)(flat, depth);
}

/* ------------------------------------------------------------------ */
/* 参数绑定（CALL 与重入共用）                                            */
/* ------------------------------------------------------------------ */

/*
 * 绑定实参到局部槽与单元，返回 0；出错时宿主已抛错，返回 -1。
 *
 * 所有权（M25 调整为**借用**语义）：args/kwvals 由调用者持有并负责释放，
 * 本函数把值写进 locals/units 时会 retain 一次。这么改是为了让
 * `*参数` 走通——同一个实参可能「既被打包进列表、又留在数组里等待统一
 * 释放」，借用语义下不需要再区分「这个值到底进没进槽位」，不会双释或漏释。
 *
 * 调用点必须已 SAVE_IP()（本函数内会调用宿主回调，可能抛错）。
 * nfree_cells：函数对象的单元（freevars 部分）。
 */
static int bind_args(JsVm *vm, int code_idx,
                     JVal *args, int nargs,
                     const int *kwname_idx, JVal *kwvals, int nkw,
                     JVal *locals_out, JsCell **free_cells, int nfree,
                     const JVal *defaults, int ndefaults,
                     int line, int col) {
    JsCode *code = &vm->codes[code_idx];
    int nparams = code->nparams;
    const int32_t *pp = vm->code_params + code->params_off;
    (void)nfree;

    /* bound[i] 的 UNSET 表示未绑定 */
    JVal *bound = (JVal *)malloc(
        (size_t)(nparams > 0 ? nparams : 1) * sizeof(JVal));
    if (!bound) return -1;
    for (int i = 0; i < nparams; i++) bound[i] = make_unset();

    /* 形参种类（M25）：code_params 每个参数的第 4 个 int32。 */
    int star_pos = -1, dstar_pos = -1;
    for (int i = 0; i < nparams; i++) {
        int kind = pp[i * 4 + 3];
        if (kind == JS_PARAM_VARARGS) star_pos = i;
        else if (kind == JS_PARAM_VARKW) dstar_pos = i;
    }
    /* 能吃「普通位置实参」的参数个数 = *参数 之前的那些；
       没有 *参数 时，**选项 之前的也是普通的。 */
    int npos = nparams;
    if (star_pos >= 0) npos = star_pos;
    else if (dstar_pos >= 0) npos = dstar_pos;

    /* 1) 位置实参：前 npos 个进普通参数（借用 → retain） */
    int ntake = nargs < npos ? nargs : npos;
    for (int i = 0; i < ntake; i++) {
        bound[i] = args[i];
        retain_val(vm, args[i]);
    }

    /* 2) 多出来的位置实参：有 *参数 就打包成列表，否则报参数过多 */
    if (nargs > npos) {
        if (star_pos < 0) {
            goto fail_argc;
        }
        JVal lst;
        if (HC(vm, build_list)(args + npos, nargs - npos, &lst,
                                 line, col) != 0)
            goto fail;
        bound[star_pos] = lst;      /* 新构造值，本体已持引用 */
    }

    /* 3) 关键字实参：先匹配普通参数名，剩下的进 **选项 */
    {
        int *extra_names = (int *)malloc(
            (size_t)(nkw > 0 ? nkw : 1) * sizeof(int));
        JVal *extra_vals = (JVal *)malloc(
            (size_t)(nkw > 0 ? nkw : 1) * sizeof(JVal));
        if (!extra_names || !extra_vals) {
            free(extra_names); free(extra_vals);
            goto fail;
        }
        int nextra = 0;

        for (int k = 0; k < nkw; k++) {
            int name = kwname_idx[k];
            int found = -1;
            for (int i = 0; i < npos; i++)
                if (pp[i * 4 + 0] == name) { found = i; break; }
            if (found >= 0) {
                bound[found] = kwvals[k];
                retain_val(vm, kwvals[k]);
            } else if (dstar_pos >= 0) {
                extra_names[nextra] = name;
                extra_vals[nextra] = kwvals[k];
                nextra++;
            } else {
                free(extra_names); free(extra_vals);
                HC(vm, raise_bad_kw)(code_idx, name, line, col);
                goto fail;
            }
        }

        if (dstar_pos >= 0) {
            JVal dct;
            if (HC(vm, pack_kwargs)(extra_names, extra_vals, nextra,
                                      &dct, line, col) != 0) {
                free(extra_names); free(extra_vals);
                goto fail;
            }
            bound[dstar_pos] = dct;
        }
        free(extra_names);
        free(extra_vals);
    }

    /* 4) 缺省参数补默认值（defaults 为紧凑尾部数组，借用 → retain，M7）。
       默认值只属于「普通参数」，*参数 / **选项 不参与。 */
    if (ndefaults > 0 && npos > 0) {
        int first_def = npos - ndefaults;
        for (int i = 0; i < npos; i++) {
            if (bound[i].tag == JS_TAG_UNSET && i >= first_def
                    && defaults[i - first_def].tag != JS_TAG_UNSET) {
                bound[i] = defaults[i - first_def];
                retain_val(vm, defaults[i - first_def]);
            }
        }
    }

    /* 5) *参数 / **选项 没拿到东西时给空容器（Python 语义：0 个也成立） */
    if (star_pos >= 0 && bound[star_pos].tag == JS_TAG_UNSET) {
        JVal lst;
        if (HC(vm, build_list)(args, 0, &lst, line, col) != 0) goto fail;
        bound[star_pos] = lst;
    }
    if (dstar_pos >= 0 && bound[dstar_pos].tag == JS_TAG_UNSET) {
        JVal dct;
        if (HC(vm, pack_kwargs)(NULL, NULL, 0, &dct, line, col) != 0)
            goto fail;
        bound[dstar_pos] = dct;
    }

    /* 6) 缺参检查（只看普通参数；*参数 / **选项 已保证有值） */
    {
        int miss[64]; int nmiss = 0;
        for (int i = 0; i < npos && nmiss < 64; i++)
            if (bound[i].tag == JS_TAG_UNSET) miss[nmiss++] = i;
        if (nmiss > 0) {
            HC(vm, raise_missing)(code_idx, miss, nmiss, line, col);
            goto fail;
        }
    }

    /* 7) 写局部槽与单元 */
    for (int i = 0; i < nparams; i++) {
        int local = pp[i * 4 + 1];
        int cell = pp[i * 4 + 2];
        if (local >= 0) {
            locals_out[local] = bound[i];
        } else if (cell >= 0) {
            /* cellvars 部分的单元由帧创建者分配 */
            free_cells[cell]->v = bound[i];
        }
    }
    free(bound);
    return 0;

fail_argc:
    HC(vm, raise_argc)(code_idx, nargs + nkw, line, col);
    /* fall through */
fail:
    /* 统一清理：已 retain 的（借用来源）在这里撤销，
       新构造的（列表/字典）在这里还回本体那一份。两类都只需 release 一次。 */
    for (int i = 0; i < nparams; i++)
        if (bound[i].tag != JS_TAG_UNSET) release_val(vm, bound[i]);
    free(bound);
    return -1;
}

/* ------------------------------------------------------------------ */
/* 主循环                                                               */
/* ------------------------------------------------------------------ */

#define INSN(f) (instrs[(size_t)(ip) * 6 + (f)])
/* 取**当前指令之后第 k 条**指令的字段 f（M48 方法调用融合要看紧跟的 CALL）。
 * 用 int64 中间量：`ip + 1` 不会溢出，但下标算式显式写出来更不容易看错。 */
#define INSN_AT(k, f) (instrs[((size_t)(ip) + (size_t)(k)) * 6 + (f)])

/* 弹帧：清栈/局部/单元。RETURN 已把栈清到 base 并放好返回值的情形
 * 由 RETURN 自身处理，此处只做 locals/cells 的释放。 */
static void pop_frame(JsVm *vm, int full_stack_clear) {
    JsFrame *f = &vm->frames[vm->nframes - 1];
    if (full_stack_clear) {
        while (vm->sp > f->base)
            release_val(vm, vm->stack[--vm->sp]);
    }
    if (f->locals) {
        for (int i = 0; i < f->nlocals; i++)
            if (f->locals[i].tag != JS_TAG_UNSET)
                release_val(vm, f->locals[i]);
        free(f->locals);
        f->locals = NULL;
    }
    if (f->cells) {
        for (int i = 0; i < f->ncells; i++)
            release_cell(vm, f->cells[i]);
        free(f->cells);
        f->cells = NULL;
    }
    /* 帧走了，它「正在处理的异常」也得放掉（M148） */
    for (int i = 0; i < f->nhandled; i++)
        release_val(vm, f->handled[i].exc);
    f->nhandled = 0;
    vm->nframes--;
}

/* 判断异常是否是「中断/继续」信号（穿透到循环） */
static int exc_is_signal(JsVm *vm, JVal *exc, int *out) {
    return HC(vm, is_signal)(exc, out);
}

/* 从宿主取 pending 异常对象（转成 HOST 句柄，C 侧持引用）。
 * 返回 0 成功。vm->pending_err 是该异常唯一的 C 侧引用。 */
static int take_pending_err(JsVm *vm, JVal *out) {
    if (vm->pending_err.tag == JS_TAG_UNSET) {
        /* 首次：向宿主要（error_handle 返回的句柄引用归 C 侧） */
        if (HC(vm, error_handle)(out) != 0) return -1;
        if (out->tag == JS_TAG_UNSET) return -1;
        vm->pending_err = *out;   /* 引用归 pending_err */
        return 0;
    }
    *out = vm->pending_err;
    return 0;
}

static void clear_pending_err(JsVm *vm) {
    if (vm->pending_err.tag != JS_TAG_UNSET) {
        release_val(vm, vm->pending_err);
        vm->pending_err = make_unset();
    }
}

/* 循环内的 try 里的中断/继续是否需要走异常分发（触发 finally）。
 * 只有「最近的处理器比最近的循环更内层」时才需要（与 vm.py 一致）。 */
static int signal_needs_dispatch(JsFrame *f) {
    if (!f->nhandlers) return 0;
    if (!f->nloops) return 1;
    return f->handlers[f->nhandlers - 1].seq > f->loops[f->nloops - 1].seq;
}

/* 异常分发：从当前帧向外找处理器（try）或（信号的）循环。
 * 找到 → 清栈、放好恢复点、异常对象压栈，返回 1（主循环 SYNC_FRAME 后继续）；
 * 找不到 → 帧弹净，返回 0（调用方把 pending 抛给用户）。
 *
 * 信号约定（与宿主 `_cb_is_signal` 对齐）：
 *   1 = 中断 / 2 = 继续：循环与处理器谁更内层谁先接（与 vm.py 一致）；
 *   3 = **卸载类**（调试器的「退出」）：只穿 `最终` 块，**既不被 `捕获` 接住、
 *       也不被循环接住**——与 Python VM 的 `_UNWIND_SIGNALS` 同一语义（M40）。 */
/* 记一笔「本帧正在处理 exc」（M148）。
 *
 * 区间 = [catch_ip, region_end)：编译器把「整条 `尝试` 结束的位置」写在
 * SETUP_TRY 的 c 上。有效性只看 ip —— 不需要任何压栈/弹栈指令。
 *
 * 压之前先剪：只留「区间包含这次捕获入口」的旧条目（嵌套的才互相包含），
 * 同一区间也剪掉（循环里反复 `尝试/捕获` 时会一直压）。与 vm.py
 * `_note_handled` 逐条对齐。 */
static void note_handled(JsVm *vm, JsFrame *f, JVal *exc, JsHandler *h) {
    int lo = h->catch_ip, hi = h->region_end;
    if (hi <= 0) return;    /* 老字节码没写 c：宁可不记，也不挂错 */
    int w = 0;
    for (int i = 0; i < f->nhandled; i++) {
        JsHandled *e = &f->handled[i];
        if (e->lo <= lo && lo < e->hi && !(e->lo == lo && e->hi == hi)) {
            f->handled[w++] = *e;
        } else {
            release_val(vm, e->exc);
        }
    }
    f->nhandled = w;
    if (f->nhandled >= JS_MAX_HANDLED) {
        /* 太深了：挤掉最外层那条（链只缺最外层，绝不越界、绝不挂错） */
        release_val(vm, f->handled[0].exc);
        memmove(&f->handled[0], &f->handled[1],
                (size_t)(f->nhandled - 1) * sizeof(JsHandled));
        f->nhandled--;
    }
    retain_val(vm, *exc);
    f->handled[f->nhandled].exc = *exc;
    f->handled[f->nhandled].lo = lo;
    f->handled[f->nhandled].hi = hi;
    f->nhandled++;
}

/* `抛出` 的那一刻，「正在被处理的异常」是谁（M148）。从最内层帧往外找。 */
static int find_handled(JsVm *vm, JVal *out) {
    for (int fi = vm->nframes - 1; fi >= 0; fi--) {
        JsFrame *f = &vm->frames[fi];
        for (int i = f->nhandled - 1; i >= 0; i--) {
            if (f->handled[i].lo <= f->ip && f->ip < f->handled[i].hi) {
                *out = f->handled[i].exc;
                return 1;
            }
        }
    }
    return 0;
}

static int dispatch_exception(JsVm *vm, JVal *exc) {
    int sig = 0;
    if (exc_is_signal(vm, exc, &sig) != 0) return 0;
    int unwind_only = (sig == 3);
    while (vm->nframes > vm->stop_depth) {
        JsFrame *f = &vm->frames[vm->nframes - 1];
        JsHandler *h = f->nhandlers ? &f->handlers[f->nhandlers - 1] : NULL;
        JsLoop *lp = f->nloops ? &f->loops[f->nloops - 1] : NULL;
        if (sig) {
            /* 信号：循环与处理器谁更内层谁先接（与 vm.py 一致）。
               **卸载类信号（sig==3，调试器的「退出」）不走循环**：它只该穿
               `最终` 块（下面那个 h 分支），不该被 `中断`/`继续` 的循环接住。 */
            if (!unwind_only && lp && (!h || lp->seq > h->seq)) {
                while (vm->sp > lp->depth)
                    release_val(vm, vm->stack[--vm->sp]);
                f->ip = sig == 1 ? lp->brk : lp->cont;
                clear_pending_err(vm);
                return 1;
            }
            if (h) {
                /* 交给处理器：
                   - 普通/循环信号 → 跳到 `catch_ip`（编译器生成的「检查信号 →
                     是信号就重新抛出」入口，所以**不会**误入用户的 `捕获` 体）；
                   - **卸载类信号（sig==3）→ 直接跳 `finally_ip`**（有的话），
                     跳过捕获检查：它只需要穿 `最终` 块，`捕获` 本来就不该接它。
                     跑完 `最终` 由 END_FINALLY/THROW 继续向外（M40）。 */
                int target = h->catch_ip;
                if (unwind_only && h->finally_ip >= 0) target = h->finally_ip;
                while (vm->sp > h->sp)
                    release_val(vm, vm->stack[--vm->sp]);
                retain_val(vm, *exc);
                PUSH(vm, *exc);
                f->ip = target;
                f->nhandlers--;
                return 1;
            }
        } else if (h) {
            while (vm->sp > h->sp)
                release_val(vm, vm->stack[--vm->sp]);
            /* 记「本帧正在处理它」（M148），供 THROW 查「起因」。
               信号不算（它们只是借道处理器去穿 `最终`）。 */
            note_handled(vm, f, exc, h);
            retain_val(vm, *exc);
            PUSH(vm, *exc);
            f->ip = h->catch_ip;
            f->nhandlers--;
            clear_pending_err(vm);
            return 1;
        }
        /* 无处理器：弹帧继续向外 */
        pop_frame(vm, 1);
    }
    return 0;
}


/* 数值快速路径：成功时填 *out 返回 1；需要回落宿主返回 0；
 * 已报错返回 -1 */
static int binop_fast(int op, JVal l, JVal r, JVal *out, JsVm *vm,
                      int line, int col) {
    /* 原生字符串拼接（M47 阶段二①）：两边都是原生字符串时 C 侧就地拼，
     * 不再回调宿主 —— 「循环里 甲 = 甲 + "x" 2000 次」因此从 2000 次
     * FFI 往返降到 0。`*`（重复）等其它运算回落宿主，语义不变。 */
    if (l.tag == JS_TAG_STR && r.tag == JS_TAG_STR) {
        if (op != JS_BIN_ADD) return 0;
        JsStr *ls = as_str(l), *rs = as_str(r);
        int64_t total = (int64_t)ls->blen + (int64_t)rs->blen;
        /* 超过 int32 表示长度：回落宿主（由 Python 去决定报什么错） */
        if (total > 0x7FFFFFFF) return 0;
        JsStr *s = str_alloc((int32_t)total);
        if (!s) return 0;                      /* 内存不足同样回落，语义不变 */
        memcpy(str_bytes(s), str_bytes(ls), (size_t)ls->blen);
        memcpy(str_bytes(s) + ls->blen, str_bytes(rs), (size_t)rs->blen);
        *out = make_str(s);
        return 1;
    }
    int li = l.tag == JS_TAG_INT;
    int ri = r.tag == JS_TAG_INT;
    int lf = l.tag == JS_TAG_FLOAT;
    int rf = r.tag == JS_TAG_FLOAT;

    /* 整数 × 整数 */
    if (li && ri) {
        int64_t a = l.v.i, b = r.v.i, res;
        switch (op) {
        case JS_BIN_ADD:
            if (__builtin_add_overflow(a, b, &res)) return 0;
            *out = make_int(res); return 1;
        case JS_BIN_SUB:
            if (__builtin_sub_overflow(a, b, &res)) return 0;
            *out = make_int(res); return 1;
        case JS_BIN_MUL:
            if (__builtin_mul_overflow(a, b, &res)) return 0;
            *out = make_int(res); return 1;
        case JS_BIN_DIV:                       /* 真除法 → float */
            if (b == 0) {
                HC(vm, raise_zero_div)(line, col);
                return -1;
            }
            *out = make_float((double)a / (double)b); return 1;
        case JS_BIN_FLOORDIV:                  /* Python 向下取整 */
            if (b == 0) {
                HC(vm, raise_zero_div)(line, col);
                return -1;
            }
            res = a / b;
            if ((a % b != 0) && ((a < 0) != (b < 0))) res -= 1;
            *out = make_int(res); return 1;
        case JS_BIN_MOD:                       /* 符号跟除数 */
            if (b == 0) {
                HC(vm, raise_zero_div)(line, col);
                return -1;
            }
            res = a % b;
            if (res != 0 && ((res < 0) != (b < 0))) res += b;
            *out = make_int(res); return 1;
        case JS_BIN_POW:
            return 0;                          /* 语义复杂，回落宿主 */
        default: return 0;
        }
    }
    /* 浮点（含混合）的 + - * / */
    if ((li || lf) && (ri || rf)) {
        double a = li ? (double)l.v.i : l.v.d;
        double b = ri ? (double)r.v.i : r.v.d;
        switch (op) {
        case JS_BIN_ADD: *out = make_float(a + b); return 1;
        case JS_BIN_SUB: *out = make_float(a - b); return 1;
        case JS_BIN_MUL: *out = make_float(a * b); return 1;
        case JS_BIN_DIV: *out = make_float(a / b); return 1;  /* inf/nan 同 Python */
        default: return 0;                      /* // % ** 回落宿主 */
        }
    }
    return 0;
}

static int compare_fast(int op, JVal l, JVal r, JVal *out) {
    /* 原生字符串比较（M47 阶段二①）：`memcmp` 走 UTF-8 字节序，而 UTF-8
     * 的字节序**就是**码点序，所以与 Python 的按码点比较逐位一致。
     * 「是/不是/在/不在」不走这里（它们有各自的语义），回落宿主。 */
    if (l.tag == JS_TAG_STR && r.tag == JS_TAG_STR) {
        int c = str_cmp(as_str(l), as_str(r));
        switch (op) {
        case JS_CMP_EQ: *out = make_bool(c == 0); return 1;
        case JS_CMP_NE: *out = make_bool(c != 0); return 1;
        case JS_CMP_LT: *out = make_bool(c <  0); return 1;
        case JS_CMP_GT: *out = make_bool(c >  0); return 1;
        case JS_CMP_LE: *out = make_bool(c <= 0); return 1;
        case JS_CMP_GE: *out = make_bool(c >= 0); return 1;
        default: return 0;
        }
    }
    int li = l.tag == JS_TAG_INT, ri = r.tag == JS_TAG_INT;
    int lf = l.tag == JS_TAG_FLOAT, rf = r.tag == JS_TAG_FLOAT;
    if (!((li || lf) && (ri || rf))) return 0;
    /* 混合比较用 double 会丢大整数精度 → INT-INT 走整型，
       其余转 double（与 CPython 的 int/float 比较有细微差别，
       但 CPython 内部也是精确比较；超大整数与浮点比较罕见，先接受） */
    if (li && ri) {
        int64_t a = l.v.i, b = r.v.i;
        switch (op) {
        case JS_CMP_EQ: *out = make_bool(a == b); return 1;
        case JS_CMP_NE: *out = make_bool(a != b); return 1;
        case JS_CMP_LT: *out = make_bool(a <  b); return 1;
        case JS_CMP_GT: *out = make_bool(a >  b); return 1;
        case JS_CMP_LE: *out = make_bool(a <= b); return 1;
        case JS_CMP_GE: *out = make_bool(a >= b); return 1;
        }
    } else {
        double a = li ? (double)l.v.i : l.v.d;
        double b = ri ? (double)r.v.i : r.v.d;
        switch (op) {
        case JS_CMP_EQ: *out = make_bool(a == b); return 1;
        case JS_CMP_NE: *out = make_bool(a != b); return 1;
        case JS_CMP_LT: *out = make_bool(a <  b); return 1;
        case JS_CMP_GT: *out = make_bool(a >  b); return 1;
        case JS_CMP_LE: *out = make_bool(a <= b); return 1;
        case JS_CMP_GE: *out = make_bool(a >= b); return 1;
        }
    }
    return 0;
}

static int truthy_fast(JVal v, JsVm *vm, int *out) {
    switch (v.tag) {
    case JS_TAG_TRUE:  *out = 1; return 1;
    case JS_TAG_FALSE: case JS_TAG_NULL: case JS_TAG_UNSET: *out = 0; return 1;
    case JS_TAG_INT:   *out = v.v.i != 0; return 1;
    case JS_TAG_FLOAT: *out = v.v.d != 0.0; return 1;
    default:
        return HC(vm, truthy)(&v, out, 0, 0) == 0 ? 1 : -1;
    }
}

/* ------------------------------------------------------------------ */
/* 执行引擎                                                             */
/* ------------------------------------------------------------------ */

static int run_loop(JsVm *vm) {
    while (vm->nframes > 0) {
        JsFrame *f = &vm->frames[vm->nframes - 1];
        JsCode *code = &vm->codes[f->code_idx];
        int32_t *instrs = vm->instrs + (size_t)code->instr_off * 6;
        int ip = f->ip;

#define SAVE_IP() do { f->ip = ip; } while (0)
#define SYNC_FRAME() do { SAVE_IP(); f = &vm->frames[vm->nframes-1]; \
        code = &vm->codes[f->code_idx]; \
        instrs = vm->instrs + (size_t)code->instr_off * 6; ip = f->ip; } while (0)

        for (;;) {
            int op = INSN(0);
            int a = INSN(1), b = INSN(2), c = INSN(3);
            int line = INSN(4), col = INSN(5);
            /* 语句钩子（M40）：只在**语句首指令**上回调一次。判断放在这里
             * （而不是每条指令都进一次回调）——不挂调试器时只多一次指针判空。 */
            if (vm->stmt_hook && vm->stmt_marks) {
                int gi = code->instr_off + ip;
                if (gi < vm->nstmt_marks) {
                    int32_t sl = vm->stmt_marks[gi];
                    if (sl) {
                        SAVE_IP();
                        if (vm->stmt_hook(vm->stmt_hook_ud, f->code_idx,
                                          (int)sl, vm->nframes) != 0) {
                            /* 钩子请求中止（调试器的「退出」）：宿主已把
                               `DebugQuit` 放进 pending_err，交给**异常分发**
                               走一遍——于是 `最终` 块照常执行、`捕获` 接不住它
                               （信号值 3 = 卸载类，见 dispatch_exception）。
                               M39 在 Python VM 上就是这么做的，两边语义一致。 */
                            JVal exc;
                            if (take_pending_err(vm, &exc) != 0) return -1;
                            if (dispatch_exception(vm, &exc)) {
                                f = &vm->frames[vm->nframes - 1];
                                code = &vm->codes[f->code_idx];
                                instrs = vm->instrs +
                                         (size_t)code->instr_off * 6;
                                ip = f->ip;
                                continue;
                            }
                            return -1;
                        }
                    }
                }
            }
            ip++;

            switch (op) {
            case JS_OP_LOAD_CONST:
                /* 常量槽是共享的：压栈前必须 retain（HOST/FUNC/CELL） */
                retain_val(vm, vm->consts[f->consts_base + a]);
                PUSH(vm, vm->consts[f->consts_base + a]);
                break;

            case JS_OP_LOAD_FAST: {
                JVal v = f->locals[a];
                if (v.tag == JS_TAG_UNSET) {
                    SAVE_IP();
                    HC(vm, raise_unbound_local)(f->code_idx, a, line, col);
                    goto dispatch_err;
                }
                retain_val(vm, v);
                PUSH(vm, v);
                break;
            }

            case JS_OP_STORE_FAST: {
                JVal v = POP(vm);
                if (f->locals[a].tag != JS_TAG_UNSET)
                    release_val(vm, f->locals[a]);
                f->locals[a] = v;
                break;
            }

            case JS_OP_LOAD_GLOBAL: {
                JVal v = vm->globals[f->names_base + a];
                if (v.tag == JS_TAG_UNSET) {
                    SAVE_IP();
                    HC(vm, raise_name)(a, line, col);
                    goto dispatch_err;
                }
                retain_val(vm, v);
                PUSH(vm, v);
                break;
            }

            case JS_OP_STORE_GLOBAL: {
                JVal v = POP(vm);
                if (vm->globals[f->names_base + a].tag != JS_TAG_UNSET)
                    release_val(vm, vm->globals[f->names_base + a]);
                vm->globals[f->names_base + a] = v;
                break;
            }

            case JS_OP_LOAD_DEREF: {
                JsCell *cell = f->cells[a];
                if (cell->v.tag == JS_TAG_UNSET) {
                    SAVE_IP();
                    HC(vm, raise_unbound_cell)(f->code_idx, a, line, col);
                    goto dispatch_err;
                }
                retain_val(vm, cell->v);
                PUSH(vm, cell->v);
                break;
            }

            case JS_OP_STORE_DEREF: {
                JVal v = POP(vm);
                JsCell *cell = f->cells[a];
                if (cell->v.tag != JS_TAG_UNSET)
                    release_val(vm, cell->v);
                cell->v = v;
                break;
            }

            case JS_OP_LOAD_CELL: {
                JVal cv = make_cell(f->cells[a]);
                retain_cell(f->cells[a]);
                PUSH(vm, cv);
                break;
            }

            case JS_OP_NEW_CELL: {
                /* **M231（块级作用域）**：把这一格换成一个**新单元**。
                   之前造出来的闭包仍握着旧单元（refcnt 撑着它），所以它们
                   读到的是各自那一轮的值 —— 这正是「循环里造回调」要的。
                   ⚠️ 只换自有单元（cellvars）那一段；自由变量那一段是外层的，
                      换掉等于把外层的变量割断。 */
                JsCell *旧 = f->cells[a];
                JsCell *新 = (JsCell *)malloc(sizeof(JsCell));
                if (!新) { SAVE_IP(); HC(vm, raise_internal)("内存不足"); goto dispatch_err; }
                新->v = make_unset();
                新->refcnt = 1;
                f->cells[a] = 新;
                release_cell(vm, 旧);
                break;
            }

            case JS_OP_POP_TOP: {
                JVal v = POP(vm);
                release_val(vm, v);
                break;
            }

            case JS_OP_DUP_TOP: {
                JVal t = vm->stack[vm->sp - 1];
                retain_val(vm, t);
                PUSH(vm, t);
                break;
            }

            case JS_OP_DUP_TWO: {
                /* [...,x,y] → [...,x,y,x,y] */
                JVal y = vm->stack[vm->sp - 1];
                JVal x = vm->stack[vm->sp - 2];
                retain_val(vm, x);
                retain_val(vm, y);
                PUSH(vm, x);
                PUSH(vm, y);
                break;
            }

            case JS_OP_ROT_TWO: {
                JVal t = vm->stack[vm->sp - 1];
                vm->stack[vm->sp - 1] = vm->stack[vm->sp - 2];
                vm->stack[vm->sp - 2] = t;
                break;
            }

            case JS_OP_ROT_THREE: {
                /* a b c → c a b（与 vm.py 一致） */
                JVal c3 = vm->stack[vm->sp - 1];
                vm->stack[vm->sp - 1] = vm->stack[vm->sp - 2];
                vm->stack[vm->sp - 2] = vm->stack[vm->sp - 3];
                vm->stack[vm->sp - 3] = c3;
                break;
            }

            case JS_OP_BIN_OP: {
                JVal r = POP(vm), l = POP(vm), out;
                int fast = binop_fast(a, l, r, &out, vm, line, col);
                if (fast < 0) { release_val(vm, l); release_val(vm, r); goto dispatch_err; }
                if (fast) {
                    release_val(vm, l); release_val(vm, r);
                    PUSH(vm, out);
                } else {
                    SAVE_IP();
                    if (HC(vm, binop)(a, &l, &r, &out, line, col) != 0) {
                        release_val(vm, l); release_val(vm, r);
                        goto dispatch_err;
                    }
                    release_val(vm, l); release_val(vm, r);
                    PUSH(vm, out);
                }
                break;
            }

            /* M247：`LOAD_FAST a + LOAD_FAST b + BIN_OP c` 合一。
             * 语义与「三条分开」逐字相同 —— 包括两个操作数的未绑定检查。
             * 🔴 `binop_fast` 有**三种**返回：1 = 算好了、0 = 回落宿主、
             *    **-1 = 已经报过错（除零）**。漏掉 -1 那条就是「算错还不报错」
             *    —— `值 / 0` 曾经因此得出 1（`out` 未初始化就被压栈）。 */
            case JS_OP_BIN_FF: {
                JVal l = f->locals[a], r = f->locals[b], out;
                if (l.tag == JS_TAG_UNSET) {
                    SAVE_IP();
                    HC(vm, raise_unbound_local)(f->code_idx, (int)a, line, col);
                    goto dispatch_err;
                }
                if (r.tag == JS_TAG_UNSET) {
                    SAVE_IP();
                    HC(vm, raise_unbound_local)(f->code_idx, (int)b, line, col);
                    goto dispatch_err;
                }
                /* 🔴 **引用计数**：`BIN_OP` 的两个操作数是从栈 pop 来的（自带引用），
                 * 用完 release 正好抵消。这里借的是**局部槽**里的值 —— 共享的，
                 * 得先 retain 再 release，净零。 */
                retain_val(vm, l); retain_val(vm, r);
                {
                    int fast = binop_fast(c, l, r, &out, vm, line, col);
                    if (fast < 0) {
                        release_val(vm, l); release_val(vm, r);
                        goto dispatch_err;
                    }
                    if (fast == 0) {
                        SAVE_IP();
                        if (HC(vm, binop)(c, &l, &r, &out, line, col) != 0) {
                            release_val(vm, l); release_val(vm, r);
                            goto dispatch_err;
                        }
                    }
                }
                release_val(vm, l); release_val(vm, r);
                PUSH(vm, out);
                break;
            }

            /* M247：`LOAD_FAST a + LOAD_CONST b + BIN_OP c` 合一。 */
            case JS_OP_BIN_FC: {
                JVal l = f->locals[a], r, out;
                if (l.tag == JS_TAG_UNSET) {
                    SAVE_IP();
                    HC(vm, raise_unbound_local)(f->code_idx, (int)a, line, col);
                    goto dispatch_err;
                }
                r = vm->consts[f->consts_base + b];
                /* 引用计数同上：局部槽与常量表都是共享的，retain 一份再 release。 */
                retain_val(vm, l); retain_val(vm, r);
                {
                    int fast = binop_fast(c, l, r, &out, vm, line, col);
                    if (fast < 0) {
                        release_val(vm, l); release_val(vm, r);
                        goto dispatch_err;
                    }
                    if (fast == 0) {
                        SAVE_IP();
                        if (HC(vm, binop)(c, &l, &r, &out, line, col) != 0) {
                            release_val(vm, l); release_val(vm, r);
                            goto dispatch_err;
                        }
                    }
                }
                release_val(vm, l); release_val(vm, r);
                PUSH(vm, out);
                break;
            }

            /* M247 扩展：`LOAD_GLOBAL a + LOAD_GLOBAL b + BIN_OP c`（顶层变量）。
             * ⚠️ `a`/`b` 是**名字下标** ⇒ 基址用 `f->names_base + …`，
             *    与 `JS_OP_LOAD_GLOBAL` 一致（M237 踩过「基址忘了加」）。 */
            case JS_OP_BIN_GG: {
                JVal l = vm->globals[f->names_base + a], r, out;
                if (l.tag == JS_TAG_UNSET) {
                    SAVE_IP();
                    HC(vm, raise_name)((int)a, line, col);
                    goto dispatch_err;
                }
                r = vm->globals[f->names_base + b];
                if (r.tag == JS_TAG_UNSET) {
                    SAVE_IP();
                    HC(vm, raise_name)((int)b, line, col);
                    goto dispatch_err;
                }
                retain_val(vm, l); retain_val(vm, r);
                {
                    int fast = binop_fast(c, l, r, &out, vm, line, col);
                    if (fast < 0) {
                        release_val(vm, l); release_val(vm, r);
                        goto dispatch_err;
                    }
                    if (fast == 0) {
                        SAVE_IP();
                        if (HC(vm, binop)(c, &l, &r, &out, line, col) != 0) {
                            release_val(vm, l); release_val(vm, r);
                            goto dispatch_err;
                        }
                    }
                }
                release_val(vm, l); release_val(vm, r);
                PUSH(vm, out);
                break;
            }

            /* M247 扩展：`LOAD_GLOBAL a + LOAD_CONST b + BIN_OP c`（`总 = 总 + 1`）。 */
            case JS_OP_BIN_GC: {
                JVal l = vm->globals[f->names_base + a], r, out;
                if (l.tag == JS_TAG_UNSET) {
                    SAVE_IP();
                    HC(vm, raise_name)((int)a, line, col);
                    goto dispatch_err;
                }
                r = vm->consts[f->consts_base + b];
                retain_val(vm, l); retain_val(vm, r);
                {
                    int fast = binop_fast(c, l, r, &out, vm, line, col);
                    if (fast < 0) {
                        release_val(vm, l); release_val(vm, r);
                        goto dispatch_err;
                    }
                    if (fast == 0) {
                        SAVE_IP();
                        if (HC(vm, binop)(c, &l, &r, &out, line, col) != 0) {
                            release_val(vm, l); release_val(vm, r);
                            goto dispatch_err;
                        }
                    }
                }
                release_val(vm, l); release_val(vm, r);
                PUSH(vm, out);
                break;
            }

            case JS_OP_UNARY_OP: {
                JVal v = POP(vm), out;
                int done = 0;
                if (a == JS_UN_NEG && v.tag == JS_TAG_INT) {
                    if (v.v.i != INT64_MIN) {
                        out = make_int(-v.v.i); done = 1;
                    }
                } else if (a == JS_UN_NEG && v.tag == JS_TAG_FLOAT) {
                    out = make_float(-v.v.d); done = 1;
                } else if (a == JS_UN_NOT) {
                    int t;
                    int ok = truthy_fast(v, vm, &t);
                    if (ok < 0) { release_val(vm, v); goto dispatch_err; }
                    out = make_bool(!t); done = 1;
                }
                if (done) {
                    release_val(vm, v);
                    PUSH(vm, out);
                } else {
                    SAVE_IP();
                    if (HC(vm, unary)(a, &v, &out, line, col) != 0) {
                        release_val(vm, v); goto dispatch_err;
                    }
                    release_val(vm, v);
                    PUSH(vm, out);
                }
                break;
            }

            case JS_OP_COMPARE: {
                JVal r = POP(vm), l = POP(vm), out;
                if (compare_fast(a, l, r, &out)) {
                    release_val(vm, l); release_val(vm, r);
                    PUSH(vm, out);
                } else {
                    SAVE_IP();
                    if (HC(vm, compare)(a, &l, &r, &out, line, col) != 0) {
                        release_val(vm, l); release_val(vm, r);
                        goto dispatch_err;
                    }
                    release_val(vm, l); release_val(vm, r);
                    PUSH(vm, out);
                }
                break;
            }

            case JS_OP_JUMP:
                ip = a;
                break;

            case JS_OP_POP_JUMP_IF_FALSE:
            case JS_OP_POP_JUMP_IF_TRUE: {
                JVal v = POP(vm);
                int t;
                if (truthy_fast(v, vm, &t) < 0) {
                    release_val(vm, v); goto dispatch_err;
                }
                release_val(vm, v);
                if (op == JS_OP_POP_JUMP_IF_FALSE ? !t : t) ip = a;
                break;
            }

            case JS_OP_JUMP_IF_FALSE_OR_POP: {
                JVal v = vm->stack[vm->sp - 1];
                int t;
                if (truthy_fast(v, vm, &t) < 0) goto dispatch_err;
                if (t) {
                    release_val(vm, POP(vm));
                } else {
                    ip = a;
                }
                break;
            }

            case JS_OP_CALL: {
                int nargs = a;
                const int *knames = NULL;
                int nkw = 0;
                if (b >= 0) {
                    knames = vm->kw_flat + vm->kw_off[b];
                    nkw = vm->kw_off[b + 1] - vm->kw_off[b];
                }
                int fn_base = vm->sp - (1 + nargs + nkw);
                JVal fn = vm->stack[fn_base];

                if (fn.tag == JS_TAG_FUNC) {
                    JsFunc *jfn = (JsFunc *)(uintptr_t)fn.v.u;
                    JsCode *sub = &vm->codes[jfn->code_idx];
                    /* 参数从栈上取出（转移所有权） */
                    JVal *args = (JVal *)malloc(
                        (size_t)(nargs > 0 ? nargs : 1) * sizeof(JVal));
                    JVal *kwv = (JVal *)malloc(
                        (size_t)(nkw > 0 ? nkw : 1) * sizeof(JVal));
                    if (!args || !kwv) { free(args); free(kwv);
                        HC(vm, raise_internal)("内存不足"); return -1; }
                    for (int i = 0; i < nargs; i++)
                        args[i] = vm->stack[fn_base + 1 + i];
                    for (int k = 0; k < nkw; k++)
                        kwv[k] = vm->stack[fn_base + 1 + nargs + k];

                    JVal *locals = (JVal *)malloc(
                        (size_t)(sub->nlocals > 0 ? sub->nlocals : 1)
                        * sizeof(JVal));
                    if (!locals) { free(args); free(kwv);
                        HC(vm, raise_internal)("内存不足"); return -1; }
                    for (int i = 0; i < sub->nlocals; i++)
                        locals[i] = make_unset();

                    if (vm->nframes >= JS_MAX_FRAMES) {
                        SAVE_IP();
                        HC(vm, raise_recursion)(line, col);
                        /* 栈上的 fn/args 已被取出，需释放（先释放值再释放数组） */
                        for (int i = 0; i < nargs; i++)
                            release_val(vm, args[i]);
                        for (int k = 0; k < nkw; k++)
                            release_val(vm, kwv[k]);
                        release_val(vm, fn);
                        free(args); free(kwv); free(locals);
                        vm->sp = fn_base;
                        return -1;
                    }

                    /* 帧单元：cellvars 新建；freevars 借用函数对象的 */
                    int ncellvars = sub->ncellvars;
                    int nfreevars = jfn->ncells;
                    JsCell **cells = (JsCell **)malloc(
                        (size_t)(ncellvars + nfreevars > 0
                                 ? ncellvars + nfreevars : 1)
                        * sizeof(JsCell *));
                    if (!cells) { free(args); free(kwv); free(locals);
                        HC(vm, raise_internal)("内存不足"); return -1; }
                    for (int i = 0; i < ncellvars; i++) {
                        cells[i] = (JsCell *)malloc(sizeof(JsCell));
                        if (!cells[i]) { HC(vm, raise_internal)("内存不足"); return -1; }
                        cells[i]->v = make_unset();
                        cells[i]->refcnt = 1;   /* 帧持有 */
                    }
                    for (int i = 0; i < nfreevars; i++) {
                        cells[ncellvars + i] = jfn->cells[i];
                        retain_cell(jfn->cells[i]);
                    }

                    SAVE_IP();
                    if (bind_args(vm, jfn->code_idx, args, nargs,
                                  knames, kwv, nkw, locals,
                                  cells, ncellvars + nfreevars,
                                  jfn->defaults, jfn->ndefaults,
                                  line, col) != 0) {
                        for (int i = 0; i < nargs; i++)
                            release_val(vm, args[i]);
                        for (int k = 0; k < nkw; k++)
                            release_val(vm, kwv[k]);
                        release_val(vm, fn);
                        free(args); free(kwv); free(locals);
                        for (int i = 0; i < ncellvars + nfreevars; i++)
                            release_cell(vm, cells[i]);
                        free(cells);
                        vm->sp = fn_base;
                        return -1;
                    }
                    /* bind_args 采用**借用**语义（M25）：槽位里那份已由它
                       retain，这里释放实参自身的引用，再清栈。 */
                    for (int i = 0; i < nargs; i++)
                        release_val(vm, args[i]);
                    for (int k = 0; k < nkw; k++)
                        release_val(vm, kwv[k]);
                    free(args); free(kwv);

                    /* 清掉栈上的 fn+args+kw（它们的引用已在上一步释放）。
                     * 注意：release_val(fn) 可能 free 掉函数对象（jfn），
                     * 因此必须先保存 code_idx 再释放，避免 use-after-free。 */
                    int fn_code_idx = jfn->code_idx;
                    vm->sp = fn_base;
                    release_val(vm, fn);

                    push_frame(vm, fn_code_idx, fn_base, locals,
                               sub->nlocals, line, col);
                    {
                        JsFrame *nf = &vm->frames[vm->nframes - 1];
                        nf->cells = cells;
                        nf->ncells = ncellvars + nfreevars;
                    }
                    SYNC_FRAME();
                    break;   /* 进入新帧 */
                }

                /* 宿主函数：内建/标准库/Python 生态 */
                {
                    JVal out;
                    SAVE_IP();
                    /* 回调借用栈上的参数 */
                    if (HC(vm, call)(&fn,
                                       &vm->stack[fn_base + 1], nargs,
                                       knames,
                                       &vm->stack[fn_base + 1 + nargs], nkw,
                                       &out, line, col) != 0) {
                        /* 出错：清掉整个调用段 */
                        while (vm->sp > fn_base)
                            release_val(vm, vm->stack[--vm->sp]);
                        goto dispatch_err;
                    }
                    while (vm->sp > fn_base)
                        release_val(vm, vm->stack[--vm->sp]);
                    PUSH(vm, out);
                }
                break;
            }

            case JS_OP_RETURN: {
                JVal value = POP(vm);
                /* try 块内的返回：先找最近的 finally（挂起返回值） */
                if (f->nhandlers > 0) {
                    JsHandler *h = &f->handlers[f->nhandlers - 1];
                    if (h->finally_ip >= 0) {
                        int hsp = h->sp;
                        while (vm->sp > hsp)
                            release_val(vm, vm->stack[--vm->sp]);
                        f->pending_return = 1;
                        f->ret_val = value;
                        f->nhandlers--;   /* 弹出该 handler */
                        ip = h->finally_ip;
                        break;
                    }
                }
                int base = f->base;
                while (vm->sp > base)
                    release_val(vm, vm->stack[--vm->sp]);
                pop_frame(vm, 0);   /* 栈已清，只释放 locals/cells */
                PUSH(vm, value);
                if (vm->nframes <= vm->stop_depth) return 0;
                SYNC_FRAME();
                break;
            }

            case JS_OP_BUILD_CLASS: {
                int nmethods = a;
                int has_base = b;

                JVal name = POP(vm);
                JVal *methods = &vm->stack[vm->sp - nmethods];
                JVal base = make_unset();
                if (has_base) {
                    base = vm->stack[vm->sp - nmethods - 1];
                }
                JVal out;
                SAVE_IP();
                if (HC(vm, make_class)(&name, &base, methods, nmethods,
                                         &out, line, col) != 0) {
                    release_val(vm, name);
                    goto dispatch_err;
                }
                /* 清掉方法/基类/类名 */
                int pop_n = nmethods + (has_base ? 1 : 0);
                while (pop_n-- > 0)
                    release_val(vm, POP(vm));
                release_val(vm, name);
                PUSH(vm, out);
                break;
            }

            case JS_OP_MAKE_FUNCTION: {
                int ncells = b;
                int ndefaults = c;
                JsFunc *jfn = (JsFunc *)malloc(sizeof *jfn);
                if (!jfn) { HC(vm, raise_internal)("内存不足"); return -1; }
                jfn->code_idx = f->codes_base + a;
                jfn->ncells = ncells;
                jfn->ndefaults = ndefaults;
                /* 默认值在栈顶（后压），先弹出（所有权转移，M7） */
                jfn->defaults = (JVal *)malloc(
                    (size_t)(ndefaults > 0 ? ndefaults : 1) * sizeof(JVal));
                if (!jfn->defaults) { free(jfn);
                    HC(vm, raise_internal)("内存不足"); return -1; }
                for (int i = 0; i < ndefaults; i++)
                    jfn->defaults[i] = vm->stack[vm->sp - ndefaults + i];
                vm->sp -= ndefaults;
                jfn->cells = (JsCell **)malloc(
                    (size_t)(ncells > 0 ? ncells : 1) * sizeof(JsCell *));
                if (!jfn->cells) { free(jfn->defaults); free(jfn);
                    HC(vm, raise_internal)("内存不足"); return -1; }
                for (int i = 0; i < ncells; i++) {
                    JVal cv = vm->stack[vm->sp - ncells + i];
                    jfn->cells[i] = (JsCell *)(uintptr_t)cv.v.u;
                }
                vm->sp -= ncells;   /* 所有权转移（LOAD_CELL 时已 retain） */
                jfn->refcnt = 1;
                PUSH(vm, make_func(jfn));
                break;
            }

            case JS_OP_UNPACK: {
                int n = a;
                int star = b;   /* 带星号解包的元素位置（M25）；-1 = 无 */
                JVal v = POP(vm);
                JVal *items = (JVal *)malloc(
                    (size_t)(n > 0 ? n : 1) * sizeof(JVal));
                if (!items) { release_val(vm, v);
                    HC(vm, raise_internal)("内存不足"); return -1; }
                SAVE_IP();
                if (HC(vm, unpack)(&v, n, star, items, line, col) != 0) {
                    release_val(vm, v); free(items);
                    goto dispatch_err;
                }
                release_val(vm, v);
                /* 第一个元素最后压 -> 栈顶（与 vm.py 一致） */
                for (int i = n - 1; i >= 0; i--) {
                    PUSH(vm, items[i]);
                }
                free(items);
                break;
            }

            case JS_OP_LIST_APPEND: {
                JVal val = POP(vm);
                JVal obj = POP(vm);
                SAVE_IP();
                /* M46 阶段一③「延迟合并写」：先攒在 C 侧，等下一个可能
                 * 「观察」到列表的宿主回调之前一次性落盘。
                 * 于是「循环里追加 5000 次」从 5000 次 FFI 往返压成 1 次。
                 * **只对 build_list 造出来的列表攒**（`hkind == HK_LIST`）——那种目标
                 * 必然是 list，落盘用 extend 不会失败，也就不会有「报错该算
                 * 哪一条」的歧义；别的目标照旧同步回调，错误语义不变。
                 * 攒不下（内存不足）同样原地退回同步路径。 */
                if (obj.tag == JS_TAG_HOST
                        && (int)obj.v.u < vm->hcap
                        && vm->hkind[(uint32_t)obj.v.u] == HK_LIST
                        && pa_push(vm, obj, val) == 0) {
                    PUSH(vm, make_null());  /* 追加返回空，保持 CALL 栈语义 */
                    break;
                }
                if (HC(vm, list_append)(&obj, &val, line, col) != 0) {
                    release_val(vm, obj); release_val(vm, val);
                    goto dispatch_err;
                }
                release_val(vm, obj); release_val(vm, val);
                PUSH(vm, make_null());   /* 追加返回空，保持 CALL 栈语义 */
                break;
            }

            case JS_OP_BUILD_SLICE: {
                /* M18：按 a 的位标志（bit0=start,bit1=stop,bit2=step）从栈上
                 * 取分量，缺省位置补 UNSET，交给宿主 make_slice 构造 slice。 */
                JVal start = jsvm_unset(), stop = jsvm_unset(),
                     step = jsvm_unset(), out;
                if (a & 4) step = POP(vm);
                if (a & 2) stop = POP(vm);
                if (a & 1) start = POP(vm);
                SAVE_IP();
                if (HC(vm, make_slice)(&start, &stop, &step, &out,
                                         line, col) != 0) {
                    /* 出错：释放已取出的分量（UNSET 的 release 是 no-op） */
                    release_val(vm, start); release_val(vm, stop);
                    release_val(vm, step);
                    goto dispatch_err;
                }
                release_val(vm, start); release_val(vm, stop);
                release_val(vm, step);
                PUSH(vm, out);
                break;
            }

            case JS_OP_BUILD_LIST: {
                JVal out;
                SAVE_IP();
                if (HC(vm, build_list)(&vm->stack[vm->sp - a], a,
                                         &out, line, col) != 0)
                    goto dispatch_err;
                vm->sp -= a;
                for (int i = 0; i < a; i++)
                    release_val(vm, vm->stack[vm->sp + i]);
                PUSH(vm, out);
                /* M46 阶段一③：记下「这个句柄是纯 list」——后面 `X.追加(v)`
                 * 才敢走「延迟合并写」（见 hkind 字段的注释）。 */
                if (out.tag == JS_TAG_HOST
                        && (int)out.v.u < vm->hcap)
                    vm->hkind[(uint32_t)out.v.u] = HK_LIST;
                break;
            }

            case JS_OP_BUILD_DICT: {
                JVal out;
                SAVE_IP();
                if (HC(vm, build_dict)(&vm->stack[vm->sp - 2 * a], a,
                                         &out, line, col) != 0)
                    goto dispatch_err;
                int n = 2 * a;
                vm->sp -= n;
                for (int i = 0; i < n; i++)
                    release_val(vm, vm->stack[vm->sp + i]);
                PUSH(vm, out);
                /* M46 阶段一④：记下「这个句柄是纯 dict」——后面
                 * `字[键] = 值` 才敢走「延迟合并写」（见 hkind 的注释）。 */
                if (out.tag == JS_TAG_HOST
                        && (int)out.v.u < vm->hcap)
                    vm->hkind[(uint32_t)out.v.u] = HK_DICT;
                break;
            }

            case JS_OP_GET_ATTR: {
                JVal obj = POP(vm), out;
                SAVE_IP();
                /* 🔴 **M280**：名字表加基址（`f->names_base`）。
                 *    M237 给 LOAD_CONST / LOAD_GLOBAL 加了，**漏了属性访问和导入**
                 *    —— 于是「包里的函数用标准库」（`数学.开方`）会在运行期报
                 *    「模块里没有那个成员」（下标指到主程序的名字表里去了）。
                 *    Rust 侧同一处（`lib.rs` 的 GET_ATTR），两边一起改的。 */
                if (HC(vm, getattr)(&obj, f->names_base + a, &out, line, col) != 0) {
                    release_val(vm, obj); goto dispatch_err;
                }
                release_val(vm, obj);
                PUSH(vm, out);
                break;
            }

            /* 方法调用融合（M48 阶段三②）：栈 [obj, 实参...] → 结果。
             *
             * `X.方法(实参)` 本来是 `GET_ATTR` + `CALL` 两条指令，即**两次**
             * 宿主回调。实测每次回调约 4µs（其中必要工作只有 2–3µs，其余是
             * ctypes 编组的固定开销），于是每次方法调用白花约 4µs。
             * 这条指令把两步合成一次回调。
             *
             * ⚠️ 试过两个更「省事」的做法，都行不通，记在这里免得重走：
             *   ① 在 `GET_ATTR` 里向前看那条 `CALL` 直接融合 —— 行不通：
             *      实参是在 GET_ATTR **之后**才逐条压栈的，一跳过就等于
             *      **实参永远没被求值**。
             *   ② 借 `GET_ATTR` 的 `b` 字段当「距离提示」—— 同样因为在
             *      GET_ATTR 处拿不到实参；而且 `1 + 实参数` 对**复合实参**
             *      （`甲.方法(乙.方法2(x))`）也不成立（内层调用占好几条指令）。
             * 所以只能发一条新指令，并且**只发给 C VM**（见编译器侧）。
             *
             * 错误语义与老路径**逐字一致**：老路径里「取属性失败」用 `GET_ATTR`
             * 的行列、「调用体里出错」用 `CALL` 的行列，两者**行相同、列不同**
             * （`甲.方法(...)`：属性名在第 2 列、左括号在第 5 列左右）。
             * 所以编译器把**属性名的列**塞在 `c` 里（属性名所在的位置就是老路径
             * `GET_ATTR` 的位置），这里据此分两次上报：取属性失败用 (line, c)、
             * 调用失败用 (line, col)。 */
            case JS_OP_METHOD_CALL: {
                int nargs = a;
                /* 🔴 **M280**：方法名的下标也要加基址 —— 与 `GET_ATTR` 同一个道理。
                 *    `数学.开方(x)` 在 C VM 上走的是 `METHOD_CALL`（融合指令），
                 *    漏了这里，包里的 `数学.开方` 会去找主程序同下标的那个名字。 */
                int name_idx = f->names_base + b;
                int gcol = c;                 /* 属性名列（= 老 GET_ATTR 的列） */
                int fn_base = vm->sp - (1 + nargs);
                JVal obj = vm->stack[fn_base];
                JVal out;
                SAVE_IP();
                if (HC(vm, method_call)(&obj, name_idx, &vm->stack[fn_base + 1],
                                        nargs, &out, line, gcol,
                                        line, col) != 0)
                    goto dispatch_err;
                while (vm->sp > fn_base)
                    release_val(vm, vm->stack[--vm->sp]);
                PUSH(vm, out);
                break;
            }

            case JS_OP_SET_ATTR: {
                JVal val = POP(vm), obj = POP(vm);
                SAVE_IP();
                if (HC(vm, setattr)(&obj, f->names_base + a, &val, line, col) != 0) {
                    release_val(vm, obj); release_val(vm, val); goto dispatch_err;
                }
                release_val(vm, obj); release_val(vm, val);
                break;
            }

            case JS_OP_GET_ITEM: {
                JVal idx = POP(vm), obj = POP(vm), out;
                SAVE_IP();
                if (HC(vm, getitem)(&obj, &idx, &out, line, col) != 0) {
                    release_val(vm, obj); release_val(vm, idx); goto dispatch_err;
                }
                release_val(vm, obj); release_val(vm, idx);
                PUSH(vm, out);
                break;
            }

            case JS_OP_SET_ITEM: {
                JVal val = POP(vm), idx = POP(vm), obj = POP(vm);
                SAVE_IP();
                /* M46 阶段一④「字典写入延迟合并写」：与 ③ 的追加同一套思路，
                 * 把「循环里 字[键] = 值 N 次」压成 1 次宿主回调。
                 * **只对 build_dict 造出来的字典攒**——别的目标（自定义对象、
                 * 列表下标赋值…）照旧同步回调，语义与报错行号一模一样。 */
                if (obj.tag == JS_TAG_HOST
                        && (int)obj.v.u < vm->hcap
                        && vm->hkind[(uint32_t)obj.v.u] == HK_DICT
                        && pd_push(vm, obj, idx, val, line, col) == 0)
                    break;
                if (HC(vm, setitem)(&obj, &idx, &val, line, col) != 0) {
                    release_val(vm, obj); release_val(vm, idx);
                    release_val(vm, val); goto dispatch_err;
                }
                release_val(vm, obj); release_val(vm, idx);
                release_val(vm, val);
                break;
            }

            case JS_OP_GET_ITER: {
                JVal obj = POP(vm), out;
                int batchable = 0;
                SAVE_IP();
                if (HC(vm, iter_new)(&obj, &out, &batchable,
                                       line, col) != 0) {
                    release_val(vm, obj); goto dispatch_err;
                }
                release_val(vm, obj);
                /* out 是宿主句柄（引用归新迭代器所有），包一层 C 侧缓冲 */
                JsIterC *it = (JsIterC *)malloc(sizeof *it);
                if (!it) {
                    HC(vm, release_handle)((uint32_t)out.v.u);
                    HC(vm, raise_internal)("内存不足"); return -1;
                }
                memset(it, 0, sizeof *it);
                it->refcnt = 1;
                it->host_id = (uint32_t)out.v.u;
                it->batchable = batchable;
                iters_link(vm, it);     /* B2：挂进活跃链，供宿主「变更即失效」用 */
                PUSH(vm, make_iter(it));
                break;
            }

            case JS_OP_FOR_ITER: {
                JVal itv = vm->stack[vm->sp - 1];   /* 借用 */
                if (itv.tag == JS_TAG_ITER) {
                    JsIterC *it = (JsIterC *)(uintptr_t)itv.v.u;
                    /* ⚠️ 缓冲的所有权不变式（M47 修正）：
                     * `it->buf[0 .. nbuf-1]` **每一个都由缓冲区持有引用**，
                     * 消费时**额外** retain 一次给栈。所以
                     *   换批前 → 必须把上一批整段释放（见下面的 release_buf）
                     *   销毁时 → 必须把**整段**释放（见 release_val 的 ITER 分支）
                     * 早先销毁只从 `it->pos` 开始放，等于「消费即转移所有权」，
                     * 与消费处的 retain 配不上——**每消费一个元素漏一份引用**：
                     * 文本 32 字节/元素（一个 `JsStr` 块），列表/字典/函数同理。
                     * 遍历 1000 个文本一次就漏 33KB，LSP / MCP 这类长跑进程会一直涨。 */
                    if (it->pos < it->nbuf) {           /* 缓冲命中：零回调 */
                        JVal v = it->buf[it->pos++];
                        it->consumed++;                 /* B2：交付计数（= 下次取批的起点） */
                        retain_val(vm, v);
                        PUSH(vm, v);
                        break;
                    }
                    if (it->exhausted) {
                        release_val(vm, POP(vm));
                        ip = a;
                        break;
                    }
                    SAVE_IP();
                    /* 换批：先把上一批整段放掉（缓冲持有它们，见上面的不变式） */
                    release_buf(vm, it);
                    int n = 0;
                    JVal hj; memset(&hj, 0, sizeof hj);
                    hj.tag = JS_TAG_HOST; hj.v.u = it->host_id;
                    if (it->batchable) {
                        /* B2（D77 §二）：**从「已交付多少」开始取**，而不是让宿主
                         * 按它自己「读到哪」继续往下读。差别只在「缓冲被丢过」时
                         * 显出来：宿主已经读过、但还没交付的元素，这里要**重新读
                         * 一遍**（那时容器可能已经改了）——拿到的才是活值。
                         * 宿主侧实现见 `cvm_bind._cb_iter_next_batch`。 */
                        if (HC(vm, iter_next_batch)(
                                &hj, it->consumed, it->buf, JS_ITER_BUF, &n,
                                line, col) != 0)
                            goto dispatch_err;
                    } else {
                        JVal out; int done = 0;
                        if (HC(vm, iter_next)(&hj, &out, &done,
                                                line, col) != 0)
                            goto dispatch_err;
                        if (!done) { it->buf[0] = out; n = 1; }
                    }
                    if (n == 0) {
                        it->exhausted = 1;
                        release_val(vm, POP(vm));
                        ip = a;
                        break;
                    }
                    it->nbuf = n; it->pos = 1;
                    it->consumed++;                     /* B2：只算**已交付**的这一个；
                                                         * 缓冲里剩下的还没交付 */
                    retain_val(vm, it->buf[0]);
                    PUSH(vm, it->buf[0]);
                    break;
                }
                /* 防御路径：裸 HOST 迭代器（正常不会出现） */
                JVal out;
                int done = 0;
                SAVE_IP();
                if (HC(vm, iter_next)(&itv, &out, &done, line, col) != 0)
                    goto dispatch_err;
                if (done) {
                    release_val(vm, POP(vm));
                    ip = a;
                } else {
                    PUSH(vm, out);
                }
                break;
            }

            case JS_OP_SETUP_LOOP: {
                if (f->nloops >= JS_MAX_LOOPS) {
                    HC(vm, raise_internal)("循环嵌套太深");
                    return -1;
                }
                f->block_seq++;
                JsLoop *lp = &f->loops[f->nloops++];
                lp->depth = vm->sp;
                lp->cont = a;
                lp->brk = b;
                lp->seq = f->block_seq;
                break;
            }

            case JS_OP_POP_BLOCK:
                if (f->nloops > 0) f->nloops--;
                break;

            case JS_OP_BREAK_LOOP: {
                SAVE_IP();
                if (f->nloops == 0 || signal_needs_dispatch(f)) {
                    /* 循环外的中断 / 循环内 try 里的中断：走异常分发，
                     * 触发 finally，最终仍由循环接住（或冒给用户） */
                    HC(vm, raise_break)(line, col);
                    goto dispatch_err;
                }
                JsLoop *lp = &f->loops[f->nloops - 1];
                while (vm->sp > lp->depth)
                    release_val(vm, vm->stack[--vm->sp]);
                ip = lp->brk;
                break;
            }

            case JS_OP_CONTINUE_LOOP: {
                SAVE_IP();
                if (f->nloops == 0 || signal_needs_dispatch(f)) {
                    HC(vm, raise_continue)(line, col);
                    goto dispatch_err;
                }
                JsLoop *lp = &f->loops[f->nloops - 1];
                while (vm->sp > lp->depth)
                    release_val(vm, vm->stack[--vm->sp]);
                ip = lp->cont;
                break;
            }

            case JS_OP_LOOP_SETUP: {
                JVal n = POP(vm), out;
                if (n.tag == JS_TAG_INT) {
                    /* 快路径 */
                } else {
                    SAVE_IP();
                    if (HC(vm, to_int)(&n, &out, line, col) != 0) {
                        release_val(vm, n); goto dispatch_err;
                    }
                    release_val(vm, n);
                    n = out;
                }
                if (f->locals[a].tag != JS_TAG_UNSET)
                    release_val(vm, f->locals[a]);
                f->locals[a] = n;
                break;
            }

            case JS_OP_IMPORT: {
                JVal out;
                SAVE_IP();
                /* c = 别名下标（-1 表示没别名），宿主据此决定要不要提示遮蔽 */
                if (HC(vm, do_import)(f->names_base + a, b, c, &out, line, col) != 0) goto dispatch_err;
                PUSH(vm, out);
                break;
            }

            case JS_OP_STORE_LAST: {
                JVal v = POP(vm);
                if (vm->last_value.tag != JS_TAG_UNSET)
                    release_val(vm, vm->last_value);
                vm->last_value = v;
                break;
            }

            /* === 异常处理（M5a） === */
            case JS_OP_SETUP_TRY: {
                if (f->nhandlers >= JS_MAX_HANDLERS) {
                    HC(vm, raise_internal)("异常嵌套太深");
                    goto dispatch_err;
                }
                f->block_seq++;
                JsHandler *h = &f->handlers[f->nhandlers++];
                h->catch_ip = a;
                h->finally_ip = b;
                h->sp = vm->sp;
                h->seq = f->block_seq;
                h->region_end = c;      /* 捕获区右边界（M148） */
                break;
            }

            case JS_OP_POP_TRY:
                if (f->nhandlers > 0) f->nhandlers--;
                break;

            case JS_OP_THROW: {
                /* M220：`a == 1` = 裸 `抛出` ⇒ 重抛当前正在处理的异常。
                   值栈上那条 `LOAD_CONST 空` 就是为此压的，这里弹掉不用。 */
                if (a == 1) {
                    JVal cause, exc;
                    (void)POP(vm);
                    SAVE_IP();
                    if (!find_handled(vm, &cause)) {
                        /* 报错直接交给宿主（它把 pending 设好），这里只要跳去分发 */
                        HC(vm, raise_runtime)(
                            "没有正在处理的异常可以重抛 —— 裸「抛出」只能写在"
                            "「捕获」或「最终」里；要抛新错误写 抛出 值错误(\"说明\")",
                            line, col);
                        goto dispatch_err;
                    } else {
                        retain_val(vm, cause);
                        if (HC(vm, make_error)(&cause, line, col, NULL, &exc) != 0) {
                            release_val(vm, cause);
                            goto dispatch_err;
                        }
                        release_val(vm, cause);
                    }
                    clear_pending_err(vm);
                    retain_val(vm, exc);
                    vm->pending_err = exc;
                    goto dispatch_err;
                }
                JVal v = POP(vm), exc, cause;
                SAVE_IP();
                /* 「正在处理的异常」（M148）：`SAVE_IP` 之后才查 ——
                   要用 THROW 这一条指令的 ip 去比捕获区。 */
                int has_cause = find_handled(vm, &cause);
                /* 让宿主把值规范化成异常对象（make_exception） */
                if (HC(vm, make_error)(&v, line, col,
                                       has_cause ? &cause : NULL, &exc) != 0) {
                    release_val(vm, v);
                    goto dispatch_err;
                }
                release_val(vm, v);   /* 值所有权已转移给 exc */
                clear_pending_err(vm);
                retain_val(vm, exc);
                vm->pending_err = exc;
                goto dispatch_err;
            }

            case JS_OP_CHECK_SIGNAL: {
                JVal *top = &vm->stack[vm->sp - 1];
                int sig = 0;
                if (exc_is_signal(vm, top, &sig) != 0) goto dispatch_err;
                if (sig) ip = a;
                break;
            }

            case JS_OP_MATCH_EXC: {
                JVal cond = POP(vm);
                JVal *err = &vm->stack[vm->sp - 1];
                int matched = 0;
                if (HC(vm, match_error)(err, &cond, &matched,
                                          line, col) != 0) {
                    release_val(vm, cond);
                    goto dispatch_err;
                }
                release_val(vm, cond);
                PUSH(vm, make_bool(matched));
                break;
            }

            case JS_OP_END_FINALLY: {
                if (f->pending_return) {
                    /* finally 执行完，继续挂起的返回流程 */
                    f->pending_return = 0;
                    JVal value = f->ret_val;
                    int base = f->base;
                    while (vm->sp > base)
                        release_val(vm, vm->stack[--vm->sp]);
                    pop_frame(vm, 0);
                    PUSH(vm, value);
                    if (vm->nframes <= vm->stop_depth) return 0;
                    SYNC_FRAME();
                    break;
                }
                /* 无挂起返回：检查有没有「待重新抛出的异常」。
                   正常路径走 finally 时 pending_err 是空的（异常根本没发生）；
                   而卸载类信号（`退出`）是**直接跳进 finally_ip** 的，它需要
                   在 finally 跑完后继续向外传播——否则信号就在这里被静静吞掉
                   （实测：`最终` 里的打印执行了，程序却「正常结束」了）。
                   与 Python 的 END_FINALLY「栈顶是异常就重新抛出」同一语义。 */
                if (vm->pending_err.tag != JS_TAG_UNSET) {
                    JVal exc = vm->pending_err;
                    if (dispatch_exception(vm, &exc)) {
                        /* 注意**不能**用 SYNC_FRAME：它会先 SAVE_IP()，把
                           `dispatch_exception` 刚设好的跳转目标冲掉
                           （此时 ip 还指着 END_FINALLY 的下一条）。 */
                        f = &vm->frames[vm->nframes - 1];
                        code = &vm->codes[f->code_idx];
                        instrs = vm->instrs +
                                 (size_t)code->instr_off * 6;
                        ip = f->ip;
                        break;
                    }
                    return -1;
                }
                break;
            }

            case JS_OP_HALT: {
                pop_frame(vm, 1);
                vm->halted = 1;
                if (vm->nframes <= vm->stop_depth) return 0;
                SYNC_FRAME();
                break;
            }

            default: {
                char buf[64];
                snprintf(buf, sizeof buf, "未知指令 %d", op);
                HC(vm, raise_internal)(buf);
                goto dispatch_err;
            }
            }
            continue;

dispatch_err: {
            /* 宿主回调出错：取 pending 异常对象，走结构化分发 */
            JVal exc;
            /* M46 阶段一③：报错前先把攒下的追加落盘——用户可能用
             * `尝试/捕获` 接住这个错，之后再去读那个列表；树遍历那边
             * 追加早就生效了，这里不补一次就是「静默少几条」。 */
            flush_pending(vm);
            /* 先拍「调用链」再取异常对象（M40）：此时帧栈还是完整的。
               取回异常对象会走宿主回调（error_handle），那边只关心异常本身；
               帧信息只能靠这一次快照带出去。 */
            note_frames(vm);
            if (take_pending_err(vm, &exc) != 0) return -1;
            if (dispatch_exception(vm, &exc)) {
                /* 分发成功：帧/ip 已由 dispatch_exception 改好，
                 * 只需重新同步局部（不做 SAVE_IP，避免覆盖新 ip） */
                f = &vm->frames[vm->nframes-1];
                code = &vm->codes[f->code_idx];
                instrs = vm->instrs + (size_t)code->instr_off * 6;
                ip = f->ip;
                continue;
            }
            /* 无人接住：异常对象留在 pending_err，返回错误状态 */
            return -1;
        }
        }
#undef SAVE_IP
#undef SYNC_FRAME
    }
    return 0;
}

/* ------------------------------------------------------------------ */
/* 对外 API                                                             */
/* ------------------------------------------------------------------ */

JSVM_API int jsvm_frame_meta(JsVm *vm, int depth, int *out3) {
    if (depth < 0 || depth >= vm->nframes) return -1;
    JsFrame *f = &vm->frames[vm->nframes - 1 - depth];
    out3[0] = f->code_idx;
    out3[1] = f->call_line;
    out3[2] = f->call_col;
    return 0;
}

JSVM_API int jsvm_dump_locals(JsVm *vm, int depth) {
    if (depth < 0 || depth >= vm->nframes) return -1;
    if (!vm->host || !HC(vm, debug_local)) return 0;
    JsFrame *f = &vm->frames[vm->nframes - 1 - depth];
    JsCode *code = &vm->codes[f->code_idx];
    int ncells = code->ncellvars;
    /* 先局部槽、后单元：与 Code.local_names / cellvars 的排布一致，
       宿主按 (slot, is_cell) 就能还原出名字（它自己那侧有这两张表）。 */
    for (int i = 0; i < f->nlocals; i++) {
        if (f->locals[i].tag == JS_TAG_UNSET) continue;   /* 还没赋值的槽位不显示 */
        if (HC(vm, debug_local)(i, 0, -1, &f->locals[i]) != 0) return -1;
    }
    for (int i = 0; i < ncells; i++) {
        if (!f->cells[i]) continue;
        if (f->cells[i]->v.tag == JS_TAG_UNSET) continue;
        if (HC(vm, debug_local)(i, 1, -1, &f->cells[i]->v) != 0) return -1;
    }
    return 0;
}

JSVM_API int jsvm_dump_globals(JsVm *vm) {
    if (!vm->host || !HC(vm, debug_local)) return 0;
    for (int i = 0; i < vm->nnames; i++) {
        if (vm->globals[i].tag == JS_TAG_UNSET) continue;
        /* is_cell == 2：这是全局，slot 就是名字表下标 */
        if (HC(vm, debug_local)(i, 2, i, &vm->globals[i]) != 0) return -1;
    }
    return 0;
}

/* M237：运行期追加一个模块（`包.加载`）。契约见 jsvm.h 的注释 ——
 * 三条要点：数组由宿主重分配并传新指针；**旧数组必须继续存活**（正在跑的帧把
 * instrs 缓存成了局部指针）；codes 由 C 自己 realloc。 */
JSVM_API int jsvm_append_module(
    JsVm *vm,
    JVal *consts, int nconsts,
    int nnames, JVal *globals_in,
    int32_t *instrs,
    int32_t *code_meta, int ncodes_new,
    int32_t *code_params,
    int32_t *kw_flat, int32_t *kw_off, int nkw,
    int consts_base, int names_base, int kw_base, int codes_base) {
    if (!vm || !code_meta || ncodes_new <= 0) return -1;

    int 旧数 = vm->ncodes;
    JsCode *p = (JsCode *)realloc(vm->codes,
                                  (size_t)(旧数 + ncodes_new) * sizeof(JsCode));
    if (!p) return -1;
    vm->codes = p;

    for (int i = 0; i < ncodes_new; i++) {
        const int32_t *m = code_meta + (size_t)i * 6;
        JsCode *c = &vm->codes[旧数 + i];
        c->instr_off  = m[0];
        c->ninstrs    = m[1];
        c->nlocals    = m[2];
        c->ncellvars  = m[3];
        c->nparams    = m[4];
        c->params_off = m[5];
        /* 新模块的代码都带上同一个基址 —— 取 const/name/code/kw 时加它 */
        c->consts_base = consts_base;
        c->names_base  = names_base;
        c->kw_base     = kw_base;
        c->codes_base  = codes_base;
    }
    vm->ncodes = 旧数 + ncodes_new;

    /* 换表指针（宿主保证新数组的前面部分是旧内容的拷贝） */
    if (consts) { vm->consts = consts; vm->nconsts = nconsts; }
    if (globals_in) { vm->globals = globals_in; vm->nnames = nnames; }
    if (instrs) vm->instrs = instrs;
    if (code_params) vm->code_params = code_params;
    if (kw_flat) vm->kw_flat = kw_flat;
    if (kw_off) vm->kw_off = kw_off;
    if (nkw >= 0) vm->nkw = nkw;
    return 0;
}

/* M237：跑指定代码块（运行期加载包跑的是**包的主代码**）。
 *
 * 🔴 **可以重入**：`run_loop` 的停止条件是 `vm->nframes > vm->stop_depth`，
 * 所以这里把 `stop_depth` 临时抬到「当前帧数」—— 跑完包的主帧就返回，
 * 不会把外层（正在跑的宿主程序）也带走。跑完恢复原值。
 * 所有局部状态（instrs/ip/f）都在 `run_loop` 的栈上，递归调用各有一份。 */
JSVM_API int jsvm_run_code(JsVm *vm, int code_idx) {
    if (!vm || vm->halted) return 0;
    if (code_idx < 0 || code_idx >= vm->ncodes) return -1;
    JsCode *code = &vm->codes[code_idx];
    JVal *locals = (JVal *)malloc(
        (size_t)(code->nlocals > 0 ? code->nlocals : 1) * sizeof(JVal));
    if (!locals) return -1;
    for (int i = 0; i < code->nlocals; i++) locals[i] = make_unset();

    int ncellvars = code->ncellvars;
    JsCell **cells = NULL;
    if (ncellvars > 0) {
        cells = (JsCell **)malloc((size_t)ncellvars * sizeof(JsCell *));
        if (!cells) { free(locals); return -1; }
        for (int i = 0; i < ncellvars; i++) {
            cells[i] = (JsCell *)malloc(sizeof(JsCell));
            if (!cells[i]) {
                free(locals);
                for (int j = 0; j < i; j++) free(cells[j]);
                free(cells);
                return -1;
            }
            cells[i]->v = make_unset();
            cells[i]->refcnt = 1;
        }
    }

    int 旧stop = vm->stop_depth;
    vm->stop_depth = vm->nframes;      /* 只跑到「这一帧返回」 */
    if (push_frame(vm, code_idx, 0, locals, code->nlocals, 0, 0) != 0) {
        vm->stop_depth = 旧stop;
        free(locals);
        for (int i = 0; i < ncellvars; i++) free(cells[i]);
        free(cells);
        return -1;
    }
    JsFrame *f = &vm->frames[vm->nframes - 1];
    f->cells = cells;
    f->ncells = ncellvars;
    int rc = run_loop(vm);
    vm->stop_depth = 旧stop;
    return rc;
}

JSVM_API int jsvm_run(JsVm *vm) {
    if (vm->halted) return 0;
    vm->stop_depth = 0;
    JsCode *main = &vm->codes[vm->main_idx];
    JVal *locals = (JVal *)malloc(
        (size_t)(main->nlocals > 0 ? main->nlocals : 1) * sizeof(JVal));
    if (!locals) return -1;
    for (int i = 0; i < main->nlocals; i++) locals[i] = make_unset();

    int ncellvars = main->ncellvars;
    JsCell **cells = NULL;
    if (ncellvars > 0) {
        cells = (JsCell **)malloc(
            (size_t)ncellvars * sizeof(JsCell *));
        if (!cells) { free(locals); return -1; }
        for (int i = 0; i < ncellvars; i++) {
            cells[i] = (JsCell *)malloc(sizeof(JsCell));
            if (!cells[i]) { free(locals); return -1; }
            cells[i]->v = make_unset();
            cells[i]->refcnt = 1;
        }
    }
    if (push_frame(vm, vm->main_idx, 0, locals, main->nlocals, 0, 0) != 0) {
        free(locals);
        for (int i = 0; i < ncellvars; i++) free(cells[i]);
        free(cells);
        return -1;
    }
    JsFrame *f = &vm->frames[vm->nframes - 1];
    f->cells = cells;
    f->ncells = ncellvars;
    int rc = run_loop(vm);
    /* 收尾：把 C 侧攒下的追加落盘（M46 阶段一③）。程序正常跑完时，
     * 最后那批追加后面已经没有「宿主回调」去触发冲刷，必须在这里补一次。 */
    if (flush_pending(vm) != 0 && rc == 0) rc = -1;
    return rc;
}

JSVM_API void jsvm_get_last(JsVm *vm, JVal *out) { *out = vm->last_value; }

/* M240 / W7：这个函数值有几个形参（不是函数就返回 -1）。
 * 用途：`二分查找` 的第 5 参要「取键函数」（收 1 个元素），而清单里常写成
 * 「比较函数」⇒ 用户传 `比较(a, b)`。宿主侧要在**调用前**说清，
 * 但 `CvmFunction` 在 Python 侧只有一个 C 句柄 —— 形参数只能由 C 侧给。 */
JSVM_API int jsvm_function_nparams(JsVm *vm, JVal fn) {
    if (!vm || fn.tag != JS_TAG_FUNC) return -1;
    int ci = ((JsFunc *)(uintptr_t)fn.v.u)->code_idx;
    if (ci < 0 || ci >= vm->ncodes) return -1;
    return vm->codes[ci].nparams;
}

/* 基石函数回流：Python 侧持有/释放 */
JSVM_API int jsvm_func_retain(JsVm *vm, JVal *fv) {
    (void)vm;
    if (fv->tag != JS_TAG_FUNC) return -1;
    retain_func((JsFunc *)(uintptr_t)fv->v.u);
    return 0;
}

JSVM_API int jsvm_func_release(JsVm *vm, JVal *fv) {
    (void)vm;
    if (fv->tag != JS_TAG_FUNC) return -1;
    release_func(vm, (JsFunc *)(uintptr_t)fv->v.u);
    return 0;
}

/* Python 高阶函数回调基石函数（重入）。参数为借用；
 * 出错时宿主已存 pending。 */
JSVM_API int jsvm_call_function(JsVm *vm, JVal *fv,
                       JVal *args, int nargs,
                       const int *kwname_idx, JVal *kwvals, int nkw,
                       JVal *out, int call_line, int call_col) {
    if (fv->tag != JS_TAG_FUNC) return -1;
    JsFunc *jfn = (JsFunc *)(uintptr_t)fv->v.u;
    JsCode *sub = &vm->codes[jfn->code_idx];

    /* 借用参数 → 复制并 retain（bind 后再统一 release） */
    JVal *cargs = (JVal *)malloc(
        (size_t)(nargs > 0 ? nargs : 1) * sizeof(JVal));
    JVal *ckwv = (JVal *)malloc(
        (size_t)(nkw > 0 ? nkw : 1) * sizeof(JVal));
    if (!cargs || !ckwv) { free(cargs); free(ckwv); return -1; }
    for (int i = 0; i < nargs; i++) { cargs[i] = args[i]; retain_val(vm, cargs[i]); }
    for (int k = 0; k < nkw; k++) { ckwv[k] = kwvals[k]; retain_val(vm, ckwv[k]); }

    JVal *locals = (JVal *)malloc(
        (size_t)(sub->nlocals > 0 ? sub->nlocals : 1) * sizeof(JVal));
    if (!locals) { free(cargs); free(ckwv); return -1; }
    for (int i = 0; i < sub->nlocals; i++) locals[i] = make_unset();

    /* 帧边界：内层 run_loop 只跑到本函数那一层 */
    int saved_depth = vm->stop_depth;
    vm->stop_depth = vm->nframes;

    if (vm->nframes >= JS_MAX_FRAMES) {
        HC(vm, raise_recursion)(0, 0);
        goto fail;
    }

    int ncellvars = sub->ncellvars;
    int nfreevars = jfn->ncells;
    JsCell **cells = (JsCell **)malloc(
        (size_t)(ncellvars + nfreevars > 0
                 ? ncellvars + nfreevars : 1) * sizeof(JsCell *));
    if (!cells) goto fail;
    for (int i = 0; i < ncellvars; i++) {
        cells[i] = (JsCell *)malloc(sizeof(JsCell));
        if (!cells[i]) goto fail;
        cells[i]->v = make_unset();
        cells[i]->refcnt = 1;
    }
    for (int i = 0; i < nfreevars; i++) {
        cells[ncellvars + i] = jfn->cells[i];
        retain_cell(jfn->cells[i]);
    }

    if (bind_args(vm, jfn->code_idx, cargs, nargs,
                  kwname_idx, ckwv, nkw, locals,
                  cells, ncellvars + nfreevars,
                  jfn->defaults, jfn->ndefaults,
                  /* ⚠️ **参数绑定的报错位置用调用点**（R6.7）：宿主传下来的
                     `call_line, call_col` 就是「谁触发了这次回流」。以前写
                     0,0 → 报错退回函数的**定义处**（`line or code.firstlineno`），
                     而树遍历/Python VM/Node/Rust 都报**调用点**。
                     同一件事三个执行器给两个答案，违反「三执行器语义必须一致」。 */
                  call_line, call_col) != 0)
        goto fail;

    int base = vm->sp;
    PUSH(vm, make_null());    /* 返回值占位 */
    if (push_frame(vm, jfn->code_idx, base, locals, sub->nlocals,
                   call_line, call_col) != 0)
        goto fail;
    {
        JsFrame *nf = &vm->frames[vm->nframes - 1];
        nf->cells = cells;
        nf->ncells = ncellvars + nfreevars;
    }

    /* 记住进入前的帧数，跑回到该层即结束 */
    int entry = vm->nframes - 1;
    if (run_loop(vm) != 0) {
        vm->stop_depth = saved_depth;   /* 出错也要恢复边界 */
        return -1;
    }

    /* run_loop 会把 RETURN 值留在 base；帧已弹 */
    vm->stop_depth = saved_depth;
    while (vm->nframes > entry) pop_frame(vm, 1);
    *out = vm->stack[base];
    vm->sp = base;            /* 值所有权转移给调用者（out） */
    /* 释放借用的参数 */
    for (int i = 0; i < nargs; i++) release_val(vm, cargs[i]);
    for (int k = 0; k < nkw; k++) release_val(vm, ckwv[k]);
    free(cargs); free(ckwv);
    /* M46 阶段一③：这是「回到宿主」的边界——宿主马上可能读那个列表，
     * 所以攒下的追加必须在这里落盘。 */
    flush_pending(vm);
    return 0;

fail:
    vm->stop_depth = saved_depth;
    for (int i = 0; i < nargs; i++) release_val(vm, cargs[i]);
    for (int k = 0; k < nkw; k++) release_val(vm, ckwv[k]);
    free(cargs); free(ckwv); free(locals);
    flush_pending(vm);        /* 同理：出错也可能被上层接住后继续读列表 */
    return -1;
}

/* 宿主把 Python 侧的基石函数值重新包装成 FUNC（如列表里存着回调） */
JSVM_API int jsvm_new_func_from(JsVm *vm, JVal *proto, JVal *out) {
    /* proto 必须是 FUNC（由宿主从 CvmFunction 还原） */
    if (proto->tag != JS_TAG_FUNC) return -1;
    JsFunc *src = (JsFunc *)(uintptr_t)proto->v.u;
    JsFunc *jfn = (JsFunc *)malloc(sizeof *jfn);
    if (!jfn) return -1;
    jfn->code_idx = src->code_idx;
    jfn->ncells = src->ncells;
    jfn->cells = (JsCell **)malloc(
        (size_t)(src->ncells > 0 ? src->ncells : 1) * sizeof(JsCell *));
    if (!jfn->cells) { free(jfn); return -1; }
    for (int i = 0; i < src->ncells; i++) {
        jfn->cells[i] = src->cells[i];
        retain_cell(jfn->cells[i]);
    }
    jfn->ndefaults = src->ndefaults;
    jfn->defaults = (JVal *)malloc(
        (size_t)(src->ndefaults > 0 ? src->ndefaults : 1) * sizeof(JVal));
    if (!jfn->defaults) { free(jfn->cells); free(jfn); return -1; }
    for (int i = 0; i < src->ndefaults; i++) {
        jfn->defaults[i] = src->defaults[i];
        retain_val(vm, jfn->defaults[i]);
    }
    jfn->refcnt = 1;
    *out = make_func(jfn);
    return 0;
}

/* 宿主读取 FUNC 的原始 JVal（CvmFunction 保活用） */
JSVM_API void jsvm_func_raw(JsVm *vm, JVal *fv, JVal *out) {
    (void)vm;
    *out = *fv;
}

/* 供宿主在回调里对借用值做 retain/release（如转换后延长生命） */
JSVM_API int jsvm_retain(JsVm *vm, JVal *v) { retain_val(vm, *v); return 0; }
JSVM_API int jsvm_release(JsVm *vm, JVal *v) { release_val(vm, *v); return 0; }

/* FUNC → 代码对象下标（宿主取名/报错用）；非 FUNC 返回 -1 */
JSVM_API int jsvm_func_code(JsVm *vm, JVal *fv) {
    (void)vm;
    if (fv->tag != JS_TAG_FUNC) return -1;
    return ((JsFunc *)(uintptr_t)fv->v.u)->code_idx;
}

/* 全局槽是否已赋值（宿主报错时惰性构建建议池用） */
JSVM_API int jsvm_global_set(JsVm *vm, int idx) {
    if (idx < 0 || idx >= vm->nnames) return 0;
    return vm->globals[idx].tag != JS_TAG_UNSET;
}

/* 取回无人接住的异常对象（宿主重新抛出用）。取出后 C 侧不再持有。 */
JSVM_API void jsvm_take_pending_err(JsVm *vm, JVal *out) {
    *out = vm->pending_err;
    vm->pending_err = make_unset();
}
