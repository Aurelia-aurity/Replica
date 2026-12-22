# Backend

FastAPI 기반 백엔드로, 앱 요청을 받아 사용자·기록·대화 데이터를 Supabase에 저장하고 AI 서버와 외부 STT·TTS를 호출합니다.

담당: 윤서준(프론트엔드와 백엔드의 API·통신 연동)

## 한눈에 보기

| 구성 | 설명 |
|---|---|
| [`app/routers/`](app/routers/) | API 엔드포인트(대화 상대, 대화방, 기록, 전사 버전, 삭제, 대화, 음성 점검) |
| [`app/services/`](app/services/) | 텍스트·음성 대화 한 턴 처리 |
| [`app/clients/`](app/clients/) | LLM 서버·STT·TTS 외부 호출(Mock, ElevenLabs) |
| [`app/db/`](app/db/) | Supabase 로그인 확인·저장·조회 모듈 |
| [`app/workers/`](app/workers/) | 말투 프로필 분석 작업자 |
| [`tests/`](tests/) | pytest 시험(가짜 DB·가짜 AI) |
| [`.env.example`](.env.example) | 환경변수 목록(가짜 값) |

## 빠르게 실행·확인

Python 3.12 가상환경을 만든 뒤 `backend` 폴더에서 실행합니다. 운영체제별 전체 절차는 아래 실행 항목에 나와 있습니다.

```bash
pip install -r requirements-dev.txt
uvicorn app.main:app --reload
pytest
```

서버를 띄운 뒤 http://localhost:8000/health 와 http://localhost:8000/docs 에서 상태와 API 형식을 확인합니다.

## 문서 안내

