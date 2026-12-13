"""Exercise the documented editable installation, without a developer import path."""
from __future__ import annotations

import importlib.util
import os
import sys
import tempfile
import time
import urllib.request
from pathlib import Path


def check(profile: Path) -> None:
    for key in ("LOCALAPPDATA", "APPDATA", "MFL_RUNTIME_ROOT", "MFL_RUNTIME_STATE_ROOT",
                "MFL_VAULT_KEY_ROOT", "MFL_AUTHORITY_DATA_ROOT", "MFL_IDEMPOTENCY_STATE_ROOT"):
        os.environ[key] = str(profile / key)
    os.environ.pop("PYTHONPATH", None)
    os.environ["PYTHONNOUSERSITE"] = "1"
    from app import launcher
    import psutil

    assert Path(psutil.__file__).resolve().is_relative_to(Path(sys.prefix).resolve())
    assert not any(importlib.util.find_spec(m) for m in ("torch", "docling", "presidio_analyzer"))
    context = launcher.build_runtime_context("source")
    assert context.api_state_path.is_relative_to(profile) and not context.api_state_path.exists()
    client = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    for step in ("start", "restart"):
        service = launcher.ensure_local_service(context)
        assert service.started_now and service.healthy and service.pid
        try:
            process = psutil.Process(service.pid)
            assert not launcher.ensure_local_service(context).started_now
            with client.open(service.url.rstrip("/") + "/api/health", timeout=10) as health:
                assert health.status == 200
                assert int(health.headers["X-MFL-Service-Pid"]) == service.pid
            with client.open(service.url.rstrip("/") + "/workbench", timeout=10) as page:
                assert b'data-production-ui="workbench"' in page.read()
        finally:
            if not launcher.stop_local_service(context):
                raise RuntimeError("Owned API did not shut down")
        deadline = time.monotonic() + 6
        while process.is_running() and time.monotonic() < deadline:
            time.sleep(0.1)
        assert not process.is_running() and not context.api_state_path.exists()
        print(step, "health, workbench, instance reuse and shutdown passed")


if __name__ == "__main__":
    if sys.prefix == sys.base_prefix or not sys.flags.isolated or not __debug__:
        raise SystemExit("Run in a clean venv with python -I -B")
    with tempfile.TemporaryDirectory(dir=Path(os.environ["TEMP"]), prefix="desktop-") as root:
        check(Path(root).resolve())
