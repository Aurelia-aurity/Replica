"""Loopback profile-node client. No transport retries, redirects or raw payload logging."""
from dataclasses import dataclass
import json
from typing import Callable, Literal

import httpx
from baseline_contract import RAW_LIMIT
from profile_adapter import Message, Tokenizer, render_messages
from profile_contract import decode_json, fields, parse_output, parse_request, profile_body
from profile_types import ProfileBody, ProfileRequest, Task
from pydantic import JsonValue


class BudgetExceeded(Exception):
    """Input cannot be sent in full under this binding."""


@dataclass(slots=True)
class NodeFailure(Exception):
    # contextlib must be able to attach the traceback when closing the HTTP stream.
    status: Literal["failed", "unknown"]


class SlotBusy(Exception):
    """Explicit 429 (not accepted), not a timeout."""


@dataclass(slots=True)
class InferenceFailure(NodeFailure):
    """A correlated, explicit inference error, not a transport failure."""



@dataclass(frozen=True, slots=True)
class Budget:
    context_tokens: int
    output_tokens: int
    total_calls: int

    def __post_init__(self) -> None:
        if not 0 < self.output_tokens < self.context_tokens or self.total_calls < 1:
            raise BudgetExceeded


@dataclass(frozen=True, slots=True)
class Prepared:
    task: Task
    body: bytes


@dataclass(frozen=True, slots=True)
class ProfileClient:
    http: httpx.AsyncClient
    tokenizer: Tokenizer
    budget: Budget
    render: Callable[[ProfileRequest], list[Message]] = render_messages

    def prepare(self, task: Task, payload: dict[str, JsonValue]) -> Prepared:
        body = json.dumps(payload, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode()
        if len(body) > RAW_LIMIT:
            raise BudgetExceeded
        request = parse_request(decode_json(body.decode()), task)
        tokens = self.tokenizer.apply_chat_template(self.render(request), tokenize=True,
            add_generation_prompt=True, enable_thinking=False, return_dict=False)
        if len(tokens) + self.budget.output_tokens > self.budget.context_tokens:
            raise BudgetExceeded
        return Prepared(task, body)

    async def send(self, node: Prepared, model: str) -> ProfileBody:
        if self.http.base_url.host != "127.0.0.1":
            raise NodeFailure("failed")
        try:
            async with self.http.stream("POST", f"/v1/persona-profiles/{node.task}", content=node.body,
                    headers={"Content-Type": "application/json"}, follow_redirects=False) as response:
                if response.status_code == 429:
                    raise SlotBusy
                if response.status_code == 500:
                    failure = bytearray()
                    async for block in response.aiter_bytes():
                        if len(failure) + len(block) > 4096:
                            break
                        failure.extend(block)
                    else:
                        try:
                            envelope = fields(decode_json(failure.decode()), {"request_id", "error"})
                            error = fields(envelope["error"], {"code", "message"})
                        except (ValueError, UnicodeError, RecursionError):
                            raise NodeFailure("failed") from None
                        if (error["code"] == "INFERENCE_FAILED" and isinstance(error["message"], str)
                                and envelope["request_id"] == json.loads(node.body)["request_id"]):
                            raise InferenceFailure("failed")
                if response.status_code != 200:
                    raise NodeFailure("unknown" if response.status_code in (502, 503, 504) else "failed")
                body = bytearray()
                async for block in response.aiter_bytes():
                    if len(body) + len(block) > RAW_LIMIT:
                        raise NodeFailure("failed")
                    body.extend(block)
        except httpx.TransportError:
            raise NodeFailure("unknown") from None
        try:
            sent = json.loads(node.body)
            extra = {"source_text_version_ids"} if node.task == "analyze" else set()
            result = fields(decode_json(body.decode()), {
                "request_id", "persona_id", "source_snapshot_id", "source_revision", "node_id",
                "model_name", "profile_content", *extra})
            if (type(result["source_revision"]) is not int or result["model_name"] != model
                or any(result[key] != sent[key] for key in (
                    "request_id", "persona_id", "source_snapshot_id", "source_revision", "node_id"))
                or extra and result["source_text_version_ids"] != [s["text_version_id"] for s in sent["sources"]]):
                raise NodeFailure("failed")
            return profile_body(parse_output(json.dumps(result["profile_content"])))
        except (ValueError, UnicodeError, RecursionError):
            raise NodeFailure("failed") from None
