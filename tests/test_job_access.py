import importlib.util
import json
import sys
import tempfile
import unittest

from pathlib import Path
from contextlib import closing
from unittest.mock import patch
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]

spec = importlib.util.spec_from_file_location(
    "jarvis_jobs",
    ROOT / "hermes-plugin/jarvis_lab/__init__.py"
)

lab = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = lab
spec.loader.exec_module(lab)


class JobAccessTests(unittest.TestCase):

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)

        self.project = str(uuid4())
        self.parent = "jarvis-project-" + self.project
        self.other_parent = (
            self.parent + "-chat-" + str(uuid4())
        )

        self.worker = "systems-worker"
        self.other_worker = "ordinary-worker"
        self.job = str(uuid4())
        self.other_job = str(uuid4())

        p = patch.object(
            lab, "JOB_DB",
            Path(self.temp.name) / "jobs.sqlite3"
        )

        p.start()
        self.addCleanup(p.stop)

        with closing(lab._jobs_db()) as db, db:
            for job, parent in (
                (self.job, self.parent),
                (self.other_job, self.other_parent)
            ):
                db.execute("""
                    INSERT INTO jobs (
                        job_id, project_id, conversation,
                        worker_session, state, created_at,
                        exit_code, receipt_json
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """, (
                    job, self.project, parent,
                    self.worker, "completed", 1.0, 0,
                    json.dumps({"output": "OK"})
                ))

    def identity(self, caller, direct_worker=False):
        if caller in (self.parent, self.other_parent):
            if direct_worker:
                raise ValueError("Direct worker required")
            return caller, "api_server"

        return self.parent, "api_server"

    def call(self, caller, action, **args):
        with patch.object(
            lab, "root_session",
            side_effect=self.identity
        ):
            return json.loads(lab.workspace(
                {"action": action, **args},
                session_id=caller
            ))

    def test_parent_can_list_jobs(self):
        r = self.call(self.parent, "job_list")

        self.assertEqual(len(r["jobs"]), 1)
        self.assertEqual(
            r["jobs"][0]["job_id"], self.job
        )

    def test_parent_can_read_result(self):
        r = self.call(
            self.parent, "job_status",
            job_id=self.job
        )

        self.assertEqual(r["state"], "completed")
        self.assertEqual(r["result"]["output"], "OK")

    def test_parent_cannot_submit(self):
        with patch.object(lab, "lab") as execute:
            r = self.call(
                self.parent, "job_submit",
                command="id"
            )

            self.assertIn("error", r)
            execute.assert_not_called()

    def test_parent_cannot_execute_admin(self):
        with patch.object(lab, "lab") as execute:
            r = self.call(
                self.parent, "admin", command="id"
            )

            self.assertIn("error", r)
            execute.assert_not_called()

    def test_worker_can_read_own_job(self):
        r = self.call(
            self.worker, "job_status",
            job_id=self.job
        )

        self.assertEqual(r["state"], "completed")

    def test_other_worker_cannot_read_job(self):
        r = self.call(
            self.other_worker, "job_status",
            job_id=self.job
        )

        self.assertIn("error", r)

    def test_other_conversation_denied(self):
        r = self.call(
            self.parent, "job_status",
            job_id=self.other_job
        )

        self.assertIn("error", r)

    def test_caller_cannot_forge_supervisor(self):
        r = self.call(
            self.other_worker,
            "job_status",
            job_id=self.job,
            supervisor=True,
            worker_session=self.worker
        )

        self.assertIn("error", r)


if __name__ == "__main__":
    unittest.main(verbosity=2)
