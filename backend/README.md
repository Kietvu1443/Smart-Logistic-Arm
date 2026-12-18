# Backend kiểm tra và QR động — Phase 5A

## Cài đặt PostgreSQL và migration

Dùng PowerShell, Python 3.12 và Docker Compose. Chạy từ thư mục gốc. Tạo `.env` từ `.env.example` và điền ba mật khẩu hex ngẫu nhiên, khác nhau. Docker Compose đọc tệp khi khởi tạo PostgreSQL. Giữ `.env` ngoài Git.

```powershell
Get-Content .env | Where-Object { $_ -match '^KILO_DB_\w+=' } | ForEach-Object {
    $name, $value = $_ -split '=', 2
    [Environment]::SetEnvironmentVariable($name, $value, 'Process')
}
python -m venv backend/.venv
$python = '.\backend\.venv\Scripts\python.exe'
& $python -m pip install -r backend/requirements-test.txt
docker compose --profile test up --wait postgres postgres-test
& $python -m alembic -c backend/alembic.ini upgrade head
& $python -m alembic -c backend/alembic.ini -x test=1 upgrade head
& $python -m alembic -c backend/alembic.ini check
& $python -m alembic -c backend/alembic.ini -x test=1 check
```

- `postgres` dùng `kilo_arm_dev` trên cổng loopback 55432 và lưu dữ liệu vào volume riêng.
- `postgres-test` dùng `kilo_arm_test` trên cổng loopback 55433 và lưu dữ liệu tạm trong bộ nhớ. Khởi động lại dịch vụ này sẽ xóa dữ liệu kiểm thử. Chỉ chạy `downgrade base` trên môi trường dùng một lần.
- Vai trò `kilo_migrate` sở hữu schema và chạy Alembic. `kilo_runtime` dùng cho truy vấn ứng dụng, với quyền chỉ thêm đối với bảng bằng chứng và lịch sử. Ứng dụng chỉ cần mật khẩu runtime.
- Bản sửa đổi Alembic hiện tại là `0006`. Khi nâng cấp cơ sở dữ liệu có dữ liệu, sao lưu và thử khôi phục trước, rồi áp dụng migration cho bản sao cách ly. Kiểm tra `alembic current`, `alembic check` và API readiness trước khi mở lại ghi dữ liệu. Migration thu hồi các quyền phân loại còn mở thuộc lượt vật lý hoặc sản phẩm vô hiệu. Downgrade không khôi phục các quyền đã thu hồi.
- Các mật khẩu trong `.env` được dùng khi PostgreSQL khởi tạo một vùng dữ liệu trống. Thay đổi tệp sau đó cần đổi mật khẩu tương ứng ở PostgreSQL.
- Miền PostgreSQL `grams_12_3` kiểm tra miền giá trị và độ chính xác tương đương `NUMERIC(12,3)`, đồng thời từ chối phần thập phân vượt quá ba chữ số trước khi PostgreSQL có thể làm tròn.

## API và xác thực cục bộ

Sau khi nạp các biến môi trường và chạy Alembic ở trên, tạo quản trị viên đầu tiên trong terminal tương tác. Lệnh hỏi mật khẩu và không truyền mật khẩu qua tham số dòng lệnh.

```powershell
Push-Location backend
.\.venv\Scripts\python.exe -m app.bootstrap_admin
.\.venv\Scripts\python.exe -m uvicorn app.main:create_app --factory --host 127.0.0.1 --port 8000 --no-proxy-headers --no-access-log
Pop-Location
```

