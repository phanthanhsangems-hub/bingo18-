"""
Prediction Service
- Được gọi bởi /api/trigger-prediction (Cloud Scheduler)
- Được gọi bởi admin_interface khi submit kết quả
Stateless: không giữ state giữa các request (Cloud Run)
"""

import json
import logging
import os
import traceback
import threading
from collections import Counter
from typing import List, Optional, Tuple

import config
from database import DatabaseManager
from models import HybridModel, MarkovModel, ColdNumberModel, FWBRModel, MLEnsembleModel, ModelSelector
from ensemble_model import VotingEnsemble
from lstm_model import BingoPredictor
from telegram_bot import TelegramBot
from calibration import get_calibrator, invalidate_calibrator

logger = logging.getLogger(__name__)

MODEL_SAVE_PATH = os.path.join(config.MODELS_PATH, "hybrid_model.pkl")
ALL_MODEL_NAMES = [
    'markov_order_2', 'cold_number_window_30', 'fwbr_w30', 'fwbr_w60',
    'ml_ensemble', 'hybrid_model', 'lstm', 'voting_ensemble',
]

# ── Lazy singleton (tồn tại trong 1 container instance) ──────
_model_cache = None
_model_cache_lock = threading.Lock()  # FIX: thread-safe access

def invalidate_model_cache():
    """Gọi sau khi retrain để force reload model mới lên RAM"""
    global _model_cache
    with _model_cache_lock:
        _model_cache = None
    logger.info("🔄 Đã xóa cache model. Các request tiếp theo sẽ load model mới.")

def _background_retrain():
    """Hàm chạy ngầm để train lại model mà không làm lag web"""
    try:
        logger.info("Bắt đầu lấy dữ liệu để Retrain...")
        db = DatabaseManager()
        df = db.get_recent_draws(500) # Lấy 500 kỳ gần nhất
        
        if len(df) >= 50:
            hybrid = HybridModel()
            hybrid.train(df)
            hybrid.save(MODEL_SAVE_PATH)
            
            # Sau khi lưu model mới, xóa cache để hệ thống load lại
            invalidate_model_cache()
            logger.info("✅ Auto-Retrain hoàn tất! Sẵn sàng dự đoán với dữ liệu mới.")
        else:
            logger.warning("Không đủ dữ liệu để retrain (cần ít nhất 50 kỳ).")
    except Exception as e:
        logger.error(f"❌ Lỗi trong quá trình Auto-Retrain: {e}")
        traceback.print_exc()

def _get_models(db):
    global _model_cache
    # Fast path: no lock needed for read
    if _model_cache is not None:
        return _model_cache

    # Slow path: acquire lock to init
    with _model_cache_lock:
        if _model_cache is not None:  # double-check after lock
            return _model_cache

        hybrid   = HybridModel()
        fwbr     = FWBRModel(window_size=30, recency_weight=0.5)
        fwbr60   = FWBRModel(window_size=60, recency_weight=0.5)
        ensemble = VotingEnsemble()
        lstm     = BingoPredictor()
        os.makedirs(config.MODELS_PATH, exist_ok=True)

        loaded = hybrid.load(MODEL_SAVE_PATH)
        df     = db.get_recent_draws(500)
        if not loaded and len(df) >= 50:
            hybrid.train(df)
            hybrid.save(MODEL_SAVE_PATH)

        if len(df) >= 50:
            ensemble.train(df)

        ensemble.update_weights_from_db(db)
        lstm.load()

        selector = ModelSelector(db)
        for m in [hybrid.markov_model, hybrid.cold_model,
                  fwbr, fwbr60, hybrid.ml_model, hybrid, lstm, ensemble]:
            selector.add_model(m)

        _model_cache = (hybrid, selector, fwbr, ensemble)
        return _model_cache

# ── Ban-list diversity ────────────────────────────────────────
BAN_WINDOW = 10   # số kỳ gần nhất không được lặp combo

