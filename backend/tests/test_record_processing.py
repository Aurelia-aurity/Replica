"""원본 업로드 완료에서 최초 전사 결과까지."""

from datetime import datetime, timezone
from pathlib import Path
from random import Random
from runpy import run_path
from sys import maxunicode

import pytest
from fastapi.testclient import TestClient

from app import db
from app.clients.elevenlabs import SpeechProviderError
from app.core.auth import get_user_db
from app.core.storage import get_storage
from app.main import app
from app.services.kakao import analyze_text
from app.services.record_processing import get_record_stt
from tests.fakes import FakeStorage, FakeUserDB
from tests.test_record_text_versions import VERSION, ReviewStore

KAKAO = (
    "합성 대화 카카오톡 대화\r\n저장한 날짜 : 2026. 11. 24.\r\n"
    "--------------- 2026년 11월 24일 화요일 ---------------\r\n"
    "[대상] [오전 9:00] 첫말 😺\r\n이어지는 줄\r\n"
    "2026. 11. 25. 오후 3:12, 제공 : 둘째 🌱\r\n"
)
KAKAO_PREFIXES = ("", "\ufeff", "\ufeff" * 2, "\ufeff" * 3, "\u200b", "\u00a0", "\ufeff\u200b\u00a0\ufeff")
WAV = b"RIFF\x10\x00\x00\x00WAVEfmt \x00\x00\x00\x00data"
TRANSCRIPT = "합성 음성에서 얻은 초안 🐚"


class OfflineSTT:
    def __init__(self) -> None:
        self.calls = 0
        self.failure = False

    async def transcribe(self, audio: bytes, filename: str, content_type: str | None) -> str:
        assert (audio, filename, content_type) == (WAV, "recording", "audio/wav")
        self.calls += 1
        if self.failure:
            raise SpeechProviderError("private-provider-detail")
        return TRANSCRIPT


@pytest.fixture
def upload_api(monkeypatch: pytest.MonkeyPatch):
    store, storage, stt = FakeUserDB(), FakeStorage(), OfflineSTT()
    monkeypatch.setitem(app.dependency_overrides, get_user_db, lambda: store)
    monkeypatch.setitem(app.dependency_overrides, get_storage, lambda: storage)
    monkeypatch.setitem(app.dependency_overrides, get_record_stt, lambda: lambda: stt)
    with TestClient(app) as client:
        yield client, store, storage, stt


def reserve_original(api, data: bytes, *, audio: bool = False) -> str:
    client, store, storage, _ = api
    persona = client.post("/personas", json={"name": "합성 대상"}).json()["id"]
    res = client.post("/records", json={
        "persona_id": persona, "kind": "audio" if audio else "text",
        "original_name": "sample.wav" if audio else "sample.txt",
        "mime_type": "audio/wav" if audio else "text/plain", "size_bytes": len(data),
        "consent_version": "v1", "consent_at": datetime(2026, 1, 1, tzinfo=timezone.utc).isoformat(),
    })
    assert res.status_code == 201
    record_id = res.json()["id"]
    storage.files[store.records[record_id]["object_path"]] = data
    return record_id


def test_plain_txt_auto_confirms_verbatim(upload_api):
    client, store, _, stt = upload_api
    text = " 합성 기록 🌱\r\n둘째 줄\n"
    record_id = reserve_original(upload_api, text.encode("utf-8-sig"))
    res = client.post(f"/records/{record_id}/uploaded")
    assert (res.status_code, res.json()["status"]) == (200, "ready")
    version = store.records[record_id]["initial_text"]
    assert (version["revision"], version["status"], version["content"]) == (1, "confirmed", text)
    assert version["source_units"] == [{"start": 0, "end": len(text)}]
    assert stt.calls == 0


@pytest.mark.parametrize("encoding", ["utf-8", "utf-8-sig"])
def test_kakao_ranges_preserve_multiline_emoji_and_dates(upload_api, encoding: str):
    client, store, _, _ = upload_api
    record_id = reserve_original(upload_api, KAKAO.encode(encoding))
    res = client.post(f"/records/{record_id}/uploaded", json={"target_speaker": "대상", "provider_speaker": "제공"})
    assert (res.status_code, res.json()["status"]) == (200, "ready")
    version = store.records[record_id]["initial_text"]
    assert (version["status"], version["content"]) == ("confirmed", KAKAO)
    assert [(unit["speaker"], unit["date"], KAKAO[unit["start"]:unit["end"]])
            for unit in version["source_units"]] == [
                ("대상", "2026-11-24", "첫말 😺\r\n이어지는 줄"),
                ("제공", "2026-11-25", "둘째 🌱"),
            ]


