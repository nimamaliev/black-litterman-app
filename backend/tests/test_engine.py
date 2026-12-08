"""Unit tests for the Multi-Asset Core + Tactical Black-Litterman engine (bl-4.0).

Run from the backend/ directory:

    cd backend
    pytest -q

These tests use synthetic price data, so they do NOT hit the network.
"""

import numpy as np
import pandas as pd
import pytest

import app.engine as eng
from app.engine import (
    ASSETS,
    BLEngine,
    clamp,
    inverse_vol_anchor,
    tactical_dm_weights,
    market_equilibrium,
    bl_posterior,
    optimize_weights,
    view_omega,
    apply_vol_overlay,
    calc_max_drawdown,
    MANUAL_EXTRA_CAP,
    CONF_CAP_HI,
)

TICKERS = list(ASSETS)


@pytest.fixture
def synthetic_prices():
    """Network-free 9-ETF multi-asset price panel (SPY..DBC + ^IRX)."""
    rng = np.random.default_rng(7)
    n_days = 1100
    dates = pd.bdate_range("2016-01-04", periods=n_days)
    eq_factor = rng.normal(0.00045, 0.010, n_days)
    rate_factor = rng.normal(0.00015, 0.004, n_days)
    real_factor = rng.normal(0.00025, 0.009, n_days)

    rets = pd.DataFrame({
        "SPY": 1.0 * eq_factor + rng.normal(0.0001, 0.003, n_days),
        "EFA": 0.9 * eq_factor + rng.normal(0.0, 0.005, n_days),
        "EEM": 1.1 * eq_factor + rng.normal(0.0, 0.007, n_days),
        "VNQ": 0.8 * eq_factor + 0.3 * rate_factor + rng.normal(0.0, 0.005, n_days),
        "IEF": -0.15 * eq_factor + 1.0 * rate_factor + rng.normal(0.0, 0.0015, n_days),
        "TLT": -0.25 * eq_factor + 2.2 * rate_factor + rng.normal(0.0, 0.003, n_days),
        "TIP": -0.05 * eq_factor + 0.9 * rate_factor + rng.normal(0.0, 0.0015, n_days),
        "GLD": 0.05 * eq_factor + 0.2 * rate_factor + 0.9 * real_factor,
        "DBC": 0.25 * eq_factor - 0.1 * rate_factor + 1.0 * real_factor,
    }, index=dates)

    data = {s: 100.0 * np.exp(np.cumsum(rets[s])) for s in TICKERS}
    data["^IRX"] = np.full(n_days, 2.0)  # quoted as annual percentage yield
    return pd.DataFrame(data, index=dates)


@pytest.fixture
def engine(synthetic_prices):
    return BLEngine(synthetic_prices)


def _prior(engine):
    train = engine.asset_prices.iloc[-252:]
    anchor = pd.Series(1.0 / len(TICKERS), index=TICKERS) * 0.80  # 80% risky, 20% cash
    return market_equilibrium(train, anchor)


# --- Pure helpers ------------------------------------------------------------

def test_clamp():
    assert clamp(5, 0, 10) == 5
    assert clamp(-3, 0, 10) == 0
    assert clamp(42, 0, 10) == 10


def test_inverse_vol_anchor_sums_to_one_and_favours_low_vol():
    cov = pd.DataFrame(np.diag([0.04, 0.01, 0.09]), index=list("ABC"), columns=list("ABC"))
    w = inverse_vol_anchor(cov)
    assert abs(w.sum() - 1.0) < 1e-9
    assert w["B"] > w["A"] > w["C"]


def test_calc_max_drawdown():
    assert abs(calc_max_drawdown(pd.Series([100, 120, 90, 110])) + 0.25) < 1e-9
    assert calc_max_drawdown(pd.Series([1.0, 2.0, 3.0, 4.0])) == 0.0


def test_tactical_dm_weights_gates_negative_assets_to_cash(engine):
    # All-falling prices should yield zero risky weights (100% T-bills)
    falling = pd.DataFrame(
        {t: np.linspace(200.0, 100.0, 300) for t in TICKERS},
        index=pd.bdate_range("2020-01-01", periods=300),
    )
    rf = pd.Series(0.02 / 252.0, index=falling.index)
    w, sel = tactical_dm_weights(falling, rf)
    assert len(sel) == eng.TAC_TOP_K
    assert float(w.sum()) == 0.0


# --- Black-Litterman risky-budget core ---------------------------------------

def test_equilibrium_pi_reverse_optimised_and_risky_budget_consistent(engine):
    S, delta_eff, pi, u0, b = _prior(engine)
    assert b == pytest.approx(0.80)
    assert abs(u0.sum() - 1.0) < 1e-9
    assert np.allclose(pi.values, delta_eff * S.values @ u0.values)


