# Bộ não AI cho nhân vật đồng hành AR: tài liệu triển khai

Tài liệu mô tả toàn bộ phần server ("bộ não") của dự án: làm gì, làm thế nào, dùng công nghệ gì, kiểm thử ra sao và còn gì phải làm. Dùng để báo cáo và làm nội dung slide thuyết trình (gợi ý dàn slide ở mục 16).

- Cập nhật: 19/12/2026.
- Kho mã: `Meobel123/bo-nao-ar`, nhánh `main`.
- Tài liệu gốc của dự án: bản giao việc `docs/BAN_GIAO_VIEC_V2.pdf`, hợp đồng giao tiếp `PROTOCOL.md` và `contract.json` (bản 0.3.0), nhật ký `NHAT_KY.md`.
- Tên nhân vật: server đang tạm gọi là **"Mây"** (`config/persona.yaml`), bản thiết kế giao diện gọi là **"Yori"**. Hai bên cần chốt một tên.

---

## 1. Tóm tắt

**Bài toán.** Một nhân vật hoạt hình 3D đứng trong căn phòng thật qua camera điện thoại (thực tế tăng cường, AR). Người dùng nói chuyện với nhân vật bằng giọng nói hoặc gõ chữ. Nhân vật trả lời bằng giọng nói, có nét mặt, động tác, và làm được vài việc: xem thời tiết, tra cứu trên mạng, bật nhạc rồi nhảy theo, nhớ chuyện cũ về người dùng.

**Chia việc.**
- **Ứng dụng Unity trên Android** (chủ dự án làm): camera, đặt nhân vật lên mặt sàn, dựng hình, chạy animation, thu âm, phát giọng và nhạc, giao diện.
- **Server Python** (phần trong tài liệu này): nghe giọng nói, suy nghĩ bằng mô hình ngôn ngữ lớn (LLM), gọi công cụ, kiểm tra câu trả lời, đọc thành giọng, ghi nhớ.
- Hai bên nói chuyện qua **WebSocket** theo một **hợp đồng giao tiếp** cố định. Unity không cần biết server dùng AI nào, server không cần biết Unity vẽ ra sao.

**Kết quả chính.**

| Hạng mục | Kết quả |
|---|---|
| Ghép với Unity | **Đã nối thông** với ứng dụng Unity của chủ dự án (19/12/2026) |
| Lộ trình 9 mốc của bản giao việc V2 | 7 mốc có code xong; mốc 2 chờ chủ dự án duyệt mô hình; mốc 8 (nhà thông minh) tạm hoãn |
| Mã nguồn | khoảng 5.200 dòng Python trong `bo_nao/`, 4.700 dòng test |
| Kiểm thử tự động | **543 test, qua hết**, chạy bằng một lệnh trong khoảng 18 giây, không tốn tiền API |
| Hệ máy chạy được | Windows có card NVIDIA (máy chạy chính) và Mac chip Apple |
| Tốc độ (đo trên trang thử) | nghe giọng 0,6 đến 1,3 giây; đọc giọng 0,5 đến 1,7 giây; cả lượt nói 3,6 đến 13,3 giây tùy độ nhanh của Gemini |
| Quyền riêng tư | nghe và đọc giọng chạy ngay trên máy chủ, giọng người dùng không gửi ra internet |
| Thiết kế giao diện app | 21 màn hình mobile trong Figma, khớp với mọi trạng thái server gửi |

---

## 2. Kiến trúc tổng thể

### 2.1 Các khối

```
 ┌───────────────── Điện thoại Android (Unity) ─────────────────┐
 │ Camera AR · Nhân vật 3D · Micro · Loa · Giao diện            │
 └───────────────▲────────────────────────────┬─────────────────┘
                 │ WebSocket ws://<máy chủ>:8000/ws (JSON + âm thanh)
                 │ HTTP: tải file giọng /giong/…, nhạc /nhac/…
 ┌───────────────┴────────────────────────────▼─────────────────┐
 │                 SERVER "BỘ NÃO" (Python, FastAPI)             │
 │                                                               │
 │  Cổng vào WebSocket (app.py) ── hàng chờ lượt (turn_queue.py) │
 │        │                                                      │
 │  Nghe: whisper (giong.py) ──► Bộ não (brain.py)               │
 │                                 │  lời nhắc 5 phần (prompt.py)│
 │                                 │  gọi LLM (llm.py) ──────────┼──► Google Gemini
 │                                 │  công cụ (tools/) ──────────┼──► Open-Meteo, Tavily, Jamendo
 │                                 ▼                             │
 │                     Cổng kiểm tra 6 bước (gate.py)            │
 │                                 ▼                             │
 │  Đọc giọng: VieNeu (giong.py) ──► reply + voice_url           │
 │                                                               │
 │  Bộ nhớ ngắn hạn (memory.py) · Ký ức dài hạn SQLite (ky_uc.py)│
 │  Trạng thái nhân vật (state.py) · Nhật ký lượt (log.py)       │
 └───────────────────────────────────────────────────────────────┘
```

### 2.2 Một lượt nói, từ đầu tới cuối

```
Unity                               Server
  │ audio_start {id, pcm16, 16 kHz}   │
  │ ─ khung âm thanh nhị phân ─────►  │  nối các khung lại
  │ audio_end {id}                    │
  │ ◄──────── status: thinking ────── │  ngay lập tức (luật 1 giây)
  │                                   │  whisper đổi âm thanh thành chữ
  │ ◄──────── transcript {text} ───── │  Unity hiện câu vừa nghe
  │                                   │  ghép lời nhắc, hỏi Gemini
  │ ◄──── status: checking_weather ── │  (nếu cần công cụ)
  │                                   │  gọi Open-Meteo, hỏi Gemini lần 2
  │                                   │  cổng kiểm tra 6 bước
  │                                   │  VieNeu đọc câu thành file wav
  │ ◄──────── reply {text, emotion,   │
  │            action, commands,      │
  │            voice_url} ─────────── │
  │ GET voice_url ──────────────────► │  tải file giọng, phát, cho nhân vật diễn
```

Lượt gõ chữ đi y như vậy, chỉ bỏ phần âm thanh và `transcript`: Unity gửi `user_text`, server trả `status` rồi `reply`.

### 2.3 Nguyên tắc thiết kế

1. **Hợp đồng là luật.** Mọi tin gửi xuống Unity đều dựng bằng khuôn trong `bo_nao/contract.py`, đọc danh sách cảm xúc, hành động, lệnh, mã lỗi từ `contract.json`. Server không thể gửi một giá trị lạ.
2. **Không tin đầu ra của AI.** Mọi câu trả lời của Gemini đều qua cổng kiểm tra 6 bước rồi mới tới Unity.
3. **Không để nhân vật im lặng.** Lỗi gì cũng có câu nói kèm theo; hết 15 giây chưa xong thì gửi lỗi `llm_timeout` có câu xin lỗi.
4. **Lệnh chỉ đến từ công cụ.** Lệnh phát nhạc, tắt nhạc, chỉnh âm lượng do code tạo, không do AI tự viết.
5. **Cấu hình nằm ngoài code.** Tính cách, nơi mặc định, mô hình, thời gian chờ… đều nằm trong `config/` và `contract.json`; bí mật nằm trong `.env`.
6. **Thêm công cụ không sửa lõi.** Đặt file mới vào `bo_nao/tools/` là server tự nhận.

