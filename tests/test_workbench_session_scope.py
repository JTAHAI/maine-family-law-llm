from fastapi.testclient import TestClient
from maine_family_law_llm import api
from test_workbench_client import working_client


def test_local_working_grant_is_scoped_and_cannot_assert_other_roles(monkeypatch, tmp_path):
    monkeypatch.setattr(api, "active_case_root", lambda: tmp_path)
    monkeypatch.setattr(api, "load_case_search_records", lambda _: [])
    client = working_client(api)
    assert client.get("/api/timeline").status_code == 200
    assert TestClient(api.app).get("/api/timeline", headers=client.headers).status_code == 403
    for header in ({"X-User-Role": "admin"}, {"X-Tenant-Id": "different"}):
        assert client.get("/api/timeline", headers=header).status_code == 403
    assert client.get("/api/matters/other/command-center").status_code == 404
    assert client.get("/api/timeline", headers={"X-MFLL-Matter-Id": "other"}).status_code == 404
    monkeypatch.setattr(api, "active_case_root", lambda: tmp_path / "other")
    assert client.get("/api/forms/session?document_id=one").status_code == 404
    assert client.get("/api/evidence-packets/no-such-packet/download").status_code == 404
    assert not (tmp_path / "other").exists()
