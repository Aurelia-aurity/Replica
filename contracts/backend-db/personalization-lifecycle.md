# 개인화 DB 수명주기 호출 계약

#121의 SQL 구현은 infra/supabase/20261124043921_personalization_lifecycle.sql에 있다. 선행 패치는 #124의 record_metadata.sql이다. 아래 RPC는 모두 서버 역할만 실행한다. Python 호출부는 검증한 사용자 ID를 공통 _rpc에서 p_user_id로 주입한다.

## 원본 스탬프와 쓰기 규칙

personas.source_stamp는 자료 개정·활성 상태가 바뀔 때 새 UUID가 된다. 기존 확정·동의·기록 상태·삭제 트리거가 올리는 data_revision과 함께 검사한다. 호칭 편집은 스탬프를 바꾸지 않는다.

새 처리의 쓰기는 페르소나를 먼저 잠근 뒤 텍스트·작업·색인·턴을 잠근다. 화자·원문 변경은 새 텍스트 개정을 확정한다. 텍스트 개정 외부에서 역할이나 마스킹 정책을 바꾸는 담당은 advance_personalization_source를 먼저 호출해 이전 프로필·색인을 무효화하고 새 스냅샷을 만든다. 실패한 요청을 무조건 재시도하지 않고 현재 스탬프·작업 결과를 다시 조회한다.

스냅샷의 masking_policy_version은 호출부가 적용한 정책의 식별자다. 이 구현은 실제 민감정보 탐지·마스킹을 수행하지 않는다. 운영 마스킹 합의 전 시험은 합성 자료를 사용한다.

## RPC 인자

아래 모든 함수에는 첫 인자로 p_user_id uuid가 있다. 시간은 시간대를 포함한 ISO 8601을 사용하며 DB에서 받은 마이크로초를 보존한다. UUID는 JSON 문자열, jsonb는 JSON 객체·배열로 보낸다.

| 함수 | 나머지 인자 | 반환 |
|---|---|---|
| confirm_record_text_v2 | p_text_version_id uuid, p_source_format text, p_units jsonb, p_speakers jsonb | 확정 텍스트 행 |
| capture_personalization_snapshot | p_persona_id uuid, p_snapshot_id uuid, p_masking_policy_version text | 불변 스냅샷 행 |
| advance_personalization_source | p_persona_id uuid, p_expected_stamp uuid | 새 스탬프 UUID |
| start_profile_analysis | p_snapshot_id uuid, p_operation_id uuid, p_deadline timestamptz, p_runtime jsonb | 작업·시도 행 |
| start_profile_analysis_node | p_operation_id uuid, p_attempt integer, p_node_id uuid, p_request_id uuid, p_kind text, p_ranges jsonb, p_children uuid[] | 노드 행 |
| finish_profile_analysis_node | p_operation_id uuid, p_attempt integer, p_node_id uuid, p_request_id uuid, p_runtime jsonb, p_status text, p_content jsonb, p_model_name text, p_error_code text | 노드 행 |
| publish_analysis_profile | p_operation_id uuid, p_attempt integer, p_root_node_id uuid | 게시된 프로필 행 |
| get_profile_analysis_result | p_operation_id uuid, p_attempt integer | 커밋 결과 JSON |
| start_record_index_build | p_snapshot_id uuid, p_build_id uuid, p_embedding_model text, p_embedding_revision text, p_dimensions integer | 빌드 행 |
| append_record_index_chunks | p_build_id uuid, p_chunks jsonb | 요청 배치의 청크 수 |
| activate_record_index_build | p_build_id uuid | 활성 빌드 행 |
| fail_record_index_build | p_build_id uuid | 실패 빌드 행 |
| read_persona_context | p_persona_id uuid, p_embedding_model text, p_embedding_revision text, p_query_embedding vector, p_limit integer, p_min_similarity double precision | 스탬프·스냅샷·프로필·근거 JSON |
| get_record_reflection | p_record_id uuid | none, pending, reflected, failed |
| bind_persona_chat_turn | p_turn_id uuid, p_request_id uuid, p_snapshot_id uuid, p_build_id uuid, p_profile_id uuid | 턴 입력 결속 행 |
| check_persona_chat_turn | p_turn_id uuid, p_request_id uuid, p_attempt integer | true 또는 오류 |
| finish_persona_chat_turn | p_turn_id uuid, p_request_id uuid, p_attempt integer, p_ok boolean, p_text text, p_ms integer, p_error_code text, p_total_ms integer, p_finish_reason text | 턴 행 |

