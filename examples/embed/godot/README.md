# 基石 × Godot 4（M252）—— **能跑了**

## 一句话

**在 Godot 自己的进程里**跑基石代码 —— 不是 `OS.execute` 起子进程（那每次几十到几百毫秒、
还要走文件传数据）。这里同进程、能拿返回值、报错带源码行。

实测（Godot **4.7.2**，headless）：

```
=== 跑一段基石代码 ===
总分 259
平均 86.3
返回码 = 0（0 = 成功）
=== 报错也要能看 ===
错误 E2001：不能除以零
  ┌─ <嵌入>:2:6
  │
  2 │ 打印(甲 / 0)
    │      ^
```

## 用起来三步

```bash
# ① 编嵌入层（M251）
python tools/build_embed.py              # → dist/embed/jishi_embed.dll

# ② 编 GDExtension 桥（会从**你自己的** Godot 现导头文件）
python tools/build_godot_gdext.py        # 自动找 Godot
python tools/build_godot_gdext.py --godot <Godot 可执行文件>   # 找不到时指定

# ③ ⚠️ **必须**先 `--import`，否则 Godot 不认 .gdextension（实测过）
<Godot> --headless --path examples/embed/godot --import
<Godot> --headless --path examples/embed/godot --quit-after 60   # 或用编辑器打开 F5
```

GDScript 里怎么用（见 `main.gd`）：

```gdscript
# ⚠️ 必须用 ClassDB.instantiate —— GDExtension 注册的类是**运行期**才进 ClassDB 的，
#    而 GDScript 在**编译期**解析脚本 ⇒ 直接写 `Jishi.new()` 会报「Identifier not declared」。
if not ClassDB.class_exists("Jishi"):
    push_error("GDExtension 没加载")
    return

var j = ClassDB.instantiate("Jishi")
var 码: int = j.跑("打印(1 + 2)\n")   # 0 = 成功，非 0 = 失败
j.打印输出去()                        # 输出进 Godot 控制台
```

## API

| 方法 | 签名 | 说明 |
|---|---|---|
| `跑` | `(源码: String) -> int` | 跑一段基石源码。**0 = 成功，非 0 = 失败**（同一次调用里的输出先攒着） |
| `打印输出去` | `() -> void` | 把这次攒的输出打到控制台 |
| `取错误` | `() -> void` | 把上次的错误（**渲染好的**：源码行 + `^` + 修法建议）打到控制台 |

## ⚠️ 三个已知限制

### 1. 输出显示成红色（走 `print_error` 通道）

GDExtension 的 C API **没有 `print_line`**（那是 godot-cpp 的 C++ 便利函数）。
能用的只有 `print_error` / `print_warning` / `print_script_error`。
⇒ 脚本的正常输出也走 `print_error`，在 Godot 控制台里显示成 **ERROR**。

**为什么不用「返回 String」这条路**：造一个 String 要
`string_new_with_utf8_chars_and_len` + `variant_from_type_constructor`，
然后**临时 String 要销毁** —— 而 `gdextension_interface.h` 里**没有 `string_destroy`**，
只能绕 `variant_destroy`（Variant 大小同样不透明）。每调一次漏一份内存。

「**收** String 参数」完全不同：那是引擎入参，
`variant_get_ptr_internal_getter(TYPE_STRING)` → `to_utf8_chars` 读出来就行，无所有权问题。
⇒ 所以这一版「收 String → 返回 int」，先跑通。

### 2. 方法注册的 `arguments_info` 是空的（**试过三次，都崩**）

`argument_count = 0`。运行时**能按位置传参**（GDScript 那边的类型错误由引擎兜），
但**编辑器里看不到参数名/类型提示**，签名帮助也不显示。

**我试过三条路，全部让 Godot 在 `--import` 时段错误**（`signal 11`）：

| 试法 | 结果 |
|---|---|
| ① `static GDExtensionPropertyInfo 参数项们[8]`，三个方法共用 | 崩。当时以为是「引擎只存指针，第二次 `memset` 就悬空」 |
| ② 每个方法 `malloc` 独占 + StringName 也 `malloc` | 还是崩，而且**崩在 dll 析构**（`~jishi_godot.d+19a0`） |
| ③ 只把 `类S` / `方法S` 改 malloc（不动参数表） | 也崩 ⇒ 说明**连方法名的 StringName 都不能由 dll 自己持有** |

