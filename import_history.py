"""
import_history.py - Import lịch sử Bingo18 vào database

Nguồn dữ liệu:
  1. GitHub (vietvudanh/vietlott-data) - cập nhật hàng ngày, ổn định nhất
     → Dùng cho bulk import lịch sử cũ
  2. vietlott.vn scraping - chỉ dùng khi cần kỳ MỚI NHẤT (1-2 ngày gần nhất)
     → GitHub cập nhật chậm ~1 ngày, scraping bù phần chênh lệch

Logic:
  - GitHub có đến kỳ ~N
  - vietlott.vn có đến kỳ N+260 (khoảng 1 ngày mới hơn)
  - Scraping chỉ cần lấy 260 kỳ đó, không cần lấy toàn bộ

Usage:
    python import_history.py         # GitHub full import
    python import_history.py 500     # Chỉ 500 kỳ gần nhất từ GitHub
    python import_history.py --new   # Scrape kỳ mới nhất từ vietlott.vn (tối đa 300 kỳ)
"""

import json
import logging
import os
import re
import socket
import sqlite3
import sys
import time

import requests
from bs4 import BeautifulSoup

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s"
)
logger = logging.getLogger(__name__)

# ── Config ────────────────────────────────────────────────────
try:
    import config as _cfg
    DB_PATH = _cfg.DB_PATH
except Exception:
    DB_PATH = os.environ.get("DB_PATH", "data/bingo18.db")

GITHUB_URL = (
    "https://raw.githubusercontent.com/vietvudanh/vietlott-data"
    "/main/data/bingo18.jsonl"
)
HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0"
    ),
    "Referer": "https://vietlott.vn/",
}
DETAIL_URL = (
    "https://vietlott.vn/vi/trung-thuong/ket-qua-trung-thuong"
    "/view-detail-bingo18-result"
)
LIST_URL = (
    "https://vietlott.vn/vi/trung-thuong/ket-qua-trung-thuong"
    "/winning-number-bingo18"
)


# ── DB helpers ────────────────────────────────────────────────

