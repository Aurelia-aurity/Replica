"""이메일 마스킹 구간을 원문 좌표로 찾아낸다."""

import re
from typing import Final

from .input_masking_spans import MaskSpan, project_spans, union_spans
from .input_masking_unicode import BASE_EMAIL_TRANSPARENT, EMAIL_TRANSPARENT

_EMAIL_ATOM: Final = r"[A-Za-z0-9!#$%&'*+/=?^_`{|}~-]"
_NUMERIC_MARKER: Final = r"\[(?:전화번호|주민등록번호|계좌번호|카드번호)\]"
_EMAIL_LOCAL_ATOM: Final = rf"(?:{_EMAIL_ATOM}|{_NUMERIC_MARKER})"
_EMAIL_LOCAL: Final = rf"{_EMAIL_LOCAL_ATOM}++(?:\.{_EMAIL_LOCAL_ATOM}++)*+"
_DOMAIN_LABEL_DOT: Final = r"[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?\."
_TOP_LEVEL_LABEL: Final = r"(?:(?i:xn--)[A-Za-z0-9-]*[A-Za-z0-9]|[A-Za-z]{2,})"
_EMAIL_DOMAIN: Final = rf"(?:{_DOMAIN_LABEL_DOT})+{_TOP_LEVEL_LABEL}"
_BASE_EMAIL_DOMAIN: Final = rf"(?:{_DOMAIN_LABEL_DOT})+[A-Za-z]{{2,}}"
_LOCAL_RUN: Final = re.compile(rf"(?<!{_EMAIL_ATOM})(?<!{_EMAIL_ATOM}\.){_EMAIL_LOCAL}")
_LOCAL_AT_BOUNDARY: Final = re.compile(_EMAIL_LOCAL)
_DOMAIN: Final = re.compile(_EMAIL_DOMAIN)
_BASE_DOMAIN: Final = re.compile(_BASE_EMAIL_DOMAIN)
_DOMAIN_WORD_SUFFIX: Final = re.compile(r"[-_]+[A-Za-z0-9][A-Za-z0-9_-]*")
EMAIL_MARKER: Final = "[이메일]"
_EMAIL_FRAGMENT: Final = re.compile(
    rf"(?<={re.escape(EMAIL_MARKER)})(?:@{_EMAIL_DOMAIN}(?:{_DOMAIN_WORD_SUFFIX.pattern})?)+"
)
_BASE_EMAIL_FRAGMENT: Final = re.compile(
    rf"(?<={re.escape(EMAIL_MARKER)})(?:@{_BASE_EMAIL_DOMAIN}(?:{_DOMAIN_WORD_SUFFIX.pattern})?)+"
)
_EMAIL_TRANSPARENT: Final = re.compile("[" + re.escape(EMAIL_TRANSPARENT) + "]")
_BASE_EMAIL_TRANSPARENT: Final = re.compile("[" + re.escape(BASE_EMAIL_TRANSPARENT) + "]")
_FULLWIDTH_ASCII: Final = {code: code - 0xFEE0 for code in range(0xFF01, 0xFF5F)}
_QUOTE_TOKEN: Final = re.compile(r'["\\\r\n]')


def _email_matches(scan: str, *, base: bool) -> list[tuple[int, int]]:
    """Treat each gap between @ signs as one domain prefix and one local suffix."""
    ats = [match.start() for match in re.finditer("@", scan)]
    if not ats:
        return []
    limits = [*ats, len(scan)]
    domain_pattern = _BASE_DOMAIN if base else _DOMAIN
    domains = [domain_pattern.match(scan, at + 1, limit) for at, limit in zip(ats, limits[1:], strict=True)]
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
        if base:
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
                if domain_pattern.fullmatch(scan, at + 1, split):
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


def email_spans(text: str, *, base: bool = False) -> list[tuple[int, int]]:
    """Ignore invisible separators only during matching; render from the original."""
    if "@" not in text:
        return []
    transparent = _BASE_EMAIL_TRANSPARENT if base else _EMAIL_TRANSPARENT
    if transparent.search(text) is None:
        return _email_matches(text, base=base)
    scan, offsets = _without_transparent(text, transparent)
    return [(offsets[start], offsets[end - 1] + 1) for start, end in _email_matches(scan, base=base)]


def _without_transparent(text: str, transparent: re.Pattern[str]) -> tuple[str, list[int]]:
    """탐지용 문자열과 남은 각 문자의 원문 위치를 반환한다."""
    offsets: list[int] = []
    chunks: list[str] = []
    head = 0
    for hidden in transparent.finditer(text):
        end = hidden.start()
        offsets.extend(range(head, end))
        chunks.append(text[head:end])
        head = hidden.end()
    offsets.extend(range(head, len(text)))
    chunks.append(text[head:])
    return "".join(chunks), offsets


def email_fragment_spans(text: str, *, base: bool = False) -> list[MaskSpan]:
    """마커 뒤에 붙은 이메일 조각의 삭제 구간을 반환한다."""
    pattern = _BASE_EMAIL_FRAGMENT if base else _EMAIL_FRAGMENT
    return [(match.start(), match.end(), "") for match in pattern.finditer(text)]


def email_only_spans(text: str) -> list[MaskSpan]:
    return [(start, end, EMAIL_MARKER) for start, end in email_spans(text)]


def _quoted_email_spans(scan: str) -> list[MaskSpan]:
    """따옴표의 이스케이프를 건너뛰고 같은 줄의 닫는 따옴표 뒤에서 도메인을 찾는다."""
    if '"' not in scan:
        return []
    spans: list[MaskSpan] = []
    opening: int | None = None
    escaped_until = 0
    for token in _QUOTE_TOKEN.finditer(scan):
        if token.start() < escaped_until:
            continue
        if token[0] in ("\r", "\n"):
            opening = None
        elif token[0] == "\\" and opening is not None:
            next_char = scan[token.end():token.end() + 1]
            if next_char and " " <= next_char <= "~":
                escaped_until = token.end() + 1
            else:
                opening = None
        elif token[0] == '"':
            at = token.end()
            if opening is not None and scan.startswith("@", at):
                domain = _DOMAIN.match(scan, at + 1)
                if domain is not None:
                    spans.append((opening, domain.end(), EMAIL_MARKER))
                    opening = None
                    continue
            opening = token.start()
    return spans


def additional_email_spans(text: str) -> list[MaskSpan]:
    """기존 주소 탐지를 그대로 두고 따옴표 로컬부와 전각 주소를 추가로 검사한다."""
    if "@" not in text:
        return []
    folded = text if text.isascii() else text.translate(_FULLWIDTH_ASCII)
    if '"' in folded and _EMAIL_TRANSPARENT.search(folded) is not None:
        scan, offsets = _without_transparent(folded, _EMAIL_TRANSPARENT)
        quoted = [(offsets[start], offsets[end - 1] + 1, label) for start, end, label in _quoted_email_spans(scan)]
    else:
        quoted = _quoted_email_spans(folded)
    if folded == text:
        return quoted
    wide = project_spans(folded, (email_only_spans, email_fragment_spans))
    return union_spans(wide, quoted)