- [현재 상태](#현재-상태), [개인화 대화 오프라인 검증](#개인화-대화-오프라인-검증-137), [폴더 구조](#폴더-구조)
- 실행: [Windows](#실행-windows-vs-code), [macOS / Linux](#실행-macos--linux), [Docker](#docker)
- [API 목록](#api-목록), [업로드·요청 검증](#업로드요청-검증), [환경변수](#환경변수), [검증 범위](#검증-범위)
- [DB 모듈과 초기화](#db-모듈과-초기화), [말투 프로필 분석 작업자](#말투-프로필-분석-작업자-137)
- 계약: [앱 ↔ 백엔드](../contracts/app-backend/api-spec.md), [백엔드 ↔ DB](../contracts/backend-db/api-spec.md), [백엔드 ↔ AI](../contracts/backend-ai/api-spec.md)
- DB: [스키마·권한·검증 SQL](../infra/supabase/README.md), [DB 함수 사용법](../docs/architecture/db-python-api.md)

---

외부 음성 API 연동은 이 서비스에서 시작하며, 별도의 음성 서버는 만들지 않습니다.
앱·AI 서버 연동 형식은 `../contracts/`, DB 변경은 `../infra/supabase/`에서 관리합니다.

## 현재 상태

- 기록 음성 전사는 E3에서 모의 전사만 사용합니다. 채팅의 `STT_PROVIDER` 설정과 무관하며 전사 인터페이스에는 원본 파일명 대신 중립 이름을 전달합니다. `APP_ENV=prod`에서는 모의 전사를 막으며, 음성 기록은 예약에서 422(`AUDIO_RECORD_UNAVAILABLE`)로 거절합니다. 실제 기록 전사를 켜기 전에는 전송 직전 유효 동의·삭제 상태 재검사, 영속 작업 선점, 결과 불명 시 자동 재발송 금지, 파일 크기·음성 길이·응답 크기·비용 제한이 필요합니다.
- **운영 배포 전 조건(이번에는 미구현):** 대용량 전사 목록 조회와 업로드 처리에 프로세스 단위 동시성 상한을 두고 병렬 부하를 검증합니다. 기록 STT는 별도 기본 비활성 설정, 사용자·기록별 호출량과 시간 한도, 다중 프로세스 중복 방지, 429 등 일시 오류의 재시도 정책이 필요합니다. 화자 분리가 없으면 통화 전체가 대화 상대 발화로 처리된다는 안내와 공급자 처리 약관·#74 마스킹 범위도 운영 전에 합의해야 합니다.

- **텍스트 대화 흐름(`/chat/text`)** 은 명세(`../contracts/app-backend`)의 로그인·DB 연동 형식으로 구현했습니다. 로그인한 사용자의
  대화방에 턴을 저장하고, AI를 한 번 호출하고, 결과를 저장합니다. 같은 `turn_id`로 다시 보내면 끝난 답변은 저장된 결과를 돌려줍니다.
- 대화 상대(`/personas`)와 대화방 생성(`/sessions`)도 같은 방식으로 동작합니다.
- 자동 시험(`pytest`)은 가짜 DB·가짜 AI를 사용합니다. 로컬 개발 환경(`APP_ENV=local`)에서 로컬 Supabase와 학교 GPU AI 서버(`Qwen3-8B` 답변, `Qwen3-32B-AWQ` 분석)를 연결한 텍스트 흐름(기록 확정 → 분석 자동 접수 → 검색 → `POST /chat/text` → 인용 저장)은 #171에서 합성 기록 1건으로 확인했습니다([결과](../experiments/results/2026-12-11-issue171-main-personalization-flow/README.md)). 운영 환경은 확인하지 않았습니다.
- **삭제**: `DELETE /records/{id}`·`/personas/{id}`·`/account`(202), `GET /deletion-jobs`, `GET /deletion-jobs/{id}`, `POST /deletion-jobs/{id}/retry`를 구현했습니다. 계정 삭제가 끝나기 전의 쓰기는 409 `ACCOUNT_DELETING`, 로그인 계정이 사라진 토큰은 삭제 작업 상태에 따라 401 `ACCOUNT_DELETED`·`ACCOUNT_DELETION_INCOMPLETE`입니다. 실제 삭제는 `DELETION_WORKER_ENABLED=true`일 때만 처리합니다(기본 꺼짐, 서버 키로 Storage·DB·Auth를 지우므로 개발 DB의 합성 자료로 먼저 확인). **배포 전에 DB에 #145의 SQL이 적용돼 있어야 합니다.** 적용 전에는 업로드 예약(`POST /records`)도 실패합니다. 실제 Supabase에서는 아직 확인하지 않았습니다.
- **음성 대화 흐름(`/chat/voice`, `/chat/turns/{id}/tts`)** 도 같은 방식으로 구현했습니다(음성 → STT → LLM → TTS, 단계마다 DB 저장).
  STT·TTS는 기본이 **Mock**이고, `STT_PROVIDER`·`TTS_PROVIDER=elevenlabs`로 ElevenLabs(STT `scribe_v2`, TTS `eleven_flash_v2_5`, 한국어)를 쓸 수 있습니다. 설정은 `.env.example`을 따르며 API 키는 `.env`에만 둡니다. 실제 호출은 클라이언트 단위로만 확인했습니다(2026-12-03: 합성 문장 1건의 TTS→STT, 짧은 m4a 녹음 1건의 STT). 서버 API를 거친 음성 대화와 앱의 mp3 재생은 확인하지 않았습니다.
- `/stt`, `/tts`는 개발 점검용이며 **기본이 꺼져 있습니다**(404). `DEV_SPEECH_ROUTES=true`로 켜도 `APP_ENV=prod`에서는 열리지 않고, `APP_ENV=dev`에서는 로그인(Bearer)이 필요하며, `APP_ENV=local`에서만 로그인 없이 Mock으로 동작합니다.
- LLM은 `LLM_MODE=mock`(고정 응답) 또는 `remote`(AI 서버 호출 계약 `../contracts/backend-ai/api-spec.md`. 초기 초안은 `../contracts/baseline`)입니다.
- `app/db/`는 PR #45·#61의 Supabase DB 모듈입니다. #63의 API와 함께 검증하며, #61의 요청 ID 검증 보완을 유지합니다.
  AI 요청 ID를 DB에 먼저 기록해 결과 저장 때 확인하고, `finish_reason`·전체 소요시간(`total_ms`)을 저장하며, 이력은 DB의 최근 20쌍 조회를 씁니다.

### 개인화 대화 오프라인 검증 (#137)

- 텍스트 질문과 음성 전사문은 같은 개인화 경로를 사용합니다. 현재 게시 프로필이 없다고 확인되면 기존 기본 답변 경로를 유지합니다. 프로필 조회 오류나 `read_persona_context`의 상태 충돌을 기본 답변으로 대체하지 않습니다.
- 개인화 검색은 아래 로컬 CPU 인코더를 설정해야 사용할 수 있습니다. 설정이 없거나 모델과 색인이 맞지 않으면 개인화 검색 오류를 반환합니다. 외부 임베딩 서비스나 0벡터로 대체하지 않습니다.
- 검색 단계에서는 로컬 인코더만 질문 원문을 처리하며, DB 검색 RPC에는 질문 원문 대신 임베딩 벡터를 보냅니다.
- 검증에는 가짜 DB·로컬 인코더와 `127.0.0.1` AI 스텁을 사용했습니다. 빈 임시 디렉터리에서 기존 테스트 환경의 Python으로 `-B -m pytest -q -p no:cacheprovider`와 `tests/test_persona_flow.py`, `tests/test_persona_llm.py`, `tests/test_chat_persona_readiness.py`의 절대 경로를 지정합니다.
- `LLM_TIMEOUT_SECONDS=15`는 백엔드 대기 초깃값입니다. 실제 AI의 `--deadline-seconds 10`은 별도 서버 설정이며 이 오프라인 검증에서는 실제 모델을 실행하지 않았습니다. 코드에는 기본값을 두지 않습니다.
- 아직 개인화에 결속되지 않은 턴은 마지막 프로필 조회와 기본 답변 POST 사이에 프로필이 게시되면 마스킹된 기본 답변 요청을 보낼 수 있습니다. 이 요청이 성공하면 기본 답변을 저장해 앱에 돌려줍니다.
- `check_persona_chat_turn`과 개인화 POST 사이에 스냅샷이 무효화되면, 방금 무효화된 스냅샷의 마스킹된 근거와 프로필이 한 번 전송될 수 있습니다. 이 POST의 수신처와 필드는 정상 요청과 같습니다. 마스킹된 질문·이력과 계약상 마스킹하지 않는 `display_name`·`provider_address`도 함께 전송됩니다. 이 경우 `finish_persona_chat_turn`은 답변 저장을 막습니다. 프로필 게시와 발송 승인을 같은 DB 잠금 아래에서 순서화하는 RPC는 DB 담당자의 후속 과제입니다.
- 개인화 POST 직전에 이름과 호칭을 사용자 범위에서 다시 읽어 변경이 감지되면 전송을 막습니다. 마지막 조회 이후에 바뀐 값은 같은 발송 경합으로 한 번 전송될 수 있으며, 이름·호칭 변경만으로는 현재 DB의 저장 가드가 작동하지 않습니다.

#### 로컬 CPU 인코더 설정 (`Refs #137`)

- `QUERY_ENCODER_MODEL_DIR`에 읽기 전용 모델 디렉터리의 절대 경로를, `QUERY_ENCODER_MANIFEST`에 그 디렉터리 밖에 둔 승인 목록 JSON의 절대 경로를 지정합니다. 모델 디렉터리를 지정하지 않으면 기본적으로 꺼져 있습니다.
- 모델 디렉터리 경로는 실제 디렉터리를 가리켜야 합니다. 경로 자체가 심볼릭 링크나 Windows 정션이면 인코더를 쓸 수 없는 상태로 처리합니다.
- 승인 목록의 키는 `model_id`, `revision`, `files`입니다. `files`는 디렉터리 안의 모든 파일에 대해 `/`로 구분한 상대 경로와 소문자 SHA-256 해시를 매핑한 객체입니다. 목록은 신뢰할 수 있는 출처의 고정 리비전과 대조해 별도로 승인해야 합니다. 검증할 디렉터리에서 즉석으로 만든 목록은 출처를 증명하지 않습니다. 하위 심볼릭 링크, 누락·추가 파일, 해시 불일치를 거부합니다. 검증 이후에도 모델과 목록을 변경하지 마세요.
- 기존 `ai/requirements-encoding.txt`의 선택 실행 환경에 백엔드 의존성도 있어야 합니다. 실행 환경의 `PYTHONPATH`에 `ai/src`의 절대 경로를 추가하고 같은 `ai/` 아래 `configs/encoding-candidate.json`을 둡니다. 기본 Docker 이미지는 모델·AI 소스·선택 실행 환경을 포함하지 않습니다. 컨테이너에서 활성화하려면 이미 준비된 선택 실행 환경과 동일한 `ai/src`·`ai/configs` 디렉터리 구성이 필요합니다.
- 쿼리와 문서는 같은 `LocalEncoder`를 사용합니다. 프로세스에서 처음 사용할 때 이벤트 루프 밖에서 검증·로딩하며, CPU 작업은 한 번에 하나씩 실행합니다. 초기화 실패는 재시작 전까지 유지합니다. `get_query_encoder().encode_records`는 E4가 쓸 문서 청크·벡터·검증된 출처를 반환하며 저장하거나 색인을 활성화하지 않습니다.
- 승인 목록은 1 MiB를 초과하거나 중복 키가 있으면 거부합니다. 로딩 전후에 모델 파일이 승인 목록과 일치하는지 확인하고, 로딩 후 검증에 실패한 모델은 사용하지 않습니다. SDK는 경로로 파일을 다시 열므로 두 검증 사이의 모든 변경을 감지할 수는 없습니다. 모델 디렉터리와 승인 목록은 계속 읽기 전용으로 유지해야 합니다.

**승인 목록 생성·검토 절차(제안).** AI 담당자가 `nlpai-lab/KURE-v1`의 고정 리비전 `8b418a58414668e75532ed045c22d9ca018ae2b2`를 신뢰할 수 있는 원본 자료와 대조하고, 그 출처에서 확인한 일반 파일만 담은 읽기 전용 사본을 `REFERENCE_MODEL_DIR`로 지정합니다. 배포 담당자는 별도로 준비한 배포용 사본을 `STAGED_MODEL_DIR`로 지정합니다. 두 변수에는 절대 경로를 넣고, 모델 디렉터리 밖의 빈 작업 폴더에서 다음 명령을 실행합니다.

```sh
make_manifest() {
  python3.12 -I -B - "$1" <<'PY'
import json
import sys
from hashlib import file_digest
from pathlib import Path
from stat import S_ISREG

root = Path(sys.argv[1]).resolve(strict=True)
files = {}

def fail(error: OSError) -> None:
    raise error

for directory, _, names in root.walk(on_error=fail):
    for name in names:
        path = directory / name
        if not S_ISREG(path.lstat().st_mode):
            raise SystemExit("Expected regular files only")
        with path.open("rb") as stream:
            files[path.relative_to(root).as_posix()] = file_digest(stream, "sha256").hexdigest()
if not files:
    raise SystemExit("Empty model directory")
print(json.dumps({
    "model_id": "nlpai-lab/KURE-v1",
    "revision": "8b418a58414668e75532ed045c22d9ca018ae2b2",
    "files": files,
}, sort_keys=True, indent=2))
PY
}

make_manifest "$REFERENCE_MODEL_DIR" > reference.json &&
make_manifest "$STAGED_MODEL_DIR" > staged.json &&
cmp reference.json staged.json &&
shasum -a 256 reference.json
```

`cmp`가 통과했을 때만 AI 담당자가 원본 출처·리비전을 확인하고, 백엔드/인프라 배포 담당자가 동일한 파일 목록·해시를 검토해 승인합니다. 승인 기록에는 출처, 리비전, 확인·승인 담당자와 마지막 명령이 출력한 JSON의 SHA-256을 남깁니다. 배포 담당자가 승인된 `reference.json`을 변경하지 않고 읽기 전용으로 배치한 뒤 `QUERY_ENCODER_MANIFEST`에 그 절대 경로를 설정합니다. 배포 디렉터리 자체를 해시한 결과만으로는 승인하지 않습니다.

## 폴더 구조

```
backend/
├─ app/
│  ├─ main.py          # 앱 생성, CORS, 라우터 등록
│  ├─ core/            # 설정(config.py), 로그인 확인(auth.py), 오류 형식(errors.py), 업로드 검증(uploads.py)
│  ├─ routers/         # API 엔드포인트 (health, personas, sessions, records, text_versions, deletion, chat, speech)
│  ├─ schemas/         # 요청·응답 형식 (프론트와의 약속)
│  ├─ services/        # 텍스트(chat_text.py)·음성(chat_voice.py) 대화 한 턴, 단계 공통 처리(turn_stages.py), /stt·/tts 점검(pipeline.py)
│  ├─ clients/         # 외부 호출 (LLM 서버, STT API, TTS API). STT·TTS는 Mock과 ElevenLabs(elevenlabs.py)
│  ├─ db/              # Supabase 로그인 확인·저장·조회 모듈 (#45, #61)
│  └─ workers/         # 말투 프로필 분석 작업자(run_personalization.py, #137)
├─ tests/              # pytest
├─ Dockerfile          # 컨테이너 이미지 (build context: backend/)
├─ requests.http       # VS Code REST Client용 요청 모음
├─ .env.example        # 환경변수 목록 (복사해서 .env로 사용)
└─ requirements*.txt   # 버전 고정
```

## 실행 (Windows, VS Code)

Python 3.12를 사용합니다. VS Code에서 `backend` 폴더를 연 뒤 터미널(Ctrl+`)에서 실행합니다.

```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r requirements-dev.txt
copy .env.example .env
uvicorn app.main:app --reload
```

- Supabase 값(`SUPABASE_URL` 등)을 채우지 않으면 로그인이 필요한 API가 500 `INTERNAL_ERROR`를 돌려줍니다(서버 로그에 "Supabase 환경변수 설정을 확인하세요"). `/health`는 영향이 없습니다.
- PowerShell에서 `Activate.ps1`이 막히면 `Set-ExecutionPolicy -Scope Process RemoteSigned`를 실행합니다.
- 실행 후 http://localhost:8000/health 와 http://localhost:8000/docs (Swagger)를 확인합니다.
- VS Code 디버그 실행: F5 → "FastAPI (uvicorn --reload)"
- 테스트: `pytest`
- `python app/main.py`로는 실행되지 않습니다. 반드시 uvicorn으로 실행합니다.

## 실행 (macOS / Linux)

Python 3.12를 사용합니다. `backend` 폴더에서 실행합니다.

```bash
python3.12 -m venv .venv
source .venv/bin/activate
pip install -r requirements-dev.txt
cp .env.example .env
uvicorn app.main:app --reload
```

- 이후 확인 방법(`/health`, `/docs`, `pytest`)과 Supabase 값 주의는 위 Windows 절차와 같습니다.
- `requests.http`는 VS Code의 REST Client 확장으로 보냅니다. 맨 위 `@token`에 앱(또는 Supabase Auth)에서 받은 access token을 넣습니다. 토큰은 저장소에 올리지 않습니다.

## API 목록

Swagger(`/docs`)에서 요청·응답 형식을 확인하고 직접 호출해 볼 수 있습니다.

| 엔드포인트 | 입력 | 출력 |
|---|---|---|
| `GET /health` | - | 서버 상태, 연동 모드 |
| `POST /personas` | JSON `{name, persona_id?}` (로그인 필요) | 대화 상대 객체 (201) |
| `GET /personas`, `GET /personas/{id}` | `limit`, `offset` (로그인 필요) | 목록 `{items, limit, offset}` / 대화 상대 객체 |
| `PATCH /personas/{id}` | JSON 이름·호칭 필드 (로그인 필요) | 수정된 대화 상대 객체 |
| `GET /personas/{id}/style-profile` | (로그인 필요) | 말투 프로필 상태 |
| `POST /personas/{id}/style-profile/analysis` | 선택 JSON `{operation_id?}` (로그인 필요) | 분석 작업 상태(새 접수 202, 기존 작업 200). `PROFILE_JOB_TIMEOUT_SECONDS` 미설정 시 503 `ANALYSIS_UNAVAILABLE` |
| `POST /sessions` | JSON `{persona_id, ai_notice_ack_at, title?, session_id?}` (로그인 필요) | 대화방 객체 (201) |
| `GET /sessions`, `GET /sessions/{id}` | `persona_id?`, `limit`, `offset` (로그인 필요) | 목록 `{items, limit, offset}`(최신순) / 대화방 객체 |
| `GET /sessions/{id}/turns` | `after_turn_no`, `limit` (로그인 필요) | `{items, after_turn_no, limit}` (`turn_no` 오름차순, 턴 객체) |
| `DELETE /sessions/{id}` | (로그인 필요) | 204. 대화방과 그 턴의 DB 행만 삭제 |
| `POST /records` | JSON `{persona_id, kind, original_name, mime_type, size_bytes, consent_at, consent_version, target_speaker?, provider_speaker?, record_id?}` (로그인 필요) | 기록 객체 + 서명 업로드 정보 `upload` (201, 같은 `record_id`·같은 본문의 재예약은 200이며 원본이 이미 Storage에 있으면 `upload`는 `null`). 서명 주소는 비공개 Storage 버킷 `replica-records`로 발급함(버킷은 있음. #120의 직접 호출과 DB 담당의 개발 환경 확인(2026-11-24, #128 코멘트)으로 서명 발급·`PUT`·정보 조회·읽기, 백엔드가 발급한 주소로 올려 `/uploaded` 200, 음성 `Range` 206을 확인함. 재예약(`upload: null`)·화자 확인 재시도·다른 화자 409는 2026-11-28 DB 담당이 `16099d9`로 개발 환경에서 다시 확인함. 만료된 서명 주소의 응답은 아직 확인 전(#120)) |
| `POST /records/{id}/uploaded` | 선택 JSON `{target_speaker?, provider_speaker?}` (로그인 필요) | 원본과 화자를 검증하고 최초 전사를 처리. TXT는 자동 확정, 음성은 STT 초안. 기록 객체(`ready`·`failed` 또는 동시 요청 처리 중 `uploaded`) |
| `GET /records`, `GET /records/{id}` | `persona_id`, `limit`, `offset` (로그인 필요) | 목록 `{items, limit, offset}` / 기록 객체 (삭제 중인 기록은 제외) |
| `GET /records/{id}/text-versions` | (로그인 필요) | `{items}` (`revision` 오름차순) |
| `PATCH /text-versions/{id}` | JSON `{content, expected_updated_at}` (로그인 필요) | 수정된 초안 |
| `POST /text-versions/{id}/confirm` | 본문 없음, 필수 `X-Expected-Updated-At` (로그인 필요) | 확정 버전. 시각 누락·불일치 또는 중복 확정은 409 |
| `DELETE /records/{id}`, `DELETE /personas/{id}`, `DELETE /account` | (로그인 필요) | 삭제 작업 객체 (202) |
| `GET /deletion-jobs`, `GET /deletion-jobs/{id}` | (로그인 필요) | 삭제 작업 목록 / 삭제 작업 객체 |
| `POST /deletion-jobs/{id}/retry` | (로그인 필요) | 삭제 작업 객체 (202) |
| `POST /chat/text` | JSON `{session_id, turn_id, message}` (로그인 필요) | `{turn_id, answer, is_ai_generated, finish_reason, model_name, timings}` |
| `POST /chat/voice` | multipart `file`(녹음), `session_id`, `turn_id` (로그인 필요) | `{turn_id, transcript, answer, is_ai_generated, finish_reason, model_name, tts_status, audio_base64, audio_format, tts_error, timings}` |
| `POST /chat/turns/{turn_id}/tts` | (로그인 필요) 답변이 끝난 턴 | `{turn_id, tts_status, audio_base64, audio_format, timings}` / 합성 중인 턴은 409, 완료된 턴은 DB 변경 없이 다시 합성 |
| `POST /stt` | multipart `file` | `{text, timings}` |
| `POST /tts` | JSON `{text}` | 음성 파일 (audio/wav) |

- 지원 음성 형식: wav, mp3, m4a, webm, ogg, mp4, aac. 그 외는 415 `UNSUPPORTED_AUDIO_FORMAT`, 25MB 초과는 413 `FILE_TOO_LARGE`, 빈 파일은 400 `EMPTY_FILE`.
- 음성 대화: STT·LLM이 실패하면 `stage`(`stt`/`llm`)가 표시된 오류로, **TTS만 실패하면 전사문·답변을 유지한 채 200**으로 `tts_status: failed`를 돌려줍니다.
  이때 `POST /chat/turns/{turn_id}/tts`로 음성만 다시 만들 수 있습니다.
- 응답 음성은 저장하지 않습니다. TTS까지 끝난 턴을 같은 `turn_id`로 다시 보내면 저장된 전사문·답변을 쓰고 음성만 다시 합성합니다. 이 재합성이 실패해도 DB의 `ready` 상태와 답변은 그대로이고, 같은 요청이나 `/chat/turns/{turn_id}/tts`로 다시 받을 수 있습니다.
- TTS 호출이 실패하면 한 요청 안에서 자동으로 다시 시도합니다(첫 시도 + 재시도 2번). 앱의 최대 대기 시간 3분(요청 시작 기준, 여유 10초 제외) 안에서만 다시 시도하고, 남은 시간이 직전 시도보다 짧으면 건너뜁니다. 첫 시도는 항상 하며, 남은 시간이 10초보다 적으면 첫 시도에 한해 최대 10초까지 기다립니다. 진행 중인 TTS 단계는 요청 시작 후 180초가 지나기 전에는 만료 처리하지 않습니다(STT·LLM은 `LLM_TIMEOUT_SECONDS`, 없으면 30초 기준). DB 시도 번호는 늘리지 않습니다.
- `timings`는 구간별 시간(ms)이며 거치지 않은 구간은 `null`입니다.
- `/chat/voice`의 응답 음성은 base64 문자열입니다. 브라우저에서는 `new Audio("data:audio/wav;base64," + audio_base64).play()`로 재생합니다.
- `is_ai_generated`는 항상 `true`이며, 화면에 "AI 생성" 표시를 붙입니다(FR-08).
- 로그인이 필요한 API는 `Authorization: Bearer <Supabase JWT>` 헤더를 보냅니다. 없거나 잘못되면 401 `UNAUTHENTICATED`입니다.
- 오류는 `{"error": {code, message, stage, turn_id, retryable, field}}` 형식입니다(명세 2·3장). 없는 경로(404)·허용하지 않는 메서드(405)·본문 크기 초과(413)·깨진 요청 본문(400)도 같은 형식입니다.
- 형식의 기준은 `../contracts/app-backend/api-spec.md`입니다.

## 업로드·요청 검증

- 음성 파일은 확장자, content-type, 파일 머리 시그니처, 크기, 빈 파일 순으로 확인합니다. 확장자만 맞추고 내용이 다른 파일(content-type이 음성이 아니거나 시그니처가 확장자와 다름)은 415 `UNSUPPORTED_AUDIO_FORMAT`입니다. 디코딩까지는 확인하지 않습니다.
- 본문 크기는 파서가 읽기 전에 확인합니다. 음성 경로(`/chat/voice`, `/stt`)는 `MAX_UPLOAD_MB` + 1MiB, 그 밖의 JSON 요청은 1MiB를 넘으면 413으로 끊습니다.
- 개발용 `/stt`, `/tts`는 `DEV_SPEECH_ROUTES`로만 열립니다(위 환경변수 표 참고).

## Docker

```powershell
docker build -t replica-api .
docker run -p 8000:8000 --env-file .env replica-api
```

AWS EC2 배포 시에는 외부 노출을 막기 위해 `-p 127.0.0.1:8000:8000`으로 실행하고 Cloudflare Tunnel로 연결합니다.

## 환경변수

| 이름 | 기본값 | 설명 |
|---|---|---|
| `APP_ENV` | local | local / dev / prod. prod에서는 음성 기록 예약을 거절(`AUDIO_RECORD_UNAVAILABLE`) |
| `LOG_LEVEL` | INFO | 로그 레벨 |
| `CORS_ORIGINS` | `["*"]` | 허용 출처 (JSON 배열). 배포 시 웹앱 도메인으로 제한 |
| `LLM_MODE` | mock | mock: 고정 응답, remote: 학교 GPU 서버 호출(로컬 개발 환경 통합은 #171에서 확인, 운영 환경 미검증) |
| `LLM_SERVER_URL` | (없음) | `LLM_MODE=remote`일 때 필수. AI 서버 주소 |
| `LLM_SERVER_TOKEN` | (없음) | AI 서버로 보내는 Bearer 토큰. AI 서버의 `REPLICA_SERVICE_TOKEN`과 같은 값 |
| `LLM_TIMEOUT_SECONDS` | (없음) | `LLM_MODE=remote`일 때 필수(0보다 큼). 코드에 기본값은 두지 않으며 초깃값은 15초(AI의 `--deadline-seconds 10`과 함께 사용. 결정 기록과 근거는 `contracts/backend-ai/api-spec.md`의 시간 제한 행). AI HTTP 호출 한 단계의 대기 기준이라 STT·TTS·요청 전체 시간·GPU 마감과 별개이고 만료돼도 GPU 작업은 중단되지 않음. STT·LLM 단계 stale 판정(요청 시 재확인)은 이 값에 30초를 더한 값을 기준으로 하며(`STT_PROVIDER=elevenlabs`이면 STT 대기시간+30초와 비교해 큰 쪽, 최소 30초), 올리면 고아 점유 복구도 늦어질 수 있음. 통합 후 `llm_ms`와 `llm_timeout`·`llm_deadline` 건수로 조정 |
| `LLM_MODEL_NAME` | `Qwen/Qwen3-8B` | DB에 기록하는 답변 모델 라벨. 서비스 모델은 `Qwen/Qwen3-8B`입니다(2026-11-10 PM 결정, #107). 배포 때 GPU 서버의 `REPLICA_MODEL_ID`와 같은 값으로 맞춥니다 |
| `STT_PROVIDER` | mock | mock 또는 STT 공급자 |
| `TTS_PROVIDER` | mock | mock 또는 TTS 공급자 |
| `MAX_UPLOAD_MB` | 25 | 음성 업로드 최대 크기(MB) |
| `DEV_SPEECH_ROUTES` | false | 개발용 `/stt`, `/tts` 라우트 사용 여부. prod에서는 켜도 열리지 않음 |
| `SUPABASE_URL` | (없음) | 앱이 쓰는 프로젝트와 같은 Supabase 주소(`https://<id>.supabase.co`, 경로 없이). 로그인이 필요한 API에 필수 |
| `SUPABASE_PUBLISHABLE_KEY` | (없음) | 사용자 토큰으로 읽을 때 쓰는 공개 키. 필수 |
| `SUPABASE_SECRET_KEY` | (없음) | 서버 전용 비밀 키(RLS 우회). `.env`에만 두고 앱·저장소에 넣지 않음. 필수 |
| `SUPABASE_DB_TIMEOUT_SECONDS` | 10 | DB 요청 제한 시간(초) |
| `ELEVENLABS_API_KEY`, `ELEVENLABS_VOICE_ID` | (없음) | `STT_PROVIDER`·`TTS_PROVIDER=elevenlabs`일 때 사용. TTS에는 둘 다 필요. 키는 `.env`에만 둠 |
| `ELEVENLABS_STT_MODEL`, `ELEVENLABS_TTS_MODEL` | `scribe_v2`, `eleven_flash_v2_5` | ElevenLabs STT·TTS 모델 |
| `ELEVENLABS_TTS_OUTPUT_FORMAT`, `ELEVENLABS_LANGUAGE_CODE`, `ELEVENLABS_TIMEOUT_SECONDS` | `mp3_44100_128`, `ko`, 60 | TTS 출력 형식(`mp3_*` 또는 `wav_*`), 언어, 호출 한 번의 대기 시간(초) |
| `DELETION_WORKER_ENABLED`, `DELETION_WORKER_POLL_SECONDS` | false, 5 | 삭제 작업자를 API 프로세스에서 실행할지와 확인 간격(초) |
| `PROFILE_*`, `QUERY_ENCODER_*` | 대부분 (없음). `PROFILE_WORKER_LEASE_SECONDS` 180, `PROFILE_MAX_CALLS` 256 | 말투 분석 작업자와 로컬 질의 인코더 설정. 아래 [로컬 CPU 인코더 설정](#로컬-cpu-인코더-설정-refs-137)과 [말투 프로필 분석 작업자](#말투-프로필-분석-작업자-137) 참고. `.env.example`에는 없음 |

API 키 등 비밀 값은 `.env`에만 기록하고 커밋하지 않습니다.

### 배포 때 확인 (AI 서비스 토큰)

AI 서버의 `REPLICA_SERVICE_TOKEN`, 백엔드의 `LLM_SERVER_TOKEN`, 분석 작업자의 `PROFILE_SERVER_TOKEN`을 같은 값으로 설정합니다. 빠지면 대화는 `AI_UNAVAILABLE`이 되고 말투 분석도 실패합니다. `/readyz`는 토큰이 없어도 200이므로, 대화 생성과 말투 분석을 한 번씩 실행해 성공하는지 확인합니다.

## 검증 범위

| 구분 | 상태 | 근거·비고 |
|---|---|---|
| 오프라인 시험(가짜 DB·가짜 AI, Mock STT·TTS) | 통과 | `pytest` 전체 |
| DB 모듈과 로그인 확인 흐름 | 합성 Auth·PostgREST 응답으로 시험 | `tests/test_auth_boundaries.py`, `tests/test_db*.py`. 외부 연결 없음 |
| 실제 Supabase 대상 시험 | 기본 비활성, 선택 실행 | `REPLICA_DB_LIVE_TEST=1`일 때 읽기, `REPLICA_DB_MUTATING_TEST=1`일 때 합성 계정 시험. 결과는 [DB 구조 및 검증 결과](../infra/supabase/README.md) |
| 로컬 서버 ↔ 실제 Supabase 수동 확인 | 개발자 수동 확인(자동 시험 아님) | 로컬에서 서버를 띄워 실제 토큰으로 `/personas` 조회까지 확인 |
| 로컬 통합(#171) | 직접 실행, 합성 기록 1건 | 로컬 개발 환경에서 로컬 Supabase와 학교 GPU AI 서버를 연결해 기록 확정부터 `POST /chat/text` 답변·인용 저장까지 확인, 웹 앱의 인용 근거 표시는 수동 확인. [결과](../experiments/results/2026-12-11-issue171-main-personalization-flow/README.md) |
| **미검증** | - | 운영 환경, Supabase Storage 정책, 서버 API를 거친 음성 대화(ElevenLabs는 클라이언트 단위 호출만 확인), 앱의 mp3 재생, 실기기 앱 연동, 여러 사용자 부하 |

## DB 모듈과 초기화

- [함수 인자·반환값·호출 예시](../docs/architecture/db-python-api.md), [통합 인계와 SQL 적용 순서](../docs/architecture/db-weekend-integration.md), [스키마·권한·검증 SQL](../infra/supabase/README.md).
- **DB 전제**: 연결할 Supabase 프로젝트에 적용 이력 `baseline_chat_schema` → `replica_db_redesign` → `weekend_db_integration`이 있어야 대화·대화방·대화 상대 API가 동작합니다. 기록·삭제·개인화 API는 이후 증분(`record_metadata.sql`, `infra/supabase/2026*.sql` 등)도 필요합니다. 이미 적용한 SQL은 재실행하지 않으며, 각 증분의 선행 조건과 적용 방법은 [`infra/supabase/README.md`](../infra/supabase/README.md)를 따릅니다.
- **선행 계약 문서**: 앱 ↔ 백엔드 `../contracts/app-backend/api-spec.md`, 백엔드 ↔ DB `../contracts/backend-db/api-spec.md`, 백엔드 ↔ AI `../contracts/backend-ai/api-spec.md`(초기 초안 `../contracts/baseline/`).
- DB 모듈은 표준 라이브러리를 사용합니다. FastAPI 서버·전체 테스트는 Python 3.12와 `requirements-dev.txt`가 필요합니다.
- 서버 시작 시 설정 팩토리를 만들고, 각 요청의 JWT를 `await database.for_user(access_token)`으로 확인합니다. 사용자 객체를 다른 요청과 공유하지 않습니다.
- DB 모듈 자체는 `.env`를 자동 탐색하지 않습니다. API의 `load_db_settings()`가 실행 폴더의 `.env`를 명시적으로 읽고 환경변수를 우선 적용합니다. DB만 사용할 때는 `Settings.from_env()` 또는 명시적 `Settings.from_env_file(path)`를 사용합니다.
- `.env.example`의 Supabase 항목은 기본적으로 주석입니다. 실제 프로젝트 값으로 채우고 주석을 해제해야 인증·DB API를 사용할 수 있습니다. 미설정 상태에서는 DB로 요청하지 않습니다.
- LLM은 `start_chat_stage(..., request_id=...)`에 쓴 ID를 성공·실패의 `finish_chat_stage`에도 전달합니다. 누락 시 충돌로 거부하며, ID 없이 시작한 기존 호출은 호환됩니다.
- PR 병합은 원격 DB를 초기화하지 않습니다. 기존 적용 이력을 확인하고 새 환경은 스키마 순서에 맞춰 초기화합니다. 이미 적용한 SQL은 재실행하지 않습니다. `guard_llm_request_id.sql`은 #63 실패 호출부 수정 반영 후 적용합니다.
- DB 테스트만 실행: `python -m unittest discover -s tests -p "test_db*.py" -v`. 전체 백엔드 테스트는 `pytest`이며 `PYTHONPATH=.:tests`는 필요하지 않습니다.
- 테스트는 저장소의 `contracts/`, `docs/`, `infra/supabase/`도 읽어 함수 계약·사용법·SQL 인자를 대조합니다. `backend/`만 복사한 환경에서는 전체 검사가 실행되지 않으며, 이 문서나 명세·SQL을 수정할 때도 백엔드 테스트를 실행해야 합니다.
- 실제 읽기 검사는 `REPLICA_DB_LIVE_TEST=1`일 때만, 합성 계정 생성·정리는 `REPLICA_DB_MUTATING_TEST=1`일 때만 실행합니다. 기본 테스트와 CI는 둘 다 비활성입니다. 쓰기 시험은 통합 인계 문서의 동의·정리 절차를 따릅니다.

## 말투 프로필 분석 작업자 (#137)

`PROFILE_JOB_TIMEOUT_SECONDS`를 지정하면 분석 요청을 접수합니다. 업로드 처리가 끝나거나 전사 초안을 확정하면 백엔드가 작업을 자동으로 접수합니다(#177). 지정하지 않으면 자동 접수와 수동 접수 모두 꺼집니다. 별도 프로세스가 `PYTHONPATH=../ai/src python -m app.workers.run_personalization`으로 큐를 한 번 확인합니다. 동시에 여러 요청을 보내지 않도록 작업자를 직렬로 실행합니다.

작업자는 `PROFILE_SERVER_URL`(루프백), `PROFILE_SERVER_TOKEN`, `PROFILE_TOKENIZER_DIR`, `PROFILE_REQUEST_TIMEOUT_SECONDS`, 승인된 로컬 색인 모델 설정 및 Supabase 서비스 설정을 사용합니다. HTTP 대기 시간은 `PROFILE_WORKER_LEASE_SECONDS`보다 짧아야 합니다. `PROFILE_MAX_CALLS`는 작업당 발송 상한입니다. 작업자 토크나이저는 AI 서버에 설정한 모델 스냅샷과 같아야 합니다. 답변용 `LLM_SERVER_URL`과 별개입니다.

작업자는 분석과 병합 각각에서 요청 ID가 일치하는 `500 INFERENCE_FAILED`만 최대 20%까지 건너뜁니다. 분석에 실패한 발화는 제외하고, 병합에 실패하면 왼쪽 결과만 유지합니다. 작업 상태에는 제외한 발화 ID와 고정 실패 라벨을 남기며, AI 오류 원문은 저장하지 않습니다.
