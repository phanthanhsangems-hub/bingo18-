import os
import json
import time as _time
from collections import Counter
from datetime import datetime, timezone
from flask import Flask, jsonify, request, send_from_directory, make_response, render_template, Response
from flask_cors import CORS
from flask_limiter import Limiter
from flask_limiter.util import get_remote_address

import pandas as pd
import config
from database import DatabaseManager, USE_POSTGRES

# ── Khởi tạo app ─────────────────────────────────────────────
app = Flask(__name__)
# Restrict CORS: chỉ cho phép domain của bạn. Thay "*" bằng domain thật khi deploy.
_CORS_ORIGINS = os.environ.get("CORS_ORIGINS", "*")
CORS(app, origins=_CORS_ORIGINS)
db  = DatabaseManager()

# ── P0 Alert throttle ─────────────────────────────────────────
_last_alert_ts: float = 0.0
_ALERT_COOLDOWN_SEC   = 600   # 10 minutes between Telegram alerts

# ── Rate Limiting ─────────────────────────────────────────────
# Dùng memory storage (Cloud Run stateless – mỗi instance độc lập)
limiter = Limiter(
    key_func=get_remote_address,
    app=app,
    default_limits=["200 per minute"],
    storage_uri="memory://",
)


# ── API: Scheduler / Cron ─────────────────────────────────────
@app.route('/api/fetch-latest', methods=['GET'])
@limiter.limit("20 per minute")
def fetch_latest_result():
    """Fetch kết quả mới nhất từ Vietlott và lưu vào DB. Cloud Scheduler gọi mỗi 6 phút."""
    try:
        from vietlott_fetcher import get_latest_result
        result = get_latest_result()
        if not result:
            return jsonify({"status": "error", "message": "Không lấy được dữ liệu từ Vietlott."}), 400

        draw_number = result.get("draw_number")
        numbers     = result.get("numbers")

        if not draw_number or not numbers:
            return jsonify({"status": "error", "message": "Dữ liệu không hợp lệ.", "raw": result}), 400

        # Kiểm tra đã có trong DB chưa
        df = db.get_recent_draws(1)
        if not df.empty and int(df.iloc[0]['draw_number']) == int(draw_number):
            return jsonify({"status": "skipped", "message": f"Kỳ #{draw_number} đã có trong DB."})

        # Lưu vào DB
        db.insert_draw(draw_number, numbers)
        return jsonify({
            "status": "success",
            "message": f"Đã lưu kỳ #{draw_number}",
            "draw_number": draw_number,
            "numbers": numbers
        })
    except Exception as e:
        return jsonify({"status": "error", "message": str(e)}), 500


@app.route('/api/sync-github', methods=['GET'])
@limiter.limit("10 per minute")
def sync_from_github():
    """Sync dữ liệu từ GitHub (vietvudanh/vietlott-data). Cloud Scheduler gọi mỗi sáng."""
    try:
        import requests as req

        GITHUB_URL = "https://raw.githubusercontent.com/vietvudanh/vietlott-data/main/data/bingo18.jsonl"
        resp = req.get(GITHUB_URL, timeout=30)
        if resp.status_code != 200:
            return jsonify({"status": "error", "message": f"GitHub HTTP {resp.status_code}"}), 500

        # Parse JSONL
        records = []
        for line in resp.text.strip().splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                records.append(json.loads(line))
            except Exception:
                continue

        if not records:
            return jsonify({"status": "error", "message": "Không parse được dữ liệu từ GitHub"}), 500

        # Lấy kỳ mới nhất trong DB
        df = db.get_recent_draws(1)
        latest_in_db = int(df.iloc[0]['draw_number']) if not df.empty else 0

        # Chỉ insert kỳ mới hơn
        new_count = 0
        conn = db.get_connection()
        cur = conn.cursor()
        for rec in records:
            draw_number = rec.get("id") or rec.get("draw_number")
            numbers = rec.get("result") or rec.get("numbers")
            if not draw_number or not numbers:
                continue
            draw_number = int(draw_number)
            if draw_number <= latest_in_db:
                continue
            if isinstance(numbers, list) and len(numbers) == 3:
                total = sum(numbers)
                size = "NHO" if total <= 9 else ("HOA" if total <= 11 else "LON")
                draw_time = rec.get("date") or rec.get("draw_time") or datetime.now().isoformat()
                if USE_POSTGRES:
                    cur.execute(
                        "INSERT INTO draw_history (draw_number, numbers, draw_time, sum_value, size_category) "
                        "VALUES (%s, %s, %s, %s, %s) ON CONFLICT (draw_number) DO NOTHING",
                        (draw_number, json.dumps(numbers), draw_time, total, size)
                    )
                # old block removed
                    cur.execute(
                        "INSERT OR IGNORE INTO draw_history (draw_number, numbers, draw_time, sum_value, size_category) "
                        "VALUES (?, ?, ?, ?, ?)",
                        (draw_number, json.dumps(numbers), draw_time, total, size)
                    )
                new_count += 1
        conn.commit()
        conn.close()

        return jsonify({
            "status": "success",
            "message": f"Đã sync {new_count} kỳ mới từ GitHub",
            "total_in_file": len(records),
            "new_inserted": new_count,
            "latest_was": latest_in_db,
        })
    except Exception as e:
        return jsonify({"status": "error", "message": str(e)}), 500


@app.route('/api/predict', methods=['GET'])
@limiter.limit("20 per minute")
def auto_predict_cron():
    """Dành cho Cloud Scheduler gọi mỗi 6 phút — chạy 1 chu kỳ dự đoán đầy đủ."""
    try:
        from prediction_service import run_prediction_cycle
        result = run_prediction_cycle()
        return jsonify({"status": "success", "data": result})
    except Exception as e:
        return jsonify({"status": "error", "message": str(e)}), 500


@app.route('/api/trigger-prediction', methods=['POST'])
@limiter.limit("10 per minute")
def trigger_prediction():
    """Dự phòng – bảo mật bằng Secret Key."""
    secret = request.headers.get("X-Trigger-Secret")
    if secret != config.TRIGGER_SECRET:
        return jsonify({"error": "Unauthorized"}), 401
    try:
        from prediction_service import run_prediction_cycle
        result = run_prediction_cycle()
        return jsonify({"success": True, "prediction": result})
    except Exception as e:
        return jsonify({"error": str(e)}), 500


# ── PWA ──────────────────────────────────────────────────────
@app.route('/sw.js')
def service_worker():
    resp = make_response(send_from_directory('static', 'sw.js'))
    resp.headers['Service-Worker-Allowed'] = '/'
    resp.headers['Cache-Control'] = 'no-cache'
    return resp

@app.route('/offline')
def offline_page():
    path = os.path.join(os.path.dirname(__file__), 'templates', 'offline.html')
    with open(path, encoding='utf-8') as f:
        return f.read()

# ── API: Dashboard ────────────────────────────────────────────
@app.route('/')
def home():
    return _load_dashboard()


