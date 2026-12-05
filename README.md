# Theo dõi chênh lệch giá DEX / CEX

Tool này chạy trên máy bạn. Nó so giá coin trên sàn tập trung (Binance, Gate, …) với giá pool trên sàn phi tập trung, rồi nhắn Telegram khi lệch từ **5%**.

Máy phải bật, có mạng, và cửa sổ dòng lệnh phải còn mở. Tắt máy hoặc đóng cửa sổ là tool dừng.

## 1. Cài Python

Cần Python 3.11 hoặc 3.12.

**Windows**

1. Vào https://www.python.org/downloads/ và tải bản mới nhất.
2. Mở file cài. Ở màn hình đầu, bật ô **Add python.exe to PATH**, rồi bấm Install.
3. Cài xong, mở **PowerShell** (gõ PowerShell trong menu Start) và chạy:

```powershell
python --version
```

Phải thấy dòng kiểu `Python 3.12.x`. Nếu báo không nhận lệnh `python`, tắt PowerShell, mở lại, rồi thử `py --version`.

**macOS**

Mở Terminal và chạy `python3 --version`. Chưa có Python thì cài từ https://www.python.org/downloads/macos/.

## 2. Tải code về máy

**Windows (PowerShell)**

```powershell
cd $HOME\Desktop
git clone -b cursor/dex-cex-spread-alert-2702 https://github.com/pdung113/t-i-li-u.git
cd t-i-li-u
```

Chưa có Git: vào https://git-scm.com/download/win , cài xong, đóng rồi mở lại PowerShell, chạy lại 3 lệnh trên.

**macOS / Linux**

```bash
cd ~/Desktop
git clone -b cursor/dex-cex-spread-alert-2702 https://github.com/pdung113/t-i-li-u.git
cd t-i-li-u
```

## 3. Cài thư viện của tool

Mỗi lần mở cửa sổ dòng lệnh mới, bạn phải vào đúng thư mục và bật môi trường ảo (dòng lệnh sẽ có `(.venv)` ở đầu).

**Windows (PowerShell)**

```powershell
cd $HOME\Desktop\t-i-li-u
python -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

Nếu PowerShell chặn lệnh Activate, chạy một lần:

```powershell
Set-ExecutionPolicy -Scope CurrentUser RemoteSigned
```

rồi chạy lại `.venv\Scripts\Activate.ps1`.

**macOS / Linux**

```bash
cd ~/Desktop/t-i-li-u
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

## 4. Tạo bot Telegram và lấy 2 mã

### Mã bot (token)

1. Mở Telegram, tìm **@BotFather** (có dấu tích xanh).
2. Nhắn `/newbot`.
3. BotFather hỏi tên. Gõ tên bất kỳ, ví dụ `Canh bao gia`.
4. BotFather hỏi username. Username phải kết thúc bằng `bot`, ví dụ `canhbaogia_cua_ban_bot`.
5. BotFather trả một dòng token, dạng `7123456789:AAHxxxxxxxx`. Bấm để copy. Giữ kín token này.

### Mã cuộc trò chuyện (chat id)

1. Trong Telegram, mở đúng bot vừa tạo và bấm **Start**. Nếu không thấy nút Start, nhắn `/start`.
2. Nhắn thêm một tin, ví dụ `xin chao`.
3. Mở trình duyệt, dán địa chỉ này (thay token của bạn vào, không có dấu cách):

```text
https://api.telegram.org/bot7123456789:AAHxxxxxxxx/getUpdates
```

4. Trang hiện chữ JSON. Tìm `"chat":{"id":` và lấy con số ngay sau đó, ví dụ `5987654321`. Đó là chat id của bạn.

Nếu trang chỉ có `{"ok":true,"result":[]}` thì bot chưa nhận tin. Quay lại Telegram, nhắn `/start` thêm lần nữa, rồi tải lại trang.

## 5. Điền file cấu hình

Trong thư mục `t-i-li-u`, copy file mẫu thành `.env`.

**Windows**

```powershell
copy .env.example .env
notepad .env
```

**macOS / Linux**

```bash
cp .env.example .env
open -e .env
```

Trên Linux dùng `nano .env`.

Sửa hai dòng đầu. Không thêm dấu nháy, không thêm khoảng trắng:

```text
TELEGRAM_BOT_TOKEN=7123456789:AAHxxxxxxxx
TELEGRAM_CHAT_ID=5987654321
```

Dòng `SPREAD_THRESHOLD_PCT=5` nghĩa là báo khi lệch từ 5%. Cứ để nguyên các dòng còn lại. Lưu file và đóng Notepad.

## 6. Chạy thử một vòng

Cửa sổ dòng lệnh phải đang ở thư mục `t-i-li-u` và có `(.venv)` ở đầu. Chưa có thì làm lại bước 3.

```powershell
python -m spread_alert --once
```

Đợi khoảng một phút. Tool đang tải giá, chưa bị treo.

Khi xong bạn sẽ thấy các dòng kiểu:

```text
Vũ trụ: 5000 hợp đồng trên 36 chain
Đối chiếu BTC Binance/ethereum: ... lệch -0.05%
Đối chiếu ETH Binance/ethereum: ... lệch -0.09%
```

BTC, ETH, SOL lệch quanh 0% là tool đang đọc đúng giá. Coin lệch từ 5% được ghi trong cửa sổ và gửi vào Telegram.

Tin đầu trên Telegram có dạng `Đã bật theo dõi` chỉ khi bạn chạy lệnh liên tục ở bước 7. Lệnh `--once` gửi từng cơ hội lệch từ 5%, không gửi tin khởi động.

