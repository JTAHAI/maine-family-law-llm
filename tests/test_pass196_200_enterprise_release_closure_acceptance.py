from __future__ import annotations

import base64
import hashlib
import json
import zipfile
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from legal.release.enterprise_ga_closure import (
    EnterpriseDecisionPacket,
    IncidentResponseProgram,
    OrganizationalSignoffGate,
    PackageSbomGate,
    ReleaseReproducibilityGate,
    REQUIRED_DECISION_EVIDENCE,
    REQUIRED_SIGNOFF_LANES,
    REQUIRED_VULNERABILITY_TOOLS,
    _signature_payload,
)


ROOT = Path(__file__).resolve().parents[1]


def _write(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2, sort_keys=True), encoding="utf-8")


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _package(path: Path) -> None:
    manifest = """<?xml version=\"1.0\" encoding=\"utf-8\"?>
<Package xmlns=\"http://schemas.microsoft.com/appx/manifest/foundation/windows10\">
  <Identity Name=\"Fictional.MaineFamilyLawLLM\" Publisher=\"CN=Fictional\" Version=\"8.0.0.0\" ProcessorArchitecture=\"x64\"/>
  <Properties><DisplayName>Fictional</DisplayName><PublisherDisplayName>Fictional</PublisherDisplayName><Logo>Assets\\StoreLogo.png</Logo></Properties>
  <Resources><Resource Language=\"en-us\"/></Resources>
  <Applications><Application Id=\"App\" Executable=\"MaineFamilyLawLLM.exe\" EntryPoint=\"Windows.FullTrustApplication\"/></Applications>
</Package>"""
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("AppxManifest.xml", manifest)
        archive.writestr("THIRD_PARTY_NOTICES.txt", "Fictional license notice")
        archive.writestr("Assets/StoreLogo.png", b"fictional-png")


def _signed(payload: dict, *, key: Ed25519PrivateKey, key_id: str = "external-release-key") -> tuple[dict, dict]:
    payload["signature"] = {"key_id": key_id, "signature": base64.b64encode(key.sign(_signature_payload(payload))).decode("ascii")}
    public = key.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    return payload, {"trusted_keys": {key_id: base64.b64encode(public).decode("ascii")}}


def _closure_bundle(root: Path, package: Path) -> tuple[dict, Ed25519PrivateKey]:
    gate = PackageSbomGate(project_root=ROOT)
    preliminary = gate.audit(package=package, evidence_root=root).as_dict()
    _write(
        root / "release_vulnerability_audit.json",
        {
            "schema_version": "release_vulnerability_audit_v1",
            "package_sha256": preliminary["package_sha256"],
            "source_sbom_sha256": preliminary["source_sbom_sha256"],
            "tools": [{"tool": tool, "status": "pass", "report_sha256": hashlib.sha256(tool.encode()).hexdigest()} for tool in REQUIRED_VULNERABILITY_TOOLS],
            "blocking_finding_count": 0,
        },
    )
    package_report = gate.audit(package=package, evidence_root=root).as_dict()
    assert package_report["status"] == "pass", package_report
    key = Ed25519PrivateKey.generate()
    runs = {
        "schema_version": "release_reproducibility_runs_v1",
        "runs": [
            {"run_id": "independent_build_one", "status": "pass", "package_sha256": package_report["package_sha256"], "payload_manifest_sha256": package_report["payload_manifest_sha256"], "source_sbom_sha256": package_report["source_sbom_sha256"], "toolchain_manifest_sha256": hashlib.sha256(b"toolchain").hexdigest()},
            {"run_id": "independent_build_two", "status": "pass", "package_sha256": package_report["package_sha256"], "payload_manifest_sha256": package_report["payload_manifest_sha256"], "source_sbom_sha256": package_report["source_sbom_sha256"], "toolchain_manifest_sha256": hashlib.sha256(b"toolchain").hexdigest()},
        ],
    }
    runs_path = root / "release_reproducibility_runs.json"; _write(runs_path, runs)
    repro, trust = _signed({"schema_version": "release_reproducibility_attestation_v1", "runs_sha256": _sha(runs_path), "package_sha256": package_report["package_sha256"]}, key=key)
    _write(root / "release_reproducibility_attestation.json", repro)
    _write(root / "release_reproducibility_trust.json", {"schema_version": "release_reproducibility_trust_v1", **trust})
    signoffs = {"schema_version": "organizational_signoff_bundle_v1", "approvals": [{"lane": lane, "decision": "approved", "authorization_evidence_sha256": hashlib.sha256(lane.encode()).hexdigest()} for lane in REQUIRED_SIGNOFF_LANES]}
    signoff_path = root / "organizational_signoff_bundle.json"; _write(signoff_path, signoffs)
    signoff_attestation, signoff_trust = _signed({"schema_version": "organizational_signoff_attestation_v1", "bundle_sha256": _sha(signoff_path)}, key=key)
    _write(root / "organizational_signoff_attestation.json", signoff_attestation)
    _write(root / "organizational_signoff_trust.json", {"schema_version": "organizational_signoff_trust_v1", **signoff_trust})
    decision = {"schema_version": "enterprise_ga_evidence_manifest_v1", "evidence": [{"category": category, "status": "pass", "external_attested": True, "sha256": hashlib.sha256(category.encode()).hexdigest()} for category in REQUIRED_DECISION_EVIDENCE]}
    decision_path = root / "enterprise_ga_evidence_manifest.json"; _write(decision_path, decision)
    decision_attestation, decision_trust = _signed({"schema_version": "enterprise_ga_evidence_attestation_v1", "manifest_sha256": _sha(decision_path)}, key=key)
    _write(root / "enterprise_ga_evidence_attestation.json", decision_attestation)
    _write(root / "enterprise_ga_evidence_trust.json", {"schema_version": "enterprise_ga_evidence_trust_v1", **decision_trust})
    return package_report, key


