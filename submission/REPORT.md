# Báo cáo Day 25: SRE cho dịch vụ LLM

Họ tên: Nguyễn Lâm Hoàng · MSSV: 2A202603448 · Máy đo (CPU, số lõi, OS, Python): Intel Core i5-1135G7 @ 2,40 GHz, 4 lõi vật lý và 8 luồng, Windows 10 Home Single Language (build 19045), Python 3.12.10, seed 25

Mọi số liệu dẫn kèm đường dẫn tệp trong `results/`.

## Phần A: SLI, SLO và baseline

**A1.** SLI đã chọn và lý do tách TTFT/TPOT

Với mỗi lượt lấy mẫu, SLI khả dụng là số request HTTP 200 chia cho tổng số request. Mục tiêu là 99% trong 30 ngày. SLI độ trễ là p95 của `ttft_ms` trên request thành công, với mục tiêu ≤ 800 ms. `good_rate` đếm request thành công **và** kịp TTFT trên toàn bộ request, nên giúp phát hiện trường hợp p95 đẹp lên vì gateway từ chối bớt tải. TTFT đo thời gian người dùng chờ token đầu, gồm cả hàng đợi và retry. TPOT đo thời gian trung bình giữa các token sau token đầu, giúp nhận biết decode chậm dù bắt đầu stream sớm.
**A2.** p95 TTFT tự tính và so với `results/baseline.json`

Tôi lọc dòng HTTP 200 có TTFT trong `results/baseline.requests.jsonl`, sắp xếp tăng dần và lấy chỉ số từ 0 là `min(n − 1, int(0.95 × n))`. Với **137** mẫu, chỉ số **130** cho **218 ms**, khớp `results/baseline.json`. Starter cho **203 ms**. Bản cuối có tỷ lệ thành công **100%**, TPOT p95 **9,1 ms**. Có thể nối log với span qua `correlation_id` = `trace_id` trong `results/baseline.spans.jsonl` để xem model và số token.
**A3.** Error budget 30 ngày (phút, số request lỗi ở 300 req/phút)

30 ngày có 43.200 phút. Budget 1% tương đương **432 phút** nếu cả dịch vụ ngừng và lưu lượng đều. Ở 300 request/phút, budget theo sự kiện là **129.600 request lỗi** trên 12.960.000 request. Khi tải thay đổi theo giờ, dùng số request thực trong mẫu số.

## Phần B: Resilience dưới chaos

**B1.** Bảng trước/sau theo từng hook

Mỗi ô ghi **tỷ lệ thành công / TTFT p95 (ms) / số lượt gọi provider trên một request**. Dấu “—” ở p95 nghĩa là không có mẫu thành công.

| Thay đổi | errors: success / p95 / amp | outage: success / p95 / amp | ratelimit: success / p95 / amp |
|---|---:|---:|---:|
| Starter · `results/before/chaos.json` | 76,81% / 172 / 1× | 0% / — / 1× | 85,19% / 203 / 1× |
| Retry, backoff và timeout · `results/steps/retry/chaos.json` | 94,2% / 203 / 1,232× | 0% / — / 2× | 85,19% / 266 / 1× |
| Thêm breaker · `results/steps/breaker/chaos.json` | 89,86% / 219 / 1,174× | 0% / — / 0,174× | 77,78% / 265 / 0,827× |
| Thêm fallback · `results/steps/fallback/chaos.json` | 100% / 187 / 1,29× | 100% / 109 / 1,174× | 80,25% / 172 / 0,975× |
| Bản cuối, thêm giới hạn tải · `results/chaos.json` | 100% / 188 / 1,29× | 100% / 125 / 1,174× | 79,01% / 187 / 0,877× |

Hai lượt thử tối đa trên mỗi model giúp lỗi 503 ngẫu nhiên có cơ hội phục hồi. Breaker mở sau 3 lần lỗi liên tiếp, chờ 2 giây rồi cho một probe. Ở bước chỉ thêm breaker, `outage` giảm amplification từ **2×** còn **0,174×**, nhưng vẫn không có request thành công. Ở bản cuối, sau khi bật fallback, **100%** số request thành công dùng model nhỏ trong `outage`. Trong production, cần theo dõi chất lượng câu trả lời cùng tỷ trọng fallback.