def test_no_views_and_neutral_view_return_exact_anchor(engine):
    S, delta_eff, pi, u0, b = _prior(engine)
    # 1) Empty views
    mu_empty, _ = bl_posterior(pi, S, None, np.array([]), None)
    assert np.allclose(mu_empty.values, pi.values)
    w_empty = optimize_weights(mu_empty, S, delta_eff, u0)
    assert np.allclose(w_empty.values, u0.values, atol=2e-3)

    # 2) Neutral view (Q = P @ pi) must produce zero tilt
    p = np.zeros(len(S))
    p[S.index.get_loc("GLD")] = 1.0
    p[S.index.get_loc("SPY")] = -1.0
    q_neutral = np.array([float(p @ pi.values)])
    om = np.array([[view_omega(p, S.values, 0.7)]])
    mu_neu, _ = bl_posterior(pi, S, p[None, :], q_neutral, om)
    assert np.allclose(mu_neu.values, pi.values, atol=1e-12)
    w_neu = optimize_weights(mu_neu, S, delta_eff, u0)
    assert np.allclose(w_neu.values, u0.values, atol=2e-3)


def test_all_cash_anchor_handled_safely(engine):
    zero_anchor = pd.Series(0.0, index=TICKERS)
    d = engine._apply_user_views(len(engine.asset_prices), zero_anchor,
                                 user_views=[{"ticker": "GLD", "value": 0.10, "confidence": 0.8}])
    assert d["risky_budget"] == 0.0
    assert float(d["weights_nav"].sum()) == 0.0


def test_posterior_moves_toward_view_more_with_higher_confidence(engine):
    S, _, pi, _, _ = _prior(engine)
    p = np.zeros(len(S))
    p[S.index.get_loc("GLD")] = 1.0
    q = float(pi["GLD"]) + 0.10
    mu_lo, _ = bl_posterior(pi, S, p[None, :], np.array([q]), np.array([[view_omega(p, S.values, 0.2)]]))
    mu_hi, _ = bl_posterior(pi, S, p[None, :], np.array([q]), np.array([[view_omega(p, S.values, 0.8)]]))
    assert pi["GLD"] < mu_lo["GLD"] < mu_hi["GLD"] < q + 1e-9


def test_tau_does_not_change_posterior_mean_or_weights(engine):
    S, delta_eff, pi, u0, _ = _prior(engine)
    p = np.zeros(len(S))
    p[S.index.get_loc("GLD")] = 1.0
    p[S.index.get_loc("SPY")] = -1.0
    q = np.array([float(p @ pi.values) + 0.05])
    out = []
    for tau in (0.01, 0.05, 0.5):
        om = np.array([[view_omega(p, S.values, 0.6, tau)]])
        mu, S_post = bl_posterior(pi, S, p[None, :], q, om, tau)
        out.append((mu, optimize_weights(mu, S, delta_eff, u0), S_post))
    for mu, w, _ in out[1:]:
        assert np.allclose(mu.values, out[0][0].values, atol=1e-12)
        assert np.allclose(w.values, out[0][1].values, atol=1e-6)
    assert out[2][2].loc["GLD", "GLD"] > out[0][2].loc["GLD", "GLD"]


def test_relative_view_tilts_long_leg_up_and_short_leg_down(engine):
    S, delta_eff, pi, u0, _ = _prior(engine)
    p = np.zeros(len(S))
    p[S.index.get_loc("GLD")] = 1.0
    p[S.index.get_loc("SPY")] = -1.0
    q = float(p @ pi.values) + 0.05
    mu, _ = bl_posterior(pi, S, p[None, :], np.array([q]), np.array([[view_omega(p, S.values, 0.6)]]))
    w = optimize_weights(mu, S, delta_eff, u0)
    assert w["GLD"] > u0["GLD"]
    assert w["SPY"] < u0["SPY"]


def test_optimizer_respects_cap_and_active_limit(engine):
    S, delta_eff, pi, u0, _ = _prior(engine)
    mu = pi.copy()
    mu["GLD"] += 0.50
    w = optimize_weights(mu, S, delta_eff, u0, max_weight=0.65, active_limit=0.15)
    assert abs(w.sum() - 1.0) < 1e-6
    assert w.min() >= -1e-9
    assert (w - u0).abs().max() <= 0.15 + 1e-4
    assert w.max() <= max(0.65, u0.max()) + 1e-4


def test_vol_overlay_cuts_exposure_when_vol_spikes():
    idx = pd.bdate_range("2020-01-01", periods=120)
    rng = np.random.default_rng(1)
    calm = rng.normal(0, 0.002, 60)
    wild = rng.normal(0, 0.04, 60)
    rets = pd.Series(np.concatenate([calm, wild]), index=idx)
    rf = pd.Series(0.0, index=idx)
    _, exposure = apply_vol_overlay(rets, rf, target=0.10, lookback=21, band=0.0, cost=0.0, exec_lag=1)
    assert exposure.iloc[50] == pytest.approx(1.0)
    assert exposure.iloc[-1] < 0.35
    assert exposure.iloc[0] == 1.0


