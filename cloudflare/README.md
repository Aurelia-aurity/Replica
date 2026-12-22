# Cloudflare

Cloudflare Worker 코드를 두는 폴더로, 현재는 Notion 작업 상태 변경과 주기적 스캔 요청을 GitHub Actions 동기화 워크플로로 넘기는 relay([`notion-relay/`](notion-relay/))가 있습니다.

## 한눈에 보기

| 구성 | 설명 |
| --- | --- |
| [`notion-relay/README.md`](notion-relay/README.md) | relay의 동작 방식, 로컬 확인, 구성 변수, 운영 전환 주의사항 |
| [`notion-relay/src/`](notion-relay/src/) | Worker 진입점(`worker.js`)과 Notion 수신·조회, 이벤트 드레인, GitHub Actions 호출, 실행 결과 기록 모듈 |
| [`notion-relay/migrations/`](notion-relay/migrations/) | D1 스키마 마이그레이션(`0001`~`0004`) |
| [`notion-relay/tests/`](notion-relay/tests/) | Node 단위 테스트와 로컬 D1 런타임 검사 |
| [`notion-relay/wrangler.jsonc`](notion-relay/wrangler.jsonc) | Wrangler 설정 템플릿(기본 `STOPPED`, D1 ID는 자리표시자) |

## 빠르게 실행·확인

의존성이 설치된 상태에서 `notion-relay/` 폴더에서 실행합니다. 검사는 합성 응답과 로컬 D1·SQLite를 사용하며 외부 API에 연결하지 않습니다.

```sh
npm test
npm run test:runtime
npm run test:runtime:helper
```

## 문서 안내

- relay: [로컬 확인](notion-relay/README.md#로컬-확인), [동작 방식](notion-relay/README.md#동작-방식-이벤트-드레인과-주기적-스캔), [토큰 권한과 구성 변수](notion-relay/README.md#토큰-권한과-구성-변수), [운영 전환 및 롤백 주의사항](notion-relay/README.md#운영-전환-및-롤백-주의사항)
- 동기화 규칙과 전환·복구 절차: [동기화 운영 문서](../docs/architecture/notion-sync.md)
- #38 구현 당시 기록: [IMPLEMENTATION-STATUS.md](notion-relay/IMPLEMENTATION-STATUS.md)
