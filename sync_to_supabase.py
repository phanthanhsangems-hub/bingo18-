"""
sync_to_supabase.py  —  v4.1
====================================
Bảng: public.draw_history
  - draw_number  (INTEGER PRIMARY KEY)
  - draw_time    (TIMESTAMP)
  - numbers      (TEXT, dạng '[3, 4, 4]')
  - size_category (TEXT: 'LON'/'HOA'/'NHO')
  - sum_value    (INTEGER)
  - created_at   (TIMESTAMP)

Cách dùng:
  python sync_to_supabase.py --mode test    # kiểm tra kết nối
  python sync_to_supabase.py --mode bulk    # sync toàn bộ kỳ còn thiếu
  python sync_to_supabase.py --mode watch   # chạy liên tục mỗi 60s
"""
import argparse, logging, os, sys, time, re, threading, subprocess
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from dotenv import load_dotenv
load_dotenv()

import requests
from bs4 import BeautifulSoup
import psycopg2
from vietlott_fetcher import fetch_from_github

logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s [%(levelname)s] %(message)s',
    handlers=[
        logging.StreamHandler(),
        logging.FileHandler('sync.log', encoding='utf-8'),
    ]
)
logger = logging.getLogger(__name__)

# ──────────────────────────────────────────────────────────────
DB_CONFIG = {
    'host':            os.environ['DB_HOST'],
    'port':            int(os.environ.get('DB_PORT', 5432)),
    'dbname':          os.environ.get('DB_NAME', 'postgres'),
    'user':            os.environ['DB_USER'],
    'password':        os.environ['DB_PASSWORD'],
    'sslmode':         'require',
    'connect_timeout': 15,
}
TABLE          = '"public"."draw_history"'
FETCH_INTERVAL = 10   # giây

CLOUD_RUN_URL  = os.environ.get('CLOUD_RUN_URL', '')
TRIGGER_SECRET = os.environ.get('TRIGGER_SECRET', '')

TELEGRAM_TOKEN = os.environ.get('TELEGRAM_BOT_TOKEN', '')
TELEGRAM_CHAT  = os.environ.get('TELEGRAM_CHAT_ID', '')

BASE_URL    = "https://vietlott.vn"
HOME_URL    = f"{BASE_URL}/"
DETAIL_URL  = f"{BASE_URL}/vi/trung-thuong/ket-qua-trung-thuong/view-detail-bingo18-result"
HEADERS     = {
    'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36',
    'Accept-Language': 'vi,en-US;q=0.7,en;q=0.3',
}
# ──────────────────────────────────────────────────────────────


# ══════════════════════════════════════════════════════════════
#  VIETLOTT FETCHER
# ══════════════════════════════════════════════════════════════

_session = requests.Session()
_session.headers.update(HEADERS)


def _parse_bingo18(html: str) -> list:
    """Parse HTML → list of draw dicts."""
    soup    = BeautifulSoup(html, 'lxml')
    results = []

    for div in soup.find_all('div', class_='CssDivBingo'):
        balls = div.find_all('span', class_='bong_tron_bingo')
        nums  = []
        for b in balls:
            try:
                n = int(b.get_text(strip=True))
                if 1 <= n <= 18:
                    nums.append(n)
            except ValueError:
                pass
        if not nums:
            continue

        tr = div.find_parent('tr')
        if not tr:
            continue

        draw_id   = None
        draw_date = None

        for link in tr.find_all('a', href=True):
            m = re.search(r'[?&]id=(\d+)', link['href'])
            if m:
                draw_id = int(m.group(1))
                break

        if not draw_id:
            m = re.search(r'#0*(\d+)', tr.get_text())
            if m:
                draw_id = int(m.group(1))

        tds = tr.find_all('td')
        if tds:
            m2 = re.search(r'(\d{2}/\d{2}/\d{4})', tds[0].get_text())
            if m2:
                d, mo, y = m2.group(1).split('/')
                draw_date = f"{y}-{mo}-{d}"  # date only; time assigned by caller

        total = None
        size  = None
        if len(tds) >= 4:
            try:
                total = int(tds[2].get_text(strip=True))
            except:
                pass
            size = tds[3].get_text(strip=True)

        if nums:
            results.append({
                'draw_id':   draw_id,
                'numbers':   nums,
                'draw_date': draw_date or datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
                'total':     total,
                'size':      size,
            })

    return results


