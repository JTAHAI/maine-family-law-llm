"""Pin the complete CPU OCR set for both legacy and flat Docling caches."""
from __future__ import annotations

import hashlib
from pathlib import Path


MODELS = {
    "det_model_path": ("onnx/PP-OCRv6/det/PP-OCRv6_det_small.onnx",
                       "090f04abcd9d9a7498bc4ebf677e4cb9bdce1fe4197ddb7e529f1ef44e1ff94f"),
    "rec_model_path": ("onnx/PP-OCRv6/rec/PP-OCRv6_rec_small.onnx",
                       "6f327246b50388f3c176ae304bd95767ea6dc0c9ae92153ef8cbe210b3c14884"),
    "cls_model_path": ("onnx/PP-OCRv4/cls/ch_ppocr_mobile_v2.0_cls_mobile.onnx",
                       "e47acedf663230f8863ff1ab0e64dd2d82b838fceb5957146dab185a89d6215c"),
}


def rapid_paths(artifacts: Path) -> dict[str, str]:
    root = artifacts.absolute() / "RapidOcr"
    result = {}
    for option, (relative, digest) in MODELS.items():
        model = root / relative
        if not model.exists():
            model = root / model.name
        if (not model.is_file() or model.resolve() != model
                or not 0 < model.stat().st_size <= 64 * 1024 * 1024):
            raise ValueError("offline_ocr_model_missing")
        with model.open("rb") as stream:
            if hashlib.file_digest(stream, "sha256").hexdigest() != digest:
                raise ValueError("offline_ocr_model_mismatch")
        result[option] = str(model)
    return result
