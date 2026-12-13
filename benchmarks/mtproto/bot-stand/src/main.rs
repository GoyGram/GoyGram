use axum::{
    Router,
    body::{Body, to_bytes},
    extract::{FromRequest, Multipart, Path as RoutePath, State as RouteState},
    http::{Method, Request, StatusCode, header::CONTENT_TYPE},
    response::{IntoResponse, Response},
    routing::any,
};
use serde::{Deserialize, Serialize};
use serde_json::{Map, Value, json};
use std::{
    env, fs,
    io::{self, Write},
    path::PathBuf,
    process::Stdio,
    sync::{
        Arc, Mutex,
        atomic::{AtomicUsize, Ordering},
    },
    time::Duration,
};
use tokio::{
    io::AsyncWriteExt,
    net::TcpListener,
    process::Command,
    time::{sleep, timeout},
};

const TOKEN: &str = "12345:local-test-only";
const STANDARD_TOKEN: &str = "12345:00000000000000000000000000000000000";
const TEXT: &str = "Réponse 🔔 à l’utilisateur";
type Failed = Box<dyn std::error::Error + Send + Sync>;

#[derive(Clone)]
struct Case {
    name: String,
    method: &'static str,
    params: Value,
    result: Value,
}

fn assemble_cases() -> Vec<Case> {
    let chat = json!({"id":42,"type":"private","first_name":"Bench"});
    let user = json!({"id":12345,"is_bot":true,"first_name":"Bench","username":"bench_bot"});
    let keyboard = json!({"inline_keyboard":[[{"text":"Next","callback_data":"next"},{"text":"Help","url":"https://example.org/"}]]});
    let message =
        |text: &str| json!({"message_id":73,"date":1700000000,"chat":chat,"from":user,"text":text});
    let mut me = user.clone();
    for flag in [
        "can_join_groups",
        "can_read_all_group_messages",
        "supports_guest_queries",
        "supports_inline_queries",
        "needs_inline_query_location",
        "can_connect_to_business",
        "has_main_web_app",
        "has_topics_enabled",
        "allows_users_to_create_topics",
        "has_topic_sidebar",
        "can_manage_bots",
        "supports_join_request_queries",
    ] {
        me[flag] = json!(false);
    }
    let mut edit = message(TEXT);
    edit["reply_markup"] = keyboard.clone();
    let mut html = edit.clone();
    html["entities"] = json!([{"type":"bold","offset":0,"length":TEXT.encode_utf16().count()}]);
    let mut full_chat = chat.clone();
    full_chat["accent_color_id"] = json!(0);
    full_chat["max_reaction_count"] = json!(1);
    full_chat["accepted_gift_types"] = json!({"unlimited_gifts":false,"limited_gifts":false,"unique_gifts":false,"premium_subscription":false,"gifts_from_channels":false});
    let long = "status ".repeat(512);
    let make = |name: &str, method, params, result| Case {
        name: name.into(),
        method,
        params,
        result,
    };
    let mut result = vec![
        make("get-me", "getMe", json!({}), me),
        make(
            "send-ascii",
            "sendMessage",
            json!({"chat_id":42,"text":"Hello!"}),
            message("Hello!"),
        ),
        make(
            "send-unicode",
            "sendMessage",
            json!({"chat_id":42,"text":TEXT}),
            message(TEXT),
        ),
        make(
            "send-long",
            "sendMessage",
            json!({"chat_id":42,"text":long}),
            message(&long),
        ),
        make(
            "send-html-keyboard",
            "sendMessage",
            json!({"chat_id":42,"text":format!("<b>{TEXT}</b>"),"parse_mode":"HTML","reply_markup":keyboard}),
            html,
        ),
        make(
            "edit-keyboard",
            "editMessageReplyMarkup",
            json!({"chat_id":42,"message_id":73,"reply_markup":keyboard}),
            edit,
        ),
        make(
            "answer-callback",
            "answerCallbackQuery",
            json!({"callback_query_id":"test","text":"Saved"}),
            json!(true),
        ),
        make("get-chat", "getChat", json!({"chat_id":42}), full_chat),
        make(
            "delete",
            "deleteMessage",
            json!({"chat_id":42,"message_id":73}),
            json!(true),
        ),
    ];
    for n in [1, 10, 50, 100] {
        let updates: Vec<_> = (0..n)
            .map(|i| json!({"update_id":481+i,"message":message(TEXT)}))
            .collect();
        result.push(make(
            &format!("updates-{n}"),
            "getUpdates",
            json!({"limit":n,"timeout":0}),
            json!(updates),
        ));
    }
    result
}

