# Bộ não AI cho nhân vật đồng hành AR

Server Python làm "bộ não" cho nhân vật AR: nhận câu người dùng nói từ ứng dụng Unity qua WebSocket, rồi trả về câu trả lời kèm hành động của nhân vật nếu cần. Đặc tả đầy đủ ở `docs/BAN_GIAO_VIEC_V3.pdf`, tiến độ ở `NHAT_KY.md`.

## Cấu trúc thư mục

| Thư mục, file | Nội dung |
|---|---|
| `bo_nao/` | Mã nguồn server (xem `bo_nao/README.md`); công cụ AI ở `bo_nao/tools/` |
| `config/` | Cấu hình: mô hình, tính cách nhân vật, nơi mặc định cho thời tiết (xem `config/README.md`) |
| `tests/` | Kiểm thử tự động và bộ 20 câu thử (xem `tests/README.md`) |
| `web/` | Trang thử trên trình duyệt (xem `web/README.md`) |
| `docs/` | Bản giao việc, báo cáo tiến độ (xem `docs/README.md`) |
| `contract.json`, `PROTOCOL.md` | Hợp đồng giao tiếp dùng chung với Unity |
| `NHAT_KY.md` | Nhật ký tiến độ và việc tiếp theo |
| `.env` (tự tạo từ `.env.example`) | Khóa API và bí mật, không lên git |

Các thư mục tạo ra khi chạy, **không lên git** (khi chuyển máy phải tự chép nếu muốn giữ):
- `data/`: ký ức dài hạn (`ky_uc.sqlite`), số lượt tra cứu đã dùng, file giọng đọc tạm (`giong/`, tự xóa sau 60 phút).
- `logs/`: `server.log`, `turns.jsonl` (mỗi lượt một dòng), báo cáo câu thử (`cau_thu/`).
- `nhac/`: file mp3 tự có và `danh_sach.yaml` (tên bài, giấy phép).
- `mo_hinh/`: mô hình nghe và giọng đọc, tải lại được bằng `uv run python -m bo_nao.giong tai`.

## Cài trên máy Windows mới

Làm trong **PowerShell** (bấm phím Windows, gõ `PowerShell`, Enter). Chép từng lệnh dưới đây, dán vào rồi bấm Enter.

1. Cài git (công cụ tải mã nguồn từ GitHub):

   ```powershell
   winget install --id Git.Git -e
   ```

2. Cài uv (công cụ quản lý Python; uv tự tải đúng Python 3.12, không cần cài Python riêng):

   ```powershell
   powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"
   ```

   Cài xong hai thứ trên thì **đóng PowerShell và mở lại**, để máy nhận lệnh `git` và `uv`.

3. Tải dự án về (thay `<địa chỉ kho GitHub>` bằng địa chỉ kho của bạn), rồi vào thư mục dự án:

   ```powershell
   git clone <địa chỉ kho GitHub> bo-nao-ar
   ```

   ```powershell
   cd bo-nao-ar
   ```

4. Cài thư viện (lần đầu mất vài phút):

   ```powershell
   uv sync
   ```

5. Tạo file bí mật từ file mẫu, rồi mở ra điền các khóa API (xem chú thích trong file):

   ```powershell
   copy .env.example .env
   ```

   ```powershell
   notepad .env
   ```

6. Tải mô hình nghe và giọng đọc (khoảng 1,2 GB, một lần; bỏ qua nếu không dùng giọng nói):

   ```powershell
   uv run python -m bo_nao.giong tai
   ```

7. Kiểm tra mọi thứ chạy đúng. Lệnh này phải kết thúc bằng dòng có chữ `passed` và không có chữ `failed`:

   ```powershell
   uv run pytest
   ```

8. Chạy server bằng lệnh ở mục "Chạy server" bên dưới. Lần đầu Windows sẽ hỏi có cho Python dùng mạng không: chọn **Allow** (cho phép) với mạng **Private** (mạng riêng), để điện thoại cùng Wi-Fi nối vào được.

