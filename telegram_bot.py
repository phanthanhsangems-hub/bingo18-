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
            return "✅ Trên baseline"
        elif conf >= 0.355:
            return "→ Bình thường"
        else:
            return "⚠️ Dưới baseline"

    _SIZE_ICON = {'NHO': '🔵', 'HOA': '🟡', 'LON': '🔴'}
    _SIZE_VI   = {'NHO': 'NHỎ', 'HOA': 'HÒA', 'LON': 'LỚN'}
    _VOTER_NAME = {
        'markov':     'Markov',
        'ml':         'Random Forest',
        'prior_nho':  'Anchor NHỎ',
        'prior_lon':  'Anchor LỚN',
        'carryover':  'Carry-over',
        'lstm':       'LSTM',
        'lstm_full':  'LSTM-56',
    }

    def send_prediction(self, draw_number: int, model_name: str,
                        numbers: List[int], confidence: float,
                        signal: str = "", vote_tally: dict = None,
                        vote_info: dict = None, reason_info: dict = None,
                        last_result: dict = None) -> bool:
        nums_str  = " · ".join(str(n) for n in numbers)
        vn_now    = datetime.now(timezone(timedelta(hours=7)))
        draw_time = vn_now.strftime("%H:%M %d/%m")
        size      = self._size_cat(numbers)
        tier      = self._conf_tier(confidence)
        size_icon = self._SIZE_ICON.get(size, '')
        size_vi   = self._SIZE_VI.get(size, size)

        lines = []

        # ── Kết quả kỳ trước (gộp vào đầu tin thay vì gửi tin riêng) ──────────
        if last_result:
            _lr      = last_result
            _dn_r    = _lr.get('draw_number', '')
            _act     = _lr.get('actual_numbers', [])
            _pred_r  = _lr.get('predicted', [])
            _win     = _lr.get('is_win', False)
            _mc      = _lr.get('match_count', 0)
            _wl      = _lr.get('recent_wl', [])
            _act_str  = " · ".join(str(n) for n in _act)
            _pred_str = " · ".join(str(n) for n in _pred_r)
            _pred_sz  = self._size_cat(_pred_r) if _pred_r else ''
            _act_sz   = self._size_cat(_act) if _act else ''
            _sz_ok    = '✅' if _win else '❌'
            _verdict  = 'THẮNG ✅' if _win else 'THUA ❌'
            _trail    = "  ".join("✅" if w else "❌" for w in (_wl[-6:] + [_win]))
            lines += [
                f"{'✅' if _win else '❌'} <b>KẾT QUẢ #{_dn_r}</b>:  {_act_str} ({self._sum_cat(_act)})  →  {_verdict}",
                f"   Dự đoán: {_pred_str} | Khớp: {_mc}/3 | {_trail}",
                f"━━━━━━━━━━━━━━━━",
            ]

        lines += [
            f"🎯 <b>DỰ ĐOÁN KỲ #{draw_number}</b>",
            f"📍 Kỳ <b>#{draw_number}</b>  |  🕐 {draw_time} ICT",
            f"",
            f"🎲 Số: <b>{nums_str}</b>  |  Tổng: {self._sum_cat(numbers)}",
            f"📐 Độ tin cậy: <b>{confidence:.1%}</b>  ({tier})  |  🤖 {model_name}",
        ]

        # ── Tại sao SIZE này? (voter breakdown) ──────────────────
        vi = vote_info or {}
        detail = vi.get('all_votes_detail', {})
        majority = vi.get('final_size') or vi.get('majority_size') or size
        sw = vi.get('size_weights', {})
        sw_total = sum(sw.values()) or 1.0

        if detail:
            lines.append(f"")
            lines.append(f"━━ TẠI SAO SIZE {self._SIZE_ICON.get(majority,'')} <b>{self._SIZE_VI.get(majority, majority)}</b>? ━━")

            # Sort: winners first, then by effective weight desc
            voters_sorted = sorted(
                detail.items(),
                key=lambda x: (-int(x[1].get('winner', False)), -x[1].get('eff_w_pct', 0))
            )
            for vname, vd in voters_sorted:
                v_size   = vd.get('size', '?')
                v_eff    = vd.get('eff_w_pct', 0)
                v_win    = vd.get('winner', False)
                v_streak = vd.get('streak', 0)
                v_decay  = vd.get('decay', 1.0)
                v_mult   = vd.get('mult', 1.0)

                label      = self._VOTER_NAME.get(vname, vname)
                s_icon     = self._SIZE_ICON.get(v_size, '')
                s_vi       = self._SIZE_VI.get(v_size, v_size)
                win_mark   = ' ✅' if v_win else ''
                decay_note = f' [{v_streak}L→{v_decay:.0%}]' if v_streak >= 2 else ''
                mult_note  = f' (×{v_mult:.1f})' if abs(v_mult - 1.0) >= 0.15 else ''

                lines.append(f"  <b>{label}</b> → {s_icon}{s_vi}  {v_eff:.0f}%{win_mark}{mult_note}{decay_note}")

            w_pct = sw.get(majority, 0) / sw_total * 100
            summary_line = f"→ <b>{self._SIZE_VI.get(majority, majority)}</b> thắng: <b>{w_pct:.0f}%</b> tổng trọng số"

            flipped = vi.get('size_flipped')
            if flipped:
                _from, _to = flipped.split('→')
                summary_line += (f"\n⚡ SizePredictor lật: "
                                 f"{self._SIZE_VI.get(_from, _from)} → "
                                 f"<b>{self._SIZE_VI.get(_to, _to)}</b>")

            streak_boost = (reason_info or {}).get('loss_streak', 0)
            if streak_boost >= 7:
                summary_line += f"\n🔥 StreakBoost: đang thua {streak_boost} kỳ → tăng trọng NHỎ"

            # E: vote_share quality annotation (3000-kỳ data)
            _vs = vi.get('vote_share', 0)
            if _vs > 0 and 0.50 <= _vs < 0.55:
                summary_line += f"\n⚠️ Phiếu chia đôi (hist WR 34%) — tín hiệu yếu"
            elif 0.55 <= _vs <= 0.65:
                summary_line += f"\n✅ Đồng thuận vừa (hist WR 41%) — vùng tốt nhất"

            lines.append(summary_line)

        # ── Tại sao bộ số này? (cold rank + absence) ─────────────
        ri = reason_info or {}
        absence     = ri.get('absence', {})
        combo_rank  = ri.get('combo_rank')
        combo_total = ri.get('combo_total')

        lines.append(f"")
        nums_sorted = sorted(numbers)
        lines.append(f"━━ TẠI SAO BỘ [{', '.join(str(n) for n in nums_sorted)}]? ━━")

        if combo_rank and combo_total:
            lines.append(f"  🧊 Lạnh thứ <b>{combo_rank}/{combo_total}</b> trong SIZE {size_vi} (30 kỳ gần nhất)")

        if absence:
            abs_parts = [f"Số {n}: vắng <b>{absence.get(n, 0)} kỳ</b>" for n in nums_sorted]
            lines.append("  " + "  ·  ".join(abs_parts))

        # ── Gợi ý cược bộ đôi / bộ ba (chỉ khi có số lặp) ────────
        _counts = {n: nums_sorted.count(n) for n in set(nums_sorted)}
        _max_cnt = max(_counts.values())
        if _max_cnt == 3:
            _triple_n = nums_sorted[0]
            lines.append(f"")
            lines.append(f"💡 <b>Gợi ý cược:</b>  Bộ ba ({_triple_n}·{_triple_n}·{_triple_n}) ×120  |  Bộ 3 bất kỳ ×20")
        elif _max_cnt == 2:
            _pair_n = next(n for n, c in _counts.items() if c == 2)
            lines.append(f"")
            lines.append(f"💡 <b>Gợi ý cược:</b>  Bộ đôi ({_pair_n}·{_pair_n}) ×7.5")

        # ── HotAdjust note (ghép vào đây, không gửi tin riêng) ───────
        hot_note = ri.get('hot_adjust')
        if hot_note:
            # Parse: "streak=6 NHO=8 HOA=4 LON=8 dominant=NHO(40%) LON→NHO"
            lines.append(f"")
            lines.append(f"🔥 <b>HotAdjust</b>: {hot_note}")

        # ── Transition signal ──────────────────────────────────────
        if signal:
            lines.append(f"")
            lines.append(f"📡 {signal}")

        lines.append(f"━━━━━━━━━━━━━━━━")
        lines.append(f"⏱ Bingo18 quay mỗi 6 phút")

        return self._send("\n".join(lines))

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

    def send_combo_stats(self, draws_df, top_n: int = 6) -> bool:
        """Gửi báo cáo thống kê combo/sum gần đây lên Telegram (mô tả, không dự đoán)."""
        from collections import Counter
        from itertools import combinations_with_replacement
        import ast

        window = min(len(draws_df), len(draws_df))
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

        # Top N combo nóng
        hot = combo_counts.most_common(top_n)
        hot_lines = "\n".join(
            f"  {'·'.join(str(x) for x in c):<9}  {cnt}x  ({cnt/total*100:.1f}%)"
            for c, cnt in hot
        )

        # Top N combo lạnh
        ALL_COMBOS = list(combinations_with_replacement(range(1, 7), 3))
        cold = sorted(ALL_COMBOS, key=lambda c: combo_counts.get(c, 0))[:top_n]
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
            f"🔥 <b>Top {top_n} combo nóng:</b>\n{hot_lines}\n"
            f"━━━━━━━━━━━━━━━━\n"
            f"🧊 <b>Top {top_n} combo lạnh:</b>\n{cold_lines}\n"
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