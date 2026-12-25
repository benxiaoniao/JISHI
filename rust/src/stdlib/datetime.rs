//! 标准库 `日期` 与 `时间`（Python 侧 `日期.py` 13 个 + `时间.py` 9 个）。
//!
//! 三块要自己写的东西：
//!
//! 1. **本地时区**。`std::time` 只给 UTC，没有「本地时间」的概念。
//!    这里直接绑系统 API：Windows 用 `GetLocalTime` /
//!    `FileTimeToLocalFileTime`，Unix 用 `localtime_r`。**是 FFI，
//!    不是第三方 crate**——`Cargo.toml` 的 `[dependencies]` 仍然是空的。
//! 2. **`strftime` 子集**。`%U`/`%W` 的周号照 CPython 的公式
//!    （新年第一个周日/周一之前的日期算第 0 周），`%c`/`%x` 的空白填充
//!    也与 CPython 一致（`%c` 的日期是**空格填充**：`Sep  5`）。
//! 3. **公历换算**。日期加减走 Howard Hinnant 的
//!    `days_from_civil` / `civil_from_days`（纯整数，不碰浮点与时区）。
//!
//! `日期.解析` 的返回值是个 **datetime**（Python 侧就是 `datetime`），
//! 所以 `Val` 里加了 `Date` 这一支——显示成 `2026-09-01 00:00:00`、
//! `类型()` 给 `datetime`，与另外两个宿主一致。

use crate::BuiltinHost;
use std::collections::HashMap;use std::rc::Rc;
use std::sync::{Mutex, OnceLock};
use std::time::{Instant, SystemTime, UNIX_EPOCH};

use super::{as_intish, as_text, need, need_range, table, R};
use crate::{err, JishiError, Val};

// ---------------------------------------------------------------------------
// 「现在」
// ---------------------------------------------------------------------------

/// 宿主塞进来的「现在」（Unix 毫秒；`0` = 还没塞）。见 `设现在`。
static 宿主现在: std::sync::atomic::AtomicU64 = std::sync::atomic::AtomicU64::new(0);

/// 让宿主告诉这里「现在几点」（M188）。
///
/// 🔴 **`wasm32-unknown-unknown` 没有时钟** —— 那边 `SystemTime::now()` 不是
/// 返回 0 而是**直接 panic**。所以 `时间.时间戳()` / `时间.今天()` 在网页和窗口里
/// 曾经**一调就把引擎炸掉**（报「程序跑飞了」，一个字都没提时间）。
///
/// 修法与 `随机` 同一条路（D113）：JS 那边有 `Date.now()`，加载时塞一次、
/// 之后**每帧再塞一次**（`jishi_frame` 那条路），于是时间会走。
pub fn 设现在(毫秒: u64) {
    宿主现在.store(毫秒, std::sync::atomic::Ordering::Relaxed);
}

/// 当前 Unix 时间戳（秒，含小数）。
pub(crate) fn 现在秒() -> f64 {
    #[cfg(target_arch = "wasm32")]
    {
        let ms = 宿主现在.load(std::sync::atomic::Ordering::Relaxed);
        // 没塞过就给 0（1970）：**不 panic 是第一位的**，0 至少能算下去
        ms as f64 / 1000.0
    }
    #[cfg(not(target_arch = "wasm32"))]
    {
        SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .map(|d| d.as_secs_f64())
            .unwrap_or(0.0)
    }
}

/// 当前 Unix 时间戳（**毫秒整数**，M344/P-14：`时间.时间戳毫秒` 用）。
pub(crate) fn 现在毫秒() -> i128 {
    #[cfg(target_arch = "wasm32")]
    {
        宿主现在.load(std::sync::atomic::Ordering::Relaxed) as i128
    }
    #[cfg(not(target_arch = "wasm32"))]
    {
        SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .map(|d| d.as_millis() as i128)
            .unwrap_or(0)
    }
}

/// 宿主塞进来的时区偏移（分钟，东八区 = 480；`i64::MIN` = 还没塞）。
static 宿主偏移: std::sync::atomic::AtomicI64 = std::sync::atomic::AtomicI64::new(i64::MIN);

/// 让宿主告诉这里「本地时区差几分钟」（M188）。
///
/// 没有本地时区 API 的平台（wasm）只能问宿主：JS 的
/// `-new Date().getTimezoneOffset()` 就是「本地比 UTC 快几分钟」。
pub fn 设时区偏移(分钟: i64) {
    宿主偏移.store(分钟, std::sync::atomic::Ordering::Relaxed);
}

/// 本地比 UTC 快几分钟（没喂过就当 0 = UTC）。
#[cfg_attr(any(windows, unix), allow(dead_code))]
pub(crate) fn 时区偏移分钟() -> i64 {
    let v = 宿主偏移.load(std::sync::atomic::Ordering::Relaxed);
    if v == i64::MIN {
        0
    } else {
        v
    }
}

// ---------------------------------------------------------------------------
// 本地时间
// ---------------------------------------------------------------------------

