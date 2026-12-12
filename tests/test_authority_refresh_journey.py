"""Controlled acquisition through the actual immutable authority services, no live input."""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest

from legal.authority_store import ParsedAuthorityStoreBuilder
from legal.authority_store.authority_layer import ParsedAuthorityIndexBuilder
from legal.connectors.base import RetrievedSource, SourceTarget
from legal.connectors.ingest_pipeline import OfficialAuthorityIngestor
from legal.production import AuthorityProductPublisher, AuthorityProductVerifier, SourceUpdateEngine
from legal.retrieval.index_builder import RetrievalIndexBuilder

ROOT = Path(__file__).resolve().parents[1]
TARGET = SourceTarget(
    "fixture-section", "statute_section", "maine",
    "https://legislature.maine.gov/statutes/19-a/title19-Asec1653.html", "maine_revisor_section",
)


class FictionalFetcher:
    def __init__(self, marker="BLUE"):
        self.marker = marker

    def fetch(self, target):
        html = (
            "<html><body><h1>Title 19-A</h1><h2>§1653. Fictional review</h2>"
            f"<p>1. This is a fictitious {self.marker} reference, not law.</p>"
            "<p>Data for this page extracted on 10/20/2025 14:32:56.</p></body></html>"
        )
        return RetrievedSource(target=target, content=html.encode(), content_type="text/html",
                               status_code=200, final_url=target.url, fetch_metadata={"fixture_mode": True})


def test_controlled_refresh_research_staleness_and_rollback(tmp_path, monkeypatch):
    from app.services.authority_library_service import AuthorityLibraryService
    from app.services.authority_product_service import AuthorityProductService

    repo = tmp_path / "synthetic-repo"
    repo.mkdir()
    monkeypatch.chdir(repo)
    root = tmp_path / "fixture"
    monkeypatch.setenv("MAINE_FAMILY_LAW_DATA_ROOT", str(root))
    monkeypatch.setenv("MFL_AUTHORITY_DATA_ROOT", str(root))
    library = AuthorityLibraryService(data_root=root, repo_root=repo)
    product = AuthorityProductService(data_root=root)
    ingestor = OfficialAuthorityIngestor(fetcher=FictionalFetcher(), snapshot_base_dir=root / "official_authority_store")

    def stage(marker):
        ingestor.fetcher.marker = marker
        items = ingestor.ingest_all([TARGET], continue_on_error=False)
        assert items[0].parser_audit.status == "parsed"
        ingestor.write_manifest(items)
        assert SourceUpdateEngine(data_root=root).run().status == "pass"
        assert ParsedAuthorityStoreBuilder(data_root=root).build().status == "pass"
        ParsedAuthorityIndexBuilder(data_root=root).build(write=True)
        RetrievalIndexBuilder(data_root=root, repo_root=repo).build()
        report = AuthorityProductPublisher(data_root=root, repo_root=repo).publish(activate=False)
        assert report.status == "pass", report.as_dict()
        assert AuthorityProductVerifier(data_root=root, repo_root=repo).verify(build_id=report.build_id).status == "pass"
        return report.build_id

    first = stage("BLUE")
    assert library.activate_build(first)["status"] == "pass"
    citation = "19-A M.R.S. § 1653"
    resolution = product.resolve_citations(citation)
    assert resolution["build_id"] == first
    assert resolution["resolutions"][0]["source_id"] == "statute-19-a-1653"
    source_id = resolution["resolutions"][0]["source_id"]
    source = product.authority_gap_source(source_id, build_id=first)
    assert source["source_card"]["source_id"] == source_id
    assert source["source_span_preview"] == source["source_text"]
    assert "BLUE" in source["source_span_preview"] and source["review_required"]
    research = product.search(citation)
    assert research["status"] == "pass" and research["review_required"]
    assert research["build_id"] == first and research["retrieved_sources"]
    from app.api.production import app
    from fastapi.testclient import TestClient

    # Use the synthetic checkout identity; retain the real external-root check.
    from maine_family_law_llm import api
    monkeypatch.setattr(api, "AuthorityLibraryService", lambda: library)
    monkeypatch.setattr("app.api.routes.authority.AuthorityLibraryService", lambda: library)
    monkeypatch.setattr("app.api.routes.sources.AuthorityLibraryService", lambda: library)
    client = TestClient(app)
    start = source["source_text"].index("BLUE")
    params = {"build_id": first, "start_offset": start, "end_offset": start + 4}
    preview = f"/inspect-source/{source_id}"
    inventory = f"/api/authority/sources/{source_id}"
    assert client.get(preview, params=params).json()["source_span_preview"] == "BLUE"
    assert client.get(preview, params={"start_offset": start}).status_code == 422
    detail = client.get(inventory + "/span", params=params)
    assert detail.status_code == 200 and detail.json().get("preview") == "BLUE", detail.text[:200]
    second = stage("GOLD")
    assert second != first and product.status()["build_id"] == first
    assert library.activate_build(second)["previous_build_id"] == first
    for endpoint in (preview, inventory, inventory + "/span"):
        rejected = client.get(endpoint, params=params)
        assert rejected.status_code == 409 and "GOLD" not in rejected.text
    stale = product.authority_gap_source(source_id, build_id=research["build_id"])
    assert stale["status"] == "blocked" and stale["blockers"] == ["authority_gap_build_changed"]
    assert "GOLD" in product.authority_gap_source(source_id, build_id=second)["source_span_preview"]
    assert library.activate_build(first, operation="rollback")["previous_build_id"] == second
    assert product.authority_gap_source(source_id, build_id=first) == source
    assert client.get(preview, params=params).json()["source_span_preview"] == "BLUE"
    client.close()


