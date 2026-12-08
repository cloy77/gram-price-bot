"""Gram Price — Telegram-бот, который каждые 5 минут присылает курс TON (Toncoin).

Курс берётся из CoinGecko (бесплатно, без ключа); если он недоступен — из OKX.
"""

import asyncio
import json
import logging
import os
from datetime import datetime, timezone
from pathlib import Path

import aiohttp
from aiohttp import web
from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.exceptions import TelegramForbiddenError
from aiogram.filters import Command, CommandStart
from aiogram.types import BotCommand, Message
from dotenv import load_dotenv

load_dotenv()

BOT_TOKEN = os.environ["BOT_TOKEN"]
CHANNEL_ID = os.getenv("CHANNEL_ID", "").strip()  # необязательно: @канал или -100…
TOKEN_SYMBOL = "TON"
INTERVAL = int(os.getenv("INTERVAL_SECONDS", "300"))  # 5 минут
SUBS_FILE = Path(os.getenv("SUBSCRIBERS_FILE", "subscribers.json"))

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("gram-price")

dp = Dispatcher()


# ---------- подписчики ----------

def load_subs() -> set[int]:
    if SUBS_FILE.exists():
        return set(json.loads(SUBS_FILE.read_text()))
    return set()


def save_subs(subs: set[int]) -> None:
    SUBS_FILE.write_text(json.dumps(sorted(subs)))


subscribers = load_subs()


# ---------- курс ----------

async def _get_json(session: aiohttp.ClientSession, url: str):
    async with session.get(url, timeout=aiohttp.ClientTimeout(total=20)) as r:
        r.raise_for_status()
        return await r.json()


async def fetch_coingecko(session: aiohttp.ClientSession) -> dict:
    data = await _get_json(
        session,
        "https://api.coingecko.com/api/v3/coins/markets"
        "?vs_currency=usd&ids=the-open-network&price_change_percentage=1h,24h",
    )
    c = data[0]
    return {
        "price": float(c["current_price"]),
        "change_h1": c.get("price_change_percentage_1h_in_currency"),
        "change_h24": c.get("price_change_percentage_24h_in_currency"),
        "volume_h24": c.get("total_volume"),
        "url": "https://www.coingecko.com/en/coins/toncoin",
    }


async def fetch_okx(session: aiohttp.ClientSession) -> dict:
    data = await _get_json(session, "https://www.okx.com/api/v5/market/ticker?instId=TON-USDT")
    t = data["data"][0]
    last, open24 = float(t["last"]), float(t["open24h"])
    return {
        "price": last,
        "change_h1": None,
        "change_h24": (last - open24) / open24 * 100 if open24 else None,
        "volume_h24": float(t["volCcy24h"]),
        "url": "https://www.okx.com/trade-spot/ton-usdt",
    }


async def fetch_price(session: aiohttp.ClientSession) -> dict:
    """Курс TON в долларах: сначала CoinGecko, при ошибке — OKX."""
    try:
        return await fetch_coingecko(session)
    except Exception as e:
        log.warning("CoinGecko недоступен (%s), беру курс с OKX", e)
        return await fetch_okx(session)


def fmt_price(p: float) -> str:
    if p >= 1:
        return f"{p:,.4f}"
    return f"{p:.8f}".rstrip("0").rstrip(".")


def fmt_change(v) -> str:
    if v is None:
        return "—"
    arrow = "🟢" if v > 0 else "🔴" if v < 0 else "⚪"
    return f"{arrow} {v:+.2f}%"


def format_message(info: dict) -> str:
    now = datetime.now(timezone.utc).strftime("%H:%M UTC")
    lines = [
        f"💎 <b>{TOKEN_SYMBOL}</b>: <b>${fmt_price(info['price'])}</b>",
        f"1 ч: {fmt_change(info['change_h1'])}",
        f"24 ч: {fmt_change(info['change_h24'])}",
    ]
    if info.get("volume_h24"):
        lines.append(f"Объём 24 ч: ${info['volume_h24']:,.0f}")
    if info.get("url"):
        lines.append(f'<a href="{info["url"]}">График</a> · {now}')
    else:
        lines.append(now)
    return "\n".join(lines)


async def get_text(session: aiohttp.ClientSession) -> str:
    try:
        return format_message(await fetch_price(session))
    except Exception as e:  # сеть, API, формат ответа
        log.warning("не удалось получить курс: %s", e)
        return "⚠️ Не удалось получить курс TON, попробую позже."


# ---------- команды ----------

@dp.message(CommandStart())
async def cmd_start(message: Message) -> None:
    subscribers.add(message.chat.id)
    save_subs(subscribers)
    await message.answer(
        "Привет! Я <b>Gram Price</b> 💎\n"
        "Буду присылать курс TON каждые 5 минут.\n\n"
        "/price — курс прямо сейчас\n"
        "/stop — отписаться"
    )
    async with aiohttp.ClientSession() as s:
        await message.answer(await get_text(s), disable_web_page_preview=True)


@dp.message(Command("stop"))
async def cmd_stop(message: Message) -> None:
    subscribers.discard(message.chat.id)
    save_subs(subscribers)
    await message.answer("Вы отписались. Чтобы снова получать курс — /start")


@dp.message(Command("price"))
async def cmd_price(message: Message) -> None:
    async with aiohttp.ClientSession() as s:
        await message.answer(await get_text(s), disable_web_page_preview=True)


# ---------- рассылка каждые 5 минут ----------

async def broadcaster(bot: Bot) -> None:
    async with aiohttp.ClientSession() as session:
        while True:
            await asyncio.sleep(INTERVAL)
            text = await get_text(session)
            targets = list(subscribers) + ([CHANNEL_ID] if CHANNEL_ID else [])
            for chat_id in targets:
                try:
                    await bot.send_message(chat_id, text, disable_web_page_preview=True)
                except TelegramForbiddenError:  # пользователь заблокировал бота
                    subscribers.discard(chat_id)
                    save_subs(subscribers)
                except Exception as e:
                    log.warning("не отправлено в %s: %s", chat_id, e)
                await asyncio.sleep(0.05)  # не упираться в лимиты Telegram
            log.info("курс отправлен в %d чатов", len(targets))


async def start_health_server() -> None:
    """Render Web Service ждёт HTTP-порт; отвечаем «ok», чтобы сервис считался живым."""
    port = os.getenv("PORT")
    if not port:
        return
    app = web.Application()
    app.router.add_get("/", lambda r: web.Response(text="Gram Price bot is running"))
    runner = web.AppRunner(app)
    await runner.setup()
    await web.TCPSite(runner, "0.0.0.0", int(port)).start()
    log.info("health-сервер на порту %s", port)


async def main() -> None:
    await start_health_server()
    bot = Bot(BOT_TOKEN, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
    await bot.set_my_commands([
        BotCommand(command="price", description="Курс TON сейчас"),
        BotCommand(command="start", description="Подписаться на курс"),
        BotCommand(command="stop", description="Отписаться"),
    ])
    asyncio.create_task(broadcaster(bot))
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