⇒ **`GDExtensionPropertyInfo` 里 `name` / `class_name` 的所有权规则我没搞对**。
很可能它们要的是**引擎持有**的 StringName（`string_name_new_*` 会往引擎那边分配），
而不是我在 dll 里 `calloc` 的一块裸内存 —— 但 `string_name_new` 系列到底分配在哪、
谁释放，光看头文件看不出来。

**我不再硬猜**：「编辑器里看不到参数提示」是可接受的降级，
「一 `--import` 就崩」不是。**回退到能跑的版本**，把坑留在这里。

📌 **下一轮的正确方向**（别再从 C 侧猜）：
读 Godot 源码里 `arguments_info` 的消费路径（`core/extension/gdextension.cpp`
的 `_register_extension_class_internal` / `ClassDB::bind_methodfi`），
看它**怎么对待接到的 `StringName`** —— 或者干脆用 **godot-cpp** 的 C++ 封装写这一层
（它有 `StringName` 的 RAII，这些所有权问题自动解决）。
C 侧「手搓 StringName」这条路本身的收益不值得再投入时间。

### 3. 退出时报 `1 ObjectDB instance was leaked`

是 `RefCounted` 子类的实例在脚本结束时没归零。**不影响功能**（每次运行结束才报），
但确实是泄漏 —— 下一轮要认真查（怀疑 `classdb_construct_object` 造的 obj
在 GDScript 那边引用计数没归零，或者 `JishiInstance` 的释放时机）。

## 🔴 我踩过的坑（下一轮改东西前先看这里）

### GDExtension 4.7 的真实 API（我一开始记错了四处）

| 我写的（错） | 真实 |
|---|---|
| `...StringNameNewWithUtf8CharsAndLen2` | `...AndLen`（**没有 `2`**） |
| `GDExtensionInterfacePrintLine` | **不存在**（只有 `print_error`/`print_warning`/`print_script_error`） |
| `String` 当结构体用 | **没有这个类型** —— C 侧是不透明的 `GDExtensionStringPtr`（用 32 字节缓冲顶着），`String` 是 godot-cpp 的 C++ 东西 |
| `...VariantGetPtrInternalGetter` | 类型名叫 `GDExtensionInterfaceGetVariantGetInternalPtrFunc`，而且**按类型取两层**：先 `(TYPE_STRING)` 拿函数指针，再调它拿 `String*` |

### 三个签名细节

| 接口 | 真实签名 |
|---|---|
| `classdb_construct_object` | `(classname: StringName*)` —— **1 个**参数（不是 2 个） |
| `object_set_instance` | `(obj, classname: StringName*, inst)` —— **3 个**（**要类名**！） |
| `print_error` | `(const char *desc, const char *func, const char *file, int32_t line, Bool notify)` —— desc 是 **NUL 结尾**串，**不是 (text, len)** |

### `GDExtensionClassMethodInfo` 的字段名（4.7）

不是 `userdata` / `return_value` / `arguments`，而是：
`method_userdata` / `has_return_value` + `return_value_info`（**指针**）/ `arguments_info` / `ptrcall_func`。
`has_return_value = 0` 时 `return_value_info` 会被**忽略**（传 NULL 最干净）。

### 两个语义坑

1. **注册必须在 `initialize` 回调里**（判 `GDEXTENSION_INITIALIZATION_SCENE`），
   直接在 `library_init` 里注册**不生效**（引擎还没到那个阶段）。
2. **`create_instance_func` 里必须 `object_set_instance`**，否则方法回调里的
   `p_instance` 是垃圾。

### 两个 GDScript 侧的坑

1. **`Jishi.new()` 会报「Identifier not declared」** —— GDExtension 的类是运行期注册的，
   GDScript 编译期不认识。用 `ClassDB.instantiate("Jishi")`。
2. **`"""..."""` 多行字符串会保留文件缩进** —— `.gd` 用 tab 缩进，而基石代码里你要是写了
   空格，字符串里就混进 tab + 空格，基石当场报 `E0102 缩进混用了 Tab 和空格`。
   ⇒ **用 `"..." + "..."` 拼接**（`main.gd` 就是这么写的）。

## 为什么值得做（不是玩具）

`OS.execute("jishi", [...])` 是**起子进程**：每次几十到几百毫秒、要走文件或管道、
拿不到结构化返回值。**同进程嵌入**是微秒级、能直接返回、共享内存。

想让「玩家写规则 / 策划改数值 / 关卡脚本热更新」成立，只有后者可行 ——
而**中文脚本 + 游戏引擎**是别人没有的组合。
