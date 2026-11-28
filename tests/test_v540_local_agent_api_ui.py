from __future__ import annotations

import hashlib
from pathlib import Path

from legal.agent_runtime import LocalAgentRuntime, LocalModelResponse, LoopbackEndpointPolicy
from maine_family_law_llm import api
from maine_family_law_llm.local_workbench_ui import render_local_workbench_html
from test_fast_interchange_host_source_binding import bound_host, approved_body, preview  # noqa: F401


class FakeClient:
    provider_id = "fake_loopback"
    model_name = "fake-model"
    endpoint = LoopbackEndpointPolicy().validate("http://127.0.0.1:11434")

    def generate_response(self, prompt: str) -> LocalModelResponse:
        return LocalModelResponse(
            text="The approved source discusses protection from abuse [1].\n\nReview required.",
            provider_id=self.provider_id,
            model_id=self.model_name,
            endpoint_class=self.endpoint.endpoint_class,
            usage={"prompt_tokens": 20, "completion_tokens": 12},
            finish_reason="stop",
        )


def _cards():
    return [
        {
            "source_id": "pfa-source",
            "title": "Maine PFA source",
            "snippet": "Official Maine protection-from-abuse information.",
            "metadata": {
                "source_lane": "legal_authority",
                "source_class": "safety_resource",
                "authority_status": "verified_official_maine",
                "freshness_status": "verify_current",
            },
        }
    ]


def test_normal_chat_response_carries_visible_context_and_host_receipt():
    result = api.ask(api.AskRequest(question="What if I need protection from abuse?", search_mode="maine_law"))
    assert result["context_manifest"]["entry_count"] >= 1
    assert result["context_manifest"]["transmission_scope"] == "loopback_local_model_only"
    assert result["provenance_receipt"]["provider_id"] == "deterministic_host"
    assert result["provenance_receipt"]["endpoint_class"] == "no_network"
    assert result["local_agent_policy"]["enabled_by_default"] is False
    assert result["local_agent_policy"]["remote_providers_enabled"] is False


def test_local_agent_preview_is_non_networking_and_requires_loopback(bound_host, monkeypatch):
    from legal.agent_runtime.providers import build_local_client

    monkeypatch.setattr(api, "build_local_client", build_local_client)
    result = preview(bound_host)
    assert result["status"] == "approval_required"
    assert result["context_manifest"]["entry_count"] == 1
    assert result["model"]["loopback_only"] is True
    assert result["context_manifest"]["manifest_sha256"]
    response = bound_host["client"].post(
        "/api/local-agent/preview", headers=bound_host["headers"],
        json={**bound_host["body"], "endpoint": "https://example.invalid"},
    )
    assert response.status_code == 400


def test_local_agent_status_discloses_fast_interchange_as_external_and_unbundled():
    status = api.local_agent_status()
    fast_interchange = next(
        item for item in status["supported_providers"] if item["provider_id"] == "fast_interchange_local"
    )
    assert fast_interchange["default_endpoint"] == "http://127.0.0.1:8105"
    assert fast_interchange["requires_host_worker_token"] is True
    assert fast_interchange["bundled_model_artifacts"] is False
    assert fast_interchange["external_admission_required"] is True


def test_local_agent_status_discloses_sentinel_as_server_configured_only():
    status = api.local_agent_status()
    sentinel = next(
        item for item in status["supported_providers"] if item["provider_id"] == "sentinel_ollama"
    )
    assert sentinel["server_configured_only"] is True
    assert sentinel["browser_endpoint_override_allowed"] is False
    assert sentinel["browser_model_override_allowed"] is False
    assert sentinel["bundled_model_artifacts"] is False


def test_local_agent_status_discloses_curated_qwen_as_not_legal_qualified():
    status = api.local_agent_status()
    curated = next(
        item for item in status["supported_providers"] if item["provider_id"] == "curated_ollama_reasoning"
    )
    assert curated["allowed_models"] == ["qwen3:4b", "qwen3:8b"]
    assert curated["browser_endpoint_override_allowed"] is False
    assert curated["legal_quality_status"] == "not_legal_qualified"