/// 一个本地日期时间（`weekday` 按 Python 的约定：0 = 周一）。
#[derive(Clone, Copy, Debug, PartialEq)]
pub(crate) struct Dt {
    pub(crate) year: i32,
    pub(crate) month: u32,
    pub(crate) day: u32,
    pub(crate) hour: u32,
    pub(crate) minute: u32,
    pub(crate) second: u32,
    pub(crate) weekday: u32,
}

impl Dt {
    /// 与 Python 的 `str(datetime)` 一致：`2026-09-01 00:00:00`。
    pub(crate) fn to_display(&self) -> String {
        format!(
            "{:04}-{:02}-{:02} {:02}:{:02}:{:02}",
            self.year, self.month, self.day, self.hour, self.minute, self.second
        )
    }

    /// 一年中的第几天（**从 0 起**，算 `%U`/`%W` 用；`%j` 要 +1）。
    fn yday(&self) -> i64 {
        days_from_civil(self.year, self.month, self.day) - days_from_civil(self.year, 1, 1)
    }
}

#[cfg(windows)]
mod plat {
    #[repr(C)]
    #[derive(Clone, Copy, Default)]
    pub struct SystemTime {
        pub year: u16,
        pub month: u16,
        pub dow: u16,
        pub day: u16,
        pub hour: u16,
        pub minute: u16,
        pub second: u16,
        pub ms: u16,
    }

    #[repr(C)]
    #[derive(Clone, Copy, Default)]
    pub struct FileTime {
        pub low: u32,
        pub high: u32,
    }

    #[link(name = "kernel32")]
    extern "system" {
        pub fn GetLocalTime(t: *mut SystemTime) -> ();
        pub fn FileTimeToLocalFileTime(ft: *const FileTime, out: *mut FileTime) -> i32;
        pub fn FileTimeToSystemTime(ft: *const FileTime, st: *mut SystemTime) -> i32;
    }

    /// 当前本地时间。
    pub fn local_now() -> (i32, u32, u32, u32, u32, u32, u32) {
        let mut st = SystemTime::default();
        unsafe { GetLocalTime(&mut st) };
        (
            st.year as i32,
            st.month as u32,
            st.day as u32,
            st.hour as u32,
            st.minute as u32,
            st.second as u32,
            st.dow as u32,
        )
    }

    /// Unix 时间戳 → 本地时间。
    pub fn local_from_unix(secs: f64) -> Option<(i32, u32, u32, u32, u32, u32, u32)> {
        // FILETIME 是「1601-01-01 起的 100 纳秒数」
        let ticks = (secs * 10_000_000.0) as i64 + 116_444_736_000_000_000;
        if ticks < 0 {
            return None;
        }
        let utc = FileTime {
            low: ticks as u32,
            high: ((ticks as u64) >> 32) as u32,
        };
        let mut local = FileTime::default();
        let mut st = SystemTime::default();
        let ok = unsafe {
            FileTimeToLocalFileTime(&utc, &mut local) != 0
                && FileTimeToSystemTime(&local, &mut st) != 0
        };
        if !ok {
            return None;
        }
        Some((
            st.year as i32,
            st.month as u32,
            st.day as u32,
            st.hour as u32,
            st.minute as u32,
            st.second as u32,
            st.dow as u32,
        ))
    }
}

#[cfg(unix)]
mod plat {
    #[repr(C)]
    struct Tm {
        sec: i32,
        min: i32,
        hour: i32,
        mday: i32,
        mon: i32,
        year: i32,
        wday: i32,
        yday: i32,
        isdst: i32,
        gmtoff: i64,
        zone: *const i8,
    }

    extern "C" {
        fn localtime_r(t: *const i64, out: *mut Tm) -> *mut Tm;
    }

    fn convert(t: &Tm) -> (i32, u32, u32, u32, u32, u32, u32) {
        // libc 的 `tm_wday` 是 0=周日，Python 的 `weekday()` 是 0=周一
        (
            t.year + 1900,
            (t.mon + 1) as u32,
            t.mday as u32,
            t.hour as u32,
            t.min as u32,
            t.sec as u32,
            ((t.wday + 6) % 7) as u32,
        )
    }

    pub fn local_now() -> (i32, u32, u32, u32, u32, u32, u32) {
        let secs = super::现在秒() as i64;
        local_from_unix(secs as f64).unwrap_or((1970, 1, 1, 0, 0, 0, 3))
    }

    pub fn local_from_unix(secs: f64) -> Option<(i32, u32, u32, u32, u32, u32, u32)> {
        let t = secs as i64;
        let mut tm = Tm {
            sec: 0,
            min: 0,
            hour: 0,
            mday: 0,
            mon: 0,
            year: 0,
            wday: 0,
            yday: 0,
            isdst: 0,
            gmtoff: 0,
            zone: std::ptr::null(),
        };
        let ok = unsafe { !localtime_r(&t, &mut tm).is_null() };
        if ok {
            Some(convert(&tm))
        } else {
            None
        }
    }
}

