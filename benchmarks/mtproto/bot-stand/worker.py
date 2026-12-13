import asyncio
import datetime
import importlib.metadata as metadata
import json
import os
import logging
import sys
import time
from contextlib import AsyncExitStack
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import urlparse

TOKEN = os.environ.get("BOT_BENCH_TOKEN", "12345:local-test-only")
if TOKEN not in {"12345:local-test-only", "12345:00000000000000000000000000000000000"}:
    raise SystemExit("benchmark requires a synthetic fixture token")
LIBS = {
    "GoyGram": "goygram",
    "aiogram": "aiogram",
    "python-telegram-bot": "python-telegram-bot",
    "pyTelegramBotAPI": "pytelegrambotapi",
    "telepot": "telepot",
}


def expected_value(value):
    if type(value).__module__ == "telebot.types":
        return {
            "from" if key == "from_user" else key: expected_value(item)
            for key, item in vars(value).items()
            if item is not None and not key.startswith("_")
        }
    if hasattr(value, "model_dump"):
        value = value.model_dump(by_alias=True, exclude_none=True)
    elif hasattr(value, "to_dict"):
        value = value.to_dict()
    if isinstance(value, (tuple, list)):
        return [expected_value(item) for item in value]
    return value


async def adapter(name, base, stack):
    if name == "GoyGram":
        from goygram.transports.botapi import BotNet

        temp = stack.enter_context(TemporaryDirectory())
        direct = {"trust_env": False} if os.getenv("BENCH_GOYGRAM_DIRECT") == "1" else {}
        bot = BotNet(TOKEN, None, base=base, offset_path=Path(temp) / "offset", **direct)
        await bot.boot()
        stack.push_async_callback(bot.close)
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

    if name == "pyTelegramBotAPI":
        from telebot import asyncio_helper, types
        from telebot.async_telebot import AsyncTeleBot

        asyncio_helper.API_URL = base + "/bot{0}/{1}"
        bot = AsyncTeleBot(TOKEN)
        stack.push_async_callback(bot.close_session)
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
                args["reply_markup"] = types.InlineKeyboardMarkup.de_json(args["reply_markup"])
            return await methods[method](**args)

        return call

    if name == "telepot":
        import telepot

        def local_url(request, **_):
            token, method, _, _ = request
            if token != TOKEN:
                raise ValueError("unexpected benchmark token")
            return f"{base}/bot{token}/{method}"

        telepot.api._methodurl = local_url
        bot = telepot.Bot(TOKEN)
        methods = {
            "getMe": bot.getMe,
            "sendMessage": bot.sendMessage,
            "editMessageReplyMarkup": bot.editMessageReplyMarkup,
            "answerCallbackQuery": bot.answerCallbackQuery,
            "getChat": bot.getChat,
            "deleteMessage": bot.deleteMessage,
            "getUpdates": bot.getUpdates,
        }

        async def call(method, params):
            args = dict(params)
            if method in ("editMessageReplyMarkup", "deleteMessage"):
                args["msg_identifier"] = (args.pop("chat_id"), args.pop("message_id"))
            return methods[method](**args)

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


async def main(name, base):
    host = urlparse(base)
    if host.scheme != "http" or host.hostname != "127.0.0.1" or host.port is None:
        raise SystemExit("loopback address required")
    if name not in LIBS:
        raise SystemExit("unknown SDK")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    async with AsyncExitStack() as stack:
        call = await adapter(name, base, stack)
        while line := await asyncio.to_thread(sys.stdin.readline):
            try:
                batch = json.loads(line)
                method, params = batch["method"], batch["params"]
                count, concurrency = batch["requests"], batch["concurrency"]
                assert count > 0 and concurrency > 0
                work, latencies = iter(range(count)), [0] * count
                first = None

                async def worker():
                    nonlocal first
                    for index in work:
                        t = time.perf_counter_ns()
                        result = await call(method, params)
                        latencies[index] = time.perf_counter_ns() - t
                        if index == 0:
                            first = result

                t = time.perf_counter_ns()
                await asyncio.gather(*(worker() for _ in range(concurrency)))
                elapsed = time.perf_counter_ns() - t
                print(json.dumps(dict(result=expected_value(first), version=metadata.version(LIBS[name]), elapsed_ns=elapsed, latencies_ns=latencies), default=convert), flush=True)
            except Exception as exc:
                print(json.dumps({"error": repr(exc)}), flush=True)


def convert(value):
    if isinstance(value, datetime.datetime):
        return int(value.timestamp())
    if hasattr(value, "value"):
        return value.value
    raise TypeError(type(value).__name__)


if __name__ == "__main__":
    if os.getenv("BENCH_PY_EVENT_LOOP") == "uvloop":
        import uvloop
        uvloop.run(main(*sys.argv[1:]))
    else:
        asyncio.run(main(*sys.argv[1:]))