- OpenAPI có tại `http://127.0.0.1:8000/docs`. Kiểm tra tiến trình và PostgreSQL tại `/api/v1/health/live` và `/api/v1/health/ready`.
- Người dùng đăng nhập nhận phiên Bearer có hạn 8 giờ. Brain dùng khóa máy do quản trị viên cấp. Token gốc chỉ trả về lúc cấp và không ghi vào sổ idempotency. Nếu mất phản hồi cấp khóa máy, dùng nhật ký quản trị để xác định khóa cần thu hồi trước khi cấp lại.
- Gửi `Authorization: Bearer <token>`. `POST /auth/login` nhận `username` và `password`. `POST /auth/logout` thu hồi phiên người dùng. Admin tạo principal `BRAIN` rồi cấp khóa qua `POST /admin/credentials`. Thu hồi hoặc vô hiệu hóa principal có hiệu lực với yêu cầu tiếp theo, kể cả yêu cầu gửi lại.
- Với các thao tác ghi có idempotency, gửi `Idempotency-Key` là UUID. Dùng lại cùng khóa, nội dung và principal cho cùng một thao tác. Nội dung khác với cùng khóa trả HTTP 409. Dùng khóa mới cho thao tác mới. Đăng nhập, đăng xuất và cấp khóa máy có luồng riêng.
- HTTP 401 báo thông tin xác thực không hợp lệ, 403 báo thiếu quyền, 409 báo xung đột, 422 báo dữ liệu không hợp lệ và 503 báo dịch vụ dữ liệu chưa sẵn sàng. Phản hồi lỗi dùng trường `code` và có thể kèm `operation_id`.

## Công cụ QR mẫu trên localhost

Khởi động PostgreSQL, migrate tới `0006` và nạp biến môi trường theo hướng dẫn trên. Từ thư mục gốc, cài gói tùy chọn và chạy công cụ riêng ở loopback:

```powershell
$python = '.\backend\.venv\Scripts\python.exe'
& $python -m pip install -r backend/requirements-qr.txt
& $python -B -m uvicorn tools.qr_pilot_web:create_qr_app --factory --host 127.0.0.1 --port 8766 --no-proxy-headers --no-access-log
```

1. Mở `http://127.0.0.1:8766/` trên Edge hoặc Chrome. Trong **Product Management**, chọn SKU để xem tên và phiên bản quy cách hiện tại. Admin có thể lưu tên riêng hoặc công bố phiên bản mới với khối lượng kỳ vọng (g) và dung sai (g). Operator chỉ xem danh mục. Khi chưa có số liệu thực, vẫn có thể đăng ký kiện, in nhãn và tra cứu QR. Thiếu quy cách sẽ chặn phê duyệt chất lượng và cấp phép phân loại.
2. Operator hoặc Admin chọn **Register nine-label pilot** để tạo ba kiện mỗi loại. Sau đó có thể đăng ký từng lô với số lượng từ 1 đến 100. Nếu bị gián đoạn, đăng nhập cùng tài khoản trên cùng trình duyệt và dùng **Resume registration**. Dữ liệu lưu cục bộ gồm khóa chống ghi trùng và mã kiện, phiên đăng nhập chỉ giữ trong bộ nhớ.
3. Chọn **Preview A4**, kiểm tra SKU và mã kiện dưới từng QR rồi chọn **Download PDF**. Các ô đã kiểm tra mã bằng OpenCV. In A4 ở **100% / Actual size**, tắt **Fit to Page**, rồi đo cả vùng trắng để xác nhận QR là 30 × 30 mm. Nhập lại danh sách mã kiện để in lại mà không tạo bản ghi mới.
4. Chọn **Start camera** và cho phép trình duyệt dùng camera. Menu **Camera** hiển thị tên các webcam sau khi cấp quyền. Chọn webcam khác ngay trong lúc quét, hoặc chọn **Stop camera** để nhả webcam. Đưa nhãn trước camera để xem khung viền quanh QR và kết quả tra cứu từ `GET /api/v1/parcels/{public_id}/lookup`. Thao tác này chỉ đọc. Chọn **Refresh lookup** để đọc lại thông tin của nhãn đang quét.

Mã mẫu dùng `https://qr.example.test/p/<public_id>`. Công cụ tách mã kiện và gọi API cùng origin trên localhost. Tên miền in trên nhãn là không gian tên thử nghiệm, không cần mở bằng trình duyệt hoặc cấu hình DNS. Bản PDF đánh dấu **KILO-ARM TEST**. Chỉ đánh giá kết quả thực tế sau khi in và thử với webcam.
- Giới hạn đăng nhập dùng bộ đếm trong bộ nhớ của một worker với cửa sổ 60 giây theo IP và tên tài khoản chuẩn hóa. HTTP 429 trả `Retry-After`. Khởi động lại tiến trình đặt lại bộ đếm. Triển khai nhiều worker cần giải pháp dùng chung được thiết kế và kiểm chứng riêng.

