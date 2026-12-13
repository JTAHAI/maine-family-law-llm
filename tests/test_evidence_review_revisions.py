"""Fictional evidence-store journeys. No network, models or real records."""

import hashlib
import json

import pytest

from legal.evidence.review_workbench import EvidenceReviewStore


@pytest.fixture
def rows(tmp_path, monkeypatch):
    monkeypatch.setenv("MFL_VAULT_KEY_ROOT", str(tmp_path / "vault"))
    return [
        {"evidence_id": "E", "source_hash": "a"*64, "source_type": "email", "speaker": "Fictional sender",
         "text": '   📬  The sender alleges payment was  not made on January 10, 2026.\r\n See attached bank receipt.  '},
        {"evidence_id": "R", "source_hash": "b"*64, "source_type": "pdf", "title": "Fictional bank receipt",
         "text": "Payment received on January 11, 2026. However, payment was delayed."},
        {"evidence_id": "J", "source_hash": "c"*64, "source_type": "order",
         "text": 'The court finds timely receipt on January 12, 2026. "The court finds" was disputed on January 13, 2026.'},
    ]


def _export(store, rows, kind, ids=None):
    result = store.export_work_product(export_kind=kind, format_name="json", records=rows, selected_record_ids=ids)
    data = (store.case_root / result["artifact"]["artifact_relative_path"]).read_bytes()
    assert hashlib.sha256(data).hexdigest() == result["receipt"]["artifact_sha256"]
    assert result["receipt"]["review_required"]
    return result["artifact"]["export_id"], json.loads(data)


def test_source_labels_exact_offsets_scope_and_rebuild(tmp_path, rows):
    store = EvidenceReviewStore(tmp_path)
    rows.append({"evidence_id": "X", "source_hash": "d"*64, "source_type": "email",
                 "text": "I found the papers on January 20, 2026."})
    timeline = store.build_timeline(rows)["timeline"]
    assert [e["classification"] for e in timeline["events"]] == ["alleged", "observed", "found", "alleged", "alleged"]
    first = timeline["events"][0]
    assert first["assertion_flags"]["negated"] and first["speaker"] == "Fictional sender"
    assert "court_finding_language" not in timeline["events"][-1]["confidence_basis"]
    span = first["source_block"]
    assert span["offset_basis"] == "indexed_record_text"
    assert rows[0]["text"][span["span_start"]:span["span_end"]] == first["exact_source_span"]
    assert store.build_timeline(reversed(rows))["timeline"]["fingerprint"] == timeline["fingerprint"]
    rows[0]["text"] += " Updated OCR."
    assert store.build_timeline(rows)["timeline"]["fingerprint"] != timeline["fingerprint"]
    rows.extend([{"evidence_id": "M", "source_hash": "f"*64, "text": ""},
                 {"evidence_id": "P", "source_hash": "d"*64, "text": "Partial", "ocr_status": "partial"},
                 {"evidence_id": "S", "source_hash": "1"*64, "snippet": "Preview only"}])
    c = store.coverage(records=rows, selected_record_ids=["E", "M", "P", "S"])
    assert (c["total_discovered_records"], c["selected_records"], c["excluded_record_count"]) == (7, 4, 3)
    assert (c["processed_records"], c["failed_records"], c["unprocessed_records"], c["empty_records"]) == (1, 2, 1, 1)
    assert not c["search_complete_in_selected_text"]


