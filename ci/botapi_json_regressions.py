import json
import random
import tempfile
from pathlib import Path
from unittest.mock import patch

from aiohttp import web
import unittest

from goygram.ext import _botapi_decode_json as botapi_decode_json
from goygram.transports.botapi import BotNet


class BotJsonTests(unittest.TestCase):
    def encode(self, value):
        return json.dumps({"result": value, "padding": "A" * 5000}, ensure_ascii=True).encode()

    def test_native_and_stdlib_results_are_identical(self):
        rng = random.Random(3890)
        choices = [0, False, None, -1234, 1 << 54, -1.25, 2e40, 1e-250, "", "α🐝\r\t", "quote\"\\", {"nested": [1, 2, True]}]
        for _ in range(100):
            value = {f"key:{i}": [rng.choice(choices) for _ in range(15)] for i in range(4)}
            body = self.encode(value)
            actual = botapi_decode_json(body)
            self.assertEqual(actual, json.loads(body))
            self.assertIs(type(actual), dict)
            self.assertEqual(list(actual["result"]), list(value))

    def test_small_bot_responses_use_native_decoder(self):
        for value in (
            {"ok": True, "result": {"id": 1, "username": "goy_test", "is_bot": True}},
            {"ok": True, "result": {"message_id": 12, "text": "Éclair 🐝", "entities": [{"offset": 0, "length": 6}]}},
        ):
            with self.subTest(value=value):
                body = json.dumps(value, ensure_ascii=False).encode()
                self.assertLess(len(body), 4096)
                self.assertEqual(botapi_decode_json(body), value)
        self.assertIsNone(botapi_decode_json(b'{"result":01}'))

    def test_native_float_bits_and_integer_types_match_python(self):
        numbers = (
            b"1.25", b"1.0", b"0.0", b"-0.0", b"-0e4", b"0.1", b"1e+2", b"1E-2",
            b"-90.123456789", b"49.99999999999999", b"5e-324", b"-1e-999",
            b"2.2250738585072014e-308", b"1.7976931348623157e308", b"1e309", b"-1e309",
            b"123456789012345678901234567890.125", b"-123456789012345678901234567890e-30",
            b"9007199254740993", b"-0",
        )
        raw = b'{"result":[' + b",".join(numbers) + b"]}"
        for padding in (b"", b" " * 4096):
            actual = botapi_decode_json(raw + padding)
            self.assertIsNotNone(actual)
            expected = json.loads(raw)["result"]
            for index, (value, reference) in enumerate(zip(actual["result"], expected, strict=True)):
                with self.subTest(token=numbers[index]):
                    self.assertIs(type(value), type(reference))
                    self.assertEqual(value.hex() if type(value) is float else value,
                                     reference.hex() if type(reference) is float else reference)

    def test_python_specific_values_keep_fallback(self):
        for value in (1 << 63, 1 << 100, float("inf"), float("nan"), "\udc80"):
            self.assertIsNone(botapi_decode_json(self.encode(value)))

    def test_rejected_payloads_do_not_become_results(self):
        invalid = [
            b"\xff", b"[] invalid", b'{"a": true,}', b'{"a": "no close}', b'{"a": 01}',
            b'{"a": 1.}', b'{"a": +1.0}', b'{"a": 1e+}', b'{"a": 01.2}',
        ]
        for value in invalid:
            with self.subTest(value=value):
                self.assertIsNone(botapi_decode_json(value + b" " * 4096))

    def test_duplicate_keys_last_wins_and_keeps_first_slot(self):
        b = b'{"a":1,"z":42,"a":2}' + b" " * 4096
        actual = botapi_decode_json(b)
        self.assertEqual(actual, json.loads(b))
        self.assertEqual(list(actual), ["a", "z"])

class BotJsonHTTPTests(unittest.IsolatedAsyncioTestCase):
    async def test_float_bot_response_does_not_use_python_fallback(self):
        async def reply(_request):
            return web.json_response({"ok": True, "result": {"location": {"latitude": -0.0, "longitude": 37.6173}}})

        service = web.Application()
        service.router.add_post("/botfake/sendLocation", reply)
        runner = web.AppRunner(service, access_log=None)
        await runner.setup()
        self.addAsyncCleanup(runner.cleanup)
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        with tempfile.TemporaryDirectory() as directory:
            bot = BotNet("fake", None, base=f"http://127.0.0.1:{runner.addresses[0][1]}",
                         trust_env=False, offset_path=Path(directory) / "offset")
            try:
                with patch("aiohttp.ClientResponse.json", side_effect=AssertionError("unexpected Python JSON fallback")):
                    result = await bot.req("sendLocation")
            finally:
                await bot.close()
        self.assertEqual(result["location"]["longitude"], 37.6173)
        self.assertEqual(result["location"]["latitude"].hex(), "-0x0.0p+0")

    async def test_canonical_and_alternate_encodings_preserve_results(self):
        samples = {
            "getUpdates": ({"id": 123, "label": "🥷"}, "utf-8", "application/json"),
            "getExplicitUtf8": ({"id": 789, "label": "café🥷"}, "utf-8", "application/json; charset=UTF-8"),
            "getUtf8Bom": ({"id": 456, "label": "🥷"}, "utf-8-sig", "application/json; charset=utf-8-sig"),
            "getLegacy": ({"id": 124, "label": "café"}, "iso-8859-1", "application/json; charset=iso-8859-1"),
            "getFallback": ({"id": 1 << 100, "latitude": 1.25}, "utf-8", "application/json"),
        }

        async def reply(request):
            value, encoding, mime = samples[request.match_info["method"]]
            body = json.dumps({"ok": True, "result": value}, ensure_ascii=False)
            if request.match_info["method"] == "getUpdates":
                body += " " * 5000
            return web.Response(body=body.encode(encoding), headers={"Content-Type": mime})

        app = web.Application()
        app.router.add_post("/botfake/{method}", reply)
        runner = web.AppRunner(app, access_log=None)
        await runner.setup()
        self.addAsyncCleanup(runner.cleanup)
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        base = f"http://127.0.0.1:{runner.addresses[0][1]}"
        with tempfile.TemporaryDirectory() as root:
            bot = BotNet("fake", None, base=base, trust_env=False, offset_path=Path(root) / "offset")
            try:
                with patch("goygram.transports.botapi._botapi_decode_json", wraps=botapi_decode_json) as decoder:
                    for name, (value, _, _) in samples.items():
                        self.assertEqual(await bot.req(name), value)
                self.assertEqual(decoder.call_count, 3)
            finally:
                await bot.close()


if __name__ == "__main__":
    unittest.main()
