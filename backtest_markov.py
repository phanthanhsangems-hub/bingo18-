"""
backtest_markov.py — v2 (uses same DB_CONFIG as sync_to_supabase.py)
=====================================================================
So sánh MultisetMarkovModel vs ColdNumberModel (W30) vs Random baseline
Train: 80% earliest draws | Test: 20% latest draws
Win = Counter(predicted) == Counter(actual)  — exact 3-number multiset match

Chạy:
    python backtest_markov.py
"""

import json
import os
import sys
from collections import Counter
from typing import List, Tuple

from dotenv import load_dotenv
load_dotenv()

# ── DB Config ────────────────────────────────────────────────────────────────
DB_CONFIG = {
    'host':            os.environ['DB_HOST'],
    'port':            int(os.environ.get('DB_PORT', 5432)),
    'dbname':          os.environ.get('DB_NAME', 'postgres'),
    'user':            os.environ['DB_USER'],
    'password':        os.environ['DB_PASSWORD'],
    'sslmode':         'require',
    'connect_timeout': 15,
}

COLD_WINDOW = 30


# ── Fetch draws ───────────────────────────────────────────────────────────────
def fetch_all_draws() -> List[List[int]]:
    try:
        import psycopg2
    except ImportError:
        print("ERROR: psycopg2 not installed. Run: pip install psycopg2-binary")
        sys.exit(1)

    print("Kết nối Supabase...", flush=True)
    conn = psycopg2.connect(**DB_CONFIG)
    cur  = conn.cursor()
    cur.execute(
        "SELECT draw_number, numbers FROM draw_history ORDER BY draw_number ASC"
    )
    rows = cur.fetchall()
    conn.close()

    draws = []
    for draw_number, raw in rows:
        if raw is None:
            continue
        if isinstance(raw, list):
            nums = [int(x) for x in raw]
        elif isinstance(raw, str):
            try:
                parsed = json.loads(raw)
                nums = [int(x) for x in parsed]
            except Exception:
                # Handle '[3, 4, 4]' format
                try:
                    nums = [int(x.strip()) for x in raw.strip('[]').split(',')]
                except Exception:
                    continue
        else:
            continue
        if len(nums) == 3:
            draws.append(nums)

    print(f"Đã load {len(draws):,} kỳ từ DB.")
    return draws


# ── Helpers ───────────────────────────────────────────────────────────────────
def to_ms(nums: List[int]) -> Tuple[int, ...]:
    return tuple(sorted(nums))


def is_win(predicted: List[int], actual: List[int]) -> bool:
    return Counter(predicted) == Counter(actual)


# ── Models ────────────────────────────────────────────────────────────────────
class MultisetMarkovModel:
    """Markov 1-step: predict next multiset by highest conditional frequency."""

    def fit(self, history: List[List[int]]):
        self.transitions: dict = {}
        self._freq: Counter = Counter()
        multisets = [to_ms(d) for d in history]
        for ms in multisets:
            self._freq[ms] += 1
        for i in range(len(multisets) - 1):
            prev, nxt = multisets[i], multisets[i + 1]
            self.transitions.setdefault(prev, Counter())[nxt] += 1

    def predict(self, last_draw: List[int]) -> List[int]:
        last = to_ms(last_draw)
        if last in self.transitions and self.transitions[last]:
            best = self.transitions[last].most_common(1)[0][0]
        elif self._freq:
            best = self._freq.most_common(1)[0][0]
        else:
            best = (1, 2, 3)
        return sorted(list(best))


class ColdNumberWindowModel:
    """Pick 3 least-frequent numbers in last `window` draws."""

    def __init__(self, window: int = 30):
        self.window = window

    def predict(self, recent_draws: List[List[int]]) -> List[int]:
        window = recent_draws[-self.window:]
        freq: Counter = Counter()
        for draw in window:
            for n in draw:
                freq[n] += 1
        coldest = sorted(range(1, 7), key=lambda n: (freq.get(n, 0), n))
        return sorted(coldest[:3])