기존 SQL RPC와 Python 함수의 서명은 유지한다. 새 개인화 처리로 전환한 페르소나는 publish_analysis_profile을 사용한다. 분석 작업이 등록된 페르소나의 새 프로필을 기존 게시 함수로 넣는 호출은 현재 시도 검사를 우회하므로 거부한다.

## 텍스트와 화자 확인

p_source_format은 plain, kakao, audio다. 기록은 ready, 텍스트는 draft여야 한다. 확정 RPC가 기존 버전을 superseded로 전환하고 자료 개정도 함께 갱신한다.

p_units는 원본 텍스트 안의 순서대로 정렬한 배열이다. 각 항목은 start, end와 선택적인 speaker, date를 받는다. 범위는 0부터 시작하는 Unicode 코드포인트 [start,end)이며 UTF-8 바이트와 다르다. 실제 파서가 모든 발화를 이 배열에 넣어야 한다. DB는 범위의 유효성·순서·비중첩과 화자 선택을 검사한다.

카카오톡 PC·모바일 TXT의 형식 한계: 메시지 연속 줄의 바이트가 날짜 구분선과 완전히 같으면 두 경우를 구별할 표식이 없다. 파서는 그 줄을 항상 날짜 구분선으로 처리한다. 줄은 원문 `content`에 그대로 남지만 직전 발화 범위는 그 줄 앞에서 끝나며, 이후 발화에서 구분선의 날짜를 이어받으면 발화 날짜가 달라질 수 있다.

연속 줄이 입장·퇴장·초대 시스템 안내 형식(예: `새손님님이 채팅방에 들어왔습니다.`)과 일치해도 같은 모호성이 있다. 이 줄은 앞 발화를 끝내며, 다음 인식 가능한 메시지까지의 연속 줄은 어떤 발화에도 넣지 않는다. 줄들은 원문 `content`에 남고 다른 화자에게 귀속되지는 않는다.

업로드에서 UTF-8 서명은 하나만 제거해 저장한다. 최초 처리와 이후 확정은 저장 원문 맨 앞에 연속된 BOM(`U+FEFF`), 제로 폭 공백(`U+200B`), 줄바꿈 없는 공백(`U+00A0`)을 판정할 때만 건너뛴다. 범위 좌표는 이 문자들을 포함한 저장 원문 기준이다. 이 세 문자 외의 접두부나 뒷줄 앞에 붙은 문자는 메시지 인식 전에 제거하지 않으므로 해당 줄이 발화로 인식되지 않을 수 있다.

~~~json
[
  {"start":0,"end":5,"speaker":"대상","date":"2026-11-24"},
  {"start":6,"end":10,"speaker":"제공자","date":"2026-11-24"}
]
~~~

일반 텍스트·음성에는 speaker를 보내지 않고 전체를 persona 역할로 본다. 카카오톡은 기록 안의 이름을 기준으로 target·provider·other를 결정한다. 각 발화에는 새 UUID를 발급해 확정 버전에 고정한다. 이 UUID를 이후 source unit 식별자로 사용한다.

