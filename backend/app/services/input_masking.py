"""Mask structured PII in AI input, not names or addresses."""

import re
import sys
from collections.abc import Mapping, Sequence
from datetime import date
from typing import Final, NotRequired, TypedDict
from unicodedata import category

_EMAIL_ATOM: Final = r"[A-Za-z0-9!#$%&'*+/=?^_`{|}~-]"
_NUMERIC_MARKER: Final = r"\[(?:전화번호|주민등록번호|계좌번호|카드번호)\]"
_EMAIL_LOCAL_ATOM: Final = rf"(?:{_EMAIL_ATOM}|{_NUMERIC_MARKER})"
_EMAIL_LOCAL: Final = rf"{_EMAIL_LOCAL_ATOM}++(?:\.{_EMAIL_LOCAL_ATOM}++)*+"
_DOMAIN_LABEL_DOT: Final = r"[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?\."
_EMAIL_DOMAIN: Final = rf"(?:{_DOMAIN_LABEL_DOT})+[A-Za-z]{{2,}}"
_LOCAL_RUN: Final = re.compile(rf"(?<!{_EMAIL_ATOM})(?<!{_EMAIL_ATOM}\.){_EMAIL_LOCAL}")
_LOCAL_AT_BOUNDARY: Final = re.compile(_EMAIL_LOCAL)
_DOMAIN: Final = re.compile(_EMAIL_DOMAIN)
_DOMAIN_WORD_SUFFIX: Final = re.compile(r"[-_]+[A-Za-z0-9][A-Za-z0-9_-]*")
_EMAIL_MARKER: Final = "[이메일]"
_EMAIL_FRAGMENT: Final = re.compile(
    rf"(?<={re.escape(_EMAIL_MARKER)})(?:@{_EMAIL_DOMAIN}(?:{_DOMAIN_WORD_SUFFIX.pattern})?)+"
)
_SCAN_NUMERIC: Final = str.maketrans("０１２３４５６７８９－＿．／，＋～（）", "0123456789-_./,+~()")
_DIGITS: Final = re.compile(r"[0-9]+")
_UNICODE_JOINERS: Final = "".join(
    chr(code) for code in range(sys.maxunicode + 1) if category(chr(code)) in {"Cf", "Pd", "Zs"}
)
_EMAIL_TRANSPARENT: Final = re.compile(
    "[" + re.escape("".join(char for char in _UNICODE_JOINERS if char != " " and category(char) in {"Cf", "Zs"})) + "]"
)
# Colons separate time components; asterisks can already mark redacted digits.
_JOINER: Final = rf"(?:[\s.{re.escape(_UNICODE_JOINERS)}−ㅡ~()+/,_·・]|에|다시)"
_JOINED_DIGITS: Final = re.compile(rf"(?:{_JOINER}++[0-9]++)*+")
_GROUPED_THOUSANDS: Final = re.compile(r"[0-9]{1,3}(?:,[0-9]{3})+")
_WON_UNIT: Final = re.compile(r"(?:천|만|억)?원")
_AMOUNT_ENDING: Final = re.compile(
    r"이었어|이었다|입니다|이에요|이라고|이고|인데|이야|이요|이나|이래|이라|이었|이면|"
    r"까지|부터|짜리|정도|보다|에서|으로|밖에|가량|어치|[이을를가은는의과도로만씩쯤]"
)
_KOREAN_DAY: Final = r"[0-9]{4}년\s*[0-9]{1,2}월\s*[0-9]{1,2}일"
_DAY: Final = (
    rf"(?:{_KOREAN_DAY}|(?:19|20)[0-9]{{6}}|[0-9]{{4}}(?:"
    r"-[0-9]{1,2}-[0-9]{1,2}|\.\s*[0-9]{1,2}\.\s*[0-9]{1,2}|/[0-9]{1,2}/[0-9]{1,2}))"
)
_HOUR: Final = r"(?:[01]?[0-9]|2[0-3])"
_COMPACT_CLOCK: Final = r"(?:[01][0-9]|2[0-3])[0-5][0-9](?:[0-5][0-9])?"
_CLOCK: Final = rf"(?:{_HOUR}:[0-5][0-9](?::[0-5][0-9](?:\.[0-9]{{1,9}}(?![0-9]))?)?|{_COMPACT_CLOCK})"
_KOREAN_CLOCK: Final = rf"{_HOUR}시(?:\s*[0-5]?[0-9]분)?"
_DATE_SPAN: Final = re.compile(
    rf"(?P<first>{_DAY})(?![0-9])(?:"
    rf"\s*[~–—－-]\s*(?P<last>{_DAY}|[0-9]{{1,2}})(?![0-9])"
    rf"|(?:\s+|T){_CLOCK}(?![0-9:])(?:Z|[+-](?:[01][0-9]|2[0-3]):[0-5][0-9])?"
    rf"|\s+{_KOREAN_CLOCK}"
    r")?"
)
_COMPACT_DATETIME: Final = re.compile(rf"(?P<day>(?:19|20)[0-9]{{6}}){_CLOCK}(?![0-9:])")
_IDENTIFIER_CONTEXT: Final = re.compile(r"계좌|통장|전화|휴대폰|핸드폰|연락처|번호|카드|주민")
_WON_IDENTIFIER_CONTEXT: Final = re.compile(r"계좌(?!로\s)|통장|전화|휴대폰|핸드폰|연락처|번호|카드|주민")
_TRANSACTION_CONTEXT: Final = re.compile(r"거래일시|일시|날짜|예약일|지급일|일정|입금|이체|환불|송금")
_DATE_CONTEXT: Final = frozenset(("거래일시", "일시", "날짜", "예약일", "지급일", "일정"))
_PLACEHOLDER: Final = re.compile(r"\[(?:전화번호|이메일|주민등록번호|계좌번호|카드번호)\]")
_CONTEXT_WIDTH: Final = 12
_PAREN_PREFIX: Final = re.compile(r"0[0-9]{1,3}\)\s*[0-9]")
_DOMESTIC_PHONE: Final = re.compile(r"(?:01[016789]|02|0[3-6][0-9]|070|080|050[0-9])[0-9]{7,8}")
_REPRESENTATIVE: Final = re.compile(r"1[5-8][0-9]{6}")
_PARTIAL_RRN: Final = re.compile(r"[0-9]{6}[-.][1-8]")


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


