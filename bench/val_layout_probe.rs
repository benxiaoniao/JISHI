// M380 · Val 布局微基准（拷贝/缓存模拟）—— 只测「24B vs 16B 槽拷贝与缓存密度」的
// 纸面上界，**不冒充解释器整体**：解释器主成本在分派/分配/IC（见 docs/评估-Val布局.md）。
//
// 编译运行：rustc -O bench/val_layout_probe.rs -o build/val_layout_probe && build/val_layout_probe
// （或 python tools/val_layout_probe.py）
use std::hint::black_box;
use std::time::Instant;

#[derive(Clone, Copy, Default)]
struct V24([u64; 3]);
#[derive(Clone, Copy, Default)]
struct V16([u64; 2]);

/// 逐元素拷贝：每元素读 src + 写 dst（模拟值槽复制 / 列表 push / 帧参数搬运）。
fn 拷贝<T: Copy + Default>(n: usize, 轮: usize) -> f64 {
    let mut src = vec![T::default(); n];
    let mut dst = vec![T::default(); n];
    for (i, x) in src.iter_mut().enumerate() {
        // 用 u64 视图填一个非零值（三种宽度都按 8 字节对齐的数组）
        let p = x as *mut T as *mut u64;
        unsafe { *p = i as u64 | 1 };
    }
    let mut best = f64::INFINITY;
    for _ in 0..轮 {
        let t0 = Instant::now();
        for i in 0..n {
            dst[i] = black_box(src[i]);
        }
        let dt = t0.elapsed().as_nanos() as f64;
        black_box(&dst);
        best = best.min(dt);
    }
    best / n as f64
}

/// 只读求和：每元素读一遍并把字段加起来（模拟遍历/比较/真值）。
fn 读和<T: Copy + Default>(n: usize, 轮: usize, 宽: usize) -> f64 {
    let src = vec![T::default(); n];
    let mut best = f64::INFINITY;
    for _ in 0..轮 {
        let t0 = Instant::now();
        let mut acc: u64 = 0;
        for x in src.iter() {
            let p = x as *const T as *const u64;
            for k in 0..宽 {
                acc = acc.wrapping_add(unsafe { *p.add(k) });
            }
        }
        let dt = t0.elapsed().as_nanos() as f64;
        black_box(acc);
        best = best.min(dt);
    }
    best / n as f64
}

fn main() {
    let 规模们: [(&str, usize); 4] = [
        ("64Ki元素", 64 * 1024),          // 24B=1.5MB / 16B=1.0MB（L2/L3 边界）
        ("256Ki元素", 256 * 1024),        // 6.0MB / 4.0MB（L3）
        ("1Mi元素", 1024 * 1024),         // 24MB / 16MB（超 L3，纯带宽）
        ("4Mi元素", 4 * 1024 * 1024),     // 96MB / 64MB（纯内存带宽）
    ];
    println!("{{");
    println!("  \"格式\": \"jishi-val-layout-probe\", \"版本\": 1,");
    println!("  \"说明\": \"24B vs 16B 槽拷贝/只读微基准（Rust 本机；只测内存上界，不冒充解释器整体）\",");
    println!("  \"项\": [");
    let mut 首 = true;
    for (名, n) in 规模们 {
        // 1Mi 以上拷贝轮数少些，控制总时长（每项仍取 5 轮最优）
        let 轮 = if n >= 4 * 1024 * 1024 { 3 } else { 5 };
        let c24 = 拷贝::<V24>(n, 轮);
        let c16 = 拷贝::<V16>(n, 轮);
        let r24 = 读和::<V24>(n, 轮, 3);
        let r16 = 读和::<V16>(n, 轮, 2);
        let 拷贝收益 = (c24 - c16) / c24 * 100.0;
        let 读收益 = (r24 - r16) / r24 * 100.0;
        let 行 = format!(
            "    {{\"规模\": \"{}\", \"元素数\": {}, \"拷贝_24B_ns每元素\": {:.2}, \"拷贝_16B_ns每元素\": {:.2}, \"拷贝_16B快%\": {:.1}, \"读_24B_ns每元素\": {:.2}, \"读_16B_ns每元素\": {:.2}, \"读_16B快%\": {:.1}, \"24B_MB\": {:.1}, \"16B_MB\": {:.1}}}",
            名, n, c24, c16, 拷贝收益, r24, r16, 读收益,
            n as f64 * 24.0 / (1024.0 * 1024.0), n as f64 * 16.0 / (1024.0 * 1024.0));
        if !首 { print!(",\n"); }
        首 = false;
        print!("{}", 行);
    }
    println!("\n  ]");
    println!("}}");
}
