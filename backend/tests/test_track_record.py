"""Unit tests for live track record recording, gap detection, and evaluation."""

import pandas as pd
import pytest

from app import track_record
from app.engine import BLEngine, MODEL_VERSION
from tests.test_engine import synthetic_prices  # noqa: F401


@pytest.fixture
def engine(synthetic_prices):  # noqa: F811
    return BLEngine(synthetic_prices)


def test_build_row_records_live_state(engine):
    live = engine.live_state()
    row = track_record.build_row(engine)
    assert row["data_date"] == live["as_of"]
    assert row["model_version"] == MODEL_VERSION
    assert row["invested"] == pytest.approx(live["invested"], abs=1e-6)
    for t in engine.tickers:
        assert row[f"w_{t}"] == pytest.approx(float(live["held_weights"][t]), abs=1e-6)


def test_evaluate_reports_gaps_and_model_versions(engine):
    idx = engine.asset_prices.index
    # Pick three dates: consecutive, then a 10-trading-day gap, then 5 trailing days.
    d0, d1, d2 = idx[-20], idx[-19], idx[-8]
    rows = []
    for d, ver in [(d0, "bl-2.0"), (d1, "bl-2.0"), (d2, MODEL_VERSION)]:
        r = {
            "data_date": str(d.date()),
            "recorded_at_utc": "2020-01-01T00:00:00Z",
            "model_version": ver,
            "invested": 0.75,
        }
        for t in engine.tickers:
            r[f"w_{t}"] = 1.0 / len(engine.tickers)
        rows.append(r)

    res = track_record.evaluate(pd.DataFrame(rows), engine)
    assert res["first_record"] == str(d0.date())
    assert res["last_record"] == str(d2.date())
    assert len(res["gaps"]) == 1
    assert res["gaps"][0]["trading_days"] == 10
    assert res["missing_trading_days"] == 10
    assert res["days_since_last_record"] == 7
    assert [s["model_version"] for s in res["model_versions"]] == ["bl-2.0", MODEL_VERSION]
    assert res["model_versions"][0]["rows"] == 2
    assert res["model_versions"][1]["rows"] == 1
    assert "gap" in res["message"]
    assert "version" in res["message"]


def test_evaluate_handles_nan_weights_on_valid_unit_sum_row(engine):
    idx = engine.asset_prices.index
    d0 = idx[-5]
    row = {
        "data_date": str(d0.date()),
        "recorded_at_utc": "2020-01-01T00:00:00Z",
        "model_version": MODEL_VERSION,
        "invested": 0.8,
        f"w_{engine.tickers[0]}": float("nan"),
        f"w_{engine.tickers[1]}": 1.0,
    }
    res = track_record.evaluate(pd.DataFrame([row]), engine)
    assert res["metrics"] is not None
    assert all(pd.notna(v) for v in res["portfolio"])
    assert res["records"][0]["weights"][engine.tickers[0]] == 0.0
    assert res["records"][0]["weights"][engine.tickers[1]] == pytest.approx(1.0)
    assert res["incompatible_rows"] == []


def test_evaluate_flags_incompatible_non_unit_weight_rows(engine):
    idx = engine.asset_prices.index
    d0 = idx[-5]
    row = {
        "data_date": str(d0.date()),
        "recorded_at_utc": "2020-01-01T00:00:00Z",
        "model_version": "legacy-schema",
        "invested": 0.8,
        f"w_{engine.tickers[0]}": float("nan"),
        f"w_{engine.tickers[1]}": 0.5,
    }
    res = track_record.evaluate(pd.DataFrame([row]), engine)
    assert res["incompatible_rows"] == [str(d0.date())]
    assert "do not sum to 1.0" in res["message"]
    assert res["records"] == []
    assert "portfolio" not in res
