"""
backtest_cold_windows.py
========================
Backtest ColdNumber models với 4 window sizes (W30, W50, W100, W200)
trên 1,000 kỳ gần nhất.

Metrics:
  - Win rate multiset  (Counter(pred) == Counter(actual))
  - Win rate size      (size category pred == actual)
  - Stability          (win rates qua 4 quarters × 250 kỳ)

Chạy: python backtest_cold_windows.py
"""

import json
import os
import sys
from collections import Counter
from typing import List, Tuple

from dotenv import load_dotenv
load_dotenv()

import psycopg2

# ── Config ────────────────────────────────────────────────────────────────────

WINDOWS    = [30, 50, 100, 200]   # window sizes to compare
TEST_N     = 1000                 # kỳ test gần nhất
QUARTERS   = 4                   # chia stability thành N phần

# ── DB ────────────────────────────────────────────────────────────────────────

def fetch_draws() -> List[List[int]]:
    conn = psycopg2.connect(os.environ["DATABASE_URL"], connect_timeout=15)
    cur  = conn.cursor()
    cur.execute("SELECT draw_number, numbers FROM draw_history ORDER BY draw_number ASC")
    rows = cur.fetchall()
    conn.close()

    draws = []
    for _, raw in rows:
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

    print(f"Loaded {len(draws):,} draws from DB.")
    return draws


# ── Model ─────────────────────────────────────────────────────────────────────

def cold_predict(recent_draws: List[List[int]], window: int) -> List[int]:
    """
    Replica of deployed ColdNumberModel.predict() logic.
    Score = 0.7 * absence_index + 0.3 * inv_freq * 10
    """
    context = recent_draws[-window:] if len(recent_draws) >= window else recent_draws

    # Absence: index from most recent draw (higher = colder)
    last_seen = {}
    for i, d in enumerate(reversed(context)):
        for n in d:
            if n not in last_seen:
                last_seen[n] = i
    absence = {n: last_seen.get(n, window) for n in range(1, 7)}

    # Frequency: last 20 draws
    freq: Counter = Counter()
    for d in recent_draws[-20:]:
        freq.update(d)

    scores = {}
    for n in range(1, 7):
        scores[n] = 0.7 * absence[n] + 0.3 * (1.0 / (1.0 + freq.get(n, 0))) * 10

    top3 = sorted(sorted(scores, key=lambda x: scores[x], reverse=True)[:3])
    return top3


# ── Metrics ───────────────────────────────────────────────────────────────────

def size_cat(nums: List[int]) -> str:
    s = sum(nums)
    return "NHO" if s <= 9 else ("HOA" if s <= 11 else "LON")


def is_win_ms(pred: List[int], actual: List[int]) -> bool:
    return Counter(pred) == Counter(actual)


def is_win_size(pred: List[int], actual: List[int]) -> bool:
    return size_cat(pred) == size_cat(actual)


# ── Backtest ──────────────────────────────────────────────────────────────────

