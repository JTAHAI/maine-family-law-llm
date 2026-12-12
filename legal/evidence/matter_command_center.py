from __future__ import annotations

import hashlib
import html
import json
import os
import re
import threading
import uuid
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Iterable, Sequence

from legal.document_intelligence.privacy import MAX_FINDINGS, deterministic_privacy_review
from legal.evidence.work_product import EvidenceWorkProductStore
from legal.security.durable_io import atomic_write_bytes, durable_append_text, exclusive_file_lock, read_bounded_regular_file
from legal.security.local_encryption import LocalEnvelopeEncryptor, default_matter_passphrase

SCHEMA_VERSION = "matter_command_center_v1"
ALGORITHM_VERSION = "v2.0.0"
MAX_PRIVATE_BYTES = 256 * 1024 * 1024
ROOT_FOLDER = "21_MATTER_COMMAND_CENTER"
MAX_RECORDS = 25_000
MAX_NOTE_CHARS = 4_000
MAX_VARIANT_TEXT_CHARS = 1_000
ALLOWED_VARIANTS = {"metadata_only", "redacted", "full"}
ALLOWED_REVIEW_STATUS = {"approve_review", "request_changes", "reject"}
_LOCK = threading.RLock()


class MatterCommandCenterError(RuntimeError):
    def __init__(self, code: str, message: str, *, status_code: int = 400):
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code


@dataclass(frozen=True)
class MatterCommandCenterResult:
    status: str
    matter_id: str
    snapshot_id: str
    packet_id: str
    payload: dict[str, Any]
    artifacts: list[dict[str, Any]]
    warnings: list[str]
    blockers: list[str]
    reused_existing_build: bool = False

    def as_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "matter_id": self.matter_id,
            "snapshot_id": self.snapshot_id,
            "packet_id": self.packet_id,
            "payload": self.payload,
            "artifacts": self.artifacts,
            "warnings": sorted(set(self.warnings)),
            "blockers": sorted(set(self.blockers)),
            "reused_existing_build": self.reused_existing_build,
            "review_required": True,
        }


