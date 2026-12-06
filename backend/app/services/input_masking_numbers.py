"""입력 마스킹에 쓰는 숫자 표기와 분류 규칙."""

import re
from datetime import date
from typing import Final
from unicodedata import category

from .input_masking_spans import MaskSpan
from .input_masking_unicode import BASE_JOINERS, GARAY_HYPHEN, UNICODE_JOINERS

_SCAN_NUMERIC: Final = str.maketrans("０１２３４５６７８９－＿．／，＋～（）", "0123456789-_./,+~()")
# Unicode 17.0.0 UCD의 십진 숫자(General_Category=Nd) 중 십진값이 0인 코드 포인트.
# 새 버전을 지원할 때 UnicodeData.txt의 해당 목록으로 갱신한다.
# https://www.unicode.org/Public/17.0.0/ucd/UnicodeData.txt
_UNICODE_17_DECIMAL_ZEROS: Final = (
    0x0030, 0x0660, 0x06F0, 0x07C0, 0x0966, 0x09E6, 0x0A66, 0x0AE6,
    0x0B66, 0x0BE6, 0x0C66, 0x0CE6, 0x0D66, 0x0DE6, 0x0E50, 0x0ED0,
    0x0F20, 0x1040, 0x1090, 0x17E0, 0x1810, 0x1946, 0x19D0, 0x1A80,
    0x1A90, 0x1B50, 0x1BB0, 0x1C40, 0x1C50, 0xA620, 0xA8D0, 0xA900,
    0xA9D0, 0xA9F0, 0xAA50, 0xABF0, 0xFF10, 0x104A0, 0x10D30, 0x10D40,
    0x11066, 0x110F0, 0x11136, 0x111D0, 0x112F0, 0x11450, 0x114D0, 0x11650,
    0x116C0, 0x116D0, 0x116DA, 0x11730, 0x118E0, 0x11950, 0x11BF0, 0x11C50,
    0x11D50, 0x11DA0, 0x11DE0, 0x11F50, 0x16130, 0x16A60, 0x16AC0, 0x16B50,
    0x16D70, 0x1CCF0, 0x1D7CE, 0x1D7D8, 0x1D7E2, 0x1D7EC, 0x1D7F6,
    0x1E140, 0x1E2F0, 0x1E4F0, 0x1E5F1, 0x1E950, 0x1FBF0,
)
_DECIMAL_FOLD: Final = {
    zero + value: ord("0") + value for zero in _UNICODE_17_DECIMAL_ZEROS for value in range(10)
}
_DECIMAL_BLOCK: Final = {
    zero + value: 0x0030 if zero == 0xFF10 else zero
    for zero in _UNICODE_17_DECIMAL_ZEROS for value in range(10)
}
DIGITS: Final = re.compile(r"[0-9]+")
# Colons separate time components; asterisks can already mark redacted digits.
_JOINER: Final = rf"(?:[\s.{re.escape(UNICODE_JOINERS.replace(GARAY_HYPHEN, ''))}−ㅡ~()+/,_·・]|에|다시)"
JOINED_DIGITS: Final = re.compile(rf"(?:{_JOINER}++[0-9]++)*+")
_BASE_JOINER: Final = rf"(?:[\s.{re.escape(BASE_JOINERS)}−ㅡ~()+/,_·・]|에|다시)"
BASE_JOINED_DIGITS: Final = re.compile(
    rf"(?:{_BASE_JOINER}++[0-9]++)*+"
)
_MAXIMAL_DIGITS: Final = re.compile(rf"{DIGITS.pattern}{JOINED_DIGITS.pattern}")
_OTHER_DECIMAL: Final = re.compile(
    "[" + "".join(f"{chr(zero)}-{chr(zero + 9)}" for zero in _UNICODE_17_DECIMAL_ZEROS
                  if zero not in (0x0030, 0xFF10)) + "]"
)
GROUPED_THOUSANDS: Final = re.compile(r"[0-9]{1,3}(?:,[0-9]{3})+")
WON_UNIT: Final = re.compile(r"(?:천|만|억)?원")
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
WON_IDENTIFIER_CONTEXT: Final = re.compile(r"계좌(?!로\s)|통장|전화|휴대폰|핸드폰|연락처|번호|카드|주민")
_TRANSACTION_CONTEXT: Final = re.compile(r"거래일시|일시|날짜|예약일|지급일|일정|입금|이체|환불|송금")
_DATE_CONTEXT: Final = frozenset(("거래일시", "일시", "날짜", "예약일", "지급일", "일정"))
PAREN_PREFIX: Final = re.compile(r"0[0-9]{1,3}\)\s*[0-9]")
_DOMESTIC_PHONE: Final = re.compile(r"(?:01[016789]|02|0[3-6][0-9]|070|080|050[0-9])[0-9]{7,8}")
_REPRESENTATIVE: Final = re.compile(r"1[5-8][0-9]{6}")
PARTIAL_RRN: Final = re.compile(r"[0-9]{6}[-.][1-8]")


