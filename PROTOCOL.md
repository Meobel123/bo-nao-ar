# Hợp đồng giao tiếp với Unity

**Phiên bản: 0.4.1** (2026-12-21). Cùng số với trường `version` trong `contract.json`; đổi hợp đồng thì tăng số này ở cả hai nơi.

Theo mục "Hợp đồng giao tiếp với Unity" trong bản giao việc `docs/BAN_GIAO_VIEC_V3.pdf`. Các tin JSON mẫu được đặt vào khối code cho dễ đọc. Danh sách máy đọc được nằm ở `contract.json`.

Sửa gì trong tệp này cũng phải báo chủ dự án (bên Unity) và cập nhật cả `contract.json`.

**Các bản:**
- 0.4.1 (2026-12-21), chủ dự án yêu cầu: thời gian chờ câu trả lời tối đa tăng từ 15 lên 20 giây. Khuôn tin không đổi. **Nếu Unity có tự đếm giờ chờ thì đặt hơn 20 giây** (ví dụ 25), để không bỏ câu trả lời tới muộn.
- 0.4.0 (2026-12-21), theo bản giao việc V3. **Unity phải sửa theo**, vì có trường bị bỏ:
  - bỏ hẳn trường `emotion` (Unity tự lo khuôn miệng);
  - `action` thành tùy chọn: không có nghĩa là giữ nguyên việc đang làm;
  - thêm hành động `walk`, `happy`, `waving`; server không gửi `think` nữa;
  - thêm lệnh `follow` (bật, tắt đi theo liên tục);
  - đổi bảng thể loại nhạc sang điệu nhảy.
- 0.3.0 (2026-12-14): thêm giọng nói theo bản giao việc V2: `audio_start`, khung âm thanh nhị phân, `audio_end`, tin `transcript`, trường tùy chọn `voice_url` trong `reply`.
- 0.2.0 (2026-12-13): thêm mã lỗi `bad_output`.

---

Server và Unity nói chuyện qua WebSocket, mỗi tin là một đối tượng JSON mã hóa UTF-8. Đây là phần hai bên không được tự ý đổi: sửa gì cũng phải báo bên kia và cập nhật tệp PROTOCOL.md trong kho mã.

## Quy tắc chung

- Mỗi tin có trường type. Tin của người dùng có thêm id (Unity đặt); mọi tin trả lời cho lượt đó mang lại đúng id ấy.
- Hai bên bỏ qua trường lạ chưa biết, để thêm trường mới không làm hỏng bên kia.
- Server **không bao giờ** gửi hành động hoặc lệnh nằm ngoài danh sách bên dưới.
- Trong 1 giây sau khi nhận tin của người dùng, server gửi một tin status. Nếu quá 20 giây chưa có câu trả lời thì gửi error.

## Tin từ Unity gửi lên

```json
{"type": "user_text", "id": "t-001", "text": "Hôm nay trời thế nào nhỉ?"}
{"type": "interrupt", "id": "t-001"}
{"type": "music_ended"}
{"type": "ping"}
{"type": "audio_start", "id": "t-002", "format": "pcm16", "sample_rate": 16000, "channels": 1}
{"type": "audio_end", "id": "t-002"}
```

interrupt báo người dùng nói chen: server hủy lượt đang xử lý. Giai đoạn đầu có thể bỏ qua interrupt, nhưng hợp đồng chừa sẵn chỗ.

music_ended báo bài nhạc đã phát hết, để server gửi action: idle và nhân vật thôi nhảy.

**Giọng nói.** Unity là bên thu âm, bằng micro điện thoại. Unity gửi `audio_start`, rồi các khung nhị phân (binary frame) chứa âm thanh PCM 16 bit little-endian, mono, 16 kHz, rồi `audio_end` cùng `id`. Khi nhận `audio_end`, server:

