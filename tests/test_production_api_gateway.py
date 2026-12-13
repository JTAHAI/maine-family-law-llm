from __future__ import annotations

from pathlib import Path
from shutil import copyfile

from fastapi.testclient import TestClient

from app.api.production import app, capability_inventory


def test_production_inventory_is_route_derived_and_truthful() -> None:
    inventory = capability_inventory()
    assert inventory["production_entrypoint"] == "app.api.production:app"
    assert inventory["production_route_count"] > inventory["local_route_count"]
    assert inventory["enterprise_only_route_count"] > 100
    assert inventory["ui"]["shadow_tsx_is_production"] is False


def test_gateway_preserves_local_ui_and_chat_routes() -> None:
    client = TestClient(app)
    home = client.get("/")
    assert home.status_code == 200
    assert "Maine" in home.text

    capabilities = client.get("/api/runtime/capabilities")
    assert capabilities.status_code == 200
    assert capabilities.json()["production_route_count"] > 300


def test_gateway_exposes_enterprise_only_routes_with_enterprise_security() -> None:
    client = TestClient(app)
    denied = client.get("/api/hardware/profile")
    assert denied.status_code == 403

    admitted = client.get(
        "/api/hardware/profile",
        headers={"X-User-Role": "admin", "X-Tenant-Id": "local-desktop"},
    )
    assert admitted.status_code == 200
    assert "X-MFLL-Audit-Event-Id" in admitted.headers


def test_merged_openapi_contains_local_and_enterprise_paths() -> None:
    paths = app.openapi()["paths"]
    assert "/api/chat" in paths
    assert "/api/hardware/profile" in paths
    assert "/api/evals/queue/build" in paths


def test_hardware_inventory_keeps_invalid_model_store_unused(monkeypatch, tmp_path) -> None:
    project = tmp_path / "product"
    configs = project / "configs"
    configs.mkdir(parents=True)
    source = Path(__file__).resolve().parents[1]
    copyfile(source / "configs" / "maine_model_roles.json", configs / "maine_model_roles.json")
    store = project / "private-model-store"
    monkeypatch.setenv("MFL_PROJECT_ROOT", str(project))
    monkeypatch.setenv("MFL_MODEL_STORE_ROOT", str(store))
    client = TestClient(app)
    headers = {"X-User-Role": "admin", "X-Tenant-Id": "local-desktop"}

    inventory = client.get("/api/hardware/profile", headers=headers)
    assert inventory.status_code == 200
    assert inventory.json()["logical_cpu_count"] >= 1
    registry = client.get("/api/models", headers=headers)
    assert registry.status_code == 503
    assert registry.json()["detail"] == {
        "error": "model_control_unavailable", "review_required": True,
    }
    assert not store.exists()
