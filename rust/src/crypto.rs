//! 标准库 `加密`（Python 侧 `jishi/stdlib/加密.py`，11 个函数）。
//!
//! **四种摘要算法全部自己写**（md5 / sha1 / sha256 / sha512）。
//! `Cargo.toml` 的 `[dependencies]` 是空的，没有 RustCrypto 可用；
//! 而且这几个算法的规范很死（常数表是标准里的），自己写反而好对拍——
//! 拿 Python 的 `hashlib` 当裁判，`abc` 这类标准向量逐字节比。
//!
//! 用法约束（对齐 Python 侧）：
//!
//! - 文本先过 `as_text`（= `jishi_repr(x, top=True)`），再按 **UTF-8** 编码。
//!   所以 `摘要(123)` 与 `摘要("123")` 一样，而 `摘要(真)` 用的是 `真` 的
//!   三个字节（不是 `True`）——M30 把这条定下来了。
//! - 算法名先归一化：转小写、去掉 `-` 与 `_`（`"SHA-256"` 能用）。

use crate::BuiltinHost;
use std::collections::HashMap;

// 本文件在 crate 根下（不在 stdlib/ 里），所以走完整路径
use crate::stdlib::{as_num, as_text, need, need_range, table, R};
use crate::{err, JishiError, Val};

// ---------------------------------------------------------------------------
// 摘要算法
// ---------------------------------------------------------------------------

fn hex(bytes: &[u8]) -> String {
    const DIGITS: &[u8; 16] = b"0123456789abcdef";
    let mut out = String::with_capacity(bytes.len() * 2);
    for b in bytes {
        out.push(DIGITS[(b >> 4) as usize] as char);
        out.push(DIGITS[(b & 0x0f) as usize] as char);
    }
    out
}

// -- MD5 --------------------------------------------------------------------

const MD5_S: [u32; 64] = [
    7, 12, 17, 22, 7, 12, 17, 22, 7, 12, 17, 22, 7, 12, 17, 22, 5, 9, 14, 20, 5, 9, 14, 20, 5, 9,
    14, 20, 5, 9, 14, 20, 4, 11, 16, 23, 4, 11, 16, 23, 4, 11, 16, 23, 4, 11, 16, 23, 6, 10, 15,
    21, 6, 10, 15, 21, 6, 10, 15, 21, 6, 10, 15, 21,
];

const MD5_K: [u32; 64] = [
    0xd76aa478, 0xe8c7b756, 0x242070db, 0xc1bdceee, 0xf57c0faf, 0x4787c62a, 0xa8304613, 0xfd469501,
    0x698098d8, 0x8b44f7af, 0xffff5bb1, 0x895cd7be, 0x6b901122, 0xfd987193, 0xa679438e, 0x49b40821,
    0xf61e2562, 0xc040b340, 0x265e5a51, 0xe9b6c7aa, 0xd62f105d, 0x02441453, 0xd8a1e681, 0xe7d3fbc8,
    0x21e1cde6, 0xc33707d6, 0xf4d50d87, 0x455a14ed, 0xa9e3e905, 0xfcefa3f8, 0x676f02d9, 0x8d2a4c8a,
    0xfffa3942, 0x8771f681, 0x6d9d6122, 0xfde5380c, 0xa4beea44, 0x4bdecfa9, 0xf6bb4b60, 0xbebfbc70,
    0x289b7ec6, 0xeaa127fa, 0xd4ef3085, 0x04881d05, 0xd9d4d039, 0xe6db99e5, 0x1fa27cf8, 0xc4ac5665,
    0xf4292244, 0x432aff97, 0xab9423a7, 0xfc93a039, 0x655b59c3, 0x8f0ccc92, 0xffeff47d, 0x85845dd1,
    0x6fa87e4f, 0xfe2ce6e0, 0xa3014314, 0x4e0811a1, 0xf7537e82, 0xbd3af235, 0x2ad7d2bb, 0xeb86d391,
];

