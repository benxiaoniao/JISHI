/*!
 * 基石的 wasm 胶水（R8.1）—— **手写，不上 wasm-bindgen**。
 *
 * 为什么手写：本项目从 R0 起的核心资产是「**零第三方依赖**」，上 wasm-bindgen
 * 会连带拖进 `wasm-pack` 那套工具链与体积。而 wasm 的线性内存 + 几个
 * `extern "C"` 导出本来就够用 —— 要的只是下面这几十行。
 *
 * ## 用法
 *
 * ```js
 * const jishi = await JishiWasm.load("jishi_wasm.wasm");
 * const r = jishi.run('令 甲 = 1\n打印(甲 + 1)');
 * // → { ok: true, stdout: "2\n", value: null, durationMs: 0.21 }
 * ```
 *
 * ## 三件不做会出错的事
 *
 * 1. **每次调用都要重新取 `memory.buffer`**：`Uint8Array` 是建在**那一刻**的
 *    `ArrayBuffer` 上的；wasm 内存一扩容，旧的 buffer 会被**detach**（长度变 0），
 *    再往上写就是静默写空。所以下面每个 `new Uint8Array(ex.memory.buffer, …)`
 *    都是现取的。
 * 2. **`jishi_alloc` 配 `jishi_free`**：不配对就是每跑一次漏一块。
 * 3. **wasm 的 trap 要接住**：`panic = "abort"` 下 panic 变成 `RuntimeError`，
 *    比如无限递归撞栈上限 —— 那不是「程序报错」，得翻译成一句人能读的话。
 */
