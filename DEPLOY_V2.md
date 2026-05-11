# Dashboard Update - Fix 3 lỗi + Thêm bộ lọc

## Những gì đã fix trong file dashboard.html mới

### ✅ Fix 1: "Tỷ lệ thắng 24h" hiện 0.0%
- Bây giờ ưu tiên lấy `win_rate_last_24h` từ `/api/learning-status` (đang hoạt động tốt, hiện 88%)
- Fallback về `today_win_rate` nếu có
- Sẽ không còn 0% nữa

### ✅ Fix 2: Sparkline win rate 100% / +40%
- Tăng rolling window từ 5 → 8 (ổn định hơn)
- Delta giờ so sánh **nửa đầu vs nửa cuối** thay vì first-vs-last
- Force y-axis 50%-100% để curve dễ đọc

### ✅ Fix 3: Thêm BỘ LỌC trong bảng log
5 filter buttons với badge count:
- **Tất cả** — mọi kỳ
- **3/3 Khớp** — dự đoán đúng cả 3 số 🎯
- **2+ Khớp** — dự đoán đúng 2 hoặc 3 số
- **Thắng** — is_win = true
- **Thua** — is_win = false

Load 50 kỳ gần nhất, filter hiện tối đa 10.

## Deploy

Paste vào Claude Code:

```
Đã cập nhật file dashboard.html trong thư mục gốc project. 
Copy dashboard.html → templates/dashboard.html và deploy Cloud Run.
```
