"""Local encoder composition with synthetic artifacts and an SDK boundary double."""

import json
import logging
import os
import subprocess
import sys
from collections.abc import Iterator
from hashlib import sha256
from pathlib import Path
from struct import pack, unpack
from threading import get_ident
from types import ModuleType
from typing import Literal, assert_never, get_args
from uuid import UUID

import pytest
from anyio import Event, create_task_group, fail_after, from_thread, run
from anyio.abc import TaskStatus

from app.core.config import Settings
from app.services import persona_readiness, query_encoder
from app.services.encoder_artifacts import ArtifactMismatch, EncoderManifest
from app.services.query_encoder import QueryEncoderUnavailable, get_query_encoder
from tests.test_persona_flow import PersonaDB

AI = Path(__file__).resolve().parents[2] / "ai"
MODEL = "nlpai-lab/KURE-v1"
REVISION = "8b418a58414668e75532ed045c22d9ca018ae2b2"
UNIT_VECTOR = tuple(unpack("f", pack("f", value))[0] for value in (0.6, 0.8)) + (0.0,) * 1022


@pytest.fixture
def configured(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[Settings]:
    root = tmp_path / "weights"
    root.mkdir()
    modules = [{"type": "sentence_transformers.models.Transformer", "path": ""}]
    (root / "modules.json").write_text(json.dumps(modules), encoding="utf-8")
    (root / "model.safetensors").write_bytes(b"synthetic weights")
    manifest = tmp_path / "approved.json"
    manifest.write_text(json.dumps({
        "model_id": MODEL, "revision": REVISION,
        "files": {p.name: sha256(p.read_bytes()).hexdigest() for p in root.iterdir()},
    }), encoding="utf-8")
    monkeypatch.syspath_prepend(str(AI / "src"))
    settings = Settings(_env_file=None, query_encoder_model_dir=root, query_encoder_manifest=manifest)
    monkeypatch.setattr(query_encoder, "get_settings", lambda: settings)
    query_encoder._configured_encoder.cache_clear()
    try:
        yield settings
    finally:
        query_encoder._configured_encoder.cache_clear()


@pytest.fixture
def sdk(monkeypatch: pytest.MonkeyPatch, configured: Settings):
    monkeypatch.syspath_prepend(str(AI / "tests"))
    from record_encoding_doubles import ModelBoundary

    model = ModelBoundary()
    loads: list[int] = []
    module = ModuleType("sentence_transformers")
    module.__version__ = "5.1.2"

    def load(path: str, **options: str | bool | dict[str, str | bool | None]) -> ModelBoundary:
        loads.append(get_ident())
        assert configured.query_encoder_model_dir is not None
        assert path == str(configured.query_encoder_model_dir.resolve(strict=True))
        assert (options["device"], options["local_files_only"], options["trust_remote_code"]) == (
            "cpu", True, False,
        )
        return model

    module.SentenceTransformer = load
    monkeypatch.setitem(sys.modules, module.__name__, module)
    return model, loads, configured


def test_unconfigured_returns_none(configured: Settings) -> None:
    configured.query_encoder_model_dir = None
    assert get_query_encoder() is None


def test_model_path_is_not_logged_during_load(sdk, monkeypatch, caplog) -> None:
    _, loads, configured = sdk
    sdk_logger = logging.getLogger("sentence_transformers")
    sdk_child = logging.getLogger("sentence_transformers.SentenceTransformer")
    module = sys.modules["sentence_transformers"]
    load = module.SentenceTransformer

    def logging_load(path: str, **options: str | bool | dict[str, str | bool | None]):
        sdk_logger.info("Loading model: %s", path)
        sdk_child.info("Loading model: %s", path)
        logging.getLogger(__name__).info("Unrelated INFO during load")
        return load(path, **options)

    monkeypatch.setattr(module, "SentenceTransformer", logging_load)
    adapter = get_query_encoder()
    assert adapter is not None
    previous_level = sdk_logger.level
    with caplog.at_level(logging.INFO):
        run(adapter.encode, "합성 질문")
        run(adapter.encode, "합성 질문")
        sdk_logger.info("SDK INFO after load")

    assert str(configured.query_encoder_model_dir) not in caplog.text
    assert caplog.messages == ["Unrelated INFO during load", "SDK INFO after load"]
    assert sdk_logger.level == previous_level and len(loads) == 1


def test_documents_and_queries_share_verified_cpu_model(sdk) -> None:
    from encoding_types import SourceRecord, SourceUnit

    model, loads, _ = sdk
    adapter = get_query_encoder()
    assert adapter is not None
    source = SourceRecord(UUID(int=1), UUID(int=2), UUID(int=3), 1, 7, "diary",
                          (SourceUnit("합성 기록", "화자", "persona", "2026-12-05"),))

    async def encode_both() -> None:
        document = await adapter.encode_records((source,))
        query = await adapter.encode("가" * 510)

        assert document.rows == (UNIT_VECTOR,)
        assert document.drafts[0].content == "합성 기록"
        assert (document.provenance.intended_model, document.provenance.actual_revision,
                document.provenance.identity_status) == (MODEL, REVISION, "verified_local_manifest")
        assert query == query_encoder.QueryEmbedding(MODEL, REVISION, UNIT_VECTOR)

    run(encode_both)
    assert len(loads) == 1 and loads[0] != get_ident()
    assert model.seen == ["2026-12-05 | 화자 (persona)\n합성 기록", "가" * 510]


ModelChange = Literal[
    "revision", "weight", "extra", "missing", "manifest", "load", "duplicate", "oversized", "changed_during_load",
]


@pytest.mark.parametrize("change", get_args(ModelChange))
def test_unverified_or_unloadable_model_fails_closed(
    sdk, monkeypatch: pytest.MonkeyPatch, change: ModelChange,
) -> None:
    model, loads, configured = sdk
    root, manifest = configured.query_encoder_model_dir, configured.query_encoder_manifest
    assert root is not None and manifest is not None
    match change:
        case "revision":
            manifest.write_text(manifest.read_text(encoding="utf-8").replace(REVISION, "0" * 40),
                                encoding="utf-8")
        case "weight":
            (root / "model.safetensors").write_bytes(b"different weights")
        case "extra":
            (root / "unexpected.json").write_bytes(b"{}")
        case "missing":
            (root / "model.safetensors").rename(root.parent / "missing.safetensors")
        case "manifest":
            configured.query_encoder_manifest = None
        case "duplicate":
            duplicate = b'"files": {"modules.json": "' + b"0" * 64 + b'", '
            manifest.write_bytes(manifest.read_bytes().replace(b'"files": {', duplicate, 1))
        case "oversized":
            manifest.write_bytes(manifest.read_bytes() + b" " * (1024 * 1024))
        case "load":
            def fail_load(*args, **kwargs) -> None:
                loads.append(get_ident())
                raise RuntimeError

            monkeypatch.setattr(sys.modules["sentence_transformers"], "SentenceTransformer", fail_load)
        case "changed_during_load":
            load = sys.modules["sentence_transformers"].SentenceTransformer

            def changed_load(path: str, **options: str | bool | dict[str, str | bool | None]):
                (Path(path) / "model.safetensors").write_bytes(b"changed synthetic weights")
                return load(path, **options)

            monkeypatch.setattr(sys.modules["sentence_transformers"], "SentenceTransformer", changed_load)
        case unreachable:
            assert_never(unreachable)
    adapter = get_query_encoder()
    assert adapter is not None

    for _ in range(2):
        with pytest.raises(QueryEncoderUnavailable, match="^$"):
            run(adapter.encode, "합성 질문")

    assert len(loads) == (1 if change in {"load", "changed_during_load"} else 0)
    assert model.seen == []


@pytest.mark.parametrize("kind", [
    pytest.param("symlink", marks=pytest.mark.skipif(sys.platform == "win32", reason="symlink privilege required")),
    pytest.param("fifo", marks=pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="FIFO unavailable")),
    "nested",
])
def test_manifest_rejects_unapproved_file_types_and_nested_extras(
    tmp_path: Path, kind: Literal["symlink", "fifo", "nested"],
) -> None:
    root, outside = tmp_path / "weights", tmp_path / "approved.json"
    root.mkdir()
    approved = root / outside.name
    match kind:
        case "symlink":
            outside.touch()
            approved.symlink_to(outside)
        case "fifo":
            os.mkfifo(approved)
        case "nested":
            approved.touch()
            (root / "nested").mkdir()
            (root / "nested" / approved.name).touch()
        case unreachable:
            assert_never(unreachable)
    manifest = EncoderManifest(model_id=MODEL, revision=REVISION, files={approved.name: sha256(b"").hexdigest()})

    with pytest.raises(ArtifactMismatch):
        manifest.verify(root)


