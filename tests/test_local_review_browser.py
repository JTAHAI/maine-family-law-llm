"""Opt-in shipped UI exercise with an immutable, strictly fictional authority product."""
import hashlib
import json
import os
import socket
import subprocess
import sys
import threading
import time
import zipfile
from pathlib import Path
from xml.etree import ElementTree

import pytest
import uvicorn

from test_indexed_review_roundtrip import build_matter
from test_pass81_guided_forms_acceptance import _forms
from test_v55_immutable_authority_product import _fixture_data_root


def _with_form_product(tmp_path, monkeypatch):
    from legal.production import AuthorityProductPublisher, AuthorityProductVerifier
    from app.services.authority_product_service import AuthorityProductService

    synthetic = tmp_path / "synthetic-repo"
    synthetic.mkdir()
    monkeypatch.chdir(synthetic)
    monkeypatch.setenv("MFL_REVIEW_DOWNLOAD_DIR", str(tmp_path))
    root = _fixture_data_root(tmp_path)
    for key in ("MFL_AUTHORITY_DATA_ROOT", "MAINE_FAMILY_LAW_DATA_ROOT"):
        monkeypatch.setenv(key, str(root))
    form = _forms()[0]
    official = root / "official_authority_store"
    snapshot = official / "snapshots" / "fictional-form.html"
    snapshot.write_text(form["text"], encoding="utf-8")
    digest = hashlib.sha256(snapshot.read_bytes()).hexdigest()
    form.update(source_hash=digest, jurisdiction="maine", parser_status="parsed",
                data_class="official_public_authority", authority_kind="court_form",
                source_url_or_path="https://www.courts.maine.gov/fictional-fixture/FM-001",
                source_span={"start_offset": 0, "end_offset": len(form["text"])})
    manifest = official / "source_manifest.json"
    inventory = json.loads(manifest.read_text(encoding="utf-8"))
    inventory.append({**form, "hash": digest, "snapshot_path": "snapshots/fictional-form.html",
                      "retrieved_at": "2026-07-27T12:00:00+00:00", "parser_audit": {"status": "parsed"}})
    manifest.write_text(json.dumps(inventory), encoding="utf-8")
    parsed = root / "parsed_authority_store"
    data = parsed / "forms" / "forms.jsonl"
    data.parent.mkdir(exist_ok=True)
    manifest = parsed / "parsed_authority_manifest.json"
    records = json.loads(manifest.read_text(encoding="utf-8"))
    records["record_counts"]["forms"] = 1
    records["output_files"]["forms/forms.jsonl"] = str(data)
    manifest.write_text(json.dumps(records), encoding="utf-8")
    for path in (data, root / "authority_layer/source_cards.jsonl",
                 root / "embedding_store/hybrid/retrieval_documents.jsonl"):
        with path.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(form) + "\n")
    assert AuthorityProductPublisher(data_root=root).publish().status == "pass"
    assert AuthorityProductVerifier(data_root=root).verify().status == "pass"
    assert AuthorityProductService().list_forms()["forms"][0]["version_date"] == "07/2026"


def _verify_downloads(root):
    from docx import Document
    w = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
    original = Document(root / "input/fictional-schedule.docx")
    assert original.paragraphs[0].text.endswith("original schedule is blue.")
    with zipfile.ZipFile(root / "tracked.docx") as archive:
        body = ElementTree.fromstring(archive.read("word/document.xml"))
        assert "blue" in "".join(t.text or "" for t in body.iter(w + "delText"))
        assert "green" in "".join(t.text or "" for ins in body.iter(w + "ins") for t in ins.iter(w + "t"))
    with zipfile.ZipFile(root / "commented.docx") as archive:
        body = ElementTree.fromstring(archive.read("word/document.xml"))
        comments = ElementTree.fromstring(archive.read("word/comments.xml"))
        comment = next(comments.iter(w + "comment"))
        assert "".join(comment.itertext()) == "Confirm the fictional schedule."
        paragraph = next(body.iter(w + "p"))
        assert next(paragraph.iter(w + "commentReference")).get(w + "id") == comment.get(w + "id")
    assert Document(root / "commented.docx").paragraphs[0].text == original.paragraphs[0].text