fn verify_subset(actual: &Value, expected: &Value, at: &str) -> Result<(), String> {
    match expected {
        Value::Object(expected) => {
            for (key, value) in expected {
                let field = format!("{at}.{key}");
                verify_subset(
                    actual.get(key).ok_or_else(|| format!("missing {field}"))?,
                    value,
                    &field,
                )?;
            }
            Ok(())
        }
        Value::Array(expected) => {
            let Some(actual) = actual.as_array() else {
                return Err(format!("{at}: not an array"));
            };
            if actual.len() != expected.len() {
                return Err(format!("{at}: incorrect array length"));
            }
            for (i, (a, e)) in actual.iter().zip(expected).enumerate() {
                verify_subset(a, e, &format!("{at}[{i}]"))?;
            }
            Ok(())
        }
        expected if actual == expected => Ok(()),
        _ => Err(format!("{at}: expected {expected}, got {actual}")),
    }
}

struct Experiment {
    case: Case,
    token: &'static str,
    delay: u64,
    body: Vec<u8>,
    accepted: AtomicUsize,
    error: Mutex<Option<String>>,
}
type State = Arc<Mutex<Option<Arc<Experiment>>>>;

async fn request_params(req: Request<Body>) -> Result<Map<String, Value>, String> {
    let content_type = req
        .headers()
        .get(CONTENT_TYPE)
        .and_then(|h| h.to_str().ok())
        .unwrap_or("")
        .to_owned();
    if req.method() != Method::GET && req.method() != Method::POST {
        return Err("unexpected HTTP method".into());
    }
    let mut fields: Map<String, Value> =
        form_urlencoded::parse(req.uri().query().unwrap_or("").as_bytes())
            .map(|(k, v)| (k.into_owned(), json!(v)))
            .collect();
    if req.method() == Method::GET && content_type.is_empty() {
        return Ok(fields);
    }
    if content_type.starts_with("multipart/form-data") {
        let mut form = Multipart::from_request(req, &())
            .await
            .map_err(|e| e.to_string())?;
        while let Some(field) = form.next_field().await.map_err(|e| e.to_string())? {
            let key = field.name().ok_or("unnamed field")?.to_owned();
            fields.insert(key, json!(field.text().await.map_err(|e| e.to_string())?));
        }
        return Ok(fields);
    }
    let body = to_bytes(req.into_body(), 2 * 1024 * 1024)
        .await
        .map_err(|e| e.to_string())?;
    if content_type.starts_with("application/json") {
        let values = serde_json::from_slice::<Option<Map<String, Value>>>(&body)
            .map_err(|e| e.to_string())?
            .unwrap_or_default();
        fields.extend(values);
    } else {
        fields.extend(form_urlencoded::parse(&body).map(|(k, v)| (k.into_owned(), json!(v))));
    }
    Ok(fields)
}