#[cfg(not(any(windows, unix)))]
mod plat {
    /// **没有本地时区 API 的平台（wasm）**：时间由宿主喂（`设现在`），
    /// 时区偏移也由宿主喂（`设时区偏移`）。这里只做「UTC + 偏移」的换算。
    ///
    /// 🔴 M188 之前这里**硬写 1970-01-01** —— 于是浏览器里 `时间.今天()`
    /// 永远返回 1970，而且不报错（比崩还难查）。
    fn 带偏移(secs: f64) -> (i32, u32, u32, u32, u32, u32, u32) {
        let d = super::utc_from_unix(secs + (super::时区偏移分钟() as f64) * 60.0);
        (d.year, d.month, d.day, d.hour, d.minute, d.second, d.weekday)
    }

    pub fn local_now() -> (i32, u32, u32, u32, u32, u32, u32) {
        带偏移(super::现在秒())
    }

    pub fn local_from_unix(secs: f64) -> Option<(i32, u32, u32, u32, u32, u32, u32)> {
        Some(带偏移(secs))
    }
}

fn make_dt(t: (i32, u32, u32, u32, u32, u32, u32)) -> Dt {
    Dt {
        year: t.0,
        month: t.1,
        day: t.2,
        hour: t.3,
        minute: t.4,
        second: t.5,
        weekday: t.6,
    }
}

pub(crate) fn local_now() -> Dt {
    make_dt(plat::local_now())
}

pub(crate) fn local_from_unix(secs: f64) -> Dt {
    match plat::local_from_unix(secs) {
        Some(t) => make_dt(t),
        // 平台不支持本地时区时退回 UTC（`not(any(windows, unix))` 才会走到）
        None => utc_from_unix(secs),
    }
}

/// 公历闰年（**1900 不是、2000 是** —— 百年例外 + 四百年例外）。
fn 闰年(y: i32) -> bool {
    (y % 4 == 0 && y % 100 != 0) || y % 400 == 0
}

/// 某年某月有几天。
fn 月天数(y: i32, m: u32) -> u32 {
    match m {
        1 | 3 | 5 | 7 | 8 | 10 | 12 => 31,
        4 | 6 | 9 | 11 => 30,
        _ => {
            if 闰年(y) {
                29
            } else {
                28
            }
        }
    }
}

/// 本机相对 UTC 的偏移（整分钟）。M120。
///
/// 🔴 **不读 `tm_gmtoff`**：Windows 的 `struct tm` 压根没有这个字段 ——
/// 走那条路就得写两份平台特判。改成「本地时间 vs epoch 的**纯算术差**」：
/// 两边都从**同一个** `secs` 推出来，所以没有「取两次时钟、跨了整秒」的竞态，
/// 也不需要任何 `cfg`。`not(any(windows, unix))` 平台会退回 UTC ⇒ 偏移 0。
pub(crate) fn local_offset_minutes() -> i64 {
    // 没有本地时区 API 的平台（wasm）：偏移是宿主喂的，直接给
    if cfg!(not(any(windows, unix))) {
        return 时区偏移分钟();
    }
    let secs = 现在秒() as i64;
    let d = local_from_unix(secs as f64);
    let 本地 = days_from_civil(d.year, d.month, d.day) * 86_400
        + (d.hour as i64) * 3_600
        + (d.minute as i64) * 60
        + d.second as i64;
    (本地 - secs) / 60
}

/// 整分钟数 → `+08:00`。**三个宿主共用这一个算法**（半小时间区也能对）。
fn 格式化偏移(分钟: i64) -> String {
    let 号 = if 分钟 < 0 { '-' } else { '+' };
    let 绝对 = 分钟.abs();
    format!("{}{:02}:{:02}", 号, 绝对 / 60, 绝对 % 60)
}

/// Unix 时间戳 → UTC 公历（纯整数运算，不用 FFI）。
fn utc_from_unix(secs: f64) -> Dt {
    let days = (secs / 86400.0).floor() as i64;
    let rem = secs - (days as f64) * 86400.0;
    let (y, m, d) = civil_from_days(days);
    Dt {
        year: y,
        month: m,
        day: d,
        hour: (rem / 3600.0).floor() as u32 % 24,
        minute: (rem / 60.0).floor() as u32 % 60,
        second: rem as u32 % 60,
        weekday: weekday_of(days),
    }
}

// ---------------------------------------------------------------------------
// 公历换算（Howard Hinnant 的算法，纯整数、与时区无关）
// ---------------------------------------------------------------------------

fn days_from_civil(y: i32, m: u32, d: u32) -> i64 {
    let y = if m <= 2 { y - 1 } else { y } as i64;
    let m = m as i64;
    let d = d as i64;
    let era = if y >= 0 { y } else { y - 399 } / 400;
    let yoe = y - era * 400;
    let mp = if m > 2 { m - 3 } else { m + 9 };
    let doy = (153 * mp + 2) / 5 + d - 1;
    let doe = yoe * 365 + yoe / 4 - yoe / 100 + doy;
    era * 146097 + doe - 719468
}

