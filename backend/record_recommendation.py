"""Record one freshly closed US market session, never historical backfills."""
import argparse
import logging
from pathlib import Path
import sys
import time

import exchange_calendars as xcals
import pandas as pd

from app import data_loader
from app.engine import ASSETS, BLEngine
from app.track_record import TRACK_FILE, append_row, build_row, load_records


RETRY_DELAYS_SECONDS = (30, 120, 300)


def recent_closed_session(now):
    """Return the latest NYSE session only within 24 hours of its close."""
    cal = xcals.get_calendar("XNYS")
    day = now.tz_convert("America/New_York").date()
    session = cal.date_to_session(day, direction="previous")
    if now < cal.session_close(session):
        session = cal.previous_session(session)
    if now - cal.session_close(session) >= pd.Timedelta(hours=24):
        return None
    return session


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--file", default=TRACK_FILE)
    ap.add_argument("--check-only", action="store_true", help="Check fresh prices without computing or writing a recommendation")
    args = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")

    session = recent_closed_session(pd.Timestamp.now(tz="UTC"))
    if session is None:
        print("No US trading close in the past 24 hours; nothing to record.")
        return
    if not args.check_only and Path(args.file).is_file() and Path(args.file).stat().st_size:
        records = load_records(path=args.file, url="")
        if records["data_date"].eq(session.date().isoformat()).any():
            print(f"A recommendation for {session.date()} is already recorded; nothing to do.")
            return

    for attempt in range(len(RETRY_DELAYS_SECONDS) + 1):
        try:
            prices = data_loader.load_recording_prices(session, ASSETS)
            break
        except ValueError as exc:
            if args.check_only or attempt == len(RETRY_DELAYS_SECONDS):
                sys.exit(f"Not publishing: {exc}")
            delay = RETRY_DELAYS_SECONDS[attempt]
            logging.warning("%s; retrying in %s seconds.", exc, delay)
            time.sleep(delay)
            if recent_closed_session(pd.Timestamp.now(tz="UTC")) != session:
                sys.exit(f"Not publishing: the recording window for {session.date()} closed during retries.")
    if args.check_only:
        print(f"Verified usable closing prices for {session.date()} across {len(ASSETS)} ETFs. Nothing written.")
        return
    row = build_row(BLEngine(prices))
    if row["data_date"] != session.date().isoformat():
        sys.exit(f"Not publishing: model produced {row['data_date']}, expected {session.date()}.")
    if recent_closed_session(pd.Timestamp.now(tz="UTC")) != session:
        sys.exit(f"Not publishing: the recording window for {session.date()} closed before publication.")
    if append_row(row, args.file):
        print(f"Recorded recommendation for {row['data_date']} -> {args.file}")
    else:
        print(f"A recommendation for {row['data_date']} is already recorded; nothing to do.")


if __name__ == "__main__":
    main()
