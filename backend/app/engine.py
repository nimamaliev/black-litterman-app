"""Black-Litterman Multi-Asset Core + Tactical Engine (Defensive model, bl-4.0).

Architecture (chosen after multi-regime ablations across 2007-2026, net of 5 bps
and 10 bps one-way costs, EXEC_LAG=1 next-close execution):

1. Universe (9 liquid multi-asset ETFs + T-bills ^IRX, zero splicing):
   - Equities: SPY (US), EFA (Int'l Developed), EEM (Emerging Markets), VNQ (US REITs)
   - Rates & Inflation: IEF (7-10y Treasuries), TLT (20+y Treasuries), TIP (US TIPS)
   - Real Assets: GLD (Gold), DBC (Broad Commodities)
   - Cash sleeve: US T-bills (^IRX, lagged 1 trading day)

2. Core + Tactical Anchor (empty-view default):
   - 50% Core Sleeve: Volatility-managed US Equities (SPY) scaled to 10% annualized
     target volatility (21-day rolling vol, 5% no-trade band, capped at 1.0x, no leverage).
   - 50% Tactical Sleeve: Month-end Dual-Momentum Adaptive Asset Allocation (DM-AAA):
     * Ranks all 9 ETFs by blended {3m, 6m, 12m} Sharpe momentum (average compounded
       excess return over T-bills divided by 63-day realized volatility).
     * Selects Top-4 with 1-rank hysteresis (an incumbent holding is kept if it remains
       in the Top-5, reducing whipsaw turnover).
     * Weights the selected 4 by inverse 63-day volatility BEFORE applying an absolute
       momentum filter: any selected ETF with non-positive average excess return over
       T-bills has its weight moved to T-bills.
   - Unified single-portfolio ledger: Both sleeves combine into ONE target weight vector
     so opposite SPY trades net out before paying transaction costs (5 bps one-way on
     risky ETF buys+sells, 5% L1 turnover skip threshold, EXEC_LAG=1 next-close fill).

3. Discretionary Black-Litterman User Views (bounded risky-budget tilt):
   - Let x_0 be the anchor's risky ETF weights as fractions of NAV, with risky budget
     b = sum(x_0) and cash = 1 - b.
   - With no user views (or b == 0), the engine returns the exact anchor x_0 directly.
   - When the user adds absolute ("GLD +5% over equilibrium") or relative ("SPY beats
     EFA by 4%") views, we solve in normalized risky weights u_0 = x_0 / b using a
     252-day Ledoit-Wolf covariance Sigma, effective risk aversion delta_eff = b * delta,
     prior pi = delta_eff * Sigma * u_0 = delta * Sigma * x_0, He-Litterman posterior
     mu_BL, and a fixed-Sigma long-only QP (so a neutral view Q = P.pi produces zero
     trade), then scale back to NAV: x = b * u (preserving the exact cash buffer 1 - b).

4. Live position (BLEngine.live_state):
   Replays the exact backtest rules from LIVE_ANCHOR_DATE through the latest close and
   reports the held risky weights and invested fraction traded at that close for the next
   session, guaranteeing 100% parity between backtest, dashboard, and live track record.
"""
import logging
import threading

import numpy as np
import pandas as pd
import cvxpy as cp
from pypfopt import risk_models

logger = logging.getLogger(__name__)

# bl-2.0: 11 US sectors, daily optimum, overlay unbanded.
# bl-2.1: 11 US sectors, live_state aligned with backtest.
# bl-3.0: 6-ETF flat ERC + 6% vol overlay (rejected after -0.22 hold-out Sharpe).
# bl-4.0: 9-ETF Core (50% vol-managed SPY) + Tactical (50% DM-AAA Sharpe/Inv-Vol
#         with T-bill absolute momentum gate), EXEC_LAG=1, unified netted ledger,
#         risky-budget Black-Litterman user views.
MODEL_VERSION = "bl-4.0"
LIVE_ANCHOR_DATE = "2007-02-08"  # first date with 252d warm-up across all 9 ETFs (incl. DBC)

# ==========================================
# CONSTANTS & CONFIG
# ==========================================
TRAIN_WINDOW = 252            # trading days for Ledoit-Wolf covariance & 12m momentum
EXEC_LAG = 1                  # 1-session execution lag (signal at close t-1 -> trade at close t)
COST_PER_TRADE = 0.0005       # 5 bps per dollar of risky ETF bought or sold (one-way)
TURNOVER_SKIP_THRESHOLD = 0.05  # skip rebalance if combined L1 trade < 5% of NAV

# --- Core Sleeve (Volatility-Managed SPY) ---
CORE_WEIGHT = 0.50            # share of NAV allocated to vol-managed SPY core
VOL_TARGET = 0.10             # annualized vol target for the core sleeve
VOL_TARGET_LOOKBACK = 21      # trading days for trailing realized vol
EXPOSURE_FLOOR = 0.00
EXPOSURE_CAP = 1.00
EXPOSURE_BAND = 0.05          # only resize core exposure when target moves > 5 pts
VOL_ESTIMATOR = "rolling"

# --- Tactical Sleeve (Dual-Momentum Multi-Asset) ---
TAC_HORIZONS = (63, 126, 252)  # 3m, 6m, 12m excess-return momentum horizons
TAC_TOP_K = 4                  # number of top assets selected by Sharpe momentum
TAC_HYSTERESIS = 1             # keep incumbent if still inside top (K + hysteresis)
TAC_VOL_WINDOW = 63            # 3-month trailing vol for Sharpe ranking & inverse-vol weights

# --- Black-Litterman User View Parameters ---
TAU = 0.05                    # prior uncertainty; cancels out of weights (scales S_post only)
MARKET_ERP = 0.05             # reference annual risk premium for delta calibration
DELTA_MIN, DELTA_MAX = 0.5, 10.0
MAX_WEIGHT = 0.65             # hard cap per asset in normalized risky sleeve (always >= max(u_0))
ACTIVE_LIMIT = 0.15           # max |u - u_0| per asset under discretionary user views
MANUAL_EXTRA_CAP = 0.15
CONF_CAP_LO, CONF_CAP_HI = 0.05, 0.85
DEFAULT_RF = 0.02

ASSETS = ["SPY", "EFA", "EEM", "VNQ", "IEF", "TLT", "TIP", "GLD", "DBC"]
SECTORS = ASSETS              # backwards-compatible alias
EQUITY_TICKERS = ("SPY", "EFA", "EEM", "VNQ")
BOND_TICKERS = ("IEF", "TLT", "TIP")
REAL_TICKERS = ("GLD", "DBC")
BOND_TICKER = "IEF"

ASSET_LABELS = {
    "SPY": "US Equities",
    "EFA": "Int'l Developed Equities",
    "EEM": "Emerging Market Equities",
    "VNQ": "US Real Estate (REITs)",
    "IEF": "7-10y US Treasuries",
    "TLT": "20+y US Treasuries",
    "TIP": "US TIPS (Inflation-Linked)",
    "GLD": "Gold",
    "DBC": "Broad Commodities",
}


