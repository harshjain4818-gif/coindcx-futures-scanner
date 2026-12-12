import os
import json
import time
import requests
import firebase_admin

from firebase_admin import credentials, messaging
from datetime import datetime, timezone
from concurrent.futures import ThreadPoolExecutor, as_completed

ACTIVE_URL = (
    "https://api.coindcx.com/exchange/v1/derivatives/"
    "futures/data/active_instruments"
)
CANDLE_URL = "https://public.coindcx.com/market_data/candlesticks"

VOLUME_MULTIPLIER = 3.0
LOOKBACK_CANDLES = 20
MAX_WORKERS = 8

HEADERS = {"User-Agent": "CoinDCX-Futures-Scanner/1.0"}

WEBSITE_URL = (
    "https://harshjain4818-gif.github.io/"
    "coindcx-futures-scanner/"
)


def send_notification(signal):
    service_account = os.environ["FIREBASE_SERVICE_ACCOUNT"]
    device_token = os.environ["FCM_TOKEN"]

    if not firebase_admin._apps:
        credentials_data = json.loads(service_account)
        cred = credentials.Certificate(credentials_data)
        firebase_admin.initialize_app(cred)

    title = "🚀 CoinDCX Breakout Alert"
    body = (
        f"{signal['pair']} | Price: {signal['price']} | "
        f"Volume: {signal['volume_ratio']:.2f}x average"
    )

    message = messaging.Message(
        data={
            "title": title,
            "body": body,
            "url": WEBSITE_URL
        },
        token=device_token,
        webpush=messaging.WebpushConfig(
            headers={"Urgency": "high"}
        )
    )

    response = messaging.send(message)
    print(f"Push notification sent. Message ID: {response}")


def get_active_pairs():
    response = requests.get(
        ACTIVE_URL,
        params={"margin_currency_short_name[]": "USDT"},
        headers=HEADERS,
        timeout=20
    )
    response.raise_for_status()
    pairs = response.json()

    if not isinstance(pairs, list):
        raise ValueError("Unexpected active instruments response")

    return [
        p for p in pairs
        if isinstance(p, str) and p.endswith("_USDT")
    ]


def get_15m_candles(pair):
    now = int(time.time())
    start = now - (6 * 60 * 60)

    response = requests.get(
        CANDLE_URL,
        params={
            "pair": pair,
            "from": start,
            "to": now,
            "resolution": "1",
            "pcode": "f"
        },
        headers=HEADERS,
        timeout=25
    )
    response.raise_for_status()
    raw = response.json()

    if isinstance(raw, dict):
        raw = raw.get("data", [])

    if not isinstance(raw, list):
        return []

    raw.sort(key=lambda x: int(x.get("time", 0)))
    buckets = {}

    for c in raw:
        timestamp = int(c.get("time", c.get("open_time", 0)))

        if timestamp < 1000000000000:
            timestamp *= 1000

        bucket = (timestamp // 900000) * 900000

        if bucket + 900000 > now * 1000:
            continue

        o = float(c["open"])
        h = float(c["high"])
        l = float(c["low"])
        cl = float(c["close"])
        v = float(c["volume"])

        if bucket not in buckets:
            buckets[bucket] = {
                "time": bucket,
                "open": o,
                "high": h,
                "low": l,
                "close": cl,
                "volume": v
            }
        else:
            b = buckets[bucket]
            b["high"] = max(b["high"], h)
            b["low"] = min(b["low"], l)
            b["close"] = cl
            b["volume"] += v

    return sorted(
        buckets.values(),
        key=lambda x: x["time"]
    )


def check_breakout(pair):
    try:
        candles = get_15m_candles(pair)

        if len(candles) < LOOKBACK_CANDLES + 1:
            return None

        previous = candles[-21:-1]
        current = candles[-1]

        previous_high = max(c["high"] for c in previous)

        avg_volume = sum(
            c["volume"] for c in previous
        ) / LOOKBACK_CANDLES

        if avg_volume <= 0:
            return None

        candle_range = current["high"] - current["low"]

        if candle_range <= 0:
            return None

        body_ratio = (
            current["close"] - current["open"]
        ) / candle_range

        close_position = (
            current["close"] - current["low"]
        ) / candle_range

        volume_ratio = current["volume"] / avg_volume

        breakout = current["close"] > previous_high

        strong_bullish = (
            current["close"] > current["open"]
            and body_ratio >= 0.60
            and close_position >= 0.75
        )

        volume_confirmed = volume_ratio >= VOLUME_MULTIPLIER

        if breakout and strong_bullish and volume_confirmed:
            return {
                "pair": pair,
                "price": current["close"],
                "previous_high": previous_high,
                "volume_ratio": volume_ratio,
                "candle_time": datetime.fromtimestamp(
                    current["time"] / 1000,
                    tz=timezone.utc
                ).isoformat()
            }

    except Exception as error:
        print(f"Error scanning {pair}: {error}")

    return None


def main():
    print("Starting CoinDCX Futures Scanner...")
    print("Strategy: 15m bullish breakout + 3x volume")

    pairs = get_active_pairs()
    print(f"Active USDT Futures pairs found: {len(pairs)}")

    signals = []

    with ThreadPoolExecutor(max_workers=MAX_WORKERS) as executor:
        futures = [
            executor.submit(check_breakout, pair)
            for pair in pairs
        ]

        for future in as_completed(futures):
            result = future.result()
            if result:
                signals.append(result)

    print(f"Scan completed. Signals: {len(signals)}")

    for signal in signals:
        print("\n🚀 BULLISH BREAKOUT")
        print(f"Pair: {signal['pair']}")
        print(f"Price: {signal['price']}")
        print(f"Previous 20-candle high: {signal['previous_high']}")
        print(f"Volume: {signal['volume_ratio']:.2f}x average")
        print(f"Candle: {signal['candle_time']}")

        try:
            send_notification(signal)
        except Exception as error:
            print(f"Notification failed for {signal['pair']}: {error}")

    print("\nScanner run finished.")


if __name__ == "__main__":
    main()
