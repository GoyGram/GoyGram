import argparse
import asyncio
import importlib.metadata as metadata
import json
import logging
import os
import random

import time
from contextlib import AsyncExitStack
from pathlib import Path
from tempfile import TemporaryDirectory

from aiohttp import web

TOKEN = "12345:local-test-only"
CHAT = {"id": 42, "type": "private", "first_name": "Bench"}
USER = {"id": 12345, "is_bot": True, "first_name": "Bench", "username": "bench_bot"}
TEXT = "Réponse 🔔 à l’utilisateur"
KEYBOARD = {"inline_keyboard": [[{"text": "Next", "callback_data": "next"}, {"text": "Help", "url": "https://example.org/"}]]}
MSG = {"message_id": 73, "date": 1700000000, "chat": CHAT, "from": USER, "text": TEXT}
UPDATE = {"update_id": 481, "message": MSG}
LIBS = {"GoyGram": "goygram", "aiogram": "aiogram", "python-telegram-bot": "python-telegram-bot"}
CASES = {
    "get-me": ("getMe", {}, USER | {field: False for field in ("can_join_groups", "can_read_all_group_messages", "supports_guest_queries", "supports_inline_queries", "needs_inline_query_location", "can_connect_to_business", "has_main_web_app", "has_topics_enabled", "allows_users_to_create_topics", "has_topic_sidebar", "can_manage_bots", "supports_join_request_queries")}),
    "send-ascii": ("sendMessage", {"chat_id": 42, "text": "Hello!"}, dict(MSG, text="Hello!")),
    "send-unicode": ("sendMessage", {"chat_id": 42, "text": TEXT}, MSG),
    "send-long": ("sendMessage", {"chat_id": 42, "text": "status " * 512}, dict(MSG, text="status " * 512)),
    "send-html-keyboard": ("sendMessage", {"chat_id": 42, "text": "<b>" + TEXT + "</b>", "parse_mode": "HTML", "reply_markup": KEYBOARD}, dict(MSG, reply_markup=KEYBOARD, entities=[{"type": "bold", "offset": 0, "length": len(TEXT.encode("utf-16-le")) // 2}])),
    "edit-keyboard": ("editMessageReplyMarkup", {"chat_id": 42, "message_id": 73, "reply_markup": KEYBOARD}, dict(MSG, reply_markup=KEYBOARD)),
    "answer-callback": ("answerCallbackQuery", {"callback_query_id": "test", "text": "Saved"}, True),
    "get-chat": ("getChat", {"chat_id": 42}, dict(CHAT, accent_color_id=0, max_reaction_count=1, accepted_gift_types=dict(unlimited_gifts=False, limited_gifts=False, unique_gifts=False, premium_subscription=False, gifts_from_channels=False))),
    "delete": ("deleteMessage", {"chat_id": 42, "message_id": 73}, True),
    **{f"updates-{n}": ("getUpdates", {"limit": n, "timeout": 0}, [dict(UPDATE, update_id=481 + i) for i in range(n)]) for n in (1, 10, 50, 100)},
}
MATRIX = [(f"{name}/c1/0ms", name, 1, 0) for name in CASES] + [
    (f"{name}/c{concurrency}/{delay}ms", name, concurrency, delay)
    for name in ("send-unicode", "send-html-keyboard", "updates-50", "answer-callback")
    for concurrency, delay in ((1, 20), (8, 0), (8, 20), (20, 20))
]


def expected_value(value):
    if hasattr(value, "model_dump"):
        value = value.model_dump(by_alias=True, exclude_none=True)
    elif hasattr(value, "to_dict"):
        value = value.to_dict()
    if isinstance(value, (tuple, list)):
        return [expected_value(item) for item in value]
    return value


def verify_subset(actual, expected):
    if isinstance(expected, dict):
        for key, value in expected.items():
            value_actual = actual[key]
            if key == "date" and hasattr(value_actual, "timestamp"):
                value_actual = int(value_actual.timestamp())
            verify_subset(value_actual, value)
    elif isinstance(expected, list):
        assert len(actual) == len(expected)
        for item, wanted in zip(actual, expected):
            verify_subset(item, wanted)
    else:
        if hasattr(actual, "value"):
            actual = actual.value
        assert actual == expected, (actual, expected)


async def adapter(name, base, stack):
    if name == "GoyGram":
        from goygram.transports.botapi import BotNet

        temp = stack.enter_context(TemporaryDirectory())
        bot = BotNet(TOKEN, None, base=base, offset_path=Path(temp) / "offset")
        await bot.boot()
        stack.push_async_callback(bot.sess.close)
        return bot.req
    if name == "aiogram":
        from aiogram import Bot, methods, types
        from aiogram.client.session.aiohttp import AiohttpSession
        from aiogram.client.telegram import TelegramAPIServer

        session = AiohttpSession(api=TelegramAPIServer.from_base(base))
        stack.push_async_callback(session.close)
        bot = Bot(TOKEN, session=session)

        async def call(method, params):
            args = dict(params)
            if "reply_markup" in args:
                args["reply_markup"] = types.InlineKeyboardMarkup.model_validate(args["reply_markup"])
            return await bot(getattr(methods, method[0].upper() + method[1:])(**args))

        return call

    from telegram import Bot, InlineKeyboardMarkup
    from telegram.request import HTTPXRequest

    regular = HTTPXRequest(connection_pool_size=64, httpx_kwargs={"trust_env": False})
    updates = HTTPXRequest(connection_pool_size=64, httpx_kwargs={"trust_env": False})
    stack.push_async_callback(regular.shutdown)
    stack.push_async_callback(updates.shutdown)
    bot = Bot(TOKEN, base_url=base + "/bot", request=regular, get_updates_request=updates)
    methods = {
        "getMe": bot.get_me,
        "sendMessage": bot.send_message,
        "editMessageReplyMarkup": bot.edit_message_reply_markup,
        "answerCallbackQuery": bot.answer_callback_query,
        "getChat": bot.get_chat,
        "deleteMessage": bot.delete_message,
        "getUpdates": bot.get_updates,
    }

    async def call(method, params):
        args = dict(params)
        if "reply_markup" in args:
            args["reply_markup"] = InlineKeyboardMarkup.de_json(args["reply_markup"], bot)
        return await methods[method](**args)

    return call


async def mock_server(state, stack):
    async def receive(request):
        method, params, reply = CASES[state["case"]]
        assert request.match_info["method"].lower() == method.lower()
        if request.method == "GET":
            got = dict(request.query)
        else:
            got = await request.json() if request.content_type == "application/json" else dict(await request.post())
        if method == "getUpdates":
            got.setdefault("limit", 100)
            got.setdefault("timeout", 0)
        for key, value in params.items():
            if isinstance(got[key], str) and isinstance(value, (dict, int)):
                got[key] = json.loads(got[key])
            verify_subset(got[key], value)
        state["accepted"] += 1
        if state["delay"]:
            await asyncio.sleep(state["delay"] / 1000)
        return web.Response(body=state["body"], content_type="application/json")

    app = web.Application()
    app.router.add_route("POST", f"/bot{TOKEN}/{{method}}", receive)
    app.router.add_route("GET", f"/bot{TOKEN}/{{method}}", receive)
    runner = web.AppRunner(app, access_log=None)
    await runner.setup()
    stack.push_async_callback(runner.cleanup)
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    return f"http://127.0.0.1:{runner.addresses[0][1]}"


NODE = {"grammY", "Telegraf"}

async def stop(proc):
    if proc.returncode is None:
        proc.stdin.close()
        try:
            await asyncio.wait_for(proc.wait(), 3)
        except TimeoutError:
            proc.kill()
            await proc.wait()


async def run(args):
    os.environ["NO_PROXY"] = "127.0.0.1,localhost"
    os.environ["no_proxy"] = os.environ["NO_PROXY"]
    logging.getLogger("httpx").setLevel(logging.WARNING)
    rows = json.loads(args.output.read_text()) if args.resume and args.output.exists() else []
    state = {"accepted": 0}
    rng = random.Random(528)
    async with AsyncExitStack() as stack:
        base = await mock_server(state, stack)
        external = {name: [command] for pair in args.external for name, command in [pair.split("=", 1)]}
        names = args.libs + list(external)
        for case_id, case, concurrency, delay in MATRIX[:args.limit]:
            if args.cases and case not in args.cases:
                continue
            existing = [row for row in rows if row["case"] == case_id]
            if existing:
                assert {row["client"] for row in existing} == set(names) and len(existing) == args.repeats * len(names)
                assert all(len(row["latencies_ns"]) == args.requests for row in existing)
                continue
            method, params, reply = CASES[case]
            state.update(case=case, delay=delay, body=json.dumps({"ok": True, "result": reply}, separators=(",", ":")).encode())
            for repeat in range(args.repeats):
                order = list(names)
                rng.shuffle(order)
                for name in order:
                    async with AsyncExitStack() as sample:
                        before = state["accepted"]
                        if name in NODE or name in external:
                            js = Path(__file__).resolve().parent / "mtproto" / "botapi_node.cjs"
                            command = external.get(name, ["node", str(js), name])
                            proc = await asyncio.create_subprocess_exec(*command, base, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, limit=2*1024*1024)
                            sample.push_async_callback(stop, proc)
                            proc.stdin.write(json.dumps(dict(method=method, params=params, requests=args.requests, concurrency=concurrency)).encode() + b"\n")
                            await proc.stdin.drain()
                            line = await asyncio.wait_for(proc.stdout.readline(), 120)
                            if not line:
                                raise RuntimeError(f"{name} child exited")
                            payload = json.loads(line)
                            if "error" in payload:
                                raise RuntimeError(payload["error"])
                            verify_subset(payload["result"], reply)
                            elapsed, latencies, version = (payload[key] for key in ("elapsed_ns", "latencies_ns", "version"))
                        else:
                            call = await adapter(name, base, sample)
                            work, latencies = iter(range(args.requests)), []
                            first = None

                            async def worker():
                                nonlocal first
                                for index in work:
                                    start = time.perf_counter_ns()
                                    result = await call(method, params)
                                    latencies.append(time.perf_counter_ns() - start)
                                    if index == 0:
                                        first = result

                            start = time.perf_counter_ns()
                            await asyncio.gather(*(worker() for _ in range(concurrency)))
                            elapsed = time.perf_counter_ns() - start
                            verify_subset(expected_value(first), reply)
                            version = metadata.version(LIBS[name])
                        assert state["accepted"] - before == args.requests
                        assert len(latencies) == args.requests
                        rows.append(dict(case=case_id, client=name, version=version, repeat=repeat, elapsed_ns=elapsed, latencies_ns=latencies, response_bytes=len(state["body"])))
            temp = args.output.with_suffix(".tmp")
            temp.write_text(json.dumps(rows, separators=(",", ":")) + "\n")
            temp.replace(args.output)
            print(case_id, flush=True)


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--libs", nargs="+", choices=list(LIBS) + sorted(NODE), default=list(LIBS) + sorted(NODE))
    p.add_argument("--external", action="append", default=[], help="external SDK worker as LABEL=/path/to/worker")
    p.add_argument("--cases", nargs="+", choices=CASES)
    p.add_argument("--limit", type=int, default=len(MATRIX))
    p.add_argument("--resume", action="store_true")
    p.add_argument("--repeats", type=int, default=5)
    p.add_argument("--requests", type=int, default=120)
    p.add_argument("--output", type=Path, required=True)
    a = p.parse_args()
    assert min(a.limit, a.repeats, a.requests) > 0
    asyncio.run(run(a))
