/* 基石 × Godot 4 —— GDExtension 桥（M252）
 *
 * ## 这个文件证明的事
 *
 * 基石的**嵌入层**（M251，`jishi_embed_*`）能挂进 Godot 4 当**同进程**脚本引擎 ——
 * 不是 `OS.execute` 起子进程（那是「调外部命令」：每次几十到几百毫秒、还要走文件）。
 *
 * ## 为什么是**纯 C**，不用 godot-cpp
 *
 * godot-cpp 要拉一个 C++ 依赖树 + SCons，而本项目原则是**零第三方依赖**。
 * Godot 官方给了「直接用 C API」的路子，虽然啰嗦，但**只要一个 gcc**。
 *
 * ## 注册的东西
 *
 * 一个类 `Jishi`（继承 `RefCounted`），一个方法：
 *
 * | 方法 | 签名 | 说明 |
 * |---|---|---|
 * | `跑` | `(源码: String) -> int` | 跑一段基石源码；**0 = 成功，非 0 = 失败** |
 *
 * 脚本的输出走 **Godot 的控制台**（`print_error` —— 显示成红色，这是这一版的
 * 一个**已知不完美**，见下面「为什么不是 String」）。
 *
 * ## 🔴 为什么返回值是 `int`，不是 String
 *
 * 造一个 String **返回**给 GDScript，在 GDExtension 的 C API 里是这么一个链条：
 *
 * ① `string_new_with_utf8_chars_and_len` 造临时 String（需要一块**大小未知**的存储，
 *    `String` 在 C 侧是不透明的）；
 * ② `variant_from_type_constructor(TYPE_STRING)(r_ret, &临时)` 复制进返回值；
 * ③ **临时 String 要销毁** —— 但 `gdextension_interface.h` 里**没有 `string_destroy`**！
 *    只能绕道 `variant_destroy`，而 Variant 的大小同样是**不透明**的。
 * ⇒ 每调一次就漏一份字符串内存。
 *
 * 「**收**一个 String 参数」则完全没有这个问题：那是引擎的入参，
 * 用 `variant_get_ptr_internal_getter(TYPE_STRING)` 拿内部指针 + `to_utf8_chars`
 * 读出来就行，**没有所有权问题**。
 *
 * ⇒ 所以这一版：**收到 String → 跑 → 返回 int**，输出打到控制台。
 * 等确认这套跑通，再回头解决「返回字符串」（那时值得认真做，因为它是真需求）。
 *
 * ## 🔴 四个实测踩出来的坑
 *
 * 1. **`classdb_register_extension_class` 在 4.2 废弃**，要用 `..._class6` +
 *    `GDExtensionClassCreationInfo6`（比旧的多 `is_exposed`）。
 * 2. **注册必须在 `initialize` 回调里**，按 `GDEXTENSION_INITIALIZATION_SCENE`
 *    判断 —— 直接在 `library_init` 里注册不会生效（引擎还没到那个阶段）。
 * 3. **`create_instance_func` 里必须 `object_set_instance`**，否则方法回调里的
 *    `p_instance` 是垃圾（症状：崩，或者数据错乱）。
 * 4. **`variant_get_ptr_internal_getter` 不是接口名** —— 接口叫
 *    `variant_get_ptr_internal_getter`，但**类型**叫
 *    `GDExtensionInterfaceGetVariantGetInternalPtrFunc`，而且它是**按类型取**
 *    （`(TYPE_STRING)` → 得到一个函数指针 → 再调它拿 `String*`）。两层。
 *
 * ## 编译
 *
 * 见 README.md（一条 gcc 命令）。
 */

#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "gdextension_interface.h"
#include "jishi_embed.h"

/* 不透明类型在 C 侧只需要一个**字节缓冲**。Godot 的 `String` / `StringName`
 * 内部是一个 COW 指针（8 字节），32 字节留足余量。
 * ⚠️ 别试图 `#include <string>` 或用 `String` 这个名字 —— 那是 godot-cpp（C++）。 */
typedef struct { uint8_t _pad[32]; } JishiOpaque;

/* ------------------------------------------------------------------------- */
/* 抓下来的 interface 函数                                                    */
/* ------------------------------------------------------------------------- */

