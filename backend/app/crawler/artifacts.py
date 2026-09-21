"""Content-addressed local evidence with atomic publication and digest checks."""

import hashlib
import os
from pathlib import Path
import re
import tempfile
from datetime import datetime
from collections.abc import Mapping

from app.crawler.contracts import RawArtifact, SourceDefinition
from app.crawler.registry import canonicalize_target


SAFE_HEADERS = frozenset({"content-type", "content-length", "etag", "last-modified", "date", "retry-after"})


def safe_headers(headers: Mapping[str, str]) -> dict[str, str]:
    return {str(key).lower(): str(value)[:1024] for key, value in headers.items()
            if str(key).lower() in SAFE_HEADERS}


class LocalArtifactStore:
    def __init__(self, root: str | Path):
        self.root = Path(root).resolve()
        self.root.mkdir(parents=True, exist_ok=True)

    def _path(self, digest: str, suffix: str) -> Path:
        if not isinstance(digest, str) or not re.fullmatch(r"[a-f0-9]{64}", digest):
            raise ValueError("Artifact key must be a lowercase SHA256 digest")
        path = self.root / digest[:2] / f"{digest}.{suffix}"
        if not path.resolve().is_relative_to(self.root):
            raise ValueError("Artifact path escapes storage root")
        return path

    def _publish(self, path: Path, body: bytes) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        # Recheck after mkdir, including preexisting symlinked prefix directories.
        if not path.resolve().is_relative_to(self.root):
            raise ValueError("Artifact path escapes storage root")
        fd, temporary = tempfile.mkstemp(prefix=".artifact-", dir=path.parent)
        try:
            with os.fdopen(fd, "wb") as stream:
                stream.write(body)
                stream.flush()
                os.fsync(stream.fileno())
            try:
                # Atomic create-if-absent preserves the first observation metadata.
                os.link(temporary, path)
            except FileExistsError:
                pass
        finally:
            os.unlink(temporary)

    def put(self, body: bytes, *, source: SourceDefinition, target: str,
            status_code: int = 200, headers: Mapping[str, str] | None = None,
            captured_at: datetime | None = None) -> RawArtifact:
        if not isinstance(body, bytes):
            raise TypeError("Artifacts must be bytes")
        if len(body) > source.max_body_bytes:
            raise ValueError("Artifact exceeds configured size limit")
        target = canonicalize_target(source, target)
        digest = hashlib.sha256(body).hexdigest()
        path = self._path(digest, "bin")
        artifact = RawArtifact(artifact_hash=digest, storage_path=path.relative_to(self.root).as_posix(), byte_size=len(body))
        self._publish(path, body)
        self.read(digest)  # A preexisting file must have the expected digest too.
        self._publish(self._path(digest, "json"), artifact.model_dump_json().encode("utf-8"))
        return self.metadata(digest)

    def read(self, digest: str) -> bytes:
        body = self._path(digest, "bin").read_bytes()
        if hashlib.sha256(body).hexdigest() != digest:
            raise ValueError("Artifact integrity check failed")
        return body

    def metadata(self, digest: str) -> RawArtifact:
        value = RawArtifact.model_validate_json(self._path(digest, "json").read_bytes())
        if value.artifact_hash != digest or value.storage_path != self._path(digest, "bin").relative_to(self.root).as_posix():
            raise ValueError("Artifact metadata identity mismatch")
        return value

    def delete(self, digest: str) -> None:
        """Called only after database cleanup proves no remaining observations."""
        for suffix in ("bin", "json"):
            self._path(digest, suffix).unlink(missing_ok=True)

    def digests(self):
        for path in self.root.glob("[a-f0-9][a-f0-9]/*.bin"):
            digest = path.stem
            if re.fullmatch(r"[a-f0-9]{64}", digest) and path == self._path(digest, "bin"):
                yield digest