1. gửi ngay `status` (`thinking`), đúng quy tắc 1 giây;
2. đổi âm thanh thành chữ (whisper.cpp) rồi gửi `{"type": "transcript", "id": "t-002", "text": "..."}` để Unity hiện chữ vừa nghe được;
3. xử lý chữ đó y như một `user_text`: có thể thêm `status` khác (ví dụ `checking_weather`), rồi `reply` cùng `id`.

Chi tiết:
- Mỗi khung nhị phân dài bao nhiêu cũng được. Server nghe tối đa 30 giây đầu của một câu (`audio.max_seconds` trong `contract.json`), phần sau bỏ đi.
- `sample_rate` (8000 đến 48000) và `channels` (1 hoặc 2) khác mặc định thì server tự đổi; thiếu hai trường này thì hiểu là 16000 và 1. `format` khác `pcm16` thì tin bị bỏ qua.
- Không nghe được gì (im lặng, chỉ có tiếng ồn): `transcript` có `text` rỗng, rồi `reply` với câu nhờ nói lại ("Mình chưa nghe rõ, bạn nói lại giúp mình nhé?"), không có `action` (nhân vật giữ nguyên việc đang làm). Phần nghe đang tắt cũng vậy, với câu nhờ gõ chữ.
- Khung nhị phân tới khi chưa có `audio_start`, hoặc `audio_end` không khớp `id`: bỏ qua và ghi log, không đóng kết nối. `audio_start` mới tới khi câu trước chưa có `audio_end`: bỏ câu trước.

## Tin từ server gửi xuống

```json
{"type": "status", "id": "t-001", "state": "checking_weather"}

{"type": "reply", "id": "t-001",
 "text": "Hôm nay trời nắng nhẹ, khoảng 31 độ, chiều có thể mưa rào.",
 "commands": []}

{"type": "reply", "id": "t-002",
 "text": "Được rồi, mình bật bài này cho bạn nhé!",
 "action": "dance_graceful",
 "commands": [{"cmd": "play_music", "title": "Tên bài", "artist": "Tên nghệ sĩ", "url": "https://...", "license": "CC BY"}]}

{"type": "reply", "id": "t-004",
 "text": "Được, mình đi theo bạn nhé.",
 "commands": [{"cmd": "follow", "enabled": true}]}

{"type": "reply", "id": "t-005",
 "text": "Chào bạn, hôm nay của bạn thế nào?",
 "action": "waving", "commands": []}

{"type": "error", "id": "t-003", "code": "llm_timeout",
 "text": "Mình chưa kịp suy nghĩ xong, bạn nói lại giúp mình nhé?"}

{"type": "transcript", "id": "t-002", "text": "Hôm nay trời thế nào"}

{"type": "reply", "id": "t-002",
 "text": "Hôm nay trời nắng nhẹ, khoảng 31 độ C nha.",
 "commands": [],
 "voice_url": "http://192.168.1.5:8000/giong/3f2a9c0d4b5e6f708192a3b4c5d6e7f8.wav"}
```

- status.state là một trong: thinking, checking_weather, searching, controlling_device. Unity dùng nó để cho nhân vật làm động tác think trong lúc chờ.
- reply.text ngắn, 1 đến 3 câu, không quá khoảng 200 ký tự, vì còn phải đọc thành tiếng và hiện phụ đề.
- commands là việc phụ Unity phải làm (xem bảng lệnh bên dưới). Có thể rỗng.
- error luôn kèm một câu text nhân vật đọc được, để lỗi cũng không làm nhân vật im lặng.
- **voice_url** (tùy chọn) là địa chỉ HTTP của file giọng đọc `reply.text` do server tạo (wav 16 bit mono; với giọng VieNeu là 48 kHz, tần số đọc trong phần đầu file). Unity tải và phát file đó khi diễn. Không có `voice_url` thì Unity chỉ hiện phụ đề; khi không có, trường này không được gửi (không gửi `null`).
  - `voice_url` nằm ngay trong `reply` (chủ dự án chốt ngày 2026-12-14): server chờ tạo giọng xong (thường 0,5 đến 5 giây tùy máy và độ dài câu) rồi mới gửi `reply`. Tạo giọng lỗi hoặc quá 9 giây (không vượt mốc 20 giây của cả lượt) thì gửi `reply` không có `voice_url`.
  - Mọi `reply` đều có thể có `voice_url`, kể cả lượt gõ chữ (`user_text`) và tin server tự gửi sau `music_ended`. `error` không có.
  - Địa chỉ dùng địa chỉ mạng mà điện thoại đang nối vào (hoặc `music.public_base_url` nếu đặt). File giữ trên server 60 phút rồi tự xóa (`voice.reply_voice_keep_minutes`).