def _luhn_valid(digits: str) -> bool:
    tally = 0
    for index, digit in enumerate(reversed(digits)):
        value = int(digit) * (2 if index % 2 else 1)
        tally += value - 9 if value > 9 else value
    return tally % 10 == 0


def _valid_day(digits: str) -> bool:
    try:
        date(int(digits[:4]), int(digits[4:6]), int(digits[6:]))
    except ValueError:
        return False
    return True


def _day_digits(value: str) -> str:
    return "".join(group.zfill(2) for group in _DIGITS.findall(value))


def _date_end(scan: str, start: int) -> int:
    compact = _COMPACT_DATETIME.match(scan, start)
    if compact is not None and _valid_day(compact["day"]):
        return compact.end()
    matched = _DATE_SPAN.match(scan, start)
    if matched is None:
        return start
    first = _day_digits(matched["first"])
    if not _valid_day(first):
        return start
    last = matched["last"]
    if last is not None:
        last_digits = _day_digits(last)
        if not _valid_day(first[:6] + last_digits if len(last_digits) == 2 else last_digits):
            return start
    return matched.end()


def _identifier_context(context: str) -> bool:
    if _IDENTIFIER_CONTEXT.search(context):
        return True
    # Transaction verbs can describe a genuine date; identifier labels cannot.
    terms = _TRANSACTION_CONTEXT.findall(context)
    return bool(terms) and terms[-1] not in _DATE_CONTEXT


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
        tail = _EMAIL_MARKER + text[email_end:start] + tail
        start = email_start
        email_index -= 1
    # Include any marker crossing the left edge before trimming the window.
    prefix = emitted_tail + text[max(head, start - _CONTEXT_WIDTH - 8):start] + tail
    return _PLACEHOLDER.sub(lambda marker: " " * len(marker[0]), prefix)[-_CONTEXT_WIDTH:]


