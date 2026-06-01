"""
Bingo18 Fraud Detector
Thu thập dữ liệu cược trước mỗi phiên → so sánh với kết quả
→ phát hiện gian lận thống kê sau 200+ phiên
"""
# -*- coding: utf-8 -*-
import sys, io
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8', errors='replace')

import requests
import sqlite3
import time
import json
from datetime import datetime, timezone
from itertools import combinations_with_replacement

# ── Cấu hình ──────────────────────────────────────────────────────────────────
BASE_URL  = "https://api.vietlott-sms.vn/mobile-api"
DB_FILE   = "bingo18_fraud_data.db"
INTERVAL  = 360   # 6 phút/phiên (giây)
PHONE     = "0938988494"   # điền số điện thoại tài khoản
PASSWORD  = "Pts290693@"   # điền mật khẩu

# Tỷ lệ thưởng (từ ảnh app)
TY_LE_TONG = {
    3:120, 4:40, 5:30, 6:12, 7:8,  8:5.5,
    9:4.7,10:4.4,11:4.4,12:4.7,13:5.5,
    14:8, 15:12,16:20,17:40,18:120
}
TY_LE_TRIPLE_CU_THE = 120
TY_LE_TRIPLE_BAT_KY = 20
TY_LE_DOUBLE        = 7.5
TY_LE_SIZE = {"NHO": 1.5, "HOA": 2.0, "LON": 1.5}

# ── Database ───────────────────────────────────────────────────────────────────
def init_db():
    con = sqlite3.connect(DB_FILE)
    con.executescript("""
        CREATE TABLE IF NOT EXISTS phien (
            ky_quay       TEXT PRIMARY KEY,
            collected_at  TEXT,
            -- SIZE bets
            bet_nho REAL, bet_hoa REAL, bet_lon REAL,
            -- Tổng cụ thể
            bet_t3  REAL, bet_t4  REAL, bet_t5  REAL, bet_t6  REAL,
            bet_t7  REAL, bet_t8  REAL, bet_t9  REAL, bet_t10 REAL,
            bet_t11 REAL, bet_t12 REAL, bet_t13 REAL, bet_t14 REAL,
            bet_t15 REAL, bet_t16 REAL, bet_t17 REAL, bet_t18 REAL,
            -- Triple cụ thể
            bet_tr1 REAL, bet_tr2 REAL, bet_tr3 REAL,
            bet_tr4 REAL, bet_tr5 REAL, bet_tr6 REAL,
            bet_triple_bat_ky REAL,
            -- Double
            bet_d1 REAL, bet_d2 REAL, bet_d3 REAL,
            bet_d4 REAL, bet_d5 REAL, bet_d6 REAL,
            -- Raw JSON
            raw_json TEXT,
            -- Kết quả
            result_n1 INTEGER, result_n2 INTEGER, result_n3 INTEGER,
            result_tong INTEGER, result_size TEXT,
            result_at TEXT
        );
        CREATE TABLE IF NOT EXISTS phan_tich (
            ky_quay       TEXT PRIMARY KEY,
            tong_pool     REAL,
            nha_cai_muon_combo TEXT,
            nha_cai_loi_max    REAL,
            ket_qua_combo TEXT,
            nha_cai_loi_thuc   REAL,
            rank_ket_qua INTEGER,   -- 1=muốn nhất, 56=sợ nhất
            is_fraud_candidate INTEGER
        );
    """)
    con.commit()
    return con

# ── Auth ───────────────────────────────────────────────────────────────────────
def login(phone: str, password: str) -> str:
    resp = requests.post(f"{BASE_URL}/customerSignOn/passwordSignOn",
        json={"phone": phone, "password": password},
        timeout=10)
    resp.raise_for_status()
    data = resp.json()
    token = data.get("data", {}).get("accessToken") or data.get("accessToken")
    if not token:
        raise ValueError(f"Không lấy được token: {data}")
    print(f"[AUTH] Đăng nhập thành công")
    return token