fn md5_raw(data: &[u8]) -> Vec<u8> {
    let mut h: [u32; 4] = [0x67452301, 0xefcdab89, 0x98badcfe, 0x10325476];

    // 补位：0x80 + 若干 0，末尾 8 字节是**小端**的比特长度
    let mut msg = data.to_vec();
    let bit_len = (data.len() as u64).wrapping_mul(8);
    msg.push(0x80);
    while msg.len() % 64 != 56 {
        msg.push(0);
    }
    msg.extend_from_slice(&bit_len.to_le_bytes());

    for chunk in msg.chunks_exact(64) {
        let mut m = [0u32; 16];
        for (i, w) in m.iter_mut().enumerate() {
            *w = u32::from_le_bytes([chunk[i * 4], chunk[i * 4 + 1], chunk[i * 4 + 2], chunk[i * 4 + 3]]);
        }
        let (mut a, mut b, mut c, mut d) = (h[0], h[1], h[2], h[3]);
        for i in 0..64 {
            let (f, g) = match i / 16 {
                0 => ((b & c) | (!b & d), i),
                1 => ((d & b) | (!d & c), (5 * i + 1) % 16),
                2 => (b ^ c ^ d, (3 * i + 5) % 16),
                _ => (c ^ (b | !d), (7 * i) % 16),
            };
            let tmp = d;
            d = c;
            c = b;
            let sum = a
                .wrapping_add(f)
                .wrapping_add(MD5_K[i])
                .wrapping_add(m[g]);
            b = b.wrapping_add(sum.rotate_left(MD5_S[i]));
            a = tmp;
        }
        h[0] = h[0].wrapping_add(a);
        h[1] = h[1].wrapping_add(b);
        h[2] = h[2].wrapping_add(c);
        h[3] = h[3].wrapping_add(d);
    }

    let mut out = Vec::with_capacity(16);
    for v in h {
        out.extend_from_slice(&v.to_le_bytes());
    }
    out
}

// -- SHA-1 ------------------------------------------------------------------

fn sha1_raw(data: &[u8]) -> Vec<u8> {
    let mut h: [u32; 5] = [0x67452301, 0xefcdab89, 0x98badcfe, 0x10325476, 0xc3d2e1f0];

    // 补位：大端比特长度
    let mut msg = data.to_vec();
    let bit_len = (data.len() as u64).wrapping_mul(8);
    msg.push(0x80);
    while msg.len() % 64 != 56 {
        msg.push(0);
    }
    msg.extend_from_slice(&bit_len.to_be_bytes());

    for chunk in msg.chunks_exact(64) {
        let mut w = [0u32; 80];
        for i in 0..16 {
            w[i] = u32::from_be_bytes([
                chunk[i * 4],
                chunk[i * 4 + 1],
                chunk[i * 4 + 2],
                chunk[i * 4 + 3],
            ]);
        }
        for i in 16..80 {
            w[i] = (w[i - 3] ^ w[i - 8] ^ w[i - 14] ^ w[i - 16]).rotate_left(1);
        }
        let (mut a, mut b, mut c, mut d, mut e) = (h[0], h[1], h[2], h[3], h[4]);
        for (i, wi) in w.iter().enumerate() {
            let (f, k) = match i / 20 {
                0 => ((b & c) | (!b & d), 0x5a827999u32),
                1 => (b ^ c ^ d, 0x6ed9eba1),
                2 => ((b & c) | (b & d) | (c & d), 0x8f1bbcdc),
                _ => (b ^ c ^ d, 0xca62c1d6),
            };
            let tmp = a
                .rotate_left(5)
                .wrapping_add(f)
                .wrapping_add(e)
                .wrapping_add(k)
                .wrapping_add(*wi);
            e = d;
            d = c;
            c = b.rotate_left(30);
            b = a;
            a = tmp;
        }
        h[0] = h[0].wrapping_add(a);
        h[1] = h[1].wrapping_add(b);
        h[2] = h[2].wrapping_add(c);
        h[3] = h[3].wrapping_add(d);
        h[4] = h[4].wrapping_add(e);
    }

    let mut out = Vec::with_capacity(20);
    for v in h {
        out.extend_from_slice(&v.to_be_bytes());
    }
    out
}

