import json
import sys
import tempfile
import unittest

from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "deploy"))

import hermes_lab as lab


class SystemsAdminTests(unittest.TestCase):

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)

        self.base = Path(self.temp.name)
        self.project = str(uuid4())
        self.parent = "test-parent"
        self.worker = "test-systems"

        self.folder = self.base / "workspace"
        self.folder.mkdir()

        self.records = self.base / "records"
        self.records.mkdir()

        (self.base / "lock").touch()

        for key, value in {
            "HOME_DIR": self.base,
            "STATE": self.base,
            "RECORDS": self.records,
        }.items():
            p = patch.object(lab, key, value)
            p.start()
            self.addCleanup(p.stop)

        self.record = {
            "id": self.project,
            "folder": "workspace",
        }

        lab.store(
            self.records / (self.project + ".json"),
            self.record
        )

        self.journal = self.records / (
            self.project + ".jsonl"
        )

        self.request = {
            "action": "admin",
            "project": self.project,
            "conversation": self.parent,
            "worker_session": self.worker,
            "command": "printf OK",
            "timeout": 5,
        }

    def test_unassigned_worker_denied(self):
        with patch.object(lab, "systems_admin") as admin:
            with self.assertRaises(PermissionError):
                lab.dispatch("work", self.request)

            admin.assert_not_called()

    def test_parent_denied(self):
        request = dict(
            self.request,
            worker_session=self.parent
        )

        with self.assertRaises(PermissionError):
            lab.dispatch("work", request)

    def test_assigned_systems_authorized(self):
        path, assignments = lab.systems_assignments(
            self.project
        )

        assignments["workers"][self.worker] = self.parent
        lab.store(path, assignments)

        with patch.object(
            lab, "systems_admin",
            return_value={"exit_code": 0}
        ) as admin:

            result = lab.dispatch(
                "work", self.request
            )

            admin.assert_called_once()
            self.assertEqual(result["exit_code"], 0)

        forged = dict(
            self.request,
            conversation="unrelated-parent"
        )

        with self.assertRaises(PermissionError):
            lab.dispatch("work", forged)

    def execute(self, command, timeout=5):
        request = dict(
            self.request,
            command=command,
            timeout=timeout
        )

        with patch.object(
            lab.os, "geteuid", return_value=0
        ), patch.dict(
            lab.os.environ,
            {"JARVIS_PROJECT_CONTAINER":
             "kali-cli-sandbox"}
        ):
            return lab.systems_admin(
                self.record,
                request,
                self.journal
            )

    def test_command_and_telemetry(self):
        result = self.execute("printf OK")

        self.assertEqual(result["output"], "OK")
        self.assertEqual(result["exit_code"], 0)
        self.assertGreaterEqual(
            result["duration_ms"], 0
        )

        records = [
            json.loads(line)
            for line in
            self.journal.read_text().splitlines()
        ]

        self.assertEqual(len(records), 2)

        for record in records:
            self.assertEqual(
                record["execution_id"],
                result["execution_id"]
            )

    def test_nonzero_exit(self):
        result = self.execute("exit 7")
        self.assertEqual(result["exit_code"], 7)
        self.assertFalse(result["timed_out"])

    def test_timeout(self):
        result = self.execute("sleep 3", timeout=1)
        self.assertEqual(result["exit_code"], 124)
        self.assertTrue(result["timed_out"])

    def test_null_byte_rejected(self):
        with self.assertRaises(ValueError):
            self.execute("printf \0")

    def test_invalid_timeout_rejected(self):
        with self.assertRaises(ValueError):
            self.execute("printf OK", timeout=601)



    def test_live_output_before_completion(self):
        import time
        from concurrent.futures import ThreadPoolExecutor

        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(
                self.execute,
                "printf 'FIRST'; sleep 3; printf 'SECOND'",
                10
            )

            observed = False
            deadline = time.monotonic() + 2.5

            while time.monotonic() < deadline:
                if self.journal.exists():
                    events = [
                        json.loads(line)
                        for line in
                        self.journal.read_text().splitlines()
                    ]

                    events = lab.attach_admin_live_output(
                        self.journal, events
                    )

                    if any(
                        e.get("live")
                        and "FIRST" in e.get("result", "")
                        for e in events
                    ):
                        observed = True
                        break

                time.sleep(0.1)

            self.assertTrue(observed)
            self.assertFalse(future.done())

            result = future.result(timeout=10)

        self.assertEqual(result["output"], "FIRSTSECOND")
        self.assertEqual(result["exit_code"], 0)

    def test_large_output_is_bounded(self):
        result = self.execute(
            """python3 -c 'print("x"*100000)'"""
        )

        self.assertEqual(result["exit_code"], 0)
        self.assertTrue(result["truncated"])
        self.assertEqual(result["output_bytes"], 100001)
        self.assertLessEqual(
            len(result["output"].encode()), 32000
        )

    def test_live_snapshot_cleanup(self):
        self.execute("printf OK")

        folder = self.journal.with_suffix(".live")

        self.assertEqual(
            list(folder.glob("*.json")), []
        )



    def test_native_managed_cancellation(self):
        import time

        started = time.monotonic()

        output, size, code, timed_out, cancelled = (
            lab.collect_admin_output(
                "printf FIRST; sleep 20; printf LAST",
                self.folder,
                30,
                self.base / "cancel.json",
                on_progress=lambda frame: (
                    "FIRST" in frame["result"]
                )
            )
        )

        self.assertTrue(cancelled)
        self.assertFalse(timed_out)
        self.assertEqual(code, -9)
        self.assertEqual(output, "FIRST")
        self.assertLess(time.monotonic() - started, 5)


if __name__ == "__main__":
    unittest.main(verbosity=2)
