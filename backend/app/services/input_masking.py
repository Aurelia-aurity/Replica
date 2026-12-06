"""Mask structured PII in AI input, not names or addresses."""

from collections.abc import Mapping, Sequence
from typing import Final, NotRequired, TypedDict

from .input_masking_detection import detection_spans, original_context
from .input_masking_email import additional_email_spans, email_fragment_spans, email_only_spans, email_spans
from .input_masking_numbers import conservative_numeric_spans, fold_decimal_digits, has_identifier_word, segmented_digit_view
from .input_masking_spans import MaskSpan, project_spans, render_spans, union_spans
from .input_masking_unicode import GARAY_HYPHEN

_AT_FOLD: Final = str.maketrans("＠﹫", "@@")


class HistoryEntry(TypedDict):
    user: str
    assistant: str


class EvidenceEntry(TypedDict):
    chunk_id: str
    record_id: str
    text_version_id: str
    speaker_role: str
    content: str


class SpeechStyle(TypedDict):
    tone: list[str]
    address_terms: list[str]
    sentence_endings: list[str]
    frequent_expressions: list[str]


class StyleContent(TypedDict):
    schema_version: int
    speech_style: SpeechStyle
    conversation_habits: list[str]
    limitations: list[str]


class StyleProfile(TypedDict):
    id: str
    version: int
    source_revision: int
    source_snapshot_id: str
    content: StyleContent


class PersonaNames(TypedDict):
    display_name: str
    provider_address: str | None


class MaskedRequestFields(TypedDict):
    message: str
    history: list[HistoryEntry]
    evidence: list[dict[str, object]]
    style_profile: NotRequired[StyleProfile]
    persona: NotRequired[PersonaNames]


def mask_text(text: str) -> str:
    """Mask the union of original, normalized and digit-segmented spans."""
    folded = fold_decimal_digits(text)
    merged = _masking_spans(text, folded)
    if folded != text:
        # Reuse the full ASCII decision sequence, including subsequent passes.
        # Decimal folding is one-to-one, so those spans already use source offsets.
        merged = union_spans(merged, _masking_spans(folded, folded))
    if has_identifier_word(text):
        merged = union_spans(merged, _masking_spans(text, folded, use_raw=True))
        if folded != text:
            merged = union_spans(merged, _masking_spans(folded, folded, use_raw=True))
    return render_spans(text, merged)


def _masking_spans(text: str, folded: str, *, use_raw: bool = False) -> list[MaskSpan]:
    normalized = folded.translate(_AT_FOLD)
    base_fragment = lambda scan: email_fragment_spans(scan, base=True)
    if use_raw:
        def sourced_detection(scan: str, origins: Sequence[int | None]) -> list[MaskSpan]:
            def raw(start: int) -> str:
                offset = origins[start]
                return "" if offset is None else original_context(text, offset)

            return detection_spans(scan, raw_context=raw)

        legacy = project_spans(text, (base_fragment,), sourced_pass=sourced_detection)
    else:
        legacy = project_spans(text, (detection_spans, base_fragment))
    passes = (email_only_spans, email_fragment_spans)
    merged = legacy
    extra_emails = additional_email_spans(normalized)
    if extra_emails:
        merged = union_spans(merged, extra_emails)
    views = (normalized, normalized.replace(GARAY_HYPHEN, "-")) if GARAY_HYPHEN in normalized else (normalized,)

    for view in views:
        if view == text and not extra_emails and email_spans(view) == email_spans(view, base=True) and (
            email_fragment_spans(view) == email_fragment_spans(view, base=True)
        ):
            continue
        view_emails = extra_emails if view == normalized else additional_email_spans(view)
        def raw(start: int) -> str:
            return original_context(text, start)

        first = detection_spans(view, original=raw, extra_emails=view_emails, raw_context=raw if use_raw else None)
        detected = project_spans(view, passes, first=first)
        merged = union_spans(merged, detected)
        segmented, offsets = segmented_digit_view(text, view)
        if offsets:
            def segmented_raw(start: int) -> str:
                return original_context(text, offsets[start])

            first = detection_spans(
                segmented, original=segmented_raw, raw_context=segmented_raw if use_raw else None,
                extra_emails=additional_email_spans(segmented),
            )
            extra = [
                (offsets[start], offsets[end], label)
                for start, end, label in project_spans(segmented, passes, first=first)
            ]
            merged = union_spans(merged, extra)
    conservative = conservative_numeric_spans(text, normalized)
    return union_spans(merged, conservative) if conservative else merged


def mask_request_fields(
    message: str, history: list[HistoryEntry], evidence: Sequence[Mapping[str, object]],
    *, style_profile: StyleProfile | None = None, persona: PersonaNames | None = None,
) -> MaskedRequestFields:
    """Mask input text, evidence content and style arrays, not metadata or names."""
    result: MaskedRequestFields = {
        "message": mask_text(message),
        "history": [
            {"user": mask_text(entry["user"]), "assistant": mask_text(entry["assistant"])}
            for entry in history
        ],
        "evidence": [
            {
                key: mask_text(value) if key == "content" and isinstance(value, str) else value
                for key, value in entry.items()
            }
            for entry in evidence
        ],
    }
    if style_profile is not None:
        def mask_array(values: list[str]) -> list[str]:
            # The AI parser rejects duplicate strings, including collisions
            # introduced by mapping distinct identifiers to one placeholder.
            return list(dict.fromkeys(map(mask_text, values)))

        content = style_profile["content"]
        speech = content["speech_style"]
        result["style_profile"] = {
            **style_profile,
            "content": {
                **content,
                "speech_style": {
                    "tone": mask_array(speech["tone"]),
                    "address_terms": mask_array(speech["address_terms"]),
                    "sentence_endings": mask_array(speech["sentence_endings"]),
                    "frequent_expressions": mask_array(speech["frequent_expressions"]),
                },
                "conversation_habits": mask_array(content["conversation_habits"]),
                "limitations": mask_array(content["limitations"]),
            },
        }
    if persona is not None:
        result["persona"] = {**persona}
    return result