@pytest.mark.parametrize("last", ["A", "C"])
@pytest.mark.parametrize("prefix", KAKAO_PREFIXES, ids=["none", "bom1", "bom2", "bom3", "zwsp", "nbsp", "mixed"])
def test_kakao_upload_and_review_parse_the_same_stored_text(upload_api, monkeypatch, last, prefix):
    client, store, _, _ = upload_api
    text = f"{prefix}[A] [오전 9:00] 처음🌱\r\n[B] [오전 9:01] 다음\r[{last}] [오전 9:02] 마지막"
    record_id = reserve_original(upload_api, text.encode())
    path = f"/records/{record_id}"
    required = client.post(path + "/uploaded")
    assert required.status_code == 422
    expected_names = ["A", "B"] if last == "A" else ["A", "B", "C"]
    assert required.json()["error"]["speakers"] == expected_names
    done = client.post(path + "/uploaded", json={"target_speaker": "B", "provider_speaker": "A"})
    assert (done.status_code, done.json()["status"]) == (200, "ready")
    initial, = client.get(path + "/text-versions").json()["items"]
    content = initial["content"]
    assert content == text.removeprefix("\ufeff")
    review = ReviewStore()
    review.record_kind, review.source_format = "text", "kakao"
    review.row.update(revision=2)
    monkeypatch.setitem(app.dependency_overrides, get_user_db, lambda: review)
    url = f"/text-versions/{VERSION}"
    edited = client.patch(url, json={"content": content, "expected_updated_at": review.row["updated_at"]})
    assert (edited.status_code, edited.json()["content"]) == (200, content)
    confirmed = client.post(f"{url}/confirm", headers={"X-Expected-Updated-At": edited.json()["updated_at"]})
    assert (confirmed.status_code, confirmed.json()["revision"], confirmed.json()["content"]) == (200, 2, content)
    assert review.source is not None
    assert review.source["speaker_candidates"] == expected_names
    assert review.source["units"] == store.records[record_id]["initial_text"]["source_units"]
    assert [(u["speaker"], content[u["start"]:u["end"]]) for u in review.source["units"]] == [
        ("A", "처음🌱"), ("B", "다음"), (last, "마지막"),
    ]


GATE6_HEADER = "엄마 님과 카카오톡 대화\n저장한 날짜 : 2026-12-05 15:12:00\n"


@pytest.mark.parametrize("prefix", ["[{name}] [오후 3:12] ", "2026. 12. 5. 오후 3:12, {name} : "],
                         ids=["mobile", "pc"])
def test_blank_provider_stays_selectable_but_is_not_stored(upload_api, prefix):
    client, store, _, _ = upload_api
    text = GATE6_HEADER + prefix.format(name="엄마") + "안녕\n" + prefix.format(name="나") + " "
    record_id = reserve_original(upload_api, text.encode())
    url = f"/records/{record_id}/uploaded"
    blocked = client.post(url)
    assert blocked.status_code == 422
    assert blocked.json()["error"]["speakers"] == ["엄마", "나"]
    required = client.post(url, json={"target_speaker": "엄마"})
    assert required.status_code == 422
    assert required.json()["error"]["code"] == "SPEAKER_REQUIRED"
    assert required.json()["error"]["field"] == "provider_speaker"
    assert client.get(f"/records/{record_id}/text-versions").json() == {"items": []}

    approved = client.post(url, json={"target_speaker": "엄마", "provider_speaker": "나"})
    assert (approved.status_code, approved.json()["status"]) == (200, "ready")
    item, = client.get(f"/records/{record_id}/text-versions").json()["items"]
    assert (item["revision"], item["status"], item["content"]) == (1, "confirmed", text)
    assert [(u["speaker"], text[u["start"]:u["end"]])
            for u in store.records[record_id]["initial_text"]["source_units"]] == [("엄마", "안녕")]