Các đường dẫn dưới đây ghép sau `/api/v1`. Xem OpenAPI để lấy schema yêu cầu và phản hồi.

| Vai trò | Đường dẫn và quyền |
|---|---|
| Admin | Quản lý `/admin/principals`, `/admin/credentials`, sản phẩm và quy cách trong `/products`, thay đổi trạng thái hoặc liên kết sản phẩm của kiện, đọc `/audit-events` |
| Operator, Admin | Đọc danh mục, đăng ký kiện qua `POST /parcels`, tải QR, đọc lịch sử kiểm tra, đối soát qua `POST /inspections/{id}/reconcile` |
| Brain | Tạo `/inspections`, đọc `/inspections/unfinished` và hồ sơ của mình. Ghi `measurements`, `resolve-qr`, `checks`, `decision`, `sort-authorization`, `placement`, `hold` và `events` dưới `/inspections/{id}/` |

## QR động

- API tạo PNG mẫu tại `GET /api/v1/parcels/{public_id}/qr.png` cho operator và admin. Ảnh có mã kiện hiển thị, mức sửa lỗi M và vùng trắng bốn mô-đun. Mẫu có dấu `OFFLINE SAMPLE`.
- Payload chuẩn có dạng `https://kiloarm.qd.je/p/{public_id}`. Backend lấy hostname từ `KILO_QR_HOSTNAME`. Cấu hình Brain tách `inspection.qr_hostname` khỏi `inspection.api_base_url`. Fixture dùng `qr.example.test`. Quyền kiểm soát tên miền, DNS, chứng chỉ HTTPS và khả năng đọc nhãn thật còn chờ xác minh trước khi phát hành nhãn lâu dài.
- `qr.dynamic.scan_frame` dùng bộ giải mã OpenCV hiện có. `comms.inspection_client.InspectionClient` gửi mã kiện hợp lệ hoặc loại lỗi quét đến API đã cấu hình. Payload QR gốc chỉ được xử lý cục bộ. Client tắt chuyển hướng HTTP.
- `POST /api/v1/inspections/{id}/resolve-qr` nhận Bearer Brain, `Idempotency-Key` và dữ liệu dạng `{"public_id":"PKG-7K4M9X2D8R6T","source":"SIMULATED","frame_id":"9b18c363-a4b0-42b7-8c6e-c392542962d0"}`. Có thể gửi `revision` để bảo vệ cập nhật đồng thời. Với lỗi đọc, dùng `failure` thay cho `public_id`. Lỗi camera gửi `CAMERA_UNAVAILABLE` và bỏ `frame_id`.
- API lưu phiên bản quy cách cùng lượt kiểm tra trong cùng giao dịch. Mỗi kiện giữ mã QR cố định khi đổi quy cách. QR không đọc được sau ba khung hình riêng biệt hoặc QR sai định dạng tạo kết quả chất lượng `REJECT`. Mã lạ, kiện không hoạt động, thiếu quy cách hoặc lỗi camera tạo `HOLD` vận hành. Quyền chuyển động và đích phân loại vẫn thuộc các mốc sau.

## Phép cân, kiểm tra và phân loại