**Những thứ không có trên GitHub.** Muốn giữ thì tự chép từ máy cũ sang đúng thư mục trong dự án:

- `.env`: các khóa API. Đừng gửi file này qua chat hay email; ở máy mới, mở `.env` và gõ lại các khóa.
- `data/`: ký ức của nhân vật (`ky_uc.sqlite`) và số lượt tra cứu đã dùng.
- `nhac/`: các file mp3 tự có, cùng `danh_sach.yaml`.
- `mo_hinh/`: không cần chép, chạy lại lệnh tải ở bước 6.

**Máy Windows có card NVIDIA** (ví dụ RTX 3050): phần nghe tự chạy bằng card, nhanh hơn CPU nhiều lần. `uv sync` tự cài thư viện cho card (khoảng 1,5 GB, chỉ trên Windows), lệnh tải mô hình ở bước 6 tự tải thêm mô hình nghe cho card (khoảng 1,6 GB). Cần driver NVIDIA: gõ `nvidia-smi` phải hiện tên card. Khi server chạy, nhật ký có dòng `Đã nạp mô hình nghe faster-whisper large-v3-turbo trên cuda` là đang dùng card; nếu thấy `Không dùng được bộ nghe trên card NVIDIA` thì server tự dùng CPU (chậm, khoảng 15 giây mỗi câu), đọc lý do ghi trong ngoặc ở dòng đó.

**Giọng đọc trên Windows** dùng bản nén của cùng giọng Thục Đoan (khoảng 166 MB, lệnh ở bước 6 tự tải) để đọc nhanh hơn. Nếu nghe giọng méo hoặc rè, mở `config/settings.yaml`, đổi `precision: auto` thành `precision: fp32` rồi chạy lại server. Máy Mac dùng bản thường.

**Không nói mà nhân vật vẫn trả lời, hoặc nói nhỏ mà không nghe được?** Trên máy có card NVIDIA, server chỉ nghe đoạn có tiếng người. Chỉnh `vad_threshold` trong `config/settings.yaml`: tăng (ví dụ 0.5) nếu còn bịa câu từ tiếng ồn, giảm (ví dụ 0.2) nếu hay bỏ sót người nói nhỏ. Câu bịa hay gặp thì thêm vào danh sách `hallucinations`, dấu `*` thay cho chữ bất kỳ.

**Câu trả lời theo mẫu:** khi đã lấy được thời tiết, hoặc đã bật, tắt nhạc, chỉnh âm lượng xong mà Gemini chậm hoặc lỗi, server tự nói câu có sẵn, ví dụ "Hà Nội bây giờ mưa phùn nhẹ, 16 độ C…" hay "Mình bật bài … cho bạn nghe nha", và chừa 6,5 giây để tạo giọng đọc. Những lượt đó có `"template": true` trong `logs/turns.jsonl`. Gemini chậm ngay từ lần gọi đầu thì vẫn báo lỗi.

**Giọng đọc chậm?** Tắt server rồi chạy `uv run python -m bo_nao.giong do` (khoảng 2 phút). Lệnh thử bản thường, bản nén với vài số luồng CPU và in dòng `NHANH NHẤT`; điền hai giá trị đó vào `precision` và `threads` của mục `vieneu` trong `config/settings.yaml`.

Máy không có card NVIDIA: phần nghe chạy bằng CPU, có thể chậm. Máy Mac dùng chip đồ họa của Mac, nhanh sẵn (khoảng 1 giây mỗi câu).

## Cài trên máy Mac hoặc Linux

1. Cài git, rồi cài uv:

   ```bash
   curl -LsSf https://astral.sh/uv/install.sh | sh
   ```

2. Trong thư mục dự án: chạy `uv sync`, rồi `cp .env.example .env` và điền khóa API vào `.env`.
3. Tải mô hình giọng nói: `uv run python -m bo_nao.giong tai`.

## Chạy server

```bash
uv run python -m bo_nao
```