fn civil_from_days(z: i64) -> (i32, u32, u32) {
    let z = z + 719468;
    let era = if z >= 0 { z } else { z - 146096 } / 146097;
    let doe = z - era * 146097;
    let yoe = (doe - doe / 1460 + doe / 36524 - doe / 146096) / 365;
    let y = yoe + era * 400;
    let doy = doe - (365 * yoe + yoe / 4 - yoe / 100);
    let mp = (5 * doy + 2) / 153;
    let d = (doy - (153 * mp + 2) / 5 + 1) as u32;
    let m = if mp < 10 { mp + 3 } else { mp - 9 } as u32;
    ((if m <= 2 { y + 1 } else { y }) as i32, m, d)
}

/// 1970-01-01 是周四 → 0=周一时它是 3。
fn weekday_of(days: i64) -> u32 {
    (days + 3).rem_euclid(7) as u32
}

fn days_in_year(y: i32) -> i64 {
    if (y % 4 == 0 && y % 100 != 0) || y % 400 == 0 {
        366
    } else {
        365
    }
}

// ---------------------------------------------------------------------------
// strftime 子集
// ---------------------------------------------------------------------------

const WD_CN: [&str; 7] = ["一", "二", "三", "四", "五", "六", "日"];
const WD_ABBR: [&str; 7] = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"];
const WD_FULL: [&str; 7] = [
    "Monday",
    "Tuesday",
    "Wednesday",
    "Thursday",
    "Friday",
    "Saturday",
    "Sunday",
];
const MO_ABBR: [&str; 12] = [
    "Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec",
];
const MO_FULL: [&str; 12] = [
    "January",
    "February",
    "March",
    "April",
    "May",
    "June",
    "July",
    "August",
    "September",
    "October",
    "November",
    "December",
];

fn pad(n: i64, w: usize, no_pad: bool) -> String {
    if no_pad {
        n.to_string()
    } else {
        format!("{:0width$}", n, width = w)
    }
}

/// `strftime` 子集：`%Y %y %m %d %H %I %M %S %j %w %u %a %A %b %B %p %U %W
/// %c %x %X %%` 与「去零」修饰 `%-d`。认不出的指令**原样返回**——
/// 宁可不格式化，也不给错。
pub(crate) fn strftime(dt: &Dt, fmt: &str) -> String {
    let yday = dt.yday();
    let mut out = String::new();
    let chars: Vec<char> = fmt.chars().collect();
    let mut i = 0;
    while i < chars.len() {
        if chars[i] != '%' || i + 1 >= chars.len() {
            out.push(chars[i]);
            i += 1;
            continue;
        }
        let mut j = i + 1;
        let mut no_pad = false;
        if matches!(chars[j], '-' | '_' | '0') {
            no_pad = chars[j] == '-';
            j += 1;
            if j >= chars.len() {
                out.extend(&chars[i..]);
                break;
            }
        }
        let c = chars[j];
        let wd = dt.weekday as usize;
        let piece = match c {
            'Y' => dt.year.to_string(),
            'y' => pad((dt.year % 100) as i64, 2, no_pad),
            'm' => pad(dt.month as i64, 2, no_pad),
            'd' => pad(dt.day as i64, 2, no_pad),
            'H' => pad(dt.hour as i64, 2, no_pad),
            'I' => pad((((dt.hour + 11) % 12) + 1) as i64, 2, no_pad),
            'M' => pad(dt.minute as i64, 2, no_pad),
            'S' => pad(dt.second as i64, 2, no_pad),
            'j' => pad(yday + 1, 3, false),
            'w' => ((wd + 1) % 7).to_string(), // 0=周日
            'u' => (wd + 1).to_string(),
            'a' => WD_ABBR[wd].to_string(),
            'A' => WD_FULL[wd].to_string(),
            'b' | 'h' => MO_ABBR[(dt.month - 1) as usize].to_string(),
            'B' => MO_FULL[(dt.month - 1) as usize].to_string(),
            'p' => {
                if dt.hour < 12 {
                    "AM".to_string()
                } else {
                    "PM".to_string()
                }
            }
            // CPython 的公式：%U 以周日为一周之始、%W 以周一为始；
            // 新年第一个周几之前的日期都算第 0 周
            'U' => (((yday + 7 - (((wd as i64) + 1) % 7)) / 7)).to_string(),
            'W' => (((yday + 7 - wd as i64) / 7)).to_string(),
            'c' => format!(
                "{} {} {:2} {:02}:{:02}:{:02} {}",
                WD_ABBR[wd],
                MO_ABBR[(dt.month - 1) as usize],
                dt.day,
                dt.hour,
                dt.minute,
                dt.second,
                dt.year
            ),
            'x' => format!(
                "{:02}/{:02}/{:02}",
                dt.month,
                dt.day,
                dt.year % 100
            ),
            'X' => format!("{:02}:{:02}:{:02}", dt.hour, dt.minute, dt.second),
            '%' => "%".to_string(),
            _ => {
                // 认不出就原样保留（含 `%-` 之前那个 `%`）
                let mut raw: String = chars[i..=j].iter().collect();
                raw = raw.replace('\u{0}', "");
                raw
            }
        };
        out.push_str(&piece);
        i = j + 1;
    }
    out
}

// ---------------------------------------------------------------------------
// 日期解析
// ---------------------------------------------------------------------------

