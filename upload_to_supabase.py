"""
sync_to_supabase.py
Đồng bộ dữ liệu từ SQLite local lên Supabase PostgreSQL.

CLI usage:
    python sync_to_supabase.py --mode bulk
    python sync_to_supabase.py --mode bulk --db path/to/file.db
    python sync_to_supabase.py --mode check
"""

import argparse, json, logging, os, sys
from datetime import datetime
from typing import Dict, List, Optional

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger(__name__)

SUPABASE_URL = os.environ.get("DATABASE_URL", "")  # REQUIRED: set trong .env
DEFAULT_SQLITE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "bingo18.db")


class VietlottFetcher:
    def get_latest(self) -> Optional[Dict]:
        try:
            from vietlott_fetcher import get_latest_result
            return get_latest_result()
        except Exception as e:
            logger.warning("VietlottFetcher.get_latest error: %s", e)
            return None

    def fetch_by_id(self, draw_id: int) -> Optional[Dict]:
        try:
            from vietlott_fetcher import fetch_draw_by_id
            return fetch_draw_by_id(draw_id)
        except Exception as e:
            logger.warning("VietlottFetcher.fetch_by_id(%d) error: %s", draw_id, e)
            return None


class SupabaseSync:
    def __init__(self, db_url: str = None):
        self._url = db_url or SUPABASE_URL

    def _connect(self):
        import psycopg2
        return psycopg2.connect(self._url, connect_timeout=15)

    def push(self, draw_number: int, numbers: List[int]) -> bool:
        try:
            import config
            from database import DatabaseManager
            db = DatabaseManager()
            db.insert_draw(draw_number, numbers, datetime.now())
            return True
        except Exception as e:
            logger.warning("SupabaseSync.push #%d error: %s", draw_number, e)
            return False

    def check(self) -> dict:
        try:
            conn = self._connect()
            cur  = conn.cursor()
            cur.execute("SELECT COUNT(*) FROM draw_history")
            draws = cur.fetchone()[0]
            cur.execute("SELECT COUNT(*) FROM predictions")
            preds = cur.fetchone()[0]
            cur.execute("SELECT MAX(draw_number) FROM draw_history")
            latest = cur.fetchone()[0]
            conn.close()
            return {"status": "ok", "draws": draws, "predictions": preds, "latest_draw": latest}
        except Exception as e:
            return {"status": "error", "message": str(e)}

    def bulk_sync_from_sqlite(self, sqlite_path: str = None) -> int:
        path = sqlite_path or DEFAULT_SQLITE

        if not os.path.exists(path):
            candidates = [
                "data/bingo18.db", "bingo18.db",
                os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "bingo18.db"),
            ]
            backup_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "backups")
            if os.path.exists(backup_dir):
                backups = sorted([f for f in os.listdir(backup_dir) if f.endswith('.db')], reverse=True)
                if backups:
                    candidates.insert(0, os.path.join(backup_dir, backups[0]))
            for c in candidates:
                if os.path.exists(c):
                    path = c
                    break
            else:
                logger.error("Không tìm thấy SQLite DB. Dùng --db <path>")
                return 0

        logger.info("Đọc SQLite từ: %s", path)
        try:
            import sqlite3
            conn_local = sqlite3.connect(path)
            rows = conn_local.execute(
                "SELECT draw_number, draw_time, numbers FROM draw_history ORDER BY draw_number ASC"
            ).fetchall()
            conn_local.close()
            logger.info("Đọc được %d kỳ từ SQLite", len(rows))
        except Exception as e:
            logger.error("Đọc SQLite lỗi: %s", e)
            return 0

        if not rows:
            logger.warning("SQLite trống")
            return 0

        try:
            conn_pg = self._connect()
            conn_pg.autocommit = False
            cur = conn_pg.cursor()
            cur.execute("SELECT draw_number FROM draw_history")
            existing = {r[0] for r in cur.fetchall()}
            logger.info("Supabase đã có %d kỳ", len(existing))

            synced, skipped, batch = 0, 0, []
            for draw_number, draw_time_str, numbers_str in rows:
                if draw_number in existing:
                    skipped += 1
                    continue
                try:
                    numbers = json.loads(numbers_str) if isinstance(numbers_str, str) else numbers_str
                    s = sum(numbers)
                    cat = "NHO" if s <= 9 else "HOA" if s <= 11 else "LON"
                    try:
                        dt = datetime.fromisoformat(str(draw_time_str))
                    except Exception:
                        dt = datetime.now()
                    batch.append((draw_number, dt, json.dumps(numbers), cat, s))
                except Exception as e:
                    logger.warning("Parse lỗi kỳ #%s: %s", draw_number, e)
                    continue

                if len(batch) >= 200:
                    cur.executemany(
                        "INSERT INTO draw_history (draw_number,draw_time,numbers,size_category,sum_value) "
                        "VALUES (%s,%s,%s,%s,%s) ON CONFLICT (draw_number) DO NOTHING", batch)
                    conn_pg.commit()
                    synced += len(batch)
                    logger.info("  Đã sync %d kỳ...", synced)
                    batch = []

            if batch:
                cur.executemany(
                    "INSERT INTO draw_history (draw_number,draw_time,numbers,size_category,sum_value) "
                    "VALUES (%s,%s,%s,%s,%s) ON CONFLICT (draw_number) DO NOTHING", batch)
                conn_pg.commit()
                synced += len(batch)

            conn_pg.close()
            logger.info("Bulk sync hoàn tất: %d mới, %d bỏ qua", synced, skipped)
            return synced
        except Exception as e:
            logger.error("Bulk sync lỗi: %s", e)
            return 0


def main():
    parser = argparse.ArgumentParser(description="Bingo18 Sync SQLite → Supabase")
    parser.add_argument("--mode", choices=["bulk", "check"], default="check")
    parser.add_argument("--db",   default=None, help="Đường dẫn SQLite DB")
    parser.add_argument("--url",  default=None, help="DATABASE_URL override")
    args = parser.parse_args()

    url  = args.url or os.environ.get("DATABASE_URL") or SUPABASE_URL
    sync = SupabaseSync(db_url=url)

    if args.mode == "check":
        r = sync.check()
        if r["status"] == "ok":
            print(f"✅  Kết nối OK")
            print(f"    draw_history : {r['draws']} kỳ")
            print(f"    predictions  : {r['predictions']} dự đoán")
            print(f"    Kỳ mới nhất : #{r['latest_draw']}")
        else:
            print(f"❌  Lỗi: {r['message']}")
            sys.exit(1)

    elif args.mode == "bulk":
        db_path = args.db
        if not db_path:
            backup_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "backups")
            if os.path.exists(backup_dir):
                backups = sorted([f for f in os.listdir(backup_dir) if f.endswith('.db')], reverse=True)
                if backups:
                    db_path = os.path.join(backup_dir, backups[0])

        print("🚀  Bắt đầu bulk sync...")
        if db_path:
            print(f"    SQLite : {db_path}")
        print(f"    Supabase: {url[:60]}...")

        check = sync.check()
        if check["status"] != "ok":
            print(f"❌  Không kết nối được: {check['message']}")
            sys.exit(1)
        print(f"    Supabase hiện có: {check['draws']} kỳ")

        count  = sync.bulk_sync_from_sqlite(sqlite_path=db_path)
        check2 = sync.check()
        print(f"\n✅  Hoàn tất! Upload {count} kỳ mới")
        print(f"    Tổng cộng  : {check2.get('draws','?')} kỳ")
        print(f"    Kỳ mới nhất: #{check2.get('latest_draw','?')}")


if __name__ == "__main__":
    main()