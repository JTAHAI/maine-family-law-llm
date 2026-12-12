"""Bounded, local-only document intelligence adapters."""

from importlib import import_module

__all__ = [
    "DocumentIntelligenceError",
    "analyze_document",
    "create_content_disarm_copy",
    "create_ocr_preservation_copy",
    "create_redacted_copy",
    "document_intelligence_status",
]


def __getattr__(name: str):
    # The worker must validate its input before importing the main application's
    # document/index stack. Ordinary package imports retain the public API.
    if name not in __all__:
        raise AttributeError(name)
    item = getattr(import_module(".service", __name__), name)
    globals()[name] = item
    return item
