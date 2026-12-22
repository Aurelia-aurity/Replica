# Replica Mobile

사용자가 기록을 올리고 대화 상대와 텍스트·음성으로 대화하는 레플리카의 Flutter 앱입니다.

담당: 김민균(Flutter 프론트엔드, 화면 기획서)

## 한눈에 보기

| 구성 | 설명 |
| --- | --- |
| [`lib/`](lib/) | 화면별 코드(`auth`·`home`·`chat`·`history`·`profile`·`records`·`settings`)와 공통 전송 계층(`services`) |
| [`test/`](test/) | 화면 흐름·키보드 영역·환경 설정·서비스 어댑터 검사 |
| [`config/`](config/) | 실행 모드별 설정(`dev.android.json`·`dev.local.json`)과 실제 인증·스테이징·운영 예시 |
| [`.run/`](.run/) | Android Studio 공유 실행 설정(실제 인증·더미) |
| [`pubspec.yaml`](pubspec.yaml) | 앱 의존성과 Flutter 프로젝트 설정 |
| 화면별 문서(`SC*.md`, 예: [SC01.md](SC01.md)), [RECORDS.md](RECORDS.md) | 화면별 구현 범위와 검증 기록 |

## 빠르게 실행·확인

저장소 루트에서 `mobile` 폴더로 이동해 더미 실행으로 화면을 확인하고 테스트를 실행합니다.

```powershell
cd mobile
flutter pub get
flutter run -d <기기ID> --dart-define-from-file=config/dev.local.json
flutter test
```

## 문서 안내

