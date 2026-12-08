"""Live track record: an append-only log of what the model actually recommended.

Each row is written once, on the day it is produced, by
backend/record_recommendation.py (run daily by the GitHub Actions workflow
.github/workflows/track-record.yml, which commits the CSV to the `track-record`
branch, so git history timestamps every row and nothing can be back-filled
quietly).

Performance is then measured going forward only: the recommendation made with
data through day d is assumed to be traded at the close of day d and held until
the next recommendation.
"""
import io
import logging
import os
import urllib.request
from datetime import datetime, timezone

import pandas as pd

from app.engine import MODEL_VERSION, COST_PER_TRADE, perf_metrics

logger = logging.getLogger(__name__)

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TRACK_FILE = os.path.join(BASE_DIR, "track_record", "recommendations.csv")
DEFAULT_URL = ("https://raw.githubusercontent.com/nimamaliev/black-litterman-app/"
               "track-record/backend/track_record/recommendations.csv")


def build_row(engine) -> dict:
    """Today's live position (no user views) as a flat CSV row.

    The weights are the sector mix the backtested strategy holds at the last
    close (quarterly rebalances, drift in between; see BLEngine.live_state),
    and `invested` is its banded overlay exposure for the next day.
    """
    live = engine.live_state()
    if live is None:
        raise RuntimeError("Not enough data to compute the live position.")
    row = {
        "data_date": live["as_of"],
        "recorded_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "model_version": MODEL_VERSION,
        "invested": round(live["invested"], 6),
    }
    for t in engine.tickers:
        row[f"w_{t}"] = round(float(live["held_weights"].get(t, 0.0)), 6)
    return row


