# Tối Ưu Model Cho Multiset Matching

## Bối cảnh

Sau khi đổi định nghĩa win = multiset match (khớp đủ 3 số), models cũ đạt:
- Cold W30: **1.0%** (TỆ HƠN random 1.79%)
- Hybrid: **2.0%** (chỉ nhỉnh hơn random)
- Today: 1.3%

→ Cần redesign model cho multiset.

## Mục tiêu

Đẩy win rate lên **3-7%** (gấp 2-4x random).

## 4 Phase

### PHASE 1: Phân tích data (Discovery)

#### 1.1. Schema check

```sql
-- Tìm tên table và columns chính xác
SELECT table_name, column_name, data_type
FROM information_schema.columns
WHERE table_name IN ('draws', 'bingo18_draws', 'predictions', 'prediction_results')
ORDER BY table_name, ordinal_position;
```

#### 1.2. Distribution check

Top 20 multiset phổ biến nhất:
```sql
WITH multisets AS (
  SELECT 
    draw_number,
    array_to_string(
      ARRAY(SELECT elem::int FROM jsonb_array_elements_text(numbers::jsonb) AS elem ORDER BY elem::int),
      ','
    ) AS multiset
  FROM draws  -- adjust table name
  WHERE numbers IS NOT NULL
)
SELECT multiset, COUNT(*) AS freq,
       ROUND(100.0 * COUNT(*) / SUM(COUNT(*)) OVER (), 3) AS pct
FROM multisets
GROUP BY multiset
ORDER BY freq DESC
LIMIT 20;
```

**Kết quả mong đợi:**
- Nếu top multiset xuất hiện ~3-5% → **có bias** (target 3-5% win rate)
- Nếu top chỉ ~1.8-2% → distribution gần uniform (khó beat random)

#### 1.3. Markov 1-step analysis

```sql
-- Sau mỗi multiset, multiset nào hay xảy ra tiếp theo?
WITH ordered_draws AS (
  SELECT 
    draw_number,
    array_to_string(
      ARRAY(SELECT elem::int FROM jsonb_array_elements_text(numbers::jsonb) AS elem ORDER BY elem::int),
      ','
    ) AS multiset,
    LAG(array_to_string(
      ARRAY(SELECT elem::int FROM jsonb_array_elements_text(numbers::jsonb) AS elem ORDER BY elem::int),
      ','
    )) OVER (ORDER BY draw_number) AS prev_multiset
  FROM draws
  WHERE numbers IS NOT NULL
)
SELECT prev_multiset, multiset, COUNT(*) AS transitions
FROM ordered_draws
WHERE prev_multiset IS NOT NULL
GROUP BY prev_multiset, multiset
HAVING COUNT(*) >= 5
ORDER BY transitions DESC
LIMIT 30;
```

**Mục đích:** Tìm transition pattern strong (xuất hiện ≥ 5 lần).

#### 1.4. Statistical test

Chi-square test xem distribution có khác uniform không:
- Uniform expect: 60000/56 ≈ 1071 mỗi multiset
- Tính chi-square statistic

Nếu p-value < 0.05 → **có bias**, có thể exploit.
Nếu p-value > 0.05 → **uniform**, khó beat random.

### PHASE 2: Build models

Tạo 4 models để test:

#### Model A: Most-Frequent Multiset (baseline)
Predict multiset xuất hiện nhiều nhất overall.

```python
def predict_most_frequent(history):
    multisets = [tuple(sorted(d)) for d in history]
    counter = Counter(multisets)
    return list(counter.most_common(1)[0][0])
```

**Win rate dự kiến**: 1.8-3% (= % xuất hiện top multiset)

#### Model B: Markov 1-step
Predict multiset có conditional probability cao nhất sau current.

```python
def predict_markov_1step(history):
    transitions = build_markov_table(history[:-1])
    last = tuple(sorted(history[-1]))
    candidates = transitions.get(last, {})
    if not candidates:
        return predict_most_frequent(history)
    return list(max(candidates, key=candidates.get))
```

**Win rate dự kiến**: 2-5%

#### Model C: Window Frequency (cold/hot multiset)
Khác cold cũ, đây là **multiset-level cold** trong window N kỳ.

```python
def predict_window_freq(history, window=100, mode='cold'):
    recent = history[-window:]
    multisets = [tuple(sorted(d)) for d in recent]
    counter = Counter(multisets)
    
    if mode == 'cold':
        # Multiset chưa xuất hiện hoặc xuất hiện ít nhất
        all_56 = generate_all_multisets()
        scores = {ms: 1/(counter.get(ms, 0) + 1) for ms in all_56}
        return list(max(scores, key=scores.get))
    else:  # hot
        return list(counter.most_common(1)[0][0])
```

