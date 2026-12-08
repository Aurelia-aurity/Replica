"""음성 대화 한 턴: 음성 → STT → LLM → TTS. 단계마다 DB에 시도 번호와 결과를 저장한다.

규칙의 원본은 contracts/app-backend/api-spec.md `/chat/voice`·`/chat/turns/{turn_id}/tts`, backend-db 명세
'음성 턴의 호출 순서'다. 단계 처리는 turn_stages.py를 함께 쓴다.
- 같은 turn_id의 재전송: 끝난 단계는 건너뛰고, 실패했거나 시작 전인 단계부터 새 시도로 이어간다.
- STT·LLM 실패는 오류(stage 포함)로 응답한다. TTS 실패는 전사문·답변을 유지한 채 200으로 응답한다.
- 응답 음성은 저장하지 않는다. TTS까지 끝난 턴을 다시 보내면 답변 텍스트로 음성을 다시 합성해 돌려준다
  (DB 상태는 바꾸지 않는다).
"""

import hashlib
import time
from uuid import UUID

from app.clients.llm import LLMClient
from app.clients.stt import STTClient
from app.clients.tts import TTSClient
from app.db import UserDatabase
from app.schemas.chat import ChatVoiceResponse, Timings, TtsError, TurnTtsResponse, TurnTtsTimings
from app.services import turn_stages as stages
from app.services.chat_result import validate_saved_reply
from app.services.turn_binding import TtsTarget, TurnKey, saved_transcript
from app.services.turn_writes import record_total_ms


async def handle_voice_turn(
    user_db: UserDatabase,
    stt: STTClient,
    llm: LLMClient,
    tts: TTSClient,
    *,
    session_id: UUID,
    turn_id: UUID,
    audio: bytes,
    filename: str,
    content_type: str | None,
) -> ChatVoiceResponse:
    with stages.turn_errors(turn_id):
        return await _run(user_db, stt, llm, tts, session_id, turn_id, audio, filename, content_type)


async def _run(user_db, stt, llm, tts, session_id, turn_id, audio, filename, content_type) -> ChatVoiceResponse:
    started = time.perf_counter()
    # 같은 turn_id에 다른 음성을 보내면 해시가 달라 TURN_ID_CONFLICT가 된다.
    turn = await user_db.create_chat_turn(
        session_id, turn_id, input_mode="voice", audio_sha256=hashlib.sha256(audio).hexdigest()
    )
    TurnKey(turn_id, session_id).require(turn, "llm")
    target = TtsTarget(user_db, TurnKey.from_row(turn, "tts"))
    turn = await stages.refresh_if_stale(user_db, turn, target.turn)
    if stages.is_running(turn):
        raise stages.conflict()

    # 1) STT: 끝났으면 저장된 전사문을 쓴다.
    stt_ms = turn.get("stt_ms")
    if turn["question_status"] == "done" or turn["answer_status"] == "done":
        transcript = saved_transcript(turn)
    else:
        transcript, stt_ms = await stages.run_stt_stage(user_db, stt, turn, audio, filename, content_type,
                                                       expected=target.turn)

    # 2) LLM: 끝났으면 저장된 답변을 쓴다. 새로 실행하면 DB가 TTS 상태를 비운다.
    if turn["answer_status"] != "done":
        result = await stages.run_llm_stage(user_db, llm, turn, transcript, expected=target.turn, with_audio=True)
        answer, finish_reason, model_name = result.text, result.finish_reason, result.model_name
        llm_ms, tts_status = result.llm_ms, None
        evidence = result.evidence
    else:
        # 재사용하는 값이 응답 계약에 맞아야 외부 TTS에 넘길 수 있다.
        saved = validate_saved_reply(turn, llm.name, 0)
        completed = ChatVoiceResponse(
            turn_id=saved.turn_id, transcript=transcript, answer=saved.answer,
            finish_reason=saved.finish_reason, model_name=saved.model_name,
            tts_status="failed", timings=Timings(stt_ms=stt_ms, llm_ms=saved.timings.llm_ms, total_ms=0),
        )
        answer, finish_reason, model_name = completed.answer, completed.finish_reason, completed.model_name
        transcript, stt_ms = completed.transcript, completed.timings.stt_ms
        llm_ms, tts_status = completed.timings.llm_ms, turn.get("tts_status")
        evidence = saved.evidence

    # 3) TTS: 실패해도 텍스트는 유지한다. 음성은 저장하지 않아 이미 끝난 턴은 다시 합성만 한다(DB는 그대로).
    if tts_status == "ready":
        speech = await stages.synthesize(tts, answer, request_started=started, target=target)
        tts_ms = speech.tts_ms
    else:
        speech = await stages.run_tts_stage(user_db, tts, turn, request_started=started)
        tts_ms = speech.tts_ms

    total_ms = stages.elapsed_ms(started)
    # 확인된 TTS 시도에만 전체 시간을 기록한다. 재합성이나 저장 결과가 불명인 시도는 건너뛴다.
    await _record_tts_total(user_db, speech, total_ms)
    # 오디오가 없어도 전사문과 답변을 반환하므로 최초 생성 건을 확인한다.
    await target.confirm()

    tts_error = None if speech.ok else TtsError(code="TTS_FAILED", message=stages.TTS_FAILED_MESSAGE)
    return ChatVoiceResponse(
        turn_id=turn_id,
        transcript=transcript,
        answer=answer,
        finish_reason=finish_reason,
        model_name=model_name,
        tts_status="ready" if speech.ok else "failed",
        audio_base64=speech.audio_base64,
        audio_format=speech.audio_format,
        tts_error=tts_error,
        timings=Timings(stt_ms=stt_ms, llm_ms=llm_ms, tts_ms=tts_ms, total_ms=total_ms),
        evidence=evidence,
    )