def test_curated_qwen_cannot_be_redirected_by_a_browser_endpoint(monkeypatch):
    seen = {}

    class Client:
        provider_id = "curated_ollama_reasoning"
        model_name = "qwen3:4b"
        endpoint = LoopbackEndpointPolicy().validate("http://127.0.0.1:11434")

    def build(**kwargs):
        seen.update(kwargs)
        return Client()

    monkeypatch.setattr(api, "build_local_client", build)
    runtime = api._local_agent_runtime_from_request(
        api.LocalAgentPreviewRequest(
            question="Fictional question",
            task="evidence_review",
            provider="curated_ollama_reasoning",
            endpoint="http://127.0.0.1:19999",
            model="qwen3:4b",
        )
    )
    assert runtime.client.provider_id == "curated_ollama_reasoning"
    assert seen["endpoint"] == "http://127.0.0.1:11434"


def test_curated_qwen_canonical_api_rejects_unavailable_specialist_tasks(bound_host, monkeypatch):
    """A crafted API request cannot bypass the UI's curated-task availability filter."""

    from legal.agent_runtime.providers import build_local_client

    monkeypatch.setattr(api, "build_local_client", build_local_client)
    response = bound_host["client"].post(
        "/api/local-agent/preview",
        headers=bound_host["headers"],
        json={
            **bound_host["body"],
            "provider": "curated_ollama_reasoning",
            "endpoint": "http://127.0.0.1:19999",
            "model": "qwen3:4b",
            "task": "parenting_plan_review",
        },
    )
    assert response.status_code == 400
    detail = response.json()["detail"]
    assert detail["code"] == "curated_qwen_task_not_available"
    assert detail["loopback_only"] is True


def test_curated_qwen_hardware_preflight_uses_ram_or_gpu_headroom(monkeypatch):
    class Profile:
        def as_dict(self):
            return {
                "available_memory_bytes": 5 * 1024**3,
                "available_vram_bytes": 7 * 1024**3,
            }

    class Client:
        provider_id = "curated_ollama_reasoning"
        model_name = "qwen3:8b"

    monkeypatch.setattr(api, "profile_hardware", lambda *_args, **_kwargs: Profile())
    readiness = api._local_agent_hardware_readiness(LocalAgentRuntime(Client()))
    assert readiness["status"] == "ready_for_local_runtime_request"
    assert readiness["execution_lane"] == "gpu_vram"
    assert readiness["model_presence_checked"] is False

    class NoHeadroom(Profile):
        def as_dict(self):
            return {"available_memory_bytes": 1 * 1024**3, "available_vram_bytes": 1 * 1024**3}

    monkeypatch.setattr(api, "profile_hardware", lambda *_args, **_kwargs: NoHeadroom())
    blocked = api._local_agent_hardware_readiness(LocalAgentRuntime(Client()))
    assert blocked["status"] == "hardware_review_required"
    assert blocked["blockers"] == ["insufficient_available_memory_or_vram"]

    class GpuWithoutSystemReserve(Profile):
        def as_dict(self):
            return {"available_memory_bytes": 1024**3, "available_vram_bytes": 12 * 1024**3}

    monkeypatch.setattr(api, "profile_hardware", lambda *_args, **_kwargs: GpuWithoutSystemReserve())
    blocked = api._local_agent_hardware_readiness(LocalAgentRuntime(Client()))
    assert blocked["status"] == "hardware_review_required"
    assert blocked["gpu_lane_system_memory_reserve_bytes"] == 2 * 1024**3


