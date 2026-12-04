"""Deletion worker tests use only synthetic IDs and a fake Supabase transport."""
import unittest

from app.db import Database, DeletionWorker, to_public_row
from app.db.transport import Response
from tests.test_db import FakeTransport, R, T, U1, U2, V, SETTINGS


class DeletionWorkerTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.transport = FakeTransport()
        self.db = Database(SETTINGS, transport=self.transport)
        self.worker = DeletionWorker(self.db)

    def rpc(self, name, *rows):
        self.transport.responses["POST", "/rest/v1/rpc/" + name] = [Response(200, row) for row in rows]

    def account_job(self, steps):
        return {"id": T, "status": "running", "lease_token": V, "user_id": U1, "target_id": U1,
                "target_type": "account", "remaining_steps": steps, "manifest": {"owner_id": U1, "paths": [
                    {"bucket_id": "replica-records", "object_path": f"{U1}/{R}/original"},
                ]}}

    async def test_no_job_has_no_external_effects(self):
        for empty in (None, [], {"id": None}, [{"id": None}]):
            with self.subTest(empty=empty):
                self.rpc("claim_deletion_job", empty)
                self.assertIsNone(await self.worker.run_once())
        self.assertEqual(len(self.transport.calls), 4)

    async def test_account_work_executes_external_effects_in_order(self):
        initial = self.account_job(["storage", "database", "auth"])
        after_storage = {**initial, "remaining_steps": ["database", "auth"]}
        after_database = {**initial, "remaining_steps": ["auth"]}
        completed = {**initial, "status": "completed", "user_id": None, "remaining_steps": [],
                     "lease_token": None, "manifest": {}}
        self.rpc("claim_deletion_job", initial)
        self.rpc("heartbeat_deletion_job", initial, after_database)
        self.rpc("finish_deletion_step", after_storage, after_database, completed)
        self.transport.responses["DELETE", "/storage/v1/object/replica-records"] = [Response(200, [])]
        self.transport.responses["DELETE", "/auth/v1/admin/users/" + U1] = [
            Response(404, {"code": 404, "error_code": "user_not_found"})
        ]

        self.assertEqual(await self.worker.run_once(), completed)
        calls = self.transport.calls
        self.assertEqual(
            [c["body"]["p_step"] for c in calls if c["path"].endswith("finish_deletion_step")],
            ["storage", "database", "auth"],
        )
        self.assertTrue(all(c["body"]["p_ok"] for c in calls if c["path"].endswith("finish_deletion_step")))
        self.assertEqual([c["path"] for c in calls if c["method"] == "DELETE"],
            ["/storage/v1/object/replica-records", "/auth/v1/admin/users/" + U1])
        self.assertEqual(calls[2]["body"], {"prefixes": [f"{U1}/{R}/original"]})
        self.assertTrue(all("Authorization" not in c["headers"] for c in calls))

    async def test_foreign_path_is_rejected_before_any_storage_call(self):
        initial = self.account_job(["storage", "database", "auth"])
        initial["manifest"]["paths"][0]["object_path"] = f"{U2}/{R}/original"
        self.rpc("claim_deletion_job", initial)
        self.rpc("finish_deletion_step", {**initial, "status": "pending", "lease_token": None})
        self.assertEqual((await self.worker.run_once())["status"], "pending")
        self.assertEqual(len(self.transport.calls), 2)
        self.assertFalse(self.transport.calls[-1]["body"]["p_ok"])
        self.assertEqual(self.transport.calls[-1]["body"]["p_error_code"], "storage_error")

    async def test_user_queries_keep_private_worker_fields_out(self):
        user = await self.db.for_user("token-a")
        raw = self.account_job(["storage"])
        raw["next_attempt_at"] = "2026-12-01T13:55:00Z"
        raw["parent_job_id"] = R
        self.rpc("request_account_deletion", raw)
        self.transport.responses["GET", "/rest/v1/deletion_jobs"] = [
            Response(200, [{"id": T, "user_id": U1, "status": "pending", "parent_job_id": R}])
        ]

        created = await user.request_account_deletion()
        self.assertNotIn("lease_token", created)
        self.assertNotIn("manifest", created)
        self.assertEqual(to_public_row("deletion_job", created)["parent_job_id"], R)
        self.assertEqual((await user.get_deletion_job(T))["parent_job_id"], R)
        query = self.transport.calls[-1]["params"]
        self.assertIn("parent_job_id", query["select"])
        self.assertNotIn("lease_token", query["select"])
        self.assertNotIn("*", query["select"])