def append_row(row: dict, path: str = TRACK_FILE) -> bool:
    """Append `row` unless a row for the same data date already exists.

    Returns True if a row was written."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    if os.path.exists(path):
        existing = pd.read_csv(path, dtype={"data_date": str})
        if row["data_date"] in set(existing["data_date"]):
            return False
        out = pd.concat([existing, pd.DataFrame([row])], ignore_index=True)
    else:
        out = pd.DataFrame([row])
    out.to_csv(path, index=False)
    return True


def load_records(path: str = TRACK_FILE, url: str = None) -> pd.DataFrame:
    """Records from TRACK_RECORD_URL / the public branch, else the local file."""
    url = url if url is not None else os.environ.get("TRACK_RECORD_URL", DEFAULT_URL)
    if url:
        try:
            with urllib.request.urlopen(url, timeout=10) as resp:
                text = resp.read().decode("utf-8")
            if text.strip():
                return pd.read_csv(io.StringIO(text), dtype={"data_date": str})
        except Exception as e:
            logger.warning("Could not fetch track record from %s (%s)", url, e)
    if os.path.exists(path):
        return pd.read_csv(path, dtype={"data_date": str})
    return pd.DataFrame()


def find_gaps(record_dates, trading_days) -> list:
    """Stretches of trading days with no recorded recommendation between two
    consecutive records. During a gap the evaluation keeps holding the last
    recorded position (what a follower of the log would have done)."""
    gaps = []
    for a, b in zip(record_dates, record_dates[1:]):
        missing = trading_days[(trading_days > a) & (trading_days < b)]
        if len(missing):
            gaps.append({"after": str(a.date()), "before": str(b.date()),
                         "first_missing": str(missing[0].date()),
                         "last_missing": str(missing[-1].date()),
                         "trading_days": int(len(missing))})
    return gaps


def version_segments(records: pd.DataFrame) -> list:
    """Consecutive runs of rows recorded under the same model version."""
    if "model_version" not in records.columns:
        return []
    segs = []
    for _, r in records.iterrows():
        v = str(r["model_version"])
        if segs and segs[-1]["model_version"] == v:
            segs[-1]["last"] = r["data_date"]
            segs[-1]["rows"] += 1
        else:
            segs.append({"model_version": v, "first": r["data_date"], "last": r["data_date"], "rows": 1})
    return segs


def evaluate(records: pd.DataFrame, engine, initial_capital: float = 10000.0) -> dict:
    """Forward performance of the recorded recommendations vs SPY."""
    if records is None or records.empty:
        return {"records": [], "message": "No live recommendations have been recorded yet."}

    records = records.sort_values("data_date").drop_duplicates("data_date", keep="first")
    px = engine.asset_prices[engine.tickers]
    idx = px.index
    rec_rows = []
    incompatible_rows = []
    for _, r in records.iterrows():
        d = pd.Timestamp(r["data_date"])
        w = pd.Series({
            t: float(r.get(f"w_{t}", 0.0)) if pd.notna(r.get(f"w_{t}", 0.0)) else 0.0
            for t in engine.tickers
        })
        if abs(float(w.sum()) - 1.0) > 1e-3:
            incompatible_rows.append(str(d.date()))
        rec_rows.append((d, w, float(r.get("invested", 1.0))))

    asset_rets = px.pct_change()
    rf = engine.rf_daily
    out, held, held_exp = [], None, 0.0
    for k, (d, w, inv) in enumerate(rec_rows):
        nxt = rec_rows[k + 1][0] if k + 1 < len(rec_rows) else idx[-1] + pd.Timedelta(days=1)
        days = idx[(idx > d) & (idx <= nxt)] if k + 1 < len(rec_rows) else idx[idx > d]
        if len(days) == 0:
            continue
        target = w * inv
        prev = held * held_exp if held is not None else pd.Series(0.0, index=w.index)
        cost = float((target - prev).abs().sum()) * COST_PER_TRADE
        cur = w.copy()
        for n, day in enumerate(days):
            r_assets = asset_rets.loc[day].fillna(0.0)
            r = inv * float((cur * r_assets).sum()) + (1 - inv) * float(rf.get(day, 0.0))
            if n == 0:
                r -= cost
            out.append((day, r))
            grown = cur * (1 + r_assets)
            cur = grown / grown.sum() if grown.sum() > 0 else cur
        held, held_exp = cur, inv

    dates = [d for d, _, _ in rec_rows]
    gaps = find_gaps(dates, idx)
    since_last = idx[idx > dates[-1]]
    payload = {
        "records": [{"data_date": str(d.date()), "invested": inv,
                     "weights": {t: float(v) for t, v in w.items()}} for d, w, inv in rec_rows],
        "first_record": str(rec_rows[0][0].date()),
        "last_record": str(rec_rows[-1][0].date()),
        "gaps": gaps,
        "missing_trading_days": int(sum(g["trading_days"] for g in gaps)),
        # Trading days in the price data after the last record (0 when current).
        "days_since_last_record": int(len(since_last)),
        "model_versions": version_segments(records),
        "incompatible_rows": incompatible_rows,
    }
    notes = []
    if incompatible_rows:
        notes.append(f"{len(incompatible_rows)} recorded row(s) have weights that do not sum to 1.0 "
                     f"under the current ticker universe (e.g. schema change).")
    if gaps:
        notes.append(f"{payload['missing_trading_days']} trading day(s) have no recorded recommendation "
                     f"({len(gaps)} gap(s)); the last recorded position is assumed held through each gap.")
    if len(payload["model_versions"]) > 1:
        notes.append("The model version changed during the record; see the version history.")
    if not out:
        payload["message"] = " ".join(
            ["Recommendations recorded, but no trading days have passed since the first one."] + notes)
        return payload

    rets = pd.Series(dict(out)).sort_index()
    spy = engine.market_prices.pct_change().reindex(rets.index).fillna(0.0)
    payload.update({
        "dates": [str(d.date()) for d in rets.index],
        "portfolio": ((1 + rets).cumprod() * initial_capital).tolist(),
        "spy": ((1 + spy).cumprod() * initial_capital).tolist(),
        "metrics": perf_metrics(rets, rf),
        "spy_metrics": perf_metrics(spy, rf),
        "trading_days": int(len(rets)),
    })
    if len(rets) < 252:
        notes.insert(0, f"Only {len(rets)} trading days of live history so far; "
                        "metrics are not yet meaningful.")
    if notes:
        payload["message"] = " ".join(notes)
    return payload