async fn check_request(
    sample: &Experiment,
    token: String,
    method: String,
    req: Request<Body>,
) -> Result<Response, String> {
    if token != format!("bot{}", sample.token) || !method.eq_ignore_ascii_case(sample.case.method) {
        return Err(format!(
            "expected Bot API method {}, got {method}",
            sample.case.method
        ));
    }
    let mut got = request_params(req).await?;
    if sample.case.method == "getUpdates" {
        got.entry("limit").or_insert(json!(100));
        got.entry("timeout").or_insert(json!(0));
    }
    for (key, value) in sample.case.params.as_object().unwrap() {
        let actual = got
            .get_mut(key)
            .ok_or_else(|| format!("request missing {key}"))?;
        if let Some(text) = actual.as_str() {
            if value.is_object() || value.is_number() {
                *actual = serde_json::from_str(text).map_err(|e| format!("{key}: {e}"))?;
            }
        }
        verify_subset(actual, value, key)?;
    }
    sample.accepted.fetch_add(1, Ordering::Relaxed);
    if sample.delay != 0 {
        sleep(Duration::from_millis(sample.delay)).await;
    }
    Ok(([(CONTENT_TYPE, "application/json")], sample.body.clone()).into_response())
}

async fn handle(
    RouteState(state): RouteState<State>,
    RoutePath((token, method)): RoutePath<(String, String)>,
    req: Request<Body>,
) -> Response {
    let sample = state.lock().unwrap().clone();
    let Some(sample) = sample else {
        return (StatusCode::BAD_REQUEST, "no sample is active").into_response();
    };
    match check_request(&sample, token, method, req).await {
        Ok(response) => response,
        Err(message) => {
            sample.error.lock().unwrap().get_or_insert(message.clone());
            (StatusCode::BAD_REQUEST, message).into_response()
        }
    }
}

#[derive(Deserialize)]
struct Adapter {
    name: String,
    command: Vec<String>,
    #[serde(default)]
    version: Option<String>,
    #[serde(default)]
    cases: Vec<String>,
    #[serde(default)]
    max_concurrency: Option<usize>,
    #[serde(default)]
    omit_response_paths: Vec<String>,
    #[serde(default)]
    env: std::collections::BTreeMap<String, String>,
}

#[derive(Deserialize)]
struct Config {
    adapters: Vec<Adapter>,
    output: PathBuf,
    #[serde(default)]
    standard_token: bool,
    #[serde(default = "default_repeats")]
    repeats: usize,
    #[serde(default = "default_requests")]
    requests: usize,
    #[serde(default)]
    cases: Vec<String>,
    #[serde(default)]
    limit: Option<usize>,
    #[serde(default)]
    resume: bool,
}
fn default_repeats() -> usize {
    5
}
fn default_requests() -> usize {
    30
}

#[derive(Serialize, Deserialize)]
struct Row {
    case: String,
    client: String,
    version: String,
    repeat: usize,
    elapsed_ns: u64,
    latencies_ns: Vec<u64>,
    response_bytes: usize,
}

fn remove_key(value: &mut Value, path: &str) -> Result<(), Failed> {
    if let Some((head, tail)) = path.split_once('.') {
        remove_key(value.get_mut(head).ok_or("invalid exclusion path")?, tail)
    } else if value
        .as_object_mut()
        .ok_or("exclusion path is not an object")?
        .remove(path)
        .is_some()
    {
        Ok(())
    } else {
        Err("exclusion path not present in fixture".into())
    }
}