@app.route('/api/health')
def health_check():
    global _last_alert_ts
    result = {
        "status":     "ok",
        "timestamp":  datetime.now(timezone.utc).isoformat(),
        "components": {},
    }

    # ── Database health ───────────────────────────────────────
    db_start = _time.monotonic()
    conn = None
    try:
        conn = db.get_connection()
        cur  = conn.cursor()
        cur.execute("SELECT 1")
        cur.fetchone()
        latency_ms = round((_time.monotonic() - db_start) * 1000)
        db_status  = "error" if latency_ms > 1000 else "ok"
        result["components"]["database"] = {
            "connected":        True,
            "query_latency_ms": latency_ms,
            "status":           db_status,
        }
    except Exception as e:
        result["components"]["database"] = {
            "connected":        False,
            "query_latency_ms": None,
            "status":           "error",
        }
        result["status"] = "error"
        if conn:
            conn.close()
        return jsonify(result), 503

    # ── Sync health ───────────────────────────────────────────
    try:
        cur.execute(
            "SELECT draw_number, draw_time FROM draw_history ORDER BY draw_number DESC LIMIT 1"
        )
        row = cur.fetchone()
        if row:
            last_draw_num, last_draw_dt = row
            # Deprecated parsing – replaced below
            # New robust parsing for draw_time
            if isinstance(last_draw_dt, str):
                try:
                    parsed_dt = datetime.strptime(last_draw_dt, "%Y-%m-%d %H:%M:%S")
                    parsed_dt = parsed_dt.replace(tzinfo=timezone.utc)
                except Exception:
                    parsed_dt = datetime.now(timezone.utc)
            else:
                parsed_dt = last_draw_dt if getattr(last_draw_dt, 'tzinfo', None) else last_draw_dt.replace(tzinfo=timezone.utc)
            lag_sec = (datetime.now(timezone.utc) - parsed_dt).total_seconds()
            lag_min = round(lag_sec / 60, 1)
            sync_status = "error" if lag_min > 60 else ("warning" if lag_min > 15 else "ok")
            draw_time_str = parsed_dt.isoformat()
        else:
            last_draw_num = 0
            draw_time_str = None
            lag_min       = None
            sync_status   = "error"
        result["components"]["sync"] = {
            "last_draw_number": last_draw_num,
            "last_draw_time":   draw_time_str,
            "lag_minutes":      lag_min,
            "status":           sync_status,
        }
    except Exception:
        result["components"]["sync"] = {
            "last_draw_number": None,
            "last_draw_time":   None,
            "lag_minutes":      None,
            "status":           "error",
        }

    # ── Model health ──────────────────────────────────────────
    _MS_THRESHOLD   = 3.0   # % multiset exact match
    _SIZE_THRESHOLD = 30.0  # % size category match
    try:
        cur.execute(
            "SELECT draw_number, full_time_vietnam FROM predictions_vn ORDER BY draw_number DESC LIMIT 1"
        )
        row = cur.fetchone()
        last_pred_num = row[0] if row else 0
        pred_time_str = str(row[1]) if row and row[1] else None

        # Both win rates over last 100 evaluated predictions
        cur.execute("""
            SELECT COUNT(*),
                   COALESCE(SUM(CASE WHEN is_win      THEN 1 ELSE 0 END), 0)
            FROM (
                SELECT is_win FROM prediction_results
                WHERE actual_numbers IS NOT NULL
                ORDER BY created_at DESC LIMIT 100
            ) sub
        """)
        row100 = cur.fetchone()
        if row100 and row100[0] > 0:
            n = row100[0]
            ms_rate   = round(row100[1] / n * 100, 1)
            size_rate = round(row100[2] / n * 100, 1)
        else:
            ms_rate = size_rate = None

        if ms_rate is None:
            model_status = "warning"
        elif ms_rate < _MS_THRESHOLD or size_rate < _SIZE_THRESHOLD:
            model_status = "error"
        else:
            model_status = "ok"

        result["components"]["model"] = {
            "last_prediction_number":      last_pred_num,
            "last_prediction_time":        pred_time_str,
            "multiset_win_rate_last100":   ms_rate,
            "size_win_rate_last100":       size_rate,
            "multiset_threshold":          _MS_THRESHOLD,
            "size_threshold":              _SIZE_THRESHOLD,
            "status":                      model_status,
        }
    except Exception:
        result["components"]["model"] = {
            "last_prediction_number":    None,
            "last_prediction_time":      None,
            "multiset_win_rate_last100": None,
            "size_win_rate_last100":     None,
            "multiset_threshold":        _MS_THRESHOLD,
            "size_threshold":            _SIZE_THRESHOLD,
            "status":                    "warning",
        }

    conn.close()

    # ── Aggregate overall status ──────────────────────────────
    statuses = [c["status"] for c in result["components"].values()]
    if "error" in statuses:
        result["status"] = "error"
    elif "warning" in statuses:
        result["status"] = "warning"

    # ── Throttled Telegram alert on ERROR ─────────────────────
    if result["status"] == "error":
        now_t = _time.monotonic()
        if now_t - _last_alert_ts > _ALERT_COOLDOWN_SEC:
            _last_alert_ts = now_t
            try:
                from telegram_bot import TelegramBot
                bad = [k for k, v in result["components"].items() if v["status"] == "error"]
                TelegramBot().send_message(
                    f"🚨 <b>Bingo18 P0 Alert</b>\n"
                    f"Status: ERROR\n"
                    f"Components: {', '.join(bad)}\n"
                    f"Time: {result['timestamp']}"
                )
            except Exception:
                pass

    return jsonify(result), (503 if result["status"] == "error" else 200)


