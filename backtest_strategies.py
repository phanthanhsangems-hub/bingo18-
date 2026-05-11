"""
backtest_strategies.py
======================
Backtest 2 new strategies vs Cold W30 on last 1,000 draws.

  Strategy 1: FWBR  — Frequency-Weighted by Recency
  Strategy 2: STREAK — Hot/Cold Streak Detection

Hyperparameter grid:
  FWBR:   recency_weight ∈ {0.3, 0.5, 0.7, 1.0}
  STREAK: hot_threshold  ∈ {2, 3, 4}  x  cold_threshold ∈ {4, 5, 6}
"""

import json
import os
import statistics
import sys
from collections import Counter
from typing import List, Tuple

from dotenv import load_dotenv
load_dotenv()
import psycopg2

# ─────────────────────────────────────────────────────────────────────────────
# Config
# ─────────────────────────────────────────────────────────────────────────────

TEST_N   = 1000
QUARTERS = 4
WINDOW   = 30   # window for all strategies (fair comparison with Cold W30)

FWBR_WEIGHTS    = [0.3, 0.5, 0.7, 1.0]
STREAK_HOT      = [2, 3, 4]
STREAK_COLD     = [4, 5, 6]

RANDOM_MS   = 1 / 56       # ≈ 1.786%
RANDOM_SIZE = 1 / 3        # ≈ 33.3%

# ─────────────────────────────────────────────────────────────────────────────
# DB
# ─────────────────────────────────────────────────────────────────────────────

def fetch_draws() -> List[List[int]]:
    conn = psycopg2.connect(os.environ["DATABASE_URL"], connect_timeout=15)
    cur  = conn.cursor()
    cur.execute("SELECT numbers FROM draw_history ORDER BY draw_number ASC")
    rows = cur.fetchall()
    conn.close()
    draws = []
    for (raw,) in rows:
        if raw is None:
            continue
        if isinstance(raw, list):
            nums = [int(x) for x in raw]
        elif isinstance(raw, str):
            try:
                nums = [int(x) for x in json.loads(raw)]
            except Exception:
                try:
                    nums = [int(x.strip()) for x in raw.strip("[]").split(",")]
                except Exception:
                    continue
        else:
            continue
        if len(nums) == 3 and all(1 <= n <= 6 for n in nums):
            draws.append(nums)
    return draws

# ─────────────────────────────────────────────────────────────────────────────
# Helpers
# ─────────────────────────────────────────────────────────────────────────────

def size_cat(nums: List[int]) -> str:
    s = sum(nums)
    return "NHO" if s <= 9 else ("HOA" if s <= 11 else "LON")

def win_ms(pred: List[int], actual: List[int]) -> bool:
    return Counter(pred) == Counter(actual)

def win_size(pred: List[int], actual: List[int]) -> bool:
    return size_cat(pred) == size_cat(actual)

# ─────────────────────────────────────────────────────────────────────────────
# Strategy 0: Cold W30 (baseline)
# ─────────────────────────────────────────────────────────────────────────────

def cold_predict(ctx: List[List[int]], window: int = 30) -> List[int]:
    context = ctx[-window:] if len(ctx) >= window else ctx
    last_seen = {}
    for i, d in enumerate(reversed(context)):
        for n in d:
            if n not in last_seen:
                last_seen[n] = i
    absence = {n: last_seen.get(n, window) for n in range(1, 7)}
    freq: Counter = Counter()
    for d in ctx[-20:]:
        freq.update(d)
    scores = {n: 0.7 * absence[n] + 0.3 * (1.0 / (1.0 + freq.get(n, 0))) * 10
              for n in range(1, 7)}
    return sorted(sorted(scores, key=lambda x: scores[x], reverse=True)[:3])

# ─────────────────────────────────────────────────────────────────────────────
# Strategy 1: FWBR — Frequency-Weighted by Recency
# ─────────────────────────────────────────────────────────────────────────────

