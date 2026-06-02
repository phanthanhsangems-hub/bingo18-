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
            if r.ok:
                return True
            # Fallback: gửi lại không HTML nếu lỗi parse entity
            if r.status_code == 400 and "parse" in r.text:
                import re
                plain = re.sub(r'<[^>]+>', '', text)
                r2 = requests.post(
                    f"{self.base}/sendMessage",
                    json={"chat_id": self.chat_id, "text": plain},
                    timeout=10
                )
                if r2.ok:
                    return True
            logger.error("Telegram error %d: %s", r.status_code, r.text[:200])
            return False
        except Exception as e:
            logger.error("Telegram send error: %s", e)
            return False

    # ── Bảng odds ─────────────────────────────────────────────
    _SUM_ODDS = {
        3: 120, 4: 40,  5: 20,  6: 12,  7: 8,   8: 5.5, 9: 4.7,
        10: 4.4, 11: 4.4, 12: 4.7, 13: 5.5, 14: 8, 15: 12,
        16: 20, 17: 40, 18: 120,
    }
    _SIZE_ODDS = {'NHO': 1.5, 'HOA': 2.0, 'LON': 1.5}
    _SIZE_LABEL = {'NHO': 'NHỎ', 'HOA': 'HÒA', 'LON': 'LỚN'}

    def _betting_tips(self, numbers: List[int]) -> str:
        """Trả về chuỗi gợi ý cược dựa trên combo dự đoán."""
        s    = sum(numbers)
        size = self._size_cat(numbers)         # 'NHO'/'HOA'/'LON'
        nums = sorted(numbers)
        uniq = set(nums)
        counts = {n: nums.count(n) for n in uniq}
        max_count = max(counts.values())

        lines = []

        # 1. SIZE bet
        size_odds = self._SIZE_ODDS[size]
        lines.append(f"  {'NHỎ' if size=='NHO' else ('HÒA' if size=='HOA' else 'LỚN'):<5} ×{size_odds}")

        # 2. Tổng chính xác
        sum_odds = self._SUM_ODDS.get(s, '?')
        lines.append(f"  Tổng {s:<3} ×{sum_odds}")

        # 3. Bộ ba / bộ hai (nếu có)
        if max_count == 3:
            n = nums[0]
            lines.append(f"  Bộ 3 bất kỳ  ×20   ← có [{n},{n},{n}]!")
            lines.append(f"  Bộ 3 ({n}-{n}-{n})  ×120  ← chính xác!")
        elif max_count == 2:
            pair_n = [n for n, c in counts.items() if c == 2][0]
            lines.append(f"  Bộ đôi ({pair_n}-{pair_n})  ×7.5")

        # 4. Bộ một cho từng số duy nhất
        singles = " | ".join(f"Số {n} ×1.2" for n in sorted(uniq))
        lines.append(f"  {singles}")

        return "\n".join(lines)

    @staticmethod
    def _conf_tier(conf: float) -> str:
        if conf >= 0.44:
            return "🔥 Cao"
        elif conf >= 0.37:
            return "✅ Vừa"
        else:
            return "⚠️ Thấp"

    def send_prediction(self, draw_number: int, model_name: str,
                        numbers: List[int], confidence: float,
                        signal: str = "", vote_tally: dict = None) -> bool:
        nums_str  = " · ".join(str(n) for n in numbers)
        vn_now    = datetime.now(timezone(timedelta(hours=7)))
        draw_time = vn_now.strftime("%H:%M %d/%m")
        tips      = self._betting_tips(numbers)
        size      = self._size_cat(numbers)
        tier      = self._conf_tier(confidence)
        signal_line = f"📡 {signal}\n" if signal else ""
        hoa_warn    = ""  # P142: HOA permanently blocked, never predicted
        tally_line  = ""
        if vote_tally:
            parts = []
            # Values are weight-percentages (0-100) when passed from majority_vote
            for s in ['NHO', 'HOA', 'LON']:
                v = vote_tally.get(s, 0)
                if v:
                    parts.append(f"{self._SIZE_LABEL[s]} {v}%")
            if parts:
                tally_line = f"🗳️ {' · '.join(parts)}\n"
        text = (
            f"🎯 <b>DỰ ĐOÁN KỲ TIẾP THEO</b>\n"
            f"━━━━━━━━━━━━━━━━\n"
            f"📍 <b>Đang dự đoán cho: KỲ #{draw_number}</b>\n"
            f"🕐 Quay lúc: {draw_time} ICT\n"
            f"━━━━━━━━━━━━━━━━\n"
            f"🎲 Số dự đoán: <b>{nums_str}</b>  |  Tổng: {self._sum_cat(numbers)}\n"
            f"📊 Tin cậy: <b>{confidence:.1%}</b>  ({tier})  |  🤖 {model_name}\n"
            f"{tally_line}"
            f"{signal_line}"
            f"{hoa_warn}"
            f"━━━━━━━━━━━━━━━━\n"
            f"💰 <b>Gợi ý cược:</b>\n{tips}\n"
            f"⏱ Bingo18 quay mỗi 6 phút"
        )
        return self._send(text)

    @staticmethod
    def _size_cat(numbers: List[int]) -> str:
        s = sum(numbers)
        return "NHO" if s <= 9 else ("HOA" if s <= 11 else "LON")

    def _sum_cat(self, numbers: List[int]) -> str:
        s = sum(numbers)
        return f"{s} ({self._size_cat(numbers)})"

    def send_result(self, draw_number: int, actual_numbers: List[int],
                    predicted: List[int], model_name: str,
                    match_count: int, is_win: bool,
                    is_win_sum: bool = False,
                    recent_wl: List[bool] = None) -> bool:
        actual_str    = " · ".join(str(n) for n in actual_numbers)
        predicted_str = " · ".join(str(n) for n in predicted)
        pred_size   = self._size_cat(predicted)
        actual_size = self._size_cat(actual_numbers)
        is_win_size = pred_size == actual_size
        icons   = {0: "❌", 1: "🟡", 2: "🟠", 3: "✅"}
        icon    = icons.get(match_count, "❌")
        verdict = "THẮNG ✅" if is_win_size else "THUA ❌"
        size_icon = "✅" if is_win_size else "❌"
        sum_icon  = "✅" if is_win_sum  else "❌"
        # Recent W/L trail: last 7 prior + current result (oldest → newest)
        wl_line = ""
        if recent_wl:
            trail = recent_wl[-7:] + [is_win_size]
            wl_line = "  ".join("✅" if w else "❌" for w in trail) + "  ← kỳ này\n"
        text = (
            f"🟡 <b>KẾT QUẢ KỲ #{draw_number}</b>\n"
            f"━━━━━━━━━━━━━━━━\n"
            f"🎰 Kết quả thật:  <b>{actual_str}</b>  (tổng {self._sum_cat(actual_numbers)})\n"
            f"🎯 Dự đoán trước: <b>{predicted_str}</b>  (tổng {self._sum_cat(predicted)})\n"
            f"📊 Khớp: <b>{match_count}/3</b>  |  Size: {size_icon}  Tổng: {sum_icon}  →  {verdict}\n"
            f"🤖 {model_name}\n"
            f"{wl_line}"
        )
        return self._send(text.rstrip())

    def send_combo_stats(self, draws_df) -> bool:
        """Gửi báo cáo thống kê combo/sum gần đây lên Telegram (mô tả, không dự đoán)."""
        from collections import Counter
        import ast

        window = min(100, len(draws_df))
        recent = draws_df.head(window)

        combo_counts: Counter = Counter()
        sum_counts:   Counter = Counter()
        size_counts:  Counter = Counter()

        for nums in recent['numbers']:
            try:
                if isinstance(nums, str):
                    nums = ast.literal_eval(nums)
                combo_counts[tuple(sorted(int(x) for x in nums))] += 1
                s = sum(int(x) for x in nums)
                sum_counts[s] += 1
                size_counts['NHO' if s <= 9 else ('HOA' if s <= 11 else 'LON')] += 1
            except Exception:
                continue

        total = sum(combo_counts.values())
        vn_now = datetime.now(timezone(timedelta(hours=7))).strftime('%H:%M %d/%m')

        # Top 8 combo nóng
        hot = combo_counts.most_common(8)
        hot_lines = "\n".join(
            f"  {'·'.join(str(x) for x in c):<9}  {cnt}x  ({cnt/total*100:.1f}%)"
            for c, cnt in hot
        )

        # Top 8 combo lạnh (chưa ra lâu nhất trong 56 combo)
        from itertools import combinations_with_replacement
        ALL_COMBOS = list(combinations_with_replacement(range(1, 7), 3))
        cold = sorted(ALL_COMBOS, key=lambda c: combo_counts.get(c, 0))[:8]
        cold_lines = "\n".join(
            f"  {'·'.join(str(x) for x in c):<9}  {combo_counts.get(c, 0)}x"
            for c in cold
        )

        # Sum hot (top 5)
        sum_hot = sum_counts.most_common(5)
        sum_lines = "  " + "  |  ".join(f"Σ{s}={cnt}x" for s, cnt in sum_hot)

        # SIZE distribution
        nho_pct = size_counts.get('NHO', 0) / total * 100
        hoa_pct = size_counts.get('HOA', 0) / total * 100
        lon_pct = size_counts.get('LON', 0) / total * 100

        text = (
            f"📊 <b>THỐNG KÊ COMBO — {window} kỳ gần nhất</b>\n"
            f"🕐 {vn_now}\n"
            f"━━━━━━━━━━━━━━━━\n"
            f"🔥 <b>Combo ra nhiều nhất:</b>\n{hot_lines}\n"
            f"━━━━━━━━━━━━━━━━\n"
            f"🧊 <b>Combo ra ít nhất ({window} kỳ):</b>\n{cold_lines}\n"
            f"━━━━━━━━━━━━━━━━\n"
            f"📈 <b>Tổng nóng:</b>\n{sum_lines}\n"
            f"━━━━━━━━━━━━━━━━\n"
            f"⚖️ <b>SIZE ({window} kỳ):</b>  "
            f"NHỎ {nho_pct:.1f}%  |  HÒA {hoa_pct:.1f}%  |  LỚN {lon_pct:.1f}%\n"
            f"<i>Thông tin tham khảo — không phải tín hiệu dự đoán</i>"
        )
        return self._send(text)

    def send_message(self, text: str) -> bool:
        return self._send(text)

    def send_document(self, file_bytes: bytes, filename: str, caption: str = "") -> bool:
        if not self.token or not self.chat_id:
            return False
        try:
            r = requests.post(
                f"{self.base}/sendDocument",
                data={"chat_id": self.chat_id, "caption": caption, "parse_mode": "HTML"},
                files={"document": (filename, file_bytes, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
                timeout=30,
            )
            if not r.ok:
                logger.error("Telegram sendDocument error %d: %s", r.status_code, r.text[:200])
                return False
            return True
        except Exception as e:
            logger.error("Telegram send_document error: %s", e)
            return False