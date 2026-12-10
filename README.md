# Black-Litterman Multi-Asset Allocation Engine (`bl-4.0`)

![Python](https://img.shields.io/badge/Python-3.11%2B-blue)
![React](https://img.shields.io/badge/React-18-blue)
![FastAPI](https://img.shields.io/badge/FastAPI-0.109-green)
![Status](https://img.shields.io/badge/Status-Live-success)

A **9-ETF multi-asset Core + Tactical** portfolio optimization engine (`bl-4.0`)
with **Black-Litterman** discretionary user views, built to protect capital across
both equity crashes (2008, 2020) and rising-rate / inflation shocks (2022) while
staying genuinely usable for real-world portfolio allocation.

**Live demo:** [https://black-litterman-app.vercel.app](https://black-litterman-app.vercel.app).
The backend runs on a free instance that sleeps when idle; opening the site wakes it
(cold start takes ~60s, then requests are fast).

> **Full Research History:** Every hypothesis tested—including why flat ERC (`bl-3.0`)
> and Hierarchical Risk Parity (HRP) failed in 2022–2026 and were rejected—is
> documented in [`docs/research/RESEARCH_LOG.md`](docs/research/RESEARCH_LOG.md).

---

## How the model works (`bl-4.0`)

### 1. Universe (9 Liquid ETFs + T-Bills, Zero Splicing)
All 9 risky ETFs have continuous live history since February 2006 (no back-filling):
- **Equities:** `SPY` (US), `EFA` (Int'l Developed), `EEM` (Emerging Markets), `VNQ` (US REITs)
- **Rates & Inflation:** `IEF` (7–10y US Treasuries), `TLT` (20+y US Treasuries), `TIP` (US TIPS)
- **Real Assets:** `GLD` (Gold), `DBC` (Broad Commodities)
- **Cash sleeve:** US 13-week T-bills (`^IRX`, lagged 1 trading day)

### 2. Core + Tactical Anchor (Default Empty-View Portfolio)
- **50% Core Sleeve (Volatility-Managed SPY):** Scales US equity exposure so trailing
  21-day realized volatility stays near **10% annualized** (capped at 1.0×, no leverage,
  5-pt no-trade band). Excess risk sits in T-bills.
- **50% Tactical Sleeve (Dual-Momentum Adaptive Asset Allocation):** Every month-end,
  ranks all 9 ETFs by blended `{3m, 6m, 12m}` Sharpe momentum (average compounded excess
  return over T-bills divided by 63-day realized vol), selects the **Top-4** with 1-rank
  hysteresis, weights them by inverse 63-day volatility, and moves any selected ETF with
  non-positive average excess return over T-bills into cash.
- **Unified Netted Ledger & Next-Close Execution (`EXEC_LAG = 1`):** Both sleeves
  combine into one portfolio target so opposite `SPY` trades net out before costs.
  Decisions made after close $t-1$ fill at close $t$ (`EXEC_LAG = 1`), with a 5% L1
  turnover skip threshold and 5 bps one-way transaction costs on all risky ETF buys+sells
  (also stress-tested at 10 bps).

### 3. Discretionary Black-Litterman User Views
Users can add absolute (`GLD +5% over equilibrium`) or relative (`SPY beats EFA by 4%`)
views on the Dashboard or Backtest page. With risky anchor $x_0$ (NAV fractions summing
to $b = \sum x_0$, cash $= 1 - b$), the engine solves in normalized risky weights
$u_0 = x_0 / b$ using a 252-day Ledoit-Wolf covariance $\Sigma$, effective risk aversion
$\delta_{\text{eff}} = b\delta$, prior $\pi = \delta_{\text{eff}}\Sigma u_0$,
He-Litterman posterior $\mu_{\text{BL}}$, and a fixed-$\Sigma$ long-only QP (`|u - u_0| <= 15%`),
then scales back by $b$. Empty or neutral ($Q = P\pi$) views return $x_0$ exactly.

---

## Results (Backtest, Net of Costs, `EXEC_LAG = 1`)

All strategies are evaluated on identical dates (`2007-02-08` to `2026-12-08`), next-close
execution (`EXEC_LAG = 1`), lagged `^IRX` T-bill accrual, and 5 bps one-way costs on
risky ETF turnover (10 bps stress test also reported in `RESEARCH_LOG.md`).

> **Honest Disclosure:** `2022–2026` was previously inspected for earlier models (`bl-2.0`
> and the rejected `bl-3.0`), so `2022–2026` numbers for `bl-4.0` (config `f60ceecf888d`)
> are a **previously inspected, post-hoc regime stress test**. Every hold-out run is
> permanently logged in [`backend/research_holdout_log.jsonl`](backend/research_holdout_log.jsonl).
> True out-of-sample validation begins prospectively on the `track-record` branch.

| Period | Strategy | CAGR | Vol | Sharpe | Max DD |
|---|---|---:|---:|---:|---:|
| **Dev 2007–2021** | **`bl-4.0` Core + Tactical (this model)** | **7.6%** | **8.2%** | **0.84** | **-11.5%** |
| | Tactical Dual-Momentum (no core) | 7.2% | 8.9% | 0.74 | -12.5% |
| | SPY + 10% vol overlay (core only) | 7.5% | 10.4% | 0.68 | -24.1% |
| | 60/40 SPY / IEF | 8.8% | 10.9% | 0.76 | -31.7% |
| | Risk-matched 45/55 SPY / IEF | 7.9% | 7.9% | 0.90 | -21.9% |
| | SPY buy & hold | 10.5% | 20.3% | 0.56 | -55.2% |
| **Post-Hoc 2022–2026** | **`bl-4.0` Core + Tactical (this model)** | **8.5%** | **9.7%** | **0.48** | **-9.1%** |
| *(config `f60ceecf888d`)* | Tactical Dual-Momentum (no core) | 8.2% | 10.3% | 0.43 | -10.8% |
| | SPY + 10% vol overlay (core only) | 8.0% | 10.7% | 0.40 | -12.2% |
| | 60/40 SPY / IEF | 5.7% | 11.2% | 0.19 | -21.0% |
| | Risk-matched 45/55 SPY / IEF | 3.9% | 9.3% | 0.03 | -19.7% |
| | SPY buy & hold | 10.2% | 17.5% | 0.41 | -24.5% |
| **Full 20 Years 2007–2026** | **`bl-4.0` Core + Tactical (5 bps / 10 bps)** | **7.7% / 7.6%** | **8.6%** | **0.73 / 0.71** | **-11.5%** |
| | Risk-matched 45/55 SPY / IEF | 6.9% | 8.3% | 0.66 | -21.9% |
| | `bl-2.1` incumbent (11 US sectors) | 8.0% | 10.2% | 0.66 | -25.7% |
| | 60/40 SPY / IEF | 8.0% | 11.0% | 0.61 | -31.7% |
| | SPY buy & hold | 10.4% | 19.6% | 0.53 | -55.2% |

**Block-bootstrap 90% Sharpe-difference intervals (`bl-4.0`, 2,000 resamples, 21-day blocks):**

| Comparison | Dev 2007–2021 (5 bps) | Post-Hoc 2022–2026 (5 bps) | Full 20 Years (10 bps) |
|---|---|---|---|
| `bl-4.0` vs SPY buy & hold | +0.28 (-0.03 to +0.56, 93% > 0) | +0.06 (-0.31 to +0.44, 60% > 0) | +0.18 (-0.06 to +0.42, 89% > 0) |
| `bl-4.0` vs SPY + 10% vol overlay | +0.16 (-0.04 to +0.38, 89% > 0) | +0.07 (-0.20 to +0.36, 67% > 0) | +0.12 (-0.05 to +0.30, 88% > 0) |
| `bl-4.0` vs Tactical DM (no core) | +0.10 (-0.15 to +0.34, 76% > 0) | +0.04 (-0.25 to +0.33, 60% > 0) | +0.07 (-0.13 to +0.26, 71% > 0) |
| `bl-4.0` vs 60/40 SPY / IEF | +0.08 (-0.22 to +0.36, 65% > 0) | +0.28 (-0.13 to +0.70, 87% > 0) | +0.10 (-0.14 to +0.32, 75% > 0) |
| `bl-4.0` vs Risk-matched 45/55 | -0.07 (-0.38 to +0.23, 35% > 0) | +0.44 (-0.04 to +0.92, 94% > 0) | +0.05 (-0.20 to +0.29, 61% > 0) |

**What these numbers support:**
- **Dramatic drawdown compression across every major shock:** -11.5% worst drawdown over
  20 years (GFC 2008: -9.6%, COVID 2020: -11.5%, Rate Shock 2022: -8.2%) vs -55.2% for
  SPY, -31.7% for 60/40, and -21.9% for risk-matched 45/55, with max underwater time cut
  to 464 trading days (vs 1,223 for SPY and 745 for 60/40).
- **Dynamic regime adaptation:** Bond exposure shifted automatically from 23% in
  2007–2021 down to 4% in 2022–2026 while real assets (`GLD`/`DBC`) doubled from 5% to 10%.
- **Honest caveats:** Turnover averages ~3.17×/yr (~16 bps/yr at 5 bps, ~32 bps/yr at
  10 bps) and is best suited for tax-advantaged accounts; `DBC` issues a US Schedule K-1
  (omitting `DBC` still yields 0.71 / 0.69 20-year Sharpe and -9.0% 2022–2026 MaxDD).
  Statistical Sharpe-difference intervals over 20 years remain wide; the live track
  record is the true prospective test.

---

## Live track record

`.github/workflows/track-record.yml` runs every weekday after the US close and appends
`BLEngine.live_state()` to `backend/track_record/recommendations-bl-4.0.csv` on the
`track-record` branch. It requires fresh prices for all nine ETFs from the most
recent US market close and never fills in a missed session retroactively.
The [original sector-model record](https://github.com/nimamaliev/black-litterman-app/blob/track-record/backend/track_record/recommendations.csv)
is preserved unchanged and is not included in the v4.0 performance chart.

## Tech stack

- **Backend:** Python, FastAPI, NumPy, pandas, SciPy, cvxpy, PyPortfolioOpt (Ledoit-Wolf).
- **Frontend:** React, Vite, Recharts, Tailwind CSS.
- **Data:** Yahoo Finance (`yfinance`), cached in `backend/app/data/prices.parquet`.

## Running locally

```bash
cd backend
pip install -r requirements.txt
python main.py                 # API on :8000
pytest -q                      # unit tests (synthetic data, no network)
python research.py             # dev-period sweeps and bootstrap intervals
python research.py --holdout   # also evaluates 2022+ (logged)

cd frontend
npm install
npm run dev
```