@pytest.mark.parametrize("kind", [
    pytest.param("fifo", marks=pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="FIFO unavailable")),
    "directory",
])
def test_approval_manifest_must_be_regular_file(tmp_path: Path, kind: Literal["fifo", "directory"]) -> None:
    manifest = tmp_path / "approved.json"
    match kind:
        case "fifo":
            os.mkfifo(manifest)
        case "directory":
            manifest.mkdir()
        case unreachable:
            assert_never(unreachable)

    with pytest.raises(ArtifactMismatch):
        EncoderManifest.read(manifest)


def test_approval_manifest_replaced_after_lstat_is_rejected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    manifest, substitute = tmp_path / "approved.json", tmp_path / "substitute.json"
    for path, revision in ((manifest, REVISION), (substitute, "0" * 40)):
        path.write_text(json.dumps({"model_id": MODEL, "revision": revision,
                                    "files": {"modules.json": "0" * 64}}), encoding="utf-8")
    real_open = os.open

    def replace_then_open(path: str, flags: int, *args: int) -> int:
        os.replace(substitute, manifest)
        return real_open(path, flags, *args)

    monkeypatch.setattr(os, "open", replace_then_open)
    with pytest.raises(ArtifactMismatch):
        EncoderManifest.read(manifest)


def _create_junction(target: Path, junction: Path) -> None:
    try:
        import _winapi
        _winapi.CreateJunction(str(target), str(junction))
    except AttributeError:
        subprocess.run(["cmd", "/c", "mklink", "/J", str(junction), str(target)], check=True)


