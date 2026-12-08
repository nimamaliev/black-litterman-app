# Quantitative Strategy Research Log

This document records the complete chronological history of research hypotheses,
literature findings, ablation experiments, adversarial reviews (with `gpt-6.2-sol`),
failures, rejections, and the final architecture selected for production (`bl-4.0`).

---

## 1. Baseline Incumbent: `bl-2.1` (11 US SPDR Sector ETFs)

- **Architecture:** Returns-based style regression against SPY for prior weights, two
  cross-sectional relative views (`low_vol`, `mom_rev`), quarterly rebalance, 10%
  volatility-targeting overlay, 5 bps one-way cost.
- **Performance (2007–2021 dev / 2022–2026 hold-out):**
  - Dev 2007–2021: CAGR 8.8%, Vol 10.1%, Sharpe 0.81, MaxDD -23.7%.
  - Hold-out 2022–Jun 2026 (post-hoc): CAGR 8.8%, Vol 10.6%, Sharpe 0.48, MaxDD -12.7%.
  - Full 20-year (2007–2026, common 9-ETF dates): CAGR 8.0%, Vol 10.2%, Sharpe 0.66, MaxDD -25.7%.
- **Limitations:**
  1. Single-factor US equity universe (all 11 sectors correlate 0.7–0.95 in crises).
  2. Back-filled history (`VNQ -> XLRE`, `VOX -> XLC`) introduces splice artifacts.
  3. Cross-sectional sector views added no statistically detectable Sharpe over SPY with
     the same volatility overlay.

---

## 2. Experiment 1 (REJECTED): `bl-3.0` — 6-ETF Multi-Asset ERC + 6% Vol Overlay

- **Hypothesis:** Expand to 6 clean ETFs with full history back to 2005-01-03 (`SPY`,
  `EFA`, `IEF`, `TLT`, `TIP`, `GLD` + `^IRX`), use Equal Risk Contribution (ERC) prior,
  monthly rebalances, `EXEC_LAG = 1` next-close execution, combined-weight 5 bps cost,
  and a 6% volatility overlay.
- **Dev (2007–2021) findings:**
  - Flat ERC + 6% vol overlay (`bl-3.0`) reached **0.94 Sharpe** and **-10.8% MaxDD**
    (vs SPY 0.56 / -55.2%, `bl-2.1` 0.81 / -23.7%), falling 0.06 short of 1.00.
  - Adding Black-Litterman TSMOM views on top of ERC roughly tripled turnover (3.80× vs
    1.41×/yr) with zero paired Sharpe gain (`-0.00`, 90% CI `[-0.15, +0.14]`).
  - **GrowthEngine check (2007–2021):** Adding a 12-month SPY excess-return trend gate
    to cap leverage at 1.0× delivered identical Sharpe (0.71 vs 0.71, 90% CI `[-0.02, +0.03]`)
    with higher turnover (4.18× vs 3.72×/yr). `growth_engine.py` was left unchanged.
- **Single Hold-Out Run (2022–2026, logged as `48d3eb8ec921` in `backend/research_holdout_log.jsonl`):**
  - `bl-3.0`: CAGR **2.4%**, Vol 6.3%, **Sharpe -0.22**, MaxDD -13.7%, turnover 3.58×/yr.
  - Lost to SPY (0.41, diff `-0.63 [-1.19, -0.07]`, 4% of bootstrap resamples > 0) and
    even to unscaled ERC (-0.02, diff `-0.20 [-0.39, -0.02]`, 4% > 0).
- **Root Cause & Rejection:**
  - Flat ERC treated `IEF`, `TLT`, and `TIP` as 3 independent risk sources and allocated
    **49–60% of capital to US Treasuries/TIPS** with no absolute-momentum cash escape.
  - When rates rose sharply in 2022 and stock–bond correlation flipped positive, unhedged
    duration caused severe underperformance below T-bills, while the tight 6% vol overlay
    whipsawed on bond volatility spikes.
  - **Decision:** `bl-3.0` was **rejected** for production and its config ID retired.

---

## 3. Literature Survey & Institutional Multi-Regime Evidence

We surveyed academic and practitioner literature for long-only liquid ETF strategies
tested across both deflationary crashes (2008, 2020) and rising-rate/inflation shocks (2022):

