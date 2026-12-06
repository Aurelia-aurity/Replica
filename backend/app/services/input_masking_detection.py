"""숫자와 이메일이 겹치는 입력의 치환 구간을 계산한다."""

from collections.abc import Callable
from typing import Final

from .input_masking_email import EMAIL_MARKER, email_spans
from .input_masking_numbers import (
    BASE_JOINED_DIGITS,
    DIGITS,
    GROUPED_THOUSANDS,
    JOINED_DIGITS,
    PAREN_PREFIX,
    PARTIAL_RRN,
    WON_IDENTIFIER_CONTEXT,
    WON_UNIT,
    classify_digits,
    date_end,
    has_amount_ending,
    has_identifier_word,
    has_won_prefix,
    identifier_context,
    numeric_scan,
    rrn_birth,
)
from .input_masking_spans import MaskSpan, union_spans

_CONTEXT_WIDTH: Final = 12


def original_context(text: str, start: int) -> str:
    """원문에 적힌 대괄호 안의 식별자도 문맥에 포함한다."""
    return text[max(0, start - _CONTEXT_WIDTH):start]


def _context_tail(
    text: str, start: int, emails: list[tuple[int, int]], email_index: int,
    head: int = 0, emitted_tail: str = "",
) -> str:
    """Read the preceding window in original coordinates, counting emails as markers."""
    tail = ""
    while len(tail) < _CONTEXT_WIDTH and email_index:
        email_start, email_end = emails[email_index - 1]
        boundary = max(head, start - (_CONTEXT_WIDTH - len(tail)))
        if email_end <= boundary or email_start < head:
            break
        tail = EMAIL_MARKER + text[email_end:start] + tail
        start = email_start
        email_index -= 1
    prefix = emitted_tail + text[max(head, start - _CONTEXT_WIDTH):start] + tail
    return prefix[-_CONTEXT_WIDTH:]


def _numeric_spans(
    folded: str, emails: list[tuple[int, int]], original: Callable[[int], str] | None,
    raw_context: Callable[[int], str] | None,
) -> list[MaskSpan]:
    scan = numeric_scan(folded)
    joiner = BASE_JOINED_DIGITS if original is None else JOINED_DIGITS
    spans: list[tuple[int, int, str]] = []
    pos = head = email_index = 0
    emitted_tail = neutral_tail = ""
    while (first := DIGITS.search(scan, pos)) is not None:
        start = first.start()
        end = joiner.match(scan, first.end()).end()
        temporal_end = date_end(scan, start)
        if temporal_end > end:
            end = joiner.match(scan, temporal_end).end()
        pos = end
        value = scan[start:end]
        digits = "".join(DIGITS.findall(value))
        if len(digits) < 7:
            continue
        while email_index < len(emails) and emails[email_index][1] <= start:
            email_index += 1
        email_context = _context_tail(folded, start, emails, email_index)
        if original is None:
            original_context = email_context
        else:
            original_context = original(start)
        rendered_context = _context_tail(folded, start, emails, email_index, head, emitted_tail)
        # A later call sees only the rendered string, with no provenance.
        # Check both views now; only the known replacement is blanked.
        neutral_context = _context_tail(folded, start, emails, email_index, head, neutral_tail)
        raw_identifier = raw_context is not None and has_identifier_word(raw_context(start))
        grouped_thousands = GROUPED_THOUSANDS.fullmatch(value) is not None
        label = "[계좌번호]" if grouped_thousands else classify_digits(digits)
        if label == "[계좌번호]" and not digits.startswith("0") and (
            grouped_thousands or value.isdigit()
        ) and not (
            raw_identifier or WON_IDENTIFIER_CONTEXT.search(original_context) or WON_IDENTIFIER_CONTEXT.search(rendered_context)
            or WON_IDENTIFIER_CONTEXT.search(neutral_context)
            or (original is not None and WON_IDENTIFIER_CONTEXT.search(email_context))
        ):
            unit = WON_UNIT.match(scan, end)
            if unit is not None and has_amount_ending(scan, unit.end()):
                continue
            if unit is None and has_amount_ending(scan, end) and has_won_prefix(scan, start):
                continue
        # Use the already-rendered prefix so reapplying the mask sees the
        # same context even when earlier spans changed length.
        if ("," in value or label == "[계좌번호]") and temporal_end == end and not (
            raw_identifier or identifier_context(original_context) or identifier_context(rendered_context)
            or identifier_context(neutral_context)
            or (original is not None and identifier_context(email_context))
        ):
            continue
        if PARTIAL_RRN.fullmatch(value) and rrn_birth(digits) and scan.startswith("******", end):
            pos = end = end + 6
            label = "[주민등록번호]"
        if start > head:
            if scan[start - 1] == "+":
                start -= 1
            elif scan[start - 1] == "(" and PAREN_PREFIX.match(value):
                start -= 1
        prefix = folded[head:start]
        spans.append((start, end, label))
        emitted_tail = (emitted_tail + prefix[-20:] + label)[-20:]
        neutral_tail = (neutral_tail + prefix[-20:] + " " * len(label))[-20:]
        head = end
    return spans


def detection_spans(
    text: str, *, original: Callable[[int], str] | None = None, extra_emails: list[MaskSpan] | None = None,
    raw_context: Callable[[int], str] | None = None,
) -> list[MaskSpan]:
    """Return merged numeric and email spans for one detection pass."""
    emails = email_spans(text, base=original is None)
    email_masks = [(start, end, EMAIL_MARKER) for start, end in emails]
    context_emails = (
        [(start, end) for start, end, _ in union_spans(email_masks, extra_emails)]
        if extra_emails else emails
    )
    spans = _numeric_spans(text, context_emails, original, raw_context)
    spans.extend(email_masks)
    merged: list[MaskSpan] = []
    separators: dict[int, list[tuple[int, int, int]]] = {}
    for start, end, label in sorted(spans):
        if merged and start < merged[-1][1]:
            previous_start, previous_end, previous_label = merged[-1]
            if label == EMAIL_MARKER and previous_end < end and text[previous_end] == "/":
                # Keep a slash separating a completed numeric span from the address.
                replacement = previous_label + "/" + EMAIL_MARKER
                separators.setdefault(previous_start, []).append((previous_end, previous_end + 1, len(previous_label)))
            elif label == EMAIL_MARKER and previous_start < start and text[start - 1].isspace():
                # A numeric local part can extend the original joined span.
                prefix = text[previous_start:start]
                separator = prefix[len(prefix.rstrip()):]
                digits = "".join(DIGITS.findall(numeric_scan(prefix)))
                if len(digits) >= 7:
                    numeric_marker = classify_digits(digits)
                    replacement = numeric_marker + separator + label
                    separators[previous_start] = [(start - len(separator), start, len(numeric_marker))]
                else:
                    replacement = label
                    separators.pop(previous_start, None)
            elif previous_label.endswith(EMAIL_MARKER):
                replacement = previous_label
            else:
                replacement = EMAIL_MARKER
                separators.pop(previous_start, None)
            merged[-1] = (previous_start, max(previous_end, end), replacement)
        else:
            merged.append((start, end, label))
    result: list[MaskSpan] = []
    for start, end, label in merged:
        head = start
        label_head = 0
        for left, right, position in separators.get(start, ()):
            result.append((head, left, label[label_head:position]))
            head = right
            label_head = position + right - left
        result.append((head, end, label[label_head:]))
    return result
