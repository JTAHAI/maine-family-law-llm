"""Current release identity advances without enabling failed specialist candidates."""

import json
from pathlib import Path

from maine_family_law_llm.version import BUILD_NUMBER, PACKAGE_VERSION, VERSION

ROOT = Path(__file__).resolve().parents[1]


def test_current_scope_versions_and_specialist_exclusion():
    scope = json.loads((ROOT / "configs/v1000_release_scope.json").read_text())
    previous = json.loads((ROOT / "configs/v903_release_scope.json").read_text())
    truth = json.loads((ROOT / "configs/release_feature_truth.json").read_text())
    identity = json.loads((ROOT / "store/msix/identity.example.json").read_text())
    assert VERSION == scope["release"] == truth["release"]["product_version"] == "10.0.0"
    assert PACKAGE_VERSION == scope["package_version"] == identity["package_version"] == "10.0.0.0"
    assert BUILD_NUMBER == 60
    assert scope["release_type"] == "major" and scope["feature_tier"] == "full"
    assert scope["review_required"] and not scope["store_certification_claimed"]
    assert tuple(map(int, PACKAGE_VERSION.split("."))) > tuple(map(int, previous["package_version"].split(".")))
    assert truth["release"]["release_scope"] == "configs/v1000_release_scope.json"
    assert scope["new_bundled_legal_model_ids"] == []
    assert scope["new_public_feature_ids"] == []
    assert scope["previous_maintenance_scope_reference"] == "configs/v903_release_scope.json"
    assert scope["hardened_workflows"] == previous["hardened_workflows"]
    assert scope["model_import_requires_production_admission"] is True
    assert scope["storage_schema_change"] is False
    assert scope["automatic_downloads"] is False
    assert identity["identity_name"] == "TAHAIWebServices.MaineFamilyLawLLM"
    assert identity["publisher"] == "CN=D75EE668-B409-45ED-87E5-E37AA5FE3868"
    assert (ROOT / "src/maine_family_law_llm/version.py").read_bytes() == (
        ROOT / "maine_family_law_llm/version.py"
    ).read_bytes()
