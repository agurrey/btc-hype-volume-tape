#!/usr/bin/env python3
import asyncio
import fcntl
import json
import sqlite3
import subprocess
import time
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from statistics import median

import websockets
from aiohttp import WSMsgType, web

ROOT = Path(__file__).resolve().parent
DATA = ROOT / "data"
DATABASE = DATA / "btc_tape.db"
LOCK_FILE = DATA / "app.lock"
HOST = "127.0.0.1"
PORT = 8791
MINUTE_MS = 60_000
PERIOD = 20
LEVELS = (3.5, 5.0, 8.0)
THRESHOLD = LEVELS[0]
WARMUP_BARS = PERIOD
KRAKEN_WS = "wss://ws.kraken.com/v2"
KRAKEN_OHLC = "https://api.kraken.com/0/public/OHLC"
KRAKEN_SYMBOL = "BTC/USD"
KRAKEN_PAIR = "XBTUSD"
HYPERLIQUID_WS = "wss://api.hyperliquid.xyz/ws"
HYPERLIQUID_INFO = "https://api.hyperliquid.xyz/info"
COINS = {"KRAKEN": "BTC", "HYPERLIQUID": "HYPE"}
SOUNDS = {
    3.5: ROOT / "sounds" / "volume.wav",
    5.0: ROOT / "sounds" / "volume-strong.wav",
    8.0: ROOT / "sounds" / "volume-extreme.wav",
}


def log(message):
    print(f"{datetime.now().strftime('%H:%M:%S')} · {message}", flush=True)


def parse_time(value):
    return int(datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp() * 1000)


def fetch_json(url, body=None, params=None):
    if params:
        url += "?" + urllib.parse.urlencode(params)
    data = json.dumps(body).encode() if body is not None else None
    headers = {"User-Agent": "btc-hype-volume-tape/1.0"}
    if data is not None:
        headers["Content-Type"] = "application/json"
    request = urllib.request.Request(url, data=data, headers=headers)
    with urllib.request.urlopen(request, timeout=20) as response:
        return json.load(response)


def new_bar(bar_open, price):
    return {
        "bar_open": bar_open,
        "price": float(price),
        "volume": 0.0,
        "buy_volume": 0.0,
        "sell_volume": 0.0,
        "delta": 0.0,
        "notional": 0.0,
    }


class MinuteMarket:
    def __init__(self):
        self.closed_bars = []
        self.current = None
        self.bar_open = None
        self.synced_at = 0

    def start(self, bar_open, price, closed_bars=None):
        self.closed_bars = list(closed_bars or [])[-500:]
        self.bar_open = bar_open
        self.current = new_bar(bar_open, price)

    def add_trade(self, price, size, side, time_ms):
        price = float(price)
        size = float(size)
        trade_bar = time_ms // MINUTE_MS * MINUTE_MS
        if self.current is None:
            self.start(trade_bar, price)
        if trade_bar < self.bar_open:
            return []

        closed = []
        if trade_bar > self.bar_open:
            closed.append(self.current)
            for missing_bar in range(self.bar_open + MINUTE_MS, trade_bar, MINUTE_MS):
                closed.append(new_bar(missing_bar, self.current["price"]))
            self.closed_bars.extend(closed)
            self.closed_bars = self.closed_bars[-500:]
            self.start(trade_bar, price, self.closed_bars)

        self.current["price"] = price
        self.current["volume"] += size
        self.current["notional"] += size * price
        if side in ("buy", "B"):
            self.current["buy_volume"] += size
            self.current["delta"] += size
        else:
            self.current["sell_volume"] += size
            self.current["delta"] -= size
        return closed

    def values(self):
        if self.current is None or len(self.closed_bars) < PERIOD:
            return None
        reference = median(bar["volume"] for bar in self.closed_bars[-PERIOD:])
        if reference <= 0:
            return None
        return {
            "rvol": self.current["volume"] / reference,
            "delta": self.current["delta"],
            "volume": self.current["volume"],
            "notional": self.current["notional"],
            "price": self.current["price"],
        }

    @property
    def warmup(self):
        return min(WARMUP_BARS, len(self.closed_bars))


def delta_direction(delta, volume):
    dominance = delta / volume if volume > 0 else 0.0
    if dominance >= 0.15:
        return "positive"
    if dominance <= -0.15:
        return "negative"
    return "neutral"