## 7. Chạy liên tục (một lệnh, dùng hằng ngày)

Mở PowerShell và dán đúng một dòng này. Cửa sổ tự quét hết vòng này tới vòng sau, không cần lệnh thứ hai.

```powershell
cd $HOME\Desktop\t-i-li-u; .\chay.bat
```

Vòng đầu quét mọi hợp đồng, thường khoảng 45 giây đến 1 phút. Các vòng sau chỉ hỏi lại pool đã có giá, nên ngắn hơn nhiều. Mỗi 10 phút tool quét đủ một lần để bắt pool mới. Không tăng `DEX_REQUESTS_PER_SEC` quá 5: DexScreener sẽ tạm khóa và vòng quét chậm hơn.

Telegram nhận tin `Đã bật theo dõi chênh lệch DEX / CEX`. Chỉ báo khi đường đi dùng được: pool DEX và sàn CEX cùng một mạng, và lệnh đó rút được hoặc nạp được trên đúng mạng đó. Hai sàn CEX cũng được so với nhau khi cùng mạng, sàn rẻ rút được và sàn đắt nạp được. Cùng một coin trên hai pool DEX cũng được so: mua chain đang rẻ, bán chain đang đắt. Ví dụ ETH trên Base thấp hơn ETH trên Ethereum thì tin ghi rõ hai chain. Dòng cầu chỉ ghi cầu đang nhận đúng hợp đồng đó. Không có cầu nào nhận thì không gửi tin, và không đưa link cầu chung. Khác mạng, bị khóa, hoặc sàn không công bố trạng thái thì bỏ qua. Mua trên DEX rồi bán lên CEX chỉ được báo khi sàn đang cho nạp đúng chain của pool. Mua trên CEX rồi bán ra DEX chỉ được báo khi sàn đang cho rút đúng chain đó, và dòng `CEX cho rút cùng chain` hiện chữ xanh. Không rút hoặc không nạp được thì không báo. Mỗi coin báo khi lệch đạt 5%. Vòng sau nếu vẫn quanh mức đó thì không báo lại. Chỉ báo lại khi lệch tăng thêm 5% so với lần vừa báo: 5% rồi thì lần sau là 10%, rồi 15%. Mức đã báo được ghi vào file `.alerted-coins.txt`, nên tắt tool rồi chạy lại vẫn không báo lại đúng mức cũ. Muốn xóa bộ nhớ thì tắt tool, xóa file đó, rồi chạy lại.

Muốn dừng: bấm vào cửa sổ đang chạy rồi nhấn `Ctrl + C`.

Ngày hôm sau cũng chỉ dán lại đúng dòng đó. Không cần bật `.venv` và không cần `pip install` lại.

## 8. Đọc một tin nhắn

`Mua Gate.io → bán Uniswap (Ethereum)` nghĩa là giá mua trên Gate đang thấp hơn giá pool. `Mua Aerodrome (Base) → bán Uniswap (Ethereum)` là cùng một coin, pool Base đang rẻ hơn pool Ethereum. Dòng cầu chỉ xuất hiện khi cầu đó đang chuyển được đúng hợp đồng, kèm trang của cầu. Không có cầu thì không có tin. Dòng `Liquidity DEX` là tổng thanh khoản của pool, kèm số coin đang nằm trong pool và vol DEX 24 giờ. Khi tra được tax, tin luôn ghi `Tax DEX` kèm số phần trăm mua, bán và chuyển, kể cả 0%. Không tra được thì không có dòng này. Dòng `Chain DEX` ghi chain của pool DEX. Chữ xanh là cùng chain với sàn CEX. Chữ đỏ là khác chain. Dòng Rút và Nạp vẫn xanh khi đang mở, đỏ khi đang khóa. Giá CEX trong tin là giá khớp gần nhất trên trang sàn. Lệnh chỉ vài đô ở đầu sổ, hoặc một giá nằm ngoài biên độ trong ngày, không được dùng. Với KuCoin, tool đọc lại giá này ngay trước khi gửi. Chênh lệch phải còn ở lần lấy giá kế tiếp mới gửi Telegram, nên tin thật có thể chậm khoảng một vòng quét. Chưa trừ phí rút coin, phí gas, và trượt giá khi mua số lượng lớn. Hợp đồng trong tin là địa chỉ đầy đủ, nằm một mình trên một dòng. Bấm vào dòng đó là copy. Hãy tự kiểm tra pool và hợp đồng trước khi đặt lệnh.

## Việc hay gặp

| Bạn thấy | Cách xử lý |
| --- | --- |
| `python` không được nhận | Cài lại Python và bật **Add python.exe to PATH**. Đóng rồi mở lại PowerShell. |
| Không có `(.venv)` ở đầu dòng | Chạy lại lệnh Activate ở bước 3. |
| `Chưa có TELEGRAM_BOT_TOKEN` | File `.env` chưa điền, hoặc bạn đang đứng sai thư mục. |
| Telegram không tới, log có `Không gửi được Telegram` | Token hoặc chat id sai. Làm lại bước 4 và 5. Nhắn `/start` cho bot trước. |
| `{"ok":true,"result":[]}` khi mở getUpdates | Nhắn `/start` cho bot, rồi tải lại trang. |
| Bybit bị bỏ qua | Một số mạng chặn Bybit. Các sàn khác vẫn quét. |

Muốn mỗi vòng ngắn hơn, mở `.env` và thêm dòng này (xóa dấu `#` nếu dòng đã có sẵn):

```text
CHAINS=ethereum,bsc,solana,base,arbitrum
```

Lưu file, dừng tool bằng `Ctrl + C`, rồi chạy lại.