# ── Backtest ──────────────────────────────────────────────────────────────────
def run_backtest(draws: List[List[int]]):
    split = int(len(draws) * 0.8)
    train = draws[:split]
    test  = draws[split:]

    print(f"\nSplit — Train: {len(train):,}  |  Test: {len(test):,}\n")

    # Fit Markov on training set
    markov = MultisetMarkovModel()
    markov.fit(train)

    cold = ColdNumberWindowModel(COLD_WINDOW)

    markov_wins = cold_wins = 0
    total = len(test)

    for i, actual in enumerate(test):
        # All draws available up to this test point (train + seen test draws)
        context = draws[:split + i]

        # Markov: uses only last draw
        pred_markov = markov.predict(context[-1] if context else [1, 2, 3])
        if is_win(pred_markov, actual):
            markov_wins += 1

        # Cold W30: uses window of last 30
        pred_cold = cold.predict(context)
        if is_win(pred_cold, actual):
            cold_wins += 1

        if (i + 1) % 2000 == 0:
            print(f"  Progress: {i+1:,}/{total:,} ...", flush=True)

    # ── Results ──────────────────────────────────────────────────────────────
    # Random baseline: uniform over C(18+3-1, 3) = C(20,3) = 1140 multisets
    # But Bingo18 draws 3 numbers from 1..6 (confirmed from your data showing
    # numbers like [3,4,4], [1,2,3] etc — all ≤ 6).
    # Multisets of size 3 from {1..6}: C(6+3-1,3) = C(8,3) = 56
    # P(exact match) = 1/56 ≈ 1.786%
    random_baseline_pct = 1 / 56 * 100

    markov_pct = markov_wins / total * 100
    cold_pct   = cold_wins   / total * 100

    sep = "═" * 58
    print(f"\n{sep}")
    print(f"{'Model':<25} | {'Wins':>6} | {'Total':>7} | {'Win rate':>9}")
    print("─" * 58)
    print(f"{'Random baseline':<25} | {'—':>6} | {'—':>7} | {random_baseline_pct:>8.3f}%")
    print(f"{'Cold W30 (current)':<25} | {cold_wins:>6} | {total:>7} | {cold_pct:>8.3f}%")
    print(f"{'Markov 1-step':<25} | {markov_wins:>6} | {total:>7} | {markov_pct:>8.3f}%")
    print(sep)

    # ── Decision ─────────────────────────────────────────────────────────────
    THRESHOLD = 0.025  # 2.5%
    print("\nQuyết định:")
    if markov_pct / 100 > THRESHOLD and markov_pct > cold_pct:
        print(f"  ✅ DEPLOY Markov — {markov_pct:.3f}% > threshold {THRESHOLD*100:.1f}%"
              f" AND > Cold W30 {cold_pct:.3f}%")
        print()
        print("  Bước tiếp theo:")
        print("  1. Mở config.py → đặt ACTIVE_MODEL = 'multiset_markov'")
        print("  2. gcloud run deploy bingo18 --source . --region asia-southeast1")
        print("  3. curl -s https://bingo18-633959711537.asia-southeast1.run.app/api/statistics")
    else:
        reasons = []
        if markov_pct / 100 <= THRESHOLD:
            reasons.append(f"{markov_pct:.3f}% ≤ threshold {THRESHOLD*100:.1f}%")
        if markov_pct <= cold_pct:
            reasons.append(f"không vượt Cold W30 ({cold_pct:.3f}%)")
        print(f"  ❌ GIỮ Cold W30 — Markov không đạt: {', '.join(reasons)}")


# ── Entry point ───────────────────────────────────────────────────────────────
if __name__ == "__main__":
    draws = fetch_all_draws()
    if len(draws) < 500:
        print(f"ERROR: Chỉ load được {len(draws)} kỳ — kiểm tra kết nối DB.")
        sys.exit(1)
    run_backtest(draws)