(function (root) {
  "use strict";

  /** ABI 版本：与 `wasm/src/lib.rs` 的 `ABI_VERSION` 必须一致。 */
  var ABI_VERSION = 4;   // M167 jishi_call；M174 jishi_native；M186 jishi_frame（常驻 VM）

  function Jishi(instance, opts) {
    opts = opts || {};
    this._ex = instance.exports;
    this.memory = instance.exports.memory;
    this._enc = new TextEncoder();
    this._dec = new TextDecoder("utf-8");
    // M167：`浏览器` 模块的宿主侧接线。**可注入**是为了判据能在 Node 里
    // 用假 DOM 跑（真 DOM 的取值逻辑在浏览器里才验得了）。
    this._doc = opts.doc || (typeof document !== "undefined" ? document : null);
    this._store = opts.store || root.localStorage || null;
    this._fetch = opts.fetch || (root.fetch ? root.fetch.bind(root) : null);
    //: M186：帧循环的调度器。**可注入**是为了判据能在 Node 里完全确定地驱动
    //: （真跑用 `requestAnimationFrame`；判据自己按固定时间戳调 `frame()`）。
    //: ⚠️ **没有就明确报错**，不许偷偷退回 `setTimeout` —— 那会在 Node 里
    //: 起一个 60 次/秒的循环，和判据手动喂的帧**打架**（M186 实测：60 帧数出 61）。
    this._raf = opts.raf || (root.requestAnimationFrame
      ? root.requestAnimationFrame.bind(root) : null);
    //: 上一次 `run` 的源码 —— `call`（事件回调）要**重跑一遍**它。见 `_hostCall`。
    this._src = "";
    //: 已绑定的监听（幂等）：`元素 → (事件|函数名) → 处理器`。
    //: 为什么幂等：事件回调会**重跑整个程序**，顶层那句 `绑定` 会再执行一次 ——
    //: 不幂等的话每点一次就多挂一个监听，点三次跑三遍。
    this._bound = new WeakMap();
    //: M175：宿主事件（菜单 / 拖放 / 托盘 / 再次启动）→ 基石函数名。
    this._当 = {};
    //: 有没有已经告诉宿主「可以派发事件了」（每次 run 会重新登记，别重复报）。
    this._当已报 = false;

    // ---- M186：图形 ----
    //: `<canvas>` 与它的 2d 上下文（`图形.准备` 之后才有）。
    this._画布 = null;
    this._ctx = null;
    //: 画布的逻辑尺寸（与 `图形.宽度/高度` 一致）。
    this._宽 = 0;
    //: M338（D20）：当前挂着的键盘监听（换画布 / 换模式时解绑旧的那份）。
    this._键盘挂 = null;
    this._高 = 0;
    //: 相机偏移（`设相机`）。世界层绘制都 `translate(-x, -y)`。
    this._相机 = { x: 0, y: 0 };
    // ---- M308：显示适配 / 镜头 / 层次 ----
    //: 设计→画布逻辑的视图：{缩放, 缩放y, 左, 上}（`图形.视图()` 另带设计宽高）。
    this._视图 = { 缩放: 1, 缩放y: 1, 左: 0, 上: 0 };
    //: 适配模式（原始 / 拉伸 / 适配宽 / 适配高 / 裁切）
    this._适配 = "原始";
    //: 黑边颜色（`准备({边})`）
    this._边色 = "#000000";
    //: 主画布在屏幕上的 CSS 逻辑尺寸（适配模式用）
    this._主逻辑 = { 宽: 0, 高: 0 };
    //: 镜头（`设镜头`）：{x, y, 宽, 高, 缩放, 左, 上}；null = 没设过（恒等）
    this._镜头 = null;
    //: 当前绘制层次（"世界" 吃镜头 / 设相机；"屏幕" 1:1）
    this._层次 = "世界";
    //: 图像句柄表：`句柄 → { img, 就绪 }`。`读图` 是异步的，没加载完就跳过这次绘制。
    this._图 = {};
    this._图序 = 1;
    //: 输入状态。`按过` 是**边沿**（读一次就清），`按着` 是电平。
    this._键 = {};
    this._按过 = {};
    this._输入已挂 = false;
    this._鼠标 = { x: 0, y: 0, 左键: false, 右键: false };
    this._滚 = { dx: 0, dy: 0 };
    //: 帧循环是否在跑（rAF 泵）。
    this._帧中 = false;
    //: 最近一次帧错误的文本（判据要能读到；控制台也打一份）。
    this._帧错 = null;

    // ---- M196：离屏 / 裁剪 / 路径 / 渐变 / 混合 ----
    //: 离屏画布表：`句柄 → {cv, ctx, 宽, 高}`。
    this._离屏们 = {};
    this._离屏序 = 1;
    //: 当前绘制目标（`null` = 主画布）。**绘制函数一律看它，不看 `_ctx`**。
    this._目标 = null;
    // M207：纹理池（按「宽x高」分组的空闲画布）与虚线样式
    this._池 = { 空闲: {}, 借出: {}, 新建: 0 };
    this._虚线 = [];
    //: 裁剪栈的层数（`设裁剪` +1，`清裁剪` -1）。
    this._裁剪层 = 0;
    //: 路径表：`句柄 → [[操作, ...参数], …]`。路径是**数据**，不是 ctx 状态。
    this._路径们 = {};
    this._路径序 = 1;
    //: 渐变表：`句柄 → CanvasGradient`。样式里写 `"grad:3"` 就能用。
    this._渐变们 = {};
    this._渐变序 = 1;
    //: 全局混合 / 透明度（`设混合` / `设透明度`，一直生效到下次改）。
    this._混合 = null;
    this._透明 = null;

    // ---- M311：字体 / 位图字库 ----
    //: 默认矢量字族（`字体.载入` 成功后自动设上；`图形.设字体` 改）
    this._默认字体 = null;
    //: 已载入字族：族名 → { 回退 }
    this._字体族 = {};
    //: 位图字库：句柄 → { 图集, 字高, 缺省, 字形: {字: {x,y,宽,高,前进,偏x,偏y}} }
    this._字库们 = {};
    this._字库序 = 1;
    //: 当前位图字库句柄（0 = 没有，走矢量字体）
    this._当前字库 = 0;

    // ---- M187：声音 ----
    //: `undefined` = 还没建过；`null` = 这个环境没有 AudioContext。
    this._声 = undefined;
    //: M309：声音后端选择（`声音.设后端`）：自动 / 网页 / 元素 / 宿主
    this._声选择 = "自动";

    // ---- M306：宿主契约 ----
    //: JS 宿主对象（`JishiWasm.load(…, {host: {图形, 声音, 存档, 资源}})`）：
    //: 四个后端都是**工厂**（取画布 / 建画布 / 建图片 / 建上下文 / 取存储 / 资源读写）。
    this._hostBackends = opts.host || null;
    //: `宿主.接入({"平台": …})` 声明的平台（没声明 = `null`，报错文案按「页面」）。
    this._平台 = opts.platform || null;
    //: 四个类里哪几个走 JS 宿主对象（`宿主.接入` 里写 `真` / `"宿主"` 才打开）。
    this._启用 = { 图形: false, 声音: false, 存档: false, 资源: false };

    // ---- M307：触摸 / 屏幕文本输入 ----
    //: 待 Rust 拉取的触摸事件队列：`{类, 编号, x, y, 时}`（x/y 已换算成设计坐标）
    this._触事件 = [];
    //: 最近一次给的显式时间（假时钟）；用过显式时间之后 `现在` 就只看它 + 事件时间
    this._触时钟 = 0;
    this._假时钟 = false;
    //: 每个触点最后一次的设计坐标（移动 / 抬起的坐标在画布外时拿它兜底）
    this._触位 = {};
    //: 屏幕文本输入请求：null = 没有；否则 `{结果: null | {完成, 取消, 文本}, …}`
    this._文本 = null;
    //: 鼠标左键按着时发的是「指针 0」的触摸事件（与手机触摸同一套抽象）
    this._鼠标指下 = false;

    // ---- M309：存档外部写入事件队列 ----
    //: 宿主调 `引擎.通知存档外部写入(名, 值)` 排队；Rust 在每个存档入口 / 每帧拉走
    this._存事件 = [];

    // ---- M310：平台桥事件队列（生命周期 / 平台事件 / 宿主进口 / 异步调用完成）----
    //: 宿主调 `引擎.生命周期/平台事件/进口` 排队；Rust 在帧边界（frame::跑一帧 开头）派发
    this._平台事件 = [];
  }

  /** 当前平台名（报错文案前缀用；没声明按「页面」）。 */
  Jishi.prototype._平台名 = function () {
    return this._平台 || "页面";
  };

  /** 取一个启用的 JS 宿主后端；没启用给 `null`；启用但宿主没给对象则明确报错。 */
  Jishi.prototype._宿主后端 = function (类) {
    if (!this._启用[类]) return null;
    var 对象 = this._hostBackends && this._hostBackends[类];
    if (!对象) {
      throw new Error("宿主没提供「" + 类 + "」后端对象（JishiWasm.load 的 opts.host 里没有）");
    }
    return 对象;
  };

  /** 资源读取（M306）：JS 资源后端 `取(路径)` 优先，否则回落 `opts.fetch`/全局 fetch。 */
  Jishi.prototype._取资源 = function (路径, 要文本) {
    var 后 = this._启用["资源"] && this._hostBackends ? this._hostBackends["资源"] : null;
    if (后 && typeof 后.取 === "function") {
      return Promise.resolve(后.取(String(路径))).then(function (r) {
        if (r === null || r === undefined) throw new Error("资源不存在：" + 路径);
        if (typeof r === "string") return r;
        if (r && typeof r.arrayBuffer === "function") {
          return 要文本 ? r.text() : r.arrayBuffer();
        }
        if (r instanceof ArrayBuffer || ArrayBuffer.isView(r)) {
          var u8 = r instanceof ArrayBuffer ? new Uint8Array(r)
            : new Uint8Array(r.buffer, r.byteOffset || 0, r.byteLength);
          return 要文本 ? new TextDecoder("utf-8").decode(u8) : u8.buffer.slice(u8.byteOffset, u8.byteOffset + u8.byteLength);
        }
        return String(r);
      });
    }
    var 读 = this._fetch;
    if (!读) throw new Error("这个环境没有网络（没有 fetch），读不了资源：" + 路径);
    return Promise.resolve(读(String(路径))).then(function (r) {
      if (r && r.ok === false) throw new Error("HTTP " + r.status);
      return 要文本 ? r.text() : r.arrayBuffer();
    });
  };

  /** 把一段字符串写进 wasm 内存，返回 `{ptr, len}`。调用方负责 `free`。 */
  Jishi.prototype._put = function (text) {
    var bytes = this._enc.encode(text);
    var ptr = this._ex.jishi_alloc(bytes.length);
    // ⚠️ 现取 buffer（见文件头第 1 条）
    new Uint8Array(this.memory.buffer, ptr, bytes.length).set(bytes);
    return { ptr: ptr, len: bytes.length };
  };

  /** 把「结果缓冲」读出来并释放临时内存。 */
  Jishi.prototype._take = function (moved, also) {
    var n = this._ex.jishi_out_len();
    var out = { ptr: 0, len: 0 };
    if (n > 0) {
      out = { ptr: this._ex.jishi_alloc(n), len: n };
      this._ex.jishi_out_copy(out.ptr);
    }
    var text = n > 0
      ? this._dec.decode(new Uint8Array(this.memory.buffer, out.ptr, n))
      : "";
    if (out.ptr) this._ex.jishi_free(out.ptr, out.len);
    this._ex.jishi_free(moved.ptr, moved.len);
    if (also) {
      for (var i = 0; i < also.length; i++) {
        this._ex.jishi_free(also[i].ptr, also[i].len);
      }
    }
    return text;
  };

  /** 跑一段源码。返回**协议 JSON 解析后的对象**（另加 `durationMs`）。 */
  Jishi.prototype.run = function (source) {
    this._src = String(source == null ? "" : source);
    // M307：每跑一段新程序 = 新状态（与 Rust 侧 `input::重置` 同一个时机）
    this._触事件 = [];
    this._触位 = {};
    this._文本 = null;
    this._镜头 = null;
    this._层次 = "世界";
    this._视图 = { 缩放: 1, 缩放y: 1, 左: 0, 上: 0 };
    this._适配 = "原始";
    // M311：字体 / 字库每段重置（与 Rust 侧每段跑完的状态一致）
    this._默认字体 = null;
    this._字体族 = {};
    this._字库们 = {};
    this._字库序 = 1;
    this._当前字库 = 0;
    // M309：外部写入事件队列 / 声音后端选择每段重置（`_声` 保留：句柄表跨段仍是同一个号）
    this._存事件 = [];
    this._声选择 = "自动";
    // M310：平台事件队列每段重置（回调登记由 Rust `platform::重置` 清）
    this._平台事件 = [];
    return this._call("jishi_run", source);
  };

  // -------------------------------------------------------------------------
  // M307：触摸喂入（屏幕点 → 设计坐标）与屏幕文本输入
  // -------------------------------------------------------------------------

  /** 屏幕点 → 设计坐标。宿主输入后端 `换算` 优先（小游戏 = 适配层的屏到逻辑），
   *  其次画布的 CSS 框（`getBoundingClientRect`），再其次物理画布 ÷ 逻辑尺寸
   *  （1344×622 设计 ← 2688×1244 物理），都没有就原样。返回 `null` = 落在画布外。 */
  Jishi.prototype._换设计 = function (x, y) {
    var 后 = this._hostBackends && this._hostBackends["输入"];
    if (后 && typeof 后.换算 === "function") {
      var r = 后.换算(x, y);
      if (r === null || r === undefined || r === false) return null;
      return { x: Number(r.x), y: Number(r.y) };
    }
    var cv = this._画布;
    var v = this._视图 || { 缩放: 1, 缩放y: 1, 左: 0, 上: 0 };
    var 逻辑x = null, 逻辑y = null;
    if (cv && typeof cv.getBoundingClientRect === "function" && this._主逻辑.宽 > 0) {
      var rect = cv.getBoundingClientRect();
      if (rect && rect.width > 0 && rect.height > 0) {
        逻辑x = (x - rect.left) * this._主逻辑.宽 / rect.width;
        逻辑y = (y - rect.top) * this._主逻辑.高 / rect.height;
      }
    }
    if (逻辑x === null && cv && cv.width > 0 && this._dpr > 0) {
      // 物理画布坐标（M307 判据的喂法）
      逻辑x = x / this._dpr;
      逻辑y = y / this._dpr;
    }
    var 点 = 逻辑x === null
      ? { x: Number(x), y: Number(y) }
      : { x: (逻辑x - v.左) / v.缩放, y: (逻辑y - v.上) / v.缩放y };
    // 设计画布外的点按「画布外」处理（与宿主 `换算` 返回 null 同一个口径）
    if (this._宽 > 0 && this._高 > 0
        && (点.x < 0 || 点.y < 0 || 点.x > this._宽 || 点.y > this._高)) {
      return null;
    }
    return 点;
  };

  /** M308：视图快照（适配层换算 / 判据用）—— 与 `图形.视图()` 同形。 */
  Jishi.prototype.视图 = function () {
    return {
      缩放: this._视图.缩放, 缩放y: this._视图.缩放y,
      左: this._视图.左, 上: this._视图.上,
      宽: this._宽, 高: this._高
    };
  };

  Jishi.prototype._喂触摸 = function (类, 号, x, y, 时) {
    var 时号 = Number(时);
    if (时 !== undefined && 时 !== null && isFinite(时号)) {
      this._假时钟 = true;
      if (时号 > this._触时钟) this._触时钟 = 时号;
    } else {
      时号 = this._假时钟 ? this._触时钟 : Date.now();
    }
    var 编 = Number(号) || 0;
    if (类 === "cancel" && 编 < 0) {
      this._触事件.push({ 类: "cancel", 编号: -1, x: 0, y: 0, 时: 时号 });
      this._触位 = {};
      return true;
    }
    var 点 = this._换设计(Number(x), Number(y));
    if (!点) {
      if (类 === "start") return false;
      点 = this._触位[编] || { x: 0, y: 0 };
    }
    if (类 === "start" || 类 === "move") this._触位[编] = { x: 点.x, y: 点.y };
    if (类 === "end" || 类 === "cancel") delete this._触位[编];
    this._触事件.push({ 类: 类, 编号: 编, x: 点.x, y: 点.y, 时: 时号 });
    return true;
  };

  /** 喂一个触摸事件：`号` 是触点编号（多指不串），x/y 是屏幕点，`时`（毫秒）给了就走假时钟。 */
  Jishi.prototype.触摸 = function (类, 号, x, y, 时) {
    var 表 = { start: "start", move: "move", end: "end", cancel: "cancel",
               开始: "start", 移动: "move", 结束: "end", 取消: "cancel" };
    var c = 表[String(类)] || String(类);
    if (c === "cancel" && (号 === undefined || 号 === null)) return this.触摸取消(时);
    return this._喂触摸(c, 号, x, y, 时);
  };
  Jishi.prototype.触摸开始 = function (号, x, y, 时) { return this._喂触摸("start", 号, x, y, 时); };
  Jishi.prototype.触摸移动 = function (号, x, y, 时) { return this._喂触摸("move", 号, x, y, 时); };
  Jishi.prototype.触摸结束 = function (号, x, y, 时) { return this._喂触摸("end", 号, x, y, 时); };
  /** 取消所有触点（`号 = -1`：Rust 把每个按着的触点按「取消」结束）。 */
  Jishi.prototype.触摸取消 = function (时) { return this._喂触摸("cancel", -1, 0, 0, 时); };

  /** 外部（宿主键盘 / DOM 输入框）完成一次 `操控.文本输入`：文本，或 `null` = 取消。 */
  Jishi.prototype.完成文本输入 = function (文本) {
    if (!this._文本) return false;
    this._文本.结果 = (文本 === null || 文本 === undefined)
      ? { 完成: true, 取消: true, 文本: "" }
      : { 完成: true, 取消: false, 文本: String(文本) };
    return true;
  };

  Jishi.prototype._开文本输入 = function (配) {
    配 = 配 || {};
    this._文本 = { 结果: null };
    var 自 = this;
    // 1) 宿主注入的输入后端（小游戏 = tt.showKeyboard）
    var 后 = this._hostBackends && this._hostBackends["输入"];
    if (后 && typeof 后.文本输入 === "function") {
      var 回;
      try { 回 = 后.文本输入(配, this); } catch (_) { 回 = null; }
      if (回 && typeof 回.then === "function") {
        回.then(function (v) { 自.完成文本输入(v === undefined ? null : v); },
               function () { 自.完成文本输入(null); });
        return { 完成: false, 取消: false, 文本: "" };
      }
      if (typeof 回 === "string") 自.完成文本输入(回);
      else if (回 === null) 自.完成文本输入(null);
      return this._文本 && this._文本.结果
        ? this._文本.结果 : { 完成: false, 取消: false, 文本: "" };
    }
    // 2) 页面：临时插一个输入框（Enter 确认 / Esc 取消）；Node 桩 `doc: null` ⇒ 直接取消
    var doc = this._doc;
    if (!doc || typeof doc.createElement !== "function" || !doc.body
        || typeof doc.body.appendChild !== "function") {
      自.完成文本输入(null);
      return this._文本.结果;
    }
    var 框 = doc.createElement("input");
    框.value = 配["默认"] == null ? "" : String(配["默认"]);
    if (配["提示"]) 框.placeholder = String(配["提示"]);
    if (Number(配["最多"]) > 0) 框.maxLength = Number(配["最多"]);
    if (框.style) {
      框.style.position = "fixed"; 框.style.left = "50%"; 框.style.top = "50%";
      框.style.transform = "translate(-50%, -50%)"; 框.style.zIndex = "9999";
      框.style.fontSize = "20px"; 框.style.padding = "10px 14px";
      // M311：输入框与画布文字同一套字族 / 回退口径（载入过字体就用它）
      var 族串 = this._字体串({ 族: null, 字号: 20 });
      if (族串) 框.style.fontFamily = 族串.replace(/^[0-9.]+px\s*/, "");
    }
    var 收 = function (文本) {
      try { if (doc.body.removeChild) doc.body.removeChild(框); } catch (_) {}
      自.完成文本输入(文本);
    };
    if (typeof 框.addEventListener === "function") {
      框.addEventListener("keydown", function (e) {
        var k = e && e.key;
        if (k === "Enter") { if (e.preventDefault) e.preventDefault(); 收(框.value); }
        else if (k === "Escape") { if (e.preventDefault) e.preventDefault(); 收(null); }
      });
    }
    doc.body.appendChild(框);
    if (typeof 框.focus === "function") 框.focus();
    return { 完成: false, 取消: false, 文本: "" };
  };

  /**
   * **事件回调**（M167）：重跑一遍源码，再调 `fnName`。
   *
   * > 一次事件 = 一次完整执行。
   *
   * ⚠️ **不是「只调那个函数」**：`jishi_run` 一返回，那次执行的 VM 就没了。
   * 所以是「重建全局状态 → 再执行处理函数」。状态要靠 `存本地` / DOM 自己
   * 持久化 —— 这正是「刷新还在」自然成立的原因。
   *
   * @param {string} fnName 函数名（具名函数；匿名的不行）
   * @param {string} [arg]  传给它的实参（`请求` 的响应文本等）
   */
  Jishi.prototype.call = function (fnName, arg, 必传) {
    if (!this._src) {
      return { ok: false, stdout: "", value: null,
               error: { code: null, title: "还没跑过程序",
                        message: "先 `run(源码)` 再 `call(函数名)`", line: null, col: null, hint: null } };
    }
    var t0 = (root.performance || Date).now();
    var m1 = this._put(this._src);
    var m2 = this._put(String(fnName || ""));
    var m3 = this._put(arg == null ? "" : String(arg));
    var text;
    try {
      // M339（D18）：第 7 个参数 `必传` = 1 时空载荷也传一个空串实参
      //（`窗口.当` 的事件派发用它）；老调用方不传 = 0（空 = 不带参数）。
      this._ex.jishi_call(m1.ptr, m1.len, m2.ptr, m2.len, m3.ptr, m3.len, 必传 ? 1 : 0);
      text = this._take(m1, [m2, m3]);
    } catch (e) {
      try {
        this._ex.jishi_free(m1.ptr, m1.len);
        this._ex.jishi_free(m2.ptr, m2.len);
        this._ex.jishi_free(m3.ptr, m3.len);
      } catch (_) {}
      return { ok: false, stdout: "", value: null,
               error: { code: null, title: "事件处理出错",
                        message: String(e && e.message || e), line: null, col: null, hint: null },
               durationMs: (root.performance || Date).now() - t0 };
    }
    var r;
    try { r = JSON.parse(text); }
    catch (_) { return { ok: false, stdout: "", value: null,
                         error: { code: null, title: "内部错误",
                                  message: "wasm 返回的结果不是合法 JSON", line: null, col: null, hint: null } }; }
    r.durationMs = (root.performance || Date).now() - t0;
    return r;
  };

  /** 求一个表达式的值（结果同 `run`）。 */
  Jishi.prototype.eval = function (expr) {
    return this._call("jishi_eval", expr);
  };

  Jishi.prototype._call = function (fn, source) {
    var t0 = (root.performance || Date).now();
    var moved = this._put(source == null ? "" : String(source));
    var text;
    try {
      this._ex[fn](moved.ptr, moved.len);
      text = this._take(moved);
    } catch (e) {
      // 释放我们那份，别因为异常漏掉
      try { this._ex.jishi_free(moved.ptr, moved.len); } catch (_) {}
      // wasm 的 trap（`RuntimeError: unreachable`）：多半是撞了 wasm 的栈上限
      // （无限递归）。**翻译成人话**，别把英文的 unreachable 甩给用户。
      var trap = e && e.constructor && e.constructor.name === "RuntimeError";
      return {
        ok: false,
        stdout: "",
        value: null,
        durationMs: (root.performance || Date).now() - t0,
        // ⚠️ 形状**与引擎给的失败一样**（`{ok:false, error:{code,title,…}}`）——
        // 这是刻意对齐的：页面只该认一个协议。别改成 `errors` 数组。
        error: {
          code: null,
          title: trap ? "程序跑飞了" : "引擎出错",
          message: trap
            ? "执行时撞上了运行环境的限制（常见于无限递归）"
            : String(e && e.message || e),
          line: null, col: null, hint: null,
        },
      };
    }
    var r;
    try {
      r = JSON.parse(text);
    } catch (_) {
      return {
        ok: false, stdout: "", value: null,
        error: {
          code: null,
          title: "内部错误",
          message: "wasm 返回的结果不是合法 JSON（这是引擎的 bug，不是你的代码）",
          line: null, col: null, hint: null,
        },
        durationMs: (root.performance || Date).now() - t0,
      };
    }
    // ⚠️ wasm 里**没有时钟**（`std::time::Instant::now()` 会 panic），所以
    // 协议里的 `duration_ms` 恒为 0 —— 真实耗时在这儿用 `performance.now()` 量，
    // 覆盖掉那个 0（页面上显示的才是真的）。
    r.durationMs = (root.performance || Date).now() - t0;
    return r;
  };

  // -------------------------------------------------------------------------
  // M167：`浏览器` 模块的宿主侧
  //
  // 基石用一条通道把**所有** DOM 操作问过来：`jishi_host_call(请求JSON)`，
  // 这边执行完调 `jishi_host_respond(响应JSON)` 写回去。加新操作只要在这里加
  // 一个 case，**不用动 ABI**。
  // -------------------------------------------------------------------------

  Jishi.prototype._hostCall = function (ptr, len) {
    var req;
    try {
      req = JSON.parse(this._dec.decode(new Uint8Array(this.memory.buffer, ptr, len)));
    } catch (_) {
      return this._respond({ ok: false, message: "内部：宿主请求不是合法 JSON" });
    }
    var 应答;
    try {
      应答 = { ok: true, value: this._doOp(req.op, req.args || []) };
    } catch (e) {
      // M306：错误文案带平台名（「平台（小游戏）：…」）—— 小游戏里报「没有 DOM」
      // 时用户一眼知道自己在哪个宿主上
      var 消息 = String((e && e.message) || e);
      应答 = { ok: false, message: "平台（" + this._平台名() + "）：" + 消息 };
    }
    return this._respond(应答);
  };

  /**
   * M174（ABI 3）：宿主命令。`操作\0参数`，**单向** —— 发出去就不管了。
   *
   * 为什么不返回结果：基石的 wasm 执行是同步的，而 IPC 天生异步。要「等宿主
   * 回话」得把整个执行模型改成异步续体 —— 而真正要的两个命令（改标题、关窗）
   * 恰好都是单向的。MVP 不为了对称去改执行模型。
   *
   * 两代外壳都照顾到了：
   * - **原生窗口**（wry）：`root.ipc.postMessage(...)` → Rust 的 ipc_handler
   * - **应用模式**（浏览器 `--app`）：改 `document.title` / `window.close()`
   *   —— `--app` 窗口的标题栏显示的就是页面 title，所以**同一句代码都生效**
   */
  Jishi.prototype._native = function (opPtr, opLen, argPtr, argLen) {
    var 操作 = this._dec.decode(new Uint8Array(this.memory.buffer, opPtr, opLen));
    var 参数 = this._dec.decode(new Uint8Array(this.memory.buffer, argPtr, argLen));
    var ipc = root.ipc;
    var 有ipc = !!(ipc && typeof ipc.postMessage === "function");
    // ⚠️ **用 JSON，不要用 `操作\0参数`**：NUL 会在 WebView2 那一层被当终止符，
    //    宿主只收到 `"标题"`，参数整段消失（M174 实测踩过）。
    switch (操作) {
      case "标题":
        if (this._doc) this._doc.title = 参数;
        if (有ipc) ipc.postMessage(JSON.stringify({ op: "标题", arg: 参数 }));
        return 1;
      case "关闭":
        if (有ipc) { ipc.postMessage(JSON.stringify({ op: "关闭" })); return 1; }
        if (typeof root.close === "function") { root.close(); return 1; }
        return 0;
      // M339（D17）：页面侧也能触发「按住拖动窗口」（自绘标题栏在 mousedown 里调
      // `窗口.拖动()`）。原生窗口走 IPC 让宿主 `drag_window`；浏览器应用模式拉不动
      // 浏览器窗口，如实返回 0（Rust 侧给 假）。
      case "拖动":
        if (有ipc) { ipc.postMessage(JSON.stringify({ op: "拖动" })); return 1; }
        return 0;
      // M229：页面 → 宿主（`窗口.送宿主(文本)`）。**原样往上传**：
      // 不猜是不是 JSON，也不改写 —— 页面想传什么就传什么（宿主那边收到的
      // 就是这段文本）。
      // 没有 IPC（比如直接用浏览器打开页面）= 这条路径上没宿主 ⇒ 返回 0，
      // 由 Rust 侧如实给「假」，不报错。
      case "页面消息":
        if (有ipc) { ipc.postMessage(JSON.stringify({ op: "页面消息", arg: 参数 })); return 1; }
        return 0;
      // M175：页面里登记「宿主事件 → 基石函数」（`窗口.当`）。
      //
      // 🔴 这一条**不发给宿主**：宿主只需要知道「点了什么动作」，由页面自己
      //    决定哪个函数接（动作名 → 函数名的对应表留在页面里）。这样
      //    「换个页面 / 改个函数名」都不用动宿主，也不会多一轮 IPC。
      case "当": {
        var 单 = null;
        try { 单 = JSON.parse(参数); } catch (_) { return 0; }
        if (!单 || !单.事件 || !单.函数) return 0;
        this._当[单.事件] = 单.函数;
        // M339（D16/D20）：告诉宿主「登记了哪个事件」。宿主据此判断
        // `窗口.调用页面` 有没有「调用」处理函数（没登记就返回假，不再静默成功）。
        if (有ipc) ipc.postMessage(JSON.stringify({ op: "登记事件", arg: 单.事件 }));
        // 第一次登记时告诉宿主「我可以接事件了」—— 宿主会把之前排队的事件
        // 补发过来（比如「第二个实例带着参数来了」，那可能发生在页面加载之前）。
        if (!this._当已报) {
          this._当已报 = true;
          if (有ipc) ipc.postMessage(JSON.stringify({ op: "宿主事件就绪" }));
        }
        var 自 = this;
        // 宿主用 `evaluate_script` 调这个（见 native_window.rs 的 `派发`）。
        // 走 `call` 而不是自己去碰导出函数：那是「一次事件 = 一次完整执行」
        // 的唯一入口（重跑源码 → 再调函数），与 DOM 事件同一条路。
        root.__jishiWin = function (事件名, 值) {
          var 名 = 自._当[事件名];
          // M339：**返回值有意义** —— 没登记（没处理函数）返回 false；处理了返回 true。
          // 宿主派发脚本靠它向宿主报「未接住」，`窗口.评估JS` 也能直接查。
          if (!名) return false;
          // 第 3 个参数 = 必传：空载荷也传一个空串实参（D18；处理函数写成必填不再
          // 报「缺少参数」，零参老处理函数由 wasm 侧自动退回无参）。
          var 结果 = 自.call(名, 值 == null ? "" : String(值), true);
          // 🔴 事件通道最容易**吞错**（M167 的教训）：处理函数报错时人只会看到
          //    「点了没反应」。所以这里必须把错误显式吐出来 —— 控制台一份、
          //    宿主一份（宿主会打到调试通道上）。
          if (结果 && 结果.ok === false) {
            var 错 = 结果.error || {};
            var 文 = (错.title || "出错") + "：" + (错.message || "");
            try { console.error("[基石] 处理「" + 事件名 + "」出错：" + 文); } catch (_) {}
            // 现场读 `root.ipc`（注册那会儿可能还没有；而且页面可能被复用）
            if (root.ipc && root.ipc.postMessage) {
              root.ipc.postMessage(JSON.stringify({ op: "引擎失败", arg: 文 }));
            }
            return false;
          }
          return true;
        };
        return 1;
      }
      default:
        return 0;
    }
  };

  Jishi.prototype._respond = function (obj) {
    var bytes = this._enc.encode(JSON.stringify(obj));
    var p = this._ex.jishi_alloc(bytes.length);
    // ⚠️ 现取 buffer（见文件头第 1 条）
    new Uint8Array(this.memory.buffer, p, bytes.length).set(bytes);
    this._ex.jishi_host_respond(p, bytes.length);
    this._ex.jishi_free(p, bytes.length);
    return 0;
  };

  Jishi.prototype._sel = function (s) {
    if (!this._doc || !this._doc.querySelector) {
      throw new Error("这个环境没有页面（没有 DOM）");
    }
    var el = this._doc.querySelector(String(s));
    if (!el) throw new Error("页面上没有匹配「" + s + "」的元素");
    return el;
  };

  /// **M229（D3）**：所有匹配元素（**不抛错** —— 没有就是空表）。
  ///
  /// `有元素` / `取们` 用它：这两个的语义就是「一个都没有也算正常」。
  Jishi.prototype._selAll = function (s) {
    if (!this._doc || !this._doc.querySelectorAll) return [];
    var 们 = this._doc.querySelectorAll(String(s));
    return 们 ? Array.prototype.slice.call(们) : [];
  };

  /** M309：找存档存储（不抛错）—— 宿主对象后端 `取存储()` 优先，其次 `opts.store` / localStorage。 */
  Jishi.prototype._找存储 = function () {
    if (this._启用["存档"] && this._hostBackends && this._hostBackends["存档"]
        && typeof this._hostBackends["存档"].取存储 === "function") {
      try {
        var 存 = this._hostBackends["存档"].取存储();
        if (存) return 存;
      } catch (_) { return null; }
    }
    return this._store || null;
  };

  Jishi.prototype._needStore = function () {
    var 后 = this._宿主后端("存档");
    if (后 && typeof 后.取存储 === "function") {
      var 存 = 后.取存储();
      if (!存) throw new Error("存档后端「取存储」没返回存储对象");
      return 存;
    }
    if (!this._store) throw new Error("这个环境没有 localStorage");
    return this._store;
  };

  /** M309：`存档.配额()` —— `{已用, 上限}` 字节数。已用按本模块的槽（前缀 + 索引）算；
   *  上限 = 宿主后端 `配额()` 给的上限，或存储对象自己的 `上限`，都不知道给 0（不猜）。 */
  Jishi.prototype._存档配额 = function () {
    var 存 = this._找存储();
    if (!存) return { 已用: 0, 上限: 0 };
    var 字节 = function (s) {
      var t = String(s == null ? "" : s);
      if (typeof TextEncoder !== "undefined") return new TextEncoder().encode(t).length;
      if (typeof Buffer !== "undefined" && Buffer.byteLength) return Buffer.byteLength(t, "utf8");
      var n = 0;
      for (var i = 0; i < t.length; i++) {
        var c = t.charCodeAt(i);
        n += c < 0x80 ? 1 : (c < 0x800 ? 2 : 3);
      }
      return n;
    };
    var 已用 = 0;
    try {
      var 索引键 = "基石存档/索引";
      var 原 = 存.getItem(索引键);
      if (原 != null) 已用 += 字节(索引键) + 字节(原);
      var 名们 = [];
      try { 名们 = JSON.parse(原 || "[]"); } catch (_) { 名们 = []; }
      if (Array.isArray(名们)) {
        for (var i = 0; i < 名们.length; i++) {
          var k = "基石存档/" + String(名们[i]);
          var v = 存.getItem(k);
          已用 += 字节(k) + (v == null ? 0 : 字节(v));
        }
      }
    } catch (_) { /* 读存储抛错按 0 处理 */ }
    var 上限 = 0;
    var 后 = this._启用["存档"] ? (this._hostBackends && this._hostBackends["存档"]) : null;
    if (后 && typeof 后.配额 === "function") {
      try {
        var q = 后.配额();
        if (q && Number(q.上限) > 0) 上限 = Math.floor(Number(q.上限));
        if (q && q.已用 != null && Number(q.已用) > 0) 已用 = Math.floor(Number(q.已用));
      } catch (_) {}
    } else if (typeof 存.上限 === "number") {
      上限 = Math.max(0, Math.floor(存.上限));
    }
    return { 已用: 已用, 上限: 上限 };
  };

  /** M310：取宿主平台桥（`opts.host.平台`；没有给 null）。 */
  Jishi.prototype._平台桥 = function () {
    return (this._hostBackends && this._hostBackends["平台"]) || null;
  };

  /** M310：宿主生命周期事件（"显示" / "隐藏" / "内存告警"）。帧边界派发。
   *  `隐藏` 之后帧循环停（`jishi_frame` 跳过 `每帧`），`显示` 后恢复。 */
  Jishi.prototype.生命周期 = function (事件, 数据) {
    this._平台事件.push({ 类: "生命周期", 名: String(事件 == null ? "" : 事件),
                         数据: 数据 === undefined ? {} : 数据 });
    return true;
  };
  Jishi.prototype.通知显示 = function (数据) { return this.生命周期("显示", 数据); };
  Jishi.prototype.通知隐藏 = function (数据) { return this.生命周期("隐藏", 数据); };
  Jishi.prototype.通知内存告警 = function (数据) { return this.生命周期("内存告警", 数据); };

  /** M310：平台事件（宿主的异步回调 / 适配层事件 → 游戏 `平台.绑定(名, 回调)`）。 */
  Jishi.prototype.平台事件 = function (名, 数据) {
    this._平台事件.push({ 类: "平台", 名: String(名 == null ? "" : 名),
                         数据: 数据 === undefined ? {} : 数据 });
    return true;
  };

  /** M310：宿主「进口」—— 触发游戏 `系统.出口(名, 函数)` 登记的入口。 */
  Jishi.prototype.进口 = function (名, 数据) {
    this._平台事件.push({ 类: "进口", 名: String(名 == null ? "" : 名),
                         数据: 数据 === undefined ? {} : 数据 });
    return true;
  };

  /** M309：宿主通知「外部写入」了一条存档（`存档.当("外部写入", 回调)` 会用）。
   *  `值` 是基石值对应的 JS 值（JSON 可序列化）。Rust 在每个存档入口 / 每帧派发。 */
  Jishi.prototype.通知存档外部写入 = function (名, 值) {
    this._存事件.push({ 名: String(名 == null ? "" : 名), 值: 值 === undefined ? null : 值 });
    return true;
  };

  /**
   * M197：自动存 —— 记下「要存什么」，按间隔落盘。
   *
   * 🔴 **不能在每帧里直接写 localStorage**：它是**同步 IO**，每帧写一次会把主线程
   * 拖住（60 帧的游戏掉到 40 帧，而且看不出是谁的错）。所以这里只更新一份
   * 「最新快照」，真正写由 `setInterval` 按间隔做。
   *
   * 📌 定时器只起一个（重复调用只更新快照），`毫秒` 变了**不重起** ——
   * 每帧传不同间隔不该产生一堆定时器。
   */
  Jishi.prototype._自动存 = function (a) {
    var 包 = String(a[0]);
    var 毫 = Math.max(16, Number(a[1]) || 30000);
    var 键 = String(a[2]);
    var 索引键 = String(a[3]);
    var 槽名 = 键.slice(键.lastIndexOf("/") + 1);
    this._自动快照 = { 包: 包, 键: 键, 索引键: 索引键, 槽名: 槽名 };
    if (this._自动定时) return null;
    var 自 = this;
    this._自动定时 = setInterval(function () {
      var p = 自._自动快照;
      if (!p) return;
      try {
        var st = 自._needStore();
        st.setItem(p.键, p.包);
        var 名们 = [];
        try { 名们 = JSON.parse(st.getItem(p.索引键) || "[]"); } catch (_) { 名们 = []; }
        if (!Array.isArray(名们)) 名们 = [];
        if (名们.indexOf(p.槽名) < 0) {
          名们.push(p.槽名);
          st.setItem(p.索引键, JSON.stringify(名们));
        }
      } catch (_) { /* localStorage 满了 / 被禁 —— 不打断游戏 */ }
    }, 毫);
    if (this._自动定时 && this._自动定时.unref) this._自动定时.unref();
    return null;
  };

  Jishi.prototype._doOp = function (op, a) {
    var el;
    switch (op) {
      case "设文本": el = this._sel(a[0]); el.textContent = String(a[1]); return null;
      // ⚠️ 设的是 innerHTML —— 内容必须是**自己用 html 模块拼好的**，
      // 绝不能是用户输入（那是 XSS 的口子）。
      case "设HTML": el = this._sel(a[0]); el.innerHTML = String(a[1]); return null;
      case "取值": el = this._sel(a[0]); return el.value == null ? "" : String(el.value);
      case "设值": el = this._sel(a[0]); el.value = String(a[1]); return null;
      case "加类": this._sel(a[0]).classList.add(String(a[1])); return null;
      case "删类": this._sel(a[0]).classList.remove(String(a[1])); return null;
      case "切类": this._sel(a[0]).classList.toggle(String(a[1])); return null;
      case "点击": this._sel(a[0]).click(); return null;
      case "显示": el = this._sel(a[0]); el.style.display = (a[1] === false) ? "none" : ""; return null;
      case "绑定": this._bind(this._sel(a[0]), String(a[1]), String(a[2]), a[3] === true); return null;
      // ---- M229（D3）：元素查询 ----------------------------------------
      // `取们` 给的是每个匹配元素的 **`数据_序`**（与 `绑定` 回调的实参同一个口径），
      // 不是 DOM 下标 —— 宿主拿序号去对**自己的**数据表，不用猜页面结构。
      case "有元素":
        return !!(this._doc && this._doc.querySelector && this._doc.querySelector(String(a[0])));
      case "取们":
        return this._selAll(a[0]).map(function (el) {
          var 序 = el && el.dataset ? el.dataset["序"] : null;
          return 序 === null || 序 === undefined ? "" : String(序);
        });
      // ⚠️ 元素不存在 / 属性没设，都给 `空`（两者在宿主那边通常一样处理）
      case "取属性": {
        var 有 = this._doc && this._doc.querySelector && this._doc.querySelector(String(a[0]));
        if (!有) return null;
        var v = 有.getAttribute ? 有.getAttribute(String(a[1])) : null;
        if ((v === null || v === undefined) && 有.dataset) v = 有.dataset[String(a[1])];
        return v === null || v === undefined ? null : String(v);
      }
      case "设属性": {
        var 靶 = this._sel(a[0]);
        if (靶.setAttribute) 靶.setAttribute(String(a[1]), String(a[2]));
        else if (靶.dataset) 靶.dataset[String(a[1])] = String(a[2]);
        return null;
      }
      // 元素不存在 / 没有 `focus()`（假 DOM）都如实给 `假`，不假装成功 ——
      // 与 `有元素` 同一个口径：**查不到不是错误，是「没有」**。
      case "焦点": {
        var 靶2 = this._doc && this._doc.querySelector && this._doc.querySelector(String(a[0]));
        if (!靶2) return false;
        if (typeof 靶2.focus === "function") { 靶2.focus(); return true; }
        return false;
      }
      // M223：媒体查询（`浏览器.匹配("(prefers-color-scheme: dark)")`）
      case "匹配": return !!(root.matchMedia && root.matchMedia(String(a[0])).matches);
      case "存本地": this._needStore().setItem(String(a[0]), String(a[1])); return null;
      case "读本地": {
        var got = this._needStore().getItem(String(a[0]));
        // ⚠️ 「没存过」给 `空`，不是空文本 —— 两者在基石里要分得开
        return got === null || got === undefined ? null : got;
      }
      case "删本地": this._needStore().removeItem(String(a[0])); return null;
      // M197：自动存（只更新「要存什么」，落盘由定时器做）
      case "自动存": return this._自动存(a);
      // ---- M309：存档“有没有存储” / 配额 / 外部写入事件队列 ----
      case "存档有存储": return !!this._找存储();
      case "存档配额": return this._存档配额();
      case "存档事件": return this._存事件.length ? this._存事件.shift() : null;
      // ---- M309：声音后端选择（Rust 已经校验过名字）----
      case "声音设后端": {
        this._声选择 = String(a[0] || "自动");
        this._声 = undefined;      // 换后端 = 重新建音频状态（旧句柄不跨后端用）
        return true;
      }
      // ---- M309：单独设某一类「是否走 JS 宿主对象」----
      case "设后端启用": {
        var 类名 = String(a[0]);
        var 开 = !!a[1];
        if (开 && (!this._hostBackends || !this._hostBackends[类名])) {
          throw new Error("宿主没提供「" + 类名 + "」后端对象（JishiWasm.load 的 opts.host 里没有）");
        }
        this._启用[类名] = 开;
        return null;
      }
      case "请求": this._request(String(a[0]), String(a[1]), a[2], a[3], a[4]); return null;

      // ---- M186：图形（同一条通道，多几个 case —— 通道形状没变）----
      case "准备": return this._g准备(a);
      case "清屏": return this._g清屏(a);
      case "矩形": return this._g形状("rect", a);
      case "圆": return this._g形状("circle", a);
      case "椭圆": return this._g形状("ellipse", a);
      case "线": return this._g形状("line", a);
      case "多边形": return this._g多边形(a);
      case "文本": return this._g文本(a);
      case "测文本": return this._g测文本(a);
      // ---- M311：位图字库 / 字体 ----
      case "字库": return this._g字库(a);
      case "设字库": return this._g设字库(a);
      case "设字体": return this._g设字体(a);
      case "载字体": return this._g载字体(a);
      case "读图": return this._g读图(a);
      case "画图": return this._g画图(a, false);
      case "画子图": return this._g画图(a, true);
      case "取像素": return this._g取像素(a);
      case "设相机": this._相机 = { x: Number(a[0]) || 0, y: Number(a[1]) || 0 }; return null;
      case "读相机": return { x: this._相机.x, y: this._相机.y };
      case "按着": return !!this._键[this._键名(a[0])];
      case "按过": {
        var 键 = this._键名(a[0]);
        var 有 = !!this._按过[键];
        delete this._按过[键];       // 边沿：读一次就清
        return 有;
      }
      case "手柄": return this._手柄(a[0]);
      case "鼠标": return { x: this._鼠标.x, y: this._鼠标.y,
                            左键: this._鼠标.左键, 右键: this._鼠标.右键 };
      case "滚轮": {
        var 滚 = { dx: this._滚.dx, dy: this._滚.dy };
        this._滚 = { dx: 0, dy: 0 };   // 读完清零：它是「这一帧滚了多少」
        return 滚;
      }

      // ---- M196：离屏 / 裁剪 / 排版 / 路径 / 渐变 / 混合 ----
      case "离屏": return this._g离屏(a);
      case "用画布": return this._g用画布(a);
      case "贴到": return this._g贴到(a);
      case "离屏像素": return this._g离屏像素(a);
      case "设裁剪": return this._g设裁剪(a);
      case "清裁剪": return this._g清裁剪(a);
      case "文字折行": return this._g文字折行(a);
      case "写段落": return this._g写段落(a);
      case "路径": return this._g路径(a);
      case "移到": return this._g移到(a);
      case "线到": return this._g线到(a);
      case "弧到": return this._g弧到(a);
      case "闭合路径": return this._g闭合路径(a);
      case "填充路径": return this._g填充路径(a);
      case "描边路径": return this._g描边路径(a);
      case "线性渐变": return this._g线性渐变(a);
      case "径向渐变": return this._g径向渐变(a);
      case "设混合": return this._g设混合(a);
      case "设透明度": return this._g设透明度(a);

      // ---- M207：虚线 / 圆角 / 九宫格 / 纹理池 / 批量 / 截图 ----
      case "虚线": return this._g虚线(a);
      case "圆角矩形": return this._g圆角矩形(a);
      case "九宫格": return this._g九宫格(a);
      case "借画布": return this._g借画布(a);
      case "还画布": return this._g还画布(a);
      case "池信息": return this._g池信息();
      case "批量": return this._g批量(a);
      case "像素块": return this._g像素块();

      // ---- M306：宿主契约 / 平台能力 / 资源 ----
      case "宿主接入": {
        var 配置 = JSON.parse(a[0] || "{}");
        // `平台` 可能是 null（没声明）——声明了就更新，没声明不动旧值
        if (配置["平台"]) this._平台 = String(配置["平台"]);
        this._启用 = { 图形: false, 声音: false, 存档: false, 资源: false };
        var 启 = 配置["启用"] || [];
        for (var i = 0; i < 启.length; i++) {
          var 类 = String(启[i]);
          if (!this._hostBackends || !this._hostBackends[类]) {
            throw new Error("宿主没提供「" + 类 + "」后端对象（JishiWasm.load 的 opts.host 里没有）");
          }
          this._启用[类] = true;
        }
        return null;
      }
      case "平台能力": {
        var 平 = this._平台名();
        if (平 === "小游戏") {
          return { 触摸: true, 键盘: false, 鼠标: false, 音频: true, 存储: true,
                   屏幕: "横屏", 像素比: 2 };
        }
        if (平 === "命令行") {
          return { 触摸: false, 键盘: true, 鼠标: false, 音频: false, 存储: false,
                   屏幕: "无", 像素比: 1 };
        }
        return {
          触摸: typeof root.ontouchstart !== "undefined",
          键盘: true,
          鼠标: true,
          音频: !!(root.AudioContext || root.webkitAudioContext),
          存储: !!this._store,
          屏幕: "窗口",
          像素比: Number(root.devicePixelRatio) || 1
        };
      }
      case "资源读文本": {
        var 后资 = this._宿主后端("资源");
        if (后资 && typeof 后资.读文本 === "function") {
          return String(后资.读文本(String(a[0])));
        }
        throw new Error("没有资源后端：「资源.读文本」要 `宿主.接入({\"资源\": {\"读文本\": 函数…}})`"
          + " 或 JishiWasm.load 的 opts.host.资源.读文本（页面默认的 fetch 是异步的，读不了同步资源）");
      }
      case "资源读字节": {
        var 后资2 = this._宿主后端("资源");
        if (后资2 && typeof 后资2.读字节 === "function") {
          var 资 = 后资2.读字节(String(a[0]));
          if (typeof 资 === "string") return 资;      // 约定：文本 = base64
          if (资 instanceof ArrayBuffer) return 转base64(new Uint8Array(资));
          if (ArrayBuffer.isView(资)) {
            return 转base64(new Uint8Array(资.buffer, 资.byteOffset || 0, 资.byteLength));
          }
          return 转base64(Uint8Array.from(资 || []));
        }
        throw new Error("没有资源后端：「资源.读字节」要 `宿主.接入({\"资源\": {\"读字节\": 函数…}})`"
          + " 或 JishiWasm.load 的 opts.host.资源.读字节");
      }

      // ---- M310：平台桥 / 生命周期 / 共享画布 ----
      case "平台事件": return this._平台事件.length ? this._平台事件.shift() : null;
      case "平台名称": {
        var 桥0 = this._平台桥();
        if (桥0 && typeof 桥0.名称 === "function") {
          try { var 桥名 = 桥0.名称(); if (桥名) return String(桥名); } catch (_) {}
        }
        var 平 = this._平台名();
        if (平 === "小游戏") return "小游戏";
        if (平 === "页面") return "网页";
        return "桌面";
      }
      case "平台有": {
        var 桥1 = this._平台桥();
        if (!桥1) return false;
        var 能名 = String(a[0]);
        try {
          if (typeof 桥1.有 === "function") return !!桥1.有(能名);
          if (typeof 桥1.能力 === "function") {
            var 表 = 桥1.能力() || {};
            return !!表[能名];
          }
        } catch (_) { return false; }
        return false;
      }
      case "平台桥能力": {
        var 桥2 = this._平台桥();
        if (桥2 && typeof 桥2.能力 === "function") {
          try { var 能表 = 桥2.能力(); if (能表 && typeof 能表 === "object") return 能表; } catch (_) {}
        }
        return {};
      }
      case "平台调用": {
        var 桥3 = this._平台桥();
        if (!桥3 || typeof 桥3.调用 !== "function") return false;
        var 调能 = String(a[0]);
        var 调参 = JSON.parse(a[1] || "{}") || {};
        var 回 = 桥3.调用(调能, 调参);
        if (回 && typeof 回.then === "function") {
          var 自3 = this;
          回.then(function (结果) {
            自3._平台事件.push({ 类: "平台", 名: "调用完成",
                                数据: { 能力: 调能, 成功: true, 结果: 结果 === undefined ? null : 结果 } });
          }, function (错3) {
            自3._平台事件.push({ 类: "平台", 名: "调用完成",
                                数据: { 能力: 调能, 成功: false,
                                      错误: String((错3 && (错3.message || 错3.errMsg)) || 错3) } });
          });
          return true;   // 已发起；结果走 平台.绑定("调用完成", 回调)
        }
        return 回 === undefined ? true : 回;
      }
      case "平台贴共享": {
        var 桥4 = this._平台桥();
        if (!桥4 || typeof 桥4.取共享画布 !== "function") return false;
        var 共画 = null;
        try { 共画 = 桥4.取共享画布(); } catch (_) { 共画 = null; }
        if (!共画 || !this._ctx) return false;
        var 贴x = Number(a[0]) || 0, 贴y = Number(a[1]) || 0;
        var 贴宽 = Number(a[2]) || 0, 贴高 = Number(a[3]) || 0;
        this._画(function (ctx) { ctx.drawImage(共画, 贴x, 贴y, 贴宽, 贴高); });
        return true;
      }

      // ---- M308：显示适配 / 镜头 / 层次 / 贴图 / 帧率 ----
      case "视图":
        return this.视图();
      case "设镜头": {
        var 镜 = JSON.parse(a[0] || "{}");
        this._镜头 = {
          x: Number(镜.x) || 0, y: Number(镜.y) || 0,
          宽: Number(镜.宽) || this._宽, 高: Number(镜.高) || this._高,
          缩放: Number(镜.缩放) || 1,
          左: Number(镜.左) || 0, 上: Number(镜.上) || 0
        };
        return true;
      }
      case "镜头":
        return this._镜头 ? {
          x: this._镜头.x, y: this._镜头.y, 宽: this._镜头.宽, 高: this._镜头.高,
          缩放: this._镜头.缩放, 左: this._镜头.左, 上: this._镜头.上
        } : null;
      case "镜头跟随": {
        var 参 = JSON.parse(a[0] || "{}");
        var 镜 = this._镜头 || { x: 0, y: 0, 宽: this._宽, 高: this._高, 缩放: 1, 左: 0, 上: 0 };
        var tx = Number(参["目标"][0]) || 0, ty = Number(参["目标"][1]) || 0;
        var nx = tx - 镜.宽 / 2, ny = ty - 镜.高 / 2;
        var 夹 = 参["夹在"];
        if (夹) {
          var cl = function (v, lo, hi) { return Math.max(lo, Math.min(hi, v)); };
          nx = cl(nx, Number(夹[0]), Number(夹[2]));
          ny = cl(ny, Number(夹[1]), Number(夹[3]));
        }
        this._镜头 = {
          x: nx, y: ny, 宽: 镜.宽, 高: 镜.高, 缩放: 镜.缩放, 左: 镜.左, 上: 镜.上
        };
        return true;
      }
      case "层次":
        this._层次 = String(a[0]) === "屏幕" ? "屏幕" : "世界";
        return true;
      case "世界到屏幕": {
        var p = this._世界点(Number(a[0]) || 0, Number(a[1]) || 0);
        return { x: p.x, y: p.y };
      }
      case "屏幕到世界": {
        var q = this._屏幕点(Number(a[0]) || 0, Number(a[1]) || 0);
        return { x: q.x, y: q.y };
      }
      case "贴图": return this._g贴图(a);
      case "设帧率": {
        var 帧 = Number(a[0]) || 0;
        var 后图 = this._hostBackends && this._hostBackends["图形"];
        if (后图 && typeof 后图.设帧率 === "function") {
          try { return !!后图.设帧率(帧); } catch (_) { return false; }
        }
        if (root && typeof root.setPreferredFramesPerSecond === "function") {
          try { root.setPreferredFramesPerSecond(帧); return true; } catch (_) { return false; }
        }
        return false;
      }

      // ---- M307：触摸事件队列 / 震动 / 屏幕文本输入 ----
      case "操控事件": {
        var 现在 = this._假时钟 ? this._触时钟 : Date.now();
        var 出 = { 现在: 现在, 事件: this._触事件 };
        this._触事件 = [];
        return 出;
      }
      case "震动": {
        var 毫 = Number(a[0]) || 0;
        var 后入 = this._hostBackends && this._hostBackends["输入"];
        if (后入 && typeof 后入.震动 === "function") {
          try { return !!后入.震动(毫); } catch (_) { return false; }
        }
        var nav = root && root.navigator;
        if (nav && typeof nav.vibrate === "function") {
          try { return !!nav.vibrate(毫); } catch (_) { return false; }
        }
        return false;
      }
      case "文本输入": {
        var 配 = JSON.parse(a[0] || "{}");
        return this._开文本输入(配);
      }
      case "文本输入结果": {
        if (!this._文本) return null;
        if (!this._文本.结果) return { 完成: false, 取消: false, 文本: "" };
        var 结 = this._文本.结果;
        this._文本 = null;
        return 结;
      }

      // ---- M186：帧循环的开与停（D110）----
      case "开帧": this._开帧(); return null;
      case "停帧": this._停帧(); return null;

      // ---- M187：声音（Web Audio）----
      case "声音载入": return this._音载入(a);
      case "声音播放": return this._音播放(a);
      case "声音停止": return this._音停止(a);
      case "声音在放": return this._音在放(a);
      case "声音音量": return this._音音量(a);
      case "声音主音量": return this._音主音量(a);
      case "声音读主音量": return this._音读主音量();
      // M197
      case "声音循环": return this._音循环(a);
      case "声音淡入": return this._音淡入(a);
      case "声音淡出": return this._音淡出(a);
      case "声音静音": return this._音静音(a);
      case "声音建通道": return this._音建通道(a);
      case "声音通道音量": return this._音通道音量(a);
      case "声音播到": return this._音播到(a);
      case "声音通道们": return Object.keys(this._音().通道 || {});
      case "声音错误": return this._音错误(a);
      case "转场帧": return this._g转场帧(a);

      default: throw new Error("宿主里没有「" + op + "」这个操作");
    }
  };

  /// 绑事件（**幂等**：同一个 元素+事件+函数名 只挂一次）。
  ///
  /// 为什么必须幂等：事件回调会**重跑整个程序**，顶层那句 `绑定` 也会再执行一遍。
  /// 不幂等的话点一次挂两个监听、下次点就跑两遍，越点越慢。
  Jishi.prototype._bind = function (el, ev, fnName, 带信息) {
    var self = this;
    var perEl = this._bound.get(el);
    if (!perEl) { perEl = {}; this._bound.set(el, perEl); }
    var key = ev + "|" + fnName;
    if (perEl[key]) return;
    // 回调的实参：**只有「点了带 `数据_序` 的元素」时才传**，否则不传。
    //
    // 为什么这么绕：`加一()` 是零参函数，传任何实参都会报「参数太多」；
    // 而「点叉删第 N 条」需要知道 N。第一个版本把 `e.type` 当实参传
    // （`加一("点击")`），于是每次都失败、错误还被事件通道吞掉 —— 表现是
    // 「点了没反应」，查了半天。现在的规矩：**有 `数据_序` 才带参**。
    //
    // **M229（D12）**：第 4 个参数为真时，回调收的是**一段 JSON**
    // （`序`/`类型`/`键`/`shift`/`ctrl`/`alt`）而不是序号文本 —— 详见
    // `rust/src/stdlib/browser.rs` 里那段「与路线图原文有一处差异」。
    var h = function (e) {
      var t = e && e.target;
      var 序 = (t && t.dataset && t.dataset["序"]) || "";
      if (带信息) {
        self.call(fnName, JSON.stringify({
          序: 序,
          类型: (e && e.type) || "",
          键: (e && e.key) || "",
          shift: !!(e && e.shiftKey),
          ctrl: !!(e && e.ctrlKey),
          alt: !!(e && e.altKey)
        }));
      } else {
        self.call(fnName, 序);
      }
    };
    perEl[key] = h;
    if (el.addEventListener) el.addEventListener(ev, h);
    else if (el.on) el.on(ev, h);        // 假 DOM（判据）用 on
  };

  /// 发请求，**回来的时候再进一次 VM** 跑处理函数。
  ///
  /// 异步不硬塞进同步：`请求` 立刻返回，响应到了由这边调 `call`。
  /// **M229（D11）**：`方法` / `正文` / `头` 都可以不给（不给就是老行为：GET）。
  ///
  /// `头` 由 Rust 侧序列化成 JSON 文本传过来（wasm 这边只认字符串参数），
  /// 所以这里要 `JSON.parse` 一次 —— 解不开就当没给（不抛错，宿主已经报过类型了）。
  Jishi.prototype._request = function (url, fnName, 方法, 正文, 头) {
    var self = this;
    if (!this._fetch) throw new Error("这个环境没有网络（没有 fetch）");
    var 选 = {};
    var m = 方法 ? String(方法).toUpperCase() : "GET";
    if (m && m !== "GET") 选.method = m;
    if (正文 !== null && 正文 !== undefined && 正文 !== "") 选.body = String(正文);
    if (头) {
      try {
        var h = JSON.parse(String(头));
        if (h && typeof h === "object") 选.headers = h;
      } catch (_) { /* 宿主已经校验过类型，这里解不开就当没给 */ }
    }
    this._fetch(url, 选)
      .then(function (r) { return r.text(); })
      .then(function (t) { self.call(fnName, t); })
      .catch(function (e) { self.call(fnName, "错误：" + String((e && e.message) || e)); });
  };

  /** 设步数上限（**循环圈数**；`0` = 不限）。默认 2000 万圈（约 1~2 秒）。 */
  Jishi.prototype.setBudget = function (steps) {
    this._ex.jishi_set_budget(steps >>> 0);
  };

  /** 当前的步数上限。 */
  Jishi.prototype.getBudget = function () {
    return this._ex.jishi_get_budget();
  };

  // -------------------------------------------------------------------------
  // M186：图形（画布 / 绘制 / 图像 / 相机 / 输入 / 帧循环）
  //
  // 全部走**同一条** `jishi_host_call` 通道（`_doOp` 里那几个 case），
  // 所以通道 ABI 一个字没改 —— 只是多了几个操作名（见 D110 §十）。
  //
  // ⚠️ 坐标系**一律逻辑像素**：位图按 devicePixelRatio 放大，但 `setTransform`
  //    一次性抵掉，所以下面所有绘制都用逻辑坐标，游戏代码不用管 DPR。
  // -------------------------------------------------------------------------

  /** 中文键名 → `KeyboardEvent.key`。单字符（字母/数字）不敏感大小写。 */
  var 键表 = {
    "左": "ArrowLeft", "右": "ArrowRight", "上": "ArrowUp", "下": "ArrowDown",
    "空格": " ", "回车": "Enter", "退出": "Escape", "上档": "Shift",
    "控制": "Control", "替换": "Alt", "制表": "Tab", "退格": "Backspace",
    "删除": "Delete", "翻页上": "PageUp", "翻页下": "PageDown",
  };

  Jishi.prototype._键名 = function (k) {
    k = String(k == null ? "" : k);
    if (键表[k]) return 键表[k];
    // `键表` 把「空格」映射成 `" "`，而浏览器 `e.key` **本来就是 `" "`** ——
    // 两边在 `" "` 上汇合（M188 核对过：`按着("空格")` 真的能读到）。
    return k.length === 1 ? k.toLowerCase() : k;
  };

  /** 拿 2d 上下文；**没准备过就自动准备一块**（少一步就少一个「忘了调用」的坑）。
   *
   * M196：先看 `_目标`（`图形.用画布` 切过去的那块离屏），没有才回主画布 ——
   * **所有绘制函数都从这里拿 ctx**，所以「画到离屏上」不需要改任何一个图元的实现。
   */
  Jishi.prototype._needCtx = function () {
    if (this._目标) return this._目标.ctx;
    if (!this._ctx) this._g准备(["[null,null,null]"]);
    return this._ctx;
  };

  /** 当前目标的逻辑尺寸（`清屏` 要按它填满）。 */
  Jishi.prototype._目标尺寸 = function () {
    if (this._目标) return [this._目标.宽, this._目标.高];
    return [this._宽, this._高];
  };

  /** 当前目标的 DPR。离屏画布按**逻辑像素**建（`width=宽`），所以恒为 1。 */
  Jishi.prototype._目标dpr = function () {
    return this._目标 ? 1 : this._dpr;
  };

  /** M308：把「世界层」的相机 / 镜头变换叠到当前上下文上（屏幕层什么都不做）。
   *  顺序与约定：先镜头（`(p - 镜头.x) * 缩放 + 镜头.左`），再吃旧 `设相机` 平移。 */
  Jishi.prototype._加世界变换 = function (ctx) {
    if (this._层次 !== "世界") return;
    var c = this._镜头;
    if (c) {
      ctx.translate(c.左, c.上);
      ctx.scale(c.缩放, c.缩放);
      ctx.translate(-c.x, -c.y);
    }
    if (this._相机.x || this._相机.y) ctx.translate(-this._相机.x, -this._相机.y);
  };

  /** 世界坐标 → 屏幕（设计）坐标（与 `_加世界变换` 同一公式）。 */
  Jishi.prototype._世界点 = function (x, y) {
    var c = this._镜头;
    if (c) {
      x = (x - c.x) * c.缩放 + c.左;
      y = (y - c.y) * c.缩放 + c.上;
    }
    return { x: x - this._相机.x, y: y - this._相机.y };
  };

  /** 屏幕（设计）坐标 → 世界坐标（`_世界点` 的逆）。 */
  Jishi.prototype._屏幕点 = function (x, y) {
    x = x + this._相机.x;
    y = y + this._相机.y;
    var c = this._镜头;
    if (c) {
      x = (x - c.左) / c.缩放 + c.x;
      y = (y - c.上) / c.缩放 + c.y;
    }
    return { x: x, y: y };
  };

  /** 绘制统一入口：带世界变换（镜头 / 设相机）+ `save/restore`（样式不泄漏到下一条图元）。
   *
   * M196：`设混合` / `设透明度` 是**持久状态**，在这里每条图元重新应用一遍 ——
   * `restore` 会把它们弹回去，不重设的话「设了只管一条」。
   */
  Jishi.prototype._画 = function (f) {
    var ctx = this._needCtx();
    ctx.save();
    this._加世界变换(ctx);
    if (this._混合) ctx.globalCompositeOperation = this._混合;
    if (this._透明 != null) ctx.globalAlpha = this._透明;
    // M207：虚线是**持久状态**，和 混合/透明度 一样每条图元重设一次
    // （`save/restore` 会把它弹回去 —— 不重设就变成「设了只管一条线」）
    if (this._虚线 && this._虚线.length && ctx.setLineDash) ctx.setLineDash(this._虚线);
    try { f(ctx); } finally { ctx.restore(); }
  };

  /**
   * 样式落地。`类` 决定「什么都没给时」的默认色：
   * 填充类给白、线给白、文本给白。
   */
  Jishi.prototype._样式 = function (ctx, s, 类) {
    s = s || {};
    var 自 = this;
    // M196：`"grad:3"` 换成真的 CanvasGradient。换不到就原样给 —— 那样 canvas 会
    // 忽略它（画不出东西），但**不会静默变成黑色**：黑色是最像「有效果」的假象。
    var 兑 = function (v) {
      if (typeof v === "string" && v.slice(0, 5) === "grad:") {
        var g = 自._渐变们[Number(v.slice(5))];
        if (g) return g;
      }
      return v;
    };
    var 填 = 兑(s["填充"]), 描 = 兑(s["描边"]);
    if (类 === "填充" && 填 == null) 填 = "#fff";
    if (类 === "线" && 描 == null) 描 = "#fff";
    if (类 === "文本" && 填 == null) 填 = "#fff";
    if (填 != null) ctx.fillStyle = 填;
    if (描 != null) ctx.strokeStyle = 描;
    if (s["线宽"] != null) ctx.lineWidth = Number(s["线宽"]) || 1;
    // M311：文字样式走 `_文字配`（位图字库 / 字族 + 回退；字族串与测量同一口径）
    if (类 === "文本" || s["字号"] != null) {
      var 配 = 自._文字配(s);
      if (!配.字库) ctx.font = 自._字体串(配);
    }
    if (s["对齐"] != null) {
      ctx.textAlign = ({ "左": "left", "中": "center", "右": "right" })[s["对齐"]] || "left";
    }
    if (s["透明度"] != null) ctx.globalAlpha = Number(s["透明度"]);
    return { 填: 填, 描: 描 };
  };

  Jishi.prototype._g准备 = function (a) {
    var 参 = JSON.parse(a[0]);
    // M338（D20）：第 7 个 = 画布选择器（默认 "#画布"）；第 8 个 = 键盘作用域
    //（"画布" 默认 / "页面" / "关"）。
    var 画布选择器 = 参[6] == null || 参[6] === "" ? "#画布" : String(参[6]);
    var 键盘模式 = 参[7] == null ? "画布" : String(参[7]);
    var 后 = this._宿主后端("图形");
    var cv = null;
    if (后 && typeof 后.取画布 === "function") {
      // M306：JS 宿主对象给画布（小游戏 = tt.createCanvas()）—— 不碰 document
      cv = 后.取画布();
      if (!cv) throw new Error("图形后端「取画布」没返回画布");
    } else {
      var doc = this._doc;
      if (!doc || !doc.querySelector) throw new Error("这个环境没有页面（没有 DOM）");
      cv = doc.querySelector(画布选择器);
      if (!cv && 画布选择器 === "#画布" && doc.createElement && doc.body && doc.body.appendChild) {
        cv = doc.createElement("canvas");
        cv.id = "画布";
        doc.body.appendChild(cv);
      }
      if (!cv) throw new Error('页面上找不到画布「' + 画布选择器 + '」（用「画布」选项指定选择器，或放一个 <canvas id="画布">）');
    }
    // M308：适配模式 / 边色 / 像素比上限（[宽, 高, 背景, 适配, 边, 像素比]）
    var 适配 = 参[3] == null ? "原始" : String(参[3]);
    var 边 = 参[4] == null ? "#000" : String(参[4]);
    var 上限 = 参[5] == null ? 0 : Number(参[5]);
    var dpr = Number(root.devicePixelRatio) || 1;
    if (上限 > 0 && dpr > 上限) dpr = 上限;
    var 设计宽, 设计高, 逻辑宽, 逻辑高, 视图;
    if (适配 === "原始") {
      // 旧行为：画布逻辑尺寸就是设计尺寸，1:1 不缩放
      设计宽 = 参[0] == null ? (cv.clientWidth || cv.width || root.innerWidth || 800) : Number(参[0]);
      设计高 = 参[1] == null ? (cv.clientHeight || cv.height || root.innerHeight || 600) : Number(参[1]);
      逻辑宽 = 设计宽; 逻辑高 = 设计高;
      cv.width = Math.max(1, Math.round(设计宽 * dpr));
      cv.height = Math.max(1, Math.round(设计高 * dpr));
      if (cv.style) { cv.style.width = 设计宽 + "px"; cv.style.height = 设计高 + "px"; }
      视图 = { 缩放: 1, 缩放y: 1, 左: 0, 上: 0 };
    } else {
      // 适配模式：画布的 CSS 尺寸 = 屏幕逻辑尺寸（clientWidth × clientHeight）
      逻辑宽 = Number(cv.clientWidth);
      逻辑高 = Number(cv.clientHeight);
      if (!(逻辑宽 > 0 && 逻辑高 > 0)) {
        // 宿主画布没有 DOM 的 clientWidth（小游戏 Canvas）：问 opts.host.图形.屏幕尺寸()
        var 后图 = this._hostBackends && this._hostBackends["图形"];
        if (后图 && typeof 后图.屏幕尺寸 === "function") {
          var 屏尺 = 后图.屏幕尺寸() || {};
          逻辑宽 = Number(屏尺.宽) || 0;
          逻辑高 = Number(屏尺.高) || 0;
        }
      }
      if (!(逻辑宽 > 0 && 逻辑高 > 0)) {
        throw new Error("适配模式「" + 适配 + "」要画布有 CSS 尺寸（clientWidth / clientHeight）"
          + " —— 宿主画布是离屏的就把屏幕逻辑尺寸补到这两个属性上，"
          + "或给 opts.host.图形.屏幕尺寸()");
      }
      设计宽 = 参[0] == null ? 逻辑宽 : Number(参[0]);
      设计高 = 参[1] == null ? 逻辑高 : Number(参[1]);
      cv.width = Math.max(1, Math.round(逻辑宽 * dpr));
      cv.height = Math.max(1, Math.round(逻辑高 * dpr));
      if (cv.style) { cv.style.width = 逻辑宽 + "px"; cv.style.height = 逻辑高 + "px"; }
      var sx = 1, sy = 1, lx = 0, ty = 0;
      if (适配 === "拉伸") {
        sx = 逻辑宽 / 设计宽; sy = 逻辑高 / 设计高;
      } else if (适配 === "适配宽") {
        sx = sy = 逻辑宽 / 设计宽;
        ty = (逻辑高 - 设计高 * sy) / 2;
      } else if (适配 === "适配高") {
        sx = sy = 逻辑高 / 设计高;
        lx = (逻辑宽 - 设计宽 * sx) / 2;
      } else if (适配 === "裁切") {
        sx = sy = Math.max(逻辑宽 / 设计宽, 逻辑高 / 设计高);
        lx = (逻辑宽 - 设计宽 * sx) / 2;
        ty = (逻辑高 - 设计高 * sy) / 2;
      } else {
        throw new Error("不认识的适配模式「" + 适配 + "」（只有：原始 / 拉伸 / 适配宽 / 适配高 / 裁切）");
      }
      视图 = { 缩放: sx, 缩放y: sy, 左: lx, 上: ty };
    }
    var ctx = cv.getContext && cv.getContext("2d");
    if (!ctx) throw new Error("这块 <canvas> 拿不到 2d 上下文");
    this._画布 = cv; this._ctx = ctx; this._dpr = dpr;
    this._宽 = 设计宽; this._高 = 设计高;
    this._适配 = 适配; this._边色 = 边;
    this._主逻辑 = { 宽: 逻辑宽, 高: 逻辑高 };
    this._视图 = 视图;
    // M196：重新准备画布 = 回到主画布（否则绘制还留在上一条离屏上，
    // 「刷新了但还是画不出来」这种最难查）
    this._目标 = null;
    var 基 = function () {
      ctx.setTransform(dpr * 视图.缩放, 0, 0, dpr * 视图.缩放y,
                       dpr * 视图.左, dpr * 视图.上);
    };
    // 先把整块物理画布铺上「边」色（适配模式有黑边时才有意义），再铺背景
    if (适配 !== "原始") {
      ctx.setTransform(1, 0, 0, 1, 0, 0);
      ctx.fillStyle = 边;
      ctx.fillRect(0, 0, cv.width, cv.height);
    }
    基();
    if (参[2]) { ctx.fillStyle = 参[2]; ctx.fillRect(0, 0, 设计宽, 设计高); }
    this._挂输入(cv, 键盘模式, 画布选择器);
    return { 宽: 设计宽, 高: 设计高 };
  };

  Jishi.prototype._g清屏 = function (a) {
    var ctx = this._needCtx();
    var 尺 = this._目标尺寸();
    // 清屏**不吃相机**：它清的是整块画布，不是世界坐标里的某一块
    ctx.save();
    if (!this._目标) {
      var v = this._视图, d = this._dpr;
      if (this._适配 !== "原始") {
        // 适配模式：整块物理画布先铺「边」色（上下/左右黑边），再填设计区
        ctx.setTransform(1, 0, 0, 1, 0, 0);
        ctx.globalAlpha = 1;
        ctx.fillStyle = this._边色 || "#000";
        ctx.fillRect(0, 0, this._画布.width, this._画布.height);
      }
      ctx.setTransform(d * v.缩放, 0, 0, d * v.缩放y, d * v.左, d * v.上);
    } else {
      ctx.setTransform(1, 0, 0, 1, 0, 0);
    }
    ctx.globalAlpha = 1;
    ctx.fillStyle = String(a[0] || "#000");
    ctx.fillRect(0, 0, 尺[0], 尺[1]);
    ctx.restore();
    return null;
  };

  // ---- M196：离屏画布 ------------------------------------------------------

  /**
   * 建一块离屏画布，返回句柄。
   *
   * 📌 离屏画布**按逻辑像素建**（`width = 宽`，不乘 DPR）：它是拿来当中间结果
   * 用的，贴到主画布时由主画布负责缩放。乘了 DPR 反而会「贴上去大一圈」。
   */
  Jishi.prototype._g离屏 = function (a) {
    var 宽 = Math.max(1, Math.round(Number(a[0]) || 1));
    var 高 = Math.max(1, Math.round(Number(a[1]) || 1));
    var 后 = this._宿主后端("图形");
    var cv = null;
    if (后 && typeof 后.建画布 === "function") {
      cv = 后.建画布(宽, 高);
      if (!cv) throw new Error("图形后端「建画布」没返回画布");
    } else {
      var doc = this._doc;
      cv = doc && doc.createElement ? doc.createElement("canvas") : null;
      if (!cv) throw new Error("这个环境建不了离屏画布（没有 document.createElement）");
    }
    cv.width = 宽; cv.height = 高;
    var ctx = cv.getContext && cv.getContext("2d");
    if (!ctx) throw new Error("离屏画布拿不到 2d 上下文");
    var id = this._离屏序++;
    this._离屏们[id] = { cv: cv, ctx: ctx, 宽: 宽, 高: 高 };
    return id;
  };

  /** 切换绘制目标（`空` = 主画布）。 */
  Jishi.prototype._g用画布 = function (a) {
    if (a[0] == null || a[0] === undefined) {
      this._目标 = null;
      return null;
    }
    var id = Number(a[0]);
    var 块 = this._离屏们[id];
    if (!块) {
      throw new Error("没有句柄为 " + a[0] + " 的离屏画布 —— 先用 图形.离屏(宽, 高) 建一块");
    }
    this._目标 = 块;
    return null;
  };

  /** M308：句柄查图源 —— 图像句柄（就绪后）或离屏画布句柄（立即就绪）。
   *  `等加载` 为真时图还没就绪给 null（旧 画图/画子图 的异步语义）；离屏句柄永远可用。 */
  Jishi.prototype._取图源 = function (id, 等加载) {
    var 项 = this._图[id];
    if (项) {
      if (!项.就绪) return null;
      var im = 项.img;
      return { 源: im, 宽: im.width || im.naturalWidth || 0, 高: im.height || im.naturalHeight || 0 };
    }
    var 离 = this._离屏们[Number(id)];
    if (离) return { 源: 离.cv, 宽: 离.宽, 高: 离.高 };
    return null;
  };

  /** 把离屏画布贴到**当前目标**上（M308：选项认 透明度 / 缩放 / 旋转 / 翻转）。 */
  Jishi.prototype._g贴到 = function (a) {
    var 块 = this._离屏们[Number(a[0])];
    if (!块) {
      throw new Error("没有句柄为 " + a[0] + " 的离屏画布 —— 先用 图形.离屏(宽, 高) 建一块");
    }
    var 选 = JSON.parse(a[3] || "{}");
    var 透 = 选["透明度"];
    var 缩 = 选["缩放"] == null ? 1 : Number(选["缩放"]);
    var 转 = (Number(选["旋转"]) || 0) * Math.PI / 180;
    var 翻 = 选["翻转"];
    var 翻x = 翻 === "横" || 翻 === "水平" ? -1 : 1;
    var 翻y = 翻 === "纵" || 翻 === "垂直" ? -1 : 1;
    var x = Number(a[1]) || 0, y = Number(a[2]) || 0;
    this._画(function (ctx) {
      if (透 != null) ctx.globalAlpha = Number(透);
      var w = 块.宽 * 缩, h = 块.高 * 缩;
      if (转 || 翻x < 0 || 翻y < 0) {
        ctx.translate(x + w / 2, y + h / 2);
        if (转) ctx.rotate(转);
        if (翻x < 0 || 翻y < 0) ctx.scale(翻x, 翻y);
        ctx.drawImage(块.cv, 0, 0, 块.宽, 块.高, -w / 2, -h / 2, w, h);
      } else {
        ctx.drawImage(块.cv, x, y, w, h);
      }
    });
    return null;
  };

  /** 读离屏画布上一个像素（`[红,绿,蓝,透明]`）。 */
  Jishi.prototype._g离屏像素 = function (a) {
    var 块 = this._离屏们[Number(a[0])];
    if (!块) {
      throw new Error("没有句柄为 " + a[0] + " 的离屏画布 —— 先用 图形.离屏(宽, 高) 建一块");
    }
    var x = Math.floor(Number(a[1]) || 0);
    var y = Math.floor(Number(a[2]) || 0);
    if (x < 0 || y < 0 || x >= 块.宽 || y >= 块.高) {
      throw new Error("离屏像素 (" + x + ", " + y + ") 越界 —— 这块画布是 "
        + 块.宽 + " × " + 块.高);
    }
    var d = 块.ctx.getImageData(x, y, 1, 1).data;
    return [d[0], d[1], d[2], d.length > 3 ? d[3] : 255];
  };

  // ---- M207：虚线 / 圆角 / 九宫格 / 纹理池 / 批量 / 截图 ---------------------

  /** 虚线（`[]` = 实线）。存成状态，由 `_画` 每条图元重设。 */
  Jishi.prototype._g虚线 = function (a) {
    var 段 = JSON.parse(a[0] || "[]");
    if (!Array.isArray(段)) throw new Error("虚线要一个数字列表，例如 [6, 4]");
    for (var i = 0; i < 段.length; i++) {
      var n = Number(段[i]);
      if (!(n >= 0)) throw new Error("虚线的段长不能是负数：" + 段[i]);
      段[i] = n;
    }
    this._虚线 = 段;
    return null;
  };

  /**
   * 圆角矩形。
   *
   * 📌 优先用原生 `roundRect`（Chrome 99+/Safari 16+）；没有就手写
   * （`arcTo` 四段）—— 判据的假 canvas 两种都能对上。
   */
  Jishi.prototype._g圆角矩形 = function (a) {
    var 自 = this;
    var 圆 = Math.max(0, Number(a[4]) || 0);
    this._画(function (ctx) {
      var s = 自._样式(ctx, JSON.parse(a[5] || "{}"), "填充");
      var x = a[0], y = a[1], w = a[2], h = a[3];
      ctx.beginPath();
      if (圆 > 0 && ctx.roundRect) {
        ctx.roundRect(x, y, w, h, 圆);
      } else if (圆 > 0 && ctx.arcTo) {
        var r = Math.min(圆, Math.abs(w) / 2, Math.abs(h) / 2);
        ctx.moveTo(x + r, y);
        ctx.arcTo(x + w, y, x + w, y + h, r);
        ctx.arcTo(x + w, y + h, x, y + h, r);
        ctx.arcTo(x, y + h, x, y, r);
        ctx.arcTo(x, y, x + w, y, r);
        ctx.closePath();
      } else {
        ctx.rect(x, y, w, h);
      }
      if (s.填 != null) ctx.fill();
      if (s.描 != null) ctx.stroke();
    });
    return null;
  };

  /**
   * 九宫格（9-slice）：四角不拉伸、四边单向拉伸、中心双向拉伸。
   *
   * 用途就一个：**同一张图当不同尺寸的按钮/面板**（一张圆角边框图，
   * 做成 200×60 和 80×300 都不变形）。
   */
  Jishi.prototype._g九宫格 = function (a) {
    var 源 = this._取图源(a[0], true);
    if (!源) return null;                  // 没加载完：跳过这次绘制（同 画图）
    var img = 源.源;
    var sx = 0, sy = 0;
    var sw = 源.宽;
    var sh = 源.高;
    if (!sw || !sh) return null;
    var dx = Number(a[1]) || 0, dy = Number(a[2]) || 0;
    var dw = Number(a[3]) || sw, dh = Number(a[4]) || sh;
    var 边 = Number(a[5]) || 0;
    if (边 <= 0) throw new Error("九宫格的「边」要大于 0");
    if (边 * 2 > sw || 边 * 2 > sh) {
      throw new Error("九宫格的「边」(" + 边 + ") 太大了 —— 原图是 "
        + sw + " × " + sh + "，边不能超过较短边的一半");
    }
    var 选 = JSON.parse(a[6] || "{}");
    var 自 = this;
    // 目标侧的角也用同一条边（保持像素比例）；边比目标还大时按目标的一半算
    var d边 = Math.min(边, Math.abs(dw) / 2, Math.abs(dh) / 2);
    this._画(function (ctx) {
      if (选["透明度"] != null) ctx.globalAlpha = Number(选["透明度"]);
      var 源x = [0, 边, sw - 边];
      var 源w = [边, sw - 边 * 2, 边];
      var 目x = [dx, dx + d边, dx + dw - d边];
      var 目w = [d边, dw - d边 * 2, d边];
      var 源y = [0, 边, sh - 边];
      var 源h = [边, sh - 边 * 2, 边];
      var 目y = [dy, dy + d边, dy + dh - d边];
      var 目h = [d边, dh - d边 * 2, d边];
      for (var 行 = 0; 行 < 3; 行++) {
        for (var 列 = 0; 列 < 3; 列++) {
          ctx.drawImage(img, 源x[列], 源y[行], 源w[列], 源h[行],
                        目x[列], 目y[行], 目w[列], 目h[行]);
        }
      }
    });
    return null;
  };

  /**
   * 借一块离屏画布（**复用池**）。
   *
   * 为什么要有：`离屏()` 每调一次就新建一块 canvas，每帧 100 块 = 每秒几千块，
   * 内存与 GC 都受不了（画布是显存对象，不是普通数组）。借还池按「宽x高」分组，
   * 同尺寸的反复用同一批。
   *
   * ⚠️ 借来的画布**不清空就是上一帧的画面**（比新建更糟）—— 所以这里**借出即清**。
   */
  Jishi.prototype._g借画布 = function (a) {
    var 宽 = Math.max(1, Math.round(Number(a[0]) || 1));
    var 高 = Math.max(1, Math.round(Number(a[1]) || 1));
    var 键 = 宽 + "x" + 高;
    if (!this._池) this._池 = { 空闲: {}, 借出: {}, 新建: 0 };
    var 组 = this._池.空闲[键] || (this._池.空闲[键] = []);
    var 块 = 组.pop();
    if (!块) {
      var doc = this._doc;
      var cv = doc && doc.createElement ? doc.createElement("canvas") : null;
      if (!cv) throw new Error("这个环境建不了离屏画布（没有 document.createElement）");
      cv.width = 宽; cv.height = 高;
      var ctx = cv.getContext && cv.getContext("2d");
      if (!ctx) throw new Error("离屏画布拿不到 2d 上下文");
      块 = { cv: cv, ctx: ctx, 宽: 宽, 高: 高, 键: 键 };
      this._池.新建 += 1;
    } else {
      if (块.ctx.setTransform) 块.ctx.setTransform(1, 0, 0, 1, 0, 0);
      块.ctx.clearRect(0, 0, 宽, 高);
    }
    var id = this._离屏序++;
    this._离屏们[id] = 块;
    this._池.借出[id] = 块;
    return id;
  };

  /** 还回池里。还的时候**不能**还是当前绘制目标（否则后面的图元会画进池子）。 */
  Jishi.prototype._g还画布 = function (a) {
    var id = Number(a[0]);
    var 块 = this._池 && this._池.借出 ? this._池.借出[id] : null;
    if (!块) {
      throw new Error("画布 " + a[0] + " 不是借来的 —— 只有 借画布() 拿到的才能 还画布()");
    }
    if (this._目标 && this._目标 === 块) this._目标 = null;
    delete this._池.借出[id];
    delete this._离屏们[id];
    (this._池.空闲[块.键] || (this._池.空闲[块.键] = [])).push(块);
    return null;
  };

  /** 池的现状（判据用：借还 100 次之后 `新建` 应当只有个位数）。 */
  Jishi.prototype._g池信息 = function () {
    var 空 = 0;
    var 组s = (this._池 && this._池.空闲) || {};
    for (var k in 组s) if (Object.prototype.hasOwnProperty.call(组s, k)) 空 += 组s[k].length;
    var 借 = 0;
    for (var id in (this._池 && this._池.借出) || {}) {
      if (Object.prototype.hasOwnProperty.call(this._池.借出, id)) 借 += 1;
    }
    return { 空闲: 空, 借出: 借, 新建: (this._池 && this._池.新建) || 0 };
  };

  /**
   * 批量绘制：一次宿主调用画 N 个图元。
   *
   * 为什么要：每个图元一次 `host_call` 就是一次 wasm↔JS 的 JSON 往返
   * （几百字节的字符串 + 解析）。200 个瓦片 = 200 次往返，实测比「画」本身贵得多。
   * 批量把 200 次压成 1 次。
   *
   * 图元的形状：`["矩形", x, y, 宽, 高, {"填充": "#f00"}]` —— 头一项是图元名，
   * 后面与 `图形.矩形(...)` 的参数**同一个顺序**（学一套就够）。
   */
  Jishi.prototype._g批量 = function (a) {
    var 列 = JSON.parse(a[0] || "[]");
    if (!Array.isArray(列)) throw new Error("批量要一个图元列表");
    for (var i = 0; i < 列.length; i++) {
      var 项 = 列[i];
      if (!Array.isArray(项) || !项.length) {
        throw new Error("批量第 " + (i + 1) + " 项不是 [图元名, 参数…]");
      }
      var 名 = String(项[0]);
      var 参 = 项.slice(1).map(function (v) {
        // 样式/选项在 JSON 里是对象；各图元实现按「JSON 文本」解析 ⇒ 转回去
        return (v && typeof v === "object") ? JSON.stringify(v) : v;
      });
      this._一个图元(名, 参, i + 1);
    }
    return null;
  };

  /** 批量里的单项分发。能画的东西与 `图形.*` 同名（不认识的**报错**，不跳过）。 */
  Jishi.prototype._一个图元 = function (名, 参, 序) {
    switch (名) {
      case "矩形": return this._g形状("rect", 参);
      case "圆": return this._g形状("circle", 参);
      case "椭圆": return this._g形状("ellipse", 参);
      case "线": return this._g形状("line", 参);
      case "多边形": return this._g多边形(参);
      case "文本": return this._g文本(参);
      case "圆角矩形": return this._g圆角矩形(参);
      case "画图": return this._g画图(参, false);
      case "画子图": return this._g画图(参, true);
      case "九宫格": return this._g九宫格(参);
      default:
        throw new Error("批量第 " + 序 + " 项的图元「" + 名 + "」不认识"
          + "（能用：矩形 / 圆 / 椭圆 / 线 / 多边形 / 文本 / 圆角矩形 / 画图 / 画子图 / 九宫格）");
    }
  };

  /**
   * 当前**目标画布**的整块像素（base64 的 RGBA）—— 给 `图形.截图` 用。
   *
   * 📌 给的是**位图**尺寸（含 devicePixelRatio）：逻辑 800×600 在 2 倍屏上是
   * 1600×1200。PNG 的编码在 Rust 侧做（`pngenc`），所以判据能逐字节验。
   */
  Jishi.prototype._g像素块 = function () {
    this._needCtx();                    // 没准备过就先准备一块
    var ctx = this._needCtx();
    var 宽, 高;
    if (this._目标) {
      宽 = Math.max(1, Math.round(this._目标.宽));
      高 = Math.max(1, Math.round(this._目标.高));
    } else {
      // M308：主画布给整块物理画布（适配后就是屏幕尺寸 1688×780 之类）
      宽 = Math.max(1, Math.round(this._画布.width));
      高 = Math.max(1, Math.round(this._画布.height));
    }
    var im = ctx.getImageData(0, 0, 宽, 高);
    return { 宽: 宽, 高: 高, 数据: 转base64(im.data) };
  };

  /** Uint8ClampedArray → base64（浏览器用 btoa、Node 用 Buffer，两边都不慢）。 */
  function 转base64(字节) {
    if (typeof Buffer !== "undefined" && Buffer.from) {
      return Buffer.from(字节.buffer ? 字节 : 字节, 字节.byteOffset || 0,
                        字节.byteLength || 字节.length).toString("base64");
    }
    var 段 = [];
    var CH = 0x8000;
    for (var i = 0; i < 字节.length; i += CH) {
      段.push(String.fromCharCode.apply(null, 字节.subarray(i, i + CH)));
    }
    return root.btoa(段.join(""));
  }

  // ---- M196：裁剪 ----------------------------------------------------------

  /**
   * 把后面的绘制裁到一个矩形里。
   *
   * ⚠️ 存的是**世界坐标**（和所有图元一样吃相机）。`save()` 在这里配一次，
   * `清裁剪` 负责 `restore()` —— 所以 `设裁剪` / `清裁剪` **必须配对**，
   * 多清一次会报错（那基本一定是逻辑写错了）。
   */
  Jishi.prototype._g设裁剪 = function (a) {
    var 矩 = JSON.parse(a[0]);
    var ctx = this._needCtx();
    ctx.save();
    this._加世界变换(ctx);
    ctx.beginPath();
    ctx.rect(矩[0], 矩[1], 矩[2], 矩[3]);
    ctx.clip();
    this._裁剪层 += 1;
    return null;
  };

  Jishi.prototype._g清裁剪 = function () {
    if (this._裁剪层 <= 0) {
      throw new Error("没有可以清掉的裁剪 —— 设裁剪 / 清裁剪 要配对");
    }
    this._needCtx().restore();
    this._裁剪层 -= 1;
    return null;
  };

  // ---- M311：字体 / 位图字库 ----------------------------------------------

  /**
   * `字体.载入` 的值落地（Rust 侧已经用自带解析器验过字节、算好稳定名）。
   * 顺序：宿主 `opts.host.图形.载字体(族, 回退, dataUrl, base64)` → 浏览器 FontFace →
   * `@font-face` 样式；都没有就明确报错。**载入成功才改默认字族**（失败仍用旧字体）。
   */
  Jishi.prototype._g载字体 = function (a) {
    var 族 = String(a[0]);
    var mime = String(a[1] || "font/ttf");
    var b64 = String(a[2] || "");
    var 回退 = String(a[3] || "sans-serif");
    var 字重 = null;
    if (a.length > 4 && a[4] !== null && a[4] !== undefined && String(a[4]).length) {
      var w = Number(a[4]);
      if (isFinite(w)) 字重 = w;
    }
    var dataUrl = "data:" + mime + ";base64," + b64;
    var 后 = this._启用 && this._启用["图形"] ? this._宿主后端("图形") : null;
    if (后 && typeof 后.载字体 === "function") {
      后.载字体(族, 回退, dataUrl, b64, 字重);
    } else if (root.FontFace && this._doc && this._doc.fonts
               && typeof this._doc.fonts.add === "function") {
      var 描 = 字重 != null ? { weight: String(字重) } : undefined;
      var face = 描 ? new root.FontFace(族, "url(" + dataUrl + ")", 描)
                    : new root.FontFace(族, "url(" + dataUrl + ")");
      var 自 = this;
      var p = face.load();
      if (p && typeof p.then === "function") {
        p.then(function (f) {
          try { 自._doc.fonts.add(f); } catch (_) {}
        }, function () { /* 异步加载失败：照旧按回退字族画（不静默死字） */ });
      } else {
        try { this._doc.fonts.add(face); } catch (_) {}
      }
    } else if (this._doc && this._doc.head && typeof this._doc.createElement === "function") {
      var st = this._doc.createElement("style");
      if (!st) throw new Error("这个平台不能载字体：造不出 <style>，也没有 opts.host.图形.载字体");
      st.textContent = '@font-face{font-family:"' + 族 + '";src:url(' + dataUrl + ');'
        + (字重 != null ? "font-weight:" + 字重 + ";" : "") + "}";
      this._doc.head.appendChild(st);
    } else {
      throw new Error("这个平台不能载字体：没有 FontFace / document，也没有 opts.host.图形.载字体");
    }
    this._字体族[族] = { 回退: 回退, 字重: 字重 };
    this._默认字体 = 族;       // 载入后 `图形.文本` 默认用它（带回退链）
    return 族;
  };

  /** `图形.设字体(族 | 空)`：设默认矢量字族（空 = 回到 sans-serif）。 */
  Jishi.prototype._g设字体 = function (a) {
    if (a[0] == null) { this._默认字体 = null; return null; }
    var t = String(a[0]);
    this._默认字体 = t.length ? t : null;
    return null;
  };

  /** `图形.字库(图集句柄, 字形表, 选项)` → 字库句柄（整数）。 */
  Jishi.prototype._g字库 = function (a) {
    var 图 = Number(a[0]);
    var 字形 = JSON.parse(a[1] || "{}");
    var 选 = JSON.parse(a[2] || "{}");
    if (!this._图[图] && !this._离屏们[图]) {
      throw new Error("没有句柄为 " + a[0] + " 的图或离屏画布 —— 先用 图形.读图 / 图形.离屏 拿一个");
    }
    var 字高 = 选["字高"] != null ? Number(选["字高"]) : 0;
    var 最大 = 0;
    for (var k in 字形) {
      if (!Object.prototype.hasOwnProperty.call(字形, k)) continue;
      if (Number(字形[k][3]) > 最大) 最大 = Number(字形[k][3]);
    }
    if (!(字高 > 0)) 字高 = 最大 > 0 ? 最大 : 16;
    var 库 = {
      图集: 图,
      字高: 字高,
      缺省: 选["缺省"] === undefined ? "?" : 选["缺省"],
      字形: {}
    };
    for (var 字 in 字形) {
      if (!Object.prototype.hasOwnProperty.call(字形, 字)) continue;
      var r = 字形[字];
      库.字形[字] = { x: r[0], y: r[1], 宽: r[2], 高: r[3], 前进: r[4], 偏x: r[5], 偏y: r[6] };
    }
    var id = this._字库序++;
    this._字库们[id] = 库;
    return id;
  };

  /** `图形.设字库(句柄 | 空)`：设当前位图字库；空 / 0 = 回到矢量字体。 */
  Jishi.prototype._g设字库 = function (a) {
    if (a[0] == null) { this._当前字库 = 0; return null; }
    var id = Number(a[0]);
    if (!(id > 0) || !this._字库们[id]) {
      throw new Error("没有句柄为 " + a[0] + " 的位图字库 —— 先用 图形.字库(图集句柄, 字形表, 选项) 建一个");
    }
    this._当前字库 = id;
    return null;
  };

  /** 文字配置：样式里的 `字体` 优先（整数 = 位图字库句柄，文本 = 矢量字族），
   *  没写就看当前字库 / 默认字族。字号：位图缺省 = `字高`，矢量缺省 = 16。 */
  Jishi.prototype._文字配 = function (s) {
    s = s || {};
    var 有 = Object.prototype.hasOwnProperty.call(s, "字体");
    var 字库 = null;
    if (有 && typeof s["字体"] === "number") {
      var id = Number(s["字体"]);
      if (id > 0) {
        字库 = this._字库们[id];
        if (!字库) {
          throw new Error("没有句柄为 " + s["字体"] + " 的位图字库 —— 先用 图形.字库(图集句柄, 字形表, 选项) 建一个");
        }
      }
    } else if (!有 && this._当前字库 > 0) {
      字库 = this._字库们[this._当前字库] || null;
    }
    if (字库) {
      var 号 = s["字号"] != null ? Number(s["字号"]) : 字库.字高;
      if (!(号 > 0)) 号 = 字库.字高;
      return { 字库: 字库, 族: null, 字号: 号 };
    }
    var 族 = null;
    if (有 && typeof s["字体"] === "string") 族 = s["字体"];
    else if (!有) 族 = this._默认字体;
    return { 字库: null, 族: 族, 字号: Number(s["字号"]) || 16 };
  };

  /** 矢量文字的 CSS font 串：`字号px "字族", 回退`（没字族 = 旧的 `字号px sans-serif`）。 */
  Jishi.prototype._字体串 = function (配) {
    var 族 = 配.族 || this._默认字体;
    if (!族) return 配.字号 + "px sans-serif";
    var 记 = this._字体族[族];
    var 回 = (记 && 记.回退) ? 记.回退 : "sans-serif";
    var 重 = (记 && 记.字重 != null) ? (记.字重 + " ") : "";
    return 重 + 配.字号 + 'px "' + String(族).replace(/"/g, "") + '", ' + 回;
  };

  /** 位图字库里某个字的字形（缺字回退到 `缺省` 字形；都没有给 null）。 */
  Jishi.prototype._字库字 = function (字库, ch) {
    var g = 字库.字形[ch];
    if (!g && 字库.缺省) g = 字库.字形[字库.缺省];
    return g || null;
  };

  /** 位图文字的宽度（前进之和 × 字号/字高）。`测文本` / `文字折行` / 居中 / 右对齐共用。 */
  Jishi.prototype._字库宽 = function (字库, 文, 字号) {
    var 缩 = 字号 / 字库.字高;
    var 宽 = 0;
    var 字们 = Array.from(String(文));
    for (var i = 0; i < 字们.length; i++) {
      var g = this._字库字(字库, 字们[i]);
      if (g) 宽 += g.前进 * 缩;
    }
    return 宽;
  };

  /** 画位图文字：基线 `y`、起点 `x`（对齐按样式 `对齐` 调）；图集没就绪就跳过这一帧。
   *  1:1 时整数像素逐块 drawImage（各端像素一致）；缩放时关掉平滑（保持像素风）。 */
  Jishi.prototype._字库画 = function (ctx, 字库, 文, x, y, 样, 字号) {
    var 项 = this._取图源(字库.图集, false);
    if (!项) return;
    var 源 = 项.源;
    var 缩 = 字号 / 字库.字高;
    var 总宽 = this._字库宽(字库, 文, 字号);
    var 笔 = x;
    if (样["对齐"] === "中") 笔 = x - 总宽 / 2;
    else if (样["对齐"] === "右") 笔 = x - 总宽;
    var 旧平 = ctx.imageSmoothingEnabled;
    if (缩 !== 1) ctx.imageSmoothingEnabled = false;
    var 字们 = Array.from(String(文));
    for (var i = 0; i < 字们.length; i++) {
      var g = this._字库字(字库, 字们[i]);
      if (!g) continue;
      if (g.宽 > 0 && g.高 > 0) {
        var dx = Math.round(笔 + g.偏x * 缩);
        var dy = Math.round(y - (字库.字高 - g.偏y) * 缩);
        var dw = Math.round(g.宽 * 缩);
        var dh = Math.round(g.高 * 缩);
        if (dw > 0 && dh > 0) {
          ctx.drawImage(源, g.x, g.y, g.宽, g.高, dx, dy, dw, dh);
        }
      }
      笔 += g.前进 * 缩;
    }
    if (缩 !== 1) ctx.imageSmoothingEnabled = 旧平;
  };

  // ---- M196：文字排版 ------------------------------------------------------

  /**
   * 按最大宽度折行，返回行列表。
   *
   * 规则（**按真实字宽量，不按字数**）：
   * 1. 先按 `\n` 分段，每段各自折；
   * 2. 逐字符累加，超宽就断 —— 但如果这一行里有空格、且空格在行的**后半段**，
   *    就回退到那个空格断（英文单词不被劈开）；
   * 3. 段落里的空行保留成空串（用户显式写的空行不该被吃掉）。
   *
   * M311：度量与 `图形.文本` / `测文本` 同一口径（位图字库走字库宽度，矢量走
   * `ctx.font` = `_字体串`）；按码点逐字，不劈代理对。
   */
  Jishi.prototype._g文字折行 = function (a) {
    var 文 = String(a[0] == null ? "" : a[0]);
    var 限 = Number(a[1]) || 1;
    var 样 = JSON.parse(a[2] || "{}");
    var 配 = this._文字配(样);
    var 量;
    var ctx = null;
    if (配.字库) {
      var 自0 = this;
      var 库 = 配.字库, 号0 = 配.字号;
      量 = function (s) { return 自0._字库宽(库, s, 号0); };
    } else {
      ctx = this._needCtx();
      ctx.save();
      ctx.font = this._字体串(配);
      量 = function (s) { return ctx.measureText(s).width; };
    }
    var 行们 = [];
    var 段们 = 文.split("\n");
    for (var i = 0; i < 段们.length; i++) {
      var 段 = 段们[i];
      if (!段) { 行们.push(""); continue; }
      var 当前 = [];
      var 字们 = Array.from(段);
      for (var k = 0; k < 字们.length; k++) {
        var ch = 字们[k];
        var 试 = 当前.join("") + ch;
        if (当前.length && 量(试) > 限) {
          var 空 = 当前.lastIndexOf(" ");
          if (空 > 0 && 空 >= 当前.length * 0.4) {
            行们.push(当前.slice(0, 空).join(""));
            当前 = 当前.slice(空 + 1).concat([ch]);
          } else {
            行们.push(当前.join(""));
            当前 = [ch];
          }
        } else {
          当前.push(ch);
        }
      }
      if (当前.length) 行们.push(当前.join(""));
    }
    if (ctx) ctx.restore();
    return 行们;
  };

  /** 折行并逐行画。`y` 是**第一行的基线**。 */
  Jishi.prototype._g写段落 = function (a) {
    var 样 = JSON.parse(a[4] || "{}");
    var 行们 = this._g文字折行([a[0], a[3], a[4]]);
    var 配 = this._文字配(样);
    var 距 = Number(样["行距"]) || 配.字号 * 1.5;
    var x = Number(a[1]) || 0;
    var y = Number(a[2]) || 0;
    var 自 = this;
    this._画(function (ctx) {
      自._样式(ctx, 样, "文本");
      for (var i = 0; i < 行们.length; i++) {
        if (!行们[i]) continue;
        if (配.字库) 自._字库画(ctx, 配.字库, 行们[i], x, y + i * 距, 样, 配.字号);
        else ctx.fillText(行们[i], x, y + i * 距);
      }
    });
    return null;
  };

  // ---- M196：路径 ----------------------------------------------------------

  /**
   * 路径是**数据**（一串操作），不是 ctx 状态。
   *
   * 为什么不直接 beginPath/moveTo：ctx 的路径是**一次性**的 —— 填充完就没了，
   * 想「先描边再填充」或「平移着重画几遍」都得重放。存成数据后这些都是自然的，
   * 而且**判据能直接比对指令序列**（真 canvas 才需要看像素）。
   */
  Jishi.prototype._g路径 = function () {
    var id = this._路径序++;
    this._路径们[id] = [];
    return id;
  };

  Jishi.prototype._路径加 = function (id, 步) {
    var p = this._路径们[Number(id)];
    if (!p) {
      throw new Error("没有句柄为 " + id + " 的路径 —— 先用 图形.路径() 建一条");
    }
    p.push(步);
    return null;
  };

  Jishi.prototype._g移到 = function (a) {
    return this._路径加(a[0], ["moveTo", Number(a[1]) || 0, Number(a[2]) || 0]);
  };

  Jishi.prototype._g线到 = function (a) {
    return this._路径加(a[0], ["lineTo", Number(a[1]) || 0, Number(a[2]) || 0]);
  };

  Jishi.prototype._g弧到 = function (a) {
    return this._路径加(a[0], ["arcTo",
      Number(a[1]) || 0, Number(a[2]) || 0,
      Number(a[3]) || 0, Number(a[4]) || 0,
      Number(a[5]) || 0]);
  };

  Jishi.prototype._g闭合路径 = function (a) {
    return this._路径加(a[0], ["closePath"]);
  };

  /** 把存的步骤重放到 ctx 上（填充/描边共用）。 */
  Jishi.prototype._路径重放 = function (ctx, p) {
    ctx.beginPath();
    for (var i = 0; i < p.length; i++) {
      var 步 = p[i];
      if (步[0] === "moveTo") ctx.moveTo(步[1], 步[2]);
      else if (步[0] === "lineTo") ctx.lineTo(步[1], 步[2]);
      else if (步[0] === "arcTo") ctx.arcTo(步[1], 步[2], 步[3], 步[4], 步[5]);
      else if (步[0] === "closePath") ctx.closePath();
    }
  };

  Jishi.prototype._g填充路径 = function (a) {
    var p = this._路径们[Number(a[0])];
    if (!p) throw new Error("没有句柄为 " + a[0] + " 的路径 —— 先用 图形.路径() 建一条");
    var 样 = JSON.parse(a[1] || "{}");
    var 自 = this;
    this._画(function (ctx) {
      var s = 自._样式(ctx, 样, "填充");
      自._路径重放(ctx, p);
      if (s.填 != null) ctx.fill();
    });
    return null;
  };

  Jishi.prototype._g描边路径 = function (a) {
    var p = this._路径们[Number(a[0])];
    if (!p) throw new Error("没有句柄为 " + a[0] + " 的路径 —— 先用 图形.路径() 建一条");
    var 样 = JSON.parse(a[1] || "{}");
    var 自 = this;
    this._画(function (ctx) {
      var s = 自._样式(ctx, 样, "线");
      自._路径重放(ctx, p);
      if (s.描 != null) ctx.stroke();
    });
    return null;
  };

  // ---- M196：渐变 ----------------------------------------------------------

  /** 色标 JSON（`[[位置, 颜色], …]`）→ 往渐变对象上加。 */
  Jishi.prototype._上色标 = function (g, 色们) {
    for (var i = 0; i < 色们.length; i++) {
      var 项 = 色们[i];
      g.addColorStop(Math.max(0, Math.min(1, Number(项[0]))), String(项[1]));
    }
    return g;
  };

  /**
   * 线性渐变。返回值是 `"grad:3"` 这种标记 —— 能直接写进样式的
   * `"填充"` / `"描边"`（`_样式` 会兑成真的渐变对象）。
   *
   * 📌 坐标是**世界坐标**（跟着相机）。因为渐变对象是在 `_画` 的 translate
   * 之后建的，用户写什么就是什么，不用自己加相机偏移。
   */
  Jishi.prototype._g线性渐变 = function (a) {
    var ctx = this._needCtx();
    var g = ctx.createLinearGradient(
      Number(a[0]) || 0, Number(a[1]) || 0, Number(a[2]) || 0, Number(a[3]) || 0);
    this._上色标(g, JSON.parse(a[4] || "[]"));
    var id = this._渐变序++;
    this._渐变们[id] = g;
    return "grad:" + id;
  };

  Jishi.prototype._g径向渐变 = function (a) {
    var ctx = this._needCtx();
    var g = ctx.createRadialGradient(
      Number(a[0]) || 0, Number(a[1]) || 0, Number(a[2]) || 0,
      Number(a[0]) || 0, Number(a[1]) || 0, Number(a[3]) || 1);
    this._上色标(g, JSON.parse(a[4] || "[]"));
    var id = this._渐变序++;
    this._渐变们[id] = g;
    return "grad:" + id;
  };

  // ---- M196：混合 ----------------------------------------------------------

  Jishi.prototype._g设混合 = function (a) {
    this._混合 = a[0] == null ? null : String(a[0]);
    return null;
  };

  Jishi.prototype._g设透明度 = function (a) {
    var v = Number(a[0]);
    this._透明 = isFinite(v) ? Math.max(0, Math.min(1, v)) : null;
    return null;
  };

  /**
   * M197：转场遮罩。`(效果, 进度 0–1)`。
   *
   * 📌 它**不吃相机**（`setTransform` 到 dpr 原点）：遮罩盖的是整块画布，
   * 不是世界坐标里的某一块 —— 跟着相机走的话，镜头一移遮罩就露出边来。
   */
  Jishi.prototype._g转场帧 = function (a) {
    var 效 = String(a[0] || "");
    var 进 = Math.max(0, Math.min(1, Number(a[1]) || 0));
    var ctx = this._needCtx();
    var 宽, 高;
    if (this._目标) {
      宽 = this._目标.宽; 高 = this._目标.高;
    } else {
      宽 = this._画布.width; 高 = this._画布.height;
    }
    ctx.save();
    ctx.setTransform(1, 0, 0, 1, 0, 0);
    ctx.fillStyle = "#000";
    if (效 === "淡出") {
      ctx.globalAlpha = 进;
      ctx.fillRect(0, 0, 宽, 高);
    } else if (效 === "淡入") {
      ctx.globalAlpha = 1 - 进;
      ctx.fillRect(0, 0, 宽, 高);
    } else if (效 === "擦除") {
      ctx.fillRect(0, 0, 宽 * 进, 高);
    }
    ctx.restore();
    return null;
  };

  Jishi.prototype._g形状 = function (种, a) {
    var 自 = this;
    this._画(function (ctx) {
      if (种 === "rect") {
        var s = 自._样式(ctx, JSON.parse(a[4] || "{}"), "填充");
        var 圆角 = Number((JSON.parse(a[4] || "{}")["圆角"]) || 0);
        if (圆角 > 0 && ctx.roundRect) {
          ctx.beginPath(); ctx.roundRect(a[0], a[1], a[2], a[3], 圆角);
          if (s.填 != null) ctx.fill();
          if (s.描 != null) ctx.stroke();
        } else {
          if (s.填 != null) ctx.fillRect(a[0], a[1], a[2], a[3]);
          if (s.描 != null) ctx.strokeRect(a[0], a[1], a[2], a[3]);
        }
      } else if (种 === "circle" || 种 === "ellipse") {
        var 选 = JSON.parse(a[种 === "circle" ? 3 : 4] || "{}");
        var s2 = 自._样式(ctx, 选, "填充");
        ctx.beginPath();
        if (种 === "circle") ctx.arc(a[0], a[1], Math.abs(a[2]), 0, Math.PI * 2);
        else ctx.ellipse(a[0], a[1], Math.abs(a[2]), Math.abs(a[3]), 0, 0, Math.PI * 2);
        if (s2.填 != null) ctx.fill();
        if (s2.描 != null) ctx.stroke();
      } else {
        var s3 = 自._样式(ctx, JSON.parse(a[4] || "{}"), "线");
        ctx.beginPath();
        ctx.moveTo(a[0], a[1]);
        ctx.lineTo(a[2], a[3]);
        ctx.stroke();
      }
    });
    return null;
  };

  Jishi.prototype._g多边形 = function (a) {
    var 自 = this;
    var 点 = JSON.parse(a[0]);
    this._画(function (ctx) {
      var s = 自._样式(ctx, JSON.parse(a[1] || "{}"), "填充");
      if (!点.length) return;
      ctx.beginPath();
      ctx.moveTo(点[0][0], 点[0][1]);
      for (var i = 1; i < 点.length; i++) ctx.lineTo(点[i][0], 点[i][1]);
      ctx.closePath();
      if (s.填 != null) ctx.fill();
      if (s.描 != null) ctx.stroke();
    });
    return null;
  };

  Jishi.prototype._g文本 = function (a) {
    var 自 = this;
    var 样 = JSON.parse(a[3] || "{}");
    var 配 = this._文字配(样);
    var 文 = String(a[0]);
    this._画(function (ctx) {
      var s = 自._样式(ctx, 样, "文本");
      if (配.字库) {
        自._字库画(ctx, 配.字库, 文, a[1], a[2], 样, 配.字号);
        return;
      }
      ctx.textBaseline = "alphabetic";
      ctx.fillText(文, a[1], a[2]);
      if (s.描 != null) ctx.strokeText(文, a[1], a[2]);
    });
    return null;
  };

  Jishi.prototype._g测文本 = function (a) {
    var 选 = JSON.parse(a[1] || "{}");
    var 配 = this._文字配(选);
    var 文 = String(a[0]);
    if (配.字库) {
      return { 宽: this._字库宽(配.字库, 文, 配.字号), 高: 配.字号 };
    }
    var ctx = this._needCtx();
    ctx.save();
    ctx.font = this._字体串(配);
    var m = ctx.measureText(文);
    var 高 = (m.actualBoundingBoxAscent || 0) + (m.actualBoundingBoxDescent || 0);
    ctx.restore();
    if (!高) 高 = 配.字号 * 1.2;
    return { 宽: m.width || 0, 高: 高 };
  };

  /**
   * `读图`：**异步**。返回句柄立刻可用于绘制；没加载完的那几帧**跳过绘制**
   * （不阻塞帧 —— 阻塞一帧就是卡一帧，宁可不画）。
   */
  Jishi.prototype._g读图 = function (a) {
    var 句 = this._图序++;
    var 项 = { img: null, 就绪: false, 错: false };
    this._图[句] = 项;
    var 后 = this._宿主后端("图形");
    var img = null;
    if (后 && typeof 后.建图片 === "function") {
      img = 后.建图片();
      if (!img) throw new Error("图形后端「建图片」没返回图片对象");
    } else {
      var Img = root.Image;
      if (!Img) return 句;            // 这个环境没有 Image（判据的假 DOM）⇒ 永远不画
      img = new Img();
    }
    img.onload = function () { 项.就绪 = true; };
    img.onerror = function () { 项.错 = true; };
    // M306：`图形.读图` 收字节时 Rust 已包成 `data:image/…;base64,…`（微信认这个；
    // 直接喂 ArrayBuffer 微信不触发 onload —— 兼容报告 B-5 更正）
    img.src = String(a[0]);
    项.img = img;
    return 句;
  };

  Jishi.prototype._g画图 = function (a, 子) {
    var 源项 = this._取图源(a[0], true);
    if (!源项) return null;   // 没加载完 / 没这张图：跳过这次绘制（M308：离屏句柄立即就绪）
    var img = 源项.源;
    var 选 = JSON.parse((子 ? a[9] : a[3]) || "{}");
    var 转 = (Number(选["旋转"]) || 0) * Math.PI / 180;
    var 缩 = 选["缩放"] == null ? 1 : Number(选["缩放"]);
    var 翻 = 选["翻转"];
    var 翻x = 翻 === "横" || 翻 === "水平" ? -1 : 1;
    var 翻y = 翻 === "纵" || 翻 === "垂直" ? -1 : 1;
    var 自 = this;
    this._画(function (ctx) {
      if (选["透明度"] != null) ctx.globalAlpha = Number(选["透明度"]);
      var dx, dy, dw, dh, sx = 0, sy = 0, sw = 0, sh = 0;
      if (子) {
        sx = a[1]; sy = a[2]; sw = a[3]; sh = a[4];
        dx = a[5]; dy = a[6]; dw = a[7]; dh = a[8];
      } else {
        sw = 源项.宽;
        sh = 源项.高;
        dw = sw * 缩; dh = sh * 缩;
        dx = a[1]; dy = a[2];
      }
      // 旋转绕**目标框中心**（不这样转，图会绕着左上角飞出去）
      ctx.translate(dx + dw / 2, dy + dh / 2);
      if (转) ctx.rotate(转);
      if (翻x < 0 || 翻y < 0) ctx.scale(翻x, 翻y);
      ctx.drawImage(img, sx, sy, sw, sh, -dw / 2, -dh / 2, dw, dh);
    });
    return null;
  };

  Jishi.prototype._g取像素 = function (a) {
    var ctx = this._needCtx();
    var px, py;
    if (this._目标) {
      px = Math.round(a[0]); py = Math.round(a[1]);
    } else {
      var v = this._视图, dpr = this._dpr;
      px = Math.round((Number(a[0]) * v.缩放 + v.左) * dpr);
      py = Math.round((Number(a[1]) * v.缩放y + v.上) * dpr);
    }
    var d = ctx.getImageData(px, py, 1, 1).data;
    return [d[0], d[1], d[2], d[3]];
  };

  /** M308：贴图(句柄, 源框, 目标框, 选项) —— 图 / 离屏画布都收；源框 null = 整张。 */
  Jishi.prototype._g贴图 = function (a) {
    var 源项 = this._取图源(a[0], true);
    if (!源项) {
      throw new Error("没有句柄为 " + a[0] + " 的图或离屏画布 —— 先用 图形.读图 / 图形.离屏 拿一个"
        + "（图还没加载完也会报这个）");
    }
    var 源 = 源项.源;
    var 源框 = JSON.parse(a[1] || "null");
    var 目标 = JSON.parse(a[2] || "{}");
    var 选 = JSON.parse(a[3] || "{}");
    var sx = 0, sy = 0, sw = 源项.宽, sh = 源项.高;
    if (源框) { sx = 源框[0]; sy = 源框[1]; sw = 源框[2]; sh = 源框[3]; }
    var dx = 目标[0], dy = 目标[1], dw = 目标[2], dh = 目标[3];
    var 透 = 选["透明度"];
    var 转 = (Number(选["旋转"]) || 0) * Math.PI / 180;
    var 翻 = 选["翻转"];
    var 翻x = 翻 === "横" || 翻 === "水平" ? -1 : 1;
    var 翻y = 翻 === "纵" || 翻 === "垂直" ? -1 : 1;
    this._画(function (ctx) {
      if (透 != null) ctx.globalAlpha = Number(透);
      if (转 || 翻x < 0 || 翻y < 0) {
        ctx.translate(dx + dw / 2, dy + dh / 2);
        if (转) ctx.rotate(转);
        if (翻x < 0 || 翻y < 0) ctx.scale(翻x, 翻y);
        ctx.drawImage(源, sx, sy, sw, sh, -dw / 2, -dh / 2, dw, dh);
      } else {
        ctx.drawImage(源, sx, sy, sw, sh, dx, dy, dw, dh);
      }
    });
    return true;
  };

  // -------------------------------------------------------------------------
  // M187：声音（Web Audio）
  //
  // 🔴 **浏览器自动播放策略**（用的人一定会撞）：页面加载后、用户还没点过/按过
  // 之前 `AudioContext` 是 `suspended` 的 —— 这时 `start()` 不响、也**不报错**。
  // 所以这里的规矩是：
  //
  // - 没解锁 ⇒ `播放` **返回假**（不是报错）—— 调用方据此知道「等用户动一下」；
  // - 第一次 `pointerdown` / `keydown` / `mousedown` 里 `resume()`（那一次手势
  //   就是解锁的钥匙），监听**挂上就不摘**（标签页切回来可能又 suspended）。
  //
  // 句柄是数字（与 `图形.读图` 同形），表格在这里，wasm 那边只存数字。
  // -------------------------------------------------------------------------
  Jishi.prototype._换格式 = function (路径) {
    var m = /^(.*)\.([A-Za-z0-9]+)$/.exec(String(路径));
    if (!m) return null;
    var 小 = m[2].toLowerCase();
    if (小 === "wav") return m[1] + ".mp3";
    if (小 === "mp3") return m[1] + ".wav";
    return null;
  };

  /** 给元素 / 节点挂事件：宿主可能是 `onEnded(函)` 方法（微信 InnerAudioContext），
   *  也可能是 `.onended` 属性 / `addEventListener`（浏览器 Audio）。 */
  Jishi.prototype._挂元素事件 = function (el, 名, 函) {
    if (!el) return;
    var 首大 = 名.charAt(0).toUpperCase() + 名.slice(1);
    if (typeof el["on" + 首大] === "function") {
      try { el["on" + 首大](函); return; } catch (_) {}
    }
    try { el["on" + 名] = 函; } catch (_) {}
    if (typeof el.addEventListener === "function") {
      try { el.addEventListener(名, 函); } catch (_) {}
    }
  };

  Jishi.prototype._建元素 = function () {
    var 后 = this._启用["声音"] && this._hostBackends ? this._hostBackends["声音"] : null;
    if (后 && typeof 后.建元素 === "function") {
      var el = 后.建元素();
      if (!el) throw new Error("声音后端「建元素」没返回音频元素");
      return el;
    }
    if (root.Audio) return new root.Audio();
    throw new Error("这个环境没有可用的音频元素（没有 Audio，宿主也没提供 opts.host.声音.建元素）");
  };

  Jishi.prototype._有元素工厂 = function () {
    var 后 = this._启用["声音"] && this._hostBackends ? this._hostBackends["声音"] : null;
    return !!(后 && typeof 后.建元素 === "function") || !!root.Audio;
  };

  /** 建（或取）音频状态。M309：
   *  - `网页` = WebAudio（`createGain` / `createBufferSource` / `decodeAudioData`）；
   *  - `元素` = innerAudio 式（`src` / `volume` / `loop` / `play()`）—— 没有 WebAudio
   *    或上下文只有 `createGain` 子集时自动回落；三轨通道用「乘法算有效音量」实现；
   *  - `自动`（默认）= 有完整 WebAudio 就用网页，否则能拿元素就用元素，都没有明确报错。 */
  Jishi.prototype._音 = function () {
    if (this._声 === null) throw new Error("这个环境没有声音（没有 AudioContext）");
    var 选 = this._声选择 || "自动";
    if (this._声 !== undefined) {
      var 想要 = (选 === "元素") ? "元素" : (选 === "网页" ? "网页" : null);
      if (想要 === null || 想要 === this._声.模式) return this._声;
      this._声 = undefined;
    }
    var 后 = this._宿主后端("声音");
    var 模式 = null;
    var ctx = null;
    var 网页源 = null;
    if (选 === "元素") {
      模式 = "元素";
    } else {
      // 网页候选：宿主对象 `建上下文()` 或全局 AudioContext
      var 造 = null;
      try {
        if (后 && typeof 后.建上下文 === "function") {
          ctx = 后.建上下文();
          if (!ctx) throw new Error("声音后端「建上下文」没返回音频上下文");
        } else {
          造 = root.AudioContext || root.webkitAudioContext;
          if (造) ctx = new 造();
        }
      } catch (e) {
        if (选 === "网页") throw e;
        ctx = null;
      }
      // 只用这三样：createGain（母线/通道/每声）/ createBufferSource / decodeAudioData
      // （createBuffer 从来没用过 —— 早期判据的假上下文也没有它，别拿它当门槛）
      var 完整 = !!(ctx && typeof ctx.createGain === "function"
        && typeof ctx.createBufferSource === "function"
        && typeof ctx.decodeAudioData === "function");
      if (选 === "网页") {
        if (!ctx) {
          this._声 = null;
          throw new Error("这个环境没有声音（没有 AudioContext）");
        }
        if (!完整) {
          throw new Error("声音的 WebAudio 后端不完整（要有 createGain / createBufferSource / decodeAudioData）");
        }
        模式 = "网页";
      } else {
        if (完整) {
          模式 = "网页";
        } else if (this._有元素工厂()) {
          模式 = "元素";
          ctx = null;
        } else if (ctx) {
          throw new Error("声音的 WebAudio 后端不完整（要有 createGain / createBufferSource / decodeAudioData）");
        } else {
          this._声 = null;
          throw new Error("这个环境没有声音（没有 AudioContext）");
        }
      }
    }
    var s;
    if (模式 === "网页") {
      var 主 = ctx.createGain();
      主.gain.value = 1;
      主.connect(ctx.destination);
      s = { 模式: "网页", 上下文: ctx, 主: 主, 表: {}, 序: 1, 通道: {},
            主音量: 1, 静音: false, 静音前: 1 };
      var 解 = function () {
        // M306：`state` 缺失（微信 / 抖音的 AudioContext 没有这个属性）视为可播 / 可解锁
        if (ctx.state === "suspended" && ctx.resume) ctx.resume();
      };
      if (root.addEventListener) {
        root.addEventListener("pointerdown", 解);
        root.addEventListener("mousedown", 解);
        root.addEventListener("keydown", 解);
      }
    } else {
      s = { 模式: "元素", 上下文: null, 主: null, 表: {}, 序: 1, 通道: {},
            主音量: 1, 静音: false, 静音前: 1 };
    }
    this._声 = s;
    return s;
  };

  /// 取一项（句柄不存在 ⇒ 报错，别静默当没放）。
  Jishi.prototype._音项 = function (号) {
    var s = this._音();
    var 项 = s.表[String(号)];
    if (!项) {
      throw new Error("没有「" + 号 + "」这个声音句柄（先 `声音.载入(路径)` 拿一个）");
    }
    return 项;
  };

  Jishi.prototype._音元素有效量 = function (s, 项) {
    var 基 = 项.本次音量 == null ? (项.音量 == null ? 1 : 项.音量) : 项.本次音量;
    var 道 = (项.通道 && s.通道[项.通道]) ? s.通道[项.通道] : null;
    var 量 = 基 * (道 ? 道.音量 : 1) * (s.静音 ? 0 : s.主音量);
    if (!(量 >= 0)) 量 = 0;
    if (量 > 1) 量 = 1;
    return 量;
  };

  Jishi.prototype._音元素应用 = function (s, 项) {
    if (!项.元素) return;
    try { 项.元素.volume = this._音元素有效量(s, 项); } catch (_) {}
  };

  Jishi.prototype._音元素应用全部 = function (s) {
    var 键 = Object.keys(s.表 || {});
    for (var i = 0; i < 键.length; i++) this._音元素应用(s, s.表[键[i]]);
  };

  Jishi.prototype._音清定时 = function (项) {
    if (项.淡定时) {
      try { clearInterval(项.淡定时); } catch (_) {}
      项.淡定时 = null;
    }
  };

  /** 元素后端装/回退：先试原路径，失败换扩展名（.wav ↔ .mp3）再试一次；都不行留错误文案。 */
  Jishi.prototype._音元素装 = function (项, 位) {
    var 自 = this;
    if (!项.元素) {
      项.元素 = this._建元素();
      this._挂元素事件(项.元素, "error", function (e) {
        var 原 = (e && (e.errMsg || e.message)) || "音频元素报错";
        项.尝试错.push(String(原));
        if (项.候选位 + 1 < 项.候选.length) {
          项.候选位 += 1;
          项.错 = null;
          try { 项.元素.src = 项.候选[项.候选位]; }
          catch (错2) { 项.错 = "音频加载/解码失败：" + 项.尝试错.join("；"); 项.缓冲 = null; 项.在放 = false; }
        } else {
          项.错 = "音频加载/解码失败：" + 项.尝试错.join("；");
          项.缓冲 = null;
          项.在放 = false;
        }
      });
      this._挂元素事件(项.元素, "ended", function () { 项.在放 = false; });
    }
    项.候选位 = 位;
    项.错 = null;
    项.缓冲 = true;
    try { 项.元素.src = 项.候选[位]; }
    catch (e) {
      项.尝试错.push(String((e && e.message) || e));
      if (位 + 1 < 项.候选.length) this._音元素装(项, 位 + 1);
      else { 项.错 = "音频加载/解码失败：" + 项.尝试错.join("；"); 项.缓冲 = null; }
    }
  };

  /** 网页后端装：先把 path 读成 ArrayBuffer，再 decodeAudioData；失败换扩展名再试。 */
  Jishi.prototype._音网页装 = function (项, 位, s) {
    var 自 = this;
    var 路 = 项.候选[位];
    Promise.resolve()
      .then(function () { return 自._取资源(路, false); })
      .then(function (ab) {
        return new Promise(function (行, 不行) {
          try { s.上下文.decodeAudioData(ab, 行, 不行); }
          catch (e) { 不行(e); }
        });
      })
      .then(function (buf) {
        项.缓冲 = buf;
        项.错 = null;
        项.路径 = 路;
      })
      .catch(function (e) {
        var 原 = (e && (e.message || e.errMsg)) || String(e);
        项.尝试错.push("「" + 路 + "」" + String(原));
        if (位 + 1 < 项.候选.length) {
          自._音网页装(项, 位 + 1, s);
        } else {
          项.错 = "音频加载/解码失败：" + 项.尝试错.join("；");
          项.缓冲 = null;
        }
      });
  };

  Jishi.prototype._音载入 = function (a) {
    var s = this._音();
    var 路径 = String(a[0]);
    var 号 = s.序++;
    var 项 = { 缓冲: null, 源: null, 增: null, 在放: false, 音量: 1, 本次音量: null,
               循环: false, 通道: null, 错: null, 路径: 路径, 候选: [路径], 尝试错: [] };
    var 另 = this._换格式(路径);
    if (另) 项.候选.push(另);
    s.表[String(号)] = 项;
    if (s.模式 === "元素") {
      this._音元素装(项, 0);
    } else {
      this._音网页装(项, 0, s);
    }
    return 号;
  };

  Jishi.prototype._音循环 = function (a) {
    var s = this._音();
    var 项 = this._音项(a[0]);
    var 开 = !!a[1];
    项.循环 = 开;
    if (s.模式 === "网页") {
      if (项.源) 项.源.loop = 开;
    } else if (项.元素) {
      try { 项.元素.loop = 开; } catch (_) {}
    }
    return null;
  };

  Jishi.prototype._音淡入 = function (a) {
    var s = this._音();
    var 项 = this._音项(a[0]);
    var 毫 = Math.max(1, Number(a[1]) || 1000);
    if (s.模式 === "网页") {
      if (!项.增) return false;
      var 现 = s.上下文.currentTime;
      项.增.gain.cancelScheduledValues(现);
      项.增.gain.setValueAtTime(0, 现);
      项.增.gain.linearRampToValueAtTime(项.音量 == null ? 1 : 项.音量, 现 + 毫 / 1000);
      return true;
    }
    if (!项.元素) return false;
    this._音清定时(项);
    var 目标 = this._音元素有效量(s, 项);
    var 步数 = Math.max(1, Math.round(毫 / 30));
    var 走 = 0;
    try { 项.元素.volume = 0; } catch (_) {}
    项.淡定时 = setInterval(function () {
      走 += 1;
      var 量 = 目标 * (走 / 步数);
      try { 项.元素.volume = 量 > 1 ? 1 : 量; } catch (_) {}
      if (走 >= 步数) 自清定时();
    }, 30);
    var 自清定时 = function () { try { clearInterval(项.淡定时); } catch (_) {} 项.淡定时 = null; };
    if (项.淡定时 && 项.淡定时.unref) 项.淡定时.unref();
    return true;
  };

  Jishi.prototype._音淡出 = function (a) {
    var s = this._音();
    var 项 = this._音项(a[0]);
    var 毫 = Math.max(1, Number(a[1]) || 1000);
    if (s.模式 === "网页") {
      if (!项.增) return false;
      var 现 = s.上下文.currentTime;
      var 源 = 项.源;
      项.增.gain.cancelScheduledValues(现);
      项.增.gain.setValueAtTime(项.增.gain.value, 现);
      项.增.gain.linearRampToValueAtTime(0, 现 + 毫 / 1000);
      if (源) 源.stop(现 + 毫 / 1000 + 0.01);
      return true;
    }
    if (!项.元素) return false;
    this._音清定时(项);
    var 起 = this._音元素有效量(s, 项);
    var 步数 = Math.max(1, Math.round(毫 / 30));
    var 走 = 0;
    项.淡定时 = setInterval(function () {
      走 += 1;
      var 量 = 起 * (1 - 走 / 步数);
      try { 项.元素.volume = 量 < 0 ? 0 : 量; } catch (_) {}
      if (走 >= 步数) {
        try { clearInterval(项.淡定时); } catch (_) {}
        项.淡定时 = null;
        try { 项.元素.pause(); } catch (_) {}
        项.在放 = false;
      }
    }, 30);
    if (项.淡定时 && 项.淡定时.unref) 项.淡定时.unref();
    return true;
  };

  Jishi.prototype._音静音 = function (a) {
    var s = this._音();
    var 开 = !!a[0];
    if (s.模式 === "网页") {
      if (开) {
        if (s.静音前 == null) s.静音前 = s.主.gain.value;
        s.主.gain.value = 0;
      } else if (s.静音前 != null) {
        s.主.gain.value = s.静音前;
        s.静音前 = null;
      }
    } else {
      if (开) {
        if (!s.静音) s.静音前 = s.主音量;
        s.静音 = true;
      } else {
        s.静音 = false;
        if (s.静音前 != null) s.主音量 = s.静音前;
      }
      this._音元素应用全部(s);
    }
    return null;
  };

  Jishi.prototype._音可播 = function (s) {
    var 态 = s.上下文.state;
    // 缺 state（微信 / 抖音）视为可播
    return 态 === undefined || 态 === null || 态 === "running";
  };

  Jishi.prototype._音播放 = function (a) {
    var s = this._音();
    var 项 = this._音项(a[0]);
    var 选 = {};
    try { 选 = JSON.parse(a[1] || "{}") || {}; } catch (_) { 选 = {}; }
    if (s.模式 === "网页") {
      // ① 还没解锁 ② 还没解码完 ③ 文件读失败了 —— 三种都**返回假**
      if (!this._音可播(s)) return false;
      if (!项.缓冲) return false;
      if (项.源) { try { 项.源.stop(); } catch (_) {} 项.源 = null; }
      var 源 = s.上下文.createBufferSource();
      源.buffer = 项.缓冲;
      源.loop = !!选["循环"];
      if (选["速度"] != null) 源.playbackRate.value = Number(选["速度"]) || 1;
      var 增 = s.上下文.createGain();
      var 量 = 选["音量"] != null ? Number(选["音量"]) : 项.音量;
      增.gain.value = 量 == null || isNaN(量) ? 1 : 量;
      源.connect(增);
      增.connect(s.主);
      项.源 = 源; 项.增 = 增; 项.在放 = true;
      源.onended = function () {
        if (项.源 === 源) { 项.在放 = false; 项.源 = null; }
      };
      源.start(0);
      return true;
    }
    if (!项.元素) return false;
    if (项.错 && !项.缓冲) return false;
    if (项.元素.pause) { try { 项.元素.pause(); } catch (_) {} }
    项.元素.loop = !!选["循环"];
    项.循环 = !!选["循环"];
    if (选["速度"] != null) {
      try { 项.元素.playbackRate = Number(选["速度"]) || 1; } catch (_) {}
    }
    项.本次音量 = 选["音量"] != null ? Number(选["音量"]) : null;
    项.通道 = null;
    this._音元素应用(s, 项);
    try {
      var 回 = 项.元素.play();
      if (回 && typeof 回.catch === "function") {
        var 自 = this;
        回.catch(function (e) {
          项.错 = "播放失败：" + String((e && e.message) || e);
          项.在放 = false;
        });
      }
    } catch (e) {
      项.错 = "播放失败：" + String((e && e.message) || e);
      项.在放 = false;
      return false;
    }
    项.在放 = true;
    return true;
  };

  Jishi.prototype._音停止 = function (a) {
    var s = this._音();
    var 项 = this._音项(a[0]);
    this._音清定时(项);
    if (s.模式 === "网页") {
      if (项.源) { try { 项.源.stop(); } catch (_) {} 项.源 = null; }
    } else if (项.元素) {
      try {
        if (typeof 项.元素.stop === "function") 项.元素.stop();
        else if (项.元素.pause) 项.元素.pause();
      } catch (_) {}
    }
    项.在放 = false;
    return null;
  };

  Jishi.prototype._音在放 = function (a) {
    return !!this._音项(a[0]).在放;
  };

  Jishi.prototype._音音量 = function (a) {
    var s = this._音();
    var 项 = this._音项(a[0]);
    var 量 = Number(a[1]);
    if (isNaN(量)) throw new Error("「声音.设音量」的音量要数字");
    项.音量 = 量;
    if (s.模式 === "网页") {
      if (项.增) 项.增.gain.value = 量;
    } else {
      this._音元素应用(s, 项);
    }
    return 量;
  };

  Jishi.prototype._音主音量 = function (a) {
    var s = this._音();
    var 量 = Number(a[0]);
    if (isNaN(量)) throw new Error("「声音.主音量」的音量要数字");
    if (s.模式 === "网页") {
      s.主.gain.value = 量;
    } else {
      s.主音量 = 量;
      if (s.静音) s.静音前 = 量;
      this._音元素应用全部(s);
    }
    return 量;
  };

  Jishi.prototype._音读主音量 = function () {
    var s = this._音();
    return s.模式 === "网页" ? s.主.gain.value : s.主音量;
  };

  Jishi.prototype._音建通道 = function (a) {
    var s = this._音();
    var 名 = String(a[0]);
    if (!名) throw new Error("「声音.建通道」的名字不能是空的");
    var 量 = a.length > 1 ? Number(a[1]) : 1;
    if (isNaN(量)) throw new Error("「声音.建通道」的音量要数字");
    var 旧 = s.通道[名];
    if (旧) {
      if (s.模式 === "网页") 旧.gain.value = 量;
      else { 旧.音量 = 量; this._音元素应用全部(s); }
      return 名;
    }
    if (s.模式 === "网页") {
      var 增 = s.上下文.createGain();
      增.gain.value = 量;
      增.connect(s.主);
      s.通道[名] = 增;
    } else {
      s.通道[名] = { 音量: 量 };
    }
    return 名;
  };

  Jishi.prototype._音通道音量 = function (a) {
    var s = this._音();
    var 名 = String(a[0]);
    var 增 = s.通道[名];
    if (!增) {
      throw new Error("没有「" + 名 + "」这个声音通道（先 `声音.建通道(\"" + 名 + "\")`）");
    }
    var 量 = Number(a[1]);
    if (isNaN(量)) throw new Error("「声音.通道音量」的音量要数字");
    if (s.模式 === "网页") 增.gain.value = 量;
    else { 增.音量 = 量; this._音元素应用全部(s); }
    return 量;
  };

  Jishi.prototype._音播到 = function (a) {
    var s = this._音();
    var 名 = String(a[0]);
    var 道 = s.通道[名];
    if (!道) {
      throw new Error("没有「" + 名 + "」这个声音通道（先 `声音.建通道(\"" + 名 + "\")`）");
    }
    var 项 = this._音项(a[1]);
    var 选 = {};
    try { 选 = JSON.parse(a[2] || "{}") || {}; } catch (_) { 选 = {}; }
    if (s.模式 === "网页") {
      if (!this._音可播(s)) return false;
      if (!项.缓冲) return false;
      if (项.源) { try { 项.源.stop(); } catch (_) {} 项.源 = null; }
      var 源 = s.上下文.createBufferSource();
      源.buffer = 项.缓冲;
      源.loop = !!选["循环"];
      if (选["速度"] != null) 源.playbackRate.value = Number(选["速度"]) || 1;
      var 自增 = s.上下文.createGain();
      var 量 = 选["音量"] != null ? Number(选["音量"]) : 项.音量;
      自增.gain.value = 量 == null || isNaN(量) ? 1 : 量;
      源.connect(自增);
      自增.connect(道);
      项.源 = 源; 项.增 = 自增; 项.在放 = true;
      源.onended = function () {
        if (项.源 === 源) { 项.在放 = false; 项.源 = null; }
      };
      源.start(0);
      return true;
    }
    if (!项.元素) return false;
    if (项.错 && !项.缓冲) return false;
    项.通道 = 名;
    if (项.元素.pause) { try { 项.元素.pause(); } catch (_) {} }
    项.元素.loop = !!选["循环"];
    项.循环 = !!选["循环"];
    if (选["速度"] != null) {
      try { 项.元素.playbackRate = Number(选["速度"]) || 1; } catch (_) {}
    }
    项.本次音量 = 选["音量"] != null ? Number(选["音量"]) : null;
    this._音元素应用(s, 项);
    try {
      var 回 = 项.元素.play();
      if (回 && typeof 回.catch === "function") {
        回.catch(function (e) {
          项.错 = "播放失败：" + String((e && e.message) || e);
          项.在放 = false;
        });
      }
    } catch (e) {
      项.错 = "播放失败：" + String((e && e.message) || e);
      项.在放 = false;
      return false;
    }
    项.在放 = true;
    return true;
  };

  Jishi.prototype._音错误 = function (a) {
    var 项 = this._音项(a[0]);
    return 项.错 ? String(项.错) : null;
  };

  /**
   * 挂输入监听。
   *
   * ## M338（D20）：键盘**不再默认挂在整页 window 上**
   *
   * 老做法挂 `window` 是因为画布没有 `tabindex` 收不到 `keydown`；代价是整个页面
   * 的方向键 / 空格 / Tab 都被吃掉（输入框里打字都受影响，桌面营造 D20 实测）。
   * 现在：
   * - `键盘` = `"画布"`（**默认**）：给画布 `tabindex = 0` 并聚焦，keydown/keyup
   *   只挂在画布上；焦点移到输入框/别的元素就不再收键，也不 `preventDefault`；
   * - `"页面"`：旧的全页收键（兼容），但**目标是输入框/可编辑元素时一律不理、不拦**；
   * - `"关"`：不挂键盘（只留鼠标/触摸）。
   *
   * 鼠标 / 触摸 / 滚轮 / 右键菜单仍挂在 window（拖出画布也要收得到）；只挂一次。
   * 假画布 / 小游戏 Canvas 没有 `addEventListener` 时，`"画布"` 退回 window 老路
   *（Node 判据的假环境靠这一条继续跑）。
   */
  Jishi.prototype._挂输入 = function (cv, 键盘模式) {
    var w = root;
    if (!this._输入已挂) {
      this._输入已挂 = true;
      if (w && w.addEventListener) this._挂鼠标触摸(w);
    }
    // ---- 键盘：按模式挂 / 换 / 摘 ----
    var 模 = 键盘模式 == null ? "画布" : String(键盘模式);
    if (模 !== "画布" && 模 !== "页面" && 模 !== "关") 模 = "画布";
    var 目标 = 模 === "页面" ? w : (模 === "关" ? null : cv);
    if (模 === "画布" && (!目标 || typeof 目标.addEventListener !== "function")) {
      // 假画布 / 小游戏 Canvas：没有事件接口 ⇒ 退回 window（老行为）
      目标 = w;
    }
    if (目标 && typeof 目标.addEventListener !== "function") 目标 = null;
    var 旧 = this._键盘挂;
    if (模 === "关") 目标 = null;
    if (旧 && 目标 && 旧.目标 === 目标 && 旧.模式 === 模) return; // 幂等：不重挂、不抢焦点
    if (旧) {
      try {
        旧.目标.removeEventListener("keydown", 旧.下);
        旧.目标.removeEventListener("keyup", 旧.上);
      } catch (_) {}
      this._键盘挂 = null;
    }
    if (!目标) { this._键 = {}; return; }
    if (模 === "画布" && 目标 === cv) {
      try { cv.tabIndex = 0; } catch (_) {}
      try {
        if (typeof cv.focus === "function") {
          try { cv.focus({ preventScroll: true }); } catch (_2) { cv.focus(); }
        }
      } catch (_) {}
    }
    var 自 = this;
    var 是编辑 = function (t) {
      if (!t) return false;
      if (t.isContentEditable) return true;
      var 名 = t.tagName ? String(t.tagName).toUpperCase() : "";
      return 名 === "INPUT" || 名 === "TEXTAREA" || 名 === "SELECT";
    };
    var 下 = function (e) {
      // 焦点在输入框 / 可编辑区域：不收键、不 preventDefault（Tab/空格/方向键还给页面）
      if (是编辑(e.target) || (自._doc && 是编辑(自._doc.activeElement))) return;
      var k = 自._键名(e.key);
      自._键[k] = true;
      if (!e.repeat) 自._按过[k] = true;
      // 方向键 / 空格在游戏里会滚页面 —— 吃掉默认行为（Tab 不再截：它得能离开画布）
      if (e.preventDefault && 自._要拦(e.key)) e.preventDefault();
    };
    var 上 = function (e) { 自._键[自._键名(e.key)] = false; };
    目标.addEventListener("keydown", 下);
    目标.addEventListener("keyup", 上);
    this._键盘挂 = { 目标: 目标, 下: 下, 上: 上, 模式: 模 };
  };

  /** 鼠标 / 触摸 / 滚轮 / 右键菜单：仍挂 window，只挂一次（M338 从 `_挂输入` 拆出）。 */
  Jishi.prototype._挂鼠标触摸 = function (w) {
    var 自 = this;
    w.addEventListener("mousemove", function (e) {
      自._鼠标.x = e.clientX; 自._鼠标.y = e.clientY;
      // M307：鼠标按住拖动 = 指针 0 的触摸移动（与手机触摸同一套抽象）
      if (自._鼠标指下) 自.触摸移动(0, e.clientX, e.clientY);
    });
    w.addEventListener("mousedown", function (e) {
      if (e.button === 0) {
        自._鼠标.左键 = true;
        if (!自._鼠标指下) {
          自._鼠标指下 = true;
          自.触摸开始(0, e.clientX, e.clientY);
        }
      }
      else if (e.button === 2) 自._鼠标.右键 = true;
    });
    w.addEventListener("mouseup", function (e) {
      if (e.button === 0) {
        自._鼠标.左键 = false;
        if (自._鼠标指下) {
          自._鼠标指下 = false;
          自.触摸结束(0, e.clientX, e.clientY);
        }
      }
      else if (e.button === 2) 自._鼠标.右键 = false;
    });
    // M307：页面里的触摸（平板 / 手机浏览器）也喂进同一套触摸层
    var 触喂 = function (类) {
      return function (e) {
        var 列 = (e && (e.changedTouches || e.touches)) || [];
        for (var i = 0; i < 列.length; i++) {
          var t = 列[i];
          var x = t.clientX !== undefined ? t.clientX : t.x;
          var y = t.clientY !== undefined ? t.clientY : t.y;
          var id = t.identifier !== undefined ? t.identifier : i;
          自.触摸(类, id, x, y);
        }
      };
    };
    w.addEventListener("touchstart", 触喂("start"));
    w.addEventListener("touchmove", 触喂("move"));
    w.addEventListener("touchend", 触喂("end"));
    w.addEventListener("touchcancel", 触喂("cancel"));
    w.addEventListener("contextmenu", function (e) {
      if (e.preventDefault) e.preventDefault();
    });
    w.addEventListener("wheel", function (e) {
      自._滚.dx += Number(e.deltaX) || 0;
      自._滚.dy += Number(e.deltaY) || 0;
    }, { passive: true });
  };

  /**
   * 读一个手柄（M208）。没连/没有 Gamepad API ⇒ **返回完整字典 + `连接: 假`**。
   *
   * 为什么不是返回 `空`：那样每一处用之前都得判空（`如果 柄 != 空 且 柄["左x"] …`）。
   * 而「手柄没插」是**常态**，游戏该照跑 —— 给一个零值字典，调用方只需要看 `连接`。
   *
   * 死区 0.15：手柄摇杆回中后仍会飘几个百分点，不设死区的话角色会自己慢慢走。
   * 轴向口径与浏览器一致：**上 / 左是负**（`左y` 向上 = -1）。
   */
  Jishi.prototype._手柄 = function (i) {
    var 空 = { 连接: false, 左x: 0, 左y: 0, 右x: 0, 右y: 0, 按钮们: [], 扳机们: [] };
    var nav = root && root.navigator;
    if (!nav || !nav.getGamepads) return 空;
    var 号 = Math.max(0, Math.round(Number(i) || 0));
    var 柄 = null;
    try { 柄 = nav.getGamepads()[号]; } catch (_) { 柄 = null; }
    if (!柄 || !柄.connected) return 空;
    var 死 = 0.15;
    var 轴 = function (v) {
      v = Number(v) || 0;
      return Math.abs(v) < 死 ? 0 : v;
    };
    var 轴s = 柄.axes || [];
    var 按 = [];
    var 柄按 = 柄.buttons || [];
    for (var j = 0; j < 柄按.length; j++) 按.push(!!(柄按[j] && 柄按[j].pressed));
    var 板 = [];
    if (柄按[6]) 板.push(Number(柄按[6].value) || 0);
    if (柄按[7]) 板.push(Number(柄按[7].value) || 0);
    return {
      连接: true,
      左x: 轴(轴s[0]), 左y: 轴(轴s[1]),
      右x: 轴(轴s[2]), 右y: 轴(轴s[3]),
      按钮们: 按, 扳机们: 板
    };
  };

  /** 哪些键要吃掉默认行为（只吃方向键 / 空格 —— 别把 F5 / Tab 也吃了）。
   *  M338（D20）：Tab 从拦截名单里去掉 —— 截了它焦点就出不了画布、键盘用户被关在里面。 */
  Jishi.prototype._要拦 = function (k) {
    return k === "ArrowLeft" || k === "ArrowRight" || k === "ArrowUp"
        || k === "ArrowDown" || k === " ";
  };

  /**
   * M224：这个 wasm 自己的标准库清单（JSON 文本）。
   *
   * 与 `jishi --dump-stdlib` 对拍用（发版闸门，见 `tools/probe_wasm_stdlib.py`）。
   * 不依赖任何页面能力 —— 无头 Node 跑得动。
   */
  Jishi.prototype.标准库清单 = function () {
    if (typeof this._ex.jishi_dump_stdlib !== "function") return "";
    this._ex.jishi_dump_stdlib();
    return this._取输出();
  };

  /** 把结果缓冲读出来（**不释放别的东西**，与 `_take` 分开写）。 */
  Jishi.prototype._取输出 = function () {
    var n = this._ex.jishi_out_len();
    if (!n) return "";
    var p = this._ex.jishi_alloc(n);
    this._ex.jishi_out_copy(p);
    var 文 = this._dec.decode(new Uint8Array(this.memory.buffer, p, n));
    this._ex.jishi_free(p, n);
    return 文;
  };

  /**
   * 开帧（`图形.运行` 之后由 wasm 入口发 `{"op":"开帧"}`）。
   *
   * 泵在这儿而不是在 Rust：wasm 没有线程、没有定时器，而 `requestAnimationFrame`
   * 恰好同时满足「与显示器同步」和「后台自动停」（D110 §四）。
   */
  Jishi.prototype._开帧 = function () {
    if (typeof this._ex.jishi_frame !== "function") {
      throw new Error("这份 wasm 太旧（没有 jishi_frame，ABI 4 才有）——"
        + "重跑 `python tools/build_wasm.py`");
    }
    if (this._帧中) return;
    this._帧中 = true;
    this._帧错 = null;
    if (!this._raf) {
      throw new Error("这个环境没有 requestAnimationFrame —— 帧循环只能在浏览器 / WebView 里跑"
        + "（判据要驱动它请注入 `raf`）");
    }
    var 自 = this;
    var raf = this._raf;
    var 走 = function (ts) {
      if (!自._帧中) return;
      var 码;
      try {
        码 = 自._ex.jishi_frame(Number(ts) || 0);
      } catch (e) {
        自._帧中 = false;
        自._帧错 = String((e && e.message) || e);
        try { console.error("[基石] 帧循环抛了异常：" + 自._帧错); } catch (_) {}
        return;
      }
      if (码 === 3) { 自._帧中 = false; return; }
      if (码 === 2) {
        自._帧中 = false;
        自._帧错 = 自._取输出();
        try { console.error("[基石] 帧循环停了：" + 自._帧错); } catch (_) {}
        return;
      }
      // 0：这一帧的 `打印` 打到控制台（引擎那边已经把它从缓冲里取走了）
      var 文 = 自._取输出();
      if (文) { try { console.log(文); } catch (_) {} }
      raf(走);
    };
    raf(走);
  };

  /** 停帧（`图形.停`）—— 只是不再排下一帧，VM 由引擎那边释放。 */
  Jishi.prototype._停帧 = function () {
    this._帧中 = false;
  };

  /** 帧循环在不在跑（判据 / 页面自检用）。 */
  Jishi.prototype.framesActive = function () {
    return !!this._帧中;
  };

  /**
   * **手动跑一帧**（判据专用）。
   *
   * 为什么要有：真跑时 `dt` 来自 rAF 的时间戳，判据没法控制；而「第 60 帧
   * 状态还在不在」这种断言必须**确定性**。判据自己按固定时间戳喂
   * （0 / 16 / 32 …），于是 `dt` 与帧号都完全可预期。
   */
  Jishi.prototype.frame = function (ts) {
    this._喂时间 && this._喂时间(this);
    var 码 = this._ex.jishi_frame(Number(ts) || 0);
    return { code: 码, out: this._取输出() };
  };

  /**
   * 把「现在」喂给 wasm 里的 `时间` 模块（M188）。
   *
   * 🔴 为什么要有：`wasm32-unknown-unknown` **没有时钟**，`SystemTime::now()`
   * 在那边是**直接 panic**。所以时间只能由宿主告诉它。
   * 加载时喂一次（一次性程序够用），`frame()` 每帧再喂一次（游戏里的时间会走）。
   */
  Jishi.prototype._喂时间 = function (inst) {
    var 目 = inst || this;
    if (!目._ex) return;
    if (typeof 目._ex.jishi_now === "function") 目._ex.jishi_now(Date.now());
    // 时区只要喂一次：`getTimezoneOffset()` 是「本地比 UTC 慢几分钟」，
    // 取反才是「快几分钟」（东八区 = 480）。DST 变了的极端情况这里不管。
    if (!目._喂过时区 && typeof 目._ex.jishi_tz === "function") {
      目._ex.jishi_tz(-new Date().getTimezoneOffset());
      目._喂过时区 = true;
    }
  };

  // ---- M376（新官网 G10）：wasm 运行时清单（ABI 版本 / 语言版本 / 导出接口哈希） ----
  var MANIFEST_FORMAT = "jishi-wasm-manifest";
  var MANIFEST_VERSION = 1;

  /** 校验清单字段并返回对象（缺 / 写错都抛明确中文错误）。 */
  function 解析清单(raw) {
    var m = raw;
    if (typeof raw === "string") {
      try {
        m = JSON.parse(raw);
      } catch (e) {
        throw new Error("wasm 清单不是有效的 JSON：" + ((e && e.message) || e));
      }
    }
    if (!m || typeof m !== "object" || Array.isArray(m)) {
      throw new Error("wasm 清单格式不对：要一个 JSON 对象");
    }
    if (m["格式"] !== MANIFEST_FORMAT) {
      throw new Error("wasm 清单格式不对：格式应为「" + MANIFEST_FORMAT + "」，拿到「" + m["格式"] + "」");
    }
    if (m["格式版本"] !== MANIFEST_VERSION) {
      throw new Error("wasm 清单版本不支持：要 " + MANIFEST_VERSION + "，拿到 " + m["格式版本"]);
    }
    var abi = m["abi版本"];
    if (typeof abi !== "number" || !isFinite(abi) || Math.floor(abi) !== abi || abi <= 0) {
      throw new Error("wasm 清单缺少或写错了「abi版本」");
    }
    if (typeof m["语言版本"] !== "string" || !m["语言版本"].trim()) {
      throw new Error("wasm 清单缺少「语言版本」");
    }
    var 导出 = m["导出接口"];
    if (!Array.isArray(导出) || !导出.length || 导出.some(function (x) { return typeof x !== "string"; })) {
      throw new Error("wasm 清单缺少或写错了「导出接口」（要非空文本列表）");
    }
    var 哈希 = m["导出接口哈希"];
    if (typeof 哈希 !== "string" || !/^sha256:[0-9a-f]{64}$/.test(哈希)) {
      throw new Error("wasm 清单缺少或写错了「导出接口哈希」");
    }
    return m;
  }

  /** 核对 wasm 实例实际导出的 `jishi_*` 与清单一致（多一个少一个都报）。 */
  function 核对导出(实际导出, 清单) {
    var 要们 = 清单["导出接口"].slice().sort();
    var 有们 = [];
    for (var k in 实际导出) {
      if (Object.prototype.hasOwnProperty.call(实际导出, k) && k.indexOf("jishi_") === 0) {
        有们.push(k);
      }
    }
    有们.sort();
    var 缺 = 要们.filter(function (n) { return 有们.indexOf(n) < 0; });
    var 多 = 有们.filter(function (n) { return 要们.indexOf(n) < 0; });
    if (缺.length || 多.length) {
      var 细节 = [];
      if (缺.length) 细节.push("缺少「" + 缺.join("、") + "」");
      if (多.length) 细节.push("多出「" + 多.join("、") + "」");
      throw new Error(
        "wasm 导出接口与清单对不上：" + 细节.join("；") +
        "。请确认 jishi_wasm.wasm 与 jishi-wasm.json 是同一版（重跑 `python tools/build_wasm.py`）。");
    }
  }

  /** `opts.manifestUrl`：按 opts.fetch / 全局 fetch 取清单文本 → 解析校验。 */
  function 读清单(url, opts) {
    var 取 = opts.fetch || (root.fetch ? root.fetch.bind(root) : null);
    if (!取) {
      return Promise.reject(new Error(
        "读不到 wasm 清单「" + url + "」：这个环境没有 fetch（也没给 opts.fetch）"));
    }
    return Promise.resolve(取(url)).then(function (r) {
      if (r && r.ok === false) {
        throw new Error("读不到 wasm 清单「" + url + "」：HTTP " + r.status);
      }
      if (r && typeof r.text === "function") return r.text();
      if (typeof r === "string") return r;
      throw new Error("读不到 wasm 清单「" + url + "」：返回内容没法当文本读");
    }).then(function (文本) {
      return 解析清单(文本);
    });
  }

  var JishiWasm = {
    ABI_VERSION: ABI_VERSION,
    MANIFEST_FORMAT: MANIFEST_FORMAT,
    parseManifest: 解析清单,

    /**
     * 加载一份 `jishi_wasm.wasm`。
     *
     * @param {string|URL|ArrayBuffer|Uint8Array} src 网址，或直接给字节
     * @returns {Promise<Jishi>}
     */
    load: function (src, opts) {
      opts = opts || {};
      // M376：清单可选（opts.manifest 对象/JSON 文本，或 opts.manifestUrl 异步取）。
      // 给了就在加载时核对 ABI + 导出接口；不给维持旧行为（只校验 jishi_version）。
      var 清单待 = null;
      if (opts.manifest !== undefined && opts.manifest !== null) {
        清单待 = Promise.resolve().then(function () { return 解析清单(opts.manifest); });
      } else if (opts.manifestUrl) {
        清单待 = 读清单(String(opts.manifestUrl), opts);
      }
      // M167：给 `浏览器` 模块接上宿主侧。用 holder 是因为 import 必须在
      // instantiate **之前**给出，而它要用到 instantiate **之后**才有的实例 ——
      // 所以它得在**外层**，不能写在某个 `.then` 里（那是另一个作用域）。
      var holder = { inst: null };
      var imports = {
        jishi: {
          jishi_host_call: function (ptr, len) {
            return holder.inst ? holder.inst._hostCall(ptr, len) : 0;
          },
          // M174（ABI 3）：页面里的基石代码 → 宿主（窗口）的单向命令。
          // wasm 那边是 `#[link(wasm_import_module = "jishi")]` 的 extern "C"，
          // **必须挂在这个模块名下**（写成 env.xxx 就找不到）。
          jishi_native: function (opPtr, opLen, argPtr, argLen) {
            return holder.inst ? holder.inst._native(opPtr, opLen, argPtr, argLen) : 0;
          },
        },
      };
      var get;
      if (typeof opts.loader === "function") {
        // M306：小游戏（`WXWebAssembly.instantiate(包路径, 导入对象)` / `TTWebAssembly`）
        // 直接接管实例化 —— loader 收 `(src, imports)`，可以返回实例 / `{instance}` /
        // 它们的 Promise。给了 loader 就不再碰 fetch / WebAssembly.instantiate。
        get = Promise.resolve(opts.loader(src, imports)).then(function (res) {
          var inst = res && res.instance ? res.instance : res;
          if (!inst || !inst.exports) {
            throw new Error("opts.loader 没返回可用的 wasm 实例（要 Instance 或 {instance}）");
          }
          return inst;
        });
      } else {
        // M306：**取 wasm 必须走 `opts.fetch`**（给了就不碰全局 fetch ——
        // 微信小游戏里没有全局 fetch，旧代码写死全局 fetch 让注入形同虚设，B-1）。
        var bytesOrBuf;
        if (src instanceof ArrayBuffer || ArrayBuffer.isView(src)) {
          bytesOrBuf = Promise.resolve(src);
        } else {
          var 取 = opts.fetch || (root.fetch ? root.fetch.bind(root) : null);
          if (!取) throw new Error("拿不到 wasm：这个环境没有 fetch，也没给 opts.fetch / opts.loader");
          bytesOrBuf = Promise.resolve(取(src)).then(function (r) {
            if (r && r.ok === false) throw new Error("拿不到 wasm：" + r.status + " " + src);
            return (r && typeof r.arrayBuffer === "function") ? r.arrayBuffer() : r;
          });
        }
        get = bytesOrBuf.then(function (bytes) {
          // ⚠️ 直接把 `bytes` 交给 `instantiate`：规范接受 ArrayBuffer **或**
          // 任意 TypedArray 视图。**别写 `bytes.buffer`** —— Node 的 `Buffer` 是
          // 一块**共享内存池**上的视图，`.buffer` 会把整个池子（含别人的数据）
          // 交给 wasm，字节偏移全错。
          // 用 `instantiateStreaming` 会快一点，但它要求 `Content-Type: application/wasm`；
          // 静态托管有时给 `text/plain`，那就白等一次 —— 所以直接 instantiate。
          return WebAssembly.instantiate(bytes, imports);
        }).then(function (res) {
          return res.instance;
        });
      }
      return Promise.resolve(清单待).then(function (清单) {
      return get.then(function (instance) {
        var inst = new Jishi(instance, opts);
        holder.inst = inst;
        var v = inst._ex.jishi_version();
        if (v !== ABI_VERSION) {
          throw new Error(
            "wasm 与 shim 对不上：shim 要 ABI " + ABI_VERSION + "，拿到 " + v +
            "。跑 `python tools/build_wasm.py` 重新构建。");
        }
        if (清单) {
          if (v !== 清单["abi版本"]) {
            throw new Error(
              "wasm 实际 ABI 是 " + v + "，与清单「" + 清单["abi版本"] +
              "」对不上：请确认 jishi_wasm.wasm 与 jishi-wasm.json 是同一版。");
          }
          核对导出(inst._ex, 清单);
          inst.manifest = 清单;
          inst.abiVersion = 清单["abi版本"];
          inst.languageVersion = 清单["语言版本"];
        }
        // M188：给「随机」模块一个种子。
        // 🔴 wasm 里**没有时钟** —— `SystemTime::now()` 在 wasm32-unknown-unknown 上
        //    是**直接 panic**（不是返回 0），`随机.随机整数` 一调就把引擎炸了。
        //    `Math.random()` 是这里唯一现成的熵，加载时喂一个进去。
        if (typeof inst._ex.jishi_seed === "function") {
          inst._ex.jishi_seed(
            Math.floor(Math.random() * 4294967296) * 4294967296
            + Math.floor(Math.random() * 4294967296));
        }
        // M188：告诉「时间」模块现在几点。
        // 🔴 wasm 里**没有时钟**（`SystemTime::now()` 会 panic）——
        //    `时间.时间戳()` / `时间.今天()` 曾经一调就把引擎炸掉。
        //    这里塞一次，`frame()` 里每帧再塞一次，时间才会走。
        inst._喂时间(inst);
        return inst;
      });
      });
    },
  };

  if (typeof module !== "undefined" && module.exports) {
    module.exports = JishiWasm;        // Node（判据用它）
  }
  root.JishiWasm = JishiWasm;
})(typeof globalThis !== "undefined" ? globalThis : this);
