/*!
 * 基石官方小游戏宿主适配模板（M314/M316）
 * =============================================================================
 * 由 `jishi 打包 --目标 微信小游戏 / 抖音小游戏` 复制到包内 `host/adapter.js`。
 * 只做**官方宿主适配**：wx/tt 平台桥、画布/图片/声音/资源/存档/输入后端、
 * 通用能力桥与帧调度；**不含任何游戏业务**（业务全部在基石源码 `.jsh` 里）。
 *
 * 生成的入口 `game.js` 调用 `启动({胶水, 平台名, 源码, 引擎})`：
 *   · 在运行源码前先声明平台（`环境()` → 小游戏），业务代码只写一份；
 *   · 通过 `opts.host` 给引擎 图形 / 声音 / 资源 / 存档 / 输入 / 平台 后端；
 *   · 不伪造业务 DOM（只给引擎 `浏览器` 模块需要的最小状态元素）；
 *   · 没有 `document/Image/AudioContext/localStorage` 也不影响图形、读图、声音与存档。
 */
'use strict';


// ---------------------------------------------------------------------------
// 平台桥：把 `wx` 垫成 `tt`（抖音接口名；微信小游戏本身已有 tt 则跳过）
// ---------------------------------------------------------------------------
(function () {

  (function () {
    const wx = globalThis.wx;
    if (!wx) {
      console.error('[小游戏桥] 当前环境没有 wx，说明不是微信小游戏 —— 请在微信开发者工具里打开');
      return;
    }
    // 已经在抖音环境（或有人垫过 tt），不要覆盖
    if (globalThis.tt) return;

    // 平台差异 + 现代 API 适配
    const 差异 = {
      // 抖音 getAudioContext → 微信 createWebAudioContext
      getAudioContext: function () {
        if (typeof wx.createWebAudioContext === 'function') return wx.createWebAudioContext();
        console.warn('[小游戏桥] 这个基础库没有 createWebAudioContext，游戏将没有网页音频');
        return null;
      },
      // getSystemInfoSync 自基础库 2.20.1 起停止维护；新版优先用 getWindowInfo +
      // getDeviceInfo 拼出等价字段，老基础库回退原接口。适配层只读这几项。
      getSystemInfoSync: function () {
        if (typeof wx.getWindowInfo === 'function') {
          try {
            const 窗 = wx.getWindowInfo();
            const 机 = typeof wx.getDeviceInfo === 'function' ? wx.getDeviceInfo() : {};
            return {
              screenWidth: 窗.screenWidth,
              screenHeight: 窗.screenHeight,
              windowWidth: 窗.windowWidth,
              windowHeight: 窗.windowHeight,
              pixelRatio: 窗.pixelRatio,
              platform: 机.platform || 'devtools',
              safeArea: 窗.safeArea,
            };
          } catch (错) { /* 落到下面的回退 */ }
        }
        return wx.getSystemInfoSync();
      },
      // 抖音侧边栏复访 → 微信没有对应场景，降级提示，不崩
      navigateToScene: function (参) {
        const 提示 = '当前平台没有侧边栏入口（已跳过）';
        console.warn('[小游戏桥] ' + 提示);
        try { if (参 && typeof 参.fail === 'function') 参.fail({ errMsg: 提示 }); } catch (错) {}
      },
    };

    // 把 tt 垫成 wx 的代理：同名方法直接转发（绑回 wx 保证 this 正确），
    // 差异方法走上面的实现。
    globalThis.tt = new Proxy(wx, {
      get: function (目标, 属性) {
        if (Object.prototype.hasOwnProperty.call(差异, 属性)) return 差异[属性];
        const 值 = 目标[属性];
        return typeof 值 === 'function' ? 值.bind(目标) : 值;
      },
      has: function (目标, 属性) {
        return 属性 in 差异 || 属性 in 目标;
      },
    });

    // wasm 别名：微信 WXWebAssembly → 适配层要找的 TTWebAssembly
    if (!globalThis.TTWebAssembly && globalThis.WXWebAssembly) {
      globalThis.TTWebAssembly = globalThis.WXWebAssembly;
    }

    console.log('[小游戏桥] tt→wx 兼容层已装载（wasm=' +
      (!!globalThis.TTWebAssembly) + '，音频=' + (typeof wx.createWebAudioContext === 'function') + '）');
  })();
})();

function 安全系统信息() {
  try {
    const 台 = globalThis.tt || globalThis.wx || {};
    if (typeof 台.getWindowInfo === "function") {
      try {
        const 窗 = 台.getWindowInfo() || {};
        const 机 = typeof 台.getDeviceInfo === "function" ? (台.getDeviceInfo() || {}) : {};
        const 合 = {
          screenWidth: 窗.screenWidth, screenHeight: 窗.screenHeight,
          windowWidth: 窗.windowWidth, windowHeight: 窗.windowHeight,
          pixelRatio: 窗.pixelRatio, platform: 机.platform || "minigame",
          safeArea: 窗.safeArea,
        };
        if (合.screenWidth && 合.screenHeight) return 合;
      } catch (_) {}
    }
    const 台2 = globalThis.tt || globalThis.wx || {};
    if (typeof 台2.getSystemInfoSync === "function") return 台2.getSystemInfoSync() || {};
  } catch (_) {}
  return {};
}

const 文件管理器 = tt.getFileSystemManager();
const 系统信息 = 安全系统信息();
const 像素比 = Math.max(1, Number(系统信息.pixelRatio) || 2);
const 屏宽点 = Number(系统信息.screenWidth || 系统信息.windowWidth || 375);
const 屏高点 = Number(系统信息.screenHeight || 系统信息.windowHeight || 667);

/** 可被启动选项覆盖的配置（由生成的 `game.js` 传入源码/引擎路径）。 */
const 配置 = {
  源码: "",
  引擎: "engine/jishi_wasm.wasm.br",
  胶水: "",
  分包: "",
  图片用字节: true,
  最大像素比: 2,
  日志触摸: false,
  日志平台: false,
  自适应帧率: true,
  // 平台能力（有就用、没有就不显示）：广告位由项目/宿主填入才启用激励视频
  平台: {
    广告位: "",
    上报战绩: true,
    榜单: true,
  },
};

let 屏 = null; // 上屏画布（tt.createCanvas 第一次调用给的那块）—— M308 起引擎直接画它
let 屏上下文 = null;
let 引擎 = null;
let 运行结果 = null;
let 平台适配 = null;
let 当前像素比 = 像素比;

// ---------------------------------------------------------------------------
// 包内资源
// ---------------------------------------------------------------------------

function 读包内(路径, 编码) {
  try {
    return 编码 ? 文件管理器.readFileSync(String(路径), 编码) : 文件管理器.readFileSync(String(路径));
  } catch (错) {
    console.warn('[适配] 读不到包内文件：' + 路径 + '（' + ((错 && 错.errMsg) || 错) + '）');
    return null;
  }
}

/** M309：静默读包内（给资源后端用 —— 缺文件由调用方抛错，不刷 warn）。 */
function 读包内静(路径, 编码) {
  try {
    return 编码 ? 文件管理器.readFileSync(String(路径), 编码) : 文件管理器.readFileSync(String(路径));
  } catch (错) {
    return null;
  }
}

function 解码文本(数据) {
  try {
    if (typeof TextDecoder !== 'undefined') return new TextDecoder('utf-8').decode(new Uint8Array(数据));
  } catch (错) {
    /* 落到下面 */
  }
  return '';
}

