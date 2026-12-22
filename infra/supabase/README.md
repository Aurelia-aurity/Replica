# Replica DB 구조 및 검증 결과

레플리카 Supabase Postgres의 테이블·RLS·DB 함수 SQL과 이를 확인하는 롤백형 검증 SQL·로컬 검사기를 보관합니다.

담당: 임재성(DB 설계·저장·조회 모듈)

## 한눈에 보기

| 구성 | 설명 |
| --- | --- |
| [`redesign.sql`](redesign.sql) | 2026-10-09 재설계 적용 SQL 보관본(테이블 6개 신설, 백엔드 전용 함수 8개) |
| [`weekend_integration.sql`](weekend_integration.sql), [`record_metadata.sql`](record_metadata.sql) | 후속 배포 보관본 |
| 날짜가 붙은 `2026*.sql` (예: [`20261201114529_deletion_job_workflow.sql`](20261201114529_deletion_job_workflow.sql)) | 삭제 작업·개인화·대화 근거 등 증분 SQL |
| `verify_*.sql` (예: [`verify_redesign.sql`](verify_redesign.sql)) | 끝에서 ROLLBACK하는 검증 SQL |
| [`tests/`](tests/) | PGlite로 저장소 SQL을 적용해 확인하는 로컬 검사기(`*.mjs`) |

## 빠르게 실행·확인

저장소 루트에서 실행합니다.

```powershell
npm install --prefix .cache/db-check --no-package-lock --no-save @electric-sql/pglite@0.3.14
node infra/supabase/tests/verify_record_metadata.mjs .cache/db-check/node_modules/@electric-sql/pglite/dist/index.js
node infra/supabase/tests/verify_deletion_job_workflow.mjs .cache/db-check/node_modules/@electric-sql/pglite/dist/index.js
```

## 문서 안내