def fetch_homepage() -> list:
    try:
        r = _session.get(HOME_URL, timeout=15)
        if r.status_code == 200:
            return _parse_bingo18(r.text)
    except Exception as e:
        logger.warning(f"Homepage fetch: {e}")
    return []


def fetch_detail(draw_id: int) -> dict | None:
    url = f"{DETAIL_URL}?nocatche=1&id={draw_id:07d}"
    try:
        r = _session.get(url, timeout=15)
        if r.status_code == 200:
            results = _parse_bingo18(r.text)
            if results:
                result = results[0]
                if not result.get('draw_id'):
                    result['draw_id'] = draw_id
                return result
    except Exception as e:
        logger.debug(f"Detail #{draw_id}: {e}")
    return None


def get_latest() -> dict | None:
    results = fetch_homepage()
    if not results:
        return None
    return max(results, key=lambda x: x['draw_id'])


def get_new_since(last_id: int) -> list:
    """
    Lấy kỳ mới hơn last_id.
    Bước 1: thử homepage (nhanh, HTML tĩnh)
    Bước 2: nếu không thấy → poll tuần tự từng kỳ bằng fetch_detail
    """
    # Bước 1: homepage
    results = fetch_homepage()
    new = [r for r in results if r['draw_id'] > last_id]
    if new:
        return sorted(new, key=lambda x: x['draw_id'])

    # Bước 2: poll detail từng kỳ (tối đa 5, dừng khi miss 2 liên tiếp)
    polled = []
    next_id = last_id + 1
    consecutive_miss = 0

    for _ in range(5):
        detail = fetch_detail(next_id)
        if detail:
            polled.append(detail)
            logger.info(f"Poll ✅ #{next_id}: {detail['numbers']}")
            next_id += 1
            consecutive_miss = 0
        else:
            consecutive_miss += 1
            logger.debug(f"Poll ⏳ #{next_id}: chưa có (miss={consecutive_miss})")
            if consecutive_miss >= 2:
                break
            next_id += 1

    return polled


# ══════════════════════════════════════════════════════════════
#  SUPABASE
# ══════════════════════════════════════════════════════════════

def get_conn():
    return psycopg2.connect(**DB_CONFIG)


def get_last_draw_id(conn) -> int:
    cur = conn.cursor()
    cur.execute(f"SELECT MAX(draw_number) FROM {TABLE};")
    row = cur.fetchone()
    return row[0] if row and row[0] else 0


def size_to_category(size_text: str) -> str:
    """Unused — prefer computing from sum. Kept for reference only."""
    if not size_text:
        raise ValueError("size_to_category: empty text — compute from sum instead")
    s = size_text.strip().lower()
    if 'l' in s and 'n' not in s[:2]:
        return 'LON'
    if 'nh' in s or 'nho' in s:
        return 'NHO'
    if 'ho' in s:
        return 'HOA'
    raise ValueError(f"size_to_category: unrecognised text '{size_text}' — compute from sum instead")


def insert_draw(conn, draw: dict) -> bool:
    try:
        cur      = conn.cursor()
        nums_str = str(draw['numbers'])
        total    = draw.get('total') or sum(draw['numbers'])
        cat      = 'NHO' if total <= 9 else ('HOA' if total <= 11 else 'LON')

        cur.execute(f"""
            INSERT INTO {TABLE}
                (draw_number, draw_time, numbers, size_category, sum_value, created_at)
            VALUES (%s, %s, %s, %s, %s, NOW())
            ON CONFLICT (draw_number) DO NOTHING;
        """, (
            draw['draw_id'],
            draw.get('draw_date') or datetime.utcnow().strftime('%Y-%m-%d %H:%M:%S'),
            nums_str,
            cat,
            total,
        ))
        conn.commit()
        return cur.rowcount > 0
    except Exception as e:
        conn.rollback()
        logger.error(f"Insert #{draw.get('draw_id')}: {e}")
        return False


# ══════════════════════════════════════════════════════════════
#  TRIGGER PREDICTION (Cloud Run)
# ══════════════════════════════════════════════════════════════

def trigger_prediction():
    """Gọi Cloud Run tạo dự đoán mới và gửi Telegram."""
    try:
        r = requests.post(
            f"{CLOUD_RUN_URL}/api/trigger-prediction",
            headers={"X-Trigger-Secret": TRIGGER_SECRET},
            timeout=30,
        )
        if r.status_code == 200:
            logger.info("🤖 Trigger prediction ✅")
            return True
        logger.warning(f"Trigger prediction HTTP {r.status_code}: {r.text[:100]}")
    except Exception as e:
        logger.warning(f"Trigger prediction lỗi: {e}")
    return False


