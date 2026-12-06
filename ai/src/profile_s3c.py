"""#113 s3c normalization, unchanged from the offline experiment."""

import json
import re
from dataclasses import dataclass
from hashlib import sha256
from typing import Final

from http_contract import JSON
from profile_contract import ProfileError, decode_json

_FENCE: Final = re.compile(r"```(?:json)?[ \t]*\r?\n(.*?)\r?\n```", re.DOTALL)
_OUTER_ARRAYS: Final = ("conversation_habits", "limitations")
_SPEECH_ARRAYS: Final = ("tone", "address_terms", "sentence_endings", "frequent_expressions")


@dataclass(frozen=True, slots=True)
class Normalization:
    normalized_sha256: str | None = None
    fence_stripped: bool = False
    duplicates_removed: int = 0
    items_truncated: int = 0


def _normalize(container: dict[str, JSON], fields: tuple[str, ...]) -> tuple[int, int]:
    """허용된 위치의 문자열 배열만 정규화하고 제거 수를 반환한다."""
    removed = truncated = 0
    for key in fields:
        items = container.get(key)
        if isinstance(items, list) and all(isinstance(item, str) for item in items):
            unique = list(dict.fromkeys(item for item in items if isinstance(item, str)))
            kept = unique[:16]
            removed += len(items) - len(unique)
            truncated += len(unique) - len(kept)
            container[key] = kept
    return removed, truncated


def normalize(raw: str) -> tuple[str | None, Normalization]:
    """정규화한 JSON과 감사 기록을 반환한다. 읽을 수 없는 JSON은 복구하지 않는다."""
    text = raw.strip()
    fence = _FENCE.fullmatch(text)
    try:
        value = decode_json(text if fence is None else fence[1])
    except (ProfileError, json.JSONDecodeError, RecursionError):
        return None, Normalization(fence_stripped=fence is not None)
    removed = truncated = 0
    if isinstance(value, dict):
        removed, truncated = _normalize(value, _OUTER_ARRAYS)
        speech = value.get("speech_style")
        if isinstance(speech, dict):
            inner_removed, inner_truncated = _normalize(speech, _SPEECH_ARRAYS)
            removed += inner_removed
            truncated += inner_truncated
    normalized = json.dumps(value)
    return normalized, Normalization(
        sha256(normalized.encode("utf-8")).hexdigest(), fence is not None, removed, truncated,
    )