공백뿐인 발화에는 범위를 만들지 않는다. 최초 및 후속 카카오톡 확정은 공백 발화의 화자도 포함한 전체 후보 집합을 저장·비교한다. 범위에는 대화 상대(`persona`)의 발화가 적어도 하나 있어야 한다. 잠금 중 저장 작업량을 제한하기 위해 카카오톡 확정 범위는 최대 10,000개, 범위·후보 JSON 배열의 합은 UTF-8 1 MiB로 제한한다(본문 25 MiB 제한과 별도). 최초 텍스트 처리에서 이 예산을 넘거나 대화 상대의 유효 발화가 없으면 `record_invalid_text`로 실패하고 버전을 만들지 않는다. 재개된 카카오톡에 유효한 화자 선택이 없으면 `speaker_required`로 실패한다. 파일 전체가 공백인 일반 텍스트는 업로드 검증에서 거절한다.

p_speakers는 target_speaker·provider_speaker의 부분 객체다. 키 생략은 이전 확정본 또는 최초 업로드 확인값을 유지하고 명시적 null은 해제한다. 이전과 화자 집합이 바뀌면 명시적으로 재확인해야 하며, 실패한 초안은 draft, 이전 버전은 confirmed를 유지한다. 원본이 카카오톡이면 화자 형식을 제거한 편집본을 일반 텍스트로 바꿔 확정할 수 없다. 미확인 레거시 확정본은 추정해서 개인화하지 않고 새 초안에서 파서 메타데이터를 명시해 확정한다.

### E3 전사 처리와 경합

`20261205180000_record_text_review.sql`은 기존 수명주기 패치 다음에 적용합니다. 아래 쓰기는 기존 `p_user_id` 주입을 사용하고 `service_role`만 호출할 수 있습니다. 타인 소유·삭제 중 대상은 `P0002`로 감춥니다.

| 함수 | `p_user_id` 외 인자 | 규칙 |
|---|---|---|
| `edit_text_draft` | `p_text_version_id uuid`, `p_expected_updated_at timestamptz`, `p_content text` | 페르소나 → 기록 → 버전 순으로 잠근 뒤 최신 `draft`와 수정 시각이 일치할 때 편집 |
| `confirm_current_record_text` | 위와 같은 ID·시각, `p_source_format text`, `p_units jsonb`, `p_speaker_candidates jsonb` | 같은 잠금 아래 확정한다. 카카오톡은 비어 있는 메시지의 화자까지 포함한 후보 배열로 기존 선택의 승계를 확인하며, 그 외 형식은 후보에 SQL `NULL`을 보낸다. |
| `finish_record_processing` | `p_record_id uuid`, `p_expected_updated_at timestamptz`, `p_result jsonb` | 같은 `uploaded` 스냅샷이면 실패 코드만 저장하거나 개정 1과 `ready`를 한 트랜잭션으로 저장. TXT는 그 트랜잭션에서 v2 확정. `ready`·`failed`는 결과를 다시 쓰지 않음 |

상태·최신 개정·수정 시각 불일치는 `55000`입니다. `p_result`는 `{source_format, content, units}` 또는 `{error_code}`입니다. E3의 완료 요청이 결과를 계산하며 DB에 JWT를 넣지 않습니다. E4 큐 전까지 서버 재시작 후에는 `/uploaded` 재호출이 필요하고, 여러 프로세스에서는 원본 읽기와 STT가 중복될 수 있으나 결과는 첫 트랜잭션만 기록합니다.

## 분석·전체 입력 범위·게시

1. capture_personalization_snapshot으로 현재 확정·동의·ready 자료를 한 트랜잭션에서 읽는다. 반환 manifest의 발화 UUID, 텍스트, 역할, 원본·텍스트 버전, 날짜·순서는 이후 변경되지 않는다. 같은 snapshot ID를 다른 입력으로 재사용하면 충돌이다.
2. start_profile_analysis를 호출한다. runtime은 model, tokenizer, template의 불변 버전 문자열을 담는다. attempt는 페르소나별로 서버가 증가시킨다. 같은 operation ID의 동일 요청은 기존 작업을 반환한다. 수동 재시도에는 새 operation ID를 사용한다.
3. 실제 AI 호출 전에 각 analyze 노드를 등록한다. p_ranges는 다음과 같으며 persona 역할의 발화만 포함한다. leaf의 children은 빈 배열이다.

