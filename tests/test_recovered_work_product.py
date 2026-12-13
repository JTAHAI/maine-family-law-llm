"""J7: restore the supported encrypted backup and actually reopen its related work."""
import hashlib
import os
import shutil

import pytest

from legal.evidence.review_workbench import EvidenceReviewStore
from legal.productivity import ProductivitySuiteError, ProductivitySuiteStore
from legal.productivity.backup_recovery import MARKER, REVIEW_STATE


@pytest.fixture
def backup(tmp_path, monkeypatch):
    active = tmp_path / "fiction"
    active.mkdir()
    root = tmp_path / "b"
    monkeypatch.setenv("MFL_BACKUP_ROOT", str(root))
    monkeypatch.setenv("MFL_VAULT_KEY_ROOT", str(tmp_path / "vault"))
    monkeypatch.setenv("MAINE_MATTER_STORE_KEY", "fictional-local-recovery-only")
    suite = ProductivitySuiteStore(active)
    suite.save_backup_schedule({"schedule_id": "daily_qa", "enabled": False})
    return active, root, suite


def test_j7_reopen(backup, tmp_path):
    active, root, suite = backup
    rows = []
    for record_id, text in (("email_01", "See attached receipt on 2026-01-02."),
                            ("receipt_01", "Fictional payment received on 2026-01-03.")):
        path = active / f"{record_id}.txt"
        path.write_bytes(text.encode())
        rows.append({"evidence_id": record_id, "text": text,
                     "source_hash": hashlib.sha256(path.read_bytes()).hexdigest()})
    pin = suite.add_pinboard_item({"item_id": "pin_qa", "title": "Fictional receipt",
        "source_ref": {"source_id": "receipt_01", "source_hash": rows[1]["source_hash"], "exact_span": rows[1]["text"]}})
    work = EvidenceReviewStore(active)
    event_id = work.build_timeline(rows)["timeline"]["events"][0]["event_id"]
    work.patch_event(event_id, {"expected_revision": 1, "date_value": "2026-01-03",
                     "reason": "Reviewed the payment record.", "reviewer_name": "Fictional reviewer"}, records=rows)
    cid = work.create_claim({"statement": "Payment received", "selected_record_ids": ["receipt_01"]}, records=rows)["claim"]["claim_id"]
    work.review_claim(cid, {"reviewer_status": "accepted_with_qualification", "expected_revision": 1}, records=rows)
    work.create_attachment_coverage({"source_record_id": "email_01", "attachment_id": "attached",
        "attachment_label": "receipt", "coverage_state": "located", "linked_record_id": "receipt_01"}, records=rows)
    original = work.work_product_digest()
    hashes = {path.relative_to(active): hashlib.sha256(path.read_bytes()).hexdigest()
              for path in active.rglob("*") if path.is_file() and not path.name.endswith(".lock")}
    receipt = suite.run_backup({"schedule_id": "daily_qa"})
    backup_id = receipt["backup_id"]
    assert receipt["verified"] and suite.verify_backup(backup_id)["status"] == "pass"
    assert all(b"Fictional payment" not in path.read_bytes() for path in root.rglob("*.enc"))
    work.review_claim(cid, {"expected_revision": 2, "reviewer_status": "needs_revision"}, records=rows)
    fresh = work.work_product_digest()
    assert original != fresh
    other = tmp_path / "other"
    other.mkdir()
    with pytest.raises(ProductivitySuiteError, match="cross_matter_access_denied"):
        ProductivitySuiteStore(other).restore_backup(backup_id, {"confirmed": True})
    with pytest.raises(ProductivitySuiteError, match="confirmation_required"):
        suite.restore_backup(backup_id, {"confirmed": False})
    restored = suite.restore_backup(backup_id, {"confirmed": True})
    assert restored["restored_hashes_verified"] and restored["review_required"]
    assert not restored["live_matter_overwritten"] and not restored["recovery_matter"]["active_matter_changed"]
    dest = root / "recovery" / backup_id
    for relative, digest in hashes.items():
        assert hashlib.sha256((dest / relative).read_bytes()).hexdigest() == digest
        if os.name == "posix":
            assert (dest / relative).stat().st_mode & 0o077 == 0
    assert work.work_product_digest() == fresh
    reopened = EvidenceReviewStore(dest)
    assert reopened.work_product_digest() == original
    linked = reopened.attachment_coverage("attached", records=rows)["attachment"]
    assert not linked["stale"] and linked["linked_record_id"] == "receipt_01" and linked["review_required"]
    recovered_pin = ProductivitySuiteStore(dest).source_item("pin_qa")["item"]
    assert recovered_pin == pin and recovered_pin["source_ref"]["source_hash"] == linked["linked_source_hash"]
    assert recovered_pin["source_ref"]["exact_span"] == (dest / "receipt_01.txt").read_text()
    event = reopened.get_event_history(event_id, records=rows)["event"]
    assert event["date_value"] == "2026-01-03" and event["correction_history"][0]["previous"]["date_value"] == "2026-01-02"
    claim = reopened.get_claim(cid, records=rows)["claim"]
    assert claim["review_required"] and claim["effective_reviewer_status"] == "accepted_with_qualification"
    with pytest.raises(ValueError, match="isolated_recovery_read_only"):
        reopened.review_claim(cid, {"expected_revision": 2, "reviewer_status": "unsupported"}, records=rows)
    with pytest.raises(ProductivitySuiteError, match="isolated_recovery_read_only"):
        ProductivitySuiteStore(dest).save_backup_schedule({"schedule_id": "daily_qa"})
    assert reopened.work_product_digest() == original
    # Copying both ciphertext and proof does not authorize a different location.
    misplaced = EvidenceReviewStore(other)
    shutil.copyfile(dest / REVIEW_STATE, misplaced.state_path)
    shutil.copyfile(dest / MARKER, other / MARKER)
    with pytest.raises(ValueError, match="evidence_review_state_unreadable"):
        misplaced.get_claim(cid)
    assert work.work_product_digest() == fresh


def test_j7_limit(backup):
    active, root, suite = backup
    (active / "oversize.txt").write_bytes(b"0" * (2 * 1024 * 1024 + 1))
    with pytest.raises(ProductivitySuiteError, match="backup_source_unavailable_or_oversized"):
        suite.run_backup({"schedule_id": "daily_qa"})
    assert not list(root.glob("backup_*.json.enc"))


def test_j7_wrong_snapshot(backup):
    _, root, suite = backup
    backup_id = suite.run_backup({"schedule_id": "daily_qa"})["backup_id"]
    shutil.copyfile(root / f"{backup_id}.json.enc", root / "backup_different.json.enc")
    with pytest.raises(ProductivitySuiteError, match="backup_identity_mismatch"):
        suite.restore_backup("backup_different", {"confirmed": True})
    assert not (root / "recovery" / "backup_different").exists()