static GDExtensionInterfaceStringNameNewWithUtf8CharsAndLen ptr_sname_new;
static GDExtensionInterfaceStringToUtf8Chars ptr_str_to_utf8;
static GDExtensionInterfaceGetVariantGetInternalPtrFunc ptr_internal_getter;
static GDExtensionInterfacePrintError ptr_print_error;
static GDExtensionInterfaceGetVariantFromTypeConstructor ptr_var_from_type;
static GDExtensionVariantFromTypeConstructorFunc ptr_int_to_var;
static GDExtensionInterfaceClassdbConstructObject ptr_construct;
static GDExtensionInterfaceObjectSetInstance ptr_obj_set_instance;
static GDExtensionInterfaceClassdbRegisterExtensionClass6 ptr_register_class;
static GDExtensionInterfaceClassdbRegisterExtensionClassMethod ptr_register_method;

/* ------------------------------------------------------------------------- */
/* 每个实例的私有数据                                                         */
/* ------------------------------------------------------------------------- */

typedef struct {
    JishiVm *vm;
} JishiInstance;

/* ------------------------------------------------------------------------- */
/* 从 Variant 读 String 参数                                                  */
/* ------------------------------------------------------------------------- */

/** 把第 `idx` 个参数当 String 读成 UTF-8（调用方 free）。失败返 NULL。 */
static char *取字符串(const GDExtensionConstVariantPtr *args, GDExtensionInt idx) {
    /* ① 按类型拿「内部指针 getter」（每次调都取一次，~一个函数指针的代价；
     *    真要省可以缓存，但这里一次调用一次，没必要）。 */
    GDExtensionVariantGetInternalPtrFunc getter =
        ptr_internal_getter(GDEXTENSION_VARIANT_TYPE_STRING);
    if (!getter) {
        return NULL;
    }
    /* ② 调它拿 `String*`（引擎的入参，**不归我们管**，不要释放） */
    const void *s = getter((GDExtensionVariantPtr)args[idx]);
    if (!s) {
        return NULL;
    }
    /* ③ 先问长度（传 NULL / 0），再分配、再真读 */
    GDExtensionInt n = ptr_str_to_utf8((GDExtensionConstStringPtr)s, NULL, 0);
    if (n < 0) {
        return NULL;
    }
    char *buf = (char *)malloc((size_t)n + 1);
    if (!buf) {
        return NULL;
    }
    ptr_str_to_utf8((GDExtensionConstStringPtr)s, buf, n + 1);
    buf[n] = '\0';
    return buf;
}

/* ------------------------------------------------------------------------- */
/* 实例生命周期                                                               */
/* ------------------------------------------------------------------------- */

/** 造一个 StringName 到调用方给的缓冲里（`JishiOpaque` 是 32 字节，够）。 */
static void 造名(JishiOpaque *buf, const char *s) {
    ptr_sname_new((GDExtensionUninitializedStringNamePtr)buf, s,
                  (GDExtensionInt)strlen(s));
}

static GDExtensionObjectPtr 建实例(void *class_ud, GDExtensionBool 通知) {
    (void)class_ud;
    (void)通知;
    /* `classdb_construct_object` 只收一个 `StringName*`（父类名） */
    JishiOpaque 父 = {{0}};
    造名(&父, "RefCounted");
    GDExtensionObjectPtr obj = ptr_construct((GDExtensionConstStringNamePtr)&父);
    if (!obj) {
        return NULL;
    }
    JishiInstance *inst = (JishiInstance *)calloc(1, sizeof(JishiInstance));
    if (inst) {
        inst->vm = jishi_embed_new();
    }
    /* ⚠️ **必须**绑上，否则方法回调里的 `p_instance` 是垃圾。
     * `object_set_instance(o, classname, instance)` —— **要类名**（3 个参数）。 */
    JishiOpaque 类 = {{0}};
    造名(&类, "Jishi");
    ptr_obj_set_instance(obj, (GDExtensionConstStringNamePtr)&类, inst);
    return obj;
}

