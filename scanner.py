"""
XAUUSD (Gold) 1H S/R + 15m double-tap scanner -> Telegram signals

Step 1 (1H): latest resistance = most recent 1H swing high, latest support = most recent 1H swing low.
Step 2 (15m): at a 1H level, wait for 2 taps:
   SELL: R1 = first 15m swing high at the 1H resistance (often a wick spike above it)
         R2 = second, lower-or-equal 15m swing high that fails at the same level
         Signal  = sent as soon as R2 is confirmed (2 candles after it) and price is below R2
   BUY:  S1 = first 15m swing low at the 1H support
         S2 = second, higher-or-equal 15m swing low that holds the same level
         Signal  = sent as soon as S2 is confirmed (2 candles after it) and price is above S2
Data: Twelve Data API (1 call per run; 1H is built from the 15m candles).
"""
import os
import json
import requests
from datetime import datetime, timezone, timedelta

# ---------------- Settings (tune these) ----------------
SYMBOL = "XAU/USD"
BARS_15M = 1000          # ~10 trading days of 15m candles
H1_SWING = 3             # 1H swing = higher/lower than 3 candles on each side
MIN_TOUCHES = 2          # a 1H line needs at least 2 swing touches to count
M15_SWING = 2            # 15m swing = higher/lower than 2 candles on each side
H1_LOOKBACK = 200        # 1H candles used to find levels (~8 days)
MERGE_DIST = 4.0         # $: 1H levels closer than this are merged into one line
LEVEL_TOL = 8.0          # $: a 15m swing within this distance "touches" the 1H level
MAX_SPIKE = 25.0         # $: R1/S1 wick may poke past the level by up to this much
TAP_WINDOW = 40          # 15m candles: R1 and R2 must both be within the last ~10 hours
TRIGGER_WINDOW = 3       # 15m candles: signal sent within 45 min after R2/S2 is confirmed
SL_BUFFER = 2.0          # $ beyond R1/S1 for the stop loss
STATE_FILE = "state.json"


