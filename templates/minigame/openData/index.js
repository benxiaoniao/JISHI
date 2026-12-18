/*!
 * 开放数据域模板（好友榜 / 群榜；官方模板，游戏无关）
 * =============================================================================
 * 这一份跑在**独立上下文**里：主域只能给它 `postMessage`，它只能画 `tt.getSharedCanvas()`。
 * M310 起主域只通过语言层 `平台.调用("榜单", …)` 发消息、`平台.贴共享(0, 0, 屏宽, 屏高)`
 * 把这块共享画布贴到引擎画布（协议见基石仓库 docs/开放数据域契约.md）。本文件是**官方模板**，
 * 不依赖主域业务代码；业务全部在项目自己的 `.jsh` 源码里。
 *
 * 数据来自主域上报的 `tt.setUserCloudStorage`（默认 key = 「深牢战绩」，可在项目里用
 * 同名字段/配置覆盖），这里用 `tt.getFriendCloudStorage` 拉好友，按「最深层 → 最高分」排序。
 *
 * 没有好友数据、没有共享画布、API 缺——都只是画一句说明，不报错、不白屏。
 */

'use strict';

// 开放数据域跑在独立上下文里，主域的 `host/adapter.js` 不会作用到这里。
// 微信开放域全局对象是 wx（抖音开放域是 tt），这里做一次最小别名，
// 让下面这份为抖音写的好友榜代码在两个平台都能原样复用。
if (!globalThis.tt && globalThis.wx) globalThis.tt = globalThis.wx;

const 键 = '深牢战绩';
let 画布 = null;
let 上 = null;
let 开着 = false;
let 屏宽 = 852;
let 屏高 = 393;
let 比 = 2;
let 我的 = { 分: 0, 层: 0, 杀: 0, 胜: 0 };
let 行们 = [];
let 状态 = 'loading'; // loading | ok | empty | fail
let 模式 = 'friend'; // friend=好友榜 | group=群排行榜（微信独有）

function 取画布() {
  if (画布) return 画布;
  try {
    if (typeof tt.getSharedCanvas === 'function') 画布 = tt.getSharedCanvas();
  } catch (错) {
    画布 = null;
  }
  if (!画布) {
    try {
      if (typeof tt.getOpenDataContext === 'function') {
        const 域 = tt.getOpenDataContext();
        画布 = 域 && 域.canvas;
      }
    } catch (错) {}
  }
  return 画布;
}

function 解析(数据) {
  const 空 = { 分: 0, 层: 0, 杀: 0, 胜: 0 };
  if (!数据) return 空;
  for (let i = 0; i < 数据.length; i++) {
    if (数据[i] && 数据[i].key === 键) {
      try {
        const 对 = JSON.parse(数据[i].value);
        return {
          分: Number(对.分) || 0,
          层: Number(对.层) || 0,
          杀: Number(对.杀) || 0,
          胜: Number(对.胜) || 0,
        };
      } catch (错) {
        return 空;
      }
    }
  }
  return 空;
}

function 排好(果) {
  const 人 = (果 && 果.data) || [];
  行们 = [];
  for (let i = 0; i < 人.length; i++) {
    // 微信返回 { ... , data: KVDataList }；抖音返回 { ... , KVDataList }
    const 战 = 解析(人[i].KVDataList || (人[i].data && (人[i].data.KVDataList || 人[i].data)));
    // 微信用 nickName（驼峰），抖音用 nickname；两个都兜上
    行们.push({ 名: 人[i].nickName || 人[i].nickname || '无名', 分: 战.分, 层: 战.层 });
  }
  行们.sort(function (甲, 乙) {
    if (乙.层 !== 甲.层) return 乙.层 - 甲.层;
    return 乙.分 - 甲.分;
  });
  状态 = 行们.length ? 'ok' : 'empty';
  画();
}

function 拉榜() {
  状态 = 'loading';
  const 成 = function (果) { 排好(果); };
  const 败 = function () { 状态 = 'fail'; 画(); };
  try {
    // 微信独有的群排行榜：从群聊分享卡片进入时，可拉群内同玩成员
    if (模式 === 'group' && tt.getGroupCloudStorage) {
      tt.getGroupCloudStorage({ keyList: [键], success: 成, fail: 败 });
      return;
    }
    if (!tt.getFriendCloudStorage) {
      状态 = 'fail';
      return;
    }
    tt.getFriendCloudStorage({ keyList: [键], success: 成, fail: 败 });
  } catch (错) {
    状态 = 'fail';
  }
}

// ---- 画 ----

function 圆角(上下文, x, y, 宽, 高, r) {
  上下文.beginPath();
  上下文.moveTo(x + r, y);
  上下文.lineTo(x + 宽 - r, y);
  上下文.quadraticCurveTo(x + 宽, y, x + 宽, y + r);
  上下文.lineTo(x + 宽, y + 高 - r);
  上下文.quadraticCurveTo(x + 宽, y + 高, x + 宽 - r, y + 高);
  上下文.lineTo(x + r, y + 高);
  上下文.quadraticCurveTo(x, y + 高, x, y + 高 - r);
  上下文.lineTo(x, y + r);
  上下文.quadraticCurveTo(x, y, x + r, y);
  上下文.closePath();
}

