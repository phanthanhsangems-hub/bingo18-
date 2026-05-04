"""
Telegram Bot - Gửi thông báo dự đoán và kết quả
"""
import logging
import requests
from datetime import datetime, timezone, timedelta
from typing import List

import config

logger = logging.getLogger(__name__)


class TelegramBot:
    def __init__(self):
        self.token   = config.TELEGRAM_BOT_TOKEN
        self.chat_id = config.TELEGRAM_CHAT_ID
        self.base    = f"https://api.telegram.org/bot{self.token}"

    def _send(self, text: str) -> bool:
        if not self.token or not self.chat_id:
            logger.warning("Telegram chưa cấu hình token/chat_id")
            return False
        try:
            r = requests.post(
                f"{self.base}/sendMessage",
                json={"chat_id": self.chat_id, "text": text, "parse_mode": "HTML"},
                timeout=10
            )
            if not r.ok:
                logger.error("Telegram error %d: %s", r.status_code, r.text[:200])
                return False
            return True
        except Exception as e:
            logger.error("Telegram send error: %s", e)
            return False

    def send_prediction(self, draw_number: int, model_name: str,
                        numbers: List[int], confidence: float) -> bool:
        nums_str = " - ".join(str(n) for n in sorted(numbers))
        vn_now = datetime.now(timezone(timedelta(hours=7)))
        draw_time = vn_now.strftime("%H:%M ICT (%d/%m/%Y)")
        text = (
            f"🎯 <b>DỰ ĐOÁN KỲ TIẾP THEO</b>\n"
            f"━━━━━━━━━━━━━━━━━━━━\n"
            f"📍 <b>Đang dự đoán cho: KỲ #{draw_number}</b>\n"
            f"🕐 Quay lúc: {draw_time}\n"
            f"━━━━━━━━━━━━━━━━━━━━\n"
            f"🎲 Số dự đoán: <b>{nums_str}</b>\n"
            f"📊 Độ tin cậy: <b>{confidence:.1%}</b>\n"
            f"🤖 Model: {model_name}\n"
            f"━━━━━━━━━━━━━━━━━━━━\n"
            f"⏱ Bingo18 quay mỗi 6 phút"
        )
        return self._send(text)

    @staticmethod
    def _size_cat(numbers: List[int]) -> str:
        s = sum(numbers)
        return "NHO" if s <= 9 else ("HOA" if s <= 11 else "LON")

    def send_result(self, draw_number: int, actual_numbers: List[int],
                    predicted: List[int], model_name: str,
                    match_count: int, is_win: bool) -> bool:
        actual_str    = " - ".join(str(n) for n in sorted(actual_numbers))
        predicted_str = " - ".join(str(n) for n in sorted(predicted))
        icons = {0: "❌", 1: "🟡", 2: "🟠", 3: "✅"}
        icon  = icons.get(match_count, "❌")
        verdict_multiset = "✅ THẮNG" if is_win else ("⚠️ GẦN" if match_count == 1 else "❌ THUA")
        pred_size   = self._size_cat(predicted)
        actual_size = self._size_cat(actual_numbers)
        is_win_size = pred_size == actual_size
        verdict_size = f"✅ {actual_size}" if is_win_size else f"❌ {pred_size}→{actual_size}"
        text = (
            f"{icon} <b>KẾT QUẢ KỲ #{draw_number}</b>\n"
            f"━━━━━━━━━━━━━━━━━━━━\n"
            f"🎰 Kết quả thật:    <b>{actual_str}</b>\n"
            f"🎯 Dự đoán trước:   <b>{predicted_str}</b>\n"
            f"📊 Khớp 3 số: <b>{match_count}/3</b>  {verdict_multiset}\n"
            f"📦 Size:            {verdict_size}\n"
            f"━━━━━━━━━━━━━━━━━━━━\n"
            f"🤖 Model: {model_name}"
        )
        return self._send(text)

    def send_message(self, text: str) -> bool:
        return self._send(text)