@app.route('/api/recent_draws')
@limiter.limit("60 per minute")
def get_recent_draws_api():
    try:
        limit = int(request.args.get('limit', 15))
        df    = db.get_recent_draws(limit)
        return df.to_json(orient='records')
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@app.route('/api/statistics')
@limiter.limit("60 per minute")
def get_statistics():
    try:
        stats = db.get_statistics()
        # Bổ sung today_draws và today_win_rate mà dashboard cần
        conn = db.get_connection()
        try:
            cur = conn.cursor()
            today = datetime.now().strftime('%Y-%m-%d')
            if db.__class__.__name__ == 'DatabaseManager':
                from database import USE_POSTGRES
            else:
                USE_POSTGRES = False
            from database import USE_POSTGRES as _USE_PG
            if _USE_PG:
                cur.execute(
                    "SELECT COUNT(*) FROM draw_history WHERE draw_time::date = CURRENT_DATE")
            else:
                cur.execute(
                    "SELECT COUNT(*) FROM draw_history WHERE date(draw_time) = date('now')")
            today_draws = cur.fetchone()[0] or 0

            # Win rate hôm nay (so sánh prediction vs actual)
            if _USE_PG:
                cur.execute("""
                    SELECT COUNT(*), SUM(CASE WHEN pr.is_win THEN 1 ELSE 0 END)
                    FROM prediction_results pr
                    WHERE pr.created_at::date = CURRENT_DATE
                """)
            else:
                cur.execute("""
                    SELECT COUNT(*), SUM(CASE WHEN is_win THEN 1 ELSE 0 END)
                    FROM prediction_results
                    WHERE date(created_at) = date('now')
                """)
            row = cur.fetchone()
            today_total = row[0] or 0
            today_wins  = row[1] or 0
            today_win_rate = (today_wins / today_total) if today_total > 0 else None

            # Win rate multiset vs size (overall)
            cur.execute("""
                SELECT COUNT(*),
                       COALESCE(SUM(CASE WHEN is_win      THEN 1 ELSE 0 END), 0),
                       COALESCE(SUM(CASE WHEN is_win_size THEN 1 ELSE 0 END), 0)
                FROM prediction_results
                WHERE actual_numbers IS NOT NULL
            """)
            row2 = cur.fetchone()
            total_r   = row2[0] or 0
            wins_ms   = row2[1] or 0
            wins_size = row2[2] or 0
        finally:
            conn.close()

        stats['today_draws']       = today_draws
        stats['today_win_rate']    = today_win_rate
        stats['win_rate_multiset'] = round(wins_ms   / total_r, 4) if total_r else None
        stats['win_rate_size']     = round(wins_size / total_r, 4) if total_r else None
        return jsonify(stats)
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@app.route('/api/hot_cold_numbers')
def get_hot_cold_numbers():
    try:
        window = int(request.args.get('window', 50))
        return jsonify(db.get_hot_cold_numbers(window))
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@app.route('/api/number_frequency')
def get_number_frequency():
    try:
        window = int(request.args.get('window', 100))
        return jsonify(db.get_number_frequency(window))
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@app.route('/api/next_prediction')
def get_next_prediction():
    try:
        conn = db.get_connection()
        cur  = conn.cursor()
        cur.execute(
            "SELECT predicted_numbers, confidence, model_name, draw_number, "
            "full_time_vietnam, display_time_vietnam "
            "FROM predictions_vn ORDER BY draw_number DESC LIMIT 1")
        row = conn.cursor().fetchone() if False else cur.fetchone()
        conn.close()
        if not row:
            return jsonify({})

        raw_conf   = float(row[1]) if row[1] else 0.0
        model_name = row[2]

        # Apply calibration: replace raw model score with historical win rate
        try:
            from calibration import get_calibrator
            calibrator = get_calibrator(db)
            win_prob, cal_meta = calibrator.calibrate(model_name, raw_conf)
        except Exception:
            win_prob, cal_meta = raw_conf, {}

        return jsonify({
            "predicted_numbers":    json.loads(row[0]) if isinstance(row[0], str) else row[0],
            "confidence":           win_prob,      # calibrated — honest P(win)
            "raw_confidence":       raw_conf,      # model's internal score
            "calibration":          cal_meta,
            "model_name":           model_name,
            "draw_number":          row[3],
            "prediction_time":      str(row[4]) if row[4] else None,
            "display_time_vietnam": str(row[5]) if row[5] else None,
        })
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@app.route('/api/calibration')
def get_calibration_stats():
    """Trả về win rate thực tế của từng model — nguồn gốc của calibrated confidence."""
    try:
        from calibration import get_calibrator
        calibrator = get_calibrator(db)
        result = {}
        for model_name in calibrator._rates:
            rates  = calibrator._rates[model_name]
            counts = calibrator._counts[model_name]
            cal, _ = calibrator.calibrate(model_name, 0.5)
            result[model_name] = {
                "calibrated_win_prob": round(cal, 4),
                "win_rate_last_50":    round(rates.get("last_50")  or 0, 4),
                "win_rate_last_100":   round(rates.get("last_100") or 0, 4),
                "win_rate_all_time":   round(rates.get("all_time") or 0, 4),
                "n_predictions":       counts.get("all_time", 0),
            }
        return jsonify({
            "models":          result,
            "random_baseline": 0.0179,
            "note":            "confidence trong /api/next_prediction = calibrated_win_prob",
        })
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@app.route('/api/predictions')
@limiter.limit("60 per minute")
def get_predictions_history():
    """
    Trả về lịch sử dự đoán kèm kết quả thực tế.
    Dashboard gọi endpoint này để hiển thị bảng WIN/LOSS.
    FIX: LIMIT ? → LIMIT %s (PostgreSQL dùng %s, không phải ?)
    """
    try:
        limit = max(1, min(int(request.args.get('limit', 20)), 200))
        conn  = db.get_connection()
        cur   = conn.cursor()
        ph    = db._ph()   # '%s' cho Postgres, '?' cho SQLite
        cur.execute(f"""
            SELECT p.draw_number,
                   p.predicted_numbers,
                   p.model_name,
                   p.confidence,
                   p.full_time_vietnam,
                   pr.actual_numbers,
                   pr.match_count,
                   pr.is_win,
                   pr.is_win_size
            FROM predictions_vn p
            LEFT JOIN prediction_results pr ON pr.prediction_id = p.id
            ORDER BY p.draw_number DESC
            LIMIT {ph}
        """, (limit,))
        rows = cur.fetchall()
        conn.close()
        result = []
        for row in rows:
            result.append({
                "draw_number":       row[0],
                "predicted_numbers": json.loads(row[1]) if isinstance(row[1], str) else row[1],
                "model_name":        row[2],
                "confidence":        row[3],
                "prediction_time":   str(row[4]) if row[4] else None,
                "actual_numbers":    json.loads(row[5]) if isinstance(row[5], str) and row[5] else (row[5] or []),
                "match_count":       row[6],
                "is_win":            bool(row[7]) if row[7] is not None else None,
                "is_win_size":       bool(row[8]) if row[8] is not None else None,
            })
        return jsonify(result)
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@app.route('/api/win-rate-history')
@limiter.limit("30 per minute")
def win_rate_history():
    """Win rate theo ngày trong N ngày gần nhất."""
    try:
        days = max(1, min(int(request.args.get('days', 7)), 90))
        conn = db.get_connection()
        cur  = conn.cursor()

        if USE_POSTGRES:
            cur.execute("""
                SELECT DATE(p.prediction_time)                                  AS day,
                       COUNT(*)                                                 AS total,
                       COALESCE(SUM(CASE WHEN pr.is_win THEN 1 ELSE 0 END), 0) AS wins
                FROM predictions p
                JOIN prediction_results pr ON pr.prediction_id = p.id
                WHERE p.prediction_time >= NOW() - INTERVAL '1 day' * %s
                GROUP BY DATE(p.prediction_time)
                ORDER BY day ASC
            """, (days,))
        else:
            cur.execute("""
                SELECT date(p.prediction_time)                                  AS day,
                       COUNT(*)                                                 AS total,
                       COALESCE(SUM(CASE WHEN pr.is_win THEN 1 ELSE 0 END), 0) AS wins
                FROM predictions p
                JOIN prediction_results pr ON pr.prediction_id = p.id
                WHERE p.prediction_time >= datetime('now', ? || ' days')
                GROUP BY date(p.prediction_time)
                ORDER BY day ASC
            """, (f'-{days}',))
        day_rows = cur.fetchall()

        cur.execute("""
            SELECT COUNT(*),
                   COALESCE(SUM(CASE WHEN is_win THEN 1 ELSE 0 END), 0)
            FROM prediction_results
        """)
        overall = cur.fetchone()
        conn.close()

        history = []
        for day, total, wins in day_rows:
            wins = int(wins or 0)
            history.append({
                "date":     str(day),
                "total":    total,
                "wins":     wins,
                "win_rate": round(wins / total * 100, 1) if total else 0.0,
            })

        total_all = overall[0] or 0
        wins_all  = int(overall[1] or 0)
        return jsonify({
            "history":          history,
            "days":             days,
            "overall_total":    total_all,
            "overall_wins":     wins_all,
            "overall_win_rate": round(wins_all / total_all * 100, 1) if total_all else 0.0,
        })
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@app.route('/api/model-performance')
@limiter.limit("30 per minute")
def model_performance():
    """Win rate theo từng model."""
    try:
        conn = db.get_connection()
        cur  = conn.cursor()
        cur.execute("""
            SELECT p.model_name,
                   COUNT(*)                                                     AS total,
                   COALESCE(SUM(CASE WHEN pr.is_win THEN 1 ELSE 0 END), 0)    AS wins
            FROM predictions p
            JOIN prediction_results pr ON pr.prediction_id = p.id
            GROUP BY p.model_name
            ORDER BY wins DESC, total DESC
        """)
        rows = cur.fetchall()
        conn.close()

        models = []
        for name, total, wins in rows:
            wins = int(wins or 0)
            models.append({
                "model_name": name,
                "total":      total,
                "wins":       wins,
                "win_rate":   round(wins / total * 100, 1) if total else 0.0,
            })
        return jsonify({"models": models})
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@app.route('/api/sync-predictions', methods=['GET', 'POST'])
@limiter.limit("5 per minute")
def sync_predictions_endpoint():
    """
    Backfill predictions cho tất cả kỳ bị thiếu.
    Chạy ngầm (background thread) để không block request.
    """
    secret = request.headers.get("X-Trigger-Secret", "")
    if secret and secret != config.TRIGGER_SECRET:
        return jsonify({"error": "Unauthorized"}), 401

    # Kiểm tra gap trước
    try:
        conn = db.get_connection()
        cur  = conn.cursor()
        cur.execute("""
            SELECT COUNT(*) FROM draw_history dh
            WHERE NOT EXISTS (
                SELECT 1 FROM predictions p WHERE p.draw_number = dh.draw_number
            )
        """)
        gap_count = cur.fetchone()[0]
        cur.execute("SELECT MAX(draw_number) FROM draw_history")
        max_draw = cur.fetchone()[0] or 0
        cur.execute("SELECT MAX(draw_number) FROM predictions")
        max_pred = cur.fetchone()[0] or 0
        conn.close()
    except Exception as e:
        return jsonify({"error": str(e)}), 500

    if gap_count == 0:
        return jsonify({"status": "ok", "message": "Không có kỳ nào bị thiếu prediction.", "gap": 0})

    limit = int(request.args.get("limit", min(gap_count, 1000)))

    def _run_sync():
        try:
            from sync_predictions import run as sync_run
            sync_run(limit=limit)
        except Exception as e:
            import logging
            logging.getLogger(__name__).error("sync_predictions error: %s", e)

    import threading
    threading.Thread(target=_run_sync, daemon=True).start()

    return jsonify({
        "status":   "started",
        "message":  f"Đang backfill {limit} kỳ bị thiếu trong background...",
        "gap":       gap_count,
        "max_draw":  max_draw,
        "max_pred":  max_pred,
        "limit":     limit,
    })


