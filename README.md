# Replica

고인의 대화·음성 기록을 바탕으로 개인화된 텍스트·음성 대화를 나누는 AI 트윈 챗봇 앱입니다.

![Flutter 3.47.5](https://img.shields.io/badge/Flutter-3.47.5-02569B?logo=flutter&logoColor=white)
![Python 3.12](https://img.shields.io/badge/Python-3.12-3776AB?logo=python&logoColor=white)
![FastAPI 0.142.1](https://img.shields.io/badge/FastAPI-0.142.1-009688?logo=fastapi&logoColor=white)
![Supabase](https://img.shields.io/badge/Supabase-PostgreSQL%20%2B%20pgvector-3FCF8E?logo=supabase&logoColor=white)

종합설계프로젝트1 13팀 레플리카입니다. 프로젝트 주제는 **고인의 대화·음성 기록을 활용하는 AI 트윈 챗봇 서비스**입니다. 사용자가 제공한 기록으로 개인화된 텍스트·음성 대화를 나누는 앱을 구현했습니다.

**바로가기**

- [시연 영상](docs/media/replica-demo.mp4)
- [최종 발표 PDF](docs/presentations/2026-12-12-final.pdf)
- [UCWIT 논문](docs/reports/ucwit2026/UCWIT2026_Replica.pdf)
- [포스터](docs/reports/ucwit2026/poster.pdf)
- [최종 자료 전체 목록](docs/materials.md#최종-산출물)
- [AI 활용 기록](docs/ai-usage.md)

## 주요 기능

- **로그인·회원가입**: Supabase Auth로 계정을 만들고 로그인합니다.
- **기록 관리**: 기록 파일을 업로드하고, 카카오톡 대화는 화자와 제공자를 선택합니다. 업로드한 기록의 텍스트를 확인·수정한 뒤 확정합니다.
- **말투 프로필**: 확정한 기록을 자동으로 분석해 대화 상대의 말투 프로필을 만듭니다.
- **텍스트 대화**: 확정한 기록에서 근거를 찾아 답하고, 답변에 AI 생성 표시와 근거 기록(파일명·날짜·발췌)을 함께 보여 줍니다.
- **음성 대화**: 음성으로 질문하면 글로 바꿔 답하고, 답변을 합성 음성으로 들려줍니다.
- **대화 이력과 삭제**: 지난 대화를 이어 가거나 지우고, 기록·대화 상대·계정을 삭제합니다.

## 화면

시연 영상에서 가져온 장면입니다. 화면의 대화와 기록은 가상 가족 기록으로 만든 합성 예시입니다.

| 텍스트 대화 | 근거 기록 | 음성 입력 | 합성 음성 재생 |
| --- | --- | --- | --- |
| <img src="docs/media/screenshots/chat-text-answer.png" alt="텍스트 대화 답변과 AI 생성 표시" width="200"> | <img src="docs/media/screenshots/chat-evidence-record.png" alt="답변에 사용한 근거 기록 발췌" width="200"> | <img src="docs/media/screenshots/chat-voice-input.png" alt="음성 대화 녹음 화면" width="200"> | <img src="docs/media/screenshots/chat-voice-playback.png" alt="답변 합성 음성 재생" width="200"> |

## 시스템 구성

```mermaid
flowchart TB
    app["Replica 앱<br/>Flutter"]

    subgraph be["Backend · FastAPI"]
        direction LR
        api["REST API<br/>대화·기록<br/>대화 상대·삭제"]
        worker["말투 분석 작업자<br/>별도 프로세스"]
        enc["KURE-v1 임베딩 (CPU)<br/>기록 색인<br/>질의 인코딩"]
        api --- enc
        worker --- enc
    end

    eleven["ElevenLabs<br/>대화 음성 STT·TTS"]

    subgraph gpu["AI 서버 · 학교 GPU (Slurm)"]
        direction LR
        gen["Qwen3-8B<br/>답변 생성"]
        prof["Qwen3-32B-AWQ<br/>말투 프로필<br/>분석·병합"]
    end

    subgraph supa["Supabase"]
        direction LR
        auth["Auth<br/>로그인·가입<br/>JWT 발급"]
        storage[("Storage<br/>기록 원본 파일")]
        db[("PostgreSQL + pgvector<br/>대화·기록<br/>말투 프로필<br/>검색 청크<br/>RLS 적용")]
    end

    app -- "REST API, Bearer JWT" --> api
    api -- "음성 전사·합성" --> eleven
    api -- "근거·프로필 포함 답변 요청" --> gen
    worker -- "기록 분석 요청" --> prof
    api -- "저장·조회·근거 검색" --> db
    worker -- "작업 조회·결과 저장" --> db
    api -- "토큰 확인" --> auth
    api -- "업로드 확인·원본 읽기" --> storage
    app -- "로그인·가입" --> auth
    app -- "서명 URL로 원본 업로드" --> storage
```

- 앱은 로그인·가입만 Supabase Auth와 직접 처리하고, 나머지 요청은 백엔드 API를 거칩니다. 기록 원본은 백엔드가 발급한 서명 URL로 Storage에 올립니다.
- 백엔드는 확정한 기록을 KURE-v1으로 색인해 질문과 관련된 근거를 찾고, 학교 GPU의 Qwen3-8B에 답변을, Qwen3-32B-AWQ에 말투 프로필 분석을 요청합니다.
- 대화 음성의 인식(STT)과 합성(TTS)은 백엔드 설정으로 ElevenLabs를 사용합니다.

### 기록 처리 흐름

업로드한 기록 원본이 확정되고 색인·말투 프로필에 반영되어 답변에 쓰이기까지의 흐름입니다. 텍스트 기록은 업로드 처리에서 자동 확정되고, 수정한 초안은 앱에서 검토해 확정합니다.

```mermaid
flowchart TD
    up["원본 업로드<br/>앱 → Supabase Storage<br/>서명 URL"] --> parse["업로드 확인<br/>텍스트 처리<br/>백엔드 API"]
    parse --> auto["텍스트 기록<br/>자동 확정<br/>백엔드 API"]
    parse --> review["수정 초안<br/>검토·확정<br/>앱 · 백엔드 API"]
    auto --> queue["말투 분석 작업 접수<br/>백엔드 API → PostgreSQL"]
    review --> queue
    queue --> index["청크 분할·색인<br/>분석 작업자<br/>KURE-v1 → pgvector"]
    index --> prof["프로필 분석·병합<br/>분석 작업자 →<br/>Qwen3-32B-AWQ<br/>학교 GPU"]
    prof --> pub["말투 프로필 저장<br/>분석 작업자 → PostgreSQL"]
```

### 대화 흐름

사용자의 질문이 근거 검색과 답변 생성을 거쳐 앱에 표시되기까지의 흐름입니다. 음성 대화는 질문 인식과 답변 합성에 ElevenLabs를 사용합니다.

```mermaid
flowchart TD
    ask["질문 입력<br/>앱 · 음성은<br/>ElevenLabs STT"] --> enc["질문 인코딩<br/>백엔드 API<br/>KURE-v1"]
    enc --> search["근거 청크 검색<br/>백엔드 API →<br/>pgvector"]
    search --> gen["답변 생성<br/>근거·프로필 포함<br/>백엔드 API →<br/>Qwen3-8B<br/>학교 GPU"]
    gen --> show["AI 답변 표시<br/>앱 · AI 표시와<br/>근거 기록"]
    gen --> tts["답변 음성 합성<br/>백엔드 API →<br/>ElevenLabs TTS"]
    tts --> play["음성 재생<br/>앱"]
```

## 기술 스택

| 구분 | 사용 기술 |
| --- | --- |
| 앱 | Flutter 3.47.5, Dart SDK `^3.13.4`, `supabase_flutter` 2.18.0 |
| 백엔드 | Python 3.12, FastAPI 0.142.1 |
| DB·인증·파일 | Supabase(PostgreSQL + pgvector, RLS, Auth, Storage) |
| AI | Qwen3-8B(답변 생성), Qwen3-32B-AWQ(말투 프로필 분석), KURE-v1(임베딩) |
| 음성 | ElevenLabs STT `scribe_v2`, TTS `eleven_flash_v2_5` |
| 협업 자동화 | GitHub Actions(백엔드·AI 테스트), GitHub↔Notion 동기화, Discord 알림 |

## 디렉토리 구조

| 경로 | 용도 |
| --- | --- |
| [`mobile/`](mobile/README.md) | Flutter 앱, 화면, 녹음·재생, API 연동 |
| [`backend/`](backend/README.md) | FastAPI 기반 사용자·기록·대화 API, 외부 STT·TTS 연동 |
| [`ai/`](ai/README.md) | 학교 GPU의 LLM 추론 및 개인화 코드 |
| [`contracts/`](contracts/README.md) | 앱↔백엔드↔AI 요청·응답 명세 |
| [`experiments/`](experiments/README.md) | 모델·개인화·음성 처리 비교 실험 |
| [`infra/`](infra/supabase/README.md) | Supabase 스키마·정책·검증 SQL(`infra/supabase/`) |
| [`docs/`](docs/README.md) | 요구사항, 설계 문서, 기술 결정, 회의록, 발표 자료·논문, 협업·자료 안내 |
| [`scripts/`](scripts/README.md) | GitHub↔Notion 동기화 등 협업 자동화 스크립트 |

## 팀

역할은 [CONTRIBUTING.md](CONTRIBUTING.md)의 역할표를 따릅니다.

| 이름 | 역할 |
| --- | --- |
| 김태환 | PM, 협업 도구·공통 CI, AI 개발·통신 |
| 김민균 | Flutter 프론트엔드, 화면 기획서 |
| 윤서준 | 프론트엔드와 백엔드의 API·통신 연동 |
| 임재성 | DB 설계·저장·조회 모듈 |

## 개발 시작 순서

1. 위 표에서 작업할 파트의 README를 확인합니다.
2. 연동 작업은 [요청·응답 명세](contracts/README.md)와 [앱↔백엔드 API 명세](contracts/app-backend/api-spec.md)를, 실험 결과는 [실험 색인](experiments/README.md)을 참고합니다.
3. 변경 사항은 [CONTRIBUTING.md](CONTRIBUTING.md)와 계약 문서에 따라 이슈·PR에서 기록·합의하고 검증 결과를 공유합니다.

협업 안내는 [CONTRIBUTING.md](CONTRIBUTING.md)를 참고하세요. 합의한 도구·버전은 [개발 환경](docs/development-environment.md)에 기록합니다.
실제 개인 기록·녹음, 비밀 값, 모델 가중치·체크포인트는 커밋하지 않습니다.

## 팀 작업 안내

- [Notion 프로젝트 허브](https://app.notion.com/p/3ee54b33957f808f879fc8b85e37e5bc): 작업 보드, 캘린더·간트, 마일스톤, 자료실
- [팀 Drive](https://drive.google.com/drive/folders/1mWkROL5Lj1PcriPdHs3MBy--TSxXpOhg): 수업 자료, 계획서·보고서, 발표 파일, 제출 증빙, 팀·멘토 회의 자료
- [자료 보관 기준](docs/materials.md): 원본 위치·최종본·갱신 및 제출 기준
- [문서 모음](docs/README.md): 역할·협업, 개발 환경, AI 활용, 일정, 회의록
- [AI 활용 기록](docs/ai-usage.md): AI 활용 기준과 파트별·산출물별 활용 범위
- [이슈 등록](https://github.com/Aurelia-aurity/Replica/issues/new/choose): 작업 또는 버그 템플릿 선택

개발·문서 작업은 이슈 → 작업 브랜치 → PR → 리뷰 → Merge commit 순서로 진행합니다. 수업 제출은 Drive 보관과 별도로 수행합니다.

## 기간과 상태

- 기간: 2026년 9월~12월 (수행계획 발표 2026-09-21, 최종 발표 2026-12-12)
- 상태: 2026년 12월 12일 최종 발표를 마쳤습니다. 프로젝트 계획의 기준은 팀 Drive에 보관한 최종 수행계획서 PDF이고, 일정은 [프로젝트 일정](docs/project-schedule.md)에 정리했습니다.
- 최종 자료: 발표 자료, 시연 영상, 논문, 포스터 등은 `docs/`에 수록되어 있으며 전체 목록은 [자료 안내](docs/materials.md#최종-산출물)에서 확인할 수 있습니다.
