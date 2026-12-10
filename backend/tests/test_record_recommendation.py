import pandas as pd
import pytest

import record_recommendation as recorder
from app import data_loader, track_record
from app.engine import ASSETS, MODEL_VERSION
from tests.test_engine import synthetic_prices  # noqa: F401


@pytest.mark.parametrize(("now", "expected"), [
    ("2026-12-10T10:25:00Z", "2026-12-09"),  # delayed workflow after midnight
    ("2026-12-10T22:17:00Z", "2026-12-10"),
    ("2026-12-25T22:17:00Z", None),  # Christmas
    ("2026-11-27T18:30:00Z", "2026-11-27"),  # early NYSE close
    ("2026-12-12T22:17:00Z", None),  # Saturday, no backfill
])
def test_recent_closed_session(now, expected):
    session = recorder.recent_closed_session(pd.Timestamp(now))
    assert (session.date().isoformat() if session is not None else None) == expected


def test_freshness_requires_all_assets_from_provider(monkeypatch):
    yesterday, target, tomorrow = pd.to_datetime(["2026-12-08", "2026-12-09", "2026-12-10"])
    cached = pd.DataFrame(10.0, index=[yesterday, target], columns=data_loader.TICKERS)
    monkeypatch.setattr(data_loader, "_read_cache", lambda: cached)
    provider = pd.DataFrame(20.0, index=[yesterday, target, tomorrow], columns=data_loader.TICKERS)
    monkeypatch.setattr(data_loader, "download_and_flatten", lambda *_: provider)
    provider.loc[target, "GLD"] = float("nan")
    with pytest.raises(ValueError, match="2026-12-09: GLD"):
        data_loader.load_recording_prices(target, ASSETS)
    provider.loc[target, "GLD"] = 20.0
    prices = data_loader.load_recording_prices(target, ASSETS)
    assert prices.index[-1] == target
    assert prices.loc[target, ASSETS].eq(20.0).all()


def test_record_cli_creates_versioned_csv_and_is_idempotent(tmp_path, monkeypatch, synthetic_prices):
    session = synthetic_prices.index[-1]
    path = tmp_path / "recommendations-bl-4.0.csv"
    monkeypatch.setattr(recorder, "recent_closed_session", lambda _: session)
    monkeypatch.setattr(data_loader, "load_recording_prices", lambda *_: synthetic_prices)
    monkeypatch.setattr(recorder.sys, "argv", ["record_recommendation.py", "--file", str(path)])
    recorder.main()
    first = path.read_bytes()
    recorder.main()
    assert path.read_bytes() == first
    saved = pd.read_csv(path)
    assert list(saved.filter(like="w_")) == [f"w_{ticker}" for ticker in ASSETS]
    assert saved["model_version"].tolist() == [MODEL_VERSION]
    assert saved["data_date"].tolist() == [session.date().isoformat()]


def test_writer_leaves_legacy_schema_and_existing_bytes_unchanged(tmp_path):
    p = tmp_path / "legacy.csv"
    legacy = b"data_date,recorded_at_utc,model_version,invested,w_XLB\n2026-12-07,x,bl-2.0,1.0,1.0\n"
    p.write_bytes(legacy)
    row = {"data_date": "2026-12-10", "recorded_at_utc": "test",
           "model_version": MODEL_VERSION, "invested": 1.0, "w_SPY": 1.0}
    with pytest.raises(ValueError, match="schema mismatch"):
        track_record.append_row(row, p)
    assert p.read_bytes() == legacy

    p = tmp_path / "new.csv"
    assert track_record.append_row(row, p)
    original = p.read_bytes()
    assert track_record.append_row(dict(row, data_date="2026-12-11"), p)
    assert p.read_bytes().startswith(original)
    with pytest.raises(ValueError, match="backfill"):
        track_record.append_row(dict(row, data_date="2026-12-09"), p)