def _utc_now() -> str:
    return datetime.now(UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _canonical(payload: Any) -> bytes:
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def _sha(payload: Any) -> str:
    if isinstance(payload, bytes):
        return hashlib.sha256(payload).hexdigest()
    return hashlib.sha256(_canonical(payload)).hexdigest()


def _safe_text(value: Any, limit: int) -> str:
    return str(value or "").replace("\x00", "").strip()[:limit]


def _safe_locator(value: Any) -> str:
    raw = _safe_text(value, 500)
    if not raw:
        return ""
    return Path(raw.replace("\\", "/")).name or raw[:240]


def _record_text(row: dict[str, Any]) -> str:
    for key in ("text_content", "text", "derived_text", "content", "text_excerpt", "snippet"):
        value = row.get(key)
        if key == "text_excerpt" and str(value or "").startswith("Inventory-only ") and not row.get("text_content"):
            continue
        if isinstance(value, str) and value.strip():
            return value
    return ""


def _normalize_selected(values: Iterable[str] | None) -> set[str]:
    if isinstance(values, (str, bytes)):
        raise MatterCommandCenterError("invalid_snapshot_scope", "Select records by their individual IDs.")
    selected = set()
    for item in values or []:
        if not isinstance(item, str) or not item.strip() or len(item) > 256 or "\x00" in item:
            raise MatterCommandCenterError("invalid_snapshot_scope", "A selected record ID is invalid.")
        selected.add(item.strip())
    return selected


def _redacted_excerpt(text: str) -> str:
    review = deterministic_privacy_review(text)
    if review["finding_count"] >= MAX_FINDINGS:
        return "[REDACTED: privacy scan limit]"
    parts = []
    cursor = 0
    for finding in review["findings"]:
        if finding["start"] >= cursor:
            parts.extend((text[cursor:finding["start"]], finding["replacement"]))
        cursor = max(cursor, finding["end"])
    parts.append(text[cursor:])
    return "".join(parts)[:MAX_VARIANT_TEXT_CHARS]


def _packet_html(packet: dict[str, Any]) -> str:
    def esc(value: Any) -> str:
        return html.escape(str(value or ""))

    included = "".join(
        f"<li><strong>{esc(row['evidence_id'])}</strong> {esc(row.get('title'))} "
        f"<code>{esc(row.get('source_hash') or row.get('text_sha256') or '')}</code>"
        f"<p>{esc(row.get('text_excerpt') or row.get('text_excerpt_redacted'))}</p></li>"
        for row in packet.get("included_records") or []
    ) or "<li>No included records</li>"
    excluded = "".join(
        f"<li><strong>{esc(row.get('evidence_id') or row.get('title') or 'record')}</strong> - {esc(row.get('reason'))}</li>"
        for row in packet.get("excluded_records") or []
    ) or "<li>No excluded records</li>"
    work_product = packet.get("work_product") or {}
    summary = packet.get("coverage") or {}
    return (
        "<!doctype html><html lang=\"en\"><head><meta charset=\"utf-8\"><meta name=\"viewport\" content=\"width=device-width,initial-scale=1\">"
        f"<title>Matter Command Center {esc(packet.get('packet_id'))}</title>"
        "<style>body{font-family:Segoe UI,Arial,sans-serif;margin:0;background:#0d1620;color:#f4efe6}main{max-width:1200px;margin:auto;padding:28px}section,article{background:#121d2b;border:1px solid rgba(255,255,255,.08);border-radius:16px;padding:16px;margin:14px 0}code,pre{background:#08111b;border-radius:10px;padding:10px;display:block;overflow:auto}h1,h2,h3{margin-top:0}ul{line-height:1.6}.muted{color:#b4c0cf}</style></head><body><main>"
        f"<p class=\"muted\">Matter command center snapshot · review required · {esc(packet.get('generated_at'))}</p>"
        f"<h1>{esc(packet.get('matter_id'))}</h1>"
        f"<p><strong>Snapshot:</strong> {esc(packet.get('snapshot_id'))} · <strong>Packet:</strong> {esc(packet.get('packet_id'))}</p>"
        f"<p>{esc(packet.get('variant'))} · {esc(packet.get('disclosure_warning'))}</p>"
        f"<section><h2>Coverage</h2><pre>{esc(json.dumps(summary, indent=2, sort_keys=True))}</pre></section>"
        f"<section><h2>Included records</h2><ul>{included}</ul></section>"
        f"<section><h2>Excluded records</h2><ul>{excluded}</ul></section>"
        f"<section><h2>Work product</h2><pre>{esc(json.dumps({k: work_product.get(k) for k in ('build_id', 'summary', 'status', 'review_required', 'export_status')}, indent=2, sort_keys=True))}</pre></section>"
        "</main></body></html>"
    )


def _packet_markdown(packet: dict[str, Any]) -> str:
    lines = [
        "# Matter Command Center",
        "",
        f"- Matter ID: `{packet.get('matter_id')}`",
        f"- Snapshot ID: `{packet.get('snapshot_id')}`",
        f"- Packet ID: `{packet.get('packet_id')}`",
        f"- Generated: `{packet.get('generated_at')}`",
        f"- Variant: `{packet.get('variant')}`",
        f"- Review required: `{packet.get('review_required')}`",
        "",
        packet.get("disclosure_warning") or "",
        "",
        "## Coverage",
        "",
        "```json",
        json.dumps(packet.get("coverage") or {}, indent=2, sort_keys=True).replace(chr(96), "\\u0060"),
        "```",
        "",
        "## Included Records",
    ]
    for row in packet.get("included_records") or []:
        lines.append("    " + json.dumps(row, ensure_ascii=False))
    lines.extend(["", "## Excluded Records"])
    for row in packet.get("excluded_records") or []:
        lines.append("    " + json.dumps(row, ensure_ascii=False))
    return "\n".join(lines) + "\n"


def _read_json(path: Path) -> dict[str, Any]:
    if not path.is_file() or path.is_symlink():
        raise MatterCommandCenterError("command_center_record_unavailable", "The command-center record is unavailable.", status_code=404)
    try:
        payload = json.loads(read_bounded_regular_file(path, max_bytes=MAX_PRIVATE_BYTES))
        if isinstance(payload, dict):
            return payload
    except (OSError, ValueError):
        pass
    raise MatterCommandCenterError("command_center_record_invalid", "The command-center record is invalid.", status_code=409)


def _number(value: Any) -> int:
    try:
        return max(0, int(value or 0))
    except (ValueError, TypeError, OverflowError):
        return 0


def _record_id(raw: dict[str, Any]) -> str:
    value = str(raw.get("evidence_id") or raw.get("source_id") or "").strip()
    return value if len(value) <= 256 and "\x00" not in value else ""


def _row_digest(raw: Any) -> str:
    return hashlib.sha256(json.dumps(raw, ensure_ascii=False, sort_keys=True, default=str).encode()).hexdigest()


def _source_inventory(records: Sequence[dict[str, Any]]) -> dict[str, str]:
    """Hash all rows, including invalid/duplicate and beyond-budget rows, independent of input order."""
    buckets = defaultdict(list)
    for raw in records:
        identity = _record_id(raw) if isinstance(raw, dict) else ""
        buckets[identity].append(_row_digest(raw))
    return {key: _sha(sorted(values)) for key, values in sorted(buckets.items())}


def _processing_counts(raw: dict[str, Any], has_text: bool) -> dict[str, Any]:
    statuses = {str(raw.get(k, "")).strip().casefold() for k in ("ocr_status", "parser_status", "parse_status")}
    partial = bool(statuses & {"partial", "partially_parsed", "partial_success"} or raw.get("partial"))
    failed = bool(statuses & {"failed", "failure", "error", "unreadable", "unsupported", "corrupt"})
    failed_pages = _number(raw.get("failed_page_count") or raw.get("unreadable_page_count"))
    processed_pages = _number(raw.get("processed_page_count"))
    total = max(_number(raw.get("page_count") or raw.get("total_pages")), processed_pages + failed_pages)
    if _number(raw.get("page_number")) and not (processed_pages or failed_pages):
        # Individual page rows often carry a parent document's total; count this page only.
        total = 1
    unreadable = not has_text or failed or bool(total and failed_pages >= total)
    if unreadable:
        processed_pages, failed_pages = 0, total
    elif not partial and "processed_page_count" not in raw:
        processed_pages = total - failed_pages
    partial = not unreadable and (partial or failed_pages > 0 or processed_pages < total)
    return {
        "has_text": has_text,
        "processing_status": "unreadable" if unreadable else "partial" if partial else "processed",
        "processed_page_count": processed_pages,
        "failed_page_count": failed_pages,
        "unprocessed_page_count": max(0, total - processed_pages - failed_pages),
    }


def _coverage(included, excluded, selected, generation):
    reasons = Counter(row["reason"] for row in excluded)
    states = Counter(row["processing_status"] for row in included)
    return {
        "record_count": len(included),
        "discovered_record_count": len(included) + len(excluded),
        "selected_record_count": len(included) + reasons["record_limit"],
        "processed_record_count": states["processed"],
        "unreadable_record_count": states["unreadable"],
        "partial_record_count": states["partial"],
        "processed_page_count": sum(row["processed_page_count"] for row in included),
        "failed_page_count": sum(row["failed_page_count"] for row in included),
        "unprocessed_page_count": sum(row["unprocessed_page_count"] for row in included),
        "excluded_record_count": len(excluded),
        "excluded_reasons": dict(reasons),
        "duplicate_record_count": reasons["duplicate_evidence_id"],
        "unprocessed_record_count": reasons["record_limit"],
        "with_text_count": sum(row["has_text"] for row in included),
        "with_source_hash_count": sum(1 for row in included if row.get("source_hash")),
        "privacy_flag_count": sum(1 for row in included if row.get("privacy_status") not in ("", "pass", "reviewed", "cleared")),
        "source_types": sorted({row["source_type"] for row in included}),
        "issue_lanes": sorted({lane for row in included for lane in row["issue_lanes"]}),
        "selected_scope": "selected_records" if selected else "all_discovered",
        "selected_record_ids": sorted(selected),
        "source_generation": generation,
        "complete": bool(included) and not excluded and not selected and states["processed"] == len(included),
    }


def _check_id(value: str) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"[a-f0-9]{24}", value):
        raise MatterCommandCenterError("command_center_id_invalid", "Select an existing snapshot or packet.")
    return value


