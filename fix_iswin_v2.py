"""
fix_iswin_v2.py — Update is_win bằng cách join với bảng predictions
Logic mới: is_win = Counter(predicted) == Counter(actual) (khớp đúng 3/3)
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

# Xem cấu trúc bảng predictions
print("=== Cột trong bảng predictions ===")
cur.execute("""
    SELECT column_name, data_type
    FROM information_schema.columns
    WHERE table_name = 'predictions'
    ORDER BY ordinal_position
""")
for c in cur.fetchall():
    print(f"  {c[0]} ({c[1]})")

# Xem record mẫu bảng predictions
print("\n=== Record mẫu bảng predictions ===")
cur.execute("SELECT * FROM predictions LIMIT 1")
row = cur.fetchone()
if row:
    for k, v in zip([d[0] for d in cur.description], row):
        print(f"  {k}: {str(v)[:80]}")

# Join và tính is_win mới
print("\n=== Tính is_win mới ===")
cur.execute("""
    SELECT pr.id, p.predicted_numbers, pr.actual_numbers
    FROM prediction_results pr
    JOIN predictions p ON p.id = pr.prediction_id
    WHERE pr.actual_numbers IS NOT NULL
    LIMIT 5
""")
sample = cur.fetchall()
if sample:
    print("Sample join thành công!")
    for row in sample:
        print(f"  id={row[0]}, pred={row[1]}, actual={row[2]}")
else:
    # Thử tên cột khác
    print("Thử tìm cột predicted_numbers trong predictions...")
    cur.execute("""
        SELECT column_name FROM information_schema.columns
        WHERE table_name = 'predictions'
        AND column_name LIKE '%number%' OR column_name LIKE '%predict%'
    """)
    print("Cột liên quan:", cur.fetchall())

conn.close()
