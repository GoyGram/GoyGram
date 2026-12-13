mod fixture;
mod workload;

use fixture::{invalid, Fixture};
use serde_json::{json, Value};
use std::{env, io};
use workload::{Flow, Measurement};

const FLOWS: &[(&str, usize, usize, usize, usize, u64, bool)] = &[
    ("tcp-echo-32b-c1", 32, 32, 1, 1, 0, false),
    ("tcp-echo-256b-c1", 256, 256, 1, 1, 0, false),
    ("tcp-echo-4k-c1", 4096, 4096, 1, 1, 0, false),
    ("tcp-echo-64k-c1", 65536, 65536, 1, 1, 0, false),
    ("tcp-echo-1m-c1", 1 << 20, 1 << 20, 1, 1, 0, false),
    ("tcp-echo-256b-c8", 256, 256, 8, 1, 0, false),
    ("tcp-echo-256b-c32", 256, 256, 32, 1, 0, false),
    ("tcp-echo-64k-c8", 65536, 65536, 8, 1, 0, false),
    ("tcp-echo-64k-c32", 65536, 65536, 32, 1, 0, false),
    ("tcp-upload-256k-c8", 1 << 18, 32, 8, 1, 0, false),
    ("tcp-download-256k-c8", 32, 1 << 18, 8, 1, 0, false),
    ("tcp-echo-256b-four-links-c8", 256, 256, 8, 4, 0, false),
    ("tcp-echo-64k-four-links-c8", 65536, 65536, 8, 4, 0, false),
    ("tcp-echo-256b-5ms-c1", 256, 256, 1, 1, 5, false),
    ("tcp-echo-256b-20ms-c1", 256, 256, 1, 1, 20, false),
    ("tcp-echo-256b-20ms-c8", 256, 256, 8, 1, 20, false),
    ("tcp-echo-256b-20ms-c32", 256, 256, 32, 1, 20, false),
    (
        "tcp-echo-256b-20ms-four-links-c8",
        256,
        256,
        8,
        4,
        20,
        false,
    ),
    ("tcp-direct-rx-256b-c1", 256, 256, 1, 1, 0, true),
    ("tcp-direct-rx-256b-c32", 256, 256, 32, 1, 0, true),
    ("tcp-direct-rx-download-256k-c8", 32, 1 << 18, 8, 1, 0, true),
];
const LIFECYCLE: &[&str] = &[
    "tcp-recover-after-peer-close",
    "tcp-send-queue-count-backpressure",
    "tcp-send-queue-byte-backpressure",
    "tcp-failover-stalled-connect",
];

fn names() -> Vec<&'static str> {
    FLOWS
        .iter()
        .filter_map(|&(name, _, _, _, _, _, direct)| {
            (cfg!(target_os = "linux") || !direct).then_some(name)
        })
        .chain(LIFECYCLE.iter().copied())
        .collect()
}

#[cfg(target_os = "linux")]
fn resource_usage() -> (u64, u64) {
    let mut usage = std::mem::MaybeUninit::<libc::rusage>::uninit();
    if unsafe { libc::getrusage(libc::RUSAGE_SELF, usage.as_mut_ptr()) } != 0 {
        return (0, 0);
    }
    let usage = unsafe { usage.assume_init() };
    let us = |v: libc::timeval| v.tv_sec as u64 * 1_000_000 + v.tv_usec as u64;
    (
        us(usage.ru_utime) + us(usage.ru_stime),
        usage.ru_maxrss as u64,
    )
}

#[cfg(not(target_os = "linux"))]
fn resource_usage() -> (u64, u64) {
    (0, 0)
}

fn quantile(sorted: &[u64], pct: usize) -> u64 {
    sorted[(sorted.len() * pct).div_ceil(100).saturating_sub(1)]
}

