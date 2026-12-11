use serde_json::Value;
use std::{fmt::Write, fs};

fn main() -> Result<(), Box<dyn std::error::Error>> {
    let args = std::env::args().skip(1).collect::<Vec<_>>();
    let [input, output] = args.as_slice() else { return Err("expected paired JSON and SVG output".into()); };
    let data: Value = serde_json::from_slice(&fs::read(input)?)?;
    let rows = data["comparisons"].as_array().ok_or("missing comparisons")?;
    let mut s = String::from(r##"<svg xmlns="http://www.w3.org/2000/svg" width="1120" height="490" viewBox="0 0 1120 490" role="img" aria-label="MTProto throughput on an established authenticated connection"><rect width="1120" height="490" fill="white"/><g font-family="DejaVu Sans, sans-serif" fill="#191919"><text x="40" y="45" font-size="27" font-weight="bold">Established MTProto throughput</text><text x="40" y="74" font-size="14">updates.getState · single authenticated loopback connection · 15 paired batches · median RPC/s</text><rect x="40" y="100" width="18" height="13" fill="#242424"/><text x="65" y="112" font-size="13">GoyGram v0.8.37</text><rect x="200" y="100" width="18" height="13" fill="#ababab"/><text x="225" y="112" font-size="13">Grammers 0.12.0</text>"##);
    for (panel, delay, top) in [(0, 0, 20000.0), (1, 20, 1000.0)] {
        let margin = 50 + panel * 550;
        writeln!(s, r#"<text x="{margin}" y="151" font-size="17" font-weight="bold">{delay} ms fixture response delay</text>"#)?;
        for k in 0..=4 {
            let y = 382.0 - k as f64 * 51.0;
            let value = top * k as f64 / 4.0;
            let x2 = margin + 447;
            writeln!(s, r##"<path d="M{margin} {y}H{x2}" stroke="#dfdfdf"/><text x="{margin}" y="{}" font-size="10">{value:.0}</text>"##,y-4.0)?;
        }
        for (j, slots) in [1, 5, 20].into_iter().enumerate() {
            let key = format!("get-state/c{slots}/{delay}ms");
            let row = rows.iter().find(|r| r["case"] == key && r["metric"] == "throughput").ok_or("missing throughput case")?;
            let start = margin + 36 + j * 138;
            for (i, (column, color)) in [("candidate_median", "#242424"), ("competitor_median", "#ababab")].iter().enumerate() {
                let v = row[*column].as_f64().ok_or("missing median")?;
                if v > top { return Err("chart axis too short for the data".into()); }
                let h = v / top * 204.0;
                let x = start + i * 49;
                let y = 382.0 - h;
                writeln!(s, r#"<rect x="{x}" y="{y}" width="43" height="{h}" fill="{color}"/><text x="{}" y="{}" text-anchor="middle" font-size="11">{v:.0}</text>"#, x+21, y-5.0)?;
            }
            let label = match row["decision"].as_str() {
                Some("win") => "GoyGram leads",
                Some("loss") => "Grammers leads",
                Some("practical_tie") => "Practical tie",
                Some("inconclusive") => "Inconclusive",
                Some("incomplete") => "Incomplete",
                _ => return Err("unknown comparison decision".into()),
            };
            writeln!(s, r#"<text x="{}" y="406" text-anchor="middle" font-size="13">Concurrency {slots}</text><text x="{}" y="426" text-anchor="middle" font-size="11">{label}</text>"#,start+46,start+46)?;
        }
    }
    s.push_str(r#"<text x="40" y="464" font-size="12">Independent vertical scales. Labels use paired, multiplicity-adjusted decisions; bars show raw medians.</text></g></svg>"#);
    fs::write(output, s)?;
    Ok(())
}
