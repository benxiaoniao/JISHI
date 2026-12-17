/*!
 * 基石官方小游戏宿主适配模板（M314）
 * =============================================================================
 * 由 `jishi 打包 --目标 微信小游戏 / 抖音小游戏` 复制到包内 `host/adapter.js`。
 * 只做**薄适配**：把平台文件系统 / wasm 加载器 / 页面垫片接给官方 wasm 胶水；
 * 业务与平台能力全部在基石源码里（M306–M310 的宿主契约），这里不写游戏逻辑。
 *
 * 入口 `game.js` 静态 require 本文件与 `engine/引擎胶水.js`，并传入：
 *   { 胶水, 源码, 引擎, 平台名, 宿主? }
 */
'use strict';

function 解码文本(数据) {
  if (typeof 数据 === 'string') return 数据;
  try {
    return new TextDecoder('utf-8').decode(new Uint8Array(数据));
  } catch (错) {
    return String(数据);
  }
}

function 取字节(数据) {
  if (数据 instanceof ArrayBuffer) return 数据;
  if (数据 && 数据.buffer) return 数据.buffer.slice(数据.byteOffset || 0, (数据.byteOffset || 0) + 数据.byteLength);
  return new ArrayBuffer(0);
}

function 启动(选项) {
  const 平台 = (typeof globalThis.tt !== 'undefined') ? globalThis.tt
    : (typeof globalThis.wx !== 'undefined') ? globalThis.wx : null;
  if (!平台) {
    return Promise.reject(new Error('不是小游戏环境：没有 tt / wx 平台对象'));
  }
  const 文件 = 平台.getFileSystemManager();
  const 读字节 = function (路径) { return 文件.readFileSync(String(路径)); };
  const 读文本 = function (路径) { return 解码文本(文件.readFileSync(String(路径), 'utf8')); };

  // 最小页面垫片：引擎在无 DOM 小游戏里兜底用（图形走宿主模式时不碰它）
  if (typeof globalThis.document === 'undefined') {
    globalThis.document = {
      querySelector: function () { return null; },
      createElement: function () { return { getContext: function () { return null; }, style: {} }; },
      body: { appendChild: function () {} },
      head: { appendChild: function () {} },
      addEventListener: function () {},
      removeEventListener: function () {},
    };
  }
  // 胶水 / 资源默认走全局 fetch：同步读包内文件（wasm 由 loader 接管，不走这里）
  if (typeof globalThis.fetch === 'undefined') {
    globalThis.fetch = function (路径) {
      const 名 = String(路径).replace(/^\.\//, '');
      try {
        const 数据 = 读字节(名);
        return Promise.resolve({
          ok: true, status: 200,
          arrayBuffer: function () { return Promise.resolve(取字节(数据)); },
          text: function () { return Promise.resolve(读文本(名)); },
        });
      } catch (错) {
        return Promise.resolve({
          ok: false, status: 404,
          arrayBuffer: function () { return Promise.resolve(new ArrayBuffer(0)); },
          text: function () { return Promise.resolve(''); },
        });
      }
    };
  }

  const TT = globalThis.TTWebAssembly || globalThis.WXWebAssembly || null;
  const loader = function (路径, 导入对象) {
    if (!TT || typeof TT.instantiate !== 'function') {
      return Promise.reject(new Error(
        '小游戏环境缺少 TTWebAssembly / WXWebAssembly，无法加载 ' + 路径 +
        '（微信基础库需 ≥ 2.14.0，且只认包内 brotli 压缩的 .wasm.br）'));
    }
    return TT.instantiate(String(路径), 导入对象);
  };

  return Promise.resolve().then(function () {
    return 选项.胶水.load(选项.引擎, {
      fetch: globalThis.fetch,
      loader: loader,
      doc: globalThis.document,
      host: 选项.宿主 || {},
      platform: 选项.平台名 || '小游戏',
      raf: (typeof globalThis.requestAnimationFrame === 'function')
        ? globalThis.requestAnimationFrame.bind(globalThis) : undefined,
    });
  }).then(function (实例) {
    const 源码 = 读文本(选项.源码);
    const 结果 = 实例.run(源码);
    if (结果 && 结果.stdout) {
      const 文 = String(结果.stdout);
      console.log(文.charAt(文.length - 1) === '\n' ? 文.slice(0, -1) : 文);
    }
    return 结果;
  });
}

module.exports = { 启动: 启动 };
