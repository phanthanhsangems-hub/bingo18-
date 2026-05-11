"""fix_model_stats_v2.py"""
import json, os
from collections import Counter, defaultdict
from dotenv import load_dotenv
import psycopg2

load_dotenv()
DB = os.environ.get("DATABASE_URL", "")

conn = psycopg2.connect(DB, connect_timeout=15)
cur = conn.cursor()

# Xem cột thực tế
cur.execute("SELECT column_name FROM information_schema.columns WHERE table_name='model_stats'")
print("Cols:", [r[0] for r in cur.fetchall()])

# Lấy dữ liệu
cur.execute("""
    SELECT p.model_name, p.predicted_numbers, pr.actual_numbers
    FROM prediction_results pr
    JOIN predictions p ON p.id = pr.prediction_id
    WHERE pr.actual_numbers IS NOT NULL
""")
model_data = defaultdict(list)
for model, pred_raw, actual_raw in cur.fetchall():
    try:
        pred   = pred_raw   if isinstance(pred_raw,   list) else json.loads(pred_raw   or '[]')
        actual = actual_raw if isinstance(actual_raw, list) else json.loads(actual_raw or '[]')
        model_data[model].append(Counter(map(int,pred)) == Counter(map(int,actual)))
    except: pass

print("\nResults:")
for model, results in sorted(model_data.items()):
    for window in [50, 100, 200, 300]:
        recent = results[-window:]
        total  = len(recent)
        wr     = sum(recent) / total if total else 0
        print(f"  {model} w={window}: {sum(recent)}/{total} = {wr*100:.2f}%")
        cur.execute("""
            UPDATE model_stats SET win_rate=%s, total_predictions=%s, updated_at=NOW()
            WHERE model_name=%s AND window_size=%s
        """, (wr, total, model, window))

conn.commit()
conn.close()
print("\n✅ Done!")
