# Kino Bot for Koyeb

## Deploy
- Service type: Worker
- Run command: `python main.py`

## Environment Variables
- `BOT_TOKEN` = Telegram bot token
- `ADMINS` = admin user id lar, vergul bilan. Masalan: `123456789,987654321`
- `DB_NAME` = `/data/kino_bot.db`

## Volume
SQLite saqlanishi uchun Koyeb volume ulang va mount path ni `/data` qiling.

## Kanal qo'shish
Kanal ID sifatida faqat:
- `@kanal_username`
- yoki `-100xxxxxxxxxx`

misollaridan foydalaning.
