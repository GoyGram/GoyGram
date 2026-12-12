import asyncio
import os
import sqlite3
import stat
import sys
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from time import time
from unittest import IsolatedAsyncioTestCase, skipUnless

from goygram.core.fsm import StateItem
from goygram.storage import SQLiteStorage


class SQLiteClaimTests(IsolatedAsyncioTestCase):
    async def test_two_connections_can_claim_current_record_only_once(self):
        with TemporaryDirectory() as path:
            file = Path(path) / "state.db"
            async with SQLiteStorage(file) as left_owner, SQLiteStorage(file) as right_owner:
                left = left_owner.namespace("flow:one")
                right = right_owner.namespace("flow:one")
                key = (1, 2)
                expires = time() + 60
                initial = StateItem("ready", {"revision": "v1"}, expires)
                first = StateItem("ready", {"revision": "v1", "owner": "one"}, expires)
                second = StateItem("ready", {"revision": "v1", "owner": "two"}, expires)
                await left.set(key, initial)
                await right.get(key)
                outcomes = await asyncio.gather(
                    left.compare_and_swap(key, initial, first),
                    right.compare_and_swap(key, initial, second),
                )
                self.assertEqual(sum(outcomes), 1)
                winner = first if outcomes[0] else second
                loser = second if outcomes[0] else first
                self.assertFalse(await right.compare_and_swap(key, loser, None))
                self.assertEqual((await right.get(key)).data, winner.data)
                self.assertTrue(await left.compare_and_swap(key, winner, None))
                self.assertIsNone(await right.get(key))

    async def test_competing_process_claims_only_one_missing_row(self):
        worker = '''
import asyncio
from time import time
from sys import argv
from goygram.core.fsm import StateItem
from goygram.storage import SQLiteStorage
async def main():
    async with SQLiteStorage(argv[1]) as store:
        row = StateItem("claim", {"worker": argv[2]}, time() + 60)
        print(int(await store.namespace("flow:process").compare_and_swap((7, 8), None, row)))
asyncio.run(main())
'''
        with TemporaryDirectory() as path:
            file = Path(path) / "state.db"
            async with SQLiteStorage(file) as parent:
                self.assertIsNone(await parent.get((7, 8)))
                workers = await asyncio.gather(*(
                    asyncio.create_subprocess_exec(
                        sys.executable, "-c", worker, str(file), name,
                        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
                    ) for name in ("a", "b")
                ))
                results = await asyncio.wait_for(asyncio.gather(*(p.communicate() for p in workers)), 15)
                for child, (_, stderr) in zip(workers, results):
                    self.assertEqual(child.returncode, 0, stderr.decode())
                self.assertEqual(sorted(stdout.strip() for stdout, _ in results), [b"0", b"1"])

    async def test_claim_rolls_back_when_legacy_removal_fails(self):
        with TemporaryDirectory() as path:
            file = Path(path) / "state.db"
            async with SQLiteStorage(file) as owner:
                key = (1, 2)
                expiry = time() + 60
                initial = StateItem("gg:menu:", {"revision": "old"}, expiry)
                pending = StateItem("gg:menu:", {"revision": "old", "pending": True}, expiry)
                view = owner.namespace("flow:menu", legacy_state="gg:menu:")
                await owner.set(key, initial)
                self.assertFalse(await view.compare_and_swap(key, None, pending))
                self.assertEqual((await owner.get(key)).data, initial.data)

                with closing(sqlite3.connect(file)) as conn, conn:
                    conn.execute("""
                        CREATE TRIGGER deny_legacy_delete BEFORE DELETE ON states
                        BEGIN SELECT RAISE(ABORT, 'deny test'); END
                    """)
                with self.assertRaisesRegex(sqlite3.IntegrityError, "deny test"):
                    await view.compare_and_swap(key, initial, pending)
                self.assertEqual((await owner.get(key)).data, initial.data)
                with closing(sqlite3.connect(file)) as conn, conn:
                    self.assertEqual(conn.execute("SELECT count(*) FROM states_namespaced").fetchone(), (0,))
                    conn.execute("DROP TRIGGER deny_legacy_delete")

                self.assertTrue(await view.compare_and_swap(key, initial, pending))
                self.assertEqual((await view.get(key)).data, pending.data)
                self.assertIsNone(await owner.get(key))

    @skipUnless(os.name == "posix", "Unix filesystem permissions")
    async def test_private_owned_db_in_new_directory_and_no_parent_chmod(self):
        with TemporaryDirectory() as path:
            old_parent = Path(path) / "kept"
            old_parent.mkdir(mode=0o755)
            before = stat.S_IMODE(old_parent.stat().st_mode)
            file = old_parent / "nested" / "state" / "db.sqlite"
            async with SQLiteStorage(file) as owner:
                self.assertIsNone(await owner.get((1, 2)))
                self.assertEqual(stat.S_IMODE(file.stat().st_mode), 0o600)
            self.assertEqual(stat.S_IMODE(old_parent.stat().st_mode), before)
            self.assertEqual(stat.S_IMODE(file.parent.stat().st_mode), 0o700)
            file.chmod(0o644)
            async with SQLiteStorage(file) as owner:
                self.assertIsNone(await owner.get((1, 2)))
                self.assertEqual(stat.S_IMODE(file.stat().st_mode), 0o600)

    @skipUnless(os.name == "posix", "Unix symlink and hardlink behavior")
    async def test_links_are_rejected_without_changing_target(self):
        with TemporaryDirectory() as path:
            path = Path(path)
            target = path / "data"
            target.write_bytes(b"untouched")
            target.chmod(0o644)
            symlink = path / "symbolic.sqlite"
            symlink.symlink_to(target)
            hardlink = path / "hard.sqlite"
            hardlink.hardlink_to(target)
            for link in (symlink, hardlink):
                with self.subTest(link=link.name):
                    with self.assertRaises(OSError):
                        await SQLiteStorage(link).get((1, 2))
            self.assertEqual(target.read_bytes(), b"untouched")
            self.assertEqual(stat.S_IMODE(target.stat().st_mode), 0o644)

    @skipUnless(os.name == "posix", "Unix SQLite sidecar security")
    async def test_sidecar_symlink_is_rejected_before_sqlite_open(self):
        with TemporaryDirectory() as folder:
            path = Path(folder)
            target = path / "other-data"
            target.write_bytes(b"untouched")
            target.chmod(0o644)
            db = path / "state.sqlite"
            db.with_name("state.sqlite-wal").symlink_to(target)
            with self.assertRaises(PermissionError):
                await SQLiteStorage(db).get((1, 2))
            self.assertEqual(target.read_bytes(), b"untouched")
            self.assertEqual(stat.S_IMODE(target.stat().st_mode), 0o644)

    async def test_compare_preserves_json_value_types_and_missing_expiry(self):
        with TemporaryDirectory() as path:
            async with SQLiteStorage(Path(path) / "state.db") as owner:
                key = (1, 2)
                expires = time() + 120
                row = StateItem("ready", {"flag": True, "list": [1, 2]}, expires)
                await owner.set(key, row)
                self.assertFalse(await owner.compare_and_swap(key, StateItem("ready", {"flag": 1, "list": [1, 2]}, expires), None))
                self.assertTrue(await owner.compare_and_swap(key, StateItem("ready", {"list": (1, 2), "flag": True}, expires), None))
                await owner.set(key, StateItem("expired", expiry=time() - 2))
                self.assertTrue(await owner.compare_and_swap(key, None, row))
