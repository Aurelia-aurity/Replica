"""Synthetic observability repros; NOT captured outputs from GPU smoke35890."""
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from inference import Generated
from persona_adapter import PersonaInference
import server
from test_persona import PATH, request
from server_test_support import Engine, call, request as baseline_request, serving
from test_smoke_persona import smoke


def smoke_request(history=False):
    data = smoke.persona_payload(evidence=history)
    if history:
        data["history"] = [{"user": "안녕.", "assistant": "안녕하세요."}]
    else:
        data["message"] = "안녕!"
    return data


class PersonaDiagnosticTests(unittest.TestCase):
    def test_original_smoke_request_shapes_succeed_with_valid_synthetic_outputs(self):
        for history in (False, True):
            # Given: same smoke request construction, NOT a claimed real GPU reply.
            data = smoke_request(history)
            engine = Engine()
            engine.answer = json.dumps({
                "message": "합성 응답", "evidence_used": [1] if history else []})
            with self.subTest(history=history), serving(server.Service(
                    engine, persona_generator=PersonaInference(engine, "test"))) as port:
                # When:
                status, body = call(port, data, path=PATH)
            # Then:
            self.assertEqual(status, 200)
            self.assertEqual(body["context"], {
                "used_history_turns": int(history), "dropped_history_turns": 0})
            self.assertEqual(engine.calls, 1)

    def test_persona_500_records_safe_diagnostics_at_each_boundary(self):
        for history in (False, True):
            for phase in ("prepare", "decode", "parse", "response"):
                # Given: distinct injected failures at each real500 boundary.
                secret = "PRIVATE_REQUEST_AND_EXCEPTION_VALUE"
                data = smoke_request(history)
                data["message"] = secret
                engine = Engine()
                engine.answer = '{"message":"a","evidence_used":[]}'
                adapter = PersonaInference(engine, "test")
                target, method = {
                    "prepare": (engine.tokenizer, "apply_chat_template"),
                    "decode": (engine, "generate"),
                    "parse": (engine, "generate"),
                    "response": (server.persona_contract, "success_body"),
                }[phase]
                if phase == "parse":
                    engine.answer = secret  # JSONDecodeError retains raw .doc.
                    failure = patch.object(engine, "failure", False)
                    expected_type = "JSONDecodeError"
                else:
                    failure = patch.object(target, method, side_effect=RuntimeError(secret))
                    expected_type = "RuntimeError"
                with self.subTest(history=history, phase=phase), failure, serving(
                        server.Service(engine, persona_generator=adapter)) as port:
                    # When:
                    with self.assertLogs(server.LOGGER, level="ERROR") as logs:
                        status, body = call(port, data, path=PATH)
                    # Then: safe response and useful, value-free stack metadata.
                    self.assertEqual((status, body), (
                        500, server.error_body(500, data["request_id"])))
                    self.assertEqual(len(logs.records), 1)
                    record = logs.records[0]
                    self.assertIsNone(record.exc_info)
                    message = record.getMessage()
                    self.assertNotIn(secret, message)
                    self.assertNotIn(str(smoke.Path.home()), message)
                    if phase in ("parse", "response"):
                        self.assertEqual(json.loads(message), {
                            "request_id": data["request_id"],
                            "stage": "parse" if phase == "parse" else "build",
                            "exception_type": expected_type,
                            "finish_reason": "stop",
                            "output_tokens": 1,
                        })
                        continue
                    self.assertIn(f"exception_type={expected_type}", message)
                    frames = json.loads(message.split(" stack=", 1)[1])
                    self.assertTrue(frames)
                    self.assertTrue(all(set(frame) == {"file", "function", "line"} for frame in frames))
                    self.assertTrue(all(type(frame["line"]) is int for frame in frames))
                    self.assertTrue(any(frame["function"] in ("_generate", "do_POST") for frame in frames))

    def test_truncated_json_preserves_500_and_logs_only_decoder_metadata(self):
        data = request()
        data["message"] = "PRIVATE_QUESTION"
        data["evidence"][0]["content"] = "PRIVATE_EVIDENCE"
        engine = Engine()
        engine.system_prompt = "PRIVATE_SYSTEM_PROMPT"
        engine.answer = '{"message":"PRIVATE_TRUNCATED_OUTPUT'
        with patch.object(engine, "generate", return_value=Generated(engine.answer, "length", 160)), \
                serving(server.Service(engine, persona_generator=PersonaInference(engine, "test"))) as port:
            with self.assertLogs(server.LOGGER, level="INFO") as logs:
                result = call(port, data, path=PATH)
        self.assertEqual(result, (500, server.error_body(500, data["request_id"])))
        errors = [record for record in logs.records if record.levelname == "ERROR"]
        self.assertEqual(len(errors), 1)
        self.assertEqual(json.loads(errors[0].getMessage()), {
            "request_id": data["request_id"], "stage": "parse",
            "exception_type": "JSONDecodeError", "finish_reason": "length",
            "output_tokens": 160,
        })
        for record in logs.records:
            self.assertIsNone(record.exc_info)
            for private_text in (data["message"], data["evidence"][0]["content"],
                                 engine.system_prompt, "PRIVATE_TRUNCATED_OUTPUT"):
                self.assertNotIn(private_text, repr(vars(record)))

    def test_trailing_json_returns_fixed_500_and_one_text_free_failure_record(self):
        data = request()
        data["message"] = "PRIVATE_QUESTION"
        data["evidence"][0]["content"] = "PRIVATE_EVIDENCE"
        engine = Engine()
        engine.system_prompt = "PRIVATE_SYSTEM_PROMPT"
        first = '{"message":"PRIVATE_FIRST_REPLY","evidence_used":[1]}'
        for case, tail in (
            ("two_valid", '\n{"message":"PRIVATE_TAIL","evidence_used":[1]}'),
            ("two_bad_citation", '{"message":"PRIVATE_TAIL","evidence_used":[777]}'),
            ("partial_second", '\n{"message":"PRIVATE_TAIL'),
            ("array_after_prose", "\nPRIVATE_TAIL: ["),
        ):
            with self.subTest(case=case), \
                    patch.object(engine, "generate", return_value=Generated(first + tail, "length", 160)), \
                    serving(server.Service(engine, persona_generator=PersonaInference(engine, "test")),
                            join_handlers=True) as port:
                with self.assertLogs(server.LOGGER, level="INFO") as logs:
                    result = call(port, data, path=PATH)
                self.assertEqual(result, (500, server.error_body(500, data["request_id"])))
                errors = [record for record in logs.records if record.levelname == "ERROR"]
                self.assertEqual(len(errors), 1)
                self.assertEqual(json.loads(errors[0].getMessage()), {
                    "request_id": data["request_id"], "stage": "trailing_json",
                    "exception_type": "TrailingJSONError", "finish_reason": "length",
                    "output_tokens": 160,
                })
                for record in logs.records:
                    self.assertIsNone(record.exc_info)
                    self.assertIsNone(record.exc_text)
                    self.assertIsNone(record.stack_info)
                    for private_text in (data["message"], data["evidence"][0]["content"],
                                         engine.system_prompt, "PRIVATE_FIRST_REPLY", "PRIVATE_TAIL"):
                        self.assertNotIn(private_text, repr(vars(record)))

    def test_baseline_500_keeps_existing_logging_and_response(self):
        # Given:
        engine = Engine()
        engine.failure = True
        with serving(server.Service(engine)) as port:
            # When:
            with self.assertNoLogs(server.LOGGER, level="ERROR"):
                result = call(port, baseline_request())
        # Then:
        self.assertEqual(result, (
            500, server.error_body(500, baseline_request()["request_id"])))