// -- SHA-256 ----------------------------------------------------------------

const SHA256_K: [u32; 64] = [
    0x428a2f98, 0x71374491, 0xb5c0fbcf, 0xe9b5dba5, 0x3956c25b, 0x59f111f1, 0x923f82a4, 0xab1c5ed5,
    0xd807aa98, 0x12835b01, 0x243185be, 0x550c7dc3, 0x72be5d74, 0x80deb1fe, 0x9bdc06a7, 0xc19bf174,
    0xe49b69c1, 0xefbe4786, 0x0fc19dc6, 0x240ca1cc, 0x2de92c6f, 0x4a7484aa, 0x5cb0a9dc, 0x76f988da,
    0x983e5152, 0xa831c66d, 0xb00327c8, 0xbf597fc7, 0xc6e00bf3, 0xd5a79147, 0x06ca6351, 0x14292967,
    0x27b70a85, 0x2e1b2138, 0x4d2c6dfc, 0x53380d13, 0x650a7354, 0x766a0abb, 0x81c2c92e, 0x92722c85,
    0xa2bfe8a1, 0xa81a664b, 0xc24b8b70, 0xc76c51a3, 0xd192e819, 0xd6990624, 0xf40e3585, 0x106aa070,
    0x19a4c116, 0x1e376c08, 0x2748774c, 0x34b0bcb5, 0x391c0cb3, 0x4ed8aa4a, 0x5b9cca4f, 0x682e6ff3,
    0x748f82ee, 0x78a5636f, 0x84c87814, 0x8cc70208, 0x90befffa, 0xa4506ceb, 0xbef9a3f7, 0xc67178f2,
];

pub(crate) fn sha256_raw(data: &[u8]) -> Vec<u8> {
    let mut h: [u32; 8] = [
        0x6a09e667, 0xbb67ae85, 0x3c6ef372, 0xa54ff53a, 0x510e527f, 0x9b05688c, 0x1f83d9ab,
        0x5be0cd19,
    ];

    let mut msg = data.to_vec();
    let bit_len = (data.len() as u64).wrapping_mul(8);
    msg.push(0x80);
    while msg.len() % 64 != 56 {
        msg.push(0);
    }
    msg.extend_from_slice(&bit_len.to_be_bytes());

    for chunk in msg.chunks_exact(64) {
        let mut w = [0u32; 64];
        for i in 0..16 {
            w[i] = u32::from_be_bytes([
                chunk[i * 4],
                chunk[i * 4 + 1],
                chunk[i * 4 + 2],
                chunk[i * 4 + 3],
            ]);
        }
        for i in 16..64 {
            let s0 = w[i - 15].rotate_right(7) ^ w[i - 15].rotate_right(18) ^ (w[i - 15] >> 3);
            let s1 = w[i - 2].rotate_right(17) ^ w[i - 2].rotate_right(19) ^ (w[i - 2] >> 10);
            w[i] = w[i - 16]
                .wrapping_add(s0)
                .wrapping_add(w[i - 7])
                .wrapping_add(s1);
        }
        let mut v = h;
        for i in 0..64 {
            let s1 = v[4].rotate_right(6) ^ v[4].rotate_right(11) ^ v[4].rotate_right(25);
            let ch = (v[4] & v[5]) ^ (!v[4] & v[6]);
            let t1 = v[7]
                .wrapping_add(s1)
                .wrapping_add(ch)
                .wrapping_add(SHA256_K[i])
                .wrapping_add(w[i]);
            let s0 = v[0].rotate_right(2) ^ v[0].rotate_right(13) ^ v[0].rotate_right(22);
            let maj = (v[0] & v[1]) ^ (v[0] & v[2]) ^ (v[1] & v[2]);
            let t2 = s0.wrapping_add(maj);
            v[7] = v[6];
            v[6] = v[5];
            v[5] = v[4];
            v[4] = v[3].wrapping_add(t1);
            v[3] = v[2];
            v[2] = v[1];
            v[1] = v[0];
            v[0] = t1.wrapping_add(t2);
        }
        for i in 0..8 {
            h[i] = h[i].wrapping_add(v[i]);
        }
    }

    let mut out = Vec::with_capacity(32);
    for x in h {
        out.extend_from_slice(&x.to_be_bytes());
    }
    out
}

