import os
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import get_ident
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase, TestCase
from unittest.mock import patch

from goygram import security
from goygram._security import vault as vault_storage
from goygram.session import Session


class VaultCleanupTests(TestCase):
    def test_baseexception_during_replace_removes_temporary_vault(self):
        for error in (KeyboardInterrupt, SystemExit):
            with self.subTest(error=error), TemporaryDirectory() as path:
                vault = Path(path) / "fixture.vault"
                vault.write_bytes(b"GGV3original")
                with (
                    patch.object(vault_storage, "encrypt_vault_data", return_value=b"new encrypted bytes"),
                    patch.object(vault_storage.os, "replace", side_effect=error),
                    self.assertRaises(error),
                ):
                    security._write_vault(vault, {"secret": "stub"}, "fixture")
                self.assertEqual(vault.read_bytes(), b"GGV3original")
                self.assertEqual(list(vault.parent.iterdir()), [vault])

    def test_wipe_uses_no_write_larger_than_64k(self):
        real_fdopen = os.fdopen
        real_fsync = os.fsync
        writes = []
        snapshots = []

        class Tracked:
            def __init__(self, handle):
                self._handle = handle

            def __enter__(self):
                self._handle.__enter__()
                return self

            def __exit__(self, *args):
                return self._handle.__exit__(*args)

            def __getattr__(self, name):
                return getattr(self._handle, name)

            def write(self, data):
                writes.append(len(data))
                portion = max(1, len(data) // 2)
                return self._handle.write(data[:portion])

        with TemporaryDirectory() as path:
            session = Path(path) / "fixture.session"
            original = b"\xff" * (3 * 65536 + 17)
            session.write_bytes(original)

            def sync(fd):
                snapshots.append(session.read_bytes())
                real_fsync(fd)

            with patch.object(vault_storage.os, "fdopen", side_effect=lambda *a, **kw: Tracked(real_fdopen(*a, **kw))), patch.object(vault_storage.os, "fsync", side_effect=sync):
                vault_storage.zeroize_and_remove(session)
            self.assertFalse(session.exists())
            self.assertEqual(snapshots, [bytes(len(original))])
            self.assertGreater(len(writes), 3)
            self.assertLessEqual(max(writes), 65536)

    def test_wipe_refuses_link_without_touching_target(self):
        with TemporaryDirectory() as path:
            target = Path(path) / "other"
            target.write_bytes(b"untouched")
            link = Path(path) / "fixture.session"
            try:
                link.symlink_to(target)
            except OSError:
                self.skipTest("symbolic links unavailable")
            with self.assertRaises(PermissionError):
                vault_storage.zeroize_and_remove(link)
            self.assertEqual(target.read_bytes(), b"untouched")

    def test_open_interruption_closes_file_descriptor(self):
        with TemporaryDirectory() as path:
            vault = Path(path) / "fixture.vault"
            vault.write_bytes(b"GGV3original")
            with (
                patch.object(vault_storage, "encrypt_vault_data", return_value=b"mock encrypted"),
                patch.object(vault_storage.os, "fdopen", side_effect=KeyboardInterrupt) as opening,
                self.assertRaises(KeyboardInterrupt),
            ):
                security._write_vault(vault, {}, "fixture")
            fd = opening.call_args.args[0]
            with self.assertRaises(OSError):
                os.fstat(fd)
            self.assertEqual(list(vault.parent.iterdir()), [vault])


class RetiredVaultFormatsTests(IsolatedAsyncioTestCase):
    async def test_old_vault_is_rejected_without_overwriting_or_reauthenticating(self):
        with TemporaryDirectory() as tmp:
            vault = Path(tmp) / "fixture.vault"
            old = b"GGV2" + bytes(60)
            vault.write_bytes(old)
            session = Session(path=vault, data={"fixture": 1})
            with self.assertRaisesRegex(vault_storage.UnsupportedVaultFormat, "only GGV3"):
                await security.bootstrap_session(session=session)
            with self.assertRaisesRegex(vault_storage.UnsupportedVaultFormat, "only GGV3"):
                session.save()
            self.assertEqual(vault.read_bytes(), old)


class VaultMigrationTests(IsolatedAsyncioTestCase):
    async def test_legacy_read_and_wipe_run_off_event_loop_after_encrypted_write(self):
        event_loop_thread = get_ident()
        with TemporaryDirectory() as path:
            root = Path(path)
            vault = root / "legacy.vault"
            legacy = root / "legacy.session"
            legacy.write_bytes(b"fixture")
            sidecar = root / "legacy.session-journal"
            sidecar.write_bytes(b"journal fixture")
            session = SimpleNamespace(path=vault, name=str(root / "legacy"), data={})
            calls = []
            payload = {"auth_key": "fixture"}
            wipe = security._wipe_migrated_session

            def read(file):
                self.assertEqual(file, legacy)
                calls.append(("read", get_ident()))
                return payload

            def write(file, data, name):
                self.assertEqual((file, data, name), (vault, payload, session.name))
                calls.append(("write", get_ident()))

            def remove(file):
                self.assertEqual(file, legacy)
                calls.append(("wipe", get_ident()))
                wipe(file)

            with (
                patch.object(security, "_read_legacy_session_db", side_effect=read),
                patch.object(security, "_write_vault", side_effect=write),
                patch.object(security, "_wipe_migrated_session", side_effect=remove),
            ):
                result = await security.bootstrap_session(session=session)

            self.assertEqual(result, {"source": "session_migrated"})
            self.assertEqual(session.data, payload)
            self.assertEqual([label for label, thread in calls], ["read", "write", "wipe"])
            self.assertTrue(all(thread != event_loop_thread for label, thread in calls))
            self.assertFalse(legacy.exists())
            self.assertFalse(sidecar.exists())

    async def test_wipe_failure_does_not_discard_committed_migration(self):
        with TemporaryDirectory() as path:
            root = Path(path)
            vault = root / "legacy.vault"
            (root / "legacy.session").write_bytes(b"fixture")
            session = SimpleNamespace(path=vault, name=str(root / "legacy"), data={})
            payload = {"auth_key": "fixture"}

            def write(file, data, name):
                file.write_bytes(b"fixture encrypted")

            with (
                patch.object(security, "_read_legacy_session_db", return_value=payload),
                patch.object(security, "_write_vault", side_effect=write),
                patch.object(security, "_wipe_migrated_session", side_effect=PermissionError),
                patch.object(security.log, "warning") as warn,
            ):
                result = await security.bootstrap_session(session=session)
            self.assertEqual(result, {"source": "session_migrated"})
            self.assertEqual(session.data, payload)
            self.assertTrue(vault.exists())
            warn.assert_called_once()
