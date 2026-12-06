"""카카오톡 내보내기의 발화 경계를 코드포인트로 검증한다."""

import re
import sys
from statistics import median
from time import perf_counter, process_time

import pytest

from app.services.kakao import _is_system_notice, utterance_units


@pytest.mark.parametrize(("line", "notice"), [
    ("새손님님이 들어왔습니다.", True),
    ("새손님님이 채팅방에\u3000들어왔습니다", True),
    ("새손님님이 채팅방을 나갔습니다.\t", True),
    ("2026년 12월 5일 오후 3:12, 새손님님이 나갔습니다.", True),
    ("새손님님이\u00a0친구님을\t초대했습니다.", True),
    ("님이 친구님을 초대했습니다.", False),
    ("새손님님이 님을 초대했습니다.", False),
    ("새손님님이  님을 초대했습니다.", True),
    ("새손님님이 채팅방에들어왔습니다.", False),
    ("새손님님이 친구님을 초대했습니다. (인용)", False),
])
def test_system_notice_only_breaks_the_utterance_when_the_whole_line_matches(line, notice):
    text = f"[A] [오전 9:00] 앞\r\n{line}\r\n뒤\r\n[B] [오전 9:01] 끝"
    assert [text[u["start"]:u["end"]] for u in utterance_units(text)] == [
        "앞" if notice else f"앞\r\n{line}\r\n뒤", "끝",
    ]


def test_long_normal_continuation_scales_with_input_size():
    elapsed = []
    for mib in (1, 4, 16):
        prose = "이어지는 일반 본문입니다. ".encode()
        width, tail = divmod(mib * 1024**2, len(prose))
        continuation = (prose * width + b"x" * tail).decode()
        text = f"[A] [오전 9:00] 앞\n{continuation}\n[B] [오전 9:01] 끝"
        times = []
        for _ in range(9):
            start = perf_counter()
            first, second = utterance_units(text)
            times.append(perf_counter() - start)
            assert (first["speaker"], first["end"], second["speaker"]) == ("A", text.rindex("\n"), "B")
        elapsed.append(median(times))
    print(f"continuation wall seconds (1/4/16 MiB): {elapsed}")
    # Tolerate allocator/runner noise while rejecting substantial superlinear growth.
    assert all(large < small * 8 + 0.03 for small, large in zip(elapsed, elapsed[1:]))


@pytest.mark.parametrize(
    ("content", "expected"),
    [
        pytest.param(
            "2026년 11월 28일 오후 9:33, 엄마 : 엄마도 사랑해, 우리 강아지.\n"
            "2026년 11월 29일 오전 8:40\n"
            "2026년 11월 29일 오전 8:40, 엄마 : 일요일 아침이다~ 오늘은 뭐 할 거니?\n",
            [
                {"start": 28, "end": 44, "speaker": "엄마", "date": "2026-11-28"},
                {"start": 95, "end": 116, "speaker": "엄마", "date": "2026-11-29"},
            ],
            id="dated-export",
        ),
        pytest.param(
            "[대상] [오전 9:00] 첫말 😺\r\n이어지는 줄\r\n"
            "2026년 11월 25일 오전 9:01\r\n"
            "[제공] [오전 9:01] 둘째 🌱\r\n",
            [
                {"start": 15, "end": 27, "speaker": "대상"},
                {"start": 67, "end": 71, "speaker": "제공", "date": "2026-11-25"},
            ],
            id="crlf-emoji-continuation",
        ),
    ],
)
def test_standalone_timestamp_ends_the_previous_utterance(content: str, expected: list[dict[str, int | str]]) -> None:
    assert utterance_units(content) == expected


@pytest.mark.parametrize(
    ("metadata", "second_start", "second_end"),
    [
        pytest.param("하늘님이 들어왔습니다.", 46, 48, id="joined"),
        pytest.param("엄마님이 하늘님을 초대했습니다.", 51, 53, id="invited"),
        pytest.param("2026년 11월 25일 오전 9:01, 하늘님이 나갔습니다.", 68, 70, id="dated-left"),
    ],
)
def test_non_message_lines_are_outside_both_utterances(
    metadata: str, second_start: int, second_end: int,
) -> None:
    content = f"[대상] [오전 9:00] 첫말\n{metadata}\n[제공] [오전 9:01] 둘째"
    assert utterance_units(content) == [
        {"start": 15, "end": 17, "speaker": "대상"},
        {"start": second_start, "end": second_end, "speaker": "제공"},
    ]


@pytest.mark.parametrize(
    ("content", "expected"),
    [
        pytest.param(
            "[A] [오전 9:00] 계획을 적어둘게\n저장한 날짜 : 금요일이라고 썼어\n다음 줄도 내 말이야\n"
            "[B] [오전 9:05] 읽었어",
            [{"start": 14, "end": 53, "speaker": "A"}, {"start": 68, "end": 71, "speaker": "B"}],
            id="mobile-gate-reproduction",
        ),
        pytest.param(
            "합성 카카오톡 대화\r\n저장한 날짜 : 2026년 11월 25일 오전 9:00\r\n\r\n"
            "2026년 11월 25일 오전 9:01, A : 시작 😺\r\n대화상대 : B\r\n합성 카카오톡 대화\r\n"
            "저장한 날짜 : 2026년 11월 25일 오전 9:02\r\n저장한 날짜 :\r\n계속\r\n"
            "2026년 11월 25일 오전 9:03, B : 응",
            [
                {"start": 73, "end": 145, "speaker": "A", "date": "2026-11-25"},
                {"start": 174, "end": 175, "speaker": "B", "date": "2026-11-25"},
            ],
            id="pc-real-preamble-and-lookalike-pair",
        ),
        pytest.param(
            "[A] [오전 9:00] 처음\n대화상대\n합성 카카오톡 대화\n저장한 날짜 : 2026-11-25 09:00:00\n"
            "저장한 날짜 :\n마지막\n[B] [오전 9:01] 끝",
            [{"start": 14, "end": 74, "speaker": "A"}, {"start": 89, "end": 90, "speaker": "B"}],
            id="mobile-header-lookalikes",
        ),
    ],
)
def test_header_lookalikes_inside_messages_remain_in_their_spans(
    content: str, expected: list[dict[str, int | str]],
) -> None:
    assert utterance_units(content) == expected