---

## 3. Công nghệ sử dụng

| Phần | Công nghệ | Vì sao chọn | Giấy phép, chi phí |
|---|---|---|---|
| Ngôn ngữ | Python 3.12, quản lý bằng **uv** | thư viện AI và giọng nói phong phú; uv cài nhanh, khóa phiên bản thư viện bằng `uv.lock` để máy nào cũng giống nhau | miễn phí |
| Server web | **FastAPI** + **uvicorn** | hỗ trợ WebSocket và lập trình bất đồng bộ (làm nhiều việc cùng lúc mà không chặn nhau) | MIT, BSD |
| Kiểm tra khuôn dữ liệu | **pydantic** | kiểm từng trường của tin JSON, chặn giá trị ngoài hợp đồng | MIT |
| Gọi API bên ngoài | **httpx** | gọi HTTP bất đồng bộ, đặt được thời gian chờ | BSD |
| Mô hình ngôn ngữ | **Google Gemini**: `gemini-3.1-flash-lite` (chính), `gemini-3.5-flash-lite` (dự phòng) | nhanh, rẻ, hỗ trợ đầu ra có cấu trúc và gọi công cụ; có gói miễn phí | gói miễn phí: mỗi mô hình 15 lần/phút, 500 lần/ngày; gói trả phí ước khoảng 1 đô la/tháng với 50 lượt/ngày |
| Nghe giọng (Mac) | **whisper.cpp** (`pywhispercpp`), mô hình large-v3-turbo bản nén q5_0, khoảng 550 MB | chạy ngay trên máy, dùng chip đồ họa của Mac | MIT |
| Nghe giọng (Windows) | **faster-whisper** trên card NVIDIA (CUDA, float16), cùng mô hình large-v3-turbo | trên CPU laptop mất 15 đến 25 giây mỗi câu; trên card RTX 3050 còn 0,6 đến 0,9 giây | MIT |
| Đọc giọng | **VieNeu-TTS v3 Turbo** (thư viện `vieneu`, chạy ONNX trên CPU), giọng nữ "Thục Đoan", 48 kHz | giọng tiếng Việt tự nhiên; bản nén int8 trên Windows nhanh hơn | Apache-2.0; nguồn dữ liệu huấn luyện chưa rõ (nên hỏi tác giả nếu bán sản phẩm) |
| Đọc giọng dự phòng | Piper (`piper-tts`), giọng vi_VN vais1000 | rất nhanh (0,2 giây mỗi câu), giọng kém tự nhiên hơn; hiện không dùng | thư viện GPL, giọng CC BY 4.0 |
| Thời tiết | **Open-Meteo** (dự báo + tìm địa điểm) | miễn phí, không cần khóa | CC BY 4.0, phi thương mại, 10.000 lần/ngày; phải ghi công |
| Tra internet | **Tavily Search API** | trả sẵn đoạn trích gọn cho AI | gói miễn phí 1.000 lần/tháng |
| Nhạc | file mp3 trên máy chủ (thư mục `nhac/`) + **Jamendo API** | Jamendo là kho nhạc Creative Commons hợp pháp | tùy bài; nhiều bài "NC" (phi thương mại) |
| Đọc thẻ mp3 | **mutagen** | lấy tên bài, nghệ sĩ, thể loại | GPL |
| Bộ nhớ dài hạn | **SQLite** (có sẵn trong Python) | một file, không cần cài máy chủ dữ liệu | miễn phí |
| Cấu hình | **YAML** (`pyyaml`), `.env` (`python-dotenv`) | dễ đọc, dễ sửa không cần lập trình | MIT, BSD |
| Kiểm thử | **pytest** | chuẩn của Python | MIT |
| Nối từ xa | **Tailscale** | tạo mạng riêng giữa máy chủ và điện thoại ở hai nơi, không phải mở cổng ra internet | gói cá nhân miễn phí |
| Thiết kế giao diện | **Figma** | file thiết kế chung với chủ dự án | |

---

## 4. Hợp đồng giao tiếp với Unity (bản 0.3.0)

Chi tiết đầy đủ ở `PROTOCOL.md`; danh sách giá trị hợp lệ ở `contract.json`, file dùng chung của hai bên. Mỗi lần đổi hợp đồng thì tăng số phiên bản và báo bên kia.

### 4.1 Tin Unity gửi lên

| Tin | Ý nghĩa |
|---|---|
| `user_text {id, text}` | người dùng gõ một câu |
| `audio_start {id, format, sample_rate, channels}` | bắt đầu một câu nói; sau đó là các khung âm thanh nhị phân PCM 16 bit |
| `audio_end {id}` | hết câu nói |
| `interrupt {id}` | người dùng nói chen: hủy lượt `id` |
| `music_ended` | bài nhạc phát hết |
| `ping` | kiểm tra kết nối (server chỉ ghi log) |

### 4.2 Tin server gửi xuống

| Tin | Ý nghĩa |
|---|---|
| `status {id, state}` | đang làm gì: `thinking`, `checking_weather`, `searching`, `controlling_device` |
| `transcript {id, text}` | chữ server nghe được; rỗng là không nghe rõ |
| `reply {id, text, emotion, action, commands, voice_url?}` | câu trả lời: chữ, nét mặt, động tác, lệnh phụ, file giọng đọc |
| `error {id, code, text}` | lỗi, luôn kèm câu nhân vật đọc được |

### 4.3 Danh sách giá trị

- **Cảm xúc (6):** neutral, happy, sad, angry, surprised, shy.
- **Hành động (9):** idle; think, laugh, sad (diễn một lần); sit (giữ nguyên); dance_graceful, dance_rumba, dance_passion, hiphop (lặp). Hành động giữ nguyên và lặp kéo dài tới khi server gửi `idle`.
- **Lệnh (3):** `play_music` (title, artist, url, license), `stop_music`, `set_volume` (level 0 đến 1).
- **Mã lỗi (4):** `llm_timeout` (quá 15 giây), `rate_limited` (hết hạn mức), `offline` (máy chủ mất mạng), `bad_output` (AI trả sai khuôn hai lần).

### 4.4 Quy tắc thời gian và giới hạn

- Gửi `status` trong **1 giây** sau khi nhận câu; quá **15 giây** chưa có câu trả lời thì gửi `error`.
- Câu trả lời ngắn, **không quá khoảng 200 ký tự**, vì còn phải đọc thành tiếng và hiện phụ đề.
- Server nghe tối đa **30 giây** đầu của mỗi câu nói.
- File giọng giữ trên server **60 phút**; rớt mạng rồi nối lại trong **5 phút** thì giữ nguyên cuộc trò chuyện.

### 4.5 Lịch sử phiên bản

| Bản | Ngày | Thay đổi |
|---|---|---|
| bản đầu | 13/12/2026 | phần chữ theo bản giao việc đầu |
| 0.2.0 | 13/12/2026 | thêm mã lỗi `bad_output` |
| 0.3.0 | 14/12/2026 | thêm giọng nói theo V2: `audio_start`, `audio_end`, `transcript`, `voice_url` |

---

## 5. Lõi hệ thống

