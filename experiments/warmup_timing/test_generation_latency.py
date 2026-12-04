"""Exercise the frozen design with process-local doubles only."""
from collections import Counter
import io
import json
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import measure_gpu
import generation_latency
from generation_latency import observe, schedule, summarize


def test_full_schedule_preserves_balanced_cells_and_nonforced_controls():
    rows = list(schedule())
    cells = Counter((r["arm"], r["phase"], r["evidence_count"], r["forced"]) for r in rows)
    expected = {(arm, "warmup", 0, False): 1 for arm in ("NATURAL", "FORCED160", "DEADLINE")}
    expected.update({(arm, "measure", count, arm == "FORCED160"): 30
                     for arm in ("NATURAL", "FORCED160") for count in (0, 3, 10)})
    expected.update({("DEADLINE", "short", 0, False): 10, ("DEADLINE", "long", 0, True): 10})
    assert cells == expected
    assert len({r["request_id"] for r in rows}) == 203


def test_loopback_driver_records_forced_length_and_post_504_slot_release(tmp_path):
    directory = tmp_path / "results"
    command = [sys.executable, "-B", str(Path(__file__).with_name("generation_latency.py")),
               "--double", "--output-dir", str(directory)]
    subprocess.run(command, check=True, timeout=20)
    rows = [json.loads(line) for line in (directory / "client.jsonl").read_text().splitlines()]
    attempts = {(r["arm"], r["phase"]): r for r in rows if r["event"] == "client_attempt"}
    natural = attempts["NATURAL", "measure"]
    forced = attempts["FORCED160", "measure"]
    short = attempts["DEADLINE", "short"]
    long = attempts["DEADLINE", "long"]
    assert len(attempts) == 7
    assert all(r["status"] == 200 and r["min_new_tokens"] is None
               for (_, phase), r in attempts.items() if phase == "warmup")
    assert natural["status"] == short["status"] == forced["status"] == 200
    assert natural["finish_reason"] == short["finish_reason"] == "stop"
    assert (forced["output_tokens"], forced["finish_reason"]) == (160, "length")
    assert long["status"] == 504 and long["contract_valid"] and long["worker_terminal_status"] == 200
    assert (long["output_tokens"], long["finish_reason"]) == (160, "length")
    assert 0 < long["slot_release_lower_ms"] <= long["slot_release_upper_ms"]
    assert all(r["generation_valid"] and r["first_token_ms"] is not None for r in attempts.values())
    summary = json.loads((directory / "summary.json").read_text())
    cell = next(r for r in summary["cells"] if r["phase"] == "long")
    assert cell["statuses"] == {"504": 1}
    assert cell["metrics"]["slot_release_upper_ms"]["maximum"] == long["slot_release_upper_ms"]
    assert cell["total_ms_by_status"]["504"]["p50"] == long["total_ms"]


@pytest.mark.parametrize("confirmed", [True, False])
def test_lost_response_requires_completion_before_next_send(tmp_path, monkeypatch, confirmed):
    first, second = list(schedule())[1:3]
    attempts = []
    clock = 0
    events = []

    def sleep(_seconds):
        nonlocal clock
        clock += 1
        if confirmed:
            events[:] = [
                dict(event="admission", request_id=first["request_id"], admitted=True),
                dict(event="worker_terminal", request_id=first["request_id"], done=True),
            ]
        else:
            clock += 600

    def attempt(_port, row, _gate):
        attempts.append((row["request_id"], clock))
        lost = row is first
        return dict(row, event="client_attempt", status=None if lost else 200,
                    outcome="transport_unknown" if lost else "http", send_ns=1, complete_ns=2)

    process = SimpleNamespace(poll=lambda: None, terminate=lambda: None,
                              wait=lambda timeout: None, returncode=0)
    monkeypatch.setattr(measure_gpu.subprocess, "Popen", lambda *a, **kw: process)
    monkeypatch.setattr(measure_gpu, "wait_ready", lambda *a: (1234, None))
    monkeypatch.setattr(measure_gpu, "attempt", attempt)
    monkeypatch.setattr(measure_gpu, "get", lambda *a: (200, {"idle": True}))
    monkeypatch.setattr(measure_gpu, "read_events", lambda _path: list(events))
    monkeypatch.setattr(measure_gpu, "time", SimpleNamespace(
        monotonic=lambda: clock, monotonic_ns=lambda: clock * 10**9, sleep=sleep))
    output = io.StringIO()
    failure = measure_gpu.run_process([first, second], output, tmp_path, "NATURAL", True,
                                      confirm_lost_responses=True)
    rows = [row for line in output.getvalue().splitlines()
            if (row := json.loads(line))["event"] == "client_attempt"]
    assert rows[0]["outcome"] == "transport_unknown"
    if confirmed:
        assert attempts == [(first["request_id"], 0), (second["request_id"], 1)]
        assert failure is None
    else:
        assert attempts == [(first["request_id"], 0)]
        assert [(row["request_id"], row["outcome"]) for row in rows[1:]] == [
            (second["request_id"], "not_launched")]
        assert failure == "request_completion_unconfirmed"