# ── Fetch betting stats ────────────────────────────────────────────────────────
def fetch_stats(token: str, ky_quay: str = None) -> dict:
    headers = {"Authorization": f"Bearer {token}"}
    params  = {}
    if ky_quay:
        params["drawCode"] = ky_quay
    resp = requests.get(f"{BASE_URL}/common/getStatisticGbingoTicket",
        headers=headers, params=params, timeout=10)
    resp.raise_for_status()
    return resp.json()

# ── Fetch draw result ──────────────────────────────────────────────────────────
def fetch_result(token: str, ky_quay: str) -> dict:
    headers = {"Authorization": f"Bearer {token}"}
    resp = requests.get(f"{BASE_URL}/gameDrawResult/getGameDrawResultDetail",
        headers=headers,
        params={"gameCode": "BINGO18", "drawCode": ky_quay},
        timeout=10)
    resp.raise_for_status()
    return resp.json()

# ── Tính lợi nhuận nhà cái ────────────────────────────────────────────────────
def tinh_loi_nhuan(bets: dict, combo: tuple) -> float:
    """
    combo: (a, b, c) với a<=b<=c, các số từ 1-6
    Trả về: lợi nhuận nhà cái (âm = lỗ)
    """
    a, b, c = combo
    tong = a + b + c
    dem  = {i: combo.count(i) for i in range(1, 7)}
    is_triple = (a == b == c)

    # SIZE
    if tong <= 9:    size = "NHO"
    elif tong <= 11: size = "HOA"
    else:            size = "LON"

    phai_tra = 0.0

    # 1. SIZE
    phai_tra += bets.get(f"bet_{size.lower()}", 0) * TY_LE_SIZE[size]

    # 2. Tổng cụ thể
    phai_tra += bets.get(f"bet_t{tong}", 0) * TY_LE_TONG[tong]

    # 3. Triple
    if is_triple:
        phai_tra += bets.get(f"bet_tr{a}", 0)    * TY_LE_TRIPLE_CU_THE
        phai_tra += bets.get("bet_triple_bat_ky", 0) * TY_LE_TRIPLE_BAT_KY

    # 4. Double (đúng 2 số trùng, không phải triple)
    for num in range(1, 7):
        if dem[num] == 2:
            phai_tra += bets.get(f"bet_d{num}", 0) * TY_LE_DOUBLE

    tong_pool = sum(v for k, v in bets.items()
                    if k.startswith("bet_") and isinstance(v, (int, float)))
    return tong_pool - phai_tra

# ── Phân tích 56 tổ hợp ───────────────────────────────────────────────────────
def phan_tich_56(bets: dict) -> list:
    results = []
    for combo in combinations_with_replacement(range(1, 7), 3):
        loi = tinh_loi_nhuan(bets, combo)
        results.append({"combo": combo, "loi_nhuan": loi})
    results.sort(key=lambda x: -x["loi_nhuan"])
    return results   # index 0 = nhà cái muốn nhất

# ── Parse API response → bets dict ────────────────────────────────────────────
def parse_stats(raw: dict) -> dict:
    """
    Cố gắng parse nhiều format API khác nhau.
    Điều chỉnh key mapping khi biết response thực tế.
    """
    bets = {}
    data = raw.get("data") or raw

    # --- SIZE ---
    # Thử các key phổ biến
    size_data = data.get("statisticSizeTicket") or data.get("sizeTicket") or {}
    for item in (size_data if isinstance(size_data, list) else [size_data]):
        t = (item.get("type") or item.get("sizeType") or "").upper()
        amt = float(item.get("totalAmount") or item.get("amount") or 0)
        if "NHO" in t or t in ("S", "SMALL"):   bets["bet_nho"] = amt
        elif "HOA" in t or t in ("M", "MED"):   bets["bet_hoa"] = amt
        elif "LON" in t or t in ("L", "BIG"):   bets["bet_lon"] = amt

    # --- Tổng cụ thể ---
    sum_data = data.get("statisticSumTicket") or data.get("sumTicket") or []
    for item in (sum_data if isinstance(sum_data, list) else []):
        s   = int(item.get("sumValue") or item.get("sum") or 0)
        amt = float(item.get("totalAmount") or item.get("amount") or 0)
        if 3 <= s <= 18:
            bets[f"bet_t{s}"] = amt

    # --- Triple cụ thể ---
    triple_data = data.get("statisticTripleTicket") or data.get("tripleTicket") or []
    for item in (triple_data if isinstance(triple_data, list) else []):
        n   = int(item.get("number") or item.get("num") or 0)
        amt = float(item.get("totalAmount") or item.get("amount") or 0)
        if 1 <= n <= 6:
            bets[f"bet_tr{n}"] = amt

    # --- Triple bất kỳ ---
    any_triple = data.get("statisticAnyTripleTicket") or data.get("anyTriple") or {}
    if isinstance(any_triple, dict):
        bets["bet_triple_bat_ky"] = float(any_triple.get("totalAmount") or 0)
    elif isinstance(any_triple, (int, float)):
        bets["bet_triple_bat_ky"] = float(any_triple)

    # --- Double ---
    double_data = data.get("statisticDoubleTicket") or data.get("doubleTicket") or []
    for item in (double_data if isinstance(double_data, list) else []):
        n   = int(item.get("number") or item.get("num") or 0)
        amt = float(item.get("totalAmount") or item.get("amount") or 0)
        if 1 <= n <= 6:
            bets[f"bet_d{n}"] = amt

    return bets

