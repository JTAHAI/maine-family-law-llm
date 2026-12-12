"""Fictional, offline checks of scoped command-center persistence and exports."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from legal.evidence import matter_command_center as center
from legal.evidence.review_workbench import EvidenceReviewStore

KEY = "fictional-snapshot-test-secret"
MATTER = "fictional-matter"
PRIVATE = "fictional-internal-only"
EMAIL = "fictional@example.invalid"


def _records():
    return [
        {"evidence_id": "A", "source_hash": "a" * 64, "text": f"On 2026-01-13 contact {EMAIL}.",
         "title": PRIVATE, "filename": PRIVATE, "issue_lanes": [PRIVATE], "page_number": 1},
        {"evidence_id": "B", "source_hash": "b" * 64, "parent_evidence_id": "A", "text": "  ", "page_number": 2},
        {"evidence_id": "C", "source_hash": "c" * 64, "text": "Partial", "parser_status": "partial",
         "processed_page_count": 2, "failed_page_count": 1, "page_count": 4},
        {"evidence_id": "D", "text": "Outside the selected scope."},
    ]


def _open(root: Path):
    return center.MatterCommandCenterStore(root, encryption_key=KEY)


def test_record_coverage_counts_overflow_without_hiding_unprocessed_source_changes(tmp_path, monkeypatch):
    monkeypatch.setattr(center, "MAX_RECORDS", 3)
    store = _open(tmp_path)
    records = [*_records(), _records()[0], {}]
    frozen = store.freeze_snapshot(MATTER, records, approved=True)
    cov = frozen["coverage"]
    assert cov["discovered_record_count"] == 6 and cov["selected_record_count"] == 4
    assert cov["record_count"] == 3 and cov["with_text_count"] == 2
    assert cov["processed_record_count"] == 1 and cov["processed_page_count"] == 3
    assert cov["partial_record_count"] == 1 and cov["unreadable_record_count"] == 1
    assert cov["failed_page_count"] == 2 and cov["unprocessed_page_count"] == 1
    assert cov["excluded_reasons"] == {"record_limit": 1, "missing_evidence_id": 1, "duplicate_evidence_id": 1}
    assert cov["unprocessed_record_count"] == 1 and not cov["complete"]
    assert store.freeze_snapshot(MATTER, records[::-1], approved=True) == frozen
    # Missing/corrupt pointer recovery must never open a newer receipt as a snapshot.
    store.active_snapshot_pointer.write_text("not-json", encoding="utf-8")
    assert store.command_center(MATTER, records)["latest_snapshot_id"] == frozen["snapshot_id"]
    records[3]["text"] = "Changed beyond limit"
    changed = _open(tmp_path).inspect_snapshot(MATTER, frozen["snapshot_id"], records)
    assert changed["stale_snapshot_detected"] and changed["changes_since_snapshot"]["changed_record_ids"] == ["D"]
    with pytest.raises(center.MatterCommandCenterError, match="Freeze a new snapshot"):
        store.build_evidence_packet(MATTER, records, approved=True, snapshot_id=frozen["snapshot_id"])
    assert store.command_center(MATTER, records)["latest_snapshot_id"] == frozen["snapshot_id"]
    assert store.freeze_snapshot(MATTER, records, approved=True)["snapshot_id"] != frozen["snapshot_id"]


@pytest.mark.parametrize("variant", ["metadata_only", "redacted", "full"])
def test_variant_seals_all_persistent_artifacts_and_verifies_exports(tmp_path, variant):
    store = _open(tmp_path)
    records = _records()
    kwargs = dict(approved=True, variant=variant, selected_record_ids=["A"], note=PRIVATE)
    frozen = store.freeze_snapshot(MATTER, records, **kwargs)
    state = store.build_evidence_packet(MATTER, records, snapshot_id=frozen["snapshot_id"], **kwargs)
    packet_id = state["packet_id"]
    assert state["receipt"]["included_record_ids"] == ["A", "B"]
    assert state["coverage"]["excluded_reasons"] == {"outside_selected_scope": 2}
    assert "Outside the selected scope" not in json.dumps(state)
    assert (EMAIL in json.dumps(state)) == (variant == "full")
    assert (PRIVATE in json.dumps(state)) == (variant == "full")
    assert ("[REDACTED_EMAIL]" in json.dumps(state)) == (variant == "redacted")
    store = _open(tmp_path)
    assert store.verify(packet_id, matter_id=MATTER, records=records)["status"] == "pass"
    assert store.source(MATTER, "A", records, frozen["snapshot_id"])["text"] == records[0]["text"]
    with pytest.raises(center.MatterCommandCenterError):
        store.source(MATTER, "C", records, frozen["snapshot_id"])
    with pytest.raises(center.MatterCommandCenterError):
        store.packet(packet_id, matter_id="other")
    with pytest.raises(center.MatterCommandCenterError):
        store.packet("../packet")
    store.review_packet(packet_id, approved=True, reviewer_name=PRIVATE, reviewer_role="reviewer",
                        review_status="approve_review", note=PRIVATE, matter_id=MATTER, records=records)
    assert _open(tmp_path).review_history(packet_id, matter_id=MATTER)["history"][0]["note"] == PRIVATE
    assert _open(tmp_path).command_center(MATTER, records)["latest_packet_id"] == packet_id
    for fmt in ("json", "md", "html"):
        export = store.export_packet(packet_id, format=fmt, matter_id=MATTER, records=records).decode()
        assert "processed_record_count" in export
        assert (EMAIL in export) == (variant == "full")
        assert ("[REDACTED_EMAIL]" in export) == (variant == "redacted")
    for path in tmp_path.rglob("*"):
        if path.is_file():
            data = path.read_bytes()
            assert EMAIL.encode() not in data and PRIVATE.encode() not in data
            assert path.suffix not in (".html", ".md")
    records[3]["parser_status"] = "error"
    assert _open(tmp_path).verify(packet_id, matter_id=MATTER, records=records)["status"] == "blocked"
    with pytest.raises(center.MatterCommandCenterError):
        store.export_packet(packet_id, matter_id=MATTER, records=records)
    with pytest.raises(center.MatterCommandCenterError):
        store.review_packet(packet_id, approved=True, reviewer_name="R", reviewer_role="reviewer",
                            review_status="approve_review", matter_id=MATTER, records=records)
    receipt = store.packets / packet_id / "receipt.json"
    receipt.write_text("{}", encoding="utf-8")
    with pytest.raises(center.MatterCommandCenterError):
        store.receipt(packet_id, matter_id=MATTER)


def test_changed_review_invalidates_even_when_record_bytes_do_not_change(tmp_path, monkeypatch):
    monkeypatch.setenv("MFL_VAULT_KEY_ROOT", str(tmp_path / "fictional-keys"))
    store = _open(tmp_path)
    records = _records()
    packet = store.build_evidence_packet(MATTER, records, approved=True)
    EvidenceReviewStore(tmp_path).build_timeline(records)
    stale = _open(tmp_path).inspect_snapshot(MATTER, packet["snapshot_id"], records)
    assert stale["stale_reasons"] == ["matter_snapshot_review_changed"]
    assert stale["changes_since_snapshot"]["changed_record_ids"] == []
    with pytest.raises(center.MatterCommandCenterError):
        store.export_packet(packet["packet_id"], matter_id=MATTER, records=records)
    updated = store.freeze_snapshot(MATTER, records, approved=True)
    assert updated["snapshot_id"] != packet["snapshot_id"]
    assert not _open(tmp_path).inspect_snapshot(MATTER, updated["snapshot_id"], records)["stale_snapshot_detected"]


def test_full_work_product_preserves_exact_indexed_offsets_and_reported_speech(tmp_path):
    raw = '  \x00 A parent said “the court finds   it” on 2026-01-13.'
    records = [{"evidence_id": "A", "source_type": "email", "text": raw}]
    packet = _open(tmp_path).build_evidence_packet(MATTER, records, approved=True, variant="full")
    event = packet["work_product"]["timeline"][0]
    span = event["source"]
    assert raw[span["span_start"]:span["span_end"]] == event["description"]
    assert event["assertion_flags"]["quoted"] and event["assertion_flags"]["attributed"]
    assert event["assertion_type"] == "allegation_or_party_statement"