@pytest.mark.parametrize("provider_has_text", [False, True], ids=["persona-only", "provider-only-content"])
def test_no_nonblank_persona_utterance_fails_safely(upload_api, provider_has_text):
    client, _, _, _ = upload_api
    text = GATE6_HEADER + "[엄마] [오후 3:12] \t\u3000\n\u0085"
    speakers = {"target_speaker": "엄마"}
    if provider_has_text:
        text += "\n[나] [오후 3:13] 여보세요"
        speakers["provider_speaker"] = "나"
    record_id = reserve_original(upload_api, text.encode())
    response = client.post(f"/records/{record_id}/uploaded", json=speakers)
    assert (response.status_code, response.json()["status"], response.json()["error_code"]) == (
        200, "failed", "record_invalid_text",
    )
    assert client.get(f"/records/{record_id}/text-versions").json() == {"items": []}


def test_mixed_multiline_utterances_skip_only_wholly_blank_messages(upload_api):
    client, store, _, _ = upload_api
    text = GATE6_HEADER + ("[엄마] [오후 3:12] \t\u3000\r\n\u0085\r\n[나] [오후 3:13] 응\r\n"
                          "[엄마] [오후 3:14] \r\n안녕🌱\r\n\u00a0\r\n계속\r\n[나] [오후 3:15] \t")
    record_id = reserve_original(upload_api, text.encode())
    result = client.post(f"/records/{record_id}/uploaded", json={"target_speaker": "엄마", "provider_speaker": "나"})
    assert (result.status_code, result.json()["status"]) == (200, "ready")
    assert [(u["speaker"], text[u["start"]:u["end"]])
            for u in store.records[record_id]["initial_text"]["source_units"]] == [
        ("나", "응"), ("엄마", "\r\n안녕🌱\r\n\u00a0\r\n계속"),
    ]


def test_blank_plain_upload_has_no_version(upload_api):
    client, _, _, _ = upload_api
    record_id = reserve_original(upload_api, "\t\u0085\r\n\u3000".encode("utf-8-sig"))
    response = client.post(f"/records/{record_id}/uploaded")
    assert (response.status_code, response.json()["error"]["code"]) == (422, "INVALID_INPUT")
    assert client.get(f"/records/{record_id}/text-versions").json() == {"items": []}


@pytest.mark.parametrize("code,unknown", [("22023", False), ("22023", True), ("22000", False)])
def test_rejected_finish_only_terminalizes_known_invalid_parameters(upload_api, monkeypatch, code, unknown):
    client, store, _, _ = upload_api
    actual_finish = store.finish_record_processing
    attempts = []

    async def finish(record_id, *, expected_updated_at, result):
        attempts.append((expected_updated_at, result.get("error_code")))
        if len(attempts) == 1:
            raise db.ValidationError(code=code, outcome_unknown=unknown)
        return await actual_finish(record_id, expected_updated_at=expected_updated_at, result=result)

    monkeypatch.setattr(store, "finish_record_processing", finish)
    rid = reserve_original(upload_api, b"synthetic")
    url = f"/records/{rid}/uploaded"
    response = client.post(url)
    if code == "22023" and not unknown:
        assert (response.status_code, response.json()["status"], response.json()["error_code"]) == (
            200, "failed", "record_invalid_text",
        )
        retried = client.post(url)
        assert (retried.status_code, retried.json()["error"]["code"]) == (409, "CONFLICT")
        assert store.records[rid]["status"] == "failed"
        assert attempts == [(attempts[0][0], None), (attempts[0][0], "record_invalid_text")]
    else:
        assert response.status_code >= 400
        assert store.records[rid]["status"] == "uploaded"
        assert len(attempts) == 1
    assert client.get(f"/records/{rid}/text-versions").json() == {"items": []}


