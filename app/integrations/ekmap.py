"""Gọi eKMap IoT: /devices, /parameters, /{deviceId}/history. Gói A làm.

Giờ eKMap ghi đuôi "Z" nhưng thực là giờ VN (companies.ekmap_time_is_local = true): đọc như giờ
Asia/Ho_Chi_Minh, không cộng 7 giờ; tham số from_time/to_time cũng gửi giờ VN kèm "Z".
"""