1. **Honest Sharpe Ceiling (AQR, ReSolve, AllocateSmartly, Quantpedia):**
   - Unlevered long-only static / risk-parity ETFs: ~0.4–0.6 walk-forward net Sharpe.
   - Unlevered long-only tactical / trend-filtered ETFs across 2007–2025: ~0.6–0.85 net Sharpe.
   - Backtests claiming >1.0–1.2 unlevered almost always rely on the 1981–2020 secular
     bond bull market or hindsight canary tuning.
2. **Adaptive Asset Allocation (Butler, Philbrick & Gordillo 2012/2016):**
   - Broad 10-ETF global universe + momentum screen + risk-based weighting.
   - *2022 flaw:* Vanilla AAA lacked a T-bill absolute-momentum escape, suffering ~21% DD.
3. **Keller & Keuning (VAA 2017 / DAA 2018 / BAA 2022 / HAA 2023):**
   - *What worked:* Adding a T-bill (`BIL`) hurdle avoided the 2022 bond+equity crash.
   - *What broke in 2023–2025:* Binary all-or-nothing canary switches (`BND`/`VWO`)
     triggered persistent false alarms during the 2023–2025 equity recovery, stalling
     returns while generating 300–500%/yr turnover.
4. **Hierarchical Risk Parity (López de Prado 2016):**
   - Clusters correlated ETFs (`IEF, TLT, TIP`) into a single dendrogram branch.
   - *Key empirical surprise (tested below):* Recursive inverse-variance bisection STILL
     overweights low-variance bond clusters in dollar terms!
5. **Out-of-Sample Sharpe Optimization & Style Investing (Future Research Tracks):**
   - **Lassance (2026), *"Maximizing the Out-of-Sample Sharpe Ratio"*, Operations Research:**
     Derives analytical expectation and variance of the out-of-sample Sharpe ratio under
     estimation risk, showing that optimal portfolio combinations (blending low-estimation-risk
     anchors with return-seeking sleeves) outperform single-objective rules net of costs—directly
     motivating our Core + Tactical ensemble structure.
   - **Dickson (2016), *"Quantitative Style Investing"*:** Multi-factor equity style premia
     (Value, Momentum, Quality, Low-Vol, Size). Liquid US factor ETFs (`MTUM`, `QUAL`, `VLUE`,
     `USMV`) launched in 2011–2013, so they are excluded from the 2007–2026 GFC-inclusive
     backtest but represent a natural future research sleeve for the Growth or Equity Core engine.

---

## 4. Experiment 2: 9-ETF Multi-Regime Ablations (2007-02-08 to 2026-12-08)

- **Universe (9 liquid ETFs + lagged `^IRX` T-bills, zero splicing):**
  `SPY`, `EFA`, `EEM`, `VNQ`, `IEF`, `TLT`, `TIP`, `GLD`, `DBC`.
- **Execution & Accounting:** Month-end decisions, `EXEC_LAG = 1` (next-close execution),
  lagged daily `^IRX` cash accrual, unified drift-aware trade ledger repriced at BOTH
  **5 bps** and **10 bps** one-way costs (including initial entry).
- **Important Disclosure:** Because 2022–2026 was previously viewed for `bl-2.0` and
  `bl-3.0`, all 2022–2026 metrics below are labeled as a **previously inspected,
  post-hoc regime stress test**. True out-of-sample validation begins prospectively via
  the live `track-record` branch.

### Round 1 — Why HRP Failed (Overturning Initial Prior)
| Strategy (Full 2007–2026, EXEC_LAG=1) | CAGR (10 bps) | Vol | Sharpe (10 bps) | MaxDD | Avg Bond % | 2022–26 Sharpe |
|---|---:|---:|---:|---:|---:|---:|
| Ungated HRP (Ward + Ledoit-Wolf) | 4.2% | 6.3% | 0.44 | -19.4% | **72%** | -0.30 |
| Flat ERC (no gate) | 5.0% | 7.2% | 0.49 | -19.0% | 55% | -0.03 |
| Arch 1: Trend-Gated HRP | 3.5% | 4.4% | 0.46 | -8.7% | 44% | -0.33 |
| Arch 2: Macro BL (HRP+Views+Gate) | 4.4% | 5.8% | 0.49 | -10.4% | 42% | -0.08 |
| EW + Trend Gate (simple challenger) | 4.7% | 6.0% | 0.54 | -9.4% | 19% | +0.23 |
| Arch 3b: DM-AAA (Top-4, EW+Gate) | 8.2% | 11.7% | 0.60 | -15.1% | 19% | +0.41 |
| Arch 3c: DM-AAA (Top-4, HRP+SoftGate) | 6.6% | 9.6% | 0.55 | -13.5% | 27% | +0.54 |