// -- SHA-512 ----------------------------------------------------------------

const SHA512_K: [u64; 80] = [
    0x428a2f98d728ae22, 0x7137449123ef65cd, 0xb5c0fbcfec4d3b2f, 0xe9b5dba58189dbbc,
    0x3956c25bf348b538, 0x59f111f1b605d019, 0x923f82a4af194f9b, 0xab1c5ed5da6d8118,
    0xd807aa98a3030242, 0x12835b0145706fbe, 0x243185be4ee4b28c, 0x550c7dc3d5ffb4e2,
    0x72be5d74f27b896f, 0x80deb1fe3b1696b1, 0x9bdc06a725c71235, 0xc19bf174cf692694,
    0xe49b69c19ef14ad2, 0xefbe4786384f25e3, 0x0fc19dc68b8cd5b5, 0x240ca1cc77ac9c65,
    0x2de92c6f592b0275, 0x4a7484aa6ea6e483, 0x5cb0a9dcbd41fbd4, 0x76f988da831153b5,
    0x983e5152ee66dfab, 0xa831c66d2db43210, 0xb00327c898fb213f, 0xbf597fc7beef0ee4,
    0xc6e00bf33da88fc2, 0xd5a79147930aa725, 0x06ca6351e003826f, 0x142929670a0e6e70,
    0x27b70a8546d22ffc, 0x2e1b21385c26c926, 0x4d2c6dfc5ac42aed, 0x53380d139d95b3df,
    0x650a73548baf63de, 0x766a0abb3c77b2a8, 0x81c2c92e47edaee6, 0x92722c851482353b,
    0xa2bfe8a14cf10364, 0xa81a664bbc423001, 0xc24b8b70d0f89791, 0xc76c51a30654be30,
    0xd192e819d6ef5218, 0xd69906245565a910, 0xf40e35855771202a, 0x106aa07032bbd1b8,
    0x19a4c116b8d2d0c8, 0x1e376c085141ab53, 0x2748774cdf8eeb99, 0x34b0bcb5e19b48a8,
    0x391c0cb3c5c95a63, 0x4ed8aa4ae3418acb, 0x5b9cca4f7763e373, 0x682e6ff3d6b2b8a3,
    0x748f82ee5defb2fc, 0x78a5636f43172f60, 0x84c87814a1f0ab72, 0x8cc702081a6439ec,
    0x90befffa23631e28, 0xa4506cebde82bde9, 0xbef9a3f7b2c67915, 0xc67178f2e372532b,
    0xca273eceea26619c, 0xd186b8c721c0c207, 0xeada7dd6cde0eb1e, 0xf57d4f7fee6ed178,
    0x06f067aa72176fba, 0x0a637dc5a2c898a6, 0x113f9804bef90dae, 0x1b710b35131c471b,
    0x28db77f523047d84, 0x32caab7b40c72493, 0x3c9ebe0a15c9bebc, 0x431d67c49c100d4c,
    0x4cc5d4becb3e42b6, 0x597f299cfc657e2a, 0x5fcb6fab3ad6faec, 0x6c44198c4a475817,
];

