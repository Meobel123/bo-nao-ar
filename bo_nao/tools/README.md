# bo_nao/tools/ — công cụ AI được gọi

Mỗi file là một nhóm công cụ. `registry.py` tự tìm mọi file ở đây có hàm `make_tools(env)` và nạp vào; thêm công cụ mới không phải sửa `app.py` hay `brain.py`.

| File | Công cụ | Ghi chú |
|---|---|---|
| `weather.py` | `get_weather` | Open-Meteo (miễn phí, không cần khóa), lưu tạm 12 phút, không bịa số. Nơi mặc định ở `config/location.yaml` |
| `search.py` | `web_search` | Tavily, cần `TAVILY_API_KEY` trong `.env`. Tối đa 2 lần tra mỗi lượt; lượt có tra thì khóa mọi lệnh điều khiển |
| `music.py` | `play_music`, `stop_music`, `set_volume` | Nhạc trong `nhac/` trước, không có thì tìm Jamendo (cần `JAMENDO_CLIENT_ID`); không khớp tên bài, nghệ sĩ thì không bật. Tạo lệnh trong `commands` |
| `follow.py` | `follow` | Bật, tắt đi theo người dùng. Câu bảo thẳng ("đi theo mình") thì chạy cả khi AI quên gọi công cụ |
| `forget.py` | `forget_memory` | Người dùng bảo quên thì xóa thật ký ức trong SQLite |
| `registry.py` | | Tự tìm và tạo công cụ |
| `__init__.py` | | Lớp `Tool` chung: tên, mô tả, tham số, trạng thái `status` gửi cho Unity, có phải công cụ điều khiển không |

Thêm công cụ mới (ví dụ đèn, quạt ở mốc 8): xem mục "Cách thêm công cụ control_device sau này" trong `NHAT_KY.md`. Mỗi công cụ cần test trong `tests/`.
