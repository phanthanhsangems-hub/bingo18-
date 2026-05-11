"""
bulk_import_to_supabase.py - Import toàn bộ draw_history từ SQLite local lên Supabase

Cách dùng:
    python bulk_import_to_supabase.py
    python bulk_import_to_supabase.py --batch 2000   # Batch lớn hơn cho nhanh

Script đọc DB local (SQLite) và đẩy lên Supabase theo batch, dùng INSERT ... ON CONFLICT
để tránh trùng. Mất khoảng 2-5 phút cho 60.000 kỳ.
"""

import argparse
import json
import logging
import os
import sqlite3
import sys
import time

from dotenv import load_dotenv

# Load .env
load_dotenv(os.path.join(os.path.dirname(__file__), ".env"))

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger(__name__)

DATABASE_URL = os.environ.get("DATABASE_URL", "")
SQLITE_PATH  = os.environ.get("DB_PATH", "data/bingo18.db")

if not DATABASE_URL:
    logger.error("Không tìm thấy DATABASE_URL trong .env")
    sys.exit(1)

if not os.path.exists(SQLITE_PATH):
    logger.error("Không tìm thấy SQLite DB: %s", SQLITE_PATH)
    sys.exit(1)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--batch", type=int, default=1000, help="Batch size (default 1000)")
    args = ap.parse_args()

    import psycopg2
    from psycopg2.extras import execute_values

    # Kết nối cả 2 DB
    logger.info("Kết nối SQLite local: %s", SQLITE_PATH)
    sq = sqlite3.connect(SQLITE_PATH)
    sq_cur = sq.cursor()

    logger.info("Kết nối Supabase PostgreSQL...")
    pg = psycopg2.connect(DATABASE_URL, connect_timeout=15)
    pg_cur = pg.cursor()

    # Đếm total
    sq_cur.execute("SELECT COUNT(*) FROM draw_history")
    total_local = sq_cur.fetchone()[0]
    logger.info("SQLite local có %s kỳ", f"{total_local:,}")

    pg_cur.execute("SELECT COUNT(*) FROM draw_history")
    total_remote = pg_cur.fetchone()[0]
    logger.info("Supabase hiện có %s kỳ", f"{total_remote:,}")

    if total_local == total_remote:
        logger.info("✅ Đã đồng bộ, không cần import.")
        return

    logger.info("Sẽ import %s kỳ lên Supabase (batch=%d)...",
                f"{total_local - total_remote:,}", args.batch)

    # Đọc tất cả draws từ SQLite
    sq_cur.execute("""
        SELECT draw_number, draw_time, numbers, size_category, sum_value
        FROM draw_history
        ORDER BY draw_number ASC
    """)

    batch = []
    inserted = 0
    skipped  = 0
    t0 = time.time()

    def flush_batch(batch):
        if not batch:
            return 0, 0
        try:
            execute_values(
                pg_cur,
                """INSERT INTO draw_history
                   (draw_number, draw_time, numbers, size_category, sum_value)
                   VALUES %s
                   ON CONFLICT (draw_number) DO NOTHING""",
                batch
            )
            pg.commit()
            return pg_cur.rowcount, len(batch) - pg_cur.rowcount
        except Exception as e:
            pg.rollback()
            logger.error("Batch insert error: %s", e)
            return 0, len(batch)

    for i, row in enumerate(sq_cur.fetchall(), 1):
        draw_number, draw_time, numbers, size_category, sum_value = row
        # Ensure numbers is JSON string (SQLite stores as TEXT)
        if not isinstance(numbers, str):
            numbers = json.dumps(numbers)
        batch.append((draw_number, draw_time, numbers, size_category, sum_value))

        if len(batch) >= args.batch:
            ins, skp = flush_batch(batch)
            inserted += ins
            skipped  += skp
            elapsed = time.time() - t0
            rate    = i / max(elapsed, 0.001)
            eta     = (total_local - i) / rate
            logger.info("Tiến độ: %s/%s  ✅ %s  ⏭ %s  ETA: %.0fs",
                        f"{i:,}", f"{total_local:,}",
                        f"{inserted:,}", f"{skipped:,}", eta)
            batch = []

    # Flush remaining
    if batch:
        ins, skp = flush_batch(batch)
        inserted += ins
        skipped  += skp

    elapsed = time.time() - t0
    logger.info("═" * 45)
    logger.info("✅ Hoàn tất sau %.1fs", elapsed)
    logger.info("   Inserted: %s", f"{inserted:,}")
    logger.info("   Skipped (trùng): %s", f"{skipped:,}")
    logger.info("═" * 45)

    # Verify
    pg_cur.execute("SELECT COUNT(*) FROM draw_history")
    final_remote = pg_cur.fetchone()[0]
    logger.info("Supabase giờ có %s kỳ", f"{final_remote:,}")

    sq.close()
    pg.close()


if __name__ == "__main__":
    main()
