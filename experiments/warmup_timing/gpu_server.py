"""Measurement-only process wrapper; new metrics require a new frozen protocol."""
import argparse
from contextvars import ContextVar
import json
import logging
import os
from pathlib import Path
import sys
import threading
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "ai" / "src"))
import baseline
from inference import Inference
import inference_service
import server


class Events(logging.Handler):
    """Keep only the PR's structured, metadata-only timing records."""
    def __init__(self, output):
        super().__init__()
        self.output = output
        self.mutex = threading.Lock()

    def save(self, row):
        row["server_observed_ns"] = time.monotonic_ns()
        with self.mutex:
            self.output.write(json.dumps(row, separators=(",", ":")) + "\n")
            self.output.flush()

    def emit(self, record):
        if record.name != "baseline.http":
            return
        message = record.getMessage()
        if not message.startswith("{"):
            return
        row = json.loads(message)
        if row.get("event") in ("startup_timing", "request_timing"):
            self.save(row)


class ObservedService(server.Service):
    def __init__(self, events, *, deadline_seconds=None):
        super().__init__(deadline_seconds=deadline_seconds)
        self.events = events
        self.jobs = []
        self.jobs_lock = threading.Lock()

    def accept(self, request, prepared):
        status, job = super().accept(request, prepared)
        if job is not None:
            with self.jobs_lock:
                self.jobs.append(job)
        self.events.save({"event": "admission", "request_id": request.request_id,
                          "admitted": job is not None, "status": status})
        return status, job

    def _generate(self, request, prepared, job):
        self.events.save({"event": "worker_begin", "request_id": request.request_id})
        super()._generate(request, prepared, job)
        self.events.save({"event": "worker_terminal", "request_id": request.request_id,
                          "status": job.status, "done": job.done.is_set()})


class ObservedHandler(server.Handler):
    def do_GET(self):
        if self.path != "/measurement/idle":
            return super().do_GET()
        self.started = time.monotonic()
        service = self.server.service
        with service.jobs_lock:
            idle = all(job.done.is_set() for job in service.jobs)
        self.respond(200, {"idle": idle})


class GenerationObserver:
    """Wrap only the experiment engine; retain decoder metadata before persona parsing."""
    def __init__(self, engine, events, forced_ids):
        self.engine = engine
        self.events = events
        self.forced_ids = forced_ids
        self.tokenizer = engine.tokenizer
        self.system_prompt = engine.system_prompt
        self.context_limit = engine.context_limit
        self.minimum = ContextVar("measurement_minimum", default=None)
        make_config = engine.generation_config

        def config(**kwargs):
            minimum = self.minimum.get()
            if minimum is not None:
                kwargs["min_new_tokens"] = minimum
            return make_config(**kwargs)

        engine.generation_config = config

    def generate(self, request, prepared):
        minimum = 160 if request.request_id in self.forced_ids else None
        if minimum is not None and request.max_new_tokens != minimum:
            raise ValueError("forced budget mismatch")
        token = self.minimum.set(minimum)
        try:
            result = self.engine.generate(request, prepared)
        finally:
            self.minimum.reset(token)
        self.events.save({"event": "decoder_result", "request_id": request.request_id,
                          "min_new_tokens": minimum, "output_tokens": result.output_tokens,
                          "finish_reason": result.finish_reason})
        return result


class GenerationService(ObservedService):
    def __init__(self, events, forced_ids, *, deadline_seconds=None):
        super().__init__(events, deadline_seconds=deadline_seconds)
        self.forced_ids = forced_ids

    def initialize(self, engine, *, persona_model_name=None):
        super().initialize(engine, persona_model_name=persona_model_name)
        self.persona_generator.engine = GenerationObserver(engine, self.events, self.forced_ids)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--arm", choices=("A", "B", "NATURAL", "FORCED160", "DEADLINE"),
                        required=True)
    parser.add_argument("--events", type=Path, required=True)
    parser.add_argument("--double", action="store_true")
    parser.add_argument("--force-request-id", action="append", default=[])
    parser.add_argument("--deadline-seconds", type=float)
    args = parser.parse_args()
    generation = args.arm not in ("A", "B")
    if (bool(args.force_request_id) != (args.arm in ("FORCED160", "DEADLINE"))
            or (args.deadline_seconds is not None) != (args.arm == "DEADLINE")):
        parser.error("arm does not match forced IDs or deadline")
    with args.events.open("x") as output:
        events = Events(output)
        logger = logging.getLogger("baseline.http")
        logger.handlers[:] = [events]
        logger.propagate = False
        logger.setLevel(logging.INFO)
        if args.arm == "A":
            # Benchmark control only; no production module/file is modified.
            inference_service.warmup = lambda engine, persona: None
        service = (GenerationService(events, frozenset(args.force_request_id),
                                     deadline_seconds=args.deadline_seconds)
                   if generation else ObservedService(events))
        server.Handler = ObservedHandler
        if args.double:
            from double_runtime import DoubleEngine
            factory = lambda: DoubleEngine(forced_delay=0.4 if args.arm == "DEADLINE" else 0)
            model_name = "Qwen/Qwen3-8B"
        else:
            settings = baseline.read_settings(
                baseline.DEFAULT_CONFIG, "measurement", os.environ["REPLICA_MODEL_PATH"])
            factory, model_name = lambda: Inference(settings), settings["model_id"]
        with server.Server(0, service) as httpd:
            listener = {"event": "listener", "port": httpd.server_port, "arm": args.arm}
            if generation:
                listener["deadline_seconds"] = service.deadline_seconds
            events.save(listener)
            service.start_loading(factory, persona_model_name=model_name)
            httpd.serve_forever(poll_interval=0.1)


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        # Boundary: no message, traceback, request body or runtime stderr.
        print(json.dumps({"event": "process_failure",
                          "exception_type": type(error).__name__}), flush=True)
        raise SystemExit(1)
