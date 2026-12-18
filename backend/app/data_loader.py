import os
import logging
import tempfile
import yfinance as yf
import pandas as pd
from datetime import datetime, timedelta

logger = logging.getLogger(__name__)

# Configuration
# Use absolute paths to ensure it works on Render
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
PRICES_FILE = os.path.join(BASE_DIR, "data", "prices.parquet")

# 9-ETF Multi-Asset Universe + 13-week T-bills (all trading continuously since Feb 2006)
TICKERS = [
    "SPY",   # US Equities
    "EFA",   # International Developed Equities
    "EEM",   # Emerging Market Equities
    "VNQ",   # US Real Estate (REITs)
    "IEF",   # 7-10y US Treasuries
    "TLT",   # 20+y US Treasuries
    "TIP",   # US TIPS (Inflation-Protected Treasuries)
    "GLD",   # Gold
    "DBC",   # Broad Commodities
    "^IRX",  # 13-week US T-bill yield
]
START_DATE = "2005-01-01"

# Markets are closed on weekends/holidays, so the most recent available data
# point is frequently a few calendar days old. Treat data as fresh if it is
# within this many calendar days of today (covers weekends + most holidays)
# instead of requiring it to be dated today, which forced a re-download on
# every weekend/holiday startup.
FRESHNESS_TOLERANCE_DAYS = 4


def ensure_data_freshness():
    """Checks if cached data is recent enough. If not, updates it in place."""
    # Ensure directory exists
    if not os.path.exists(os.path.dirname(PRICES_FILE)):
        os.makedirs(os.path.dirname(PRICES_FILE))

    existing = _read_cache()

    if existing is not None:
        last_data_date = existing.index.max().date()
        today = datetime.now().date()
        staleness_days = (today - last_data_date).days

        # Fresh if the most recent data point is within tolerance (covers
        # weekends + holidays when no new market data is expected).
        if staleness_days <= FRESHNESS_TOLERANCE_DAYS and not _missing_tickers(existing):
            logger.info("Data is fresh (Last date: %s, %dd old). Loading from cache.", last_data_date, staleness_days)
            return
        logger.info("Data is stale (Last date: %s, %dd old). Refreshing...", last_data_date, staleness_days)
    else:
        logger.info("No usable cache found. Downloading full history...")

    _refresh_data(existing)


def download_and_flatten(tickers, start_date, *, log_snapshot=False):
    """Download prices from Yahoo Finance and flatten them into a single-level
    price DataFrame (Adj Close preferred, then Close) with a tz-naive
    DatetimeIndex. Shared by the cache writer below and engine.download_prices()
    so the download + flattening logic lives in exactly one place.
    """
    # Put yfinance's SQLite cache in a writable temp directory (cross-platform).
    try:
        cache_dir = os.path.join(tempfile.gettempdir(), "yf_cache")
        os.makedirs(cache_dir, exist_ok=True)
        yf.set_tz_cache_location(cache_dir)
    except Exception as e:
        logger.warning("Could not set yfinance cache location: %s", e)

    # Serial downloads avoid concurrent access to yfinance's SQLite cache.
    data = yf.download(tickers, start=start_date, auto_adjust=False, progress=False, threads=False)

    if data is None:
        if log_snapshot:
            logger.info("Yahoo Finance snapshot: yfinance=%s start=%s response=None", yf.__version__, start_date)
        return pd.DataFrame()
    if log_snapshot:
        logger.info(
            "Yahoo Finance snapshot: yfinance=%s start=%s rows=%d columns=%d first=%s last=%s index_tz=%s",
            yf.__version__, start_date, *data.shape, data.index.min(), data.index.max(), getattr(data.index, "tz", None),
        )

    if isinstance(data.columns, pd.MultiIndex):
        if 'Adj Close' in data.columns.get_level_values(0):
            px = data['Adj Close']
        elif 'Close' in data.columns.get_level_values(0):
            logger.warning("'Adj Close' not found. Using 'Close'.")
            px = data['Close']
        else:
            logger.warning("Unknown column structure. Using raw data.")
            px = data
    else:
        if "Adj Close" in data.columns:
            px = data["Adj Close"]
        elif "Close" in data.columns:
            px = data["Close"]
        else:
            px = data

    # Explicitly remove timezones
    px.index = pd.to_datetime(px.index).tz_localize(None)
    px = px.dropna(axis=1, how='all')
    if hasattr(px, "columns"):
        px.columns.name = None
    return px


def _read_cache():
    """Load the cached price frame, or None if missing/empty/unreadable."""
    if not os.path.exists(PRICES_FILE):
        return None
    try:
        df = pd.read_parquet(PRICES_FILE)
        if df.index.tz is not None:
            df.index = df.index.tz_localize(None)
        return df if not df.empty else None
    except Exception as e:
        logger.warning("Could not read cache (%s).", e)
        return None


def _save_cache(px):
    try:
        px.to_parquet(PRICES_FILE)
        logger.info("Data saved to %s. Shape: %s", PRICES_FILE, px.shape)
        return True
    except Exception as e:
        logger.error("Error saving parquet: %s", e)
        return False


def _missing_tickers(df):
    """Configured tickers that have no column in the cached frame."""
    if df is None:
        return list(TICKERS)
    return [t for t in TICKERS if t not in df.columns]


