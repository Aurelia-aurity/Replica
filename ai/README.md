# AI

Replica의 AI 서버 코드로, 학교 GPU에서 실행할 LLM 추론(대화 답변 생성, 말투 프로필 분석·병합)과 기록 인코딩·검색(RAG) 같은 개인화 코드를 관리합니다.

담당: 김태환(AI 개발·통신)

## 한눈에 보기

| 구성 | 설명 |
| --- | --- |
| [`src/server.py`](src/server.py) | 추론 HTTP 서버(`--mode baseline`·`persona`·`profile-awq`) |
| [`src/persona_adapter.py`](src/persona_adapter.py) | 근거·프로필·가드를 더한 페르소나 답변 생성(`Qwen/Qwen3-8B`) |
| [`src/profile_awq.py`](src/profile_awq.py) | 말투 프로필 분석·병합 서빙(`Qwen/Qwen3-32B-AWQ`) |
| [`src/rag/`](src/rag/) | 검색 v2 근거 선택 |
| [`src/record_encoding.py`](src/record_encoding.py) | 오프라인 기록 인코딩·청킹 |
| [`tests/`](tests/) | GPU 없이 실행하는 단위·로컬 HTTP 테스트 |
| [`configs/`](configs/) | 공유 가능한 모델·추론 설정 |

## 빠르게 실행·확인

저장소 루트에서 실행합니다.

```bash
python3 -m unittest discover -s ai/tests -v
python3 ai/src/server.py --help
python3 -B ai/scripts/local_persona_transport.py
```

## 문서 안내