# ══════════════════════════════════════════════════════════════
#  TELEGRAM
# ══════════════════════════════════════════════════════════════

def send_telegram(draw: dict):
    nums  = draw['numbers']
    total = draw.get('total') or sum(nums)
    cat   = 'NHO' if total <= 9 else ('HOA' if total <= 11 else 'LON')
    nums_str = " - ".join(str(n) for n in nums)

    is_triple = len(set(nums)) == 1
    if is_triple:
        triple_val = nums[0]
        header = f"🎰🎰🎰 TRIPLE {triple_val}-{triple_val}-{triple_val} 🎰🎰🎰\n"
        note   = f"\n⚡ Xác suất: 1/36 (~2.78%) | Trung bình 36 kỳ mới ra 1 lần!"
    else:
        header = ""
        note   = ""

    msg = (
        f"{header}"
        f"🎯 Bingo18 #{draw['draw_id']}\n"
        f"📅 {draw.get('draw_date','')}\n"
        f"🔢 {nums_str}\n"
        f"📊 Tổng {total} | {cat}"
        f"{note}"
    )
    try:
        requests.post(
            f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/sendMessage",
            json={"chat_id": TELEGRAM_CHAT, "text": msg},
            timeout=5
        )
        if is_triple:
            logger.info(f"🎰 TRIPLE alert sent: {nums[0]}-{nums[0]}-{nums[0]}")
    except Exception as e:
        logger.warning(f"Telegram: {e}")


def check_and_alert_hot_combo(conn, draw: dict, alerted: dict):
    """
    Sau mỗi insert, kiểm tra xem bộ số vừa ra đã ra ≥3 lần hôm nay chưa.
    Nếu có và chưa alert hôm nay → gửi Telegram + ghi nhớ để tránh spam.
    alerted: dict keyed by (date_vn, combo_key) → True
    """
    if not TELEGRAM_TOKEN or not TELEGRAM_CHAT:
        return

    nums = draw['numbers']
    # sort để canonical key (3-4-4 == 4-3-4)
    combo_key = "-".join(str(n) for n in sorted(nums))

    try:
        cur = conn.cursor()
        # Count occurrences of any permutation of this multiset today
        sorted_nums = sorted(nums)
        cur.execute("""
            SELECT COUNT(*) FROM draw_history
            WHERE (SELECT array_agg(x ORDER BY x) FROM jsonb_array_elements_text(numbers::jsonb) AS x)
                  = %s::int[]
              AND (draw_time AT TIME ZONE 'UTC' AT TIME ZONE 'Asia/Ho_Chi_Minh')::date
                  = (NOW() AT TIME ZONE 'Asia/Ho_Chi_Minh')::date
        """, (sorted_nums,))
        row = cur.fetchone()
        cur.close()
        count = row[0] if row else 0
    except Exception as e:
        logger.warning(f"check_hot_combo query: {e}")
        return

    if count < 3:
        return

    # Dùng ngày VN làm key để auto-reset hàng ngày
    date_vn = datetime.now(timezone.utc).astimezone(
        ZoneInfo('Asia/Ho_Chi_Minh')
    ).strftime('%Y-%m-%d')
    alert_key = (date_vn, combo_key)

    if alerted.get(alert_key):
        return  # đã alert rồi, bỏ qua

    alerted[alert_key] = True
    nums_str = " - ".join(str(n) for n in nums)
    total = sum(nums)
    cat   = 'NHO' if total <= 9 else ('HOA' if total <= 11 else 'LON')
    fire  = '🔥' * min(count - 2, 3)
    msg = (
        f"{fire} BỘ NÓNG HÔM NAY {fire}\n"
        f"🎯 {nums_str} ra lần thứ {count} hôm nay!\n"
        f"📊 Tổng {total} | {cat}\n"
        f"⚠️ Xác suất ra lại tiếp theo tăng cao — theo dõi sát!"
    )
    try:
        requests.post(
            f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/sendMessage",
            json={"chat_id": TELEGRAM_CHAT, "text": msg},
            timeout=5
        )
        logger.info(f"🔥 Hot combo alert: {combo_key} ×{count} hôm nay")
    except Exception as e:
        logger.warning(f"Telegram hot_combo: {e}")


