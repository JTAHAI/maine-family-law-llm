from __future__ import annotations

import ast
import importlib.util
import sys
import types
from pathlib import Path

import pytest

from legal.document_intelligence import service

ROOT = Path(__file__).resolve().parents[1]
RESOURCES = ("Occulta.ttf", "NotoSans-Regular.ttf", "sRGB.icc")


def inventory_module():
    spec = importlib.util.spec_from_file_location("ocr_resource_inventory_test", ROOT / "scripts/generate_bundled_engine_inventory.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def test_frozen_docling_requires_its_symbol_table(tmp_path):
    inventory = inventory_module()
    docling = next(d for d in inventory.ENGINE_DEFINITIONS if d.package_name == "docling")
    (tmp_path / "store/docling/models").mkdir(parents=True)
    with pytest.raises(RuntimeError, match="unimathsymbols"):
        inventory._ensure_required_paths(tmp_path, docling.required_paths)


def test_full_docling_pack_keeps_torch_runtime_helpers_not_internal_test_suites(tmp_path):
    source = (ROOT / "store/pyinstaller/maine_family_law_llm.spec").read_text(encoding="utf-8")
    tree = ast.parse(source)
    functions = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "torch_runtime_modules"]
    assert len(functions) == 1
    scope = {"Path": Path}
    exec(compile(ast.Module(functions, type_ignores=[]), "<torch runtime selection>", "exec"), scope)
    allowed = ("__init__", "common_dtype", "logging_tensor", "composite_compliance",
               "distributed/__init__", "distributed/fake_pg")
    for rel in (*allowed, "optests/__init__", "optests/generate_tests", "common_utils",
                "distributed/test_runner", "new_test_module"):
        path = tmp_path / (rel + ".py")
        path.parent.mkdir(exist_ok=True)
        path.write_text("raise AssertionError('do not import the training stack')", encoding="utf-8")
    keep, exclude = scope["torch_runtime_modules"](tmp_path)
    prefix = "torch.testing._internal"
    assert set(keep) == {(prefix + "." + name.replace("/", ".")).removesuffix(".__init__") for name in allowed}
    assert not any(v == blocked or v.startswith(blocked + ".") for v in keep for blocked in exclude)
    for suffix in ("optests", "common_utils", "distributed.test_runner", "new_test_module"):
        assert prefix + "." + suffix in exclude
    empty = tmp_path / "empty"
    empty.mkdir()
    with pytest.raises(ValueError, match="common_dtype"):
        scope["torch_runtime_modules"](empty)


def test_windowless_docling_initializes_torch_once_before_conversion(tmp_path, monkeypatch):
    from legal.document_intelligence import worker

    seen = []
    monkeypatch.setattr(worker, "__import__", seen.append, raising=False)

    def convert(path):
        assert sys.stderr.writable() and sys.stdout.writable()
        assert seen == ["torch"]
        return {"status": "pass"}

    monkeypatch.setattr(worker, "_docling", convert)
    monkeypatch.setattr(sys, "stdout", None)
    monkeypatch.setattr(sys, "stderr", None)
    assert worker._frozen_docling(tmp_path)["status"] == "pass"
    assert sys.stdout is None and sys.stderr is None

    def fail(name):
        seen.append(name)
        raise ImportError("missing runtime component")

    monkeypatch.setattr(worker, "__import__", fail)
    result = worker._frozen_docling(tmp_path)
    assert result["status"] == "unavailable" and result["review_required"]
    assert "torch_initialization:ImportError" in result["error"]
    assert seen == ["torch", "torch"]
    assert sys.stdout is None and sys.stderr is None


def test_privacy_cpu_worker_blocks_optional_native_stacks_only_in_scope(tmp_path, monkeypatch):
    from legal.document_intelligence import worker

    for name in ("torch", "transformers"):
        monkeypatch.delitem(sys.modules, name, raising=False)

    def analyze(path):
        for name in ("torch", "transformers"):
            with pytest.raises(ModuleNotFoundError):
                __import__(name)
        raise RuntimeError("fictional error")

    monkeypatch.setattr(worker, "_presidio_cpu", analyze)
    with pytest.raises(RuntimeError, match="fictional error"):
        worker._presidio(tmp_path)
    assert "torch" not in sys.modules and "transformers" not in sys.modules


def test_full_spec_collects_ocr_resources_and_license_notices():
    tree = ast.parse((ROOT / "store/pyinstaller/maine_family_law_llm.spec").read_text())
    collection_loops = [node for node in ast.walk(tree) if isinstance(node, ast.For)
                        and any(isinstance(call, ast.Call) and isinstance(call.func, ast.Name)
                                and call.func.id == "collect_data_files" for call in ast.walk(node))]
    assert any("ocrmypdf" in ast.literal_eval(node.iter) for node in collection_loops)
    assert any("latex2mathml" in ast.literal_eval(node.iter) for node in collection_loops)
    source = (ROOT / "store/pyinstaller/maine_family_law_llm.spec").read_text()
    for filename in ("NotoSans-OFL-1.1.md", "OCRmyPDF-sRGB-Zlib.md"):
        assert filename in source
        assert (ROOT / "licenses" / filename).stat().st_size > 500


@pytest.mark.parametrize("missing", RESOURCES)
def test_inventory_rejects_absent_searchable_pdf_resource(tmp_path, missing):
    module = inventory_module()
    definition = next(row for row in module.ENGINE_DEFINITIONS if row.package_name == "ocrmypdf")
    (tmp_path / "store/tesseract").mkdir(parents=True)
    for name in RESOURCES:
        path = tmp_path / "_internal/ocrmypdf/data" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        if name != missing:
            path.write_bytes(b"fictional inventory-test bytes, not an actual font")
    with pytest.raises(RuntimeError, match=missing.replace(".", r"\.")):
        module._ensure_required_paths(tmp_path, definition.required_paths)


def test_ocr_error_does_not_disclose_private_path_and_uses_frozen_safe_threads(monkeypatch, tmp_path):
    source = tmp_path / "fictional.pdf"
    source.write_bytes(b"%PDF-1.4\nfictional failure injection")
    monkeypatch.setattr(service, "_module_available", lambda _: True)
    monkeypatch.setattr(service, "local_ocr_engine_status", lambda: {"available": True, "pdf_ocr_available": True})
    module = types.ModuleType("ocrmypdf.api")

    def failed(*args, **kwargs):
        assert kwargs["use_threads"] is True
        assert kwargs["jobs"] == 1
        raise FileNotFoundError(r"C:\PRIVATE-FICTIONAL-PATH\sensitive.pdf")

    module.ocr = failed
    monkeypatch.setitem(sys.modules, "ocrmypdf.api", module)
    result = service.create_ocr_preservation_copy(case_root=tmp_path, source_path=source, approved=True)
    assert result["status"] == "blocked"
    assert result["error_summary"] == "ocr_preservation_failed:FileNotFoundError"
    assert "PRIVATE-FICTIONAL-PATH" not in str(result)
