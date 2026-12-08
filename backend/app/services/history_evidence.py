"""Project history evidence only while its owner can still use the record."""
from typing import assert_never
from uuid import UUID

from pydantic import TypeAdapter, ValidationError

from app import db
from app.schemas.chat import EvidenceNone, StoredEvidenceAvailable, StoredReplyEvidence

_STORED = TypeAdapter(StoredReplyEvidence)


async def public_history(user_db: db.UserDatabase, turns: list[db.Row]) -> list[db.Row]:
    ready: dict[UUID, bool] = {}
    public: list[db.Row] = []
    for turn in turns:
        row = db.to_public_row("turn", turn)
        public.append(row)
        if row.get("evidence") is None:
            continue
        try:
            evidence = _STORED.validate_python(row["evidence"])
        except ValidationError:
            # Old or malformed evidence cannot establish record provenance.
            row["evidence"] = EvidenceNone().model_dump()
            continue
        match evidence:
            case EvidenceNone():
                continue
            case StoredEvidenceAvailable(items=items):
                kept = []
                for item in items:
                    if item.record_id not in ready:
                        try:
                            record = await user_db.get_record(item.record_id)
                        except db.NotFoundError:
                            ready[item.record_id] = False
                        else:
                            ready[item.record_id] = record["status"] == "ready"
                    if ready[item.record_id]:
                        kept.append(item.model_dump(exclude={"record_id"}))
                row["evidence"] = {"status": "available" if kept else "none", "items": kept}
            case unreachable:
                assert_never(unreachable)
    return public
