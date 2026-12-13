from __future__ import annotations

import json
import hashlib
import zipfile

import pytest
from pathlib import Path


def test_profile_isolation_does_not_inherit_developer_assets(tmp_path, monkeypatch):
    from maine_family_law_llm.install_lifecycle_qualification import _profile_environment
    keys = ("MFL_RUNTIME_ROOT", "MFL_CASE_LIBRARY_PATH", "MFL_DOCLING_ARTIFACTS_PATH", "PYTHONPATH",
            "MAINE_MATTER_STORE_KEY", "MAINE_FAST_INTERCHANGE_WORKER_TOKEN", "MFL_PROJECT_ROOT")
    for key in keys:
        monkeypatch.setenv(key, "not-a-qualification-input")
    env = _profile_environment(tmp_path)
    assert not set(keys).intersection(env)
    assert env["TMPDIR"] == env["LOCALAPPDATA"] == str(tmp_path)


def test_installed_probe_requires_isolation_registration_and_exact_assets(tmp_path, monkeypatch):
    from maine_family_law_llm import installed_runtime as runtime
    from maine_family_law_llm.version import APP_EXECUTABLE_NAME, PACKAGE_VERSION

    root = tmp_path / "installed"
    root.mkdir()
    bundle = tmp_path / "fictional.msix"
    with zipfile.ZipFile(bundle, "w") as archive:
        manifest = root / "AppxManifest.xml"
        manifest.write_text(f'<Package><Identity Name="{runtime.DEFAULT_PACKAGE_NAME}" '
                            f'Version="{PACKAGE_VERSION}" ProcessorArchitecture="x64" Publisher="CN=Fictional"/></Package>')
        archive.write(manifest, manifest.name)
        for file in [APP_EXECUTABLE_NAME, "store/data.dat"]:
            target = root / file
            target.parent.mkdir(exist_ok=True)
            target.write_bytes(b"fixture")
            archive.write(target, file)
    digest = hashlib.sha256(bundle.read_bytes()).hexdigest()
    resolution = runtime.InstalledRuntimeResolution(
        runtime.DEFAULT_PACKAGE_NAME, "fixture", str(root), PACKAGE_VERSION,
        str(root / APP_EXECUTABLE_NAME), "appx_package", True)
    monkeypatch.setattr(runtime, "resolve_installed_runtime_executable", lambda: resolution)
    monkeypatch.setattr(runtime, "query_package_registration", lambda: {
        "PackageFullName": "fixture", "Publisher": "CN=Fictional", "Version": PACKAGE_VERSION,
        "InstallLocation": str(root), "SignatureKind": "Developer"})
    with pytest.raises(ValueError, match="isolated"):
        runtime.require_installed_candidate(bundle, digest, isolated=False)
    with pytest.raises(ValueError, match="digest"):
        runtime.require_installed_candidate(bundle, "0" * 64, isolated=True)
    assert runtime.require_installed_candidate(bundle, digest, isolated=True) == resolution
    assert resolution.as_dict()["source"] == "appx_package"
    (root / "store/data.dat").write_bytes(b"changed")
    with pytest.raises(ValueError, match="payload"):
        runtime.require_installed_candidate(bundle, digest, isolated=True)
    monkeypatch.setattr(runtime, "resolve_installed_runtime_executable", lambda: None)
    with pytest.raises(ValueError, match="registration"):
        runtime.require_installed_candidate(bundle, digest, isolated=True)

from maine_family_law_llm.install_lifecycle_qualification import (
    _build_prior_profile_fixtures,
    _inventory_fixture,
    _migrate_synthetic_profile,
    _tree_manifest,
    write_json,
)


def test_inventory_fixture_and_tree_manifest_detect_generated_files(tmp_path: Path) -> None:
    case_root = tmp_path / "case"
    case_root.mkdir()
    (case_root / "one.pdf").write_bytes(b"%PDF-1.4 synthetic")
    (case_root / "one.docx").write_bytes(b"PK\x03\x04 synthetic")
    (case_root / "nested").mkdir()
    (case_root / "nested" / "image.png").write_bytes(b"\x89PNG synthetic")

    inventory = _inventory_fixture(case_root)
    manifest = _tree_manifest(case_root)

    assert inventory["pdf_count"] == 1
    assert inventory["docx_count"] == 1
    assert inventory["image_count"] == 1
    assert inventory["file_count"] == 3
    assert manifest["file_count"] == 3
    assert len(manifest["manifest_sha256"]) == 64


def test_migration_helper_preserves_matter_identity_and_records_rollback(tmp_path: Path) -> None:
    case_root = tmp_path / "case"
    case_root.mkdir()
    (case_root / "matter.txt").write_text("synthetic matter", encoding="utf-8")
    localappdata = tmp_path / "localappdata"
    prior = _build_prior_profile_fixtures(case_root, localappdata)
    migrated = _migrate_synthetic_profile(
        prior,
        package_version="6.0.4.0",
        package_sha256="a" * 64,
        package_path=r"C:\\Program Files\\WindowsApps\\MaineFamilyLawLLM.exe",
    )

    assert migrated["schema_version"] == "6.0.4.0"
    assert migrated["migration_passed"] is True
    assert migrated["migrated_fields"]["preserved_matter_id"] == case_root.name
    assert migrated["rollback_preparation"]["rollback_ready"] is True


def test_v700_migration_preserves_v604_profile_and_rollback_metadata(tmp_path: Path) -> None:
    prior = {
        "schema_version": "6.0.4.0",
        "package_sha256": "6" * 64,
        "matter_id": "fictional-v604-matter",
        "settings": {"local_only": True, "authority_root": "external"},
        "drafts": ["draft-1"],
        "revision_history": ["revision-1"],
        "sidecars": {"slice_21_31": "preserved_hidden"},
    }
    migrated = _migrate_synthetic_profile(
        prior,
        package_version="7.0.0.0",
        package_sha256="7" * 64,
        package_path=r"C:\Program Files\WindowsApps\MaineFamilyLawLLM.exe",
    )

    assert migrated["schema_version"] == "7.0.0.0"
    assert migrated["matter_id"] == prior["matter_id"]
    assert migrated["drafts"] == prior["drafts"]
    assert migrated["revision_history"] == prior["revision_history"]
    assert migrated["sidecars"] == prior["sidecars"]
    assert migrated["settings"]["local_only"] is True
    assert migrated["rollback_preparation"]["rollback_package_version"] == "6.0.4.0"
    assert migrated["rollback_preparation"]["rollback_package_sha256"] == "6" * 64


def test_write_json_roundtrips_evidence(tmp_path: Path) -> None:
    evidence = tmp_path / "evidence.json"
    payload = {"status": "pass", "sha256": "b" * 64}
    write_json(evidence, payload)
    assert json.loads(evidence.read_text(encoding="utf-8")) == payload