def _get_banned_combos(db: DatabaseManager) -> set:
    """Trả về set các combo (tuple sorted) đã predict trong BAN_WINDOW kỳ gần nhất."""
    conn = db.get_connection()
    try:
        cur = conn.cursor()
        cur.execute(
            f"SELECT predicted_numbers FROM predictions ORDER BY draw_number DESC LIMIT {BAN_WINDOW}"
        )
        rows = cur.fetchall()
    finally:
        conn.close()
    banned = set()
    for (nums,) in rows:
        parsed = json.loads(nums) if isinstance(nums, str) else nums
        banned.add(tuple(sorted(int(x) for x in parsed)))
    return banned


def get_diverse_prediction(history: List[List[int]], banned: set,
                           window: int = 30) -> List[int]:
    """
    Tìm combo lạnh nhất (số 1-6 chọn 3 có lặp) không nằm trong banned.
    Score = tổng tần suất của 3 số trong window kỳ gần nhất (thấp = lạnh hơn).
    """
    freq: Counter = Counter()
    for draw in history[-window:]:
        for n in draw:
            freq[n] += 1

    all_combos = [
        (i, j, k)
        for i in range(1, 7)
        for j in range(i, 7)
        for k in range(j, 7)
    ]  # 56 combos

    # Primary: tổng frequency thấp = lạnh hơn
    # Secondary: nhiều số khác nhau = any-match tốt hơn (unique > pair > triple)
    scored = sorted(all_combos, key=lambda c: (
        freq[c[0]] + freq[c[1]] + freq[c[2]],
        -(len(set(c)))
    ))

    for combo in scored:
        if combo not in banned:
            return list(combo)

    # Tất cả đều bị ban (không thể xảy ra với BAN_WINDOW≤56) → trả coldest
    return list(scored[0])


# ── system_config reader ─────────────────────────────────────
def _get_active_model_from_config(db):
    """Read model_selection_mode and active_model from system_config table."""
    try:
        conn = db.get_connection()
        try:
            cur = conn.cursor()
            ph  = db._ph()
            cur.execute(f"SELECT config_key, config_value FROM system_config WHERE config_key IN ({ph},{ph})",
                        ('model_selection_mode', 'active_model'))
            cfg = dict(cur.fetchall())
        finally:
            conn.close()
        mode   = cfg.get('model_selection_mode', 'auto')
        active = cfg.get('active_model', 'hybrid_model')
        return mode, active
    except Exception as e:
        logger.debug("system_config read error: %s", e)
        return 'auto', 'hybrid_model'


# ── Filter kèo đẹp ───────────────────────────────────────────
def _apply_filter(numbers: List[int], confidence: float, df) -> Optional[Tuple]:
    if confidence < 0.5:
        return None
    s = sorted(numbers)
    if all(s[i+1]-s[i] == 1 for i in range(len(s)-1)):
        return None
    hot = {n for n, _ in Counter(
        num for row in df.head(20)['numbers'] for num in row
    ).most_common(3)}
    if any(n in hot for n in numbers) and any(n not in hot for n in numbers):
        return (numbers, min(1.0, confidence * 1.1))
    return None