# ==========================================
# 1. HELPER FUNCTIONS
# ==========================================
def clamp(x, lo, hi):
    return max(lo, min(hi, x))


def _parse_date(value):
    """pd.Timestamp for a date string, or None if empty or unparseable."""
    if not value:
        return None
    try:
        return pd.Timestamp(value)
    except (ValueError, TypeError):
        return None


def download_prices(symbols, start_date):
    """Download a flattened price DataFrame for the given symbols."""
    from app.data_loader import download_and_flatten
    try:
        return download_and_flatten(symbols, start_date)
    except Exception as e:
        logger.error("Error downloading data: %s", e)
        return pd.DataFrame()


def inverse_vol_anchor(cov: pd.DataFrame) -> pd.Series:
    """Inverse-volatility weights."""
    vol = np.sqrt(np.maximum(np.diag(cov.values), 1e-16))
    w = 1.0 / vol
    w = w / w.sum()
    return pd.Series(w, index=cov.index)


def month_end_positions(index: pd.DatetimeIndex, start_pos: int, end_pos: int):
    """Decision positions `i` (observing data iloc[:i], i.e. through close i-1):
    initial entry at `start_pos` plus every calendar month-end close strictly before `end_pos - 1`.
    """
    if end_pos <= start_pos:
        return []
    sub = index[:end_pos]
    months = sub.year * 12 + sub.month
    positions = [int(start_pos)]
    for k in range(int(start_pos), int(end_pos) - 1):
        if months[k] != months[k + 1]:
            pos = k + 1
            if pos > positions[-1]:
                positions.append(pos)
    return positions


def excess_trend_metrics(px_hist: pd.DataFrame, rf_hist: pd.Series, horizons=None):
    """Blended multi-horizon compounded excess return over T-bills.

    Returns (gate_frac, avg_excess) Series indexed by ticker.
    """
    horizons = TAC_HORIZONS if horizons is None else horizons
    rf_arr = rf_hist.to_numpy()
    pos_count = pd.Series(0.0, index=px_hist.columns)
    ex_sum = pd.Series(0.0, index=px_hist.columns)
    for h in horizons:
        r_a = px_hist.iloc[-1] / px_hist.iloc[-1 - h] - 1.0
        r_f = float(np.prod(1.0 + rf_arr[-h:]) - 1.0)
        ex = r_a - r_f
        pos_count += (ex > 0.0).astype(float)
        ex_sum += ex
    return pos_count / len(horizons), ex_sum / len(horizons)


def tactical_dm_weights(px_hist: pd.DataFrame, rf_hist: pd.Series, prev_selected=(),
                        top_k: int = None, hysteresis: int = None,
                        horizons=None, vol_win: int = None):
    """Dual-Momentum Adaptive Asset Allocation (DM-AAA) tactical sleeve weights.

    1. Ranks assets by blended {3m, 6m, 12m} excess return divided by trailing 63d vol.
    2. Selects top-K with 1-rank hysteresis (retains previous holdings still in top K+h).
    3. Weights the selected K assets by inverse 63d vol BEFORE absolute momentum gating.
    4. Moves any selected asset with avg_excess <= 0 to T-bills (cash).

    Returns (target_weights Series summing to <= 1.0, selected list of tickers).
    """
    top_k = TAC_TOP_K if top_k is None else top_k
    hysteresis = TAC_HYSTERESIS if hysteresis is None else hysteresis
    horizons = TAC_HORIZONS if horizons is None else horizons
    vol_win = TAC_VOL_WINDOW if vol_win is None else vol_win

    cols = list(px_hist.columns)
    k_eff = min(top_k, len(cols))
    _, avg_ex = excess_trend_metrics(px_hist, rf_hist, horizons=horizons)
    vols = px_hist.iloc[-(vol_win + 1):].pct_change().dropna().std() * np.sqrt(252)
    vols = vols.reindex(cols).fillna(0.15).clip(lower=0.02)

    rank_score = avg_ex / vols
    ordered = list(rank_score.sort_values(ascending=False).index)

    keep_zone = set(ordered[:min(k_eff + hysteresis, len(ordered))])
    selected = [s for s in prev_selected if s in keep_zone][:k_eff]
    for s in ordered:
        if len(selected) >= k_eff:
            break
        if s not in selected:
            selected.append(s)

    iv = 1.0 / vols.loc[selected]
    w_sel = iv / iv.sum()

    w = pd.Series(0.0, index=cols)
    for s in selected:
        if float(avg_ex[s]) > 0.0:
            w[s] = float(w_sel[s])
    return w, selected


def market_equilibrium(prices_train: pd.DataFrame, w_anchor: pd.Series):
    """Returns (Sigma, delta_eff, pi, u_0, risky_budget) for the risky-budget BL prior.

    Let x_0 = w_anchor (NAV fractions), b = sum(x_0), u_0 = x_0 / b.
    delta = clamp(MARKET_ERP / (u_0' Sigma u_0), DELTA_MIN, DELTA_MAX)
    delta_eff = b * delta, pi = delta_eff * Sigma * u_0 = delta * Sigma * x_0.
    Solving max u' mu - (delta_eff / 2) u' Sigma u with u = x / b preserves the exact
    total-NAV BL objective and returns u_0 (hence x_0 = b * u_0) when mu = pi.
    """
    S = risk_models.CovarianceShrinkage(prices_train).ledoit_wolf()
    x0 = w_anchor.reindex(S.index).fillna(0.0).clip(lower=0.0)
    b = float(x0.sum())
    if b <= 1e-9:
        u0 = pd.Series(1.0 / len(S), index=S.index)
        delta = 2.5
        pi = pd.Series(0.0, index=S.index)
        return S, delta, pi, u0, 0.0

    u0 = x0 / b
    u_var = float(u0.values @ S.values @ u0.values)
    delta = clamp(MARKET_ERP / u_var, DELTA_MIN, DELTA_MAX) if u_var > 1e-12 else 2.5
    delta_eff = b * delta
    pi = pd.Series(delta_eff * (S.values @ u0.values), index=S.index)
    return S, float(delta_eff), pi, u0, b


def view_omega(p_row: np.ndarray, S: np.ndarray, conf: float, tau: float = None) -> float:
    """Omega for one view: ((1 - c) / c) * tau * p' Sigma p."""
    tau = TAU if tau is None else tau
    conf = clamp(conf, 1e-3, 1 - 1e-3)
    return float((1 - conf) / conf * tau * (p_row @ S @ p_row))