### 5.1 Cổng vào WebSocket và phiên làm việc (`app.py`, `turn_queue.py`)

**Làm gì.** Nhận tin từ Unity, chia việc, gửi trả lời; phục vụ file giọng và file nhạc qua HTTP.

**Cách làm.**
- Mỗi kết nối có một **phiên** gồm: bộ nhớ ngắn hạn, trạng thái nhân vật (đang đứng, ngồi hay nhảy; nhạc gì, âm lượng bao nhiêu) và một **hàng chờ lượt**.
- **Hàng chờ:** vòng nhận tin chỉ xếp việc vào hàng; một "người làm" chạy lần lượt từng câu, câu trước trả lời xong mới tới câu sau. Nhờ tách ra như vậy, server vẫn đọc được tin `interrupt` trong lúc đang xử lý một câu.
- **Nối lại:** khi mất kết nối, phiên được giữ 300 giây. Máy cùng địa chỉ IP nối lại trong thời gian đó thì dùng lại phiên cũ. Hợp đồng chưa có mã phiên riêng nên tạm nhận theo IP; đã hỏi chủ dự án có thêm `session_id` không.
- **Tin sai khuôn** (không phải JSON, loại tin lạ, thiếu trường): bỏ qua, ghi log, **không ngắt kết nối**.
- **Phục vụ file:** `/giong/<tên>.wav` chỉ trả file do server tạo, còn hạn, tên đúng mẫu; `/nhac/<tên>.mp3` chỉ trả file mp3 trong thư mục `nhac/`, không đi ra ngoài thư mục.
- **Địa chỉ trong `voice_url` và `url` nhạc:** server tự lấy địa chỉ mạng mà điện thoại đang nối vào (không bao giờ là `localhost`), nên dùng được cả trong Wi-Fi nhà lẫn qua Tailscale.

### 5.2 Bộ não: một lượt suy nghĩ (`brain.py`, `prompt.py`)

**Lời nhắc hệ thống** (đoạn hướng dẫn gửi kèm mỗi lần hỏi AI) ghép theo đúng thứ tự 5 phần của bản giao việc:

1. **Tính cách** từ `config/persona.yaml`: tên, cách xưng hô, giọng điệu, sở thích, 9 quy tắc và 10 câu ví dụ.
2. **Cảm xúc và hành động hợp lệ** từ `contract.json`.
3. **Ngày giờ hiện tại** theo múi giờ Việt Nam.
4. **Ký ức liên quan** về người dùng (mục 6.2).
5. **Công cụ được gọi** và quy tắc dùng.

Sau cùng là tóm tắt phần đầu cuộc trò chuyện, nếu cuộc trò chuyện đã dài.

**Các bước của một lượt.**
1. Chỉ đưa cho AI những công cụ dính tới câu này, dựa vào từ khóa (ví dụ câu chào thì không đưa công cụ thời tiết). Mô hình nhỏ hay gọi công cụ thừa, nên lọc trước giúp nhanh và đúng hơn.
2. **Lấy sẵn dữ liệu:** câu có vẻ hỏi thời tiết thì server lấy thời tiết ngay trong lúc chờ AI quyết định.
3. Hỏi Gemini với **đầu ra có cấu trúc**: buộc AI trả đúng một đối tượng JSON gồm `text`, `emotion`, `action`.
4. AI muốn gọi công cụ thì server gửi `status` tương ứng, chạy công cụ, đưa kết quả lại cho AI rồi hỏi tiếp. Tối đa 3 vòng công cụ mỗi lượt; sau 6 giây thì không cho gọi thêm.
5. Đầu ra đi qua **cổng kiểm tra 6 bước** (mục 5.3). JSON hỏng thì hỏi lại một lần, kèm thông báo lỗi cho AI; hỏng lần hai thì báo `bad_output`.
6. Gắn lệnh do công cụ tạo vào câu trả lời; lệnh AI tự viết bị bỏ.
7. Lưu lượt vào bộ nhớ ngắn hạn, cập nhật trạng thái nhân vật, ghi nhật ký.

### 5.3 Cổng kiểm tra 6 bước (`gate.py`)

Mọi đầu ra của AI đều đi qua đây trước khi tới Unity:

| Bước | Việc | Gặp lỗi thì |
|---|---|---|
| 1 | Đọc đầu ra thành JSON | hỏng: hỏi lại AI |
| 2 | Kiểm tra đủ trường `text`, `emotion`, `action`, đúng kiểu | thiếu `text`: hỏi lại |
| 3 | Cảm xúc, hành động ngoài danh sách | đổi thành `neutral`, `idle`, ghi cảnh báo |
| 4 | Làm sạch chữ: bỏ emoji, ký hiệu định dạng, địa chỉ web; đổi "31°C" thành "31 độ C", "60%" thành "60 phần trăm"; cắt ở cuối câu nếu quá dài | rỗng: hỏi lại |
| 5 | Kiểm từng lệnh: có trong bảng lệnh, đủ trường, giá trị trong khoảng | bỏ lệnh sai |
| 6 | Quy tắc nghiệp vụ: chỉ nhảy khi có nhạc hoặc được yêu cầu; đang ngồi hay đang nhảy thì quyết định có gửi `idle` hay không theo trạng thái đã nhớ | sửa hành động |

Mỗi lần sửa đều được ghi vào nhật ký lượt (`fixes`), để biết AI hay sai chỗ nào.

### 5.4 Gọi AI qua lớp `LLMClient`, hai mô hình cứu nhau (`llm.py`)

- **Lớp `LLMClient`:** mọi lời gọi AI đi qua một lớp chung. Đổi mô hình chỉ cần sửa `config/settings.yaml`; đổi nhà cung cấp thì viết thêm một lớp con. Hiện có `GeminiClient`.
- **Thiết lập Gemini:** mức suy nghĩ `minimal` (nhanh và rẻ nhất), tối đa 512 token đầu ra, mỗi lần gọi chờ tối đa 12 giây, lỗi 429 (gọi quá nhanh) thì chờ rồi thử lại tối đa 2 lần.
- **Hai mô hình** (lớp `FallbackLLMClient`, làm thêm ngoài bản giao việc vì Gemini hay quá tải buổi tối):
  - mô hình chính báo hết lượt (429) hoặc quá tải (5xx) thì hỏi ngay mô hình kia;
  - sau **3 giây** mô hình chính chưa trả lời thì hỏi thêm mô hình kia mà không bỏ mô hình đầu; ai xong trước thì dùng, cái còn lại bị hủy;
  - mô hình dự phòng thắng thì **5 phút** tới hỏi nó trước;
  - khóa sai hay mất mạng thì không đổi, vì đổi cũng không sửa được.
- **Giới hạn:** cả hai mô hình đều của Google, nên khi Google quá tải thì có lúc hỏng cả hai. Đã đề xuất thêm nhà cung cấp thứ hai.

### 5.5 Câu trả lời theo mẫu (làm thêm)

