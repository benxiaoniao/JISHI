/* 嵌入基石的最小例子（M251）。
 *
 * 编译（Linux / macOS）：
 *     cc main.c -L../../.. -ljishi_embed -o demo
 *     ./demo
 *
 * 编译（Windows + MinGW）：
 *     gcc main.c -L<dll 所在目录> -ljishi_embed -o demo.exe
 *     demo.exe
 *
 * ⚠️ **运行时要找得到 dll**（Windows 把它和 demo.exe 放一起，或加进 PATH）。
 *
 * 这个程序做的事：
 *   ① 建一个 VM
 *   ② 把 `打印` / `输入` 接管到自己的回调（不进 stdout，直接拼进一个缓冲区）
 *   ③ 跑一段基石源码
 *   ④ 故意跑一段**会报错**的，看错误文本长什么样
 *
 * 为什么值得看这个文件：嵌入一个语言引擎最容易踩的三件事 ——
 *   **输出往哪走**（不能让脚本直接写宿主的 stdout，宿主可能要重定向）、
 *   **错误怎么拿**（要拿到**渲染好的**文本，不是错误码）、
 *   **内存谁负责**（跨 CRT 的 free 会崩，所以本层给了专门的释放函数）。
 */

#include <stdio.h>
#include <string.h>

/* 真实项目里把这段换成 `#include "jishi_embed.h"`（见 examples/embed/c/jishi_embed.h） */
#include "jishi_embed.h"

/* ---- 宿主自己的输出缓冲：脚本的 `打印` 落在这里，宿主想怎么处理都行 ---- */
static char 缓冲[4096];
static size_t 已用 = 0;

static void 我的写(void *ud, const char *text, size_t n)
{
    (void)ud;
    if (已用 + n >= sizeof(缓冲)) {
        n = sizeof(缓冲) - 已用 - 1;
    }
    memcpy(缓冲 + 已用, text, n);
    已用 += n;
    缓冲[已用] = '\0';
}

/* `输入()` 走到这里。返回 malloc 的字符串（引擎会 free 它）。 */
static char *我的读(void *ud)
{
    (void)ud;
    return NULL;  /* 这个例子不喂输入 ⇒ 基石里对应「输入结束」 */
}

static void 清空(void)
{
    已用 = 0;
    缓冲[0] = '\0';
}

int main(void)
{
    JishiVm *vm = jishi_embed_new();
    if (!vm) {
        fprintf(stderr, "建不出 VM（内存不够？）\n");
        return 1;
    }

    HostIo io;
    io.write = 我的写;
    io.read_line = 我的读;
    io.ud = NULL;
    jishi_embed_set_io(vm, io);

    printf("引擎版本：%s\n\n", jishi_embed_version());

    /* ---------- ① 正常跑 ---------- */
    清空();
    const char *源 =
        /* ⚠️ 这里要用**别名导入**：`导入 文本` 会把内建 `文本(值)` 遮掉，
         * 而下面两个都要用（`文本(总)` 转字符串 + `文本.小数位` 格式化）。
         * 这是基石实际会踩的坑（语言卡「坑段」第 2 条），示例里照正确的写。 */
        "导入 文本 为 文本库\n"
        "令 分数们 = [88, 92, 79]\n"
        "令 总 = 0\n"
        "遍历 分 在 分数们：\n"
        "    总 = 总 + 分\n"
        "打印(\"总分 \" + 文本(总))\n"
        "打印(\"平均 \" + 文本库.小数位(总 / 长度(分数们), 1))\n";

    int 码 = jishi_embed_run_source(vm, 源, "游戏脚本.jsh");
    if (码 != 0) {
        char *err = jishi_embed_last_error(vm);
        fprintf(stderr, "【意外】跑挂了：\n%s\n", err ? err : "(没有错误文本)");
        jishi_embed_free_string(err);
        jishi_embed_free(vm);
        return 1;
    }
    printf("---------- 脚本输出 ----------\n%s", 缓冲);
    printf("------------------------------\n\n");

    /* ---------- ② 故意报错：看错误文本 ---------- */
    清空();
    const char *坏 =
        "令 甲 = 10\n"
        "令 乙 = 0\n"
        "打印(甲 / 乙)\n";

    码 = jishi_embed_run_source(vm, 坏, "坏脚本.jsh");
    printf("报错的返回码：%d（非 0 = 失败，符合预期）\n", 码);
    if (码 != 0) {
        char *err = jishi_embed_last_error(vm);
        printf("---------- 错误文本 ----------\n%s\n", err ? err : "(空)");
        printf("------------------------------\n");
        /* 🔴 必须用引擎的释放函数，不要 free() ——
         * Windows 上 Rust 和你的 CRT 可能不是同一个堆，free 会崩。 */
        jishi_embed_free_string(err);
    }

    /* ---------- ③ 预编译：游戏引擎该走这条路 ---------- */
    char *bytecode = jishi_embed_compile("打印(1 + 2)\n", "预编译.jsh");
    if (bytecode) {
        printf("\n预编译出 %zu 字节字节码\n", strlen(bytecode));
        /* 之后用 jishi_embed_run_bytecode(vm, bytecode) 跑 —— 不必再解析源码 */
        jishi_embed_free_string(bytecode);
    }

    jishi_embed_free(vm);
    printf("\n✓ 嵌入跑通了\n");
    return 0;
}