# ── Lưu dữ liệu ───────────────────────────────────────────────────────────────
def save_phien(con, ky_quay: str, bets: dict, raw: dict):
    con.execute("""
        INSERT OR REPLACE INTO phien
        (ky_quay, collected_at,
         bet_nho, bet_hoa, bet_lon,
         bet_t3,bet_t4,bet_t5,bet_t6,bet_t7,bet_t8,bet_t9,bet_t10,
         bet_t11,bet_t12,bet_t13,bet_t14,bet_t15,bet_t16,bet_t17,bet_t18,
         bet_tr1,bet_tr2,bet_tr3,bet_tr4,bet_tr5,bet_tr6,
         bet_triple_bat_ky,
         bet_d1,bet_d2,bet_d3,bet_d4,bet_d5,bet_d6,
         raw_json)
        VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
    """, (
        ky_quay,
        datetime.now(timezone.utc).isoformat(),
        bets.get("bet_nho",0), bets.get("bet_hoa",0), bets.get("bet_lon",0),
        *[bets.get(f"bet_t{i}",0) for i in range(3,19)],
        *[bets.get(f"bet_tr{i}",0) for i in range(1,7)],
        bets.get("bet_triple_bat_ky",0),
        *[bets.get(f"bet_d{i}",0) for i in range(1,7)],
        json.dumps(raw, ensure_ascii=False)
    ))
    con.commit()

def save_result(con, ky_quay: str, n1: int, n2: int, n3: int):
    tong = n1 + n2 + n3
    if tong <= 9:    size = "NHO"
    elif tong <= 11: size = "HOA"
    else:            size = "LON"
    con.execute("""
        UPDATE phien SET
            result_n1=?, result_n2=?, result_n3=?,
            result_tong=?, result_size=?, result_at=?
        WHERE ky_quay=?
    """, (n1, n2, n3, tong, size,
          datetime.now(timezone.utc).isoformat(), ky_quay))
    con.commit()

# ── Báo cáo thống kê gian lận ─────────────────────────────────────────────────
def bao_cao(con):
    rows = con.execute("""
        SELECT * FROM phien
        WHERE result_n1 IS NOT NULL
        ORDER BY ky_quay DESC
    """).fetchall()
    cols = [d[0] for d in con.execute("SELECT * FROM phien LIMIT 0").description]

    if not rows:
        print("Chưa có dữ liệu kết quả.")
        return

    total = len(rows)
    fraud_count = 0
    rank_sum = 0

    for row in rows:
        bets = dict(zip(cols, row))
        result_combo = tuple(sorted([
            bets["result_n1"], bets["result_n2"], bets["result_n3"]
        ]))
        ranking = phan_tich_56(bets)
        rank = next((i+1 for i,r in enumerate(ranking)
                     if r["combo"] == result_combo), 56)
        rank_sum += rank
        if rank <= 10:
            fraud_count += 1

    avg_rank  = rank_sum / total
    fraud_pct = fraud_count / total * 100

    print(f"\n{'='*50}")
    print(f"PHÂN TÍCH GIAN LẬN — {total} phiên")
    print(f"{'='*50}")
    print(f"  Rank TB (1=muốn nhất, 56=sợ nhất): {avg_rank:.1f}")
    print(f"  Kỳ vọng ngẫu nhiên: ~28.5")
    print(f"  Tỷ lệ kết quả nằm trong top 10 lời nhất: {fraud_pct:.1f}%")
    print(f"  Kỳ vọng ngẫu nhiên: ~17.9%")
    if avg_rank < 20 and fraud_pct > 30:
        print(f"\n  ⚠️  NGHI NGỜ GIAN LẬN CAO — kết quả lệch về phía nhà cái")
    elif avg_rank < 25:
        print(f"\n  ⚠️  Có dấu hiệu lệch nhẹ — cần thêm dữ liệu")
    else:
        print(f"\n  ✅ Chưa phát hiện dấu hiệu gian lận rõ ràng")