def test_vol_overlay_charges_costs():
    idx = pd.bdate_range("2020-01-01", periods=80)
    rets = pd.Series(np.r_[np.full(40, 0.001), np.tile([0.03, -0.03], 20)], index=idx)
    rf = pd.Series(0.0, index=idx)
    free, e1 = apply_vol_overlay(rets, rf, target=0.10, band=0.0, cost=0.0, exec_lag=1)
    paid, e2 = apply_vol_overlay(rets, rf, target=0.10, band=0.0, cost=0.001, exec_lag=1)
    assert (e1 == e2).all()
    assert paid.sum() < free.sum()


# --- Simulation mechanics ----------------------------------------------------

def test_simulate_schedule_is_contiguous_and_charges_full_turnover():
    idx = pd.bdate_range("2020-01-01", periods=10)
    prices = pd.DataFrame({"A": np.linspace(100, 109, 10), "B": np.full(10, 50.0)}, index=idx)
    w_a = pd.Series({"A": 1.0, "B": 0.0})
    w_b = pd.Series({"A": 0.0, "B": 1.0})
    rets, _, _ = BLEngine.simulate_schedule(prices, [(1, w_a), (5, w_b)], end_pos=10,
                                            skip_threshold=0.0, cost=0.001, exec_lag=0)
    assert list(rets.index) == list(idx[1:])
    assert rets.iloc[0] == pytest.approx(prices["A"].iloc[1] / prices["A"].iloc[0] - 1 - 0.001)
    assert rets.iloc[4] == pytest.approx(0.0 - 0.002)


def test_skipped_rebalances_keep_drifting():
    idx = pd.bdate_range("2020-01-01", periods=9)
    prices = pd.DataFrame({"A": 100 * 1.1 ** np.arange(9), "B": np.full(9, 100.0)}, index=idx)
    w = pd.Series({"A": 0.5, "B": 0.5})
    rets, _, _ = BLEngine.simulate_schedule(prices, [(1, w), (4, w), (7, w)], end_pos=9,
                                            skip_threshold=0.5, cost=0.0, exec_lag=0)
    buy_hold = (prices / prices.iloc[0] * 0.5).sum(axis=1).pct_change().iloc[1:]
    assert np.allclose(rets.values, buy_hold.values, atol=1e-12)


def test_exec_lag_one_has_zero_same_day_lookahead(synthetic_prices):
    """Changing price at day t must not alter weights held during day t."""
    e1 = BLEngine(synthetic_prices)
    tampered = synthetic_prices.copy()
    t = 900
    tampered.iloc[t:, :len(TICKERS)] *= 1.5
    e2 = BLEngine(tampered)
    s1 = e1.live_state(end_pos=t)
    s2 = e2.live_state(end_pos=t)
    assert np.allclose(s1["held_weights"].values, s2["held_weights"].values, atol=1e-12)
    assert s1["invested"] == pytest.approx(s2["invested"], abs=1e-12)


# --- Full pipelines ----------------------------------------------------------

def test_run_scenario_structure(engine):
    result = engine.run_scenario([{"ticker": "GLD", "value": 0.10, "confidence": 0.7}])
    assert "error" not in result
    w = result["weights"]
    assert abs(sum(w.values()) - 1.0) < 1e-3
    for key in ("expected_return", "volatility", "risk_free"):
        assert key in result["metrics"]
    assert abs(sum(result["equilibrium_weights"].values()) - 1.0) < 1e-6
    assert any(v["source"] == "user" for v in result["views"])
    assert isinstance(result["summary"], str) and result["summary"]


def test_run_scenario_relative_user_view(engine):
    eng_views = [{"ticker": "GLD", "versus": "SPY", "value": 0.10, "confidence": 0.8}]
    base = engine.run_scenario([])
    tilted = engine.run_scenario(eng_views)
    assert tilted["weights"]["GLD"] > base["weights"]["GLD"]
    assert tilted["weights"]["SPY"] < base["weights"]["SPY"]
    assert tilted["applied_scenarios"] == ["GLD vs SPY +10.0%"]


def test_run_scenario_warns_on_capped_and_unknown_inputs(engine):
    result = engine.run_scenario([
        {"ticker": "SPY", "value": 0.99, "confidence": 0.99},
        {"ticker": "ZZZZ", "value": 0.05, "confidence": 0.5},
    ])
    assert "error" not in result
    assert any("capped" in w for w in result["warnings"])
    assert any("ZZZZ" in w for w in result["warnings"])
    assert MANUAL_EXTRA_CAP < 0.99 and CONF_CAP_HI < 0.99