fn sha512_raw(data: &[u8]) -> Vec<u8> {
    let mut h: [u64; 8] = [
        0x6a09e667f3bcc908,
        0xbb67ae8584caa73b,
        0x3c6ef372fe94f82b,
        0xa54ff53a5f1d36f1,
        0x510e527fade682d1,
        0x9b05688c2b3e6c1f,
        0x1f83d9abfb41bd6b,
        0x5be0cd19137e2179,
    ];

    // 128 字节一块，末尾 16 字节是 128 位大端比特长度
    let mut msg = data.to_vec();
    let bit_len = (data.len() as u128).wrapping_mul(8);
    msg.push(0x80);
    while msg.len() % 128 != 112 {
        msg.push(0);
    }
    msg.extend_from_slice(&bit_len.to_be_bytes());

    for chunk in msg.chunks_exact(128) {
        let mut w = [0u64; 80];
        for i in 0..16 {
            let mut b = [0u8; 8];
            b.copy_from_slice(&chunk[i * 8..i * 8 + 8]);
            w[i] = u64::from_be_bytes(b);
        }
        for i in 16..80 {
            let s0 = w[i - 15].rotate_right(1) ^ w[i - 15].rotate_right(8) ^ (w[i - 15] >> 7);
            let s1 = w[i - 2].rotate_right(19) ^ w[i - 2].rotate_right(61) ^ (w[i - 2] >> 6);
            w[i] = w[i - 16]
                .wrapping_add(s0)
                .wrapping_add(w[i - 7])
                .wrapping_add(s1);
        }
        let mut v = h;
        for i in 0..80 {
            let s1 = v[4].rotate_right(14) ^ v[4].rotate_right(18) ^ v[4].rotate_right(41);
            let ch = (v[4] & v[5]) ^ (!v[4] & v[6]);
            let t1 = v[7]
                .wrapping_add(s1)
                .wrapping_add(ch)
                .wrapping_add(SHA512_K[i])
                .wrapping_add(w[i]);
            let s0 = v[0].rotate_right(28) ^ v[0].rotate_right(34) ^ v[0].rotate_right(39);
            let maj = (v[0] & v[1]) ^ (v[0] & v[2]) ^ (v[1] & v[2]);
            let t2 = s0.wrapping_add(maj);
            v[7] = v[6];
            v[6] = v[5];
            v[5] = v[4];
            v[4] = v[3].wrapping_add(t1);
            v[3] = v[2];
            v[2] = v[1];
            v[1] = v[0];
            v[0] = t1.wrapping_add(t2);
        }
        for i in 0..8 {
            h[i] = h[i].wrapping_add(v[i]);
        }
    }

    let mut out = Vec::with_capacity(64);
    for x in h {
        out.extend_from_slice(&x.to_be_bytes());
    }
    out
}

// ---------------------------------------------------------------------------
// 系统熵源（`安全随机字节`）
// ---------------------------------------------------------------------------

#[cfg(windows)]
#[link(name = "advapi32")]
extern "system" {
    /// `SystemFunction036`（文档里也叫 `RtlGenRandom`）—— 从系统 CSPRNG 取字节。
    fn SystemFunction036(rand: *mut u8, len: u32) -> u8;
}

/// 往 `buf` 里填**不可预测**的随机字节（取操作系统熵源）。
///
/// ⚠️ **不要用 `随机` 模块那个 xorshift**：它自己都写着「不适合密码学用途」。
/// 盐、令牌、回调随机串必须走这里。
#[cfg(windows)]
fn 系统熵(buf: &mut [u8]) -> Result<(), String> {
    let ok = unsafe { SystemFunction036(buf.as_mut_ptr(), buf.len() as u32) };
    if ok == 0 {
        Err("系统随机源不可用".to_string())
    } else {
        Ok(())
    }
}

#[cfg(not(windows))]
fn 系统熵(buf: &mut [u8]) -> Result<(), String> {
    use std::io::Read;
    let mut f = std::fs::File::open("/dev/urandom")
        .map_err(|e| format!("打开 /dev/urandom 失败：{e}"))?;
    f.read_exact(buf).map_err(|e| format!("读 /dev/urandom 失败：{e}"))
}

// ---------------------------------------------------------------------------
// 模块
// ---------------------------------------------------------------------------

/// 值 → 字节（HMAC / 口令摘要 的键、消息、盐用）。
/// 字节原样；其余按 `as_text`（显示）再 UTF-8 —— 与 Python 侧 `_字节` 同口径。
fn 字节(v: &Val) -> Vec<u8> {
    match v {
        Val::Bytes(b) => b.as_ref().clone(),
        other => as_text(other).into_bytes(),
    }
}

