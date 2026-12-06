"""숫자 표기만 달라진 입력에 같은 마스킹 규칙이 적용되는지 확인한다."""

import re
from random import Random

import pytest

from app.services.input_masking import mask_text
from tests.test_input_masking_unicode import _UCD17_ZEROS

_ASCII_DIGITS = "0123456789"
_MASK = re.compile(r"\[(?:전화번호|이메일|주민등록번호|계좌번호|카드번호)\]")


def _decimal_chain_inputs() -> tuple[str, ...]:
    rng = Random(7412)
    words = ("계좌", "변경 전후 계좌", "카드", "전화", "주민", "금액", "날짜", "기록")
    separators = (" → ", ": ", " / ", "｜", ", ", " / 다음 ", " — ")
    emails = ("", "qa.team@example.invalid", '"qa team"＠exa\u200bmple.invalid', "qa7﹫desk2.invalid")
    earlier = ("9876543210", "1234567890123", "001231-3000000", "010-0000-0000", "4111-1111-1111-1111")
    later = ("20261205", "2026-12-05", "12345678원", "₩98,765,432", "202612051230", "20261206")
    cases = {"변경 전후 계좌 9876543210 → 20261205": None, "계좌 1234567890123: 12345678원": None}
    while len(cases) < 80:
        count = rng.randint(2, 4)
        parts = [rng.choice(words) + " " + "가" * rng.randrange(13), rng.choice(earlier)]
        for _ in range(count - 1):
            parts.append(rng.choice(separators))
            if email := rng.choice(emails):
                parts.extend((email, rng.choice(separators)))
            parts.append(rng.choice(later))
        cases["".join(parts)] = None
    return tuple(cases)


_DECIMAL_CHAINS = _decimal_chain_inputs()


def _hidden_decimal_positions(source: str, output: str, alphabet: str) -> set[int]:
    # Anchor all surviving literal chunks, not just digits that may repeat.
    chunks = _MASK.split(output)
    outside = {index for index, char in enumerate(source) if char in alphabet}
    assert source.startswith(chunks[0]) and source.endswith(chunks[-1])
    if len(chunks) == 1:
        assert source == output
        return set()

    def locate(original: str, literals: list[str]) -> set[int]:
        cursor = len(literals[0])
        survivors = {i for i in range(cursor) if original[i] in alphabet}
        for literal in literals[1:-1]:
            head = original.index(literal, cursor + 1)
            cursor = head + len(literal)
            survivors.update(i for i in range(head, cursor) if original[i] in alphabet)
        head = len(original) - len(literals[-1])
        assert head > cursor
        survivors.update(i for i in range(head, len(original)) if original[i] in alphabet)
        return survivors

    left = locate(source, chunks)
    right = {len(source) - 1 - i for i in locate(source[::-1], [chunk[::-1] for chunk in reversed(chunks)])}
    assert left == right, (source, output)
    return outside - left


@pytest.mark.parametrize("zero", _UCD17_ZEROS, ids=lambda zero: f"U+{zero:04X}")
def test_decimal_chains_keep_every_ascii_protected_position(zero: int) -> None:
    alphabet = "".join(chr(zero + digit) for digit in range(10))
    translate = str.maketrans(_ASCII_DIGITS, alphabet)
    for text in _DECIMAL_CHAINS:
        expected = _hidden_decimal_positions(text, mask_text(text), _ASCII_DIGITS)
        rendered = text.translate(translate)
        protected = _hidden_decimal_positions(rendered, mask_text(rendered), alphabet)
        assert expected <= protected, (text, rendered, sorted(expected - protected))


