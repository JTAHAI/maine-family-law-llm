"""Exercise the real local editor; do not substitute mocked revision metadata."""
from __future__ import annotations

import hashlib
import zipfile

from docx import Document
from lxml import etree
import pytest

from legal.documents.docx_engine import list_docx_paragraphs, tracked_edit_copy
from legal.documents.workspace import DocumentWorkspaceError

W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"


def _fixture(root):
    source = root / "fictional.docx"
    document = Document()
    document.add_paragraph("Fictional review item first.")
    paragraph = document.add_paragraph()
    paragraph.add_run("Fictional ").bold = True
    paragraph.add_run("review item second.")
    document.save(source)
    listing = list_docx_paragraphs(source_path=source, allowed_source_root=root)
    return source, listing


def _copy(source, digest, operations):
    return tracked_edit_copy(
        source_path=source, allowed_source_root=source.parent, output_path=source.parent / "derivative.docx",
        allowed_output_root=source.parent, operations=operations, expected_source_sha256=digest,
    )


def test_comment_targets_selected_paragraph_and_true_comment_id_after_reopen(tmp_path):
    source, listing = _fixture(tmp_path)
    before = source.read_bytes()
    first, second = listing["paragraphs"]
    result = _copy(source, listing["source_sha256"], [
        {"action": "replace", "paragraph": first["ref"], "find": "first", "replace_with": "revised"},
        {"action": "add_comment", "paragraph": second["ref"], "find": "review item", "comment": "Verify this fictional source."},
    ])
    assert result["review_required"] and not result["filing_ready"] and result["tracked_changes"]
    assert result["ooxml"]["insertions"] and result["ooxml"]["deletions"] and result["ooxml"]["comments"] == 1
    assert source.read_bytes() == before and hashlib.sha256(before).hexdigest() == result["source_sha256"]
    with zipfile.ZipFile(result["path"]) as archive:
        body = etree.fromstring(archive.read("word/document.xml"))
        paragraphs = list(body.iter(W + "p"))
        comments = etree.fromstring(archive.read("word/comments.xml"))
        assert "first" in "".join(t.text or "" for t in paragraphs[0].iter(W + "delText"))
        assert "revised" in "".join(t.text or "" for ins in paragraphs[0].iter(W + "ins") for t in ins.iter(W + "t"))
        assert not list(paragraphs[0].iter(W + "commentReference"))
        anchor = next(paragraphs[1].iter(W + "commentReference"))
        body = next(comments.iter(W + "comment"))
        assert str(result["edits"][1]["comment_id"]) == body.get(W + "id") == anchor.get(W + "id")
        assert "".join(body.itertext()) == "Verify this fictional source."
    assert Document(result["path"]).paragraphs[1].runs[0].bold is True
    reopened = list_docx_paragraphs(source_path=result["path"], allowed_source_root=tmp_path)
    assert reopened["ooxml"] == result["ooxml"]
    assert reopened["source_sha256"] == result["sha256"]
    assert not list(tmp_path.glob(".*"))


def test_stale_reference_noop_and_ambiguous_comment_publish_nothing(tmp_path):
    source, listing = _fixture(tmp_path)
    before = source.read_bytes()
    digest = listing["source_sha256"]
    edit = {"action": "replace", "paragraph": listing["paragraphs"][0]["ref"], "find": "first", "replace_with": "revised"}
    for expected, operation in [
        ("f" * 64, edit), (digest, dict(edit, paragraph="P1#0000")), (digest, dict(edit, replace_with="first")),
        (digest, {"action": "add_comment", "find": "review item", "comment": "Ambiguous"}),
    ]:
        with pytest.raises(DocumentWorkspaceError):
            _copy(source, expected, [operation])
        assert list(tmp_path.iterdir()) == [source] and source.read_bytes() == before


def test_comment_only_copy_is_not_reported_as_a_text_revision(tmp_path):
    source, listing = _fixture(tmp_path)
    result = _copy(source, listing["source_sha256"], [
        {"action": "add_comment", "paragraph": listing["paragraphs"][1]["ref"], "find": "second", "comment": "Please review."},
    ])
    assert result["ooxml"] == {"comments": 1, "insertions": 0, "deletions": 0}
    assert result["tracked_changes"] is False
