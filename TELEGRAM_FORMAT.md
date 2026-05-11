# Telegram Format Mới — Hướng dẫn cho Claude Code

## Yêu cầu

Sửa Telegram message trong `prediction_service.py` (hoặc file nào lo phần gửi Telegram) để:

1. **Tin dự đoán** phải có dòng TO RÕ "Đang dự đoán cho kỳ #XXXXX"
2. **Tin kết quả** phải có dòng TO RÕ "So sánh dự đoán (kỳ #XXXXX) với kết quả thật"
3. Không ai hiểu nhầm được "số này để làm gì"

## Format MỚI

### Tin dự đoán (khi predict kỳ mới):

```
🎯 DỰ ĐOÁN KỲ TIẾP THEO
━━━━━━━━━━━━━━━━━━━━
📍 Đang dự đoán cho: KỲ #163224
🕐 Quay lúc: 14:54 ICT (21/04/2026)
━━━━━━━━━━━━━━━━━━━━
🎲 Số dự đoán: 2 - 3 - 4
📊 Độ tin cậy: 83.5%
🤖 Model: cold_number_window_30
━━━━━━━━━━━━━━━━━━━━
⏱ Bingo18 quay mỗi 6 phút
```

### Tin kết quả (khi có kết quả thật):

```
🟡 KẾT QUẢ KỲ #163224
━━━━━━━━━━━━━━━━━━━━
🎰 Kết quả thật:    2 - 3 - 4
🎯 Dự đoán trước:   2 - 3 - 4
📊 Khớp: 3/3  ✅ THẮNG
━━━━━━━━━━━━━━━━━━━━
🤖 Model: cold_number_window_30
```

## Điểm quan trọng khi code:

1. **Tin dự đoán** phải có **số kỳ sắp quay** (next_draw_number), KHÔNG phải kỳ vừa quay
2. **Tin kết quả** phải có **số kỳ đã quay**, và dự đoán của đúng kỳ đó
3. Không trộn lẫn 2 kỳ khác nhau trong cùng 1 tin
4. Dùng emoji 📍 để làm nổi bật dòng "Đang dự đoán cho"

## Ví dụ code sửa

Tìm function gửi prediction Telegram (trong `prediction_service.py`, có thể tên như `send_prediction_telegram()` hoặc tương tự), sửa message format:

```python
def format_prediction_message(prediction):
    return (
        f"🎯 *DỰ ĐOÁN KỲ TIẾP THEO*\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"📍 *Đang dự đoán cho:* KỲ #{prediction['draw_number']}\n"
        f"🕐 *Quay lúc:* {prediction['draw_time']}\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"🎲 *Số dự đoán:* {' - '.join(map(str, prediction['numbers']))}\n"
        f"📊 *Độ tin cậy:* {prediction['confidence']*100:.1f}%\n"
        f"🤖 *Model:* {prediction['model_name']}\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"⏱ Bingo18 quay mỗi 6 phút"
    )

def format_result_message(result, prediction, match_count):
    verdict = "✅ THẮNG" if match_count >= 1 else "❌ THUA"
    return (
        f"🟡 *KẾT QUẢ KỲ #{result['draw_number']}*\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"🎰 *Kết quả thật:*    {' - '.join(map(str, result['numbers']))}\n"
        f"🎯 *Dự đoán trước:*   {' - '.join(map(str, prediction['numbers']))}\n"
        f"📊 *Khớp:* {match_count}/3  {verdict}\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"🤖 *Model:* {prediction['model_name']}"
    )
```

## Hành động

Chỉ cần paste prompt sau vào Claude Code:

```
Đọc prediction_service.py và file nào lo phần gửi Telegram. Sửa format message theo file TELEGRAM_FORMAT.md tôi vừa tạo. 

Quan trọng:
1. Tin dự đoán phải có "📍 Đang dự đoán cho: KỲ #XXXXX" - số kỳ tiếp theo sẽ quay
2. Tin kết quả phải có tiêu đề "🟡 KẾT QUẢ KỲ #XXXXX" - số kỳ đã quay

Deploy lên Cloud Run sau khi sửa. Không cần test local.
```