/**
 * 胶水要的 `fetch`：同步读包内文件，包成 Response 的样子。
 * · 音效在分包里 → 自动补上分包前缀；
 * · .wasm.br 不能在这里读（只给包路径，交给 TTWebAssembly）。
 */
function 取资源(路径, 选项) {
  // M309：不再在 fetch 垫片里改分包前缀 —— 路径由基石 `资源.设分包` 统一解析成 `audio/音效/…`
  let 实际 = String(路径);

  if (/\.wasm\.br$/.test(实际)) {
    return Promise.resolve({
      ok: true,
      status: 200,
      __wasm包路径: 实际,
      arrayBuffer: function () { return Promise.resolve({ __wasm包路径: 实际 }); },
      text: function () { return Promise.resolve(''); },
    });
  }

  const 字节 = 读包内(实际);
  if (字节) {
    return Promise.resolve({
      ok: true,
      status: 200,
      arrayBuffer: function () { return Promise.resolve(字节 instanceof ArrayBuffer ? 字节 : new ArrayBuffer(0)); },
      text: function () { return Promise.resolve(解码文本(字节)); },
    });
  }

  return Promise.resolve({
    ok: false,
    status: 404,
    statusText: '包内没有这个文件',
    arrayBuffer: function () { return Promise.resolve(new ArrayBuffer(0)); },
    text: function () { return Promise.resolve(''); },
  });
}

// ---------------------------------------------------------------------------
// 存储（存档模块要的 localStorage）
// ---------------------------------------------------------------------------

const 存储 = {
  getItem: function (名) {
    const 值 = tt.getStorageSync(String(名));
    // tt 没存过给空文本；`存档` 要区分「没存过(空)」和「存了空文本」，这里映射成 null
    if (值 === '' || 值 === null || 值 === undefined) return null;
    return 值;
  },
  setItem: function (名, 值) { tt.setStorageSync(String(名), String(值)); },
  removeItem: function (名) { tt.removeStorageSync(String(名)); },
  clear: function () { try { tt.clearStorageSync && tt.clearStorageSync(); } catch (错) {} },
};

// ---------------------------------------------------------------------------
// 画布与假 document
// ---------------------------------------------------------------------------


// ---------------------------------------------------------------------------
// ---------------------------------------------------------------------------
// 假 DOM 元素：本体用 浏览器 模块读写「#场景 / #鼠标 / #抽屉 / #动作 / #启动用时」
// ---------------------------------------------------------------------------
// 浏览器 模块要的是真 DOM 行为：value / classList / focus()。小游戏没有页面，
// 这里就给几个「像元素的东西」。M307 起屏幕输入不再假造 #名字输入 / #名字确认 /
// #名字层 —— 取名走 `操控.文本输入` + 宿主 `输入.文本输入`（wx.showKeyboard）。

function 造元素(初值) {
  const 类们 = {};
  const 元素 = {
    value: 初值 === undefined ? '' : String(初值),
    textContent: '',
    style: {},
    dataset: {},
    classList: {
      add: function (类) { 类们[String(类)] = true; },
      remove: function (类) { delete 类们[String(类)]; },
      toggle: function (类) { if (类们[String(类)]) delete 类们[String(类)]; else 类们[String(类)] = true; return !!类们[String(类)]; },
      contains: function (类) { return !!类们[String(类)]; },
    },
    focus: function () {},
  };
  return 元素;
}

const 场景签 = 造元素('点击');   // 开局就是封面（可点），第一帧之前也别让宿主按空格乱点
const 启动篇 = 造元素('');       // 启动到第一帧的毫秒数（本体读去显示，没有就当没测到）
const 鼠标签 = 造元素('');       // 本体轻点后写「x,y,序号」（冒烟 / 排查用）
const 抽屉签 = 造元素('关');     // 本体写「开」/「关」：平台钮只在更多抽屉开着时露面
const 动作签 = 造元素('');       // 本体写本帧最后按下的动作名（冒烟 / 排查用）
const 平台签 = 造元素('');       // M310：本体写平台状态「来源:…|榜:…|奖:…|录:…|外写:…|报:…」（冒烟 / 排查用）

function 读抽屉开着() { return String(抽屉签.value) === '开'; }

// ---- M307：屏幕文本输入宿主（`opts.host.输入.文本输入` → wx.showKeyboard）----
let 键盘已装 = false;
let 键盘回 = null;

function 装键盘桥() {
  if (键盘已装) return;
  if (typeof tt.onKeyboardConfirm !== 'function') return;
  键盘已装 = true;
  tt.onKeyboardConfirm(function (事件) {
    const 值 = (事件 && 事件.value) || '';
    收键盘(值);
  });
  tt.onKeyboardComplete(function () {
    // 没按「完成」就收起了 = 取消（把已输入的字丢掉）
    const 待 = 键盘回;
    键盘回 = null;
    if (待 && 待.引擎) 待.引擎.完成文本输入(null);
  });
}

function 收键盘(值) {
  const 待 = 键盘回;
  键盘回 = null;
  if (待 && 待.引擎) 待.引擎.完成文本输入(值);
  try { tt.hideKeyboard && tt.hideKeyboard(); } catch (错) {}
}

function 弹键盘(配置项, 目标引擎) {
  装键盘桥();
  if (typeof tt.showKeyboard !== 'function') return null;
  键盘回 = { 引擎: 目标引擎 };
  const 最多 = Number(配置项 && 配置项.最多);
  try {
    tt.showKeyboard({
      defaultValue: String((配置项 && 配置项.默认) || ''),
      maxLength: 最多 > 0 ? 最多 : 140,
      multiple: false,
      confirmHold: false,
      confirmType: 'done',
      fail: function (错) {
        // 弹不出键盘（老基础库/被系统拦）→ 当取消处理，本体用默认名字继续
        键盘回 = null;
        if (目标引擎) 目标引擎.完成文本输入(null);
        console.warn('[适配] 文本输入键盘没弹出来：' + ((错 && 错.errMsg) || 错));
      },
    });
  } catch (错) {
    键盘回 = null;
    if (目标引擎) 目标引擎.完成文本输入(null);
    console.warn('[适配] showKeyboard 抛错：', 错);
    return null;
  }
  return undefined;   // 挂起：等 确认 / 收起 回调 → 引擎.完成文本输入
}

const 假文档 = {
  querySelector: function (选择器) {
    const 名 = String(选择器);
    if (名 === '#画布' || 名 === '#canvas' || 名 === 'canvas') return 屏;
    if (名 === '#场景') return 场景签;
    if (名 === '#鼠标') return 鼠标签;
    if (名 === '#抽屉') return 抽屉签;
    if (名 === '#动作') return 动作签;
    if (名 === '#启动用时') return 启动篇;
    if (名 === '#平台') return 平台签;
    return null;
  },
  querySelectorAll: function () { return []; },
  createElement: function (标签) {
    if (String(标签) === 'canvas') return tt.createCanvas();
    return null;
  },
  body: { appendChild: function () {}, removeChild: function () {} },
  addEventListener: function () {},
  removeEventListener: function () {},
};

// ---------------------------------------------------------------------------
// 图片（图形.读图 要的 Image）
// ---------------------------------------------------------------------------

function 取源设定(对象) {
  let 层 = 对象;
  while (层) {
    const 描述 = Object.getOwnPropertyDescriptor(层, 'src');
    if (描述 && 描述.set) return 描述.set;
    层 = Object.getPrototypeOf(层);
  }
  return null;
}

