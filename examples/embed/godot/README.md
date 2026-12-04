# 基石 × Godot 4（M252）—— **骨架已就位，C 桥待写**

## 现在的状态（诚实版）

| 件 | 状态 |
|---|---|
| `project.godot` / `main.tscn` / `main.gd` | ✅ 写完（能直接打开） |
| `jishi.gdextension`（`entry_symbol` 等） | ✅ 写完 |
| **嵌入层 dll**（`jishi_embed.dll`） | ✅ **已能编、已能用**（M251，`examples/embed/c/` 有能跑的 C 宿主） |
| **GDExtension 的 C 桥**（`jishi_godot_library_init`） | ❌ **还没写** —— 见下面的「待办清单」 |

🔴 **为什么没写**：我在这一轮试了一版，**编译不过**，而且不是「再改几行」的量 ——
我对 GDExtension 4.7 的 C API 记错了好几处（详见「我踩到的三个错」）。
**把编译不过的代码放进仓库比不放更糟**（下一个人会以为它只是「有点小问题」），
所以我把那一版删了，把**核对结果**留在下面 —— 那是下一轮的直接输入。

## 待办清单（下一轮照着这个写）

### 1️⃣ 真实的接口类型名（我从 4.7.2 的头文件里查出来的）

| 我原来写的（错） | 真实名字 |
|---|---|
| `GDExtensionInterfaceStringNameNewWithUtf8CharsAndLen2` | `GDExtensionInterfaceStringNameNewWithUtf8CharsAndLen`（**没有 `2`**） |
| `GDExtensionInterfaceStringNewWithUtf8CharsAndLen2` | `GDExtensionInterfaceStringNewWithUtf8CharsAndLen` |
| `GDExtensionInterfaceVariantGetPtrInternalGetter` | **不存在** —— 要拿 Variant 里的 `String*`，用 `GDExtensionInterfaceVariantGetPtrInternalGetter` 的替代（查 `variant_get_ptr_internal_getter` 在 4.7 是否改名） |
| `GDExtensionInterfacePrintLine` | **不存在** —— GDExtension 只给了 `print_error` / `print_warning` / `print_script_error`。想输出要走 `variant_call` 调 `print`，或者干脆**不输出**（本示例的设计就是「返回值传结果」）。⚠️ 顺便记一笔：**GDExtension 里没有 `print_line`** —— 那是 godot-cpp 的 C++ 便利函数。 |

### 2️⃣ 类型：GDExtension 里**没有 `String` 这个结构体**

C 侧只有不透明的 `GDExtensionStringPtr`（指向 24 字节的存储）。所以：

- 造字符串：先 `memset` 一块 24 字节，再 `string_new_with_utf8_chars_and_len` 填进去
- 取字符串：`string_to_utf8_chars(p, &bytes, &is_valid)` → `malloc` + `memcpy`

⚠️ **不要** `#include <string>` 再想用 `String` —— 那是 godot-cpp（C++）里的东西。

### 3️⃣ 初始化时机：**`initialize` 回调不能是 `NULL`**

我第一版在 `library_init` 里**直接注册类**，那是错的。正确做法：

```c
static void 初始化(void *ud, GDExtensionInitializationLevel level) {
    if (level != GDEXTENSION_INITIALIZATION_SCENE) return;
    注册类((GDExtensionClassLibraryPtr)ud);
}
static void 反初始化(void *ud, GDExtensionInitializationLevel level) { }

GDExtensionBool GDE_EXPORT jishi_godot_library_init(...) {
    /* ...抓 interface... */
    r_init->minimum_initialization_level = GDEXTENSION_INITIALIZATION_SCENE;
    r_init->userdata = p_library;
    r_init->initialize = 初始化;      /* ← 这里，不是 NULL */
    r_init->deinitialize = 反初始化;
    return 1;
}
```

### 4️⃣ `create_instance_func` 里**必须** `object_set_instance`

否则 `Jishi.new()` 拿到的东西没有绑定，方法回调里的 `p_instance` 是垃圾
（症状：崩，或者 `p_instance` 指向随机地址）。

### 5️⃣ 方法的参数表要真填

`GDExtensionClassMethodInfo.arguments` 指向一块 `GDExtensionPropertyInfo[]`，
每个都要 `name` / `type` / `class_name` / `hint`。这一版我留了 `NULL` +
`argument_count = 0` ⇒ 所有带参数的方法都进不来。**要填**，而且
`arguments_metadata` 也要给（否则编辑器里看不到类型）。

### 6️⃣ `classdb_register_extension_class` **4.2 起废弃**

用 `classdb_register_extension_class6` + `GDExtensionClassCreationInfo6`
（比旧的多一个 `is_exposed` 字段）。

## 编（拿到 dll 之后）

```bash
# ① 先编嵌入层（M251）
python tools/build_embed.py            # 出 dist/embed/jishi_embed.dll

# ② 从你自己的 Godot 里导头文件（版本要对上！）
<godot 可执行文件> --dump-gdextension-interface     # 得到 gdextension_interface.h

# ③ 编 GDExtension（写好 src/jishi_gdext.c 之后）
gcc -shared -O2 -DGDE_EXPORT=__declspec\(dllexport\) \
    -I<放 gdextension_interface.h 的目录> -I../../c \
    src/jishi_gdext.c -L<放 jishi_embed.dll 的目录> -ljishi_embed \
    -o jishi_godot.dll
```

⚠️ **两个 dll 都要能被 Godot 找到**（同一目录最省事）。

## 为什么值得做（不是玩具）

`OS.execute("jishi", [...])` 是**起子进程**：每次几十到几百毫秒、要走文件或管道传数据、
拿不到结构化返回值。而**同进程嵌入**是微秒级、能直接返回、共享内存。

想让「玩家写规则 / 策划改数值 / 关卡脚本热更新」这件事成立，只有后者可行 ——
而「中文脚本 + 游戏引擎」是别人没有的组合，这也是这条路最值钱的地方。

## 一件已经能做的事

**不用等 GDExtension**：`examples/embed/c/main.c` 那个 80 行的宿主已经在
**同一个进程里**跑通了（编、跑、取输出、报错带源码行）。GDExtension 只是
**多一层 Godot 的壳**，核心能力一模一样。