@pytest.mark.parametrize("gap", ["  ", "\t", "\u00a0", " \t\u00a0"], ids=["spaces", "tabs", "nbsp", "mixed"])
@pytest.mark.parametrize(
    ("date_line", "first", "second"),
    [
        ("2026년{h}11월{h}25일{h}오전{h}9:02",
         "2026년 11월 24일 오전 9:00, 대상 : 첫말",
         "2026. 11. 25. 오전 9:03, 대상 : 안녕"),
        ("-----{h}2026년{h}11월{h}25일{h}수요일{h}-----",
         "[대상] [오전 9:00] 첫말", "[대상] [오전 9:03] 안녕"),
    ],
    ids=["pc-timestamp-and-dated-message", "mobile-dashed-date-and-bracket-message"],
)
def test_whitespace_in_date_separators_preserves_utterance_boundaries(
    gap: str, date_line: str, first: str, second: str,
) -> None:
    text = "\r\n".join((first, date_line.format(h=gap) + gap, second))
    units = utterance_units(text)
    assert [(unit["speaker"], text[unit["start"]:unit["end"]]) for unit in units] == [
        ("대상", "첫말"),
        ("대상", "안녕"),
    ]
    assert units[1]["date"] == "2026-11-25"


@pytest.mark.parametrize("gap", ["  ", "\t", "\u00a0"], ids=["spaces", "tabs", "nbsp"])
def test_whitespace_in_timestamped_system_notice_does_not_join_the_previous_message(gap: str) -> None:
    notice = gap.join(("2026년", "11월", "25일", "오전", "9:02,", "새손님이", "채팅방에", "들어왔습니다."))
    text = f"[대상] [오전 9:00] 첫말\r\n{notice}{gap}\r\n[대상] [오전 9:03] 안녕"
    assert [text[unit["start"]:unit["end"]] for unit in utterance_units(text)] == ["첫말", "안녕"]


def test_notice_after_long_prose_ends_attribution_before_unheaded_lines() -> None:
    prose = "다음 모임은 도서관에서 합니다. " * 4096 + "확인해 주세요. 🌿"
    first_body = f"회의 메모\r\n{prose}"
    text = (
        f"[A] [오전 9:00] {first_body}\r\n"
        "새손님님이 들어왔습니다.\r\n안내 문구\r\n"
        "[B] [오전 9:01] 읽었어요"
    )
    assert [(unit["speaker"], text[unit["start"]:unit["end"]]) for unit in utterance_units(text)] == [
        ("A", first_body),
        ("B", "읽었어요"),
    ]


# (반복 토큰, 꼬리, 공지 여부). 이름 자리를 `님이 `·`님을 `로 채운 한 줄이다.
TOKEN_LINES = (
    ("님이 ", "", False),
    ("님을 ", "초대했습니다.", False),
    ("님이x", "님을 초대했습니다.", False),
    ("님이 ", "님을 초대했습니다.", True),
    ("님이 ", "채팅방에 들어왔습니다", True),
    ("님을 ", "님이 나갔습니다", True),
)


def _token_line(token: str, tail: str, size: int) -> str:
    return "가" + token * ((size - len(tail.encode())) // len(token.encode())) + tail


def test_repeated_name_tokens_are_classified_in_linear_time() -> None:
    for token, tail, notice in TOKEN_LINES:
        elapsed = []
        for size in (256 * 1024, 1024**2):
            line = _token_line(token, tail, size)
            text = f"[A] [오전 9:00] 앞\n{line}\n[B] [오전 9:01] 끝"
            times = []
            for _ in range(5):
                start = process_time()
                units = utterance_units(text)
                times.append(process_time() - start)
            assert [text[u["start"]:u["end"]] for u in units] == ["앞" if notice else f"앞\n{line}", "끝"]
            elapsed.append(median(times))
        small, large = elapsed
        print(f"{token!r}+{tail!r} CPU seconds (256 KiB/1 MiB): {elapsed}")
        # 4배 입력에 8배까지 허용한다. 이차 이상 증가는 1 MiB에서 절대 상한을 크게 넘는다.
        assert large <= small * 8 + 0.02 and large < 1.0


def test_notice_classification_runs_no_regular_expression() -> None:
    # 백트래킹이 구조적으로 불가능하도록, 공지 판별 중 정규식 엔진 호출이 한 번도 없어야 한다.
    lines = [_token_line(token, tail, 4096) for token, tail, _ in TOKEN_LINES] + [
        "2026년 12월 5일 오후 3:12, 새손님님이 친구님을\t초대했습니다.",
        "새손님님이 채팅방을 나갔습니다.\t",
    ]
    regex_calls: list[str] = []

    def profile(frame, event, arg) -> None:
        if event == "c_call" and isinstance(getattr(arg, "__self__", None), re.Pattern):
            regex_calls.append(arg.__name__)

    sys.setprofile(profile)
    try:
        results = [_is_system_notice(line) for line in lines]
    finally:
        sys.setprofile(None)
    assert results == [notice for _, _, notice in TOKEN_LINES] + [True, True]
    assert regex_calls == []