function 造图() {
  const 像 = tt.createImage();
  const 原设 = 取源设定(像);
  if (!原设) return 像;

  // 读图这一路真机 / 模拟器口径不一样，别赌一种：
  //   · 微信 Image.src 直接喂 ArrayBuffer 不认（不报错、不 onload → 图永远不解码）；
  //   · 包内相对路径在模拟器里要等 400ms 兜底才拿得到尺寸，真机上有时反而更快；
  //   · base64 data URL 两边都稳，但大图（标题 588KB）多占一份内存。
  // 所以按「先 base64，500ms 还没尺寸就退回原生路径」的顺序各试一次，谁先 ready 算谁。
  const 次序 = 配置.图片用字节 ? ['b64', '路'] : ['路', 'b64'];
  let 步 = 0;
  const 下步 = function () {
    if (步 >= 次序.length) {
      if (!像.__怨) {
        像.__怨 = true;
        console.warn('[适配] 这张图两种读法都没拿到尺寸：' + 像.__路);
      }
      return;
    }
    const 宽 = 像.width;
    // 只有「已经试过一种」才拿尺寸判成败；刚 set 进来的那一刻还没试过，别抢跑
    if (步 > 0 && typeof 宽 === 'number' && 宽 > 0) return;
    const 法 = 次序[步++];
    if (法 === 'b64') {
      const 串 = 读包内(像.__路, 'base64');
      if (!串) { 下步(); return; }
      try { 原设.call(像, 'data:image/png;base64,' + 串); } catch (错) { 下步(); return; }
    } else {
      原设.call(像, 像.__路);
    }
    setTimeout(下步, 500);
  };

  try {
    Object.defineProperty(像, 'src', {
      configurable: true,
      get: function () { return 像.__路 || ''; },
      set: function (路) {
        像.__路 = String(路);
        像.__怨 = false;
        步 = 0;
        下步();
      },
    });
  } catch (错) {
    /* 有些实现不允许重定义，那就退回原生 src（包内路径通常也能读） */
  }
  return 像;
}

// ---------------------------------------------------------------------------
// 声音（声音模块要的 AudioContext；抖音给的是 tt.getAudioContext 的 W3C 实现）
// ---------------------------------------------------------------------------

let 音频 = null;
let 音频失败数 = 0;
let 音频已警告 = false;

function 造音频上下文() {
  if (音频) return 音频;
  const 原 = tt.getAudioContext();
  const 壳 = {
    // 基石按「state 不是 running 就不响」判解锁；小游戏没有这条浏览器策略
    state: 'running',
    get currentTime() { return 原.currentTime || 0; },
    destination: 原.destination,
    createGain: function () { return 原.createGain(); },
    createBufferSource: function () { return 原.createBufferSource(); },
    createBuffer: function (声道, 长度, 采样率) { return 原.createBuffer(声道, 长度, 采样率); },
    decodeAudioData: function (数据, 成, 败) {
      const 收起 = function (错) {
        音频失败数++;
        // 一条解码失败只会让它自己静音，不该刷屏；累计到 3 条才提示一次
        if (!音频已警告 && 音频失败数 >= 3) {
          音频已警告 = true;
          console.warn('[适配] 有音效解不出来（已 ' + 音频失败数 + ' 条）：真机上建议把音效换成 mp3，或确认 AudioContext 已解锁');
        }
        if (败) 败(错);
      };
      try {
        const 果 = 原.decodeAudioData(数据, 成, 收起);
        if (果 && typeof 果.then === 'function') 果.then(成, 收起);
        return 果;
      } catch (错) {
        收起(错);
      }
    },
    resume: function () { try { 原.resume && 原.resume(); } catch (错) {} },
    suspend: function () { try { 原.suspend && 原.suspend(); } catch (错) {} },
  };
  音频 = 壳;
  return 壳;
}

// ---------------------------------------------------------------------------
// 键盘事件桥（真机没有键盘 → 触摸控件调 发键）
// ---------------------------------------------------------------------------

const 监听表 = {};

装全局('addEventListener', function (事件, 函数) {
  const 键 = String(事件);
  if (!监听表[键]) 监听表[键] = [];
  监听表[键].push(函数);
});

装全局('removeEventListener', function (事件, 函数) {
  const 列 = 监听表[String(事件)];
  if (!列) return;
  const 位 = 列.indexOf(函数);
  if (位 >= 0) 列.splice(位, 1);
});

function 派发(事件名, 事件对象) {
  const 列 = 监听表[事件名] || [];
  for (let i = 0; i < 列.length; i++) {
    try { 列[i](事件对象); } catch (错) { console.error('[适配] 监听抛错：', 错); }
  }
}

/**
 * 把当前上屏画面存成 PNG（抽屉里的「截图」按钮）。
 * 提审/发版都要交截图，直接从小游戏里存，省得再想办法把模拟器画面弄出来：
 * 上屏画布 = 屏幕 × 像素比，六张图天然同尺寸。
 */
function 简错(错) {
  if (!错) return '未知';
  return String(错.errMsg || 错.message || 错);
}

function 存截图() {
  const 提示 = function (文) {
    if (tt.showToast) tt.showToast({ title: 文, icon: 'none' });
  };
  let 串 = '';
  try {
    if (!屏) throw new Error('屏未就绪');
    if (typeof 屏.toDataURL !== 'function') throw new Error('无toDataURL');
    串 = String(屏.toDataURL('image/png')).replace(/^data:image\/\w+;base64,/, '');
    if (!串) throw new Error('空数据');
  } catch (错) {
    console.error('[截图] 取图失败：', 错);
    提示('取图失败:' + 简错(错));
    return;
  }
  const 根 = String((tt.env && tt.env.USER_DATA_PATH) || 'wxfile://usr');
  const 尾 = '/shot_' + Date.now() + '.png';
  // 微信小游戏的文件接口只吃位置参数写法（writeFileSync(路径, 串, 'base64')）：
  // 对象参数那两种在 3.18.x 上会直接报 path must be a string，实测只有这一种能落盘。
  try {
    文件管理器.writeFileSync(根 + 尾, 串, 'base64');
    console.log('[截图] 已保存 → ' + 根 + 尾);
    提示('已保存截图');
  } catch (错) {
    console.error('[截图] 落盘失败：', 错);
    if (tt.showModal) tt.showModal({ title: '截图失败', content: 简错(错) + ' | 根=' + 根, showCancel: false });
    else 提示('截图失败');
  }
}

/** 虚拟按键：`键` 用浏览器 KeyboardEvent.key 的口径（空格是 " "，方向键是 ArrowUp…）。 */
function 发键(键, 按下) {
  派发(按下 ? 'keydown' : 'keyup', {
    type: 按下 ? 'keydown' : 'keyup',
    key: 键,
    repeat: false,
    preventDefault: function () {},
    stopPropagation: function () {},
  });
}

function 解锁音频() {
  // 胶水把 resume 挂在 pointerdown / mousedown / keydown 上，这里替真机补一次
  派发('pointerdown', { type: 'pointerdown', preventDefault: function () {} });
}

// ---------------------------------------------------------------------------
// wasm：把 TTWebAssembly 装成标准 WebAssembly.instantiate
// ---------------------------------------------------------------------------

/** 装全局垫片：小游戏里 `globalThis` 上的某些属性可能是只读的，赋值会抛（严格模式）。
 *  先直接赋值，不行就 defineProperty，再不行只打一条 warn，别让启动整个挂掉。 */