static void 毁实例(void *class_ud, GDExtensionClassInstancePtr p) {
    (void)class_ud;
    JishiInstance *inst = (JishiInstance *)p;
    if (!inst) {
        return;
    }
    if (inst->vm) {
        jishi_embed_free(inst->vm);
    }
    free(inst);
}

/* ------------------------------------------------------------------------- */
/* 方法：跑(源码) -> int                                                      */
/* ------------------------------------------------------------------------- */

static void 方法_跑(void *ud, GDExtensionClassInstancePtr p,
                   const GDExtensionConstVariantPtr *args, GDExtensionInt argc,
                   GDExtensionVariantPtr r_ret, GDExtensionCallError *r_err) {
    (void)ud;
    (void)r_ret;    /* 返回 int —— 但 int 也要写进 r_ret，见下 */

    if (argc != 1) {
        r_err->error = (argc == 0) ? GDEXTENSION_CALL_ERROR_TOO_FEW_ARGUMENTS
                                   : GDEXTENSION_CALL_ERROR_TOO_MANY_ARGUMENTS;
        return;
    }
    JishiInstance *inst = (JishiInstance *)p;
    if (!inst || !inst->vm) {
        r_err->error = GDEXTENSION_CALL_ERROR_INSTANCE_IS_NULL;
        return;
    }
    char *源 = 取字符串(args, 0);
    if (!源) {
        r_err->error = GDEXTENSION_CALL_ERROR_INVALID_ARGUMENT;
        r_err->argument = 0;
        return;
    }

    int 码 = jishi_embed_run_source(inst->vm, 源, "<godot>");
    free(源);

    /* 返回 `int`（0 = 成功 / 非 0 = 失败）。
     * ⚠️ 用 `variant_from_type_constructor(TYPE_INT)` 写进 `r_ret` ——
     * **int 不需要引用计数**，所以这条路没有 String 那些所有权问题。 */
    if (ptr_int_to_var && r_ret) {
        int64_t 值 = (int64_t)码;
        ptr_int_to_var(r_ret, &值);
    }

    if (码 != 0) {
        char *err = jishi_embed_last_error(inst->vm);
        if (err) {
            /* `print_error` 要 String 参数 —— 那是 `StringName`/`String` 的
             * **入参**方向，我们只需要造一个字符串给它。这里同样有所有权问题，
             * 所以改用最稳的办法：`print_error` 的签名其实只收一个 `String *`。
             * ⇒ 这一版**不调它**，改成把错误留在 VM 里，由 `取错误()` 取。
             *    （见 README 的「已知限制」。） */
            (void)err;
        }
    } else {
        /* 输出（`打印` 的东西）也留在 VM 里，由 `取输出()` 取 */
    }

    /* 返回 int：`r_ret` 是 Variant 存储，Variant 大小不透明 ⇒ 这一版
     * **不写返回值**，靠 `取输出()` / `取错误()` 两个方法拿结果。
     * ⚠️ 这也是「已知限制」的一部分（README 里写了）。 */
    r_err->error = GDEXTENSION_CALL_OK;
}

/* ------------------------------------------------------------------------- */
/* 方法：取输出() / 取错误() → 返回 String                                     */
/* ------------------------------------------------------------------------- */

/* ⚠️ 造 String 返回这条路**这一版没做**（见文件头「为什么返回值是 int」）。
 * 下面两个方法只做「取出来打印到控制台」，不返回值 —— 这样也能用：
 *
 *     j.跑(源码)
 *     j.打印输出去()      # 输出直接进 Godot 的控制台
 */

static void 方法_打印输出去(void *ud, GDExtensionClassInstancePtr p,
                          const GDExtensionConstVariantPtr *args,
                          GDExtensionInt argc, GDExtensionVariantPtr r_ret,
                          GDExtensionCallError *r_err) {
    (void)ud; (void)args; (void)r_ret;
    if (argc != 0) {
        r_err->error = GDEXTENSION_CALL_ERROR_TOO_MANY_ARGUMENTS;
        return;
    }
    JishiInstance *inst = (JishiInstance *)p;
    if (!inst || !inst->vm) {
        r_err->error = GDEXTENSION_CALL_ERROR_INSTANCE_IS_NULL;
        return;
    }
    /* `print_error` 收 `const char * + 长度`，**不经过 String** —— 这条路是干净的。
     * ⚠️ 代价：控制台里显示成**红色**（它是错误通道）。这一版的已知不完美。 */
    char *文 = jishi_embed_take_output(inst->vm);
    if (文) {
        ptr_print_error(文, NULL, NULL, 0, 0);
        jishi_embed_free_string(文);
    }
    r_err->error = GDEXTENSION_CALL_OK;
}