Rồi mở trang thử ở `http://localhost:8000`. Tắt server: bấm `Ctrl+C` trong cửa sổ PowerShell (hoặc Terminal) đang chạy nó.

- Unity (hoặc điện thoại cùng mạng Wi-Fi) nối vào `ws://<địa chỉ máy>:8000/ws`. Xem địa chỉ máy: trên Windows chạy `ipconfig` và tìm dòng "IPv4 Address" của Wi-Fi; trên Mac chạy `ipconfig getifaddr en0`.
- Đổi cổng: điền `PORT=` trong `.env`.
- Log nằm ở `logs/server.log` (nhật ký chạy chung) và `logs/turns.jsonl` (mỗi lượt trò chuyện một dòng: câu nhận được, đầu ra thô của AI, những gì đã sửa, câu gửi đi, thời gian). Muốn không ghi nội dung trò chuyện: đặt `log_conversation: false` trong `config/settings.yaml`. Khóa API không bao giờ được ghi vào log.
- Cần khóa Gemini trong `.env` (`LLM_API_KEY=`). Tên mô hình và các thiết lập khác ở `config/settings.yaml`; tính cách nhân vật ở `config/persona.yaml`. Sửa xong thì tắt và chạy lại server.
- Mô hình dự phòng (`fallback_model` trong mục `llm` của `config/settings.yaml`, đang là `gemini-3.5-flash-lite`): khi mô hình chính hết lượt gọi (lỗi 429), Google quá tải (lỗi 503) hoặc sau 3 giây chưa trả lời (`switch_after_seconds`), server hỏi thêm mô hình dự phòng; ai trả lời trước thì dùng. Dự phòng thắng thì 5 phút tới server hỏi nó trước, và nếu nó hỏng hay chậm thì hỏi lại mô hình chính. Hỏi cả hai thì tốn thêm một lượt gọi. Khóa sai hay mất mạng thì không đổi. Để trống `fallback_model` thì tắt. Mỗi lượt dùng mô hình nào ghi ở trường `model` trong `logs/turns.jsonl`.
- Khuôn tin nhắn với Unity: xem `PROTOCOL.md` và `contract.json`.
- Thời tiết: nhân vật tự lấy từ Open-Meteo (miễn phí, không cần khóa). Nơi mặc định (khi hỏi mà không nói nơi nào) ở `config/location.yaml`, hiện là Thành phố Hồ Chí Minh. Kết quả được nhớ tạm 12 phút cho mỗi nơi.
- Tra cứu internet: nhân vật tự tra bằng Tavily khi cần tin mới (tin tức, giá cả, kết quả trận đấu…). Cần khóa Tavily: đăng ký miễn phí ở tavily.com (1.000 lượt mỗi tháng, không cần thẻ), dán khóa vào dòng `TAVILY_API_KEY=` trong `.env`. Số lượt đã dùng trong tháng ghi ở `data/search_usage.json`; hết lượt thì nhân vật nói thật là chưa tra được. Danh sách trang bị chặn và các giới hạn nằm ở mục `search` trong `config/settings.yaml`.
- Nhạc: chép file mp3 vào thư mục `nhac/` (đặt tên kiểu `Tên bài - Tác giả.mp3`). Muốn ghi thể loại, tâm trạng, giấy phép thì sửa `nhac/danh_sach.yaml`. Không tìm thấy bài trong `nhac/` thì nhân vật tìm trên Jamendo (cần `JAMENDO_CLIENT_ID=` trong `.env`, lấy ở devportal.jamendo.com). Điện thoại tải file nhạc qua `http://<địa chỉ máy>:8000/nhac/...`; trang thử tự phát nhạc, có nút "Hết bài" để giả lập Unity báo hết bài.
- Ký ức: khi kết nối đóng, nhân vật ghi lại tối đa 5 điều đáng nhớ về bạn (tên, sở thích, điều đã hẹn) vào `data/ky_uc.sqlite`, lần sau nói chuyện vẫn nhớ. Nói "quên chuyện đó đi" thì nhân vật xóa chuyện đó; nói "xóa hết những gì em nhớ" thì xóa sạch. Rớt mạng rồi nối lại trong 5 phút vẫn còn lịch sử trò chuyện. Xem danh sách ký ức đang lưu:

  ```bash
  uv run python -m bo_nao.ky_uc
  ```