/// 解析 `2026-09-01` / `2026/09/01`（月日可不足两位，与 Python 的
/// `strptime` 一样宽松）。**不存在的日期（2026-02-30）要拒**。
fn parse_date(v: &Val) -> Result<(i32, u32, u32), JishiError> {
    let s = as_text(v).trim().to_string();
    let bad = || {
        err(
            "值错误",
            format!("「{}」不是有效的日期，请写成 2026-09-01 这样的格式", as_text(v)),
        )
    };
    // 手写解析：`^(\d{4})[-/](\d{1,2})[-/](\d{1,2})$`
    let parts: Vec<&str> = if s.contains('/') {
        s.split('/').collect()
    } else if s.contains('-') {
        s.split('-').collect()
    } else {
        return Err(bad());
    };
    if parts.len() != 3 {
        return Err(bad());
    }
    if parts.iter().any(|p| p.is_empty() || !p.chars().all(|c| c.is_ascii_digit())) {
        return Err(bad());
    }
    if parts[0].len() != 4 || parts[1].len() > 2 || parts[2].len() > 2 {
        return Err(bad());
    }
    let y: i32 = parts[0].parse().map_err(|_| bad())?;
    let m: u32 = parts[1].parse().map_err(|_| bad())?;
    let d: u32 = parts[2].parse().map_err(|_| bad())?;
    if !(1..=12).contains(&m) || d < 1 || d as i64 > days_in_month(y, m) {
        return Err(bad());
    }
    Ok((y, m, d))
}

fn days_in_month(y: i32, m: u32) -> i64 {
    match m {
        1 | 3 | 5 | 7 | 8 | 10 | 12 => 31,
        4 | 6 | 9 | 11 => 30,
        2 => {
            if days_in_year(y) == 366 {
                29
            } else {
                28
            }
        }
        _ => 0,
    }
}

/// `加月` / `加年` 的公共实现：按**日历月**推，月末**收**到那个月的最后一天。
///
/// 与 Python 侧 `日期.加月` 逐字对齐（`divmod` 的向下取整语义 ⇒ Rust 的
/// `div_euclid` / `rem_euclid`）。`月数` 可以是负数。
fn shift_months(月数: i64, 日期: &Val) -> Result<String, JishiError> {
    let (y, m, d) = parse_date(日期)?;
    let 总月 = y as i64 * 12 + (m as i64 - 1) + 月数;
    let 年 = 总月.div_euclid(12) as i32;
    let 月 = 总月.rem_euclid(12) as u32 + 1;
    let 日 = (d as i64).min(days_in_month(年, 月));
    Ok(format!("{:04}-{:02}-{:02}", 年, 月, 日))
}

/// 解析 ISO 8601 的**日期那一段**（`解析ISO`）。
///
/// 认 `2026-10-12` / `2026-10-12T08:30:00` / `…Z` / `…+08:00` / `2026-10-12 08:30`。
/// ⚠️ **只取字面日期，不按后面的时区偏移换算** —— 与 Python 侧同一个规则
/// （时区换算要整套时区库，不在标准库里做）。手写扫描，不引正则。
fn parse_iso_date(v: &Val) -> Result<String, JishiError> {
    let s = as_text(v).trim().to_string();
    let bad = || {
        err(
            "值错误",
            format!(
                "「{}」不是有效的 ISO 日期，例如 2026-10-12 或 2026-10-12T08:30:00Z",
                as_text(v)
            ),
        )
    };
    let b: Vec<char> = s.chars().collect();
    if b.len() < 10 {
        return Err(bad());
    }
    let 都数字 = |a: usize, z: usize| b[a..z].iter().all(|c| c.is_ascii_digit());
    if b[4] != '-' || b[7] != '-' || !都数字(0, 4) || !都数字(5, 7) || !都数字(8, 10) {
        return Err(bad());
    }
    if b.len() > 10 && b[10] != 'T' && b[10] != ' ' {
        return Err(bad());
    }
    let 年: i32 = b[0..4].iter().collect::<String>().parse().map_err(|_| bad())?;
    let 月: u32 = b[5..7].iter().collect::<String>().parse().map_err(|_| bad())?;
    let 日: u32 = b[8..10].iter().collect::<String>().parse().map_err(|_| bad())?;
    if !(1..=12).contains(&月) || 日 < 1 || 日 as i64 > days_in_month(年, 月) {
        return Err(err(
            "值错误",
            format!("「{}」里的日期不存在（{} 年 {} 月没有 {} 日）", as_text(v), 年, 月, 日),
        ));
    }
    Ok(format!("{:04}-{:02}-{:02}", 年, 月, 日))
}

fn date_dt(y: i32, m: u32, d: u32) -> Dt {
    Dt {
        year: y,
        month: m,
        day: d,
        hour: 0,
        minute: 0,
        second: 0,
        weekday: weekday_of(days_from_civil(y, m, d)),
    }
}

fn shift_days(text: &Val, delta: i64) -> Result<String, JishiError> {
    let (y, m, d) = parse_date(text)?;
    let (ny, nm, nd) = civil_from_days(days_from_civil(y, m, d) + delta);
    Ok(format!("{:04}-{:02}-{:02}", ny, nm, nd))
}

