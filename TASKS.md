# Hai Task Cho Claude Code

## ⚠️ Quan trọng: Làm TUẦN TỰ, Task A xong mới sang Task B

---

# 📋 TASK A — Deploy Dashboard #13 (Cybertron)

## Mục tiêu
Thay file `templates/dashboard.html` hiện tại bằng dashboard mới (file `dashboard.html` đặt cùng thư mục với hướng dẫn này).

## Các bước

1. **Copy file dashboard mới:**
   ```
   Copy dashboard.html từ thư mục hiện tại vào templates/dashboard.html
   (ghi đè file cũ)
   ```

2. **Kiểm tra serve route:**
   Trong `app.py`, đảm bảo route `/` serve `templates/dashboard.html`. Nếu đã có `render_template('dashboard.html')` thì OK, không sửa gì.

3. **Deploy:**
   ```cmd
   gcloud run deploy bingo18 --source . --region asia-southeast1
   ```

4. **Verify:**
   Mở https://bingo18-633959711537.asia-southeast1.run.app
   Kiểm tra:
   - Hero banner "Đang dự đoán cho kỳ tiếp theo" hiện số kỳ đúng
   - Số dự đoán hiển thị đúng (KHÔNG còn `?`)
   - Confidence gauge điền đúng
   - Bảng "LỊCH SỬ · KỲ ĐÃ QUAY" có 8 kỳ gần nhất
   - Win rate hiện đúng

## Trouble-shooting

Nếu dashboard hiện nhưng **data `---`**:
- Mở F12 Console xem có lỗi fetch không
- Check CORS (API cùng domain nên không cần CORS, nhưng check)
- Verify các endpoints vẫn hoạt động: `/api/next_prediction`, `/api/predictions`, `/api/statistics`, `/api/health`, `/api/learning-status`

---

# 📋 TASK B — Fix Hybrid Model (làm SAU Task A)

## Bối cảnh
Theo backtest:
- `cold_number_window_30`: 92.24% win rate (+4.74%)
- `hybrid_model`: **82.76%** win rate (**-4.74%**) ← DƯỚI baseline!
- Hybrid combine 3 models (Markov + ColdNumber + ML Ensemble) mà WORSE hơn từng model riêng → **BUG**

## Nguyên nhân dự đoán

Hybrid đang dùng **argmax deterministic**: chọn top-3 score → khi 3-5-6 dính top → stuck nhiều kỳ (giống bug cũ). Cần:

1. **Randomness khi tied scores** — nếu 2 số cùng score, random chọn
2. **Softmax sampling** thay vì argmax — xác suất chọn cao hơn cho score cao nhưng không deterministic
3. **Exploration rate 10%** — 10% lần predict sẽ random chọn 1 số ngoài top để khám phá

## Yêu cầu cho Claude Code

Đọc `models.py`, tìm class `HybridModel`, method `predict()`. Sửa theo logic:

```python
import random
import numpy as np

class HybridModel:
    def __init__(self, exploration_rate=0.1, temperature=0.5):
        self.exploration_rate = exploration_rate
        self.temperature = temperature  # softmax temp; thấp = gần argmax, cao = random
        # ... existing init
    
    def predict(self, history, draw_num):
        # Lấy scores từ 3 sub-models (giữ nguyên logic hiện tại)
        markov_scores = self._get_markov_scores(history)
        cold_scores = self._get_cold_scores(history)
        ml_scores = self._get_ml_scores(history)
        
        # Combine với weights (giữ logic weighted sum hiện tại)
        combined = self._weighted_combine(markov_scores, cold_scores, ml_scores)
        # combined dict: {1: 0.25, 2: 0.18, 3: 0.30, 4: 0.12, 5: 0.09, 6: 0.06}
        
        numbers = list(combined.keys())
        scores = np.array(list(combined.values()))
        
        # EXPLORATION: 10% random
        if random.random() < self.exploration_rate:
            chosen = random.sample(numbers, 3)
        else:
            # SOFTMAX SAMPLING
            probs = np.exp(scores / self.temperature)
            probs = probs / probs.sum()
            # Sample 3 KHÔNG lặp
            chosen = list(np.random.choice(numbers, size=3, replace=False, p=probs))
        
        # Confidence = mean của scores đã chọn
        confidence = float(np.mean([combined[n] for n in chosen]))
        
        return [(chosen, confidence)]
```

## Các bước

1. **Đọc `models.py`** để hiểu class `HybridModel` hiện tại
2. **Sửa method `predict()`** theo pattern trên (adapt vào structure thật)
3. **Giữ nguyên** logic combine weights (nếu có rebalancing sau mỗi kỳ, không đụng)
4. **Thêm docstring** giải thích vì sao có randomness
5. **Deploy lên Cloud Run**

## KHÔNG làm

- ❌ Đừng đổi ACTIVE_MODEL sang hybrid ngay — vẫn giữ cold_number_window_30 để user thấy ổn định
- ❌ Đừng xóa logic cũ — chỉ sửa thuật toán chọn số
- ❌ Đừng thay đổi weights, chỉ thay selection logic

## Sau khi deploy

Test bằng cách:
```cmd
curl "https://bingo18-633959711537.asia-southeast1.run.app/api/backtest?from_draw=162500&to_draw=163100&window_size=100"
```

Xem `hybrid_model` giờ có vs_baseline > 0 không. Nếu có → fix thành công, win rate không còn tệ nữa.

Nếu backtest cho thấy hybrid giờ > cold_number, sau này có thể switch ACTIVE_MODEL sang hybrid.

## Nếu muốn switch ngay (optional, không bắt buộc)

Sau khi confirm backtest hybrid OK (>= 88%), sửa `prediction_service.py`:
```python
# Đổi từ:
best_name = "cold_number_window_30"
# Sang:
best_name = "hybrid_model"
```

Rồi deploy lại.

---

# 🚀 Prompt cho Claude Code

Mở Claude Code, paste prompt sau:

```
Đọc file TASKS.md. Làm Task A trước (deploy dashboard.html mới), rồi làm Task B (fix HybridModel với randomness). Deploy mỗi task xong báo tôi trước khi làm task tiếp theo.
```