~~~json
[{"unit_id":"11111111-1111-4111-8111-111111111111","start":0,"end":5}]
~~~

4. 완료 결과는 finish_profile_analysis_node로 저장한다. status는 done·failed·unknown이며 done에만 content와 model_name을 보낸다. request ID와 runtime은 등록 당시 값과 같아야 한다. 실패·불명은 작업을 종료하며 새 시도를 자동으로 만들지 않는다.
5. merge 노드는 같은 작업·시도의 완료된 자식 2~8개를 참조하고 ranges는 빈 배열로 보낸다. 자식 결과와 범위가 결속되며 입력이 바뀌는 노드 ID 재사용은 거부한다.
6. 마지막 root를 게시한다. 최신 시도·기한·원본 스탬프·스냅샷·전체 persona 입력의 연속 범위를 검사한다. 누락과 중복을 모두 거부하고, 프로필·출처·커밋 영수증을 같은 트랜잭션에 저장한다. 같은 root의 재호출은 같은 프로필을 반환한다.

get_profile_analysis_result의 publication_state는 committed·not_committed·unresolved다. committed는 프로필 ID를 보존한다. 실패·중단·기한 만료·후속 시도로 더 이상 게시할 수 없는 작업만 not_committed다. 아직 게시할 수 있는 실행 중 작업은 unresolved다. 없는 작업의 P0002나 네트워크 실패는 미커밋의 증명이 아니며 UNKNOWN으로 다뤄야 한다.

## 색인과 반영 상태

인코더 ID·리비전·차원은 빌드에 고정한다. 청크 배치를 여러 번 저장할 수 있지만 전체 원본 범위를 검증하기 전에는 활성화할 수 없다. 실패한 교체는 기존 유효 빌드를 유지한다. 새 빌드가 완전하면 한 트랜잭션에서 활성 빌드를 교체한다.

색인용 문서와 검색 질의는 같은 승인 아티팩트의 백엔드 로컬 CPU 인코더를 사용한다. E5의 고정 후보는 `nlpai-lab/KURE-v1` / `8b418a58414668e75532ed045c22d9ca018ae2b2` / 1024차원이다. 이 값이 운영 색인에 적용됐다는 뜻은 아니다. 리비전을 바꿀 때는 새 빌드를 완성한 뒤 활성 빌드와 질의 인코더를 함께 전환한다. 모델·리비전·차원이 어긋나는 동안에는 개인화 검색 오류를 반환한다.

청크 항목은 id, chunk_no, content, coverage, embedding을 받는다. coverage는 노드 범위와 같은 형식이며 같은 텍스트 버전·화자·역할·날짜의 인접 범위만 한 청크에 담는다. content는 그 범위를 이어 붙인 실제 텍스트와 같아야 한다. 모델·차원이 다른 벡터, 영벡터, 변경된 청크 ID 재사용을 거부한다. vector 인자는 PostgREST에 "[1,0]"처럼 보낸다.

reflection은 확정·화자 확인 전이면 none, 현재 색인과 프로필 양쪽이 같은 스냅샷을 반영했으면 reflected다. 나머지는 현재 작업·빌드의 실패 여부에 따라 failed 또는 pending이다. 기록 저장이나 GPU HTTP 200만으로 reflected를 만들지 않는다.

## 대화 호출과 결과 저장

read_persona_context는 같은 원본 스탬프의 활성 인덱스와 현재 프로필을 함께 읽는다. 임베딩 모델·리비전·차원을 확인하고 근거는 1~10개 한도에서 반환한다. 결과의 chunk ID, 역할, 원본·확정본 ID, coverage를 AI 요청을 조립할 때까지 보존한다.

백엔드는 이 RPC에 질문 원문 대신 검증된 모델 ID·리비전과 L2 정규화 벡터를 보낸다. 검색 한도 10과 최소 유사도 0.5는 유지한다.

