"""
XAUUSD (Gold) scanner -> Telegram signals (setup from the Buy/Sell videos)

Step 1 (1H): latest line drawn at candle BODIES:
         resistance = latest 1H body swing high, support = latest 1H body swing low.
Step 2 (15m): two wick rejections at that line:
   SELL: R1 & R2 = wicks poking ABOVE the line, bodies staying at/below it.
         Signal = first red 15m candle closing back below the line (from R2 on).
   BUY:  S1 & S2 = wicks poking BELOW the line, bodies staying at/above it.
         Signal = first green 15m candle closing back above the line (from S2 on).
   SL = a 15m candle CLOSES outside the box (above R-wicks / below S-wicks). TP1 100 pips ($10), TP2 200 pips ($20).
   After a signal the bot follows the trade and alerts SL / TP1 / TP2.
Data: Twelve Data API (1 call per check; 1H is built from the 15m candles; weekend filler candles removed).
"""
import os
import json
import requests
from datetime import datetime, timezone, timedelta

# ---------------- Settings (tune these) ----------------
SYMBOL = "XAU/USD"
BARS_15M = 1000          # ~10 trading days of 15m candles
H1_SWING = 3             # 1H swing = higher/lower than 3 candles on each side
M15_SWING = 1            # 15m swing = higher/lower than 1 candle on each side
H1_LOOKBACK = 200        # 1H candles used to find levels (~8 days)
LEVEL_TOL = 8.0          # $: R/S candle BODY may close at most this far past the 1H line
MAX_SPIKE = 40.0         # $: R/S wick may poke past the 1H line by up to this much
TAP_WINDOW = 24          # 15m candles: R1 and R2 must both be within the last 6 hours
PIP = 0.10               # gold: 1 pip = $0.10
TP1_PIPS = 100           # target 1 = 100 pips ($10)
TP2_PIPS = 200           # target 2 = 200 pips ($20)
TRIGGER_WINDOW = 8       # 15m candles: confirmation candle must come within 2h of R2/S2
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
    } for v in data["values"]
        if market_open(datetime.strptime(v["datetime"], "%Y-%m-%d %H:%M:%S"))]


def market_open(t):
    """Gold trades Sun ~22:00 UTC to Fri ~22:00 UTC; drop flat weekend filler candles."""
    wd = t.weekday()  # Mon=0 .. Sun=6
    if wd == 5:
        return False
    if wd == 4 and t.hour >= 22:
        return False
    if wd == 6 and t.hour < 22:
        return False
    return True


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
def body_hi(b): return max(b["open"], b["close"])
def body_lo(b): return min(b["open"], b["close"])


def swings(bars, n, hi=lambda b: b["high"], lo=lambda b: b["low"]):
    """(index, price) swing highs/lows: higher/lower than n candles on each side."""
    highs, lows = [], []
    for i in range(n, len(bars) - n):
        win = bars[i - n:i + n + 1]
        if hi(bars[i]) == max(hi(x) for x in win):
            highs.append((i, hi(bars[i])))
        if lo(bars[i]) == min(lo(x) for x in win):
            lows.append((i, lo(bars[i])))
    return highs, lows


def h1_levels(h1):
    """Step 1: latest 1H line, drawn at candle BODIES (open/close), not wicks.
    Resistance = latest 1H body swing high, support = latest 1H body swing low."""
    h1 = h1[-H1_LOOKBACK:]
    highs, lows = swings(h1, H1_SWING, hi=body_hi, lo=body_lo)
    res = round(highs[-1][1], 2) if highs else None
    sup = round(lows[-1][1], 2) if lows else None
    return res, sup