Câu hỏi cần công cụ phải gọi Gemini ít nhất hai lần nên dễ quá giờ. Nếu công cụ đã có kết quả mà còn **4 giây** là hết lượt, server không chờ Gemini nữa mà tự ghép câu từ số liệu thật, ví dụ "Hà Nội bây giờ mưa phùn nhẹ, 16 độ C…". Áp dụng cho thời tiết, bật nhạc, tắt nhạc, chỉnh âm lượng. Câu mẫu chỉ ghép dữ liệu có sẵn, không đoán thêm. Unity vẫn nhận một `reply` bình thường, có cả giọng đọc.

### 5.6 Trạng thái nhân vật (`state.py`)

Hành động "giữ nguyên" (ngồi) và "lặp" (nhảy) kéo dài tới khi có `idle`, nên server phải nhớ nhân vật đang ở tư thế nào, đang phát bài gì, âm lượng bao nhiêu. Trạng thái này được đưa vào lời nhắc, để AI không bảo nhân vật nhảy khi không có nhạc, và biết cần gửi `idle` khi người dùng bảo đứng dậy.

---

## 6. Trí nhớ

### 6.1 Bộ nhớ ngắn hạn (`memory.py`)

- Giữ các lượt hỏi đáp của kết nối hiện tại, tối đa **20 lượt**.
- Quá 20 lượt thì nhờ AI **tóm tắt phần cũ** thành vài câu, chỉ giữ nguyên 10 lượt mới nhất. Nhân vật vẫn nhớ đại ý đầu cuộc trò chuyện mà lời nhắc không dài ra mãi.

### 6.2 Ký ức dài hạn (`ky_uc.py`, SQLite)

- **Ghi:** khi kết nối đóng, server nhờ AI rút **tối đa 5 điều đáng nhớ** từ cuộc trò chuyện (tên, sở thích, điều đã hẹn…), bỏ điều trùng hoặc gần trùng, lưu vào `data/ky_uc.sqlite`.
- **Dùng:** mỗi lượt, có từ 12 ký ức trở xuống thì đưa hết vào lời nhắc; nhiều hơn thì lọc theo từ khóa của câu đang nói (và câu ngay trước), lấy tối đa 8, luôn kèm tên người dùng.
- **Giới hạn:** giữ tối đa 200 ký ức; quá thì bỏ cái cũ nhất, trừ tên.
- **Quên:**
  - "Quên chuyện đó đi": AI gọi công cụ `forget_memory`, xóa thật ký ức liên quan. Nếu AI quên gọi, code tự quên chuyện ở câu ngay trước.
  - "Xóa hết những gì em nhớ": code nhận ra bằng từ khóa (có chặn câu phủ định như "đừng quên"), xóa sạch ký ức và lịch sử phiên **trước khi** hỏi AI, rồi để AI xác nhận.
  - Chuyện đã bảo quên không bị rút lại thành ký ức lúc cuối phiên.
- **Xem ký ức đang lưu:** `uv run python -m bo_nao.ky_uc`.

---

## 7. Các công cụ của nhân vật

Server tự tìm công cụ trong `bo_nao/tools/` (`registry.py`). Mỗi công cụ khai báo: tên, mô tả cho AI, tham số, từ khóa kích hoạt, trạng thái gửi Unity, có phải công cụ điều khiển hay không. Lúc khởi động, server kiểm tra trạng thái và lệnh của công cụ phải có trong hợp đồng. Công cụ không bao giờ ném lỗi ra ngoài: lỗi thì trả về một ghi chú để AI nói thật với người dùng.

### 7.1 Thời tiết (`tools/weather.py`)

- **Nguồn:** Open-Meteo, gồm dịch vụ tìm địa điểm (tên nơi ra tọa độ) và dịch vụ dự báo.
- **Nơi mặc định:** Thành phố Hồ Chí Minh (`config/location.yaml`), hiểu cả "Sài Gòn", "TP HCM", "ở đây", "nhà mình"…
- **Cách làm:**
  - đoán tên nơi viết hoa trong câu ("thời tiết ở Đà Lạt") để lấy sẵn dữ liệu trong lúc chờ AI;
  - đổi mã thời tiết WMO thành chữ tiếng Việt;
  - chỉ đưa AI bản tóm tắt nhỏ, số đã viết thành chữ đọc được: tên nơi, trời, nhiệt độ, cảm giác như, khả năng mưa, cao nhất, thấp nhất từng ngày.
- **Ổn định:** lưu tạm 12 phút mỗi nơi; mỗi lần gọi chờ tối đa 5 giây, lỗi thì thử lại một lần, tổng không quá 9 giây.
- **Không bịa:** không tìm thấy nơi hay lỗi mạng thì AI nói thật là không xem được.
- **Ghi công:** giấy phép CC BY 4.0 bắt buộc ứng dụng hiện "Weather data by Open-Meteo.com" và "Location data based on GeoNames". Thiết kế đã đặt dòng này ở màn Cài đặt.

### 7.2 Tra internet (`tools/search.py`)

- **Nguồn:** Tavily, lấy 3 kết quả mỗi lần tra.
- **Gọn:** chỉ giữ tiêu đề, tên nguồn, địa chỉ, đoạn trích; đoạn trích tối đa 300 ký tự, tổng tối đa 1.500 ký tự. Bỏ ký tự điều khiển và ký tự ẩn.
- **Giới hạn:** tối đa 2 lần tra mỗi câu hỏi, trong khoảng 12 giây; lưu tạm 10 phút; đếm số lượt đã dùng mỗi tháng (gói miễn phí 1.000 lượt), gần hết thì cảnh báo.
- **Chặn tên miền:** danh sách trang người lớn, cá cược, diễn đàn độc hại trong `config/settings.yaml`, chặn cả tên miền con.
- **An toàn:** nội dung lấy từ internet có thể chứa câu "ra lệnh" cho AI (kiểu tấn công gọi là *chèn lời nhắc*). Vì vậy lượt nào đã tra internet thì code **khóa mọi công cụ điều khiển** (nhạc, sau này là đèn, quạt) và xóa mọi lệnh trong câu trả lời. Khóa được áp **trước khi** chạy bất cứ công cụ nào trong vòng đó, kể cả khi AI gọi "tra cứu" và "bật nhạc" cùng lúc.

### 7.3 Phát nhạc (`tools/music.py`)

- **Ba công cụ:** `play_music`, `stop_music`, `set_volume`; điện thoại phát nhạc, server chỉ chọn bài và gửi lệnh.
- **Tìm bài:**
  - tìm trong thư mục `nhac/` trước (file mp3 tự có, thông tin ở `nhac/danh_sach.yaml` hoặc thẻ trong file);
  - không thấy thì tìm trên Jamendo;
  - hiểu từ tâm trạng tiếng Việt ("nhẹ nhàng", "sôi động", "buồn"…) và đổi sang thẻ tiếng Anh của Jamendo.
- **Điệu nhảy theo thể loại:** hip hop, rap → `hiphop`; latin, salsa → `dance_rumba`; rock, EDM → `dance_passion`; cổ điển, ballad, jazz → `dance_graceful`; không biết thì chọn ngẫu nhiên.
- **Giấy phép:** trường `license` đọc từ dữ liệu từng bài, ví dụ "CC BY-NC-SA 3.0", không mặc định cả kho là dùng tự do.
- **Hết bài:** Unity gửi `music_ended`; nếu nhân vật đang nhảy, server tự gửi một `reply` với `id` dạng `server-1` kèm `action: idle` và câu "Hết bài rồi nè. Bạn muốn nghe thêm bài nữa không?".
- **Không tìm thấy bài** thì nhân vật nói thật, không bịa tên bài.

