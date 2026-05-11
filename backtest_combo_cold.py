"""
backtest_combo_cold.py — Walk-forward backtest so sanh ComboColdModel vs ColdNumberModel
"""
import os, json, sys
sys.stdout.reconfigure(encoding='utf-8')
from dotenv import load_dotenv
load_dotenv()

import psycopg2
from collections import Counter
from models import ComboColdModel, ColdNumberModel, _parse_numbers

# ── Load data ─────────────────────────────────────────────────
conn = psycopg2.connect(os.environ['DATABASE_URL'])
cur  = conn.cursor()
cur.execute("SELECT draw_number, numbers FROM draw_history ORDER BY draw_number ASC")
rows = cur.fetchall()
conn.close()

draws = []
for dn, nums in rows:
    parsed = json.loads(nums) if isinstance(nums, str) else nums
    draws.append({"draw_number": dn, "numbers": [int(x) for x in parsed]})

print(f"Total draws loaded: {len(draws)}")

# ── Win condition ─────────────────────────────────────────────
def win_exact(predicted, actual):
    """Exact multiset match (all 3 numbers identical including repeats)."""
    return Counter(predicted) == Counter(actual)

def win_any(predicted, actual):
    """>=1 matching number."""
    return bool(set(predicted) & set(actual))

# ── Walk-forward backtest ─────────────────────────────────────
def backtest(draws, train_min=200, test_window=2000, windows_to_test=None):
    if windows_to_test is None:
        windows_to_test = [20, 30, 50, 100]

    # Use last test_window draws for testing
    split   = max(train_min, len(draws) - test_window)
    test    = draws[split:]
    n       = len(test)
    print(f"\nBacktest: train={split} draws | test={n} draws")
    print("=" * 72)

    results = {}

    for w in windows_to_test:
        cold_n  = ColdNumberModel(window_size=w)
        combo_c = ComboColdModel(window_size=w)

        cn_exact = cn_any = cc_exact = cc_any = 0

        for i, draw in enumerate(test):
            context = [d["numbers"] for d in draws[:split + i]]
            if len(context) < w + 5:
                continue
            actual = draw["numbers"]

            # ColdNumber predict
            try:
                preds = cold_n.predict(context[-max(w*2, 100):])
                if preds:
                    pred_cn = preds[0][0]
                    if win_exact(pred_cn, actual): cn_exact += 1
                    if win_any(pred_cn, actual):   cn_any   += 1
            except Exception:
                pass

            # ComboCold predict
            try:
                preds = combo_c.predict(context[-max(w*3, 300):])
                if preds:
                    pred_cc = preds[0][0]
                    if win_exact(pred_cc, actual): cc_exact += 1
                    if win_any(pred_cc, actual):   cc_any   += 1
            except Exception:
                pass

        cn_exact_pct = 100 * cn_exact / n
        cc_exact_pct = 100 * cc_exact / n
        cn_any_pct   = 100 * cn_any   / n
        cc_any_pct   = 100 * cc_any   / n

        results[w] = {
            "cold_exact": cn_exact_pct, "combo_exact": cc_exact_pct,
            "cold_any":   cn_any_pct,   "combo_any":   cc_any_pct,
        }

        delta_exact = cc_exact_pct - cn_exact_pct
        delta_any   = cc_any_pct   - cn_any_pct
        winner = "COMBO" if delta_exact > 0 else "COLD_N"

        print(f"\n  Window={w:>3}")
        print(f"  {'Model':<26} {'Exact%':>7}  {'Any%':>7}")
        print(f"  {'-'*42}")
        print(f"  {'ColdNumber_w'+str(w):<26} {cn_exact_pct:>6.3f}%  {cn_any_pct:>6.2f}%")
        print(f"  {'ComboCold_w'+str(w):<26} {cc_exact_pct:>6.3f}%  {cc_any_pct:>6.2f}%")
        print(f"  {'Random baseline':<26} {'1.786':>7}%  {'87.50':>7}%")
        print(f"  -> Exact delta: {delta_exact:+.3f}pp  [{winner} WINS]")
        print(f"  -> Any   delta: {delta_any:+.2f}pp")

    return results


# ── Sweep results summary ─────────────────────────────────────
print("\n" + "=" * 72)
print("PARAM SWEEP: ComboCold vs ColdNumber (exact match win rate)")
print("=" * 72)
results = backtest(draws, train_min=300, test_window=3000, windows_to_test=[20, 30, 50, 100])

print("\n\n" + "=" * 72)
print("SUMMARY TABLE (exact match %)")
print(f"  {'Window':>8}  {'ColdNumber':>12}  {'ComboCold':>10}  {'Delta':>8}  Winner")
print("  " + "-" * 58)
random_base = 1.786
for w, r in results.items():
    delta = r['combo_exact'] - r['cold_exact']
    winner = "COMBO <<" if delta > 0 else "COLD_N"
    print(f"  {w:>8}  {r['cold_exact']:>11.3f}%  {r['combo_exact']:>9.3f}%  {delta:>+7.3f}pp  {winner}")
print(f"  {'Random':>8}  {random_base:>11.3f}%  {random_base:>9.3f}%  {'---':>8}")

# ── Best window combo ─────────────────────────────────────────
best_w   = max(results, key=lambda w: results[w]['combo_exact'])
best_val = results[best_w]['combo_exact']
print(f"\n  Best ComboCold: window={best_w}  exact={best_val:.3f}%")
print(f"  Best ColdNumber: window={max(results, key=lambda w: results[w]['cold_exact'])}  exact={max(r['cold_exact'] for r in results.values()):.3f}%")

# ── Recent performance (last 500 draws) ──────────────────────
print("\n\n" + "=" * 72)
print("RECENT ONLY: Last 500 draws (most relevant for current deployment)")
print("=" * 72)
backtest(draws, train_min=300, test_window=500, windows_to_test=[20, 30, 50])
