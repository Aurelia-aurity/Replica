"""Run one profile queue poll in a separate backend process."""
import anyio
import httpx
from transformers import AutoTokenizer

from profile_model import CONTEXT, MODEL, OUTPUT, REVISION, TEMPLATE
from profile_v2 import render_messages

from app.clients.profile_analysis import Budget, ProfileClient
from app.core.auth import get_database
from app.core.config import get_settings
from app.services.profile_analysis import Binding
from app.services.query_encoder import get_query_encoder
from app.workers.personalization import Worker


async def main() -> None:
    settings = get_settings()
    timeout = settings.profile_request_timeout_seconds
    tokenizer_dir = settings.profile_tokenizer_dir
    url = settings.profile_server_url
    token = settings.profile_server_token
    encoder = get_query_encoder()
    if (timeout is None or timeout >= settings.profile_worker_lease_seconds or tokenizer_dir is None
            or url is None or token is None or not token.get_secret_value().strip() or encoder is None):
        raise SystemExit("Incomplete profile worker settings")
    target = httpx.URL(url)
    if (target.host != "127.0.0.1" or target.scheme not in ("http", "https") or target.path != "/"
            or target.query or target.fragment or target.userinfo):
        raise SystemExit("Profile server must be a loopback origin")
    tokenizer = AutoTokenizer.from_pretrained(tokenizer_dir, local_files_only=True, trust_remote_code=False)
    async with httpx.AsyncClient(base_url=target, timeout=timeout, trust_env=False,
            headers={"Authorization": f"Bearer {token.get_secret_value()}"}) as http:
        client = ProfileClient(http, tokenizer, Budget(CONTEXT, OUTPUT, settings.profile_max_calls), render_messages)
        worker = Worker(encoder, client, Binding(model=MODEL, tokenizer=REVISION, template=TEMPLATE), "input-masking-v2")
        await worker.run_once(get_database(), settings.profile_worker_lease_seconds)


if __name__ == "__main__":
    anyio.run(main)