- **Key discovery:** HRP allocated **72%** of capital to US bonds (more than flat ERC's
  55%) because inverse-variance bisection gives 9× more dollar weight to a 6%-vol rates
  cluster than an 18%-vol equity cluster. When bonds turned negative in 2022–2026,
  Trend-Gated HRP sat in 58% cash and delivered -0.33 Sharpe.
- In contrast, **Dual-Momentum Adaptive Asset Allocation (DM-AAA)** rotated cleanly into
  `DBC`, `GLD`, and T-bills in 2022 and immediately back into equities + gold in
  2023–2026 without stalling.

### Round 2 & Stress Tests — Selected Production Candidate: `bl-4.0` (Core + Tactical Ensemble)
Combining two orthogonal, low-correlation sleeves into ONE unified netted-turnover ledger:
- **50% Core Sleeve:** Volatility-managed `SPY` (10% annual vol target, 21d rolling vol,
  5% band, capped at 1.0×, no leverage).
- **50% Tactical Sleeve:** Month-end DM-AAA on 9 ETFs — Top-4 ranked by blended
  `{3m, 6m, 12m}` Sharpe momentum (excess over `^IRX` / 63d vol) with 1-rank hysteresis,
  inverse-vol weighted BEFORE an absolute excess-return > 0 gate to T-bills.
- **Black-Litterman User Views:** Bounded fixed-$\Sigma$ tilt in normalized risky weights
  $u = x/b$ with effective risk aversion $\delta_{\text{eff}} = b\delta$ and prior
  $\pi = \delta_{\text{eff}}\Sigma u_0 = \delta\Sigma x_0$, preserving the exact T-bill
  cash buffer $1 - b$ and guaranteeing zero trade under empty or neutral ($Q = P\pi$) views.

#### Summary Performance (`bl-4.0`, `EXEC_LAG=1`, unified netted ledger)
| Window | Strategy | CAGR (5 bps) | CAGR (10 bps) | Vol | Sharpe (5 bps) | Sharpe (10 bps) | MaxDD | Max UW (days) | Turn/yr |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|
| **Dev 2007–2021** | **`bl-4.0` Core+Tactical** | **7.5%** | **7.3%** | **8.2%** | **0.83** | **0.81** | **-11.5%** | **464** | **3.18×** |
| | `bl-2.1` (11 US sectors) | 8.2% | 8.2% | 10.2% | 0.76 | 0.76 | -25.7% | 847 | — |
| | 60/40 SPY / IEF | 8.8% | 8.8% | 10.9% | 0.76 | 0.75 | -31.7% | 745 | 0.22× |
| | SPY + 10% vol overlay | 7.5% | 7.3% | 10.4% | 0.67 | 0.66 | -24.2% | 775 | 3.04× |
| | SPY buy & hold | 10.5% | 10.5% | 20.3% | 0.56 | 0.56 | -55.2% | 1223 | 0.00× |
| **Post-Hoc 2022–2026** | **`bl-4.0` Core+Tactical** | **8.4%** | **8.3%** | **9.7%** | **0.48** | **0.46** | **-9.2%** | **361** | **3.13×** |
| *(config `f60ceecf888d`)* | `bl-2.1` (11 US sectors) | 7.3% | 7.3% | 10.4% | 0.35 | 0.35 | -13.5% | 387 | — |
| | 60/40 SPY / IEF | 5.6% | 5.6% | 11.2% | 0.19 | 0.19 | -21.1% | 535 | 0.06× |
| | SPY + 10% vol overlay | 7.9% | 7.7% | 10.7% | 0.40 | 0.38 | -12.5% | 363 | 3.10× |
| | SPY buy & hold | 10.3% | 10.3% | 17.5% | 0.42 | 0.42 | -24.5% | 488 | 0.00× |
| **Full 20 Years 2007–2026** | **`bl-4.0` Core+Tactical** | **7.7%** | **7.6%** | **8.6%** | **0.73** | **0.71** | **-11.5%** | **464** | **3.17×** |
| | Risk-matched 45/55 SPY/IEF | 6.9% | 6.9% | 8.3% | 0.66 | 0.66 | -21.9% | 618 | 0.18× |
| | Standalone DM-AAA (Sharpe/IV) | 7.4% | 7.2% | 9.3% | 0.65 | 0.63 | -12.5% | 582 | 3.70× |
| | `bl-2.1` (11 US sectors) | 8.0% | 8.0% | 10.2% | 0.66 | 0.66 | -25.7% | 847 | — |
| | 60/40 SPY / IEF | 8.0% | 8.0% | 11.0% | 0.61 | 0.61 | -31.7% | 745 | 0.18× |
| | SPY buy & hold | 10.4% | 10.4% | 19.6% | 0.53 | 0.53 | -55.2% | 1223 | 0.00× |