async fn run_sample(
    state: &State,
    base: &str,
    token: &'static str,
    case: &Case,
    concurrency: usize,
    delay: u64,
    count: usize,
    adapter: &Adapter,
    repeat: usize,
) -> Result<Row, Failed> {
    let body = serde_json::to_vec(&json!({"ok":true,"result":case.result}))?;
    let response_bytes = body.len();
    let sample = Arc::new(Experiment {
        case: case.clone(),
        token,
        delay,
        body,
        accepted: AtomicUsize::new(0),
        error: Mutex::new(None),
    });
    *state.lock().unwrap() = Some(sample.clone());
    let (program, args) = adapter
        .command
        .split_first()
        .ok_or("empty adapter command")?;
    let mut child = Command::new(program)
        .args(args)
        .arg(base)
        .envs(&adapter.env)
        .env("BOT_BENCH_TOKEN", token)
        .env("NO_PROXY", "127.0.0.1,localhost")
        .env("no_proxy", "127.0.0.1,localhost")
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::inherit())
        .kill_on_drop(true)
        .spawn()?;
    let mut stdin = child.stdin.take().ok_or("missing adapter stdin")?;
    let mut input = serde_json::to_vec(
        &json!({"method":case.method,"params":case.params,"requests":count,"concurrency":concurrency}),
    )?;
    input.push(b'\n');
    stdin.write_all(&input).await?;
    stdin.shutdown().await?;
    drop(stdin);
    let output = timeout(Duration::from_secs(120), child.wait_with_output()).await??;
    *state.lock().unwrap() = None;
    if let Some(msg) = sample.error.lock().unwrap().as_ref() {
        return Err(format!("invalid wire request: {msg}").into());
    }
    if !output.status.success() {
        return Err(format!("adapter exited with {}", output.status).into());
    }
    let value: Value = serde_json::from_slice(&output.stdout)?;
    if let Some(error) = value.get("error") {
        return Err(format!("adapter reported {error}").into());
    }
    let mut expected = case.result.clone();
    for omit in &adapter.omit_response_paths {
        if let Some((name, path)) = omit.split_once(':') {
            if name == case.name {
                remove_key(&mut expected, path)?;
            }
        } else {
            return Err("use case:field.path for an omission".into());
        }
    }
    verify_subset(
        value.get("result").ok_or("missing returned result")?,
        &expected,
        "result",
    )?;
    let accepted = sample.accepted.load(Ordering::Relaxed);
    if accepted != count {
        return Err(format!("expected {count} accepted requests, got {accepted}").into());
    }
    let latencies_ns: Vec<u64> = serde_json::from_value(
        value
            .get("latencies_ns")
            .ok_or("missing measured calls")?
            .clone(),
    )?;
    if latencies_ns.len() != count || latencies_ns.contains(&0) {
        return Err("invalid measured call count or duration".into());
    }
    let elapsed_ns = value
        .get("elapsed_ns")
        .and_then(Value::as_u64)
        .filter(|x| *x > 0)
        .ok_or("invalid elapsed time")?;
    if latencies_ns.iter().any(|&n| n > elapsed_ns) {
        return Err("invalid individual latency exceeds batch".into());
    }
    let version = value
        .get("version")
        .and_then(Value::as_str)
        .ok_or("missing version")?;
    if adapter
        .version
        .as_deref()
        .is_some_and(|expected| expected != version)
    {
        return Err(format!("expected SDK version {:?}, got {version}", adapter.version).into());
    }
    Ok(Row {
        case: format!("{}/c{concurrency}/{delay}ms", case.name),
        client: adapter.name.clone(),
        version: version.into(),
        repeat,
        elapsed_ns,
        latencies_ns,
        response_bytes,
    })
}