@app.route('/api/ai-predict', methods=['GET'])
@limiter.limit("10 per minute")
def ai_predict_endpoint():
    """
    Dự đoán kỳ tiếp theo bằng LLM (OpenRouter / Groq / Gemini).
    Trả về: {"prediction":"NHO"|"HOA"|"LON", "confidence":75, "reason":"...", "pattern":"...", "next_draw":N}
    """
    try:
        from ai_predictor import ask_ai, load_recent_draws
        draws = load_recent_draws(n=30)
        if len(draws) < 15:
            return jsonify({"error": "Không đủ dữ liệu lịch sử (cần ít nhất 15 kỳ)"}), 400

        result = ask_ai(draws)
        if not result:
            return jsonify({
                "error": "Không có AI API khả dụng. Kiểm tra OPENROUTER_API_KEY / GROQ_API_KEY / GEMINI_API_KEY trong .env"
            }), 503

        result["next_draw"]    = draws[-1]["draw_number"] + 1
        result["last_n_draws"] = len(draws)
        return jsonify(result)
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@app.route('/api/prediction-gap')
def prediction_gap():
    """Kiểm tra số kỳ chưa có prediction."""
    try:
        conn = db.get_connection()
        cur  = conn.cursor()
        cur.execute("SELECT MAX(draw_number) FROM draw_history")
        max_draw = cur.fetchone()[0] or 0
        cur.execute("SELECT MAX(draw_number) FROM predictions")
        max_pred = cur.fetchone()[0] or 0
        cur.execute("""
            SELECT COUNT(*) FROM draw_history dh
            WHERE NOT EXISTS (SELECT 1 FROM predictions p WHERE p.draw_number = dh.draw_number)
        """)
        gap = cur.fetchone()[0]
        conn.close()
        return jsonify({"max_draw": max_draw, "max_pred": max_pred, "gap": gap})
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@app.route('/api/admin/backfill-draw-times', methods=['POST'])
@limiter.limit("2 per hour")
def backfill_draw_times():
    """
    One-time fix: recalculate draw_time for ALL draws.
    Groups by UTC date, sorts by draw_number, assigns 6-min offsets.
    Protected by ADMIN_SECRET_KEY header.
    """
    if request.headers.get('X-Admin-Key') != config.ADMIN_SECRET_KEY:
        return jsonify({"error": "unauthorized"}), 401

    try:
        conn = db.get_connection()
        cur  = conn.cursor()
        cur.execute("""
            UPDATE draw_history SET draw_time = sub.new_time
            FROM (
                SELECT
                    draw_number,
                    date_trunc('day', draw_time) +
                        (ROW_NUMBER() OVER (
                            PARTITION BY date_trunc('day', draw_time)
                            ORDER BY draw_number
                        ) - 1) * INTERVAL '6 minutes'
                    AS new_time
                FROM draw_history
            ) sub
            WHERE draw_history.draw_number = sub.draw_number
        """)
        updated = cur.rowcount
        conn.commit()
        conn.close()
        return jsonify({"status": "ok", "updated": updated,
                        "message": f"Recalculated draw_time for {updated} draws (6-min intervals per day)"})
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@app.route('/api/retrain', methods=['GET', 'POST'])
@limiter.limit("3 per minute")
def retrain_models():
    """
    Force retrain toàn bộ Hybrid model (Markov + Cold + ML Ensemble)
    với 500 kỳ gần nhất. Chạy background để không block request.
    """
    secret = request.headers.get("X-Trigger-Secret", "")
    if secret and secret != config.TRIGGER_SECRET:
        return jsonify({"error": "Unauthorized"}), 401

    def _run_retrain():
        try:
            from prediction_service import _background_retrain
            _background_retrain()
        except Exception as e:
            import logging
            logging.getLogger(__name__).error("retrain error: %s", e)

    import threading
    threading.Thread(target=_run_retrain, daemon=True).start()

    return jsonify({
        "status":  "started",
        "message": "Đang retrain model trong background (3-5 phút)...",
    })


