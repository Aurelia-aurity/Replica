# API Contracts

앱·백엔드·DB·AI 서버 사이의 요청·응답 형식과 오류 규칙을 파트 간 연동 약속으로 관리합니다.

## 한눈에 보기

| 구성 | 설명 |
| --- | --- |
| [`app-backend/`](app-backend/) | 앱 ↔ 백엔드 API 명세 |
| [`backend-db/`](backend-db/) | 백엔드 ↔ DB 함수 명세와 개인화 생명주기 |
| [`backend-ai/`](backend-ai/) | 백엔드 ↔ AI 통합 명세, 호출 순서, 합의 상태, 합성 예제 검사 스크립트 |
| [`baseline/`](baseline/) | 백엔드 ↔ AI 초기 초안과 요청·성공·오류 JSON Schema |
| [`tests/`](tests/) | baseline JSON Schema와 예제 검사 |
| [`requirements-test.txt`](requirements-test.txt) | 검사용 의존성 |

## 빠르게 실행·확인

저장소 루트에서 `requirements-test.txt`의 의존성을 설치한 환경에서 실행합니다.

```sh
python3 -m unittest discover -s contracts/tests -v
python3 contracts/backend-ai/verify_contract.py --baseline-dir contracts/baseline
```

## 문서 안내

- [초안](#초안): baseline 호출 계약과 검증 명령
- [백엔드↔AI 고도화 합의안](#백엔드ai-고도화-합의안): 통합 명세와 합성 문서 검사
- [호출 순서와 curl 예제](backend-ai/api-call-flow.md), [합의 상태·미검증 항목](backend-ai/review-status.md)
- 구현: [백엔드 README](../backend/README.md), [DB 구조와 검증](../infra/supabase/README.md)

---

| 구간 | 명세 |
| --- | --- |
| 앱 ↔ 백엔드 | [app-backend/api-spec.md](app-backend/api-spec.md) |
| 백엔드 ↔ DB | [backend-db/api-spec.md](backend-db/api-spec.md), [개인화 생명주기](backend-db/personalization-lifecycle.md) |
| 백엔드 ↔ AI | [backend-ai/api-spec.md](backend-ai/api-spec.md)(통합 명세), [baseline/](baseline/README.md)(초기 초안과 JSON Schema) |

각 명세 안의 항목별 구현·제안·합의 상태는 해당 문서를 따릅니다.
초기(baseline 구현 전)에는 텍스트 대화 요청·응답과 AI 생성 표시, 음성 입력·출력 형식, 오류·타임아웃 처리, 스트리밍 여부, 합성 요청·응답 예시를 합의 대상으로 잡았습니다.
OpenAPI 등 생성형 명세를 도입할 때 관리 원본과 생성 절차를 하나로 정해 중복 편집을 피합니다.

## 초안

- [백엔드↔AI baseline 호출 계약](baseline/README.md): #15 요청·응답·오류 규격,
  대화 이력·처리 한도·타임아웃 책임과 합성 예제. 담당자 합의 전이며 API 구현은 포함하지 않습니다.
- 구조 규격은 baseline의 JSON Schema를 원본으로 관리합니다.
  검증: `python3 -m unittest discover -s contracts/tests -v`

## 백엔드↔AI 고도화 합의안

- [통합 호출 명세](backend-ai/api-spec.md): baseline·명세 분석·결과 통합·개인화 대화의 입출력과 담당 경계.
- [호출 순서와 curl 예제](backend-ai/api-call-flow.md), [합의 상태·미검증 항목](backend-ai/review-status.md).
- 고도화까지 호출 형태를 합의하고 구현은 baseline부터 진행합니다. 이전 baseline 문서와 달라지는 수동 재시도·공유 동시 처리 규칙은 통합 명세에 명시했으며, 팀 합의 전입니다.
- 합성 문서 검사: `python3 contracts/backend-ai/verify_contract.py --baseline-dir contracts/baseline` (기존 `contracts/requirements-test.txt` 의존성 사용).