- [적용 상태](#적용-상태), [테이블 관계](#테이블-관계), [백엔드 전용 DB 함수](#백엔드-전용-db-함수): 2026-10-09 최초 설계
- [실행한 검증](#실행한-검증), [남은 연동 작업과 주의사항](#남은-연동-작업과-주의사항), [최종 점검](#최종-점검)
- [#124 원격 배포와 복구](#124-원격-배포와-복구): 적용 순서와 로컬 검증
- [#123 삭제 작업 시작과 인수](#123-삭제-작업-시작과-인수), [#123 삭제 완료와 업로드 서명 등록](#123-삭제-완료와-업로드-서명-등록)
- 관련 문서: [Python DB 함수 명세 및 사용법](../../docs/architecture/db-python-api.md), [주말 통합 인계](../../docs/architecture/db-weekend-integration.md)

---

2026-10-09 기준. 최소 권한·RLS(행 수준 보안)·롤백형 검증 원칙에 따라 설계하고 검증했다.

> 「적용 상태」부터 「최종 점검」까지는 2026-10-09 최초 설계 기록이다(일부 후속 사항 추가). 이후 증분은 「#124 원격 배포와 복구」 이하 절과 날짜가 붙은 `2026*.sql` 파일을 본다.

## 적용 상태

- 대상: 개발용 Supabase `Replica` 프로젝트 (`hfmrhmuhcbmskhjagpzg`).
- 기존 이력: `20261008055335 baseline_chat_schema`.
- 적용한 이력: `20261009073108 replica_db_redesign`.
- 2026-10-28 추가 이력: `20261028053701 weekend_db_integration`. `weekend_integration.sql`은 요청 ID·종료 사유 컬럼과 v2 시작/완료·전체 시간 기록 RPC 3개의 추가 배포 보관본이다. 기존 RPC 8개는 유지한다. 상세·실제 사용자 검증은 [주말 통합 인계](../../docs/architecture/db-weekend-integration.md)를 참고한다.
- 리뷰 후속 SQL: `guard_llm_request_id.sql`은 요청 ID가 연결된 LLM을 기존 완료 함수로 저장하는 우회를 차단한다. #63의 실패 호출부 ID 전달 수정이 반영된 뒤 적용하며, 기존 배포 SQL을 다시 실행하지 않는다. `verify_llm_request_id.sql`은 롤백형 성공·실패/혼합 호출 호환 검증이다. 이번 검증에서는 함수 교체까지 ROLLBACK했으므로 후속 SQL의 원격 영구 적용은 아직이다. `expire_chat_stages_v2.sql`은 TTS 전용 만료 기준을 받는 새 함수 `expire_chat_stages_v2(p_user_id, p_started_before, p_tts_started_before)`를 추가한다(기본 인자가 없어 PostgREST에서 오버로드가 겹치지 않고, `service_role`만 실행한다). 기존 2인자 `expire_chat_stages`는 구버전 백엔드를 위해 그대로 둔다. 자동 재시도로 오래 걸리는 TTS가 STT·LLM 기준으로 닫히지 않게 하려는 것이다. `verify_expire_chat_stages_v2.sql`은 롤백형 검증이다(아직 원격 DB에 적용하거나 실행하지 않았다). 배포 순서: ① 이 SQL을 적용하고 검증 SQL을 실행(롤백)한 뒤, PostgREST가 `/rpc/expire_chat_stages_v2`를 인식하는지와 `service_role`만 실행할 수 있는지 확인한다. ② 새 백엔드를 배포해 만료 호출을 `expire_chat_stages_v2`로 전환한다. ③ 구버전 백엔드 인스턴스를 모두 내린 뒤에 TTS 장기 재시도(#85)를 운영에 켠다. 구버전 인스턴스가 남아 있으면 그 인스턴스의 공통 만료 호출(2인자)이 진행 중인 장기 합성을 닫을 수 있다. TTS 기준 180초는 #85의 실제 상한과 대조했다. 재시도 예산은 요청 시작 후 170초(앱 대기 180초 − 여유 10초)이고, 각 시도는 남은 시간으로 제한되며, 첫 시도만 남은 시간이 10초보다 적어도 최대 10초 기다린다. 그래서 TTS 단계는 `tts_started_at`부터 최대 약 170초(결과 저장 시간 제외)를 넘지 않고, 180초 기준은 결과 저장을 위한 약 10초 여유를 둔 값이다.
- `redesign.sql`은 실제 적용 SQL의 보관본이다. 기존 baseline이 있어야 하며 이미 적용된 DB에 다시 실행하지 않는다.
- 애플리케이션 테이블 9개, 백엔드 전용 DB 함수 8개. Auth는 Supabase의 `auth.users`를 그대로 사용한다.
- 기존 Auth 사용자 2명은 변경하지 않았다. 기존 애플리케이션 데이터는 0건이었다.
- CLI migration 디렉터리와 로컬 DB는 아직 설정하지 않았다. 팀 개발 시작 전에 CLI로 원격 이력과 스키마를 동기화해야 한다.

## 테이블 관계

| 테이블 | 역할 | 주요 연결·규칙 |
| --- | --- | --- |
| personas | 복제 대상 및 데이터 개정 번호 | 사용자 소유, active/deleting |
| chat_sessions | 대화방 | 같은 사용자의 persona만 연결 |
| chat_turns | 질문·응답, STT/LLM/TTS 상태와 시간 | 같은 사용자의 session, 요청 해시·시도 번호 |
| records | 업로드 원본의 메타데이터·동의 | persona 연결, 파일 자체는 private Storage |
| record_text_versions | 검토·수정한 전사/텍스트 | record 연결, 현재 confirmed 버전은 하나 |
| style_profiles | 버전별 말투 프로필 | persona 연결, ready/stale, 원본 개정 번호 |
| profile_sources | 프로필을 만든 확정 텍스트 출처 | profile 및 text version과 사용자/persona가 일치해야 함 |
| record_chunks | 확정 텍스트의 RAG 조각·임베딩 | 모델·차원별 검색, 미확정/이전 버전 제외 |
| deletion_jobs | 삭제 진행·실패·재시도와 파일 경로 목록 | 대상 삭제 후에도 작업 내역 유지 |

`auth.users → personas → chat_sessions → chat_turns`가 대화 경로이고,
`personas → records → record_text_versions → record_chunks`가 개인화 자료 경로이다.
프로필은 `profile_sources`를 통해 실제로 사용한 확정 버전을 추적한다.
소유자 및 persona를 포함하는 복합 외래 키로 다른 사용자/대상의 자료 혼합을 차단한다.

## 백엔드 전용 DB 함수

아래 함수는 SQL 함수이다. 이를 호출하는 Python DB 접근 계층은 `backend/app/db/`에 구현했으며, [함수 사용 명세](../../docs/architecture/db-python-api.md)를 참고한다. FastAPI HTTP 엔드포인트는 이후 `backend/app/routers/`에 구현했다([백엔드 API 목록](../../backend/README.md#api-목록)).

| 함수 | 백엔드에서 사용할 때 |
| --- | --- |
| create_chat_turn | 요청 ID와 입력 내용으로 대화 생성. 동일 요청은 재사용, 같은 ID의 다른 입력은 거부 |
| start_chat_stage | STT/LLM/TTS 실행권 확보. 반환된 `*_attempt`를 작업과 함께 보관 |
| finish_chat_stage | 실행 결과·처리 시간 저장. 현재 시도 번호가 아닌 늦은 결과 거부 |
| expire_chat_stages | 기준 시간보다 오래 실행 중인 단계를 실패 처리 |
| confirm_record_text | 초안을 확정하고 이전 확정 버전을 superseded로 전환 |
| publish_style_profile | 입력 개정 번호와 확정 출처를 검증해 새 프로필 발행 |
| search_record_chunks | 사용자/persona/모델/차원을 먼저 제한한 뒤 유사도 검색 |
| request_record_deletion | 삭제 작업 생성·재사용, 즉시 기록을 deleting으로 전환 |

- FastAPI는 검증한 JWT에서 사용자 ID를 얻어야 한다. 클라이언트가 보낸 `user_id`를 그대로 믿으면 안 된다.
- `service_role`은 RLS를 우회한다. 서버 비밀키이며 브라우저/모바일에 넣지 않는다.
- 일반 로그인 사용자는 자기 데이터 읽기만 가능하며, 테이블 쓰기 및 위 DB 함수 실행 권한이 없다.
- STT/LLM/TTS 외부 호출은 `start_chat_stage`가 성공한 요청만 수행한다. 재시도는 기존 단계를 실패 처리한 뒤 새 시도 번호로 시작한다.
- 요청 ID는 클라이언트가 재전송에도 유지한다. 음성은 원본 바이트의 SHA-256을 전달한다.
- 주요 오류: `P0002` 대상 없음/사용 불가, `22023` 입력·요청 ID 충돌, `55000` 상태 충돌/늦은 응답, `23514` 무결성 위반.
- 대화 목록은 `turn_no`로 정렬한다. 번호에 빈 구간이 생기는 것은 정상이다.
- 개인화 작업은 시작 시 `personas.data_revision`을 읽고 완료 시 같은 값을 전달한다. 확정 자료가 변경되면 기존 ready 프로필은 stale이 된다.
- 기존 source가 변경되기 전 만든 chunks는 보관되어도 검색에서 제외된다. 물리적 정리는 별도 worker 책임이다.

## 실행한 검증

`verify_redesign.sql`을 원격 DB에서 두 번 실행했으며 두 번째 실행에는 출처 없는 프로필의 지연 제약 검사도 포함했다. 전체 성공.
실제 Auth ID는 시험 권한의 주체로만 사용하고 계정 정보/설정을 수정하지 않았다.
시험 데이터 생성·변경·삭제는 한 트랜잭션에서 실행한 뒤 ROLLBACK했다. Identity 번호는 롤백되지 않아 증가할 수 있다.

| 영역 | 확인한 결과 |
| --- | --- |
| 사용자 권한 | 두 계정 각각 9개 테이블의 자기 데이터 읽기 가능, 다른 계정 데이터 0건 |
| 쓰기 제한 | 일반 사용자 INSERT/UPDATE/DELETE 권한 없음, 실제 INSERT 및 서버 RPC 호출 거부, 익명 읽기 거부 |
| 관계 | 다른 소유자의 persona에 session 연결 거부 |
| 대화 | 동일 요청 중복 생성 없음, 다른 입력의 요청 ID 재사용·다른 사용자 session 사용 거부 |
| 실행 상태 | STT 이전 LLM, LLM 이전 TTS, 중복 시작, 완료 답변 덮어쓰기 거부 |
| 재시도 | STT/LLM의 이전 시도 결과 거부, TTS 실패 시 텍스트 유지, TTS 재시도 성공 |
| 시간 초과 | 오래된 LLM pending 실패 처리, 뒤늦은 결과 거부 |
| 확정 자료 | 확정 텍스트 직접 수정·미확정 chunk 생성 거부, 새 확정 버전 하나 유지 |
| 프로필 | 미확정 출처·지난 입력 개정 번호·출처 없는 ready 프로필 거부, 자료 변경 시 이전 프로필 stale |
| RAG | 다른 사용자·모델·차원·이전 확정 버전·삭제 중 기록 검색 제외 |
| 삭제 | 중복 삭제 요청은 같은 job, Storage 완료 표시 전 메타데이터 삭제 거부, 즉시 자료·프로필 읽기 차단 |
| 삭제 후 연결 | 시험용 Storage 완료 표시 후 record 삭제 시 text/chunk 연쇄 삭제, 삭제 job 보존 |

행 단위 잠금을 사용하는 함수의 상태 전이는 검사했지만, 여러 독립 연결의 동시 부하 시험은 하지 않았다.
HTTP API, 실제 업로드/다운로드/파일 삭제, AI 서비스 호출, 계정 삭제의 종단 간 시험은 포함하지 않는다.

## 남은 연동 작업과 주의사항

1. **private Storage 버킷 생성**(이후 생성됨. 백엔드는 `backend/app/clients/storage.py`에서 비공개 버킷 `replica-records`를 사용하며, 개발 환경 확인 내용은 [백엔드 README](../../backend/README.md)의 `POST /records` 행): 2026-10-09 당시 `replica-records` 버킷은 없었다. Storage API/대시보드에서 private로 만들고 파일 크기·MIME 제한을 정한다. SQL로 Storage 메타데이터를 직접 수정하지 않는다. 업로드/읽기 정책 2개는 생성했다. 경로는 `{user_id}/{record_id}/original`; 서버가 records 예약 행을 먼저 만든다. 원본 덮어쓰기는 허용하지 않는다.
2. **FastAPI API 연동**(이후 구현: `backend/app/routers/`): 구현된 Python DB 모듈을 HTTP 엔드포인트에 연결한다. persona/session 생성·조회, 업로드 예약·상태 처리, 초안 저장/조회, 위 8개 함수 호출, 작업 목록 조회는 DB 모듈에 있다. 사용자 인증은 `Database.for_user()`로 확인하고, 모든 server-role 쿼리에는 인증된 소유자 조건을 넣었다. 정상 로그인 사용자의 실제 저장·조회와 다른 사용자 접근 차단은 통합 검증이 남아 있다.
3. **삭제 worker**(이후 구현: 아래 「#123 삭제 완료와 업로드 서명 등록」, 백엔드 `DELETION_WORKER_ENABLED`): Storage API로 실제 원본 삭제 → 성공 확인 → 영향받은 프로필(출처 및 stale 콘텐츠 포함)·외부 인덱스·학습 산출물 정리 → records 및 파생 자료 삭제 → 남은 단계 0개 확인 → job 완료 순서가 필요하다. 이번 검증은 파일 없는 시험 행의 Storage 완료 표시만 모사했다. DB가 실제 파일 삭제를 확인해 주지는 않는다.
4. **대상/계정 삭제**: persona를 deleting으로 숨기고 관련 records 삭제 작업을 먼저 끝낸다. 대화·프로필과 외부 파일/인덱스/adapter까지 삭제한 다음 Auth API로 계정을 제거한다. records의 RESTRICT 외래 키와 삭제 guard는 무심코 하는 cascade 삭제를 막는다. 기존 JWT는 계정 삭제만으로 즉시 무효화되지 않으므로 세션 폐기와 민감 작업의 세션 검증도 필요하다.
5. **삭제와 기존 응답**: 원본을 삭제해도 과거 대화에 저장된 AI 답변은 자동으로 다시 쓰거나 지우지 않는다. 개인정보 삭제 정책에 따라 관련 대화 삭제/마스킹을 추가해야 한다. 이미 발급된 파일 signed URL의 취소도 RLS만으로 보장하지 못한다.
6. **임베딩/LoRA**(이후 임베딩 모델은 `nlpai-lab/KURE-v1`, 1024차원으로 정함: `ai/configs/encoding-candidate.json`, [#171 결과](../../experiments/results/2026-12-11-issue171-main-personalization-flow/README.md) 4절): 2026-10-09 당시 임베딩 모델과 차원 미정이라 pgvector의 필터된 정확 검색을 쓴다. 모델 합의와 자료량 측정 후 ANN 인덱스를 추가한다. LoRA 학습 작업/adapter 테이블과 실행은 아직 구현하지 않았다.

## 최종 점검

- 모든 public 애플리케이션 테이블 RLS 활성화, 클라이언트가 실행 가능한 public DB 함수 0개.
- 롤백 후 애플리케이션 테이블 9개 모두 0건, Auth 2명, Storage 객체 0건.
- 새 DB 구조의 보안 경고 및 외래 키 인덱스 누락 경고 없음.
- 기존 Auth 설정의 [유출 비밀번호 차단 미활성화 경고](https://supabase.com/docs/guides/auth/password-security#password-strength-and-leaked-password-protection)는 남아 있으며 설정은 변경하지 않았다.
- 성능 점검의 [미사용 인덱스 안내](https://supabase.com/docs/guides/database/database-linter?lint=0005_unused_index) 6개는 실제 서비스 데이터/트래픽이 없는 초기 상태의 참고 사항이다. 지금 삭제하지 않고 사용 패턴을 측정한 뒤 판단한다.

재검증은 운영 트래픽이 없는 개발 환경에서 postgres 권한으로 `verify_redesign.sql` 전체를 한 번에 실행한다. 실행 도중 오류가 난 연결에서는 명시적으로 ROLLBACK한다. 데이터베이스 검증 통과는 파일 삭제·계정 삭제·실제 API 연동까지 완성됐다는 뜻이 아니다.

## #124 원격 배포와 복구

대상은 개발용 Replica 프로젝트 `hfmrhmuhcbmskhjagpzg`다. 선행 이력은 `replica_db_redesign`, `weekend_db_integration`, `guard_llm_request_id`, `expire_chat_stages_v2`이며 기존 `records`·`personas`, 서버 역할 권한, 수정 시각·자료 무효화 트리거가 있어야 한다.

1. `supabase_migrations.schema_migrations`와 컬럼·함수 카탈로그를 읽어 `replica_record_metadata_121`이 적용되지 않았는지 확인한다. 이미 적용됐다면 원본 패치를 다시 실행하지 않고 적용 이력·정의를 비교한다.
2. Supabase MCP `apply_migration`의 이름을 `replica_record_metadata_121`로 지정하고 `record_metadata.sql` 전체를 한 번 적용한다. CLI migrations 디렉터리는 아직 구성되지 않아 이 SQL은 배포 보관본으로 관리한다. MCP가 발급한 version, Git 커밋, 검증 결과를 PR #124에 기록한다.
3. SQL Editor 또는 MCP `execute_sql`에서 `verify_record_metadata.sql` 전체를 실행한다. 마지막 ROLLBACK은 시험 계정·행을 되돌리고 이미 적용한 스키마는 유지한다.
4. 서버 키·임시 계정 두 개로 PostgREST의 두 RPC, 22023·P0002·55000 응답, 매번 변경되는 `updated_at`, 다른 계정 접근 차단과 사용자 토큰의 컬럼 조회를 확인한다. 키·JWT는 로그에 쓰지 않고 시험 계정·행을 정리한다.
5. #128의 실제 예약→서명 PUT→업로드 확인 흐름까지 확인한 뒤 백엔드를 활성화한다. `NOTIFY pgrst, 'reload schema'`는 패치에 포함되며 실제 RPC 응답으로 재로딩을 확인한다.

배포 장애 시 백엔드 코드와 활성화를 이전 버전으로 되돌린다. 새 nullable 컬럼·RPC는 유지해 새로 저장된 호칭·화자를 보존한다. 이미 성공한 패치를 다시 실행하거나 컬럼을 DROP하는 방식으로 복구하지 않는다. 스키마 자체의 수정이 필요하면 데이터를 보존하는 별도 증분 패치로 처리한다.

로컬 검증은 Node.js와 고정된 `@electric-sql/pglite@0.3.14`를 사용한다. 저장소 루트에서 다음을 실행한다.

```powershell
npm install --prefix .cache/db-check --no-package-lock --no-save @electric-sql/pglite@0.3.14
node infra/supabase/tests/verify_record_metadata.mjs .cache/db-check/node_modules/@electric-sql/pglite/dist/index.js
```

검증기는 합성 Auth·역할을 만들고, 저장소의 테이블 정의·수정시각·무효화 트리거·RLS 정책을 사용한다. 패치 전에 삽입한 기존 행의 보존과 패치 뒤 롤백 검증을 확인한다. GPU·앱 연결과 여러 PostgreSQL 세션의 동시 실행은 이 로컬 검증 범위 밖이다.

## #123 삭제 작업 시작과 인수

`20261201114529_deletion_job_workflow.sql`은 동일 기록의 삭제 요청 재사용, 처리할 작업 선점, 현재 작업자의 임대 갱신, 실패 작업 수동 재개를 준비하는 증분이다. `request_record_deletion`은 기록 행이 사라졌어도 검증된 소유자의 열린 작업이 있으면 반환한다. 새 RPC 세 개는 `service_role` 전용이다. 직접 조회하는 `authenticated` 역할은 필요한 공개 컬럼을 명시해야 하고, worker 소유 토큰은 조회할 수 없다.

`verify_deletion_job_workflow.sql`은 DB 소유자 연결에서 실행하는 롤백형 검증이다. 같은 요청의 재호출, 재시도 대기 건과 흡수된 작업 제외, 유효한 임대의 중복 인수 차단, 오래된 임대 교체, 고아 실패 작업 회수와 사용자 간 접근 차단을 확인한다.

저장소 루트에서 앞서 설치한 PGlite 0.3.14로 `node infra/supabase/tests/verify_deletion_job_workflow.mjs .cache/db-check/node_modules/@electric-sql/pglite/dist/index.js`를 실행하면 기존 저장소 SQL과 새 증분을 적용한 로컬 DB에서 재현할 수 있다.

2026-12-01 개발 Supabase에 `20261201131420 deletion_job_workflow_123`으로 적용했고 원격 롤백 검증을 통과했다. `service_role`만 새 RPC를 실행할 수 있고, `authenticated`는 작업 상태를 조회할 수 있지만 `lease_token`은 조회할 수 없다.

## #123 삭제 완료와 업로드 서명 등록

`20261201134136_deletion_completion_and_upload_fence.sql`은 위 작업 선점 증분에 이어 적용한다. 새 건은 서명이 가장 늦게 만료되는 시각에 5분을 더한 뒤 Storage API로 한 번 더 원본을 정리하고, DB가 객체 부재를 확인해야 다음 단계로 넘어간다. 서명 기록이 없는 이전 건과 기존 작업의 `manifest`에는 2시간의 기존 서명 상한과 같은 5분의 여유를 적용한다. 만료 대기는 실패 횟수에 포함하지 않는다.

1. #128의 최초 예약·재예약·갱신에서 `create_upload`가 성공한 뒤 `await user_db.register_record_upload(record_id, expires_at=upload.expires_at)`을 호출한다. 삭제가 먼저 처리된 `NotFoundError`는 404, DB 이용 불가는 503으로 응답한다. 두 경우 모두 받은 서명을 폐기한다. `upload`가 없는 응답은 등록을 생략한다.
2. 기존 서명 발급 경로가 종료되고 기존 서명의 최대 수명과 여유 시간이 지난 뒤 개발 환경에서 실제 파일로 확인한다. 등록 전 삭제·등록 후 삭제, 만료 직전에 시작한 PUT의 완료 시각과 대기 후 다시 지워지는지까지 확인한 뒤 작업 처리를 연결한다.
3. 백엔드 작업 스케줄러에서 `await DeletionWorker(database).run_once()`를 호출한다. 작업자는 Storage API를 통해 객체를 삭제한다. DB는 원본 부재 확인 후 출처·전사·프로필·색인 및 해당 범위의 행을 정리한다. 기록만 삭제할 때 과거 대화는 보존한다. 계정 삭제는 DB 정리 이후 Auth Admin API로 진행하고 Auth 사용자 연결이 제거돼야 완료된다.

#134의 개인화 테이블이 있으면 해당 스냅샷과 연결된 분석 시도·노드·색인·근거도 함께 정리한다. 기존 외부 색인·adapter 단계가 표시된 작업은 서비스가 연결될 때까지 단계가 남는다. HTTP 삭제 경로와 스케줄러의 연결은 백엔드 배포 작업이다.

`verify_deletion_job_workflow.mjs`는 두 증분의 롤백 검증을 이어서 실행한다. 세 번째 인자에 #134 브랜치의 `infra/supabase` 경로를 주면 개인화 테이블을 적용한 경우도 검사한다. `verify_deletion_completion.sql`은 Storage 객체가 남는 경우를 모사하기 위해 합성 Storage 테이블에 직접 쓰므로 폐기 가능한 로컬 DB에서 실행한다. 실제 Storage 객체는 Storage API로 다룬다.