## Danh sách mã lỗi trong error

(Mục này thêm ngày 2026-12-13, hợp đồng bản 0.2.0. Đặc tả gốc chỉ nêu các mã rải rác trong bảng xử lý lỗi.)

| code         | Khi nào                                                                                     |
|--------------|---------------------------------------------------------------------------------------------|
| llm_timeout  | Quá 20 giây chưa có câu trả lời                                                             |
| rate_limited | Hết hạn mức hoặc bị giới hạn tốc độ, đã thử lại hai lần vẫn không được                     |
| offline      | Máy chủ mất mạng ra ngoài                                                                   |
| bad_output   | **Mới.** Bộ não không tạo được câu trả lời hợp lệ: LLM trả sai khuôn hai lần liên tiếp, hoặc lỗi khác không thuộc các mã trên (ví dụ khóa API bị từ chối) |

Unity nên coi mọi mã giống nhau: cho nhân vật đọc `text`. Mã chỉ để ghi log và gỡ lỗi.

## Danh sách hành động

(theo bản giao việc V3, 2026-12-21; lấy đúng theo bộ animation hiện có của nhân vật)

| Giá trị        | Kiểu       | Dùng khi |
|----------------|------------|----------|
| idle           | đứng yên   | Chỉ gửi khi cần đứng dậy, dừng nhảy hoặc dừng đi bộ |
| walk           | một lần    | Đi bộ lại gần người dùng; tới khoảng cách gần tối thiểu thì dừng và về idle |
| think          | tự động    | **Server không gửi.** Unity tự làm khi nhận `status`, giữ tới khi có `reply` |
| laugh          | một lần    | Trò đùa hoặc tình huống rất buồn cười (khác với happy) |
| happy          | một lần    | Vui vẻ nhẹ nhàng, bình thường |
| sad            | một lần    | Tình huống buồn, thất vọng |
| waving         | một lần    | Khi chào hoặc tạm biệt |
| sit            | giữ nguyên | Khi được bảo ngồi |
| dance_graceful | lặp        | Pop nhẹ nhàng, ballad |
| dance_rumba    | lặp        | Đồng quê, Hawaii, Latin, R&B, jazz |
| dance_passion  | lặp        | Nhạc điện tử, rock rất sôi động |
| hiphop         | lặp        | Hiphop, rap, boombap, trap |

**`action` là trường tùy chọn.** Không có `action` nghĩa là không đổi gì: đang đứng, ngồi hay nhảy thì cứ giữ nguyên. Khi đó trường này không được gửi (không gửi `null`).

Quy tắc server đang theo (chủ dự án chốt ngày 2026-12-21, các hành động không cắt ngang nhau):

- Đang ngồi hoặc đang nhảy thì server không gửi `happy`, `laugh`, `sad`, `waving`. Nhân vật tiếp tục ngồi hoặc nhảy tới khi người dùng bảo đổi, hoặc hết nhạc.
- Đang ngồi sẵn thì server không gửi lại `sit`, để Unity không diễn lại động tác ngồi xuống. Điệu nhảy cũng vậy.
- Khi người dùng bảo đổi (đang ngồi mà bảo nhảy, đang nhảy mà bảo ngồi), server gửi thẳng hành động mới. **Unity tự cho nhân vật về idle rồi mới bắt đầu hành động mới.**

## Bảng lệnh trong commands

