# Deploy Dashboard Final — Cyberpunk Glass Edition

## Mô tả

Dashboard mới kết hợp **Cyberpunk Neon Intense + Glassmorphism Premium**, có đầy đủ:

### Section hiện tại
- Command bar với brand orb
- Hero: Banner "Đang dự đoán cho kỳ #XXXXX" siêu rõ
- 3 số dự đoán dạng glass ball
- Confidence gauge SVG
- 4 stat cards (Win rate, Today predictions, Best streak, DB size)

### Section mới
- **Freq chart**: Bar chart số 1-6, tần suất 100 kỳ gần nhất, tô đỏ (nóng) / tím (lạnh)
- **Sparkline win rate**: Xu hướng 24 kỳ gần nhất
- **Radar chart**: So sánh 4 models (Cold, Markov, ML, Hybrid) theo Win Rate × Stability × Confidence

### API integration
Fetch từ các endpoints đã có:
- `/api/next_prediction`
- `/api/predictions?limit=24`
- `/api/statistics`
- `/api/health`
- `/api/learning-status`
- `/api/hot_cold_numbers?window=100`
- `/api/number_frequency?window=100`

Auto-refresh mỗi 30 giây.

## Hướng dẫn cho Claude Code

Paste prompt sau:

```
Đọc file DEPLOY_DASHBOARD.md trong thư mục gốc project. Làm 3 việc:

1. Copy file dashboard.html (trong thư mục gốc project hoặc thư mục hiện tại) → templates/dashboard.html. Ghi đè file cũ.

2. Verify app.py route '/' có render_template('dashboard.html') hoặc tương tự. Nếu không, sửa lại cho đúng.

3. Deploy lên Cloud Run:
   gcloud run deploy bingo18 --source . --region asia-southeast1

Sau khi deploy xong, curl https://bingo18-633959711537.asia-southeast1.run.app/ để verify HTML trả về có chứa "CYBERTRON" hoặc "NEURAL". Báo tôi kết quả.

Không cần test local. Không sửa code khác.
```

## Các bước thủ công (nếu không dùng Claude Code)

```cmd
cd C:\Users\ACER\bingo18

REM Backup file cũ (an toàn)
copy templates\dashboard.html templates\dashboard.html.backup

REM Copy file mới
copy dashboard.html templates\dashboard.html

REM Deploy
gcloud run deploy bingo18 --source . --region asia-southeast1

REM Verify
curl https://bingo18-633959711537.asia-southeast1.run.app/ | findstr /C:"CYBERTRON"
```

## Verify sau deploy

1. Mở https://bingo18-633959711537.asia-southeast1.run.app/
2. Kiểm tra có **3 khối chính**:
   - [Hero] Banner + 3 số dự đoán + gauge
   - [Stats] 4 cards ngang
   - [Charts] 3 charts (Freq + Sparkline + Radar)
   - [Log] Bảng 8 kỳ gần nhất
3. Mở F12 Console, kiểm tra không có lỗi đỏ
4. Reload vài lần, check dashboard load data OK

## Nếu có vấn đề

### Dashboard trắng / không load
- F12 Console xem lỗi
- Check API endpoints còn hoạt động: `curl .../api/next_prediction`

### Số dự đoán vẫn hiện `?`
- Endpoint `/api/next_prediction` có thể bị lỗi → check logs

### Freq chart trống
- `/api/number_frequency?window=100` trả về format khác → chỉnh `loadFrequency()`

### Radar chart giả
- Hiện tại là mock data vì chưa có API backtest realtime. Có thể làm sau với task B (fix Hybrid)
