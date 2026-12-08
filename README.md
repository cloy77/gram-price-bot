# Gram Price — Telegram-бот с курсом GRAM

Каждые 5 минут присылает курс GRAM (TON) подписчикам и, по желанию, в канал.

Команды: `/start` — подписаться, `/price` — курс сейчас, `/stop` — отписаться.

## 1. Создать бота
1. Откройте @BotFather → `/newbot`.
2. Имя: `Gram Price`, username — например `gram_price_bot` (должен оканчиваться на `bot`).
3. Скопируйте токен.

## 2. Запустить
```bash
pip install -r requirements.txt
cp .env.example .env      # вставьте BOT_TOKEN в .env
python bot.py
```

## 3. Деплой на Render
1. Загрузите эту папку в репозиторий GitHub (без файла `.env`!).
2. render.com → **New → Web Service** → выберите репозиторий.
3. Настройки:
   - Runtime: **Python 3**
   - Build Command: `pip install -r requirements.txt`
   - Start Command: `python3 bot.py`
   - Instance Type: **Free**
4. **Environment → Add Environment Variable**: `BOT_TOKEN` = токен от @BotFather.
5. **Create Web Service**. В логах должно появиться `Start polling`.

### Чтобы бесплатный Render не засыпал
Бесплатный Web Service засыпает через 15 минут без HTTP-запросов, и бот перестаёт слать курс.
Бот отвечает на адрес сервиса (`https://<имя>.onrender.com/`), поэтому:
- uptimerobot.com → New Monitor → HTTP(s) → адрес сервиса → интервал 5 минут.

Либо платный вариант без засыпания: **Background Worker** (~$7/мес), команда та же.

Важно: на бесплатном плане диск не сохраняется — после перезапуска список подписчиков
обнуляется, и пользователям нужно снова нажать /start.

## Настройки (.env)
- `CHANNEL_ID` — канал для автопостинга (бот должен быть админом канала).
- `GRAM_TOKEN_ADDRESS` — адрес контракта, если нужен курс конкретного токена GRAM.
- `INTERVAL_SECONDS` — интервал (по умолчанию 300 = 5 минут).

Курс: DexScreener API, самая ликвидная пара GRAM на TON.