def fwbr_predict(ctx: List[List[int]], window: int = 30,
                 recency_weight: float = 0.5) -> List[int]:
    """
    score[n] = freq_in_window[n] + recency_weight × draws_since_last_seen[n]
    Pick 3 with LOWEST score.
    """
    context = ctx[-window:] if len(ctx) >= window else ctx
    w = len(context)

    freq     = {n: 0 for n in range(1, 7)}
    last_seen = {}
    for i, d in enumerate(reversed(context)):
        for n in d:
            freq[n] += 1
            if n not in last_seen:
                last_seen[n] = i   # 0 = most recent draw

    recency = {n: last_seen.get(n, w) for n in range(1, 7)}
    scores  = {n: freq[n] + recency_weight * recency[n] for n in range(1, 7)}

    return sorted(sorted(scores, key=lambda x: scores[x])[:3])

# ─────────────────────────────────────────────────────────────────────────────
# Strategy 2: STREAK — Hot/Cold Streak Detection
# ─────────────────────────────────────────────────────────────────────────────

def streak_predict(ctx: List[List[int]],
                   hot_threshold: int  = 3,
                   cold_threshold: int = 5,
                   window: int = 30) -> List[int]:
    """
    Hot streak  = number appears in each of the last ≥hot_threshold draws → AVOID
    Cold streak = number absent from each of the last ≥cold_threshold draws → PICK
    No streaks  → fall back to cold W{window}
    """
    if not ctx:
        return [1, 2, 3]

    def consec_hot(n: int) -> int:
        streak = 0
        for d in reversed(ctx):
            if n in d:
                streak += 1
            else:
                break
        return streak

    def consec_cold(n: int) -> int:
        streak = 0
        for d in reversed(ctx):
            if n not in d:
                streak += 1
            else:
                break
        return streak

    hot_nums  = [n for n in range(1, 7) if consec_hot(n)  >= hot_threshold]
    cold_nums = [n for n in range(1, 7) if consec_cold(n) >= cold_threshold]
    has_streak = bool(hot_nums or cold_nums)

    if not has_streak:
        return cold_predict(ctx, window)

    # Priority 1: cold-streak numbers that are not hot
    picks = [n for n in cold_nums if n not in hot_nums]

    if len(picks) < 3:
        # Priority 2: non-hot numbers, sorted by cold streak length desc
        non_hot_rem = sorted(
            [n for n in range(1, 7) if n not in hot_nums and n not in picks],
            key=lambda n: consec_cold(n),
            reverse=True,
        )
        picks += non_hot_rem

    if len(picks) < 3:
        # Priority 3: must dip into hot pool (least-hot first)
        hot_sorted = sorted(hot_nums, key=lambda n: consec_hot(n))
        for n in hot_sorted:
            if n not in picks:
                picks.append(n)
                if len(picks) >= 3:
                    break

    return sorted(picks[:3])

# ─────────────────────────────────────────────────────────────────────────────
# Core evaluation
# ─────────────────────────────────────────────────────────────────────────────

def evaluate(draws: List[List[int]], predict_fn, label: str) -> dict:
    """Run predict_fn over TEST_N test cases, return stats dict."""
    test   = draws[-TEST_N:]
    q_size = TEST_N // QUARTERS
    ms_vec = []
    sz_vec = []
    combo_counter: Counter = Counter()

    for i, actual in enumerate(test):
        ctx  = draws[:len(draws) - TEST_N + i]
        if len(ctx) < WINDOW:
            ms_vec.append(False)
            sz_vec.append(False)
            continue
        pred = predict_fn(ctx)
        ms_vec.append(win_ms(pred, actual))
        sz_vec.append(win_size(pred, actual))
        combo_counter[tuple(pred)] += 1

    q_ms = [sum(ms_vec[q * q_size:(q + 1) * q_size]) / q_size
            for q in range(QUARTERS)]
    stability = statistics.stdev(q_ms) if len(q_ms) > 1 else 0.0

    return {
        "label":     label,
        "ms_rate":   sum(ms_vec) / TEST_N,
        "sz_rate":   sum(sz_vec) / TEST_N,
        "stability": stability,
        "unique":    len(combo_counter),
        "q_rates":   q_ms,
        "top_combos": combo_counter.most_common(3),
    }

