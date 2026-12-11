use futures_util::{stream, StreamExt};
use serde::{de::DeserializeOwned, Deserialize, Serialize};
use serde_json::{Value, json};
use std::{error::Error, io::{self, BufRead, Write}, time::{Duration, Instant}};
use tgbot::{api::{Client, Method}, types::{AnswerCallbackQuery, DeleteMessage,
    EditMessageReplyMarkup, GetBot, GetChat, GetUpdates, InlineKeyboardMarkup,
    InputText, ParseMode, SendMessage}};

const TOKEN: &str = "12345:local-test-only";
type Err = Box<dyn Error>;

#[derive(Deserialize)]
struct Batch {
    method: String,
    params: Value,
    requests: usize,
    concurrency: usize,
}

fn integer(p: &Value, key: &str) -> Result<i64, Err> {
    Ok(p[key].as_i64().ok_or_else(|| format!("missing integer {key}"))?)
}

fn string<'a>(p: &'a Value, key: &str) -> Result<&'a str, Err> {
    Ok(p[key].as_str().ok_or_else(|| format!("missing string {key}"))?)
}

fn markup(p: &Value) -> Result<InlineKeyboardMarkup, Err> {
    Ok(serde_json::from_value(p["reply_markup"].clone())?)
}

async fn run<M>(client: &Client, b: &Batch, method: M) -> Result<Value, Err>
where M: Method + Clone, M::Response: DeserializeOwned + Serialize + Send + 'static {
    let mut latencies = vec![0; b.requests];
    let mut result = None;
    let start = Instant::now();
    let next = (0..b.requests).map(|i| {
        let method = &method;
        async move {
            let start = Instant::now();
            let reply = client.execute(method.clone()).await?;
            let elapsed = start.elapsed().as_nanos() as u64;
            Ok::<_,tgbot::api::ExecuteError>((i, elapsed, (i == 0).then_some(reply)))
        }
    });
    let mut calls = stream::iter(next).buffer_unordered(b.concurrency);
    while let Some(reply) = calls.next().await {
        let (i, elapsed, value) = reply?;
        latencies[i] = elapsed;
        if value.is_some() { result = value; }
    }
    let elapsed = start.elapsed().as_nanos() as u64;
    Ok(json!({"result": result.ok_or("missing first result")?, "version":"0.49.0",
       "elapsed_ns":elapsed, "latencies_ns":latencies}))
}

async fn batch(client: &Client, b: Batch) -> Result<Value, Err> {
    if b.requests == 0 || b.concurrency == 0 || b.concurrency > 256 {
        return Err("invalid batch sizes".into());
    }
    let p = &b.params;
    match b.method.as_str() {
        "getMe" => {
            let mut result = run(client, &b, GetBot).await?;
            result["result"]["is_bot"] = json!(true);
            Ok(result)
        }
        "getChat" => run(client, &b, GetChat::new(integer(p,"chat_id")?)).await,
        "deleteMessage" => run(client,&b,DeleteMessage::new(integer(p,"chat_id")?,integer(p,"message_id")?)).await,
        "answerCallbackQuery" => {
            let mut call = AnswerCallbackQuery::new(string(p,"callback_query_id")?);
            if let Some(text) = p["text"].as_str() { call=call.with_text(text); }
            run(client,&b,call).await
        }
        "getUpdates" => {
            let mut call = GetUpdates::new()
                .with_limit(integer(p,"limit")?)
                .with_timeout(Duration::from_secs(u64::try_from(integer(p,"timeout")?)?));
            if let Some(offset) = p["offset"].as_i64() { call=call.with_offset(offset); }
            run(client,&b,call).await
        }
        "editMessageReplyMarkup" => run(client,&b,EditMessageReplyMarkup::for_chat_message(integer(p,"chat_id")?,integer(p,"message_id")?)
            .with_reply_markup(markup(p)?)).await,
        "sendMessage" => {
            let text = InputText::from(string(p,"text")?);
            let text = if let Some(mode) = p.get("parse_mode") {
                text.with_format(serde_json::from_value::<ParseMode>(mode.clone())?)
            } else { text };
            let mut call=SendMessage::new(integer(p,"chat_id")?,text);
            if p.get("reply_markup").is_some() { call=call.with_reply_markup(markup(p)?); }
            run(client,&b,call).await
        }
        _ => Err(format!("unsupported method {}", b.method).into()),
    }
}

#[tokio::main(flavor="current_thread")]
async fn main() -> Result<(), Err> {
    let base = std::env::args().nth(1).ok_or("missing loopback URL")?;
    let port = base.strip_prefix("http://127.0.0.1:").ok_or("expected loopback URL")?;
    if port.parse::<u16>()? == 0 || !port.bytes().all(|b| b.is_ascii_digit()) {
        return Err("invalid loopback port".into());
    }
    let token = std::env::var("BOT_BENCH_TOKEN").unwrap_or_else(|_| TOKEN.to_owned());
    if token != TOKEN && token != "12345:00000000000000000000000000000000000" {
        return Err("benchmark requires the synthetic fixture token".into());
    }
    let client = Client::new(token)?.with_host(base).with_max_retries(0);
    let stdout = io::stdout();
    let mut out = stdout.lock();
    for line in io::stdin().lock().lines() {
        let response = match serde_json::from_str::<Batch>(&line?) {
            Ok(request) => batch(&client,request).await.unwrap_or_else(|e| json!({"error":e.to_string()})),
            Err(e) => json!({"error":e.to_string()}),
        };
        serde_json::to_writer(&mut out,&response)?;
        writeln!(out)?;
        out.flush()?;
    }
    Ok(())
}