**B2.** Status được retry và lý do

Retry 502, 503 và 504 vì có thể là lỗi tạm thời. 400 và 401 cần sửa dữ liệu hoặc xác thực, gửi lại cùng nội dung chỉ tạo thêm tải. Full jitter lấy ngẫu nhiên trong khoảng từ 0 đến trần tăng theo cấp số nhân, bắt đầu tối đa 40 ms, tối đa 160 ms cho phần jitter. Timeout socket 750 ms giới hạn từng lần chờ I/O. Nó không phải deadline toàn request, do retry và fallback có thể cộng dồn. Gateway cố định gọi `allow()` một lần mỗi model rồi tự điều khiển retry. Khi breaker mở, lần thử lại đã được gateway lên lịch vẫn có thể chạy. Breaker nhận một giá trị success/failure nên cũng tính 429 là một lần lỗi.

**B3.** Đánh đổi `retry-after` với TTFT ở `ratelimit`

Mock provider dùng chung quota đầu vào theo key cho hai model và trả `retry-after` ít nhất 1 giây. Chờ đúng header đã vượt ngân sách TTFT 800 ms trước khi gửi lần sau. Hàm backoff coi header là thời gian chờ tối thiểu. Policy cuối kết thúc chuỗi retry trên 429, và gateway vẫn có thể thử fallback một lần theo hợp đồng hook. Trong `ratelimit`, bật retry 429 trên cùng policy (xem `results/steps/retry429/chaos.json`) cho kết quả **87,65% / 1109 / 1,16×**, so với **79,01% / 187 / 0,877×** ở bản cuối (cùng định dạng bảng). Quyết định ưu tiên đáp ứng sớm và tránh khuếch đại tải khi quota đã cạn. Tỷ lệ thành công của kịch bản này vẫn thấp hơn SLO 99%.

## Phần C: Công bằng giữa tenant và load shedding

**C1.** Cách chọn `tenant_rate_per_s`, `tenant_burst`

Sáu slot và thời gian phục vụ xấp xỉ **0,418 s** cho công suất bậc **14,37 req/s**. Bucket cho mỗi tenant 9,5 request/s với burst 13 request. Refill chặn phần lớn tải 30 req/s của một tenant và còn dư cho tenant phát khoảng 5 req/s. Burst giữ tín dụng qua các cụm đến dồn trong baseline 8 req/s. Vì nhiều tenant có thể tiêu hết burst cùng lúc, chặn thêm khi đã quan sát 14 request in-flight. Cấu hình dùng đồng hồ monotonic và lock khi refill rồi trừ token.

**C2.** 503 sớm so với xếp hàng, số `shop`/`noisy` trước và sau

Các số dưới lấy từ `results/before/fairness.json`, `results/steps/bucket/fairness.json` và `results/fairness.json`.

| Policy | shop good / p95 (ms) | noisy good / p95 (ms) |
|---|---:|---:|
| Starter | 11,11% / 10000 | 5,57% / 9921 |
| Thêm bucket | 100% / 750 | 32,46% / 1422 |
| Thêm shedding | 94,44% / 375 | 33,77% / 578 |

Ở bản cuối, log ghi **2 ở `shop` và 4 ở `noisy`** khi shedding và **0 ở `shop` và 198 ở `noisy`** khi hết bucket tương ứng với từng tenant. Trả 503 trước khi vào provider giúp các request đã nhận có cơ hội lấy slot sớm. 429 tại gateway cắt tải theo tenant trước khi tranh slot chung. Việc đo in-flight và tăng bộ đếm nằm ở hai đoạn lock trong gateway của lab, nên giới hạn 14 có thể bị vượt tạm thời khi hai request đến đồng thời.

**C3.** Token bucket khi có nhiều replica và bản production

