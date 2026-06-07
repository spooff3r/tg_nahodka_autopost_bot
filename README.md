# TG AutoPost Bot (WB + Ozon)

��� ��������� ������ �� ����� � (�����������) ����, ������ ������� ���� � ��������� � �����.

## ��� �����
- ��������� ������: Wildberries, Ozon.
- ����� `��������`, `��������`, `����` �� ��������.
- ���� �������� �������, ��������� ��������� ���������� �����������.
- ���� ���� �� ������� �������: ����� ���� �������� � ����� �� 2.
- ������:
  - `AUTO_PUBLISH=false` � ������������ + ������ ����������.
  - `AUTO_PUBLISH=true` � ����� ������ � �����.

## ����� �� ������
���� ����� ���� ��� ��� ������� � ����. ������������� ����� ������������� ����� ����� @BotFather � ������������ �����.

## ���������
```powershell
cd d:\tg_autopost_bot
python -m venv .venv
.\.venv\Scripts\activate
pip install -r requirements.txt
python -m playwright install chromium
```

## ������
1. �������� `.env.example` � `.env`
2. ������� ��������:

```env
BOT_TOKEN=...
CHANNEL_ID=@test_nahodka12
AUTO_PUBLISH=false
POST_INCLUDE_SOURCE_URL=false`r`nPROXY_URL=
```

## ������
```powershell
cd d:\tg_autopost_bot
.\.venv\Scripts\activate
python bot.py
```

## ������ ��������� ����
```text
https://www.wildberries.ru/catalog/123456789/detail.aspx 2890
```
���
```text
https://www.ozon.ru/product/.../
```
(� ���� ������ ���� = ���� �������� / 2)

## ���������� �� ������ WB/Ozon
- ������������ ������, ������ user-agent � ��������� �������� �� ������.
- ������ �������� ����� �������� ����������� ������� � IP; ��� ���������� �������� ��� ������ ��������.
- ��� ������������ ������������ ��������� �� ������� � ������� ������� � ����������� IP.


## Proxy setup (for WB anti-bot)
If WB returns 403/498, configure proxy in .env.

Supported formats:
- PROXY_URL=http://user:pass@host:port`r
- PROXY_URL=socks5://user:pass@host:port`r
- PROXY_URL=host:port:user:pass (will be auto-converted to http URL)


## DOM ingest mode (works around WB 498)
If direct parsing is blocked, use browser DOM extraction.

1) Install Tampermonkey in Chrome/Edge.
2) Import `wb_ozon_dom_to_bot.user.js`.
3) Start bot and send `/start` in Telegram once.
4) Open product page on WB/Ozon and click `Отправить в бота` button.
5) Bot receives preview and posts to channel.

Local endpoint used by script: `http://127.0.0.1:8787/ingest`.

Use TELEGRAM_PROXY_URL if api.telegram.org is blocked for Python process.

