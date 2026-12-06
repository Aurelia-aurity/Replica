"""유니코드 표기 마스킹과 원문 보존을 확인한다."""

import re
import sys
import unicodedata
from random import Random

import pytest

from app.services.input_masking import mask_text
from app.services.input_masking_numbers import _UNICODE_17_DECIMAL_ZEROS


def test_decimal_zero_table_against_runtime_ucd() -> None:
    version = tuple(map(int, unicodedata.unidata_version.split(".")))
    if version < (17, 0, 0):
        pytest.skip(f"런타임 UCD {unicodedata.unidata_version}에는 Unicode 17의 십진 블록이 모두 있지 않다")
    runtime_zeros = {
        code for code in range(sys.maxunicode + 1) if unicodedata.decimal(chr(code), None) == 0
    }
    pinned_zeros = set(_UNICODE_17_DECIMAL_ZEROS)
    assert len(pinned_zeros) == len(_UNICODE_17_DECIMAL_ZEROS)
    if version == (17, 0, 0):
        assert pinned_zeros == runtime_zeros
    else:
        # 이후 UCD의 새 블록은 고정된 Unicode 17 표에 없어도 된다.
        assert pinned_zeros <= runtime_zeros


@pytest.mark.parametrize(("text", "expected"), [
    ('메일〈"qa unit"＠example.invalid〉', "메일〈[이메일]〉"),
    ("메일〈＂ｑａ＠ｕｎｉｔ＂﹫ｅｘａｍｐｌｅ．ｉｎｖａｌｉｄ〉", "메일〈[이메일]〉"),
    ('메일〈"qa unit"@example.invalid〉', "메일〈[이메일]〉"),
    (r'메일〈"qa\" unit"@example.invalid〉', "메일〈[이메일]〉"),
    ('메일〈"qa @ unit"@example.invalid〉', "메일〈[이메일]〉"),
    ('메일〈"qa\nunit"@example.invalid〉', '메일〈"qa\nunit"@example.invalid〉'),
    ('안내 " 문장: 메일〈"qa unit"@example.invalid〉', '안내 " 문장: 메일〈[이메일]〉'),
])
def test_masks_quoted_email_locals_without_consuming_surrounding_text(text: str, expected: str) -> None:
    assert mask_text(text) == expected