def bl_posterior(pi: pd.Series, S: pd.DataFrame, P: np.ndarray, Q: np.ndarray,
                 omega: np.ndarray, tau: float = None):
    """Black-Litterman posterior mean and covariance (He & Litterman form)."""
    tau = TAU if tau is None else tau
    idx = S.index
    if P is None or len(Q) == 0:
        return pi.copy(), S * (1 + tau)
    Sv = S.values
    tS = tau * Sv
    PtS = P @ tS
    middle = PtS @ P.T + omega
    K = tS @ P.T @ np.linalg.inv(middle)
    mu = pi.values + K @ (Q - P @ pi.values)
    M = tS - K @ PtS
    S_post = Sv + M
    return pd.Series(mu, index=idx), pd.DataFrame(S_post, index=idx, columns=idx)


_QP_CACHE = {}
_QP_LOCK = threading.Lock()


def _qp(n):
    """Parametrised (DPP) QP built once per universe size."""
    if n not in _QP_CACHE:
        w = cp.Variable(n)
        mu = cp.Parameter(n)
        lt = cp.Parameter((n, n))     # sqrt(delta_eff) * Sigma^(1/2)
        lo = cp.Parameter(n, nonneg=True)
        hi = cp.Parameter(n, nonneg=True)
        prob = cp.Problem(cp.Maximize(mu @ w - 0.5 * cp.sum_squares(lt @ w)),
                          [cp.sum(w) == 1, w >= lo, w <= hi])
        _QP_CACHE[n] = (prob, w, mu, lt, lo, hi)
    return _QP_CACHE[n]


def optimize_weights(mu: pd.Series, S: pd.DataFrame, delta: float, w_eq: pd.Series,
                     max_weight: float = None, active_limit: float = None) -> pd.Series:
    """max w'mu - delta/2 w'Sigma w  s.t. sum(w)=1, 0<=w<=cap, |w - w_eq|<=limit.

    Uses fixed Sigma (same as prior) so that mu = pi (no views or neutral view Q = P.pi)
    returns w_eq exactly with zero trade.
    """
    max_weight = MAX_WEIGHT if max_weight is None else max_weight
    active_limit = ACTIVE_LIMIT if active_limit is None else active_limit
    idx = S.index
    wm = w_eq.reindex(idx).fillna(0.0).values
    n = len(idx)
    cap = max(max_weight, wm.max())
    lo = np.zeros(n)
    hi = np.full(n, cap)
    if active_limit is not None:
        lo = np.maximum(lo, wm - active_limit)
        hi = np.minimum(hi, wm + active_limit)
    lam, V = np.linalg.eigh((S.values + S.values.T) / 2)
    lt = np.sqrt(max(delta, 0.0)) * (np.sqrt(np.clip(lam, 0.0, None))[:, None] * V.T)
    try:
        with _QP_LOCK:
            prob, w, mu_p, lt_p, lo_p, hi_p = _qp(n)
            mu_p.value = mu.reindex(idx).values.astype(float)
            lt_p.value = lt
            lo_p.value = lo
            hi_p.value = hi
            prob.solve(solver=cp.CLARABEL)
            if w.value is None:
                raise ValueError("solver returned no solution")
            out = np.clip(np.asarray(w.value).ravel(), 0.0, None)
        out = out / out.sum()
    except Exception as exc:
        logger.warning("optimizer failed (%s); holding anchor weights", exc)
        out = wm / wm.sum() if wm.sum() > 0 else np.full(n, 1.0 / n)
    out[out < 1e-4] = 0.0
    return pd.Series(out / out.sum(), index=idx)


def detect_vol_regime(market_prices, current_date):
    mkt_hist = market_prices.loc[:current_date].dropna()
    if len(mkt_hist) < 100:
        return "low", np.nan, np.nan
    rolling_vol = mkt_hist.pct_change().rolling(63).std() * np.sqrt(252)
    hist_median = float(rolling_vol.median())
    realized_vol = float(mkt_hist.iloc[-63:].pct_change().std() * np.sqrt(252))
    regime = "high" if (np.isfinite(realized_vol) and np.isfinite(hist_median)
                        and realized_vol > hist_median) else "low"
    return regime, realized_vol, hist_median


def calc_max_drawdown(prices_series):
    roll_max = prices_series.cummax()
    drawdown = (prices_series - roll_max) / roll_max
    return float(drawdown.min())


def perf_metrics(rets: pd.Series, rf_daily: pd.Series):
    """CAGR / vol / excess Sharpe / max drawdown for a daily return series."""
    rets = rets.dropna()
    if len(rets) < 2:
        return None
    curve = (1 + rets).cumprod()
    years = len(rets) / 252.0
    rf_ann = float(rf_daily.reindex(rets.index).ffill().fillna(DEFAULT_RF / 252).mean() * 252)
    vol = float(rets.std() * np.sqrt(252))
    ann_ret = float(rets.mean() * 252)
    return {
        "total_return": float(curve.iloc[-1] - 1),
        "cagr": float(curve.iloc[-1] ** (1 / years) - 1) if years > 0 else 0.0,
        "volatility": vol,
        "sharpe": (ann_ret - rf_ann) / vol if vol > 0 else 0.0,
        "max_dd": calc_max_drawdown(curve),
    }


def realized_vol_estimate(rets: pd.Series, lookback: int = None, kind: str = None) -> pd.Series:
    """Annualised volatility estimate at each date using returns up to that date."""
    lookback = VOL_TARGET_LOOKBACK if lookback is None else lookback
    kind = VOL_ESTIMATOR if kind is None else kind
    short = rets.rolling(lookback).std()
    if kind == "ewma":
        est = np.sqrt((rets ** 2).ewm(alpha=0.06, min_periods=lookback).mean())
    elif kind == "max":
        est = pd.concat([short, rets.rolling(3 * lookback).std()], axis=1).max(axis=1, skipna=False)
    else:
        est = short
    return est * np.sqrt(252)


def _banded_scale_series(rets: pd.Series, target: float, lookback: int, band: float):
    """Banded exposure target decided at each close t using returns up to t."""
    realized = realized_vol_estimate(rets, lookback)
    raw = (target / realized).clip(EXPOSURE_FLOOR, EXPOSURE_CAP).to_numpy()
    decided = np.empty(len(raw))
    cur = EXPOSURE_CAP
    for t, v in enumerate(raw):
        if np.isfinite(v) and abs(v - cur) > band:
            cur = v
        decided[t] = cur
    return pd.Series(decided, index=rets.index), realized


def apply_vol_overlay(rets: pd.Series, rf_daily: pd.Series, target=None, lookback=None,
                      band=None, cost=None, exec_lag=None, state=None):
    """Scale exposure of a standalone return series (e.g. SPY benchmark) with EXEC_LAG."""
    target = VOL_TARGET if target is None else target
    lookback = VOL_TARGET_LOOKBACK if lookback is None else lookback
    band = EXPOSURE_BAND if band is None else band
    cost = COST_PER_TRADE if cost is None else cost
    exec_lag = EXEC_LAG if exec_lag is None else exec_lag

    decided, realized = _banded_scale_series(rets, target, lookback, band)
    shift_n = 1 + int(exec_lag)
    exposure = decided.shift(shift_n).fillna(EXPOSURE_CAP)
    if state is not None:
        dec_idx = len(decided) - 1 - int(exec_lag)
        state["next_exposure"] = float(decided.iloc[dec_idx]) if dec_idx >= 0 else float(EXPOSURE_CAP)
        last_vol = float(realized.iloc[-1]) if len(realized) else float("nan")
        state["realized_vol"] = last_vol if np.isfinite(last_vol) else None
    rf = rf_daily.reindex(rets.index).ffill().fillna(DEFAULT_RF / 252)
    trade_cost = exposure.diff().abs().fillna(0.0) * cost
    out = exposure * rets + (1 - exposure) * rf - trade_cost
    return out, exposure