def fold_decimal_digits(text: str) -> str:
    """탐지용 문자열의 십진 숫자를 원문과 같은 위치의 ASCII 숫자로 바꾼다."""
    return text if text.isascii() else text.translate(_DECIMAL_FOLD)


def segmented_digit_view(text: str, normalized: str) -> tuple[str, list[int]]:
    """문자 체계가 바뀌는 숫자 경계에 탐지 전용 구분자를 넣고 원문 위치를 기록한다."""
    cuts: list[int] = []
    for run in DIGITS.finditer(normalized):
        start, end = run.span()
        if end - start < 2 or text[start:end].isascii():
            continue
        previous = _DECIMAL_BLOCK[ord(text[start])]
        for index in range(start + 1, end):
            current = _DECIMAL_BLOCK[ord(text[index])]
            if current != previous:
                cuts.append(index)
            previous = current
    if not cuts:
        return normalized, []

    parts: list[str] = []
    offsets: list[int] = []
    head = 0
    for cut in cuts:
        parts.extend((normalized[head:cut], "\0"))
        offsets.extend(range(head, cut + 1))
        head = cut
    parts.append(normalized[head:])
    offsets.extend(range(head, len(text) + 1))
    return "".join(parts), offsets


def numeric_scan(text: str) -> str:
    """기준 숫자 탐지의 전각 숫자와 구분자를 바꾼다."""
    return text.translate(_SCAN_NUMERIC)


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
    return "".join(group.zfill(2) for group in DIGITS.findall(value))


def date_end(scan: str, start: int) -> int:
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


def has_identifier_word(context: str) -> bool:
    return _IDENTIFIER_CONTEXT.search(context) is not None


def identifier_context(context: str) -> bool:
    if has_identifier_word(context):
        return True
    # Transaction verbs can describe a genuine date; identifier labels cannot.
    terms = _TRANSACTION_CONTEXT.findall(context)
    return bool(terms) and terms[-1] not in _DATE_CONTEXT


def rrn_birth(digits: str) -> bool:
    return _valid_day("19" + digits[:6]) or _valid_day("20" + digits[:6])


def has_won_prefix(scan: str, start: int) -> bool:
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


def has_amount_ending(scan: str, end: int) -> bool:
    ending = _AMOUNT_ENDING.match(scan, end)
    return _is_amount_boundary(scan, end if ending is None else ending.end())


def classify_digits(digits: str) -> str:
    if len(digits) == 13 and digits[6] in "12345678" and rrn_birth(digits):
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


def conservative_numeric_spans(text: str, normalized: str) -> list[MaskSpan]:
    """ASCII·전각 밖의 숫자가 포함된 9자리 이상 구간은 예외 없이 가린다."""
    if text.isascii() or _OTHER_DECIMAL.search(text) is None:
        return []
    scan = numeric_scan(normalized.replace(GARAY_HYPHEN, "-"))
    spans: list[MaskSpan] = []
    for run in _MAXIMAL_DIGITS.finditer(scan):
        start, end = run.span()
        if end - start < 9 or _OTHER_DECIMAL.search(text, start, end) is None:
            continue
        digits = "".join(DIGITS.findall(run[0]))
        if len(digits) >= 9:
            label = "[계좌번호]" if GROUPED_THOUSANDS.fullmatch(run[0]) else classify_digits(digits)
            spans.append((start, end, label))
    return spans