# Python 3.15의 UCD 17.0.0에서 독립적으로 추출한 십진 숫자 0의 위치.
_UCD17_ZEROS = (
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


@pytest.mark.parametrize("number", ["4111111111111111", "01000000001", "0012313000000"])
def test_mixed_internal_scripts_mask_all_planted_digits(number: str) -> None:
    rng = Random(74)
    for case in range(768):
        first, second, neighbor = rng.sample(_UCD17_ZEROS, 3)
        if {first, second} == {0x0030, 0xFF10}:
            first, neighbor = neighbor, first
        cut = rng.randrange(1, len(number))
        left = "".join(chr(first + int(digit)) for digit in number[:cut])
        right = "".join(chr(second + int(digit)) for digit in number[cut:])
        joiner = rng.choice(("", " ", "-", "\u2011", "\u200b", "\U00010d6e", "／", ","))
        extra = chr(neighbor + rng.randrange(10))
        joined = left + joiner + right
        if case % 2:
            joined = extra + joiner + joined
        else:
            joined += joiner + extra
        suffix = ("원", "년", "월", "일", "쪽", "%")[case % 6]
        text = f"기록〈{joined}{suffix}〉"
        # 앞뒤 문맥 사이에 마커만 남으면 삽입한 모든 좌표가 가려졌다.
        assert re.fullmatch(
            rf"기록〈\[(?:카드번호|전화번호|주민등록번호|계좌번호)\]{suffix}〉",
            mask_text(text),
        ), (case, text)


@pytest.mark.parametrize("text", [
    "기록에서 ๒٤१११११११११११११११원을 확인했습니다.",
    "기록에서 ๒٠१००००००००१원을 확인했습니다.",
    "기록에서 ๒٠٠१२३१३००००००원을 확인했습니다.",
])
def test_masks_exact_gate4_reproducers(text: str) -> None:
    assert re.fullmatch(
        r"기록에서 \[(?:카드번호|전화번호|주민등록번호|계좌번호)\]원을 확인했습니다.",
        mask_text(text),
    )


@pytest.mark.parametrize(("text", "expected"), [
    ("합계: ١٢٣٤٥٦٧٨원", "합계: ١٢٣٤٥٦٧٨원"),
    ("합계: ١٢٣٤٥٦٧٨٩원", "합계: [계좌번호]원"),
    ("합계: １２３４５６７８９원", "합계: １２３４５６７８９원"),
])
def test_conservative_amount_rule_starts_at_nine_digits(text: str, expected: str) -> None:
    assert mask_text(text) == expected


@pytest.mark.parametrize("zero", _UCD17_ZEROS, ids=lambda zero: f"U+{zero:04X}")
@pytest.mark.parametrize(("number", "expected"), [
    pytest.param("4111111111111111", "합성〈[카드번호]〉", id="card"),
    pytest.param("01000000001", "합성〈[전화번호]〉", id="phone"),
    pytest.param("0012313000000", "합성〈[주민등록번호]〉", id="rrn"),
])
def test_masks_numbers_from_each_unicode_17_digit_block(zero: int, number: str, expected: str) -> None:
    digits = "".join(chr(zero + int(digit)) for digit in number)
    assert mask_text(f"합성〈{digits}〉") == expected


@pytest.mark.parametrize("blocks", [
    pytest.param((zero, other), id=f"U+{zero:04X}-U+{other:04X}")
    for index, zero in enumerate(_UCD17_ZEROS)
    for offset in (1, 17, 39)
    for other in (_UCD17_ZEROS[(index + offset) % len(_UCD17_ZEROS)],)
])
@pytest.mark.parametrize("number", ["4111111111111111", "01000000001", "0012313000000"])
@pytest.mark.parametrize("placement", [
    (before, suffix) for before in (False, True) for suffix in ("원", "년", "쪽")
])
def test_mixed_script_boundary_masks_planted_positions(
    blocks: tuple[int, int], number: str, placement: tuple[bool, str],
) -> None:
    zero, other = blocks
    before, suffix = placement
    payload = "".join(chr(zero + int(digit)) for digit in number)
    neighbor = chr(other + (7 if before else 2))
    prefix = "기록에서 " + (neighbor if before else "")
    text = prefix + payload + ("" if before else neighbor) + suffix + "을 확인했습니다."
    planted = set(range(len(prefix), len(prefix) + len(payload)))

    masked = mask_text(text)

    kept = re.split(r"\[(?:카드번호|전화번호|주민등록번호|계좌번호|이메일)\]", masked)
    match = re.fullmatch(r".+?".join(f"({re.escape(chunk)})" for chunk in kept), text)
    assert match is not None
    survivors = {i for group in range(1, len(kept) + 1) for i in range(*match.span(group))}
    assert planted.isdisjoint(survivors)


@pytest.mark.parametrize(("text", "expected"), [
    ("기록에서 ٤١١١١١١١١١١١١١١١२원을 확인했습니다.", "기록에서 [카드번호]원을 확인했습니다."),
    ("기록에서 ७٠١٠٠٠٠٠٠٠٠١원을 확인했습니다.", "기록에서 [전화번호]원을 확인했습니다."),
    ("기록에서 ७٠٠١٢٣١٣٠٠٠٠٠원을 확인했습니다.", "기록에서 [주민등록번호]원을 확인했습니다."),
])
def test_masks_mixed_script_amount_neighbors(text: str, expected: str) -> None:
    assert mask_text(text) == expected


@pytest.mark.parametrize(("text", "expected"), [
    ("문서〈qa＠example．invalid〉！", "문서〈[이메일]〉！"),
    ("문서〈ｑａ＠ｅｘａｍｐｌｅ．ｃｏｍ〉！", "문서〈[이메일]〉！"),
    ("문서〈ｑａ﹫ｅｘａｍｐｌｅ．invalid〉！", "문서〈[이메일]〉！"),
    ("합성〈𐵄𐵁𐵁𐵁\U00010d6e𐵁𐵁𐵁𐵁\U00010d6e𐵁𐵁𐵁𐵁\U00010d6e𐵁𐵁𐵁𐵁〉", "합성〈[카드번호]〉"),
    ("합성〈010\U00010d6e0000\U00010d6e0001〉", "합성〈[전화번호]〉"),
    ("합성〈001231\U00010d6e3000000〉", "합성〈[주민등록번호]〉"),
])
def test_masks_fullwidth_emails_and_unicode_17_joiners(text: str, expected: str) -> None:
    assert mask_text(text) == expected


@pytest.mark.parametrize(("text", "expected"), [
    pytest.param("결제：４１１１－１１１１－１１１１－１１１１원본！", "결제：[카드번호]원본！", id="fullwidth-card"),
    pytest.param("결제：٤١١١-١١١١-١١١١-١١١١원본！", "결제：[카드번호]원본！", id="arabic-indic-card"),
    pytest.param("연락：٠١٠-٠٠٠٠-٠٠٠١로요！", "연락：[전화번호]로요！", id="arabic-indic-phone"),
    pytest.param("대표：1５8８-0１0１원이에요", "대표：[전화번호]원이에요", id="ascii-fullwidth-representative"),
    pytest.param("대표：1５٨𝟠-0１٠𝟙원이에요", "대표：[전화번호]원이에요", id="mixed-decimal-representative"),
    pytest.param("합성：००१२३१-३००००००부터", "합성：[주민등록번호]부터", id="devanagari-rrn"),
    pytest.param("일정：๒0261204 235959", "일정：[계좌번호]", id="mixed-date-full-run"),
    pytest.param("안내📩〈qa＠example.invalid〉，제２장", "안내📩〈[이메일]〉，제２장", id="fullwidth-at"),
    pytest.param("안내📩〈qa\u200b﹫ex\u00a0ample.invalid〉，제２장", "안내📩〈[이메일]〉，제２장", id="small-at-offsets"),
    pytest.param("답장〈7qa＠example.invalid٢건〉", "답장〈[이메일]٢건〉", id="fullwidth-at-keeps-digit-tail"),
    pytest.param("문서２：〈qa٧﹫sub२.example.invalid〉", "문서２：〈[이메일]〉", id="small-at-with-decimal-address"),
    pytest.param("앞２〈[이메일]﹫sub२.example.invalid〉뒤٣", "앞２〈[이메일]〉뒤٣", id="small-at-decimal-fragment"),
    pytest.param(
        "연락：٠٢ ٠٠٠ ٠٠٠٠ 1234＠example.invalid！",
        "연락：[전화번호]！",
        id="numeric-email-overlap",
    ),
    pytest.param("단원：제２장，３명 / 일정：２０２６－１２－０５",
                 "단원：제２장，３명 / 일정：２０２６－１２－０５", id="ordinary-fullwidth-text"),
    pytest.param("기호：①②③④⑤⑥⑦⑧ / ＠안내 / ﹫안내", "기호：①②③④⑤⑥⑦⑧ / ＠안내 / ﹫안내", id="non-decimal-and-at"),
    pytest.param("연락：010-0000-0001로요！ 메일〈qa@example.invalid〉",
                 "연락：[전화번호]로요！ 메일〈[이메일]〉", id="ascii-control"),
])
def test_unicode_masking_preserves_surrounding_text(text: str, expected: str) -> None:
    assert mask_text(text) == expected


@pytest.mark.parametrize(("text", "expected"), [
    pytest.param("합성：0100000001 / २장", "합성：[전화번호]장", id="phone-slash"),
    pytest.param("합성：15880101 / २장", "합성：[전화번호]장", id="representative-slash"),
    pytest.param("합성：0012313000000 / २장", "합성：[주민등록번호]장", id="rrn-slash"),
    pytest.param("합성：4111111111111111 / २장", "합성：[카드번호]장", id="card-slash"),
    pytest.param("합성：15880101, २장", "합성：[전화번호]장", id="representative-comma"),
    pytest.param("합성：1588 / ०१०१장", "합성：[전화번호]장", id="slash-within-identifier"),
])
def test_joined_numbers_keep_base_boundaries_and_markers(text: str, expected: str) -> None:
    assert mask_text(text) == expected


@pytest.mark.parametrize(("text", "legacy", "expected"), [
    pytest.param("결제: 4111111111111111२원", "결제: [카드번호]२원", "결제: [카드번호]원", id="B1"),
    pytest.param("합계: 15880101२원", "합계: [전화번호]२원", "합계: [전화번호]원", id="representative-won"),
    pytest.param("합계: १01000000001원", "합계: १[전화번호]원", "합계: [전화번호]원", id="phone-won"),
    pytest.param("합계: ૧0012313000000원", "합계: ૧[주민등록번호]원", "합계: [주민등록번호]원", id="rrn-won"),
    pytest.param("카드: २4111111111111111년", "카드: २[카드번호]년", "카드: [카드번호]년", id="card-year"),
    pytest.param("전화：010-0000-0001٢장으로 이동", "전화：[전화번호]٢장으로 이동",
                 "전화：[전화번호]장으로 이동", id="phone-chapter"),
    pytest.param("합성：0012313000000٢일", "합성：[주민등록번호]٢일", "합성：[주민등록번호]일", id="rrn-day"),
    pytest.param("카드：4111111111111111 / २쪽부터", "카드：[카드번호] / २쪽부터",
                 "카드：[카드번호]쪽부터", id="card-page"),
    pytest.param("합성：15880101, २장", "합성：[전화번호], २장", "합성：[전화번호]장", id="representative-comma"),
    pytest.param("확인: 0100000001, २원", "확인: [전화번호], २원", "확인: [전화번호]원", id="phone-comma"),
])
def test_mixed_decimal_masks_every_character_hidden_by_base(text: str, legacy: str, expected: str) -> None:
    actual = mask_text(text)
    assert actual == expected
    start = legacy.index("[")
    end = len(text) - len(legacy.split("]", 1)[1])
    assert text[start:end] not in actual