# ==========================================
# ENGINE CLASS
# ==========================================
class BLEngine:
    def __init__(self, prices_df=None):
        self.tickers = list(ASSETS)
        self.market_ticker = "SPY"
        self.risk_free_ticker = "^IRX"
        self._live_cache = {}
        self._build_lock = threading.RLock()

        if prices_df is None:
            all_syms = list(dict.fromkeys(self.tickers + [self.market_ticker, self.risk_free_ticker]))
            prices_df = download_prices(all_syms, "2005-01-01")

        self.prices = prices_df.copy()
        if self.prices.empty:
            logger.error("CRITICAL ERROR: No price data downloaded. Engine will fail.")
        else:
            self._prepare_data()

    def _prepare_data(self):
        if self.prices.index.tz is not None:
            self.prices.index = self.prices.index.tz_localize(None)

        if self.market_ticker in self.prices.columns:
            self.market_prices = self.prices[self.market_ticker].dropna()
        else:
            self.market_prices = pd.Series(dtype=float)

        available = [t for t in self.tickers if t in self.prices.columns]
        self.tickers = available
        self.asset_prices = self.prices[available].dropna(how="any")

        common = self.asset_prices.index.intersection(self.market_prices.index)
        self.asset_prices = self.asset_prices.loc[common]
        self.market_prices = self.market_prices.loc[common]

        # Lag ^IRX by 1 trading day so day t cash accrual uses yield known at close t-1.
        # Never backfill leading gaps with future quotes; use DEFAULT_RF until a lagged quote exists.
        if self.risk_free_ticker in self.prices.columns:
            irx = self.prices[self.risk_free_ticker].reindex(common).ffill().shift(1).fillna(DEFAULT_RF * 100)
            self.rf_daily = (irx / 100.0) / 252.0
        else:
            self.rf_daily = pd.Series(DEFAULT_RF / 252, index=common)

        if BOND_TICKER in self.prices.columns:
            self.bond_prices = self.prices[BOND_TICKER].reindex(common).ffill()
        else:
            self.bond_prices = None

        logger.info("Data prepared (%s). Tickers: %s, Rows: %d", MODEL_VERSION, self.tickers, len(self.asset_prices))

    def _annual_rf(self, as_of_date=None):
        series = self.rf_daily if as_of_date is None else self.rf_daily.loc[:as_of_date]
        series = series.dropna()
        return float(series.iloc[-1] * 252) if not series.empty else DEFAULT_RF

    # ------------------------------------------------------------ BL tilt
    def _apply_user_views(self, i: int, anchor_nav: pd.Series, user_views=(), period_date=None):
        """Apply discretionary Black-Litterman user views as a bounded tilt around
        the Core+Tactical risky anchor `anchor_nav` (NAV fractions, sum = b <= 1).

        Preserves exact cash buffer (1 - b). Empty views or neutral views (Q = P.pi)
        return `anchor_nav` unchanged.
        """
        hist = self.asset_prices.iloc[:i]
        train = hist.iloc[-TRAIN_WINDOW:]
        S, delta_eff, pi, u0, b = market_equilibrium(train, anchor_nav)
        Sv = S.values
        tickers = list(S.index)

        P_rows, Q, omegas, view_info, applied = [], [], [], [], []
        for v in user_views:
            t = v.get("ticker")
            vs = v.get("versus") or None
            if t not in tickers or (vs is not None and vs not in tickers) or vs == t:
                continue
            sd, ed = _parse_date(v.get("start_date")), _parse_date(v.get("end_date"))
            if period_date is not None:
                if sd is not None and period_date < sd:
                    continue
                if ed is not None and period_date > ed:
                    continue
            extra = float(clamp(float(v["value"]), -MANUAL_EXTRA_CAP, MANUAL_EXTRA_CAP))
            conf = float(clamp(float(v["confidence"]), CONF_CAP_LO, CONF_CAP_HI))
            pv = np.zeros(len(tickers))
            pv[tickers.index(t)] = 1.0
            if vs is not None:
                pv[tickers.index(vs)] = -1.0
            q = float(pv @ pi.values) + extra
            P_rows.append(pv)
            Q.append(q)
            omegas.append(view_omega(pv, Sv, conf))
            label = f"{t} vs {vs} {extra:+.1%}" if vs else f"{t} {extra:+.1%}"
            applied.append(label)
            view_info.append({
                "source": "user",
                "type": "relative" if vs else "absolute",
                "description": label,
                "confidence": conf,
                "expected_spread": q,
                "equilibrium_spread": float(pv @ pi.values),
            })

        if b <= 1e-9 or not P_rows:
            mu, S_post = bl_posterior(pi, S, None, np.array([]), None)
            u_opt = u0.copy()
            x_opt = anchor_nav.reindex(tickers).fillna(0.0).copy()
        else:
            P = np.vstack(P_rows)
            mu, S_post = bl_posterior(pi, S, P, np.array(Q), np.diag(omegas))
            if np.allclose(mu.values, pi.values, atol=1e-12):
                u_opt = u0.copy()
                x_opt = anchor_nav.reindex(tickers).fillna(0.0).copy()
            else:
                u_opt = optimize_weights(mu, S, delta_eff, u0)
                x_opt = u_opt * b

        return {
            "date": hist.index[-1],
            "S": S,
            "S_post": S_post,
            "delta": delta_eff,
            "pi": pi,
            "mu": mu,
            "u0": u0,
            "u_opt": u_opt,
            "risky_budget": b,
            "weights_nav": x_opt,
            "views": view_info,
            "applied": applied,
        }

    # ------------------------------------------------------------ unified simulation
    def _simulate_unified(self, start_pos: int, end_pos: int, user_views=(),
                          core_weight: float = None, overlay: bool = True,
                          skip_threshold: float = None, cost: float = None,
                          exec_lag: int = None, state=None):
        """Exact single-portfolio drift-aware simulation combining:
          core_weight * (Vol-Managed SPY) + (1 - core_weight) * (DM-AAA Tactical)
        with optional BL user views tilted around the risky anchor.

        Opposite SPY trades across sleeves net out before charging `cost` (5 bps one-way).
        Hysteresis state only advances when a tactical rebalance actually executes.
        """
        core_weight = CORE_WEIGHT if core_weight is None else float(core_weight)
        skip_threshold = TURNOVER_SKIP_THRESHOLD if skip_threshold is None else skip_threshold
        cost = COST_PER_TRADE if cost is None else cost
        exec_lag = EXEC_LAG if exec_lag is None else exec_lag

        px = self.asset_prices[self.tickers]
        cols = list(px.columns)
        idx = px.index
        px_arr = px.iloc[:end_pos].to_numpy()
        rf_arr = self.rf_daily.reindex(idx[:end_pos]).ffill().to_numpy()
        spy_col = cols.index(self.market_ticker) if self.market_ticker in cols else None

        eq_mask = np.array([c in EQUITY_TICKERS for c in cols], dtype=bool)
        bond_mask = np.array([c in BOND_TICKERS for c in cols], dtype=bool)
        real_mask = np.array([c in REAL_TICKERS for c in cols], dtype=bool)

        positions = month_end_positions(idx, start_pos, end_pos)
        if not positions:
            empty = pd.Series(dtype=float)
            return empty, [], 0.0, empty, pd.DataFrame()

        # Map trade_idx -> decision position i (observing data[:i])
        rebal_trade_to_i = {}
        for i in positions:
            t_idx = int(i) - 1 + int(exec_lag)
            if 0 <= t_idx <= end_pos - 1:
                rebal_trade_to_i[t_idx] = int(i)

        if not rebal_trade_to_i:
            empty = pd.Series(dtype=float)
            return empty, [], 0.0, empty, pd.DataFrame()

        first_trade = min(rebal_trade_to_i.keys())

        # Core daily vol-managed SPY exposure (decided at close pos, traded at pos + exec_lag)
        core_scale_at_trade = np.ones(end_pos, dtype=float)
        last_realized_vol = None
        if overlay and VOL_TARGET is not None and spy_col is not None and core_weight > 0:
            spy_rets = self.market_prices.pct_change().iloc[:end_pos]
            decided_s, realized_s = _banded_scale_series(spy_rets, VOL_TARGET, VOL_TARGET_LOOKBACK, EXPOSURE_BAND)
            if len(realized_s) > 0:
                lv = float(realized_s.iloc[-1])
                last_realized_vol = lv if np.isfinite(lv) else None
            dec_arr = decided_s.to_numpy()
            for pos in range(first_trade, end_pos):
                t_pos = pos + int(exec_lag)
                if t_pos < end_pos:
                    core_scale_at_trade[t_pos] = float(dec_arr[pos])

        held_r = np.zeros(len(cols), dtype=float)
        held_c = 1.0
        cur_tac = np.zeros(len(cols), dtype=float)
        cur_core_s = EXPOSURE_CAP
        prev_selected = []
        has_entered = False
        last_trade_date = None
        last_tac_target = pd.Series(0.0, index=cols)
        traded_total = 0.0
        snaps = []

        ret_dates, ret_vals, exp_vals, sleeve_rows = [], [], [], []
        for pos in range(first_trade, end_pos):
            is_tac_day = pos in rebal_trade_to_i
            new_core_s = float(core_scale_at_trade[pos])
            is_core_move = abs(new_core_s - cur_core_s) > 1e-12

            rebal = is_tac_day or is_core_move
            cand_tac = cur_tac
            cand_selected = prev_selected
            decision_i = None

            if is_tac_day:
                decision_i = rebal_trade_to_i[pos]
                w_tac, cand_selected = tactical_dm_weights(
                    px.iloc[:decision_i], self.rf_daily.iloc[:decision_i], prev_selected=prev_selected
                )
                cand_tac = w_tac.reindex(cols).fillna(0.0).to_numpy(dtype=float)
                last_tac_target = w_tac

            to = 0.0
            if rebal:
                tgt_r = (1.0 - core_weight) * cand_tac
                if spy_col is not None and core_weight > 0:
                    tgt_r = tgt_r.copy()
                    tgt_r[spy_col] += core_weight * new_core_s

                # Apply discretionary BL user views if present
                if user_views:
                    view_i = decision_i if decision_i is not None else min(pos + 1 - int(exec_lag), end_pos)
                    view_i = max(view_i, TRAIN_WINDOW)
                    bl_d = self._apply_user_views(
                        view_i, pd.Series(tgt_r, index=cols), user_views=user_views, period_date=idx[pos]
                    )
                    tgt_r = bl_d["weights_nav"].reindex(cols).fillna(0.0).to_numpy(dtype=float)

                l1 = float(np.abs(tgt_r - held_r).sum())
                if (not has_entered) or (l1 >= skip_threshold):
                    to = l1
                    traded_total += to
                    held_r = tgt_r.copy()
                    held_c = max(0.0, 1.0 - float(held_r.sum()))
                    cur_tac = cand_tac
                    cur_core_s = new_core_s
                    if is_tac_day:
                        prev_selected = cand_selected
                        last_trade_date = idx[pos]
                    has_entered = True
                    if pos + 1 < end_pos:
                        r_sum = float(held_r.sum())
                        snap_w = pd.Series(held_r / r_sum if r_sum > 1e-9 else held_r, index=cols)
                        snaps.append((idx[pos + 1], snap_w))

            if pos + 1 < end_pos:
                r_a = px_arr[pos + 1] / px_arr[pos] - 1.0
                r_f = float(rf_arr[pos + 1])
                r_p = float(held_r @ r_a) + held_c * r_f - to * cost
                ret_dates.append(idx[pos + 1])
                ret_vals.append(r_p)

                grown_r = held_r * (1.0 + r_a)
                grown_c = held_c * (1.0 + r_f)
                tot = float(grown_r.sum()) + grown_c
                if tot > 0:
                    held_r = grown_r / tot
                    held_c = grown_c / tot
                exp_vals.append(float(held_r.sum()))
                sleeve_rows.append((
                    float(held_r[eq_mask].sum()),
                    float(held_r[bond_mask].sum()),
                    float(held_r[real_mask].sum()),
                ))

        if state is not None:
            r_sum = float(held_r.sum())
            held_norm = pd.Series(held_r / r_sum if r_sum > 1e-9 else held_r, index=cols)
            tgt_nav = (1.0 - core_weight) * last_tac_target.reindex(cols).fillna(0.0)
            if spy_col is not None and core_weight > 0:
                tgt_nav[cols[spy_col]] += core_weight * cur_core_s
            t_sum = float(tgt_nav.sum())
            tgt_norm = tgt_nav / t_sum if t_sum > 1e-9 else tgt_nav
            state.update({
                "held_weights": held_norm,
                "held_nav": pd.Series(held_r, index=cols),
                "target_weights": tgt_norm,
                "target_nav": tgt_nav,
                "invested": float(r_sum),
                "core_exposure": float(cur_core_s),
                "tactical_selected": list(prev_selected),
                "realized_vol": last_realized_vol,
                "last_trade": last_trade_date,
                "equity_exposure": float(held_r[eq_mask].sum()),
                "bond_exposure": float(held_r[bond_mask].sum()),
                "real_asset_exposure": float(held_r[real_mask].sum()),
            })

        if not ret_vals:
            empty = pd.Series(dtype=float)
            return empty, snaps, 0.0, empty, pd.DataFrame()

        ret_idx = pd.DatetimeIndex(ret_dates)
        rets = pd.Series(ret_vals, index=ret_idx)
        exp = pd.Series(exp_vals, index=ret_idx)
        sleeves = pd.DataFrame(sleeve_rows, index=ret_idx, columns=["equity", "bond", "real"])
        years = max(len(rets) / 252.0, 1e-9)
        return rets, snaps, traded_total / years, exp, sleeves

    @staticmethod
    def simulate_schedule(prices: pd.DataFrame, schedule, end_pos, skip_threshold=None, cost=None,
                          state=None, rf_daily=None, exec_lag: int = 0):
        """Drift-aware simulation of an arbitrary (i, target_weights) schedule (benchmarks & tests)."""
        skip_threshold = TURNOVER_SKIP_THRESHOLD if skip_threshold is None else skip_threshold
        cost = COST_PER_TRADE if cost is None else cost
        cols = list(prices.columns)
        idx = prices.index
        px_arr = prices.iloc[:end_pos].to_numpy()
        rf_arr = (rf_daily.reindex(idx[:end_pos]).ffill().to_numpy()
                  if rf_daily is not None else np.zeros(end_pos))

        sched_map = {}
        for i, tgt in schedule:
            t_idx = int(i) - 1 + int(exec_lag)
            if 0 <= t_idx <= end_pos - 1:
                w = tgt.reindex(cols).fillna(0.0).clip(lower=0.0).to_numpy(dtype=float)
                s = float(w.sum())
                if s > 1.0 + 1e-9:
                    w = w / s
                sched_map[t_idx] = w
        if not sched_map:
            return pd.Series(dtype=float), [], 0.0

        first_trade = min(sched_map.keys())
        held_r = np.zeros(len(cols), dtype=float)
        held_c = 1.0
        has_entered = False
        last_trade = None
        traded = 0.0
        snaps, ret_dates, ret_vals = [], [], []

        for pos in range(first_trade, end_pos):
            to = 0.0
            if pos in sched_map:
                tgt = sched_map[pos]
                l1 = float(np.abs(tgt - held_r).sum())
                if (not has_entered) or (l1 >= skip_threshold):
                    to = l1
                    traded += to
                    held_r = tgt.copy()
                    held_c = max(0.0, 1.0 - float(held_r.sum()))
                    has_entered = True
                    if to > 0:
                        last_trade = idx[pos]
                    if pos + 1 < end_pos:
                        snaps.append((idx[pos + 1], pd.Series(held_r, index=cols)))
            if pos + 1 < end_pos:
                r_a = px_arr[pos + 1] / px_arr[pos] - 1.0
                r_f = float(rf_arr[pos + 1])
                r_p = float(held_r @ r_a) + held_c * r_f - to * cost
                ret_dates.append(idx[pos + 1])
                ret_vals.append(r_p)
                gr = held_r * (1.0 + r_a)
                gc = held_c * (1.0 + r_f)
                tot = float(gr.sum()) + gc
                if tot > 0:
                    held_r = gr / tot
                    held_c = gc / tot

        if state is not None:
            r_sum = float(held_r.sum())
            state["held"] = pd.Series(held_r / r_sum if r_sum > 1e-9 else held_r, index=cols)
            state["last_trade"] = last_trade
        if not ret_vals:
            return pd.Series(dtype=float), snaps, 0.0
        rets = pd.Series(ret_vals, index=pd.DatetimeIndex(ret_dates))
        years = max(len(rets) / 252.0, 1e-9)
        return rets, snaps, traded / years

    # ------------------------------------------------------------ live state
    def live_state(self, end_pos=None):
        """The exact position the backtested strategy holds at close `end_pos - 1`
        (to be held during the next trading session `end_pos`).
        """
        idx = self.asset_prices.index
        end = len(idx) if end_pos is None else int(end_pos)
        cached = self._live_cache.get(end)
        if cached is not None:
            return cached
        start = max(int(idx.searchsorted(pd.Timestamp(LIVE_ANCHOR_DATE))), TRAIN_WINDOW + 1)
        if end - start < 2 + EXEC_LAG:
            return None

        sim = {}
        self._simulate_unified(start, end, user_views=(), overlay=True, state=sim)
        if not sim:
            return None

        last_dt = idx[end - 1]
        next_me = last_dt + pd.offsets.BMonthEnd(0)
        if next_me <= last_dt:
            next_me = last_dt + pd.offsets.BMonthEnd(1)
        next_in_days = max(int(len(pd.bdate_range(last_dt, next_me)) - 1), 1)
        last_trade = sim.get("last_trade")

        out = {
            "as_of": str(last_dt.date()),
            "held_weights": sim["held_weights"],
            "held_nav": sim["held_nav"],
            "target_weights": sim["target_weights"],
            "target_nav": sim["target_nav"],
            "invested": float(sim["invested"]),
            "core_exposure": float(sim["core_exposure"]),
            "tactical_selected": sim["tactical_selected"],
            "equity_exposure": float(sim["equity_exposure"]),
            "bond_exposure": float(sim["bond_exposure"]),
            "real_asset_exposure": float(sim["real_asset_exposure"]),
            "realized_vol": sim["realized_vol"],
            "last_rebalance": str(last_trade.date()) if last_trade is not None else None,
            "rebalanced_today": bool(last_trade is not None and last_trade == last_dt),
            "next_rebalance_in_days": next_in_days,
            "rebalance_every_days": 21,
            "rebalance_schedule": "monthly",
            "anchor_date": LIVE_ANCHOR_DATE,
        }
        with self._build_lock:
            self._live_cache[end] = out
        return out

    # ------------------------------------------------------------ scenario
    def run_scenario(self, user_views: list, target_date: str = None):
        if target_date:
            ts = _parse_date(target_date)
            if ts is None:
                return {"error": "Invalid date format. Please use YYYY-MM-DD."}
            i = int(self.asset_prices.index.searchsorted(ts, side="right"))
        else:
            i = len(self.asset_prices)
        if i < TRAIN_WINDOW + 1:
            return {"error": f"Not enough data for {target_date}"}

        input_warnings = self._validate_views(user_views)
        live = self.live_state(end_pos=i)
        if live is not None:
            anchor_nav = live["held_nav"]
            exposure = live["invested"]
            realized_vol = live["realized_vol"]
        else:
            # Fallback if date is before LIVE_ANCHOR_DATE warm-up
            w_tac, _ = tactical_dm_weights(self.asset_prices.iloc[:i], self.rf_daily.iloc[:i])
            anchor_nav = (1.0 - CORE_WEIGHT) * w_tac
            if self.market_ticker in anchor_nav.index:
                anchor_nav[self.market_ticker] += CORE_WEIGHT
            exposure = float(anchor_nav.sum())
            realized_vol = None

        d = self._apply_user_views(
            i, anchor_nav, user_views=user_views, period_date=self.asset_prices.index[i - 1]
        )
        current_date = d["date"]
        u_opt, u0 = d["u_opt"], d["u0"]
        mu, S_post, pi = d["mu"], d["S_post"], d["pi"]
        rf_now = self._annual_rf(current_date)
        vol_regime, _, _ = detect_vol_regime(self.market_prices, current_date)

        # Normalized risky portfolio expected return & vol
        port_ret = float(u_opt.values @ mu.values) + rf_now
        port_vol = float(np.sqrt(max(u_opt.values @ S_post.values @ u_opt.values, 0.0)))
        sharpe_val = (port_ret - rf_now) / port_vol if port_vol > 1e-9 else 0.0

        ranked = sorted(u_opt.to_dict().items(), key=lambda kv: kv[1], reverse=True)
        top = [(t, w) for t, w in ranked if w > 0.005][:3]
        holdings_txt = ", ".join(f"{t} ({w:.0%})" for t, w in top) if top else "T-bills (100%)"

        summary = (
            f"As of {current_date.date()}, the Core + Tactical multi-asset strategy allocates "
            f"50% to volatility-managed US equities (SPY) and 50% to Dual-Momentum multi-asset "
            f"rotation. Top risky holdings: {holdings_txt}. Risky sleeve expected return "
            f"{port_ret:.1%} with {port_vol:.1%} volatility (Sharpe {sharpe_val:.2f}) in a "
            f"{vol_regime}-volatility regime."
        )
        if d["applied"]:
            summary += f" Your Black-Litterman views ({', '.join(d['applied'])}) have been incorporated."
        summary += (f" Overall portfolio is {exposure:.0%} invested across risky ETFs and "
                    f"{1 - exposure:.0%} in T-bills.")
        if live:
            summary += (f" Tactical sleeve rebalances monthly (month-end): last traded on "
                        f"{live['last_rebalance'] or 'n/a'}, next in about "
                        f"{live['next_rebalance_in_days']} trading days.")

        live_out = None
        if live:
            live_out = {
                k: v for k, v in live.items()
                if k not in ("held_weights", "held_nav", "target_weights", "target_nav")
            }
            live_out["held_weights"] = live["held_weights"].to_dict()
            live_out["target_weights"] = live["target_weights"].to_dict()

        return {
            "date": str(current_date.date()),
            "model_version": MODEL_VERSION,
            "exposure": {
                "invested": exposure,
                "cash": 1.0 - exposure,
                "vol_target": VOL_TARGET,
                "realized_vol": realized_vol,
            },
            "weights": u_opt.to_dict(),
            "live": live_out,
            "equilibrium_weights": u0.to_dict(),
            "active_weights": (u_opt - u0).to_dict(),
            "views": d["views"],
            "ml": {},
            "regime": {"volatility": vol_regime},
            "metrics": {
                "delta": round(d["delta"], 2),
                "expected_return": port_ret,
                "volatility": port_vol,
                "risk_free": rf_now,
                "invested_expected_return": exposure * (port_ret - rf_now) + rf_now,
                "invested_volatility": exposure * port_vol,
            },
            "expected_returns": {
                "prior": {t: float(pi[t]) + rf_now for t in self.tickers},
                "posterior": {t: float(mu[t]) + rf_now for t in self.tickers},
            },
            "summary": summary,
            "warnings": input_warnings,
            "applied_scenarios": d["applied"],
        }

    def _validate_views(self, user_views):
        out = []
        valid = set(self.tickers)
        for v in user_views:
            t, vs = v.get("ticker"), v.get("versus")
            if t not in valid:
                out.append(f"Ignored unknown ticker '{t}'. Valid tickers: {', '.join(self.tickers)}.")
                continue
            if vs and (vs not in valid or vs == t):
                out.append(f"Ignored view {t} vs '{vs}': the second ticker must be a different valid asset.")
                continue
            raw_val, raw_conf = float(v["value"]), float(v["confidence"])
            if clamp(raw_val, -MANUAL_EXTRA_CAP, MANUAL_EXTRA_CAP) != raw_val:
                out.append(f"{t}: excess return {raw_val:.1%} was capped to ±{MANUAL_EXTRA_CAP:.0%}.")
            if clamp(raw_conf, CONF_CAP_LO, CONF_CAP_HI) != raw_conf:
                out.append(f"{t}: confidence {raw_conf:.0%} was capped to "
                           f"{CONF_CAP_LO:.0%}-{CONF_CAP_HI:.0%}.")
            sd, ed = v.get("start_date"), v.get("end_date")
            if sd and ed:
                try:
                    if pd.Timestamp(sd) > pd.Timestamp(ed):
                        out.append(f"{t}: view start date is after its end date; this view may never apply.")
                except Exception:
                    out.append(f"{t}: could not parse the view's date range.")
        return out

    def run_monte_carlo(self, mu, sigma, days=252, n_sims=5000, n_samples=3, seed=42):
        rng = np.random.default_rng(seed)
        dt = 1 / 252
        paths = np.zeros((days, n_sims))
        paths[0] = 100
        for t in range(1, days):
            z = rng.standard_normal(n_sims)
            paths[t] = paths[t - 1] * np.exp((mu - 0.5 * sigma ** 2) * dt + sigma * np.sqrt(dt) * z)
        n_samples = int(min(n_samples, n_sims))
        random_indices = rng.choice(n_sims, n_samples, replace=False)
        return {
            "days": list(range(days)),
            "p05": np.percentile(paths, 5, axis=1).tolist(),
            "p25": np.percentile(paths, 25, axis=1).tolist(),
            "p50": np.percentile(paths, 50, axis=1).tolist(),
            "p75": np.percentile(paths, 75, axis=1).tolist(),
            "p95": np.percentile(paths, 95, axis=1).tolist(),
            "sample_paths": paths[:, random_indices].T.tolist(),
            "simulation_count": n_sims,
        }

    # ------------------------------------------------------------ backtest
    def run_backtest(self, start_date: str, end_date: str, user_views: list, initial_capital=10000.0,
                     include_benchmarks=True, overlay=True, return_series=False):
        """Walk-forward backtest on unified netted-turnover ledger (EXEC_LAG=1)."""
        try:
            ts_start, ts_end = pd.Timestamp(start_date), pd.Timestamp(end_date)
        except Exception:
            return {"error": "Invalid date format. Please use YYYY-MM-DD."}
        if ts_start >= ts_end:
            return {"error": "Start date must be before end date."}

        input_warnings = self._validate_views(user_views)
        idx = self.asset_prices.index
        start_pos = max(int(idx.searchsorted(ts_start)), TRAIN_WINDOW + 1)
        end_pos = int(idx.searchsorted(ts_end, side="right"))
        if end_pos - start_pos < 2 + EXEC_LAG:
            return {"error": "No simulation data generated"}

        port_rets, snaps, turnover_ann, exposure, sleeves = self._simulate_unified(
            start_pos, end_pos, user_views=user_views, overlay=overlay,
        )
        if port_rets.empty:
            return {"error": "No simulation data generated"}

        dates = port_rets.index
        spy_rets = self.market_prices.pct_change().reindex(dates).fillna(0.0)
        rf = self.rf_daily

        port_curve = (1 + port_rets).cumprod() * initial_capital
        spy_curve = (1 + spy_rets).cumprod() * initial_capital
        df_res = pd.DataFrame({"Portfolio": port_curve, "SPY": spy_curve})

        # ---- yearly table
        year_end_vals = df_res.resample("YE").last()
        start_row = pd.DataFrame({"Portfolio": initial_capital, "SPY": initial_capital},
                                 index=[df_res.index[0] - pd.Timedelta(days=1)])
        yearly_res = pd.concat([start_row, year_end_vals]).pct_change().dropna()
        yearly_table = []
        for dt, row in yearly_res.iterrows():
            in_year = [w for (wd, w) in snaps if wd.year == dt.year]
            holdings_str = "T-bills"
            if in_year:
                top_3 = pd.DataFrame(in_year).mean().sort_values(ascending=False).head(3)
                parts = [f"{t}({w:.0%})" for t, w in top_3.items() if w > 0.01]
                holdings_str = " ".join(parts) or holdings_str
            yearly_table.append({
                "year": dt.year,
                "portfolio": row["Portfolio"],
                "spy": row["SPY"],
                "diff": row["Portfolio"] - row["SPY"],
                "top_holdings": holdings_str,
                "avg_exposure": float(exposure[exposure.index.year == dt.year].mean()),
            })

        m_port = perf_metrics(port_rets, rf)
        m_spy = perf_metrics(spy_rets, rf)
        rf_ann = float(rf.reindex(dates).mean() * 252)

        # ---- benchmarks (same dates, same EXEC_LAG=1, same 5 bps costs)
        benchmarks = []
        series = {}
        if include_benchmarks:
            def add(name, rets, note):
                r = rets.reindex(dates).fillna(0.0)
                m = perf_metrics(r, rf)
                if m:
                    benchmarks.append({"name": name, "note": note, **m})
                    series[name] = r

            add(
                "Black-Litterman (this model)",
                port_rets,
                "50% vol-managed SPY + 50% DM-AAA multi-asset"
                + (" + user views" if user_views else ""),
            )
            add("SPY buy & hold", spy_rets, "The US equity market")

            if VOL_TARGET is not None:
                spy_vt, _, _, _, _ = self._simulate_unified(
                    start_pos, end_pos, user_views=(), core_weight=1.0, overlay=True,
                )
                add("SPY with the same vol overlay", spy_vt, "100% Core sleeve (10% vol target)")

            tac_only, _, _, _, _ = self._simulate_unified(
                start_pos, end_pos, user_views=(), core_weight=0.0, overlay=False,
            )
            add("Tactical Dual-Momentum (no core)", tac_only, "100% DM-AAA multi-asset sleeve")

            positions = month_end_positions(idx, start_pos, end_pos)
            px = self.asset_prices[self.tickers]
            ew = pd.Series(1.0 / len(self.tickers), index=self.tickers)
            ew_rets, _, _ = self.simulate_schedule(
                px, [(i, ew) for i in positions], end_pos, rf_daily=rf, exec_lag=EXEC_LAG,
            )
            add("Equal-weight multi-asset", ew_rets, "1/N across the 9 ETFs, monthly rebalanced")

            if self.bond_prices is not None and self.bond_prices.iloc[:end_pos].notna().any():
                sb = pd.concat([self.market_prices.rename("SPY"), self.bond_prices.rename(BOND_TICKER)],
                               axis=1).ffill()
                if sb.iloc[start_pos - 1:end_pos].notna().all().all():
                    w6040 = pd.Series({"SPY": 0.6, BOND_TICKER: 0.4})
                    r6040, _, _ = self.simulate_schedule(
                        sb, [(i, w6040) for i in positions], end_pos, rf_daily=rf, exec_lag=EXEC_LAG,
                    )
                    add("60/40 SPY / IEF", r6040, "Classic balanced portfolio")

                    w4555 = pd.Series({"SPY": 0.45, BOND_TICKER: 0.55})
                    r4555, _, _ = self.simulate_schedule(
                        sb, [(i, w4555) for i in positions], end_pos, rf_daily=rf, exec_lag=EXEC_LAG,
                    )
                    add("Risk-matched 45/55 SPY / IEF", r4555, "Static mix matched to ~8.5% vol")

        total_return, spy_total_return = m_port["total_return"], m_spy["total_return"]
        verb = "outperformed" if total_return >= spy_total_return else "underperformed"
        summary = (
            f"From {dates[0].date()} to {dates[-1].date()}, the strategy returned "
            f"{total_return:.1%} versus {spy_total_return:.1%} for SPY - it {verb} the benchmark by "
            f"{abs(total_return - spy_total_return):.1%}. Risk-adjusted, its Sharpe was "
            f"{m_port['sharpe']:.2f} (SPY {m_spy['sharpe']:.2f}) with a max drawdown of "
            f"{m_port['max_dd']:.1%} (SPY {m_spy['max_dd']:.1%}). Average exposure was "
            f"{exposure.mean():.0%} ({sleeves['equity'].mean():.0%} equity, "
            f"{sleeves['bond'].mean():.0%} bonds, {sleeves['real'].mean():.0%} real assets)."
        )

        out = {
            "dates": [str(d.date()) for d in dates],
            "portfolio": port_curve.tolist(),
            "spy": spy_curve.tolist(),
            "overlay": bool(overlay and VOL_TARGET is not None),
            "metrics": {
                "total_return": total_return,
                "spy_total_return": spy_total_return,
                "cagr": m_port["cagr"],
                "spy_cagr": m_spy["cagr"],
                "sharpe": m_port["sharpe"],
                "spy_sharpe": m_spy["sharpe"],
                "max_dd": m_port["max_dd"],
                "spy_max_dd": m_spy["max_dd"],
                "volatility": m_port["volatility"],
                "spy_volatility": m_spy["volatility"],
                "risk_free": rf_ann,
                "avg_exposure": float(exposure.mean()),
                "avg_equity_exposure": float(sleeves["equity"].mean()),
                "avg_bond_exposure": float(sleeves["bond"].mean()),
                "avg_real_exposure": float(sleeves["real"].mean()),
                "sector_turnover": turnover_ann,
                "turnover": turnover_ann,
                "ml_active_share": 0.0,
            },
            "benchmarks": benchmarks,
            "yearly_table": yearly_table,
            "summary": summary,
            "warnings": input_warnings,
        }
        if return_series:
            series["SPY buy & hold"] = spy_rets
            out["series"] = series
            out["rf_daily"] = rf.reindex(dates).ffill()
        return out