/// `SystemTime` → 本地时间文本（`路径.修改时间` 用）。
pub(crate) fn format_system_time(t: SystemTime) -> String {
    let secs = t
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_secs_f64())
        .unwrap_or(0.0);
    strftime(&local_from_unix(secs), "%Y-%m-%d %H:%M:%S")
}

fn weekday_name(v: &Val) -> Result<String, JishiError> {
    let (y, m, d) = parse_date(v)?;
    Ok(WD_CN[weekday_of(days_from_civil(y, m, d)) as usize].to_string())
}

// ---------------------------------------------------------------------------
// 高精度计时（进程内单调时钟）
// ---------------------------------------------------------------------------

static T0: OnceLock<Instant> = OnceLock::new();

fn monotonic() -> f64 {
    // 🔴 `Instant::now()` 在 `wasm32-unknown-unknown` 上和 `SystemTime::now()`
    //    是同一个坑：**直接 panic**（不是返回 0）。M188 只修了 `时间戳` 那条，
    //    `高精度时间` 一直漏着 —— 网页/窗口里一调就「程序跑飞了」（trap），
    //    而且报错里一个字都没提时间。M208 补上。
    //
    //    精度上的诚实交代：wasm 这边用的是宿主每帧塞进来的 `Date.now()`（毫秒），
    //    **同一帧里连着调两次会拿到同一个值**。够用来量「一段代码跑了多久」
    //    （跨帧的场景），量不了「一帧内的纳秒级差别」—— 那种场景本来也该用
    //    `图形.帧统计()`（它的时间来自 rAF 的时间戳，精度是微秒级）。
    #[cfg(target_arch = "wasm32")]
    {
        宿主现在.load(std::sync::atomic::Ordering::Relaxed) as f64 / 1000.0
    }
    #[cfg(not(target_arch = "wasm32"))]
    {
        let start = T0.get_or_init(Instant::now);
        start.elapsed().as_secs_f64()
    }
}

/// `睡眠` 用的锁——不共享状态，只是让多个线程同时 sleep 时不互相干扰。
static SLEEP_GUARD: OnceLock<Mutex<()>> = OnceLock::new();

pub(crate) fn date_module() -> HashMap<String, Val> {
    table! { "日期";
        // M120：某年某月有几天。闰年规则按公历（**1900 不是闰年、2000 是**）。
        "月天数" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need("月天数", args, 2)?;
            let y = as_intish(&args[0])? as i32;
            let m = as_intish(&args[1])?;
            if !(1..=12).contains(&m) {
                return Err(err("值错误", format!("月份要在 1~12 之间（现在是 {m}）")));
            }
            Ok(Val::Int(crate::jint::JInt::new(月天数(y, m as u32) as i128)))
        },
        "今天" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need("今天", args, 0)?;
            let now = local_now();
            Ok(Val::Str(format!("{:04}-{:02}-{:02}", now.year, now.month, now.day).into()))
        },
        "解析" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need("解析", args, 1)?;
            let (y, m, d) = parse_date(&args[0])?;
            Ok(Val::Date(Rc::new(date_dt(y, m, d))))
        },
        "格式化" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need_range("格式化", args, 1, 2)?;
            let (y, m, d) = parse_date(&args[0])?;
            let fmt = if args.len() > 1 { as_text(&args[1]) } else { "%Y-%m-%d".to_string() };
            Ok(Val::Str(strftime(&date_dt(y, m, d), &fmt).into()))
        },
        "加天数" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need("加天数", args, 2)?;
            let n = as_intish(&args[0])?;
            Ok(Val::Str(shift_days(&args[1], n as i64)?.into()))
        },
        "减天数" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need("减天数", args, 2)?;
            let n = as_intish(&args[0])?;
            Ok(Val::Str(shift_days(&args[1], -(n as i64))?.into()))
        },
        "加月" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need("加月", args, 2)?;
            let n = as_intish(&args[0])?;
            Ok(Val::Str(shift_months(n as i64, &args[1])?.into()))
        },
        "加年" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need("加年", args, 2)?;
            let n = as_intish(&args[0])?;
            Ok(Val::Str(shift_months((n as i64) * 12, &args[1])?.into()))
        },
        "解析ISO" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need("解析ISO", args, 1)?;
            Ok(Val::Str(parse_iso_date(&args[0])?.into()))
        },
        "相差天数" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need("相差天数", args, 2)?;
            let (y1, m1, d1) = parse_date(&args[0])?;
            let (y2, m2, d2) = parse_date(&args[1])?;
            Ok(Val::Int(crate::jint::JInt::new(
                (days_from_civil(y1, m1, d1) - days_from_civil(y2, m2, d2)) as i128,
            )))
        },
        "早于" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need("早于", args, 2)?;
            let a = parse_date(&args[0])?;
            let b = parse_date(&args[1])?;
            Ok(Val::Bool(days_from_civil(a.0, a.1, a.2) < days_from_civil(b.0, b.1, b.2)))
        },
        "晚于" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need("晚于", args, 2)?;
            let a = parse_date(&args[0])?;
            let b = parse_date(&args[1])?;
            Ok(Val::Bool(days_from_civil(a.0, a.1, a.2) > days_from_civil(b.0, b.1, b.2)))
        },
        "相等" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need("相等", args, 2)?;
            let a = parse_date(&args[0])?;
            let b = parse_date(&args[1])?;
            Ok(Val::Bool(a == b))
        },
        "星期名" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need("星期名", args, 1)?;
            Ok(Val::Str(weekday_name(&args[0])?.into()))
        },
        "今年" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need("今年", args, 0)?;
            Ok(Val::Int(crate::jint::JInt::new(local_now().year as i128)))
        },
        "本月" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need("本月", args, 0)?;
            Ok(Val::Int(crate::jint::JInt::new(local_now().month as i128)))
        },
        "本年天数" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need("本年天数", args, 0)?;
            Ok(Val::Int(crate::jint::JInt::new(days_in_year(local_now().year) as i128)))
        },
    }
}