def run_backtest(draws: List[List[int]]):
    if len(draws) < TEST_N + max(WINDOWS):
        print(f"ERROR: không đủ dữ liệu ({len(draws)} kỳ, cần {TEST_N + max(WINDOWS)})")
        sys.exit(1)

    # Test trên 1,000 kỳ cuối; context = tất cả kỳ trước đó
    test_draws  = draws[-TEST_N:]
    q_size      = TEST_N // QUARTERS

    results = {}   # window -> {"ms": [bool], "size": [bool]}

    for w in WINDOWS:
        ms_wins   = []
        size_wins = []
        for i, actual in enumerate(test_draws):
            # context: tất cả kỳ trước kỳ test này
            ctx = draws[: len(draws) - TEST_N + i]
            if len(ctx) < w:
                ms_wins.append(False)
                size_wins.append(False)
                continue
            pred = cold_predict(ctx, w)
            ms_wins.append(is_win_ms(pred, actual))
            size_wins.append(is_win_size(pred, actual))

        results[w] = {"ms": ms_wins, "size": size_wins}
        if (WINDOWS.index(w) + 1) % 1 == 0:
            print(f"  W{w:>3} done — ms={sum(ms_wins)/TEST_N:.3%}  size={sum(size_wins)/TEST_N:.3%}")

    # ── Print results ─────────────────────────────────────────────────────────

    SEP = "═" * 72

    print(f"\n{SEP}")
    print(f"  BACKTEST RESULTS — {TEST_N} kỳ gần nhất")
    print(SEP)
    print(f"  Random baseline:  multiset ≈ 1.786%  |  size ≈ 33.3%")
    print(SEP)

    # Overall table
    header = f"  {'Model':<22} | {'MS wins':>8} | {'MS rate':>9} | {'SZ wins':>8} | {'SZ rate':>9} | {'Delta MS':>9}"
    print(header)
    print("  " + "─" * 68)

    RANDOM_MS   = 1 / 56
    RANDOM_SIZE = 1 / 3

    ranking = []
    for w in WINDOWS:
        ms    = results[w]["ms"]
        sz    = results[w]["size"]
        ms_r  = sum(ms) / TEST_N
        sz_r  = sum(sz) / TEST_N
        delta = ms_r - RANDOM_MS
        label = f"Cold W{w}"
        ranking.append((w, ms_r, sz_r, delta))
        flag  = " ←CURRENT" if w == 30 else ""
        print(f"  {label:<22} | {sum(ms):>8} | {ms_r:>8.3%} | {sum(sz):>8} | {sz_r:>8.3%} | {delta:>+8.3%}{flag}")

    print(SEP)

    # Stability — quarters
    print(f"\n  STABILITY — win rate per quarter ({q_size} kỳ mỗi phần)")
    print(f"  {'Model':<22}", end="")
    for q in range(QUARTERS):
        start = q * q_size + 1
        end   = (q + 1) * q_size
        print(f" | Q{q+1}({start}-{end})", end="")
    print(f" | {'Std':>6}")
    print("  " + "─" * 68)

    for w in WINDOWS:
        ms = results[w]["ms"]
        label = f"Cold W{w}"
        print(f"  {label:<22}", end="")
        q_rates = []
        for q in range(QUARTERS):
            chunk = ms[q * q_size : (q + 1) * q_size]
            r = sum(chunk) / len(chunk)
            q_rates.append(r)
            print(f" | {r:>9.3%}", end="")
        import statistics
        std = statistics.stdev(q_rates) if len(q_rates) > 1 else 0
        print(f" | {std:>5.3%}")

    print(SEP)

    # ── Size distribution of actual draws (sanity check) ─────────────────────
    size_counts: Counter = Counter(size_cat(d) for d in test_draws)
    total = len(test_draws)
    print(f"\n  Actual size distribution (test set):")
    for cat in ["NHO", "HOA", "LON"]:
        print(f"    {cat}: {size_counts[cat]:>4} / {total}  ({size_counts[cat]/total:.1%})")

    # ── Recommendation ───────────────────────────────────────────────────────
    print(SEP)

    # Sort by multiset win rate (primary), size win rate (secondary)
    ranking.sort(key=lambda x: (x[1], x[2]), reverse=True)
    best_w, best_ms, best_sz, best_delta = ranking[0]
    current_w, current_ms, current_sz, _ = next(r for r in ranking if r[0] == 30)

    print(f"\n  RECOMMENDATION:")
    if best_w != 30:
        improvement = best_ms - current_ms
        print(f"  ✅ Deploy cold_number_window_{best_w}")
        print(f"     MS win rate: {best_ms:.3%}  (hiện tại W30: {current_ms:.3%}, +{improvement:.3%})")
        print(f"     Size win rate: {best_sz:.3%}")
        print(f"\n  Để deploy, cập nhật config.py:")
        print(f"    COLD_WINDOW = {best_w}  # thay vì 30")
        print(f"    (hoặc thêm cold_number_window_{best_w} vào prediction_service.py)")
    else:
        print(f"  ✅ Giữ Cold W30 — đã là window tốt nhất")
        print(f"     MS win rate: {current_ms:.3%}")

    print(SEP)


# ── Entry ─────────────────────────────────────────────────────────────────────

if __name__ == "__main__":
    draws = fetch_draws()
    if len(draws) < 1200:
        print(f"ERROR: chỉ có {len(draws)} kỳ, cần >= 1200")
        sys.exit(1)
    print(f"\nRunning backtest: {TEST_N} test draws, windows={WINDOWS} ...")
    print()
    run_backtest(draws)