def _pin_trust(monkeypatch: pytest.MonkeyPatch, root: Path) -> None:
    for category in ("release_reproducibility", "organizational_signoff", "enterprise_ga_evidence"):
        monkeypatch.setenv(
            f"MFL_{category.upper()}_TRUST_SHA256",
            _sha(root / f"{category}_trust.json"),
        )


def test_pass196_197_exact_package_sbom_and_signed_reproducibility_contract(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    package = tmp_path / "Fictional_8.0.0.0_x64.msix"; _package(package)
    external = tmp_path / "external-release-evidence"; package_report, _key = _closure_bundle(external, package)
    _pin_trust(monkeypatch, external)
    assert package_report["license_status"] == "pass"
    assert package_report["vulnerability_status"] == "pass"
    assert set(package_report["sbom_artifacts"]) == {"exact-source-sbom.json", "exact-msix-sbom.json"}
    exact_msix = json.loads((external / "exact-msix-sbom.json").read_text(encoding="utf-8"))
    assert exact_msix["package_sha256"] == package_report["package_sha256"]
    assert exact_msix["license_notice_members"] == ["THIRD_PARTY_NOTICES.txt"]
    report = ReleaseReproducibilityGate(project_root=ROOT).verify(
        evidence_root=external, package_report=PackageSbomGate(project_root=ROOT).audit(package=package, evidence_root=external)
    ).as_dict()
    assert report["status"] == "pass", report
    assert report["independent_run_count"] == 2
    assert report["attestation_verified"] is True
    altered = json.loads((external / "release_reproducibility_runs.json").read_text(encoding="utf-8"))
    altered["runs"][1]["package_sha256"] = "0" * 64
    _write(external / "release_reproducibility_runs.json", altered)
    blocked = ReleaseReproducibilityGate(project_root=ROOT).verify(
        evidence_root=external, package_report=PackageSbomGate(project_root=ROOT).audit(package=package, evidence_root=external)
    ).as_dict()
    assert blocked["status"] == "blocked"
    assert "release_reproducibility_package_hash_mismatch" in blocked["blockers"]


def test_pass198_200_incident_signoffs_and_decision_remain_honest(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    package = tmp_path / "Fictional_8.0.0.0_x64.msix"; _package(package)
    external = tmp_path / "external-release-evidence"; _closure_bundle(external, package)
    _pin_trust(monkeypatch, external)
    tabletop = IncidentResponseProgram().tabletop("fictional_private_record_exposure")
    assert tabletop["status"] == "fictional_tabletop_completed_review_required"
    assert tabletop["operational_drill_verified"] is False
    signoffs = OrganizationalSignoffGate(project_root=ROOT).verify(evidence_root=external).as_dict()
    assert set(signoffs["approved_lanes"]) == set(REQUIRED_SIGNOFF_LANES)
    assert signoffs["attestation_verified"] is True
    assert signoffs["status"] == "blocked"
    assert "external_organizational_authority_validation_required" in signoffs["blockers"]
    decision = EnterpriseDecisionPacket(project_root=ROOT).assemble(evidence_root=external).as_dict()
    assert set(decision["evidence_categories_present"]) == set(REQUIRED_DECISION_EVIDENCE)
    assert decision["attestation_verified"] is True
    assert decision["candidate_identity_verified"] is False
    assert not decision["byte_verified_evidence_categories"]
    assert decision["store_ga_decision"] == "STORE_GA_BLOCKED"
    assert decision["enterprise_ga_decision"] == "ENTERPRISE_GA_BLOCKED"
    assert decision["ga_eligible"] is decision["ga_shipped"] is False


def _qualification_report(category, candidate, generated_at):
    from legal.evals.release_measurements import METRIC_TO_GOLD_DATASET
    from legal.production.release_gates import DEFAULT_RELEASE_THRESHOLDS
    from legal.release.enterprise_ga_closure import DECISION_CHECKS

    report = {
        "category": category, "candidate": candidate, "status": "pass", "synthetic": False,
        "generated_at": generated_at, "blockers": [],
        "runtime_sha256": "2" * 64, "authority_build_sha256": "3" * 64,
        "checks": {name: True for name in DECISION_CHECKS[category]},
    }
    if category == "full_regression":
        report.update(passed=5, collected=6, skipped=1, skip_reasons=["alternate platform"],
                      failed_or_error=0, timeouts=0, retries=0, deselections=0)
    if category == "attorney_evaluation":
        floors = json.loads((ROOT / "configs/maine_gold_eval_pack_policy.json").read_text())["required_gold_dataset_minimums"]
        report["datasets"] = {
            name: {"reviewed_rows": count, "independently_adjudicated": True,
                   "sha256": hashlib.sha256(name.encode()).hexdigest()}
            for name, count in floors.items()
        }
        report["metrics"] = {
            name: {"value": rule["target"], "sample_size": rule["minimum_sample_size"],
                   "source_sha256": hashlib.sha256(METRIC_TO_GOLD_DATASET.get(name, name).encode()).hexdigest(),
                   "execution_sha256": "e" * 64, "attorney_reviewed": rule["requires_attorney_review"],
                   "basis": "measured_external"}
            for name, rule in DEFAULT_RELEASE_THRESHOLDS.items()
        }
    return report


def test_candidate_bound_release_evidence_requires_actual_current_matching_bytes(tmp_path, monkeypatch):
    root = tmp_path / "external-release-evidence"
    candidate = {"git_sha": "a" * 40, "version": "9.0.1", "package_sha256": "b" * 64}
    key = Ed25519PrivateKey.generate()
    service = EnterpriseDecisionPacket(project_root=ROOT)
    for field, value in candidate.items():
        monkeypatch.setenv(f"MFL_GA_CANDIDATE_{field.upper()}", value)

    def seal(*, invalid=None, change=None):
        rows = []
        for category in REQUIRED_DECISION_EVIDENCE:
            path = root / "decision-evidence" / f"{category}.json"
            field, value = invalid or (None, None)
            document = {
                "schema_version": "enterprise_ga_evidence_envelope_v1",
                "category": category, "candidate": candidate, "synthetic": False,
                "status": "pass", "generated_at": datetime.now(UTC).isoformat(),
            }
            if field and category == "live_authority":
                document[field] = value
            evidence = _qualification_report(category, candidate, document["generated_at"])
            if change and category == change[0]:
                change[1](evidence)
            result_file = root / "decision-evidence" / f"{category}.report.json"
            _write(result_file, evidence)
            document["report_sha256"] = _sha(result_file)
            _write(path, document)
            rows.append({"category": category, "status": "pass", "external_attested": True, "sha256": _sha(path)})
        manifest = root / "enterprise_ga_evidence_manifest.json"
        _write(manifest, {"schema_version": "enterprise_ga_evidence_manifest_v2", "candidate": candidate, "evidence": rows})
        attestation, trust = _signed({
            "schema_version": "enterprise_ga_evidence_attestation_v1", "manifest_sha256": _sha(manifest),
        }, key=key)
        _write(root / "enterprise_ga_evidence_attestation.json", attestation)
        trust_path = root / "enterprise_ga_evidence_trust.json"
        _write(trust_path, {"schema_version": "enterprise_ga_evidence_trust_v1", **trust})
        monkeypatch.setenv("MFL_ENTERPRISE_GA_EVIDENCE_TRUST_SHA256", _sha(trust_path))

    approving_key = Ed25519PrivateKey.generate()

    def authorize(*, signer=approving_key, **overrides):
        now = datetime.now(UTC)
        approval, trust = _signed({
            "schema_version": "enterprise_ga_release_authorization_v1",
            "candidate": candidate, "manifest_sha256": _sha(root / "enterprise_ga_evidence_manifest.json"),
            "axes": ["store", "enterprise"], "decision": "approve_ga_eligibility",
            "implementation_complete": True, "qualification_complete": True, "synthetic": False,
            "issued_at": now.isoformat(), "expires_at": (now + timedelta(days=7)).isoformat(),
            **overrides,
        }, key=signer)
        _write(root / "enterprise_ga_release_authorization.json", approval)
        trust_path = root / "enterprise_ga_release_authority_trust.json"
        _write(trust_path, {"schema_version": "enterprise_ga_release_authority_trust_v1", **trust})
        monkeypatch.setenv("MFL_ENTERPRISE_GA_RELEASE_AUTHORITY_TRUST_SHA256", _sha(trust_path))

    seal()
    result = service.assemble(evidence_root=root).as_dict()
    assert result["candidate_identity_verified"] and result["attestation_verified"]
    assert set(result["byte_verified_evidence_categories"]) == set(REQUIRED_DECISION_EVIDENCE)
    assert result["ga_eligible"] is result["ga_shipped"] is False
    authorize(signer=key)
    assert "enterprise_ga_release_authority_not_independent" in service.assemble(evidence_root=root).blockers
    authorize(expires_at=(datetime.now(UTC) - timedelta(days=1)).isoformat())
    assert "enterprise_ga_release_authorization_date_invalid" in service.assemble(evidence_root=root).blockers
    authorize()
    approved = service.assemble(evidence_root=root).as_dict()
    assert approved["status"] == "eligible"
    assert approved["ga_eligible"] and approved["release_authorization_verified"]
    assert approved["verified_stages"]["LEGAL_QUALITY_VERIFIED"]
    assert approved["verified_stages"]["GA_SHIPPED"] is False
    assert approved["ga_shipped"] is False
    # An authentic envelope alone cannot replace the measured report.
    original = root / "decision-evidence" / "full_regression.report.json"
    _write(original, {"status": "pass"})
    damaged = service.assemble(evidence_root=root).as_dict()
    assert not damaged["ga_eligible"]
    assert not damaged["verified_stages"]["SOURCE_VERIFIED"]
    assert "enterprise_ga_report_unverified:full_regression" in damaged["blockers"]
    for name, change in (
        ("full_regression", lambda row: row.update(retries=1)),
        ("wack", lambda row: row.update(runtime_sha256="f" * 64)),
        ("retrieval_index", lambda row: row.update(authority_build_sha256="4" * 64)),
        ("full_regression", lambda row: row.update(passed=3)),
        ("offline_network", lambda row: row["checks"].update(all_transports=False)),
        ("installed_lifecycle", lambda row: row["checks"].update(registration=False)),
        ("attorney_evaluation", lambda row: row["metrics"]["citation_support"].update(value=0.94)),
        ("attorney_evaluation", lambda row: row["metrics"]["citation_support"].update(sample_size=True)),
        ("attorney_evaluation", lambda row: row["metrics"]["filing_gate_false_pass_rate"].update(value=0.01)),
        ("attorney_evaluation", lambda row: row["datasets"]["maine_rule_52_gap_gold.jsonl"].update(reviewed_rows=99)),
    ):
        seal(change=(name, change))
        authorize()
        refused = service.assemble(evidence_root=root).as_dict()
        assert not refused["ga_eligible"]
        assert f"enterprise_ga_report_unverified:{name}" in refused["blockers"]
    seal()
    authorize()
    monkeypatch.setenv("MFL_ENTERPRISE_GA_RELEASE_AUTHORITY_TRUST_SHA256", "0" * 64)
    assert not service.assemble(evidence_root=root).as_dict()["ga_eligible"]
    authorize()
    (root / "decision-evidence" / "live_authority.json").write_text("{}", encoding="utf-8")
    assert "enterprise_ga_evidence_bytes_unverified:live_authority" in service.assemble(evidence_root=root).blockers
    seal(invalid=("synthetic", True))
    assert "enterprise_ga_evidence_envelope_mismatch:live_authority" in service.assemble(evidence_root=root).blockers
    seal(invalid=("generated_at", (datetime.now(UTC) - timedelta(days=91)).isoformat()))
    assert "enterprise_ga_evidence_date_invalid:live_authority" in service.assemble(evidence_root=root).blockers
    seal()
    assert "enterprise_ga_release_authorization_candidate_mismatch" in service.assemble(evidence_root=root).blockers
    monkeypatch.setenv("MFL_GA_CANDIDATE_GIT_SHA", "c" * 40)
    mismatched = service.assemble(evidence_root=root)
    assert "enterprise_ga_candidate_identity_mismatch" in mismatched.blockers
    assert not mismatched.candidate_identity_verified and not mismatched.byte_verified_evidence_categories


def test_missing_external_root_lists_unverified_stages_and_categories():
    decision = EnterpriseDecisionPacket(project_root=ROOT).assemble(evidence_root=None).as_dict()
    assert not any(decision["verified_stages"].values())
    assert set(REQUIRED_DECISION_EVIDENCE) == set(decision["missing_verified_categories"])
    assert {"attorney_sandbox", "frozen_runtime", "installed_lifecycle", "wack", "retrieval_index",
            "authority_generation", "offline_network", "full_regression"} <= set(REQUIRED_DECISION_EVIDENCE)


def test_evidence_suppliers_cannot_supply_their_own_trust_anchor(tmp_path, monkeypatch):
    package = tmp_path / "Fictional_8.0.0.0_x64.msix"
    _package(package)
    external = tmp_path / "external-release-evidence"
    _closure_bundle(external, package)
    for category in ("release_reproducibility", "organizational_signoff", "enterprise_ga_evidence"):
        monkeypatch.delenv(f"MFL_{category.upper()}_TRUST_SHA256", raising=False)
    sbom = PackageSbomGate(project_root=ROOT).audit(package=package, evidence_root=external)
    reports = [
        ReleaseReproducibilityGate(project_root=ROOT).verify(evidence_root=external, package_report=sbom),
        OrganizationalSignoffGate(project_root=ROOT).verify(evidence_root=external),
        EnterpriseDecisionPacket(project_root=ROOT).assemble(evidence_root=external),
    ]
    for report in reports:
        assert report.attestation_verified is False
        assert report.status == "blocked"
        assert any(item.endswith("_trust_pin_required") for item in report.blockers)

    _pin_trust(monkeypatch, external)
    # A new, internally consistent but untrusted replacement bundle is refused.
    _closure_bundle(external, package)
    report = EnterpriseDecisionPacket(project_root=ROOT).assemble(evidence_root=external)
    assert report.attestation_verified is False
    assert "enterprise_ga_evidence_trust_pin_mismatch" in report.blockers


def test_pass196_200_production_routes_protect_tenant_and_redact_paths(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient

    from app.api.contracts import EndpointInventory
    from app.api.production import app

    package = tmp_path / "Fictional_8.0.0.0_x64.msix"; _package(package)
    external = tmp_path / "external-release-evidence"; _closure_bundle(external, package)
    _pin_trust(monkeypatch, external)
    monkeypatch.setenv("MFL_RELEASE_CLOSURE_MSIX_PATH", str(package))
    monkeypatch.setenv("MFL_RELEASE_CLOSURE_EVIDENCE_ROOT", str(external))
    client = TestClient(app)
    assert client.get("/api/release-provenance/status", headers={"X-User-Role": "reviewer"}).status_code == 403
    headers = {"X-User-Role": "reviewer", "X-Tenant-Id": "fictional_tenant"}
    provenance = client.post("/api/release-provenance/audit", headers=headers)
    assert provenance.status_code == 200
    assert provenance.json()["status"] == "pass", provenance.json()
    repro = client.post("/api/release-reproducibility/verify", headers=headers)
    assert repro.status_code == 200 and repro.json()["status"] == "pass", repro.json()
    tabletop = client.post("/api/incident-response/tabletop", headers=headers, json={"scenario_id": "fictional_malicious_document"})
    assert tabletop.status_code == 200 and tabletop.json()["status"] == "fictional_tabletop_completed_review_required"
    decision = client.post("/api/enterprise-ga-decision/assemble", headers=headers)
    assert decision.status_code == 200 and decision.json()["enterprise_ga_decision"] == "ENTERPRISE_GA_BLOCKED"
    assert str(tmp_path) not in json.dumps({"provenance": provenance.json(), "repro": repro.json(), "decision": decision.json()})
    registered = {(method, str(route.path)) for route in app.routes for method in (getattr(route, "methods", None) or set()) if method not in {"HEAD", "OPTIONS"}}
    assert EndpointInventory().compare_to_registered(registered, surface="production")["status"] == "pass"
    for relative in ("src/maine_family_law_llm/ui/workbench.js", "maine_family_law_llm/ui/workbench.js"):
        text = (ROOT / relative).read_text(encoding="utf-8")
        assert "enterprise-release-closure-control" in text
        assert "/api/enterprise-ga-decision/assemble" in text