- Brain tạo lượt kiểm tra với `tracking_id` và `evidence_mode`, rồi gửi phép cân ổn định với gram dạng chuỗi thập phân và ba mã phiên, chu kỳ, mẫu. API từ chối mẫu mới đã đủ hai giây tuổi hoặc có thời điểm ở tương lai. Dùng đồng hồ UTC đồng bộ cho mốc thu mẫu.
- Phản hồi `persisted: true` xác nhận dữ liệu đã commit. Client kiểm tra mã lượt, kiện, phiên, chu kỳ, mẫu, nguồn và số đo trong hạn monotonic ban đầu. Timeout hoặc lỗi kết nối cho phép thử thêm một lần với cùng khóa và nội dung trong thời gian còn lại. Kết quả đến muộn chỉ giữ giá trị lịch sử. Xác nhận nghiệp vụ luôn cần đi kèm kiểm tra tải và interlock cục bộ trước khi chuyển động.
- Kiểm tra `WEIGHT` so sánh Decimal với quy cách đã đóng băng. Kiểm tra `DAMAGE` ghi nguồn, khả năng mô hình, phiên bản, mức tin cậy và mã tham chiếu Camera 2. Fixture M4 dùng `SIMULATED`. Bộ nhận dạng hộp một lớp chỉ cung cấp kết quả chưa xác định về hư hỏng.
- Phản hồi cấp phép phân loại chỉ xác nhận điều kiện nghiệp vụ cho một thao tác. Gửi lại cùng khóa để đọc trạng thái hiệu lực hiện tại. Hủy kích hoạt kiện vô hiệu hóa các quyền còn mở. Hậu quả chưa rõ cần `HOLD`, xác nhận quyền giám sát kiện bằng operator và thu lại bằng chứng trước khi tiếp tục.
- Brain tìm lượt chưa hoàn tất tại `GET /api/v1/inspections/unfinished` sau khi khởi động lại. API ghi nhận vị trí đã xác nhận riêng với đích yêu cầu. Xác nhận vật lý cần nguồn cảm biến phù hợp hoặc xác nhận có định danh của operator.
- Phase 5B vẫn cần kiểm tra lại hiệu lực ngay trước khi phát lệnh. Việc hủy có thể xảy ra sau lần kiểm tra cuối hoặc sau khi thiết bị đã chấp nhận lệnh. Giữ interlock tại thiết bị và đối soát khi kết quả chuyển động chưa rõ.

Theo dõi riêng `quality_verdict`, `operational_status`, `requested_destination` và `confirmed_destination`. Gửi `revision` hiện tại ở các bước chuyển trạng thái yêu cầu trường này. Giữ lịch sử đo và quy cách đã đóng băng khi thông tin sản phẩm thay đổi.

| Tình huống | Kết quả |
|---|---|
| QR hợp lệ, khối lượng trong dung sai và đánh giá hư hỏng đạt | `PASS`, có thể yêu cầu A |
| Sai khối lượng, hư hỏng đã xác nhận, QR sai định dạng hoặc không đọc được sau ba khung hợp lệ riêng biệt | `REJECT`, có thể yêu cầu B khi điều kiện vận hành và tải đều đạt |
| Camera hỏng, thiếu bằng chứng bắt buộc, mã lạ, kiện vô hiệu, thiếu quy cách, mất kết nối hoặc chưa xác định được tải an toàn | `HOLD`. Giữ `REJECT` đã xác lập, nếu còn thiếu bằng chứng thì dùng `INCONCLUSIVE` |
| Có kết quả đặt nhưng chưa có bằng chứng đến đích | Giữ đích yêu cầu, đích xác nhận là NULL, `HOLD` |
| Đích xác nhận khác đích yêu cầu | Giữ cả hai đích, ghi lỗi định tuyến và `HOLD` |
| Đích trùng khớp với bằng chứng phù hợp và kết quả đã commit | `COMPLETED` |

Chế độ `SIMULATED` và `PHYSICAL` có kiểm tra nguồn ở API và cơ sở dữ liệu. Cấu hình ngoại tuyến chỉ cho phép lượt mô phỏng ghi bằng chứng hoặc tiến đến quyết định, cấp quyền và xác nhận đích. Lượt vật lý chỉ dùng để theo dõi, đọc lịch sử, HOLD hoặc hủy có đối soát. Nhãn nguồn do bên gửi khai báo không thiết lập bằng chứng vật lý đáng tin cậy.

Gửi `tracking_id`, `attempt_id` và `captured_at` khi ghi bằng chứng Camera 2. `attempt_id` là ID lượt ban đầu hoặc `reconciliation_event_id` hiện tại sau khi tiếp tục. Bằng chứng phải đến sau mốc đầu lượt, đối soát và bằng chứng QR/cân liên quan. Bằng chứng Camera 2 phải còn trong cửa sổ ngoại tuyến dưới hai giây khi ghi nhận, quyết định và cấp hoặc kiểm tra lại quyền phân loại. Bằng chứng sai tương quan, sai thứ tự hoặc quá hạn tạo HOLD. Cửa sổ của camera thật còn chờ kiểm chứng.

Khi sản phẩm bị vô hiệu, PostgreSQL thu hồi các quyền phân loại còn mở trong cùng giao dịch. Kích hoạt lại sản phẩm không hồi sinh quyền cũ. Gửi lại cùng khóa phép cân với dữ liệu xung đột cho cùng mẫu trả `409`, giữ phản hồi đã lưu và ghi lỗi một lần trước khi trả lỗi.

