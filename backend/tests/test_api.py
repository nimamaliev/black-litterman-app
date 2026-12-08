"""API input validation tests using FastAPI TestClient (no network)."""

import pytest
from fastapi.testclient import TestClient

import main
from app.engine import BLEngine
from app.growth_engine import GrowthEngine
from tests.test_engine import synthetic_prices  # noqa: F401


@pytest.fixture
def client(synthetic_prices, monkeypatch):  # noqa: F811
    monkeypatch.setattr(main, "bl_engine", BLEngine(synthetic_prices))
    monkeypatch.setattr(main, "growth_engine", GrowthEngine(synthetic_prices))
    return TestClient(main.app)


def test_monte_carlo_bounds(client):
    assert client.post("/simulation/monte_carlo", json={"mu": 0.08, "sigma": 0.12, "days": 10**7}).status_code == 422
    assert client.post("/simulation/monte_carlo", json={"mu": 0.08, "sigma": 0.12, "days": 1}).status_code == 422
    assert client.post("/simulation/monte_carlo", json={"mu": 0.08, "sigma": -0.1, "days": 252}).status_code == 422
    resp = client.post("/simulation/monte_carlo", json={"mu": 0.08, "sigma": 0.12, "days": 63})
    assert resp.status_code == 200
    assert len(resp.json()["days"]) == 63


def test_scenario_validation(client):
    # Bad target date -> 422
    assert client.post("/recommendation/scenario", json={"views": [], "date": "2020-99-99"}).status_code == 422
    # Bad view start_date -> 422
    bad_view = {"ticker": "XLK", "value": 0.05, "confidence": 0.5, "start_date": "not-a-date"}
    assert client.post("/recommendation/scenario", json={"views": [bad_view]}).status_code == 422
    # Too many views -> 422
    many = [{"ticker": "XLK", "value": 0.05, "confidence": 0.5}] * (main.MAX_VIEWS + 1)
    assert client.post("/recommendation/scenario", json={"views": many}).status_code == 422
    # Valid request -> 200
    resp = client.post("/recommendation/scenario", json={"views": []})
    assert resp.status_code == 200
    assert "live" in resp.json()


def test_backtest_date_validation(client):
    assert client.post(
        "/simulation/backtest",
        json={"start_date": "bad", "end_date": "2020-01-01", "views": []},
    ).status_code == 422
    assert client.post(
        "/growth/backtest",
        json={"start_date": "2018-01-01", "end_date": "bad"},
    ).status_code == 422
    assert client.post("/growth/scenario", json={"date": "bad"}).status_code == 422
