"""Use the real private index, not records hand-shaped for the services."""
import json
from pathlib import Path

from docx import Document
from maine_family_law_llm import api
from maine_family_law_llm.case_corpus_builder import build_case_corpus, load_case_search_records
from maine_family_law_llm.case_library import register_case_root
from maine_family_law_llm.local_corpus_index import search_local_content_index
from test_workbench_client import working_client


def build_matter(root):
    src = root / "input"
    src.mkdir()
    doc = Document()
    doc.add_paragraph("Fictional Maine review. The original schedule is blue.")
    doc.add_paragraph("Review the alternate schedule.")
    doc.save(src / "fictional-schedule.docx")
    text = "Fictional context. " * 82 + "On January 10, 2026 the sender alleges a payment. See attached bank receipt."
    (src / "message.txt").write_text(text, encoding="utf-8")
    for name in ("bank-receipt", "bank-copy"):
        (src / (name + ".txt")).write_text("Fictional bank receipt. Coral payment logged January 11, 2026.", encoding="utf-8")
    (src / "empty.txt").touch()
    case = build_case_corpus(repo_root=Path(__file__).resolve().parents[1], source_roots=[src],
                             output_root=root / "matters", case_name="Fictional Teal").case_root
    register_case_root(case)
    return case


def test_import_search_inspect_and_reopen_indexed_review(tmp_path, monkeypatch):
    monkeypatch.setenv("MFL_CASE_LIBRARY_PATH", str(tmp_path / "library.json"))
    case = build_matter(tmp_path)
    indexed = load_case_search_records(case)
    by_title = {row["title"]: row for row in indexed}
    assert by_title["empty.txt"]["text_excerpt"] == ""
    assert "original schedule" in by_title["fictional-schedule.docx"]["text_content"]
    assert search_local_content_index(case, "Coral payment")
    assert len(json.loads((case / "13_DUPLICATES_VERSION_HISTORY/exact_duplicates.json").read_text())) == 1
    client = working_client(api)
    matter_id = client.headers["X-MFLL-Matter-Id"]
    assert client.post("/api/activate-corpus", json={"case_id": matter_id}).status_code == 200
    inventory = client.get("/api/corpus-inventory").json()
    assert inventory["records"] >= 5 and inventory["exact_duplicate_records"] == 1
    references = client.get("/api/evidence/attachment-coverage").json()["references"]
    assert references and references[0]["source_span"]["span_start"] > 1200
    email_id = references[0]["source_record_id"]
    url = f"/api/matters/{matter_id}/command-center/records/{email_id}/source"
    source = client.get(url).json()["source"]
    assert "See attached bank receipt" in source["text"]
    assert client.get("/api/records/inspect/" + source["source_token"]).status_code == 200
    assert working_client(api).get(url).json()["source"]["text_sha256"] == source["text_sha256"]
    assert client.post("/api/timeline/build", json={}).status_code == 200
    assert working_client(api).get("/api/timeline").json()["timeline"]["events"]