// ---------------------------------------------------------------------------
// 计时器（M165d）：`时间.计时()` 返回的**宿主对象**
//
// 这是 `NativeObj`（自带方法表的宿主对象）的**第一个用户**。它之前一直缺
// （CHANGELOG M51 就登记过）：三个宿主的属性查找只认「Jishi 实例」与
// 内建容器，标准库直接返回的宿主对象走不通。
// ---------------------------------------------------------------------------

/// 计时器的状态。字段口径与 Python 侧 `_计时器` 一一对应
/// （`_名字` / `_起` / `_止` / `_已打印`）。
///
/// 它活在 `NativeObj.state`（`Rc<RefCell<dyn Any>>`）里，方法通过
/// `downcast_ref` 取回 —— 见 `crate::NativeObj` 的注释。
pub(crate) struct 计时器状态 {
    名字: String,
    起: f64,
    止: Option<f64>,
    已打印: bool,
}

impl 计时器状态 {
    /// 从开始到「现在或停表点」的秒数（可多次读，**不停表**）。
    ///
    /// 📌 时间基准是 [`monotonic`]（不是 `Instant`）：wasm 上没有 `Instant`，
    /// 用它会在**构造计时器**那一刻就 panic。
    fn 耗时秒(&self) -> f64 {
        let 止 = self.止.unwrap_or_else(monotonic);
        (止 - self.起).max(0.0)
    }
}

fn 借状态(对象: &crate::NativeObj) -> std::cell::Ref<'_, 计时器状态> {
    std::cell::Ref::map(对象.state.borrow(), |s| {
        s.downcast_ref::<计时器状态>().expect("NativeObj 应是计时器")
    })
}

fn 借状态可变(对象: &crate::NativeObj) -> std::cell::RefMut<'_, 计时器状态> {
    std::cell::RefMut::map(对象.state.borrow_mut(), |s| {
        s.downcast_mut::<计时器状态>().expect("NativeObj 应是计时器")
    })
}

/// `进入()`：上下文协议的第一步 —— **返回自身**（Python 的 `__enter__`）。
///
/// ⚠️ 必须返回 `Val::Native` 而不是 `Val::None_`：`用 时间.计时() 为 t：`
/// 里绑定给 `t` 的就是这个返回值，后面 `t.耗时()` 还得能用。
fn 计时_进入(对象: &std::rc::Rc<crate::NativeObj>, args: &[Val],
             _h: &mut dyn BuiltinHost) -> R {
    need("进入", args, 0)?;
    Ok(Val::Native(对象.clone()))
}

fn 计时_耗时(对象: &std::rc::Rc<crate::NativeObj>, args: &[Val],
             _h: &mut dyn BuiltinHost) -> R {
    need("耗时", args, 0)?;
    Ok(Val::Float(借状态(对象).耗时秒()))
}

fn 计时_停(对象: &std::rc::Rc<crate::NativeObj>, args: &[Val],
           _h: &mut dyn BuiltinHost) -> R {
    need("停", args, 0)?;
    let mut st = 借状态可变(对象);
    if st.止.is_none() {
        st.止 = Some(monotonic());
    }
    Ok(Val::Float(st.耗时秒()))
}

/// `退出()`：停表；**给了名字才打印**（与 Python 侧同一条口径）。
///
/// 为什么「给了名字才打印」：想把耗时算进自己的表格里时，计时输出会跟表格
/// 混在一起 —— `排序跑分` 那个示例就是为此才写成不给名字的。
fn 计时_退出(对象: &std::rc::Rc<crate::NativeObj>, args: &[Val],
             h: &mut dyn BuiltinHost) -> R {
    need("退出", args, 0)?;
    let 要打印 = {
        let mut st = 借状态可变(对象);
        if st.止.is_none() {
            st.止 = Some(monotonic());
        }
        if st.名字.is_empty() || st.已打印 {
            None
        } else {
            st.已打印 = true;
            Some((st.名字.clone(), st.耗时秒()))
        }
    };
    if let Some((名字, 秒)) = 要打印 {
        h.write_output(&format!("{名字} 耗时 {秒:.3} 秒\n"));
    }
    Ok(Val::None_)
}