LLM 시도는 기존 start_chat_stage_v2로 먼저 등록한다. 그 뒤 context의 snapshot·build·profile ID를 bind_persona_chat_turn으로 연결하고, AI를 호출하기 직전에 check_persona_chat_turn을 호출한다. 성공 답변은 finish_persona_chat_turn으로 저장한다. 기존 완료 RPC로 호출해도 새 턴 가드가 같은 입력의 유효성을 검사한다. 입력 연결 행이 정리된 뒤에도 턴의 결속 표식이 남아 오래된 결과 저장을 차단한다.

## 오류와 배포

22023·23514·22P02는 인자·무결성 오류, P0002는 없거나 소유권 밖의 대상, 55000은 입력·상태 충돌이다. P1201·P1202·P1203은 각각 SPEAKER_REQUIRED·SPEAKER_NOT_FOUND·SPEAKER_NOT_ALLOWED로 매핑한다. HTTP 상태만으로 분류하지 않고 PostgREST 본문의 code를 사용한다.

원격 적용은 새 증분 패치 이름 personalization_lifecycle_121로 한 번 실행한다. 기존 스키마는 지우거나 재실행하지 않는다. verify_personalization_lifecycle.sql은 합성 사용자·행을 롤백한다. 복구 시 백엔드의 새 개인화 경로 활성화를 되돌리고 추가 데이터·RPC는 보존한다. 자료 정리 worker는 관련 snapshot·노드·색인도 삭제 범위에 포함해야 한다. 과거 대화 보존 정책은 #123을 따른다.

후속 파일 20261124050058_personalization_lifecycle_followup.sql은 그다음에 personalization_lifecycle_121_followup으로 한 번 적용한다. 외래 키 인덱스와 만료된 분석의 failed 판정을 보완하며, 이미 배포한 원본 파일은 다시 실행하지 않는다.

`20261201114528_personalization_reply_lock_order.sql`은 기존 `finish_chat_stage_v2`의 성공 LLM 경로도 턴보다 페르소나를 먼저 잠그도록 보완한다. 새 완료 함수와 기존 함수의 서명·결과 검증은 그대로 유지한다. 2026-12-01 개발 Supabase에 `20261201131410 personalization_reply_lock_order_121`로 적용했다. 원격 롤백 검증으로 기존 완료 함수의 결속·기본 답변 저장, 결속 제거 또는 원본 변경 뒤의 성공 저장 거부를 확인했다. 두 연결 간 잠금 경합은 별도 로컬 PostgreSQL에서 확인했다.

2026-11-24 개발 프로젝트에 첫 패치를 20261124045853, 후속을 20261124050317로 적용했다. 두 패치 적용 뒤 원격 롤백형 검증을 통과했다. 실제 PostgREST 요청 8개의 시도 등록 경합에서 시도 번호 1~8을 중복 없이 받았고, 같은 결과를 동시에 게시한 두 요청은 같은 프로필 ID와 committed 영수증을 반환했다. 두 계정의 스냅샷 조회 격리, 활성 색인·프로필의 동일 스탬프, 원본 변경 뒤 컨텍스트 차단도 확인했다. 임시 계정과 합성 데이터는 정리했다.

~~~powershell
npm install --prefix .cache/db-check --no-package-lock --no-save @electric-sql/pglite@0.3.14
node infra/supabase/tests/verify_personalization_lifecycle.mjs .cache/db-check/node_modules/@electric-sql/pglite/dist/index.js
~~~

검증기는 저장소의 기존 SQL 전체와 새 패치를 적용한 뒤 롤백형 시나리오를 실행한다. 실제 GPU·마스킹·앱 연결은 해당 파트의 후속 통합 검증이다.

## Python 호출과 검증

