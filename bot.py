"""Gram Price — Telegram-бот, который каждые 5 минут присылает курс TON (Toncoin).

Курс берётся из бесплатных API без ключа: CoinGecko, KuCoin, Gate, Kraken,
CryptoCompare, OKX — по очереди, пока один не ответит.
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

HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; GramPriceBot/1.0)", "Accept": "application/json"}


async def _get_json(session: aiohttp.ClientSession, url: str):
    async with session.get(url, headers=HEADERS, timeout=aiohttp.ClientTimeout(total=15)) as r:
        r.raise_for_status()
        return await r.json(content_type=None)


def _pct(last: float, base: float):
    return (last - base) / base * 100 if base else None


async def fetch_coingecko(session):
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


async def fetch_kucoin(session):
    d = (await _get_json(session, "https://api.kucoin.com/api/v1/market/stats?symbol=TON-USDT"))["data"]
    return {
        "price": float(d["last"]),
        "change_h1": None,
        "change_h24": float(d["changeRate"]) * 100,
        "volume_h24": float(d["volValue"]),
        "url": "https://www.kucoin.com/trade/TON-USDT",
    }


async def fetch_gate(session):
    d = (await _get_json(session, "https://api.gateio.ws/api/v4/spot/tickers?currency_pair=TON_USDT"))[0]
    return {
        "price": float(d["last"]),
        "change_h1": None,
        "change_h24": float(d["change_percentage"]),
        "volume_h24": float(d["quote_volume"]),
        "url": "https://www.gate.io/trade/TON_USDT",
    }


async def fetch_kraken(session):
    res = (await _get_json(session, "https://api.kraken.com/0/public/Ticker?pair=TONUSD"))["result"]
    t = next(iter(res.values()))
    last, opn = float(t["c"][0]), float(t["o"])
    return {
        "price": last,
        "change_h1": None,
        "change_h24": _pct(last, opn),
        "volume_h24": float(t["v"][1]) * last,
        "url": "https://pro.kraken.com/app/trade/ton-usd",
    }


async def fetch_cryptocompare(session):
    d = await _get_json(session, "https://min-api.cryptocompare.com/data/pricemultifull?fsyms=TON&tsyms=USD")
    r = d["RAW"]["TON"]["USD"]
    return {
        "price": float(r["PRICE"]),
        "change_h1": r.get("CHANGEPCTHOUR"),
        "change_h24": r.get("CHANGEPCT24HOUR"),
        "volume_h24": r.get("TOTALVOLUME24HTO"),
        "url": None,
    }


async def fetch_okx(session):
    t = (await _get_json(session, "https://www.okx.com/api/v5/market/ticker?instId=TON-USDT"))["data"][0]
    last = float(t["last"])
    return {
        "price": last,
        "change_h1": None,
        "change_h24": _pct(last, float(t["open24h"])),
        "volume_h24": float(t["volCcy24h"]),
        "url": "https://www.okx.com/trade-spot/ton-usdt",
    }


SOURCES = [
    ("CoinGecko", fetch_coingecko),
    ("KuCoin", fetch_kucoin),
    ("Gate", fetch_gate),
    ("Kraken", fetch_kraken),
    ("CryptoCompare", fetch_cryptocompare),
    ("OKX", fetch_okx),
]
_last_ok = 0  # с какого источника начинать: последний сработавший


async def fetch_price(session: aiohttp.ClientSession) -> dict:
    """Курс TON в долларах: пробуем источники по очереди, пока один не ответит."""
    global _last_ok
    errors = []
    n = len(SOURCES)
    for i in range(n):
        idx = (_last_ok + i) % n
        name, fn = SOURCES[idx]
        try:
            info = await fn(session)
            if not info["price"] or info["price"] <= 0:
                raise ValueError("пустая цена")
            _last_ok = idx
            log.info("курс TON с %s: %s", name, info["price"])
            return info
        except Exception as e:
            errors.append(f"{name}: {type(e).__name__} {e}")
    raise RuntimeError("все источники недоступны — " + "; ".join(errors))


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