| cmd        | Trường                      | Ý nghĩa                             |
|------------|-----------------------------|-------------------------------------|
| play_music | title, artist, url, license | Phát một bài từ địa chỉ truyền phát |
| stop_music | không                       | Dừng nhạc                           |
| set_volume | level (0 đến 1)             | Chỉnh âm lượng nhạc                 |
| follow     | enabled (true hoặc false)   | Bật, tắt chế độ đi theo liên tục    |

**Chế độ đi theo (`follow`):**

- Mặc định tắt. Server chỉ bật khi người dùng nói "đi theo", và tắt khi người dùng bảo dừng.
- Khi bật, nhân vật đi theo và dừng cách người dùng khoảng 2 mét; người dùng đi xa ra thì đi tiếp. Khoảng cách do Unity tự giữ.
- Khác với hành động `walk`: `walk` là đi lại gần một lần rồi dừng.
- Nhận `idle`, `sit` hoặc một điệu nhảy thì Unity **tự tắt** chế độ đi theo. Server cũng tự ghi nhớ là đã tắt, không gửi thêm `follow: false`.
- Vì vậy, `reply` bật `follow` **không kèm `action`**. Nếu lúc đó nhân vật đang ngồi hoặc đang nhảy, Unity tự cho nhân vật về idle rồi bắt đầu đi theo. (Gửi kèm `idle` thì chế độ đi theo sẽ bị tắt ngay.)
- Đang đi theo vẫn có thể nhận `happy`, `laugh`, `sad`, `waving`: diễn một lần rồi đi theo tiếp.

Danh sách hành động và lệnh được giữ trong một tệp contract.json dùng chung. Server đọc tệp đó để dựng lời nhắc cho LLM và để kiểm tra đầu ra, nên thêm một hành động mới chỉ là thêm một dòng ở một chỗ.

---

## Cách server xử lý interrupt

(Từ ngày 2026-12-15. Đúng mô tả trong bản giao việc V2: "server hủy lượt đang xử lý". Khuôn tin không đổi, số phiên bản không đổi.)

Unity gửi `{"type": "interrupt", "id": "<id của lượt muốn hủy>"}` khi người dùng nói chen.

- Lượt đó đang xử lý (AI đang nghĩ, đang tra cứu, đang tạo giọng): server hủy, **không gửi `reply` hay `error` nào cho id đó**. Lượt bị hủy không vào bộ nhớ trò chuyện, không đổi tư thế nhân vật, không có lệnh nào được gửi.
- Lượt đó còn chờ sau một lượt khác: server bỏ khỏi hàng, cũng không gửi gì (kể cả `status`).
- Người dùng đang nói dở (đã có `audio_start`, chưa có `audio_end` cùng id): server bỏ câu nói đó; `audio_end` tới sau sẽ bị bỏ qua.
- Server đang gửi `reply` của lượt đó: quá muộn để hủy, `reply` vẫn tới. Unity tự quyết định có cho nhân vật nói câu đó không.
- Không có lượt nào với id đó: chỉ ghi log.

Các câu vẫn được trả lời lần lượt theo thứ tự gửi, như trước. Sau `interrupt`, Unity gửi câu mới như bình thường. Lưu ý: việc công cụ đã làm xong trước khi hủy thì không quay lại được (ví dụ người dùng bảo "quên chuyện đó" và ký ức đã bị xóa).

## Quyết định tạm, chờ chủ dự án chốt

Những điểm dưới đây đặc tả chưa nói rõ. Server đang làm theo cách tạm này cho tới khi chủ dự án trả lời:

