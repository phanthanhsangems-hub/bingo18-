"""
check_db.py — Kiểm tra DB và dashboard nhanh
Chạy: python check_db.py
"""
import json
import os
import psycopg2
from dotenv import load_dotenv

load_dotenv()
conn = psycopg2.connect(os.environ.get("DATABASE_URL", ""), connect_timeout=15)
cur = conn.cursor()

print("=" * 60)
print("1. Predictions gần nhất:")
cur.execute("""
    SELECT p.id, p.draw_number, p.model_name, p.predicted_numbers,
           pr.actual_numbers, pr.match_count, pr.is_win
    FROM predictions p
    LEFT JOIN prediction_results pr ON pr.prediction_id = p.id
    ORDER BY p.id DESC LIMIT 10
""")
for r in cur.fetchall():
    win = "✅" if r[6] else ("❌" if r[6] is False else "❓")
    print(f"  #{r[1]} {r[2][:15]:15} pred={r[3]} actual={r[4]} match={r[5]} {win}")

print()
print("2. prediction_results có data không:")
cur.execute("SELECT COUNT(*), SUM(CASE WHEN is_win THEN 1 ELSE 0 END) FROM prediction_results")
row = cur.fetchone()
print(f"  Total={row[0]}, Wins={row[1]}")

print()
print("3. draw_history cuối:")
cur.execute("SELECT draw_number, numbers, size_category FROM draw_history ORDER BY draw_number DESC LIMIT 3")
for r in cur.fetchall():
    print(f"  #{r[0]} {r[1]} {r[2]}")

print()
print("4. Gap predictions:")
cur.execute("SELECT MAX(draw_number) FROM draw_history")
max_draw = cur.fetchone()[0]
cur.execute("SELECT MAX(draw_number) FROM predictions")
max_pred = cur.fetchone()[0]
print(f"  Max draw={max_draw}, Max prediction={max_pred}, Gap={max_draw - (max_pred or 0)}")

conn.close()
print("=" * 60)
