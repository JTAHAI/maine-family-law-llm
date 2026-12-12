"""Consent-bound Windows Ollama setup. No work runs on import or ordinary startup.

This installs general Qwen inference, never grants legal/specialist admission.
Official release/model pins were inspected 2026-09-17. Existing installations
are reused, never upgraded or deleted by this service.
"""
from __future__ import annotations

import hashlib
import json
import os
import platform
import re
import secrets
import shutil
import subprocess
import threading
import time
from pathlib import Path
from urllib.error import URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

from legal.model_orchestration.hardware import profile_hardware
from legal.security.durable_io import atomic_write_bytes, exclusive_file_lock
from .setup import LocalAiSetupError, LocalAiSetupStore, _canonical, _digest, _now

GIB = 1024**3
MODELS = {
    "qwen3:4b": {"label": "Standard local AI (4B)", "bytes": 2497293444,
                 "alternate": "qwen3:4b-thinking-2507-q4_K_M",
                 "sha256": "359d7dd4bcdab3d86b87d73ac27966f4dbb9f5efdfcc75d34a8764a09474fae7",
                 "ram": 6 * GIB, "vram": 4 * GIB},
    "qwen3:8b": {"label": "More capable local AI (8B)", "bytes": 5225387677,
                 "sha256": "500a1f067a9f782620b40bee6f7b0c89e17ae61f686b92c24933e4ca4b2b8b41",
                 "ram": 10 * GIB, "vram": int(5.5 * GIB)},
}
INSTALLER_URL = "https://github.com/ollama/ollama/releases/download/v0.34.1/OllamaSetup.exe"
INSTALLER_BYTES = 1570506608
INSTALLER_SHA256 = "a92986c86ab6854675ffd1b725db7c0350d40755895c95c397c58d61014e14d9"
BASE = "http://127.0.0.1:11434"
TERMINAL = {"ready", "failed", "cancelled", "interrupted"}


class Cancelled(Exception):
    pass


def model_profile(model):
    if model not in MODELS:
        raise LocalAiSetupError("local_ai_model_not_allowed", 400)
    return MODELS[model]


class RedirectPolicy(HTTPRedirectHandler):
    def __init__(self, download=False):
        self.download = download

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        target = urlsplit(newurl)
        if (not self.download or target.scheme != "https" or target.username
                or target.hostname not in {"github.com", "release-assets.githubusercontent.com"}
                or target.port not in {None, 443}):
            raise LocalAiSetupError("local_ai_redirect_forbidden")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def local_request(path, body=None, timeout=4):
    request = Request(BASE + path, data=None if body is None else _canonical(body),
                      headers={"Content-Type": "application/json"})
    return build_opener(ProxyHandler({}), RedirectPolicy()).open(request, timeout=timeout)


def local_json(path, body=None, timeout=4):
    with local_request(path, body, timeout) as response:
        raw = response.read(2 * 1024 * 1024 + 1)
    if len(raw) > 2 * 1024 * 1024:
        raise LocalAiSetupError("local_ai_response_too_large")
    try:
        value = json.loads(raw)
    except (ValueError, UnicodeError) as exc:
        raise LocalAiSetupError("local_ai_response_invalid") from exc
    if not isinstance(value, dict):
        raise LocalAiSetupError("local_ai_response_invalid")
    return value


def signature_valid(path):
    from legal.security.authenticode import verified_publisher

    return verified_publisher(path) == "Ollama Inc."


def engine_path():
    candidates = [Path(os.environ.get("LOCALAPPDATA", "")) / "Programs/Ollama/ollama.exe"]
    found = shutil.which("ollama")
    if found:
        candidates.append(Path(found))
    return next((path for path in candidates if path.is_file() and not path.is_symlink()), None)


