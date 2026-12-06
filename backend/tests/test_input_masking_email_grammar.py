"""합의한 주소 문법의 전체 마스킹을 확인한다."""

from random import Random
from string import ascii_letters, digits

import pytest

from app.services.input_masking import mask_text

_ATEXT = ascii_letters + digits + "!#$%&'*+-/=?^_`{|}~"
_QUOTED = ('"qa space"', '"qa @ unit"', r'"qa\" unit"', r'"qa\\path"', r'"\@\ \q"', '""')
_AT_SIGNS = ("@", "＠", "﹫")
_DOMAINS = ("example.invalid", "n7.a-b.invalid", "desk.xn--p1ai", "n7.XN--p1ai", "desk.invalid", "example.xn--p1ai")
_FRAMES = (("한국어〈", "〉"), ("앞 [", "] 뒤"), ("경로 \\", " 뒤"), ('안내 "', " 끝"), ("((", "))!"))


@pytest.mark.parametrize(("text", "expected"), [
    ('"qa team"@exa\u200bmple.invalid', "[이메일]"),
    ('앞〈"qa \u2060team"\u200b＠\u200dｅｘａｍ\u200bｐｌｅ．ｉｎｖａｌｉｄ〉뒤', "앞〈[이메일]〉뒤"),
    ("_qa.unit@example.invalid", "[이메일]"),
    (r'파일 구분자는 \"qa unit"@example.invalid', "파일 구분자는 \\[이메일]"),
    ("qa.unit@desk.xn--p1ai", "[이메일]"),
    ("qa.unit@invalid", "qa.unit@invalid"),
    ('"qa unit"@desk.q', '"qa unit"@desk.q'),
    ("qa.unit@desk.a-b", "qa.unit@desk.a-b"),
    ('"qa\r\n unit"@example.invalid', '"qa\r\n unit"@example.invalid'),
])
def test_email_grammar_boundaries(text: str, expected: str) -> None:
    assert mask_text(text) == expected


@pytest.mark.parametrize("at", _AT_SIGNS)
@pytest.mark.parametrize("width", ["ascii", "wide", "mixed"])
def test_supported_addresses_mask_every_character(at: str, width: str) -> None:
    rng = Random(6174)
    locals_ = (
        [f"{char}qa.unit" for char in _ATEXT]
        + [f"qa.unit{char}" for char in _ATEXT]
        + list(_QUOTED) * 16
    )
    for local in locals_:
        domain = rng.choice(_DOMAINS)
        left, right = rng.choice(_FRAMES)
        if width != "ascii":
            local, domain = (
                "".join(
                    chr(ord(char) + 0xFEE0)
                    if "!" <= char <= "~" and (width == "wide" or rng.choice((False, True)))
                    else char
                    for char in part
                )
                for part in (local, domain)
            )
        address = local + at + domain
        assert mask_text(f"{left}{address}{right}") == f"{left}[이메일]{right}", (width, address)