def _rrn_birth(digits: str) -> bool:
    return _valid_day("19" + digits[:6]) or _valid_day("20" + digits[:6])


def _has_won_prefix(scan: str, start: int) -> bool:
    index = start - 1
    while index >= 0 and scan[index].isspace():
        index -= 1
    if index >= 0 and scan[index] in "+-−":
        index -= 1
        while index >= 0 and scan[index].isspace():
            index -= 1
    return index >= 0 and scan[index] == "₩"


def _is_amount_boundary(scan: str, end: int) -> bool:
    return end == len(scan) or scan[end].isspace() or category(scan[end]).startswith("P")


def _has_amount_ending(scan: str, end: int) -> bool:
    ending = _AMOUNT_ENDING.match(scan, end)
    return _is_amount_boundary(scan, end if ending is None else ending.end())


def _label(digits: str) -> str:
    if len(digits) == 13 and digits[6] in "12345678" and _rrn_birth(digits):
        return "[주민등록번호]"
    local = digits
    if digits.startswith("82") and len(digits) >= 10:
        national = digits[2:]
        local = national if national.startswith("0") else "0" + national
    if _DOMESTIC_PHONE.fullmatch(local) or _REPRESENTATIVE.fullmatch(digits):
        return "[전화번호]"
    if 13 <= len(digits) <= 19 and _luhn_valid(digits):
        return "[카드번호]"
    return "[계좌번호]"


def _numeric_spans(text: str, emails: list[tuple[int, int]]) -> list[tuple[int, int, str]]:
    scan = text.translate(_SCAN_NUMERIC)
    spans: list[tuple[int, int, str]] = []
    pos = head = email_index = 0
    emitted_tail = ""
    while (first := _DIGITS.search(scan, pos)) is not None:
        start = first.start()
        end = _JOINED_DIGITS.match(scan, first.end()).end()
        temporal_end = _date_end(scan, start)
        if temporal_end > end:
            end = _JOINED_DIGITS.match(scan, temporal_end).end()
        pos = end
        value = scan[start:end]
        digits = "".join(_DIGITS.findall(value))
        if len(digits) < 7:
            continue
        while email_index < len(emails) and emails[email_index][1] <= start:
            email_index += 1
        original_context = _context_tail(text, start, emails, email_index)
        rendered_context = _context_tail(text, start, emails, email_index, head, emitted_tail)
        grouped_thousands = _GROUPED_THOUSANDS.fullmatch(value) is not None
        label = "[계좌번호]" if grouped_thousands else _label(digits)
        if label == "[계좌번호]" and not digits.startswith("0") and (grouped_thousands or value.isdigit()) and not (
            _WON_IDENTIFIER_CONTEXT.search(original_context) or _WON_IDENTIFIER_CONTEXT.search(rendered_context)
        ):
            unit = _WON_UNIT.match(scan, end)
            if unit is not None and _has_amount_ending(scan, unit.end()):
                continue
            if unit is None and _has_amount_ending(scan, end) and _has_won_prefix(scan, start):
                continue
        # Use the already-rendered prefix so reapplying the mask sees the
        # same context even when earlier spans changed length.
        if ("," in value or label == "[계좌번호]") and temporal_end == end and not (
            _identifier_context(original_context) or _identifier_context(rendered_context)
        ):
            continue
        if _PARTIAL_RRN.fullmatch(value) and _rrn_birth(digits) and scan.startswith("******", end):
            pos = end = end + 6
            label = "[주민등록번호]"
        if start > head:
            if scan[start - 1] == "+":
                start -= 1
            elif scan[start - 1] == "(" and _PAREN_PREFIX.match(value):
                start -= 1
        prefix = text[head:start]
        spans.append((start, end, label))
        emitted_tail = (emitted_tail + prefix[-20:] + label)[-20:]
        head = end
    return spans


