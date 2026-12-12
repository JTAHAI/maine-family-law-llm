from __future__ import annotations
import sys
import pytest
from legal.security.parser_sandbox import ParserSandbox, ParserSandboxError

def test_parser_sandbox_refuses_non_worker_and_scrubs_network_environment() -> None:
    sandbox = ParserSandbox(5)
    with pytest.raises(ParserSandboxError, match="executable_not_allowed"):
        sandbox.run(["not-python", "-c", "x"], env={})
    with pytest.raises(ParserSandboxError, match="command_not_allowed"):
        sandbox.run([sys.executable, "-c", "print('x')"], env={})
    result = sandbox.run([sys.executable, "-m", "legal.document_intelligence.worker", "docling", "missing"], env={"HTTP_PROXY":"http://bad", "HTTPS_PROXY":"http://bad"})
    assert result.returncode in {0, 1, 2}
    assert sandbox.status()["network"] == "blocked_by_environment"


def test_cancelled_worker_is_reaped_and_does_not_return_findings(tmp_path, monkeypatch):
    import threading
    import subprocess
    import psutil
    from legal.document_intelligence.service import _run_worker

    path = tmp_path / "text.txt"
    path.write_text("Synthetic privacy test.", encoding="utf-8")
    original = {p.pid for p in psutil.Process().children(recursive=True)}
    cancel = threading.Event()
    launch = subprocess.Popen
    def cancel_on_launch(*args, **kwargs):
        launched = launch(*args, **kwargs)
        cancel.set()
        return launched
    monkeypatch.setattr(subprocess, "Popen", cancel_on_launch)
    result = _run_worker("presidio", path, timeout=10, cancel=cancel)
    assert cancel.is_set()
    assert result["status"] == "cancelled" and not result.get("findings")
    assert not [p.pid for p in psutil.Process().children(recursive=True) if p.pid not in original]


def test_worker_timeout_is_not_a_clean_scan(tmp_path):
    from legal.document_intelligence.service import _run_worker
    path = tmp_path / "fictional.txt"
    path.write_text("Fictional example.", encoding="utf-8")
    result = _run_worker("presidio", path, timeout=0)
    assert result["status"] == "timeout"
    assert result["review_required"] and not result.get("findings")