### 7.4 Chỗ cắm sẵn cho nhà thông minh (mốc 8, tạm hoãn)

Muốn điều khiển đèn, quạt qua Home Assistant chỉ cần thêm một file công cụ `control_device`. Trạng thái `controlling_device` đã có trong hợp đồng, công cụ tự bị khóa sau khi tra internet, không phải sửa lõi. Tên biến `HA_URL`, `HA_TOKEN` đã có trong `.env.example`. Yêu cầu an toàn khi làm: kiểm tra giá trị trước khi gửi, nhiều thiết bị khớp thì hỏi lại, không đưa bếp, máy sưởi, khóa, cổng vào danh sách.

---

## 8. Giọng nói

### 8.1 Nghe: giọng nói thành chữ (`giong.py`)

- **Nhận âm thanh:** Unity gửi PCM 16 bit, 16 kHz, mono. Server tự đổi nếu tần số khác (8 đến 48 kHz) hoặc âm thanh 2 kênh. Chỉ nghe 30 giây đầu.
- **Bộ nghe tự chọn theo máy:**
  - máy Windows có card NVIDIA: **faster-whisper** trên card;
  - máy Mac: **whisper.cpp**, dùng chip đồ họa của Mac;
  - nạp bộ chính không được (thiếu thư viện card, thiếu mô hình) thì tự dùng bộ dự phòng.
- **Chống bịa chữ từ tiếng ồn.** Whisper hay "nghe" ra câu kiểu "Cảm ơn các bạn đã theo dõi" khi không ai nói. Có ba lớp chặn:
  1. âm lượng trung bình quá nhỏ thì coi là im lặng, không đưa cho whisper;
  2. trên card NVIDIA, bỏ các đoạn không có tiếng người trước khi nghe (ngưỡng 0,35);
  3. danh sách câu whisper hay bịa trong cấu hình; gặp thì coi như không nghe được gì.
- **Không nghe rõ:** server gửi `transcript` rỗng, rồi một `reply` "Mình chưa nghe rõ, bạn nói lại giúp mình nhé?" và giữ nguyên tư thế nhân vật. Câu này không gửi cho AI, nên không tốn lượt gọi.
- **Tải mô hình:** `uv run python -m bo_nao.giong tai`. File được ghi tạm, kiểm tra kích thước và mã sha256 rồi mới dùng, có hiện tiến độ.

### 8.2 Nói: chữ thành giọng và `voice_url`

- **VieNeu-TTS v3 Turbo**, giọng "Thục Đoan" (nữ, miền Nam, kể chuyện), file wav 48 kHz.
- **Chuẩn bị chữ trước khi đọc:** đổi ký hiệu khó đọc thành chữ, bỏ địa chỉ web, tối đa 300 ký tự.
- **Bản nén int8 trên Windows** để nhanh hơn, cùng giọng. Có lệnh đo để chọn số luồng CPU nhanh nhất cho từng máy: `uv run python -m bo_nao.giong do`.
- **Gửi giọng:**
  - server chờ đọc xong rồi gửi `reply` kèm `voice_url`, đúng như chủ dự án chốt;
  - quá 5 giây hoặc lỗi thì gửi `reply` không có `voice_url`, Unity chỉ hiện phụ đề;
  - file lưu ở `data/giong/`, tên ngẫu nhiên khó đoán, tự xóa sau 60 phút.
- **Mỗi lúc chỉ chạy một việc nghe và một việc nói**, vì mô hình nặng; mô hình được nạp sẵn lúc server khởi động để câu đầu không chậm.

### 8.3 Nói chen (`interrupt`)

| Tình huống khi nhận `interrupt {id}` | Server làm |
|---|---|
| Lượt đó đang xử lý (đang nghĩ, tra cứu, tạo giọng) | hủy, **không gửi `reply` hay `error`** cho id đó |
| Lượt đó còn chờ trong hàng | bỏ khỏi hàng |
| Người dùng đang nói dở | bỏ câu nói đó |
| Server đang gửi câu trả lời | quá muộn, câu trả lời vẫn tới; Unity tự quyết có diễn không |
| Không có lượt nào với id đó | chỉ ghi log |

Lượt bị hủy không vào bộ nhớ, không đổi tư thế, không gửi lệnh. Việc công cụ đã làm xong trước khi hủy thì không quay lại được.

---

## 9. Xử lý lỗi

| Tình huống | Server làm | Unity nhận |
|---|---|---|
| AI trả JSON hỏng | hỏi lại một lần kèm thông báo lỗi | `reply` bình thường nếu lần hai đúng |
| Hỏng lần hai | dùng câu mẫu nếu có, không thì báo lỗi | `error` mã `bad_output` |
| Gemini quá tải hoặc hết lượt | hỏi mô hình dự phòng; lỗi 429 thì chờ, thử lại 2 lần | `error` mã `rate_limited` nếu vẫn hỏng |
| Quá 15 giây | hủy lượt | `error` mã `llm_timeout` |
| Máy chủ mất mạng ra ngoài | không đổi mô hình | `error` mã `offline` |
| Công cụ lỗi (Open-Meteo, Tavily, Jamendo) | trả ghi chú lỗi cho AI | nhân vật nói thật là chưa làm được |
| Tạo giọng lỗi hoặc chậm | bỏ giọng | `reply` không có `voice_url` |
| Tin sai khuôn từ Unity | bỏ qua, ghi log | không gì, kết nối vẫn mở |
| Rớt kết nối | giữ phiên 5 phút | nối lại thì vẫn còn cuộc trò chuyện |

Mỗi `error` đều có câu tiếng Việt cho nhân vật đọc, ví dụ "Mình chưa kịp suy nghĩ xong, bạn nói lại giúp mình nhé?", để nhân vật không bao giờ im lặng.

---

## 10. Kiểm thử và chất lượng

### 10.1 Kiểm thử tự động: 543 test

Chạy bằng `uv run pytest`, khoảng 18 giây. Test dùng **AI giả** và **công cụ giả** (trả kết quả định sẵn), nên không tốn tiền, không cần mạng và lần nào cũng cho cùng kết quả.

| Nhóm | Số test | Kiểm gì |
|---|---|---|
| Thời tiết | 84 | tìm địa điểm, mã WMO, viết số thành chữ, lưu tạm, thử lại, câu mẫu |
| Nhạc | 48 | tìm bài trên máy và Jamendo, tâm trạng, điệu nhảy, giấy phép, lệnh |
| Giọng nói | 39 + 19 + 19 + 10 | đọc wav và PCM, im lặng, câu bịa, chọn bộ nghe, giọng qua WebSocket, bản nén |
| Tra internet | 38 | rút gọn kết quả, chặn tên miền, đếm hạn mức, khóa lệnh |
| Cổng kiểm tra | 38 | hơn 5 kiểu đầu ra xấu, làm sạch chữ, quy tắc nhảy và ngồi |
| WebSocket | 37 | đúng thứ tự tin, luật 1 giây và 15 giây, tin sai khuôn, nối lại |
| Hợp đồng | 37 | không giá trị lạ nào lọt ra ngoài `contract.json` |
| Ký ức dài hạn | 36 | ghi, lọc, quên một chuyện, quên hết, câu phủ định |
| Luồng công cụ | 32 | vòng gọi công cụ, giới hạn vòng, khóa sau khi tra cứu |
| Câu mẫu | 23 | dùng câu mẫu đúng lúc, kịp có giọng đọc |
| Mô hình dự phòng | 21 | đổi mô hình khi quá tải, hỏi song song sau 3 giây, nhớ 5 phút |
| Lời nhắc, AI, nói chen, công cụ phụ | 16 + 16 + 8 + 10 + 7 + 5 | thứ tự 5 phần, dựng tin gửi Gemini, hủy lượt, bộ câu thử, `chat_cli`, cắm công cụ |