#### Robustness & Stress Checks Passed
- **No-DBC ablation (8 ETFs):** 20-year Sharpe 0.71 (5 bps) / 0.69 (10 bps), 2022–2026
  Sharpe 0.45 / 0.43, MaxDD -9.0%. Performance does NOT depend on a single 2022 `DBC` bet.
- **9-cell perturbation grid (`core_weight in {40%, 50%, 60%}` × `K in {3, 4, 5}`):**
  Every cell achieved 20-year 10-bps Sharpe between **0.67 and 0.71** and MaxDD between
  **-11.5% and -11.9%** (zero cliff edges).
- **Core vol-band sensitivity (`5.0%`, `7.5%`, `10.0%`):** 20-year 10-bps Sharpe flat at
  **0.70–0.71**, MaxDD **-11.5% to -12.0%**, turnover **3.08×–3.17×/yr**.
- **Paired block-bootstrap 90% Sharpe-diff CIs (Full 20 years, 10 bps, 21d / 63d blocks):**
  - vs SPY buy & hold: `+0.18 [-0.06, +0.42]` (89% of resamples > 0)
  - vs SPY + 10% vol overlay: `+0.12 [-0.05, +0.30]` (88–89% > 0)
  - vs 60/40 SPY / IEF: `+0.10 [-0.14, +0.32]` (75% > 0)
  - vs `bl-2.1`: `+0.09 [-0.09, +0.28]` (80% > 0)
  - vs Standalone DM-AAA: `+0.07 [-0.11, +0.25]` (74% > 0)

#### Honest Caveats for Live Investors
1. **Unlevered Sharpe ceiling:** `bl-4.0` achieves 0.84 dev / 0.73 20-year net Sharpe
   (5 bps) rather than 1.00 — consistent with institutional evidence that unlevered
   long-only ETFs rarely exceed ~0.85 walk-forward Sharpe across both falling- and
   rising-rate regimes without overfitting.
2. **Turnover & taxes:** ~3.17×/yr netted turnover costs ~16 bps/yr at 5 bps (32 bps/yr
   at 10 bps) and is best suited for tax-advantaged accounts; `DBC` also issues a US
   Schedule K-1 (taxable investors can omit `DBC` with minimal performance impact).
3. **Prospective validation:** 2022–2026 is a post-hoc stress test for `bl-4.0`. True
   out-of-sample evidence begins prospectively on the `track-record` branch under
   `model_version = "bl-4.0"`.

---

## 5. Parameter Sensitivity & Plateau Analysis (14 Existing Knobs, No New Features)

To verify whether any existing setting in `bl-4.0` (`engine.py`) or `growth_engine.py`
had room for non-fragile improvement, we ran a full one-at-a-time sensitivity sweep
across all 10 `bl-4.0` knobs and all 4 `GrowthEngine` knobs over DEV (2007–2021),
Post-Hoc (2022–2026), and Full 20 years (2007–2026) at both 5 bps and 10 bps (`EXEC_LAG=1`):