- Nghe và nói bằng giọng (tùy chọn): tải mô hình một lần (khoảng 1,2 GB, lưu ở `mo_hinh/`, không lên git). Giọng đọc mặc định là VieNeu, giọng nữ "Thục Đoan"; đổi giọng hoặc đổi sang Piper ở mục `voice` trong `config/settings.yaml`:

  ```bash
  uv run python -m bo_nao.giong tai
  ```

  Rồi khởi động lại server. Trên trang thử: tích "🔊 Đọc thành tiếng", bấm "🎤 Nói", nói một câu, bấm "⏹ Dừng". Trang gửi giọng nói qua WebSocket giống hệt Unity (`audio_start`, khung âm thanh, `audio_end`), hiện chữ server nghe được (`transcript`), rồi phát giọng nhân vật từ `voice_url` trong câu trả lời và ghi độ trễ từ lúc bấm Dừng tới lúc nghe tiếng. Micro chỉ dùng được khi mở trang bằng `http://localhost:8000` (trình duyệt chặn micro ở địa chỉ mạng không có https). File giọng lưu ở `data/giong/`, tự xóa sau 60 phút. Chi tiết cho Unity: xem `PROTOCOL.md`.
- An toàn: lượt nào nhân vật đã tra internet thì server tự khóa mọi lệnh điều khiển (nhạc, âm lượng, thiết bị) trong lượt đó, để nội dung trên mạng không thể ra lệnh cho nhân vật.

## Nối từ xa khi hai bên không cùng Wi-Fi (Tailscale)

Dùng khi server ở một nơi, điện thoại và Unity ở nơi khác. **Tailscale** là ứng dụng tạo một mạng riêng, để các máy ở xa thấy nhau như đang cùng Wi-Fi. Server không phải sửa gì: địa chỉ giọng đọc và nhạc tự theo địa chỉ mà điện thoại đang nối vào.

**Không mở cổng 8000 trên modem để đưa server ra internet.** Server chưa có mật khẩu, người lạ vào được sẽ dùng hết lượt gọi AI và xem được ký ức của nhân vật.

**Bên giữ server (Windows):**

1. Tải Tailscale ở trang `tailscale.com`, mục Download. Cài xong thì bấm biểu tượng Tailscale ở góc dưới bên phải màn hình và đăng nhập.
2. Chạy server như mục trên. Windows hỏi về tường lửa thì chọn **Allow**.
3. Xem địa chỉ của máy trong mạng Tailscale (dạng `100.x.x.x`):

   ```powershell
   tailscale ip -4
   ```

4. Thử trước một mình: cài Tailscale trên điện thoại, đăng nhập cùng tài khoản, **tắt Wi-Fi để dùng 4G**, mở trình duyệt vào `http://<địa chỉ 100.x.x.x>:8000` rồi gõ một câu. Đúng khi nhân vật trả lời và có tiếng. (Nút "🎤 Nói" không dùng được từ điện thoại vì trình duyệt chặn micro; ứng dụng Unity không bị vậy.)
5. Chia sẻ máy cho người kia: vào trang quản lý của Tailscale, mục **Machines**, tìm máy chạy server, mở menu của máy đó, chọn **Share**. Gửi lời mời qua email, hoặc chép link mời gửi riêng cho người đó. Giữ link này như mật khẩu. Người nhận chỉ thấy đúng máy này.

**Bên dùng Unity:**