**Win rate dự kiến**: 2-4%

#### Model D: Ensemble (weighted vote)
Combine A + B + C với weights.

```python
def predict_ensemble(history):
    candidates = {
        'most_freq': predict_most_frequent(history),
        'markov': predict_markov_1step(history),
        'cold_ms': predict_window_freq(history, mode='cold'),
    }
    
    # Weighted scoring
    scores = Counter()
    weights = {'most_freq': 0.2, 'markov': 0.5, 'cold_ms': 0.3}
    for name, pred in candidates.items():
        scores[tuple(sorted(pred))] += weights[name]
    
    return list(max(scores, key=scores.get))
```

**Win rate dự kiến**: 3-6%

### PHASE 3: Backtest

Test 4 models trên data thật:

```python
def backtest(model_func, history, train_size=0.8):
    train = history[:int(len(history) * train_size)]
    test = history[int(len(history) * train_size):]
    
    wins = 0
    total = 0
    for i in range(len(test)):
        ctx = train + test[:i]  # rolling context
        if len(ctx) < 30:
            continue
        predicted = model_func(ctx)
        actual = test[i]
        if Counter(predicted) == Counter(actual):
            wins += 1
        total += 1
    
    win_rate = 100 * wins / total if total else 0
    return wins, total, win_rate
```

Print bảng so sánh:
```
Model              | Wins | Total | Win rate
-------------------|------|-------|----------
Random baseline    | -    | -     | 1.79%
Cold W30 (current) | -    | -     | 1.00%
Most Frequent      | ?    | ?     | ?%
Markov 1-step      | ?    | ?     | ?%
Window Cold MS     | ?    | ?     | ?%
Ensemble           | ?    | ?     | ?%
```

### PHASE 4: Deploy best model

#### 4.1. Tạo class model mới

Trong `models.py`, thêm:

```python
class MultisetMarkovModel:
    def __init__(self, name='multiset_markov'):
        self.name = name
        self.transitions = {}
    
    def fit(self, history):
        for i in range(len(history) - 1):
            prev = tuple(sorted(history[i]))
            next_ = tuple(sorted(history[i+1]))
            self.transitions.setdefault(prev, Counter())[next_] += 1
    
    def predict(self, history):
        if not history:
            return [1, 2, 3]
        last = tuple(sorted(history[-1]))
        if last not in self.transitions:
            # Fallback: most frequent overall
            all_ms = Counter(tuple(sorted(d)) for d in history)
            return list(all_ms.most_common(1)[0][0])
        candidates = self.transitions[last]
        return list(candidates.most_common(1)[0][0])
    
    def get_confidence(self, history):
        if not history:
            return 0.5
        last = tuple(sorted(history[-1]))
        if last not in self.transitions:
            return 0.3
        candidates = self.transitions[last]
        total = sum(candidates.values())
        top_count = candidates.most_common(1)[0][1]
        return top_count / total if total else 0.3
```

#### 4.2. Update prediction_service.py

```python
ACTIVE_MODEL = 'multiset_markov'  # thay cold_number_window_30
```

#### 4.3. Deploy
```cmd
gcloud run deploy bingo18 --source . --region asia-southeast1
```

#### 4.4. Verify
```cmd
curl -s https://bingo18-633959711537.asia-southeast1.run.app/api/next_prediction
```

Model name phải là `multiset_markov`.

#### 4.5. Monitor 24-48h
Sau 24h, check `/api/statistics`:
- Win rate có cải thiện không?
- Confidence có calibrated không?

## Notes

- Nếu **tất cả models đều ~1.8%** → Bingo18 thực sự random, không thể beat. Giữ cold model (đơn giản, dễ debug).
- Nếu **ensemble đạt > 3%** → có signal, đáng deploy.
- Nếu **single model đạt > 5%** → cẩn thận overfitting, train/test split kỹ.

## Prompt cho Claude Code

Paste vào Claude Code:

```
Đọc OPTIMIZE_MODEL.md. Bắt đầu Phase 1:

1. Check schema database (tìm table chứa kết quả Bingo18 và tên column numbers)
2. Top 20 multiset phổ biến nhất
3. Markov 1-step transitions mạnh nhất (≥5 lần)
4. Báo tôi distribution có bias hay uniform

Sau Phase 1, đợi tôi confirm trước khi sang Phase 2 (build models).
```