# ─────────────────────────────────────────────────────────────────────────────
# Main
# ─────────────────────────────────────────────────────────────────────────────

def main():
    print("Connecting to DB...", flush=True)
    draws = fetch_draws()
    print(f"Loaded {len(draws):,} draws.\n", flush=True)

    if len(draws) < TEST_N + WINDOW:
        print(f"ERROR: not enough draws ({len(draws)})")
        sys.exit(1)

    results = []

    # ── Baseline: Cold W30 ────────────────────────────────────────────────────
    print("Running Cold W30 (baseline)...", flush=True)
    results.append(evaluate(draws, lambda ctx: cold_predict(ctx, WINDOW), "Cold W30"))

    # ── FWBR grid ────────────────────────────────────────────────────────────
    for rw in FWBR_WEIGHTS:
        label = f"FWBR (rw={rw})"
        print(f"Running {label}...", flush=True)
        def make_fwbr(w):
            return lambda ctx: fwbr_predict(ctx, WINDOW, w)
        results.append(evaluate(draws, make_fwbr(rw), label))

    # ── STREAK grid ───────────────────────────────────────────────────────────
    for ht in STREAK_HOT:
        for ct in STREAK_COLD:
            label = f"STREAK (hot={ht},cold={ct})"
            print(f"Running {label}...", flush=True)
            def make_streak(h, c):
                return lambda ctx: streak_predict(ctx, h, c, WINDOW)
            results.append(evaluate(draws, make_streak(ht, ct), label))

    # ─────────────────────────────────────────────────────────────────────────
    # Print results
    # ─────────────────────────────────────────────────────────────────────────

    SEP = "═" * 78

    print(f"\n\n{SEP}")
    print(f"  BACKTEST RESULTS — {TEST_N} most recent draws  |  window={WINDOW}")
    print(f"  Random baseline:  MS ≈ {RANDOM_MS:.3%}   Size ≈ {RANDOM_SIZE:.3%}")
    print(SEP)

    col = f"  {'Model':<28}  {'MS Rate':>8}  {'MS Δ':>7}  {'SZ Rate':>8}  {'Stability':>10}  {'Unique':>6}"
    print(col)
    print("  " + "─" * 74)

    baseline_ms = results[0]["ms_rate"]
    best_ms     = max(r["ms_rate"] for r in results)

    for r in results:
        delta  = r["ms_rate"] - baseline_ms
        marker = " ◄ BEST" if r["ms_rate"] == best_ms and r["label"] != "Cold W30" else ""
        marker = " ← BASE" if r["label"] == "Cold W30" else marker
        print(
            f"  {r['label']:<28}  {r['ms_rate']:>7.3%}  {delta:>+7.3%}  "
            f"{r['sz_rate']:>7.3%}  ±{r['stability']:>7.3%}  {r['unique']:>6}{marker}"
        )

    # ── Quarterly stability breakdown ─────────────────────────────────────────
    print(f"\n{SEP}")
    print(f"  STABILITY — win rate per quarter ({TEST_N // QUARTERS} draws each)")
    print(SEP)
    qhdr = f"  {'Model':<28}  {'Q1':>8}  {'Q2':>8}  {'Q3':>8}  {'Q4':>8}  {'Std':>8}"
    print(qhdr)
    print("  " + "─" * 74)
    for r in results:
        qs = "  ".join(f"{q:>7.3%}" for q in r["q_rates"])
        print(f"  {r['label']:<28}  {qs}  ±{r['stability']:>6.3%}")

    # ── Best per strategy ─────────────────────────────────────────────────────
    fwbr_results   = [r for r in results if r["label"].startswith("FWBR")]
    streak_results = [r for r in results if r["label"].startswith("STREAK")]
    baseline       = results[0]
    best_fwbr      = max(fwbr_results,   key=lambda r: (r["ms_rate"], r["stability"] * -1))
    best_streak    = max(streak_results, key=lambda r: (r["ms_rate"], r["stability"] * -1))

    print(f"\n{SEP}")
    print(f"  BEST CONFIG PER STRATEGY")
    print(SEP)
    for r in [baseline, best_fwbr, best_streak]:
        print(f"  {r['label']:<28}  MS={r['ms_rate']:.3%}  SZ={r['sz_rate']:.3%}  "
              f"Unique={r['unique']}  Stability=±{r['stability']:.3%}")
        top_combos_str = "  |  ".join(f"{list(c)}×{n}" for c, n in r["top_combos"])
        print(f"  {'':28}  Top predictions: {top_combos_str}")

    # ── Fallback rate for STREAK ──────────────────────────────────────────────
    # Count how often STREAK falls back to cold W30
    print(f"\n{SEP}")
    print(f"  STREAK FALLBACK ANALYSIS (using best config: {best_streak['label']})")
    print(SEP)
    ht_best = int(best_streak["label"].split("hot=")[1].split(",")[0])
    ct_best = int(best_streak["label"].split("cold=")[1].rstrip(")"))
    fallback_count = 0
    hot_active     = 0
    cold_active    = 0
    for i in range(TEST_N):
        ctx = draws[:len(draws) - TEST_N + i]
        if len(ctx) < WINDOW:
            continue

        def streak_fn(n, ctx=ctx):
            s = 0
            for d in reversed(ctx):
                if n in d: s += 1
                else: break
            return s

        def cold_fn(n, ctx=ctx):
            s = 0
            for d in reversed(ctx):
                if n not in d: s += 1
                else: break
            return s

        has_hot  = any(streak_fn(n) >= ht_best  for n in range(1, 7))
        has_cold = any(cold_fn(n)   >= ct_best  for n in range(1, 7))
        if has_hot:
            hot_active += 1
        if has_cold:
            cold_active += 1
        if not has_hot and not has_cold:
            fallback_count += 1

    print(f"  Hot  streak active (hot≥{ht_best}):   {hot_active:>4}/{TEST_N} draws ({hot_active/TEST_N:.1%})")
    print(f"  Cold streak active (cold≥{ct_best}):  {cold_active:>4}/{TEST_N} draws ({cold_active/TEST_N:.1%})")
    print(f"  Fallback to Cold W30:           {fallback_count:>4}/{TEST_N} draws ({fallback_count/TEST_N:.1%})")

    # ── Recommendation ────────────────────────────────────────────────────────
    DEPLOY_THRESHOLD = 0.035   # must beat 3.5% to be worth deploying

    print(f"\n{SEP}")
    print(f"  RECOMMENDATION")
    print(SEP)

    contenders = [(r, r["ms_rate"]) for r in [best_fwbr, best_streak]
                  if r["ms_rate"] > DEPLOY_THRESHOLD]

    if contenders:
        winner = max(contenders, key=lambda x: x[1])[0]
        improve = winner["ms_rate"] - baseline["ms_rate"]
        print(f"  ✅ DEPLOY {winner['label']}")
        print(f"     MS: {winner['ms_rate']:.3%}  (+{improve:.3%} vs Cold W30 {baseline['ms_rate']:.3%})")
        print(f"     Size: {winner['sz_rate']:.3%}  |  Unique combos: {winner['unique']}")
    else:
        all_best = max([best_fwbr, best_streak, baseline], key=lambda r: r["ms_rate"])
        if all_best["label"] == "Cold W30":
            print(f"  ❌ KEEP Cold W30 — cả 2 strategies không vượt threshold {DEPLOY_THRESHOLD:.1%}")
        else:
            print(f"  ⚠️  KEEP Cold W30 — best challenger ({all_best['label']}: "
                  f"{all_best['ms_rate']:.3%}) < {DEPLOY_THRESHOLD:.1%} threshold")
        print(f"     Cold W30: {baseline['ms_rate']:.3%}  |  "
              f"Best FWBR: {best_fwbr['ms_rate']:.3%}  |  "
              f"Best STREAK: {best_streak['ms_rate']:.3%}")

    print(SEP)
    print()


if __name__ == "__main__":
    main()