function 画() {
  if (!开着) return;
  const 布 = 取画布();
  const 上下文 = 布 && 布.getContext('2d');
  if (!上下文) return;
  上 = 上下文;
  const 宽 = 布.width;
  const 高 = 布.height;
  比 = 宽 / 屏宽 || 2;

  上.setTransform(1, 0, 0, 1, 0, 0);
  上.clearRect(0, 0, 宽, 高);

  // 遮罩
  上.fillStyle = 'rgba(3,6,14,0.86)';
  上.fillRect(0, 0, 宽, 高);

  // 面板
  const 板宽 = Math.min(屏宽 * 0.66, 560) * 比;
  const 板高 = Math.min(屏高 * 0.86, 340) * 比;
  const 板x = (宽 - 板宽) / 2;
  const 板y = (高 - 板高) / 2;
  上.fillStyle = 'rgba(10,17,30,0.96)';
  上.strokeStyle = 'rgba(125,211,252,0.35)';
  上.lineWidth = 1 * 比;
  圆角(上, 板x, 板y, 板宽, 板高, 10 * 比);
  上.fill();
  上.stroke();

  // 标题
  上.fillStyle = '#e2e8f0';
  上.textAlign = 'left';
  上.textBaseline = 'middle';
  上.font = Math.round(16 * 比) + 'px sans-serif';
  上.fillText(模式 === 'group' ? '群排行榜 · 谁下得最深' : '好友榜 · 谁下得最深', 板x + 14 * 比, 板y + 22 * 比);
  上.fillStyle = 'rgba(148,163,184,0.9)';
  上.font = Math.round(10 * 比) + 'px sans-serif';
  上.fillText('点屏幕任意处关闭', 板x + 板宽 - 96 * 比, 板y + 22 * 比);

  // 我的
  上.fillStyle = 'rgba(56,189,248,0.18)';
  上.fillRect(板x + 12 * 比, 板y + 40 * 比, 板宽 - 24 * 比, 22 * 比);
  上.fillStyle = '#bae6fd';
  上.font = Math.round(11 * 比) + 'px sans-serif';
  上.fillText('我 · 最深 ' + 我的.层 + ' 层 · 最高分 ' + 我的.分, 板x + 18 * 比, 板y + 51 * 比);

  const 起y = 板y + 74 * 比;
  const 行高 = 20 * 比;
  const 行数 = Math.max(1, Math.floor((板高 - 92 * 比) / 行高));

  if (状态 === 'loading') {
    上.fillStyle = '#94a3b8';
    上.font = Math.round(12 * 比) + 'px sans-serif';
    上.fillText('正在拉好友数据…', 板x + 18 * 比, 起y + 行高 / 2);
    return;
  }
  if (状态 === 'empty' || 状态 === 'fail') {
    上.fillStyle = '#94a3b8';
    上.font = Math.round(11 * 比) + 'px sans-serif';
    const 空话 = 模式 === 'group'
      ? '群里还没有人下过深牢 —— 从群分享卡片进来才有数据'
      : '好友里还没有人下过深牢 —— 拉人来比一比';
    上.fillText(状态 === 'empty' ? 空话 : '这个环境拿不到好友数据（要真机 + 登录）',
      板x + 18 * 比, 起y + 行高 / 2);
    return;
  }

  for (let i = 0; i < Math.min(行们.length, 行数); i++) {
    const 行 = 行们[i];
    const y = 起y + i * 行高;
    上.fillStyle = i % 2 ? 'rgba(148,163,184,0.06)' : 'rgba(148,163,184,0.12)';
    上.fillRect(板x + 12 * 比, y, 板宽 - 24 * 比, 行高 - 2 * 比);
    上.fillStyle = i < 3 ? '#fbbf24' : 'rgba(203,213,225,0.92)';
    上.font = Math.round(11 * 比) + 'px sans-serif';
    上.fillText(String(i + 1), 板x + 20 * 比, y + 行高 / 2 - 1 * 比);
    上.fillStyle = 'rgba(226,232,240,0.94)';
    上.fillText(String(行.名).slice(0, 10), 板x + 40 * 比, y + 行高 / 2 - 1 * 比);
    上.textAlign = 'right';
    上.fillStyle = 'rgba(148,163,184,0.95)';
    上.fillText('第 ' + 行.层 + ' 层 · ' + 行.分 + ' 分', 板x + 板宽 - 20 * 比, y + 行高 / 2 - 1 * 比);
    上.textAlign = 'left';
  }
}

// ---- 消息 ----

if (typeof tt.onMessage === 'function') {
  tt.onMessage(function (消息) {
    if (!消息) return;
    if (消息.屏宽) 屏宽 = Number(消息.屏宽) || 屏宽;
    if (消息.屏高) 屏高 = Number(消息.屏高) || 屏高;
    if (消息.type === 'hide') {
      开着 = false;
      const 布 = 取画布();
      if (布) 布.getContext('2d').clearRect(0, 0, 布.width, 布.height);
      return;
    }
    if (消息.type === 'show') {
      我的 = 消息.战 || 我的;
      模式 = 消息.mode === 'group' ? 'group' : 'friend'; // 微信独有：群排行榜
      开着 = true;
      拉榜();
      画();
    }
  });
}

module.exports = { 画: 画 };