## Tái hiện lượt kiểm tra mô phỏng

Sau khi migrate `kilo_arm_test` và nạp biến môi trường, chạy từ thư mục gốc. Test tạo tài khoản quản trị, cấp khóa Brain, in QR mẫu, mở Uvicorn trên cổng loopback tạm, kiểm tra xác nhận phép cân trước lúc gửi khung vào bộ mô phỏng và ghi kết quả đến đích. Node `200.000-CLEAR` xác minh `PASS`, đích A và `COMPLETED`. Các tham số còn lại kiểm tra trường hợp `REJECT`.

```powershell
$python = '.\backend\.venv\Scripts\python.exe'
$scratch = New-Item -ItemType Directory (Join-Path ([IO.Path]::GetTempPath()) ('kilo-phase5a-' + [guid]::NewGuid()))
$example = 'backend/tests/test_offline_integration.py::test_loopback_inspection_from_persistence_to_destination[200.000-CLEAR]'
& $python -B -m pytest $example -q -p no:cacheprovider --basetemp (Join-Path $scratch.FullName 'example')
& $python -B -m pytest backend/tests -q -ra -p no:cacheprovider --basetemp (Join-Path $scratch.FullName 'backend')
& .\.venv\Scripts\python.exe -B -m pytest -q -ra -p no:cacheprovider --basetemp (Join-Path $scratch.FullName 'desktop')
```