@app.route('/api/daily-summary', methods=['GET', 'POST'])
@limiter.limit("10 per minute")
def daily_summary():
    """
    Tính tổng kết ngày (hôm nay theo giờ VN) và gửi qua Telegram.
    Cloud Scheduler có thể gọi lúc 23:55 hàng ngày.
    """
    from datetime import datetime, timedelta, timezone
    from telegram_bot import TelegramBot

    try:
        from database import USE_POSTGRES as _USE_PG
        # Query cho hôm nay theo giờ Việt Nam (UTC+7)
        vn_tz = timezone(timedelta(hours=7))
        now_vn = datetime.now(vn_tz)
        date_str = now_vn.strftime('%Y-%m-%d')

        conn = db.get_connection()
        cur  = conn.cursor()

        # Lấy tổng kết
        if _USE_PG:
            cur.execute("""
                SELECT COUNT(*) AS total,
                       SUM(CASE WHEN pr.is_win THEN 1 ELSE 0 END) AS wins,
                       SUM(pr.match_count) AS total_matches
                FROM prediction_results pr
                JOIN predictions p ON p.id = pr.prediction_id
                WHERE (pr.created_at AT TIME ZONE 'UTC' AT TIME ZONE 'Asia/Ho_Chi_Minh')::date = (NOW() AT TIME ZONE 'Asia/Ho_Chi_Minh')::date
            """)
        else:
            cur.execute("""
                SELECT COUNT(*), SUM(CASE WHEN is_win THEN 1 ELSE 0 END), SUM(match_count)
                FROM prediction_results
                WHERE date(created_at, '+7 hours') = date('now', '+7 hours')
            """)
        row = cur.fetchone()
        total = row[0] or 0
        wins  = row[1] or 0
        total_matches = row[2] or 0
        win_rate = (wins / total) if total > 0 else 0
        losses   = total - wins

        # Phân tích theo từng model hôm nay
        if _USE_PG:
            cur.execute("""
                SELECT p.model_name, COUNT(*), SUM(CASE WHEN pr.is_win THEN 1 ELSE 0 END)
                FROM prediction_results pr
                JOIN predictions p ON p.id = pr.prediction_id
                WHERE (pr.created_at AT TIME ZONE 'UTC' AT TIME ZONE 'Asia/Ho_Chi_Minh')::date = (NOW() AT TIME ZONE 'Asia/Ho_Chi_Minh')::date
                GROUP BY p.model_name
                ORDER BY COUNT(*) DESC
            """)
        else:
            cur.execute("""
                SELECT p.model_name, COUNT(*), SUM(CASE WHEN pr.is_win THEN 1 ELSE 0 END)
                FROM prediction_results pr
                JOIN predictions p ON p.id = pr.prediction_id
                WHERE date(pr.created_at, '+7 hours') = date('now', '+7 hours')
                GROUP BY p.model_name
                ORDER BY COUNT(*) DESC
            """)
        model_stats = [(r[0], r[1], r[2] or 0) for r in cur.fetchall()]

        # Best streak hôm nay
        if _USE_PG:
            cur.execute("""
                SELECT pr.is_win
                FROM prediction_results pr
                WHERE (pr.created_at AT TIME ZONE 'UTC' AT TIME ZONE 'Asia/Ho_Chi_Minh')::date = (NOW() AT TIME ZONE 'Asia/Ho_Chi_Minh')::date
                ORDER BY pr.draw_number ASC
            """)
        else:
            cur.execute("""
                SELECT is_win FROM prediction_results
                WHERE date(created_at, '+7 hours') = date('now', '+7 hours')
                ORDER BY draw_number ASC
            """)
        wl_seq = [r[0] for r in cur.fetchall()]

        max_streak = cur_streak = 0
        max_losing = cur_losing = 0
        for w in wl_seq:
            if w:
                cur_streak += 1
                max_streak = max(max_streak, cur_streak)
                cur_losing = 0
            else:
                cur_losing += 1
                max_losing = max(max_losing, cur_losing)
                cur_streak = 0

        conn.close()

        # Build Telegram message
        status_icon = "🔥" if win_rate >= 0.90 else ("✅" if win_rate >= 0.85 else "⚠️")
        model_lines = "\n".join([
            f"   • <b>{m.replace('_',' ')}</b>: {w}/{t} ({(w/t*100 if t else 0):.1f}%)"
            for m, t, w in model_stats[:5]
        ])

        msg = (
            f"{status_icon} <b>TỔNG KẾT NGÀY {now_vn.strftime('%d/%m/%Y')}</b>\n"
            f"━━━━━━━━━━━━━━━━━━━\n"
            f"📊 <b>Tổng kỳ dự đoán:</b> {total}\n"
            f"✅ Thắng: <b>{wins}</b>\n"
            f"❌ Thua: <b>{losses}</b>\n"
            f"🎯 Win Rate: <b>{win_rate*100:.2f}%</b>\n"
            f"🔢 Tổng số khớp: {total_matches}/3 × {total}\n"
            f"━━━━━━━━━━━━━━━━━━━\n"
            f"🔥 Win streak dài nhất: <b>{max_streak} kỳ</b>\n"
            f"❄️ Loss streak dài nhất: <b>{max_losing} kỳ</b>\n"
            f"━━━━━━━━━━━━━━━━━━━\n"
            f"🤖 <b>Theo model:</b>\n{model_lines or '   (không có)'}\n"
            f"━━━━━━━━━━━━━━━━━━━\n"
            f"🕐 Báo cáo lúc {now_vn.strftime('%H:%M')} giờ VN"
        )

        if total == 0:
            return jsonify({
                "status": "empty",
                "message": f"Hôm nay ({date_str}) chưa có prediction nào.",
                "total_predictions": 0,
            })

        # Gửi Telegram
        tg = TelegramBot()
        sent = tg.send_message(msg)

        return jsonify({
            "status":            "ok" if sent else "partial",
            "date":              date_str,
            "total_predictions": total,
            "wins":              wins,
            "losses":            losses,
            "win_rate":          round(win_rate, 4),
            "max_win_streak":    max_streak,
            "max_loss_streak":   max_losing,
            "telegram_sent":     sent,
            "message":           msg if not sent else "Đã gửi Telegram",
        })
    except Exception as e:
        import traceback
        traceback.print_exc()
        return jsonify({"status": "error", "message": str(e)}), 500


