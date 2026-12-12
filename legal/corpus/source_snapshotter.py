from __future__ import annotations

import hashlib
import json
import re
import stat
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from legal.connectors.base import RetrievedSource
from legal.corpus.source_normalizer import slugify, stable_source_id
from legal.security.durable_io import atomic_write_bytes, exclusive_file_lock, read_bounded_regular_file

_MANIFEST_NAME = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,95}\.json")
_SHA256 = re.compile(r"[0-9a-f]{64}")
_WINDOWS_DEVICES = {"CON", "PRN", "AUX", "NUL"} | {
    f"{prefix}{number}" for prefix in ("COM", "LPT") for number in range(1, 10)
}


def _check_authority_path(path: Path) -> None:
    for part in (path, *path.parents):
        try:
            metadata = part.lstat()
        except FileNotFoundError:
            continue
        if stat.S_ISLNK(metadata.st_mode) or getattr(metadata, "st_file_attributes", 0) & 0x400:
            raise ValueError("authority_snapshot_link_refused")


@dataclass(frozen=True)
class SourceSnapshot:
    source_id: str
    raw_path: Path
    metadata_path: Path
    sha256: str
    previous_sha256: str = ""
    retrieved_at: str = ""


class SourceSnapshotter:
    """Write raw official authority snapshots outside the source repository."""

    def __init__(self, base_dir: str | Path) -> None:
        self.base_dir = Path(base_dir)

    def _source_dir(self, source_id: str) -> Path:
        component = slugify(source_id)
        if component != source_id or component.upper() in _WINDOWS_DEVICES:
            component = stable_source_id("snapshot", source_id)
        return self.base_dir / component

    @staticmethod
    def _read_metadata(path: Path) -> dict[str, Any]:
        _check_authority_path(path)
        value = json.loads(read_bounded_regular_file(path, max_bytes=256 * 1024))
        if not isinstance(value, dict):
            raise ValueError("authority_snapshot_metadata_invalid")
        datetime.fromisoformat(str(value.get("retrieved_at") or ""))
        return value

    def _latest_digest(self, source_id: str) -> str:
        source_dir = self._source_dir(source_id)
        latest = source_dir / "latest.json"
        _check_authority_path(latest)
        if not latest.exists():
            return ""
        payload = self._read_metadata(latest)
        digest = str(payload.get("sha256") or "")
        if payload.get("source_id") != source_id or not _SHA256.fullmatch(digest):
            raise ValueError("authority_snapshot_identity_collision")
        metadata = source_dir / digest[:2] / f"{digest}.json"
        if payload.get("metadata_path") != str(metadata) or payload.get("snapshot_path") not in {
            str(metadata.with_suffix(".html")), str(metadata.with_suffix(".pdf"))
        }:
            raise ValueError("authority_snapshot_pointer_invalid")
        return digest

    def verify_snapshot(self, *, source_id: str, digest: str, path: Path) -> dict[str, Any]:
        if not _SHA256.fullmatch(digest) or path.suffix not in {".html", ".pdf"}:
            raise ValueError("authority_snapshot_identity_invalid")
        if path != self._source_dir(source_id) / digest[:2] / f"{digest}{path.suffix}":
            raise ValueError("authority_snapshot_path_invalid")
        _check_authority_path(path)
        metadata = self._read_metadata(path.with_suffix(".json"))
        content = read_bounded_regular_file(path, max_bytes=25 * 1024 * 1024)
        if not content or hashlib.sha256(content).hexdigest() != digest:
            raise ValueError("authority_snapshot_hash_mismatch")
        if (metadata.get("source_id") != source_id or metadata.get("sha256") != digest
                or metadata.get("byte_count") != len(content)):
            raise ValueError("authority_snapshot_metadata_mismatch")
        return metadata

    def write(self, retrieved: RetrievedSource, *, source_id: str, publish: bool = True) -> SourceSnapshot:
        source_dir = self._source_dir(source_id)
        lock = source_dir / ".snapshot.lock"
        _check_authority_path(lock)
        with exclusive_file_lock(lock):
            snapshot = self._write_snapshot(retrieved, source_id=source_id, source_dir=source_dir)
            if publish:
                self._publish_pointer(snapshot)
            return snapshot

    def _write_snapshot(self, retrieved: RetrievedSource, *, source_id: str, source_dir: Path) -> SourceSnapshot:
        digest = retrieved.sha256
        target_dir = source_dir / digest[:2]
        previous_sha256 = self._latest_digest(source_id)

        suffix = ".pdf" if "pdf" in retrieved.target.expected_content_type else ".html"
        raw_path = target_dir / f"{digest}{suffix}"
        metadata_path = target_dir / f"{digest}.json"
        _check_authority_path(raw_path)
        _check_authority_path(metadata_path)
        if not retrieved.content or len(retrieved.content) > 25 * 1024 * 1024:
            raise ValueError("authority_snapshot_size_invalid")
        if not raw_path.exists():
            atomic_write_bytes(raw_path, retrieved.content)
        metadata = {
            "source_id": source_id,
            "target_id": retrieved.target.target_id,
            "url": retrieved.target.url,
            "final_url": retrieved.final_url,
            "status_code": retrieved.status_code,
            "content_type": retrieved.content_type,
            "retrieved_at": retrieved.retrieved_at.isoformat(),
            "sha256": digest,
            "parser_name": retrieved.target.parser_name,
            "byte_count": len(retrieved.content),
            "previous_sha256": previous_sha256 or None,
            "fetch_metadata": retrieved.fetch_metadata,
        }
        if not metadata_path.exists():
            self._write_json(metadata_path, metadata)
        persisted = self.verify_snapshot(source_id=source_id, digest=digest, path=raw_path)
        if any(persisted.get(key) != metadata[key] for key in ("target_id", "url", "parser_name")):
            raise ValueError("authority_snapshot_metadata_mismatch")
        return SourceSnapshot(
            source_id=source_id,
            raw_path=raw_path,
            metadata_path=metadata_path,
            sha256=digest,
            previous_sha256=previous_sha256,
            retrieved_at=retrieved.retrieved_at.isoformat(),
        )

    def publish_staged(self, snapshot: SourceSnapshot) -> None:
        lock = self._source_dir(snapshot.source_id) / ".snapshot.lock"
        _check_authority_path(lock)
        with exclusive_file_lock(lock):
            previous = self._latest_digest(snapshot.source_id)
            if previous not in {snapshot.previous_sha256, snapshot.sha256}:
                raise ValueError("authority_snapshot_generation_changed")
            self._publish_pointer(snapshot)

    def _publish_pointer(self, snapshot: SourceSnapshot) -> None:
        # A same-content refresh must not create a self-referential lineage.
        if snapshot.sha256 == snapshot.previous_sha256:
            return
        self._write_json(self._source_dir(snapshot.source_id) / "latest.json", {
            "source_id": snapshot.source_id,
            "sha256": snapshot.sha256,
            "previous_sha256": snapshot.previous_sha256 or None,
            "snapshot_path": str(snapshot.raw_path),
            "metadata_path": str(snapshot.metadata_path),
            "retrieved_at": snapshot.retrieved_at,
        })

    def write_manifest(self, records: list[dict[str, Any]], *, filename: str = "source_manifest.json") -> Path:
        return self.write_json_report(records, filename=filename)

    def write_json_report(self, payload: Any, *, filename: str) -> Path:
        if not _MANIFEST_NAME.fullmatch(filename) or filename.partition(".")[0].upper() in _WINDOWS_DEVICES:
            raise ValueError("authority_manifest_filename_invalid")
        path = self.base_dir / filename
        _check_authority_path(path)
        self._write_json(path, payload)
        return path

    @staticmethod
    def _write_json(path: Path, payload: Any) -> None:
        atomic_write_bytes(path, json.dumps(payload, indent=2, sort_keys=True).encode("utf-8"))
