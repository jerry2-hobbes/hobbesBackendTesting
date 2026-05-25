from fastapi import FastAPI
from fastapi.testclient import TestClient

from demo.router import router


def test_demo_asset_route_serves_bundled_asset():
    app = FastAPI()
    app.include_router(router)
    client = TestClient(app)

    response = client.get("/api/demo/assets/security/soc2-security-packet.md")

    assert response.status_code == 200
    assert "Ramp Security and Compliance Packet" in response.text


def test_demo_asset_route_blocks_path_traversal():
    app = FastAPI()
    app.include_router(router)
    client = TestClient(app)

    response = client.get("/api/demo/assets/../scripts/seed_database.py")

    assert response.status_code == 404