function 装全局(名, 值) {
  try {
    globalThis[名] = 值;
    return true;
  } catch (错) {
    try {
      Object.defineProperty(globalThis, 名, { configurable: true, writable: true, value: 值 });
      return true;
    } catch (错2) {
      console.warn('[适配] 没法装全局垫片 ' + 名 + '：' + ((错2 && 错2.message) || 错2));
      return false;
    }
  }
}

function 装wasm垫片() {
  const 原生 = globalThis.WebAssembly;
  const TT = globalThis.TTWebAssembly;
  if (!TT) {
    // 老基础库没有 TTWebAssembly，原生也不认 .wasm.br —— 交给启动流程报明确错误
    return;
  }
  const 壳 = {
    instantiate: function (源, 导入) {
      if (源 && 源.__wasm包路径) return TT.instantiate(源.__wasm包路径, 导入);
      if (原生 && 原生.instantiate) return 原生.instantiate(源, 导入);
      return Promise.reject(new Error('这个环境没有 WebAssembly.instantiate'));
    },
  };
  if (原生) {
    if (原生.Module) 壳.Module = 原生.Module;
    if (原生.Instance) 壳.Instance = 原生.Instance;
    if (原生.Memory) 壳.Memory = 原生.Memory;
    if (原生.Table) 壳.Table = 原生.Table;
    if (原生.Global) 壳.Global = 原生.Global;
    if (原生.compile) 壳.compile = 原生.compile.bind(原生);
  }
  if (!装全局('WebAssembly', 壳) && 原生) {
    // 整个对象换不掉，就只把 instantiate 换掉（原型/方法一般可写）
    try { 原生.instantiate = 壳.instantiate; } catch (错) {
      console.warn('[适配] 连 WebAssembly.instantiate 都改不了：' + ((错 && 错.message) || 错));
    }
  }
}

// ---------------------------------------------------------------------------
// 每帧合成：引擎画在离屏，等比缩放 + 居中贴到上屏
// ---------------------------------------------------------------------------

// 背景底纹只在尺寸变了才重建（每帧 new 一个 gradient 在低端机上很贵）
let 底纹 = null;
let 底纹键 = '';

function 取底纹(上, 宽, 高) {
  const 键 = 宽 + 'x' + 高;
  if (底纹 && 底纹键 === 键) return 底纹;
  底纹键 = 键;
  底纹 = null;
  try {
    // 左右黑边不再是死黑：中间稍亮、两端沉下去，画面像「屏幕」而不是被裁的图
    const 渐 = 上.createLinearGradient(0, 0, 宽, 0);
    渐.addColorStop(0, '#04060b');
    渐.addColorStop(0.16, '#0a1220');
    渐.addColorStop(0.5, '#0c1524');
    渐.addColorStop(0.84, '#0a1220');
    渐.addColorStop(1, '#04060b');
    底纹 = 渐;
  } catch (错) {
    底纹 = '#05070d'; // 万一某机型没有 createLinearGradient，退回纯色
  }
  return 底纹;
}

// 「边缘延展」：把游戏画面最外侧的一小条像素横向拉开，铺进左右留白，再往屏幕边缘渐隐。
// 比「整帧铺底」干净：不会出现同一段文字重影，看上去像画面自己往外发光。
function 边缘延展(上, 屏宽, 屏高, 左, 宽, 高, 上边) {
  const 源条 = Math.max(6, Math.round(画布.width * 0.006)); // 源切片宽（引擎画布像素）
  const 片高 = 画布.height;
  const 透明 = 'rgba(3,6,14,0)';
  const 暗 = 'rgba(3,6,14,' + 配置.延展渐隐 + ')';
  const 渐 = function (起, 止) {
    try {
      const 线 = 上.createLinearGradient(起, 0, 止, 0);
      线.addColorStop(0, 起 < 止 ? 透明 : 暗);
      线.addColorStop(1, 起 < 止 ? 暗 : 透明);
      return 线;
    } catch (错) {
      return 'rgba(3,6,14,0.5)';
    }
  };

  if (左 > 1) {
    // 左：取画面最左一列，横向拉开到整条黑边（右端与游戏边缘对齐，避免接缝）
    上.globalAlpha = 1;
    try { 上.drawImage(画布, 0, 0, 源条, 片高, 0, 上边, 左 + 2, 高); } catch (错) {}
    上.fillStyle = 渐(左, 0);
    上.fillRect(0, 上边, 左 + 2, 高);
  }
  const 右宽 = 屏宽 - 左 - 宽;
  if (右宽 > 1) {
    try { 上.drawImage(画布, 画布.width - 源条, 0, 源条, 片高, 左 + 宽 - 2, 上边, 右宽 + 2, 高); } catch (错) {}
    上.fillStyle = 渐(左 + 宽, 屏宽);
    上.fillRect(左 + 宽 - 2, 上边, 右宽 + 2, 高);
  }

  // 上下留白（平板等更高屏时才出现）同样延展一薄条，保持过渡柔和
  const 下高 = 屏高 - 上边 - 高;
  if (上边 > 1 || 下高 > 1) {
    const 源行 = Math.max(6, Math.round(画布.height * 0.006));
    if (上边 > 1) {
      try { 上.drawImage(画布, 0, 0, 画布.width, 源行, 左, 0, 宽, 上边 + 2); } catch (错) {}
    }
    if (下高 > 1) {
      try { 上.drawImage(画布, 0, 画布.height - 源行, 画布.width, 源行, 左, 上边 + 高 - 2, 宽, 下高 + 2); } catch (错) {}
    }
  }
}

// 两侧轨道：竖向细线 + 极淡的柱状高光，把「留白」变成「操作栏」
function 画轨道(上, 屏宽, 屏高, 左, 宽) {
  const 渐 = function (起x, 止x) {
    try {
      const 线 = 上.createLinearGradient(起x, 0, 止x, 0);
      线.addColorStop(0, 'rgba(125,211,252,0.055)');
      线.addColorStop(1, 'rgba(125,211,252,0)');
      return 线;
    } catch (错) {
      return 'rgba(125,211,252,0.03)';
    }
  };
  上.fillStyle = 渐(0, Math.max(左, 1));
  上.fillRect(0, 0, 左, 屏高);
  上.fillStyle = 渐(屏宽, 屏宽 - Math.max(屏宽 - 左 - 宽, 1));
  上.fillRect(左 + 宽, 0, 屏宽 - 左 - 宽, 屏高);
}

/** M309：引擎直接画上屏画布（适配/平台钮/榜单全在引擎里画）；保留空函数只为旧调用点。 */
function 叠层() {}

// 帧况：连续慢帧就自动把帧率降到 30（比掉帧强，低端机不至于一卡一卡）
const 帧况 = { 上次: 0, 慢计: 0, 已降: false };

function 记帧况(时间戳) {
  if (!配置.自适应帧率 || 帧况.已降 || !时间戳) return;
  if (帧况.上次) {
    const 差 = 时间戳 - 帧况.上次;
    if (差 > 45) 帧况.慢计 += 1;
    else 帧况.慢计 = Math.max(0, 帧况.慢计 - 1);
  }
  帧况.上次 = 时间戳;
  if (帧况.慢计 >= 60) {
    帧况.已降 = true;
    try {
      if (tt.setPreferredFramesPerSecond) tt.setPreferredFramesPerSecond(30);
    } catch (错) {}
    console.warn('[适配] 帧间隔持续偏大，已把帧率降到 30 保手感');
  }
}

