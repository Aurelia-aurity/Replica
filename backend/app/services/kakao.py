"""카카오톡 내보내기(.txt) 화자 판정과 발화 범위 추출.

앱의 `mobile/lib/records/text_analysis.dart`와 기본 규칙(줄 형식, 2개 이상이면 대화)은 같지만, 이름에 `]`가 들어간
경우와 내보내기 머리글이 있는 1메시지 파일, 100자 초과 이름·화자 2000명 초과의 거절은 서버만 처리한다. 앱과 서버의
판정이 다르면 서버 판정이 최종이다(contracts/app-backend/api-spec.md '업로드 뒤 검증'). 메시지 본문은 보관하거나
로그에 남기지 않는다.
"""

import io
import re
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from datetime import date
from typing import Final

from app.db.record_text_types import SourceUnit

# Unicode \s는 str.isspace()와 같은 집합이다. CR/LF만 내보내기의 물리적 줄 경계로 남긴다.
_HSPACE: Final = r"[^\S\r\n]"
_AM_PM: Final = rf"(?:오전|오후){_HSPACE}+"

# 메시지 경계는 기준 파서와 같다. 공백 허용 범위를 넓히면 이름 속 구분자 유사 문자열이 먼저 잡힌다.
_BRACKET = re.compile(r"^\[(?P<speaker>.+?)\] \[(?:오전|오후) \d{1,2}:\d{2}\] ")
_DATED = re.compile(
    r"^(?P<year>\d{4})(?:년 ?|[.\-/] ?)(?P<month>\d{1,2})(?:월 ?|[.\-/] ?)(?P<day>\d{1,2})(?:일|\.)?"
    r"(?: [가-힣]요일)? ?(?:(?:오전|오후) )?\d{1,2}:\d{2}(?::\d{2})?, (?P<speaker>.+?) : "
)

# 독립 날짜·시각 구분선은 메시지 구문과 달리 유니코드 공백을 허용한다.
_DATE: Final = (
    rf"(?P<year>\d{{4}})[년.\-/]{_HSPACE}*(?P<month>\d{{1,2}})[월.\-/]{_HSPACE}*"
    r"(?P<day>\d{1,2})(?:일|\.)?"
)
_CALENDAR_DATE: Final = rf"{_DATE}(?:{_HSPACE}+[가-힣]요일)?"
_CLOCK: Final = rf"(?:{_AM_PM})?\d{{1,2}}:\d{{2}}(?::\d{{2}})?"
_DATE_TIME: Final = rf"{_CALENDAR_DATE}{_HSPACE}*{_CLOCK}"
_DATE_SEPARATOR = re.compile(rf"{_HSPACE}*-{{3,}}{_HSPACE}*{_CALENDAR_DATE}{_HSPACE}*-{{3,}}{_HSPACE}*")
_TIME_SEPARATOR = re.compile(rf"{_HSPACE}*{_DATE_TIME}{_HSPACE}*")


def _is_hspace(char: str) -> bool:
    return char.isspace() and char not in "\r\n"


def _has_inviter(head: str) -> bool:
    # `님이`, 수평 공백, 아무 글자 하나(줄바꿈 제외)가 첫 글자 뒤에서 시작해 끝의 `님을` 앞에서 끝나는지 본다.
    # find는 앞으로만 진행하므로 줄 길이에 비례한다.
    limit = len(head) - 4
    at = head.find("님이", 1, limit)
    while at != -1:
        if _is_hspace(head[at + 2]) and head[at + 3] != "\n":
            return True
        at = head.find("님이", at + 1, limit)
    return False


def _is_system_notice(line: str) -> bool:
    # 정규식 없이 고정 꼬리를 먼저 확인하고, 이름 앞뒤의 고정 토큰은 문자 검사로만 확인한다.
    # 시각 접두부는 이름 쪽에 포함돼도 판정이 같다. 한 줄당 O(len(line)).
    text = line.rstrip().removesuffix(".")
    for verb, room in (("들어왔습니다", "채팅방에"), ("나갔습니다", "채팅방을"), ("초대했습니다", "")):
        if not text.endswith(verb):
            continue
        end = len(text) - len(verb)
        if not end or not text[end - 1].isspace():
            return False
        head = text[:end].rstrip()
        if not room:
            return head.endswith("님을") and _has_inviter(head)
        if head.endswith(room):
            before_room = head[:-len(room)]
            if not before_room or not before_room[-1].isspace():
                return False
            head = before_room.rstrip()
        return len(head) > 2 and head.endswith("님이")
    return False

# 파일 분류에만 첫 5줄의 제목·저장 날짜를 사용한다. 발화 경계로 쓰지 않는다.
_HEADER_TITLE = re.compile(rf".*카카오톡{_HSPACE}+대화{_HSPACE}*")
_HEADER_SAVED = re.compile(rf"{_HSPACE}*저장한{_HSPACE}+날짜{_HSPACE}*:")
_HEADER_LINES = 5  # 머리글을 찾는 앞쪽 줄 수

# 머리글이 없으면 메시지로 인식한 줄이 2개 이상이어야 대화 내보내기로 본다(일기 속 시각 한 줄을 대화로 보지 않으려고).
# 머리글이 있으면 메시지 1개짜리 내보내기도 대화로 본다.
_MIN_MESSAGES = 2


