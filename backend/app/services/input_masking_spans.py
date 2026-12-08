"""반복 치환을 원문에 투영하고 두 탐지 결과를 합친다."""

from collections.abc import Callable, Sequence
from typing import Final

type MaskSpan = tuple[int, int, str]

_MARKER_PRIORITY: Final = ("[주민등록번호]", "[카드번호]", "[전화번호]", "[계좌번호]", "[이메일]")


def render_spans(text: str, spans: Sequence[MaskSpan]) -> str:
    parts: list[str] = []
    head = 0
    for start, end, replacement in spans:
        parts.extend((text[head:start], replacement))
        head = end
    parts.append(text[head:])
    return "".join(parts)


def project_spans(
    text: str, passes: Sequence[Callable[[str], Sequence[MaskSpan]]], *, first: Sequence[MaskSpan] = (),
    sourced_pass: Callable[[str, Sequence[int | None]], Sequence[MaskSpan]] | None = None,
) -> list[MaskSpan]:
    """각 마스킹 단계에서 살아남은 문자만 원문 좌표를 이어받는다."""
    source_length = len(text)
    origins: list[int | None] = list(range(source_length))
    for index in range(text.count("@") + 3):
        before = text
        stages = (lambda _text: first, *passes) if index == 0 and first else passes
        if sourced_pass is not None:
            stages = (lambda scan: sourced_pass(scan, origins), *stages)
        for scan in stages:
            edits = scan(text)
            if not edits:
                continue
            mapped: list[int | None] = []
            head = 0
            for start, end, replacement in edits:
                mapped.extend(origins[head:start])
                mapped.extend([None] * len(replacement))
                head = end
            mapped.extend(origins[head:])
            origins = mapped
            text = render_spans(text, edits)
        if text == before:
            break

    spans: list[MaskSpan] = []
    source_head = output_head = 0
    for index, origin in enumerate([*origins, source_length]):
        if origin is None:
            continue
        if origin > source_head:
            spans.append((source_head, origin, text[output_head:index]))
        source_head = origin + 1
        output_head = index + 1
    return spans


def union_spans(legacy: Sequence[MaskSpan], normalized: Sequence[MaskSpan]) -> list[MaskSpan]:
    """겹치는 구간만 합치며 분류가 충돌하면 민감도가 높은 마커를 남긴다."""
    merged: list[MaskSpan] = []
    for start, end, label in sorted((*legacy, *normalized)):
        if merged and start < merged[-1][1]:
            first, last, previous = merged[-1]
            if (start, end, label) == merged[-1]:
                continue
            marker = next((item for item in _MARKER_PRIORITY if item in previous or item in label), "")
            merged[-1] = (first, max(last, end), marker)
        else:
            merged.append((start, end, label))
    return merged