async fn run(config: Config) -> Result<(), Failed> {
    if config.adapters.is_empty()
        || config.requests == 0
        || config.repeats == 0
        || config.limit == Some(0)
    {
        return Err(
            "at least one adapter and positive requests, repeats and limit required".into(),
        );
    }
    let mut unique = std::collections::HashSet::new();
    if config.adapters.iter().any(|a| !unique.insert(&a.name)) {
        return Err("duplicate adapter name".into());
    }
    let state: State = Default::default();
    let service = Router::new()
        .route("/{token}/{method}", any(handle))
        .with_state(state.clone());
    let listener = TcpListener::bind(("127.0.0.1", 0)).await?;
    let base = format!("http://{}", listener.local_addr()?);
    let _server = tokio::spawn(async move {
        axum::serve(listener, service).await.unwrap();
    });
    let cases = assemble_cases();
    let mut matrix: Vec<_> = cases.iter().map(|c| (c, 1, 0)).collect();
    for name in [
        "send-unicode",
        "send-html-keyboard",
        "updates-50",
        "answer-callback",
    ] {
        let c = cases.iter().find(|c| c.name == name).unwrap();
        for (concurrency, delay) in [(1, 20), (8, 0), (8, 20), (20, 20)] {
            matrix.push((c, concurrency, delay));
        }
    }
    let mut rows: Vec<Row> = if config.resume && config.output.exists() {
        serde_json::from_slice(&fs::read(&config.output)?)?
    } else {
        Vec::new()
    };
    for (i, (case, concurrency, delay)) in matrix
        .into_iter()
        .take(config.limit.unwrap_or(usize::MAX))
        .enumerate()
    {
        if !config.cases.is_empty() && !config.cases.contains(&case.name) {
            continue;
        }
        let active: Vec<_> = config
            .adapters
            .iter()
            .filter(|a| a.max_concurrency.is_none_or(|max| concurrency <= max))
            .filter(|a| a.cases.is_empty() || a.cases.contains(&case.name))
            .collect();
        if active.is_empty() {
            return Err(format!("no adapter for {}", case.name).into());
        }
        let id = format!("{}/c{concurrency}/{delay}ms", case.name);
        let existing: Vec<_> = rows.iter().filter(|r| r.case == id).collect();
        if !existing.is_empty() {
            if existing.len() != config.repeats * active.len()
                || existing
                    .iter()
                    .any(|r| r.latencies_ns.len() != config.requests || r.repeat >= config.repeats)
                || active.iter().any(|a| {
                    (0..config.repeats).any(|j| {
                        existing
                            .iter()
                            .filter(|r| {
                                r.client == a.name
                                    && r.repeat == j
                                    && a.version.as_ref().is_none_or(|v| v == &r.version)
                            })
                            .count()
                            != 1
                    })
                })
            {
                return Err(
                    format!("existing checkpoint does not match configuration for {id}").into(),
                );
            }
            continue;
        }
        for repeat in 0..config.repeats {
            let mut order = active.clone();
            order.rotate_left((i + repeat) % active.len());
            if (repeat / active.len()) % 2 == 1 {
                order.reverse();
            }
            for adapter in order {
                let row = run_sample(
                    &state,
                    &base,
                    if config.standard_token {
                        STANDARD_TOKEN
                    } else {
                        TOKEN
                    },
                    case,
                    concurrency,
                    delay,
                    config.requests,
                    adapter,
                    repeat,
                )
                .await
                .map_err(|e| format!("{id}, {}: {e}", adapter.name))?;
                rows.push(row);
            }
        }
        let tmp = config.output.with_extension("tmp");
        let mut output = fs::File::create(&tmp)?;
        serde_json::to_writer(&mut output, &rows)?;
        output.write_all(b"\n")?;
        fs::rename(tmp, &config.output)?;
        println!("{id}");
    }
    io::stdout().flush()?;
    Ok(())
}

#[tokio::main(flavor = "current_thread")]
async fn main() -> Result<(), Failed> {
    let config = env::args_os()
        .nth(1)
        .ok_or("usage: goygram-bench-bot-api CONFIG.json")?;
    run(serde_json::from_slice(&fs::read(config)?)?).await
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn matching_compares_every_expected_field() {
        assert!(verify_subset(&json!({"a":[1],"b":2}), &json!({"a":[1]}), "result").is_ok());
        assert!(verify_subset(&json!({"a":[1,2]}), &json!({"a":[1]}), "result").is_err());
        assert!(verify_subset(&json!({"a":[2]}), &json!({"a":[1]}), "result").is_err());
    }

    #[test]
    fn verifies_utf16_offsets() {
        let cases = assemble_cases();
        assert_eq!(cases.len(), 13);
        let html = cases
            .iter()
            .find(|case| case.name == "send-html-keyboard")
            .unwrap();
        assert_eq!(
            html.result["entities"][0]["length"],
            json!(TEXT.encode_utf16().count())
        );
    }
}