/// 计时器的方法表。住手：`进入` 必须在（上下文协议要查它），
/// `退出` 也必须在（`用 … 为 x：` 出块时调它）。
const 计时器方法: &[(&str, crate::NativeFn)] = &[
    ("进入", 计时_进入),
    ("耗时", 计时_耗时),
    ("停", 计时_停),
    ("退出", 计时_退出),
];

pub(crate) fn time_module() -> HashMap<String, Val> {
    table! { "时间";
        "现在" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need("现在", args, 0)?;
            let n = local_now();
            Ok(Val::Str(format!(
                "{:04}-{:02}-{:02} {:02}:{:02}:{:02}",
                n.year, n.month, n.day, n.hour, n.minute, n.second
            ).into()))
        },
        "今天" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need("今天", args, 0)?;
            let n = local_now();
            Ok(Val::Str(format!("{:04}-{:02}-{:02}", n.year, n.month, n.day).into()))
        },
        "此刻" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need("此刻", args, 0)?;
            let n = local_now();
            let pairs = vec![
                (Val::Str("年".into()), Val::Int(crate::jint::JInt::new(n.year as i128))),
                (Val::Str("月".into()), Val::Int(crate::jint::JInt::new(n.month as i128))),
                (Val::Str("日".into()), Val::Int(crate::jint::JInt::new(n.day as i128))),
                (Val::Str("时".into()), Val::Int(crate::jint::JInt::new(n.hour as i128))),
                (Val::Str("分".into()), Val::Int(crate::jint::JInt::new(n.minute as i128))),
                (Val::Str("秒".into()), Val::Int(crate::jint::JInt::new(n.second as i128))),
                (Val::Str("星期".into()), Val::Str(WD_CN[n.weekday as usize].to_string().into())),
            ];
            Ok(crate::dict_new(pairs))
        },
        // M120：**偏移**而不是时区名 —— 时区名三家拿到的口径完全不同，永远对不齐。
        "时区偏移" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need("时区偏移", args, 0)?;
            Ok(Val::Str(格式化偏移(local_offset_minutes()).into()))
        },
        "时间戳" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need("时间戳", args, 0)?;
            Ok(Val::Float(现在秒()))
        },
        // M344（P-14）：epoch 毫秒整数（当唯一号 / 日志时间 / 文件名戳）
        "时间戳毫秒" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need("时间戳毫秒", args, 0)?;
            Ok(Val::Int(crate::jint::JInt::new(现在毫秒())))
        },
        "格式化时间戳" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need("格式化时间戳", args, 1)?;
            let ts = super::as_num(&args[0])?;
            Ok(Val::Str(local_from_unix(ts).to_display().into()))
        },
        "睡眠" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need("睡眠", args, 1)?;
            let secs = super::as_num(&args[0])?.max(0.0);
            // 🔴 wasm 上**没有线程可以睡**：`std::thread::sleep` 在
            //    `wasm32-unknown-unknown` 上也是 panic（和 `Instant::now` 同一类）。
            //    而浏览器主线程**本来就不该阻塞**（睡了整页卡住，渲染也停）——
            //    所以这里直接返回：脚本继续跑，时间不会「停一下」。
            //    要在游戏里「等一会儿」，正确写法是记时间戳、在 `每帧` 里比较。
            #[cfg(target_arch = "wasm32")]
            {
                let _ = secs;
                Ok(Val::None_)
            }
            #[cfg(not(target_arch = "wasm32"))]
            {
                let guard = SLEEP_GUARD.get_or_init(|| Mutex::new(()));
                let _hold = guard.lock();
                std::thread::sleep(std::time::Duration::from_secs_f64(secs));
                Ok(Val::None_)
            }
        },
        "高精度时间" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need("高精度时间", args, 0)?;
            Ok(Val::Float(monotonic()))
        },
        "星期名" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need("星期名", args, 1)?;
            Ok(Val::Str(weekday_name(&args[0])?.into()))
        },
        "加天数" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need("加天数", args, 2)?;
            let n = as_intish(&args[0])?;
            Ok(Val::Str(shift_days(&args[1], n as i64)?.into()))
        },
        // 🔴 M165d：**补上这个一直缺的函数**（语言卡里早就列着它）。
        // 返回的是「宿主对象」（`NativeObj`），能 `.耗时()` / `.停()`，
        // 也能当上下文管理器（`用 时间.计时("建索引") 为 t：`）。
        "计时" => |args: &[Val], _vm: &mut dyn BuiltinHost| -> R {
            need_range("计时", args, 0, 1)?;
            let 名字 = match args.first() {
                None => String::new(),
                Some(Val::Str(s)) => s.to_string(),
                // 与 Python 侧逐字一致：`raise RunTypeError("「计时」的名字要传文本")`
                Some(_) => return Err(err("类型错误", "「计时」的名字要传文本")),
            };
            Ok(crate::native_obj(
                "计时器",
                计时器方法,
                std::rc::Rc::new(std::cell::RefCell::new(计时器状态 {
                    名字,
                    起: monotonic(),
                    止: None,
                    已打印: false,
                })),
            ))
        },
    }
}