def model_root():
    configured = os.environ.get("OLLAMA_MODELS", "").strip()
    if os.name == "nt" and not configured:
        import winreg
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as key:
                configured = winreg.QueryValueEx(key, "OLLAMA_MODELS")[0]
        except OSError:
            pass
    return Path(os.path.expandvars(configured)).expanduser() if configured else Path.home() / ".ollama/models"


def free_bytes(path):
    path = Path(path).resolve()
    while not path.exists() and path != path.parent:
        path = path.parent
    return shutil.disk_usage(path).free


def installed_models():
    try:
        value = local_json("/api/tags")
        rows = value.get("models")
        if not isinstance(rows, list) or len(rows) > 4096:
            raise LocalAiSetupError("local_ai_inventory_invalid")
        inventory = {}
        for row in rows:
            name = (row.get("name") or row.get("model")) if isinstance(row, dict) else None
            if not isinstance(name, str) or not name or name in inventory:
                raise LocalAiSetupError("local_ai_inventory_invalid")
            inventory[name] = str(row.get("digest", "")).lower().removeprefix("sha256:")
        return True, inventory
    except (URLError, OSError):
        return False, {}


def resolved_tag(model, inventory):
    """Never select an arbitrary inventory name or shadow a conflicting primary tag."""
    spec = model_profile(model)
    alternate = spec.get("alternate")
    if model not in inventory and alternate and inventory.get(alternate) == spec["sha256"]:
        return alternate
    return model


def _stored_model(model):
    """Offline inventory hint only. Do not hash GB of data or start a service during preview."""
    spec = model_profile(model)
    root = model_root()
    for tag in (model, spec.get("alternate")):
        if not tag:
            continue
        manifest = root / "manifests/registry.ollama.ai/library/qwen3" / tag.split(":")[1]
        if not manifest.is_file():
            continue
        if manifest.is_symlink() or manifest.stat().st_size > 1024 * 1024:
            return tag, "invalid_manifest"
        raw = manifest.read_bytes()
        if hashlib.sha256(raw).hexdigest() != spec["sha256"]:
            return tag, "revision_mismatch"
        document = json.loads(raw)
        for layer in [document["config"], *document["layers"]]:
            blob_id = str(layer.get("digest", ""))
            if not re.fullmatch(r"sha256:[a-f0-9]{64}", blob_id):
                return tag, "invalid_manifest"
            blob = root / "blobs" / blob_id.replace(":", "-")
            if not blob.is_file() or blob.is_symlink() or blob.stat().st_size != layer.get("size"):
                return tag, "incomplete_installation"
        return tag, "stored"
    return model, "model_absent"