function 帧调度(回调) {
  return requestAnimationFrame(function (时间戳) {
    try {
      回调(时间戳);
    } finally {
      // M310：平台钮 / 提示 / 榜单画布由游戏 .jsh 自己画；战绩上报也由 .jsh 驱动
      记帧况(时间戳);
    }
  });
}

// ---------------------------------------------------------------------------
// 屏幕上的报错（小游戏没有 DOM，错误必须画在画上，否则就是白屏/黑屏）
// ---------------------------------------------------------------------------

function 显示错误(标题, 细节) {
  const 上 = 屏上下文;
  if (!上) {
    try { console.error("[小游戏] " + 标题 + "\n" + 细节); } catch (_) {}
    return;
  }
  const 比 = 当前像素比;
  const 宽 = 屏.width;
  const 高 = 屏.height;
  上.save();
  上.setTransform(1, 0, 0, 1, 0, 0);
  上.globalAlpha = 1;
  上.fillStyle = '#1a0f12';
  上.fillRect(0, 0, 宽, 高);
  上.fillStyle = '#fca5a5';
  上.textAlign = 'left';
  上.textBaseline = 'top';
  上.font = 'bold ' + Math.round(15 * 比) + 'px sans-serif';
  上.fillText('小游戏启动失败', 16 * 比, 20 * 比);
  上.font = Math.round(12 * 比) + 'px sans-serif';
  const 行们 = [];
  String(标题 || '').split('\n').forEach(function (行) { 行们.push(行); });
  String(细节 || '').split('\n').forEach(function (行) { 行们.push(行); });
  let y = 52 * 比;
  for (let i = 0; i < 行们.length && y < 高 - 20 * 比; i++) {
    const 行 = 行们[i];
    // 按 30 个字硬折，够用：报错是给人看的，不是排版
    for (let 起 = 0; 起 < 行.length; 起 += 30) {
      上.fillText(行.slice(起, 起 + 30), 16 * 比, y);
      y += 18 * 比;
    }
  }
  上.restore();
  console.error('[小游戏] ' + 标题 + '\n' + 细节);
}

// ---------------------------------------------------------------------------
// 触摸 → 虚拟按键
// ---------------------------------------------------------------------------

function 触点们(事件, 字段) {
  const 列 = 事件[字段 || 'touches'] || [];
  const 果 = [];
  for (let i = 0; i < 列.length; i++) {
    const 触 = 列[i];
    const x = 触.clientX !== undefined ? 触.clientX : (触.x !== undefined ? 触.x : 触.pageX);
    const y = 触.clientY !== undefined ? 触.clientY : (触.y !== undefined ? 触.y : 触.pageY);
    const 号 = 触.identifier !== undefined ? 触.identifier : (触.id !== undefined ? 触.id : i);
    果.push({ 号: 号, x: Number(x), y: Number(y) });
  }
  return 果;
}

let 上次移动日志 = 0;

/** 屏幕点（CSS px）→ 设计坐标：读引擎 `视图()`（`引擎.视图()`），与 `图形.准备({适配})` 同一套口径。 */
function 屏到逻辑(点x, 点y) {
  if (!屏 || !引擎 || typeof 引擎.视图 !== 'function') return null;
  const v = 引擎.视图();
  if (!v || !v.缩放) return null;
  const x = (Number(点x) - v.左) / v.缩放;
  const y = (Number(点y) - v.上) / v.缩放y;
  const 宽 = Number(v.宽) || 0;
  const 高 = Number(v.高) || 0;
  if (宽 > 0 && (x < 0 || y < 0 || x > 宽 || y > 高)) return null;
  return { x: x, y: y };
}

function 绑触摸() {
  if (typeof tt.onTouchStart !== 'function') return;
  tt.onTouchStart(function (事件) {
    解锁音频();
    const 触们 = 触点们(事件, 'touches');
    if (配置.日志触摸) console.log('[触摸]', JSON.stringify(触们), '屏', 屏宽点, 屏高点);
    for (let i = 0; i < 触们.length; i++) {
      if (引擎) 引擎.触摸开始(触们[i].号, 触们[i].x, 触们[i].y);
    }
  });
  tt.onTouchMove(function (事件) {
    const 触们 = 触点们(事件, 'touches');
    if (配置.日志触摸 && 触们.length) {
      const 现在 = Date.now();
      if (现在 - 上次移动日志 > 90) {
        上次移动日志 = 现在;
        console.log('[移动]', JSON.stringify(触们));
      }
    }
    for (let i = 0; i < 触们.length; i++) {
      if (引擎) 引擎.触摸移动(触们[i].号, 触们[i].x, 触们[i].y);
    }
  });
  const 抬起 = function (事件) {
    if (事件 && 事件.type === 'touchcancel') {
      if (引擎) 引擎.触摸取消();
      return;
    }
    const 触们 = 触点们(事件, 'changedTouches');
    for (let i = 0; i < 触们.length; i++) {
      if (引擎) 引擎.触摸结束(触们[i].号, 触们[i].x, 触们[i].y);
    }
  };
  tt.onTouchEnd(抬起);
  if (tt.onTouchCancel) tt.onTouchCancel(抬起);
}

// ---------------------------------------------------------------------------
// 启动
// ---------------------------------------------------------------------------

function 载音频分包(重试) {
  if (!配置.分包 || !tt.loadSubpackage) return Promise.resolve();
  return new Promise(function (成) {
    try {
      tt.loadSubpackage({
        name: 配置.分包,
        success: function () { 成(); },
        fail: function (错) {
          if (!重试) {
            console.warn('[适配] 音频分包没加载成功，重试一次：', (错 && 错.errMsg) || 错);
            // 一次性重试：弱网/首帧抢带宽很常见，重试常常就过了
            setTimeout(function () { 载音频分包(true).then(成); }, 800);
            return;
          }
          console.warn('[适配] 音频分包两次都没加载成功（游戏照跑，只是没声音）：', (错 && 错.errMsg) || 错);
          成();
        },
      });
    } catch (错) {
      console.warn('[适配] 音频分包加载抛错：', 错);
      成();
    }
  });
}

function 铺屏() {
  当前像素比 = Math.min(像素比, 配置.最大像素比 || 像素比);
  if (typeof tt.createCanvas !== "function") {
    屏 = null;
    return;
  }
  屏 = tt.createCanvas(); // 第一次调用 = 上屏画布（M308：引擎直接画这块）
  // 小游戏画布没有 CSS 尺寸：补上屏幕逻辑尺寸（像素），引擎的适配模式靠它算视图
  屏.clientWidth = 屏宽点;
  屏.clientHeight = 屏高点;
  屏.width = Math.round(屏宽点 * 当前像素比);
  屏.height = Math.round(屏高点 * 当前像素比);
  屏上下文 = 屏.getContext('2d');
  if (屏上下文) {
    屏上下文.setTransform(1, 0, 0, 1, 0, 0);
    屏上下文.fillStyle = '#05070d';
    屏上下文.fillRect(0, 0, 屏.width, 屏.height);
  }
}

