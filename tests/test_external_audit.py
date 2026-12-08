import importlib.util
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from contextlib import closing

ROOT = Path(__file__).resolve().parents[1]

spec = importlib.util.spec_from_file_location(
    "jarvis_lab_audit",
    ROOT / "hermes-plugin/jarvis_lab/__init__.py"
)

lab = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = lab
spec.loader.exec_module(lab)


class ExternalAuditTests(unittest.TestCase):

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)

        p = patch.object(
            lab, "AUDIT_DB",
            Path(self.temp.name) / "audit.sqlite3"
        )

        p.start()
        self.addCleanup(p.stop)

        self.request = {
            "action": "admin",
            "project": "test-project",
            "worker_session": "test-worker",
            "command": "id"
        }

    def rows(self):
        with closing(lab._audit_connection()) as db:
            db.row_factory = lab.sqlite3.Row
            return [
                dict(r) for r in
                db.execute("SELECT * FROM executions")
            ]

    def test_completed_request(self):
        receipt = {
            "uid": 0,
            "exit_code": 0,
            "execution_id": "test-execution",
            "duration_ms": 12
        }

        with patch.object(
            lab, "_lab_exchange",
            return_value=receipt
        ):
            self.assertEqual(
                lab.lab(self.request), receipt
            )

        row = self.rows()[0]

        self.assertEqual(row["uid"], 0)
        self.assertEqual(row["exit_code"], 0)
        self.assertEqual(
            row["state"], "response_received"
        )
        self.assertEqual(
            row["execution_id"], "test-execution"
        )

    def test_denial_recorded(self):
        with patch.object(
            lab, "_lab_exchange",
            side_effect=ValueError(
                "Administrative execution requires an assigned Systems worker."
            )
        ):
            with self.assertRaises(ValueError):
                lab.lab(self.request)

        self.assertEqual(
            self.rows()[0]["state"], "denied"
        )

    def test_transport_failure(self):
        with patch.object(
            lab, "_lab_exchange",
            side_effect=TimeoutError("timeout")
        ):
            with self.assertRaises(TimeoutError):
                lab.lab(self.request)

        self.assertEqual(
            self.rows()[0]["state"], "error_or_unknown"
        )

    def test_pending_request_persists(self):
        request_id = lab._audit_begin(self.request)

        row = self.rows()[0]

        self.assertEqual(row["request_id"], request_id)
        self.assertEqual(row["state"], "pending")
        self.assertIsNone(row["finished_at"])

    def test_audit_failure_prevents_dispatch(self):
        with patch.object(
            lab, "_audit_begin",
            side_effect=OSError("database unavailable")
        ), patch.object(
            lab, "_lab_exchange"
        ) as exchange:

            with self.assertRaises(OSError):
                lab.lab(self.request)

            exchange.assert_not_called()

    def test_existing_request_id_prevents_duplicate_dispatch(self):
        with patch.object(lab, "_lab_exchange", return_value={"exit_code": 0}) as exchange:
            lab.lab(self.request, request_id="job-audit-id")
            with self.assertRaises(sqlite3.IntegrityError):
                lab.lab(self.request, request_id="job-audit-id")
            exchange.assert_called_once_with(self.request)


if __name__ == "__main__":
    unittest.main(verbosity=2)
