"""Verify an immutable model directory against an independently approved manifest."""

import json
import os
from collections.abc import Iterator
from contextlib import contextmanager
from hashlib import file_digest
from pathlib import Path
from stat import FILE_ATTRIBUTE_REPARSE_POINT, S_ISDIR, S_ISLNK, S_ISREG
from typing import Annotated, BinaryIO, Final, TypeVar

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

_MAX_MANIFEST_BYTES: Final = 1024 * 1024
# Windows lacks O_NOFOLLOW; retain the pre-open lstat and descriptor checks.
_ARTIFACT_OPEN_FLAGS: Final = getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
_JSONValue = TypeVar("_JSONValue")


class ArtifactMismatch(Exception):
    """The local files are not the approved model artifacts."""


def _unique_object(pairs: list[tuple[str, _JSONValue]]) -> dict[str, _JSONValue]:
    """Reject duplicate keys before JSON objects become dictionaries."""
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ArtifactMismatch
    return result


def _open_artifact(path: str, flags: int) -> int:
    # A FIFO substituted after lstat must not block before fstat can reject it.
    return os.open(path, flags | _ARTIFACT_OPEN_FLAGS)


def _is_reparse_point(info: os.stat_result) -> bool:
    return bool(
        getattr(info, "st_reparse_tag", 0)
        or getattr(info, "st_file_attributes", 0) & FILE_ATTRIBUTE_REPARSE_POINT
    )


def require_real_root(root: Path) -> None:
    """Reject a model root that is itself a symlink or junction; parent links are resolved later."""
    info = root.lstat()
    if S_ISLNK(info.st_mode) or _is_reparse_point(info):
        raise ArtifactMismatch


@contextmanager
def _open_regular(path: Path, expected: os.stat_result) -> Iterator[tuple[BinaryIO, int]]:
    """Yield the read stream and size only for the checked regular file."""
    if not S_ISREG(expected.st_mode):
        raise ArtifactMismatch
    with open(path, "rb", opener=_open_artifact) as stream:
        opened = os.fstat(stream.fileno())
        if not S_ISREG(opened.st_mode) or _is_reparse_point(opened) or (
            opened.st_ino, opened.st_dev, opened.st_size
        ) != (expected.st_ino, expected.st_dev, expected.st_size):
            raise ArtifactMismatch
        yield stream, opened.st_size


class EncoderManifest(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid", hide_input_in_errors=True)

    model_id: str
    revision: str
    files: Annotated[
        dict[str, Annotated[str, StringConstraints(pattern=r"^[a-f0-9]{64}$")]],
        Field(min_length=1),
    ]

    @classmethod
    def read(cls, path: Path) -> "EncoderManifest":
        """Read a bounded approval file and validate every JSON object."""
        expected = path.lstat()
        if _is_reparse_point(expected):
            raise ArtifactMismatch
        with _open_regular(path, expected) as (stream, size):
            if size > _MAX_MANIFEST_BYTES:
                raise ArtifactMismatch
            raw = stream.read(_MAX_MANIFEST_BYTES + 1)
            if len(raw) > _MAX_MANIFEST_BYTES:
                raise ArtifactMismatch
        return cls.model_validate(json.loads(raw, object_pairs_hook=_unique_object))

    def verify(self, root: Path) -> None:
        """Check every file, rejecting links, special files, omissions and extras."""
        require_real_root(root)
        remaining = set(self.files)
        directories = [root]
        while directories:
            for path in directories.pop().iterdir():
                expected = path.lstat()
                if _is_reparse_point(expected):
                    raise ArtifactMismatch
                if S_ISDIR(expected.st_mode):
                    directories.append(path)
                    continue
                name = path.relative_to(root).as_posix()
                if name not in remaining:
                    raise ArtifactMismatch
                with _open_regular(path, expected) as (stream, _):
                    if file_digest(stream, "sha256").hexdigest() != self.files[name]:
                        raise ArtifactMismatch
                remaining.remove(name)
        if remaining:
            raise ArtifactMismatch