def inspect_model(model, root):
    spec = model_profile(model)
    running, installed = installed_models()
    path = engine_path()
    tag = resolved_tag(model, installed)
    runtime_status = "running" if running else ("endpoint_unreachable" if path else "runtime_unavailable")
    if tag in installed:
        status = "available" if installed[tag] == spec["sha256"] else "revision_mismatch"
    else:
        try:
            tag, status = _stored_model(model)
        except (OSError, ValueError, TypeError, KeyError):
            status = "invalid_manifest"
        if running and status == "stored":
            status = "model_profile_mismatch"
        elif status == "model_absent" and any(name.startswith(model + "-") for name in installed):
            status = "tag_mismatch"
    guidance = {
        "model_profile_mismatch": "The files exist, but this Ollama service cannot see them. Restart Ollama under the profile that owns the files and check again.",
        "tag_mismatch": "A different variant is installed. It will not be substituted or changed.",
        "incomplete_installation": "Some model files are missing. Confirm setup to retry the download.",
        "revision_mismatch": "This model has a different revision. It will not be overwritten.",
        "invalid_manifest": "Ollama could not verify its stored model. Check the installation before trying again.",
        "stored": "Files found. Start Ollama to verify the model before use.",
        "available": "Reusing the installed model. No download needed.",
        "model_absent": "The selected model is not in this local inventory.",
    }[status]
    if runtime_status == "endpoint_unreachable":
        guidance += " Ollama is installed but not responding. Confirm setup to try starting it."
    elif runtime_status == "runtime_unavailable":
        guidance += " Ollama needs to be installed first."
    hardware = profile_hardware(root).as_dict()
    ram, vram = int(hardware.get("available_memory_bytes") or 0), int(hardware.get("available_vram_bytes") or 0)
    fits = ram >= spec["ram"] or (vram >= spec["vram"] and ram >= 2 * GIB)
    blockers = []
    if platform.system() != "Windows" or platform.machine().lower() not in {"amd64", "x86_64"}:
        blockers.append("windows_x64_required")
    if not fits:
        blockers.append("insufficient_available_memory")
    if status in {"invalid_manifest", "model_profile_mismatch"}:
        blockers.append(status)
    if status == "revision_mismatch":
        blockers.append("existing_model_revision_differs_no_overwrite")
    engine_missing = path is None and not running
    model_missing = status in {"model_absent", "tag_mismatch", "incomplete_installation"}
    # Count both allocations when they share a volume. Include installer cache,
    # expanded engine and a reserve; Ollama owns its resumable model cache.
    needs = [(Path(root), INSTALLER_BYTES + GIB if engine_missing else 256 * 1024**2),
             (model_root(), spec["bytes"] + 2 * GIB if model_missing else 256 * 1024**2)]
    if engine_missing:
        needs.append((Path(os.environ.get("LOCALAPPDATA", "")) / "Programs/Ollama", 5 * GIB))
    volumes = {}
    for destination, amount in needs:
        key = str(destination.resolve().anchor).casefold()
        previous = volumes.get(key, (destination, 0))
        volumes[key] = (destination, previous[1] + amount)
    if any(free_bytes(destination) < amount for destination, amount in volumes.values()):
        blockers.append("insufficient_disk_space")
    return {"model": model, "label": spec["label"], "runtime_running": running,
            "engine_installed": bool(path) or running, "model_installed": status in {"available", "stored"},
            "resolved_tag": tag, "runtime_status": runtime_status, "model_status": status, "guidance": guidance,
            "download_bytes": (INSTALLER_BYTES if engine_missing else 0) + (spec["bytes"] if model_missing else 0),
            "required_disk_bytes": sum(amount for _, amount in volumes.values()),
            "eligible": not blockers, "blockers": blockers, "review_required": True,
            "model_sha256": spec["sha256"], "network_scope": "loopback_inventory_only",
            "legal_quality_certified": False}


def checked_file(path, expected):
    if not path.is_file() or path.is_symlink():
        return False
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest() == expected