// 新基础库（3.x）给小游戏塞了一个**不可重定义**的全局 document。
// 不用跟它较劲：引擎是带着 `doc: 假文档` 构造的（见 启动引擎），页面元素桥
// 走的一直是假文档，全局那个 document 只可能被"别处"顺手用到，装不上就跳过。
// 真机（安卓微信 8.0.80 / 基础库 3.18.2）**没有** TextEncoder / TextDecoder：
// 引擎构造函数第一行 `new TextEncoder()` 就抛 → 整包「加载基石引擎失败」。
// 模拟器有，所以只有真机才看得见。这里垫一套只做 UTF-8 的够用实现。
function 造编码器() {
  return {
    encoding: 'utf-8',
    encode: function (串) {
      const 文 = String(串 == null ? '' : 串);
      const 出 = [];
      for (let i = 0; i < 文.length; i++) {
        let 码 = 文.charCodeAt(i);
        if (码 >= 0xD800 && 码 <= 0xDBFF && i + 1 < 文.length) {
          const 低 = 文.charCodeAt(i + 1);
          if (低 >= 0xDC00 && 低 <= 0xDFFF) {
            码 = 0x10000 + ((码 - 0xD800) << 10) + (低 - 0xDC00);
            i++;
          }
        }
        if (码 < 0x80) 出.push(码);
        else if (码 < 0x800) 出.push(0xC0 | (码 >> 6), 0x80 | (码 & 0x3F));
        else if (码 < 0x10000) 出.push(0xE0 | (码 >> 12), 0x80 | ((码 >> 6) & 0x3F), 0x80 | (码 & 0x3F));
        else 出.push(0xF0 | (码 >> 18), 0x80 | ((码 >> 12) & 0x3F), 0x80 | ((码 >> 6) & 0x3F), 0x80 | (码 & 0x3F));
      }
      return new Uint8Array(出);
    },
  };
}

function 造解码器() {
  return {
    encoding: 'utf-8',
    decode: function (源) {
      if (!源) return '';
      const 看 = (源 instanceof Uint8Array) ? 源 : new Uint8Array(源.buffer || 源);
      let 出 = '';
      let i = 0;
      while (i < 看.length) {
        const 首 = 看[i++];
        let 码 = 首;
        if (首 >= 0xF0) 码 = ((首 & 0x07) << 18) | ((看[i++] & 0x3F) << 12) | ((看[i++] & 0x3F) << 6) | (看[i++] & 0x3F);
        else if (首 >= 0xE0) 码 = ((首 & 0x0F) << 12) | ((看[i++] & 0x3F) << 6) | (看[i++] & 0x3F);
        else if (首 >= 0xC0) 码 = ((首 & 0x1F) << 6) | (看[i++] & 0x3F);
        if (码 > 0xFFFF) {
          码 -= 0x10000;
          出 += String.fromCharCode(0xD800 + (码 >> 10), 0xDC00 + (码 & 0x3FF));
        } else {
          出 += String.fromCharCode(码);
        }
      }
      return 出;
    },
  };
}

function 装编码垫片() {
  if (typeof TextEncoder === 'undefined') {
    if (!装全局('TextEncoder', 造编码器)) console.warn('[适配] TextEncoder 装不上（只读），引擎可能起不来');
  }
  if (typeof TextDecoder === 'undefined') {
    if (!装全局('TextDecoder', 造解码器)) console.warn('[适配] TextDecoder 装不上（只读），引擎可能起不来');
  }
  // 引擎截图/分享那一路用 root.btoa（真机不一定有），顺手垫上
  if (typeof btoa === 'undefined') 装全局('btoa', 造btoa());
  if (typeof atob === 'undefined') 装全局('atob', 造atob());
}

const B64字表 = 'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/';

function 造btoa() {
  return function (串) {
    const 文 = String(串 == null ? '' : 串);
    let 出 = '';
    for (let i = 0; i < 文.length; i += 3) {
      const 甲 = 文.charCodeAt(i) & 0xFF;
      const 有乙 = i + 1 < 文.length;
      const 有丙 = i + 2 < 文.length;
      const 乙 = 有乙 ? 文.charCodeAt(i + 1) & 0xFF : 0;
      const 丙 = 有丙 ? 文.charCodeAt(i + 2) & 0xFF : 0;
      出 += B64字表[甲 >> 2];
      出 += B64字表[((甲 & 3) << 4) | (乙 >> 4)];
      出 += 有乙 ? B64字表[((乙 & 15) << 2) | (丙 >> 6)] : '=';
      出 += 有丙 ? B64字表[丙 & 63] : '=';
    }
    return 出;
  };
}

function 造atob() {
  return function (串) {
    let 文 = String(串 == null ? '' : 串).replace(/[^A-Za-z0-9+/]/g, '');
    let 出 = '';
    for (let i = 0; i < 文.length; i += 4) {
      const 甲 = B64字表.indexOf(文[i]);
      const 乙 = B64字表.indexOf(文[i + 1]);
      const 丙 = i + 2 < 文.length ? B64字表.indexOf(文[i + 2]) : -1;
      const 丁 = i + 3 < 文.length ? B64字表.indexOf(文[i + 3]) : -1;
      出 += String.fromCharCode((甲 << 2) | (乙 >> 4));
      if (丙 >= 0) 出 += String.fromCharCode(((乙 & 15) << 4) | (丙 >> 2));
      if (丁 >= 0) 出 += String.fromCharCode(((丙 & 3) << 6) | 丁);
    }
    return 出;
  };
}

function 装垫片() {
  // 只补引擎/胶水所需的标准 JS 工具（老旧真机缺 TextEncoder/Decoder 会起不来）；
  // 图形 / 图片 / 声音 / 存档 / 资源 走 opts.host 后端，不伪造浏览器对象。
  try {
    if (typeof globalThis.devicePixelRatio === "undefined") {
      globalThis.devicePixelRatio = Math.min(像素比, 配置.最大像素比 || 像素比);
    }
  } catch (_) {}
  装编码垫片();
}

