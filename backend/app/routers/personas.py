from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.routing import APIRoute

from app.core.auth import get_user_db
from app.core.config import Settings, get_settings
from app.core.errors import AppError, INVALID_INPUT_MESSAGE
from app.db import UserDatabase
from app.db.profile_queue import ProfileQueue
from app.schemas.profile_status import AnalysisRequest, AnalysisStatus, ProfileStatus
from app.schemas.persona import PersonaCreate, PersonaList, PersonaOut, PersonaPatch
from app.services.deletion import account_write

router = APIRouter(prefix="/personas", tags=["personas"])


class PersonaPatchRoute(APIRoute):
    """페르소나 PATCH의 JSON 구문 오류에서만 파서 위치를 숨긴다."""

    def get_route_handler(self) -> Callable[[Request], Awaitable[Response]]:
        handle = super().get_route_handler()

        async def handle_patch(request: Request) -> Response:
            try:
                return await handle(request)
            except RequestValidationError as error:
                if any(item["type"] == "json_invalid" for item in error.errors()):
                    raise AppError(422, "INVALID_INPUT", INVALID_INPUT_MESSAGE, retryable=False) from None
                raise

        return handle_patch


@router.post("", response_model=PersonaOut, status_code=201, summary="대화 상대 생성")
async def create_persona(req: PersonaCreate, user_db: UserDatabase = Depends(get_user_db)):
    async with account_write(user_db):
        return await user_db.create_persona(req.name, persona_id=req.persona_id)


@router.get("", response_model=PersonaList, summary="대화 상대 목록")
async def list_personas(
    limit: int = Query(default=50, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    user_db: UserDatabase = Depends(get_user_db),
):
    items = await user_db.list_personas(limit=limit, offset=offset)
    return {"items": items, "limit": limit, "offset": offset}


@router.get("/{persona_id}", response_model=PersonaOut, summary="대화 상대 상세")
async def get_persona(persona_id: UUID, user_db: UserDatabase = Depends(get_user_db)):
    return await user_db.get_persona(persona_id)


async def patch_persona(
    persona_id: UUID, fields: PersonaPatch, user_db: UserDatabase = Depends(get_user_db),
):
    async with account_write(user_db):
        return await user_db.update_persona_addresses(persona_id, fields=fields)


router.add_api_route(
    "/{persona_id}", patch_persona, methods=["PATCH"], response_model=PersonaOut,
    summary="대화 상대 이름·호칭 수정", route_class_override=PersonaPatchRoute,
)


@router.get("/{persona_id}/style-profile", response_model=ProfileStatus)
async def get_style_profile(persona_id: UUID, user_db: UserDatabase = Depends(get_user_db)) -> ProfileStatus:
    return await ProfileQueue(user_db, persona_id).status()


@router.post("/{persona_id}/style-profile/analysis", response_model=AnalysisStatus, status_code=202)
async def request_style_analysis(
    persona_id: UUID, response: Response, body: AnalysisRequest | None = None,
    user_db: UserDatabase = Depends(get_user_db), settings: Settings = Depends(get_settings),
) -> AnalysisStatus:
    timeout = settings.profile_job_timeout_seconds
    if timeout is None:
        raise AppError(503, "ANALYSIS_UNAVAILABLE", "분석 작업을 접수할 수 없습니다.", retryable=False)
    key = body.operation_id if body else None
    async with account_write(user_db):
        created, analysis = await ProfileQueue(user_db, persona_id).request(
            key, datetime.now(UTC) + timedelta(seconds=timeout))
    response.status_code = 202 if created else 200
    return analysis