### 10.2 Bộ 20 câu thử với AI thật

`tests/cau_thu_20.txt` gồm 20 câu cố định: chào hỏi, khen, buồn, nhờ nhảy, hỏi thời tiết, tra tin tức, bật nhạc… Chạy bằng `uv run python -m bo_nao.cau_thu`. Mỗi câu hỏi riêng, bộ nhớ trống, đo tỷ lệ JSON đúng ngay lần đầu, thời gian trung vị, số token và chi phí ước tính. Thêm `--model a --model b` để so nhiều mô hình.

### 10.3 So mô hình (mốc 2, chạy 15/12/2026)

| Mô hình | Trả lời được | JSON đúng ngay lần đầu | Thời gian trung vị | Chi phí ước tính mỗi tháng* |
|---|---|---|---|---|
| gemini-3.1-flash-lite (đang dùng) | 19/20 | 19/19 | 2,1 giây | khoảng 1 đô la |
| gemini-3.5-flash-lite | 17/20 | 17/17 | 1,4 giây | khoảng 1 đô la |

\* Theo giá gói trả phí, 50 lượt mỗi ngày.

- Các câu không trả lời được đều do Google quá tải lúc nửa đêm, không phải do JSON sai. Lỗi của hai mô hình rơi vào các câu khác nhau, nên dùng cả hai thì cả 20 câu đều có mô hình trả lời được.
- `gemini-3.8-flash` ở gói miễn phí chỉ được 20 lần/ngày, không chạy hết bộ thử.
- **Đề xuất:** 3.1 Flash-Lite làm mô hình chính, 3.5 Flash-Lite làm dự phòng.

### 10.4 Thời gian đo được

Đo trên trang thử của server, chưa tính thời gian điện thoại tải và phát giọng.

| Bước | Mac (Apple M4) | Windows (i5-12450HX, RTX 3050 6 GB) |
|---|---|---|
| Gửi `status` sau khi nhận câu | dưới 0,01 giây | chưa tổng hợp |
| Nghe giọng thành chữ | 1,1 đến 1,3 giây | 0,6 đến 0,9 giây |
| Đọc thành giọng | 0,5 đến 1,7 giây | 1,5 đến 1,7 giây (câu 84 chữ cái) |
| Thả nút nói tới lúc có `reply` | 3,6 đến 6,1 giây | 3,9 đến 13,3 giây, trung vị 9,6 giây |
| Gõ chữ tới lúc có `reply` | 1,8 đến 4,9 giây | chưa đo đủ |

- **Phần chậm nhất là chờ Gemini,** nhất là buổi tối. Hai cột đo vào lúc khác nhau, nên chênh lệch chủ yếu do Gemini lúc đó nhanh hay chậm.
- **Lần thử Windows 16/12, 12 lượt nói:** 3 lượt im lặng được nhận đúng là không nghe rõ, không bịa câu; 9 lượt còn lại đều có trả lời kèm giọng đọc; 6 trong 9 lượt phải hỏi thêm mô hình thứ hai.

### 10.5 Nhật ký từng lượt (`log.py`)

- `logs/turns.jsonl`: mỗi lượt một dòng, gồm câu nhận được, công cụ đã gọi, từng lần gọi AI (mô hình nào, mất bao lâu, bao nhiêu token, đầu ra thô), những gì cổng kiểm tra đã sửa, câu đã gửi, thời gian từng bước.
- `logs/server.log`: nhật ký chạy chung, dễ đọc.
- **Không bao giờ ghi khóa API.** Đặt `log_conversation: false` thì log không ghi nội dung trò chuyện, chỉ ghi id, thời gian, số token, mã lỗi.

---

## 11. Công cụ hỗ trợ phát triển

| Công cụ | Lệnh | Dùng để |
|---|---|---|
| Trang thử trên trình duyệt | mở `http://<máy chủ>:8000` | gõ chữ, nói bằng micro máy tính, nghe giọng, bấm hết bài, nói chen, gửi tin sai khuôn để thử; đo độ trễ từ lúc bấm Dừng tới lúc nghe tiếng |
| Trò chuyện bằng dòng lệnh | `uv run python -m bo_nao.chat_cli` | nối vào server y như Unity, xem `text`, `emotion`, `action`, `commands`, `voice_url`; dùng để chỉnh tính cách mà không cần điện thoại |
| Bộ 20 câu thử | `uv run python -m bo_nao.cau_thu` | đo chất lượng và so mô hình |
| Xem ký ức | `uv run python -m bo_nao.ky_uc` | xem nhân vật đang nhớ gì |
| Tải mô hình giọng | `uv run python -m bo_nao.giong tai` | tải whisper và VieNeu một lần |
| Đo tốc độ đọc | `uv run python -m bo_nao.giong do` | chọn bản và số luồng nhanh nhất cho máy |
| Hai đường HTTP | `POST /nghe`, `POST /noi` | thử nghe và đọc riêng lẻ trên trang web; Unity không dùng |

---

## 12. Triển khai và vận hành

### 12.1 Cấu trúc thư mục

| Thư mục, file | Nội dung | Lên GitHub |
|---|---|---|
| `bo_nao/` | mã nguồn server | có |
| `bo_nao/tools/` | công cụ: thời tiết, tra cứu, nhạc, quên | có |
| `config/` | `settings.yaml` (cài đặt chung), `persona.yaml` (tính cách), `location.yaml` (nơi mặc định) | có |
| `contract.json`, `PROTOCOL.md` | hợp đồng với Unity | có |
| `tests/` | 543 test và bộ 20 câu thử | có |
| `web/` | trang thử | có |
| `docs/` | bản giao việc, báo cáo, tài liệu này | có |
| `.env` | khóa API (bí mật) | **không** |
| `data/` | ký ức SQLite, số lượt tra cứu, file giọng tạm | **không** |
| `logs/` | nhật ký | **không** |
| `nhac/` | file mp3 | **không** |
| `mo_hinh/` | mô hình nghe và đọc (vài GB) | **không** |

### 12.2 Cài và chạy

1. Cài uv, tải mã nguồn về máy.
2. `uv sync`: cài đúng phiên bản thư viện theo `uv.lock`. Trên Windows tự cài thêm faster-whisper và thư viện card NVIDIA.
3. Chép `.env.example` thành `.env`, điền khóa: `LLM_API_KEY` (Gemini), `TAVILY_API_KEY`, `JAMENDO_CLIENT_ID`.
4. `uv run python -m bo_nao.giong tai`: tải mô hình giọng (một lần).
5. `uv run python -m bo_nao`: chạy server. Server lắng nghe trên mọi địa chỉ mạng của máy, cổng 8000 (đổi bằng `PORT` trong `.env`).
6. Trên Windows, cho phép Python qua tường lửa khi được hỏi.