def _require_matter(payload: dict[str, Any], matter_id: str | None) -> None:
    if matter_id is not None and (not matter_id or payload.get("matter_id") != matter_id):
        raise MatterCommandCenterError("command_center_record_unavailable", "This item is not available in this matter.", status_code=404)


class MatterCommandCenterStore:
    def __init__(self, case_root: str | Path, *, encryption_key: str | None = None):
        self.case_root = Path(case_root).expanduser().resolve()
        if not self.case_root.is_dir():
            raise MatterCommandCenterError("case_root_unavailable", "The active matter is unavailable.", status_code=404)
        self.root = self.case_root / ROOT_FOLDER
        self.snapshots = self.root / "snapshots"
        self.packets = self.root / "packets"
        self.history = self.root / "packet_review_history.jsonl"
        self.health_history_path = self.root / "health_history.jsonl"
        self.active_snapshot_pointer = self.root / "ACTIVE_SNAPSHOT.json"
        self.active_packet_pointer = self.root / "ACTIVE_PACKET.json"
        for folder in (self.root, self.snapshots, self.packets):
            if folder.is_symlink() or folder.resolve() != folder:
                raise MatterCommandCenterError("command_center_symlink_refused", "A symlinked command-center directory was refused.", status_code=409)
            folder.mkdir(parents=True, exist_ok=True, mode=0o700)
        self._work_product = EvidenceWorkProductStore(self.case_root)
        self._encryptor = LocalEnvelopeEncryptor(encryption_key or os.environ.get("MAINE_MATTER_STORE_KEY") or default_matter_passphrase())

    def _inventory(self, records: Sequence[dict[str, Any]]) -> dict[str, str]:
        from legal.evidence.review_workbench import EvidenceReviewStore

        inventory = _source_inventory(records)
        state = self.case_root / "19_EVIDENCE_WORK_PRODUCT" / "review-workbench" / "evidence-review-state.json"
        if state.is_file():
            try:
                inventory["\x00review"] = EvidenceReviewStore(self.case_root).work_product_digest()
            except (ValueError, OSError) as exc:
                raise MatterCommandCenterError("review_state_unavailable", "The evidence review state could not be verified.", status_code=409) from exc
        return inventory

    def _record_rows(
        self,
        records: Sequence[dict[str, Any]],
        *,
        selected_record_ids: Iterable[str] | None = None,
        variant: str = "metadata_only",
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[str]]:
        selected = _normalize_selected(selected_record_ids)
        included, excluded, warnings = [], [], []
        seen = set()
        counts = Counter(_record_id(row) for row in records if isinstance(row, dict))
        ordered = sorted((row if isinstance(row, dict) else {} for row in records),
                         key=lambda row: (_record_id(row), _row_digest(row) if counts[_record_id(row)] > 1 else ""))
        for raw in ordered:
            evidence_id = _record_id(raw)
            parent_id = _safe_text(raw.get("parent_evidence_id"), 256)
            if not evidence_id:
                excluded.append({"reason": "missing_evidence_id"})
                continue
            if evidence_id in seen:
                excluded.append({"evidence_id": evidence_id, "reason": "duplicate_evidence_id"})
                continue
            seen.add(evidence_id)
            if selected and evidence_id not in selected and parent_id not in selected:
                excluded.append({"evidence_id": evidence_id, "reason": "outside_selected_scope"})
                continue
            if len(included) >= MAX_RECORDS:
                excluded.append({"evidence_id": evidence_id, "reason": "record_limit"})
                continue
            text = _record_text(raw)
            if not text:
                warnings.append(f"record_text_missing:{evidence_id}")
            source_hash = str(raw.get("source_hash") or raw.get("sha256") or "").strip().lower()
            if source_hash and not re.fullmatch("[a-f0-9]{64}", source_hash):
                warnings.append(f"invalid_source_hash:{evidence_id}")
                source_hash = ""
            row = {
                "evidence_id": evidence_id,
                "parent_evidence_id": parent_id,
                "source_type": _safe_text(raw.get("source_type") or raw.get("document_type") or "record", 120),
                "source_hash": source_hash,
                "text_sha256": _sha(text.encode("utf-8")),
                "page_number": _number(raw.get("page_number")),
                "privacy_status": _safe_text(raw.get("privacy_status"), 80),
                "parser_status": _safe_text(raw.get("parser_status"), 80),
                "ocr_status": _safe_text(raw.get("ocr_status"), 80),
                "canonical_evidence_id": _safe_text(raw.get("canonical_evidence_id") or evidence_id, 256),
                "record_state": "included",
                "review_required": True,
                "issue_lanes": [],
                **_processing_counts(raw, bool(text)),
            }
            # Titles, paths, subjects, notes and arbitrary tags are free text, not safe metadata.
            if variant == "full":
                row["title"] = _safe_text(raw.get("title") or raw.get("subject") or evidence_id, 300)
                row["source_locator"] = _safe_locator(raw.get("source_locator") or raw.get("source_path") or raw.get("filename"))
                lanes = raw.get("issue_lanes") or raw.get("issue_tags")
                if isinstance(lanes, list):
                    row["issue_lanes"] = [_safe_text(lane, 100) for lane in lanes if isinstance(lane, str)]
                row["text_excerpt"] = text[:MAX_VARIANT_TEXT_CHARS]
            elif variant == "redacted":
                row["text_excerpt_redacted"] = _redacted_excerpt(text)
            included.append(row)
        if any(row["reason"] == "record_limit" for row in excluded):
            warnings.append("selected_scope_exceeds_record_limit")
        return included, excluded, warnings

    def _snapshot_path(self, snapshot_id: str) -> Path:
        return self.snapshots / f"{_check_id(snapshot_id)}.json"

    def _packet_root(self, packet_id: str) -> Path:
        folder = self.packets / _check_id(packet_id)
        if folder.is_symlink() or folder.resolve().parent != self.packets:
            raise MatterCommandCenterError("command_center_symlink_refused", "Packet folder refused.", status_code=409)
        return folder

    def _packet_paths(self, packet_id: str) -> tuple[Path, Path]:
        root = self._packet_root(packet_id)
        return root / "packet.json", root / "receipt.json"

    def _write_json(self, path: Path, payload: dict[str, Any]) -> None:
        # Pointers contain opaque IDs only; private payloads and receipts are authenticated.
        if path not in (self.active_snapshot_pointer, self.active_packet_pointer):
            payload = self._encryptor.encrypt_json(payload)
        data = _canonical(payload)
        if len(data) > MAX_PRIVATE_BYTES:
            raise MatterCommandCenterError("snapshot_size_limit", "Select a smaller record scope before freezing.", status_code=413)
        atomic_write_bytes(path, data, mode=0o600)

    def _private_json(self, path: Path) -> dict[str, Any]:
        envelope = _read_json(path)
        try:
            value = self._encryptor.decrypt_json(envelope)
            if isinstance(value, dict):
                return value
        except (KeyError, ValueError, TypeError, AttributeError):
            pass
        raise MatterCommandCenterError("command_center_record_unverified", "The stored item could not be authenticated. Freeze a new snapshot.", status_code=409)

    def _activate(self, snapshot_id: str, packet_id: str) -> None:
        self._write_json(
            self.active_snapshot_pointer,
            {
                "schema_version": "active_matter_command_center_snapshot_v1",
                "snapshot_id": snapshot_id,
                "activated_at": _utc_now(),
            },
        )
        self._write_json(
            self.active_packet_pointer,
            {
                "schema_version": "active_matter_command_center_packet_v1",
                "packet_id": packet_id,
                "activated_at": _utc_now(),
            },
        )

    def freeze_snapshot(
        self,
        matter_id: str,
        records: Sequence[dict[str, Any]],
        *,
        selected_record_ids: Sequence[str] | None = None,
        variant: str = "metadata_only",
        approved: bool = False,
        note: str = "",
    ) -> dict[str, Any]:
        if approved is not True:
            raise MatterCommandCenterError("snapshot_approval_required", "Explicit approval is required before freezing a matter snapshot.", status_code=409)
        variant = str(variant).strip().lower()
        if variant not in ALLOWED_VARIANTS:
            raise MatterCommandCenterError("invalid_snapshot_variant", "Unsupported snapshot variant.")
        selected = sorted(_normalize_selected(selected_record_ids))
        included, excluded, warnings = self._record_rows(records, selected_record_ids=selected, variant=variant)
        if not included:
            raise MatterCommandCenterError("no_selected_records", "No indexed records were available for the snapshot.", status_code=404)
        inventory = self._inventory(records)
        generation = _sha(inventory)
        notes = _safe_text(note, MAX_NOTE_CHARS) if variant == "full" else ""
        fingerprint = _sha([ALGORITHM_VERSION, matter_id, variant, selected, generation, included, excluded, notes])
        snapshot_id = fingerprint[:24]
        snapshot_path = self._snapshot_path(snapshot_id)
        receipt_path = snapshot_path.with_suffix(".receipt.json")
        snapshot = {
            "schema_version": SCHEMA_VERSION,
            "algorithm_version": ALGORITHM_VERSION,
            "matter_id": matter_id,
            "snapshot_id": snapshot_id,
            "snapshot_fingerprint": fingerprint,
            "generated_at": _utc_now(),
            "variant": variant,
            "selected_record_ids": selected,
            "included_records": included,
            "excluded_records": excluded,
            "coverage": _coverage(included, excluded, selected, generation),
            "full_record_coverage": {
                "selected_scope": bool(selected),
                "current_record_fingerprint": generation,
                "record_fingerprint_match": True,
                "stale_snapshot": False,
            },
            "review_required": True,
            "export_status": "review_required",
            "notes": notes,
            "warnings": sorted(set(warnings)),
        }
        snapshot["snapshot_sha256"] = _sha(snapshot)
        with _LOCK, exclusive_file_lock(self.root / "freeze.lock"):
            if receipt_path.exists():
                snapshot = self._snapshot_payload(snapshot_id, matter_id)
            else:
                # The receipt is the commit marker. An interrupted write is never activated.
                self._write_json(snapshot_path, snapshot)
                self._write_json(receipt_path, {
                    "schema_version": "matter_command_center_snapshot_receipt_v2",
                    "snapshot_id": snapshot_id,
                    "matter_id": matter_id,
                    "snapshot_sha256": snapshot["snapshot_sha256"],
                    "source_inventory": inventory,
                    "review_required": True,
                })
            self._write_json(self.active_snapshot_pointer, {
                "schema_version": "active_matter_command_center_snapshot_v1", "snapshot_id": snapshot_id, "activated_at": _utc_now(),
            })
        return snapshot

    def _latest_snapshot_id(self) -> str:
        if self.active_snapshot_pointer.exists():
            try:
                snapshot_id = str(_read_json(self.active_snapshot_pointer).get("snapshot_id") or "")
                if self._snapshot_path(snapshot_id).is_file():
                    return snapshot_id
            except MatterCommandCenterError:
                pass
        candidates = [path for path in self.snapshots.glob("*.json")
                      if re.fullmatch(r"[0-9a-f]{24}", path.stem) and not path.is_symlink()
                      and path.with_suffix(".receipt.json").is_file()]
        return max(candidates, key=lambda p: p.stat().st_mtime_ns).stem if candidates else ""

    def _verified_snapshot(self, snapshot_id: str, matter_id: str | None) -> tuple[dict[str, Any], dict[str, str]]:
        path = self._snapshot_path(snapshot_id)
        snapshot = self._private_json(path)
        _require_matter(snapshot, matter_id)
        receipt = self._private_json(path.with_suffix(".receipt.json"))
        inventory = receipt.get("source_inventory")
        if (snapshot.get("snapshot_id") != snapshot_id or receipt.get("snapshot_id") != snapshot_id
                or receipt.get("matter_id") != snapshot.get("matter_id")
                or receipt.get("snapshot_sha256") != snapshot.get("snapshot_sha256")
                or snapshot.get("snapshot_sha256") != _sha({k: v for k, v in snapshot.items() if k != "snapshot_sha256"})
                or not isinstance(inventory, dict) or _sha(inventory) != snapshot["coverage"]["source_generation"]):
            raise MatterCommandCenterError("snapshot_tampered", "Stored snapshot failed verification.", status_code=409)
        return snapshot, inventory

    def _snapshot_payload(self, snapshot_id: str, matter_id: str | None = None) -> dict[str, Any]:
        return self._verified_snapshot(snapshot_id, matter_id)[0]

    def inspect_snapshot(self, matter_id: str, snapshot_id: str, records: Sequence[dict[str, Any]]) -> dict[str, Any]:
        snapshot, before = self._verified_snapshot(snapshot_id, matter_id)
        after = self._inventory(records)
        changed = before != after
        review_changed = before.pop("\x00review", None) != after.pop("\x00review", None)
        reasons = []
        if changed:
            if review_changed:
                reasons.append("matter_snapshot_review_changed")
            if before != after:
                reasons.append("matter_snapshot_source_changed")
            active, _, _ = self._record_rows(records, selected_record_ids=snapshot["selected_record_ids"])
            if {row["evidence_id"] for row in active} != {row["evidence_id"] for row in snapshot["included_records"]}:
                reasons.append("matter_snapshot_scope_changed")
        return {
            "snapshot": snapshot,
            "stale_snapshot_detected": changed,
            "stale_reasons": reasons,
            "changes_since_snapshot": {
                "added_record_ids": sorted((after.keys() - before.keys()) - {""}),
                "removed_record_ids": sorted((before.keys() - after.keys()) - {""}),
                "changed_record_ids": sorted(k for k in before.keys() & after.keys() if k and before[k] != after[k]),
                "source_generation_changed": changed,
                "review_state_changed": review_changed,
            },
            "review_required": True,
        }

    def source(self, matter_id: str, record_id: str, records: Sequence[dict[str, Any]], snapshot_id: str = "") -> dict[str, Any]:
        rows = [raw for raw in records if isinstance(raw, dict) and _record_id(raw) == record_id]
        if not record_id or len(rows) != 1:
            raise MatterCommandCenterError("command_center_source_unavailable", "A unique record is required.", status_code=404)
        if snapshot_id:
            state = self.inspect_snapshot(matter_id, snapshot_id, records)
            if state["stale_snapshot_detected"]:
                raise MatterCommandCenterError("matter_snapshot_source_changed", "Refresh the snapshot first.", status_code=409)
            if record_id not in {row["evidence_id"] for row in state["snapshot"]["included_records"]}:
                raise MatterCommandCenterError("command_center_source_unavailable", "The record is outside this selection.", status_code=404)
        row = self._record_rows(rows, variant="full")[0][0]
        text = _record_text(rows[0])
        return {
            "record_id": record_id,
            "source_hash": row["source_hash"],
            "source_token": _sha([matter_id, record_id, row["source_hash"], row["text_sha256"], row["page_number"]]),
            "page_number": row["page_number"],
            "source_locator": row["source_locator"],
            "text": text,
            "text_sha256": row["text_sha256"],
            "review_required": True,
        }

    def build_evidence_packet(
        self,
        matter_id: str,
        records: Sequence[dict[str, Any]],
        *,
        selected_record_ids: Sequence[str] | None = None,
        snapshot_id: str = "",
        variant: str = "metadata_only",
        approved: bool = False,
        note: str = "",
    ) -> dict[str, Any]:
        if approved is not True:
            raise MatterCommandCenterError("packet_approval_required", "Explicit approval is required before exporting an evidence packet.", status_code=409)
        if snapshot_id:
            state = self.inspect_snapshot(matter_id, snapshot_id, records)
            snapshot = state["snapshot"]
            if state["stale_snapshot_detected"]:
                raise MatterCommandCenterError("matter_snapshot_source_changed", "Freeze a new snapshot before building.", status_code=409)
            if (snapshot["variant"] != variant or
                    (selected_record_ids is not None and sorted(_normalize_selected(selected_record_ids)) != snapshot["selected_record_ids"])):
                raise MatterCommandCenterError("packet_snapshot_mismatch", "Review the snapshot scope and variant before building.", status_code=409)
        else:
            snapshot = self.freeze_snapshot(matter_id, records, selected_record_ids=selected_record_ids, variant=variant, approved=True, note=note)
        included = snapshot["included_records"]
        # Analysis runs only on permitted input. Never materialize the unrestricted
        # work-product store as a side effect of a scoped packet build.
        projected = []
        if snapshot["variant"] == "full":
            originals = {}
            for raw in records:
                if isinstance(raw, dict):
                    key = _record_id(raw)
                    if key not in originals or _row_digest(raw) < _row_digest(originals[key]):
                        originals[key] = raw
            for row in included:
                projected.append({**row, "text": _record_text(originals[row["evidence_id"]])})
        else:
            projected = [{**row, "text": row.get("text_excerpt_redacted", "")} for row in included]
        work_product = self._work_product.build(projected, persist=False)
        packet = {
            "schema_version": SCHEMA_VERSION,
            "algorithm_version": ALGORITHM_VERSION,
            "matter_id": matter_id,
            "snapshot_id": snapshot["snapshot_id"],
            "variant": snapshot["variant"],
            "generated_at": _utc_now(),
            "selected_record_ids": snapshot["selected_record_ids"] or [row["evidence_id"] for row in included],
            "included_records": included,
            "excluded_records": snapshot["excluded_records"],
            "coverage": snapshot["coverage"],
            "snapshot": snapshot,
            "work_product": work_product.packet,
            "work_product_record_count": len(work_product.packet["records"]),
            "work_product_unprocessed_count": len(included) - len(work_product.packet["records"]),
            "disclosure_warning": "Review before sharing. Automated redaction can miss private details." if snapshot["variant"] == "redacted" else "Human review required before sharing.",
            "stale_snapshot_detected": False,
            "stale_reasons": [],
            "review_required": True,
        }
        packet_id = _sha(packet)[:24]
        packet["packet_id"] = packet_id
        packet["packet_sha256"] = _sha(packet)
        receipt = {
            "schema_version": "matter_command_center_packet_receipt_v1",
            "matter_id": matter_id,
            "snapshot_id": snapshot["snapshot_id"],
            "packet_id": packet_id,
            "packet_sha256": packet["packet_sha256"],
            "snapshot_sha256": snapshot["snapshot_sha256"],
            "variant": packet["variant"],
            "included_record_ids": [row["evidence_id"] for row in included],
            "excluded_records": packet["excluded_records"],
            "work_product_build_id": work_product.build_id,
            "work_product_sha256": work_product.packet["packet_sha256"],
            "review_required": True,
            "generated_at": packet["generated_at"],
        }
        receipt["receipt_sha256"] = _sha(receipt)
        packet_json, receipt_path = self._packet_paths(packet_id)
        with _LOCK, exclusive_file_lock(self.root / "packet.lock"):
            if receipt_path.exists():
                self.packet(packet_id, matter_id=matter_id)
            else:
                packet_json.parent.mkdir(mode=0o700, exist_ok=True)
                self._write_json(packet_json, packet)
                self._write_json(receipt_path, receipt)
            self._activate(snapshot["snapshot_id"], packet_id)
        return packet | {"receipt": receipt, "work_product_result": work_product.as_dict()}

    def list_packets(self, matter_id: str | None = None, *, records: Sequence[dict[str, Any]] | None = None) -> dict[str, Any]:
        rows = []
        generation = _sha(self._inventory(records)) if records is not None else None
        for root in sorted((p for p in self.packets.iterdir() if p.is_dir() and not p.is_symlink()), key=lambda p: p.stat().st_mtime_ns, reverse=True):
            if not re.fullmatch("[a-f0-9]{24}", root.name) or not (root / "receipt.json").is_file():
                continue
            payload = self.packet(root.name)
            if matter_id is not None and payload["matter_id"] != matter_id:
                continue
            rows.append({
                **{key: payload[key] for key in ("packet_id", "matter_id", "snapshot_id", "variant", "generated_at", "packet_sha256")},
                "record_count": len(payload["included_records"]),
                "stale_snapshot_detected": generation is not None and generation != payload["coverage"]["source_generation"],
                "receipt_sha256": payload["receipt"]["receipt_sha256"],
                "review_required": True,
            })
        return {"schema_version": "matter_command_center_packet_list_v1", "packets": rows, "count": len(rows), "review_required": True}

    def _health_state(
        self,
        matter_id: str,
        records: Sequence[dict[str, Any]],
        *,
        snapshot: dict[str, Any] | None,
        stale: bool,
        stale_reasons: Sequence[str],
        packet_list: Sequence[dict[str, Any]],
        latest_packet_id: str,
    ) -> dict[str, Any]:
        included, _excluded, inventory_warnings = self._record_rows(records, variant="metadata_only")
        blockers: list[dict[str, Any]] = []

        def add(
            blocker_id: str,
            *,
            severity: str,
            title: str,
            detail: str,
            action_id: str,
            action_label: str,
            record_ids: Sequence[str] = (),
        ) -> None:
            blockers.append(
                {
                    "blocker_id": blocker_id,
                    "severity": severity,
                    "title": title,
                    "detail": detail,
                    "record_ids": sorted({str(item) for item in record_ids if str(item)})[:100],
                    "corrective_action": {
                        "action_id": action_id,
                        "label": action_label,
                        "scope": "active_matter_only",
                        "review_required": True,
                    },
                    "review_required": True,
                }
            )

        if not snapshot:
            add(
                "no_frozen_snapshot",
                severity="attention",
                title="No review snapshot has been frozen",
                detail="Freeze an explicit active-matter record scope before relying on a packet comparison.",
                action_id="freeze_review_snapshot",
                action_label="Freeze a new review snapshot",
            )
        if stale:
            for reason in sorted(set(stale_reasons)):
                add(
                    reason,
                    severity="attention",
                    title="Frozen snapshot no longer matches the active matter",
                    detail="Review the changed scope and freeze a new snapshot before using the old packet as current.",
                    action_id="review_scope_and_refreeze",
                    action_label="Review scope and freeze a replacement snapshot",
                )
        if not packet_list:
            add(
                "no_evidence_packet",
                severity="attention",
                title="No evidence packet has been built",
                detail="A packet is not available for handoff or comparison until a reviewed snapshot is selected and built.",
                action_id="build_review_required_packet",
                action_label="Build a review-required evidence packet",
            )
        missing_hashes = [row["evidence_id"] for row in included if not row.get("source_hash")]
        if missing_hashes:
            add(
                "source_hash_missing",
                severity="attention",
                title="Some active-matter records lack a source hash",
                detail="Inspect these records before treating them as provenance-bound evidence.",
                action_id="inspect_record_provenance",
                action_label="Inspect record provenance",
                record_ids=missing_hashes,
            )
        privacy_review = [
            row["evidence_id"]
            for row in included
            if str(row.get("privacy_status") or "").strip()
            and str(row.get("privacy_status") or "").strip().lower() not in {"pass", "cleared", "reviewed"}
        ]
        if privacy_review:
            add(
                "privacy_review_required",
                severity="attention",
                title="Some records retain a privacy-review status",
                detail="Review privacy findings before selecting these records for a shareable or full-content work product.",
                action_id="review_record_privacy",
                action_label="Review record privacy status",
                record_ids=privacy_review,
            )
        parser_review = [
            row["evidence_id"]
            for row in included
            if any(
                str(row.get(field) or "").strip().lower() not in {"", "pass", "complete", "not_required"}
                for field in ("parser_status", "ocr_status")
            )
        ]
        if parser_review:
            add(
                "parser_or_ocr_review_required",
                severity="attention",
                title="Some records have parser or OCR review signals",
                detail="Inspect the original record and the local extraction before relying on derived text.",
                action_id="inspect_parser_or_ocr_result",
                action_label="Inspect parser or OCR result",
                record_ids=parser_review,
            )
        if latest_packet_id:
            packet_reviews = self.review_history(latest_packet_id).get("history") or []
            if not packet_reviews:
                add(
                    "latest_packet_review_not_recorded",
                    severity="attention",
                    title="The latest evidence packet has no recorded reviewer decision",
                    detail="A generated packet remains review-required until a reviewer records an outcome.",
                    action_id="record_packet_reviewer_decision",
                    action_label="Record a packet reviewer decision",
                )
        warning_ids = [str(item).split(":", 1)[-1] for item in inventory_warnings if ":" in str(item)]
        return {
            "schema_version": "matter_command_center_health_v1",
            "matter_id": matter_id,
            "record_count": len(included),
            "packet_count": len(packet_list),
            "latest_packet_id": latest_packet_id,
            "snapshot_id": str(snapshot.get("snapshot_id") or "") if snapshot else "",
            "stale_snapshot_detected": bool(stale),
            "blockers": blockers,
            "blocker_count": len(blockers),
            "inventory_warning_record_ids": sorted(set(warning_ids))[:100],
            "review_required": True,
            "health_status": "attention_required" if blockers else "review_required_no_known_blocker",
        }

    def _history_rows(self, path: Path) -> list[dict[str, Any]]:
        if not path.exists():
            return []
        code = "command_center_health_history_tampered" if path == self.health_history_path else "command_center_review_history_tampered"
        previous = "0" * 64
        rows = []
        try:
            for line in read_bounded_regular_file(path, max_bytes=MAX_PRIVATE_BYTES).splitlines():
                payload = json.loads(line)
                if "sealed" in payload:
                    row = self._encryptor.decrypt_json(payload["sealed"])
                    if payload.get("health_status") != row.get("health_status"):
                        raise ValueError
                else:
                    # Existing hash-chained entries from earlier versions remain readable.
                    row = payload
                if (row["previous_entry_sha256"] != previous
                        or row["entry_sha256"] != _sha({k: v for k, v in row.items() if k != "entry_sha256"})):
                    raise ValueError
                previous = row["entry_sha256"]
                rows.append(row)
        except (ValueError, KeyError, TypeError, AttributeError, OSError) as exc:
            raise MatterCommandCenterError(code, "Stored history failed verification.", status_code=409) from exc
        return rows

    def _append_history(self, path: Path, entry: dict[str, Any]) -> None:
        sealed = {"sealed": self._encryptor.encrypt_json(entry)}
        if "health_status" in entry:
            sealed["health_status"] = entry["health_status"]
        durable_append_text(path, json.dumps(sealed, sort_keys=True) + "\n")

    def _load_health_history(self, matter_id: str) -> list[dict[str, Any]]:
        return [r for r in self._history_rows(self.health_history_path) if r["matter_id"] == matter_id]

    def _record_health_state(self, health: dict[str, Any]) -> list[dict[str, Any]]:
        matter_id = str(health.get("matter_id") or "")
        previous = self._load_health_history(matter_id)
        fingerprint_payload = {key: value for key, value in health.items() if key not in {"observed_at", "health_id", "state_sha256", "entry_sha256"}}
        fingerprint = _sha(fingerprint_payload)
        if previous and str(previous[-1].get("state_sha256") or "") == fingerprint:
            return previous
        entry = {
            **fingerprint_payload,
            "health_id": fingerprint[:24],
            "observed_at": _utc_now(),
            "state_sha256": fingerprint,
            "previous_entry_sha256": str(previous[-1].get("entry_sha256") or "0" * 64) if previous else "0" * 64,
        }
        entry["entry_sha256"] = _sha(entry)
        self._append_history(self.health_history_path, entry)
        return [*previous, entry]

    def health_history(self, matter_id: str) -> dict[str, Any]:
        rows = self._load_health_history(matter_id)
        return {
            "schema_version": "matter_command_center_health_history_v1",
            "matter_id": matter_id,
            "history": rows[-100:],
            "count": len(rows),
            "review_required": True,
        }

    def command_center(self, matter_id: str, records: Sequence[dict[str, Any]]) -> dict[str, Any]:
        latest_snapshot_id = self._latest_snapshot_id()
        state = self.inspect_snapshot(matter_id, latest_snapshot_id, records) if latest_snapshot_id else {}
        snapshot = state.get("snapshot")
        latest_packet_id = ""
        if self.active_packet_pointer.exists():
            try:
                latest_packet_id = _safe_text(_read_json(self.active_packet_pointer).get("packet_id"), 64)
            except MatterCommandCenterError:
                latest_packet_id = ""
        stale = bool(state.get("stale_snapshot_detected"))
        stale_reasons = state.get("stale_reasons", [])
        packet_list = self.list_packets(matter_id, records=records)["packets"]
        if latest_packet_id not in {p["packet_id"] for p in packet_list}:
            latest_packet_id = ""
        current, excluded, _ = self._record_rows(records)
        coverage = _coverage(current, excluded, [], _sha(self._inventory(records)))
        health = self._health_state(
            matter_id,
            records,
            snapshot=snapshot,
            stale=stale,
            stale_reasons=stale_reasons,
            packet_list=packet_list,
            latest_packet_id=latest_packet_id,
        )
        with _LOCK, exclusive_file_lock(self.root / "health.lock"):
            health_history = self._record_health_state(health)
        return {
            "schema_version": SCHEMA_VERSION,
            "matter_id": matter_id,
            "coverage": coverage,
            "changes_since_snapshot": state.get("changes_since_snapshot", {}),
            "latest_snapshot_id": latest_snapshot_id,
            "latest_packet_id": latest_packet_id,
            "snapshot": snapshot,
            "stale_snapshot_detected": stale,
            "stale_reasons": stale_reasons,
            "packet_list": packet_list,
            "health": health,
            "health_history": health_history[-100:],
            "review_required": True,
        }

    def packet(self, packet_id: str, *, matter_id: str | None = None, records: Sequence[dict[str, Any]] | None = None) -> dict[str, Any]:
        packet_json, receipt_path = self._packet_paths(packet_id)
        payload = self._private_json(packet_json)
        _require_matter(payload, matter_id)
        receipt = self._private_json(receipt_path)
        if (payload.get("packet_id") != packet_id
                or payload.get("packet_sha256") != _sha({k: v for k, v in payload.items() if k != "packet_sha256"})
                or receipt.get("receipt_sha256") != _sha({k: v for k, v in receipt.items() if k != "receipt_sha256"})
                or any(receipt.get(key) != payload.get(key) for key in ("matter_id", "packet_id", "snapshot_id", "packet_sha256", "variant"))
                or receipt.get("snapshot_sha256") != payload["snapshot"]["snapshot_sha256"]
                or receipt.get("work_product_sha256") != payload["work_product"]["packet_sha256"]):
            raise MatterCommandCenterError("packet_tampered", "The packet or receipt failed its integrity check.", status_code=409)
        if records is not None:
            state = self.inspect_snapshot(payload["matter_id"], payload["snapshot_id"], records)
            if payload["snapshot"] != state["snapshot"]:
                raise MatterCommandCenterError("snapshot_tampered", "Snapshot does not match the packet.", status_code=409)
            payload.update({key: state[key] for key in ("stale_snapshot_detected", "stale_reasons", "changes_since_snapshot")})
        return payload | {"receipt": receipt}

    def receipt(self, packet_id: str, *, matter_id: str | None = None) -> dict[str, Any]:
        return self.packet(packet_id, matter_id=matter_id)["receipt"]

    def export_packet(self, packet_id: str, *, matter_id: str, records: Sequence[dict[str, Any]], format: str = "json") -> bytes:
        packet = self.packet(packet_id, matter_id=matter_id, records=records)
        if packet["stale_snapshot_detected"]:
            raise MatterCommandCenterError("matter_snapshot_source_changed", "Review and refresh sources before exporting.", status_code=409)
        packet.pop("changes_since_snapshot")
        if format == "json":
            return _canonical(packet)
        if format == "html":
            return _packet_html(packet).encode("utf-8")
        if format == "md":
            return _packet_markdown(packet).encode("utf-8")
        raise MatterCommandCenterError("invalid_packet_format", "Choose JSON, Markdown or HTML.")

    def compare_packets(self, left_packet_id: str, right_packet_id: str, *, matter_id: str | None = None) -> dict[str, Any]:
        left = self.packet(left_packet_id, matter_id=matter_id)
        right = self.packet(right_packet_id, matter_id=left["matter_id"])
        left_ids = {r["evidence_id"]: r for r in left["included_records"]}
        right_ids = {r["evidence_id"]: r for r in right["included_records"]}
        return {
            "schema_version": "matter_command_center_packet_compare_v1",
            "left_packet_id": left_packet_id,
            "right_packet_id": right_packet_id,
            "left_snapshot_id": left["snapshot_id"],
            "right_snapshot_id": right["snapshot_id"],
            "same_packet": left["packet_sha256"] == right["packet_sha256"],
            "same_record_scope": left_ids.keys() == right_ids.keys(),
            "added_record_ids": sorted(right_ids.keys() - left_ids.keys()),
            "removed_record_ids": sorted(left_ids.keys() - right_ids.keys()),
            "changed_record_ids": sorted(k for k in left_ids.keys() & right_ids.keys()
                                         if any(left_ids[k][field] != right_ids[k][field] for field in ("source_hash", "text_sha256", "page_number"))),
            "review_required": True,
        }

    def review_packet(
        self,
        packet_id: str,
        *,
        reviewer_name: str,
        reviewer_role: str,
        review_status: str,
        note: str = "",
        approved: bool = False,
        matter_id: str | None = None,
        records: Sequence[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        if approved is not True:
            raise MatterCommandCenterError("packet_review_approval_required", "Explicit approval is required before recording a packet review.", status_code=409)
        normalized_status = str(review_status or "").strip().lower()
        if normalized_status not in ALLOWED_REVIEW_STATUS:
            raise MatterCommandCenterError("invalid_packet_review_status", "Unsupported review status.")
        packet = self.packet(packet_id, matter_id=matter_id, records=records)
        if packet["stale_snapshot_detected"]:
            raise MatterCommandCenterError("matter_snapshot_source_changed", "Refresh sources before reviewing.", status_code=409)
        entry = {
            "schema_version": "matter_command_center_packet_review_v1",
            "review_id": uuid.uuid4().hex,
            "packet_id": packet_id,
            "packet_sha256": packet["packet_sha256"],
            "matter_id": packet["matter_id"],
            "snapshot_id": packet["snapshot_id"],
            "reviewer_name": _safe_text(reviewer_name, 160),
            "reviewer_role": _safe_text(reviewer_role, 80),
            "review_status": normalized_status,
            "note": _safe_text(note, MAX_NOTE_CHARS),
            "created_at": _utc_now(),
            "review_required": True,
        }
        with _LOCK, exclusive_file_lock(self.root / "review.lock"):
            history = self._history_rows(self.history)
            entry["previous_entry_sha256"] = history[-1]["entry_sha256"] if history else "0" * 64
            entry["entry_sha256"] = _sha(entry)
            self._append_history(self.history, entry)
        return entry

    def review_history(self, packet_id: str | None = None, *, matter_id: str | None = None) -> dict[str, Any]:
        rows = [row for row in self._history_rows(self.history)
                if (packet_id is None or row["packet_id"] == packet_id) and (matter_id is None or row["matter_id"] == matter_id)]
        return {
            "schema_version": "matter_command_center_packet_review_history_v1",
            "packet_id": packet_id or "",
            "history": rows,
            "count": len(rows),
            "review_required": True,
        }

    def verify(self, packet_id: str | None = None, *, matter_id: str | None = None, records: Sequence[dict[str, Any]] | None = None) -> dict[str, Any]:
        target = packet_id or (_read_json(self.active_packet_pointer).get("packet_id") if self.active_packet_pointer.exists() else "")
        if not target:
            return {"status": "blocked", "blockers": ["no_command_center_builds"], "review_required": True}
        packet = self.packet(target, matter_id=matter_id, records=records)
        blockers = packet["stale_reasons"]
        return {"status": "blocked" if blockers else "pass", "blockers": blockers, "packet_id": target, "review_required": True}