/// 算法名归一化（转小写、去掉 `-` 与 `_`），再查表。
/// 摘要算法名（**文本**）→ 归一化，不认就报错。
///
/// `文件摘要` 与 `并发.批量摘要` 共用这一条，保证两处**报的是同一句话**
/// （M114；与 Python 侧 `加密._归一摘要算法` 同口径）。
pub(crate) fn 归一算法(名: &str) -> Result<String, JishiError> {
    let key = 名.to_lowercase().replace(['-', '_'], "");
    if matches!(key.as_str(), "md5" | "sha1" | "sha256" | "sha512") {
        Ok(key)
    } else {
        Err(err(
            "值错误",
            format!("不支持的摘要算法「{名}」，可选：md5/sha1/sha256/sha512"),
        ))
    }
}

fn normalize(algo: &Val) -> Result<String, JishiError> {
    归一算法(&as_text(algo))
}

/// 原始摘要字节（HMAC / PBKDF2 要用字节，不能拿十六进制串去拼）。
fn raw(algo: &str, data: &[u8]) -> Vec<u8> {
    match algo {
        "md5" => md5_raw(data),
        "sha1" => sha1_raw(data),
        "sha256" => sha256_raw(data),
        _ => sha512_raw(data),
    }
}

/// 算法名 → 分块长度（HMAC 用：摘要块大小）。
fn block_size(algo: &str) -> usize {
    if algo == "sha512" {
        128
    } else {
        64 // md5 / sha1 / sha256 都是 64
    }
}

/// 十六进制摘要（对外的四个函数与 `摘要` 都用它）。
fn hex_digest(algo: &str, data: &[u8]) -> String {
    hex(&raw(algo, data))
}

pub(crate) fn md5(data: &[u8]) -> String {
    hex(&md5_raw(data))
}

pub(crate) fn sha1(data: &[u8]) -> String {
    hex(&sha1_raw(data))
}

pub(crate) fn sha256(data: &[u8]) -> String {
    hex(&sha256_raw(data))
}

pub(crate) fn sha512(data: &[u8]) -> String {
    hex(&sha512_raw(data))
}

/// HMAC（RFC 2104）：`H((K ⊕ opad) ‖ H((K ⊕ ipad) ‖ 消息))`。
///
/// 密钥比块长就先摘要一次；短了就右侧补 0 到块长。**自己写**，与 Python 的
/// `hmac.new(...)` 逐字节对拍 —— 没有依赖，也只有几十行。
fn hmac(algo: &str, key: &[u8], msg: &[u8]) -> Vec<u8> {
    let bs = block_size(algo);
    let mut k = if key.len() > bs { raw(algo, key) } else { key.to_vec() };
    k.resize(bs, 0);
    let mut inner: Vec<u8> = k.iter().map(|b| b ^ 0x36).collect();
    inner.extend_from_slice(msg);
    let ih = raw(algo, &inner);
    let mut outer: Vec<u8> = k.iter().map(|b| b ^ 0x5c).collect();
    outer.extend_from_slice(&ih);
    raw(algo, &outer)
}

/// PBKDF2-HMAC（RFC 2898），只出**一块**（dkLen = 摘要长度）。
///
/// 口令摘要只需要「口令 + 盐 → 一个定长串」，所以一块就够；
/// 这样也不用处理 dkLen 跨块拼接的边界。
fn pbkdf2(algo: &str, pwd: &[u8], salt: &[u8], iters: u32) -> Vec<u8> {
    let mut block = salt.to_vec();
    block.extend_from_slice(&1u32.to_be_bytes()); // INT(1)
    let mut u = hmac(algo, pwd, &block);
    let mut t = u.clone();
    for _ in 1..iters {
        u = hmac(algo, pwd, &u);
        for i in 0..t.len() {
            t[i] ^= u[i];
        }
    }
    t
}

pub(crate) fn digest(algo: &str, data: &[u8]) -> String {
    hex_digest(algo, data)
}

/// `sha256` 的十六进制串 —— 包管理的校验和用它（`packages.py::_sha256_file`）。
pub(crate) fn sha256_hex(data: &[u8]) -> String {
    sha256(data)
}

