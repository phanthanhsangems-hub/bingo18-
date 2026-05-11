"""
fix_iswin_final.py — Update is_win cho tất cả records
Logic mới: is_win = Counter(predicted) == Counter(actual)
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

# Lấy tất cả records có actual_numbers
print("Fetching records...")
cur.execute("""
    SELECT pr.id, p.predicted_numbers, pr.actual_numbers
    FROM prediction_results pr
    JOIN predictions p ON p.id = pr.prediction_id
    WHERE pr.actual_numbers IS NOT NULL
""")
rows = cur.fetchall()
print(f"Found {len(rows)} records")

# Tính is_win mới
updates = []
win_count = 0
for row_id, pred_raw, actual_raw in rows:
    try:
        pred   = pred_raw   if isinstance(pred_raw,   list) else json.loads(pred_raw   or '[]')
        actual = actual_raw if isinstance(actual_raw, list) else json.loads(actual_raw or '[]')
        is_win = Counter(map(int, pred)) == Counter(map(int, actual))
        if is_win:
            win_count += 1
        updates.append((is_win, row_id))
    except Exception as e:
        print(f"  Skip id={row_id}: {e}")

total = len(updates)
print(f"Wins: {win_count}/{total} = {win_count/max(total,1)*100:.1f}%")

# Batch update
print("Updating...")
BATCH = 500
for i in range(0, total, BATCH):
    batch = updates[i:i+BATCH]
    cur.executemany("UPDATE prediction_results SET is_win=%s WHERE id=%s", batch)
    conn.commit()
    print(f"  {min(i+BATCH, total)}/{total} done")

# Verify
cur.execute("""
    SELECT COUNT(*), SUM(CASE WHEN is_win THEN 1 ELSE 0 END)
    FROM prediction_results WHERE actual_numbers IS NOT NULL
""")
total_db, wins_db = cur.fetchone()
print(f"\n✅ Verify: {wins_db}/{total_db} wins = {wins_db/max(total_db,1)*100:.1f}% win rate")

conn.close()
