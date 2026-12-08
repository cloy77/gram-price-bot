"""Gram Price — Telegram-бот, который каждые 5 минут присылает курс GRAM.

Курс берётся из DexScreener (бесплатно, без ключа): пара GRAM на блокчейне TON
с наибольшей ликвидностью. Чтобы брать курс конкретного токена, укажите его
адрес в GRAM_TOKEN_ADDRESS.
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
TOKEN_ADDRESS = os.getenv("GRAM_TOKEN_ADDRESS", "").strip()
TOKEN_SYMBOL = os.getenv("GRAM_SYMBOL", "GRAM").strip().upper()
CHAIN = os.getenv("GRAM_CHAIN", "ton").strip().lower()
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

async def fetch_price(session: aiohttp.ClientSession) -> dict:
    """Возвращает данные по самой ликвидной паре GRAM."""
    if TOKEN_ADDRESS:
        url = f"https://api.dexscreener.com/tokens/v1/{CHAIN}/{TOKEN_ADDRESS}"
    else:
        url = f"https://api.dexscreener.com/latest/dex/search?q={TOKEN_SYMBOL}"

    async with session.get(url, timeout=aiohttp.ClientTimeout(total=20)) as r:
        r.raise_for_status()
        data = await r.json()

    pairs = data if isinstance(data, list) else data.get("pairs") or []
    pairs = [
        p for p in pairs
        if p.get("chainId") == CHAIN
        and p.get("baseToken", {}).get("symbol", "").upper() == TOKEN_SYMBOL
        and p.get("priceUsd")
    ]
    if not pairs:
        raise RuntimeError("пара GRAM не найдена")

    best = max(pairs, key=lambda p: (p.get("liquidity") or {}).get("usd") or 0)
    return {
        "price": float(best["priceUsd"]),
        "change_h1": (best.get("priceChange") or {}).get("h1"),
        "change_h24": (best.get("priceChange") or {}).get("h24"),
        "volume_h24": (best.get("volume") or {}).get("h24"),
        "url": best.get("url"),
    }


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
        return "⚠️ Не удалось получить курс GRAM, попробую позже."


# ---------- команды ----------

@dp.message(CommandStart())
async def cmd_start(message: Message) -> None:
    subscribers.add(message.chat.id)
    save_subs(subscribers)
    await message.answer(
        "Привет! Я <b>Gram Price</b> 💎\n"
        "Буду присылать курс GRAM каждые 5 минут.\n\n"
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
        BotCommand(command="price", description="Курс GRAM сейчас"),
        BotCommand(command="start", description="Подписаться на курс"),
        BotCommand(command="stop", description="Отписаться"),
    ])
    asyncio.create_task(broadcaster(bot))
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