# ---------------- Step 2: 15m double tap (wick rejection) ----------------
def find_sell(m15, level):
    """R1 & R2 = 15m wicks that poke ABOVE the 1H resistance while the candle body
    stays at/below it. Signal = first red candle closing below the line and below R2's low."""
    if level is None:
        return None
    last = len(m15) - 1
    highs, _ = swings(m15, M15_SWING)
    # the latest candle can be R2 itself (wick above the line, red close back below it)
    if m15[last]["high"] >= m15[last - 1]["high"]:
        highs.append((last, m15[last]["high"]))
    taps = [(i, p) for i, p in highs
            if i >= last - TAP_WINDOW
            and level < p <= level + MAX_SPIKE                # wick above the line
            and body_hi(m15[i]) <= level + LEVEL_TOL]         # body rejected at the line
    for a in range(len(taps)):
        for b in range(a + 1, len(taps)):
            (i1, r1), (i2, r2) = taps[a], taps[b]
            top = max(r1, r2)
            if any(m15[k]["close"] > top for k in range(i1, last + 1)):
                continue                                       # closed above the box -> setup failed
            if not (i2 <= last <= i2 + TRIGGER_WINDOW):
                continue
            t = m15[last]
            trig = lambda x: x["close"] < x["open"] and x["close"] < level   # red close back below the line
            if any(trig(m15[k]) for k in range(i2, last)):
                continue                                       # already signalled earlier
            if trig(t):
                entry = t["close"]
                return dict(side="SELL 🔴", level=level, tap1=("R1", r1, m15[i1]["time"]),
                            tap2=("R2", r2, m15[i2]["time"]), zone=(level, top), entry=entry,
                            sl=top, tp1=entry - TP1_PIPS * PIP,
                            tp2=entry - TP2_PIPS * PIP, bar=t["time"])
    return None


def find_buy(m15, level):
    """S1 & S2 = 15m wicks that poke BELOW the 1H support while the candle body
    stays at/above it. Signal = first green candle closing above the line and above S2's high."""
    if level is None:
        return None
    last = len(m15) - 1
    _, lows = swings(m15, M15_SWING)
    if m15[last]["low"] <= m15[last - 1]["low"]:
        lows.append((last, m15[last]["low"]))
    taps = [(i, p) for i, p in lows
            if i >= last - TAP_WINDOW
            and level - MAX_SPIKE <= p < level
            and body_lo(m15[i]) >= level - LEVEL_TOL]
    for a in range(len(taps)):
        for b in range(a + 1, len(taps)):
            (i1, s1), (i2, s2) = taps[a], taps[b]
            bottom = min(s1, s2)
            if any(m15[k]["close"] < bottom for k in range(i1, last + 1)):
                continue                                       # closed below the box -> setup failed
            if not (i2 <= last <= i2 + TRIGGER_WINDOW):
                continue
            t = m15[last]
            trig = lambda x: x["close"] > x["open"] and x["close"] > level   # green close back above the line
            if any(trig(m15[k]) for k in range(i2, last)):
                continue
            if trig(t):
                entry = t["close"]
                return dict(side="BUY 🟢", level=level, tap1=("S1", s1, m15[i1]["time"]),
                            tap2=("S2", s2, m15[i2]["time"]), zone=(bottom, level), entry=entry,
                            sl=bottom, tp1=entry + TP1_PIPS * PIP,
                            tp2=entry + TP2_PIPS * PIP, bar=t["time"])
    return None


def scan(bars):
    now = datetime.now(timezone.utc)
    m15 = [b for b in bars if (now - b["time"]).total_seconds() >= 15 * 60]  # closed candles only
    h1 = [b for b in to_1h(m15) if b["time"] + timedelta(hours=1) <= now]      # closed 1H only
    res, sup = h1_levels(h1)
    return find_sell(m15, res) or find_buy(m15, sup)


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
    rr1 = abs(s["tp1"] - s["entry"]) / risk if risk else 0
    rr2 = abs(s["tp2"] - s["entry"]) / risk if risk else 0
    n1, p1, t1 = s["tap1"]
    n2, p2, t2 = s["tap2"]
    kind = "Resistance" if s["side"].startswith("SELL") else "Support"
    return (
        f"<b>XAUUSD {s['side']}</b>\n"
        f"1H {kind}: <b>{s['level']:.2f}</b>\n"
        f"15m {n1}: {p1:.2f} ({myt(t1)})\n"
        f"15m {n2}: {p2:.2f} ({myt(t2)})\n"
        f"Rejection zone: {s['zone'][0]:.2f} – {s['zone'][1]:.2f}\n\n"
        f"Entry: <b>{s['entry']:.2f}</b>  (candle close {myt(s['bar'])} MYT)\n"
        f"SL: 15m candle CLOSES {'above' if s['side'].startswith('SELL') else 'below'} {s['sl']:.2f}\n"
        f"TP1 ({TP1_PIPS} pips): {s['tp1']:.2f}  | RR {rr1:.1f}\n"
        f"TP2 ({TP2_PIPS} pips): {s['tp2']:.2f}  | RR {rr2:.1f}\n"
        f"<i>Price feed: Twelve Data (may differ ~$1–2 from your broker) · not financial advice</i>"
    )


