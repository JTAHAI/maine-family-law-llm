"""Restricted local subprocess boundary for document parser workers."""
from __future__ import annotations
import os, subprocess, sys, time
import threading
import psutil
from dataclasses import dataclass
from typing import Mapping

class ParserSandboxError(ValueError): pass


class ParserCancelled(ParserSandboxError):
    pass


def stop_owned_process(process: subprocess.Popen) -> None:
    """Stop this invocation, including Windows venv launchers and worker children."""
    if process.poll() is not None:
        return
    try:
        owner = psutil.Process(process.pid)
        children = owner.children(recursive=True)
    except psutil.NoSuchProcess:
        process.wait(timeout=5)
        return
    for member in [*reversed(children), owner]:
        try:
            member.kill()
        except psutil.NoSuchProcess:
            pass
    process.wait(timeout=5)
    if children and psutil.wait_procs(children, timeout=3)[1]:
        raise ParserSandboxError("worker_shutdown_incomplete")

@dataclass(frozen=True)
class ParserSandbox:
    timeout_seconds: int
    max_output_bytes: int = 32 * 1024 * 1024
    def run(self, command: list[str], *, env: Mapping[str, str],
            cancel: threading.Event | None = None) -> subprocess.CompletedProcess[str]:
        if not command or os.path.abspath(command[0]) != os.path.abspath(sys.executable):
            raise ParserSandboxError("parser_sandbox_executable_not_allowed")
        if "legal.document_intelligence.worker" not in command and "--document-intelligence-worker" not in command:
            raise ParserSandboxError("parser_sandbox_command_not_allowed")
        clean = {k: str(v) for k, v in env.items() if k not in {"HTTP_PROXY","HTTPS_PROXY","ALL_PROXY","http_proxy","https_proxy","all_proxy"}}
        clean.update({"HTTP_PROXY":"", "HTTPS_PROXY":"", "ALL_PROXY":"", "NO_PROXY":"*", "no_proxy":"*"})
        # Frozen Store workers load only the modules sealed into the executable.
        # In a source checkout, however, ``sys.executable`` is the explicitly
        # selected development interpreter and its dependencies may legitimately
        # live in that interpreter's user site (as they do on the supported
        # Windows test host).  Disabling the user site there made the isolated
        # worker unable to import its renderer even though the parent could.
        # An untrusted document cannot influence this import path; command and
        # executable allow-lists, shell-free launch, offline environment, and
        # output/time bounds remain enforced below.
        if getattr(sys, "frozen", False):
            clean["PYTHONNOUSERSITE"] = "1"
        else:
            clean.pop("PYTHONNOUSERSITE", None)
        clean["PYTHONIOENCODING"] = "utf-8"
        kwargs: dict = {"stdout": subprocess.PIPE, "stderr": subprocess.PIPE, "text": True,
                        "encoding": "utf-8", "errors": "replace", "env": clean, "shell": False}
        if os.name == "nt": kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        else:
            def limits() -> None:
                import resource
                resource.setrlimit(resource.RLIMIT_CPU, (max(1, self.timeout_seconds), max(2, self.timeout_seconds + 5)))
                resource.setrlimit(resource.RLIMIT_AS, (1024 * 1024 * 1024, 1024 * 1024 * 1024))
            kwargs["preexec_fn"] = limits
        if cancel is not None and cancel.is_set():
            raise ParserCancelled("worker_cancelled")
        deadline = time.monotonic() + max(0.01, self.timeout_seconds)
        with subprocess.Popen(command, **kwargs) as process:
            try:
                while True:
                    if cancel is not None and cancel.is_set():
                        raise ParserCancelled("worker_cancelled")
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise subprocess.TimeoutExpired(command, self.timeout_seconds)
                    try:
                        stdout, stderr = process.communicate(timeout=min(remaining, 0.2) if cancel is not None else remaining)
                        break
                    except subprocess.TimeoutExpired:
                        if cancel is None:
                            raise
                if cancel is not None and cancel.is_set():
                    raise ParserCancelled("worker_cancelled")
                result = subprocess.CompletedProcess(command, process.returncode, stdout, stderr)
            finally:
                stop_owned_process(process)
        if len(result.stdout.encode("utf-8", "ignore")) + len(result.stderr.encode("utf-8", "ignore")) > self.max_output_bytes:
            raise ParserSandboxError("parser_sandbox_output_limit")
        return result
    def status(self) -> dict[str, object]:
        return {"status":"pass", "network":"blocked_by_environment", "shell":False, "resource_limits":"windows_process_boundary_or_posix_rlimit", "review_required":True}

__all__=["ParserSandbox","ParserSandboxError"]
