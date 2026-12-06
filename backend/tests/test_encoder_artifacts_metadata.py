"""Exercise verification with synthetic filesystem metadata."""

import os
from hashlib import sha256
from pathlib import Path
from stat import FILE_ATTRIBUTE_REPARSE_POINT, S_IFIFO
from types import SimpleNamespace

import pytest

from app.services.encoder_artifacts import ArtifactMismatch, EncoderManifest


@pytest.mark.parametrize("metadata", [
    {"st_reparse_tag": 1},
    {"st_file_attributes": FILE_ATTRIBUTE_REPARSE_POINT},
], ids=["tag", "attribute"])
def test_reparse_metadata_rejects_an_approved_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, metadata: dict[str, int],
) -> None:
    child = tmp_path / "nested"
    child.mkdir()
    (child / "weights").touch()
    manifest = EncoderManifest(model_id="test", revision="test", files={"nested/weights": sha256(b"").hexdigest()})
    manifest.verify(tmp_path)
    lstat = Path.lstat

    def tagged_lstat(path: Path) -> os.stat_result | SimpleNamespace:
        info = lstat(path)
        if path == child:
            return SimpleNamespace(st_mode=info.st_mode, **metadata)
        return info

    with monkeypatch.context() as patch:
        patch.setattr(Path, "lstat", tagged_lstat)
        with pytest.raises(ArtifactMismatch):
            manifest.verify(tmp_path)


def test_manifest_rejects_fifo_metadata(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "manifest.json"
    manifest = EncoderManifest(model_id="test", revision="test", files={"weights": sha256(b"").hexdigest()})
    path.write_text(manifest.model_dump_json(), encoding="utf-8")
    assert EncoderManifest.read(path) == manifest

    with monkeypatch.context() as patch:
        patch.setattr(Path, "lstat", lambda _: SimpleNamespace(st_mode=S_IFIFO))
        with pytest.raises(ArtifactMismatch):
            EncoderManifest.read(path)


@pytest.mark.parametrize("field", ["st_ino", "st_dev", "st_size"])
def test_artifact_rejects_descriptor_metadata_mismatch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, field: str,
) -> None:
    (tmp_path / "weights").touch()
    manifest = EncoderManifest(model_id="test", revision="test", files={"weights": sha256(b"").hexdigest()})
    manifest.verify(tmp_path)
    fstat = os.fstat

    def changed_fstat(fd: int) -> SimpleNamespace:
        info = fstat(fd)
        fields = {name: getattr(info, name) for name in ("st_mode", "st_ino", "st_dev", "st_size")}
        fields[field] += 1
        return SimpleNamespace(**fields)

    with monkeypatch.context() as patch:
        patch.setattr(os, "fstat", changed_fstat)
        with pytest.raises(ArtifactMismatch):
            manifest.verify(tmp_path)
