"""Device-protected scope binding for a verified, read-only recovery copy.

Restored state files must remain byte-identical. Only restore_backup, after
verifying the source manifest, writes this sidecar into its staging directory.
A directory name or a client-provided matter ID is not a recovery grant.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

from legal.security.durable_io import atomic_write_bytes, read_bounded_regular_file
from legal.security.local_encryption import LocalEnvelopeEncryptor, default_matter_passphrase

MARKER = ".mfl-recovery-scope.enc"
REVIEW_STATE = "19_EVIDENCE_WORK_PRODUCT/review-workbench/evidence-review-state.json"
PRODUCTIVITY_STATE = "45_PRODUCTIVITY_STUDIO/productivity.json.enc"


def _vault() -> LocalEnvelopeEncryptor:
    return LocalEnvelopeEncryptor(default_matter_passphrase() + ":isolated-recovery:v1")


def _destination(root: Path) -> str:
    return hashlib.sha256(str(root.resolve()).encode()).hexdigest()


def seal_recovery(staged: Path, destination: Path, original: Path, restored: list[dict]) -> None:
    hashes = {row["path"]: row["sha256"] for row in restored if row["path"] in {REVIEW_STATE, PRODUCTIVITY_STATE}}
    if not hashes:
        return
    payload = {
        "destination": _destination(destination),
        "source_scope": _destination(original)[:24],
        "source_id": original.name,
        "hashes": hashes,
    }
    atomic_write_bytes(staged / MARKER, json.dumps(_vault().encrypt_json(payload)).encode(), mode=0o600)


def verified_recovery(root: Path, relative: str, state_bytes: bytes) -> dict:
    marker = root / MARKER
    envelope = json.loads(read_bounded_regular_file(marker, max_bytes=16 * 1024))
    grant = _vault().decrypt_json(envelope)
    if (grant.get("destination") != _destination(root)
            or grant.get("hashes", {}).get(relative) != hashlib.sha256(state_bytes).hexdigest()):
        raise ValueError("isolated_recovery_binding_invalid")
    return grant