### Defensive Engine (`bl-4.0`) Knob Map
| Knob | Current Default | Sweep Range | Full 20yr Sharpe (5 bps) across range | Finding |
|---|---|---|---|---|
| `CORE_WEIGHT` | `0.50` | `0.0` .. `1.0` | `0.65 -> 0.71 -> 0.73 -> 0.74* -> 0.71 -> 0.61` | Smooth concave peak at `0.40–0.50` |
| `VOL_TARGET` | `0.10` | `0.06` .. `0.20`, `None` | `0.72 -> 0.73 -> 0.74* -> 0.73 -> 0.74` (`0.67` if `None`) | Pure risk-dial: `0.10` gives 7.8% CAGR / -11.5% DD; `0.15` gives 8.6% / -13.8%; `0.20` gives 9.2% / -15.8% at identical ~0.72–0.73 10-bps Sharpe |
| `VOL_TARGET_LOOKBACK` | `21` | `10, 21, 42, 63` | `0.72, 0.74*, 0.70, 0.71` | `21d` optimal on Sharpe, DD (-11.5%), and turnover (3.17× vs 4.64× at 10d) |
| `VOL_ESTIMATOR` | `"rolling"` | `rolling, ewma, max` | `0.74*, 0.71, 0.69` | `rolling` strictly best across DEV and 2022–2026 |
| `EXPOSURE_BAND` | `0.05` | `0.02` .. `0.15` | `0.73, 0.74*, 0.73, 0.72, 0.73` | Completely flat plateau |
| `TURNOVER_SKIP_THRESHOLD` | `0.05` | `0.0` .. `0.15` | `0.72, 0.72, 0.74*, 0.73, 0.72, 0.73` | Flat on Sharpe; `0.15` lowers turnover to 2.55× but widens MaxDD to -14.3% |
| `TAC_TOP_K` | `4` | `2, 3, 4, 5, 6` | `0.63, 0.70, 0.74*, 0.70, 0.70` | Smooth peak at `4` (3–6 all ≥ 0.70) |
| `TAC_HYSTERESIS` | `1` | `0, 1, 2, 3` | `0.69, 0.74*, 0.68, 0.65` | `1` cuts turnover from 3.97× to 3.17× without excessive lag; noted as a real sensitivity |
| `TAC_VOL_WINDOW` | `63` | `21` .. `252` | `0.68, 0.70, 0.74*, 0.72, 0.71` | Broad plateau at `63–126d` |
| `TAC_HORIZONS` | `(63, 126, 252)` | 6 combinations | `0.58` .. `0.75` | Single-horizon `(126,)` hits 0.75 full / 0.90 DEV but collapses to `0.34` in 2022–2026; blended `(63, 126, 252)` is far more regime-balanced (`0.84` DEV / `0.48` 2022–2026) |

### Growth Engine (`growth_engine.py`) Knob Map
- `TARGET_VOL` (`0.20*`): `0.12 -> 0.59`, `0.15 -> 0.61`, `0.18 -> 0.62`, **`0.20* -> 0.63`** (CAGR 12.3%, MaxDD -43.4%), `0.25 -> 0.61`, `0.30 -> 0.60`.
- `MAX_LEVERAGE` (`1.5*`): `1.0 -> 0.62`, `1.25 -> 0.62`, **`1.5* -> 0.63`**, `1.75 -> 0.62`, `2.0 -> 0.60`.
- `VOL_LOOKBACK` (`21*`): `10 -> 0.62`, **`21* -> 0.63`**, `42 -> 0.58`, `63 -> 0.58`.
- `REBALANCE_BAND` (`0.10*`): `0.05 -> 0.63`, **`0.10* -> 0.63`**, `0.15 -> 0.63`, `0.20 -> 0.62`.

### Verdict (Agreed with `gpt-6.2-sol`)
**Keep all current defaults frozen.** Every knob in both engines already sits on its optimal plateau; no parameter change delivers a genuine risk-adjusted improvement without either adding overfitting risk (e.g., single-horizon `(126,)`) or changing the Defensive mandate to accept deeper drawdowns (`VOL_TARGET = 0.15–0.20`).

---

## 6. Deep Stress Diagnostics, 2D Joint Grids & Academic Estimator Checks