def follow_trade(m15, state):
    """Check the open signal: SL = 15m close outside the box, TP1/TP2 = price touched."""
    t = state.get("active")
    if not t:
        return
    sell = t["side"] == "SELL"
    since = datetime.fromisoformat(t["bar"])
    for b in [x for x in m15 if x["time"] > since]:
        msg = None
        if (sell and b["close"] > t["sl"]) or (not sell and b["close"] < t["sl"]):
            msg = f"❌ <b>XAUUSD {t['side']} — SL</b>\n15m candle closed {'above' if sell else 'below'} the box ({b['close']:.2f} vs {t['sl']:.2f}). Setup failed."
            state.pop("active")
        elif (sell and b["low"] <= t["tp2"]) or (not sell and b["high"] >= t["tp2"]):
            msg = f"🎯 <b>XAUUSD {t['side']} — TP2 hit</b> ({t['tp2']:.2f})"
            state.pop("active")
        elif not t.get("tp1_hit") and ((sell and b["low"] <= t["tp1"]) or (not sell and b["high"] >= t["tp1"])):
            msg = f"✅ <b>XAUUSD {t['side']} — TP1 hit</b> ({t['tp1']:.2f})"
            t["tp1_hit"] = True
        t["bar"] = b["time"].isoformat()
        if msg:
            send_telegram(msg + f"\n<i>{myt(b['time'])} MYT</i>")
            print(msg)
        if "active" not in state:
            return
    if datetime.now(timezone.utc) - datetime.fromisoformat(t["opened"]) > timedelta(hours=24):
        state.pop("active")                                    # stop following after 24h


def main():
    if os.environ.get("TEST_MESSAGE") == "true":
        bars = fetch_15m()
        send_telegram(f"✅ <b>Gold bot connected</b>\nLatest XAUUSD 15m close: {bars[-1]['close']:.2f}\n"
                      f"Scanner is running. You'll get a message here when a setup appears.")
        print("Test message sent.")
        return
    bars = fetch_15m()
    now = datetime.now(timezone.utc)
    m15 = [b for b in bars if (now - b["time"]).total_seconds() >= 15 * 60]
    if os.environ.get("DUMP_DATA") == "true":
        print("CSV_START")
        for b in bars:
            print(f"{b['time'].isoformat()},{b['open']},{b['high']},{b['low']},{b['close']}")
        print("CSV_END")
        return
    h1c = [b for b in to_1h(m15) if b["time"] + timedelta(hours=1) <= now]
    print("1H lines now: resistance=%s support=%s" % h1_levels(h1c))
    state = load_state()
    follow_trade(m15, state)

    sig = scan(bars)
    if sig:
        key = f"{sig['side']}|{sig['level']:.2f}"          # one signal per 1H line
        sent = state.get("sent", [])
        if key not in sent:
            msg = format_msg(sig)
            send_telegram(msg)
            state["sent"] = (sent + [key])[-30:]
            state["active"] = dict(side=sig["side"].split()[0], sl=sig["sl"], tp1=sig["tp1"],
                                   tp2=sig["tp2"], bar=sig["bar"].isoformat(),
                                   opened=sig["bar"].isoformat())
            print("Signal sent:\n" + msg)
        else:
            print("Already sent.")
    else:
        print("No signal.")
    with open(STATE_FILE, "w") as f:
        json.dump(state, f)


if __name__ == "__main__":
    main()