class WindowsBackend:
    def inspect(self, model, root):
        return inspect_model(model, root)

    def ensure_engine(self, root, cancel, update):
        running, _ = installed_models()
        if running:
            update("engine_reused", "Ollama is already running. No installation needed.")
            return
        path = engine_path()
        if path is None:
            cache = root / "installer-cache"
            cache.mkdir(parents=True, exist_ok=True)
            if cache.is_symlink() or cache.resolve().parent != root.resolve():
                raise LocalAiSetupError("local_ai_cache_path_invalid")
            installer = cache / "OllamaSetup-0.34.1.exe"
            if not checked_file(installer, INSTALLER_SHA256):
                partial = cache / (secrets.token_hex(12) + ".part")
                update("downloading_engine", "Downloading the official Ollama installer.", 0, INSTALLER_BYTES)
                try:
                    request = Request(INSTALLER_URL, headers={"User-Agent": "MaineFamilyLawLLM-setup/9.0.1"})
                    opener = build_opener(ProxyHandler({}), RedirectPolicy(download=True))
                    digest, received, deadline = hashlib.sha256(), 0, time.monotonic() + 7200
                    with opener.open(request, timeout=30) as response, partial.open("xb") as output:
                        while True:
                            if cancel.is_set():
                                raise Cancelled()
                            if time.monotonic() > deadline:
                                raise LocalAiSetupError("local_ai_download_timeout")
                            block = response.read(1024 * 1024)
                            if not block:
                                break
                            received += len(block)
                            if received > INSTALLER_BYTES or free_bytes(cache) < len(block) + GIB:
                                raise LocalAiSetupError("local_ai_download_size_or_disk_limit")
                            output.write(block)
                            digest.update(block)
                            update("downloading_engine", "Downloading Ollama. Your records are not being sent.", received, INSTALLER_BYTES)
                    if received != INSTALLER_BYTES or digest.hexdigest() != INSTALLER_SHA256:
                        raise LocalAiSetupError("local_ai_installer_hash_mismatch")
                    os.replace(partial, installer)
                finally:
                    partial.unlink(missing_ok=True)  # Only this operation's random temporary file.
            if cancel.is_set():
                raise Cancelled()
            if not signature_valid(installer):
                raise LocalAiSetupError("local_ai_installer_signature_invalid")
            update("installing_engine", "Installing Ollama for your Windows account. Let this step finish before closing.")
            result = subprocess.run([str(installer), "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART", "/SP-"],
                                    timeout=900, capture_output=True,
                                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            if result.returncode != 0:
                raise LocalAiSetupError("local_ai_installer_failed")
            installer.unlink(missing_ok=True)
            path = engine_path()
        else:
            update("engine_reused", "Using the existing Ollama installation without reinstalling it.")
        if cancel.is_set():
            raise Cancelled()
        if installed_models()[0]:
            return
        if path is None or not signature_valid(path):
            raise LocalAiSetupError("local_ai_existing_engine_unverified")
        update("starting_engine", "Starting your local Ollama engine.")
        env = {**os.environ, "OLLAMA_HOST": "127.0.0.1:11434", "OLLAMA_NO_CLOUD": "1"}
        subprocess.Popen([str(path), "serve"], env=env, stdin=subprocess.DEVNULL,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        for _ in range(60):
            if installed_models()[0]:
                return
            if cancel.wait(1):
                raise Cancelled()
        raise LocalAiSetupError("local_ai_engine_start_failed")

    def ensure_model(self, model, cancel, update):
        expected = model_profile(model)["sha256"]
        running, inventory = installed_models()
        if not running:
            raise LocalAiSetupError("local_ai_endpoint_unreachable")
        tag = resolved_tag(model, inventory)
        if tag in inventory:
            if inventory[tag] != expected:
                raise LocalAiSetupError("existing_model_revision_differs_no_overwrite")
            update("model_reused", "This model is already installed. No model download needed.")
            return
        if free_bytes(model_root()) < model_profile(model)["bytes"] + 2 * GIB:
            raise LocalAiSetupError("insufficient_disk_space")
        update("downloading_model", "Downloading the selected reasoning model. No matter data is sent.")
        deadline = time.monotonic() + 7200
        with local_request("/api/pull", {"model": model, "stream": True}, timeout=30) as response:
            for _ in range(200000):
                if cancel.is_set():
                    raise Cancelled()
                if free_bytes(model_root()) < GIB:
                    raise LocalAiSetupError("insufficient_disk_space")
                if time.monotonic() > deadline:
                    raise LocalAiSetupError("local_ai_download_timeout")
                line = response.readline(65537)
                if not line:
                    break
                if len(line) > 65536:
                    raise LocalAiSetupError("local_ai_progress_invalid")
                item = json.loads(line)
                if not isinstance(item, dict) or item.get("error"):
                    raise LocalAiSetupError("local_ai_model_download_failed")
                update("downloading_model", "Downloading or verifying a model layer.",
                       max(0, int(item.get("completed") or 0)), max(0, int(item.get("total") or 0)))
                if item.get("status") == "success":
                    break
        if installed_models()[1].get(model) != expected:
            raise LocalAiSetupError("local_ai_model_hash_mismatch")

    def smoke(self, model):
        # Exercise the actual source-review contract, not a second template.
        # Fictional transport/quotation smoke only, never legal-quality evidence.
        from legal.agent_runtime.providers import CuratedOllamaReasoningClient
        quote = "The fictional meeting is proposed for Tuesday. No agreement is recorded."
        client = CuratedOllamaReasoningClient(model_name=model, capability="evidence_review", timeout_seconds=180)
        identity = client.refresh_artifact_identity()
        if identity["digest"] != "sha256:" + model_profile(model)["sha256"]:
            raise LocalAiSetupError("local_ai_model_hash_mismatch")
        answer = client.generate_response(
            "Review this fictional record. Copy the full record body, preserving its qualification.\n"
            "[1] Record body: " + quote)
        if client.refresh_artifact_identity() != identity or list(answer.excerpts) != [{"reference": 1, "quote": quote}]:
            raise LocalAiSetupError("local_ai_model_smoke_failed")


class InstallService:
    def __init__(self, backend=None):
        self.backend = backend or WindowsBackend()
        self.lock = threading.RLock()
        self.operation = threading.Lock()
        self.plans = {}
        self.jobs = {}

    def prepare(self, store, model):
        inventory = self.backend.inspect(model, store.root)
        token = secrets.token_urlsafe(32)
        with self.lock:
            self.plans = {k: v for k, v in self.plans.items() if v["expires"] > time.monotonic()}
            if len(self.plans) >= 64:
                raise LocalAiSetupError("local_ai_setup_busy", 429)
            self.plans[token] = {"audience": store.audience, "model": model, "expires": time.monotonic() + 600}
        return {**inventory, "plan_token": token, "expires_in_seconds": 600,
                "consent_text": "Install only missing Ollama/model components; start the local engine and run a fictional test. Downloads contact GitHub and Ollama's model registry/CDN, not your matter records. Existing components are kept. Ollama may run in the background and maintain its own updates. Qwen is general-purpose, not a legally qualified specialist."}

    def _save(self, store, state):
        store.directory.mkdir(parents=True, exist_ok=True)
        atomic_write_bytes(store.directory / "install-job.json.enc",
                           _canonical(store.encryptor.encrypt_json(state)), mode=0o600)

    def start(self, store, token, confirmed):
        if confirmed is not True:
            raise LocalAiSetupError("local_ai_setup_confirmation_required", 400)
        with self.lock:
            plan = self.plans.get(token)
            if not plan or plan["audience"] != store.audience or plan["expires"] <= time.monotonic():
                raise LocalAiSetupError("local_ai_install_plan_invalid", 409)
            if not self.operation.acquire(blocking=False):
                raise LocalAiSetupError("local_ai_install_already_running", 409)
            if len(self.jobs) >= 64:
                self.jobs = {k: v for k, v in self.jobs.items() if v[1]["status"] not in TERMINAL}
            del self.plans[token]
            job = secrets.token_hex(16)
            state = {"job_id": job, "model": plan["model"], "status": "queued", "message": "Preparing local AI.",
                     "review_required": True, "completed_bytes": 0, "total_bytes": 0,
                     "events": [], "error_code": None, "legal_quality_certified": False}
            cancel = threading.Event()
            self.jobs[job] = (store.audience, state, cancel)
            try:
                self._save(store, state)
            except Exception:
                self.jobs.pop(job, None)
                self.operation.release()
                raise
            threading.Thread(target=self._run, args=(store, job), daemon=True).start()
            return self.status(store, job)

    def _run(self, store, job):
        _, state, cancel = self.jobs[job]
        def update(stage, message, completed=0, total=0):
            with self.lock:
                changed = state["status"] != stage
                state.update(status=stage, message=message, completed_bytes=completed, total_bytes=total)
                if changed:
                    event = {"stage": stage, "at": _now(), "previous_hash": state["events"][-1]["hash"] if state["events"] else ""}
                    event["hash"] = _digest(event)
                    state["events"].append(event)
                    self._save(store, state)
        try:
            # Cross-process serialization as well as the fast in-process gate.
            store.root.mkdir(parents=True, exist_ok=True)
            with exclusive_file_lock(store.root / ".ollama-install.lock"):
                check = self.backend.inspect(state["model"], store.root)
                if not check["eligible"]:
                    raise LocalAiSetupError(check["blockers"][0])
                if cancel.is_set():
                    raise Cancelled()
                self.backend.ensure_engine(store.root, cancel, update)
                if cancel.is_set():
                    raise Cancelled()
                check = self.backend.inspect(state["model"], store.root)
                if not check["eligible"]:
                    raise LocalAiSetupError(check["blockers"][0])
                self.backend.ensure_model(state["model"], cancel, update)
                if cancel.is_set():
                    raise Cancelled()
                update("testing", "Checking a fictional response. Your matter is not part of this test.")
                try:
                    self.backend.smoke(state["model"])
                except (LocalAiSetupError, Cancelled):
                    raise
                except Exception as exc:
                    raise LocalAiSetupError("local_ai_model_smoke_failed") from exc
                if cancel.is_set():
                    raise Cancelled()
                update("ready", "Local AI is ready on this computer. Choose Use in chat. Every result still needs review.")
        except Cancelled:
            update("cancelled", "Setup stopped. Existing software and models were kept; Ollama may retain partial downloads for retry.")
        except Exception as exc:
            with self.lock:
                state["error_code"] = exc.code if isinstance(exc, LocalAiSetupError) else "local_ai_setup_failed"
            message = {
                "local_ai_model_smoke_failed": "The model did not pass its fictional review. Keep using basic chat and retry the test after restarting Ollama.",
                "local_ai_endpoint_unreachable": "Ollama is not responding. Start it under this profile and check again.",
                "model_profile_mismatch": "Ollama cannot see the existing files. Restart it under the profile that owns the model.",
                "local_ai_model_hash_mismatch": "The installed model differs from the expected revision. Use basic chat until the installation is verified.",
            }.get(state["error_code"], "Setup could not finish. Check your connection or free space, then try again.")
            update("failed", message + " No matter records were changed.")
        finally:
            self.operation.release()

    def status(self, store, job):
        if not re.fullmatch(r"[a-f0-9]{32}", job):
            raise LocalAiSetupError("local_ai_job_not_found", 404)
        with self.lock:
            entry = self.jobs.get(job)
            if not entry or entry[0] != store.audience:
                from legal.security.strict_json import strict_json_load_path
                path = store.directory / "install-job.json.enc"
                if not path.is_file():
                    raise LocalAiSetupError("local_ai_job_not_found", 404)
                state = store.encryptor.decrypt_json(strict_json_load_path(path, max_bytes=65536, require_object=True))
                previous = ""
                for event in state.get("events", []):
                    unsigned = {k: v for k, v in event.items() if k != "hash"}
                    if event.get("previous_hash") != previous or event.get("hash") != _digest(unsigned):
                        raise LocalAiSetupError("local_ai_install_history_invalid")
                    previous = event["hash"]
                if state.get("job_id") != job:
                    raise LocalAiSetupError("local_ai_job_not_found", 404)
                if state.get("status") not in TERMINAL:
                    state.update(status="interrupted", message="Setup was interrupted. Check this PC again to reuse completed components.")
                return state
            return json.loads(json.dumps(entry[1]))

    def cancel(self, store, job):
        self.status(store, job)
        with self.lock:
            entry = self.jobs.get(job)
            if entry and entry[0] == store.audience:
                entry[2].set()
        return {"status": "cancel_requested", "message": "Stopping after the current safe step. An installer already running must finish; nothing is uninstalled."}


INSTALLS = InstallService()
