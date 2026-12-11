use rand::{SeedableRng, rngs::StdRng, seq::SliceRandom};
use serde_json::{Value, json};
use std::{
    collections::BTreeMap,
    env,
    error::Error,
    fs,
    io::{BufRead, BufReader, Write},
    path::Path,
    process::{Child, ChildStdin, ChildStdout, Command, Stdio},
};

type Result<T> = std::result::Result<T, Box<dyn Error>>;
type Variant = (&'static str, &'static str);

struct Worker {
    child: Child,
    input: ChildStdin,
    output: BufReader<ChildStdout>,
}

impl Worker {
    fn new(args: &[&str]) -> Result<Self> {
        let mut child = Command::new(args[0])
            .args(&args[1..])
            .env("GOMAXPROCS", "1")
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .spawn()?;
        Ok(Self {
            input: child.stdin.take().ok_or("no input")?,
            output: BufReader::new(child.stdout.take().ok_or("no output")?),
            child,
        })
    }
    fn query(&mut self, req: &Value) -> Result<Value> {
        serde_json::to_writer(&mut self.input, req)?;
        writeln!(&mut self.input)?;
        self.input.flush()?;
        let mut line = String::new();
        if self.output.read_line(&mut line)? == 0 {
            return Err("worker ended prematurely".into());
        }
        Ok(serde_json::from_str(&line)?)
    }
    fn close(self) -> Result<()> {
        let Self {
            mut child,
            input,
            output,
        } = self;
        drop(input);
        drop(output);
        if !child.wait()?.success() {
            return Err("worker failed".into());
        }
        Ok(())
    }
}

fn median(xs: &[f64]) -> f64 {
    let mut ys = xs.to_vec();
    ys.sort_unstable_by(f64::total_cmp);
    let mid = ys.len() / 2;
    if ys.len() % 2 == 0 {
        (ys[mid - 1] + ys[mid]) / 2.0
    } else {
        ys[mid]
    }
}

fn main() -> Result<()> {
    let args: Vec<String> = env::args().skip(1).collect();
    if args.len() != 4 {
        return Err(
            "usage: goygram-bench-gcm ADAPTER_DIR GO_WORKER PYTHON NATIVE_EXTENSION".into(),
        );
    }
    let root = Path::new(&args[0]);
    let script = |name: &str| root.join(name).to_string_lossy().into_owned();
    let rounds = 16;
    let variants: [Variant; 6] = [
        ("goy", "fresh"),
        ("goy", "reused"),
        ("openssl", "fresh"),
        ("openssl", "reused"),
        ("go", "fresh"),
        ("go", "reused"),
    ];
    let mut rng = StdRng::seed_from_u64(1705);
    let mut seed = 0;
    let mut schedule = Vec::new();
    for (size, n) in [(256, 9000), (4096, 1200), (65536, 90)] {
        for op in ["encrypt", "decrypt"] {
            for repeat in 0..rounds {
                let mut order = variants;
                order.shuffle(&mut rng);
                for (impl_, mode) in order {
                    seed += 1;
                    schedule.push(json!({"size":size,"iterations":n,"op":op,"mode":mode,"impl":impl_,"repeat":repeat,"seed":seed}));
                }
            }
        }
    }
    let python = &args[2];
    let mut fixture = Worker::new(&[python, &script("fixtures.py")])?;
    let inputs: Vec<Value> = schedule
        .iter()
        .map(|r| fixture.query(r))
        .collect::<Result<_>>()?;
    fixture.close()?;

    let mut py = Worker::new(&[python, &script("worker.py"), &args[3]])?;
    let mut go = Worker::new(&[&args[1]])?;
    let process_status = fs::read_to_string("/proc/self/status")?;
    let cpus = process_status
        .lines()
        .find_map(|line| line.strip_prefix("Cpus_allowed_list:"))
        .ok_or("cannot verify CPU placement")?
        .trim();
    let mut groups: BTreeMap<(u64, String), BTreeMap<String, Vec<f64>>> = BTreeMap::new();
    let mut iters = BTreeMap::new();
    for req in inputs {
        let name = req["impl"].as_str().ok_or("impl")?;
        let mode = req["mode"].as_str().ok_or("mode")?;
        let size = req["size"].as_u64().ok_or("size")?;
        let op = req["op"].as_str().ok_or("op")?.to_owned();
        let t = (if name == "go" { &mut go } else { &mut py })
            .query(&req)?
            .as_f64()
            .ok_or("timing")?;
        if !t.is_finite() || t <= 0.0 {
            return Err("invalid timing".into());
        }
        let samples = groups
            .entry((size, op))
            .or_default()
            .entry(format!("{name}-{mode}"))
            .or_default();
        if samples.len() as u64 != req["repeat"].as_u64().ok_or("repeat")? {
            return Err("missed or duplicated measured batch".into());
        }
        samples.push(t);
        iters.insert(size, req["iterations"].as_u64().ok_or("iterations")?);
    }
    py.close()?;
    go.close()?;

    let mut rows = Vec::new();
    let mut results = Vec::new();
    let mut med = BTreeMap::new();
    for ((size, op), series) in groups {
        for &(name, mode) in &variants {
            let xs = series
                .get(&format!("{name}-{mode}"))
                .ok_or("missing benchmark group")?;
            if xs.len() != rounds {
                return Err("wrong number of samples".into());
            }
            med.insert(format!("{name}-{mode}"), median(xs));
            results.push(json!({"implementation":match name {"goy"=>"GoyGram (local build)","openssl"=>"OpenSSL (Python cryptography)","go"=>"Go standard library",_=>return Err("unknown backend".into())},"mode":mode,"operation":op,"bytes":size,"iterations":iters[&size],"ns_per_op":xs,"cpu":cpus,"warmups":0,"discarded_batches":0}));
        }
        rows.push(json!({"size":size,"operation":op,"iterations":iters[&size],"median_ns":med,"rows":series}));
        med.clear();
    }
    let all = json!({"cpu":cpus,"rounds":rounds,"warmups":0,"discarded_batches":0,"scheduler":"Rust","cryptography":"51.0.1","rows":rows,"results":results});
    println!("{all}");
    Ok(())
}
