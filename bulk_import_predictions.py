"""
bulk_import_predictions.py - Import predictions + prediction_results từ SQLite lên Supabase

Khác với bulk_import_to_supabase.py (chỉ import draw_history),
script này lo 2 bảng predictions + prediction_results với FK relation.

Thứ tự: predictions trước (để có id), rồi prediction_results (có FK prediction_id).

Cách dùng:
    python bulk_import_predictions.py
"""

import json
import logging
import os
import sqlite3
import sys
import time

from dotenv import load_dotenv

load_dotenv(os.path.join(os.path.dirname(__file__), ".env"))

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger(__name__)

DATABASE_URL = os.environ.get("DATABASE_URL", "")
SQLITE_PATH  = os.environ.get("DB_PATH", "data/bingo18.db")
BATCH_SIZE   = 1000

if not DATABASE_URL:
    logger.error("Không tìm thấy DATABASE_URL trong .env")
    sys.exit(1)
if not os.path.exists(SQLITE_PATH):
    logger.error("Không tìm thấy SQLite: %s", SQLITE_PATH)
    sys.exit(1)


def main():
    import psycopg2
    from psycopg2.extras import execute_values

    logger.info("Kết nối SQLite: %s", SQLITE_PATH)
    sq = sqlite3.connect(SQLITE_PATH)
    sq_cur = sq.cursor()

    logger.info("Kết nối Supabase...")
    pg = psycopg2.connect(DATABASE_URL, connect_timeout=15)
    pg_cur = pg.cursor()

    # ────────────────────────────────────────────────────────────
    # STEP 1: Import predictions
    # ────────────────────────────────────────────────────────────
    sq_cur.execute("SELECT COUNT(*) FROM predictions")
    total_local = sq_cur.fetchone()[0]
    pg_cur.execute("SELECT COUNT(*) FROM predictions")
    total_remote = pg_cur.fetchone()[0]

    logger.info("SQLite: %s predictions | Supabase: %s predictions",
                f"{total_local:,}", f"{total_remote:,}")

    # Lấy set các (draw_number, model_name) đã có trên Supabase
    # để tránh import lại (predictions có thể có nhiều model cho cùng draw_number)
    logger.info("Đang đọc danh sách predictions đã có trên Supabase...")
    pg_cur.execute("SELECT draw_number, model_name FROM predictions")
    existing_pg = {(r[0], r[1]) for r in pg_cur.fetchall()}
    logger.info("Supabase đã có %s (draw, model) pairs", f"{len(existing_pg):,}")

    # Đọc predictions từ SQLite, kèm id cũ để map FK
    sq_cur.execute("""
        SELECT id, draw_number, model_name, predicted_numbers,
               confidence, prediction_time
        FROM predictions
        ORDER BY id ASC
    """)

    # Map: old_id (SQLite) → new_id (Supabase)
    id_map = {}
    batch = []
    batch_old_ids = []
    inserted = 0
    skipped = 0
    t0 = time.time()

    def flush_predictions(batch, batch_old_ids):
        if not batch:
            return 0, 0
        try:
            # Insert với RETURNING để lấy id mới
            # Unique constraint có thể là (draw_number, model_name) → ON CONFLICT
            result = execute_values(
                pg_cur,
                """INSERT INTO predictions
                   (draw_number, model_name, predicted_numbers, confidence, prediction_time)
                   VALUES %s
                   ON CONFLICT DO NOTHING
                   RETURNING id, draw_number, model_name""",
                batch,
                fetch=True
            )
            pg.commit()
            # Map old_id → new_id bằng (draw_number, model_name)
            new_map = {(r[1], r[2]): r[0] for r in result}
            for old_id, row in zip(batch_old_ids, batch):
                key = (row[0], row[1])  # (draw_number, model_name)
                if key in new_map:
                    id_map[old_id] = new_map[key]
            return len(result), len(batch) - len(result)
        except Exception as e:
            pg.rollback()
            logger.error("Batch error: %s", e)
            return 0, len(batch)

    logger.info("─── STEP 1: Import predictions ───")
    for i, row in enumerate(sq_cur.fetchall(), 1):
        old_id, draw_number, model_name, predicted_numbers, confidence, prediction_time = row

        # Skip nếu (draw, model) đã có trên Supabase
        if (draw_number, model_name) in existing_pg:
            # Vẫn cần map id_map cho bước 2
            pg_cur.execute(
                "SELECT id FROM predictions WHERE draw_number=%s AND model_name=%s LIMIT 1",
                (draw_number, model_name)
            )
            row_pg = pg_cur.fetchone()
            if row_pg:
                id_map[old_id] = row_pg[0]
            skipped += 1
            continue

        # Ensure JSON string
        if not isinstance(predicted_numbers, str):
            predicted_numbers = json.dumps(predicted_numbers)

        batch.append((draw_number, model_name, predicted_numbers, confidence, prediction_time))
        batch_old_ids.append(old_id)

        if len(batch) >= BATCH_SIZE:
            ins, skp = flush_predictions(batch, batch_old_ids)
            inserted += ins
            skipped += skp
            elapsed = time.time() - t0
            rate = i / max(elapsed, 0.001)
            eta = (total_local - i) / rate
            logger.info("Predictions: %s/%s  ✅ %s  ⏭ %s  ETA: %.0fs",
                        f"{i:,}", f"{total_local:,}",
                        f"{inserted:,}", f"{skipped:,}", eta)
            batch = []
            batch_old_ids = []

    # Flush cuối
    if batch:
        ins, skp = flush_predictions(batch, batch_old_ids)
        inserted += ins
        skipped += skp

    logger.info("✅ STEP 1 xong: inserted=%s skipped=%s map_size=%s",
                f"{inserted:,}", f"{skipped:,}", f"{len(id_map):,}")

    # ────────────────────────────────────────────────────────────
    # STEP 2: Import prediction_results (dùng id_map để convert FK)
    # ────────────────────────────────────────────────────────────
    logger.info("─── STEP 2: Import prediction_results ───")

    sq_cur.execute("SELECT COUNT(*) FROM prediction_results")
    total_pr_local = sq_cur.fetchone()[0]
    pg_cur.execute("SELECT COUNT(*) FROM prediction_results")
    total_pr_remote = pg_cur.fetchone()[0]
    logger.info("SQLite: %s pred_results | Supabase: %s pred_results",
                f"{total_pr_local:,}", f"{total_pr_remote:,}")

    # Set các prediction_id đã có trên Supabase (tránh duplicate)
    pg_cur.execute("SELECT prediction_id FROM prediction_results")
    existing_pr_ids = {r[0] for r in pg_cur.fetchall()}
    logger.info("Supabase đã có %s prediction_results", f"{len(existing_pr_ids):,}")

    sq_cur.execute("""
        SELECT prediction_id, draw_number, actual_numbers, match_count, is_win, created_at
        FROM prediction_results
        ORDER BY id ASC
    """)

    pr_batch = []
    pr_inserted = 0
    pr_skipped = 0
    pr_no_map = 0
    t0 = time.time()
    i = 0

    def flush_pr(batch):
        if not batch:
            return 0, 0
        try:
            execute_values(
                pg_cur,
                """INSERT INTO prediction_results
                   (prediction_id, draw_number, actual_numbers, match_count, is_win, created_at)
                   VALUES %s
                   ON CONFLICT DO NOTHING""",
                batch
            )
            pg.commit()
            return pg_cur.rowcount, len(batch) - pg_cur.rowcount
        except Exception as e:
            pg.rollback()
            logger.error("PR batch error: %s", e)
            return 0, len(batch)

    for row in sq_cur.fetchall():
        i += 1
        old_pred_id, draw_number, actual_numbers, match_count, is_win, created_at = row

        # Convert old_pred_id (SQLite) → new_pred_id (Supabase)
        new_pred_id = id_map.get(old_pred_id)
        if new_pred_id is None:
            pr_no_map += 1
            continue

        # Skip nếu đã có
        if new_pred_id in existing_pr_ids:
            pr_skipped += 1
            continue

        if not isinstance(actual_numbers, str):
            actual_numbers = json.dumps(actual_numbers)

        pr_batch.append((new_pred_id, draw_number, actual_numbers, match_count, bool(is_win), created_at))

        if len(pr_batch) >= BATCH_SIZE:
            ins, skp = flush_pr(pr_batch)
            pr_inserted += ins
            pr_skipped += skp
            elapsed = time.time() - t0
            rate = i / max(elapsed, 0.001)
            eta = (total_pr_local - i) / rate
            logger.info("Pred_results: %s/%s  ✅ %s  ⏭ %s  ETA: %.0fs",
                        f"{i:,}", f"{total_pr_local:,}",
                        f"{pr_inserted:,}", f"{pr_skipped:,}", eta)
            pr_batch = []

    if pr_batch:
        ins, skp = flush_pr(pr_batch)
        pr_inserted += ins
        pr_skipped += skp

    logger.info("═" * 50)
    logger.info("✅ HOÀN TẤT")
    logger.info("  Predictions:      inserted=%s skipped=%s", f"{inserted:,}", f"{skipped:,}")
    logger.info("  Pred_results:     inserted=%s skipped=%s no_map=%s",
                f"{pr_inserted:,}", f"{pr_skipped:,}", f"{pr_no_map:,}")
    logger.info("═" * 50)

    # Refresh model_stats trên Supabase
    logger.info("Refreshing model_stats...")
    try:
        for model in ['markov_order_2', 'cold_number_window_30', 'ml_ensemble', 'hybrid_model', 'lstm']:
            for window in [100, 200, 300]:
                pg_cur.execute("""
                    SELECT COUNT(*) as total,
                           SUM(CASE WHEN pr.is_win THEN 1 ELSE 0 END) as wins
                    FROM (
                        SELECT pr.is_win
                        FROM prediction_results pr
                        JOIN predictions p ON pr.prediction_id = p.id
                        WHERE p.model_name = %s
                        ORDER BY pr.created_at DESC
                        LIMIT %s
                    ) sub CROSS JOIN (SELECT 1) dummy, prediction_results pr
                    WHERE 1=0
                """, (model, window))
                # Simpler approach:
                pg_cur.execute("""
                    SELECT COUNT(*), COALESCE(SUM(CASE WHEN is_win THEN 1 ELSE 0 END), 0)
                    FROM (
                        SELECT pr.is_win
                        FROM prediction_results pr
                        JOIN predictions p ON pr.prediction_id = p.id
                        WHERE p.model_name = %s
                        ORDER BY pr.created_at DESC
                        LIMIT %s
                    ) x
                """, (model, window))
                total_w, wins_w = pg_cur.fetchone()
                win_rate = (wins_w / total_w) if total_w > 0 else 0.0
                pg_cur.execute("""
                    INSERT INTO model_stats (model_name, window_size, total_predictions, wins, win_rate, updated_at)
                    VALUES (%s, %s, %s, %s, %s, NOW())
                    ON CONFLICT (model_name, window_size) DO UPDATE
                    SET total_predictions = EXCLUDED.total_predictions,
                        wins = EXCLUDED.wins,
                        win_rate = EXCLUDED.win_rate,
                        updated_at = NOW()
                """, (model, window, total_w, wins_w, win_rate))
        pg.commit()
        logger.info("✅ model_stats refreshed")
    except Exception as e:
        pg.rollback()
        logger.warning("model_stats refresh error: %s", e)

    sq.close()
    pg.close()


if __name__ == "__main__":
    main()
