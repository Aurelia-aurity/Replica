"""Gate5 corpus: compare speakers and message starts to the frozen base parser."""

from dataclasses import dataclass
from itertools import permutations
from pathlib import Path
from random import Random
from runpy import run_path
from sys import maxunicode
from typing import Literal

import pytest

from app.services.kakao import NoChatMessages, analyze_text, utterance_units

type LineRole = Literal["title", "saved", "message"]
type Corpus = Literal["header-space", "mixed-space", "header-order", "speaker-delimiter"]

TITLE = "엄마 님과 카카오톡 대화"
SAVED = "저장한 날짜 : 2026년 12월 4일 오후 1:00"
ORDERS: tuple[tuple[LineRole, ...], ...] = tuple(permutations(("title", "saved", "message")))
WHITESPACE = tuple(ch for code in range(maxunicode + 1) if (ch := chr(code)).isspace() and ch not in "\r\n")


@dataclass(frozen=True, slots=True)
class ExportCase:
    data: bytes
    text: str
    message: str
    offset: int
    id: str


def gate_cases(family: Corpus, mobile: bool) -> list[ExportCase]:
    """Rebuild the four 432-case groups described in the gate, not its unpublished script."""
    rng = Random(187431)
    result: list[ExportCase] = []
    for char in WHITESPACE:
        for trial in range(8):
            gap = char * rng.randint(1, 3) + rng.choice(("", "\t", "\u00a0"))
            order = ORDERS[trial % len(ORDERS)] if family == "header-order" else ORDERS[2 * (trial % 2)]
            title, saved, speaker, delimiter = TITLE + gap, SAVED, "엄마", " "
            if family == "mixed-space":
                delimiter = " " if char == "\u3000" and trial in (0, 1) else gap + "\u00a0"
                title = f"엄마 님과 카카오톡{delimiter}대화{gap}"
                saved = f"저장한{delimiter}날짜{delimiter}: {gap}2026년 12월 4일 오후 1:00"
            if family == "speaker-delimiter":
                # The real boundary still uses ASCII space, even when the name contains a lookalike.
                inside = "  " if char == " " else char
                speaker = (f"엄마]{inside}[오전 8:00] 팀" if mobile else f"엄마{inside}:{inside}팀")
                if char == " " and trial == 0:
                    speaker = "엄마 팀"
            message = (f"[{speaker}]{delimiter}[오전 9:00] 안녕🌱" if mobile else
                       f"2026년 12월 4일 오전 9:00,{delimiter}{speaker} : 안녕🌱")
            lines = {"title": title, "saved": saved, "message": message}
            text_parts: list[str] = []
            offset = 0
            for pos, role in enumerate(order):
                if role == "message":
                    offset = sum(map(len, text_parts))
                text_parts.append(lines[role])
                if pos < len(order) - 1:
                    text_parts.append(rng.choice(("\n", "\r", "\r\n")))
            text = "".join(text_parts)
            bom = rng.choice(("", "\ufeff"))
            result.append(ExportCase((bom + text).encode(), text, message, offset, f"U+{ord(char):04X}/{trial}"))
    return result


@pytest.fixture(scope="module")
def base_parser():
    path = Path(__file__).with_name("fixtures") / "kakao_origin_main_5c22c133.txt"
    return run_path(str(path))


@pytest.mark.parametrize("mobile", [False, True], ids=["pc", "mobile"])
@pytest.mark.parametrize(
    "family", ["header-space", "mixed-space", "header-order", "speaker-delimiter"],
)
def test_gate_corpus_preserves_base_speakers_and_message_boundaries(base_parser, family: Corpus, mobile: bool) -> None:
    cases = gate_cases(family, mobile)
    assert len(cases) == 216
    failures: list[tuple[str, str]] = []
    recognized = 0
    for case in cases:
        base = base_parser["analyze_text"](case.data)
        boundary = base_parser["_BRACKET"].match(case.message) or base_parser["_DATED"].match(case.message)
        if base.kakao:
            recognized += 1
            actual = analyze_text(case.data)
            if (actual.kakao, actual.speakers, actual.messages) != (True, base.speakers, base.messages):
                failures.append((case.id, "changed base classification or speaker"))
        wanted: list[tuple[str, int, str]] = []
        if boundary is not None and (speaker := boundary.group(1).strip()):
            start = case.offset + boundary.end()
            # D2: header lookalikes after the message stay in the utterance.
            wanted.append((speaker, start, case.text[start:].rstrip("\r\n")))
        got = [(unit["speaker"], unit["start"], case.text[unit["start"]:unit["end"]])
               for unit in utterance_units(case.text)]
        if got != wanted:
            failures.append((case.id, "changed base message start or continuation"))
        if not base.kakao:
            # A tolerant header can classify a file as Kakao even when the base classified it as plain.
            try:
                actual = analyze_text(case.data)
            except NoChatMessages:
                if wanted:
                    failures.append((case.id, "rejected a message recognized by the base pattern"))
            else:
                if (actual.kakao or not wanted) and actual.messages != len(wanted):
                    failures.append((case.id, "changed base message recognition"))
    assert recognized == (2 if family == "mixed-space" else 216)
    assert not failures, (len(failures), failures[:8])