def test_review_proposal_reopen_accept_reject_conflict_and_export(tmp_path, rows):
    store = EvidenceReviewStore(tmp_path)
    original = store.build_timeline(rows)["timeline"]["events"][0]
    event_id = original["event_id"]
    def patch(action, rev, **edits):
        payload = dict(action=action, expected_revision=rev, reviewer_name="Fictional reviewer",
                       reason="Checked the date on the fictional receipt.", **edits)
        return EvidenceReviewStore(tmp_path).patch_event(event_id, payload, records=rows)["event"]
    proposal = patch("propose", 1, date_value="2026-01-12", date_precision="uncertain")
    assert proposal["date_value"] == "2026-01-10" and proposal["pending_correction"]["revision"] == 2
    assert not patch("reject", 2)["pending_correction"]
    with pytest.raises(ValueError, match="event_revision_conflict"):
        patch("propose", 2, date_value="2026-01-14")
    patch("propose", 3, date_value="2026-01-14", date_type="payment date", date_precision="day")
    with pytest.raises(ValueError, match="cannot_edit"):
        patch("accept", 4, date_value="2026-02-01")
    accepted = patch("accept", 4)
    assert accepted["date_range"] == {"start": "2026-01-14", "end": "2026-01-14"}
    assert accepted["original_extraction"]["date_value"] == "2026-01-10"
    assert accepted["correction_history"][-1]["updated_by"] == "Fictional reviewer"
    assert store.build_timeline(rows, cancel_requested=True)["status"] == "cancelled"
    assert event_id in store.get_timeline()["timeline"]["events_by_date"]["2026-01-14"]
    assert store.build_timeline(rows)["timeline"]["events"][0]["revision"] == 5
    _, result = _export(store, rows, "chronology", ["E"])
    assert "2026-01-14" in result["payload"] and "January 12" not in result["payload"]
    assert result["source_hashes"] == ["a"*64]
    rows[0]["text"] += " Reparsed"
    assert store.get_timeline(records=rows)["timeline"]["events"][0]["stale"]
    with pytest.raises(ValueError, match="event_source_changed"):
        patch("commit", 5, date_value="2026-02-05")
    with pytest.raises(ValueError, match="event_source_changed"):
        _export(store, rows, "chronology")


def test_claim_revision_and_derived_report_invalidation(tmp_path, rows):
    store = EvidenceReviewStore(tmp_path)
    claim = store.create_claim({"statement": "Payment was made", "selected_record_ids": ["E", "R"]}, records=rows)["claim"]
    cid = claim["claim_id"]
    card = store.get_claim_source_card(cid, "contradicts", 0, records=rows)["card"]
    span = card["source_span"]
    assert card["exact_source_span"] == rows[0]["text"][span["span_start"]:span["span_end"]]
    assert not claim["unresolved"]
    review = {"expected_revision": 1, "reviewer_status": "needs_revision", "reviewer_name": "Fictional user",
              "reviewer_notes": "Fictional private note."}
    before = store.work_product_digest()
    store.review_claim(cid, review, records=rows)
    assert store.work_product_digest() != before
    reopened = EvidenceReviewStore(tmp_path)
    assert reopened.list_claims(records=rows)["claims"][0]["revision"] == 2
    with pytest.raises(ValueError, match="claim_revision_conflict"):
        reopened.review_claim(cid, review, records=rows)
    export_id, output = _export(store, rows, "claim-evidence")
    assert "needs_revision" in output["payload"] and "Fictional private note" in output["payload"]
    assert not store.export_status(export_id, records=rows)["stale"]
    store.review_claim(cid, {**review, "expected_revision": 2, "reviewer_status": "needs_more_context"}, records=rows)
    assert store.export_status(export_id, records=rows)["stale"]
    with pytest.raises(ValueError, match="evidence_export_source_changed"):
        store.read_export(export_id, records=rows)
    assert "Fictional private note" not in store.state_path.read_text() + store.history_path.read_text()
    rows[0]["text"] += " correction"
    assert store.get_claim(cid, records=rows)["claim"]["effective_reviewer_status"] == "review_required"
    with pytest.raises(ValueError, match="claim_source_changed"):
        store.review_claim(cid, {**review, "expected_revision": 3}, records=rows)
    with pytest.raises(ValueError, match="claim_source_changed"):
        _export(store, rows, "claim-evidence")