@pytest.fixture
def lost_response_stub(monkeypatch):
    def install(lost_id):
        clock = 0

        def sleep(_seconds):
            nonlocal clock
            clock += 600

        def attempt(_port, row, _gate):
            lost = row["request_id"] == lost_id
            return dict(row, event="client_attempt", status=None if lost else 200,
                        outcome="transport_unknown" if lost else "http", send_ns=1,
                        complete_ns=2, finish_reason=None, contract_valid=not lost)

        process = SimpleNamespace(poll=lambda: None, terminate=lambda: None,
                                  wait=lambda timeout: None, returncode=0)
        monkeypatch.setattr(measure_gpu.subprocess, "Popen", lambda *a, **kw: process)
        monkeypatch.setattr(measure_gpu, "wait_ready", lambda *a: (1234, None))
        monkeypatch.setattr(measure_gpu, "attempt", attempt)
        monkeypatch.setattr(measure_gpu, "get", lambda *a: (200, {"idle": True}))
        monkeypatch.setattr(measure_gpu, "time", SimpleNamespace(
            monotonic=lambda: clock, monotonic_ns=lambda: clock * 10**9, sleep=sleep))

    return install


def test_legacy_cli_keeps_all_851_attempts_after_eleventh_response_loss(
        tmp_path, monkeypatch, lost_response_stub):
    plan = measure_gpu.schedule()
    schedule_file, out = tmp_path / "plan.json", tmp_path / "legacy"
    schedule_file.write_text(json.dumps(plan))
    lost_id = plan[10]["request_id"]
    lost_response_stub(lost_id)
    monkeypatch.setattr(sys, "argv", ["measure_gpu", "--double", "--schedule", str(schedule_file),
                                      "--output-dir", str(out)])

    assert measure_gpu.main() == 0

    rows = measure_gpu.read_events(out / "client.jsonl")
    attempts = [r for r in rows if r["event"] == "client_attempt"]
    assert len(attempts) == 851
    assert {r["request_id"] for r in attempts} == {r["request_id"] for r in plan}
    assert [(r["request_id"], r["outcome"]) for r in attempts if r["outcome"] != "http"] == [
        (lost_id, "transport_unknown")]
    assert rows[-1]["outcome"] == "schedule_exhausted"


def test_generation_cli_reports_arm_stop_as_non_success(tmp_path, monkeypatch, lost_response_stub):
    plan = list(schedule())
    lost_id = plan[1]["request_id"]
    lost_response_stub(lost_id)
    out = tmp_path / "generation"
    monkeypatch.setattr(sys, "argv", ["generation_latency", "--output-dir", str(out)])

    assert generation_latency.main() == 1

    rows = measure_gpu.read_events(out / "client.jsonl")
    attempts = [r for r in rows if r["event"] == "client_attempt"]
    assert len(attempts) == 203
    assert {r["request_id"] for r in attempts} == {r["request_id"] for r in plan}
    not_run = {r["request_id"]: r["reason"] for r in attempts if r["outcome"] == "not_launched"}
    assert not_run == {r["request_id"]: "request_completion_unconfirmed"
                       for r in plan[2:] if r["arm"] == "NATURAL"}
    assert rows[-1] == dict(event="run_terminal", outcome="arms_incomplete",
                            arm_failures={"NATURAL": "request_completion_unconfirmed"})


@pytest.mark.parametrize("write_ok", [None, False, True])
def test_504_distribution_requires_server_write_success(write_ok):
    row = next(r for r in schedule() if r["phase"] == "long")
    result = dict(row, event="client_attempt", status=504, contract_valid=True,
                  finish_reason=None, send_ns=0, body_received_ns=1_000_000, complete_ns=2_000_000)
    events = [] if write_ok is None else [
        dict(event="request_timing", stage="response_write", request_id=row["request_id"],
             attempt_id="test", start_ns=0, end_ns=1, status=504, write_ok=write_ok,
             server_observed_ns=1)]
    observed = observe(result, events)
    cell, = summarize([row], [observed])
    assert observed["contract_valid"]
    assert cell["statuses"] == {"504": 1}
    expected = int(write_ok is True)
    assert cell["total_ms_by_status"].get("504", {}).get("n", 0) == expected
    assert cell.get("http_504_write_unconfirmed", 0) == 1 - expected
    assert cell["http_invalid"] == 1 - expected


@pytest.mark.parametrize(("arm", "tokens", "reason", "valid"), [
    ("NATURAL", 1, "length", False),
    ("NATURAL", 1, "stop", True),
    ("NATURAL", 160, "length", True),
    ("FORCED160", 159, "stop", False),
    ("FORCED160", 160, "length", True),
])
def test_generation_distribution_requires_consistent_length(arm, tokens, reason, valid):
    row = next(r for r in schedule() if r["arm"] == arm and r["phase"] == "measure")
    result = dict(row, event="client_attempt", status=200, contract_valid=True,
                  finish_reason=reason, send_ns=0, complete_ns=2_000_000)
    common = dict(request_id=row["request_id"], server_observed_ns=2)
    events = [
        dict(common, event="decoder_result", output_tokens=tokens, finish_reason=reason,
             min_new_tokens=160 if row["forced"] else None),
        dict(common, event="request_timing", stage="generate", attempt_id="test",
             start_ns=0, end_ns=1),
        dict(common, event="worker_terminal", done=True, status=200),
    ]
    observed = observe(result, events)
    cell, = summarize([row], [observed])
    assert (observed["output_tokens"], observed["finish_reason"]) == (tokens, reason)
    assert cell["finish_reasons"] == ({reason: 1} if valid else {})
    assert cell["generation_invalid"] == int(not valid)
    assert cell.get("generation_length_mismatch", 0) == int(reason == "length" and tokens != 160)
