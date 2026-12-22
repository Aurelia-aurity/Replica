# Infrastructure

배포와 DB 설정을 관리합니다.

- `supabase/`: 적용 SQL 보관본·증분, RLS·권한, 롤백형 검증 SQL과 로컬 검사(`supabase/tests/`). 구조·적용 순서·검증 결과는 [supabase/README.md](supabase/README.md)
- `docker/`, `nginx/`: 비어 있습니다(`.gitkeep`). 백엔드 컨테이너 이미지는 `backend/Dockerfile`에 있습니다.

CI는 저장소 루트의 `.github/workflows/`에서 관리합니다(백엔드·AI·스크립트 테스트 등). 비밀 값은 커밋하지 않습니다.