# ── Main loop ─────────────────────────────────────────────────────────────────
def main():
    con = init_db()

    if not PHONE or not PASSWORD:
        print("⚠️  Chưa điền PHONE và PASSWORD ở đầu file!")
        print("   Điền vào rồi chạy lại.")
        return

    print("Đăng nhập...")
    token = login(PHONE, PASSWORD)
    print(f"Bắt đầu thu thập dữ liệu. Nhấn Ctrl+C để dừng.\n")

    last_ky = None

    while True:
        try:
            # Lấy stats phiên hiện tại
            raw = fetch_stats(token)
            print(f"[RAW] {json.dumps(raw, ensure_ascii=False)[:300]}")

            ky_quay = (raw.get("data") or raw).get("drawCode") or \
                      (raw.get("data") or raw).get("currentDrawCode")

            if not ky_quay:
                print(f"[{datetime.now():%H:%M:%S}] Không tìm thấy ky_quay trong response")
                time.sleep(30)
                continue

            if ky_quay != last_ky:
                print(f"\n[{datetime.now():%H:%M:%S}] Phiên mới: #{ky_quay}")

                # Lấy kết quả phiên trước (nếu có)
                if last_ky:
                    try:
                        res = fetch_result(token, last_ky)
                        res_data = res.get("data") or res
                        nums = res_data.get("drawResults") or res_data.get("results") or []
                        if len(nums) >= 3:
                            save_result(con, last_ky, nums[0], nums[1], nums[2])
                            print(f"  → Kết quả #{last_ky}: {nums[0]}-{nums[1]}-{nums[2]}")
                    except Exception as e:
                        print(f"  → Lỗi lấy kết quả #{last_ky}: {e}")

                # Lưu stats phiên mới
                bets = parse_stats(raw)
                tong_pool = sum(v for v in bets.values() if isinstance(v, float))
                print(f"  Pool: {tong_pool:,.0f}đ | Keys: {list(bets.keys())}")

                if bets:
                    save_phien(con, ky_quay, bets, raw)
                    ranking = phan_tich_56(bets)
                    top3 = ranking[:3]
                    worst = ranking[-1]
                    print(f"  Nhà cái muốn nhất: "
                          f"{top3[0]['combo']} (lời {top3[0]['loi_nhuan']:,.0f}đ)")
                    print(f"  Nhà cái sợ nhất:   "
                          f"{worst['combo']} (lỗ {-worst['loi_nhuan']:,.0f}đ)")

                last_ky = ky_quay

                # Báo cáo mỗi 50 phiên
                count = con.execute(
                    "SELECT COUNT(*) FROM phien WHERE result_n1 IS NOT NULL"
                ).fetchone()[0]
                if count > 0 and count % 50 == 0:
                    bao_cao(con)

            time.sleep(60)  # Check mỗi 1 phút

        except KeyboardInterrupt:
            print("\nDừng. Xuất báo cáo...")
            bao_cao(con)
            break
        except requests.exceptions.HTTPError as e:
            if e.response and e.response.status_code == 401:
                print("Token hết hạn, đăng nhập lại...")
                token = login(PHONE, PASSWORD)
            else:
                print(f"HTTP Error: {e}")
                time.sleep(30)
        except Exception as e:
            print(f"Lỗi: {e}")
            time.sleep(30)

if __name__ == "__main__":
    main()