Ba replica tự giữ bucket có thể cho mỗi tenant dùng tổng cộng gần gấp ba refill và burst khi tải phân đều. Dùng Redis với một key theo tenant và Lua để đọc, refill, kiểm tra và trừ quota trong một thao tác nguyên tử, dùng chung nguồn thời gian. Với LLM, dùng quota token đầu vào và phần token đầu ra dự trù, rồi đối soát mức dùng thực sau stream. Đặt TTL cho bucket không còn hoạt động.

## Phần D: Capacity, đầu gối, Little's law

**D1.** Đầu gối trước và sau, goodput theo offered

Theo `first_step_below_slo_rps`, đầu gối nằm ở **16 req/s** với starter và **16 req/s** với bản cuối. Harness dùng ngưỡng 99% trên `good_rate` để ghi đầu gối. Open-loop giữ lịch đến Poisson riêng với tốc độ hoàn thành nên vẫn gây áp lực lên gateway khi hàng đợi dài. Bảng lấy từ `results/before/ramp.csv` và `results/ramp.csv`.

| Tải đặt (req/s) | Goodput starter (req/s) | Goodput cuối (req/s) | TTFT p95 cuối (ms) |
|---:|---:|---:|---:|
| 4 | 3,5 | 3,5 | 157 |
| 8 | 6,33 | 6,33 | 235 |
| 12 | 11,83 | 11,83 | 422 |
| 16 | 16,5 | 16,5 | 625 |
| 20 | 6,67 | 16,5 | 671 |
| 24 | 6,67 | 16,33 | 703 |
| 28 | 3,17 | 16,83 | 734 |

Ở 28 req/s, goodput cuối bằng **100%** mức tối đa của lượt ramp. Sau đầu gối, tỷ lệ thành công vẫn giảm khi từ chối tải vượt công suất. Goodput cho biết số request kịp SLO mỗi giây còn lại.

**D2.** Kiểm Little's law

Từ `results/baseline.requests.jsonl`, lấy trung bình `total_ms` với HTTP 200, một attempt và `main-large` để xấp xỉ thời gian giữ slot **0,418 s**. Theo `L = λW`, 6 slot cho `λ ≈ 6 / W` hay **14,37 req/s**, so với `max_goodput_rps` đo được **16,83 req/s**. `total_ms` có thêm chi phí HTTP cục bộ và một phần thời gian xếp hàng. Ramp chỉ kéo dài 6 giây mỗi bậc và đếm cả request hoàn tất sau bậc, nên mức cực đại đo được có thể nhỉnh hơn ước tính steady state.

**D3.** Số replica cho 60 req/s và giả định

Dùng **12 req/s/replica** làm mức lập kế hoạch, từ bậc cao nhất có cả tỷ lệ tốt ≥ 99% và p95 ≤ 800 ms trong lượt đo cuối. Với traffic cân bằng và cùng phân phối chiều dài prompt/stream, cần **5 cặp gateway–provider** cho 60 req/s theo `ceil(60 / 12)`. Đây là cấu hình theo cặp với một gateway cho mỗi provider, quota đầu vào đủ và decode slot độc lập. Nếu cần giữ 60 req/s khi mất một cặp, dự phòng thêm một cặp. Lab không đo trần riêng của gateway nên số gateway có thể tối ưu sau khi benchmark riêng.

## Phần E: Cảnh báo, runbook, postmortem

**E1.** Ngưỡng và % budget mỗi rule

Burn rate = tỷ lệ lỗi của cửa sổ chia cho budget 1%. Replay cộng số lỗi và tổng request theo cửa sổ. Rule yêu cầu cả hai cửa sổ **vượt** cùng ngưỡng. Cửa sổ dài lọc nhiễu, cửa sổ ngắn xác nhận sự cố còn diễn ra.

| Rule | Cửa sổ dài / ngắn | Burn | Budget qua cửa sổ dài khi tải đều |
|---|---:|---:|---:|
| `page-fast` | 60 / 5 phút | 14,4× | 14,4 × 60 / 43.200 = 2% |
| `page-slow` | 360 / 30 phút | 6× | 6 × 360 / 43.200 = 5% |
| `ticket-chronic` | 4.320 / 360 phút | 1× | 1 × 4.320 / 43.200 = 10% |

