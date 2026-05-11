# Thêm Size Win Metric Song Song Với Multiset Win

## Mục tiêu

Thêm metric thứ 2: **Size Win** (cùng category NHỎ/HÒA/LỚN) song song với Multiset Win đã có.

## Size Categories

```python
# Tổng 3 số (min=3, max=18)
NHỎ  = 3-9   (SIZE_SMALL)
HÒA  = 10-11 (SIZE_MEDIUM)
LỚN  = 12-18 (SIZE_LARGE)
```

## 2 Metrics Song Song

### Metric 1: Multiset Win (đã có)
```
Dự đoán [1,2,3] vs Kết quả [1,3,2] → 3/3 → ✅ THẮNG MULTISET
Dự đoán [1,2,3] vs Kết quả [1,3,3] → 2/3 → ❌ THUA MULTISET
```

### Metric 2: Size Win (mới)
```
Dự đoán [1,2,3] (tổng 6=NHỎ) vs Kết quả [1,3,3] (tổng 7=NHỎ) → ✅ THẮNG SIZE
Dự đoán [1,2,3] (tổng 6=NHỎ) vs Kết quả [3,6,4] (tổng 13=LỚN) → ❌ THUA SIZE
```

## Implementation Steps

### BƯỚC 1: Update Database Schema

Thêm column `is_win_size` vào `prediction_results`:

```sql
ALTER TABLE prediction_results ADD COLUMN is_win_size BOOLEAN;
```

### BƯỚC 2: Update Backend Code

#### 2.1. Trong `database.py`:

Method `update_prediction_result` cần tính cả 2 metrics:

```python
def update_prediction_result(self, prediction_id: int, draw_number: int,
                             actual_numbers: List[int]):
    ph   = self._ph()
    conn = self.get_connection()
    try:
        cur = conn.cursor()
        
        # Get predicted numbers
        cur.execute(f"SELECT predicted_numbers FROM predictions WHERE id={ph}",
                    (prediction_id,))
        row = cur.fetchone()
        if not row:
            return
        predicted = json.loads(row[0])
        
        # Calculate metrics
        match_count = len(set(predicted) & set(actual_numbers))
        
        # Multiset Win
        is_win_multiset = (Counter(predicted) == Counter(actual_numbers) 
                           if len(predicted) == 3 and len(actual_numbers) == 3 
                           else False)
        
        # Size Win
        predicted_sum = sum(predicted)
        actual_sum = sum(actual_numbers)
        predicted_size = get_size_category(predicted_sum)
        actual_size = get_size_category(actual_sum)
        is_win_size = (predicted_size == actual_size)
        
        # Insert result
        cur.execute(f"""
            INSERT INTO prediction_results
                (prediction_id, draw_number, actual_numbers, match_count, is_win, is_win_size)
            VALUES ({ph},{ph},{ph},{ph},{ph},{ph})
        """, (prediction_id, draw_number, json.dumps(actual_numbers), 
              match_count, is_win_multiset, is_win_size))
        
        conn.commit()
    finally:
        conn.close()

def get_size_category(sum_value: int) -> str:
    """Classify tổng thành NHỎ/HÒA/LỚN."""
    if 3 <= sum_value <= 9:
        return "NHO"
    elif 10 <= sum_value <= 11:
        return "HOA"
    else:  # 12-18
        return "LON"
```

#### 2.2. Trong `prediction_service.py`:

Update nơi tính `is_win` để tính cả `is_win_size`:

```python
# Trong run_prediction_cycle() sau khi có actual_numbers:
match_count = len(set(predicted) & set(actual_numbers))

# Multiset Win
is_win_multiset = Counter(predicted) == Counter(actual_numbers) if len(predicted) == 3 and len(actual_numbers) == 3 else False

# Size Win
predicted_sum = sum(predicted)
actual_sum = sum(actual_numbers)
predicted_size = get_size_category(predicted_sum)
actual_size = get_size_category(actual_sum)
is_win_size = (predicted_size == actual_size)

# Send to Telegram with both metrics
telegram.send_result(draw_number, actual_numbers, predicted,
                     model_name, match_count, is_win_multiset, is_win_size)
```

### BƯỚC 3: Update Telegram Messages

Trong `telegram_notifier.py`, method `send_result`:

```python
def send_result(self, draw_number, actual_numbers, predicted_numbers,
                model_name, match_count, is_win_multiset, is_win_size):
    
    predicted_sum = sum(predicted_numbers)
    actual_sum = sum(actual_numbers)
    predicted_size = get_size_category(predicted_sum)
    actual_size = get_size_category(actual_sum)
    
    # Verdict multiset
    verdict_multiset = "✅ THẮNG" if is_win_multiset else "❌ THUA"
    
    # Verdict size
    verdict_size = f"✅ THẮNG SIZE ({predicted_size}={actual_size})" if is_win_size else f"❌ THUA SIZE ({predicted_size}≠{actual_size})"
    
    msg = f"""
🟡 KẾT QUẢ KỲ #{draw_number}

🎰 Kết quả thật: {'-'.join(map(str, actual_numbers))} (tổng {actual_sum} = {actual_size})
🎯 Dự đoán trước: {'-'.join(map(str, predicted_numbers))} (tổng {predicted_sum} = {predicted_size})

📊 Khớp: {match_count}/3

🎲 **Multiset**: {verdict_multiset}
📏 **Size**: {verdict_size}

Model: {model_name}
"""
    self.send_message(msg)
```