@app.route('/api/learning-status')
def learning_status():
    """Trả về trạng thái learning của hệ thống."""
    try:
        conn = db.get_connection()
        cur  = conn.cursor()

        # Số kỳ học được trong 24h qua
        if db.__class__.__name__ == 'DatabaseManager':
            from database import USE_POSTGRES
            if USE_POSTGRES:
                cur.execute("""
                    SELECT COUNT(*) FROM prediction_results
                    WHERE created_at >= NOW() - INTERVAL '24 hours'
                """)
            else:
                cur.execute("""
                    SELECT COUNT(*) FROM prediction_results
                    WHERE created_at >= datetime('now', '-24 hours')
                """)
        learned_24h = cur.fetchone()[0]

        # Win rate 24h qua
        if USE_POSTGRES:
            cur.execute("""
                SELECT COUNT(*), SUM(CASE WHEN is_win THEN 1 ELSE 0 END)
                FROM prediction_results
                WHERE created_at >= NOW() - INTERVAL '24 hours'
            """)
        else:
            cur.execute("""
                SELECT COUNT(*), SUM(CASE WHEN is_win THEN 1 ELSE 0 END)
                FROM prediction_results
                WHERE created_at >= datetime('now', '-24 hours')
            """)
        row = cur.fetchone()
        total_24h = row[0] or 0
        wins_24h  = row[1] or 0
        win_rate_24h = (wins_24h / total_24h) if total_24h > 0 else 0

        # Markov transitions đã học
        cur.execute("SELECT COUNT(*) FROM markov_transitions")
        markov_states = cur.fetchone()[0]

        # Thời điểm prediction mới nhất
        cur.execute("SELECT MAX(prediction_time) FROM predictions")
        last_pred_time = cur.fetchone()[0]

        # Kỳ tiếp theo đang predict
        cur.execute("SELECT MAX(draw_number) FROM predictions")
        next_predicting = (cur.fetchone()[0] or 0)

        conn.close()

        return jsonify({
            "learned_last_24h":      learned_24h,
            "win_rate_last_24h":     round(win_rate_24h, 4),
            "total_wins_24h":        wins_24h,
            "markov_states_learned": markov_states,
            "last_prediction_time":  str(last_pred_time) if last_pred_time else None,
            "currently_predicting":  next_predicting,
            "auto_retrain_interval": getattr(config, 'AUTO_RETRAIN_INTERVAL', 100),
        })
    except Exception as e:
        return jsonify({"error": str(e)}), 500



@app.route('/api/backtest', methods=['GET', 'POST'])
@limiter.limit("5 per minute")
def backtest_models():
    """Backtest all models on a draw_number range. Params: from_draw, to_draw, step, window_size."""
    try:
        from models import MarkovModel, ColdNumberModel, MLEnsembleModel, HybridModel

        body = request.get_json(silent=True) or {}
        def _p(key, default):
            return int(request.args.get(key, body.get(key, default)))

        conn0 = db.get_connection()
        try:
            cur0 = conn0.cursor()
            cur0.execute("SELECT MAX(draw_number) FROM draw_history")
            max_draw = cur0.fetchone()[0] or 0
        finally:
            conn0.close()

        to_draw   = _p('to_draw',   max_draw)
        from_draw = _p('from_draw', max(1, to_draw - 999))
        step      = max(1, _p('step', 1))
        win_sz    = max(100, _p('window_size', 1000))

        if to_draw <= from_draw:
            return jsonify({"error": "to_draw phải lớn hơn from_draw"}), 400
        if (to_draw - from_draw) > 10000:
            return jsonify({"error": "Range tối đa 10 000 kỳ"}), 400

        conn1 = db.get_connection()
        try:
            cur1 = conn1.cursor()
            ph   = db._ph()
            cur1.execute(
                f"SELECT draw_number, numbers FROM draw_history "
                f"WHERE draw_number BETWEEN {ph} AND {ph} ORDER BY draw_number ASC",
                (from_draw - 300, to_draw)
            )
            all_rows = cur1.fetchall()
        finally:
            conn1.close()

        draws_map   = {int(dn): (json.loads(raw) if isinstance(raw, str) else raw)
                       for dn, raw in all_rows}
        sorted_keys = sorted(draws_map)

        pre_keys = [k for k in sorted_keys if k < from_draw][-300:]
        pre_df   = pd.DataFrame(
            [{"draw_number": k, "numbers": draws_map[k]} for k in pre_keys]
        ) if pre_keys else pd.DataFrame(columns=["draw_number", "numbers"])

        ml_model = MLEnsembleModel()
        hybrid   = HybridModel()
        if len(pre_df) >= 50:
            ml_model.train(pre_df)
            hybrid.train(pre_df)

        model_configs = {
            "markov_order_2":        MarkovModel(order=2),
            "cold_number_window_30": ColdNumberModel(window_size=30),
            "ml_ensemble":           ml_model,
            "hybrid_model":          hybrid,
        }

        test_keys     = [k for k in sorted_keys if from_draw <= k <= to_draw][::step]
        WIN_THRESHOLD = getattr(config, 'WIN_THRESHOLD', 1)
        BASELINE      = 0.875

        overall    = {n: {"wins": 0, "total": 0} for n in model_configs}
        rolling    = {n: [] for n in model_configs}
        win_bucket = {n: {"wins": 0, "total": 0} for n in model_configs}
        win_start  = test_keys[0] if test_keys else from_draw

        for idx, draw_num in enumerate(test_keys):
            actual       = draws_map[draw_num]
            history_list = [draws_map[k] for k in sorted_keys if k < draw_num][-300:]
            if len(history_list) < 20:
                continue

            for name, model in model_configs.items():
                try:
                    preds = model.predict(history_list, draw_num)
                    if not preds:
                        continue
                    predicted, _ = preds[0]
                    is_win = Counter(predicted) == Counter(actual) if len(predicted) == 3 and len(actual) == 3 else False
                    overall[name]["total"]      += 1
                    win_bucket[name]["total"]   += 1
                    if is_win:
                        overall[name]["wins"]    += 1
                        win_bucket[name]["wins"] += 1
                except Exception:
                    pass

            if (idx + 1) % win_sz == 0 or idx == len(test_keys) - 1:
                label = f"{win_start}-{draw_num}"
                for n in model_configs:
                    t = win_bucket[n]["total"]
                    w = win_bucket[n]["wins"]
                    rolling[n].append({
                        "window":   label,
                        "wins":     w,
                        "total":    t,
                        "win_rate": round(w / t, 4) if t else None,
                    })
                    win_bucket[n] = {"wins": 0, "total": 0}
                if idx < len(test_keys) - 1:
                    win_start = test_keys[idx + 1]

        summary = {}
        for n, d in overall.items():
            t  = d["total"]
            w  = d["wins"]
            wr = w / t if t else 0
            rw  = [r["win_rate"] for r in rolling[n] if r["win_rate"] is not None]
            std = float(pd.Series(rw).std()) if len(rw) > 1 else 0.0
            summary[n] = {
                "win_rate":        round(wr, 4),
                "wins":            w,
                "total":           t,
                "vs_baseline":     round(wr - BASELINE, 4),
                "stability_std":   round(std, 4),
                "rolling_windows": rolling[n],
            }

        return jsonify({
            "from_draw":    from_draw,
            "to_draw":      to_draw,
            "step":         step,
            "draws_tested": len(test_keys),
            "window_size":  win_sz,
            "baseline":     BASELINE,
            "models":       summary,
        })
    except Exception as e:
        import traceback; traceback.print_exc()
        return jsonify({"error": str(e)}), 500


