"""Synthetic worker integration: real orchestrator/renderer/masker and HTTP serialization."""
from datetime import UTC, datetime, timedelta
import json
import logging
import traceback
from pathlib import Path
from uuid import UUID, uuid4

import anyio
import httpx
import pytest

from app.db import Database, DatabaseError, Settings
from app.db.transport import Response


class QueueTransport:
    def __init__(self, fault, leaves):
        self.clock = datetime(2026, 1, 1, tzinfo=UTC)
        self.fault = fault
        self.job = {key: str(uuid4()) for key in ("persona_id", "operation_id", "build_id", "snapshot_id")}
        self.job.update(generation=1, deadline=self.clock + timedelta(minutes=5), attempt=None, publishing_root=None)
        if fault in ("restart", "restart_receipt"):
            self.job.update(generation=2, attempt=3, publishing_root=str(uuid4()))
        self.marker = "malformed-source@example.test"
        version, record = str(uuid4()), str(uuid4())
        self.snapshot = {"source_revision": 2, "attempt": 3, "versions": {version: 1}, "manifest": [
            {"id": str(uuid4()), "record_id": record, "text_version_id": version, "ordinal": i,
             "text": "문의 test@example.test" if i < leaves else "제공자만 아는 문장",
             "role": "persona" if i < leaves else "provider", "date": "2026-01-01",
             "speaker": "합성 대상" if i < leaves else "합성 제공자"}
            for i in range(leaves + 1)]}
        self.events = []
        self.chunks = []
        self.registered = {}
        self.skips = []
        self.status = None

    async def request(self, method, path, *, headers, params, body=None):
        assert "Authorization" not in headers and headers["apikey"] == "sb_secret_fixture"
        rpc = path.rsplit("/", 1)[1]
        if rpc == "claim_personalization_job":
            if self.fault == "lease":
                return Response(200, {**self.job, "generation": self.marker})
            return Response(200, self.job)
        assert body["p_generation"] == self.job["generation"]
        if rpc == "renew_personalization_job":
            self.clock += timedelta(seconds=1)
            assert self.clock < self.job["deadline"]
            return Response(200, None)
        if rpc == "finish_personalization_job":
            self.status = body["p_status"]
            return Response(200, None)
        step, data = body["p_step"], body["p_input"]
        self.events.append(step)
        if step == "start_node":
            self.registered[data["node_id"]] = data
        if step == "skip_inference_node":
            self.skips.append(data)
            return Response(200, True)
        if step == "append_index":
            if self.fault == "partial" and self.chunks:
                return Response(400, {"code": "22023"})
            self.chunks.extend(data["chunks"])
        if step == "abort_before_publish":
            self.status = "failed"
        if step == "publish" and self.fault in ("lost", "lost_receipt"):
            return Response(503, {})
        if step == "result" and self.fault in ("restart_receipt", "lost_receipt"):
            return Response(200, {"publication_state": self.marker, "status": "running"})
        if step == "start_node" and self.fault == "dispatch":
            return Response(200, {"send": self.marker, "node": {}})
        if step in ("begin_send", "begin_retry") and self.fault == step:
            return Response(409, {"code": "55000"})
        if self.fault == "withdraw_in_flight" and step == "finish_node":
            return Response(409, {"code": "55000"})
        return Response(200, {"snapshot": self.snapshot, "start_index": "building", "begin_send": True, "begin_retry": True,
            "start_node": {"send": True, "node": {}}, "result": {"publication_state": "committed",
            "status": "completed"}}.get(step))


class Tokenizer:
    def apply_chat_template(self, messages, **kwargs):
        return [1] * sum(len(m["content"]) for m in messages)