_ASCII_CASES = (
    "연락: 010-0000-0000",
    "연락: +82-10-0000-0000",
    "연락: 010-0000-0000 12:30",
    "합성 주민번호: 001231-3000000",
    "합성 계좌: 999-000-0001",
    "테스트 카드: 4111 1111 1111 1111",
    "카드 4111-1111-1111-1111 12/30",
    "2026-12-03T15:12:30+09:00",
    "합계 1,000,000,000원 또는 1000000000원, 수량 1000개, 제12장",
    "주소 예시로 15번 3층 4호, 8명 3회 2개",
    "가격: 4111111111111111원",
    "메일: 2026-12-03@example.invalid / 날짜: 2026-12-03",
    "문서: 제2장, 메일: qa7@example2.invalid, 끝!",
)
_QA_LEAD = "합성 기록 🧪：작업 항목과 안내 문구는 모두 그대로 유지합니다。\n" * 80
_QA_END = "\r\n" + "일반 문장 👩🏽\u200d💻：수량 ３개와 기호 ①은 원문 그대로입니다。\n" * 80 + "끝\u00a0"
_QA_CASES = (
    ("S07a", "합성：0100000001 / २장"),
    ("S07b", "합성：15880101 / २장"),
    ("S07c", "합성：0012313000000 / २장"),
    ("S07d", "합성：4111111111111111 / २장"),
    ("S07e", "합성：15880101, २장"),
    ("S07f-separated", "합성：4111111111111111 / 제२장"),
    ("S07f-phone-fullwidth", "합성：0100000001 / ２장"),
    ("S07f-representative-fullwidth", "합성：15880101 / ２장"),
    ("S07f-rrn-fullwidth", "합성：0012313000000 / ２장"),
    ("S07f-card-fullwidth", "합성：4111111111111111 / ２장"),
    ("N21", "묶음 제٢010-0000-0001로 문의"),
    ("N22", "혼합 전화〈0١０-०0０𝟘-0٠०１〉！"),
    ("N23", "전화：010-0000-0001٢장으로 이동"),
    ("N24", "답장〈7qa＠example.invalid٢건〉"),
    ("N25", "일정은 ٢٠٢٦-١٢-٠٦입니다。"),
    ("N26", "합계는 ١٬٠٠٠٬٠٠٠٬٠٠٠원 또는 ١٠٠٠٠٠٠٠٠٠원입니다。"),
    (
        "N27",
        _QA_LEAD
        + "전화〈010-0000-0001〉；메일〈7qa＠example.invalid〉；카드〈४१११-११११-११११-११११〉；합성 ID〈0012313000000〉。"
        + _QA_END,
    ),
    ("N28", "카드：4111111111111111 / २쪽부터"),
)


