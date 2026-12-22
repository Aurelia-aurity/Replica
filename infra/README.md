# Infrastructure

레플리카의 DB(Supabase) 스키마·권한 SQL과 배포 설정 자리를 관리합니다.

## 한눈에 보기

| 구성 | 설명 |
| --- | --- |
| [`supabase/`](supabase/) | 적용 SQL 보관본·증분, RLS·권한, 롤백형 검증 SQL |
| [`supabase/tests/`](supabase/tests/) | PGlite로 실행하는 로컬 DB 검사기(`*.mjs`) |
| [`docker/`](docker/), [`nginx/`](nginx/) | 비어 있는 자리(`.gitkeep`) |
| [`backend/Dockerfile`](../backend/Dockerfile) | 백엔드 컨테이너 이미지 정의 |
| [`.github/workflows/`](../.github/workflows/) | 백엔드·AI·스크립트 테스트 등 CI |

## 빠르게 실행·확인

저장소 루트에서 DB 증분을 로컬로 검사합니다([supabase/README.md](supabase/README.md#124-원격-배포와-복구)).

```powershell
npm install --prefix .cache/db-check --no-package-lock --no-save @electric-sql/pglite@0.3.14
node infra/supabase/tests/verify_record_metadata.mjs .cache/db-check/node_modules/@electric-sql/pglite/dist/index.js
```

## 문서 안내

- [DB 구조 및 검증 결과](supabase/README.md): 테이블 관계, DB 함수, 적용 순서와 검증
- [Python DB 함수 명세 및 사용법](../docs/architecture/db-python-api.md)
- [백엔드 ↔ DB 계약](../contracts/backend-db/api-spec.md)

---

- `supabase/`: 적용 SQL 보관본·증분, RLS·권한, 롤백형 검증 SQL과 로컬 검사(`supabase/tests/`). 구조·적용 순서·검증 결과는 [supabase/README.md](supabase/README.md)
- `docker/`, `nginx/`: 비어 있습니다(`.gitkeep`). 백엔드 컨테이너 이미지는 `backend/Dockerfile`에 있습니다.

CI는 저장소 루트의 `.github/workflows/`에서 관리합니다(백엔드·AI·스크립트 테스트 등). 비밀 값은 커밋하지 않습니다.