- Địa chỉ kết nối: `ws://<địa chỉ máy chạy server>:8000/ws`. Cổng đổi được bằng biến `PORT` trong `.env`.
- `ping`: server ghi nhận vào log, **chưa trả lời**.
- Tin sai khuôn hoặc `type` lạ: server bỏ qua, ghi log, không ngắt kết nối.
- Nối lại sau khi rớt mạng: hợp đồng chưa có trường nhận diện phiên, nên server tạm nhận diện theo **địa chỉ IP của máy nối vào**. Nối lại từ cùng địa chỉ trong vòng 5 phút thì giữ nguyên lịch sử trò chuyện và trạng thái nhân vật (đang ngồi, đang nhảy, đang đi theo, đang có nhạc).
- `music_ended`: server ghi nhận đã hết nhạc. Nếu nhân vật đang nhảy, server gửi một `reply` bình thường với **`id` do server tự đặt** (`server-1`, `server-2`… đếm theo phiên), câu ngắn (ví dụ "Hết bài rồi nè. Bạn muốn nghe thêm bài nữa không?"), `action: idle`, `commands: []`. Khuôn tin không đổi; chủ dự án chốt cách khác (câu hỏi số 3) thì sửa lại. Nhân vật không nhảy (ví dụ đang ngồi) thì không gửi gì.

## Ghi chú cho chủ dự án: thời tiết (Open-Meteo)

- Khi nhân vật đi xem thời tiết, server gửi `status` với `state: "checking_weather"` (cùng `id` với câu hỏi) ngay trước khi gọi Open-Meteo, sau `status: thinking`. Không thêm loại tin mới, hợp đồng không đổi.
- Dữ liệu thời tiết lấy từ Open-Meteo, giấy phép CC BY 4.0, gói miễn phí chỉ cho mục đích phi thương mại (tối đa 10.000 lần gọi mỗi ngày). **Ứng dụng phải hiện dòng ghi công** ở đâu đó người dùng thấy được (ví dụ màn hình Giới thiệu): "Weather data by Open-Meteo.com" kèm liên kết https://open-meteo.com/ và "Location data based on GeoNames" (dữ liệu tìm địa điểm). Server không thể tự làm việc này vì câu nói của nhân vật không chứa liên kết.

## Ghi chú cho chủ dự án: tra cứu internet (Tavily)

- Khi nhân vật tra internet, server gửi `status` với `state: "searching"` (cùng `id`) ngay trước mỗi lần tra; một câu hỏi có thể có tối đa 2 lần. Hợp đồng không đổi.
- Lượt nào đã tra internet thì `reply.commands` luôn rỗng (không bật nhạc, không đổi âm lượng, sau này không điều khiển thiết bị), dù nội dung tra được có "ra lệnh" gì đi nữa. Người dùng muốn bật nhạc thì nói ở câu sau.

## Ghi chú cho chủ dự án: phát nhạc

- `play_music.url` là địa chỉ điện thoại tải được: bài tự có trên máy chủ có dạng `http://<địa chỉ mạng của máy>:8000/nhac/<tên file>.mp3` (không bao giờ là localhost); bài Jamendo là địa chỉ truyền phát của Jamendo.
- `play_music.license` đọc từ dữ liệu từng bài: Jamendo ghi dạng `CC BY-NC-SA 3.0 (đường dẫn giấy phép)`; bài tự có ghi theo `nhac/danh_sach.yaml`, không có thì là "Không rõ giấy phép, chỉ dùng cá nhân". Unity nên hiện tên bài, tác giả (và giấy phép) ở màn hình đang phát để đúng yêu cầu ghi công Creative Commons.
- Không nghe rõ giọng nói lúc nhạc đang phát: reply có `set_volume` mức nhỏ (mặc định 0.15) kèm câu nhờ nói lại, không có `action`. Nghe được câu tiếp theo thì reply của câu đó kèm `set_volume` trả về mức cũ, có thể đi cùng lệnh khác (ví dụ `stop_music` rồi `set_volume`). Khuôn tin không đổi (2026-12-23).
- Reply có `play_music` luôn kèm một điệu nhảy (`dance_graceful`, `dance_rumba`, `dance_passion`, `hiphop`) theo thể loại, ngẫu nhiên nếu không biết. Kho nhạc không có đúng bài người dùng nêu thì nhân vật nói thật, `commands` rỗng, không bật bài khác thay thế. Reply có `stop_music` kèm `action: idle` nếu nhân vật đang nhảy.
- Lệnh trong `commands` chỉ do công cụ của server tạo; câu trả lời của AI tự viết lệnh sẽ bị bỏ.
- Unity cần gửi `{"type": "music_ended"}` khi bài phát hết, để nhân vật thôi nhảy.