def _assert_linked_root_fails_closed(sdk, linked: Path) -> None:
    model, loads, configured = sdk
    assert configured.query_encoder_manifest is not None
    manifest = EncoderManifest.read(configured.query_encoder_manifest)
    configured.query_encoder_model_dir = linked
    adapter = get_query_encoder()
    assert adapter is not None

    with pytest.raises(QueryEncoderUnavailable, match="^$"):
        run(adapter.encode, "합성 질문")
    with pytest.raises(ArtifactMismatch):
        manifest.verify(linked)
    assert loads == [] and model.seen == []


@pytest.mark.skipif(sys.platform == "win32", reason="symlink privilege required")
def test_symlinked_model_root_fails_closed(sdk, tmp_path: Path) -> None:
    linked = tmp_path / "linked-weights"
    linked.symlink_to(sdk[2].query_encoder_model_dir, target_is_directory=True)
    _assert_linked_root_fails_closed(sdk, linked)


@pytest.mark.skipif(sys.platform != "win32", reason="Windows junction")
def test_junction_model_root_fails_closed(sdk, tmp_path: Path) -> None:
    linked = tmp_path / "junction-weights"
    _create_junction(sdk[2].query_encoder_model_dir, linked)
    _assert_linked_root_fails_closed(sdk, linked)


@pytest.mark.skipif(sys.platform == "win32", reason="symlink privilege required")
def test_real_model_root_under_linked_parent_loads(sdk, tmp_path: Path) -> None:
    _, loads, configured = sdk
    alias = tmp_path / "alias"
    alias.symlink_to(tmp_path, target_is_directory=True)
    configured.query_encoder_model_dir = alias / "weights"
    adapter = get_query_encoder()
    assert adapter is not None

    assert run(adapter.encode, "합성 질문").vector == UNIT_VECTOR
    assert len(loads) == 1