def test_record_stt_never_uses_real_chat_provider(upload_api, monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import Mock

    from app.clients import stt

    monkeypatch.delitem(app.dependency_overrides, get_record_stt)
    monkeypatch.setattr(stt, "get_settings", lambda: SimpleNamespace(
        stt_provider="elevenlabs", elevenlabs_api_key=Mock(),
        elevenlabs_base_url="https://example.invalid", elevenlabs_stt_model="synthetic",
        elevenlabs_language_code=None, elevenlabs_timeout_seconds=1,
    ))
    external = Mock(side_effect=AssertionError("external record STT"))
    monkeypatch.setattr(stt, "ElevenLabsSTT", external)
    client, store, _, _ = upload_api
    record_id = reserve_original(upload_api, WAV, audio=True)
    result = client.post(f"/records/{record_id}/uploaded")
    assert (result.status_code, result.json()["status"]) == (200, "ready")
    draft = store.records[record_id]["initial_text"]
    assert draft["status"] == "draft" and "recording" in draft["content"]
    assert "sample.wav" not in draft["content"]
    external.assert_not_called()


def test_record_stt_mock_is_blocked_in_production(upload_api, monkeypatch):
    from types import SimpleNamespace

    from app.services import record_processing

    monkeypatch.delitem(app.dependency_overrides, get_record_stt)
    monkeypatch.setattr(record_processing, "get_settings", lambda: SimpleNamespace(app_env="prod"))
    client, store, _, _ = upload_api
    record_id = reserve_original(upload_api, WAV, audio=True)
    result = client.post(f"/records/{record_id}/uploaded")
    assert (result.status_code, result.json()["status"], result.json()["error_code"]) == (
        200, "failed", "record_stt_failed",
    )
    assert client.get(f"/records/{record_id}/text-versions").json() == {"items": []}


def test_audio_reservation_is_refused_in_production(upload_api, monkeypatch):
    from app.services import records

    settings = records.get_settings().model_copy(update={"app_env": "prod"})
    monkeypatch.setattr(records, "get_settings", lambda: settings)
    client, store, _, _ = upload_api
    reserve_original(upload_api, KAKAO.encode())  # 텍스트 기록은 그대로 받는다.
    before = len(store.records)
    persona = client.post("/personas", json={"name": "합성 대상"}).json()["id"]
    response = client.post("/records", json={
        "persona_id": persona, "kind": "audio", "original_name": "sample.wav", "mime_type": "audio/wav",
        "size_bytes": len(WAV), "consent_version": "v1",
        "consent_at": datetime(2026, 1, 1, tzinfo=timezone.utc).isoformat(),
    })
    error = response.json()["error"]
    assert (response.status_code, error["code"], error["field"]) == (422, "AUDIO_RECORD_UNAVAILABLE", "kind")
    assert len(store.records) == before and "upload" not in response.json()


@pytest.mark.parametrize("target,provider", [(None, None), ("엄마", "없는이"), ("엄마", "엄마")])
def test_resumed_kakao_requires_valid_selection(upload_api, target, provider):
    client, store, _, _ = upload_api
    record_id = reserve_original(upload_api, KAKAO.encode())
    store.records[record_id].update(status="uploaded", target_speaker=target, provider_speaker=provider)
    response = client.post(f"/records/{record_id}/uploaded")
    assert (response.status_code, response.json()["status"], response.json()["error_code"]) == (
        200, "failed", "speaker_required",
    )
    assert client.get(f"/records/{record_id}/text-versions").json() == {"items": []}


@pytest.mark.parametrize("metadata_first", [False, True], ids=["25-mib-count", "metadata-bytes"])
def test_kakao_over_budget_never_sends_a_revision(upload_api, metadata_first):
    client, store, _, _ = upload_api
    name = "가" * 100 if metadata_first else "A"
    message = f"[{name}] [오전 9:00] x\n".encode()
    limit = 25 * 1024 * 1024
    data = (message * 4000 if metadata_first else
            message * (limit // len(message)) + b" " * (limit % len(message)))
    record_id = reserve_original(upload_api, data)
    response = client.post(f"/records/{record_id}/uploaded", json={"target_speaker": name})
    assert (response.status_code, response.json()["status"], response.json()["error_code"]) == (
        200, "failed", "record_invalid_text",
    )
    assert "initial_text" not in store.records[record_id]
    assert client.get(f"/records/{record_id}/text-versions").json() == {"items": []}


@pytest.mark.parametrize("title_first", [True, False], ids=["title-first", "saved-date-first"])
@pytest.mark.parametrize(
    ("spacing", "newline", "suffix"),
    [
        (" ", "\n", ""),
        ("  ", "\n", ""),
        ("\t", "\r\n", "\t "),
        ("\u00a0", "\r\n", "\u00a0"),
        (" \t\u00a0", "\r\n", " \t\u00a0"),
        ("", "\n", ""),
    ],
    ids=["standard", "two-spaces", "tab-crlf", "nbsp-crlf", "mixed-crlf", "no-gap"],
)
@pytest.mark.parametrize(
    ("saved", "message"),
    [
        ("2026년 12월 4일 오후 1:00", "2026년 12월 4일 오후 1:01, 엄마 : 안녕"),
        ("2026-12-04 13:00:00", "[엄마] [오후 1:01] 안녕"),
    ],
    ids=["pc", "mobile"],
)
def test_single_message_export_requires_speaker_in_both_header_orders(
    upload_api, title_first, spacing, newline, suffix, saved, message,
):
    client, store, _, _ = upload_api
    header = (f"엄마 님과 카카오톡{spacing or ' '}대화{suffix}", f"저장한 날짜 :{spacing}{saved}{suffix}")
    text = newline.join((*(header if title_first else header[::-1]), message))
    record_id = reserve_original(upload_api, text.encode())
    url = f"/records/{record_id}/uploaded"

    res = client.post(url)
    assert (res.status_code, res.json().get("error", {}).get("code")) == (422, "SPEAKER_REQUIRED")
    versions = client.get(f"/records/{record_id}/text-versions")
    assert (versions.status_code, versions.json()) == (200, {"items": []})

    confirmed = client.post(url, json={"target_speaker": "엄마"})
    assert confirmed.status_code == 200 and confirmed.json()["status"] == "ready"
    version = store.records[record_id]["initial_text"]
    assert (version["status"], version["content"]) == ("confirmed", text)
    assert [(unit["speaker"], text[unit["start"]:unit["end"]]) for unit in version["source_units"]] == [
        ("엄마", "안녕"),
    ]


@pytest.fixture(scope="module")
def origin_main_analyze():
    # Snapshot of origin/main at 5c22c133; CI does not need Git history to run the comparison.
    source = Path(__file__).with_name("fixtures") / "kakao_origin_main_5c22c133.txt"
    return run_path(str(source))["analyze_text"]


@pytest.mark.parametrize("title_first", [True, False], ids=["title-first", "saved-date-first"])
@pytest.mark.parametrize(
    ("message_line", "separator_template"),
    [
        ("2026년 12월 4일 오전 9:00, 엄마 : 안녕",
         "2026년{gap}12월{gap}5일{gap}오전{gap}9:10"),
        ("[엄마] [오전 9:00] 안녕",
         "-----{gap}2026년{gap}12월{gap}5일{gap}토요일{gap}-----"),
    ],
    ids=["pc", "mobile"],
)
def test_kakao_unicode_exports_never_lose_a_speaker_or_auto_confirm(
    upload_api, origin_main_analyze, title_first, message_line, separator_template,
):
    client, store, _, _ = upload_api
    rng = Random(50405)
    whitespace = tuple(ch for code in range(maxunicode + 1) if (ch := chr(code)).isspace() and ch not in "\r\n")
    baseline_hits = 0
    for char in whitespace:
        for trial in range(20):
            run = char * rng.randint(1, 3) + rng.choice(("", " ", "\t", "\u00a0"))
            newline = rng.choice(("\n", "\r\n", "\r"))
            bom = rng.choice(("", "\ufeff"))
            # Retain a base-compatible control for every whitespace character in every format/order.
            gap, leading = (" ", "") if trial == 0 else (run, rng.choice(("", run)))
            title = f"{leading}엄마 님과 카카오톡{gap}대화{run}"
            saved = f"{leading}저장한{gap}날짜{gap}:{gap}2026년{gap}12월{gap}4일{gap}오전{gap}9:00{run}"
            header = (title, saved) if title_first else (saved, title)
            separator = leading + separator_template.format(gap=run) + run
            text = newline.join((*header, message_line, separator))
            data = (bom + text).encode("utf-8")
            case = (f"U+{ord(char):04X}", trial, repr(newline), bool(bom))

            base = origin_main_analyze(data)
            analysis = analyze_text(data)
            if base.kakao:
                baseline_hits += 1
                assert set(base.speakers) <= set(analysis.speakers), case
            assert (analysis.kakao, analysis.speakers, analysis.messages) == (True, ["엄마"], 1), case

            record_id = reserve_original(upload_api, data)
            url = f"/records/{record_id}/uploaded"
            blocked = client.post(url)
            assert (blocked.status_code, blocked.json().get("error", {}).get("code")) == (422, "SPEAKER_REQUIRED"), case
            versions = client.get(f"/records/{record_id}/text-versions")
            assert (versions.status_code, versions.json()) == (200, {"items": []}), case
            approved = client.post(url, json={"target_speaker": "엄마"})
            assert (approved.status_code, approved.json().get("status")) == (200, "ready"), case
            version = store.records[record_id]["initial_text"]
            assert (version["status"], version["content"]) == ("confirmed", text), case
            assert [(unit["speaker"], text[unit["start"]:unit["end"]]) for unit in version["source_units"]] == [
                ("엄마", "안녕"),
            ], case
    assert baseline_hits >= len(whitespace)


@pytest.mark.parametrize(
    ("text", "speaker", "utterance"),
    [
        (
            "엄마 님과 카카오톡 대화\n[엄마] [오전 9:00] 안녕\n저장한 날짜 : 2026년 12월 4일 오후 1:00",
            "엄마",
            "안녕\n저장한 날짜 : 2026년 12월 4일 오후 1:00",
        ),
        (
            "엄마 님과 카카오톡 대화\n2026년 12월 4일 오전 9:00, 엄마 : 안녕\n저장한 날짜 : 2026년 12월 4일 오후 1:00",
            "엄마",
            "안녕\n저장한 날짜 : 2026년 12월 4일 오후 1:00",
        ),
        (
            "엄마 님과 카카오톡 대화\n저장한 날짜 : 2026년 12월 4일 오후 1:00\n"
            "2026년 12월 4일 오전 9:00, 엄마\u3000:\u3000팀 : 안녕",
            "엄마\u3000:\u3000팀",
            "안녕",
        ),
        (
            "엄마 님과 카카오톡 대화\n저장한 날짜 : 2026년 12월 4일 오후 1:00\n"
            "[엄마]\u3000[오전 8:00] 팀] [오전 9:00] 안녕",
            "엄마]\u3000[오전 8:00] 팀",
            "안녕",
        ),
    ],
    ids=["mobile-late-header", "pc-late-header", "pc-delimiter-in-name", "mobile-delimiter-in-name"],
)
def test_upload_preserves_base_speaker_and_utterance(upload_api, text: str, speaker: str, utterance: str) -> None:
    client, store, _, _ = upload_api
    record_id = reserve_original(upload_api, text.encode())
    url = f"/records/{record_id}/uploaded"

    blocked = client.post(url)
    error = blocked.json().get("error", {})
    assert (blocked.status_code, error.get("code"), error.get("speakers")) == (422, "SPEAKER_REQUIRED", [speaker])
    assert client.get(f"/records/{record_id}/text-versions").json() == {"items": []}

    approved = client.post(url, json={"target_speaker": speaker})
    assert (approved.status_code, approved.json().get("status")) == (200, "ready")
    version = store.records[record_id]["initial_text"]
    assert (version["status"], version["content"]) == ("confirmed", text)
    assert [(unit["speaker"], text[unit["start"]:unit["end"]]) for unit in version["source_units"]] == [
        (speaker, utterance),
    ]


def test_audio_duplicate_completion_keeps_original_draft_without_calling_stt_again(upload_api):
    client, store, _, stt = upload_api
    record_id = reserve_original(upload_api, WAV, audio=True)
    url = f"/records/{record_id}/uploaded"
    first = client.post(url)
    assert (first.status_code, first.json()["status"]) == (200, "ready")
    draft = store.records[record_id]["initial_text"]
    assert (draft["revision"], draft["content"], draft["status"], draft["confirmed_at"]) == (1, TRANSCRIPT, "draft", None)
    assert client.post(url).json() == first.json()
    assert store.records[record_id]["initial_text"]["id"] == draft["id"]
    assert stt.calls == 1


def test_stt_failure_stores_safe_code_and_does_not_create_draft(upload_api):
    client, store, _, stt = upload_api
    stt.failure = True
    record_id = reserve_original(upload_api, WAV, audio=True)
    res = client.post(f"/records/{record_id}/uploaded")
    assert (res.status_code, res.json()["status"], res.json()["error_code"]) == (200, "failed", "record_stt_failed")
    assert "initial_text" not in store.records[record_id]
    assert "private-provider-detail" not in res.text