# ══════════════════════════════════════════════════════════════
#  FILL GAPS (GitHub source)
# ══════════════════════════════════════════════════════════════

def fill_gaps(conn, lookback: int = 500) -> int:
    """
    Upsert `lookback` kỳ gần nhất từ GitHub vào DB (safety net khi PC offline).
    Draw_number Vietlott không liên tục nên không dùng sequential gap detection.
    Trả về số kỳ đã insert mới.
    """
    try:
        github_draws = fetch_from_github(limit=lookback)
        if not github_draws:
            logger.warning("fill_gaps: GitHub không trả về dữ liệu")
            return 0

        github_map = {d["draw_number"]: d for d in github_draws}

        cur = conn.cursor()
        cur.execute(
            f"SELECT draw_number FROM {TABLE} WHERE draw_number = ANY(%s)",
            (list(github_map.keys()),),
        )
        already_in_db = set(r[0] for r in cur.fetchall())
        to_insert = {dn: d for dn, d in github_map.items() if dn not in already_in_db}

        if not to_insert:
            return 0

        logger.info("fill_gaps: %d kỳ GitHub chưa có trong DB, đang insert...", len(to_insert))

        # Group by date and sort within each day → assign 6-min offsets
        from collections import defaultdict
        by_date: dict = defaultdict(list)
        for dn, draw in to_insert.items():
            date_str = (draw.get("draw_time") or "")[:10]  # "YYYY-MM-DD"
            by_date[date_str].append((dn, draw))

        # Within each date group, we also need existing DB draws to compute correct offsets
        all_dates = list(by_date.keys())
        date_offsets: dict = {}  # date_str → {draw_number: offset}
        if all_dates:
            cur.execute(
                f"SELECT draw_number, draw_time FROM {TABLE} "
                f"WHERE draw_time::date = ANY(%s::date[]) ORDER BY draw_number",
                (all_dates,),
            )
            existing_by_date: dict = defaultdict(list)
            for dn_ex, dt_ex in cur.fetchall():
                existing_by_date[str(dt_ex)[:10]].append(dn_ex)

            for date_str, items in by_date.items():
                existing_nums = sorted(existing_by_date.get(date_str, []))
                new_nums      = sorted(dn for dn, _ in items)
                all_nums      = sorted(set(existing_nums + new_nums))
                date_offsets[date_str] = {dn: pos for pos, dn in enumerate(all_nums)}

        inserted = 0
        for dn, draw in sorted(to_insert.items()):
            nums = draw["numbers"]
            total = sum(nums)
            cat = "NHO" if total <= 9 else ("HOA" if total <= 11 else "LON")
            date_str = (draw.get("draw_time") or "")[:10]
            if date_str and date_str in date_offsets and dn in date_offsets[date_str]:
                pos = date_offsets[date_str][dn]
                base = datetime.strptime(date_str, "%Y-%m-%d")
                draw_time = (base + timedelta(minutes=pos * 6)).strftime("%Y-%m-%d %H:%M:%S")
            else:
                draw_time = draw.get("draw_time") or datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
            try:
                cur.execute(
                    f"""
                    INSERT INTO {TABLE}
                        (draw_number, draw_time, numbers, size_category, sum_value, created_at)
                    VALUES (%s, %s, %s, %s, %s, NOW())
                    ON CONFLICT (draw_number) DO NOTHING
                    """,
                    (dn, draw_time, str(nums), cat, total),
                )
                if cur.rowcount > 0:
                    inserted += 1
                    logger.info("fill_gaps: insert #%d %s", dn, nums)
            except Exception as e:
                conn.rollback()
                logger.error("fill_gaps insert #%d: %s", dn, e)
                continue
        conn.commit()
        logger.info("fill_gaps: xong, inserted=%d", inserted)
        return inserted
    except Exception as e:
        logger.error("fill_gaps lỗi: %s", e)
        return 0


# ══════════════════════════════════════════════════════════════
#  MODES
# ══════════════════════════════════════════════════════════════

