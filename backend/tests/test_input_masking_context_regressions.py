"""기준판이 보호한 숫자가 앞부분의 새 마스킹으로 다시 드러나지 않아야 한다."""

from random import Random
import re

import pytest

from app.services.input_masking import mask_text

_CONTEXT_WORDS = ("계좌", "카드", "전화", "주민")
_PREFIX_SPANS = (
    "a@bc", "ab@cd", "q@abcd", "a@b.cc", "q@desk.invalid", "a＠bc",
    '"q"@a.bc', "12345678", "001231-3******", "[이메일]",
)
_NUMBERS = ("202612051230", "123456789원", "2026-12-05", "₩987654321", "20261205")
_TARGET = re.compile(r"(?:₩)?\[(?:계좌번호|카드번호|전화번호|주민등록번호)\](?:원)?")
# 5c22c133의 실제 반환값으로 고정한 좌표: 인덱스의 비트가 켜져 있으면 끝 숫자 구간 전체가 가려졌다.
_BASE_HIDDEN = 0xB800005EE0003F7B82FFF82E0FFFF7FFFE0F83FFFFFFF


def boundary_cases(word: str) -> tuple[str, ...]:
    """여러 길이의 앞 구간과 문맥 단어를 12자 경계 안팎에 놓는다."""
    rng = Random(7410)
    return tuple(
        f"{word} {''.join(rng.choices(' 담당 참조 ', k=padding))}{span}: {number}"
        for padding in range(11)
        for span in _PREFIX_SPANS
        for number in _NUMBERS
    )


@pytest.mark.parametrize("text", [
    "계좌 담당 a@bc: 202612051230",
    "계좌 담당 a@bc: 123456789원",
    "계좌 hong.gildong@example.com: १२३४५६७८원",
    '계좌 "qa team"＠exa\u200bmple.invalid: १२३४५६७८원',
])
def test_identifier_number_is_masked_with_an_email_like_prefix(text: str) -> None:
    assert _TARGET.fullmatch(mask_text(text).rsplit(": ", 1)[-1])


@pytest.mark.parametrize(("text", "expected"), [
    ("[계좌번호]: 202612051234", "[계좌번호]: [계좌번호]"),
    ("[카드번호] : 12345678원", "[카드번호] : [계좌번호]원"),
    ("［계좌번호］： २०२६१२०५", "［계좌번호］： [계좌번호]"),
    ("[메모]: 202612051234", "[메모]: 202612051234"),
    ("[계좌번호]a@b.co: 202612051234", "[이메일]: [계좌번호]"),
    ("[계좌번호]a@b.co: 12345678원", "[이메일]: [계좌번호]원"),
    ("9876543210 → 202612051234", "[계좌번호] → [계좌번호]"),
])
def test_identifier_headings_and_generated_markers_are_stable_on_remasking(text: str, expected: str) -> None:
    masked = mask_text(text)
    assert masked == expected
    assert mask_text(masked) == masked


@pytest.mark.parametrize("word", _CONTEXT_WORDS)
def test_preserves_base_numeric_coordinates_around_context_boundary(word: str) -> None:
    for index, text in enumerate(boundary_cases(word)):
        tail = mask_text(text).rsplit(": ", 1)[1]
        if _BASE_HIDDEN & (1 << index):
            assert _TARGET.fullmatch(tail), (index, text, tail)


@pytest.mark.parametrize("word", ("금액", "날짜"))
def test_plain_amount_and_date_survive_without_nearby_identifier_labels(word: str) -> None:
    for text in boundary_cases(word):
        if any(prefix in text for prefix in ("12345678:", "001231-3******:")):
            continue  # These prefixes emit numeric placeholders, unlike the plain controls.
        assert mask_text(text).rsplit(": ", 1)[1] == text.rsplit(": ", 1)[1], text