@app.route('/api/combo-predict', methods=['GET'])
def combo_predict():
    """
    Dự đoán tổ hợp 2 số & 3 số (có thể trùng nhau) cho kỳ tiếp theo.

    Query params:
        window  — số kỳ lịch sử phân tích (mặc định 200)
        top_n   — số kết quả trả về mỗi loại (mặc định 10)

    Response:
        {
            "next_draw": 163168,
            "top_pairs":   [{combo, label, score, freq_long, confidence}, ...],
            "top_triples": [{combo, label, score, freq_long, confidence}, ...],
            "stats": { analyzed_draws, unique_pairs_seen, ... },
            "mode": "combo_filter"
        }
    """
    try:
        from combo_filter import run_combo_prediction
        window = int(request.args.get('window', 200))
        top_n  = int(request.args.get('top_n', 10))
        window = max(10, min(window, 2000))   # clamp 10..2000
        top_n  = max(1,  min(top_n,  56))     # clamp 1..56 (max bộ 3)
        result = run_combo_prediction(db, window=window, top_n=top_n)
        if "error" in result:
            return jsonify(result), 400
        return jsonify(result)
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@app.route('/api/time_analysis')
def get_time_analysis():
    """
    FIX: PostgreSQL không có strftime() — dùng EXTRACT(HOUR FROM ...) thay thế.
    """
    try:
        conn   = db.get_connection()
        cursor = conn.cursor()
        if USE_POSTGRES:
            cursor.execute("""
                SELECT EXTRACT(HOUR FROM draw_time)::INTEGER AS hour,
                       COUNT(*), size_category
                FROM draw_history
                GROUP BY hour, size_category
                ORDER BY hour
            """)
        else:
            cursor.execute("""
                SELECT CAST(strftime('%H', draw_time) AS INTEGER) AS hour,
                       COUNT(*), size_category
                FROM draw_history
                GROUP BY hour, size_category
                ORDER BY hour
            """)
        results = cursor.fetchall()
        conn.close()

        time_data: dict = {}
        for row in results:
            hour = row[0]
            if hour not in time_data:
                time_data[hour] = {'hour': hour, 'total': 0, 'NHO': 0, 'HOA': 0, 'LON': 0}
            time_data[hour]['total']    += row[1]
            time_data[hour][row[2]]      = row[1]
        return jsonify(list(time_data.values()))
    except Exception as e:
        return jsonify({'error': str(e)}), 500


# ── Analytics ────────────────────────────────────────────────
@app.route('/analytics')
def analytics_page():
    return render_template('analytics.html')