- [문서](#문서): 화면별·공통 문서 목록
- [개발 환경](#개발-환경)과 [실행과 환경 설정](#실행과-환경-설정): Flutter 버전, 인증 모드별 설정 파일
- [현재 화면과 동작](#현재-화면과-동작)과 [구조와 동작](#구조와-동작): 구현 범위와 `lib/` 구성
- [직접 실행 및 검증](#직접-실행-및-검증): 포맷·분석·테스트·웹 빌드 명령과 최근 검증 결과
- 관련 계약: [앱 ↔ 백엔드 API 명세](../contracts/app-backend/api-spec.md), [화면 기획서 ver.2](<../docs/requirements/레플리카 화면 기획서_ver.2.pdf>)

---

레플리카의 Flutter 앱입니다. SC-01 로그인·회원가입, SC-02 홈, SC-03~SC-06 기록 관리, SC-07 말투 프로필, SC-08 AI 생성 안내, SC-09 텍스트 대화, SC-10 음성 대화, SC-11 대화 이력, SC-12 설정·계정, SC-13 프로필 만들기·이름 수정의 화면과 API 호출 코드를 구현했습니다.

실행 방식은 인증 모드에 따라 두 가지입니다.

- **더미 실행**(`AUTH_MODE=preview`, dev 전용, `config/dev.android.json`·`config/dev.local.json`): 더미 인증과 메모리·합성 데이터를 사용하는 미리보기입니다. 대화는 이번 로그인 동안 메모리에 보관하며 앱 재시작·로그아웃·계정 전환 시 초기화됩니다. 마이크와 실제 음성 합성·출력을 사용하지 않고, 기록의 전사문·반영 결과도 합성 예시입니다.
- **실제 로그인**(`AUTH_MODE=supabase`, `config/auth.local.json`): Supabase SDK를 초기화해 로그인하고, 설정한 백엔드의 대화방·대화·대화 상대·기록 API를 호출합니다. 로컬 개발 환경(로컬 Supabase·백엔드)에서 웹 앱으로 로그인해 홈·대화 화면과 인용 근거 표시를 보는 흐름은 #171에서 수동으로 확인했습니다([결과](../experiments/results/2026-12-11-issue171-main-personalization-flow/README.md)). 실기기·운영 환경은 확인하지 않았습니다.

## 문서

화면별 구현 범위, 서버와 맞출 항목, 검증 범위는 아래 문서에 있습니다.

| 문서 | 내용 |
| --- | --- |
| [SC01.md](SC01.md) | SC-01 로그인·회원가입 기획서의 최신 반영 내용 |
| [SC13.md](SC13.md) | SC-02 홈 대화 상대 카드, SC-07 말투 프로필(분석 상태·다시 분석·나를 부르는 호칭), SC-13 이름 입력·수정, 서버 통신(PR #117에서 제안해 백엔드에 구현된 API 포함)과 남은 작업 |
| [RECORDS.md](RECORDS.md) | SC-03~SC-06 기록 관리 전체(#9): 기록 탭·파일 선택·업로드(진행률·취소)·카카오톡 화자/제공자 선택·상태 자동 확인, 기록 API 연결, 상태 표시 기준과 서버와 합의가 필요한 항목 |
| [SC05.md](SC05.md) | SC-05 전사 확인(#10): 구간별 전사·타임스탬프·화자 표시, 원본 음성 재생과 구간 이동, 전사 수정·확정·충돌 처리, 개인화 반영 상태. 기록 목록에서 파일을 탭해 진입 |
| [SC06.md](SC06.md) | SC-06 기록·계정 삭제(#11): 삭제 확인·단계별 진행·부분 실패·잔여 항목, 세션·로컬 데이터 정리 |
| [SC09.md](SC09.md) | SC-09 텍스트 대화: 근거 기록·근거 없음 표시, 응답 메타데이터, 턴별 TTS 호출과 재생 안내 |
| [SC10.md](SC10.md) | SC-10 음성 대화: 마이크 권한, 녹음·음성 API 호출, 답변·음성 재생과 검증 범위 |
| [SC11.md](SC11.md) | SC-11 대화 이력(#12): 홈 최근 대화·날짜별 목록, 이어가기·삭제·재시도, 대화방 API 연동과 남은 제약 |
| [SC12.md](SC12.md) | SC-12 설정·계정(#103): 메뉴 동작·동의 내역 조회·남은 합의와 화면 검증 |

| 공통 문서 | 내용 |
| --- | --- |
| [AUTH.md](AUTH.md) | 이슈 #4의 Flutter 앱 기반에 더한 #8 프론트엔드 인증 흐름, 합성 시험 계정과 인증 검증 범위 |
| [AUTH_CONTRACT.md](AUTH_CONTRACT.md) | 가입 결과·인증 오류·401 처리와 검증 범위 |
| [AUTH_VALIDATION.md](AUTH_VALIDATION.md) | 이슈 #8 인증과 #125 인증 메일 재전송의 날짜별 검증 기록 |
| [VOICE_VALIDATION.md](VOICE_VALIDATION.md) | 실제 음성 계약·중단 처리·실기기 10회 측정 절차와 미검증 항목 |
| [VALIDATION.md](VALIDATION.md) | 이슈 #4의 Android 한글 입력·데모 응답 확인 기록과 캡처 |

전사 재시도·원본 음성 조회 API는 미정이라 실제 로그인에서는 요청하지 않습니다. 계정 삭제와 삭제 작업 재시도는 #132의 계약에 맞춰 백엔드의 `DELETE /account`·`POST /deletion-jobs/{id}/retry`(#157에서 병합)를 호출합니다([SC06.md](SC06.md)).

## 개발 환경

- Flutter **3.47.5 stable** (revision `6a19cca564`)
- Dart **3.13.4** (위 Flutter SDK에 포함)
- Android: Android Studio, Android SDK, 에뮬레이터 또는 USB 디버깅 기기
- iOS: macOS, Xcode, iOS 시뮬레이터 또는 서명 가능한 기기

저장소 루트에서 아래 명령을 실행합니다.

```powershell
cd mobile
flutter --version
flutter doctor -v
flutter pub get
flutter devices
```

`flutter doctor -v`에서 사용하는 플랫폼의 도구 설치 상태를 확인하세요.

## 실행과 환경 설정

Android Studio에서 `mobile`을 프로젝트로 열면 기본 `main.dart` 실행은 `config/auth.local.json`을 사용합니다. `main.dart (더미)`를 선택하면 기존 미리보기 계정으로 실행합니다. 공유 실행 설정은 `.run/`에 있습니다.

`config/auth.local.json`이 없으면 `config/auth.example.json`을 복사하고 Supabase URL·publishable key·백엔드 주소를 입력하세요. 로컬 설정 파일은 Git에서 제외됩니다.

```powershell
# 실제 인증
flutter run -d <기기ID> --dart-define-from-file=config/auth.local.json

# 더미 실행. Android 에뮬레이터 실행 후 flutter devices에서 기기 ID 확인
flutter emulators
flutter emulators --launch <에뮬레이터ID>
flutter run -d <기기ID> --dart-define-from-file=config/dev.android.json

# 더미 실행. iOS 시뮬레이터 / Chrome / Windows
flutter run -d <기기ID> --dart-define-from-file=config/dev.local.json
```

| 설정 | 용도 | 백엔드 주소 |
| --- | --- | --- |
| `config/auth.local.json` | 실제 Supabase 인증, 로컬 전용 | 시험 백엔드 주소 입력 |
| `config/dev.android.json` | Android 에뮬레이터에서 호스트 PC 접근 | `http://10.0.2.2:8000` |
| `config/dev.local.json` | iOS 시뮬레이터·웹·데스크톱 | `http://localhost:8000` |
| `config/staging.example.json` | 스테이징 설정 예시 | HTTPS 예시 주소 |
| `config/prod.example.json` | 운영 설정 예시 | HTTPS 예시 주소 |

더미 설정인 `dev.android.json`과 `dev.local.json`은 `APP_ENV=dev`, `AUTH_MODE=preview`를 명시합니다. 실제 인증 설정은 `AUTH_MODE=supabase`를 사용합니다. URL과 키가 모두 비어 있으면 인증 미설정 화면을 표시하며, 유효한 설정을 입력하면 Supabase SDK를 초기화합니다.

실제 휴대폰에서는 localhost가 휴대폰 자체를 가리킵니다. PC와 같은 네트워크의 PC 주소로 덮어쓰세요.

```powershell
flutter run -d <기기ID> --dart-define=APP_ENV=dev --dart-define=AUTH_MODE=preview --dart-define=BACKEND_BASE_URL=http://192.168.0.10:8000
```

스테이징·운영 예시의 도메인은 실제 서버가 아닙니다. 실제 HTTPS 주소를 지정해야 합니다.

```powershell
flutter run -d <기기ID> --dart-define=APP_ENV=prod --dart-define=BACKEND_BASE_URL=https://your-api.example.com
```

`APP_ENV`는 `dev`, `staging`, `prod`만 허용하며 스테이징·운영에서는 HTTPS를 요구합니다. 설정은 빌드 시 반영되므로 변경 후 앱을 다시 실행해야 합니다. URL에 인증 정보·쿼리·프래그먼트를 넣지 마세요. 앱 설정에 비밀 API 키를 넣지 않습니다. Android 디버그 빌드는 로컬 HTTP 백엔드를 허용합니다.

미리보기에서는 `MemoryConversationService`를 사용합니다. 실제 인증 모드로 로그인하면 `AuthGate`가 `HttpConversationService`를 선택하고 설정된 백엔드 주소에 JWT를 전달합니다. 서버 통합 검증과 Android 네트워크 정책·iOS ATS·웹 CORS는 해당 실행 환경에서 확인해야 합니다.

## 현재 화면과 동작

화면·연동 참조 문서는 [화면 기획서 ver.2](<../docs/requirements/레플리카 화면 기획서_ver.2.pdf>)와 저장소의 [앱 ↔ 백엔드 API 명세](../contracts/app-backend/api-spec.md)입니다. API의 구현·제안·미정 상태는 해당 명세를 따릅니다. 아래는 현재 구현 범위이며 실제 서버 연결 완료를 의미하지 않습니다.

| 화면 | 현재 구현 |
| --- | --- |
| SC-02 홈 | 대화 상대 카드(이름, SC-07 진입, 대화 버튼, 대화 상대가 없으면 "프로필을 만들어 주세요"와 SC-13 진입), 텍스트·음성 대화 진입, 최근 대화·대화 이력 탭 연결 |
| SC-08 AI 생성 안내 | 새 대화마다 안내 시트, 이해 확인 체크, 닫기·대화 시작 |
| SC-09 텍스트 대화 | 고정 AI 안내·응답 배지, 입력·전송·오류·재시도·수정, 근거 기록·미제공·근거 없음 구분, TTS·재생 |
| SC-10 음성 대화 | 권한 안내, 녹음·취소·시간 제한, 음성 질문 전송·인식 결과·답변, 처리 상태·응답 시간, 합성 음성 안내·재생·일시정지·위치 이동 |
| SC-11 대화 이력 | 날짜별 목록·상세·이어가기, 새 대화 방식 선택, 삭제 확인·취소·실패 재시도, 빈 목록·로딩·오류 |
| SC-07 말투 프로필 | 프로필 항목·분석 상태 표시, 실패·`unknown`·`stale` 뒤 다시 분석, 분석 중 자동 확인(임시 15초·10분), 나를 부르는 호칭 편집. 백엔드의 `GET /personas/{id}/style-profile`·`POST /personas/{id}/style-profile/analysis`·`PATCH /personas/{id}` 사용 |
| SC-13 프로필 만들기·이름 수정 | 대화 상대 생성(`POST /personas`)과 표시 이름 수정(`PATCH /personas/{id}`), 공백 제거·50자·빈 값 저장 불가, 중복 저장 방지, 실패 시 입력 유지·재시도 |
| SC-12 설정·계정 | 계정 카드·메뉴 UI, 홈 계정 아이콘·설정 탭 진입, AI 안내 재열람, 말투 프로필(SC-07·SC-13) 진입, 기록별 동의 내역(`GET /records`, 파일명·동의 시각, 로딩·빈 목록·정보 미제공·실패·재시도·추가 조회), 로그아웃 확인, 계정 삭제 진입 |

앱은 로그인 화면에서 시작합니다. 로그인 후 홈에서 텍스트 또는 음성 대화 버튼을 누르면 상대에게 확정된 기록이 있는지 확인한 뒤(서버 반영 전이어도 됨, #137)(없으면 기록 탭 이동 안내, 데모 제외) AI 안내를 표시하고, 이해 확인 후 선택한 방식으로 새 대화를 엽니다. 안내 시트는 배경 탭·아래로 드래그·뒤로 버튼으로 닫히지 않고 ‘닫기’로만 취소할 수 있습니다. 확인 시각은 미리보기에서 메모리에 유지하며, HTTP 구현에서는 대화방 생성 시 `ai_notice_ack_at`으로 전송합니다. 실제 서버 저장 여부는 통합 검증이 필요합니다.

대화방 안의 텍스트·음성 전환 버튼은 제공하지 않습니다. 홈이나 대화 이력에서 새 대화를 만들 때 방식을 선택합니다. 더보기 버튼으로 AI 생성 안내를 다시 볼 수 있습니다. 기획서의 주황색 번호와 설명 영역은 앱 UI에 포함하지 않습니다.

홈의 대화 상대는 SC-13에서 이름을 정한 `GET /personas`의 활성 대화 상대입니다. 더미 인증도 대화 상대 없이 시작합니다. 여러 명이면 홈 카드에서 고를 수 있고, 고른 상대의 `persona_id`로 대화방을 만들어 표시 이름과 대화 대상이 일치합니다. 대화를 열 때는 그 대화 상대의 지금 이름을 제목으로 쓰므로, 이름을 바꾸면 기존 대화도 새 이름으로 열립니다. 이름을 확인할 수 없으면 대화를 시작하거나 열지 않습니다. 최근 대화와 대화 이력은 현재 사용자의 대화 서비스를 조회합니다. 기록 탭은 더미 인증에서 업로드·목록 미리보기를, 실제 로그인에서 고른 대화 상대의 백엔드 기록 API를 사용합니다. 설정 탭과 홈 계정 버튼은 SC-12로 연결합니다. 현재 계정 이메일과 Supabase 가입일(제공된 경우), 기존 로그아웃과 계정 삭제(기록 삭제와 같은 확인·진행 화면)를 제공하며 미리보기에서는 세션 만료를 재현할 수 있습니다. 대화 상대 목록을 불러오는 중에는 계정 삭제를 시작하지 않고 잠시 후 다시 시도하라는 안내만 보여 줍니다. 실제 계정은 `DELETE /account`로 계정 삭제를 요청합니다(#132 계약, [SC06.md](SC06.md)). 설정의 ‘말투 프로필’은 홈에서 고른 대화 상대의 SC-07을 열고, 대화 상대가 없으면 SC-13에서 먼저 이름을 정합니다. ‘기록 사용 동의 내역’은 실제 로그인에서 `GET /records`로 계정의 모든 기록을 불러와 파일명과 동의 시각을 보여 주고, 미리보기에서는 이번 로그인에서 올린 미리보기 기록을 보여 줍니다([SC12.md](SC12.md)).

음성 화면에는 기기 녹음·파형·재생 제어와 서버 호출 경로가 구현되어 있습니다. 미리보기에서는 합성 녹음 데이터와 예시 질문·답변으로 흐름을 확인하며 실제 마이크·STT·TTS·오디오 출력을 사용하지 않습니다. 텍스트 화면의 미리보기 ‘듣기’도 미지원 안내만 표시합니다. 비미리보기 서비스에서 텍스트 답변을 들을 때는 최초·다시 듣기·실패 후 재시도마다 합성 음성 안내에 동의해야 하며, 같은 화면의 캐시 음성은 TTS 재호출 없이 재생합니다.

근거 응답은 `evidence: {status, items}`를 사용합니다. `status=available`일 때 `items[].file_name/date/excerpt`를 SC-09에 보여 주고, `status=none`만 ‘근거 기록 없음’으로 보여 줍니다. 필드가 없거나 `unavailable/unknown`이면 ‘근거 정보 미제공’으로 유지합니다. `contracts/app-backend` 명세와 백엔드는 개인화 응답에 이 필드를 담고, 기존 턴과 비개인화 턴은 `null`을 돌려줍니다. `status=available` 응답과 화면 표시는 #171에서 확인했습니다. 계정 삭제(#132 병합 뒤)와 동의 내역 조회의 실제 서버 검증은 후속 작업입니다. 기록 API 연결과 남은 합의 항목은 [RECORDS.md](RECORDS.md)를 참고하세요. 서버로 보내는 대화 상대 값은 [SC13.md](SC13.md)를 참고하세요.

입력창은 키보드가 열리면 최대 두 줄로 줄이고 내부를 스크롤합니다. 텍스트 응답 생성 중에는 중복 전송을 막고, 실패한 메시지에는 다시 보내기 아이콘과 응답 자리의 재시도·수정 버튼을 제공합니다.

## 구조와 동작

- `lib/main.dart`: 앱 시작과 공통 테마
- `lib/config/`: 빌드 환경·백엔드 주소 파싱 및 검증(`app_config.dart`)
- `lib/auth/`: 로그인·회원가입 화면, 더미·Supabase 인증 서비스와 설정, 인증 세션별 화면·대화·기록 서비스를 나누는 `auth_gate.dart`
- `lib/home/`: 홈과 새 대화 진입
- `lib/chat/`: AI 안내 및 이해 확인(`ai_disclosure_sheet.dart`), 텍스트 대화(`chat_screen.dart`: 입력·응답, 근거 보기, TTS·재생, 오류·재시도), 음성 대화(`voice_screen.dart`, `voice_recorder.dart`: 녹음·전송·재생), 서비스 인터페이스와 데모 응답(`chat_service.dart`), 응답·근거·음성 모델, 플랫폼별 답변 음성 재생(`reply_audio_*`)
- `lib/history/`: 대화 모델, 미리보기 메모리 저장·인증 HTTP 호출·재시도 UUID 유지(`conversation_service.dart`), 대화 이력·이어가기·삭제·새 대화 생성(`history_screen.dart`)
- `lib/profile/`: SC-07 말투 프로필, SC-13 이름 입력·수정, 홈 대화 상대 카드, 대화 상대·말투 프로필 서비스(더미 인증용 메모리·HTTP)와 상태
- `lib/records/`: 기록 업로드·전사 확인·삭제 (파일 구성은 [RECORDS.md](RECORDS.md))
- `lib/settings/`: SC-12 계정 카드·설정 메뉴·안내 시트·로그아웃 확인, 기록별 동의 내역 조회 서비스(`consent_history.dart`)와 목록(`consent_history_list.dart`)
- `lib/services/`: 인증 헤더·세대 검사·요청별 타임아웃·전송 오류 변환을 적용하는 공통 JSON 전송 계층(`api_client.dart`), 프론트엔드 오류 계약과 로그인 세션별 요청 조정(`backend_service.dart`), 요청 종류별 대기 시간(`request_timeouts.dart`)
- `lib/shared/`: 공통 색상과 AI 배지
- `test/`: 화면 흐름·키보드 영역·환경 설정·서비스 어댑터 검사

입력은 최대 2,000자이며 공백만 있는 메시지는 전송할 수 없습니다. 응답 대기 중에는 중복 전송을 막습니다. 응답 실패·빈 응답·타임아웃은 오류 안내로 처리하고, 같은 메시지 재시도 또는 메시지 수정을 제공합니다. 화면을 닫은 후 응답이 도착해도 상태를 갱신하지 않습니다.

앱의 대기 시간은 `lib/services/request_timeouts.dart`에 모여 있습니다. 텍스트 대화와 TTS는 180초, 음성 대화는 STT·AI·TTS를 한 요청에서 처리하므로 녹음 업로드 여유 20초를 더한 200초입니다.

오류 화면은 테스트에서 실패하는 서비스를 주입해 검증합니다. 더미 실행의 데모 서비스는 정상 응답만 반환하며 실제 네트워크 오류는 재현하지 않습니다.

## 직접 실행 및 검증

```powershell
dart format --output=none --set-exit-if-changed lib test
flutter analyze
flutter test
flutter build web --dart-define-from-file=config/dev.local.json
```

최근 자동 검증은 **2026-12-03**, 커밋 `ba835c1`(검증 당시 앱 코드 기준)에서 Flutter 3.47.5로 수행했습니다. `flutter analyze --no-pub`는 문제가 없었고 전체 Flutter 테스트 **571개**가 통과했습니다. 같은 날 `dart format` 검사는 `lib/history/history_screen.dart`, `lib/main.dart`, `lib/shared/conversation_widgets.dart`, `test/persona_home_test.dart`, `test/records_design_test.dart` 5개 파일이 포맷과 달라 실패했습니다. `flutter build web`은 다시 실행하지 않았습니다. 이전 단계별 검증 기록은 각 화면 문서와 [VALIDATION.md](VALIDATION.md)에 있으며 당시 코드 기준입니다. 이 검증 이후 `mobile/lib`·`mobile/test`에 커밋 25개가 더 반영됐고(마지막 2026-12-11), 최종 코드 기준으로 위 검사를 다시 실행한 기록은 여기에 없습니다.

자동 검증에는 상대 ID·표시 이름 연결, AI 안내 확인 시각, 근거 상태 매핑, 계정 전환·지연 응답 폐기와 음성 요청의 백그라운드·재시도 경합을 포함합니다. 테스트는 가짜 녹음기·플레이어·HTTP 응답을 사용하며, 실제 인증·배포 서버·RLS·이력 삭제·실기기 음성 입출력·연속 10회 중 9회 성공을 확인한 결과는 아닙니다.

로컬 개발 환경 밖(운영 Supabase·배포 백엔드)의 통합 검증, 웹 앱에서 새 질문을 보내는 흐름, 실기기의 마이크·STT·TTS·출력, iOS/macOS 빌드는 미검증입니다. 추가 환경에서 직접 확인할 항목은 다음과 같습니다.

- 입력창과 전송 버튼이 작은 화면·가로 화면·키보드 열린 상태에서 사용 가능한지
- 긴 입력과 긴 대화 목록에 넘침이 없는지
- 대화 전송 후 최신 메시지가 보이고 키보드를 닫아도 화면이 정상인지
- 기기의 한글 입력·선택·붙여넣기가 정상인지

자동 테스트는 실제 기기의 키보드 동작과 플랫폼 실행 검증을 대체하지 않습니다. 화면별 검증과 남은 API 제약은 SC09·SC10·SC11 문서를 함께 참고하세요.