class VolumeAlert:
    def __init__(self, venue):
        self.venue = venue
        self.bar_open = None
        self.fired = set()

    def sync(self, market):
        values = market.values()
        self.bar_open = market.bar_open
        self.fired = {
            level for level in LEVELS
            if values is not None and values["rvol"] >= level
        }

    def update(self, market):
        if market.bar_open != self.bar_open:
            self.bar_open = market.bar_open
            self.fired.clear()
        values = market.values()
        if values is None:
            return []
        crossed = [
            level for level in LEVELS
            if values["rvol"] >= level and level not in self.fired
        ]
        if not crossed:
            return []
        self.fired.update(crossed)
        level = max(crossed)
        return [{
            "id": f"{self.venue}:{market.bar_open}:volume",
            "kind": "volume",
            "venue": self.venue,
            "bar_open": market.bar_open,
            "time": int(time.time() * 1000),
            "direction": delta_direction(values["delta"], values["volume"]),
            "dominance": values["delta"] / values["volume"],
            "level": level,
            **values,
        }]


class TapeStore:
    def __init__(self, path):
        self.connection = sqlite3.connect(path)
        self.connection.execute("""
            CREATE TABLE IF NOT EXISTS bars (
                venue TEXT NOT NULL,
                bar_open INTEGER NOT NULL,
                price REAL NOT NULL,
                volume REAL NOT NULL,
                buy_volume REAL NOT NULL,
                sell_volume REAL NOT NULL,
                delta REAL NOT NULL,
                notional REAL NOT NULL,
                PRIMARY KEY (venue, bar_open)
            )
        """)
        self.connection.execute("""
            CREATE TABLE IF NOT EXISTS alerts (
                id TEXT PRIMARY KEY,
                time_ms INTEGER NOT NULL,
                payload TEXT NOT NULL
            )
        """)
        self.connection.commit()

    def load_bars(self, venue):
        rows = self.connection.execute(
            """SELECT bar_open, price, volume, buy_volume, sell_volume, delta, notional
            FROM bars WHERE venue = ? ORDER BY bar_open DESC LIMIT 500""",
            (venue,),
        ).fetchall()
        keys = ("bar_open", "price", "volume", "buy_volume", "sell_volume", "delta", "notional")
        return [dict(zip(keys, row)) for row in reversed(rows)]

    def save_bar(self, venue, bar):
        self.connection.execute(
            """INSERT OR REPLACE INTO bars
            (venue, bar_open, price, volume, buy_volume, sell_volume, delta, notional)
            VALUES (:venue, :bar_open, :price, :volume, :buy_volume, :sell_volume, :delta, :notional)""",
            {"venue": venue, **bar},
        )
        self.connection.commit()

    def replace_bars(self, venue, bars):
        self.connection.execute("DELETE FROM bars WHERE venue = ?", (venue,))
        self.connection.executemany(
            """INSERT INTO bars
            (venue, bar_open, price, volume, buy_volume, sell_volume, delta, notional)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
            [
                (
                    venue,
                    bar["bar_open"],
                    bar["price"],
                    bar["volume"],
                    bar["buy_volume"],
                    bar["sell_volume"],
                    bar["delta"],
                    bar["notional"],
                )
                for bar in bars[-500:]
            ],
        )
        self.connection.commit()

    def load_alerts(self):
        rows = self.connection.execute(
            "SELECT payload FROM alerts ORDER BY time_ms DESC LIMIT 200"
        ).fetchall()
        return [json.loads(row[0]) for row in rows]

    def add_alert(self, alert):
        self.connection.execute(
            """INSERT INTO alerts (id, time_ms, payload) VALUES (?, ?, ?)
            ON CONFLICT(id) DO UPDATE SET time_ms = excluded.time_ms, payload = excluded.payload""",
            (alert["id"], alert["time"], json.dumps(alert)),
        )
        self.connection.execute("DELETE FROM alerts WHERE time_ms NOT IN (SELECT time_ms FROM alerts ORDER BY time_ms DESC LIMIT 500)")
        self.connection.commit()


def fetch_kraken_candles():
    data = fetch_json(KRAKEN_OHLC, params={"pair": KRAKEN_PAIR, "interval": 1})
    if data.get("error"):
        raise RuntimeError(", ".join(data["error"]))
    raw = next((value for value in data.get("result", {}).values() if isinstance(value, list)), [])
    if not raw:
        raise RuntimeError("Kraken no devolvio velas XBTUSD")
    current_bar = int(time.time() * 1000) // MINUTE_MS * MINUTE_MS
    closed = []
    for candle in raw:
        bar_open = int(candle[0]) * 1000
        if bar_open >= current_bar:
            continue
        bar = new_bar(bar_open, candle[4])
        bar["volume"] = float(candle[6])
        bar["notional"] = bar["volume"] * bar["price"]
        closed.append(bar)
    if len(closed) < PERIOD:
        raise RuntimeError("Kraken no devolvio suficientes velas XBTUSD")
    return closed[-500:], float(raw[-1][4])


def kraken_trades(message):
    if message.get("channel") != "trade":
        return []
    return [
        {
            "price": float(trade["price"]),
            "size": float(trade["qty"]),
            "side": trade["side"],
            "time_ms": parse_time(trade["timestamp"]),
        }
        for trade in message.get("data", [])
        if trade.get("symbol") == KRAKEN_SYMBOL
    ]


def fetch_hyperliquid_candles():
    end = int(time.time() * 1000)
    current_bar = end // MINUTE_MS * MINUTE_MS
    data = fetch_json(HYPERLIQUID_INFO, {
        "type": "candleSnapshot",
        "req": {
            "coin": "HYPE",
            "interval": "1m",
            "startTime": current_bar - (PERIOD + 2) * MINUTE_MS,
            "endTime": end,
        },
    })
    if not data:
        raise RuntimeError("Hyperliquid no devolvio velas HYPE")
    closed = []
    for candle in data:
        bar_open = int(candle["t"])
        if bar_open >= current_bar:
            continue
        bar = new_bar(bar_open, candle["c"])
        bar["volume"] = float(candle["v"])
        bar["notional"] = bar["volume"] * bar["price"]
        closed.append(bar)
    if len(closed) < PERIOD:
        raise RuntimeError("Hyperliquid no devolvio suficientes velas HYPE")
    return closed[-500:], float(data[-1]["c"])


def hyperliquid_trades(message):
    if message.get("channel") != "trades":
        return []
    return [
        {
            "price": float(trade["px"]),
            "size": float(trade["sz"]),
            "side": trade["side"],
            "time_ms": int(trade["time"]),
        }
        for trade in message.get("data", [])
        if trade.get("coin") == "HYPE"
    ]


def play_sound(level):
    path = SOUNDS[level]
    if not path.is_file():
        return
    try:
        subprocess.Popen(["paplay", str(path)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except FileNotFoundError:
        log("paplay no esta disponible; alerta solo visual")


class TapeHub:
    def __init__(self):
        self.store = TapeStore(DATABASE)
        self.markets = {venue: MinuteMarket() for venue in COINS}
        self.detectors = {venue: VolumeAlert(venue) for venue in COINS}
        self.connections = {venue: "CONECTANDO" for venue in COINS}
        self.alerts = []
        for alert in self.store.load_alerts():
            if alert.get("venue") in COINS and alert.get("kind") == "volume":
                alert["coin"] = COINS[alert["venue"]]
                alert["dominance"] = alert["delta"] / alert["volume"] if alert["volume"] > 0 else 0.0
                alert["direction"] = delta_direction(alert["delta"], alert["volume"])
                alert["level"] = max((level for level in LEVELS if alert["rvol"] >= level), default=THRESHOLD)
                self.alerts.append(alert)
        self.clients = set()
        self.muted = False
        self.selected_market = "KRAKEN"

    def snapshot(self):
        return {
            "type": "snapshot",
            "threshold": THRESHOLD,
            "levels": LEVELS,
            "period": PERIOD,
            "warmup_target": WARMUP_BARS,
            "muted": self.muted,
            "selected_market": self.selected_market,
            "venues": [
                {
                    "id": venue,
                    "status": self.connections[venue],
                    "warmup": self.markets[venue].warmup,
                    "ready": self.markets[venue].values() is not None,
                }
                for venue in COINS
            ],
            "alerts": self.alerts[:200],
        }

    async def broadcast(self):
        if self.clients:
            message = json.dumps(self.snapshot(), allow_nan=False)
            await asyncio.gather(*(client.send_str(message) for client in list(self.clients)), return_exceptions=True)

    async def set_status(self, venue, status):
        self.connections[venue] = status
        await self.broadcast()

    async def sync_market(self, venue):
        market = MinuteMarket()
        current_bar = int(time.time() * 1000) // MINUTE_MS * MINUTE_MS
        fetch_candles = fetch_kraken_candles if venue == "KRAKEN" else fetch_hyperliquid_candles
        closed, price = await asyncio.to_thread(fetch_candles)
        self.store.replace_bars(venue, closed)
        market.start(current_bar, price, closed)
        market.synced_at = int(time.time() * 1000)
        self.markets[venue] = market
        self.detectors[venue].sync(market)
        log(f"{venue} · sincronizado · warmup {market.warmup}/{WARMUP_BARS}")

    async def process_trade(self, venue, trade):
        market = self.markets[venue]
        if trade["time_ms"] <= market.synced_at:
            return
        closed = market.add_trade(trade["price"], trade["size"], trade["side"], trade["time_ms"])
        for bar in closed:
            self.store.save_bar(venue, bar)
        events = self.detectors[venue].update(market)
        for alert in events:
            alert["coin"] = COINS[venue]
            existing = next((item for item in self.alerts if item["id"] == alert["id"]), None)
            if existing:
                alert["revision"] = existing.get("revision", 0) + 1
            self.alerts = [item for item in self.alerts if item["id"] != alert["id"]]
            self.alerts.insert(0, alert)
            self.alerts = self.alerts[:500]
            self.store.add_alert(alert)
            coin = COINS[venue]
            log(
                f"{venue} · VOLUMEN {alert['level']:g}x · RVOL {alert['rvol']:.2f}x · "
                f"{alert['volume']:.2f} {coin} · DELTA {alert['delta']:+.2f} {coin} "
                f"({alert['dominance']:+.0%}) · ${alert['notional']:,.0f}"
            )
            if self.clients and not self.muted:
                play_sound(alert["level"])
        if closed or events:
            await self.broadcast()

    async def collector(self, venue):
        while True:
            try:
                if venue == "KRAKEN":
                    ws_url = KRAKEN_WS
                    subscription = {
                        "method": "subscribe",
                        "params": {
                            "channel": "trade",
                            "symbol": [KRAKEN_SYMBOL],
                            "snapshot": False,
                        },
                    }
                    parse_trades = kraken_trades
                else:
                    ws_url = HYPERLIQUID_WS
                    subscription = {
                        "method": "subscribe",
                        "subscription": {"type": "trades", "coin": "HYPE"},
                    }
                    parse_trades = hyperliquid_trades
                async with websockets.connect(
                    ws_url,
                    open_timeout=15,
                    close_timeout=3,
                    ping_interval=20,
                    ping_timeout=20,
                ) as ws:
                    await ws.send(json.dumps(subscription))
                    await self.set_status(venue, "SINCRONIZANDO")
                    await self.sync_market(venue)
                    await self.set_status(venue, "EN VIVO")
                    async for raw in ws:
                        message = json.loads(raw)
                        if message.get("success") is False or message.get("type") == "error" or message.get("channel") == "error":
                            raise RuntimeError(message.get("error") or message.get("data") or message.get("message", "Error de suscripcion"))
                        for trade in parse_trades(message):
                            await self.process_trade(venue, trade)
            except asyncio.CancelledError:
                raise
            except Exception as error:
                log(f"{venue} · conexion interrumpida: {error}. Reintentando...")
                await self.set_status(venue, "RECONECTANDO")
                await asyncio.sleep(3)

    async def websocket(self, request):
        client = web.WebSocketResponse(heartbeat=20)
        await client.prepare(request)
        self.clients.add(client)
        await client.send_str(json.dumps(self.snapshot(), allow_nan=False))
        try:
            async for message in client:
                if message.type != WSMsgType.TEXT:
                    continue
                data = json.loads(message.data)
                if data.get("type") == "config":
                    changed = False
                    if "muted" in data:
                        self.muted = bool(data["muted"])
                        changed = True
                    if data.get("market") in COINS:
                        self.selected_market = data["market"]
                        changed = True
                    if changed:
                        await self.broadcast()
        finally:
            self.clients.discard(client)
        return client


async def main():
    DATA.mkdir(exist_ok=True)
    lock_handle = LOCK_FILE.open("w")
    try:
        fcntl.flock(lock_handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        log("El tape ya esta en ejecucion")
        return

    hub = TapeHub()
    app = web.Application()
    app.router.add_get("/", lambda request: web.FileResponse(ROOT / "index.html"))
    app.router.add_get("/app.js", lambda request: web.FileResponse(ROOT / "app.js"))
    app.router.add_get("/styles.css", lambda request: web.FileResponse(ROOT / "styles.css"))
    app.router.add_get("/ws", hub.websocket)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, HOST, PORT)
    await site.start()
    log(f"BTC/HYPE volume tape disponible en http://{HOST}:{PORT}")
    collectors = [asyncio.create_task(hub.collector(venue)) for venue in COINS]
    try:
        await asyncio.gather(*collectors)
    finally:
        for collector in collectors:
            collector.cancel()
        await asyncio.gather(*collectors, return_exceptions=True)
        await runner.cleanup()
        hub.store.connection.close()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
