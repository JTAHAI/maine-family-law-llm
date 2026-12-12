"""Shared client for tests driving the non-certifying local workbench session."""

import hashlib
import secrets

from fastapi.testclient import TestClient


def working_client(api_module, *, gateway=None):
    client = TestClient(gateway if gateway is not None else api_module.app)
    assert client.get("/workbench").status_code == 200
    root = api_module.active_case_root()
    client.headers.update({
        "X-User-Role": "reviewer", "X-Tenant-Id": "local-desktop",
        "X-MFLL-Client-Session": secrets.token_hex(16),
        "X-MFLL-Matter-Id": hashlib.sha256(str(root.resolve()).encode()).hexdigest()[:16] if root else "",
    })
    return client
