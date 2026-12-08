"""기록 읽기·상태 변경용 테스트 대역."""

from datetime import datetime, timedelta, timezone
from uuid import UUID, uuid4

from app import db
from app.db.record_text_types import FailedProcessing, ProcessedText


class FakeRecordQueries:
    records: dict[str, dict]
    upload_updates: list[dict]

    async def list_text_versions(self, record_id) -> list[db.Row]:
        record = await self.get_record(record_id)
        version = record.get("initial_text")
        return [] if version is None else [dict(version)]

    async def finish_record_processing(
        self, record_id, *, expected_updated_at, result: ProcessedText | FailedProcessing,
    ):
        await self.get_record(record_id)
        row = self.records[str(record_id)]
        if row["status"] in ("ready", "failed"):
            return dict(row)
        if row["status"] != "uploaded" or datetime.fromisoformat(row["updated_at"]) != expected_updated_at:
            raise db.ConflictError(code="55000")
        if "error_code" in result:
            row.update(status="failed", error_code=result["error_code"])
        else:
            text_format = result["source_format"]
            row.update(status="ready", source_format=text_format)
            confirmed = text_format != "audio"
            row["initial_text"] = {
                "id": str(uuid4()), "record_id": row["id"], "revision": 1,
                "content": result["content"], "source_units": result["units"] if confirmed else None,
                "status": "confirmed" if confirmed else "draft", "updated_at": row["updated_at"],
                "confirmed_at": row["updated_at"] if confirmed else None,
            }
        self._touch(row)
        return dict(row)

    # --- 기록 (infra redesign.sql의 records 규칙을 흉내) ---
    async def reserve_record(self, persona_id, *, kind, original_name, mime_type, size_bytes, consent_at,
                             consent_version, record_id=None, target_speaker=None, provider_speaker=None):
        await self.get_persona(persona_id)
        rid = str(record_id or uuid4())
        if rid in self.records:
            raise db.ConflictError(code="23505")
        now = datetime.now(timezone.utc).isoformat()
        row = {"id": rid, "user_id": "u-secret", "persona_id": str(persona_id), "kind": kind,
               "original_name": original_name, "mime_type": mime_type, "size_bytes": size_bytes,
               "object_path": f"u-secret/{rid}/original", "consent_at": consent_at.isoformat(),
               "consent_version": consent_version, "consent_scopes": ["personalization"], "status": "uploading",
               "error_code": None, "target_speaker": target_speaker, "provider_speaker": provider_speaker,
               "created_at": now, "updated_at": now}
        self.records[rid] = row
        return dict(row)

    async def get_record(self, record_id):
        row = self.records.get(str(record_id))
        if row is None or row["status"] == "deleting":  # 삭제 중인 기록은 RLS가 숨긴다
            raise db.NotFoundError(code="P0002")
        return dict(row)

    async def get_record_reflection(self, record_id: str | UUID) -> str:
        """An isolated fake has not published a profile for any record."""
        await self.get_record(record_id)
        return "pending"

    async def list_records(self, *, persona_id=None, limit=50, offset=0):
        rows = [r for r in self.records.values()
                if r["status"] != "deleting" and (persona_id is None or r["persona_id"] == str(persona_id))]
        rows.sort(key=lambda r: (r["created_at"], r["id"]), reverse=True)
        return [dict(r) for r in rows[offset:offset + limit]]

    def _touch(self, row: dict) -> None:
        """수정 시각 트리거를 흉내 낸다. 값은 항상 이전보다 커진다."""
        now = datetime.now(timezone.utc)
        previous = datetime.fromisoformat(row["updated_at"])
        row["updated_at"] = max(now, previous + timedelta(microseconds=1)).isoformat()

    async def update_record_status(self, record_id, *, expected_status, status, error_code=None):
        row = self.records.get(str(record_id))
        if row is None:
            raise db.NotFoundError(code="P0002")
        if row["status"] != expected_status:
            raise db.ConflictError()
        row.update(status=status, error_code=error_code if status == "failed" else None)
        self._touch(row)
        return dict(row)

    async def update_record_upload(self, record_id, *, expected_updated_at, status, speakers, error_code=None):
        """infra record_metadata.sql의 `update_record_upload`(#124) 규칙을 흉내 낸다."""
        self.upload_updates.append({"status": status, "speakers": dict(speakers), "error_code": error_code})
        row = self.records.get(str(record_id))
        if row is None or row["status"] == "deleting":
            raise db.NotFoundError(code="P0002")
        if row["status"] != "uploading" or datetime.fromisoformat(row["updated_at"]) != expected_updated_at:
            raise db.ConflictError(code="55000")
        target, provider = row["target_speaker"], row["provider_speaker"]
        if "target_speaker" in speakers:
            target = speakers["target_speaker"]
        if "provider_speaker" in speakers:
            provider = speakers["provider_speaker"]
        if (provider is not None and (target is None or target == provider))                 or (row["kind"] == "audio" and (target is not None or provider is not None)):
            raise db.ValidationError(code="22023")
        row.update(target_speaker=target, provider_speaker=provider, status=status, error_code=error_code)
        self._touch(row)
        return dict(row)
