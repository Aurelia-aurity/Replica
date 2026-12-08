"""Whole-utterance leaves; fail rather than truncate or split a masking pattern."""
import anyio
from dataclasses import dataclass
from uuid import uuid5

from profile_contract import parse_output, profile_body
from profile_types import ProfileBody, ProfileContent, SpeechStyle, Task
from pydantic import BaseModel, Field, JsonValue, TypeAdapter, ValidationError as ModelError
import json

from app.clients.profile_analysis import BudgetExceeded, InferenceFailure, NodeFailure, Prepared, ProfileClient, SlotBusy
from app.db import DatabaseError
from app.db.worker_queue import Job, Snapshot, parse_worker_row
from app.services.input_masking import mask_text


class Binding(BaseModel, frozen=True):
    model: str = Field(min_length=1)
    tokenizer: str = Field(min_length=1)
    template: str = Field(min_length=1)


@dataclass(frozen=True, slots=True)
class Node:
    wire: Prepared
    registration: dict[str, JsonValue]
    id: str


class Dispatch(BaseModel, frozen=True, hide_input_in_errors=True):
    send: bool
    node: dict[str, JsonValue]


class SkipLimit(NodeFailure):
    """The phase cannot finish within its skip budget."""


def masked_profile(profile: ProfileBody) -> dict[str, JsonValue]:
    def masked(values: list[str]) -> list[str]:
        return list(dict.fromkeys(mask_text(value) for value in values))
    return {"schema_version": 1, "speech_style": {
        key: masked(values) for key, values in profile["speech_style"].items()
    }, "conversation_habits": masked(profile["conversation_habits"]), "limitations": masked(profile["limitations"])}


@dataclass(frozen=True, slots=True)
class Analysis:
    job: Job
    client: ProfileClient
    binding: Binding

    async def root(self, snapshot: Snapshot) -> str:
        units = [unit for unit in snapshot.manifest if unit.role == "persona"]
        # Preserve the base preflight bound even though this worker never retries.
        if not units or 2 * (2 * len(units) - 1) > self.client.budget.total_calls:
            raise BudgetExceeded
        def prepare(task: Task, key: str, inputs: list[JsonValue], ranges: list[JsonValue]) -> Node:
            node_id = uuid5(self.job.lease.operation_id, key)
            request_id = str(uuid5(node_id, "request"))
            wire = self.client.prepare(task, {"node_id": str(node_id), "request_id": request_id,
                "persona_id": str(self.job.lease.persona_id), "source_revision": snapshot.source_revision,
                "source_snapshot_id": str(self.job.lease.snapshot_id),
                "sources" if task == "analyze" else "inputs": inputs})
            return Node(wire, {"node_id": str(node_id), "request_id": request_id, "kind": task,
                "ranges": ranges, "children": [item["node_id"] for item in inputs if isinstance(item, dict)
                                                and "node_id" in item]}, str(node_id))
        # Plan and cost ALL leaves before the first send.
        leaves = [prepare("analyze", str(unit.id), [{"record_id": str(unit.record_id),
            "text_version_id": str(unit.text_version_id), "target_utterances": [mask_text(unit.text)]}],
            [{"unit_id": str(unit.id), "start": 0, "end": len(unit.text)}]) for unit in units]
        def merge(left: str, right: str, profiles: dict[str, ProfileBody]) -> Node:
            return prepare("merge", f"{left}:{right}", [
                {"node_id": key, "profile_content": masked_profile(profiles[key])} for key in (left, right)], [])

        # Check the fixed envelope at every actual child/parent ID before granting
        # even the first leaf a send. Generated profiles are checked again below.
        empty = profile_body(ProfileContent(SpeechStyle((), (), (), ()), (), ()))
        level = [leaf.id for leaf in leaves]
        profiles = dict.fromkeys(level, empty)
        pairs: list[tuple[str, str]] = []
        while len(level) > 1:
            next_level: list[str] = []
            for left, right in zip(level[::2], level[1::2]):
                parent = merge(left, right, profiles)
                profiles[parent.id] = empty
                pairs.append((left, right))
                next_level.append(parent.id)
            level = next_level + (level[-1:] if len(level) % 2 else [])
        profiles = {}
        analyze_skips = 0
        for leaf in leaves:
            try:
                profiles[leaf.id] = await self._run(leaf)
            except InferenceFailure:
                analyze_skips += 1
                if analyze_skips * 5 > len(leaves):
                    raise SkipLimit("failed") from None
        merge_budget = len(profiles) - 1
        merge_skips = 0
        survivors = {leaf.id: leaf.id for leaf in leaves if leaf.id in profiles}
        for left, right in pairs:
            # Keep the base tree and its byte-identical zero-failure request
            # order. A failed pair carries its left accumulator forward.
            planned_id = str(uuid5(self.job.lease.operation_id, f"{left}:{right}"))
            kept = survivors.get(left)
            incoming = survivors.get(right)
            if kept is None or incoming is None:
                if surviving := kept or incoming:
                    survivors[planned_id] = surviving
                continue
            parent = merge(kept, incoming, profiles)
            try:
                profiles[parent.id] = await self._run(parent)
            except InferenceFailure:
                merge_skips += 1
                if merge_skips * 5 > merge_budget:
                    raise SkipLimit("failed") from None
                survivors[planned_id] = kept
                del profiles[incoming]
            else:
                survivors[planned_id] = parent.id
                del profiles[kept], profiles[incoming]
        return survivors[level[0]]

    async def _run(self, node: Node) -> ProfileBody:
        await self.job.renew()
        dispatch = parse_worker_row(Dispatch, await self.job.step("start_node", node.registration),
                                    DatabaseError(code="invalid_dispatch"))
        if not dispatch.send:
            if dispatch.node["status"] == "failed" and dispatch.node.get("skip_label") == "INFERENCE_FAILED":
                raise InferenceFailure("failed")
            if dispatch.node["status"] != "done":
                raise NodeFailure("unknown" if dispatch.node["status"] == "unknown" else "failed")
            return profile_body(parse_output(json.dumps(dispatch.node["content"])))
        finish = {**node.registration, "runtime": self.binding.model_dump()}
        identity = {"node_id": node.id, "request_id": node.registration["request_id"]}
        try:
            try:
                if await self.job.step("begin_send", identity) is not True:
                    raise DatabaseError(code="invalid_dispatch_response")
                content = await self.client.send(node.wire, self.binding.model)
            except SlotBusy:
                await self.job.step("slot_rejected", identity)
                await anyio.sleep(0.25)
                await self.job.renew()
                try:
                    if await self.job.step("begin_retry", identity) is not True:
                        raise DatabaseError(code="invalid_dispatch_response")
                    content = await self.client.send(node.wire, self.binding.model)
                except SlotBusy:
                    raise NodeFailure("failed") from None
        except InferenceFailure:
            if await self.job.step("skip_inference_node", {
                    **identity, "http_status": 500, "error_code": "INFERENCE_FAILED"}) is not True:
                raise DatabaseError(code="invalid_skip_response")
            raise
        except NodeFailure as exc:
            await self.job.step("finish_node", {**finish, "status": exc.status, "error_code": "ai_" + exc.status})
            raise
        try:
            stored = TypeAdapter(JsonValue).validate_python(content)
        except ModelError:
            raise DatabaseError(code="invalid_profile_content") from None
        await self.job.step("finish_node", {**finish, "status": "done", "model_name": self.binding.model,
            "content": stored})
        return content