def test_local_agent_cancel_is_matter_scoped_and_withholds_a_pre_dispatch_run(bound_host, monkeypatch):
    class CancelableClient(FakeClient):
        model_binding = {"artifact_identity": {"identity_sha256": "a" * 64}}

        def __init__(self):
            self.cancel_calls = 0

        def cancel(self):
            self.cancel_calls += 1
            return {"status": "canceled"}

    client = CancelableClient()
    monkeypatch.setattr(api, "build_local_client", lambda **_kwargs: client)
    prepared = preview(bound_host)
    canceled = bound_host["client"].post(
        "/api/local-agent/cancel",
        headers=bound_host["headers"],
        json={
            "matter_id": bound_host["body"]["matter_id"],
            "run_id": prepared["context_manifest"]["run_id"],
        },
    )
    assert canceled.status_code == 200, canceled.text
    assert canceled.json()["status"] == "canceled"
    assert canceled.json()["review_required"] is True
    assert client.cancel_calls == 1

    blocked = bound_host["client"].post(
        "/api/local-agent/run", json=approved_body(bound_host, prepared), headers=bound_host["headers"]
    )
    assert blocked.status_code == 409
    assert blocked.json()["detail"] == "fast_interchange_generation_canceled"


def test_local_agent_run_uses_exact_preview_hash(bound_host):
    prepared = preview(bound_host)
    response = bound_host["client"].post(
        "/api/local-agent/run", json=approved_body(bound_host, prepared), headers=bound_host["headers"],
    )
    assert response.status_code == 200
    result = response.json()
    assert result["status"] == "completed_review_required"
    assert result["local_agent_result"] is True
    assert result["provenance_receipt"]["citation_refs"] == [1]
    assert result["provenance_receipt"]["context_manifest_sha256"] == prepared["context_manifest"]["manifest_sha256"]


def test_local_agent_withholds_a_result_when_the_bound_local_artifact_changes(bound_host, monkeypatch):
    monkeypatch.setattr(
        api,
        "_local_agent_hardware_readiness",
        lambda _runtime: {
            "status": "ready_for_local_runtime_request",
            "blockers": [],
            "review_required": True,
        },
    )

    class IdentityBoundClient(FakeClient):
        provider_id = "curated_ollama_reasoning"
        model_name = "qwen3:4b"

        def __init__(self):
            self.model_binding = {"artifact_identity": None}
            self.refresh_calls = 0

        def refresh_artifact_identity(self):
            self.refresh_calls += 1
            digest = "a" * 64 if self.refresh_calls == 1 else "b" * 64
            identity = {"identity_sha256": digest, "digest": "sha256:" + digest}
            self.model_binding["artifact_identity"] = identity
            return identity

    clients = []

    def build(**_kwargs):
        client = IdentityBoundClient()
        clients.append(client)
        return client

    monkeypatch.setattr(api, "build_local_client", build)
    prepared = preview(bound_host)
    response = bound_host["client"].post(
        "/api/local-agent/run", json=approved_body(bound_host, prepared), headers=bound_host["headers"],
    )
    assert response.status_code == 409
    assert response.json()["detail"] == "local_agent_model_artifact_changed"
    assert len(clients) == 2


def test_managed_specialist_worker_requires_explicit_local_admin(bound_host, monkeypatch):
    body = {
        "matter_id": bound_host["body"]["matter_id"],
        "model_id": "mfl-evidence-review-v9",
        "capability": "evidence_review",
        "user_confirmed": True,
    }
    denied = bound_host["client"].post(
        "/api/local-agent/worker/start", json=body, headers=bound_host["headers"]
    )
    assert denied.status_code == 403
    admin_headers = {**bound_host["headers"], "X-User-Role": "admin"}
    assert bound_host["client"].post("/api/local-agent/worker/start", json=body, headers=admin_headers).status_code == 403
    monkeypatch.setenv("MFL_MODEL_OPERATOR_TENANT", admin_headers["X-Tenant-Id"])
    monkeypatch.setenv("MFL_MODEL_OPERATOR_BEARER_SHA256", hashlib.sha256(b"a" * 64).hexdigest())
    admin_headers["Authorization"] = "Bearer " + "a" * 64

    started = []

    def start(**kwargs):
        started.append(kwargs)
        return {
            "status": "running",
            "endpoint": "http://127.0.0.1:8105",
            "loopback_only": True,
            "network_used": False,
            "review_required": True,
        }

    monkeypatch.setattr(api.managed_fast_interchange_worker, "start", start)
    response = bound_host["client"].post(
        "/api/local-agent/worker/start",
        json=body,
        headers=admin_headers,
    )
    assert response.status_code == 200, response.text
    assert response.json()["status"] == "running"
    assert started[0]["model_id"] == body["model_id"]
    assert started[0]["capability"] == body["capability"]
    assert started[0]["repo_root"].is_absolute()
    assert "MAINE_FAST_INTERCHANGE_WORKER_TOKEN" not in response.text


