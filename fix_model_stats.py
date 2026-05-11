"""
fix_model_stats.py — Recalculate model_stats.win_rate theo logic Counter equality
"""
import json
import os
from collections import Counter
from dotenv import load_dotenv
import psycopg2

load_dotenv()
DATABASE_URL = os.environ.get("DATABASE_URL", "")

conn = psycopg2.connect(DATABASE_URL, connect_timeout=15)
cur = conn.cursor()

# Xem model_stats hiện tại
print("=== model_stats hiện tại ===")
cur.execute("SELECT model_name, window_size, win_rate, total_predictions FROM model_stats ORDER BY window_size, model_name")
rows = cur.fetchall()
for r in rows:
    print(f"  {r[0]} | window={r[1]} | win_rate={r[2]:.4f} | total={r[3]}")

# Recalculate từ prediction_results + predictions (join)
print("\n=== Recalculating... ===")
cur.execute("""
    SELECT p.model_name, p.predicted_numbers, pr.actual_numbers
    FROM prediction_results pr
    JOIN predictions p ON p.id = pr.prediction_id
    WHERE pr.actual_numbers IS NOT NULL
""")
all_records = cur.fetchall()
print(f"Total records with actual: {len(all_records)}")

# Group by model
from collections import defaultdict
model_data = defaultdict(list)
for model_name, pred_raw, actual_raw in all_records:
    try:
        pred   = pred_raw   if isinstance(pred_raw,   list) else json.loads(pred_raw   or '[]')
        actual = actual_raw if isinstance(actual_raw, list) else json.loads(actual_raw or '[]')
        is_win = Counter(map(int, pred)) == Counter(map(int, actual))
        model_data[model_name].append(is_win)
    except:
        pass

print("\n=== Kết quả theo model ===")
for model, results in sorted(model_data.items()):
    total = len(results)
    wins  = sum(results)
    wr    = wins / total if total else 0
    print(f"  {model}: {wins}/{total} = {wr*100:.2f}%")

    # Update model_stats cho tất cả window sizes của model này
    # Lấy 100 records gần nhất
    recent = results[-100:]
    total_100  = len(recent)
    wins_100   = sum(recent)
    wr_100     = wins_100 / total_100 if total_100 else 0

    cur.execute("""
        UPDATE model_stats
        SET win_rate = %s, total_predictions = %s, wins = %s, updated_at = NOW()
        WHERE model_name = %s AND window_size = 100
    """, (wr_100, total_100, wins_100, model))

    # window_size = 50
    recent_50 = results[-50:]
    total_50  = len(recent_50)
    wins_50   = sum(recent_50)
    wr_50     = wins_50 / total_50 if total_50 else 0
    cur.execute("""
        UPDATE model_stats
        SET win_rate = %s, total_predictions = %s, wins = %s, updated_at = NOW()
        WHERE model_name = %s AND window_size = 50
    """, (wr_50, total_50, wins_50, model))

conn.commit()

# Verify
print("\n=== model_stats SAU khi fix ===")
cur.execute("SELECT model_name, window_size, win_rate, total_predictions FROM model_stats ORDER BY window_size, model_name")
for r in cur.fetchall():
    print(f"  {r[0]} | window={r[1]} | win_rate={r[2]:.4f} | total={r[3]}")

conn.close()
print("\n✅ Done!")
