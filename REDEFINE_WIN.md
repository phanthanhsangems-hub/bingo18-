# Định Nghĩa Lại Thắng/Thua — Cách A (Khớp đủ 3 số)

## Mục tiêu

Đổi định nghĩa `is_win` từ "khớp ≥ 1 số" → "**khớp ĐỦ 3 số (multiset, không cần thứ tự)**".

## Quy tắc mới

```
THẮNG (is_win = TRUE):
  Khi 3 số dự đoán giống hệt 3 số kết quả (như multiset)
  
  Ví dụ:
    Dự đoán [1,4,5], Kết quả [1,4,5] → THẮNG
    Dự đoán [1,4,5], Kết quả [4,5,1] → THẮNG (cùng multiset)
    Dự đoán [1,4,5], Kết quả [5,4,1] → THẮNG
    Dự đoán [1,4,5], Kết quả [1,4,3] → THUA (3 ≠ 5)
    Dự đoán [1,2,3], Kết quả [1,1,2] → THUA (multiset khác)

THUA (is_win = FALSE):
  Mọi trường hợp khác
```

## Implementation

### So sánh multiset trong Python:
```python
from collections import Counter

def is_win_new(predicted, actual):
    """Khớp đủ 3 số không cần thứ tự (multiset match)"""
    if not predicted or not actual:
        return False
    if len(predicted) != 3 or len(actual) != 3:
        return False
    return Counter(predicted) == Counter(actual)
```

### So sánh multiset trong SQL (PostgreSQL):
```sql
-- predicted_numbers và actual_numbers là JSONB array
-- Sort 2 array rồi so sánh
SELECT 
  (
    SELECT array_agg(elem ORDER BY elem) 
    FROM jsonb_array_elements_text(predicted_numbers::jsonb) AS elem
  ) = (
    SELECT array_agg(elem ORDER BY elem)
    FROM jsonb_array_elements_text(actual_numbers::jsonb) AS elem
  ) AS is_win_new
FROM prediction_results;
```

## Các bước thực hiện

### BƯỚC 1: Backup table prediction_results

**TRƯỚC KHI làm gì khác**, backup an toàn:

```python
import os
import psycopg2
from datetime import datetime

DATABASE_URL = os.getenv('DATABASE_URL')
backup_name = f'prediction_results_backup_{datetime.now().strftime("%Y%m%d_%H%M")}'

conn = psycopg2.connect(DATABASE_URL)
cur = conn.cursor()
cur.execute(f'CREATE TABLE {backup_name} AS SELECT * FROM prediction_results')
conn.commit()
print(f'Backup table: {backup_name}')
cur.close()
conn.close()
```

### BƯỚC 2: Tìm và sửa logic is_win trong code

Tìm trong các file Python:
- `prediction_service.py`
- `app.py`  
- `models.py`
- Bất kỳ file nào có pattern `is_win` hoặc `match_count >= 1`

Đổi từ:
```python
match_count = len(set(predicted) & set(actual))
is_win = match_count >= 1
```

Thành:
```python
from collections import Counter
is_win = Counter(predicted) == Counter(actual) if len(predicted) == 3 and len(actual) == 3 else False
```

**LƯU Ý:** Vẫn giữ `match_count` (số khớp) trong DB và Telegram message để hiển thị, nhưng `is_win` sẽ tính theo cách mới.

### BƯỚC 3: UPDATE 60K records cũ trong DB

Chạy SQL retroactive:

```sql
-- Update is_win cho TẤT CẢ records có actual_numbers
UPDATE prediction_results
SET is_win = (
  -- Sort predicted_numbers và actual_numbers, so sánh
  (SELECT array_agg(elem::int ORDER BY elem::int) 
   FROM jsonb_array_elements_text(predicted_numbers::jsonb) AS elem)
  = 
  (SELECT array_agg(elem::int ORDER BY elem::int)
   FROM jsonb_array_elements_text(actual_numbers::jsonb) AS elem)
)
WHERE actual_numbers IS NOT NULL 
  AND jsonb_array_length(actual_numbers::jsonb) = 3
  AND jsonb_array_length(predicted_numbers::jsonb) = 3;
```

Hoặc nếu các cột là TEXT/JSON khác:

```python
# Python script chạy update:
import psycopg2
import json
from collections import Counter

conn = psycopg2.connect(DATABASE_URL)
cur = conn.cursor()

# Lấy tất cả records
cur.execute("""
  SELECT id, predicted_numbers, actual_numbers 
  FROM prediction_results 
  WHERE actual_numbers IS NOT NULL
""")
rows = cur.fetchall()
print(f'Total records: {len(rows)}')

# Update từng batch
batch_size = 1000
updated = 0
for i, (rid, pred, actual) in enumerate(rows):
    # Parse JSON nếu cần
    if isinstance(pred, str): pred = json.loads(pred)
    if isinstance(actual, str): actual = json.loads(actual)
    
    if len(pred) == 3 and len(actual) == 3:
        new_is_win = Counter(pred) == Counter(actual)
        cur.execute(
            "UPDATE prediction_results SET is_win = %s WHERE id = %s",
            (new_is_win, rid)
        )
        updated += 1
    
    # Commit mỗi 1000 records
    if (i + 1) % batch_size == 0:
        conn.commit()
        print(f'Progress: {i+1}/{len(rows)} processed, {updated} updated')

conn.commit()
print(f'DONE: Updated {updated}/{len(rows)} records')
cur.close()
conn.close()
```

### BƯỚC 4: Verify

```sql
-- Đếm thống kê mới
SELECT 
  COUNT(*) AS total,
  SUM(CASE WHEN is_win THEN 1 ELSE 0 END) AS wins,
  ROUND(100.0 * SUM(CASE WHEN is_win THEN 1 ELSE 0 END) / COUNT(*), 2) AS win_rate_pct
FROM prediction_results
WHERE actual_numbers IS NOT NULL;
```

Win rate dự kiến: ~5-8% (cold model) hoặc ~3-5% (overall mix các models).

### BƯỚC 5: Deploy Cloud Run

Sau khi update code:
```cmd
gcloud run deploy bingo18 --source . --region asia-southeast1
```

### BƯỚC 6: Verify endpoint /api/statistics

```cmd
curl -s "https://bingo18-633959711537.asia-southeast1.run.app/api/statistics"
```

Win rate trả về phải khớp với SQL query ở Bước 4.

## Lưu ý khi sửa code

### KHÔNG sửa:
- Logic predict (cold_number_window_30 model)
- Format Telegram (vẫn show "Khớp X/3" như cũ)
- Dashboard structure

### CHỈ sửa:
- Function/dòng tính `is_win` 
- Đảm bảo logic mới được áp dụng cho cả prediction mới
- Update DB retroactive

### Telegram message vẫn giữ format:
```
📊 Khớp: 1/3  ❌ THUA   ← match_count vẫn show, chỉ verdict đổi
📊 Khớp: 3/3  ✅ THẮNG
```

## Prompt rút gọn cho Claude Code

Paste vào Claude Code:

```
Đọc file REDEFINE_WIN.md. Làm 6 bước trong đó theo thứ tự:

1. Backup table prediction_results (CREATE TABLE backup AS SELECT)
2. Tìm và sửa logic is_win = match_count >= 1 thành Counter equality
3. Chạy script Python update 60K records với định nghĩa mới  
4. Verify SQL count win/loss mới
5. Deploy Cloud Run
6. Curl /api/statistics verify

Báo tôi kết quả từng bước. Nếu bước nào fail, dừng lại không làm bước sau.
```
