extends Node2D
## 基石 × Godot 4 的最小示例（M252）。
##
## 这个脚本做的事：**在 Godot 自己的进程里**跑基石代码，拿到它打印的结果。
##
## ⚠️ 与 `OS.execute("jishi", [...])` 的区别：
##   · 那是**起子进程** —— 每次几十到几百毫秒，还要走文件或管道传数据；
##   · 这是**同进程调函数** —— 微秒级，能直接拿到返回值，共享宿主的内存。
## 想在每帧跑一段脚本、或者让玩家写规则，只有后者可行。


func _ready() -> void:
	# `Jishi` 是 GDExtension 注册进来的类（见 src/jishi_gdext.c 的说明）
	if not ClassDB.class_exists("Jishi"):
		push_error("没找到 Jishi 类 —— GDExtension 没加载？看 jishi.gdextension 里的 entry_symbol")
		return

	var j := Jishi.new()

	print("=== 版本 ===")
	print(j.版本())

	print("=== 跑一段 ===")
	# 基石代码：算个平均分。注意 `打印` 的输出会**被返回**（不进 Godot 的日志）
	var 结果 := j.跑("""
		导入 文本 为 文本库
		令 分数们 = [88, 92, 79]
		令 总 = 0
		遍历 分 在 分数们：
		    总 = 总 + 分
		打印("总分 " + 文本(总))
		打印("平均 " + 文本库.小数位(总 / 长度(分数们), 1))
	""")
	print(结果)

	print("=== 报错也要能看 ===")
	# 故意除零 —— 返回的是**渲染好的错误文本**（带源码行 + ^ + 修法建议）
	print(j.跑("令 甲 = 1\n打印(甲 / 0)\n"))