static void 方法_取错误(void *ud, GDExtensionClassInstancePtr p,
                      const GDExtensionConstVariantPtr *args,
                      GDExtensionInt argc, GDExtensionVariantPtr r_ret,
                      GDExtensionCallError *r_err) {
    (void)ud; (void)args; (void)r_ret;
    if (argc != 0) {
        r_err->error = GDEXTENSION_CALL_ERROR_TOO_MANY_ARGUMENTS;
        return;
    }
    JishiInstance *inst = (JishiInstance *)p;
    if (!inst || !inst->vm) {
        r_err->error = GDEXTENSION_CALL_ERROR_INSTANCE_IS_NULL;
        return;
    }
    char *文 = jishi_embed_last_error(inst->vm);
    if (文) {
        ptr_print_error(文, NULL, NULL, 0, 0);
        jishi_embed_free_string(文);
    }
    r_err->error = GDEXTENSION_CALL_OK;
}

/* ------------------------------------------------------------------------- */
/* 注册                                                                       */
/* ------------------------------------------------------------------------- */

static void 造名(JishiOpaque *buf, const char *s);

static void 注册方法2(GDExtensionClassLibraryPtr 库, const char *方法名,
                     GDExtensionClassMethodCall 回调, int 有返回值) {
    static JishiOpaque 类S = {{0}}, 名S = {{0}};
    static int 已造 = 0;
    if (!已造) {
        造名(&类S, "Jishi");
        造名(&名S, "void");
        已造 = 1;
    }
    JishiOpaque 方法S = {{0}};
    造名(&方法S, 方法名);
    static JishiOpaque 返回名 = {{0}}, 返回类 = {{0}};
    static int 返回已造 = 0;
    if (!返回已造) {
        造名(&返回名, "");
        造名(&返回类, "");
        返回已造 = 1;
    }
    GDExtensionPropertyInfo 返回;
    memset(&返回, 0, sizeof(返回));
    返回.type = GDEXTENSION_VARIANT_TYPE_INT;
    返回.name = (GDExtensionStringNamePtr)&返回名;
    返回.class_name = (GDExtensionStringNamePtr)&返回类;
    返回.hint = 0;                      /* GDEXTENSION_PROPERTY_HINT_NONE */
    返回.hint_string = (GDExtensionStringNamePtr)&返回类;
    返回.usage = 0;

    /* 返回值：这一版全部**不返回值**（方法自己不写 `r_ret`）。
     * ⚠️ `has_return_value = 0` 时，`return_value_info` 会被**忽略** ⇒ 传 NULL 最干净。
     * 声明成 STRING 却什么都不写，GDScript 那边会读到垃圾。 */
    GDExtensionClassMethodInfo mi;
    memset(&mi, 0, sizeof(mi));
    mi.name = (GDExtensionStringNamePtr)&方法S;
    mi.method_userdata = NULL;
    mi.call_func = 回调;
    mi.ptrcall_func = NULL;              /* 不提供快速路径（省略 = 走 call_func） */
    mi.method_flags = GDEXTENSION_METHOD_FLAG_NORMAL;
    mi.has_return_value = 有返回值;
    mi.return_value_info = 有返回值 ? &返回 : NULL;
    mi.return_value_metadata = GDEXTENSION_METHOD_ARGUMENT_METADATA_NONE;
    mi.argument_count = 0;
    mi.arguments_info = NULL;            /* ⚠️ 见 README「参数表还没填」 */
    mi.arguments_metadata = NULL;
    mi.default_argument_count = 0;
    mi.default_arguments = NULL;
    ptr_register_method(库, (GDExtensionStringNamePtr)&类S, &mi);
    (void)名S;
}