async def handle_turn_tts(user_db: UserDatabase, tts: TTSClient, turn_id: UUID) -> TurnTtsResponse:
    """완료된 답변을 음성으로 합성한다(텍스트 턴의 '음성 재생', TTS 실패 뒤 재시도, 이미 끝난 턴의 다시 듣기).

    합성 중인 턴, 답변이 아직 없는 턴은 409다. 음성은 저장하지 않으므로 이미 끝난(ready) 턴은 DB를 바꾸지 않고
    다시 합성만 하며, 그 합성이 실패해도 502 TTS_FAILED만 돌려주고 ready 상태와 답변은 그대로 둔다.
    """
    with stages.turn_errors(turn_id):
        started = time.perf_counter()
        turn = await user_db.get_turn(turn_id)
        TurnKey(turn_id).require(turn, "llm")
        if turn["answer_status"] != "done":
            raise stages.conflict()
        target = TtsTarget(user_db, TurnKey.from_row(turn, "tts"))
        turn = await stages.refresh_if_stale(user_db, turn, target.turn)
        if turn["answer_status"] != "done":
            raise stages.conflict()
        answer = validate_saved_reply(turn, "unknown", 0).answer
        if turn.get("tts_status") == "ready":
            speech = await stages.synthesize(tts, answer, request_started=started, target=target)
        else:
            # 실행권 조건(tts_status 없음 또는 failed)은 start_chat_stage가 검사한다.
            speech = await stages.run_tts_stage(user_db, tts, turn, request_started=started)
        total_ms = stages.elapsed_ms(started)
        await _record_tts_total(user_db, speech, total_ms)
        if not speech.ok:
            raise stages.tts_failed_error()
        await target.confirm()
        return TurnTtsResponse(
            turn_id=turn_id,
            tts_status="ready",
            audio_base64=speech.audio_base64,
            audio_format=speech.audio_format,
            timings=TurnTtsTimings(tts_ms=speech.tts_ms, total_ms=total_ms),
        )


async def _record_tts_total(user_db: UserDatabase, speech: stages.TtsStageResult, total_ms: int) -> None:
    if (claim := speech.claim) is not None:
        turn_id = claim.turn.id
        claim.require(await user_db.get_turn(turn_id), "ready" if speech.ok else "failed")
        await record_total_ms(user_db, turn_id, "tts", claim.number, total_ms,
                              expected_turn_no=claim.turn.tts_turn_no)
