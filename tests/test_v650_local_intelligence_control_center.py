from __future__ import annotations

import os
import subprocess
from pathlib import Path
from shutil import copyfile

import pytest
from fastapi.testclient import TestClient

from app.api.main import app
from legal.model_orchestration import ModelAdmissionRecord, ModelControlCenter, ModelRegistry, RoleCatalog
from legal.model_orchestration.store import ModelStoreRootError, external_model_store_layout, resolve_external_model_root


ROOT = Path(__file__).resolve().parents[1]


def _headers() -> dict[str, str]:
    return {"X-User-Role": "admin", "X-Tenant-Id": "tenant-650"}


@pytest.fixture
def project(tmp_path):
    root = tmp_path / "product"
    configs = root / "configs"
    configs.mkdir(parents=True)
    for name in ("roles.json", "admission_policy.json", "registry.seed.json"):
        filename = f"maine_model_{name}"
        copyfile(ROOT / "configs" / filename, configs / filename)
    return root


def test_external_model_store_layout_is_outside_repo_and_creates_control_center_root(tmp_path, project):
    layout = external_model_store_layout(tmp_path / "model-store", project_root=project, create=True)
    assert layout.root == (tmp_path / "model-store").resolve()
    assert layout.registry.is_dir()
    assert layout.artifacts.is_dir()
    assert layout.quarantine.is_dir()


def test_model_registry_supports_rich_metadata_and_file_backed_admission(tmp_path, project):
    catalog = RoleCatalog.from_config(project / "configs" / "maine_model_roles.json")
    registry = ModelRegistry(
        catalog,
        project / "configs" / "maine_model_admission_policy.json",
        storage_root=tmp_path / "model-store",
        project_root=project,
    )
    record = ModelAdmissionRecord(
        model_id="local-draft-002",
        provider="local-test",
        role="maine_final_generator",
        version="0.2.0",
        privacy_status="local_only",
        allowed_tasks=["draft_generation", "answer_generation"],
        prohibited_tasks=["filing_ready_certification"],
        benchmark_scores={"draft_review_required_contract": 1.0},
        failure_profile={"known_limits": ["cannot certify legal correctness"]},
        cost_profile={"unit_cost_usd": 0, "billing_unit": "local_call"},
        latency_profile={"p95_ms": 23},
        eval_regression_history=[{"suite": "smoke", "status": "pass"}],
        admission_status="admitted_for_dev",
        display_name="Local Draft Generator",
        source="local-test",
        upstream_project="mock-local",
        upstream_version="0.2",
        license="Apache-2.0",
        license_status="approved",
        artifact_sha256="a" * 64,
        artifact_size_bytes=12345,
        context_limit_tokens=8192,
        supports_streaming=True,
        supports_structured_output=True,
        supports_cancellation=True,
    )

    assert registry.register(record) == []
    assert (tmp_path / "model-store" / "registry" / "registry.json").exists()
    loaded = ModelRegistry(
        catalog,
        project / "configs" / "maine_model_admission_policy.json",
        storage_root=tmp_path / "model-store",
        project_root=project,
    )
    assert loaded.get_record("local-draft-002").display_name == "Local Draft Generator"
    assert loaded.get_record("local-draft-002").supports_cancellation is True


def test_model_control_center_reports_hardware_and_safe_fallback(tmp_path, project):
    center = ModelControlCenter(
        project_root=project,
        role_catalog_path=project / "configs" / "maine_model_roles.json",
        admission_policy_path=project / "configs" / "maine_model_admission_policy.json",
        registry_seed_path=project / "configs" / "maine_model_registry.seed.json",
        store_root=tmp_path / "model-store",
    )

    routing = center.routing_status(task="draft_review")
    assert routing["status"] == "fallback_review_required"
    assert routing["fallback_mode"] == "deterministic"
    assert "no_admitted_model_for_task" in routing["blockers"] or routing["candidates"]

    summary = center.summary()
    assert summary.hardware["logical_cpu_count"] >= 1
    assert summary.registry["model_count"] >= 1


def test_model_control_center_routes_and_api_surface_are_registered(monkeypatch, tmp_path, project):
    monkeypatch.setenv("MFL_PROJECT_ROOT", str(project))
    monkeypatch.setenv("MFL_MODEL_STORE_ROOT", str(tmp_path / "model-store"))
    client = TestClient(app)

    models = client.get("/api/models", headers=_headers())
    hardware = client.get("/api/hardware/profile", headers=_headers())
    routing = client.get("/api/model-routing/status", params={"task": "draft_review"}, headers=_headers())
    estimate = client.post(
        "/api/models/estimate",
        headers=_headers(),
        json={"model_id": "local-draft-002", "artifact_size_bytes": 1024, "context_limit_tokens": 4096},
    )

    assert models.status_code == 200, models.text
    assert hardware.status_code == 200, hardware.text
    assert routing.status_code == 200, routing.text
    assert estimate.status_code == 200, estimate.text
    assert models.json()["review_required"] is True
    assert hardware.json()["logical_cpu_count"] >= 1
    assert "fallback_mode" in routing.json()
    assert estimate.json()["review_required"] is True


def test_model_store_root_rejects_repo_internal_paths():
    candidate = ROOT / "model_store"
    try:
        resolve_external_model_root(candidate, project_root=ROOT, create=False)
    except ModelStoreRootError as exc:
        assert exc.code in {"external_root_inside_source_repo", "model_store_inside_forbidden_root"}
    else:  # pragma: no cover - defensive
        raise AssertionError("repo-internal model store paths must be refused")


def test_default_model_store_is_checked_before_creation(monkeypatch, tmp_path):
    project = tmp_path / "product"
    project.mkdir()
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: project))
    with pytest.raises(ModelStoreRootError, match="external_root_inside_source_repo"):
        resolve_external_model_root(None, project_root=project, create=True)
    assert not (project / ".codex").exists()


def test_model_store_refuses_protected_directory_before_creation(tmp_path):
    project = tmp_path / "product"
    destination = tmp_path / "private-matter" / "model-store"
    with pytest.raises(ModelStoreRootError, match="forbidden directory"):
        resolve_external_model_root(destination, project_root=project, create=True)
    assert not destination.parent.exists()


def test_model_store_does_not_create_directories_across_linked_ancestor(tmp_path):
    project = tmp_path / "product"
    target = tmp_path / "external"
    target.mkdir()
    link = tmp_path / "linked"
    try:
        os.symlink(target, link, target_is_directory=True)
    except OSError as exc:
        if getattr(exc, "winerror", None) != 1314:
            raise
        subprocess.run(["cmd.exe", "/d", "/c", "mklink", "/J", str(link), str(target)], check=True)
    with pytest.raises(ModelStoreRootError, match="cannot be links or reparse points"):
        resolve_external_model_root(link / "model-store", project_root=project, create=True)
    assert not (target / "model-store").exists()
