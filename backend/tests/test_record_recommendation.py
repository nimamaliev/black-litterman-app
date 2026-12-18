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
    monkeypatch.setattr(data_loader, "download_and_flatten", lambda *_, **__: provider)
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


@pytest.mark.parametrize(("frame_kind", "diagnosis"), [
    ("empty", "empty download"),
    ("stale", "no exact-session row"),
    ("invalid", "exact-session row has 7/9 usable closes"),
])
def test_unusable_snapshot_never_writes(tmp_path, monkeypatch, frame_kind, diagnosis):
    target = pd.Timestamp("2026-12-17")
    stale = target - pd.Timedelta(days=1)
    provider = pd.DataFrame(20.0, index=[target if frame_kind == "invalid" else stale], columns=data_loader.TICKERS)
    if frame_kind == "empty":
        provider = provider.iloc[:0]
    elif frame_kind == "invalid":
        provider.loc[target, ["GLD", "DBC"]] = [float("inf"), 0.0]
    path = tmp_path / "recommendations-bl-4.0.csv"
    track_record.append_row({"data_date": "2026-12-16", "model_version": MODEL_VERSION}, path)
    previous = path.read_bytes()
    monkeypatch.setattr(data_loader, "download_and_flatten", lambda *_, **__: provider)
    monkeypatch.setattr(data_loader, "_read_cache", lambda: None)
    monkeypatch.setattr(recorder, "recent_closed_session", lambda _: target)
    monkeypatch.setattr(recorder.sys, "argv", ["record_recommendation.py", "--file", str(path)])
    delays = []
    monkeypatch.setattr(recorder.time, "sleep", delays.append)
    with pytest.raises(SystemExit, match=diagnosis):
        recorder.main()
    assert delays == list(recorder.RETRY_DELAYS_SECONDS)
    assert path.read_bytes() == previous


def test_check_only_never_builds_or_writes(tmp_path, monkeypatch, capsys):
    target = pd.Timestamp("2026-12-17")
    path = tmp_path / "recommendations-bl-4.0.csv"
    monkeypatch.setattr(recorder, "recent_closed_session", lambda _: target)
    monkeypatch.setattr(data_loader, "load_recording_prices", lambda *_: object())
    monkeypatch.setattr(recorder.sys, "argv", ["record_recommendation.py", "--file", str(path), "--check-only"])
    recorder.main()
    assert not path.exists()
    assert "Nothing written" in capsys.readouterr().out


def test_closed_recording_window_stops_retry(tmp_path, monkeypatch):
    target = pd.Timestamp("2026-12-17")
    path = tmp_path / "recommendations-bl-4.0.csv"
    sessions = iter([target, None])
    monkeypatch.setattr(recorder, "recent_closed_session", lambda _: next(sessions))

    def fail(*_):
        raise ValueError("empty download")

    monkeypatch.setattr(data_loader, "load_recording_prices", fail)
    monkeypatch.setattr(recorder.time, "sleep", lambda _: None)
    monkeypatch.setattr(recorder.sys, "argv", ["record_recommendation.py", "--file", str(path)])
    with pytest.raises(SystemExit, match="closed during retries"):
        recorder.main()
    assert not path.exists()