def mode_test():
    conn = get_conn()
    print("✅  Kết nối Supabase thành công!")
    last = get_last_draw_id(conn)
    print(f"✅  Bảng: {TABLE}")
    print(f"✅  Kỳ cuối trong DB: #{last}")

    cur = conn.cursor()
    cur.execute(f"SELECT draw_number, draw_time, numbers, size_category, sum_value FROM {TABLE} ORDER BY draw_number DESC LIMIT 3")
    print("\nCác kỳ mới nhất trong DB:")
    for row in cur.fetchall():
        print(f"  #{row[0]}  {row[1]}  {row[2]}  {row[3]}  tổng={row[4]}")
    conn.close()

    print("\n--- Fetch Vietlott ---")
    results = fetch_homepage()
    if results:
        print(f"✅  Lấy được {len(results)} kỳ từ trang chủ:")
        for r in results:
            print(f"  #{r['draw_id']}  {r['numbers']}  {r.get('size')}  tổng={r.get('total')}")
    else:
        print("❌  Không lấy được từ trang chủ")

    print("\n--- Test trigger Cloud Run ---")
    trigger_prediction()


def mode_bulk():
    conn    = get_conn()
    last_id = get_last_draw_id(conn)
    latest  = get_latest()

    if not latest:
        logger.error("Không lấy được kỳ mới nhất từ Vietlott!")
        conn.close()
        sys.exit(1)

    latest_id = latest['draw_id']
    missing   = latest_id - last_id

    logger.info(f"DB cuối: #{last_id}  |  Vietlott mới nhất: #{latest_id}  |  Cần sync: {missing} kỳ")

    if missing <= 0:
        logger.info("✅  DB đã up-to-date!")
        conn.close()
        return

    if missing > 200:
        logger.warning(f"⚠️  Cần sync {missing} kỳ, sẽ mất khoảng {missing * 0.4 / 60:.1f} phút...")

    ins = skip = err = 0
    for draw_id in range(last_id + 1, latest_id + 1):
        draw = fetch_detail(draw_id)
        if draw:
            ok = insert_draw(conn, draw)
            if ok:
                ins += 1
                logger.info(f"  ✅  #{draw_id}  {draw['numbers']}  tổng={draw.get('total')}")
            else:
                skip += 1
        else:
            err += 1
            logger.warning(f"  ❌  #{draw_id}: không fetch được")
        time.sleep(0.35)

    logger.info(f"\n✅  Bulk sync xong!  inserted={ins}  skipped={skip}  errors={err}")
    conn.close()

    # Sau bulk → trigger prediction ngay
    if ins > 0:
        logger.info("Trigger prediction sau bulk sync...")
        trigger_prediction()


def _run_sync_predictions(limit: int = 50):
    """Backfill predictions for draws inserted by fill_gaps (runs in daemon thread)."""
    try:
        result = subprocess.run(
            [sys.executable, 'sync_predictions.py', '--limit', str(limit)],
            capture_output=True, text=True, timeout=300,
        )
        if result.returncode == 0:
            logger.info("sync_predictions backfill OK\n%s", result.stdout[-500:].strip())
        else:
            logger.warning("sync_predictions exit %d\n%s", result.returncode, result.stderr[-300:].strip())
    except Exception as e:
        logger.warning("sync_predictions failed: %s", e)


def mode_watch():
    logger.info(f"👀  Watch mode: fetch mỗi {FETCH_INTERVAL}s, fill_gaps mỗi 600s")

    FILL_GAPS_INTERVAL = 600  # 10 phút
    last_fill_time = 0
    hot_combo_alerted: dict = {}  # (date_vn, combo_key) → True; tự reset theo ngày

    while True:
        try:
            conn    = get_conn()
            last_id = get_last_draw_id(conn)
            new     = get_new_since(last_id)

            if new:
                inserted = 0
                now_utc = datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M:%S')
                for draw in new:
                    draw['draw_date'] = now_utc  # real-time stamp, accurate to ±60s
                    ok = insert_draw(conn, draw)
                    if ok:
                        inserted += 1
                        logger.info(f"  ✅  #{draw['draw_id']} {draw['numbers']} tổng={draw.get('total')} {draw.get('size')} @ {now_utc}")
                        send_telegram(draw)
                        check_and_alert_hot_combo(conn, draw, hot_combo_alerted)

                # Trigger prediction sau khi có kỳ mới (non-blocking)
                if inserted > 0:
                    threading.Thread(target=trigger_prediction, daemon=True).start()
            else:
                logger.info(f"Không có kỳ mới (last=#{last_id})")

            # fill_gaps mỗi 10 phút
            now = time.time()
            if now - last_fill_time >= FILL_GAPS_INTERVAL:
                filled = fill_gaps(conn, lookback=100)
                if filled > 0:
                    logger.info("fill_gaps: đã bù %d kỳ bị miss — backfill predictions...", filled)
                    threading.Thread(
                        target=_run_sync_predictions,
                        args=(filled + 10,),
                        daemon=True,
                    ).start()
                last_fill_time = now

            conn.close()

        except KeyboardInterrupt:
            logger.info("Dừng (Ctrl+C)")
            break
        except Exception as e:
            logger.error(f"Lỗi: {e}")

        time.sleep(FETCH_INTERVAL)