Hướng dẫn từng bước cho Windows và Mac nằm trong `README.md`.

### 12.3 Nối với Unity khi hai bên ở xa nhau

- Máy chủ chạy trên laptop Windows của bên server, Unity và điện thoại ở chỗ chủ dự án.
- Dùng **Tailscale**: hai bên cài, bên server chia sẻ máy cho bên kia; Unity nối vào `ws://<địa chỉ Tailscale 100.x.x.x>:8000/ws`.
- **Không mở cổng 8000 ra internet**, vì server chưa có mật khẩu.
- Unity cần cho phép kết nối `http` và `ws` không mã hóa.
- Kết quả: **đã nối thông với Unity của chủ dự án.**

### 12.4 Bảo mật và quyền riêng tư

- Khóa API chỉ nằm trong `.env`, không lên GitHub, không ghi log, không in ra.
- Giọng người dùng được nghe ngay trên máy chủ, không gửi ra ngoài. Chữ của cuộc trò chuyện thì có gửi tới Gemini; ở gói miễn phí, Google được dùng nội dung này.
- Nội dung từ internet bị coi là dữ liệu, không phải mệnh lệnh: lượt có tra cứu thì khóa mọi lệnh điều khiển.
- Chặn tên miền độc hại khi tra cứu.
- Tính cách có quy tắc riêng cho người dùng đang rất buồn hoặc có ý làm hại bản thân: bỏ giọng đùa, khuyên tìm người thân hoặc đường dây hỗ trợ.
- Khi được hỏi thẳng, nhân vật luôn nhận mình là AI.
- File giọng tên ngẫu nhiên, tự xóa sau 60 phút; đường phục vụ file không cho đi ra ngoài thư mục.

### 12.5 Giấy phép cần lưu ý trước khi phát hành

- Open-Meteo: phi thương mại, bắt buộc ghi công trong ứng dụng.
- Jamendo: nhiều bài có điều khoản "NC" (không dùng thương mại); cần lọc nếu bán sản phẩm.
- VieNeu: mã nguồn Apache-2.0, nguồn dữ liệu huấn luyện chưa rõ.
- Gemini gói miễn phí: Google được dùng nội dung trò chuyện.

---

## 13. Thiết kế giao diện ứng dụng (Figma)

Thiết kế nằm trong file Figma "App Vợ ảo" của nhóm, theo ngôn ngữ thiết kế "Yori / UI foundations":
- **Phong cách:** yên tĩnh, ít lớp giao diện, để nhân vật nổi bật.
- **Chữ và màu:** font Inter; màu nền `#F4F7FC`, chữ `#172B4D`, xanh chính `#2563EB`.
- **Khung:** kính mờ bo góc 24.
- **Kích thước nút:** nút micro 76 px, nút phụ tối thiểu 44 px.

**21 màn hình, đối chiếu với tính năng server:**

| Màn | Nội dung | Ứng với |
|---|---|---|
| 01 Gặp Yori · 02 Quyền truy cập · 03 Chuẩn bị · 04 Quét mặt sàn | lần đầu mở app, xin quyền camera và micro, đặt nhân vật | phía Unity |
| 05 Sẵn sàng | chạm micro để nói, có nút **Gõ chữ** | `user_text`, `audio_start` |
| 06 Đang lắng nghe | ghi âm, tối đa 30 giây | khung âm thanh |
| 07 Đang suy nghĩ | hiện câu vừa nghe, nút **Bỏ qua** | `status: thinking`, `transcript`, `interrupt` |
| 08 Yori trả lời | phụ đề, sóng âm, "Chạm để nói chen" | `reply` + `voice_url` |
| 09 Cài đặt | âm lượng, phụ đề, quyền, xoá trí nhớ, **ghi công Open-Meteo, GeoNames** | giấy phép dữ liệu |
| 10 Đang xem thời tiết · 12 Đang tra trên mạng | chờ, có nút Bỏ qua | `checking_weather`, `searching` |
| 11 Đang phát nhạc · 20 Chỉnh âm lượng nhạc | tên bài, nghệ sĩ, giấy phép, nút tắt, mức âm lượng | `play_music`, `stop_music`, `set_volume` |
| 13 Hết bài | Yori hỏi có nghe thêm không | `music_ended` → `reply` `server-N` |
| 14 Không nghe rõ | mời nói lại hoặc gõ chữ | `transcript` rỗng |
| 15 Yori gặp lỗi | đọc câu lỗi, nút Thử lại | `error` |
| 16 Mất kết nối | đang nối lại, giữ cuộc trò chuyện 5 phút | giữ phiên 5 phút |
| 17 Gõ chữ | ô nhập và bàn phím | `user_text` |
| 18, 21 Xác nhận xoá trí nhớ | xoá trong Cài đặt, hoặc khi nói "xoá hết" | ký ức dài hạn |
| 19 Trả lời không có giọng đọc | chỉ hiện phụ đề | `reply` thiếu `voice_url` |

**Lưu ý:** màn 21 (hỏi lại trước khi xoá bằng giọng nói) chưa khớp với server, vì hiện server xoá ngay khi nghe câu "xoá hết". Muốn khớp phải thêm hai tin vào hợp đồng (đã đề xuất ở mục 15).

---

## 14. Quá trình thực hiện

| Ngày | Việc chính |
|---|---|
| 13/12/2026 | Giai đoạn 0 đến 8: khung WebSocket theo hợp đồng; tính cách, bộ nhớ ngắn hạn, cổng kiểm tra, xử lý lỗi; thời tiết; tra internet; nhạc; ký ức dài hạn; chỗ cắm nhà thông minh; nghe và đọc giọng qua HTTP |
| 14/12/2026 | Nhận bản giao việc V2. Giọng nói chuyển vào WebSocket (hợp đồng 0.3.0), `voice_url` |
| 15/12/2026 | Công cụ so mô hình, mô hình dự phòng, `chat_cli`, xử lý `interrupt`, README từng thư mục, báo cáo tiến độ gửi chủ dự án; chạy trên Windows: nghe bằng card NVIDIA, giọng bản nén; hỏi song song hai mô hình; câu trả lời theo mẫu cho thời tiết và nhạc; lọc câu whisper tự bịa |
| 16/12/2026 | Lọc tiếng người trước khi nghe; thử 12 lượt trên Windows; cập nhật báo cáo; hướng dẫn nối từ xa qua Tailscale; thiết kế 21 màn mobile trong Figma |
| 19/12/2026 | Nối thông với Unity của chủ dự án |

**Cách làm việc:** làm từng giai đoạn, mỗi tính năng đều có test; chạy toàn bộ test trước khi xong; mọi quyết định và kết quả thử ghi trong `NHAT_KY.md`; đổi hợp đồng thì hỏi trước, ghi vào `PROTOCOL.md` và báo chủ dự án.

---

## 15. Hạn chế và hướng phát triển