# 기준 커밋 5c22c133의 원문 입력에 대한 치환 위치. 항목이 없으면 원문을 그대로 반환했다.
_LEGACY_SPANS = {
    'S07a': ((3, 13, '[전화번호]'),),
    'S07b': ((3, 11, '[전화번호]'),),
    'S07c': ((3, 16, '[주민등록번호]'),),
    'S07d': ((3, 19, '[카드번호]'),),
    'S07e': ((3, 11, '[전화번호]'),),
    'S07f-separated': ((3, 19, '[카드번호]'),),
    'S07f-phone-fullwidth': ((3, 17, '[전화번호]'),),
    'S07f-representative-fullwidth': ((3, 15, '[계좌번호]'),),
    'S07f-rrn-fullwidth': ((3, 20, '[계좌번호]'),),
    'S07f-card-fullwidth': ((3, 23, '[계좌번호]'),),
    'N21': ((5, 18, '[전화번호]'),),
    'N23': ((3, 16, '[전화번호]'),),
    'N27': ((2883, 2896, '[전화번호]'), (2952, 2965, '[주민등록번호]')),
    'N28': ((3, 19, '[카드번호]'),),
    'fullwidth-1': ((4, 17, '[전화번호]'),),
    'fullwidth-2': ((4, 20, '[전화번호]'),),
    'fullwidth-3': ((4, 20, '[계좌번호]'),),
    'fullwidth-4': ((9, 23, '[주민등록번호]'),),
    'fullwidth-5': ((7, 19, '[계좌번호]'),),
    'fullwidth-6': ((8, 27, '[카드번호]'),),
    'fullwidth-7': ((3, 28, '[계좌번호]'),),
    'fullwidth-11': ((4, 20, '[카드번호]'),),
}
# 기준 커밋 5c22c133에 ASCII로 접은 입력을 넣어 얻은 좌표.
_FOLDED_QA_SPANS = {
    'S07a': ((3, 17, '[전화번호]'),),
    'S07b': ((3, 15, '[계좌번호]'),),
    'S07c': ((3, 20, '[계좌번호]'),),
    'S07d': ((3, 23, '[계좌번호]'),),
    'S07e': ((3, 14, '[계좌번호]'),),
    'S07f-separated': ((3, 19, '[카드번호]'),),
    'S07f-phone-fullwidth': ((3, 17, '[전화번호]'),),
    'S07f-representative-fullwidth': ((3, 15, '[계좌번호]'),),
    'S07f-rrn-fullwidth': ((3, 20, '[계좌번호]'),),
    'S07f-card-fullwidth': ((3, 23, '[계좌번호]'),),
    'N21': ((4, 18, '[계좌번호]'),),
    'N22': ((6, 19, '[전화번호]'),),
    'N23': ((3, 17, '[계좌번호]'),),
    'N24': ((3, 22, '[이메일]'),),
    'N25': (),
    'N26': (),
    'N27': ((2883, 2896, '[전화번호]'), (2901, 2920, '[이메일]'), (2925, 2944, '[카드번호]'), (2952, 2965, '[주민등록번호]')),
    'N28': ((3, 23, '[계좌번호]'),),
}
_FOLDED_ASCII_SPANS = (
    ((4, 17, '[전화번호]'),),
    ((4, 20, '[전화번호]'),),
    ((4, 20, '[계좌번호]'),),
    ((9, 23, '[주민등록번호]'),),
    ((7, 19, '[계좌번호]'),),
    ((8, 27, '[카드번호]'),),
    ((3, 28, '[계좌번호]'),),
    (),
    (),
    (),
    ((4, 20, '[카드번호]'),),
    ((4, 30, '[이메일]'),),
    ((13, 33, '[이메일]'),),
)
_PRIORITY = ("[이메일]", "[계좌번호]", "[전화번호]", "[카드번호]", "[주민등록번호]")
_CONSERVATIVE_AMOUNT_SPANS = {
    "N26": ((22, 32, "[계좌번호]"),),
    "arabic-indic-9": ((3, 16, "[계좌번호]"), (21, 31, "[계좌번호]")),
    "devanagari-9": ((3, 16, "[계좌번호]"), (21, 31, "[계좌번호]")),
}


@pytest.mark.parametrize(("case_id", "text"), [
    *(pytest.param(case_id, text, id=case_id) for case_id, text in _QA_CASES),
    *(
        pytest.param(case_id, text.translate(str.maketrans(_ASCII_DIGITS, digits)), id=case_id)
        for name, digits in (
            ("arabic-indic", "٠١٢٣٤٥٦٧٨٩"),
            ("devanagari", "०१२३४५६७८९"),
            ("fullwidth", "０１２３４５６７８９"),
        )
        for index, text in enumerate(_ASCII_CASES, start=1)
        for case_id in (f"{name}-{index}",)
    ),
])
def test_decimal_masking_preserves_base_spans_and_applies_ascii_rules(case_id: str, text: str) -> None:
    ascii_spans = (
        _FOLDED_QA_SPANS[case_id] if case_id in _FOLDED_QA_SPANS
        else _FOLDED_ASCII_SPANS[int(case_id.rsplit("-", 1)[1]) - 1]
    )

    # 인접한 문자 사이의 경계는 어느 한 치환이 양쪽을 덮을 때만 없앤다.
    labels: list[set[str]] = [set() for _ in text]
    joins: set[int] = set()
    extra_spans = _CONSERVATIVE_AMOUNT_SPANS.get(case_id, ())
    for start, end, marker in (*_LEGACY_SPANS.get(case_id, ()), *ascii_spans, *extra_spans):
        for index in range(start, end):
            labels[index].add(marker)
        joins.update(range(start + 1, end))
    expected: list[str] = []
    for index, char in enumerate(text):
        if index in joins:
            continue
        if not labels[index]:
            expected.append(char)
            continue
        end = index + 1
        while end in joins:
            end += 1
        expected.append(max(set.union(*labels[index:end]), key=_PRIORITY.index))
    assert mask_text(text) == "".join(expected)
