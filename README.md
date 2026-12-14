# BTC Volume Tape

A minimal, real-time relative-volume tape for the **BTC perpetual on Hyperliquid**. A compact browser tab provides immediate visual and audio alerts without exchange credentials.

No API keys, exchange accounts, or trading permissions are required. Everything runs locally using public market data.

## Features

- BTC perpetual public trades from Hyperliquid.
- One-minute candles with immediate intrabar alerts.
- RVOL calculated against the median volume of the previous 20 closed candles.
- Alerts at **3.5x**, **5x**, and **8x**; a candle updates its existing row when it crosses a higher level.
- Delta-dominance coloring: green at >= +15%, red at <= -15%, gray otherwise.
- B activity bubble and a persistent fluorescent highlight after the latest alert.
- Pause and mute controls.
- Local SQLite persistence; the current session survives restarts.
- Automatic WebSocket reconnection and historical-volume warmup.

## Requirements

- Linux with Python 3.10 or newer.
- A browser.
- `paplay` for audio alerts (usually provided by `pulseaudio-utils`).

On Debian/Ubuntu, install audio support with:

```bash
sudo apt install pulseaudio-utils
```

The visual tape still works without audio support.

## Install

```bash
git clone https://github.com/agurrey/btc-volume-tape.git
cd btc-volume-tape
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

## Run

With the virtual environment activated:

```bash
./start.sh
```

Open **http://localhost:8791** if the browser does not open automatically.

Start without opening a browser:

```bash
NO_OPEN=1 ./start.sh
```

Stop the background service:

```bash
./stop.sh
```

You can also run it in the foreground:

```bash
python3 app.py
```

## How it works

```text
RVOL = current candle volume / median(volume of previous 20 closed candles)
```

There is no absolute-volume minimum, so alerts remain relative to the current market regime, including quiet hours and weekends. Delta is calculated from aggressive buy and sell trades and is used only to provide context and color; it does not filter RVOL alerts.

The interface listens only on `127.0.0.1`. Historical candles are loaded from Hyperliquid's public REST endpoint and live BTC perpetual trades arrive through its public WebSocket feed.

## Privacy

- No private endpoints or credentials are used.
- No orders are placed and no trading functionality is included.
- The `data/` directory contains local alert history, logs, and runtime files and is excluded from Git.

## Stack

Python, aiohttp, websockets, SQLite, and vanilla JavaScript/CSS. No frontend build step.

## Disclaimer

Market-data visualization only. Not financial advice.

## License

MIT — see [LICENSE](LICENSE).