Bộ kiểm thử desktop cần phiên Windows chạy được Tk và trình biên dịch C++ host (`g++`, `clang++` hoặc `ziglang`). Kết quả Phase 5A được ghi trong [kế hoạch đã duyệt](../.codex/plans/2026-12-16-phase5a-database-backend-dynamic-qr.md#11-implementation-milestones). PostgreSQL 17.12 đạt 56/56 tình huống chấp nhận, 109 test backend, 209 test desktop, zero skip và không có sai lệch schema.

## Sao lưu, khôi phục và rollback cục bộ

1. Đưa quy trình vào HOLD và dừng ghi trước khi chốt bản sao dùng để rollback. Dùng bộ công cụ PostgreSQL 17 trên máy cục bộ và chọn thư mục sao lưu riêng, có kiểm soát quyền truy cập. Archive chứa lịch sử kiểm tra và hash xác thực. Giữ mật khẩu PostgreSQL riêng trong kho bí mật và ghi lại bản sửa đổi Alembic, phiên bản ứng dụng, thời điểm và SHA-256 của archive.
2. Tạo archive với `pg_dump` bằng tài khoản bootstrap. Tùy chọn `-W` hỏi mật khẩu tại terminal. Thay đường dẫn và cổng theo môi trường. Xác minh mã thoát của mỗi lệnh trước khi tiếp tục.

```powershell
$archive = Join-Path (Read-Host 'Protected backup directory') ('kilo_arm_dev-' + (Get-Date -Format 'yyyyMMdd-HHmmss') + '.dump')
pg_dump -h 127.0.0.1 -p 55432 -U postgres -W -Fc -f $archive kilo_arm_dev
pg_restore --list $archive
Get-FileHash -Algorithm SHA256 -LiteralPath $archive
```

3. Khởi tạo một PostgreSQL cách ly bằng project Compose và cổng khác. Dùng `backend/db/init.sql` qua Compose để tạo `kilo_migrate`, `kilo_runtime` và quyền kết nối trước. Đích phải là database rỗng chưa migrate. Đối chiếu SHA-256 trước khi phục hồi. Giữ quyền sở hữu và quyền truy cập trong archive.

```powershell
$restorePort = Read-Host 'Isolated restore PostgreSQL port'
pg_restore -h 127.0.0.1 -p $restorePort -U postgres -W --single-transaction -d kilo_arm_dev $archive
```

4. Kiểm tra bản sửa đổi đã lưu, quyền runtime và lịch sử được khôi phục. Chạy `alembic check` với phiên bản ứng dụng tương ứng, kiểm tra readiness và xác thực. Dùng lượt mô phỏng mới để kiểm tra đường đọc và ghi. Chỉ chuyển cấu hình sang bản khôi phục sau khi các kiểm tra đạt và đã đối soát mọi thao tác sau thời điểm sao lưu.
5. Nếu migration hoặc xác minh thất bại, giữ database lỗi và nhật ký để điều tra. Khôi phục bản sao trước nâng cấp vào database riêng cùng phiên bản ứng dụng tương ứng. Lượt kiểm tra và khóa đã thay đổi sau bản sao cần đối soát, bao gồm thu hồi lại các khóa mà bản sao có thể đưa về trạng thái còn hiệu lực. Chỉ thử `downgrade` ở database dùng một lần. Giữ volume phát triển khi dừng Compose để bảo toàn lịch sử.

Tham khảo tùy chọn và định dạng archive trong [PostgreSQL 17 pg_dump](https://www.postgresql.org/docs/17/app-pgdump.html) và [PostgreSQL 17 pg_restore](https://www.postgresql.org/docs/17/app-pgrestore.html).

## Khôi phục kết nối và đối soát

1. Giữ HOLD cục bộ khi mất kết nối hoặc khi kết quả chuyển động chưa rõ. Khi kết nối trở lại, đọc `GET /inspections/unfinished`, ghi HOLD đối soát trước khi tiến tiếp, rồi ghi sự kiện `BACKEND_RECOVERED` nếu có gián đoạn. Giữ mã lượt, mã theo dõi và mã thao tác gốc. T38–T39 kiểm chứng trình tự này bằng fixture ngoại tuyến. Brain của Phase 5B phải chốt HOLD cục bộ ngay khi khởi động, trước khi đọc lượt chưa kết thúc hoặc gửi lại quyền phân loại. Giữ HOLD nếu chưa thể ghi đối soát.
2. Đọc thông tin lượt kiểm tra, bằng chứng và sự kiện. Khi cần tìm kết quả đã commit, gửi lại đúng thao tác API cùng khóa và nội dung. Kiểm tra trạng thái hiệu lực hiện tại của quyền phân loại. Không phát lại chuyển động từ câu trả lời API.
3. Operator hoặc Admin dùng `/reconcile` với `revision` hiện tại. `RESUME` cần xác nhận quyền giám sát kiện, mẫu cân mới và bằng chứng Camera 2 mới khi áp dụng. Dùng `CONFIRM_PLACEMENT` khi có đủ bằng chứng vị trí đã quan sát và mã quyền liên quan. Dùng `ABORT` để kết thúc lượt không thể tiếp tục. Giữ nguyên lịch sử khi đối soát.

## Bàn giao Phase 4 và Phase 5B

- **Phase 4:** Chờ phê duyệt kiểm chứng phần cứng. Xác minh dây nối, bus, hành trình, tải, kẹp, băng tải, vị trí và quyền giám sát kiện, độ chính xác HX711, nguồn gốc bằng chứng camera và xác nhận đích. Đo hạn bằng chứng cân hai giây, watchdog, STOP và ngắt nguồn. Cần fuzzy warm-up thành công và Brain sẵn sàng trước ARM hoặc thu bằng chứng trực tiếp. Giữ staging tắt trong khi chưa commissioning.
- **Phase 5B:** Dùng API đã kiểm tra theo thứ tự tạo lượt, lấy mẫu, commit và xác nhận phép cân, kiểm tra tải cục bộ, đọc QR và đóng băng quy cách, lấy bằng chứng Camera 2, quyết định, kiểm tra hiệu lực quyền ngay trước khi phân loại, rồi xác nhận đích và lưu kết quả. Giữ các điểm vào mô phỏng hiện có. Backend có thể thu hồi quyền sau lần kiểm tra cuối, kể cả khi thiết bị đã nhận lệnh. Phase 5B cần thiết kế cầu nối bằng chứng với thiết bị, bảo toàn quyền STOP và watchdog, và đưa lượt có kết quả chưa rõ vào đối soát.
- **Trạng thái phát hành:** Phase 5A là nền tảng ngoại tuyến. Chưa có triển khai sản xuất hoặc xác nhận sẵn sàng in nhãn lâu dài. Kết quả kiểm chứng Camera 2 bằng fixture và bộ giả lập không xác lập năng lực phần cứng.
