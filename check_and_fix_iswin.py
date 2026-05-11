"""
check_and_fix_iswin.py — Kiểm tra cấu trúc bảng rồi update is_win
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

# Bước 1: Xem cấu trúc bảng
print("=== Cột trong bảng prediction_results ===")
cur.execute("""
    SELECT column_name, data_type
    FROM information_schema.columns
    WHERE table_name = 'prediction_results'
    ORDER BY ordinal_position
""")
cols = cur.fetchall()
for c in cols:
    print(f"  {c[0]} ({c[1]})")

# Bước 2: Xem 1 record mẫu
print("\n=== Record mẫu ===")
cur.execute("SELECT * FROM prediction_results LIMIT 1")
row = cur.fetchone()
if row:
    colnames = [d[0] for d in cur.description]
    for k, v in zip(colnames, row):
        print(f"  {k}: {str(v)[:80]}")

conn.close()