# ── Main: 1 chu kỳ dự đoán ───────────────────────────────────
def run_prediction_cycle() -> dict:
    db       = DatabaseManager()
    telegram = TelegramBot()

    # ── Bước 1: Auto-process các kết quả còn pending ─────────
    conn = db.get_connection()
    try:
        cur = conn.cursor()
        ph  = db._ph()
        cur.execute(f"""
            SELECT p.id, p.draw_number, p.predicted_numbers, p.model_name
            FROM predictions p
            WHERE NOT EXISTS (
                SELECT 1 FROM prediction_results pr
                WHERE pr.prediction_id = p.id
            )
            AND EXISTS (
                SELECT 1 FROM draw_history dh
                WHERE dh.draw_number = p.draw_number
            )
            ORDER BY p.draw_number ASC
            LIMIT 20
        """)
        pending = cur.fetchall()
    finally:
        conn.close()

    processed_results = []
    for pred_id, draw_number, pred_json, model_name in pending:
        try:
            conn2 = db.get_connection()
            try:
                cur2 = conn2.cursor()
                cur2.execute(f"SELECT numbers FROM draw_history WHERE draw_number={ph}", (draw_number,))
                row = cur2.fetchone()
            finally:
                conn2.close()

            if not row:
                continue

            actual_numbers = json.loads(row[0]) if isinstance(row[0], str) else row[0]
            predicted      = json.loads(pred_json)

            db.update_prediction_result(pred_id, draw_number, actual_numbers)
            db.update_cold_numbers(draw_number, actual_numbers)
            _update_markov_online(db, draw_number, actual_numbers)

            match_count = len(set(predicted) & set(actual_numbers))
            is_win = Counter(predicted) == Counter(actual_numbers) if len(predicted) == 3 and len(actual_numbers) == 3 else False

            telegram.send_result(draw_number, actual_numbers, predicted,
                                 model_name, match_count, is_win)

            processed_results.append({
                "draw_number": draw_number,
                "match":       match_count,
                "win":         is_win
            })
            logger.info("Auto-processed draw #%d: match=%d win=%s", draw_number, match_count, is_win)

        except Exception as e:
            logger.warning("Auto-process error draw #%d: %s", draw_number, e)

    if processed_results:
        db.refresh_model_stats(ALL_MODEL_NAMES)
        invalidate_calibrator()  # new results → recalibrate next cycle
        try:
            hybrid, _, __, ensemble = _get_models(db)
            hybrid.update_weights(db)
            ensemble.update_weights_from_db(db)
        except Exception:
            pass

    # ── Bước 2: Xác định kỳ tiếp theo để dự đoán ─────────────
    conn = db.get_connection()
    try:
        cur = conn.cursor()
        cur.execute("SELECT MAX(draw_number) FROM draw_history")
        last = cur.fetchone()[0] or 0
        cur.execute("SELECT MAX(draw_number) FROM predictions")
        last_pred = cur.fetchone()[0] or 0
    finally:
        conn.close()

    next_draw = last + 1

    if last_pred >= next_draw:
        logger.info("Draw #%d already predicted – skip", next_draw)
        return {"skipped": True, "draw_number": next_draw, "processed": processed_results}

    df = db.get_recent_draws(300)
    if len(df) < 20:
        logger.warning("Not enough history for prediction")
        return {"error": "not_enough_data"}

    hybrid, selector, fwbr, ensemble = _get_models(db)

    mode, active_name = _get_active_model_from_config(db)
    logger.info("system_config: mode=%s active=%s", mode, active_name)

    if mode == 'forced':
        best_name  = active_name
        best_model = selector.get_model(best_name)
    elif mode == 'ensemble':
        best_name  = 'voting_ensemble'
        best_model = ensemble
    else:  # auto
        best_name  = selector.select_best_model()
        best_model = selector.get_model(best_name)

    if best_model is None:
        best_name  = 'cold_number_window_30'
        best_model = selector.get_model(best_name) or hybrid.cold_model
        logger.warning("Fallback to cold_number_window_30")

    try:
        if hasattr(best_model, "markov_model") or best_name in ["ml_ensemble", "hybrid_model", "lstm"]:
            preds = best_model.predict(df, next_draw)
        else:
            recent_draws = [row["numbers"] for _, row in df.head(50).iterrows()]
            preds = best_model.predict(recent_draws, next_draw)
    except Exception as e:
        logger.error("Predict error: %s", e)
        traceback.print_exc()
        return {"error": str(e)}

    if not preds:
        return {"error": "no_prediction"}

    numbers, confidence = preds[0]
    filtered = _apply_filter(numbers, confidence, df)
    if filtered:
        numbers, confidence = filtered

    # Ban-list: không repeat combo trong BAN_WINDOW kỳ gần nhất
    banned = _get_banned_combos(db)
    current_combo = tuple(sorted(int(x) for x in numbers))
    if current_combo in banned:
        recent_draws_raw = [row["numbers"] for _, row in df.head(60).iterrows()]
        numbers = get_diverse_prediction(recent_draws_raw, banned, window=30)
        logger.warning("Ban-list hit %s → diversified to %s", current_combo, numbers)

    # Calibrate confidence: replace raw model score with honest historical win rate
    calibrator = get_calibrator(db)
    win_prob, cal_meta = calibrator.calibrate(best_name, confidence)

    pred_id = db.insert_prediction(next_draw, best_name, numbers, confidence)
    telegram.send_prediction(next_draw, best_name, numbers, win_prob)

    logger.info("Predicted draw #%d: %s (model=%s raw_conf=%.1f%% calibrated=%.2f%%)",
                next_draw, sorted(numbers), best_name, confidence * 100, win_prob * 100)

    return {
        "draw_number":        next_draw,
        "predicted_numbers":  sorted(numbers),
        "confidence":         win_prob,          # calibrated — honest P(win)
        "raw_confidence":     confidence,         # model's internal score
        "calibration":        cal_meta,
        "model":              best_name,
        "prediction_id":      int(pred_id),
        "processed":          processed_results
    }

