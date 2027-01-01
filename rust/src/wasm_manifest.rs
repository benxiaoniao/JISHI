//! wasm 运行时清单（M376 / 新官网 G10）：`jishi --wasm-info` 的原样输出。
//!
//! 单一来源是 `tools/gen_wasm_manifest.py` 从 `wasm/src/lib.rs`（ABI 版本 +
//! `pub extern "C" fn jishi_*` 导出）与 `oracle/jishi/version.py`（语言版本）
//! 生成的 `wasm/jishi-wasm.json`。这里 `include_str!` 把同一份文件编进二进制：
//! 不手抄字段，`--wasm-info` 与发行包 `bin/jishi-wasm.json`、站点
//! `site/jishi-wasm.json` 逐字节同源。

/// 清单原文（带末尾换行）。
pub const MANIFEST_JSON: &str = include_str!("../../wasm/jishi-wasm.json");