def _merge_frames(existing, fresh):
    """Combine cached + freshly downloaded prices, preferring fresh values on
    overlapping dates and keeping rows sorted by date."""
    if fresh is None or fresh.empty:
        return existing
    if existing is None or existing.empty:
        return fresh.sort_index()
    # combine_first keeps fresh values where present and lets columns that only
    # exist on one side (e.g. a newly added ticker) through untouched.
    combined = fresh.combine_first(existing)
    return combined.sort_index()


def _refresh_data(existing):
    """Bring the price cache up to today.

    If we already have cached data, download only the recent tail (incremental,
    fast, less failure-prone) and merge it in. With no cache, or if the
    incremental fetch fails/returns nothing, fall back to a full history
    download. The existing cache is NEVER overwritten with empty data, so a
    failed network call leaves the last good data intact.
    """
    fresh = None

    # 1) Incremental update when we already have a cache.
    if existing is not None and not existing.empty:
        last_date = existing.index.max().date()
        # Re-fetch a small overlap window to absorb any vendor revisions.
        inc_start = (last_date - timedelta(days=7)).strftime("%Y-%m-%d")
        try:
            logger.info("Incremental refresh from %s ...", inc_start)
            fresh = download_and_flatten(TICKERS, inc_start)
        except Exception as e:
            logger.warning("Incremental download failed (%s). Trying full history...", e)
            fresh = None

    # 2) Full download (no cache, or incremental came back empty/failed).
    if fresh is None or fresh.empty:
        try:
            logger.info("Full history download from %s ...", START_DATE)
            fresh = download_and_flatten(TICKERS, START_DATE)
        except Exception as e:
            logger.error("CRITICAL DOWNLOAD ERROR: %s", e)
            fresh = None

    # Never destroy good data with an empty/failed download.
    if fresh is None or fresh.empty or len(fresh.columns) == 0:
        logger.error("No fresh data downloaded; keeping existing cache.")
        return existing

    combined = _merge_frames(existing, fresh)

    # 3) Tickers added to TICKERS after the cache was built only got the recent
    # tail above; fetch their full history once.
    missing_history = [t for t in TICKERS if existing is not None
                       and t not in existing.columns]
    if missing_history:
        try:
            logger.info("Backfilling full history for new tickers: %s", missing_history)
            backfill = download_and_flatten(missing_history, START_DATE)
            if backfill is not None and not backfill.empty:
                combined = _merge_frames(combined, backfill)
        except Exception as e:
            logger.warning("Backfill for %s failed (%s).", missing_history, e)

    _save_cache(combined)
    return combined


def load_recording_prices(session, tickers):
    """Require a complete provider snapshot for the requested market close.

    The web app may fall back to its cache. A new live recommendation must not
    use cached values for that close or include an in-progress later session.
    """
    existing = _read_cache()
    if existing is None or _missing_tickers(existing):
        start = START_DATE
    else:
        start = (min(existing.index.max(), session) - timedelta(days=7)).date().isoformat()
    fresh = download_and_flatten(TICKERS, start, log_snapshot=True)
    exact = fresh.loc[fresh.index == session]
    close = pd.to_numeric(fresh.reindex(index=[session], columns=tickers).iloc[0], errors="coerce")
    missing = close.index[~(close.gt(0) & close.lt(float("inf")))].tolist()
    if missing:
        if len(fresh.index) == 0:
            reason = "empty download"
        elif len(exact.index) == 0:
            reason = f"no exact-session row; downloaded dates {fresh.index.min()} to {fresh.index.max()}"
        else:
            reason = f"exact-session row has {len(tickers) - len(missing)}/{len(tickers)} usable closes"
        raise ValueError(f"No usable closing prices for {session.date()}: {', '.join(missing)} ({reason})")
    prices = _merge_frames(existing, fresh)
    return prices.loc[:session]


def _download_and_save():
    """Backwards-compatible full refresh entry point."""
    _refresh_data(_read_cache())


def read_prices():
    """Return the cached prices as-is, with no network access (empty if no cache)."""
    df = _read_cache()
    return df if df is not None else pd.DataFrame()


def refresh_if_stale():
    """Update the cache if it is stale. Returns True when new data was written."""
    existing = _read_cache()
    if existing is not None:
        staleness_days = (datetime.now().date() - existing.index.max().date()).days
        if staleness_days <= FRESHNESS_TOLERANCE_DAYS and not _missing_tickers(existing):
            return False
    before = existing.index.max() if existing is not None else None
    before_cols = set(existing.columns) if existing is not None else set()
    combined = _refresh_data(existing)
    if combined is None or combined.empty:
        return False
    return (before is None or combined.index.max() > before
            or bool(set(combined.columns) - before_cols))


def load_data():
    """Returns the prices DataFrame."""
    ensure_data_freshness()
    if not os.path.exists(PRICES_FILE):
        logger.error("Error: Prices file not found after download attempt.")
        return pd.DataFrame()

    df = pd.read_parquet(PRICES_FILE)
    # Double check timezone on load
    if df.index.tz is not None:
        df.index = df.index.tz_localize(None)
    return df


if __name__ == "__main__":
    # Manual refresh helper: run `python -m app.data_loader` from backend/ to
    # force an update and print how current the data is.
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    prices = load_data()
    if prices.empty:
        print("No data available (download failed and no cache).")
    else:
        print("Rows:", len(prices))
        print("Columns:", list(prices.columns))
        print("Data through:", prices.index.max().date())
