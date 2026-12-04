extends SceneTree
func _init():
	if not ClassDB.class_exists("Jishi"):
		print("NO_CLASS")
		quit()
		return
	for m in ClassDB.class_get_method_list("Jishi"):
		if m.name.begins_with("_"):
			continue
		var 参 := []
		for a in m.args:
			参.append(a.name + ":" + str(a.type))
		print("M=", m.name, " 返回=", m["return"].type if m.has("return") else "?", " 参数=[", ", ".join(参), "]")
	quit()
