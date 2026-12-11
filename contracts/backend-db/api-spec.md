# 레플리카 API 명세서: 백엔드 ↔ DB

#121의 분석·색인·스냅샷·게시 SQL 호출과 적용 순서는 [개인화 DB 수명주기 계약](personalization-lifecycle.md)에 정리한다.

기준일 2026-11-01 · DB 담당의 이슈 #25·#26, PR #45·#61과 `main`의 백엔드 구현(#63)을 바탕으로 정리했습니다. 팀 검토를 거쳐 병합하기 전까지는 합의된 규격이 아닙니다.

**[구현]** `main`에 코드가 있고 동작함   **[제안]** 이슈를 근거로 이 문서가 제안한 규격   **[미정]** 아직 정해지지 않음   (표에서 `필수`는 필수 여부)

- [1. 백엔드 ↔ DB API](#s1)
- [2. DB 오류 메시지](#s2)

관련 문서: [앱 ↔ 백엔드 규격](../app-backend/api-spec.md) (이 문서에서 "앱↔백엔드 규격 문서"로 부름)

<a id="s1"></a>

## 1. 백엔드 ↔ DB API (백엔드가 호출하는 DB 함수)

DB 담당의 이슈 #25(스키마·SQL 함수)·#26(Python 함수 명세)과 PR #45·#61입니다. 모듈 위치는 `backend/app/db/`이고 설명 문서는 `docs/architecture/db-python-api.md`(PR #61)입니다. 현재 `main`에는 챗 API(#63)가 쓰는 사본이 들어 있으며 PR #61 병합 뒤 정리할 예정입니다. 실제 Supabase 연결에서 정상 로그인 사용자의 읽기·쓰기를 확인한 결과는 PR #61에서 검토합니다.

### 연결과 사용 방식

| 항목 | 내용 |
|---|---|
| 초기화 | `db = Database(Settings.from_env())` |
| 요청별 사용자 확인 | `user_db = await db.for_user(access_token)` — Supabase Auth 서버로 토큰을 확인하고 검증한 사용자 id를 내부에서 주입. **호출자가 `user_id`를 넘기는 인자는 없음** |
| 호출 방식 | 모든 메서드는 `await`로 호출 (비동기). UUID 인자는 UUID 객체 또는 문자열, 시간은 timezone-aware `datetime` |
| 권한 모델 | 읽기: 공개 키 + 사용자 JWT(RLS 적용). 쓰기·RPC: 서버 비밀 키를 쓰되 모든 소유자 조건은 검증한 사용자 id에서만 생성. 일반 로그인 사용자는 자기 데이터 읽기만 가능 |
| 반환 | `Row`: DB 행의 JSON dict (UUID·시간은 문자열). `list[Row]`: 행 목록. 읽을 수 없거나 다른 사용자 소유인 단건은 동일하게 `NotFoundError` |
| 목록 | 기본 `limit` 50, 최대 100, `offset` 0 이상. 순서는 생성 시각 내림차순 + UUID 내림차순 (턴만 `turn_no` 오름차순). 조회 중 새 행이 생기면 중복·이동 가능 |
| 쓰기 재시도 | 네트워크 실패 시 쓰기를 자동 재시도하지 않음. 불확실한 쓰기는 호출 전에 ID를 만들어 두고 같은 ID로 조회해 확인 |
| 비밀 보호 | 사용자 토큰·서버 키를 로그·예외 문자열·반환값에 포함하지 않음 |

#### 환경변수

| 이름 | 필수 | 설명 |
|---|---|---|
| `SUPABASE_URL` | 필수 | Supabase 프로젝트 주소 |
| `SUPABASE_PUBLISHABLE_KEY` | 필수 | 공개용 키 (읽기에 사용, 사용자 JWT와 함께 RLS 적용). 기존 이름 `SUPABASE_ANON_KEY`도 지원 |
| `SUPABASE_SECRET_KEY` | 필수 | 서버 비밀 키 (쓰기·RPC에 사용). 기존 이름 `SUPABASE_SERVICE_ROLE_KEY`도 지원. 앱·저장소에 넣지 않음 |
| `SUPABASE_DB_TIMEOUT_SECONDS` | 선택 | DB 호출 타임아웃. 기본 10초 |

### 대화 함수 (이슈 #6 · #7 · #12)

| 함수 | 인자 (`*` 뒤는 이름을 지정해 호출) | 반환 | 동작·제약 |
|---|---|---|---|
| `create_persona` | `name: str`, `*`, `persona_id: UUID \| None = None` | `Row` | 대화 상대 생성 |
| `get_persona` | `persona_id: UUID` | `Row` | `active` 상태만 조회 |
| `list_personas` | `*`, `limit: int = 50`, `offset: int = 0` | `list[Row]` |  |
| `update_persona_addresses` | `persona_id: UUID \| str`, `*`, `fields: PersonaPatch \| Mapping[str, str \| None]` | `Row` | 본인 소유의 `active` 대화 상대 호칭 수정. 생략된 키와 `data_revision`은 보존. 새 SQL RPC 호출이며 세부 규칙은 [개인화 DB 수명주기 명세](personalization-lifecycle.md)를 따른다 |
| `create_session` | `persona_id: UUID`, `*`, `ai_notice_ack_at: datetime`, `title: str \| None = None`, `session_id: UUID \| None = None` | `Row` | 같은 사용자의 `active` 대화 상대에만 생성하며, 대화 상대가 없거나 남의 것이면 `NotFoundError`. `ai_notice_ack_at`은 시간대를 포함해야 하고 **현재 시각보다 미래이면 `ValidationError`**. `title` 최대 200자 |
| `get_session` | `session_id: UUID` | `Row` |  |
| `list_sessions` | `*`, `persona_id: UUID \| None = None`, `limit: int = 50`, `offset: int = 0` | `list[Row]` |  |
| `delete_session_rows` | `session_id: UUID` | `None` | DB의 대화방과 턴만 삭제. 파일·계정 삭제 아님. 대화방이 없거나 남의 것이면 `NotFoundError` |
| `create_chat_turn` | `session_id: UUID`, `turn_id: UUID`, `*`, `input_mode: "text" \| "voice"`, `question: str \| None = None`, `audio_sha256: str \| None = None` | `Row` | 텍스트는 `question` 필수(공백만 불가)이고 `audio_sha256`을 함께 주면 `ValidationError`. **음성은 업로드한 원본 바이트의 SHA-256(소문자 64자리 hex)이 필수**이고 `question`을 함께 주면 `ValidationError`. 대화방이 없거나 남의 것이면 `NotFoundError`. 같은 ID·같은 입력의 재전송은 기존 턴을 재사용하고, **같은 ID에 다른 입력은 `ConflictError`** |
| `start_chat_stage` | `turn_id: UUID`, `stage: "stt" \| "llm" \| "tts"`, `*`, `model_name: str \| None = None`, `with_audio: bool = False`, `request_id: UUID \| None = None`, `expected_turn_no: int \| None = None`, `min_attempt: int \| None = None` | `Row` | 단계 실행권 확보. 해당 `*_attempt`(시도 번호)를 반환하며 **확보에 성공한 요청만 외부 호출**. 재시작은 새 시도 번호. **`stage`가 `llm`이면 `model_name`이 필수**(비어 있지 않은 문자열)이고 `stt`·`tts`에서 `model_name`을 넘기면 `ValidationError`. `with_audio`는 음성도 요청할 때. **`request_id`는 `llm`에서만** 줄 수 있고(다른 단계에서 주면 `ValidationError`), 이 시도의 AI 요청 ID를 AI 호출 전에 DB에 먼저 기록해 연결함 |
| `finish_chat_stage` | `turn_id: UUID`, `stage: "stt" \| "llm" \| "tts"`, `*`, `attempt: int`, `ok: bool`, `text: str \| None = None`, `elapsed_ms: int \| None = None`, `error_code: str \| None = None`, `total_ms: int \| None = None`, `finish_reason: "stop" \| "length" \| None = None`, `request_id: UUID \| None = None`, `expected_turn_no: int \| None = None` | `Row` | 해당 시도의 `pending` 결과만 저장. 이전 시도의 늦은 결과는 `ConflictError`. `attempt`는 1 이상, `elapsed_ms`는 0 이상, **`ok`가 true인 `stt`·`llm` 단계는 `text`가 비어 있지 않아야 함**. TTS 실패는 완료된 답변 텍스트를 지우지 않음. `finish_reason`은 성공한 `llm`에서만, `request_id`는 `llm`에서만 줄 수 있음. **`request_id`로 연결된 LLM 시도는 성공할 때도 실패할 때도 같은 `request_id`로 마무리해야 하며, 없이 마무리하면 `ConflictError`(`55000`)** (이 검사는 PR #61의 코드와 `infra/supabase/guard_llm_request_id.sql`에 있음) |
| `expire_chat_stages` | `*`, `started_before: datetime`, `tts_started_before: datetime \| None = None` | `int` | 기준 시각보다 오래 실행 중인 단계를 실패 처리하고 처리한 단계 수를 반환 (예: `tts_timeout`). `tts_started_before`를 주면 TTS 단계에만 그 기준을 쓰고(자동 재시도로 오래 걸리는 TTS를 위한, 더 이른 시각), 주지 않으면 `started_before`를 TTS에도 쓴다. 두 시각 모두 시간대가 있어야 하며 미래일 수 없다. 사용자의 모든 턴이 대상이다. RPC는 두 기준을 항상 명시해 받는 `expire_chat_stages_v2`(기본 인자 없음)를 호출하고, 기존 2인자 `expire_chat_stages`는 구버전 호환을 위해 그대로 둔다. 두 함수 모두 `service_role`만 실행할 수 있다 |
| `record_turn_total_ms` | `turn_id: UUID`, `stage: "stt" \| "llm" \| "tts"`, `*`, `attempt: int`, `total_ms: int`, `expected_turn_no: int \| None = None` | `Row` | 요청 전체 소요 시간(NFR-01)을 마지막으로 끝난 단계에 기록. 끝난 최신 시도에만 쓸 수 있고, 이전 시도의 늦은 기록은 `ConflictError`(덮어쓰지 않음) |
| `get_turn` | `turn_id: UUID` | `Row` |  |
| `list_turns` | `session_id: UUID`, `*`, `after_turn_no: int = 0`, `limit: int = 50` | `list[Row]` | `turn_no` 오름차순 커서 조회. 대화방이 없거나 남의 것이면 `NotFoundError` |
| `get_recent_history` | `session_id: UUID`, `*`, `limit: int = 20`, `before_turn_id: UUID \| None = None`, `expected_turn_no: int \| None = None` | `list[dict]` | AI에 보낼 이력. 질문·답변이 모두 `done`인 턴만 최근 `limit`(1~20)쌍을 오래된 순으로 `{user, assistant}`로 반환. `before_turn_id`가 있으면 그 턴보다 앞선 것만. 대화방이 없거나 남의 것이면 `NotFoundError` |

### 기록·전사문 함수 (이슈 #9 · #10)

| 함수 | 인자 (`*` 뒤는 이름을 지정해 호출) | 반환 | 동작·제약 |
|---|---|---|---|
| `reserve_record` | `persona_id: UUID`, `*`, `kind: "text" \| "audio"`, `original_name: str`, `mime_type: str`, `size_bytes: int`, `consent_at: datetime`, `consent_version: str`, `record_id: UUID \| None = None`, `target_speaker: str \| None = None`, `provider_speaker: str \| None = None` | `Row` | `uploading` 상태로 예약하고 `user_id`·`record_id`·원본 경로 생성. **파일 자체는 저장하지 않음**. 원본 이름 최대 255자, 동의 버전 최대 100자. 화자 선택값(카카오톡 내보내기, 각 1~100자)은 값이 있을 때만 저장(#124에서 `provider_speaker` 컬럼과 함께 추가. 2026-11-24 개발 Supabase에 적용·호출을 확인했고 #124는 2026-11-28 `main`에 병합됨) |
| `get_record` | `record_id: UUID` | `Row` | `deleting` 상태는 제외 |
| `list_records` | `*`, `persona_id: UUID \| None = None`, `limit: int = 50`, `offset: int = 0` | `list[Row]` |  |
| `update_record_status` | `record_id: UUID`, `*`, `expected_status: str`, `status: str`, `error_code: str \| None = None` | `Row` | 예상 상태와 일치할 때만 변경. 허용되지 않는 전이(아래 '기록 상태 전이')나 잘못된 상태 이름은 `ValidationError`, 현재 상태가 `expected_status`와 다르면 `ConflictError`. `deleting`으로의 변경은 삭제 요청 함수만 가능. `error_code`는 영문·숫자·`.`·`-`·`_` 1~64자 |
| `update_record_upload` | `record_id: UUID`, `*`, `expected_updated_at: datetime`, `status: "uploading" \| "uploaded"`, `speakers: Mapping[str, str \| None]`, `error_code: str \| None = None` | `Row` | SQL RPC `update_record_upload`(#121·#124)를 호출해 업로드 확인 단계의 화자·상태·오류를 한 번에 저장(2026-11-24 개발 Supabase에 적용·호출 확인, #124는 2026-11-28 `main`에 병합됨). 기록이 `uploading`이고 `updated_at`이 `expected_updated_at`(파일을 검사하기 전에 읽은 값)과 같을 때만 저장하며, 아니면 `ConflictError`(SQL 55000). `speakers`는 `target_speaker`·`provider_speaker`의 부분 매핑으로 생략한 키는 유지하고 `None`은 지움(각 1~100자). 제공자만 지정하거나 두 역할이 같거나 음성 기록에 화자를 지정하면 `ValidationError`. `error_code`는 `None` 또는 `speaker_required`·`speaker_not_found`·`speaker_not_allowed`이며 `uploaded`로 바꿀 때는 `None`이어야 함. 없거나 삭제 중인 기록은 `NotFoundError` |
| `create_text_draft` | `record_id: UUID`, `*`, `revision: int`, `content: str`, `text_version_id: UUID \| None = None` | `Row` | 양의 `revision`의 초안 생성. 같은 번호가 있으면 `ConflictError` |
| `get_text_version` | `text_version_id: UUID`, `*`, `include_content: bool = True` | `Row` | 검토용 본문과 표시 필드를 반환한다. `include_content=False`는 소유권·상태·수정 시각을 확인하는 데 필요한 필드만 읽는다 |
| `list_text_versions` | `record_id: UUID` | `list[Row]` | `revision` 오름차순 |
| `edit_text_draft` | `text_version_id: UUID`, `*`, `content: str`, `expected_updated_at: datetime` | `Row` | 동명 RPC로 최신 `draft`를 잠그고 예상 시각이 일치할 때만 편집. 비초안·구버전·시각 불일치는 `55000`. 확정본은 덮어쓰지 않음 |
| `confirm_current_record_text` | `text_version_id: Identifier`, `*`, `expected_updated_at: datetime`, `source: ProcessedText` | `Row` | 최신 초안과 수정 시각을 잠금 아래 검사하고 `confirm_record_text_v2` 호출 |
| `finish_record_processing` | `record_id: Identifier`, `*`, `expected_updated_at: datetime`, `result: ProcessedText \| FailedProcessing` | `Row` | `uploaded`의 수정 시각을 잠금 아래 검사해 최초 초안과 `ready`(텍스트는 자동 확정) 또는 `failed`를 한 트랜잭션에서 저장. 최초 카카오톡 `result.speaker_candidates`는 공백 발화의 화자도 포함하며 `units`와 별도 |
| `confirm_record_text` | `text_version_id: UUID` | `Row` | 초안을 확정하고 이전 확정본을 `superseded`로 전환 |

### DB 추가 배포안 (#121 · #124)

`infra/supabase/record_metadata.sql`에 아래 SQL RPC를 구현했고 2026-11-24 개발 Supabase에 적용했다. 원격 롤백형 검증과 PostgREST 호출을 확인했다. `update_persona_addresses`의 Python 호출은 #134, `update_record_upload`의 Python 호출과 업로드 API 연결은 #128에서 제공한다.

모든 RPC는 `service_role`만 실행할 수 있다. `p_user_id`는 백엔드가 검증한 사용자 ID에서 얻고, SQL도 해당 소유자와 부모의 `active` 상태를 검사한다.

| SQL RPC | 인자 | 반환·동작 |
|---|---|---|
| `update_persona_addresses` | `p_user_id: uuid`, `p_persona_id: uuid`, `p_fields: jsonb` | `personas` 행. `display_name`·`provider_address` 중 하나 이상을 담은 객체. 생략한 키는 유지하고 JSON `null`은 해제한다. 문자열은 앞뒤 공백 제거 후 1~50자다. `name`과 `data_revision`은 바꾸지 않는다. 앱의 `display_name: null`은 HTTP 계층에서 422로 거부하며, `provider_address`의 빈 문자열은 JSON `null`로 변환한다. |
| `update_record_upload` | `p_user_id: uuid`, `p_record_id: uuid`, `p_expected_updated_at: timestamptz`, `p_status: text`, `p_speakers: jsonb`, `p_error_code: text 또는 null` | `records` 행. 현재 `uploading`이며 예상 수정 시각과 일치할 때 화자·상태·오류를 함께 저장한다. 상태는 `uploading` 또는 `uploaded`다. `p_speakers`는 `target_speaker`·`provider_speaker`의 부분 객체이며 `{}`도 허용한다. 생략한 키는 유지하고 JSON `null`은 해제한다. 문자열은 앞뒤 공백 제거 후 1~100자이며, 제공자만 지정하거나 두 역할을 같은 화자로 지정할 수 없다. 음성 기록은 화자를 지정할 수 없다. |

`update_record_upload`의 `p_error_code`는 `null`, `speaker_required`, `speaker_not_found`, `speaker_not_allowed` 중 하나다. 오류를 남길 때는 `uploading`을 유지하고, `uploaded`로 전환할 때는 반드시 `null`을 보낸다. 파일 존재·크기·실제 화자 목록의 검사는 백엔드가 먼저 수행한다.

백엔드는 파일을 읽기 전에 조회한 기록의 `updated_at`을 `p_expected_updated_at`으로 보낸다. 검증 중 화자나 상태가 바뀌면 `55000`으로 거부하므로, 오래 걸린 요청의 결과가 최신 선택을 덮지 않는다. 응답을 잃었거나 충돌했을 때는 기록을 다시 조회하고 이미 `uploaded` 이후라면 API의 기존 멱등 규칙을 적용한다.

재예약에서 화자 필드를 생략한 것은 화자 없음이다. 이 경우 백엔드는 RPC에 두 키를 명시적으로 `null`로 보내 새 예약값을 저장한다. `/uploaded`에서는 생략한 키를 그대로 생략해 이전 값을 유지한다. 두 경로의 서로 다른 생략 규칙을 호출부에서 처리한다.

잘못된 인자·최종 화자 조합은 `22023`, 없거나 소유자가 다르거나 삭제 중인 대상은 `P0002`, 상태·수정 시각 충돌은 `55000`이다. 기존 `ValidationError`·`NotFoundError`·`ConflictError` 매핑을 사용한다. 기존 Python 함수와 SQL RPC의 서명은 유지한다.

청크 화자 역할, 텍스트 개정별 확인 연결, 반영 상태, 분석 스냅샷·작업·시도와 게시 검증의 DB·Python 함수는 #134에 구현했다. [개인화 DB 수명주기 명세](personalization-lifecycle.md)의 순서로 호출하며, #112·#113의 서비스 처리 흐름에 연결한다.

### 말투 프로필·검색 함수 (이슈 #10, 검색은 전용 이슈 없음)

| 함수 | 인자 (`*` 뒤는 이름을 지정해 호출) | 반환 | 동작·제약 |
|---|---|---|---|
| `get_personalization_input` | `persona_id: UUID` | `dict` | `{source_revision: int, sources: list[Row]}`. 현재 확정·`ready` 자료만 포함 |
| `get_current_style_profile` | `persona_id: UUID` | `Row \| None` | `ready` 프로필만 |
| `publish_style_profile` | `persona_id: UUID`, `*`, `source_revision: int`, `content: dict`, `model_name: str`, `source_ids: Sequence[UUID]` | `Row` | 자료 수집 때 얻은 `source_revision`과 출처를 함께 검증. 입력이 바뀌었으면 `ConflictError`로 거부하며, 이전 분석 결과를 새 자료 개정으로 바꿔 저장하지 않음. 자동으로 다시 분석하지 않고 사용자 재요청으로 새로 시작함 (`contracts/backend-ai/api-spec.md` 2장). 자료 변경 시 이전 프로필은 `stale` |
| `save_record_chunks` | `text_version_id: UUID`, `*`, `embedding_model: str`, `chunks: Sequence[ChunkInput]` | `list[Row]` | 확정 자료의 조각을 일괄 INSERT. 1회 요청으로 원자적 저장. 미확정 자료는 거부 |
| `search_record_chunks` | `persona_id: UUID`, `*`, `embedding_model: str`, `query_embedding: Sequence[float]`, `limit: int = 10`, `min_similarity: float = 0.5` | `list[Row]` | 사용자·대화 상대·모델·차원을 먼저 제한한 뒤 유사도 검색. 반환 행: `chunk_id`, `record_id`, `text_version_id`, `content`, `similarity`. 이전 확정본·삭제 중 기록은 제외 |

#### `ChunkInput(chunk_no, content, embedding)`

| 필드 | 형식 | 규칙 |
|---|---|---|
| `chunk_no` | int | 0 이상. 한 배치 안에서 중복 불가 |
| `content` | str | 공백이 아닌 문자열 |
| `embedding` | Sequence[float] | 유한한 숫자로 된 비영 벡터. 차원이 섞이면 거부 |

### 삭제 함수 (이슈 #123)

| 함수 | 인자 (`*` 뒤는 이름을 지정해 호출) | 반환 | 동작·제약 |
|---|---|---|---|
| `request_record_deletion` | `record_id: UUID` | `Row` | 삭제 작업을 만들거나 재사용하고 기록을 즉시 `deleting`으로 전환. **실제 파일 삭제 완료가 아님** |
| `register_record_upload` | `record_id: UUID`, `*`, `expires_at: datetime` | `Row` | Storage가 돌려준 서명의 실제 만료 시각을 앱에 주소를 보내기 전에 등록 |
| `request_persona_deletion` | `persona_id: UUID` | `Row` | 대화 상대의 기록과 열린 하위 삭제 작업을 하나로 묶어 삭제 요청 |
| `request_account_deletion` | 없음 | `Row` | 검증된 사용자 전체의 앱 데이터 및 Auth 삭제 요청 |
| `retry_deletion_job` | `job_id: UUID` | `Row` | 같은 사용자의 실패 작업을 재개. 상위에 흡수된 작업은 변경 없이 반환 |
| `get_deletion_job` | `job_id: UUID` | `Row` |  |
| `has_open_account_deletion` | 없음 | `bool` | 현재 사용자의 계정 삭제 작업 중 `completed`가 아닌 작업이 있는지 조회. 다른 종류의 작업과 생성 순서에 영향받지 않음 |
| `list_deletion_jobs` | `*`, `limit: int = 50`, `offset: int = 0` | `list[Row]` |  |

대화·전사 확정·프로필 발행·검색과 위 삭제 요청·서명 등록·재시도 함수는 서버 전용 SQL 함수를 호출합니다. 조회에는 인증한 사용자 토큰을 사용합니다. `DeletionWorker.run_once()`는 백엔드 작업 처리기에서만 호출하며, 파일·DB·Auth 순서로 처리를 진행합니다.

### 삭제 추가안 (#123)

위 표의 삭제 함수는 #145의 SQL과 Python 함수에 반영된 상태입니다. 아래는 그 설계의 근거와 조건이며, 개발 DB 적용과 실측 여부는 별도로 확인합니다.

대화 상대·계정 삭제와 삭제 worker 처리를 위한 SQL 함수·열 제안입니다. 모두 `service_role`만 실행하고, 사용자 id는 백엔드가 검증한 값을 `p_user_id`로 넘깁니다. 상태 규칙의 기준은 앱↔백엔드 문서의 '삭제 작업의 상태와 처리 규칙'입니다. Python 함수 서명은 SQL 서명이 정해진 뒤 위 표에 추가합니다. 이 절의 표는 Python 함수 목록이 아니므로 함수 일치 시험의 대상이 아닙니다.

#### `deletion_jobs` 추가 열 (제안)

`status`는 기존 4종(`pending`·`running`·`failed`·`completed`)을 그대로 쓰고 새 상태를 만들지 않습니다. 자동 재시도를 기다리는 작업은 `pending`이며 `failed`는 자동 재시도를 다 쓴 최종 정지에만 씁니다.

| 열 | 형식 | 설명 |
|---|---|---|
| next_attempt_at | timestamptz \| null | 자동 재시도를 기다리는 `pending`의 다음 시도 시각. 앱 응답 객체에도 포함. 작업을 집을 때(`running`), 사용자·운영자 재시도로 `pending`이 될 때, `failed`·`completed`가 될 때는 항상 `null`(앱은 `pending`이면서 값이 있을 때만 '자동 재시도 대기'로 봄) |
| parent_job_id | uuid \| null | 이 작업을 흡수한 상위 작업(`persona`·`account`) id. 값이 있는 작업은 worker가 따로 집지 않음. 앱 응답에도 포함하며 앱은 값이 있으면 이 작업의 `status`·`last_error_code` 대신 상위 작업을 따름 |
| lease_token | uuid \| null | 작업을 집은 worker의 소유 토큰. 집을 때마다 새로 만들고 앱에는 보내지 않음 |
| auto_retry_count | integer | 현재 재시도 예산에서 쓴 자동 재시도 횟수(0~3). 사용자 재시도 때 0으로 초기화. 누적 `attempt_count`와 별개 |

#### `manifest`의 경로 항목과 쓰기 가능 종료 시각 (제안)

삭제 요청이 새 서명 발급을 막아도 **이미 발급된 서명 업로드 URL은 최대 약 2시간 유효하고 서버가 취소할 수 없습니다.** 파일을 지운 뒤 그 URL로 다시 올라오면 파일만 남을 수 있으므로, `storage` 단계는 아래 조건을 모두 채워야 닫힙니다. Storage에 서명 취소 기능이 있다고 가정하지 않습니다.

| 항목 | 내용 |
|---|---|
| 경로 항목 | `manifest`의 각 경로는 `object_path`, `persona_id`, `write_deadline`(그 시각 전에는 이미 발급된 서명으로 이 경로에 원본이 새로 쓰일 수 있음)을 가집니다 |
| 계산 | `request_*_deletion`이 **기록 잠금을 잡은 뒤, 기록을 `deleting`으로 표시하기 전에** 그 기록의 `upload_signature_expires_at`(아래 '발급 등록')을 읽어 정합니다. 값이 있으면 `write_deadline = upload_signature_expires_at + 여유(5분, 전송이 서명 만료 직전에 시작해 늦게 끝날 수 있음)`입니다(기록 상태와 무관). 값이 `null`(등록 기능 이전에 발급된 행)이면 기존 상한을 씁니다: 기록이 `uploading`이면 요청 시각, 그 밖이면 기록의 마지막 갱신 시각(`updated_at`)에 서명 최대 유효시간(2시간)과 위 여유를 더합니다. 이 상한은 '삭제 표시 뒤에는 새 서명이 앱에 나가지 않는다'가 지켜질 때만 맞으므로 아래 '발급 등록'이 전제입니다. 이미 지났으면 대기하지 않습니다. 5분 여유는 임시 값이며 서명 유효시간은 토큰 `exp`로 확인합니다 |
| 새 서명 차단 | 삭제 표시 **뒤에 시작한** 재예약은 404입니다(백엔드 구현 기준). 삭제 표시 **전에 시작했지만 아직 끝나지 않은** 발급은 이것만으로 막히지 않으므로 바로 아래 '발급 등록'으로 막습니다 |
| 합치기 | 하위 작업을 흡수할 때 같은 경로는 `write_deadline`이 더 늦은 값을 씁니다 |
| `storage` 단계를 닫는 조건 | ① 객체를 지웁니다. ② 모든 경로의 `write_deadline`이 지납니다. ③ 그 뒤 객체가 없음을 다시 확인하고, 남아 있으면 다시 지운 뒤 확인합니다. ②가 안 끝났으면 `finish_deletion_step`은 `storage`를 빼지 않고 `pending`과 `next_attempt_at`(가장 늦은 `write_deadline`)으로 둡니다. 재시도 횟수는 올리지 않고 `last_error_code`는 `null`입니다 |
| 보장할 수 없을 때 | 기준 시각을 정할 수 없거나(등록 값도 기존 상한의 입력도 없음) 최종 확인을 하지 못하면 `storage`를 닫지 않고 미완료로 둡니다(재검증) |
| 확인 필요 | 개발 Storage에서 합성 자료로 확인합니다: 서명 발급 → 객체 삭제 → 옛 서명으로 `PUT`했을 때 객체가 다시 생기는지, 서명 유효시간이 약 2시간인지, 기준 시각 이후 최종 확인이 남은 객체를 지우는지 |

#### 발급 등록: 진행 중인 서명 발급과 삭제 표시의 조정 (제안)

백엔드의 예약은 'DB 예약·상태 조회 → Storage 서명 요청 → 응답'으로 나뉘어 있어, 삭제가 기록을 `deleting`으로 바꾼 **뒤에도** 이미 시작된 예약이 서명을 받아 앱에 돌려줄 수 있습니다(가짜 DB·Storage로 순서를 고정해 재현됨). 재예약이 404라는 규칙만으로는 이 경우를 막지 못하므로, 서명을 앱에 돌려주기 직전에 DB가 기록 상태를 확인하며 그 서명의 실제 만료 시각을 등록하게 합니다.

| 항목 | 내용 |
|---|---|
| 저장 열 | `records.upload_signature_expires_at timestamptz \| null`(제안). 이 기록에 대해 **앱에 돌려준 서명 중 가장 늦은 `expires_at`**입니다. 기록이 만들어질 때는 `null`이고 줄어들지 않습니다 |
| 등록 함수 | `register_record_upload(p_user_id: uuid, p_record_id: uuid, p_expires_at: timestamptz)`(제안, 함수 이름·서명은 DB 담당이 정함, `service_role`만 실행). 그 기록의 소유자가 `p_user_id`와 같고 상태가 `uploading`이면 `upload_signature_expires_at = greatest(기존 값, p_expires_at)`로 갱신하고 기록 행을 돌려줍니다. 기록이 없거나 남의 것이거나 `deleting`이거나 `uploading`이 아니면 `P0002`로 거절하고 아무것도 바꾸지 않습니다 |
| 잠금 순서 | 등록 함수는 `request_*_deletion`과 **같은 순서**(대화 상대 행 → 기록 행)로 잠급니다. 그래서 같은 기록에 대해 '등록'과 '삭제 표시'는 어느 한쪽이 먼저 끝난 뒤에 다른 쪽이 읽으며 둘이 동시에 성공해 겹치는 일이 없습니다 |
| 삭제가 먼저일 때 | 등록이 거절됩니다. 백엔드는 Storage에서 받은 서명을 **앱에 돌려주지 않고 버리며** 404 `NOT_FOUND`로 응답합니다(삭제 중인 기록은 목록·상세와 같이 없는 기록으로 봄). 앱에 전달되지 않은 서명은 쓰일 수 없으므로 `write_deadline`에 넣지 않습니다 |
| 등록이 먼저일 때 | 삭제 요청이 그 값을 읽어 위 '계산'대로 `write_deadline`을 정합니다. 이후 새 등록은 거절되므로 이 값은 삭제 표시 뒤에 늘어나지 않습니다 |
| 백엔드 호출 위치 | `create_upload`가 서명을 돌려준 직후, 응답을 만들기 전에 **돌려줄 서명마다** 등록합니다(최초 예약, 같은 `record_id`의 재예약, 서명 갱신 모두). 등록에 실패(DB 장애)하면 서명을 돌려주지 않고 503 `DB_UNAVAILABLE`로 응답해 같은 `record_id`로 다시 예약하게 합니다. 원본이 이미 있어 서명을 새로 발급하지 않는 경우(`upload: null`)는 등록할 서명이 없습니다 |
| 이미 돌려준 서명 | 등록에 성공해 앱에 돌려준 서명은 취소할 수 없으므로 `write_deadline`까지 기다리는 규칙이 그대로 적용됩니다 |
| 기존 행 | `upload_signature_expires_at`이 `null`인 기존 기록은 위 '계산'의 기존 상한을 씁니다. 완료를 무기한 보류하지 않는 대신 이 상한의 근거(서명은 `uploading`에서만, 최대 2시간)가 맞는지 개발 Storage 실측으로 확인합니다 |
| 구현·검증 조건 | 아래를 시험에 넣습니다. ① 서명 발급이 끝나기 전에 삭제가 기록을 `deleting`으로 표시하면 등록이 거절되고 백엔드가 서명을 돌려주지 않는다(404). ② 등록이 먼저 끝난 뒤 삭제가 오면 `write_deadline`이 그 `expires_at`에 여유를 더한 값이다. ③ 같은 기록에서 등록 2번 중 더 늦은 시각이 남고 줄어들지 않는다. ④ 등록과 삭제 요청을 동시에 실행해도(두 트랜잭션) 서명이 반환됐는데 `write_deadline`에 반영되지 않은 경우가 없다. ⑤ 등록에 DB 장애가 나면 서명을 돌려주지 않는다(503). ⑥ 삭제된 기록의 재예약은 서명을 발급하지 않는다 |

#### SQL 함수 (제안)

| SQL 함수 | 인자 | 반환·동작 |
|---|---|---|
| `request_persona_deletion` | `p_user_id: uuid`, `p_persona_id: uuid` | 삭제 작업 행. 같은 대상의 열린 작업(`failed` 포함)이 있으면 그 작업을 그대로 돌려줍니다(대화 상대 행이 이미 지워졌어도 검증된 소유자와 대상이 일치하면 같음. 행도 열린 작업도 없거나 남의 대상이면 `P0002`). 대화 상대와 **그 모든 기록을 `deleting`으로 표시**해 읽기를 즉시 막고(부모 상태를 따르는 기존 RLS), 자료 개정 번호(`data_revision`)를 올립니다. `manifest`에 이 대화 상대 기록의 원본 경로를 담고 흡수한 하위 작업의 경로를 합친 뒤, 합친 `manifest`에 경로가 하나라도 있을 때만 `storage` 단계를 둡니다(기록 행이 없어도 흡수한 경로가 있으면 둠). 없거나 남의 대화 상대는 `P0002`. 그 대화 상대의 기록에 열린(`pending`·`running`·`failed`) `record` 작업이 있으면 이 작업이 **흡수**합니다(아래 '상위 작업과 기록 삭제 보호') |
| `request_account_deletion` | `p_user_id: uuid` | 삭제 작업 행(`target_type = account`, `target_id = p_user_id`). 모든 대화 상대와 그 기록을 `deleting`으로 표시하고 `manifest`에 전체 원본 경로를 담고 흡수한 하위 작업의 경로를 합칩니다. 합친 `manifest`에 경로가 하나도 없을 때만 `storage` 단계 없이 `database`·`auth`만 둡니다(기록 행이 없어도 흡수한 경로가 있으면 `storage`를 둠). 열린 작업이 있으면 그대로 돌려줍니다. 이 사용자의 열린 `record`·`persona` 작업은 이 작업이 **흡수**합니다(아래 '상위 작업과 기록 삭제 보호') |
| `register_record_upload` | `p_user_id: uuid`, `p_record_id: uuid`, `p_expires_at: timestamptz` | 서명을 앱에 돌려주기 직전에 그 서명의 실제 만료 시각을 기록에 등록합니다. 소유자가 같고 `uploading`이면 `upload_signature_expires_at`을 `greatest(기존, p_expires_at)`로 갱신하고 기록 행을 돌려주며, 없거나 남의 것이거나 `deleting`·`uploading`이 아니면 `P0002`로 거절합니다. 삭제 요청과 같은 순서(대화 상대 → 기록)로 잠급니다(아래 '발급 등록') |
| `claim_deletion_job` | `p_job_id: uuid \| null` | (worker 전용) 처리할 작업을 하나 집어 `running`으로 바꾸고 `attempt_count`를 올리며 새 `lease_token`을 만들어 돌려줍니다. 대상은 `next_attempt_at`이 없거나 지난 `pending`, `updated_at`이 5분(임시 값) 넘게 갱신되지 않은 `running`, 그리고 고아 작업(`user_id`가 `null`이고 `completed`가 아닌 작업, 아래 '로그인 계정이 먼저 사라진 작업')의 `failed`입니다. 고아 작업은 사용자가 retry할 수 없으므로 `failed`여도 집으며 집을 때 `auto_retry_count`를 0으로 되돌립니다. 이미 다른 worker가 집은 작업과 `parent_job_id`가 있는(흡수된) 작업은 건너뜁니다(행 잠금). 집을 때 `next_attempt_at`을 `null`로 비웁니다 |
| `heartbeat_deletion_job` | `p_job_id: uuid`, `p_lease_token: uuid` | (worker 전용) 처리 중임을 알려 `updated_at`을 갱신합니다. 소유 토큰이 다르면 `55000`으로 거부하고 아무것도 바꾸지 않습니다 |
| `finish_deletion_step` | `p_job_id: uuid`, `p_lease_token: uuid`, `p_step: text`, `p_ok: boolean`, `p_error_code: text \| null` | (worker 전용) **소유 토큰이 다르면 `55000`으로 거부**하고 아무것도 바꾸지 않습니다(이어받기 전 시도의 늦은 완료·실패 방지). 성공이면 그 단계를 `remaining_steps`에서 빼고(단 `storage`는 위 '`manifest`의 경로 항목과 쓰기 가능 종료 시각'의 조건을 모두 채웠을 때만, 아니면 단계를 남긴 채 `pending`과 `next_attempt_at`(가장 늦은 `write_deadline`)로 두고 재시도 횟수는 올리지 않음) 순서(`storage` → `external_index` → `adapter` → `database` → `auth`)에 맞지 않는 단계는 `22023`으로 거부합니다. 마지막 단계가 끝나면 `completed`, `finished_at` 설정, `manifest` 비우기. `database` 단계가 성공하면 이 작업이 흡수한 하위 작업도 같은 트랜잭션에서 `completed`(`remaining_steps` 비움, `finished_at`)로 닫고 그 `manifest`를 비웁니다(`storage`·`database`가 끝나기 전에는 하위 작업의 `manifest`를 비우지 않으며, 다시 묶은 하위 작업도 포함). 실패면 안전한 코드(`storage_unavailable` 등)를 `last_error_code`에 저장하고, `auto_retry_count`가 3 미만이면 `auto_retry_count`를 올리고 `pending`과 `next_attempt_at`(1분·5분·30분 뒤)으로, 아니면 `failed`(`next_attempt_at`은 `null`)로 둡니다. 단 `user_id`가 `null`인 고아 작업이면(Auth 사용자는 이미 지워짐) 사용자가 인증도 retry도 할 수 없으므로 어느 단계의 실패든 `failed`로 두지 않고 `auto_retry_count`도 올리지 않은 채 `pending`과 `next_attempt_at`(최대 30분 뒤)으로 둡니다. Auth 삭제 여부는 호출자가 알려 주는 값이 아니라 DB가 `user_id`로 스스로 판단합니다 |
| `retry_deletion_job` | `p_user_id: uuid \| null`, `p_job_id: uuid` | `failed`를 `pending`(`next_attempt_at`은 **`null`**이라 바로 집을 수 있고 앱에는 자동 재시도 대기로 보이지 않음, `auto_retry_count`는 0, `remaining_steps` 유지)으로 바꿉니다. `pending`·`running`·`completed`이거나 흡수된 작업(`parent_job_id`가 있음)이면 아무것도 바꾸지 않고 현재 작업 행을 돌려줍니다(오류 아님. 흡수된 작업은 상위 작업이 처리하므로 단독으로 다시 시작하지 않음). 없거나 남의 작업은 `P0002`. `p_user_id`가 `null`이면 운영자 호출로, 소유자 검사 없이 작업 id만으로 같은 재시작을 합니다(서비스 롤 전용. Auth 삭제로 `user_id`가 비어도 가능. 고아 작업은 worker가 자동으로 다시 집으므로 이 호출은 보조 수단) |

#### 상위 작업과 기록 삭제 보호(`guard_record_delete`)의 연결

기존 `guard_record_delete`는 기록 행이 `deleting`이고 그 기록 id를 대상으로 하는 열린 `record` 작업이 `storage` 단계를 끝냈을 때만 기록 행 삭제를 허용합니다. 대화 상대·계정 삭제는 기록마다 작업을 만들지 않고(작업 목록에 하위 작업이 쌓이지 않도록) 상위 작업 하나로 처리하며, 아래처럼 기존 제약에 연결합니다(제안, DB 담당 확인).

| 항목 | 내용 |
|---|---|
| 요청 시 표시 | `request_persona_deletion`·`request_account_deletion`이 대상의 모든 기록을 `deleting`으로 표시합니다. 기록이 `deleting`이어야 guard를 통과할 수 있고, 읽기는 부모 상태를 따르는 기존 RLS로 즉시 막힙니다 |
| guard 확장 | 행 삭제 허용 조건에 '그 기록의 대화 상대를 대상으로 하는 열린 `persona` 작업, 또는 그 기록의 소유자를 대상으로 하는 열린 `account` 작업이 `storage` 단계를 끝냄(`remaining_steps`에 `storage`가 없음)'을 추가합니다. 기존 `record` 작업 조건은 그대로입니다 |
| 열린 하위 작업의 흡수 | 상위 작업을 요청하면 그 범위의 열린(`pending`·`running`·`failed`) `record` 작업(계정이면 `persona` 작업도)을 상위 작업이 흡수합니다. 흡수된 작업은 `parent_job_id`가 상위 작업을 가리키고 소유 토큰(`lease_token`)이 비워져 이전 시도의 늦은 완료·실패는 `55000`으로 거부되며, worker가 따로 집지 않습니다. 이미 `persona` 작업에 흡수된 `record` 작업은 계정 요청 때 `parent_job_id`를 계정 작업으로 다시 지정하고(`persona` 작업도 계정 작업이 흡수) 상위는 항상 계정 작업 하나로 평탄하게 둡니다. 흡수된 작업의 `manifest` 경로는 상위 작업의 `manifest`에 합칩니다. 그래서 하위 작업이 기록 행을 이미 지운 뒤 `database` 완료 전에 멈췄거나 `failed`여도 그 원본 경로를 상위 `storage` 단계가 지웁니다. 기록 행이 없는 하위 작업의 대화 상대 소속은 그 작업 `manifest`의 `persona_id`로 판정하며 같은 사용자의 범위 안에서만 흡수합니다. 하위 작업의 `manifest`는 상위 `storage`·`database`가 끝나기 전에는 비우지 않습니다. 상위 작업의 `database` 단계가 성공하면 `parent_job_id`가 그 상위 작업인 모든 작업(다시 묶은 것 포함)을 같은 트랜잭션에서 `completed`로 닫고 `manifest`를 비웁니다. 그래서 상위 작업이 `completed`가 된 뒤에는 하위 작업의 `manifest`가 남지 않습니다 |
| 기록이 없는 대화 상대·계정 | 기록 행이 없어도 흡수한 하위 작업이 남긴 원본 경로가 합친 `manifest`에 있으면 `storage` 단계를 둡니다. 경로가 하나도 없을 때만 `storage` 없이 `database`부터 진행합니다. guard는 기록 행을 지울 때만 작동하므로 기록이 없으면 걸리지 않습니다. 이 상태에서도 Auth 사용자가 먼저 사라질 수 있으며, 그 경우 서버는 합친 `manifest`의 경로부터 이어서 처리합니다(아래 '로그인 계정이 먼저 사라진 작업') |
| `database` 단계의 삭제 순서 | 하위부터 지웁니다: 검색 조각·텍스트 버전 → 프로필 → 기록(같은 트랜잭션에서 대화 인용 근거 정리) → (대화 상대·계정 삭제일 때) 대화방과 턴 → 대화 상대 행. 프로필은 출처 연결(`profile_sources`)이 지워지기 **전에** 식별하며, `profile_sources`뿐 아니라 #134 스냅샷에 고정된 기록 ID도 함께 써서 새 분석·색인 파생물까지 찾습니다. 기록 삭제 작업은 삭제 대상 기록의 텍스트 버전을 출처로 가진 프로필 버전만 `style_profiles` 행(`content` 포함)까지 지우고, 이 기록과 무관하거나 요청 뒤 새로 만들어져 이 기록을 쓰지 않은 버전은 남깁니다. 대화 상대·계정 삭제는 범위 전체의 프로필을 지웁니다. 이 정리까지 끝나야 `database` 단계가 끝납니다(`stale` 표시만으로는 끝나지 않음). #134가 추가하는 스냅샷·분석 노드·색인·턴 결속도 같은 단계에서 지워야 합니다(#134 병합 뒤 확정) 기록 행이 삭제되는 트랜잭션에서 해당 소유자 턴의 `evidence.items` 중 같은 `record_id`의 항목만 제거합니다. 남은 항목이 없으면 `status`를 `none`으로 저장합니다. 이력 응답은 준비된 기록의 근거만 노출하고 내부 `record_id`는 반환하지 않습니다. |

#### Auth 삭제와 작업 정리 (제안)

계정 삭제의 `auth` 단계(Supabase Auth 사용자 삭제)는 SQL이 아니라 백엔드 worker가 서버 키로 Auth Admin API를 호출해 처리합니다. 호출이 성공하면(이미 없으면 성공으로 봄) worker가 `finish_deletion_step`으로 `auth`를 끝내 `completed`로 바꾸고 `manifest`를 비웁니다. Auth 삭제 후 이 호출 전에 서버가 멈추면 `remaining_steps = ['auth']`가 남아 소유 토큰이 만료된 뒤 다음 시도가 이어받으며, 작업의 `user_id`가 `on delete set null`로 비어도 worker는 작업 id로 처리하므로 영향이 없습니다. Auth 사용자가 지워져 `user_id`가 비면 그 작업은 사용자가 인증도 retry도 할 수 없는 고아 작업이 되며, 감지와 복구는 아래 '로그인 계정이 먼저 사라진 작업'을 따릅니다.

앱에 알리는 신호를 판정할 때 백엔드는 서버 키로 `deletion_jobs`에서 `target_type = 'account'`, `target_id = 토큰의 sub`인 작업을 찾습니다(`target_id`는 `user_id`가 비어도 남음). 토큰 확인이 `user_not_found`를 돌려주면 그 작업이 `completed`일 때만 `ACCOUNT_DELETED`, `completed`가 아니면 `ACCOUNT_DELETION_INCOMPLETE`, 작업이 없으면 일반 401입니다. 완료된 계정 작업 행은 이 판정에 쓰이므로 보관 기간 안에는 지우지 않습니다(보관 기간은 미정).

#### 로그인 계정이 먼저 사라진 작업(고아 작업) (제안)

`deletion_jobs.user_id`는 `auth.users`에 `on delete set null`로 연결되어 있어 Auth 사용자가 지워지면 자동으로 `null`이 됩니다. 이를 이용해 DB가 Auth를 따로 호출하지 않고 '`user_id`가 `null`이고 `completed`가 아닌 작업'을 **고아 작업**으로 판정합니다. 정상 흐름의 `auth` 단계 직후와, 어느 단계에서든 진행 중에 관리자가 Auth만 지운 조기 소실을 같은 규칙으로 다룹니다(대상 종류와 무관).

| 항목 | 내용 |
|---|---|
| 감지 주체·조건 | 삭제 worker의 주기적인 `claim_deletion_job` 호출이 고아 작업을 대상에 포함합니다(이미 `failed`로 멈춘 작업 포함). 별도의 감시자나 앱 요청은 필요 없습니다 |
| 재개 | 집은 뒤 기록 행 유무와 관계없이 남은 `remaining_steps`를 정해진 순서(`storage` → `external_index` → `adapter` → `database` → `auth`)대로 재개합니다. 흡수한 경로가 있어 `storage`가 남아 있으면 `storage`부터 처리하고 `external_index`·`adapter`가 남아 있으면 건너뛰지 않습니다. 남은 단계는 이미 없는 행·객체를 성공으로 보는 멱등 처리입니다. `auto_retry_count`는 고아 `failed`를 회수해 집을 때 0으로 되돌리며, 이미 `pending`·`running`이던 고아 작업의 선점에서는 값을 그대로 둡니다 |
| 실패 처리 | `finish_deletion_step`이 `user_id`가 `null`인 작업의 실패를 `failed`로 두지 않고 `pending`과 `next_attempt_at`(최대 30분 뒤)으로 둡니다. 사용자가 retry할 수 없기 때문입니다 |
| 대상 식별 | `user_id`가 비어 있으므로 작업 id와 `target_id`(계정 작업은 삭제된 사용자의 id), `manifest` 범위로 처리합니다. Auth 사용자 삭제의 cascade가 이미 지운 행은 멱등으로 성공합니다 |
| 완료 판정 | 앞당기지 않습니다. `ACCOUNT_DELETION_INCOMPLETE`의 조건(`user_not_found`, 토큰 `sub`와 일치하는 계정 작업, 유효한 토큰)은 위 '앱에 알리는 신호' 문단을 그대로 따르며, `completed`가 된 뒤에야 `ACCOUNT_DELETED`입니다 |
| 조기 소실의 범위 | 개발 DB의 FK는 Auth 사용자 → 대화 상대가 CASCADE이고 기록 → 대화 상대가 RESTRICT입니다. 같은 FK를 쓴 로컬 PostgreSQL 시험에서 **기록 행이 남아 있으면 Storage 단계가 끝났어도 Auth 삭제가 `23503`으로 막혔습니다**(`guard_record_delete`가 아니라 FK RESTRICT가 막는 것이며 `storage` 완료 여부와 무관). 반대로 기록 행 없이 `manifest`에 경로만 남은 경우에는 Auth 삭제가 성공하고 작업의 `user_id`만 `null`이 되며 경로와 첫 단계 `storage`가 그대로 남았습니다. 따라서 조기 소실은 기록 행이 없는 경우(기록이 없는 사용자, `database` 단계에서 행을 정리한 뒤, 행 없이 경로만 남은 상태)에서 일어난다고 보고 서버는 남은 단계를 순서대로 재개합니다(`storage`가 남았으면 `storage`부터, `write_deadline` 대기도 이어서). `database` 단계에서 기록 행을 먼저 정리하는 순서는 유지합니다. 작업 행이 아예 없으면 이 경로에서 조회할 작업·`manifest`가 없어 복구 대상이 아닙니다(남은 자료가 없다는 뜻은 아님) |
| 운영자 호출 | `retry_deletion_job(null, 작업 id)`는 자동 재개가 막힌 흡수되지 않은 `failed` 고아 작업을 곧바로 다시 `pending`으로 돌리는 보조 수단입니다. 미래로 예약된 `pending`과 `running`은 바꾸지 않고 현재 작업을 돌려줍니다 |

삭제 worker는 백엔드 프로세스의 백그라운드 작업으로 둡니다(제안, 실행 위치와 외부 파생물 정리 책임은 합의 필요). 서버가 시작될 때와 주기적으로 `claim_deletion_job`으로 작업을 집고, 처리 중에는 `heartbeat_deletion_job`으로 진행을 알리며, 단계가 끝날 때마다 `finish_deletion_step`으로 `remaining_steps`를 줄입니다. 서버가 중간에 멈춰도 `remaining_steps`부터 이어가며 이미 끝난 단계를 다시 처리하지 않습니다.

### 호출 규칙

#### 대화 단계 규칙

| 항목 | 규칙 |
|---|---|
| STT 시작 | 질문이 `failed`이거나, `pending`이면서 아직 시도한 적이 없을 때 |
| LLM 시작 | 질문이 `done`이고 답변이 시작 전이거나 `failed`일 때. 시작하면 `tts_status`와 TTS 시간을 비움 |
| TTS 시작 | 답변이 `done`이고 `tts_status`가 없거나 `failed`일 때 |
| 결과 저장 | 해당 단계가 `pending`이고 **현재 시도 번호와 같을 때만**. 아니면 늦은 결과로 거부 |
| 턴 중복 | 같은 `turn_id`·같은 입력은 재사용, 같은 `turn_id`에 다른 입력은 `ConflictError`, 다른 사용자의 대화방은 `NotFoundError` |

#### #137 STT·LLM 보호 인터페이스 (미배포)

| Python 추가 인자 | RPC와 인자 (선언 순서) |
|---|---|
| `start_chat_stage`: `expected_turn_no: int \| None = None`, `min_attempt: int \| None = None` | `start_chat_input_guarded(p_user_id uuid, p_turn_id uuid, p_expected_turn_no bigint, p_stage text, p_min_attempt integer, p_model_name text, p_with_audio boolean, p_request_id uuid)` — `stt`/`llm`; LLM은 `request_id` 필수 |
| `finish_chat_stage`: `expected_turn_no: int \| None = None` | `finish_chat_stt_guarded(p_user_id uuid, p_turn_id uuid, p_expected_turn_no bigint, p_attempt integer, p_ok boolean, p_text text, p_ms integer, p_error_code text)` — STT 성공·실패 |
| `record_turn_total_ms`: `expected_turn_no: int \| None = None` | `record_chat_llm_total_guarded(p_user_id uuid, p_turn_id uuid, p_expected_turn_no bigint, p_attempt integer, p_total_ms integer)` — 텍스트 LLM |
| `get_recent_history`: `expected_turn_no: int \| None = None` | 기존 조회. `before_turn_id`의 행이 기대 순번과 다르면 이력 본조회 전에 거절 |

| 항목 | 규칙 |
|---|---|
| 반환·권한 | 쓰기 RPC 세 개 모두 `chat_turns`, `service_role` 전용 |
| 시작·완료 | 잠금 아래 `turn_no` 확인. 시작은 현재 시도 `>= min_attempt`, STT 완료·텍스트 시간은 정확한 시도. LLM 완료·복구는 기존 요청 ID·시도 대조 유지 |
| 배포 순서 (제안) | 기존 선행 정의 → `20261205105400_tts_turn_incarnation.sql` → `20261205123000_input_turn_incarnation.sql` → RPC 서명·권한·캐시 확인 → 새 백엔드 |
| 호환 한계 | 기존 서명 유지. 새 경로는 RPC 오류나 미등록 시 기존 쓰기로 돌아가지 않음. 구 백엔드 요청이 남아 있으면 전체 보호를 보장하지 않음 |
| 만료·TTS | 사용자 전체 만료 및 기존 TTS 전용 RPC 유지 |

#### 텍스트 턴의 호출 순서

```
create_chat_turn(session_id, turn_id, input_mode="text", question=…)
→ get_recent_history(session_id, before_turn_id=turn_id, expected_turn_no=최초 순번)
→ start_chat_stage(turn_id, "llm", model_name=…, request_id=…, expected_turn_no=최초 순번, min_attempt=조회한 LLM 시도)
→ (AI 호출, 같은 request_id)
→ finish_chat_stage(turn_id, "llm", attempt=claimed["llm_attempt"], ok=True, text=…, elapsed_ms=…, finish_reason=…, request_id=…)
   # AI가 실패하면 ok=False, error_code=…로, 같은 request_id를 넣어 마무리
→ record_turn_total_ms(turn_id, "llm", attempt=받은 시도, total_ms=…, expected_turn_no=최초 순번)
```

#### #137 TTS 쓰기 계약 (로컬 제안, 미배포)

| 백엔드 호출 (`stage="tts"`) | 전용 RPC | 잠금 아래 검사 |
|---|---|---|
| `start_chat_stage(..., expected_turn_no, min_attempt)` | `start_chat_tts_guarded(uuid, uuid, bigint, integer)` | 소유자·활성 페르소나·`turn_no` 일치, 현재 번호 `>= min_attempt`, 답변 완료, TTS 시작 가능 상태 |
| `finish_chat_stage(..., expected_turn_no, attempt, ok, elapsed_ms, error_code)` | `finish_chat_tts_guarded(uuid, uuid, bigint, integer, boolean, integer, text)` | 같은 행·정확한 `attempt`·`pending`; 성공 `ready`, 실패 `failed` |
| `record_turn_total_ms(..., expected_turn_no, attempt, total_ms)` | `record_chat_tts_total_guarded(uuid, uuid, bigint, integer, integer)` | 같은 행·정확한 최종 시도, 완료 상태, 기존 값과 같은 시간만 재기록 허용 |

| 적용 항목 | 로컬 제안 |
|---|---|
| 공통 인자·반환 | `p_user_id`, `p_turn_id`, `p_expected_turn_no`; 반환 `chat_turns` |
| 생성 건 불일치 | `55000` → `ConflictError`; 보호 없는 호출로 재시도하지 않음 |
| 실행 권한 | `service_role`만; 기존 RPC 권한·서명은 유지 |
| 배포 순서 | 별도 승인 후 선행 SQL 확인 → `20261205105400_tts_turn_incarnation.sql` 적용 → PostgREST 캐시·서명·권한 확인 → 새 백엔드 적용 |
| 혼용·되돌림 | 구 백엔드는 기존 RPC를 계속 사용하므로 혼용 및 구 버전 복귀 중에는 전체 쓰기 보호를 보장하지 않음. 보호 적용 전 구 인스턴스와 진행 요청을 정리 |
| 새 RPC 미배포 | 새 백엔드에서 새 TTS 실행권을 얻지 못함. 기존 RPC 대체 호출 없음 |

#### 음성 턴의 호출 순서

```
create_chat_turn(session_id, turn_id, input_mode="voice", audio_sha256=…)
→ start_chat_stage(turn_id, "stt", expected_turn_no=최초 순번, min_attempt=조회한 STT 시도)
→ (STT) → finish_chat_stage(turn_id, "stt", attempt=받은 시도, ok=…, expected_turn_no=최초 순번, …)
→ get_recent_history(session_id, before_turn_id=turn_id, expected_turn_no=최초 순번)
→ start_chat_stage(turn_id, "llm", model_name=…, with_audio=True, request_id=…, expected_turn_no=최초 순번, min_attempt=조회한 LLM 시도)
→ (AI 호출, 같은 request_id) → finish_chat_stage(…, "llm", …, request_id=…)
→ start_chat_stage(turn_id, "tts", expected_turn_no=조회한 번호, min_attempt=조회한 TTS 시도)
→ (TTS) → finish_chat_stage(…, "tts", expected_turn_no=같은 번호, attempt=받은 시도, …)
→ record_turn_total_ms(turn_id, "tts", expected_turn_no=같은 번호, attempt=받은 시도, total_ms=…)
```

#### 기록 상태 전이 (`update_record_status`)

| 현재 상태 | 바꿀 수 있는 상태 |
|---|---|
| `uploading` | `uploaded`, `failed` |
| `uploaded` | `processing`, `ready`, `failed` |
| `processing` | `ready`, `failed` |
| `failed` | `uploading`, `processing` |
| `ready` | 일반 상태 함수로 수정 불가 |
| `deleting` | 일반 상태 함수로 전환 불가 (삭제 요청 함수만) |

#### 입력 한도

| 대상 | 한도 |
|---|---|
| `title` | 최대 200자 |
| 원본 파일 이름 | 최대 255자 |
| 동의 버전 | 최대 100자 |
| `error_code` | 영문·숫자·`.`·`-`·`_`, 1~64자. 사용자 질문·답변·예외 원문을 넣지 않음 (예: `llm_timeout`, `tts_provider_error`) |
| 벡터 차원 | 1~16000 |
| `save_record_chunks` 한 번의 조각 수 | 1~100개 |
| 목록 `limit` | 기본 50, 최대 100 |
| `audio_sha256` | 소문자 hex 64자리 |

### 반환 행(Row)의 필드

DB 함수가 돌려주는 JSON dict의 키입니다. 앱에 보내는 필드는 앱↔백엔드 규격 문서의 '응답 객체'에 정리했고, 설명이 같은 칸은 그 문서를 참조하도록 적었습니다.

#### `personas`

| 필드 | 형식 | 설명 |
|---|---|---|
| id, user_id | uuid | 대화 상대 id, 소유자 |
| name | string | 이름 |
| status | string | 앱 응답 객체와 같음 (앱↔백엔드 문서의 '응답 객체') |
| data_revision | integer | 앱 응답 객체와 같음 (앱↔백엔드 문서의 '응답 객체') |
| created_at | datetime | 생성 시각 |
| updated_at | datetime | 수정 시각 |

#### `chat_sessions`

| 필드 | 형식 | 설명 |
|---|---|---|
| id, user_id | uuid | 대화방 id, 소유자 |
| persona_id | uuid | 대화 상대 id |
| title | string \| null | 제목 (최대 200자) |
| ai_notice_ack_at | datetime | 앱 응답 객체와 같음 (앱↔백엔드 문서의 '응답 객체') |
| created_at | datetime | 생성 시각 |
| updated_at | datetime | 수정 시각 |

#### `chat_turns`

| 필드 | 형식 | 설명 |
|---|---|---|
| id | uuid | 턴 id (앱이 만든 값) |
| session_id, user_id | uuid | 대화방·소유자 |
| turn_no | bigint | 정렬 번호 (자동 증가, 빈 번호 가능) |
| input_mode | string | `text` · `voice` |
| question | string \| null | 질문 또는 STT 전사문 |
| question_status | string | `pending` · `done` · `failed` |
| answer | string \| null | AI 답변 |
| answer_status | string \| null | `pending` · `done` · `failed` |
| tts_status | string \| null | `pending` · `ready` · `failed` |
| request_hash | string \| null | 입력(텍스트 질문 또는 음성 SHA-256)의 지문. 같은 ID에 다른 입력이 들어오는지 검사 |
| audio_requested | boolean | 음성 응답을 요청했는지 |
| stt_attempt, llm_attempt, tts_attempt | integer | 단계별 시도 번호 |
| stt_started_at, llm_started_at, tts_started_at | datetime \| null | 단계 시작 시각 |
| model_name | string \| null | 모델 이름 |
| llm_request_id | uuid \| null | 가장 최근 LLM 시도의 AI 요청 ID. `start_chat_stage(request_id)`로 AI 호출 전에 기록하고 같은 값으로 마무리함. 다른 턴과 겹칠 수 없고, 새 LLM 시도를 시작하면 이전 값이 비워짐. `request_id`를 넘기는 시작은 같은 트랜잭션에서 새 ID를 저장하며, 이미 쓰인 ID이면 시작 전체가 취소됨. 답변이 완료되면 바꿀 수 없음. **앱에 보내지 않음** |
| finish_reason | string \| null | LLM 성공 때 저장하는 종료 사유 `stop` · `length`(둘 다 성공). 답변이 완료(`done`)된 턴에만 값이 있고, 새 LLM 시도를 시작하면 비워짐. 앱 턴 객체의 `finish_reason`으로 **제공(제안)** |
| stt_ms, llm_ms, tts_ms, total_ms | integer \| null | 소요 시간(ms). `stt_ms`는 음성 턴에서만 |
| error_message | string \| null | 실패 코드 |
| created_at, updated_at | datetime | 생성·수정 시각 |

#### `records`

| 필드 | 형식 | 설명 |
|---|---|---|
| id, user_id, persona_id | uuid | 기록·소유자·대화 상대 |
| kind | string | `text` · `audio` |
| original_name | string | 원본 파일 이름 |
| bucket_id | string | 항상 `replica-records` |
| object_path | string | `{user_id}/{record_id}/original` |
| mime_type | string | MIME 형식 |
| size_bytes | bigint \| null | 파일 크기 |
| source_description, target_speaker | string \| null | 자료 설명, 대상 화자 |
| status | string | 앱 응답 객체와 같음 (앱↔백엔드 문서의 '응답 객체') |
| consent_at, consent_version, consent_scopes | datetime · string · string[] | 동의 시각·버전·범위 (`ready`가 되려면 동의 시각·버전과 `personalization` 범위 필요) |
| error_code | string \| null | 실패 코드 |
| created_at, updated_at | datetime | 생성·수정 시각 |

#### `record_text_versions`

| 필드 | 형식 | 설명 |
|---|---|---|
| id, user_id, persona_id, record_id | uuid | 식별자 |
| revision | integer | 앱 응답 객체와 같음 (앱↔백엔드 문서의 '응답 객체') |
| content | string | 앱 응답 객체와 같음 (앱↔백엔드 문서의 '응답 객체') |
| status | string | 앱 응답 객체와 같음 (앱↔백엔드 문서의 '응답 객체') |
| confirmed_at | datetime \| null | 앱 응답 객체와 같음 (앱↔백엔드 문서의 '응답 객체') |
| created_at, updated_at | datetime | 생성·수정 시각 |

#### `style_profiles`

| 필드 | 형식 | 설명 |
|---|---|---|
| id, user_id, persona_id | uuid | 식별자 |
| version | integer | 프로필 버전 (1 이상) |
| source_revision | integer | 앱 응답 객체와 같음 (앱↔백엔드 문서의 '응답 객체') |
| content | object | 앱 응답 객체와 같음 (앱↔백엔드 문서의 '응답 객체') |
| model_name | string | 프로필을 만든 모델 이름 |
| status | string | 앱 응답 객체와 같음 (앱↔백엔드 문서의 '응답 객체') |
| created_at, updated_at | datetime | 생성·수정 시각 |

#### `record_chunks`

| 필드 | 형식 | 설명 |
|---|---|---|
| id, user_id, persona_id, text_version_id | uuid | 식별자 |
| chunk_no | integer | 조각 번호 (0 이상) |
| content | string | 조각 텍스트 |
| embedding | vector | 임베딩 벡터 |
| embedding_model, embedding_dimensions | string · integer | 임베딩 모델 이름과 차원 |
| created_at | datetime | 생성 시각 |

#### `deletion_jobs`

| 필드 | 형식 | 설명 |
|---|---|---|
| id | uuid | 삭제 작업 id |
| user_id | uuid \| null | 소유자 (계정이 삭제돼도 작업 내역은 유지되어 `null`이 될 수 있음) |
| target_type | string | 앱 응답 객체와 같음 (앱↔백엔드 문서의 '응답 객체') |
| target_id | uuid | 삭제 대상 id |
| status | string | 앱 응답 객체와 같음 (앱↔백엔드 문서의 '응답 객체') |
| remaining_steps | string[] | 앱 응답 객체와 같음 (앱↔백엔드 문서의 '응답 객체') |
| attempt_count | integer | 시도 횟수 |
| manifest | object | 삭제 대상 파일 경로 목록 (앱에는 보내지 않음) |
| last_error_code | string \| null | 마지막 실패 코드 |
| created_at, updated_at, finished_at | datetime | 앱 응답 객체와 같음 (앱↔백엔드 문서의 '응답 객체') |

#### `profile_sources`

| 필드 | 형식 | 설명 |
|---|---|---|
| profile_id, text_version_id | uuid | 프로필과 그 프로필이 사용한 확정 텍스트 버전의 연결 (복합 기본키) |
| user_id, persona_id | uuid | 소유자·대화 상대 |

<a id="s2"></a>

## 2. DB 오류에 대해 백엔드가 보내는 오류 메시지

DB 모듈이 던지는 예외를 앱용 오류로 변환합니다. 오류 본문 형식은 앱↔백엔드 규격 문서 2장과 같고, SQL 원문·개인 데이터·비밀 값은 담지 않습니다.

### DB 모듈의 예외 변환 규칙

DB 모듈이 어떤 조건에서 어떤 예외를 던지는지 코드 기준으로 정리한 표입니다. 아래 '앱에 보내는 오류'는 이 예외를 앱용 오류로 바꾼 것입니다.

| DB 예외 | 변환 조건 (모듈 코드 기준) |
|---|---|
| `ValidationError` | 모듈의 인자 검사 실패(코드 없음), DB 코드 `23514`, `23502`, `22`로 시작하는 모든 코드. 단 `create_chat_turn`의 `22023`은 `ConflictError`로 바뀜 |
| `AuthenticationError` | HTTP 401, 사용자 확인(`/auth/v1/user`) 실패, 토큰이 비었거나 공백 포함·비ASCII·16384자 초과·`sb_`로 시작 |
| `NotFoundError` | DB 코드 `P0002`, 단건 조회 결과가 비어 있음 |
| `ConflictError` | DB 코드 `55000`, `23505`, `23503`, `40001`, `40P01`, `create_chat_turn`의 `22023`, 수정·삭제 대상 행이 비어 있음(이미 상태가 바뀜), `edit_text_draft`에서 `draft`가 아니거나 수정 시각이 다름, `update_record_status`에서 현재 상태가 `expected_status`와 다름 |
| `PermissionDeniedError` | HTTP 403 또는 DB 코드 `42501` |
| `DatabaseUnavailableError` | HTTP 429·502·503·504·5xx, 연결 실패, 타임아웃(기본 10초). 쓰기에서는 `outcome_unknown`이 참이 되어 성공 여부가 불명확함을 알림 |
| `DatabaseError` | 그 밖의 응답. 모듈 자체 코드 `owner_mismatch`, `invalid_response` 포함 |

### 앱에 보내는 오류

아래 표는 DB 오류 어댑터(`backend/app/db/http_errors.py`의 `to_http_error`)가 따르는 규칙과 이 문서가 제안하는 변환을 함께 적은 것입니다. 마지막 열은 **현재 HTTP API**(`main`의 `backend/app/core/errors.py`)가 실제로 그렇게 변환하는지를 구분합니다.

- **구현**: 현재 HTTP API가 표의 변환대로 응답함
- **규칙 구현, API 미구현**: 변환은 적용되지만 그 오류를 내는 API가 아직 없음
- **미연결**: 어댑터에는 규칙이 있거나 이 문서가 제안하지만 HTTP API에는 연결하지 않음. 제안·후속 연동

| DB 예외 | DB 코드 | 발생 상황 (발생 함수) | 앱에 보내는 HTTP | 앱 `code` | 앱 `message` | `retryable` | 앱 동작 | 현재 HTTP API |
|---|---|---|---|---|---|---|---|---|
| `ValidationError` | 위 규칙 | **앱이 보낸 값**이 잘못됨: UUID·시간 형식, 비어 있는 문자열, 길이·개수 한도 초과, 미래 시각 등 (모든 함수) | 422 | `INVALID_INPUT` | `입력한 내용을 확인해 주세요.` (`field`에 문제 필드) | false | 입력 수정 후 다시 전송 | 구현 (현재는 모든 `ValidationError`를 이 행처럼 422로 보냄) |
| `ValidationError` | 위 규칙 | **백엔드가 만든 인자**가 잘못됨: 허용되지 않는 상태 전이, 잘못된 단계 이름 등 호출 오류 | 500 | `INTERNAL_ERROR` | `서버에 문제가 생겼어요. 잠시 후 다시 시도해 주세요.` | false | 원인은 서버 로그에만 기록 | 미연결 (HTTP API는 이 경우도 422로 보냄. 500으로 나누는 규칙은 어댑터에만 있음. 후속 연동) |
| `ConflictError` | `22023` (`create_chat_turn`만) | **같은 `turn_id`에 다른 입력**을 보냄 (요청 ID 재사용) | 409 | `TURN_ID_CONFLICT` | `같은 요청 번호로 다른 내용을 보낼 수 없어요. 새로 전송해 주세요.` | false | 새 `turn_id`를 만들어 다시 전송 | 구현 |
| `AuthenticationError` | - | 토큰이 없거나 잘못됨·만료 (`for_user`) | 401 | `UNAUTHENTICATED` | `로그인이 필요하거나 만료되었어요. 다시 로그인해 주세요.` | false | 로그인 화면으로 이동 | 구현 |
| `NotFoundError` | `P0002` | 대상이 없거나, 다른 사용자 소유이거나, 삭제 중이라 보이지 않음. `get_*`, `create_session`의 대화 상대, `create_chat_turn`·`list_turns`·`delete_session_rows`의 대화방, 삭제 중인 기록(`get_record`). **없음과 남의 것을 구분하지 않음** | 404 | `NOT_FOUND` | `찾을 수 없는 항목이에요. 목록을 새로고침해 주세요.` | false | 목록 새로고침 | 구현 |
| `ConflictError` | `55000` | 이미 실행 중이거나 끝난 단계를 다시 시작 (`start_chat_stage`), 이전 시도의 늦은 결과 저장 (`finish_chat_stage`), `request_id`로 연결된 LLM 시도를 `request_id` 없이 마무리 (`finish_chat_stage`, 백엔드 호출 오류) | 409 | `CONFLICT` | `이미 처리 중이거나 상태가 바뀌었어요. 새로고침 후 다시 시도해 주세요.` | false | 해당 턴 상태 다시 조회 | 구현 |
| `ConflictError` | 코드 없음 (수정 대상 행이 비어 있음) | 기록의 현재 상태가 `expected_status`와 다름 (`update_record_status`), 삭제하려던 대화방이 이미 사라짐 (`delete_session_rows`) | 409 | `CONFLICT` | `이미 처리 중이거나 상태가 바뀌었어요. 새로고침 후 다시 시도해 주세요.` | false | 기록·대화 상태 다시 조회 | 규칙 구현, API 미구현 (`update_record_status`·`delete_session_rows`를 쓰는 API 없음) |
| `ConflictError` | `55000` | 전사문 수정 시 최신 `draft`가 아니거나 수정 시각이 다름 (`edit_text_draft`) | 409 | `EDIT_CONFLICT` | `다른 곳에서 먼저 수정되었거나 이미 확정된 내용이에요. 최신 내용을 불러와 확인해 주세요.` | false | 최신 내용을 불러오고 입력한 내용은 유지 | E3 로컬 구현 |
| `ConflictError` | `23505` (`23503`) | 이미 있는 `revision` 또는 ID로 생성 (`create_text_draft`, 일반 생성 함수의 중복 INSERT) | 409 | `CONFLICT` | `이미 처리 중이거나 상태가 바뀌었어요. 새로고침 후 다시 시도해 주세요.` | false | 해당 ID로 먼저 조회 | 구현 (예: 같은 `persona_id`로 대화 상대 생성은 409 `CONFLICT`) |
| `ConflictError` | `55000` | 입력이 바뀐 뒤 프로필 발행 (`publish_style_profile`의 `source_revision` 불일치) | - | - | 미정 | - | 프로필을 발행하지 않음. 자동 재분석 없이 사용자 재요청으로 새 자료 개정에서 처음부터 분석 (`contracts/backend-ai/api-spec.md` 2장). 앱에 알리는 방식은 미정이며 #10(전사문 확정·프로필 생성 상태 표시) 구현 때 앱·백엔드 담당이 정함 | 미연결 (`publish_style_profile`을 쓰는 API 없음. 고도화 1) |
| `PermissionDeniedError` | HTTP 403, `42501` | DB 권한 설정과 서버 설정 불일치 | 500 | `INTERNAL_ERROR` | `서버에 문제가 생겼어요. 잠시 후 다시 시도해 주세요.` | false | 원인은 서버 로그에만 기록, 경보 | 구현 |
| `DatabaseUnavailableError` | HTTP 429·5xx 등 | 연결 실패, 타임아웃(기본 10초), 일시적 서비스 오류. **쓰기 성공 여부가 불명확할 수 있음** (`outcome_unknown`) | 503 | `DB_UNAVAILABLE` | `일시적으로 저장소에 연결할 수 없어요. 잠시 후 다시 시도해 주세요.` | true | 같은 ID(`turn_id` 등)로 재조회해 저장 여부를 확인한 뒤 판단 | 구현 |
| `DatabaseError` | 그 밖 | 그 밖의 DB·응답 오류 (SQL 원문·개인 데이터·비밀 값 대신 안전한 메시지와 코드만 제공) | 500 | `INTERNAL_ERROR` | `서버에 문제가 생겼어요. 잠시 후 다시 시도해 주세요.` | false | 원인은 서버 로그에만 기록 | 구현 |

`ValidationError`는 DB 문서에서 "400 또는 422 매핑 후보"로 적혀 있어, 앱 입력이 원인이면 422, 백엔드가 만든 인자가 원인이면 500으로 정리했습니다. 다만 현재 HTTP API는 둘을 나누지 않고 모두 422로 보냅니다(위 표의 마지막 열). `NotFoundError`는 404, `ConflictError`는 409로 문서에 명시되어 있습니다.

같은 `turn_id`에 다른 입력은 DB가 `22023`으로 알리지만 모듈이 `ConflictError`로 바꿔 던집니다. 같은 `ConflictError`라도 코드가 `22023`이면 앱에는 `TURN_ID_CONFLICT`로 구분해 보냅니다.

`INVALID_INPUT`, `INTERNAL_ERROR`, `UNAUTHENTICATED`는 앱↔백엔드 규격 문서 2장의 정의와 같고, 나머지 `code`는 이 장에서 정의합니다. AI 오류를 앱에 전달할 때 쓰는 `CONFLICT`도 이 장의 정의를 따릅니다.

삭제 요청의 중복(같은 기록에 다시 요청)은 오류가 아니라 **같은 삭제 작업을 돌려줍니다.**

`finish_chat_stage`의 `error_code`로 DB에 기록하는 AI·STT·TTS 실패 코드는 앱↔백엔드 규격 문서 3장의 'DB 기록 `error_code`' 열과 같은 규칙(영문 소문자·밑줄)을 따릅니다 (예: `llm_timeout`, `tts_provider_error`).


### 개인화 Python 함수 (#121)

[개인화 DB 수명주기 명세](personalization-lifecycle.md)의 SQL 호출을 UserDatabase에서 제공한다.

| 함수 | 인자 | 반환 | 동작 |
|---|---|---|---|
| `confirm_record_text_v2` | `text_version_id: Identifier`, `*`, `source_format: str`, `units: Sequence[Mapping[str, Any]]`, `speakers: Mapping[str, str \| None]` | `Row` | 새 SQL RPC 호출. 세부 규칙은 개인화 DB 수명주기 명세를 따른다. |
| `capture_personalization_snapshot` | `persona_id: Identifier`, `*`, `snapshot_id: Identifier`, `masking_policy_version: str` | `Row` | 새 SQL RPC 호출. 세부 규칙은 개인화 DB 수명주기 명세를 따른다. |
| `advance_personalization_source` | `persona_id: Identifier`, `*`, `expected_stamp: Identifier` | `str` | 새 SQL RPC 호출. 세부 규칙은 개인화 DB 수명주기 명세를 따른다. |
| `start_profile_analysis` | `snapshot_id: Identifier`, `*`, `operation_id: Identifier`, `deadline: datetime`, `runtime: Mapping[str, Any]` | `Row` | 새 SQL RPC 호출. 세부 규칙은 개인화 DB 수명주기 명세를 따른다. |
| `start_profile_analysis_node` | `operation_id: Identifier`, `*`, `attempt: int`, `node_id: Identifier`, `request_id: Identifier`, `kind: str`, `ranges: Sequence[Mapping[str, Any]]`, `children: Sequence[Identifier]` | `Row` | 새 SQL RPC 호출. 세부 규칙은 개인화 DB 수명주기 명세를 따른다. |
| `finish_profile_analysis_node` | `operation_id: Identifier`, `*`, `attempt: int`, `node_id: Identifier`, `request_id: Identifier`, `runtime: Mapping[str, Any]`, `status: str`, `content: Mapping[str, Any] \| None = None`, `model_name: str \| None = None`, `error_code: str \| None = None` | `Row` | 새 SQL RPC 호출. 세부 규칙은 개인화 DB 수명주기 명세를 따른다. |
| `publish_analysis_profile` | `operation_id: Identifier`, `*`, `attempt: int`, `root_node_id: Identifier` | `Row` | 새 SQL RPC 호출. 세부 규칙은 개인화 DB 수명주기 명세를 따른다. |
| `get_profile_analysis_result` | `operation_id: Identifier`, `*`, `attempt: int` | `Row` | 새 SQL RPC 호출. 세부 규칙은 개인화 DB 수명주기 명세를 따른다. |
| `start_record_index_build` | `snapshot_id: Identifier`, `*`, `build_id: Identifier`, `embedding_model: str`, `embedding_revision: str`, `dimensions: int` | `Row` | 새 SQL RPC 호출. 세부 규칙은 개인화 DB 수명주기 명세를 따른다. |
| `append_record_index_chunks` | `build_id: Identifier`, `*`, `chunks: Sequence[Mapping[str, Any]]` | `int` | 새 SQL RPC 호출. 세부 규칙은 개인화 DB 수명주기 명세를 따른다. |
| `activate_record_index_build` | `build_id: Identifier` | `Row` | 새 SQL RPC 호출. 세부 규칙은 개인화 DB 수명주기 명세를 따른다. |
| `fail_record_index_build` | `build_id: Identifier` | `Row` | 새 SQL RPC 호출. 세부 규칙은 개인화 DB 수명주기 명세를 따른다. |
| `read_persona_context` | `persona_id: Identifier`, `*`, `embedding_model: str`, `embedding_revision: str`, `query_embedding: Sequence[float]`, `limit: int = 10`, `min_similarity: float = 0.5` | `Row` | 새 SQL RPC 호출. 세부 규칙은 개인화 DB 수명주기 명세를 따른다. |
| `get_record_reflection` | `record_id: Identifier` | `str` | 새 SQL RPC 호출. 세부 규칙은 개인화 DB 수명주기 명세를 따른다. |
| `bind_persona_chat_turn` | `turn_id: Identifier`, `*`, `request_id: Identifier`, `snapshot_id: Identifier`, `build_id: Identifier`, `profile_id: Identifier` | `Row` | 새 SQL RPC 호출. 세부 규칙은 개인화 DB 수명주기 명세를 따른다. |
| `check_persona_chat_turn` | `turn_id: Identifier`, `*`, `request_id: Identifier`, `attempt: int` | `bool` | 새 SQL RPC 호출. 세부 규칙은 개인화 DB 수명주기 명세를 따른다. |
| `finish_persona_chat_turn` | `turn_id: Identifier`, `*`, `request_id: Identifier`, `attempt: int`, `ok: bool`, `text: str \| None = None`, `elapsed_ms: int \| None = None`, `error_code: str \| None = None`, `total_ms: int \| None = None`, `finish_reason: str \| None = None`, `evidence: ReplyEvidence \| None = None` | `Row` | 근거가 있으면 `finish_persona_chat_turn_with_evidence`가 답변과 같은 트랜잭션에 저장한다. 나머지는 기존 RPC를 사용한다. |