# ---------------- Data ----------------
def fetch_15m():
    r = requests.get(
        "https://api.twelvedata.com/time_series",
        params={"symbol": SYMBOL, "interval": "15min", "outputsize": BARS_15M,
                "timezone": "UTC", "order": "ASC",
                "apikey": os.environ["TWELVEDATA_API_KEY"]},
        timeout=30,
    )
    data = r.json()
    if data.get("status") != "ok":
        raise RuntimeError(f"Twelve Data error: {data}")
    return [{
        "time": datetime.strptime(v["datetime"], "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc),
        "open": float(v["open"]), "high": float(v["high"]),
        "low": float(v["low"]), "close": float(v["close"]),
    } for v in data["values"]]


def to_1h(bars):
    out = {}
    for b in bars:
        k = b["time"].replace(minute=0)
        if k not in out:
            out[k] = dict(b, time=k)
        else:
            o = out[k]
            o["high"] = max(o["high"], b["high"])
            o["low"] = min(o["low"], b["low"])
            o["close"] = b["close"]
    return [out[k] for k in sorted(out)]


# ---------------- Swings & levels ----------------
def swings(bars, n):
    """Return (highs, lows) as lists of (index, price). A swing needs n candles each side."""
    highs, lows = [], []
    for i in range(n, len(bars) - n):
        win = bars[i - n:i + n + 1]
        if bars[i]["high"] == max(x["high"] for x in win):
            highs.append((i, bars[i]["high"]))
        if bars[i]["low"] == min(x["low"] for x in win):
            lows.append((i, bars[i]["low"]))
    return highs, lows


def merge_levels(prices):
    groups = []
    for p in sorted(prices):
        if groups and p - groups[-1][-1] <= MERGE_DIST:
            groups[-1].append(p)
        else:
            groups.append([p])
    return [round(sum(g) / len(g), 2) for g in groups if len(g) >= MIN_TOUCHES]


def h1_levels(h1):
    """Latest 1H resistance = most recent 1H swing high; latest support = most recent swing low."""
    h1 = h1[-H1_LOOKBACK:]
    highs, lows = swings(h1, H1_SWING)
    res = [round(highs[-1][1], 2)] if highs else []
    sup = [round(lows[-1][1], 2)] if lows else []
    return res, sup


# ---------------- Step 2: 15m double tap ----------------
def find_sell(m15, res_levels, sup_levels):
    last = len(m15) - 1
    highs, _ = swings(m15, M15_SWING)
    highs = [(i, p) for i, p in highs if i >= last - TAP_WINDOW]
    for level in res_levels:
        taps = [(i, p) for i, p in highs if level - LEVEL_TOL <= p <= level + MAX_SPIKE]
        for a in range(len(taps)):
            for b in range(a + 1, len(taps)):
                (i1, r1), (i2, r2) = taps[a], taps[b]
                if r2 > r1 or r2 < level - LEVEL_TOL:
                    continue
                # nothing after R1 may close above R1 (resistance must hold)
                if any(m15[k]["close"] > r1 for k in range(i1, last + 1)):
                    continue
                t = m15[last]
                if not (i2 + M15_SWING <= last <= i2 + M15_SWING + TRIGGER_WINDOW):
                    continue
                if t["close"] < r2:
                    entry, sl = t["close"], r1 + SL_BUFFER
                    risk = sl - entry
                    below = [s for s in sup_levels if s <= entry - risk]  # at least 1R away
                    tp1 = max(below) if below else entry - risk
                    return dict(side="SELL 🔴", level=level, tap1=("R1", r1, m15[i1]["time"]),
                                tap2=("R2", r2, m15[i2]["time"]), entry=entry, sl=sl,
                                tp1=tp1, tp2=entry - 2 * (sl - entry), bar=t["time"])
    return None


def find_buy(m15, res_levels, sup_levels):
    last = len(m15) - 1
    _, lows = swings(m15, M15_SWING)
    lows = [(i, p) for i, p in lows if i >= last - TAP_WINDOW]
    for level in sup_levels:
        taps = [(i, p) for i, p in lows if level - MAX_SPIKE <= p <= level + LEVEL_TOL]
        for a in range(len(taps)):
            for b in range(a + 1, len(taps)):
                (i1, s1), (i2, s2) = taps[a], taps[b]
                if s2 < s1 or s2 > level + LEVEL_TOL:
                    continue
                if any(m15[k]["close"] < s1 for k in range(i1, last + 1)):
                    continue
                t = m15[last]
                if not (i2 + M15_SWING <= last <= i2 + M15_SWING + TRIGGER_WINDOW):
                    continue
                if t["close"] > s2:
                    entry, sl = t["close"], s1 - SL_BUFFER
                    risk = entry - sl
                    above = [r for r in res_levels if r >= entry + risk]  # at least 1R away
                    tp1 = min(above) if above else entry + risk
                    return dict(side="BUY 🟢", level=level, tap1=("S1", s1, m15[i1]["time"]),
                                tap2=("S2", s2, m15[i2]["time"]), entry=entry, sl=sl,
                                tp1=tp1, tp2=entry + 2 * (entry - sl), bar=t["time"])
    return None


def scan(bars):
    now = datetime.now(timezone.utc)
    m15 = [b for b in bars if (now - b["time"]).total_seconds() >= 15 * 60]  # closed candles only
    h1 = [b for b in to_1h(m15) if b["time"] + timedelta(hours=1) <= now]      # closed 1H only
    res, sup = h1_levels(h1)
    return find_sell(m15, res, sup) or find_buy(m15, res, sup)


# ---------------- Telegram + state ----------------
def myt(t):
    return (t + timedelta(hours=8)).strftime("%d %b %H:%M")


def send_telegram(text):
    r = requests.post(f"https://api.telegram.org/bot{os.environ['TELEGRAM_BOT_TOKEN']}/sendMessage",
                      data={"chat_id": os.environ["TELEGRAM_CHAT_ID"], "text": text,
                            "parse_mode": "HTML"}, timeout=30)
    if not r.json().get("ok"):
        # makes the GitHub run fail (red) so a wrong token / chat ID is visible
        raise RuntimeError(f"Telegram error: {r.text}")


def load_state():
    try:
        with open(STATE_FILE) as f:
            return json.load(f)
    except Exception:
        return {}


def format_msg(s):
    risk = abs(s["entry"] - s["sl"])
    # TP1 = nearer target, TP2 = farther target
    t1, t2 = sorted([s["tp1"], s["tp2"]], key=lambda x: abs(x - s["entry"]))
    s = dict(s, tp1=t1, tp2=t2)
    rr1 = abs(s["tp1"] - s["entry"]) / risk if risk else 0
    rr2 = abs(s["tp2"] - s["entry"]) / risk if risk else 0
    n1, p1, t1 = s["tap1"]
    n2, p2, t2 = s["tap2"]
    kind = "Resistance" if s["side"].startswith("SELL") else "Support"
    return (
        f"<b>XAUUSD {s['side']}</b>\n"
        f"1H {kind}: <b>{s['level']:.2f}</b>\n"
        f"15m {n1}: {p1:.2f} ({myt(t1)})\n"
        f"15m {n2}: {p2:.2f} ({myt(t2)})\n\n"
        f"Entry: <b>{s['entry']:.2f}</b>  (candle close {myt(s['bar'])} MYT)\n"
        f"SL: {s['sl']:.2f}\n"
        f"TP1: {s['tp1']:.2f}  | RR {rr1:.1f}\n"
        f"TP2: {s['tp2']:.2f}  | RR {rr2:.1f}\n"
        f"<i>Price feed: Twelve Data (may differ ~$1–2 from your broker) · not financial advice</i>"
    )


def main():
    if os.environ.get("TEST_MESSAGE") == "true":
        bars = fetch_15m()
        send_telegram(f"✅ <b>Gold bot connected</b>\nLatest XAUUSD 15m close: {bars[-1]['close']:.2f}\n"
                      f"Scanner is running. You'll get a message here when a setup appears.")
        print("Test message sent.")
        return
    sig = scan(fetch_15m())
    if not sig:
        print("No signal.")
        return
    key = f"{sig['side']}|{sig['tap2'][2].isoformat()}"
    state = load_state()
    if state.get("last_signal") == key:
        print("Already sent.")
        return
    msg = format_msg(sig)
    send_telegram(msg)
    state["last_signal"] = key
    with open(STATE_FILE, "w") as f:
        json.dump(state, f)
    print("Signal sent:\n" + msg)


if __name__ == "__main__":
    main()
