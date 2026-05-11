"""
fix_iswin.py — Update is_win cho tất cả records cũ
Logic mới: is_win = Counter(predicted) == Counter(actual) (khớp đúng 3/3 số)
"""
import json
import os
from collections import Counter

from dotenv import load_dotenv
import psycopg2

load_dotenv()
DATABASE_URL = os.environ.get("DATABASE_URL", "")

print("Connecting to database...")
conn = psycopg2.connect(DATABASE_URL, connect_timeout=15)
cur = conn.cursor()

# Lấy tất cả records có actual_numbers
print("Fetching records with actual_numbers...")
cur.execute("""
    SELECT id, predicted_numbers, actual_numbers
    FROM prediction_results
    WHERE actual_numbers IS NOT NULL
""")
rows = cur.fetchall()
print(f"Found {len(rows)} records to update")

# Tính is_win mới
updates = []
win_count = 0
for row_id, pred_raw, actual_raw in rows:
    try:
        pred = pred_raw if isinstance(pred_raw, list) else json.loads(pred_raw or '[]')
        actual = actual_raw if isinstance(actual_raw, list) else json.loads(actual_raw or '[]')
        is_win = Counter(map(int, pred)) == Counter(map(int, actual))
        if is_win:
            win_count += 1
        updates.append((is_win, row_id))
    except Exception as e:
        print(f"  Skip id={row_id}: {e}")

print(f"Calculated: {win_count} wins / {len(updates)} total = {win_count/max(len(updates),1)*100:.1f}%")

# Batch update
print("Updating database...")
BATCH = 500
for i in range(0, len(updates), BATCH):
    batch = updates[i:i+BATCH]
    cur.executemany(
        "UPDATE prediction_results SET is_win = %s WHERE id = %s",
        batch
    )
    conn.commit()
    print(f"  Updated {min(i+BATCH, len(updates))}/{len(updates)}...")

conn.close()
print(f"\n✅ Done! Updated {len(updates)} records. Win rate: {win_count/max(len(updates),1)*100:.1f}%")