def test_staged_data_and_immutable_metadata_are_verified(tmp_path):
    ingestor = OfficialAuthorityIngestor(fetcher=FictionalFetcher(), snapshot_base_dir=tmp_path)
    initial = ingestor.ingest_all([TARGET], continue_on_error=False)
    manifest = ingestor.write_manifest(initial)
    latest = Path(initial[0].snapshot_path).parents[1] / "latest.json"
    prior = (manifest.read_bytes(), latest.read_bytes())
    ingestor.fetcher.marker = "GOLD"
    staged = ingestor.ingest_all([TARGET], continue_on_error=False)
    metadata = Path(staged[0].snapshot_path).with_suffix(".json")
    payload = json.loads(metadata.read_bytes())
    payload["sha256"] = "0" * 64
    metadata.write_text(json.dumps(payload))
    with pytest.raises(ValueError, match="metadata_mismatch"):
        ingestor.write_manifest(staged)
    with pytest.raises(ValueError, match="metadata_mismatch"):
        ingestor.ingest_target(TARGET)
    assert (manifest.read_bytes(), latest.read_bytes()) == prior


def test_cli_reuse_force_append_and_aborted_refresh(tmp_path, monkeypatch, capsys):
    script = ROOT / "scripts" / "ingest-maine-authority.py"
    spec = importlib.util.spec_from_file_location("fixture_ingestion", script)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module.ROOT = tmp_path / "synthetic-repo"
    fixture = module.ROOT / "data" / "fixtures" / "mrs-title-19a-domestic-relations.html"
    fixture.parent.mkdir(parents=True)
    fixture.write_bytes(FictionalFetcher().fetch(TARGET).content)
    module._FIXTURE_BY_SOURCE_CLASS["statute_section"] = fixture.name
    catalog = tmp_path / "targets.json"
    data = tmp_path / "controlled-authority"
    manifest = data / "official_authority_store" / "source_manifest.json"

    def run(*args, expected=0):
        monkeypatch.setattr("sys.argv", [
            str(script), "--data-root", str(data), "--target-catalog", str(catalog), "--fixture-mode", *args
        ])
        assert module.main() == expected
        return json.loads(capsys.readouterr().out)

    first = vars(TARGET)
    second = dict(first, target_id="other", url=TARGET.url.replace("1653", "1654"))
    catalog.write_text(json.dumps([first]))
    initial = run()
    assert initial["ingested_count"] == 1 and initial["reused_count"] == 0
    before = manifest.read_bytes()
    fixture.write_bytes(FictionalFetcher("GOLD").fetch(TARGET).content)
    cached = run()
    assert cached["reused_count"] == 1 and cached["ingested_count"] == 0 and not cached["manifest_changed"]
    assert manifest.read_bytes() == before
    forced = run("--force-refresh")
    assert forced["ingested_count"] == 1 and forced["manifest_changed"]
    assert forced["sources"][0]["hash"] != initial["sources"][0]["hash"]
    catalog.write_text(json.dumps([second]))
    assert run("--append-existing-manifest")["manifest_record_count"] == 2
    current = manifest.read_bytes()
    newest = Path(forced["sources"][0]["snapshot_path"]).parents[1] / "latest.json"
    pointer = newest.read_bytes()
    catalog.write_text(json.dumps([first, dict(second, source_class="unmapped_fixture")]))
    fixture.write_bytes(FictionalFetcher("RED").fetch(TARGET).content)
    failed = run("--force-refresh", expected=2)
    assert failed["failed_count"] == 1 and not failed["manifest_changed"]
    assert manifest.read_bytes() == current and newest.read_bytes() == pointer
    assert run("--max-targets", "0", expected=2)["manifest_changed"] is False
    assert manifest.read_bytes() == current


@pytest.mark.parametrize("bad_pointer", [[], {"sha256": "invalid"}, "wrong type"])
def test_malformed_prior_pointer_does_not_advance(tmp_path, bad_pointer):
    ingestor = OfficialAuthorityIngestor(fetcher=FictionalFetcher(), snapshot_base_dir=tmp_path)
    initial = ingestor.ingest_target(TARGET)
    latest = Path(initial.snapshot_path).parents[1] / "latest.json"
    bad = json.dumps(bad_pointer).encode()
    latest.write_bytes(bad)
    ingestor.fetcher.marker = "GOLD"
    with pytest.raises(ValueError):
        ingestor.ingest_target(TARGET)
    assert latest.read_bytes() == bad


def test_failed_product_verification_never_replaces_active_generation(tmp_path, monkeypatch):
    from app.services.authority_library_service import AuthorityLibraryService

    repo = tmp_path / "synthetic-repo"
    repo.mkdir()
    monkeypatch.chdir(repo)
    root = tmp_path / "fixture"
    store = root / "official_authority_store"
    manifest = store / "source_manifest.json"
    store.mkdir(parents=True)
    prior = b'[{"source_id":"prior-untouched"}]'
    manifest.write_bytes(prior)
    service = AuthorityLibraryService(data_root=root, repo_root=repo)
    monkeypatch.setattr("app.services.authority_library_service.load_official_source_targets", lambda: [TARGET])
    monkeypatch.setattr(service, "_build_fetcher", lambda *args, **kwargs: FictionalFetcher())

    def interrupt(_self, **kwargs):
        raise OSError("controlled interruption")

    monkeypatch.setattr(SourceUpdateEngine, "run", interrupt)
    job_id = service.update(fixture_mode=True)["job_id"]
    import time

    deadline = time.monotonic() + 15
    job = service.get_job(job_id)
    while not job.finished_at and time.monotonic() < deadline:
        time.sleep(0.01)
    assert job.status == "failed" and "controlled interruption" in job.message
    assert manifest.read_bytes() == prior
    assert not (root / "authority_product" / "ACTIVE_BUILD.json").exists()