async function 启动(选项) {
  选项 = 选项 || {};
  for (const 名 in 选项) {
    if (!Object.prototype.hasOwnProperty.call(选项, 名)) continue;
    if (名 === "胶水" || 名 === "平台名" || 名 === "平台配置") continue;
    配置[名] = 选项[名];
  }
  if (选项.平台配置 && typeof 选项.平台配置 === "object") {
    配置.平台 = Object.assign({}, 配置.平台, 选项.平台配置);
  }
  const 起跑 = Date.now();
  if (!配置.源码) throw new Error("小游戏适配启动缺少「源码」路径（game.js 应传入）");
  铺屏();
  装垫片();
  绑触摸();

  // 平台能力桥（通用能力名 → tt.*，不含游戏业务）
  try {
    平台适配 = 创建平台桥({
      tt: tt,
      名称: 选项.平台名 || "小游戏",
      取配置: function () { return 配置.平台 || {}; },
      取屏: function () { return { 宽: 屏宽点, 高: 屏高点, 像素比: 当前像素比 }; },
      取引擎: function () { return 引擎; },
    });
  } catch (错) {
    平台适配 = null;
    console.warn("[适配] 平台桥没装上（游戏照跑）：", 错);
  }

  await 载音频分包();

  // 胶水可由 game.js 传入模块；未传时从包内固定路径加载
  const JishiWasm = 选项.胶水 || require("../engine/引擎胶水.js");

  if (typeof globalThis.TTWebAssembly === "undefined") {
    显示错误(
      "基础库版本太低（需要 ≥ 2.14.0）",
      "小游戏的 WebAssembly 要走 TTWebAssembly / WXWebAssembly（桥已别名），且只认包内 brotli 压缩的 .wasm.br。\n" +
      "请在开发者工具里把「调试基础库」调到 2.14.0 以上，或换一台更新的真机调试。");
    return null;
  }

  const 源码 = 读包内(配置.源码, 'utf8');
  if (!源码) {
    显示错误("读不到小游戏源码", "包内没有 " + 配置.源码 + " —— 检查工程目录是否被裁剪。");
    return null;
  }

  let 实例 = null;
  try {
    实例 = await JishiWasm.load(配置.引擎, {
      doc: 假文档,
      store: 存储,
      fetch: 取资源,
      raf: 帧调度,
      loader: function (路径, 导入) {
        const TT = globalThis.TTWebAssembly || globalThis.WXWebAssembly || null;
        if (!TT || typeof TT.instantiate !== "function") {
          return Promise.reject(new Error("小游戏环境缺少 TTWebAssembly / WXWebAssembly，无法加载 " + 路径));
        }
        return TT.instantiate(String(路径), 导入);
      },
      platform: "小游戏",
      // 宿主后端：游戏源码 `宿主.接入({"图形":真,"声音":真,"资源":真,"存档":真})` 后启用
      host: {
        平台: 平台适配 || {},
        图形: {
          取画布: function () { return 屏; },
          建画布: function (宽, 高) {
            const 布 = tt.createCanvas();
            布.width = 宽;
            布.height = 高;
            return 布;
          },
          建图片: function () { return 造图(); },
          屏幕尺寸: function () { return { 宽: 屏宽点, 高: 屏高点 }; },
          设帧率: function (帧) {
            try {
              if (typeof tt.setPreferredFramesPerSecond !== "function") return false;
              tt.setPreferredFramesPerSecond(帧);
              return true;
            } catch (错) { return false; }
          },
        },
        资源: {
          取: function (路径) {
            const 字节 = 读包内静(String(路径));
            if (!字节) return Promise.reject(new Error("包内没有这个文件：" + 路径));
            return Promise.resolve(字节);
          },
          读文本: function (路径) {
            const 串 = 读包内静(String(路径), "utf8");
            if (串 === null) throw new Error("包内没有这个文件：" + 路径);
            return 串;
          },
          读字节: function (路径) {
            const 字节 = 读包内静(String(路径));
            if (!字节) throw new Error("包内没有这个文件：" + 路径);
            return new Uint8Array(字节);
          },
        },
        存档: {
          取存储: function () { return 存储; },
          配额: function () {
            try {
              if (typeof tt.getStorageInfoSync === "function") {
                const 信 = tt.getStorageInfoSync();
                return { 上限: (Number(信 && 信.limitSize) || 0) * 1024 };
              }
            } catch (错) {}
            return { 上限: 0 };
          },
        },
        声音: {
          建上下文: function () { return 造音频上下文(); },
          建元素: function () {
            try {
              if (typeof tt.createInnerAudioContext === "function") return tt.createInnerAudioContext();
            } catch (错) {}
            return null;
          },
        },
        输入: {
          换算: function (x, y) { return 屏到逻辑(x, y); },
          震动: function (毫秒) {
            try {
              const 长 = Number(毫秒) >= 400;
              if (长) {
                if (typeof tt.vibrateLong !== "function") return false;
                tt.vibrateLong({});
              } else {
                if (typeof tt.vibrateShort !== "function") return false;
                tt.vibrateShort({ type: "medium" });
              }
              return true;
            } catch (错) { return false; }
          },
          文本输入: 弹键盘,
        },
      },
    });
  } catch (错) {
    显示错误("加载小游戏引擎失败", String((错 && 错.message) || 错));
    return null;
  }

  引擎 = 实例;
  // 先声明平台再跑源码：业务只写一份（`环境()` 在源码里就能区分小游戏 / 页面）
  const 带平台 = '导入 宿主\n宿主.接入({"平台": "小游戏"})\n' + 源码;
  const 结果 = 实例.run(带平台);
  运行结果 = 结果;
  if (结果 && 结果.stdout) {
    const 文 = String(结果.stdout);
    console.log(文.charAt(文.length - 1) === '\n' ? 文.slice(0, -1) : 文);
  }
  启动篇.value = String(Math.max(0, Date.now() - 起跑));   // 本体拿它显示「启动 X 毫秒」
  if (!结果 || !结果.ok) {
    const 错 = (结果 && 结果.error) || {};
    显示错误(
      "基石报错：" + (错.title || "出错"),
      (错.message || "") + (错.line ? "（第 " + 错.line + " 行）" : "") + (错.hint ? "\n" + 错.hint : ""));
  }
  return 实例;
}

// ---------------------------------------------------------------------------
// 通用平台桥（M310）：能力名 → tt.*，不含游戏业务
// ---------------------------------------------------------------------------

