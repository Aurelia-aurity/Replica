"""E5 boundary for a verified encoder. ai/src must be on the worker's import path."""
from collections import defaultdict
from typing import Protocol
from uuid import UUID, uuid5

from encoding_types import EncodedRows, EncodingError, SourceRecord, SourceUnit
from record_encoding import EncodingCandidate
from pydantic import JsonValue

from app.db import ConflictError, ValidationError
from app.db.worker_queue import Job, Snapshot, Unit
from app.services.query_encoder import QueryEncoderUnavailable


class RecordEncoder(Protocol):
    async def encode_records(self, records: tuple[SourceRecord, ...]) -> EncodedRows: ...


class EncoderBindingError(Exception):
    """Incomplete source metadata or an unverified/changed local encoder."""


async def prepare_index(job: Job, snapshot: Snapshot, encoder: RecordEncoder) -> None:
    candidate = EncodingCandidate()
    state = await job.step("start_index", {"model": candidate.model_id, "revision": candidate.intended_revision,
                                          "dimensions": candidate.dimensions})
    if state == "ready":
        return
    if state != "building":
        raise EncoderBindingError
    try:
        await _append(job, snapshot, encoder)
        await job.step("activate_index", {})
    except (EncodingError, QueryEncoderUnavailable, EncoderBindingError, ConflictError, ValidationError):
        # This write is itself fenced. An expired worker cannot fail a successor's build.
        await job.step("fail_index", {})
        raise EncoderBindingError from None


async def _append(job: Job, snapshot: Snapshot, encoder: RecordEncoder) -> None:
    candidate = EncodingCandidate()
    by_version: defaultdict[UUID, list[Unit]] = defaultdict(list)
    for unit in snapshot.manifest:
        by_version[unit.text_version_id].append(unit)
    records: list[SourceRecord] = []
    for version, units in by_version.items():
        source_units: list[SourceUnit] = []
        for unit in units:
            source_units.append(SourceUnit(unit.text, unit.speaker, unit.role, unit.date,
                                          unit.ordinal if unit.speaker is not None else None))
        records.append(SourceRecord(units[0].record_id, version, job.lease.persona_id, snapshot.versions[version],
                                    snapshot.source_revision, "chat" if units[0].speaker is not None else "diary",
                                    tuple(source_units)))
    encoded = await encoder.encode_records(tuple(records))
    provenance = encoded.provenance
    if (provenance.identity_status != "verified_local_manifest" or not provenance.actual_revision
            or provenance.intended_revision != provenance.actual_revision or not encoded.drafts
            or (provenance.intended_model, provenance.actual_revision, provenance.dimensions) != (
                candidate.model_id, candidate.intended_revision, candidate.dimensions)
            or len(encoded.drafts) != len(encoded.rows)):
        raise EncoderBindingError
    for number, (draft, vector) in enumerate(zip(encoded.drafts, encoded.rows, strict=True)):
        source = by_version[draft.source.text_version_id]
        coverage: list[JsonValue] = [
            {"unit_id": str(source[span.unit_index].id), "start": span.start, "end": span.end}
            for span in draft.spans
        ]
        await job.step("append_index", {"chunks": [{
            "id": str(uuid5(job.lease.build_id, str(number))), "chunk_no": number,
            "content": draft.content, "coverage": coverage, "embedding": list(vector),
        }]})