`results/alerts.json` ghi page `fast_burn` sau **34 phút**, page `slow_burn` sau **273 phút**, ticket `chronic` sau **2200 phút** và không page cho `chronic` hay `blip`. Có **0** page ngoài cửa sổ sự cố.

**E2.** Runbook cảnh báo page nhanh

1. Acknowledge page, mở incident và ghi thời gian bắt đầu, burn 5 phút / 60 phút, request volume và tỷ lệ 200. Kiểm TTFT p95, good rate, TPOT và fallback share theo tenant/model. Kiểm `/healthz` để xác nhận process sống và `/readyz` để biết replica có đang nhận tải.
2. Nhóm log theo `tenant`, `status` và `reason`. Dùng `attempts` để tìm retry amplification, `model` và `fallback` để xác định mức chuyển tải, `ttft_ms` và `total_ms` để nhận biết xếp hàng. Nối `correlation_id` với trace. Phân biệt 503 do `shed` với lỗi upstream và 429 do `tenant_rate_limit` với `provider_429`.
3. Nếu lỗi tập trung ở primary, xác minh rồi tăng tỷ lệ chuyển sang fallback khi model phụ còn dung lượng. Nếu có 429 trên nhiều request cùng key, giảm retry và làm việc với provider về quota. Nếu một tenant chiếm phần lớn tải, siết bucket tenant đó hoặc tạm hoãn batch. Khôi phục cấu hình gần nhất đã kiểm chứng nếu số lỗi tăng ngay sau một lần triển khai.
4. Escalate cho owner của gateway và liên hệ provider nếu giảm thiểu không đưa burn ngắn xuống dưới ngưỡng, fallback quá tải hoặc nhiều tenant tiếp tục mất dịch vụ. Khi hai cửa sổ ổn định trở lại, kiểm tra TTFT và good rate trên traffic thật, mở lại tải theo từng bước, ghi thời điểm hồi phục và theo dõi budget đã tiêu trước khi đóng incident.

**E3.** Postmortem sự cố `fast_burn` (≤ 1 trang)

- **Tác động.** Trong replay, sự cố bắt đầu phút **7800**, kéo dài **60 phút**, cấu hình tỷ lệ lỗi **25%** và tiêu **4,66%** budget 30 ngày sau khi trừ nền theo cách tính của harness. Điều này giải thích chênh lệch với 2% budget ở chính ngưỡng page trong giả định tải đều. Nguồn số liệu là `results/alerts.json`.
- **Timeline mô phỏng.** Phút **7800** bắt đầu suy giảm. Phút **7834** rule báo page sau khi tích lũy đủ lỗi ở cả hai cửa sổ. Phút **7860** kết thúc khoảng lỗi được bơm.
- **Nguyên nhân giả định.** Một phần lưu lượng primary gặp lỗi upstream, rồi retry làm tăng số lượt gọi lúc công suất sẵn có giảm. Replay chỉ chứa lưu lượng và lỗi tổng hợp. Cần dùng log `attempts`, `reason` và số liệu provider để xác nhận giả thuyết trong sự cố thật.
- **Bài học và việc cần làm.** Cảnh báo lọc được blip, nhưng độ trễ page tiêu thêm budget trước khi on-call vào cuộc. Owner gateway bổ sung dashboard amplification, trạng thái circuit và tỷ trọng fallback theo model trong sprint tới. Owner reliability diễn tập outage và quá tải quota trong sprint tới, kiểm tra khả năng probe hồi phục và đo TTFT khi fallback nhận tải. On-call lead bổ sung checklist xác nhận quota dùng chung trước lần diễn tập.

## Ghi chú dùng AI

OpenAI Codex triển khai policy, viết luật cảnh báo và soạn báo cáo theo yêu cầu. Số liệu lấy từ harness của repo.