# ── Xử lý kết quả (gọi từ admin submit) ─────────────────────
def process_actual_result(draw_number: int, actual_numbers: List[int]) -> dict:
    db       = DatabaseManager()
    telegram = TelegramBot()

    db.update_cold_numbers(draw_number, actual_numbers)
    _update_markov_online(db, draw_number, actual_numbers)

    conn = db.get_connection()
    try:
        cur = conn.cursor()
        ph = db._ph()
        cur.execute(f"""
            SELECT id, predicted_numbers, model_name FROM predictions
            WHERE draw_number={ph} ORDER BY prediction_time DESC LIMIT 1
        """, (draw_number,))
        row = cur.fetchone()
    finally:
        conn.close()

    result_info = {}
    if row:
        pred_id, pred_json, model_name = row
        predicted = json.loads(pred_json)
        db.update_prediction_result(pred_id, draw_number, actual_numbers)

        match_count = len(set(predicted) & set(actual_numbers))
        is_win = Counter(predicted) == Counter(actual_numbers) if len(predicted) == 3 and len(actual_numbers) == 3 else False

        telegram.send_result(draw_number, actual_numbers, predicted,
                             model_name, match_count, is_win)

        result_info = {
            "predicted": predicted,
            "model":     model_name,
            "match":     match_count,
            "win":       is_win
        }
        logger.info("Draw #%d result processed: match=%d win=%s", draw_number, match_count, is_win)

    db.refresh_model_stats(ALL_MODEL_NAMES)
    try:
        hybrid, _, __, ensemble = _get_models(db)
        hybrid.update_weights(db)
        ensemble.update_weights_from_db(db)
    except Exception as e:
        logger.warning(f"Không thể update hybrid weights: {e}")

    # ── Logic Auto Retrain chạy ngầm ──
    if draw_number % getattr(config, 'AUTO_RETRAIN_INTERVAL', 500) == 0:
        logger.info(f"🔄 Đã đạt mốc {draw_number} kỳ. Bắt đầu tự động Retrain model ở background...")
        threading.Thread(target=_background_retrain, daemon=True).start()

    return result_info

def _update_markov_online(db: DatabaseManager, current_draw: int, actual_numbers: List[int]):
    try:
        df = db.get_recent_draws(4)
        if len(df) < 3:
            return
        seqs       = [tuple(sorted(r['numbers'])) for _, r in df.iterrows()]
        from_state = json.dumps(list(seqs[1:3]))
        to_state   = str(tuple(sorted(actual_numbers)))
        db.update_markov_transition(from_state, to_state)
    except Exception as e:
        logger.warning("Markov online update error: %s", e)
