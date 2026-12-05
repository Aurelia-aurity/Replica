"""대화 상대 호칭 수정 RPC의 오프라인 전송 계약."""
from collections.abc import Mapping
from uuid import UUID

import pytest

from app.db import Database, DatabaseError, NotFoundError, ValidationError
from app.db.transport import Response
from tests.test_db import P, SETTINGS, U1, U2, FakeTransport

RPC_PATH = "/rest/v1/rpc/update_persona_addresses"


@pytest.mark.anyio
async def test_persona_patch_sends_only_normalized_fields_with_verified_user():
    transport = FakeTransport()
    user = await Database(SETTINGS, transport=transport).for_user("token-a")

    row = await user.update_persona_addresses(UUID(P), fields={"provider_address": " \t "})

    assert row["id"] == P
    assert transport.calls[1:] == [{
        "method": "POST", "path": RPC_PATH, "headers": {
            "apikey": SETTINGS.secret_key, "Prefer": "return=representation",
        }, "params": {}, "body": {
            "p_user_id": U1, "p_persona_id": P, "p_fields": {"provider_address": None},
        },
    }]


@pytest.mark.anyio
@pytest.mark.parametrize(("response", "error_type", "code"), [
    (Response(400, {"code": "P0002"}), NotFoundError, "P0002"),
    (Response(400, {"code": "22023"}), ValidationError, "22023"),
    (Response(200, {"id": P, "user_id": U2}), DatabaseError, "owner_mismatch"),
])
async def test_persona_patch_rejects_rpc_error_or_wrong_owner(
    response: Response, error_type: type[DatabaseError], code: str,
):
    transport = FakeTransport()
    user = await Database(SETTINGS, transport=transport).for_user("token-a")
    transport.responses[("POST", RPC_PATH)] = [response]

    with pytest.raises(error_type) as error:
        await user.update_persona_addresses(P, fields={"display_name": "합성 표시 이름"})

    assert error.value.code == code


@pytest.mark.anyio
@pytest.mark.parametrize(("persona_id", "fields"), [
    ("invalid-uuid", {"display_name": "합성 표시 이름"}),
    (P, {"user_id": U2}),
    (P, {"display_name": None}),
    (P, {}),
])
async def test_invalid_persona_patch_does_not_call_rpc(
    persona_id: str, fields: Mapping[str, str | None],
):
    transport = FakeTransport()
    user = await Database(SETTINGS, transport=transport).for_user("token-a")
    transport.calls.clear()

    with pytest.raises(ValidationError):
        await user.update_persona_addresses(persona_id, fields=fields)

    assert transport.calls == []