def test_run_backtest_structure_and_benchmarks(engine):
    result = engine.run_backtest("2018-06-01", "2020-06-01", [])
    assert "error" not in result
    assert len(result["dates"]) > 0
    for key in ("sharpe", "max_dd", "volatility", "risk_free", "avg_exposure",
                "avg_equity_exposure", "avg_bond_exposure", "avg_real_exposure", "cagr"):
        assert key in result["metrics"]
    names = {b["name"] for b in result["benchmarks"]}
    assert {
        "Black-Litterman (this model)",
        "SPY buy & hold",
        "SPY with the same vol overlay",
        "Tactical Dual-Momentum (no core)",
        "Equal-weight multi-asset",
        "60/40 SPY / IEF",
        "Risk-matched 45/55 SPY / IEF",
    } <= names


def test_run_backtest_rejects_inverted_dates(engine):
    assert "error" in engine.run_backtest("2020-01-01", "2019-01-01", [])


def test_live_state_exact_parity_with_backtest(engine):
    """Verify live_state(end_pos=n-1) held over the last day matches backtest return."""
    n = len(engine.asset_prices)
    s1 = engine.live_state(end_pos=n - 1)
    s2 = engine.live_state(end_pos=n)
    assert s1 is not None and s2 is not None
    assert abs(s2["held_weights"].sum() - 1.0) < 1e-6 or s2["invested"] == 0.0
    assert 0.0 <= s2["invested"] <= 1.0

    last_date = str(engine.asset_prices.index[-1].date())
    bt = engine.run_backtest(eng.LIVE_ANCHOR_DATE, last_date, [], include_benchmarks=False, return_series=True)
    r_assets = engine.asset_prices[engine.tickers].iloc[n - 1] / engine.asset_prices[engine.tickers].iloc[n - 2] - 1.0
    r_f = float(engine.rf_daily.iloc[n - 1])
    inv = s1["invested"]
    w = s1["held_weights"]
    expected_gross = inv * float((w * r_assets).sum()) + (1.0 - inv) * r_f
    actual_last = float(bt["portfolio"][-1] / bt["portfolio"][-2] - 1.0)
    assert abs(actual_last - expected_gross) <= 0.001

    rec = engine.run_scenario([])
    assert rec["exposure"]["invested"] == pytest.approx(s2["invested"])
    assert rec["live"]["as_of"] == s2["as_of"]
    rf = rec["metrics"]["risk_free"]
    exp = rec["exposure"]["invested"]
    assert rec["metrics"]["invested_expected_return"] == pytest.approx(
        exp * (rec["metrics"]["expected_return"] - rf) + rf
    )
    assert rec["metrics"]["invested_volatility"] == pytest.approx(
        exp * rec["metrics"]["volatility"]
    )


def test_invalid_dates_do_not_raise(engine):
    assert "error" in engine.run_scenario([], target_date="not-a-date")
    res = engine.run_backtest(
        "2018-06-01",
        "2019-06-01",
        [{"ticker": "SPY", "value": 0.05, "confidence": 0.5, "start_date": "bad", "end_date": "also-bad"}],
        include_benchmarks=False,
    )
    assert "error" not in res
    assert any("could not parse" in w for w in res["warnings"])


def test_irx_leading_gap_never_backfills_future_quotes(synthetic_prices):
    px1 = synthetic_prices.copy()
    px2 = synthetic_prices.copy()
    # Leading gap in ^IRX for first 10 days; change the first observed quote at day 10
    px1.iloc[:10, px1.columns.get_loc("^IRX")] = np.nan
    px2.iloc[:10, px2.columns.get_loc("^IRX")] = np.nan
    px1.iloc[10:, px1.columns.get_loc("^IRX")] = 1.0
    px2.iloc[10:, px2.columns.get_loc("^IRX")] = 9.0
    e1 = BLEngine(px1)
    e2 = BLEngine(px2)
    # Days 0..10 must not be affected by the future quote at day 10
    assert np.allclose(e1.rf_daily.iloc[:11].values, e2.rf_daily.iloc[:11].values, atol=1e-12)


def test_scenario_empty_and_neutral_views_match_live_held_weights(engine):
    base = engine.run_scenario([])
    live = engine.live_state()
    for t in engine.tickers:
        assert base["weights"][t] == pytest.approx(float(live["held_weights"][t]), abs=1e-9)

    # A view with value == 0.0 (Q = P @ pi) must return identical weights to empty views
    neutral = engine.run_scenario([{"ticker": "GLD", "versus": "SPY", "value": 0.0, "confidence": 0.7}])
    for t in engine.tickers:
        assert neutral["weights"][t] == pytest.approx(base["weights"][t], abs=1e-12)