def mode_backfill():
    """
    One-time backfill: recalculate draw_time for ALL existing draws.
    Groups draws by UTC date, sorts by draw_number, assigns 6-min offsets.
    Run once after deploying this fix.
    """
    conn = get_conn()
    cur  = conn.cursor()

    cur.execute(f"SELECT COUNT(*) FROM {TABLE}")
    total = cur.fetchone()[0]
    logger.info("Backfill: %d draws to recalculate", total)

    cur.execute(f"""
        UPDATE {TABLE} SET draw_time = sub.new_time
        FROM (
            SELECT
                draw_number,
                date_trunc('day', draw_time) +
                    (ROW_NUMBER() OVER (
                        PARTITION BY date_trunc('day', draw_time)
                        ORDER BY draw_number
                    ) - 1) * INTERVAL '6 minutes'
                AS new_time
            FROM {TABLE}
        ) sub
        WHERE {TABLE}.draw_number = sub.draw_number
    """)
    updated = cur.rowcount
    conn.commit()
    conn.close()
    logger.info("Backfill complete: %d rows updated", updated)
    print(f"\n✅  Backfill done — {updated} draws recalculated (6-min intervals per day)")


def mode_gha():
    """
    GitHub Actions mode: chạy 1 lần rồi exit.
    Ưu tiên: vietlott.vn homepage → fallback GitHub JSONL.
    Trigger prediction nếu có kỳ mới.
    """
    logger.info("=== GHA mode: single-run sync ===")
    conn    = get_conn()
    last_id = get_last_draw_id(conn)
    logger.info("DB last draw: #%d", last_id)

    inserted = 0

    # ── Bước 1: thử vietlott.vn (có thể bị block từ Azure IPs)
    try:
        new_draws = get_new_since(last_id)
        if new_draws:
            now_utc = datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M:%S')
            for draw in new_draws:
                draw['draw_date'] = now_utc
                if insert_draw(conn, draw):
                    inserted += 1
                    logger.info("✅ vietlott.vn #%d %s", draw['draw_id'], draw['numbers'])
    except Exception as e:
        logger.warning("vietlott.vn fetch failed: %s — fallback to GitHub", e)

    # ── Bước 2: fallback GitHub JSONL (cập nhật hàng ngày, luôn accessible)
    if inserted == 0:
        logger.info("Fallback: GitHub JSONL...")
        try:
            gh_draws = fetch_from_github(limit=30)
            for d in gh_draws:
                if d.get('draw_number', 0) > last_id:
                    fake_draw = {
                        'draw_id':   d['draw_number'],
                        'numbers':   d['numbers'],
                        'draw_date': d.get('draw_time', ''),
                        'total':     sum(d['numbers']),
                    }
                    if insert_draw(conn, fake_draw):
                        inserted += 1
                        logger.info("✅ GitHub #%d %s", d['draw_number'], d['numbers'])
        except Exception as e:
            logger.warning("GitHub fallback failed: %s", e)

    conn.close()
    logger.info("GHA sync done — inserted=%d", inserted)

    if inserted > 0:
        logger.info("Triggering prediction...")
        trigger_prediction()
    else:
        logger.info("Không có kỳ mới.")


# ══════════════════════════════════════════════════════════════
if __name__ == '__main__':
    p = argparse.ArgumentParser(description='Bingo18 Sync → Supabase')
    p.add_argument('--mode', choices=['test', 'bulk', 'watch', 'backfill', 'gha'], default='watch')
    args = p.parse_args()

    print(f"\n{'='*52}")
    print(f"  Bingo18 Sync v4.2 — mode: {args.mode}")
    print(f"  DB: {DB_CONFIG['host']}")
    print(f"  Bảng: {TABLE}")
    print(f"{'='*52}\n")

    {'test': mode_test, 'bulk': mode_bulk, 'watch': mode_watch,
     'backfill': mode_backfill, 'gha': mode_gha}[args.mode]()
