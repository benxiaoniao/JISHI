//! PNG 编码（M207）：**零依赖**，把 RGBA 像素写成合法的 PNG。
//!
//! ## 为什么需要它
//!
//! `图形.截图()` 要给出「能被解码器读回来」的字节。两条路：
//!
//! 1. 页面里 `canvas.toDataURL("image/png")` —— 但那是**宿主**（浏览器）的编码器，
//!    命令行/判据里没有，而且我们要能在任何宿主上验证；
//! 2. 自己编 —— 于是有了这份。
//!
//! ## M341：IDAT 用**真 zlib deflate**
//!
//! 以前 IDAT 是全 stored 块（合法、任何解码器能读，但文件不变大 —— 中文字形 #3
//! 实测 1752 张 64×64 PNG 共 27.6 MB）。M341 起 `deflate.rs` 有了零依赖的
//! DEFLATE 压缩器，IDAT 改为 `deflate::zlib_压缩`（过滤器仍是每行 0 = None）。
//!
//! ⚠️ Python 侧 `图像.py` 用 `zlib.compress(…, 9)`：两边**字节不再逐字节相同**
//! （同为合法 zlib 流、解码像素完全一致、互相能读）—— 口径从 M298 的「字节同」
//! 改成「像素同 + 互通」。

/// 一张 RGBA8 图 → PNG 字节。
///
/// `像素` 长度必须是 `宽 * 高 * 4`（逐行 R,G,B,A）。长度不对返回 `None` ——
/// 这种错是**调用方**算错了尺寸，不该在编码器里悄悄裁剪。
pub(crate) fn 编码_rgba(宽: u32, 高: u32, 像素: &[u8]) -> Option<Vec<u8>> {
    let 需要 = (宽 as usize).checked_mul(高 as usize)?.checked_mul(4)?;
    if 像素.len() != 需要 || 宽 == 0 || 高 == 0 {
        return None;
    }

    // ---- 每行前面加一个过滤器字节（0 = None，最省事也最快）----
    let 行字节 = 宽 as usize * 4;
    let mut 原始 = Vec::with_capacity((行字节 + 1) * 高 as usize);
    for y in 0..高 as usize {
        原始.push(0);
        原始.extend_from_slice(&像素[y * 行字节..(y + 1) * 行字节]);
    }

    let mut 出 = Vec::with_capacity(原始.len() + 原始.len() / 256 + 128);
    出.extend_from_slice(&[0x89, b'P', b'N', b'G', 0x0D, 0x0A, 0x1A, 0x0A]);

    let mut ihdr = Vec::with_capacity(13);
    ihdr.extend_from_slice(&宽.to_be_bytes());
    ihdr.extend_from_slice(&高.to_be_bytes());
    ihdr.push(8); // 位深
    ihdr.push(6); // 色彩类型 6 = RGBA
    ihdr.push(0); // 压缩方法
    ihdr.push(0); // 过滤方法
    ihdr.push(0); // 不隔行
    块(&mut 出, b"IHDR", &ihdr);
    // M341：真 zlib deflate（以前是全 stored 块）
    块(&mut 出, b"IDAT", &crate::deflate::zlib_压缩(&原始));
    块(&mut 出, b"IEND", &[]);
    Some(出)
}

fn 块(出: &mut Vec<u8>, 类: &[u8; 4], 体: &[u8]) {
    出.extend_from_slice(&(体.len() as u32).to_be_bytes());
    出.extend_from_slice(类);
    出.extend_from_slice(体);
    let mut 校验 = Vec::with_capacity(4 + 体.len());
    校验.extend_from_slice(类);
    校验.extend_from_slice(体);
    出.extend_from_slice(&crate::zip::crc32(&校验).to_be_bytes());
}