def _email_matches(scan: str) -> list[tuple[int, int]]:
    """Treat each gap between @ signs as one domain prefix and one local suffix."""
    ats = [match.start() for match in re.finditer("@", scan)]
    if not ats:
        return []
    limits = [*ats, len(scan)]
    domains = [_DOMAIN.match(scan, at + 1, limit) for at, limit in zip(ats, limits[1:], strict=True)]
    matches: list[tuple[int, int]] = []
    head = 0
    for index, at in enumerate(ats):
        domain = domains[index]
        if domain is None:
            head = at + 1
            continue
        local = _LOCAL_AT_BOUNDARY.match(scan, head, at)
        if local is None or local.end() != at:
            local = next((run for run in _LOCAL_RUN.finditer(scan, head, at) if run.end() == at), None)
        if local is None:
            head = at + 1
            continue
        start = local.start()
        while start + 1 < at and scan[start] == "_":
            start += 1
        end = domain.end()
        limit = limits[index + 1]
        next_local = None
        if index + 1 < len(ats) and domains[index + 1] is not None:
            if end + 1 < limit and not scan[end].isalnum():
                next_local = _LOCAL_AT_BOUNDARY.fullmatch(scan, end + 1, limit)
            if next_local is None and end == limit:
                # In a dot chain the last local atom can look like the TLD.
                split = scan.rfind(".", at + 1, end)
                if _DOMAIN.fullmatch(scan, at + 1, split):
                    end = split
                    next_local = _LOCAL_AT_BOUNDARY.fullmatch(scan, split + 1, limit)
        if next_local is not None:
            head = next_local.start()
        else:
            suffix = _DOMAIN_WORD_SUFFIX.match(scan, end, limit)
            if suffix is not None:
                end = suffix.end()
            head = end
        matches.append((start, end))
    return matches


def _email_spans(text: str) -> list[tuple[int, int]]:
    """Ignore invisible separators only during matching; render from the original."""
    if "@" not in text:
        return []
    if _EMAIL_TRANSPARENT.search(text) is None:
        return _email_matches(text)
    offsets: list[int] = []
    chunks: list[str] = []
    head = 0
    for hidden in _EMAIL_TRANSPARENT.finditer(text):
        end = hidden.start()
        offsets.extend(range(head, end))
        chunks.append(text[head:end])
        head = hidden.end()
    offsets.extend(range(head, len(text)))
    chunks.append(text[head:])
    return [(offsets[start], offsets[end - 1] + 1) for start, end in _email_matches("".join(chunks))]


def _mask_once(text: str) -> str:
    """Render one set of merged numeric and email spans."""
    emails = _email_spans(text)
    spans = _numeric_spans(text, emails)
    spans.extend((start, end, _EMAIL_MARKER) for start, end in emails)
    merged: list[tuple[int, int, str]] = []
    for start, end, label in sorted(spans):
        if merged and start < merged[-1][1]:
            previous_start, previous_end, previous_label = merged[-1]
            if label == _EMAIL_MARKER and previous_end < end and text[previous_end] == "/":
                # Keep a slash separating a completed numeric span from the address.
                replacement = previous_label + "/" + _EMAIL_MARKER
            elif label == _EMAIL_MARKER and previous_start < start and text[start - 1].isspace():
                # A numeric local part can extend the original joined span.
                prefix = text[previous_start:start]
                separator = prefix[len(prefix.rstrip()):]
                digits = "".join(_DIGITS.findall(prefix.translate(_SCAN_NUMERIC)))
                replacement = _label(digits) + separator + label if len(digits) >= 7 else label
            elif previous_label.endswith(_EMAIL_MARKER):
                replacement = previous_label
            else:
                replacement = _EMAIL_MARKER
            merged[-1] = (previous_start, max(previous_end, end), replacement)
        else:
            merged.append((start, end, label))
    result: list[str] = []
    head = 0
    for start, end, label in merged:
        result.extend((text[head:start], label))
        head = end
    result.append(text[head:])
    return _EMAIL_FRAGMENT.sub("", "".join(result))


def mask_text(text: str) -> str:
    """Mask identifiers using the context produced by earlier replacements."""
    # A merged span can bring an identifier label into the next span's window.
    for _ in range(text.count("@") + 3):
        masked = _mask_once(text)
        if masked == text:
            return masked
        text = masked
    return text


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
