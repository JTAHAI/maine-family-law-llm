from __future__ import annotations

import importlib.util
import subprocess
import sys
from pathlib import Path

import pytest
from pypdf import PdfReader


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "generate_bundled_engine_inventory.py"


def _module():
    spec = importlib.util.spec_from_file_location("bundled_engine_inventory_feature_tier", SCRIPT)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def test_essential_inventory_does_not_run_full_engine_smokes(monkeypatch, tmp_path: Path) -> None:
    module = _module()
    essential = module.EngineDefinition("pypdfium2", "pypdfium2", "essential_smoke")
    full_only = module.EngineDefinition("presidio-analyzer", "presidio_analyzer", "full_smoke")
    monkeypatch.setattr(module, "ENGINE_DEFINITIONS", (essential, full_only))
    monkeypatch.setattr(module, "ESSENTIAL_ENGINE_PACKAGES", {"pypdfium2"})
    monkeypatch.setattr(module, "SMOKE_HANDLERS", {"essential_smoke": lambda _root: {"status": "pass"}})
    monkeypatch.setattr(module, "_measure_import", lambda _name: (True, 1, "ok"))
    monkeypatch.setattr(module, "_collect_runtime_files", lambda *_args: [])
    monkeypatch.setattr(module, "_distribution_files_size", lambda _name: 0)
    monkeypatch.setattr(module, "_distribution_version", lambda _name: "test")
    monkeypatch.setattr(module, "_distribution_license", lambda _name: "test")
    monkeypatch.setattr(module, "_native_whisper_inventory", lambda _root: {"package_name": "whisper.cpp"})

    inventory = module.build_inventory(tmp_path, feature_tier="essential")

    assert [row["package_name"] for row in inventory] == ["pypdfium2", "whisper.cpp"]


def test_docling_smoke_requires_a_real_source_block(monkeypatch, tmp_path):
    module = _module()
    page = 1

    def worker(root, adapter, sample, *, timeout):
        assert root == tmp_path and adapter == "docling"
        text = PdfReader(sample).pages[0].extract_text().strip()
        assert "FICTIONAL" in text
        return {"status": "pass", "block_count": 1, "blocks": [{"page_number": page, "text": text}]}

    monkeypatch.setattr(module, "_run_frozen_document_worker", worker)
    assert module._smoke_docling(tmp_path)["blocks"] == 1
    page = 2
    with pytest.raises(RuntimeError, match="page"):
        module._smoke_docling(tmp_path)


def test_presidio_smoke_rejects_unrelated_offsets(monkeypatch, tmp_path):
    module = _module()
    result = {"status": "pass", "finding_count": 1, "findings": [
        {"entity_type": "EMAIL_ADDRESS", "start": 0, "end": 6, "recognizer": "presidio"}
    ]}
    monkeypatch.setattr(module, "_run_frozen_document_worker", lambda *args, **kwargs: result)
    with pytest.raises(RuntimeError, match="email"):
        module._smoke_presidio_stack(tmp_path)


def test_frozen_worker_cannot_return_success_after_failed_exit(monkeypatch, tmp_path):
    module = _module()
    (tmp_path / "MaineFamilyLawLLM.exe").touch()

    def worker(args, **kwargs):
        Path(args[-1]).write_text('{"status":"pass","adapter":"docling","review_required":true}')
        return subprocess.CompletedProcess(args, 1)

    monkeypatch.setattr(module.subprocess, "run", worker)
    with pytest.raises(RuntimeError, match="exit"):
        module._run_frozen_document_worker(tmp_path, "docling", tmp_path / "input.pdf", timeout=5)