`await Database(...).for_user(access_token)`으로 얻은 `UserDatabase`에서 SQL 이름과 같은 비동기 메서드를 호출한다. `p_user_id`는 전달하지 않는다. 메서드의 정확한 인자·기본값은 [Python 함수 표](api-spec.md#개인화-python-함수-121)에 있으며, SQL의 `p_ms`는 Python에서 `elapsed_ms`다.

Python 호출에서는 `units[].date`에 `datetime.date` 또는 `YYYY-MM-DD` 문자열을, `ranges[].unit_id`·`chunks[].id`·`chunks[].coverage[].unit_id`에 `UUID` 객체 또는 UUID 문자열을 보낼 수 있다. Python 함수가 객체를 SQL에 전달할 JSON 문자열로 변환한다.

```python
snapshot = await user.capture_personalization_snapshot(
    persona_id, snapshot_id=uuid4(), masking_policy_version="synthetic-v1")
operation = await user.start_profile_analysis(
    snapshot["id"], operation_id=uuid4(), deadline=deadline, runtime=runtime)
result = await user.get_profile_analysis_result(
    operation["operation_id"], attempt=operation["attempt"])
```

2026-11-24 Python 함수 18개의 전송 인자·검증된 소유자 주입·화자 SQLSTATE 매핑을 포함해 백엔드 오프라인 시험 219개와 하위 검사 29개가 통과했다(실연결 선택 검사 8개는 기본 실행에서 제외). 별도로 `REPLICA_DB_MUTATING_TEST=1`을 설정하고 `python -m pytest -q tests/test_db_full_live.py`를 실행해 실제 개발 Supabase 대상 시험 2개가 통과했다. 기존 공개 함수 32개의 호환성과 새 함수 18개의 확정→스냅샷→분석·병합→게시→색인→대화 저장→원본 무효화를 확인했다. 각 시험은 임시 계정 2개와 합성 자료를 생성하고 종료 시 정리한다. 실행에는 로컬 `backend/.env`의 Supabase 설정이 필요하며 키·토큰은 출력하거나 커밋하지 않는다.

## E4 작업 큐

기존 수명주기와 기록 확정 SQL 뒤 `20261205190000_personalization_queue.sql`, `20261205190100_personalization_job_step.sql`, `20261205190200_personalization_status.sql`을 순서대로 적용한다. 서비스 역할만 큐와 단계 RPC에 접근한다. 임대 세대와 자료 스탬프를 각 발송 및 게시 트랜잭션에서 확인한다. 게시 예약을 회수하면 결과만 확인한다.

부분 게시에서는 검증한 생략과 최종 프로필이 대상 범위를 중복 없이 설명해야 한다. `result`와 사용자 상태의 `skips`에는 발화 ID와 `INFERENCE_FAILED`만 기록하며 모델의 오류 메시지는 저장하지 않는다.

새 색인은 준비 상태에서 분석·병합에 들어간다. 최종 게시 트랜잭션에서 새 프로필 저장과 색인 전환을 함께 처리한다. 새 작업이 실패하면 기존 자료 스탬프에 유효한 이전 프로필·색인 쌍을 유지한다. 자료 변경이나 동의 철회로 무효화된 쌍을 되살리지는 않는다.

## 분석 작업 자동 접수 (#177)

백엔드는 업로드 처리가 `ready`·`failed`로 끝난 뒤와 전사 초안 확정 뒤에 `enqueue_personalization_job`을 `p_operation_id` 없이 호출한다. 같은 `source_stamp`에 작업이 있으면 DB가 기존 작업을 돌려주므로 반복 호출이 새 작업을 만들지 않는다. 확정된 대화 상대 발화가 없으면 DB가 `22023`으로 거절하며 백엔드는 이를 정상 상황으로 본다. 접수는 기록 저장과 같은 트랜잭션이 아니므로, 접수에 실패하면 작업이 없는 상태로 남고 같은 업로드 완료 요청을 다시 보내거나 수동 분석 요청으로 접수한다. 서버에 `PROFILE_JOB_TIMEOUT_SECONDS`가 없으면 접수하지 않는다.
