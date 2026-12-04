/* 基石的嵌入层 —— C ABI 头文件（M251）
 *
 * 这是**唯一**要 `#include` 的东西。不依赖任何第三方头，只用 `stddef.h`。
 *
 * ## 最小用法
 *
 * ```c
 * JishiVm *vm = jishi_embed_new();
 * if (jishi_embed_run_source(vm, "打印(\"你好\")", "a.jsh") != 0) {
 *     char *e = jishi_embed_last_error(vm);
 *     fprintf(stderr, "%s", e);
 *     jishi_embed_free_string(e);
 * }
 * jishi_embed_free(vm);
 * ```
 *
 * ## 三条铁律
 *
 * 1. **所有 `char *` 都要用 `jishi_embed_free_string` 还**，不要 `free()`
 *    （Windows 上 Rust 与你的 CRT 可能不是同一个堆）。
 * 2. **一个 VM 只在创建它的线程上用**（VM 里有 thread_local 的东西）。
 *    要并发就每线程一个 VM —— 它们之间不共享状态，这是有意的。
 * 3. **`jishi_embed_version` 返回的是静态串，不要释放**。
 *
 * ## 没有的东西（有意）
 *
 * 没有「取返回值」的 API。基石程序的「结果」就是它打印出来的东西。
 * 让 VM 返回一个值再让 C 理解它，需要一整套跨语言值系统（值有 15 个变体、
 * 字典是自定义结构）—— 那是另一个数量级的工作，而且宿主要它干什么？
 * 多半只是「跑个脚本改个状态」。真要双向传值，用 `输入` / 打印两边约定的文本协议。
 */

#ifndef JISHI_EMBED_H
#define JISHI_EMBED_H

#include <stddef.h>

#ifdef __cplusplus
extern "C" {
#endif

/* ---- 导出宏：Windows 要 dllexport，别的平台看可见性 ---- */
#if defined(_WIN32)
#  define JISHI_API __declspec(dllexport)
#elif defined(__GNUC__)
#  define JISHI_API __attribute__((visibility("default")))
#else
#  define JISHI_API
#endif

/* 不透明句柄 —— C 侧只见指针，不见布局（以后加字段不破 ABI）。 */
typedef struct JishiVm JishiVm;

/* 宿主 I/O 回调。两个回调都可以是 NULL（那个方向退回默认：stdout / stdin）。 */
typedef struct HostIo {
    /* 写一段文本（脚本的 `打印`）。`n` 是**字节数**，内容可能含 '\0'，别当 C 串。 */
    void (*write)(void *ud, const char *text, size_t n);
    /* 读一行（脚本的 `输入()`）。返回 **malloc 出来的** 字符串，引擎会 free 它。
     * 返回 NULL = 输入结束（基石里对应 `E2010 输入结束`）。 */
    char *(*read_line)(void *ud);
    /* 原样传回给上面两个。 */
    void *ud;
} HostIo;

/* ---- 生命周期 ---- */
JISHI_API JishiVm *jishi_embed_new(void);
JISHI_API void jishi_embed_free(JishiVm *vm);

/* ---- 配置 ---- */
JISHI_API void jishi_embed_set_io(JishiVm *vm, HostIo io);

/* ---- 编译与执行 ---- */
/* 跑源码。返 0 成功 / 非 0 失败。每次调用都重新编译。 */
JISHI_API int jishi_embed_run_source(JishiVm *vm, const char *src,
                                     const char *filename);
/* 跑字节码 JSON（`jishi_embed_compile` 的产物，或 `jishi --dump-bytecode`）。
 * 游戏引擎该走这条：启动时编译一次，之后每帧跑字节码。 */
JISHI_API int jishi_embed_run_bytecode(JishiVm *vm, const char *json);
/* 预编译：源码 → 字节码 JSON（malloc 出来的，用完 free_string）。
 * 失败返 NULL（错误在 last_error 里）。 */
JISHI_API char *jishi_embed_compile(const char *src, const char *filename);

/* **取走**这次调用攒下的输出（malloc 出来的，用完 free_string）。
 * 没输出返 NULL。
 *
 * 🔴 为什么需要它：嵌入方（游戏引擎、编辑器回调）是**一次调用一个结果**的，
 * 同一个 VM 会被反复调 —— 只读不拿，第二次就把第一次的输出再带一遍。
 * 也正因为这个，「没设 io 时不写 stdout」：输出留在 VM 里等你来取。 */
JISHI_API char *jishi_embed_take_output(JishiVm *vm);

/* ---- 错误与内存 ---- */
/* 上一次的错误（**渲染好的完整文本**：源码行 + ^ + 调用链 + 修法建议）。
 * 没错误返 NULL。必须 free_string。 */
JISHI_API char *jishi_embed_last_error(JishiVm *vm);
/* 释放本层返回过的任何 char *。**不要用 free()**。 */
JISHI_API void jishi_embed_free_string(char *p);

/* ---- 版本 ---- */
/* 静态串（如 "0.3.8"），**不要释放**。 */
JISHI_API const char *jishi_embed_version(void);

#ifdef __cplusplus
}
#endif

#endif /* JISHI_EMBED_H */