def _get_conn():
    os.makedirs(os.path.dirname(DB_PATH) or ".", exist_ok=True)
    conn = sqlite3.connect(DB_PATH)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS draw_history (
            id            INTEGER PRIMARY KEY AUTOINCREMENT,
            draw_number   INTEGER UNIQUE NOT NULL,
            draw_time     TEXT NOT NULL,
            numbers       TEXT NOT NULL,
            size_category TEXT NOT NULL,
            sum_value     INTEGER NOT NULL,
            created_at    TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )""")
    conn.commit()
    return conn


def _size_cat(s: int) -> str:
    if 3 <= s <= 9:   return "NHO"
    if 10 <= s <= 11: return "HOA"
    return "LON"


def _insert(conn, draw_number: int, numbers: list, draw_time: str = "") -> int:
    s = sum(numbers)
    try:
        conn.execute(
            "INSERT OR IGNORE INTO draw_history "
            "(draw_number, draw_time, numbers, size_category, sum_value) "
            "VALUES (?, ?, ?, ?, ?)",
            (draw_number, draw_time,
             json.dumps(sorted(numbers)), _size_cat(s), s)
        )
        return conn.execute("SELECT changes()").fetchone()[0]
    except Exception as e:
        logger.debug("Insert #%d error: %s", draw_number, e)
        return 0


def _max_draw_in_db() -> int:
    """Kỳ lớn nhất hiện có trong DB."""
    try:
        conn = sqlite3.connect(DB_PATH)
        result = conn.execute(
            "SELECT MAX(draw_number) FROM draw_history"
        ).fetchone()[0]
        conn.close()
        return result or 0
    except Exception:
        return 0


# ── Nguồn 1: GitHub ───────────────────────────────────────────

def import_from_github(limit: int = 0) -> tuple:
    """
    Tải lịch sử từ GitHub.
    Trả về (inserted, max_draw_in_github).
    """
    logger.info("Đang tải dữ liệu từ GitHub...")
    try:
        resp = requests.get(GITHUB_URL, headers=HEADERS, timeout=30)
        if resp.status_code != 200:
            logger.error("GitHub HTTP %d", resp.status_code)
            return 0, 0
        logger.info("GitHub: %d bytes → đang parse...", len(resp.content))
    except Exception as e:
        logger.error("GitHub fetch error: %s", e)
        return 0, 0

    records = []
    for line in resp.text.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            obj  = json.loads(line)
            nums = [int(n) for n in obj["result"]]
            if len(nums) != 3 or not all(1 <= n <= 6 for n in nums):
                continue
            records.append({
                "draw_number": int(obj["id"]),
                "numbers":     nums,
                "draw_time":   obj.get("date", ""),
            })
        except Exception:
            continue

    if not records:
        logger.warning("Không parse được dữ liệu từ GitHub")
        return 0, 0

    records.sort(key=lambda x: x["draw_number"])
    github_max = records[-1]["draw_number"]

    if limit:
        records = records[-limit:]

    logger.info("Parse xong %d kỳ (#%d → #%d)",
                len(records), records[0]["draw_number"], records[-1]["draw_number"])

    conn = _get_conn()
    inserted = 0
    for r in records:
        inserted += _insert(conn, r["draw_number"], r["numbers"], r["draw_time"])
    conn.commit()
    conn.close()

    logger.info("✅ GitHub: %d kỳ mới thêm / %d kỳ đọc", inserted, len(records))
    return inserted, github_max


# ── Nguồn 2: vietlott.vn scraping (chỉ kỳ mới nhất) ─────────

def _safe_get(session, url, params=None, timeout=8) -> requests.Response | None:
    """
    GET với hard timeout ở socket level.
    Tránh hang vô tận khi vietlott.vn chấp nhận TCP nhưng không gửi response.
    """
    old_timeout = socket.getdefaulttimeout()
    try:
        socket.setdefaulttimeout(timeout)
        resp = session.get(url, params=params, timeout=timeout)
        return resp
    except (requests.exceptions.Timeout,
            requests.exceptions.ConnectionError,
            OSError, Exception) as e:
        logger.debug("safe_get error: %s", type(e).__name__)
        return None
    finally:
        socket.setdefaulttimeout(old_timeout)


def _latest_draw_id_on_web(session) -> int:
    """Lấy draw_id mới nhất từ vietlott.vn."""
    resp = _safe_get(session, LIST_URL, timeout=8)
    if not resp:
        return 0
    ids = re.findall(r'[?&]id=0*(\d{4,})', resp.text)
    return max(int(x) for x in ids) if ids else 0


def _fetch_one_draw(session, draw_id: int) -> list | None:
    """Scrape 3 số của một kỳ từ vietlott.vn."""
    resp = _safe_get(
        session, DETAIL_URL,
        params={"nocatche": "1", "id": "%07d" % draw_id},
        timeout=8
    )
    if not resp or resp.status_code != 200:
        return None

    soup = BeautifulSoup(resp.text, "html.parser")
    spans = (soup.select("span.bong_tron_bingo")
             or soup.select(".bong_tron_bingo")
             or [])
    nums = []
    for sp in spans:
        t = sp.get_text(strip=True)
        if t.isdigit() and 1 <= int(t) <= 6:
            nums.append(int(t))
        if len(nums) == 3:
            break
    return nums if len(nums) == 3 else None


def import_new_from_web(max_new: int = 300) -> int:
    """
    Scrape chỉ những kỳ MỚI NHẤT chưa có trong DB và chưa có trên GitHub.
    Tối đa max_new kỳ, mỗi request có timeout cứng 8s.
    """
    db_max = _max_draw_in_db()
    if db_max == 0:
        logger.error("DB trống — hãy chạy GitHub import trước")
        return 0

    logger.info("DB hiện có đến kỳ #%d — đang kiểm tra vietlott.vn...", db_max)

    session = requests.Session()
    session.headers.update(HEADERS)

    web_max = _latest_draw_id_on_web(session)
    if not web_max:
        logger.warning("Không lấy được draw_id từ vietlott.vn")
        return 0

    gap = web_max - db_max
    if gap <= 0:
        logger.info("✅ DB đã cập nhật! (DB=#%d, Web=#%d)", db_max, web_max)
        return 0

    to_fetch = min(gap, max_new)
    logger.info("Gap: %d kỳ (#%d → #%d) → sẽ scrape %d kỳ",
                gap, db_max + 1, web_max, to_fetch)

    conn = _get_conn()
    inserted = 0
    failed   = 0
    consec_fail = 0  # consecutive failures → dừng sớm

    start_id = db_max + 1
    end_id   = db_max + to_fetch + 1

    for draw_id in range(start_id, end_id):
        nums = _fetch_one_draw(session, draw_id)
        if nums:
            inserted += _insert(conn, draw_id, nums)
            consec_fail = 0
        else:
            failed      += 1
            consec_fail += 1
            if consec_fail >= 5:
                logger.warning(
                    "5 lỗi liên tiếp từ #%d → dừng sớm "
                    "(vietlott.vn đang chặn)", draw_id
                )
                break

        # Progress log
        done = draw_id - start_id + 1
        if done % 20 == 0 or draw_id == end_id - 1:
            logger.info("  %d/%d | ✅ %d  ❌ %d", done, to_fetch, inserted, failed)

        time.sleep(0.5)  # tử tế hơn với server

    conn.commit()
    conn.close()
    logger.info("✅ Web scrape xong: %d kỳ mới thêm, %d lỗi", inserted, failed)
    return inserted


# ── Main ──────────────────────────────────────────────────────

def main():
    args      = sys.argv[1:]
    use_new   = "--new" in args
    use_scrape = "--scrape" in args  # alias cho --new
    limit     = 0
    for a in args:
        if a.isdigit():
            limit = int(a)

    if use_new or use_scrape:
        # Chỉ lấy kỳ mới chưa có trong DB
        import_new_from_web(max_new=limit or 300)
        return

    # ── GitHub full import ────────────────────────────────────
    inserted, github_max = import_from_github(limit=limit)
    db_max = _max_draw_in_db()

    if github_max and db_max < github_max:
        # Vẫn còn kỳ trong GitHub chưa import (không nên xảy ra)
        logger.warning("Còn kỳ chưa import! DB=#%d, GitHub=#%d", db_max, github_max)

    gap = db_max - github_max if github_max else 0
    if gap > 0:
        logger.info(
            "ℹ️  GitHub có đến #%d, vietlott.vn có đến ~#%d (gap≈%d kỳ ≈%.1f ngày)",
            github_max,
            db_max + gap,
            gap,
            gap / 240
        )
        logger.info(
            "   Để lấy kỳ mới nhất: python import_history.py --new"
        )


if __name__ == "__main__":
    main()