function 创建平台桥(选项) {
  const tt = 选项.tt || {};
  const 取配置 = typeof 选项.取配置 === 'function' ? 选项.取配置 : function () { return {}; };
  const 取屏 = typeof 选项.取屏 === 'function'
    ? 选项.取屏 : function () { return { 宽: 844, 高: 390, 像素比: 2 }; };
  const 取引擎 = typeof 选项.取引擎 === 'function' ? 选项.取引擎 : function () { return null; };
  const 名称 = 选项.名称 || '小游戏';

  let 分享配置 = { 标题: '小游戏', 查询: 'from=menu', 图片: '' };
  let 菜单已装 = false;
  let 归因已装 = false;
  let 来源 = 'direct';
  let 录屏 = null;
  let 录中 = false;
  let 录事件已挂 = false;
  let 广告 = null;
  let 当前用途 = '';

  function 发事件(名, 数据) {
    const 引擎 = 取引擎();
    if (引擎 && typeof 引擎.平台事件 === 'function') {
      try { 引擎.平台事件(名, 数据 || {}); } catch (错) {}
    }
  }

  function 装归因() {
    if (归因已装) return;
    归因已装 = true;
    try {
      if (typeof tt.getLaunchOptionsSync === 'function') {
        const 参 = tt.getLaunchOptionsSync() || {};
        来源 = (参.query && 参.query.from) || 'direct';
      }
      if (typeof tt.onShow === 'function') {
        tt.onShow(function (参) {
          if (参 && 参.query && 参.query.from) 来源 = 参.query.from;
        });
      }
    } catch (错) {}
  }

  function 菜单返回(来处) {
    const 参 = {
      title: 分享配置.标题 || '小游戏',
      query: 来处 === 'timeline' ? 'from=timeline' : (分享配置.查询 || 'from=menu'),
    };
    if (分享配置.图片) 参.imageUrl = 分享配置.图片;
    return 参;
  }

  function 装分享() {
    if (菜单已装) return;
    菜单已装 = true;
    try {
      if (typeof tt.showShareMenu === 'function') {
        tt.showShareMenu({ withShareTicket: true, menus: ['shareAppMessage', 'shareTimeline'] });
      }
    } catch (错) {}
    try {
      if (typeof tt.onShareAppMessage === 'function') {
        tt.onShareAppMessage(function () { return 菜单返回('menu'); });
      }
      if (typeof tt.onShareTimeline === 'function') {
        tt.onShareTimeline(function () { return 菜单返回('timeline'); });
      }
    } catch (错) {}
  }

  function 取录屏() {
    if (录屏) return 录屏;
    try {
      if (typeof tt.getGameRecorder === 'function') 录屏 = tt.getGameRecorder();
    } catch (错) {
      录屏 = null;
    }
    return 录屏;
  }

  function 挂录屏事件(录) {
    if (录事件已挂 || !录) return;
    录事件已挂 = true;
    try {
      if (typeof 录.on === 'function') {
        录.on('stop', function () {
          录中 = false;
          发事件('录制结束', { 成功: true });
        });
        录.on('error', function (错) {
          录中 = false;
          const 文 = ((错 && 错.error && 错.error.errMsg) || (错 && 错.errMsg)) || '未知错误';
          发事件('录制结束', { 成功: false, 错误: String(文) });
        });
      }
    } catch (错) {}
  }

  function 能力() {
    const 配置 = 取配置() || {};
    return {
      分享: typeof tt.shareAppMessage === 'function' || typeof tt.showShareMenu === 'function',
      朋友圈: typeof tt.onShareTimeline === 'function',
      榜单: 配置.榜单 !== false && typeof tt.getOpenDataContext === 'function',
      群榜: 配置.榜单 !== false && typeof tt.getOpenDataContext === 'function',
      回放: typeof tt.getGameRecorder === 'function' && typeof tt.operateGameRecorderVideo === 'function',
      广告: !!配置.广告位 && typeof tt.createRewardedVideoAd === 'function',
      上报: 配置.上报战绩 !== false && typeof tt.setUserCloudStorage === 'function',
      来源: true,
    };
  }

  function 取共享画布() {
    try {
      if (typeof tt.getOpenDataContext !== 'function') return null;
      const 域 = tt.getOpenDataContext();
      return (域 && 域.canvas) || null;
    } catch (错) {
      return null;
    }
  }

  function 备广告(配置) {
    if (广告) return 广告;
    try {
      广告 = tt.createRewardedVideoAd({ adUnitId: 配置.广告位 });
      if (typeof 广告.onError === 'function') 广告.onError(function () {});
      if (typeof 广告.onClose === 'function') {
        广告.onClose(function (果) {
          const 看完 = !!(果 && (果.isEnded === undefined || 果.isEnded));
          发事件('广告结束', { 看完: 看完, 用途: 当前用途 });
        });
      }
    } catch (错) {
      广告 = null;
    }
    return 广告;
  }

  function 调用(能力名, 参数) {
    const 参 = 参数 || {};
    const 配置 = 取配置() || {};
    switch (String(能力名)) {
      case '来源':
        装归因();
        return 来源;
      case '分享配置':
        装分享();
        分享配置 = {
          标题: String(参.标题 != null ? 参.标题 : (参.title != null ? 参.title : 分享配置.标题)),
          查询: String(参.查询 != null ? 参.查询 : (参.query != null ? 参.query : 分享配置.查询)),
          图片: String(参.图片 != null ? 参.图片 : (参.imageUrl != null ? 参.imageUrl : 分享配置.图片 || '')),
        };
        return true;
      case '朋友圈':
        装分享();
        if (typeof tt.onShareTimeline !== 'function') return false;
        分享配置 = {
          标题: String(参.标题 != null ? 参.标题 : (参.title != null ? 参.title : 分享配置.标题)),
          查询: 'from=timeline',
          图片: String(参.图片 != null ? 参.图片 : (参.imageUrl != null ? 参.imageUrl : 分享配置.图片 || '')),
        };
        return true;
      case '分享': {
        装分享();
        if (typeof tt.shareAppMessage !== 'function') return false;
        const 传 = {
          title: String(参.标题 != null ? 参.标题 : 分享配置.标题),
          query: String(参.查询 != null ? 参.查询 : 分享配置.查询),
        };
        const 图 = 参.图片 != null ? 参.图片 : 分享配置.图片;
        if (图) 传.imageUrl = String(图);
        try { tt.shareAppMessage(传); return true; } catch (错) { return false; }
      }
      case '榜单': {
        if (typeof tt.getOpenDataContext !== 'function') return false;
        const 域 = tt.getOpenDataContext();
        if (!域 || typeof 域.postMessage !== 'function') return false;
        const 屏 = 取屏() || {};
        const 比 = Number(屏.像素比) || 2;
        const 共享 = 域.canvas;
        if (共享) {
          共享.width = Math.round((Number(屏.宽) || 844) * 比);
          共享.height = Math.round((Number(屏.高) || 390) * 比);
        }
        const 开 = !!参.开;
        try {
          域.postMessage({
            type: 开 ? 'show' : 'hide',
            mode: 开 ? (参.模式 || 'friend') : undefined,
            屏宽: Number(屏.宽) || 844,
            屏高: Number(屏.高) || 390,
            战: 参.战 || null,
          });
          return true;
        } catch (错) {
          return false;
        }
      }
      case '录屏': {
        const 录 = 取录屏();
        if (!录) return false;
        挂录屏事件(录);
        const 动作 = String(参.动作 || '开始');
        if (动作 === '开始') {
          try {
            if (typeof 录.isFrameSupported === 'function' && !录.isFrameSupported()) return false;
            录.start({ duration: Number(参.时长) || 20, fps: 24 });
            录中 = true;
            return true;
          } catch (错) {
            录中 = false;
            return false;
          }
        }
        try {
          const 果 = 录.stop();
          if (果 && typeof 果.catch === 'function') 果.catch(function () { 录中 = false; });
          return true;
        } catch (错) {
          录中 = false;
          return false;
        }
      }
      case '分享回放': {
        if (typeof tt.operateGameRecorderVideo !== 'function') return false;
        try {
          tt.operateGameRecorderVideo({
            title: String(参.标题 || 分享配置.标题 || '小游戏'),
            desc: String(参.说明 || ''),
            query: String(参.查询 || 'from=replay'),
            timeRange: [[0, 20000]],
          });
          return true;
        } catch (错) {
          return false;
        }
      }
      case '看广告': {
        if (!配置.广告位 || typeof tt.createRewardedVideoAd !== 'function') return false;
        const 广 = 备广告(配置);
        if (!广) return false;
        当前用途 = String(参.用途 || '');
        try {
          广.show().catch(function () {
            广.load().then(function () { return 广.show(); }).catch(function () {
              发事件('广告结束', { 看完: false, 用途: 当前用途 });
            });
          });
          return true;
        } catch (错) {
          发事件('广告结束', { 看完: false, 用途: 当前用途 });
          return false;
        }
      }
      case '上报': {
        if (!能力().上报) return false;
        const 键 = String(参.键 || '深牢战绩');
        const 值串 = typeof 参.值 === 'string' ? 参.值 : JSON.stringify(参.值 == null ? {} : 参.值);
        try {
          tt.setUserCloudStorage({
            KVDataList: [{ key: 键, value: 值串 }],
            success: function () {},
            fail: function () {},
          });
          return true;
        } catch (错) {
          return false;
        }
      }
      default:
        return false;
    }
  }

  return {
    名称: function () { return 名称; },
    能力: 能力,
    有: function (能力名) { return !!能力()[String(能力名)]; },
    调用: 调用,
    取共享画布: 取共享画布,
    取来源: function () { return 来源; },
    榜单开着: function () { return false; },
  };
}




module.exports = {
  启动: 启动,
  叠层: 叠层,
  显示错误: 显示错误,
  配置: 配置,
  取引擎: function () { return 引擎; },
  取结果: function () { return 运行结果; },
  取平台: function () { return 平台适配; },
  取平台签: function () { return 平台签.value; },
  取场景签: function () { return 场景签.value; },
  取鼠标串: function () { return 鼠标签.value; },
  取抽屉签: function () { return 抽屉签.value; },
  取末动作: function () { return 动作签.value; },
  取文档: function () { return 假文档; },
  存截图: 存截图,
};