pub(crate) fn module() -> HashMap<String, Val> {
    table! { "加密";
        "摘要" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need_range("摘要", args, 1, 2)?;
            let algo = if args.len() > 1 { normalize(&args[1])? } else { "sha256".to_string() };
            let data = as_text(&args[0]);
            Ok(Val::Str(digest(&algo, data.as_bytes()).into()))
        },
        "摘要字节" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need_range("摘要字节", args, 1, 2)?;
            let algo = if args.len() > 1 { normalize(&args[1])? } else { "sha256".to_string() };
            let data: Vec<u8> = match &args[0] {
                Val::Bytes(b) => b.as_ref().clone(),
                other => {
                    return Err(err(
                        "类型错误",
                        format!(
                            "「摘要字节」的「数据」要字节，但收到「{}」（{}）",
                            crate::display(other),
                            crate::type_label(other)
                        ),
                    ))
                }
            };
            Ok(Val::Str(digest(&algo, &data).into()))
        },
        "md5" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need("md5", args, 1)?;
            Ok(Val::Str(md5(as_text(&args[0]).as_bytes()).into()))
        },
        "sha1" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need("sha1", args, 1)?;
            Ok(Val::Str(sha1(as_text(&args[0]).as_bytes()).into()))
        },
        "sha256" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need("sha256", args, 1)?;
            Ok(Val::Str(sha256(as_text(&args[0]).as_bytes()).into()))
        },
        "sha512" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need("sha512", args, 1)?;
            Ok(Val::Str(sha512(as_text(&args[0]).as_bytes()).into()))
        },
        "文件摘要" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need_range("文件摘要", args, 1, 2)?;
            let algo = if args.len() > 1 { normalize(&args[1])? } else { "sha256".to_string() };
            let p = as_text(&args[0]);
            let data = std::fs::read(&p)
                .map_err(|e| err("值错误", format!("读文件「{p}」失败：{e}")))?;
            Ok(Val::Str(digest(&algo, &data).into()))
        },
        "支持的算法" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need("支持的算法", args, 0)?;
            let names = ["md5", "sha1", "sha256", "sha512"];
            Ok(crate::list_new(names.iter().map(|s| Val::Str(s.to_string().into())).collect()))
        },
        "HMAC" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need_range("HMAC", args, 2, 3)?;
            let algo = if args.len() > 2 { normalize(&args[2])? } else { "sha256".to_string() };
            let key = 字节(&args[0]);
            let msg = 字节(&args[1]);
            Ok(Val::Str(hex(&hmac(&algo, &key, &msg)).into()))
        },
        "口令摘要" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need_range("口令摘要", args, 2, 4)?;
            // 参数顺序：口令, 盐, 迭代, 算法（后两个可省）
            let iters: u32 = match args.get(2) {
                Some(v) => {
                    let n = as_num(v)? as i64;
                    if n < 1 {
                        return Err(err("值错误", format!("迭代次数要是正整数，现在是 {n}")));
                    }
                    n.min(u32::MAX as i64) as u32
                }
                None => 100_000, // 与 Python 侧 PBKDF2_默认迭代 一致
            };
            let algo = if args.len() > 3 { normalize(&args[3])? } else { "sha256".to_string() };
            let pwd = 字节(&args[0]);
            let salt = 字节(&args[1]);
            Ok(Val::Str(hex(&pbkdf2(&algo, &pwd, &salt, iters)).into()))
        },
        "安全随机字节" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need("安全随机字节", args, 1)?;
            let n = as_num(&args[0])? as i64;
            if n < 1 {
                return Err(err("值错误", format!("长度要是正整数，现在是 {n}")));
            }
            let mut buf = vec![0u8; n as usize];
            系统熵(&mut buf).map_err(|e| err("运行错误", format!("取不到系统随机源：{e}")))?;
            // M113：返回**字节**（以前给十六进制文本）
            Ok(Val::Bytes(std::rc::Rc::new(buf)))
        },
    }
}
