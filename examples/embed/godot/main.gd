extends Node2D
## 基石 × Godot 4 的最小示例（M252）。
##
## 这个脚本做的事：**在 Godot 自己的进程里**跑基石代码。
##
## ⚠️ 与 `OS.execute("jishi", [...])` 的区别：
##   · 那是**起子进程** —— 每次几十到几百毫秒，还要走文件或管道传数据；
##   · 这是**同进程调函数** —— 微秒级，共享宿主的内存。
## 想让「玩家写规则 / 策划改数值 / 关卡脚本热更新」成立，只有后者可行。
##
## 🔴 **为什么用 `ClassDB.instantiate` 而不是 `Jishi.new()`**：
##   GDExtension 注册的类是在**运行期**才进 ClassDB 的，而 GDScript 在
##   **编译期**解析脚本 —— 直接写 `Jishi.new()` 会报
##   「Identifier "Jishi" not declared in the current scope」。
##   ⇒ 必须用动态方式（这也是为什么先 `class_exists` 再 `instantiate`）。


func _ready() -> void:
	# `Jishi` 是 GDExtension 注册进来的类（见 src/jishi_gdext.c）
	if not ClassDB.class_exists("Jishi"):
		push_error("没找到 Jishi 类 —— GDExtension 没加载？先跑 `python tools/build_godot_gdext.py`，"
			+ "再确认 jishi.gdextension 里的 entry_symbol 和 dll 都在项目根")
		return

	var j = ClassDB.instantiate("Jishi")
	if j == null:
		push_error("ClassDB 认得 Jishi，但实例化失败 —— 看控制台的 GDExtension 报错")
		return

	print("=== 跑一段基石代码 ===")
	# 注意 `打印` 的输出会走到 Godot 控制台（这一版是 `print_error` 通道，显示红色）
	# ⚠️ **用拼接，不用 `"""..."""`**：GDScript 的多行字符串会**保留源文件里的缩进**，
	# 而 .gd 文件用 tab 缩进 ⇒ 字符串里混进 tab + 空格，基石的词法当场报
	# 「E0102 缩进混用了 Tab 和空格」。这种错很隐蔽（肉眼看字符串是齐的）。
	var 源 := "导入 文本 为 文本库\n" \
		+ "令 分数们 = [88, 92, 79]\n" \
		+ "令 总 = 0\n" \
		+ "遍历 分 在 分数们：\n" \
		+ "    总 = 总 + 分\n" \
		+ "打印(\"总分 \" + 文本(总))\n" \
		+ "打印(\"平均 \" + 文本库.小数位(总 / 长度(分数们), 1))\n"
	var 码: int = j.跑(源)
	if 码 == 0:
		j.打印输出去()
	else:
		# 🔴 失败时**必须**打错误 —— 不然用户只看到「返回码 = 1」，不知道错在哪
		j.取错误()
	print("返回码 = ", 码, "（0 = 成功）")

	print("=== 报错也要能看 ===")
	# 故意除零 —— 错误文本是**渲染好的**（带源码行、^、修法建议）
	j.跑("令 甲 = 1\n打印(甲 / 0)\n")
	j.取错误()