def test_workbench_surfaces_local_agent_manifest_review_and_actions():
    html = render_local_workbench_html()
    js = (Path(__file__).resolve().parents[1] / "src/maine_family_law_llm/ui/workbench.js").read_text(encoding="utf-8")
    css = (Path(__file__).resolve().parents[1] / "src/maine_family_law_llm/ui/workbench.css").read_text(encoding="utf-8")
    assert 'id="local-agent-modal"' in html
    assert "Review exactly what the model will receive" in html
    assert "Approve exact context &amp; run local model" in html
    assert "Ask local model" in js
    assert "Review evidence" in js
    assert "Draft from records" in js
    assert "syncFastInterchangeModelSelection" in js
    assert "window.mflActiveSpecialistModels" in js
    assert "Before model load" in js
    assert "Evidence Review — compare records" in html
    assert "Drafting Assistant — source-bound" in html
    assert "/api/local-agent/preview" in js
    assert "/api/local-agent/run" in js
    assert "/api/local-agent/worker/status" in js
    assert "/api/local-agent/worker/start" in js
    assert "/api/local-agent/worker/stop" in js
    assert "renderContextManifest" in js
    assert "model_source_cards" in js
    assert "Instruction-like source text was quarantined and masked from the model" in js
    assert "fast_interchange_local" in html
    assert "FAST INTERCHANGE admitted local worker" in html
    assert "sentinel_ollama" in html
    assert "SENTINEL configured local route" in html
    assert "curated_ollama_reasoning" in html
    assert "Local Qwen reasoning (4B / 8B)" in html
    assert "Qwen3 4B — recommended first; lower memory, but may take time" in html
    assert "Qwen3 8B — larger; may be slower and a late result is withheld" in html
    assert "A result that cannot finish is withheld—this app never silently switches models." in html
    default_selection = js.split("if (!savedProvider && ['evidence_review', 'authority_review', 'drafting']", 1)[1].split('}', 1)[0]
    assert "localAgentProvider.value = 'curated_ollama_reasoning'" in default_selection
    assert "fast_interchange_local" not in default_selection
    assert "qwen3:4b" in html
    assert "qwen3:8b" in html
    assert "Before local Qwen runs" in js
    assert "Installed model checked:" in js
    assert "If it changes before or during the run, the result is withheld." in js
    assert "Installed artifact:" in js
    assert "Task boundary:" in js
    assert "Artifact integrity does not certify legal quality." in js
    assert "Coverage labels — model suggestions, not proof:" in js
    assert "A source with no excerpt is not established absent or irrelevant." in js
    assert "local_model_timeout:" in js
    assert "choose the lower-memory 4B option for a new review" in js
    assert "option.hidden = !availableTasks.has(option.value);" in js
    assert "Authority provenance:" in js
    assert "Open official source" in js
    assert "const admittedOfficialUrl = safeOfficialMaineAuthorityUrl(officialUrl);" in js
    assert "Opening a source is your choice." in js
    assert "Configured by this device" in js
    assert "MAINE_FAST_INTERCHANGE_WORKER_TOKEN" not in html
    assert 'id="local-agent-worker-confirm"' in html
    assert 'id="local-agent-worker-start"' in html
    assert 'id="local-agent-worker-stop"' in html
    assert "No worker starts automatically" in html
    assert "http://127.0.0.1:8105" in js
    assert ".local-agent-modal" in css
    assert ".chat-context-manifest" in css
