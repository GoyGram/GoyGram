import os
import tempfile
import unittest
from contextlib import chdir
from pathlib import Path
from unittest.mock import AsyncMock, patch

from goygram import GoyGram, Session
from goygram import security


class SessionImportRegressions(unittest.IsolatedAsyncioTestCase):
    def token(self):
        with patch.dict(os.environ, {"GOYGRAM_VAULT_KEY": "YWFhYWFhYWFhYWFhYWFhYWFhYWFhYWFhYWFhYWFhYWE="}):
            return Session(data={"auth_key": "bb" * 256, "server_salt": "11" * 8, "user": {"id": 42}}).export_string()

    def test_anonymous_and_explicit_import_persistence(self):
        with patch.dict(os.environ, {"GOYGRAM_VAULT_KEY": "YWFhYWFhYWFhYWFhYWFhYWFhYWFhYWFhYWFhYWFhYWE="}):
            token = self.token()
            anonymous = Session.from_string(token)
            self.assertIsNone(anonymous.path)
            self.assertFalse(anonymous.persist)
            self.assertEqual(anonymous.auth_key, b"\xbb" * 256)
            self.assertEqual(Session.from_string(token, "team").path, Path("team.vault"))
            self.assertIsNone(Session.from_string(token, "team", persist=False).path)
            self.assertEqual(Session.from_string(token, persist=True).path, Path("default.vault"))

    def test_export_without_explicit_key_warns_machine_bound(self):
        with patch.dict(os.environ, {"GOYGRAM_VAULT_KEY": ""}), self.assertLogs("goygram.security", level="WARNING") as logs:
            token = Session(data={"user": {"id": 42}}).export_string()
            self.assertEqual(Session.from_string(token).self_id, 42)
        self.assertIn("machine-derived", logs.output[0])
        self.assertIn("GOYGRAM_VAULT_KEY", logs.output[0])

    async def test_client_bootstrap_import_never_prefers_default_files(self):
        with tempfile.TemporaryDirectory() as tmp, chdir(tmp), patch.dict(
            os.environ, {"GOYGRAM_VAULT_KEY": "YWFhYWFhYWFhYWFhYWFhYWFhYWFhYWFhYWFhYWFhYWE="}
        ):
            Session(data={"auth_key": "aa" * 256, "user": {"id": 1}}).save()
            old_vault = Path("default.vault").read_bytes()
            Path("default.session").write_bytes(b"untouched")
            with patch.object(security, "_read_vault", side_effect=AssertionError("disk vault read")), patch.object(
                security, "_write_vault", side_effect=AssertionError("disk vault write")
            ), patch("goygram.schema_manager.init_schema", return_value=237):
                app = GoyGram(mt_host="127.0.0.1", mt_port=1, session=self.token())
                assert app.core.mt is not None
                self.assertIsNone(app.core.session.path)
                self.assertIsNone(app.core.mt.cursor_path)
                self.assertEqual(app.core.mt.auth_key, b"\xbb" * 256)
                with patch.object(app.core.mt, "ensure_auth_key", new_callable=AsyncMock):
                    self.assertEqual(await security.bootstrap_session(app.core, session=app.core.session), {"source": "session"})
                self.assertEqual(app.core.self_id, 42)
                await app.core._entity_cache_flush(final=True)
            self.assertEqual(Path("default.vault").read_bytes(), old_vault)
            self.assertEqual(Path("default.session").read_bytes(), b"untouched")


    async def test_explicit_named_import_persists_after_bootstrap(self):
        with tempfile.TemporaryDirectory() as tmp, chdir(tmp), patch.dict(
            os.environ, {"GOYGRAM_VAULT_KEY": "YWFhYWFhYWFhYWFhYWFhYWFhYWFhYWFhYWFhYWFhYWE="}
        ), patch("goygram.schema_manager.init_schema", return_value=237):
            app = GoyGram(mt_host="127.0.0.1", mt_port=1, session=self.token(), session_name="team")
            self.assertEqual(app.core.session.path, Path("team.vault"))
            with patch.object(app.core.mt, "ensure_auth_key", new_callable=AsyncMock):
                self.assertEqual(await security.bootstrap_session(app.core, session=app.core.session), {"source": "session"})
            self.assertEqual(Session.load("team.vault").self_id, 42)
            self.assertFalse(Path("default.vault").exists())