@pytest.mark.skipif(sys.platform != "win32", reason="Windows junction")
def test_junction_to_hash_matching_outside_folder_fails_closed(sdk, tmp_path: Path) -> None:
    model, loads, configured = sdk
    root, manifest = configured.query_encoder_model_dir, configured.query_encoder_manifest
    assert root is not None and manifest is not None
    external, junction = tmp_path / "outside", root / "tokenizer"
    external.mkdir()
    (external / "vocab.txt").write_bytes(b"synthetic vocab")
    approved = json.loads(manifest.read_text(encoding="utf-8"))
    approved["files"]["tokenizer/vocab.txt"] = sha256(b"synthetic vocab").hexdigest()
    manifest.write_text(json.dumps(approved), encoding="utf-8")
    _create_junction(external, junction)
    adapter = get_query_encoder()
    assert adapter is not None

    with pytest.raises(QueryEncoderUnavailable, match="^$"):
        run(adapter.encode, "합성 질문")
    assert loads == [] and model.seen == []


def test_unreadable_weights_fail_once_across_concurrent_query_and_records(
    sdk, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from encoding_types import SourceRecord, SourceUnit

    class UnreadableWeightsError(Exception):
        """The SDK cannot deserialize the hash-matching fixture."""

    _, loads, _ = sdk
    source = SourceRecord(UUID(int=1), UUID(int=2), UUID(int=3), 1, 7, "diary",
                          (SourceUnit("합성 기록", "화자", "persona", "2026-12-05"),))
    failures: dict[str, Exception] = {}

    async def encode_concurrently() -> None:
        loading, release = Event(), Event()

        def fail_load(path: str, **options: str | bool | dict[str, str | bool | None]) -> None:
            loads.append(get_ident())
            from_thread.run_sync(loading.set)
            from_thread.run(release.wait)
            raise UnreadableWeightsError(path)

        monkeypatch.setattr(sys.modules["sentence_transformers"], "SentenceTransformer", fail_load)
        adapter = get_query_encoder()
        assert adapter is not None

        async def query() -> None:
            try:
                await adapter.encode("합성 질문")
            except (QueryEncoderUnavailable, UnreadableWeightsError) as exc:
                failures["query"] = exc

        async def records(*, task_status: TaskStatus[None]) -> None:
            task_status.started()
            try:
                await adapter.encode_records((source,))
            except (QueryEncoderUnavailable, UnreadableWeightsError) as exc:
                failures["records"] = exc

        with fail_after(5):
            async with create_task_group() as group:
                try:
                    group.start_soon(query)
                    await loading.wait()
                    await group.start(records)
                finally:
                    release.set()

    run(encode_concurrently)
    assert (len(loads), {path: type(error) for path, error in failures.items()}) == (
        1, {"query": QueryEncoderUnavailable, "records": QueryEncoderUnavailable},
    )
    assert all(error.args == () and error.__context__ is None for error in failures.values())


@pytest.mark.parametrize(("question", "row", "encoded"), [
    ("가" * 511, [3.0, 4.0] + [0.0] * 1022, False),
    ("합성 질문", [0.0] * 1024, True),
    ("합성 질문", [float("nan")] + [1.0] * 1023, True),
    ("합성 질문", [1.0] * 1023, True),
], ids=["overlength", "zero", "nonfinite", "wrong-dimension"])
def test_invalid_input_or_model_row_becomes_unavailable(sdk, question, row, encoded) -> None:
    model, _, _ = sdk
    model.row_override = [row]
    adapter = get_query_encoder()
    assert adapter is not None

    with pytest.raises(QueryEncoderUnavailable):
        run(adapter.encode, question)
    assert model.seen == ([question] if encoded else [])


def test_persona_search_uses_verified_model_revision_and_vector(sdk, monkeypatch) -> None:
    store = PersonaDB()

    async def search(persona_id: str, **query: str | int | float | tuple[float, ...]) -> dict:
        assert persona_id == store.persona_id
        assert query == {"embedding_model": MODEL, "embedding_revision": REVISION,
                         "query_embedding": UNIT_VECTOR, "limit": 10, "min_similarity": 0.5}
        return store.context

    monkeypatch.setattr(store, "read_persona_context", search)
    context = run(persona_readiness.resolve_persona_context, store, store.session_id, "합성 질문")

    assert isinstance(context, persona_readiness.PersonaContext)
    assert [evidence.chunk_id for evidence in context.source.evidence] == [
        store.context["evidence"][0]["chunk_id"],
    ]
