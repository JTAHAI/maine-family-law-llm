from __future__ import annotations

import argparse
import contextlib
import json
import os
import sys
import socket
from importlib import metadata
from pathlib import Path
from typing import Any

MAX_INPUT_BYTES = 128 * 1024 * 1024
MAX_OUTPUT_BLOCKS = 20_000
MAX_OUTPUT_CHARS = 8_000_000


def _deny_network() -> None:
    def denied(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("document_intelligence_network_denied")

    socket.create_connection = denied  # type: ignore[assignment]
    socket.getaddrinfo = denied  # type: ignore[assignment]
    socket.socket.connect = denied  # type: ignore[assignment]
    socket.socket.connect_ex = denied  # type: ignore[assignment]


def _write(payload: dict[str, Any], output_path: str = "") -> int:
    serialized = json.dumps(payload, sort_keys=True, ensure_ascii=False)
    if output_path:
        Path(output_path).write_text(serialized, encoding="utf-8")
    else:
        sys.stdout.write(serialized)
    return 0 if payload.get("status") == "pass" else 2


def _safe_version(package: str) -> str:
    try:
        return metadata.version(package)
    except metadata.PackageNotFoundError:
        return "not_installed"


def _text_spans(text: str, provenance: list) -> list[tuple[int, int, dict]]:
    """Docling can join multiple PDF pages into a single TextItem."""
    if not provenance:
        return [(0, len(text), {})]  # e.g. native DOCX without fixed pagination
    cursor = 0
    spans = []
    for location in provenance:
        if not isinstance(location, dict):
            raise ValueError("invalid_docling_provenance")
        span = location.get("charspan")
        if len(provenance) == 1 and not span:
            return [(0, len(text), location)]
        if (not isinstance(span, (tuple, list)) or len(span) != 2
                or not all(type(n) is int for n in span)
                or not (cursor <= span[0] < span[1] <= len(text))
                or text[cursor:span[0]].strip()):
            raise ValueError("invalid_docling_provenance")
        spans.append((span[0], span[1], location))
        cursor = span[1]
    if text[cursor:].strip():
        raise ValueError("incomplete_docling_provenance")
    return spans


def _frozen_docling(path: Path) -> dict[str, Any]:
    # Windowed bootloaders have no console. Libraries used for model loading
    # still expect functional progress streams. Never log the document there.
    with contextlib.ExitStack() as stack:
        for stream, redirect in ((sys.stderr, contextlib.redirect_stderr),
                                 (sys.stdout, contextlib.redirect_stdout)):
            if stream is None:
                sink = stack.enter_context(open(os.devnull, "w", encoding="utf-8"))
                stack.enter_context(redirect(sink))
        try:
            # Resolve the native runtime once, before any optional plugin can
            # swallow an initialization failure and start a second import.
            __import__("torch")
        except Exception as exc:
            return {"status": "unavailable", "adapter": "docling", "review_required": True,
                    "error": f"torch_initialization:{type(exc).__name__}: {exc}"[:500]}
        return _docling(path)


def _docling(path: Path) -> dict[str, Any]:
    try:
        from docling.datamodel.base_models import InputFormat
        from docling.datamodel.pipeline_options import PdfPipelineOptions
        from docling.document_converter import DocumentConverter
        from docling.document_converter import PdfFormatOption
    except Exception as exc:
        return {"status": "unavailable", "adapter": "docling", "error": f"{exc.__class__.__name__}: {exc}"[:500]}
    try:
        artifacts_path = str(os.environ.get("DOCLING_ARTIFACTS_PATH") or "").strip()
        format_options = None
        if artifacts_path:
            from docling.datamodel.pipeline_options import RapidOcrOptions
            from legal.document_intelligence.offline_ocr import rapid_paths

            models = Path(artifacts_path)
            pipeline_options = PdfPipelineOptions(
                artifacts_path=models,
                ocr_options=RapidOcrOptions(backend="onnxruntime", lang=["en"], **rapid_paths(models)),
            )
            format_options = {InputFormat.PDF: PdfFormatOption(pipeline_options=pipeline_options)}
        converter = DocumentConverter(format_options=format_options) if format_options else DocumentConverter()
        result = converter.convert(str(path))
        document = result.document
        markdown = document.export_to_markdown() if hasattr(document, "export_to_markdown") else ""
        raw: Any = document.export_to_dict() if hasattr(document, "export_to_dict") else {}
        blocks: list[dict[str, Any]] = []
        texts = raw.get("texts") if isinstance(raw, dict) else None
        if isinstance(texts, list):
            for item in texts[:MAX_OUTPUT_BLOCKS]:
                if not isinstance(item, dict):
                    continue
                text = str(item.get("text") or "")
                if not text.strip():
                    continue
                for start, end, location in _text_spans(text, item.get("prov") or []):
                    if len(blocks) >= MAX_OUTPUT_BLOCKS or end - start > 20_000:
                        raise ValueError("docling_output_limit")
                    page = int(location.get("page_no") or 0)
                    if path.suffix.lower() == ".pdf" and page < 1:
                        raise ValueError("missing_docling_page_provenance")
                    box = location.get("bbox")
                    order = len(blocks) + 1
                    blocks.append({
                        "block_id": f"docling_{order:06d}", "kind": str(item.get("label") or "text"),
                        "text": text[start:end], "page_number": page, "order": order,
                        "bbox": [float(box.get(k) or 0.0) for k in ("l", "t", "r", "b")] if isinstance(box, dict) else None,
                        "metadata": {"extractor": "docling", "source_item": item.get("self_ref"),
                                     "item_charspan": [start, end]},
                    })
        if not blocks and path.suffix.lower() == ".pdf":
            raise ValueError("missing_docling_page_provenance")
        if not blocks and markdown:
            for index, paragraph in enumerate((part.strip() for part in markdown.split("\n\n") if part.strip()), start=1):
                blocks.append({
                    "block_id": f"docling_{index:06d}",
                    "kind": "markdown_block",
                    "text": paragraph[:20_000],
                    "page_number": 0,
                    "order": index,
                    "metadata": {"extractor": "docling_markdown_fallback"},
                })
                if len(blocks) >= MAX_OUTPUT_BLOCKS:
                    break
        return {
            "status": "pass",
            "adapter": "docling",
            "version": _safe_version("docling"),
            "blocks": blocks,
            "block_count": len(blocks),
            "markdown_preview": markdown[:MAX_OUTPUT_CHARS],
            "review_required": True,
        }
    except Exception as exc:
        return {"status": "failed", "adapter": "docling", "version": _safe_version("docling"), "error": f"{exc.__class__.__name__}: {exc}"[:500], "review_required": True}


def _presidio(path: Path) -> dict[str, Any]:
    # This worker runs one spaCy pipeline in its own process. Thinc and
    # Presidio otherwise import the optional torch stack to probe GPU support,
    # even for the CPU-only en_core_web_lg model. Keep those native libraries
    # out of this process, without changing the Docling or inference workers.
    absent = [name for name in ("torch", "transformers") if name not in sys.modules]
    try:
        for name in absent:
            sys.modules[name] = None
        return _presidio_cpu(path)
    finally:
        for name in absent:
            if sys.modules.get(name) is None:
                sys.modules.pop(name, None)


def _presidio_cpu(path: Path) -> dict[str, Any]:
    try:
        import tldextract

        # Presidio's email recognizer otherwise lets tldextract refresh the
        # public-suffix list on first use. The bundled PSL snapshot is adequate
        # for this secondary detector and keeps the worker strictly offline.
        tldextract.extract = tldextract.TLDExtract(suffix_list_urls=(), fallback_to_snapshot=True)
        from presidio_analyzer.nlp_engine import NlpEngineProvider
        from presidio_analyzer import AnalyzerEngine
    except Exception as exc:
        return {"status": "unavailable", "adapter": "presidio", "error": f"{exc.__class__.__name__}: {exc}"[:500]}
    try:
        # Apply findings to the exact text passed in, including CRLF characters.
        text = path.read_bytes().decode("utf-8", errors="replace")[:MAX_OUTPUT_CHARS]
        nlp_configuration = {
            "nlp_engine_name": "spacy",
            "models": [{"lang_code": "en", "model_name": "en_core_web_lg"}],
        }
        nlp_engine = NlpEngineProvider(nlp_configuration=nlp_configuration).create_engine()
        analyzer = AnalyzerEngine(nlp_engine=nlp_engine)
        findings = []
        for item in analyzer.analyze(text=text, language="en")[:5000]:
            findings.append({
                "entity_type": str(item.entity_type),
                "start": int(item.start),
                "end": int(item.end),
                "score": round(float(item.score), 6),
                "recognizer": "presidio",
                "replacement": f"[REDACTED_{str(item.entity_type).upper()}]",
            })
        return {
            "status": "pass",
            "adapter": "presidio",
            "version": _safe_version("presidio-analyzer"),
            "findings": findings,
            "finding_count": len(findings),
            "review_required": True,
        }
    except Exception as exc:
        return {"status": "failed", "adapter": "presidio", "version": _safe_version("presidio-analyzer"), "error": f"{exc.__class__.__name__}: {exc}"[:500], "review_required": True}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("adapter", choices=("docling", "presidio", "pdf_preview"))
    parser.add_argument("input")
    parser.add_argument("--output", default="")
    args = parser.parse_args(argv)
    _deny_network()
    if args.adapter == "pdf_preview":
        from .pdf_preview import render_worker

        return _write(render_worker(Path(args.input)), args.output)
    path = Path(args.input)
    if path.is_symlink() or not path.is_file():
        return _write({"status": "blocked", "error": "input_not_regular_file"}, args.output)
    path = path.resolve(strict=True)
    if path.stat().st_size > MAX_INPUT_BYTES:
        return _write({"status": "blocked", "error": "input_size_limit"}, args.output)
    if args.adapter == "docling":
        worker = _frozen_docling if getattr(sys, "frozen", False) else _docling
        return _write(worker(path), args.output)
    return _write(_presidio(path), args.output)


if __name__ == "__main__":
    raise SystemExit(main())