@pytest.mark.skipif(not os.environ.get("MFL_DESKTOP_PROOF"), reason="opt-in Edge + local Playwright UI exercise")
def test_desktop_review_browser(tmp_path, monkeypatch):
    from maine_family_law_llm import api
    from app.api.production import app

    repo = Path(__file__).resolve().parents[1]
    for env in ("TEMP", "TMP", "TMPDIR", "LOCALAPPDATA", "APPDATA", "MFL_RUNTIME_ROOT", "MFL_VAULT_KEY_ROOT"):
        monkeypatch.setenv(env, str(tmp_path))
    monkeypatch.setenv("MFL_CASE_LIBRARY_PATH", str(tmp_path / "library.json"))
    _with_form_product(tmp_path, monkeypatch)
    case = build_matter(tmp_path)
    assert api.active_case_root() == case.resolve()
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        base = "http://127.0.0.1:" + str(sock.getsockname()[1])
        server = uvicorn.Server(uvicorn.Config(app, log_level="error", access_log=False))
        thread = threading.Thread(target=lambda: server.run(sockets=[sock]), daemon=True)
        thread.start()
        try:
            deadline = time.monotonic() + 30
            while not server.started and time.monotonic() < deadline and thread.is_alive():
                time.sleep(0.1)
            assert server.started
            subprocess.run(["node", str(repo / "scripts/verify_local_review.cjs"), base], check=True, timeout=210)
        finally:
            server.should_exit = True
            thread.join(15)
            assert not thread.is_alive()
    _verify_downloads(tmp_path)
    # No inherited module caches, open clients or cookies in the new interpreter.
    subprocess.run([sys.executable, "-B", str(Path(__file__).resolve()), str(case)],
                   cwd=Path.cwd(), check=True, timeout=120,
                   env={**os.environ, "PYTHONPATH": os.pathsep.join([str(repo / "src"), str(repo)])})


@pytest.mark.skipif(not (os.environ.get("MFL_QA_FROZEN_RUNTIME_EXE") and os.environ.get("MFL_DESKTOP_PROOF") == "1"),
                    reason="requires a hash-pinned frozen runtime and local Edge")
def test_frozen_desktop_review_and_restart(tmp_path, monkeypatch):
    from scripts.run_trusted_filing_browser_proof import _run_frozen

    repo = Path(__file__).resolve().parents[1]
    executable = Path(os.environ["MFL_QA_FROZEN_RUNTIME_EXE"]).resolve(strict=True)
    digest = os.environ["MFL_QA_FROZEN_RUNTIME_SHA256"]
    for key in ("LOCALAPPDATA", "APPDATA", "TEMP", "TMP", "TMPDIR"):
        monkeypatch.setenv(key, str(tmp_path))
    for key in ("MFL_RUNTIME_ROOT", "MFL_RUNTIME_STATE_ROOT", "MFL_VAULT_KEY_ROOT",
                "MFL_IDEMPOTENCY_STATE_ROOT", "MFL_AUTHORITY_DATA_ROOT", "MAINE_FAMILY_LAW_DATA_ROOT"):
        monkeypatch.setenv(key, str(tmp_path / key))
    monkeypatch.setenv("MFL_CASE_LIBRARY_PATH", str(tmp_path / "MaineFamilyLawLLM" / "case_library.json"))
    monkeypatch.delenv("MAINE_MATTER_STORE_KEY", raising=False)
    _with_form_product(tmp_path, monkeypatch)
    build_matter(tmp_path)
    for journey in ("records", "reopen"):
        code = _run_frozen(executable, digest, repo, None, os.environ.copy(), journey=journey)
        assert code == 0, journey
    _verify_downloads(tmp_path)


def _check_recovery(case):
    from app.api.production import app
    from maine_family_law_llm import api
    from test_workbench_client import working_client

    assert api.active_case_root() == case.resolve()
    with working_client(api, gateway=app) as client:
        def read(url):
            response = client.get(url)
            assert response.status_code == 200, (url, response.status_code)
            return response.json()

        events = read("/api/timeline")["timeline"]["events"]
        assert any(e["date_value"] == "2026-01-12" and e["correction_history"] for e in events)
        assert read("/api/evidence/claims")["claims"][0]["reviewer_status"] == "needs_more_context"
        assert read("/api/evidence/attachment-coverage")["attachments"][0]["coverage_state"] == "located"
        matter = client.headers["X-MFLL-Matter-Id"]
        packet = read(f"/api/matters/{matter}/evidence-packets")["packets"][0]
        assert read("/api/evidence-packets/" + packet["packet_id"])["review_required"]
        doc = read("/api/document-workspace/documents")["documents"][0]["document_id"]
        saved = read("/api/forms/session?document_id=" + doc)["sessions"][0]
        session = read("/api/forms/session/" + saved["session_id"])["session"]
        assert session["review_required"] and not session["filing_ready"]
        assert session["form_values"]["FM-001"]["plaintiff_name"] == "Fictional Marigold"
    print("PASS new process, new workbench grant and recovered matter, evidence, draft and form")


if __name__ == "__main__" and os.environ.get("MFL_DESKTOP_PROOF") == "1":
    _check_recovery(Path(sys.argv[1]))