@pytest.mark.parametrize(("leaves", "fault", "status", "sends"), [
    (1, "", "succeeded", 1), (3, "", "succeeded", 5), (1, "busy", "succeeded", 2),
    (2, "partial", "failed", 0), (2, "budget", "failed", 0), (2, "length", "failed", 1),
    (1, "lost", "succeeded", 1), (1, "502", "unknown", 1), (1, "503", "unknown", 1), (1, "504", "unknown", 1),
    (5, "analyze_skip", "succeeded", 8), (4, "analyze_skip", "failed", 1),
    (6, "merge_skip", "succeeded", 11), (5, "merge_skip", "failed", 6),
    (5, "foreign_500", "failed", 1), (5, "other_500", "failed", 1), (1, "disconnect", "unknown", 1),
    (1, "restart", "succeeded", 0),
    (2, "merge_budget", "failed", 0),
    (2, "actual_merge_budget", "failed", 2),
    (1, "unlisted", "failed", 0), (1, "external", "failed", 0),
    (1, "begin_send", "conflict", 0), (1, "begin_retry", "conflict", 1),
    (2, "withdraw_in_flight", "conflict", 1),
    (1, "lease", "invalid_lease", 0), (1, "dispatch", "invalid_dispatch", 0),
    (1, "restart_receipt", "invalid_receipt", 0), (1, "lost_receipt", "invalid_receipt", 1),
])
def test_worker(monkeypatch, caplog, leaves, fault, status, sends):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2] / "ai/src"))
    from encoding_types import EncodedRows, EncodingProvenance
    from record_chunking import chunk_record
    from record_encoding import EncodingCandidate
    from app.clients.profile_analysis import Budget, ProfileClient
    from app.services.profile_analysis import Binding
    from app.workers.personalization import Worker

    queue = QueueTransport(fault, leaves)
    db = Database(Settings("https://fixture.invalid", "public", "sb_secret_fixture"), transport=queue)
    nodes = []
    class Encoder:
        async def encode_records(self, records):
            drafts = tuple(d for r in records for d in chunk_record(r, len))
            c = EncodingCandidate()
            return EncodedRows(((1.0,) + (0.0,) * 1023,) * len(drafts), EncodingProvenance(
                c.model_id, c.intended_revision, c.intended_revision, "verified_local_manifest"), drafts)

    def stub(request):
        assert "append_index" in queue.events and "activate_index" not in queue.events
        text = request.content.decode()
        assert "[이메일]" in text and "@example.test" not in text and "제공자만" not in text
        wire = json.loads(text)
        nodes.append(wire["node_id"])
        if fault in ("busy", "begin_retry") and len(nodes) == 1:
            return httpx.Response(429)
        first_fault = ((fault in ("analyze_skip", "foreign_500", "other_500") and len(nodes) == 1)
                       or (fault == "merge_skip" and len(nodes) == leaves + 1))
        if first_fault or fault in ("502", "503", "504"):
            return httpx.Response(int(fault) if fault.isdigit() else 500, json={
                "request_id": "other" if fault == "foreign_500" else wire["request_id"],
                "error": {"code": "OTHER" if fault == "other_500" else "INFERENCE_FAILED", "message": "synthetic"},
            })
        if fault == "disconnect":
            raise httpx.ReadError("synthetic")
        body = {k: v for k, v in wire.items() if k not in ("sources", "inputs")}
        if "sources" in wire:
            assert request.url.path.endswith("/analyze")
            body["source_text_version_ids"] = [s["text_version_id"] for s in wire["sources"]]
        else:
            assert request.url.path.endswith("/merge") and len(wire["inputs"]) == 2
            for child in wire["inputs"]:
                profile = child["profile_content"]
                assert all(items == ["[이메일]"] for items in (
                    *profile["speech_style"].values(), profile["conversation_habits"], profile["limitations"]))
        body.update(model_name="fixture-model", profile_content={"schema_version": 1,
            "speech_style": {key: [f"{key}@example.test"] for key in
                             ("tone", "frequent_expressions", "sentence_endings", "address_terms")},
            "conversation_habits": ["habits@example.test"], "limitations": ["limitations@example.test"]})
        if fault == "length":
            body["finish_reason"] = "length"
        return httpx.Response(200, json=body)

    async def run():
        host = "fixture.invalid" if fault == "external" else "127.0.0.1"
        async with httpx.AsyncClient(base_url=f"http://{host}", transport=httpx.MockTransport(stub)) as http:
            # Empty-child merge: 1760 rendered tokens, before the 32-token output reserve.
            context = {"budget": 100, "merge_budget": 1600, "actual_merge_budget": 1792}.get(fault, 10000)
            client = ProfileClient(http, Tokenizer(), Budget(context, 32, 256))
            worker = Worker(Encoder(), client, Binding(model="fixture-model", tokenizer="fixture-t", template="v1"),
                            "synthetic-policy", frozenset() if fault == "unlisted" else frozenset([UUID(queue.job["persona_id"])]))
            assert await worker.run_once(db, 60)
    if status.startswith("invalid_"):
        with pytest.raises(DatabaseError) as caught:
            try:
                anyio.run(run)
            except DatabaseError:
                logging.getLogger("fixture.runner").exception("invalid worker response")
                raise
        assert caught.value.code == status and len(nodes) == sends
        assert "invalid worker response" in caplog.text
        assert all(queue.marker not in surface for surface in (
            str(caught.value), repr(caught.value), "".join(traceback.format_exception(caught.value)), caplog.text))
        return
    anyio.run(run)
    assert (queue.status, len(nodes)) == (status, sends)
    if fault in ("analyze_skip", "merge_skip"):
        skipped = nodes[0 if fault == "analyze_skip" else leaves]
        assert queue.skips == [{"node_id": skipped, "request_id": queue.registered[skipped]["request_id"],
                                "http_status": 500, "error_code": "INFERENCE_FAILED"}]
    else:
        assert queue.skips == []
    if fault == "unlisted":
        assert "snapshot" not in queue.events
    assert ("fail_index" in queue.events) == (fault == "partial")
    assert ("publish" in queue.events) == (status == "succeeded" and fault != "restart")
    if fault == "restart":
        assert queue.events == ["result"]
    if fault == "lost":
        assert queue.events[-2:] == ["publish", "result"]
    if status == "succeeded" and fault != "restart":
        assert [s["unit_id"] for c in queue.chunks for s in c["coverage"]] == [
            u["id"] for u in queue.snapshot["manifest"]]


def test_snapshot_parse_failure_is_safe_in_runner_traceback(caplog):
    from app.db import ValidationError
    from app.db.worker_queue import Snapshot
    marker = "malformed-source@example.test"
    try:
        Snapshot.from_rpc({"manifest": [marker]})
    except ValidationError as error:
        assert error.code == "invalid_snapshot"
        assert all(marker not in text for text in (str(error), repr(error), "".join(traceback.format_exception(error))))
        logging.getLogger("fixture.runner").exception("snapshot rejected")
    assert "snapshot rejected" in caplog.text and marker not in caplog.text