@app.route('/api/analytics/frequency-heatmap')
@limiter.limit("30 per minute")
def analytics_frequency_heatmap():
    """Frequency of each number (1-6) overall and per draw position."""
    try:
        window = min(int(request.args.get('window', 500)), 5000)
        conn = db.get_connection()
        cur  = conn.cursor()
        ph   = db._ph()
        cur.execute(
            f"SELECT numbers FROM draw_history ORDER BY draw_number DESC LIMIT {ph}",
            (window,)
        )
        rows = cur.fetchall()
        conn.close()

        overall  = {n: 0 for n in range(1, 7)}
        by_pos   = [{n: 0 for n in range(1, 7)} for _ in range(3)]
        total    = 0
        for (raw,) in rows:
            nums = json.loads(raw) if isinstance(raw, str) else raw
            total += 1
            for i, n in enumerate(nums[:3]):
                n = int(n)
                overall[n] = overall.get(n, 0) + 1
                if i < 3:
                    by_pos[i][n] = by_pos[i].get(n, 0) + 1

        return jsonify({
            "window": window,
            "total_draws": total,
            "overall": [{"number": n, "count": overall[n],
                         "pct": round(overall[n] / (total * 3) * 100, 2) if total else 0}
                        for n in range(1, 7)],
            "by_position": [
                {"position": i + 1,
                 "numbers": [{"number": n, "count": by_pos[i][n],
                              "pct": round(by_pos[i][n] / total * 100, 2) if total else 0}
                             for n in range(1, 7)]}
                for i in range(3)
            ],
        })
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@app.route('/api/analytics/patterns')
@limiter.limit("30 per minute")
def analytics_patterns():
    """Pair co-occurrence, size category distribution, gap (consecutive-draw streak) analysis."""
    try:
        window = min(int(request.args.get('window', 500)), 5000)
        conn = db.get_connection()
        cur  = conn.cursor()
        ph   = db._ph()
        cur.execute(
            f"SELECT numbers, size_category FROM draw_history ORDER BY draw_number DESC LIMIT {ph}",
            (window,)
        )
        rows = cur.fetchall()
        conn.close()

        from itertools import combinations
        pair_counts = {}
        size_dist   = {"NHO": 0, "HOA": 0, "LON": 0}
        sum_dist    = {}
        total = 0

        for raw, size in rows:
            nums = json.loads(raw) if isinstance(raw, str) else raw
            total += 1
            size_dist[size] = size_dist.get(size, 0) + 1
            s = sum(int(n) for n in nums)
            sum_dist[s] = sum_dist.get(s, 0) + 1
            for a, b in combinations(sorted(set(int(n) for n in nums)), 2):
                key = (a, b)
                pair_counts[key] = pair_counts.get(key, 0) + 1

        top_pairs = sorted(pair_counts.items(), key=lambda x: -x[1])[:15]
        return jsonify({
            "window": window,
            "total_draws": total,
            "top_pairs": [{"pair": list(k), "count": v,
                           "pct": round(v / total * 100, 2)} for k, v in top_pairs],
            "size_distribution": [
                {"category": k, "count": size_dist.get(k, 0),
                 "pct": round(size_dist.get(k, 0) / total * 100, 2) if total else 0}
                for k in ["NHO", "HOA", "LON"]
            ],
            "sum_distribution": sorted(
                [{"sum": s, "count": c, "pct": round(c / total * 100, 2)}
                 for s, c in sum_dist.items()],
                key=lambda x: x["sum"]
            ),
        })
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@app.route('/api/analytics/accuracy-by-time')
@limiter.limit("30 per minute")
def analytics_accuracy_by_time():
    """Win rate over time (daily) and per model."""
    try:
        days = min(int(request.args.get('days', 30)), 180)
        conn = db.get_connection()
        cur  = conn.cursor()

        cur.execute("""
            SELECT DATE(p.prediction_time) AS day,
                   p.model_name,
                   COUNT(*) AS total,
                   COALESCE(SUM(CASE WHEN pr.is_win      THEN 1 ELSE 0 END), 0) AS wins,
                   COALESCE(SUM(CASE WHEN pr.is_win_size THEN 1 ELSE 0 END), 0) AS wins_size
            FROM predictions p
            JOIN prediction_results pr ON pr.prediction_id = p.id
            WHERE p.prediction_time >= NOW() - INTERVAL '1 day' * %s
              AND pr.actual_numbers IS NOT NULL
            GROUP BY DATE(p.prediction_time), p.model_name
            ORDER BY day ASC
        """, (days,))
        rows = cur.fetchall()

        cur.execute("""
            SELECT p.model_name,
                   COUNT(*) AS total,
                   COALESCE(SUM(CASE WHEN pr.is_win      THEN 1 ELSE 0 END), 0) AS wins,
                   COALESCE(SUM(CASE WHEN pr.is_win_size THEN 1 ELSE 0 END), 0) AS wins_size
            FROM predictions p
            JOIN prediction_results pr ON pr.prediction_id = p.id
            WHERE pr.actual_numbers IS NOT NULL
            GROUP BY p.model_name
            ORDER BY wins DESC
        """)
        model_rows = cur.fetchall()
        conn.close()

        day_agg: dict = {}
        for day, model, total, wins, wins_size in rows:
            d = str(day)
            if d not in day_agg:
                day_agg[d] = {"date": d, "total": 0, "wins": 0, "wins_size": 0}
            day_agg[d]["total"]      += total
            day_agg[d]["wins"]       += int(wins or 0)
            day_agg[d]["wins_size"]  += int(wins_size or 0)

        timeline = []
        for d, v in sorted(day_agg.items()):
            timeline.append({
                "date":          d,
                "total":         v["total"],
                "wins":          v["wins"],
                "win_rate":      round(v["wins"] / v["total"] * 100, 1) if v["total"] else 0,
                "win_rate_size": round(v["wins_size"] / v["total"] * 100, 1) if v["total"] else 0,
            })

        by_model = []
        for name, total, wins, wins_size in model_rows:
            total = total or 0
            by_model.append({
                "model_name":    name,
                "total":         total,
                "wins":          int(wins or 0),
                "wins_size":     int(wins_size or 0),
                "win_rate":      round(int(wins or 0) / total * 100, 1) if total else 0,
                "win_rate_size": round(int(wins_size or 0) / total * 100, 1) if total else 0,
            })

        return jsonify({"days": days, "timeline": timeline, "by_model": by_model,
                        "baseline": 87.5})
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@app.route('/api/analytics/export')
@limiter.limit("10 per minute")
def analytics_export():
    """Export draws or predictions as JSON (use browser download for CSV)."""
    import csv, io
    fmt   = request.args.get('format', 'json')   # json | csv
    kind  = request.args.get('type',   'draws')  # draws | predictions | results
    limit = min(int(request.args.get('limit', 1000)), 10000)

    try:
        conn = db.get_connection()
        cur  = conn.cursor()

        if kind == 'draws':
            cur.execute(
                "SELECT draw_number, numbers, draw_time, size_category "
                "FROM draw_history ORDER BY draw_number DESC LIMIT %s", (limit,)
            )
            cols = ["draw_number", "numbers", "draw_time", "size_category"]
            raw  = cur.fetchall()
            data = [dict(zip(cols, r)) for r in raw]
            for d in data:
                d["numbers"] = json.loads(d["numbers"]) if isinstance(d["numbers"], str) else d["numbers"]
                d["draw_time"] = str(d["draw_time"])
        elif kind == 'predictions':
            cur.execute(
                "SELECT p.draw_number, p.predicted_numbers, p.model_name, p.confidence, "
                "       p.prediction_time, pr.is_win, pr.is_win_size, pr.match_count "
                "FROM predictions p "
                "LEFT JOIN prediction_results pr ON pr.prediction_id = p.id "
                "ORDER BY p.draw_number DESC LIMIT %s", (limit,)
            )
            cols = ["draw_number", "predicted_numbers", "model_name", "confidence",
                    "prediction_time", "is_win", "is_win_size", "match_count"]
            raw  = cur.fetchall()
            data = [dict(zip(cols, r)) for r in raw]
            for d in data:
                d["predicted_numbers"] = json.loads(d["predicted_numbers"]) if isinstance(d["predicted_numbers"], str) else d["predicted_numbers"]
                d["prediction_time"] = str(d["prediction_time"])
        else:
            return jsonify({"error": "type must be draws or predictions"}), 400
        conn.close()

        if fmt == 'csv':
            if not data:
                return jsonify({"error": "no data"}), 404
            si  = io.StringIO()
            writer = csv.DictWriter(si, fieldnames=list(data[0].keys()))
            writer.writeheader()
            for row in data:
                flat = {k: (json.dumps(v) if isinstance(v, list) else v) for k, v in row.items()}
                writer.writerow(flat)
            output = si.getvalue()
            from flask import Response
            return Response(
                output,
                mimetype='text/csv',
                headers={"Content-Disposition": f"attachment; filename=bingo18_{kind}.csv"}
            )
        return jsonify({"type": kind, "count": len(data), "data": data})
    except Exception as e:
        return jsonify({"error": str(e)}), 500


# ── Tiện ích dashboard ────────────────────────────────────────
def _load_dashboard() -> str:
    # Chỉ dùng templates/dashboard.html (bingo18_page.html đã xóa - file cũ)
    candidates = [
        os.path.join(os.path.dirname(__file__), "templates", "dashboard.html"),
        "/app/templates/dashboard.html",
    ]
    for path in candidates:
        if os.path.exists(path):
            with open(path, encoding="utf-8") as f:
                return f.read()
    return _fallback_dashboard()


def _fallback_dashboard() -> str:
    return '''<!DOCTYPE html>
<html lang="vi">
<head><meta charset="UTF-8"><title>Bingo 18 Predictor</title></head>
<body><h1>Dashboard đang tải... (Chưa tìm thấy giao diện HTML)</h1></body>
</html>'''


def create_app():
    import logging
    logging.basicConfig(
        level=getattr(logging, config.LOG_LEVEL.upper(), logging.INFO),
        format="%(asctime)s [%(levelname)s] %(name)s - %(message)s")
    return app


def run_dashboard():
    try:
        import admin_interface  # noqa
    except Exception:
        pass
    print(f"Dashboard: http://localhost:{config.DASHBOARD_PORT}")
    app.run(host=config.DASHBOARD_HOST, port=config.DASHBOARD_PORT, debug=False, threaded=True)


if __name__ == '__main__':
    run_dashboard()