### BƯỚC 4: Update Dashboard Frontend

Trong `dashboard.html`, hiển thị cả 2 verdicts:

```html
<!-- Trong phần hiển thị mỗi kỳ -->
<div class="verdict">
  <div class="multiset">
    <span class="label">Multiset:</span>
    <span class="${is_win_multiset ? 'win' : 'loss'}">
      ${is_win_multiset ? '✅ THẮNG' : '❌ THUA'}
    </span>
  </div>
  <div class="size">
    <span class="label">Size:</span>
    <span class="${is_win_size ? 'win' : 'loss'}">
      ${is_win_size ? '✅ THẮNG' : '❌ THUA'}
    </span>
    <span class="detail">(${predicted_size} ${is_win_size ? '=' : '≠'} ${actual_size})</span>
  </div>
</div>
```

### BƯỚC 5: Update API Statistics

Endpoint `/api/statistics` trả về cả 2 win rates:

```python
@app.route('/api/statistics')
def get_statistics():
    # ... existing code ...
    
    # Multiset win rate
    cur.execute("""
        SELECT COUNT(*), SUM(CASE WHEN is_win THEN 1 ELSE 0 END)
        FROM prediction_results WHERE actual_numbers IS NOT NULL
    """)
    total, wins_multiset = cur.fetchone()
    win_rate_multiset = (wins_multiset / total * 100) if total else 0
    
    # Size win rate
    cur.execute("""
        SELECT COUNT(*), SUM(CASE WHEN is_win_size THEN 1 ELSE 0 END)
        FROM prediction_results WHERE actual_numbers IS NOT NULL
    """)
    total, wins_size = cur.fetchone()
    win_rate_size = (wins_size / total * 100) if total else 0
    
    return jsonify({
        'win_rate_multiset': round(win_rate_multiset, 2),
        'win_rate_size': round(win_rate_size, 2),
        'total_predictions': total,
        # ...
    })
```

### BƯỚC 6: Retroactive Update (Optional)

Update tất cả records cũ với `is_win_size`:

```python
# Script update_size_win.py
conn = get_connection()
cur = conn.cursor()

cur.execute("""
    SELECT id, predicted_numbers, actual_numbers 
    FROM prediction_results 
    WHERE actual_numbers IS NOT NULL
""")
rows = cur.fetchall()

for row_id, pred_str, actual_str in rows:
    predicted = json.loads(pred_str)
    actual = json.loads(actual_str)
    
    predicted_size = get_size_category(sum(predicted))
    actual_size = get_size_category(sum(actual))
    is_win_size = (predicted_size == actual_size)
    
    cur.execute("UPDATE prediction_results SET is_win_size = %s WHERE id = %s",
                (is_win_size, row_id))

conn.commit()
print(f"Updated {len(rows)} records")
```

## Expected Results

### Win Rates:

- **Multiset Win**: ~2-3% (như hiện tại)
- **Size Win**: ~33% (1/3 categories, nếu predict random)
- **Both Win**: ~0.7-1% (cả 2 đúng cùng lúc)

### Dashboard Example:

```
┌────────────────────────────────────────────────┐
│ TỶ LỆ THẮNG 24H                                │
├────────────────────────────────────────────────┤
│ Multiset: 2.3%  (+0.51% vs random 1.79%)       │
│ Size:     35.2% (+2.2% vs random 33.3%)        │
└────────────────────────────────────────────────┘
```

## Deployment Order

1. ✅ Bước 1: ALTER TABLE (add column)
2. ✅ Bước 2-3: Update backend code
3. ✅ Bước 4-5: Update frontend + API
4. ✅ Bước 6: Retroactive update old records
5. ✅ Deploy Cloud Run
6. ✅ Verify dashboard + Telegram

## Prompt cho Claude Code

```
Đọc ADD_SIZE_METRIC.md. Implement 6 bước theo thứ tự:

1. ALTER TABLE prediction_results ADD COLUMN is_win_size BOOLEAN
2. Update database.py + prediction_service.py (tính cả 2 metrics)
3. Update telegram_notifier.py (hiển thị cả 2 verdicts)
4. Update dashboard.html (hiển thị cả 2)
5. Update API /api/statistics (trả về cả 2 win rates)
6. Retroactive update records cũ với is_win_size

Báo tôi từng bước. Deploy sau khi tôi confirm test OK.
```