def test_attachment_reference_search_scope_link_and_export(tmp_path, rows):
    store = EvidenceReviewStore(tmp_path)
    reference = store.attachment_coverage(records=rows)["references"][0]
    assert reference["attachment_label"] == "bank receipt"
    assert reference["exact_source_span"] == "See attached bank receipt."
    store.create_attachment_coverage({**reference, "attachment_id": "A"}, records=rows[:1])
    store.review_attachment_coverage("A", {"coverage_state": "absent_in_selected_scope",
                                     "reviewer_notes": "Checked the indexed message only."}, records=rows[:1])
    refreshed = EvidenceReviewStore(tmp_path).attachment_coverage(records=rows)
    assert refreshed["state_counts"]["not_yet_reviewed"] == 1
    assert refreshed["attachments"][0]["candidates"][0]["record_id"] == "R"
    payload = dict(expected_revision=2, coverage_state="located", linked_record_id="R")
    with pytest.raises(ValueError, match="self_link"):
        store.review_attachment_coverage("A", {**payload, "linked_record_id": "E"}, records=rows)
    with pytest.raises(ValueError, match="source_record_not_found"):
        store.review_attachment_coverage("A", {**payload, "selected_record_ids": ["E"]}, records=rows)
    linked = store.review_attachment_coverage("A", payload, records=rows)["attachment"]
    assert linked["source_hash"] == "a"*64 and linked["linked_source_hash"] == "b"*64
    assert linked["history"][-1]["previous"]["coverage_state"] == "absent_in_selected_scope"
    _, output = _export(store, rows, "missing-record-checklist")
    assert output["attachments"][0]["linked_record_id"] == "R" and "linked: R" in output["payload"]
    rows[1]["source_hash"] = "f"*64
    assert store.attachment_coverage("A", records=rows)["attachment"]["stale"]
    with pytest.raises(ValueError, match="attachment_source_changed"):
        _export(store, rows, "missing-record-checklist")


def test_failed_search_cannot_claim_absence_and_damaged_store_is_not_replaced(tmp_path, rows):
    store = EvidenceReviewStore(tmp_path)
    rows[1]["archive_status"] = "unprocessed"
    payload = {"attachment_label": "receipt", "source_record_id": "E", "attachment_id": "A"}
    store.create_attachment_coverage(payload, records=rows)
    with pytest.raises(ValueError, match="attachment_search_incomplete"):
        store.review_attachment_coverage("A", {"coverage_state": "absent_in_selected_scope",
                                         "reviewer_notes": "Search incomplete"}, records=rows)
    store.state_path.write_bytes(b"{")
    with pytest.raises(ValueError, match="evidence_review_state_unreadable"):
        store.create_attachment_coverage(payload, records=rows)
    assert store.state_path.read_bytes() == b"{"


def test_verified_download_is_scoped_and_filtered_export_cannot_discard_work(tmp_path, rows):
    store = EvidenceReviewStore(tmp_path)
    timeline = store.build_timeline(rows)["timeline"]
    claim = store.create_claim({"statement": "Payment", "selected_record_ids": ["R"]}, records=rows)["claim"]
    digest = store.work_product_digest()
    export_id, _ = _export(store, rows, "chronology", ["E"])
    reopened = EvidenceReviewStore(tmp_path)
    assert reopened.work_product_digest() == digest
    assert reopened.get_timeline()["total_events"] == len(timeline["events"])
    assert reopened.get_claim(claim["claim_id"])["claim"]["statement"] == "Payment"
    data, media, filename = reopened.read_export(export_id, records=rows)
    assert media == "application/json" and filename == "review-required-chronology.json"
    assert json.loads(data)["source_ids"] == ["E"]
    assert claim["claim_id"].encode() not in data
    other = tmp_path / "other"
    other.mkdir()
    with pytest.raises(KeyError, match="evidence_export_not_found"):
        EvidenceReviewStore(other).read_export(export_id, records=rows)
    with pytest.raises(ValueError, match="evidence_export_source_changed"):
        reopened.read_export(export_id, records=[{**rows[0], "text": "Updated OCR."}])
    path = store.root / "exports" / f"{export_id}.json"
    path.write_bytes(b"changed")
    with pytest.raises(ValueError, match="evidence_export_integrity_failed"):
        reopened.read_export(export_id, records=rows)
    path.write_bytes(data)
    (store.root / "exports" / f"{export_id}-receipt.json").write_bytes(b"{}")
    with pytest.raises(ValueError, match="evidence_export_integrity_failed"):
        reopened.read_export(export_id, records=rows)
