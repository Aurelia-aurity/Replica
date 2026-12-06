"""Verify an immutable model directory against an independently approved manifest."""

from hashlib import file_digest
from pathlib import Path
from stat import S_ISDIR, S_ISREG
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, StringConstraints


class ArtifactMismatch(Exception):
    """The local files are not the approved model artifacts."""


class EncoderManifest(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid", hide_input_in_errors=True)

    model_id: str
    revision: str
    files: Annotated[
        dict[str, Annotated[str, StringConstraints(pattern=r"^[a-f0-9]{64}$")]],
        Field(min_length=1),
    ]

    def verify(self, root: Path) -> None:
        """Check every file, rejecting links, special files, omissions and extras."""
        remaining = set(self.files)
        directories = [root]
        while directories:
            for path in directories.pop().iterdir():
                mode = path.lstat().st_mode
                if S_ISDIR(mode):
                    directories.append(path)
                    continue
                name = path.relative_to(root).as_posix()
                if not S_ISREG(mode) or name not in remaining:
                    raise ArtifactMismatch
                with path.open("rb") as stream:
                    if file_digest(stream, "sha256").hexdigest() != self.files[name]:
                        raise ArtifactMismatch
                remaining.remove(name)
        if remaining:
            raise ArtifactMismatch