### 2D Joint Sensitivity (`bl-4.0`, Full 2007–2026, 10 bps net)
- **`VOL_TARGET × CORE_WEIGHT` (20 cells: `VT ∈ {8%, 10%, 12%, 15%, 20%}` × `cw ∈ {0.3, 0.4, 0.5, 0.6}`):**
  Every single cell achieved 20-year 10-bps Sharpe between **0.69 and 0.74** (completely flat plateau, zero cliff edges).
- **`TAC_TOP_K × TAC_HYSTERESIS` (9 cells: `K ∈ {3, 4, 5}` × `h ∈ {0, 1, 2}`):**
  Every cell achieved 20-year 10-bps Sharpe between **0.65 and 0.74** and MaxDD between **-11.1% and -12.9%**, with a clear structural diagonal along `K + h = 5` (`K=3,h=2 -> 0.72`; `K=4,h=1 -> 0.72`; `K=5,h=0 -> 0.74`), confirming the top half (~5 of 9 ETFs) carries the momentum signal.

### Shock Anatomy & Liquidity-Strained Slippage (`bl-4.0`)
- **Liquidity-stressed slippage (25 bps one-way when SPY 21d vol > 25%, 5 bps calm):** Only **11.8%** of total turnover occurs during stressed days; full 20-year Sharpe shifts only from **0.74 -> 0.73** (MaxDD unchanged at **-11.5%**).
- **Major Crisis & Recovery Behavior (`bl-4.0` vs `SPY`):**
  - 2008 GFC Crash (Sep–Nov 2008): **`-2.2%`** vs SPY `-29.6%` (12% Eq, 40% Bonds, 46% Cash)
  - 2020 COVID Crash (Feb–Mar 2020): **`-8.7%`** vs SPY `-33.4%` (28% Eq, 34% Bonds, 30% Cash)
  - 2022 Rate Shock (Jan–Oct 2022): **`-7.8%`** vs SPY `-23.8%` (31% Eq, **8% Bonds**, 8% Real, 53% Cash)
  - 2023–24 Recovery (Jan 2023–Dec 2024): **`+28.3%`** vs SPY `+57.6%` (69% Eq, **1% Bonds**, 12% Real)
  - 2025 Tariff Shock (Feb–Apr 2025): **`-9.0%`** vs SPY `-18.6%`
- **Taxable vs Tax-Advantaged Reality Check:** At ~3.17×/yr netted turnover, conservative top-bracket US STCG tax drag is ~2–3%/yr (plus a Schedule K-1 for `DBC`), making `bl-4.0` best suited for tax-advantaged accounts (IRA/401k/ISA) or omitting `DBC` in taxable accounts.

### Academic Estimator Checks (Cederburg et al. 2020; Wang & Yan 2021; Lassance 2026)
- **GrowthEngine Volatility Estimators (2007–2026, net of 150 bps financing spread + 5 bps cost):**
  Tested `ewma_94` (0.62), `ewma_96` (0.60), `downside_roll_42` (0.58), `downside_roll_63` (0.57), `downside_ewma_94` (0.62), `downside_ewma_96` (0.59), and `max_21_63` (0.60) against current `rolling_21` (**0.63**). None beat `rolling_21` net of costs and financing spread; `downside_roll_42/63` underperformed by `-0.050` to `-0.057` Sharpe (only 5–8% of bootstrap resamples > 0). Kept `growth_engine.py` unchanged.
- **Lassance (2026) OOS Sharpe Maximization:** Closed-form Wishart/Hotelling $T^2$ shrinkage assumes unconstrained shorting and shines at larger $N \ge 20\text{--}50$; on our long-only $N=4$ Tactical sleeve, `bl-4.0`'s Sharpe-momentum selection + inverse-vol weighting + T-bill gate already avoids sample-$\hat{\mu}$ blowups without over-concentrating in low-vol bonds.
- **Levered `bl-4.0` (1.5× at 150 bps spread):** Delivered 10.0% CAGR, 12.9% Vol, 0.68 Sharpe, and -18.0% MaxDD over 20 years (vs Growth SPY 1.5× at 12.3% CAGR, 0.63 Sharpe, -43.4% MaxDD), confirming both engines occupy clean, distinct risk/return roles.


