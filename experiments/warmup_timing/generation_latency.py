"""Frozen #96 serial generation measurement using the #139 HTTP harness."""
import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path
import uuid

from analyze_timing import distribution, join_timing
from measure_gpu import encoded, persona_fixture, read_events, run_process, save

ARMS = ("NATURAL", "FORCED160", "DEADLINE")
DEADLINE_SECONDS = 3.0


def schedule():
    for arm in ARMS:
        samples = (
            [(0, "warmup")] + [(count, "measure") for _ in range(30) for count in (0, 3, 10)]
            if arm != "DEADLINE" else
            [(0, "warmup")] + [(0, phase) for _ in range(10) for phase in ("short", "long")]
        )
        for index, (count, phase) in enumerate(samples):
            request_id = str(uuid.uuid5(uuid.NAMESPACE_URL, f"replica/96/generation-v1/{arm}/{index}"))
            body = encoded(persona_fixture(count, request_id))
            yield dict(arm=arm, cycle=ARMS.index(arm), phase=phase, evidence_count=count,
                       concurrency=1, wave=index, participant=0, request_id=request_id,
                       fixture_sha256=hashlib.sha256(body).hexdigest(),
                       forced=phase in ("measure", "long") and arm != "NATURAL")


def observe(result, events):
    result = join_timing(result, events)
    rows = [row for row in events if row.get("request_id") == result["request_id"]]
    decoded = [row for row in rows if row["event"] == "decoder_result"]
    terminal = [row for row in rows if row["event"] == "worker_terminal" and row["done"]]
    span = result["server_spans"].get("generate")
    result.update(total_ms=(result["complete_ns"] - result["send_ns"]) / 1e6,
                  generate_ms=span["duration_ns"] / 1e6 if span and span["count"] == 1 else None,
                  http_finish_reason=result["finish_reason"], output_tokens=None,
                  finish_reason=None, slot_release_lower_ms=None, slot_release_upper_ms=None,
                  worker_terminal_status=terminal[0]["status"] if len(terminal) == 1 else None)
    if len(decoded) == 1:
        result.update({key: decoded[0][key] for key in
                       ("output_tokens", "finish_reason", "min_new_tokens")})
    writes = [row for row in rows if row.get("stage") == "response_write"
              and row["status"] == 504]
    result["http_504_write_confirmed"] = (
        len(writes) == 1 and writes[0].get("write_ok") is True
        if result["status"] == 504 else None)
    if (result["http_504_write_confirmed"] and result["contract_valid"]
            and len(terminal) == 1):
        anchor = result["body_received_ns"]
        # The production lock is cleared before worker_terminal, never before decoder_result.
        result["slot_release_upper_ms"] = max(0, terminal[0]["server_observed_ns"] - anchor) / 1e6
        result["slot_release_lower_ms"] = (
            max(0, decoded[0]["server_observed_ns"] - anchor) / 1e6 if len(decoded) == 1 else 0.0)
    tokens = result["output_tokens"]
    expected_min = 160 if result["forced"] else None
    result["generation_length_mismatch"] = result["finish_reason"] == "length" and (
        type(tokens) is not int or tokens != 160)
    result["generation_valid"] = (
        len(decoded) == len(terminal) == 1 and result["generate_ms"] is not None
        and type(tokens) is int and 0 < tokens <= 160
        and (not result["forced"] or tokens == 160)
        and result["min_new_tokens"] == expected_min
        and not result["generation_length_mismatch"]
        and result["finish_reason"] in ("stop", "length"))
    return result


def summarize(plan, rows):
    by_id = {row["request_id"]: row for row in rows if row["event"] == "client_attempt"}
    cells = []
    for key in dict.fromkeys((r["arm"], r["phase"], r["evidence_count"]) for r in plan):
        arm, phase, count = key
        planned = [r for r in plan if (r["arm"], r["phase"], r["evidence_count"]) == key]
        attempts = [by_id[r["request_id"]] for r in planned
                    if r["request_id"] in by_id and by_id[r["request_id"]].get("send_ns") is not None]
        gen = [r for r in attempts if r.get("generation_valid")]
        http = [r for r in attempts if r.get("contract_valid")
                and (r["status"] != 504 or r.get("http_504_write_confirmed"))]
        latency_statuses = {r["status"] for r in http} | (
            {r["status"] for r in attempts if r["status"] == 504})
        cells.append(dict(arm=arm, phase=phase, evidence_count=count, planned=len(planned),
                          attempted=len(attempts), not_launched=len(planned) - len(attempts),
                          http_invalid=len(attempts) - len(http),
                          http_504_write_unconfirmed=sum(
                              r["status"] == 504 and not r.get("http_504_write_confirmed")
                              for r in attempts),
                          generation_invalid=len(attempts) - len(gen),
                          generation_length_mismatch=sum(
                              bool(r.get("generation_length_mismatch")) for r in attempts),
                          statuses=dict(Counter(str(r["status"]) for r in attempts)),
                          finish_reasons=dict(Counter(r["finish_reason"] for r in gen)),
                          ttft_missing=sum(r["first_token_ms"] is None for r in gen),
                          total_ms_by_status={str(status): distribution([
                              r["total_ms"] for r in http if r["status"] == status])
                              for status in sorted(latency_statuses)},
                          metrics={field: distribution([r[field] for r in eligible
                                                       if r.get(field) is not None])
                                   for field, eligible in (
                              ("generate_ms", gen), ("first_token_ms", gen), ("output_tokens", gen),
                              ("slot_release_lower_ms", http), ("slot_release_upper_ms", http))}))
    return cells


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--double", action="store_true")
    args = parser.parse_args()
    plan = list(schedule())
    if args.double:
        plan = [r for r in plan if r["wave"] <= (2 if r["arm"] == "DEADLINE" else 1)]
    args.output_dir.mkdir()
    summary_path = args.output_dir / "summary.json"
    client_path = args.output_dir / "client.jsonl"
    with (args.output_dir / "schedule.json").open("x") as output:
        output.write(json.dumps(plan) + "\n")
    ok = False
    with client_path.open("x") as output:
        try:
            arm_failures = {}
            for arm in ARMS:
                failure = run_process(
                    [r for r in plan if r["arm"] == arm], output, args.output_dir, arm, args.double,
                    observer=observe, confirm_lost_responses=True,
                    deadline_seconds=(0.1 if args.double else DEADLINE_SECONDS)
                    if arm == "DEADLINE" else None,
                )
                if failure is not None:
                    arm_failures[arm] = failure
            ok = not arm_failures
            terminal = dict(event="run_terminal", outcome="schedule_exhausted" if ok
                            else "arms_incomplete")
            if arm_failures:
                terminal["arm_failures"] = arm_failures
            save(output, terminal)
        except Exception as error:
            save(output, dict(event="run_terminal", outcome="aborted",
                              exception_type=type(error).__name__))
    cells = summarize(plan, read_events(client_path))
    with summary_path.open("x") as output:
        save(output, dict(measurement_kind="double" if args.double else "model", cells=cells))
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