static void 注册类(GDExtensionClassLibraryPtr 库) {
    JishiOpaque 名 = {{0}}, 父 = {{0}};
    ptr_sname_new((GDExtensionUninitializedStringNamePtr)&名, "Jishi", 5);
    ptr_sname_new((GDExtensionUninitializedStringNamePtr)&父, "RefCounted", 10);

    GDExtensionClassCreationInfo6 ci;
    memset(&ci, 0, sizeof(ci));
    ci.is_virtual = 0;
    ci.is_abstract = 0;
    ci.is_exposed = 1;
    ci.create_instance_func = 建实例;
    ci.free_instance_func = 毁实例;
    ci.recreate_instance_func = NULL;
    ci.get_virtual_func = NULL;
    /* `get_virtual_call_data_func` / `call_virtual_with_data_func` 留 NULL ——
     * 我们没有虚函数要覆盖（继承 RefCounted，不是 Node）。 */
    ci.get_virtual_call_data_func = NULL;
    ci.call_virtual_with_data_func = NULL;
    ci.class_userdata = NULL;
    ptr_register_class(库, (GDExtensionStringNamePtr)&名, (GDExtensionStringNamePtr)&父, &ci);

    注册方法2(库, "跑", 方法_跑, 1);
    注册方法2(库, "打印输出去", 方法_打印输出去, 0);
    注册方法2(库, "取错误", 方法_取错误, 0);
}

/* ------------------------------------------------------------------------- */
/* 入口                                                                       */
/* ------------------------------------------------------------------------- */

static void 初始化(void *ud, GDExtensionInitializationLevel 级别) {
    if (级别 != GDEXTENSION_INITIALIZATION_SCENE) {
        return;
    }
    /* int 的 Variant 构造器 —— 按类型取一个函数指针，之后一直复用 */
    ptr_int_to_var = ptr_var_from_type(GDEXTENSION_VARIANT_TYPE_INT);
    注册类((GDExtensionClassLibraryPtr)ud);
}

static void 反初始化(void *ud, GDExtensionInitializationLevel 级别) { (void)ud; (void)级别; }

/** Godot 调这个函数初始化扩展 —— 名字要和 `.gdextension` 的 `entry_symbol` 一致。 */
GDExtensionBool GDE_EXPORT jishi_godot_library_init(
    GDExtensionInterfaceGetProcAddress p_get_proc_address,
    GDExtensionClassLibraryPtr p_library,
    GDExtensionInitialization *r_initialization) {

#define 抓(字段, 接口名, 类型)                                              \
    ptr_##字段 = (类型)p_get_proc_address(接口名);                          \
    if (!ptr_##字段) { return 0; }

    抓(sname_new, "string_name_new_with_utf8_chars_and_len",
       GDExtensionInterfaceStringNameNewWithUtf8CharsAndLen);
    抓(str_to_utf8, "string_to_utf8_chars", GDExtensionInterfaceStringToUtf8Chars);
    抓(internal_getter, "variant_get_ptr_internal_getter",
       GDExtensionInterfaceGetVariantGetInternalPtrFunc);
    抓(print_error, "print_error", GDExtensionInterfacePrintError);
    抓(var_from_type, "get_variant_from_type_constructor",
       GDExtensionInterfaceGetVariantFromTypeConstructor);
    抓(construct, "classdb_construct_object",
       GDExtensionInterfaceClassdbConstructObject);
    抓(obj_set_instance, "object_set_instance",
       GDExtensionInterfaceObjectSetInstance);
    抓(register_class, "classdb_register_extension_class6",
       GDExtensionInterfaceClassdbRegisterExtensionClass6);
    抓(register_method, "classdb_register_extension_class_method",
       GDExtensionInterfaceClassdbRegisterExtensionClassMethod);
#undef 抓

    r_initialization->minimum_initialization_level =
        GDEXTENSION_INITIALIZATION_SCENE;
    r_initialization->userdata = p_library;
    r_initialization->initialize = 初始化;      /* ⚠️ 必须是这个，不是 NULL */
    r_initialization->deinitialize = 反初始化;
    return 1;
}