## Hai đường HTTP /nghe, /noi (chỉ để thử, Unity không cần)

Phần **thêm mới**, không đổi gì trong tin WebSocket. Unity không dùng thì mọi thứ vẫn chạy như cũ. Hai đường web nằm cùng địa chỉ và cổng với server (`http://<địa chỉ máy>:8000`), mô hình chạy ngay trên máy chủ, không gửi giọng nói ra internet.

**`POST /nghe`**: giọng nói thành chữ (whisper.cpp, mô hình large-v3-turbo).
- Thân: file WAV 16 bit PCM, một hoặc hai kênh, tần số bất kỳ (nên dùng 16000 Hz mono cho nhẹ). Header `Content-Type: audio/wav`.
- Giới hạn: tối đa 30 giây và 3 MB.
- Trả về `200` với `{"text": "hôm nay trời thế nào", "seconds": 2.4}`. `text` rỗng nghĩa là không nghe được gì (im lặng, tiếng ồn); khi đó Unity nên bảo người dùng nói lại, không gửi `user_text` rỗng.
- Unity nhận chữ rồi gửi qua WebSocket như `user_text` bình thường.

**`POST /noi`**: chữ thành giọng đọc. Mặc định là VieNeu-TTS v3 Turbo, giọng nữ "Thục Đoan" (miền Nam); có thể đổi sang Piper bằng `tts_engine` trong `config/settings.yaml`.
- Thân: `{"text": "câu cần đọc"}` (tối đa 300 ký tự, thường là `text` của `reply`).
- Trả về `200`, `Content-Type: audio/wav` (16 bit mono). Tần số lấy mẫu đọc trong phần đầu file WAV: 48000 Hz với VieNeu, 22050 Hz với Piper; Unity nên đọc theo phần đầu file, đừng giả định một con số.
- Thời gian: khoảng 0,4 đến 1 giây mỗi câu với VieNeu (máy Apple M4), 0,1 đến 0,3 giây với Piper.
- Server tự đổi ký hiệu khó đọc ("31°C" thành "31 độ C") và bỏ địa chỉ web trước khi đọc.

**Lỗi** (cả hai đường): mã HTTP kèm `{"error": "<mã>", "text": "<câu tiếng Việt>"}`.

| Mã | HTTP | Nghĩa |
|---|---|---|
| `bad_audio` | 400 | Không phải WAV 16 bit đọc được |
| `bad_text` | 400 | Thiếu chữ, chữ rỗng hoặc quá 300 ký tự |
| `too_long` | 413 | Ghi âm quá 30 giây hoặc quá 3 MB |
| `voice_off` | 503 | Phần nghe, nói đang tắt hoặc chưa tải mô hình |

**Giấy phép:** VieNeu-TTS (thư viện `vieneu` và mô hình v3 Turbo) dùng Apache-2.0, được dùng cả thương mại; trang mô hình không ghi giấy phép của bộ dữ liệu huấn luyện và nguồn các giọng có sẵn, nên nếu bán sản phẩm thì nên hỏi tác giả (pnnbao97/VieNeu-TTS) trước. Giọng Piper vais1000 huấn luyện từ dữ liệu VAIS-1000 theo giấy phép CC BY 4.0 (dùng được, kể cả thương mại, nhưng phải ghi công nguồn dữ liệu); mô hình whisper dùng giấy phép MIT; thư viện `piper-tts` (bản 1.9) dùng **GPL-3.0**. Dùng cá nhân thì không sao; nếu sau này phân phối hoặc bán phần mềm có kèm Piper thì cần xem lại giấy phép này.

Chủ dự án chốt ngày 2026-12-14: giữ hai đường này để thử trên trang web; Unity dùng luồng giọng nói qua WebSocket ở trên.
