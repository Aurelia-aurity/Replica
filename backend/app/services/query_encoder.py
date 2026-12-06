"""질문을 외부에 전송하지 않는 로컬 임베딩 어댑터 경계."""

import logging
import math
from dataclasses import dataclass, replace
from functools import cache, cached_property
from pathlib import Path
from threading import Lock
from typing import TYPE_CHECKING, Final, Protocol

from anyio import CapacityLimiter, to_thread

from app.core.config import get_settings
from app.services.encoder_artifacts import EncoderManifest, require_real_root

if TYPE_CHECKING:
    from encoding_types import EncodedRows, EncodingLimits, SourceRecord
    from record_encoding import LocalEncoder

_ASSEMBLY_LOCK: Final = Lock()
_RUNTIME_ERRORS: Final = (ImportError, OSError, RuntimeError, ValueError, TypeError,
                          LookupError, AttributeError, ArithmeticError)


class QueryEncoderUnavailable(Exception):
    """로컬 모델이나 인코딩 결과를 사용할 수 없다."""


@dataclass(frozen=True, slots=True)
class QueryEmbedding:
    model_id: str
    revision: str
    vector: tuple[float, ...]

    def __post_init__(self) -> None:
        if (
            not self.model_id.strip() or not self.revision.strip()
            or not all(math.isfinite(value) for value in self.vector)
            or not any(self.vector)
        ):
            raise QueryEncoderUnavailable


class QueryEncoder(Protocol):
    async def encode(self, question: str) -> QueryEmbedding:
        """로컬에서만 계산한다. 어댑터 장애는 QueryEncoderUnavailable로 변환한다."""
        ...


class LocalQueryEncoder:
    """Load and use one verified CPU model for queries and records."""

    def __init__(self, model_dir: Path, manifest_path: Path | None) -> None:
        self._model_dir = model_dir
        self._manifest_path = manifest_path
        self._limiter = CapacityLimiter(1)
        self._load_lock = Lock()

    @cached_property
    def _loaded_encoder(self) -> "LocalEncoder | None":
        try:
            manifest_path = self._manifest_path
            if manifest_path is None or not (manifest_path.is_absolute() and self._model_dir.is_absolute()):
                return None
            import record_encoding

            require_real_root(self._model_dir)
            root = self._model_dir.resolve(strict=True)
            if manifest_path.resolve(strict=True).is_relative_to(root):
                return None
            candidate_path = Path(record_encoding.__file__).resolve().parents[1] / "configs/encoding-candidate.json"
            candidate = record_encoding.read_candidate(candidate_path)
            manifest = EncoderManifest.read(manifest_path)
            if (manifest.model_id, manifest.revision) != (candidate.model_id, candidate.intended_revision):
                return None
            manifest.verify(root)
            sdk_logger = logging.getLogger("sentence_transformers")
            previous_level = sdk_logger.level
            # The SDK logs the absolute model directory at INFO before loading weights.
            sdk_logger.setLevel(max(logging.WARNING, sdk_logger.getEffectiveLevel()))
            try:
                encoder = record_encoding.LocalEncoder(root, candidate)
            finally:
                sdk_logger.setLevel(previous_level)
            manifest.verify(root)
            return encoder
        except Exception:  # noqa: BROAD_EXCEPT_OK — optional SDK initialization boundary.
            # Cache failure without retaining SDK messages, paths or tracebacks.
            return None

    def _encoder(self) -> "LocalEncoder":
        with self._load_lock:
            encoder = self._loaded_encoder
        if encoder is None:
            raise QueryEncoderUnavailable
        return encoder

    def _encode_query(self, question: str) -> QueryEmbedding:
        encoder = self._encoder()
        try:
            result = encoder.encode_queries((question,))
        except _RUNTIME_ERRORS:
            raise QueryEncoderUnavailable from None
        return QueryEmbedding(encoder.candidate.model_id, encoder.candidate.intended_revision, result.rows[0])

    async def encode(self, question: str) -> QueryEmbedding:
        return await to_thread.run_sync(self._encode_query, question, limiter=self._limiter)

    def _encode_records(
        self, records: "tuple[SourceRecord, ...]", limits: "EncodingLimits | None",
    ) -> "EncodedRows":
        encoder = self._encoder()
        try:
            from encoding_types import EncodingLimits

            result = encoder.encode_records(records, limits if limits is not None else EncodingLimits())
        except _RUNTIME_ERRORS:
            raise QueryEncoderUnavailable from None
        return replace(result, provenance=replace(
            result.provenance, actual_revision=encoder.candidate.intended_revision,
            identity_status="verified_local_manifest",
        ))

    async def encode_records(
        self, records: "tuple[SourceRecord, ...]", limits: "EncodingLimits | None" = None,
    ) -> "EncodedRows":
        """Return drafts and vectors with verified provenance; never persist them here."""
        return await to_thread.run_sync(self._encode_records, records, limits, limiter=self._limiter)


@cache
def _configured_encoder() -> LocalQueryEncoder | None:
    settings = get_settings()
    if settings.query_encoder_model_dir is None:
        return None
    return LocalQueryEncoder(settings.query_encoder_model_dir, settings.query_encoder_manifest)


def get_query_encoder() -> LocalQueryEncoder | None:
    """Return the process-wide adapter, or None when the feature is disabled."""
    with _ASSEMBLY_LOCK:
        return _configured_encoder()