1. Cài Tailscale và đăng nhập bằng tài khoản của mình, trên **điện thoại thử** và trên **máy tính** nếu chạy thử ngay trong Unity.
2. Mở lời mời và đồng ý nhận máy.
3. Xem địa chỉ của máy server trong ứng dụng Tailscale của mình. Thường trùng với địa chỉ ở bước 3 bên trên, nhưng có thể khác.
4. Mở trình duyệt trên điện thoại vào `http://<địa chỉ đó>:8000`. Thấy trang thử thì mới nối Unity vào `ws://<địa chỉ đó>:8000/ws`.
5. Trong Unity, cho phép kết nối `http` và `ws` không mã hóa (Player Settings, mục "Allow downloads over HTTP"), vì Unity và Android có thể chặn mặc định.

**Không nối được thì kiểm tra lần lượt:** server đang chạy; Tailscale trên cả hai máy đang bật; máy server không ngủ (cắm sạc, tắt chế độ ngủ); tường lửa Windows cho phép Python hoặc cổng 8000.

**Lưu ý:** độ trễ có thêm thời gian đi qua internet. Nhân vật chỉ có một bộ nhớ chung, nên điều hai người kể sẽ lẫn vào nhau.

## Trò chuyện bằng dòng lệnh (không cần Unity)

Server đang chạy ở một cửa sổ, mở thêm một cửa sổ khác trong thư mục dự án rồi chạy:

```bash
uv run python -m bo_nao.chat_cli
```

Gõ câu rồi Enter. Mỗi câu trả lời in ra lời nhân vật, hành động (`action`, hoặc "giữ nguyên"), các lệnh gửi cho Unity (`commands`), đường dẫn giọng đọc nếu có, và thời gian trả lời. Công cụ nối vào server qua WebSocket y như Unity, nên thấy đúng những gì Unity sẽ nhận. Hợp để chỉnh tính cách: sửa `config/persona.yaml`, khởi động lại server, hỏi lại.

- Lệnh trong lúc trò chuyện: `/het-nhac` (báo nhạc đã hết, như Unity), `/ping`, `/thoat` (hoặc `Ctrl+C`).
- Hỏi sẵn vài câu rồi thoát: `uv run python -m bo_nao.chat_cli --cau "Chào bạn" --cau "Kể chuyện cười đi"`.
- Nối tới server ở máy khác: thêm `--url ws://<địa chỉ máy>:8000/ws`. Xem nguyên tin JSON: thêm `--json`.
- Lưu ý: đây là trò chuyện thật, nên khi thoát nhân vật có thể ghi ký ức (ví dụ tên giả bạn gõ thử). Xem bằng `uv run python -m bo_nao.ky_uc`; muốn bỏ thì nói với nhân vật "quên chuyện đó đi".

## Chạy kiểm thử

```bash
uv run pytest
```

## Chạy bộ 20 câu thử qua Gemini thật

Dùng sau mỗi lần sửa `config/persona.yaml`, để xem giọng nhân vật còn nhất quán không. Câu thử nằm ở `tests/cau_thu_20.txt`.

```bash
uv run python -m bo_nao.cau_thu
```

Mất khoảng 2 phút (nghỉ 4 giây giữa các câu để không vượt giới hạn gói miễn phí). Báo cáo ghi vào `logs/cau_thu/`, tên file có ngày giờ và tên mô hình. Thử mô hình khác: thêm `--model ten-mo-hinh`. So nhiều mô hình một lần (mỗi mô hình một báo cáo, thêm file `so_sanh_….md` có bảng số liệu và câu trả lời đặt cạnh nhau):

```bash
uv run python -m bo_nao.cau_thu --model gemini-3.1-flash-lite --model gemini-3.5-flash-lite --cho 6
```

Khi chạy bộ câu thử, mô hình dự phòng bị tắt để đo đúng mô hình đang thử. Gói miễn phí: `gemini-3.8-flash` chỉ được 20 lần mỗi ngày, không đủ chạy hết 20 câu.

Báo cáo ghi: số câu trả lời được, tỷ lệ JSON đúng ngay lần đầu, thời gian trung vị, token và chi phí ước tính. Giá mỗi mô hình và mức suy nghĩ riêng (cho mô hình không nhận "minimal") nằm ở mục `cau_thu` trong `config/settings.yaml`.