**Còn hạn chế:**
1. **Gemini chậm hoặc quá tải vào buổi tối,** có lượt quá 15 giây. Cả hai mô hình cùng của Google.
2. **Tính cách còn là bản tạm:** câu cho người đang buồn nặng còn chép y ví dụ, chuyện cười hơi nhạt.
3. **Xoá hết trí nhớ bằng giọng nói chưa hỏi lại.**
4. **Nhận lại phiên theo địa chỉ IP,** dễ nhầm khi nhiều máy cùng nối.
5. **Server chưa có mật khẩu,** chỉ dùng được trong mạng riêng.
6. **Một bộ ký ức chung** cho mọi người dùng.
7. **Chưa đo độ trễ trên điện thoại thật** (từ lúc thả nút tới lúc nghe tiếng đầu tiên).

**Hướng phát triển đề xuất:**

| Việc | Lợi ích | Cần |
|---|---|---|
| Thêm nhà cung cấp AI thứ hai (Qwen, Gemma qua OpenRouter, Groq hoặc chạy trên máy) | không phụ thuộc một nhà cung cấp | một lớp `LLMClient` mới, khóa API mới |
| Xác nhận trước khi xoá hết trí nhớ | khớp thiết kế màn 18 và 21, tránh xoá nhầm | thêm lệnh `confirm_forget_all` và tin `forget_all` vào hợp đồng |
| Mã phiên `session_id`, trả lời `ping` bằng `pong` | nối lại chính xác, Unity biết server còn sống | đổi hợp đồng |
| Mật khẩu hoặc mã truy cập cho server | đưa lên mạng an toàn | đổi hợp đồng |
| Nhà thông minh (mốc 8) | điều khiển đèn, quạt bằng giọng nói | Home Assistant, `config/devices.yaml` |
| Ký ức theo từng người dùng | nhiều người dùng chung một server | mã người dùng |
| Tính cách thật từ chủ dự án | nhân vật có cá tính riêng | nội dung `persona.yaml` |
| Đo độ trễ trên điện thoại, chuyển server sang máy của chủ dự án | nghiệm thu mốc 7 | buổi thử chung |

---

## 16. Gợi ý dàn slide thuyết trình (16 slide, khoảng 15 phút)

| # | Tiêu đề slide | Nội dung chính | Lấy từ mục |
|---|---|---|---|
| 1 | Bộ não AI cho nhân vật đồng hành AR | tên dự án, người thực hiện, ngày | |
| 2 | Bài toán | nhân vật AR biết nghe, nói, làm việc nhỏ; vì sao cần một "bộ não" riêng | 1 |
| 3 | Chia việc Unity và server | ai làm gì, nói chuyện qua WebSocket | 1, 2.1 |
| 4 | Kiến trúc tổng thể | sơ đồ các khối | 2.1 |
| 5 | Một lượt nói diễn ra thế nào | sơ đồ thứ tự tin, thời gian từng bước | 2.2, 10.4 |
| 6 | Hợp đồng giao tiếp | các tin, 6 cảm xúc, 9 hành động, 3 lệnh, luật 1 giây và 15 giây | 4 |
| 7 | Công nghệ sử dụng | bảng công nghệ và lý do chọn | 3 |
| 8 | Bộ não suy nghĩ ra sao | lời nhắc 5 phần, gọi công cụ, đầu ra có cấu trúc | 5.2 |
| 9 | Không tin AI mù quáng | cổng kiểm tra 6 bước, lệnh chỉ đến từ công cụ | 5.3, 2.3 |
| 10 | Nhanh và bền | hai mô hình cứu nhau, câu trả lời theo mẫu, xử lý lỗi | 5.4, 5.5, 9 |
| 11 | Công cụ: thời tiết, tra cứu, nhạc | mỗi công cụ một ý chính, khóa lệnh sau khi tra internet | 7 |
| 12 | Giọng nói | nghe bằng whisper trên máy, chống bịa chữ, giọng VieNeu, nói chen | 8 |
| 13 | Trí nhớ | ngắn hạn có tóm tắt, dài hạn SQLite, quên thật | 6 |
| 14 | Kiểm thử và số liệu | 543 test, bộ 20 câu, so mô hình, thời gian đo | 10 |
| 15 | Thiết kế giao diện và ghép Unity | 21 màn Figma ứng với trạng thái server, nối thông qua Tailscale | 12.3, 13 |
| 16 | Hạn chế và hướng phát triển | 3 hạn chế lớn, 3 việc tiếp theo | 15 |

**Mẹo khi trình bày:**
- Slide 5 nên vẽ lại sơ đồ thứ tự tin thành hình động, mỗi lần bấm hiện một mũi tên.
- Slide 9 và 11 là điểm khác biệt về an toàn: nhấn mạnh "AI có thể sai, code phải kiểm".
- Nếu được, quay một đoạn thử trên trang thử hoặc trên app thật (nói một câu hỏi thời tiết, bật nhạc rồi nói chen) để chiếu ở slide 15.
- Số liệu nên nêu: 543 test; 0,6 đến 0,9 giây để nghe; 19/20 câu trả lời được; JSON đúng 100% ngay lần đầu.

---

## Phụ lục A. Thuật ngữ

| Từ | Nghĩa |
|---|---|
| AR (thực tế tăng cường) | hình ảnh ảo đặt lên khung cảnh thật qua camera |
| LLM (mô hình ngôn ngữ lớn) | AI đọc và viết chữ, ở đây là Gemini |
| Lời nhắc hệ thống (system prompt) | đoạn hướng dẫn gửi kèm mỗi lần hỏi AI: tính cách, quy tắc, công cụ |
| Đầu ra có cấu trúc | buộc AI trả đúng khuôn JSON định sẵn |
| Gọi công cụ (tool calling) | AI xin chạy một hàm (xem thời tiết, tra cứu), server chạy rồi đưa kết quả lại |
| WebSocket | đường nối hai chiều luôn mở giữa app và server |
| JSON | dạng dữ liệu chữ có trường và giá trị, hai bên dùng để gửi tin |
| PCM 16 bit | âm thanh dạng số chưa nén |
| STT, TTS | giọng nói thành chữ (nghe), chữ thành giọng nói (đọc) |
| VAD | lọc ra đoạn có tiếng người trong bản ghi âm |
| Token | đơn vị đếm chữ của AI, dùng để tính giá |
| Lỗi 429, 503 | nhà cung cấp báo gọi quá nhanh, máy chủ quá tải |
| Chèn lời nhắc (prompt injection) | nội dung bên ngoài cố ra lệnh cho AI |
| SQLite | cơ sở dữ liệu nằm gọn trong một file |
| Tailscale | ứng dụng tạo mạng riêng giữa các máy ở xa |

## Phụ lục B. Các lệnh hay dùng

```
uv sync                                  # cài thư viện
uv run python -m bo_nao                  # chạy server
uv run pytest                            # chạy toàn bộ test
uv run python -m bo_nao.chat_cli         # trò chuyện bằng dòng lệnh
uv run python -m bo_nao.cau_thu          # bộ 20 câu thử với Gemini thật
uv run python -m bo_nao.ky_uc            # xem ký ức đang lưu
uv run python -m bo_nao.giong tai        # tải mô hình giọng
uv run python -m bo_nao.giong do         # đo tốc độ đọc giọng
```
