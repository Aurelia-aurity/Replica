"""DB 확정에 필요한 본문 범위와 화자 정보를 구성한다."""

import json
from typing import Final

from app.db.record_text_types import ProcessedText, SourceFormat, SourceUnit
from app.services.kakao import iter_utterance_units

MAX_UNITS: Final = 10_000
MAX_METADATA_BYTES: Final = 1024 * 1024


class UtteranceBudgetExceeded(Exception):
    """확정 RPC의 범위·화자 메타데이터 예산 초과."""


def transcript_source(
    content: str, source_format: SourceFormat, candidates: list[str] | None = None,
    *, skip_leading_bom: bool = False,
) -> ProcessedText:
    if source_format == "kakao":
        units: list[SourceUnit] = []
        size = len(json.dumps(candidates, ensure_ascii=False).encode()) + 2
        for unit in iter_utterance_units(content, skip_leading_bom=skip_leading_bom):
            size += len(json.dumps(unit, ensure_ascii=False).encode()) + (2 if units else 0)
            if len(units) == MAX_UNITS or size > MAX_METADATA_BYTES:
                raise UtteranceBudgetExceeded()
            units.append(unit)
        source: ProcessedText = {"content": content, "source_format": source_format, "units": units}
        if candidates is not None:
            source["speaker_candidates"] = candidates
        return source
    return {"content": content, "source_format": source_format,
            "units": [{"start": 0, "end": len(content)}] if content.strip() else []}
