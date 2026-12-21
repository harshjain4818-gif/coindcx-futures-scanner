
import os
import json
import time
import requests
import firebase_admin

from firebase_admin import credentials, messaging
from concurrent.futures import ThreadPoolExecutor, as_completed

ACTIVE_URL = "https://api.coindcx.com/exchange/v1/derivatives/futures/data/active_instruments"
CANDLE_URL = "https://public.coindcx.com/market_data/candlesticks"

LOOKBACK = 20
VOLUME_MULTIPLIER = 2.0
MOVEMENT_CANDLES = 4
MIN_MOVEMENT_PERCENT = 15.0

MAX_WORKERS = 8
STATE_FILE = "scanner_state.json"

HEADERS = {"User-Agent": "CoinDCX-Futures-Scanner/1.0"}


def load_state():
    try:
        with open(STATE_FILE, "r") as f:
            return set(json.load(f).get("sent", []))
    except (FileNotFoundError, json.JSONDecodeError, AttributeError):
        return set()


def save_state(sent):
    with open(STATE_FILE, "w") as f:
        json.dump({"sent": sorted(sent)[-2000:]}, f)


def init_firebase():
    if not firebase_admin._apps:
        account = json.loads(os.environ["FIREBASE_SERVICE_ACCOUNT"])
        cred = credentials.Certificate(account)
        firebase_admin.initialize_app(cred)


def get_active_pairs():
    response = requests.get(
        ACTIVE_URL,
        params={"margin_currency_short_name[]": "USDT"},
        headers=HEADERS,
        timeout=30
    )
    response.raise_for_status()
    data = response.json()

    if isinstance(data, dict):
        data = data.get("data", data.get("instruments", []))

    pairs = set()

    if not isinstance(data, list):
        raise ValueError("Unexpected active instruments response")

    for item in data:
        if isinstance(item, str):
            pair = item
        elif isinstance(item, dict):
            pair = (
                item.get("pair")
                or item.get("symbol")
                or item.get("instrument_name")
                or item.get("instrument")
            )
        else:
            pair = None

        if isinstance(pair, str) and pair.endswith("_USDT"):
            pairs.add(pair)

    return sorted(pairs)


def get_15m_candles(pair):
    now = int(time.time())

    response = requests.get(
        CANDLE_URL,
        params={
            "pair": pair,
            "from": now - 8 * 60 * 60,
            "to": now,
            "resolution": "5",
            "pcode": "f"
        },
        headers=HEADERS,
        timeout=30
    )
    response.raise_for_status()
    raw = response.json()

    if isinstance(raw, dict):
        raw = raw.get("data", [])

    if not isinstance(raw, list):
        return []

    buckets = {}

    for candle in raw:
        timestamp = int(candle.get("time", candle.get("open_time", 0)))

        if timestamp < 1000000000000:
            timestamp *= 1000

        bucket = (timestamp // 900000) * 900000

        if bucket + 900000 > now * 1000:
            continue

        o = float(candle["open"])
        h = float(candle["high"])
        l = float(candle["low"])
        c = float(candle["close"])
        v = float(candle["volume"])

        if bucket not in buckets:
            buckets[bucket] = {
                "time": bucket,
                "open": o,
                "high": h,
                "low": l,
                "close": c,
                "volume": v
            }
        else:
            b = buckets[bucket]
            b["high"] = max(b["high"], h)
            b["low"] = min(b["low"], l)
            b["close"] = c
            b["volume"] += v

    return sorted(buckets.values(), key=lambda x: x["time"])


def check_breakout(pair):
    try:
        candles = get_15m_candles(pair)

        required = max(LOOKBACK + 1, MOVEMENT_CANDLES + 1)

        if len(candles) < required:
            return None

        previous = candles[-(LOOKBACK + 1):-1]
        current = candles[-1]

        previous_high = max(c["high"] for c in previous)
        average_volume = sum(c["volume"] for c in previous) / LOOKBACK

        if average_volume <= 0:
            return None

        volume_ratio = current["volume"] / average_volume

        old_close = candles[-(MOVEMENT_CANDLES + 1)]["close"]

        if old_close <= 0:
            return None

        movement_percent = (
            (current["close"] - old_close) / old_close
        ) * 100

        breakout = current["close"] > previous_high
        volume_spike = volume_ratio >= VOLUME_MULTIPLIER
        price_spike = movement_percent > MIN_MOVEMENT_PERCENT

        matched_conditions = []

        if breakout:
            matched_conditions.append("20-candle breakout")

        if price_spike:
            matched_conditions.append("15%+ price movement")

        if volume_spike:
            matched_conditions.append("2x volume spike")

        if not matched_conditions:
            return None

        return {
            "pair": pair,
            "price": current["close"],
            "volume_ratio": volume_ratio,
            "movement_percent": movement_percent,
            "matched_conditions": matched_conditions,
            "candle_time": current["time"]
        }

    except Exception as error:
        print(f"Error scanning {pair}: {error}")

    return None


def send_notification(signal):
    init_firebase()

    title = f"🚀 Signal: {signal['pair']}"

    body = (
        f"Price: {signal['price']} USDT | "
        f"Volume: {signal['volume_ratio']:.2f}x | "
        f"Movement: {signal['movement_percent']:.2f}% | "
        f"Signal: {', '.join(signal['matched_conditions'])}"
    )

    message = messaging.Message(
        data={
            "title": title,
            "body": body,
            "url": "https://coindcx.com/",
            "tag": f"{signal['pair']}-{signal['candle_time']}"
        },
        token=os.environ["FCM_TOKEN"],
        webpush=messaging.WebpushConfig(
            headers={"Urgency": "high"}
        )
    )

    return messaging.send(message)


def main():
    print("Starting CoinDCX Futures Scanner...")

    sent = load_state()
    pairs = get_active_pairs()

    print(f"Active USDT pairs found: {len(pairs)}")

    if not pairs:
        print("No USDT pairs found. Stopping scan.")
        return

    signals = []

    with ThreadPoolExecutor(max_workers=MAX_WORKERS) as executor:
        jobs = [executor.submit(check_breakout, pair) for pair in pairs]

        for job in as_completed(jobs):
            result = job.result()
            if result:
                signals.append(result)

    print(f"Scan complete. Signals found: {len(signals)}")

    new_signals = 0

    for signal in signals:
        signal_id = f"{signal['pair']}:{signal['candle_time']}"

        if signal_id in sent:
            print(f"Duplicate skipped: {signal['pair']}")
            continue

        try:
            result = send_notification(signal)
            sent.add(signal_id)
            new_signals += 1

            print(
                f"Push sent: {signal['pair']} | "
                f"Price: {signal['price']} | "
                f"Volume: {signal['volume_ratio']:.2f}x | "
                f"Movement: {signal['movement_percent']:.2f}% | "
                f"Conditions: {', '.join(signal['matched_conditions'])} | "
                f"ID: {result}"
            )

        except Exception as error:
            print(f"Push failed for {signal['pair']}: {error}")

    save_state(sent)
    print(f"New notifications sent: {new_signals}")


if __name__ == "__main__":
    main()