# 계약의 화자 이름 한도(1~100자). 이보다 긴 이름이 화자 줄에 나오면 선택할 수 없으므로 파일을 거절한다.
MAX_SPEAKER_NAME = 100
# 서로 다른 화자의 상한. 악성 파일 하나로 메모리와 오류 응답(`speakers`)이 커지는 것을 막는다.
MAX_SPEAKERS = 2000


class SpeakerNameTooLong(Exception):
    """화자 줄 구조가 인식됐는데 이름이 `MAX_SPEAKER_NAME`를 넘는다. 일반 텍스트로 조용히 바꾸지 않고 거절한다."""


class NoChatMessages(Exception):
    """내보내기 머리글은 있는데 메시지로 인식한 줄이 하나도 없다. 화자를 알 수 없어 받을 수 없다."""


class BlankText(Exception):
    """BOM을 벗기고 UTF-8로 읽은 내용이 비었거나 공백(유니코드 공백 포함)뿐이다. 바이트 검사로는 걸러지지 않는다."""


class TooManySpeakers(Exception):
    """서로 다른 화자가 `MAX_SPEAKERS`를 넘었다. 대화 내보내기로 볼 수 없는 파일이다."""


@dataclass(frozen=True)
class TextAnalysis:
    kakao: bool
    speakers: list[str] = field(default_factory=list)  # 메시지 수가 많은 순
    messages: int = 0


PLAIN = TextAnalysis(kakao=False)


def _message(line: str) -> re.Match[str] | None:
    match = _BRACKET.match(line) or _DATED.match(line)
    return match if match and match["speaker"].strip() else None


def _strip_leading_marks(line: str) -> str:
    return line.lstrip("\ufeff\u200b\u00a0")


def analyze_text(data: bytes) -> TextAnalysis:
    """업로드 디코딩과 동일하게 UTF-8 서명 하나를 제거한 뒤 판정한다."""
    with io.TextIOWrapper(io.BytesIO(data), encoding="utf-8-sig", errors="strict") as lines:
        return _analyze_lines(lines)


def analyze_stored_text(content: str) -> TextAnalysis:
    """이미 디코딩된 저장 원문을 판정한다."""
    with io.StringIO(content, newline="") as lines:
        return _analyze_lines(lines)


def _analyze_lines(lines: Iterable[str]) -> TextAnalysis:
    counts: dict[str, int] = {}
    total = 0
    header_title = header_saved = False
    has_text = False
    for index, line in enumerate(lines):
        if not has_text and line.strip():  # 공백이 아닌 글자를 하나 만나면 더 검사하지 않는다
            has_text = True
        if index == 0:
            line = _strip_leading_marks(line)
        if index < _HEADER_LINES:
            body_line = line.rstrip("\r\n")
            header_title = header_title or bool(_HEADER_TITLE.fullmatch(body_line))
            header_saved = header_saved or bool(_HEADER_SAVED.match(body_line))
        match = _message(line)
        if match is None:
            continue
        name = match["speaker"].strip()
        if len(name) > MAX_SPEAKER_NAME:
            # 이름을 자르면 다른 화자와 충돌할 수 있고, 건너뛰면 대화가 일반 텍스트로 바뀌어 화자 확인을 우회한다.
            raise SpeakerNameTooLong()
        if name not in counts and len(counts) >= MAX_SPEAKERS:
            raise TooManySpeakers()
        counts[name] = counts.get(name, 0) + 1
        total += 1
    if not has_text:
        raise BlankText()
    if header_title and header_saved:
        if total == 0:
            raise NoChatMessages()
    elif total < _MIN_MESSAGES:
        return PLAIN
    speakers = [name for name, _ in sorted(counts.items(), key=lambda item: item[1], reverse=True)]
    return TextAnalysis(kakao=True, speakers=speakers, messages=total)


def _export_date(match: re.Match[str]) -> str | None:
    try:
        return date(int(match["year"]), int(match["month"]), int(match["day"])).isoformat()
    except ValueError:
        return None


def utterance_units(content: str) -> list[SourceUnit]:
    return list(iter_utterance_units(content))


def iter_utterance_units(content: str, *, skip_leading_bom: bool = False) -> Iterator[SourceUnit]:
    """본문만 가리키는 코드포인트 범위. CRLF와 본문 내부 줄바꿈은 그대로 둔다."""
    current: SourceUnit | None = None
    day: str | None = None
    offset = 0
    with io.StringIO(content, newline="") as lines:
        # 머리글처럼 보이는 줄은 열린 발화를 끊지 않는다(D2).
        for index, line in enumerate(lines):
            if skip_leading_bom and index == 0:
                first = _strip_leading_marks(line)
                offset = len(line) - len(first)
                line = first
            body_line = line.rstrip("\r\n")
            message = _message(line)
            separator = _DATE_SEPARATOR.fullmatch(body_line) or _TIME_SEPARATOR.fullmatch(body_line)
            if message or separator or _is_system_notice(body_line):
                if current is not None and content[current["start"]:current["end"]].strip():
                    yield current
                current = None
            if separator:
                day = _export_date(separator)
            if message:
                if message.re is _DATED:
                    day = _export_date(message)
                start = offset + message.end()
                current = {"start": start, "end": start, "speaker": message["speaker"].strip()}
                if day is not None:
                    current["date"] = day
            if current is not None and body_line:
                current["end"] = max(current["end"], offset + len(body_line))
            offset += len(line)
    if current is not None and content[current["start"]:current["end"]].strip():
        yield current