fn run(name: &str, count: usize) -> io::Result<Value> {
    let fixture = Fixture::new()?;
    let (cpu_start, _) = resource_usage();
    let (mut m, request, response, links, window, delay) = match FLOWS
        .iter()
        .find(|case| case.0 == name)
    {
        Some(&(_, request, response, window, links, delay_ms, direct)) => {
            let f = Flow {
                request_bytes: request,
                response_bytes: response,
                window,
                connections: links,
                delay_ms,
                direct,
            };
            (
                workload::flow(&fixture, f, count)?,
                request,
                response,
                links,
                window,
                delay_ms,
            )
        }
        None => {
            let measurement = match name {
                "tcp-recover-after-peer-close" => workload::reconnect(&fixture, count),
                "tcp-send-queue-count-backpressure" => workload::pressure(&fixture, count, false),
                "tcp-send-queue-byte-backpressure" => workload::pressure(&fixture, count, true),
                "tcp-failover-stalled-connect" => workload::race(&fixture, count),
                _ => return Err(invalid("unknown native-network case")),
            }?;
            (measurement, 0, 0, 0, 0, 0)
        }
    };
    let (cpu_end, peak_rss) = resource_usage();
    verify_measurement(&m, count)?;
    m.latencies_ns.sort_unstable();
    let mut metrics = json!({
        "verified_bytes": m.verified_bytes,
        "p50_ns": quantile(&m.latencies_ns, 50),
        "p95_ns": quantile(&m.latencies_ns, 95),
        "p99_ns": quantile(&m.latencies_ns, 99),
        "submit_rejections": m.submit_rejections,
        "max_in_flight_per_link": m.max_in_flight,
    });
    if peak_rss > 0 {
        metrics["process_peak_rss_kib"] = json!(peak_rss);
        metrics["workload_process_cpu_us"] = json!(cpu_end.saturating_sub(cpu_start));
    }
    if let Some(ref mut selection) = m.route_selection_ns {
        selection.sort_unstable();
        metrics["route_ready_p95_ns"] = json!(quantile(selection, 95));
    }
    if request != 0 {
        metrics["request_bytes"] = json!(request);
        metrics["response_bytes"] = json!(response);
        metrics["connection_count"] = json!(links);
        metrics["configured_window_per_link"] = json!(window);
        metrics["fixture_reply_delay_ms"] = json!(delay);
    }
    Ok(json!({"elapsed_ns":m.elapsed_ns, "operations":m.operations, "metrics":metrics}))
}

fn verify_measurement(m: &Measurement, count: usize) -> io::Result<()> {
    if m.elapsed_ns == 0
        || m.operations != count as u64
        || m.verified_bytes == 0
        || m.latencies_ns.len() != count
        || m.latencies_ns.contains(&0)
    {
        return Err(invalid("incomplete native-network measurement"));
    }
    Ok(())
}

fn main() -> Result<(), Box<dyn std::error::Error>> {
    let args: Vec<String> = env::args().skip(1).collect();
    match args.as_slice() {
        [mode] if mode == "LIST" => println!("{}", serde_json::to_string(&names())?),
        [case, repeats] if names().contains(&case.as_str()) => {
            let count = repeats.parse::<usize>()?;
            let max = if LIFECYCLE.contains(&case.as_str()) {
                1000
            } else {
                1_000_000
            };
            if !(1..=max).contains(&count) {
                return Err(invalid("iteration count out of range").into());
            }
            println!("{}", run(case, count)?);
        }
        _ => return Err(invalid("usage: goy-bench-network LIST | CASE ITERATIONS").into()),
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn nearest_rank_quantiles() {
        assert_eq!(quantile(&[10, 20, 30, 40, 50], 50), 30);
        assert_eq!(quantile(&[10, 20, 30, 40, 50], 95), 50);
    }

    #[test]
    fn verified_roundtrip_and_lifecycle_workloads() {
        for name in [
            "tcp-echo-32b-c1",
            "tcp-echo-256b-20ms-c8",
            "tcp-echo-64k-four-links-c8",
        ]
        .into_iter()
        .chain(LIFECYCLE.iter().copied())
        {
            let result = run(name, 4).unwrap_or_else(|e| panic!("{name}: {e}"));
            assert_eq!(result["operations"], 4);
            assert!(result["metrics"]["verified_bytes"].as_u64().unwrap() > 0);
        }
    }
}