- [Startup warmup and timing (#96)](#startup-warmup-and-timing-96)
- [오프라인 baseline (#13)](#오프라인-baseline-13)
- [개인화 API (#78)](#개인화-api-78)
- [학교 GPU baseline HTTP API (#43)](#학교-gpu-baseline-http-api-43)
- [E4 프로필 서빙 (#137)](#e4-프로필-서빙-137)
- 호출 계약: [`contracts/backend-ai/api-spec.md`](../contracts/backend-ai/api-spec.md), [검토 상태](../contracts/backend-ai/review-status.md)
- 비교·평가 실험: [`experiments/README.md`](../experiments/README.md)

---

서버는 `src/server.py`입니다. 대화 답변은 `--mode persona`의 `Qwen/Qwen3-8B`, 말투 프로필 분석·병합은 `--mode profile-awq`의 `Qwen/Qwen3-32B-AWQ`로 실행합니다(아래 [개인화 API (#78)](#개인화-api-78), [E4 프로필 서빙 (#137)](#e4-프로필-서빙-137) 절). 전체 테스트는 저장소 루트에서 `python3 -m unittest discover -s ai/tests -v`로 실행합니다.

- `src/`: 추론·말투 프로필·RAG 등 서비스 코드
- `tests/`: AI 코드 테스트
- `configs/`: 공유 가능한 모델·추론·개인화 설정
- `.env.example`: 비밀 값이 없는 설정 예시

### Startup warmup and timing (#96)

Startup always runs three fixed synthetic generations before publishing readiness.
There is no warmup CLI flag or opt-out: #96 requires warmup before `/readyz`
returns 200. Baseline mode repeats `Reply with one short greeting.` three times;
persona mode uses synthetic evidence counts 0, 3 and 10, in that order. Each call
has an empty history and a 160-token output budget. All outputs must pass validation.
Load, prepare, generation or validation failure keeps `/readyz` at 503 and logs
only the failed stage, without retries. `/healthz` remains available. Warmup
does not reserve the client slot or emit client-request timing. The constructor's
injected engine remains an already-ready seam for local doubles.

The existing `baseline.http` logger additionally emits JSON records:

- `startup_timing`: `stage` (`load`, `warmup`, `ready`), `status`
  (`begin`, `complete`, `failed`) and `elapsed_ns` from loader entry.
- `request_timing`: `attempt_id` joins one HTTP attempt, including a response
  timeout and later worker completion. Validated `request_id` is included once
  parsed. `stage` is `receipt`, `body_read`, `parse`, `prepare_tokenize`,
  `admission_lock`, `worker_handoff`, `generate` or `response_write`.
  `start_ns` and `end_ns` are offsets from handler entry on one local monotonic
  clock. `status`, `write_ok`, `input_tokens` and `output_tokens` are populated
  where observed, otherwise null. Early rejections have partial spans.

`prepare_tokenize` combines preparation and tokenization; it does not isolate
tokenizer cost. `admission_lock` measures mutex acquisition, not queueing;
`queue_present=false` and `queue_wait_ms=null`. `generate` includes adapter checks
and CUDA drain, rather than an isolated model call. A 504 response does not
release the active slot; its worker emits a separate terminal `generate` record.
`write_ok` reports the server's socket write outcome, not client receipt.
### 첫 토큰과 세부 구간

`generate`의 최종 로그는 Transformers 4.57.1 streamer가 CPU에서 관측한 첫 생성 토큰 시각을 `first_generated_token_ns`로 기록합니다. 값은 요청 시작 기준 monotonic 오프셋이며 `first_token_ms`는 같은 값을 ms로 나타냅니다. `model_first_token_ms`는 `model_generate_start_ns`부터 첫 관측까지의 시간입니다. `model_generate_end_ns`도 같은 요청 기준입니다. 토큰이 없으면 시각은 null이고 `ttft_available=false`입니다. 생성이 진행 중이면 `ttft_reason="awaiting_first_token"`, 토큰 없이 끝났으면 `no_generated_token`, 관측자가 시작하지 않았으면 `observer_not_started`로 구분합니다.

첫 생성 토큰에는 강제 JSON 접두사도 포함됩니다. `forced_prefix_tokens`는 접두사 토큰 수이며 `first_unforced_token_ns`는 그 뒤 첫 토큰의 관측 시각입니다. 접두사 뒤 토큰이 없으면 null입니다. 이 위치가 따옴표나 공백일 수도 있으므로 첫 유용한 답변 토큰으로 해석하지 않습니다. HTTP 첫 바이트나 GPU kernel 완료 시각도 측정하지 않습니다.

기존 `prepare_tokenize`와 `generate`를 유지하면서 `persona_prompt_assembly`, `prompt_assembly`, `template_tokenize`, `prefix_encode`, `input_setup`, `model_generate_call`, `output_decode`, `cuda_drain`, `adapter_parse_guard`, `success_body`를 해당 호출 경계에서 기록합니다. baseline에는 persona 전용 구간이 없습니다. 이력을 줄여 다시 준비하면 `prompt_assembly`와 `template_tokenize`가 시도마다 반복됩니다. `template_tokenize`에는 chat template과 토큰화가 함께 들어가며 `model_generate_call`은 framework의 host 경과 시간입니다. 구간 밖의 분기·기록 비용이 남으므로 세부 구간 합이 바깥 구간과 같다고 주장하지 않습니다. 중첩 구간도 더하지 않습니다.

streamer는 첫 prompt callback을 제외하고 토큰 ID나 본문을 저장하지 않습니다. 첫 토큰과 접두사 뒤 첫 토큰에서만 시계를 읽고 이후 callback은 즉시 반환합니다. Transformers 자체는 prompt와 각 생성 토큰에 `.cpu()`를 수행하므로 전송과 Python callback 비용이 추가됩니다. 실제 GPU 지연과 TTFT는 job 55817에서 측정했으며 결과는 `experiments/results/2026-11-14-issue96-warmup-timing/README.md`에 정리했습니다. 로그 기록 비용도 포함해 job 55389와 비교한 출력 동일성과 계측 오버헤드는 별도 확인이 필요합니다. 로컬 doubles 검증은 이 수치를 대신하지 않습니다. warmup은 기존 세 번의 생성·검증을 그대로 수행하며 새 TTFT 관측은 외부 요청에만 연결합니다. 프롬프트·프로필·근거·답변·헤더·토큰 ID는 로그에 남기지 않습니다.

Local event-controlled tests use the existing command
`python3 -B -m unittest discover -s ai/tests -v`. The doubled measurement
skeleton is documented in
[`experiments/warmup_timing/README.md`](../experiments/warmup_timing/README.md).
No new GPU measurements or voice end-to-end results are claimed.

### 페르소나 가드 (`ai/src/persona_guard.py`)

`PersonaIdentity`, `check_reply`, `GuardResult`를 제공하는 표준 라이브러리 기반 모듈과 추가형 프롬프트 규칙 템플릿 `PERSONA_RULES`입니다. 개인화 경로에는 아래 축소 모드로 적용하며 baseline에는 적용하지 않습니다. 실제 모델 품질 영향은 아직 검증하지 않았습니다. 자세한 동작, 검증 결과와 한계는 [`experiments/persona_guard/README.md`](../experiments/persona_guard/README.md)를 참고하세요.

### 프로필 분석 입력 계획 (`ai/src/profile_planning.py`)

이 모듈은 서비스와 분리된 순수 로컬 커널입니다. 공개 함수 `plan_leaves`와 `validate_coverage`는 호출자가 제공하는 불변 `Corpus`와 `Binding`, 명시적 `Limits`를 사용합니다. `plan_leaves`에는 실제 런타임에서 고정된 전체 렌더링 프롬프트의 토큰 수를 세는 콜백을 전달해야 합니다. 커널은 tokenizer를 내장하지 않으며 프롬프트 일부만 세거나 토큰 수를 추정하지 않습니다.

입력 문자열을 정규화하거나 일부를 버리지 않습니다. 원문을 Unicode 코드포인트 범위로 분할하며, `validate_coverage`는 원본과 각 요청의 식별자·순서·범위·텍스트가 정확히 일치하는지 독립적으로 확인합니다. 탐색 예산을 다 쓰면 `PlanningError("search_budget")`를, 주어진 제한으로 분할할 수 없으면 `PlanningError("infeasible")` 예외를 발생시킵니다.

발화가 여러 개면 원래 발화 경계에서 너비 우선 탐색을 먼저 합니다. 이 경계에서 leaf 수·토큰 수·본문 크기·구조 제한을 모두 만족하는 분할을 찾지 못하면 모든 코드포인트 경계를 대상으로 다시 탐색합니다. 두 탐색은 하나의 `candidates` 예산을 공유합니다. 발화 경계를 보존하는 해를 우선하므로 모든 코드포인트 분할 중 최소 leaf 수는 보장하지 않습니다. 토큰 수의 단조성을 가정하지 않으며 각 후보의 전체 렌더링 프롬프트를 콜백으로 셉니다. 원문의 정확한 범위와 독립적인 `validate_coverage` 검사는 그대로 유지합니다. 발화 경계에서 해를 찾으면 코드포인트 탐색을 생략하지만 최악의 경우에는 전수 탐색 비용이 남습니다. 예산 소진은 `search_budget`이며 전체 탐색을 마쳐도 분할할 수 없을 때만 `infeasible`입니다.

이 모듈에는 analyze/merge 경로, 운영 tokenizer, 모델 추론, 스냅샷 영속화 또는 서비스 연동이 없습니다. 집중 테스트는 저장소 루트에서 실행합니다.

```bash
python3 -m unittest discover -s ai/tests -p 'test_profile_planning*.py' -v
```

### 로컬 profile analyze/merge 노드 (`ai/src/server.py`)

서버 기본 설정은 baseline 전용입니다. 로컬 profile 경로를 켜려면 시작할 때 `--enable-profile-analysis`와 `--profile-output-tokens N`을 함께 지정해야 하며 `N`은 양의 정수입니다. 운영 기본값이나 합의된 예산은 없습니다. 둘 중 하나만 주면 시작에 실패합니다. 서버는 계속 `127.0.0.1`에만 바인딩하고, 활성화하면 `POST /v1/persona-profiles/analyze`와 `POST /v1/persona-profiles/merge`를 제공합니다.

두 경로는 고정 task와 `render_messages` 직렬화를 씁니다. 준비와 실행은 이미 적재한 runtime의 실제 chat template과 tokenizer로 전체 입력을 세고 출력 예약량을 더해 context 한도를 확인합니다. 입력이나 출력 profile을 자르지 않습니다. baseline과 같은 runtime 및 전역 동시 실행 1개 슬롯을 공유합니다.

profile 응답은 엄격한 JSON 형식과 성공 종료 사유 `stop`이 모두 필요합니다. 파싱 가능한 내용이어도 `length` 종료는 거부됩니다. baseline 답변의 기존 `stop`·`length` 동작은 바뀌지 않습니다. 실패는 고정된 안전 오류로 반환하며 자동 재시도·출력 보정·fallback은 없습니다. DB 게시도 수행하지 않습니다.

실제 GPU/model 실행, 운영 tokenizer의 배포 적합성, 추출 품질, DB 스냅샷·현재 시도·게시와 앱 서비스 연동을 검증한 결과는 없습니다. profile 집중 검사는 저장소 루트에서 실행할 수 있습니다.

```bash
python3 -m unittest discover -s ai/tests -p 'test_profile_*.py' -v
```

### 오프라인 인코딩·무손실 청킹 (`ai/src/record_encoding.py`)

`SourceRecord`와 `SourceUnit`은 호출자가 제공하는 ID, 버전, 기록 종류, 원문 단위와 역할·화자·날짜·발화 순서를 받습니다. 이 모듈은 DB에서 자료를 읽거나 ID를 발급하지 않으므로 입력 정보가 DB의 현재 신원이나 권한을 증명하지 않습니다.

`LocalEncoder.encode_records`는 `ChunkDraft`와 벡터를 반환하고 `LocalEncoder.encode_queries`는 질의 벡터를 만듭니다. 저장·검색·게시 기능은 없습니다. 원문 일부를 버리거나 정규화하지 않으며 Unicode 코드포인트 기준 `[start,end)` 구간으로 보존합니다. `rendered()`는 날짜·화자·역할 머리말과 각 원문 구간을 인코더 입력으로 직렬화하고 구간 사이에 줄바꿈을 넣습니다. 원문과 구간 정보는 그대로 유지됩니다.

`ai/configs/encoding-candidate.json`은 CPU 전용 오프라인 후보입니다. `nlpai-lab/KURE-v1`과 의도한 `intended_revision` `8b418a58414668e75532ed045c22d9ca018ae2b2`, 1024차원, 완전한 입력 512개 토큰, 접두어 없음, L2 정규화 float32를 지정합니다. 이는 운영 임베딩 모델 채택이나 인덱스 준비를 뜻하지 않습니다. 명시적으로 전달된 로컬 모델 디렉터리만 읽으며 다운로드·네트워크 접근·자동 대체를 하지 않습니다. 선택 의존성과 버전은 `ai/requirements-encoding.txt`에 적혀 있고 자동 설치되지 않습니다.

기존 Python 3.12.15 CPU 환경에서 실제 로컬 모델을 실행했습니다. 설치된 sentence-transformers 5.1.2, transformers 4.57.1, torch 2.7.1, numpy 2.2.6을 사용했습니다. 합성 문서·질의 입력에서 유한하고 정규화된 벡터, 반복 질의의 일치, 원문 구간 복원, 긴 입력의 한도 내 분할, 초과 질의 거부와 네트워크 연결 없음이 확인됐습니다. 실행한 로컬 디렉터리의 필수 런타임 파일 9개는 지정 공개 버전의 파일 해시와 대조해 일치했습니다. 여기에는 2.27 GB `model.safetensors` 가중치 파일도 포함됩니다. 그래도 반환 provenance는 `actual_revision=None`, `identity_status=unverified_local_directory`로 남으므로 일반적인 디렉터리 신원 검증이나 전체 저장소 검증으로 볼 수 없습니다. 검색 품질·임계값·용량·DB 연동도 확인하지 않았습니다.

백엔드 검색과 향후 E4 색인 작업은 같은 `LocalEncoder`를 사용합니다. [백엔드 설정](../backend/README.md)의 승인 목록과 로컬 파일을 대조한 뒤에만 리비전을 확인된 값으로 반환합니다. `LocalEncoder`를 직접 호출할 때의 미검증 출처 표시는 그대로입니다. GPU 생성 서버에는 임베딩 요청을 보내지 않습니다.

집중 단위 검사는 저장소 루트에서 실행합니다.

```bash
PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s ai/tests -p 'test_record_encoding.py' -v
```

## 오프라인 baseline (#13)

`src/baseline.py`는 학교 Slurm GPU 작업 셸에서 로컬 모델을 BF16으로 실행하는 CLI입니다. 기존 GPU 실행 기록은 Qwen2.5-7B-Instruct 기준이며, #43 HTTP 서버는 아래 별도 절에서 다룹니다. 개인화는 아래 [개인화 API (#78)](#개인화-api-78) 절에서 다룹니다. 모델 가중치, 체크포인트, 개인 기록, 로컬 검색 색인은 커밋하지 않습니다. 비교·평가는 `experiments/`, 호출 계약은 `contracts/`에서 관리합니다.

### 확인된 환경과 검증 상태

2026-10-09 사용자가 GPU-NODE-A에서 제공한 패키지 메타데이터:

| 항목 | 값 |
| --- | --- |
| Python | 3.12.7 |
| PyTorch | 2.7.1+cu118 |
| Transformers | 4.57.1 |
| Accelerate | 1.15.0 |
| Safetensors | 0.8.0 |

이전 사용자 실행에서 RTX A6000 48 GB, driver 525.105.17, CUDA 연산과 BF16 단일 질문 응답을 확인했습니다. 그 실행은 이번 CLI의 검증을 대신하지 않습니다. `nvidia-smi`의 CUDA 12.0 표시는 driver 지원 정보입니다.

- GPU 없는 mock 검사는 로딩 옵션·배치·입력·오류 처리 계약을 확인합니다.
- 새 CLI의 실제 GPU 실행: 2026-10-09 사용자 제공 GPU-NODE-A 로그에서 checkpoint 4/4 로딩과 응답 생성을 확인했습니다. 문서 작성자가 서버에서 직접 실행한 결과는 아닙니다. 종료 코드는 별도로 전달받지 않았습니다.
- 모델 다운로드 revision: `a09a35458c702b33eeacc393d103063234e8bc28`. 2026-10-09 사용자 제공 LOGIN-NODE-A 출력에서 다운로드 메타데이터(`download/*.metadata`)의 첫 줄을 대조해 이 SHA 한 개만 확인했습니다. 해당 메타데이터의 revision 일치 근거이며 모델 파일의 해시·무결성 검사 결과는 아닙니다.
- `requirements.txt`는 관측한 직접 의존성을 고정합니다. `requirements-observed.txt`에는 2026-10-09 사용자가 GPU-NODE-A에서 전달한 전체 설치 목록 40개를 기록했습니다. pip·setuptools와 전이 의존성도 포함한 관측 스냅샷이며, wheel hash를 검증한 lock 또는 새 환경에서 재설치를 검증한 결과는 아닙니다.

### 환경 준비

로그인 노드에서 파일을 다운로드하고 GPU 노드에서 오프라인 설치합니다. 기존 GPU venv가 참조하는 interpreter는 로그인 노드에 없어 `No such file or directory`가 발생할 수 있습니다. 활성화 prompt만 믿지 말고 GPU 노드에서 venv 실행 파일을 직접 사용하세요. 로그인 노드 다운로드 venv와 GPU 실행 venv는 별개입니다.

로그인 노드에서 저장소 루트의 requirements를 사용해 Python 3.12 wheel을 준비합니다. 기존 wheel이 있으면 재사용합니다. 학교 환경의 외부 HTTPS 접근이 허용되는 경우에만 실행합니다.

```bash
~/replica-download-venv/bin/python -m pip download -r ai/requirements.txt \
  --extra-index-url https://download.pytorch.org/whl/cu118 \
  --find-links="$HOME/replica-wheels-py312" \
  --dest "$HOME/replica-wheels-py312" \
  --python-version 3.12 --implementation cp --abi cp312 \
  --platform manylinux_2_28_x86_64 --platform manylinux_2_27_x86_64 \
  --platform manylinux2014_x86_64 --platform manylinux1_x86_64 \
  --platform linux_x86_64 --only-binary=:all:
```

모델도 로그인 노드에서 공식 Hub의 특정 revision으로 먼저 받아 shared home에 둡니다. 이미 다운로드한 모델은 재다운로드하지 않고 기존 revision 메타데이터부터 확인합니다. 모델 다운로드는 CLI 실행과 분리됩니다.

GPU 할당 예시입니다. GPU-NODE-A 가용성은 현재 상태를 확인해야 합니다.

```bash
srun --gres=gpu:1 -p GPU-PARTITION-A --nodelist=GPU-NODE-A --job-name=replica-llm --time=00:30:00 --pty bash
hostname
nvidia-smi
~/replica-llm-venv/bin/python -m pip install --no-index \
  --find-links="$HOME/replica-wheels-py312" -r ai/requirements.txt
~/replica-llm-venv/bin/python -m pip check
```

### 실행

현재 기본 설정을 사용하는 실행 예시입니다. `REPLICA_MODEL_PATH`에는 운영자가 준비한 Qwen3-8B 로컬 스냅샷을 지정합니다. 실행 문법만 보여 주며 새 GPU 실행 결과는 아닙니다. 저장소 파일을 학교 shared home에 먼저 복사해야 합니다. 자동 SSH 접속·업로드는 이 코드에 없습니다.

```bash
export REPLICA_MODEL_PATH="$HOME/replica-models/Qwen3-8B"
printf '%s\n' '발표 준비로 긴장하는 대학생에게 세 문장으로 조언해줘.' | \
  ~/replica-llm-venv/bin/python ai/src/baseline.py
```

다음은 Qwen2.5-7B-Instruct를 사용한 2026-10-09 과거 실행 명령입니다. 현재 기본 설정을 검증한 명령은 아닙니다.

```bash
printf '%s\n' '발표 준비로 긴장하는 대학생에게 세 문장으로 조언해줘.' | \
  ~/replica-llm-venv/bin/python ai/src/baseline.py \
  --model-path "$HOME/replica-models/Qwen2.5-7B-Instruct"
```

질문은 stdin으로 받습니다. 위 예시는 합성 질문이며 개인 원문을 shell history에 남기지 마세요. `REPLICA_MODEL_PATH`로 경로를 지정할 수도 있습니다. system prompt와 기본 출력 토큰 제한은 `configs/baseline.json`, 일회성 제한은 `--max-new-tokens`(1~1024)입니다. 설정의 model_id는 참고 정보이며 Hub 다운로드 경로로 사용하지 않습니다.

현재 system prompt는 #55 프롬프트 실험의 개선안(`guarded`)이며 최종 프롬프트가 아닙니다. 기록에 없는 전제·감정을 받아들이지 않도록 지시를 더했고, 실험 결과와 알려진 부작용은 `experiments/results/2026-10-22-issue55-prompt-experiment/README.md`에 있습니다. #33·#36·#37 평가는 기존 프롬프트(`한국어로 간결하고 자연스럽게 답하세요.`)로 고정되어 있어 이 설정을 바꿔도 그 결과는 달라지지 않습니다.

CLI는 Python 3.12 가상환경·Slurm 작업 환경 표시·CUDA 접근·네이티브 BF16을 확인합니다. 환경변수 표시는 스케줄러 권한의 인증 수단은 아니며 실제 할당은 Slurm이 관리합니다. CUDA의 논리 장치 0을 사용하고 CPU fallback/offload를 허용하지 않습니다. 모든 로더는 로컬 파일만 사용합니다. 입력+출력 길이가 모델 context를 넘으면 실패합니다.

성공 시 응답만 stdout에 출력하며, 실패 시 고정 오류 코드와 안전한 안내를 stderr에 출력하고 1로 종료합니다. 원본 예외·traceback·질문·개인 경로를 오류에 출력하지 않습니다. API 공개와 AWS 연결은 #14의 학교 허용 조건 확인 후 별도 진행합니다.

### GPU 없는 검사와 실제 GPU 증거

```bash
python3 -m unittest discover -s ai/tests -v
```

mock 검사는 GPU·모델·네트워크 없이 실행합니다. 실제 검증에서는 GPU 작업 셸에서 새 CLI를 실행하고 명령·합성 질문·출력·종료 코드, GPU·dtype 및 패키지 정보를 기록합니다. 이전 수동 실행은 세 문장 요구를 완전히 지키지 못했지만, 2026-10-09 새 CLI 실행에서는 아래 세 문장 응답을 얻었습니다.

```text
첫째, 깊게 숨을 들이쉬고 천천히 내쉬며 마음을calm해보세요. 둘째, 준비된 내용을 다시 한 번 확인하고 자신감을 가져보세요. 셋째, 질문이 있으면 적극적으로 받아들이는 자세를 유지하세요.
```

질문과 실행 명령은 위 실행 예시를 사용했습니다. 모델 로딩부터 응답까지 도달했으므로 CLI의 Slurm·CUDA·네이티브 BF16·GPU 배치 검사를 통과한 경로입니다. 로그에는 별도의 dtype 출력이나 종료 코드가 없으며, 정확한 GPU 모델은 앞서 제공된 환경 정보에 근거합니다. `마음을calm해보세요`라는 혼합 표현은 품질 한계로 남깁니다. checkpoint 로딩 표시의 약 3초는 전체 응답 지연 측정값이 아닙니다. 품질·성능 평가는 후속 작업입니다.

실제 설치 목록은 GPU venv의 `python -m pip list --format=freeze` 출력으로 수집해 `requirements-observed.txt`에 기록했습니다. 모델 revision도 기존 다운로드 metadata와 대조했습니다. 모델이나 개인 기록 파일은 결과 문서에 첨부하지 않습니다. 새 CLI의 GPU 응답, 설치 버전, 모델 revision까지 실행 근거를 확보했습니다. 별도 실행 종료 코드는 수집하지 않았고, 깨끗한 환경에서의 재설치는 검증하지 않았습니다.

공식 참고: [Transformers 오프라인 설치](https://huggingface.co/docs/transformers/v4.57.1/installation), [모델 카드](https://huggingface.co/Qwen/Qwen2.5-7B-Instruct).

## 개인화 API (#78)

`ai/src/server.py`는 한 번 로드한 모델과 추론 슬롯을 공유하며 CLI `--mode persona` 지정 시 `POST /v1/baseline/generate`와 `POST /v1/persona/generate` 두 경로를 모두 활성화합니다. 기본값 `--mode baseline`은 개인화 요청에 `503 MODEL_NOT_READY`를 반환합니다. `ai/src/persona_adapter.py`의 `PersonaInference`는 호출자가 #59 검색 v2로 선택·복원한 근거를 받아 r1 핵심 프롬프트에 프로필·이력·#70 가드·JSON 출력 규칙을 더합니다. GPU 서버는 검색을 다시 수행하지 않으며 실험용 r1과 바이트 단위로 같지는 않습니다. 모델 ID와 리비전은 설정 및 `REPLICA_MODEL_ID`, `REPLICA_MODEL_REVISION`으로 바꿀 수 있습니다. 시험 기준인 Qwen3-8B는 최종 서비스 모델이 아닙니다.

### 출력과 가드 정책 (PROPOSAL)

아래 기본값은 #78 구현 때 **PROPOSAL**로 정한 값입니다. 백엔드·AI 호출 명세의 담당자 검토·합의 상태는 [`contracts/backend-ai/review-status.md`](../contracts/backend-ai/review-status.md)에서 확인합니다.

- 모델은 한 번의 호출에서 `{"message":"...","evidence_used":[1]}` JSON을 출력합니다. 서버는 1부터 시작하는 인용 번호를 입력 근거의 `chunk_id` UUID로 변환합니다. 빈 목록도 허용합니다. 깨진 JSON, 필드 불일치, 범위 밖·중복·비정수 번호는 복구나 baseline 재호출 없이 `500 INFERENCE_FAILED`로 처리합니다. 반환된 ID는 모델이 선언한 출처이며 사실성을 증명하지 않습니다.
- `max_new_tokens`는 기존과 같은 총 `1..1024` 예산이며 JSON 구문과 인용 번호도 포함합니다. 짧은 예산에서 JSON이 잘리면 500이 될 수 있습니다. 예산을 늘리거나 자동 재생성하지 않습니다.
- 축소 가드는 `persona.display_name`만 이름·관계 두 별칭 범주에 넣습니다. `provider_address`는 자기 별칭으로 사용하지 않습니다. `style_profile.content.speech_style.tone`이 `반말`, `다정한 반말`, `해요체`, `하게체` 중 정확히 한 값일 때만 그 말높임을 가드 치환에 사용합니다. 빈 값·혼합·미지원 값은 추측 없이 `해요체`로 대체합니다. 이 대체값은 가드 치환문에만 적용하며 생성 프롬프트에는 받은 프로필을 그대로 전달합니다.
- 가드가 답변을 치환하면 `evidence_used=[]`로 비우고 원래 생성의 `finish_reason`을 유지합니다. 개인화 실패나 결과 불명 뒤 baseline을 자동 호출하지 않습니다. baseline은 별도 모드·경로로 명시적으로 선택합니다.

### 실행과 검증

운영 안내: 개인화 요청을 처리하려면 서버를 `--mode persona` 옵션으로 기동해야 하며 기본 `baseline` 모드에서는 모델 준비 전 상태와 동일한 `503 MODEL_NOT_READY` 응답이 반환되므로 운영자는 반드시 서버 기동 모드를 확인해야 합니다.

기존 Python 3.12 GPU 환경과 로컬 모델 스냅샷을 사용합니다. 기본 설정에는 과거 모델 라벨이 있으므로 Qwen3-8B 시험에서는 식별자를 명시합니다.

```bash
REPLICA_MODEL_ID=Qwen/Qwen3-8B python ai/src/server.py \
  --port 18078 --mode persona --model-path "$REPLICA_MODEL_PATH"
python ai/scripts/smoke_persona.py --help
```

가짜 엔진과 실제 로컬 HTTP로 생성·계약·인용·축소 가드를 검사합니다.

2026-11-05 교내 `GPU-PARTITION-A`/`GPU-NODE-A` GPU 환경(Slurm 작업 `35892`)에서 합성 입력만으로 `ai/scripts/smoke_persona.py`를 실행해 10개 검증 항목을 모두 통과했습니다(`COMPLETED`, 종료 코드 `0:0`, 56초). 이번 실행으로 실모델 준비 상태, 근거 유무 및 대화 이력 조건별 페르소나 정상 응답, 인용 번호의 입력 청크 UUID 매핑, 명시적으로 선택된 baseline 경로와 1토큰 깨진 JSON 유도 시의 안전한 `500` 반환을 확인했습니다. 또한 제어된 첫 실제 CUDA forward 계측을 통해 클라이언트 연결 해제나 `504` 타임아웃 발생 시에도 실제 생성이 끝날 때까지 전역 `request_id`와 슬롯이 조기 해제되지 않고 유지됨을 검증했습니다(`409`/`429`). 다만 이는 제어된 계측 결과일 뿐 일반 요청 겹침 성능이나 즉시 GPU 연산 취소의 증명은 아닙니다. 아울러 실제 임베딩·인덱스·DB 연동 및 최신성, 실모델 응답에 대한 #70 가드 치환 발동과 의미적 근거 충실도·품질, 운영 인증, AWS·앱 E2E 검증은 이번 범위에 포함되지 않습니다.

임베딩 실행 위치와 인덱스·메타데이터 및 백엔드 호출 전환은 담당자 합의가 남아 있고, 이 구현만으로 #78 전체 완료를 뜻하지 않습니다.

## 학교 GPU baseline HTTP API (#43)

### Local synthetic persona transport checks (#44)

```bash
python3 -B ai/scripts/local_persona_transport.py
```

This stdlib-only harness starts and stops its own loopback HTTP server with
tokenizer, model and CUDA doubles. It checks three synthetic persona calls
(evidence, no evidence, history), response/profile IDs, evidence subsets and the
model label. Each case sends once. It is not production backend integration or
school-GPU verification. The server uses a single fixed `Authorization: Bearer`
token when `REPLICA_SERVICE_TOKEN` is set. If the variable is unset, `server.py`
rejects every generation and analysis call; an empty or whitespace-only setting
prevents startup. Missing, malformed or mismatched credentials return
`401 SERVICE_UNAUTHENTICATED`. `/readyz` and `/healthz` do not require
authentication. `test_persona_call_auth.py` and `test_persona_call_faults.py`
cover auth ordering, private logs, shared slots and disconnect/504 recovery.

`src/server.py`는 표준 라이브러리 `ThreadingHTTPServer`로 `POST /v1/baseline/generate`를 제공합니다. `src/inference.py`가 이력 축소와 생성을 맡으며 CLI의 환경 검사·로더를 재사용합니다. 새 런타임 의존성은 없습니다.

계약의 기준 소스는 병합된 `contracts/baseline` 및 `contracts/backend-ai/api-spec.md`의 섹션 1입니다. HTTP 테스트는 병합된 정식 예제를 사용하며 기존에 복사해 두었던 픽스처는 과거 기록용으로만 유지됩니다.

**과거 실행 기록:** 2026-10-25 학교 GPU-NODE-A에서 Qwen3-8B로 실모델 smoke를 1회 실행해 9개 항목을 모두 통과했습니다(Slurm 작업 23586, `--context-limit 4096`). 모델 준비까지 약 200초, 첫 요청 11.1초, 이후 요청 0.3~4.5초였습니다. 서비스 인증·추론 마감·외부 연결·운영 문맥 한도·장시간 운영은 검증하지 않았습니다. 이 기록은 아래 설정이나 현재 배포의 검증 결과가 아닙니다. 로컬에서는 GPU 없는 실제 loopback HTTP 테스트, Slurm 스크립트 구문 검사와 CLI 도움말을 확인합니다.

### 모델·요청·수락 규칙

- 베이스라인 API의 서비스 모델은 2026-11-10 결정에 따라 Qwen/Qwen3-8B입니다. `ai/configs/baseline.json`의 기본 `model_id`도 Qwen/Qwen3-8B입니다. `REPLICA_MODEL_ID`로 모델 ID를, 선택 설정인 `model_revision`은 `REPLICA_MODEL_REVISION`으로 바꿀 수 있습니다. 가중치는 `--model-path` 또는 `REPLICA_MODEL_PATH`가 지정한 로컬 디렉터리에서 불러옵니다. `model_revision`은 로더에 전달되지만 로컬 스냅샷을 선택하거나 검증하지 않습니다. 기본 revision은 설정하지 않습니다.
- Qwen3-8B 평가에 사용한 것으로 저장소에 기록된 snapshot revision은 `b968826d9c46dd6066d109eabc6255188de91218`입니다(`experiments/model77/profiles.json`). 이는 새 Hub 확인이나 배포 가중치 검증 결과가 아닙니다. 실제 로컬 스냅샷의 경로와 revision은 별도로 확인해야 합니다. 이전 CLI 실측은 2026-10-09 Qwen2.5-7B-Instruct 실행입니다. 당시 다운로드 revision은 `a09a35458c702b33eeacc393d103063234e8bc28`이며 다운로드 metadata와 대조한 값이지 모델 파일의 무결성 검사 결과는 아닙니다. GPU 로그에서 checkpoint 4/4 로딩과 응답 생성을 확인했지만 종료 코드는 별도로 전달받지 않았습니다. 이 기록은 현재 Qwen3 설정의 검증 결과가 아닙니다.
- 다음 배포 확인 절차는 #93의 persona 모드와 실제 backend 연동이 포함된 경우에만 적용합니다. 기준 커밋 `45e4f518`은 baseline 전용이므로 이 브랜치에서는 `--mode persona`를 실행할 수 없고 성공 응답에도 `model_name`이 없습니다. 아래 명령과 응답 확인은 이 브랜치에서 실행할 수 있는 절차가 아닙니다.

  배포 전 GPU의 `REPLICA_MODEL_ID`와 backend의 `LLM_MODEL_NAME`을 `Qwen/Qwen3-8B`로 맞추기로 담당자 간 확인해야 합니다. 평가 설정에서 확인한 revision은 기본값에 고정하지 않습니다. `REPLICA_MODEL_PATH`가 가리키는 실제 로컬 snapshot을 확인하고, 기존 다운로드 metadata를 대조해 revision을 별도로 기록합니다.

  ```bash
  export REPLICA_MODEL_ID='Qwen/Qwen3-8B'
  export REPLICA_MODEL_REVISION='b968826d9c46dd6066d109eabc6255188de91218'
  export REPLICA_MODEL_PATH="$HOME/replica-models/Qwen3-8B"
  # 실제 backend 배포 설정에서 LLM_MODEL_NAME='Qwen/Qwen3-8B'로 맞춥니다.
  python3 ai/src/server.py --mode persona --port 18043
  ```

  이 절차는 아직 수행하지 않았습니다. 통합 배포에서는 준비 상태가 된 뒤 `/readyz`를 확인하고 허용된 합성 persona 요청을 보냅니다. 응답의 `model_name`이 설정한 모델 ID와 정확히 일치하는지도 확인합니다. 응답에는 revision이 없으므로 로컬 스냅샷에서 따로 검증해야 합니다. backend의 모델 불일치 경고는 해당 배포에 실제 구현된 내용을 확인해 점검합니다. 이 기준 브랜치에서 경고의 이름이나 구현을 전제하지 않습니다. 담당자 합의와 실 GPU/backend 배포 검증은 완료되지 않았습니다. 자동 재시도나 fallback은 없습니다.
- 기본 응답 HTTP 템플릿은 `enable_thinking=False`, `return_dict=False`로 토큰 ID 목록을 반환합니다. HTTP와 CLI는 요청별 `GenerationConfig`로 greedy 생성(`do_sample=False`)을 유지하며, 체크포인트 기본값은 BOS·EOS·PAD·decoder-start 토큰에 한해 폴백으로 사용합니다. CLI의 `enable_thinking`은 선택적 설정입니다.
- 요청은 `Content-Type: application/json`인 비압축 UTF-8 JSON이며, `Content-Length`가 필요합니다. 압축·chunked 전송은 지원하지 않고 400으로 거부합니다. 모든 요청에 `request_id`, `message`, `history`, `max_new_tokens`가 필요하며 임의 필드는 거부합니다.
- 판정 순서는 원시 바이트 413 → 서비스 인증 401/403 → 파싱·구조·타입·UUID·범위·공백·미정의 필드 400 → 파싱된 문자·이력 쌍 수 413 → 모델 준비 503 → 축소 후 문맥 422 → 원자적 수락 409/429입니다. 원시 본문은 262144바이트, 각 텍스트는 16000 Unicode code point, 이력은 20쌍, 출력 예산은 1~1024입니다. 오류 코드는 계약 예제의 고정 메시지를 사용하며 안전하게 검증한 요청 ID를 반환합니다. 인증 거부·파싱 전 원시 거부·깨진 JSON·잘못되거나 누락된 ID는 `null`입니다.
- 서버는 `Connection: close` 응답을 먼저 보내고 송신 방향을 닫은 뒤, 읽지 않은 요청 바이트를 최대 `RAW_LIMIT`(262144바이트, 256 KiB)까지 읽어 버립니다. 클라이언트가 연결을 닫지 않으면 이 작업이 핸들러 스레드를 점유할 수 있습니다. 1초는 이때 적용하는 전체 읽기 예산이며, 요청별 응답 지연이나 추론 슬롯 점유 시간, 실제 TCP 종료 시각을 보장하지 않습니다.
- 지원하는 POST 경로에서 유효한 단일 숫자 `Content-Length`가 256 KiB를 넘으면 인증과 본문 읽기 전에 413 `PAYLOAD_TOO_LARGE`로 거절합니다. 연결을 닫을 때 읽지 않은 바이트가 남아 있으면 TCP 연결이 리셋되어 클라이언트가 413 응답을 읽지 못할 수 있지만, 한도를 넘는다고 항상 리셋되는 것은 아닙니다.
- 실제 tokenizer로 system·이력·현재 질문·generation prompt를 렌더링하고 출력 예산까지 합산합니다. 넘으면 가장 오래된 쌍 전체부터 제거합니다. 질문과 출력 예산은 줄이지 않으며 이력이 없어도 넘으면 422입니다. `context`의 사용/제외 쌍 수 합은 제출한 이력 길이입니다. 유효 문맥은 모델의 `max_position_embeddings`, tokenizer의 유효 양수 `model_max_length`, 선택적 `--context-limit` 중 최솟값입니다.
- 한 인스턴스에서 생성은 한 건만 실행하고 대기열은 없습니다. 하나의 lock으로 ID·슬롯을 확인하고 예약/반환합니다. 실행 중 같은 ID는 409, 다른 ID는 429입니다. 연결 종료나 504가 나도 실제 계산과 CUDA 동기화가 끝나기 전에는 ID·슬롯을 반환하지 않습니다. 종료한 ID의 영속 중복 방지나 결과 재조회는 제공하지 않습니다.
- 빈 출력·공백 출력·추론 예외는 안전한 500 `INFERENCE_FAILED`입니다. 성공은 `ai_generated: true`, `finish_reason: stop|length`와 context를 반환합니다. 애플리케이션 로그에는 ID·상태·소요시간·토큰 수만 남기며 원문·예외를 출력하지 않습니다.

### 서비스 인증·추론 마감·준비 상태

AI 서버를 시작할 때 `REPLICA_SERVICE_TOKEN`에 고정 토큰을 설정하면 생성·분석 POST 요청에 `Authorization: Bearer <토큰>`이 필요합니다. 백엔드가 보내는 `LLM_SERVER_TOKEN`과 같은 값을 사용하세요. 헤더가 없거나 형식 또는 토큰이 일치하지 않으면 `401 SERVICE_UNAUTHENTICATED`를 반환합니다. 환경변수가 아예 없으면 서버는 시작하지만 모든 생성·분석 요청을 `401`로 거절합니다(#174). 빈 문자열이나 공백만 있는 값으로 설정하면 서버가 시작하지 않습니다. `smoke_baseline.py`는 같은 환경변수가 있으면 토큰을 함께 보냅니다. 서버는 시작 시 인증 상태(`enabled` 또는 `blocked`)를 한 줄로 기록하며 토큰 값은 남기지 않습니다. 인증은 원시 본문 크기 검사 뒤, 본문 읽기와 JSON 파싱 전에 수행합니다. `/healthz`와 `/readyz`에는 인증이 필요하지 않으며, 서버는 `127.0.0.1`에만 바인딩합니다.

추론 마감 수치는 합의되지 않았습니다. `--deadline-seconds`는 선택적 양수 설정이며 기본값은 미설정입니다. 지정하면 수락한 생성 작업의 완료 대기에 적용하고, 504 후에도 계산은 계속됩니다. smoke의 `--timeout`은 클라이언트 대기 제한일 뿐 GPU 취소가 아닙니다. 전송 실패 결과는 UNKNOWN이며 자동 재시도하지 않습니다.

모델은 백그라운드에서 한 번만 로드합니다. 로딩과 워밍업 중 생성 요청은 503입니다. `GET /healthz`는 프로세스가 응답하면 200과 `{"ready": false|true}`, `GET /readyz`는 같은 본문으로 미준비 시 503, 준비 시 200을 반환합니다. 선택한 모드에서 모델 로드와 시작 시 합성 워밍업 3회의 생성·출력 검증이 모두 성공해야 준비 완료가 됩니다. 준비 완료는 유휴 슬롯을 뜻하지 않습니다. 로드나 워밍업이 실패하면 미준비 상태를 유지하고 자동 재로딩이나 워밍업 재시도를 하지 않습니다. 잘못된 시작 설정·없는 로컬 모델 경로·포트 충돌은 프로세스 시작 실패로 처리합니다.

### 준비·실행·종료

앞 절과 같은 Python 3.12 GPU venv 및 `requirements.txt` 환경을 사용합니다. Slurm GPU 할당·CUDA·네이티브 BF16·GPU 배치를 검사하고 CPU fallback이나 Hub 다운로드는 하지 않습니다. 로컬 모델 스냅샷은 별도로 준비해야 합니다. 새 GPU 환경 설치는 검증하지 않았습니다. 기존 GPU venv(`transformers==4.57.1`)에서 Qwen3-8B 로딩과 생성은 위 과거 smoke로 확인했습니다.

할당받은 GPU 작업 셸의 저장소 루트에서 직접 실행하는 예시입니다. 포트 `18043`은 운영자가 고르는 예시값이며 운영 포트 합의가 아닙니다.

```bash
export REPLICA_PYTHON="$HOME/replica-llm-venv/bin/python"
export REPLICA_MODEL_PATH="$HOME/replica-models/local-snapshot"
"$REPLICA_PYTHON" ai/src/server.py --port 18043
```

Slurm 배치 실행은 저장소 루트에서 제출합니다. partition·node·시간은 기존 학교 환경을 참고한 예시이며 현재 가용성·허용 조건을 별도로 확인해야 합니다. 로그 경로의 부모 디렉터리를 먼저 준비하세요.

```bash
export REPLICA_PYTHON="$HOME/replica-llm-venv/bin/python"
export REPLICA_MODEL_PATH="$HOME/replica-models/local-snapshot"
export REPLICA_PORT=18043
mkdir -p "$HOME/replica-logs/issue43"
sbatch --partition GPU-PARTITION-A --nodelist GPU-NODE-A --time 00:30:00 \
  --output="$HOME/replica-logs/issue43/slurm-%j.out" \
  ai/scripts/serve_baseline.sbatch --context-limit 4096
```

`4096`은 축소·문맥 초과 smoke 조건을 만들기 위한 선택적 시험 상한입니다. 운영 문맥 한도로 정한 값이 아니며, 실제 모델 한도를 늘리지 않습니다. 모델의 기본 유효 한도를 쓰려면 `--context-limit`를 생략합니다. Slurm 시간 제한도 API 추론 마감과 별개입니다.

다음 명령은 서버가 실행 중인 **같은 계산 노드 안에서** 실행합니다. 로그인 노드의 localhost는 다른 노드입니다. 외부 공개·SSH 터널·AWS 연결은 #44 범위이며 이 스크립트에는 없습니다.

```bash
curl -i http://127.0.0.1:18043/healthz
curl -i http://127.0.0.1:18043/readyz
python3 ai/scripts/smoke_baseline.py --port 18043
```

smoke는 준비 상태를 한 번 확인한 뒤 합성 요청으로 정상·이력 보존/축소·length·문자/원시 크기 초과·문맥 초과·중복 409·슬롯 점유 429를 시도합니다. `--history-chars`, `--context-chars`로 합성 텍스트 길이를 조절할 수 있습니다. 실제 tokenizer와 생성 시간에 따라 축소·length·422·경합 조건이 생기지 않을 수 있어 해당 결과는 `INCONCLUSIVE`로 표시합니다. 종료 코드는 0(전부 통과), 1(실패/전송 UNKNOWN), 2(실패 없이 미확정 항목 존재)입니다. 본문 전송 완료는 수락 확인이 아니므로 실모델 경합 결과를 확정적으로 보장하지 않습니다. 프롬프트나 답변 원문은 출력하지 않습니다.

CPU 통합 테스트는 백엔드의 `RemoteLLMClient`와 가짜 엔진이 연결된 실제 루프백 서버를 사용하여 성공 응답뿐만 아니라 `503`, `422`, `500` 오류 및 `401` null-ID 케이스를 검증합니다. 이 테스트는 `backend/requirements-dev.txt`와 `contracts/requirements-test.txt`가 설치된 환경에서 `PYTHONPATH=backend:ai/tests python -m pytest -q ai/tests/test_backend_client.py` 명령으로 실행할 수 있습니다.

직접 실행은 `Ctrl+C`로 HTTP 수신을 멈추며 실행 중 생성 스레드는 계산 종료까지 유지됩니다. 배치 작업은 `sbatch`가 반환한 ID로 `scancel JOBID`를 실행해 종료합니다. 작업 종료는 요청 취소 API가 아니며, 실행 중 요청의 정상 응답을 보장하지 않습니다. 로드 실패 시 작업을 종료하고 모델 경로·환경을 확인한 뒤 새 작업을 제출하여 `/readyz`를 다시 확인합니다.

### 로컬 검증과 남은 검증

```bash
python3 -m unittest discover -s ai/tests -v
bash -n ai/scripts/serve_baseline.sbatch
python3 ai/src/server.py --help
python3 ai/scripts/smoke_baseline.py --help
```

GPU 없는 테스트는 가짜 tokenizer·생성기와 실제 loopback HTTP를 사용합니다. 판정 순서, 계약 예제, ID 반환, 동시 수락, 연결 종료/504 뒤 슬롯 유지, 이력 축소, 빈 출력, length, 백그라운드 준비 상태와 합성 smoke 경로를 검사합니다. CUDA 동기화 호출 검사는 mock이며 실제 GPU 계산 종료를 측정한 것이 아닙니다. 위 테스트·구문·도움말과 학교 GPU smoke 1회 외에 지연 분포·품질·메모리 사용량·장시간 운영은 **미검증**입니다.

## E4 프로필 서빙 (#137)

분석·병합에는 `python src/server.py --mode profile-awq --model-path <로컬-모델-스냅샷> --port <포트> --deadline-seconds <초>`를 사용한다. 오프라인 환경 변수 `HF_HUB_OFFLINE=1`, `TRANSFORMERS_OFFLINE=1`, `VLLM_NO_USAGE_STATS=1`을 설정한다. `Qwen/Qwen3-32B-AWQ`의 리비전은 `src/profile_model.py`에 명시한다. 모델과 토크나이저는 같은 스냅샷을 사용한다. 이 모드는 분석·병합만 제공하고 `v2`로 입력을 구성하며 `s3c` 정규화 뒤 출력을 검증한다. 대화 답변은 별도 `--mode persona`의 `Qwen/Qwen3-8B`를 유지한다.
