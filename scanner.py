"""
XAUUSD (Gold) scanner -> Telegram signals (setup from the Buy/Sell videos)

Step 1 (1H): FRESH lines only = open/close of big 1H momentum candles (last 5 days) that no
         later 1H candle has closed clearly through. Last 1H close below the line -> resistance,
         above -> support. No signals in the Monday-open gap hour.
Step 1b (1H): vertical line = the 1H candle where price ARRIVES at the line.
Step 2 (15m): two wick rejections at that line, AFTER the vertical line:
   SELL: R1 & R2 = rejection candles (R2 must be a LOWER high than R1): visible upper wick (>= 10% of the candle), poking ABOVE the line,
         body staying at/below it.
         Signal = as soon as the R2 candle closes (entry = its close).
   BUY:  S1 & S2 = rejection candles (S2 must be a HIGHER low than S1): visible lower wick (>= 10% of the candle), poking BELOW the line,
         body staying at/above it.
         Signal = as soon as the S2 candle closes (entry = its close).
   Filters: reversal only (against 1H EMA50 trend) and big box (risk > $8).
   SL = hard stop $1 beyond the box. Split trade: half at TP1 (1:1), then SL to entry, rest at TP2 (1:2).
   News filter: no new signals/trades 30 min before/after high-impact USD news (Forex Factory).
   After a signal the bot follows the trade and alerts SL / TP1 / TP2.
Setup B (5m scalp): EMA9/21 trend + RSI14 > 50 (< 50) + pullback to EMA21 with a rejection candle.
   SL 80 pips, TP1 100 pips (half, SL to entry), TP2 200 pips. Max 3 Setup B signals open at once.
Data: Twelve Data 5m candles (1 call per 5-min check); 15m and 1H are built from them.
"""
import os
import json
import requests
from datetime import datetime, timezone, timedelta

# ---------------- Settings (tune these) ----------------
SYMBOL = "XAU/USD"
BARS_15M = 1000          # ~10 trading days of 15m candles
LEVEL_DAYS = 5           # 1H lines from the last 5 days
BIG_BODY_MULT = 1.75     # "big" 1H candle = body at least 1.75x the median 1H body
BIG_BODY_MIN = 8.0       # ...and at least $8
MERGE_DIST = 2.0         # lines closer than $2 count as one line
APPROACH_BARS = 0        # SELL: price must rally UP into the line (close 4 candles before R1 below the line); BUY mirrored
H1_SWING = 3             # 1H swing = higher/lower than 3 candles on each side
M15_SWING = 1            # 15m swing = higher/lower than 1 candle on each side
H1_LOOKBACK = 200        # 1H candles used to find levels (~8 days)
LEVEL_TOL = 8.0          # $: R/S candle BODY may close at most this far past the 1H line
MAX_SPIKE = 40.0         # $: R/S wick may poke past the 1H line by up to this much
TAP_HOURS = 6            # R1/R2 (S1/S2) must both be within the last 6 hours
MIN_WICK = 0.10          # rejection: any visible wick through the line (>= 10% of the candle range) counts
PIP = 0.10               # gold: 1 pip = $0.10
STOP_BUFFER = 1.0        # hard stop $1 beyond the R/S box
MIN_RISK = 8.0           # only "big box" setups: entry-to-stop risk must be more than $8
TP_RR = 1.0              # TP1 = 1x the risk (1:1): close HALF here, move SL of the rest to entry
TP2_RR = 2.0             # TP2 = 2x the risk (1:2): the rest closes here
REVERSAL_ONLY = True     # only trades AGAINST the 1H trend (EMA50): SELL after a rally, BUY after a drop
EMA_LEN = 50
HIGHER_TOL = 0.0         # R2 <= R1 (lower high) / S2 >= S1 (higher low)
ARRIVAL_TOL = 2.0        # 1H candle "arrives" at the line when it gets within $2 of it
SETUP_A = False          # Setup A (1H line + R1/R2, S1/S2) switched off 18 Dec 2026 - set True to turn back on

# ---- Setup B: EMA 9/21 + RSI 14 pullback on 5m (scalping) ----
SETUP_B = False          # Setup B (EMA pullback scalp) switched off 16 Dec 2026 - set True to turn back on
B_EMA_FAST, B_EMA_SLOW, B_RSI = 9, 21, 14
B_TOUCH_TOL = 0.5        # $: candle low (BUY) / high (SELL) must reach within $0.5 of EMA21
B_MIN_WICK = 0.30        # rejection wick >= 30% of the candle
B_SL = 8.0               # SL 80 pips
B_TP1 = 10.0             # TP1 100 pips (close half, SL of the rest to entry)
B_TP2 = 20.0             # TP2 200 pips
B_MAX_OPEN = 3           # max Setup B signals open at the same time
STATE_FILE = "state.json"
NEWS_URL = "https://nfs.faireconomy.media/ff_calendar_thisweek.json"   # Forex Factory calendar
NEWS_CURRENCIES = ("USD",)   # high-impact news for these currencies pauses the bot
NEWS_MINUTES = 30            # no new signals/trades from 30 min before to 30 min after
ON_SIGNAL = None         # optional hook (MT5 auto-trading): called with each NEW signal
LAST_STATE = {}          # the state of the current check (used by the MT5 martingale)


# ---------------- Data ----------------
def fetch_5m():
    """5-minute candles (about 17 days). Setup A uses 15m candles built from these."""
    r = requests.get(
        "https://api.twelvedata.com/time_series",
        params={"symbol": SYMBOL, "interval": os.environ.get("DUMP_INTERVAL") or "5min",
                "outputsize": 5000, "timezone": "UTC", "order": "ASC",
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


def to_15m(bars):
    out = {}
    for b in bars:
        k = b["time"].replace(minute=b["time"].minute // 15 * 15)
        if k not in out:
            out[k] = dict(b, time=k)
        else:
            o = out[k]
            o["high"] = max(o["high"], b["high"])
            o["low"] = min(o["low"], b["low"])
            o["close"] = b["close"]
    return [out[k] for k in sorted(out)]


def fetch_15m():
    return to_15m(fetch_5m())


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
def rng(b): return max(b["high"] - b["low"], 0.01)
def upper_wick_ok(b): return (b["high"] - body_hi(b)) / rng(b) >= MIN_WICK
def lower_wick_ok(b): return (body_lo(b) - b["low"]) / rng(b) >= MIN_WICK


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
    """Step 1: 1H lines = OPEN and CLOSE of big 1H momentum candles in the last LEVEL_DAYS days
    (where the trader draws the line). Only FRESH lines: no later 1H candle has closed clearly
    through it. Price below a line -> resistance (SELL); price above -> support (BUY)."""
    h1 = h1[-int(LEVEL_DAYS) * 24:]
    if not h1:
        return [], []
    bodies = sorted(abs(b["close"] - b["open"]) for b in h1)
    median_body = bodies[len(bodies) // 2]
    res, sup = [], []
    for k in range(len(h1) - 1, -1, -1):                         # newest big candle first
        b = h1[k]
        if abs(b["close"] - b["open"]) < max(BIG_BODY_MULT * median_body, BIG_BODY_MIN):
            continue
        for p in (b["open"], b["close"]):
            later = [x["close"] for x in h1[k + 1:]]
            if not later:
                continue
            above = any(c > p + LEVEL_TOL for c in later)
            below = any(c < p - LEVEL_TOL for c in later)
            if above and below:
                continue                                         # crossed -> used up
            if all(abs(p - q) > MERGE_DIST for q in res):
                res.append(round(p, 2))
    # role by where price is NOW (last closed 1H candle): close below the line -> resistance,
    # close above -> support
    last_close = h1[-1]["close"]
    lines = res
    res = [l for l in lines if l > last_close]
    sup = [l for l in lines if l <= last_close]
    return res, sup


def arrival_time(m15, level, sell):
    """The white VERTICAL line: open time of the 1H candle where price ARRIVED at the 1H line
    (first 1H candle of the current visit that touches it; the previous 1H candle did not)."""
    h = to_1h(m15)                      # includes the current (still forming) hour
    touch = (lambda b: b["high"] >= level - ARRIVAL_TOL) if sell else (lambda b: b["low"] <= level + ARRIVAL_TOL)
    k = len(h) - 1
    if k < 0:
        return None
    # walk back over the current visit
    while k >= 1 and not touch(h[k]):
        k -= 1
    while k >= 1 and touch(h[k - 1]):
        k -= 1
    return h[k]["time"] if h and touch(h[k]) else None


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
    arrived = arrival_time(m15, level, sell=True)          # white vertical line
    if arrived is None:
        return None
    taps = [(i, p) for i, p in highs
            if m15[i]["time"] >= m15[last]["time"] - timedelta(hours=TAP_HOURS)
            and m15[i]["time"] >= arrived                       # only after the vertical line
            and level < p <= level + MAX_SPIKE                # wick above the line
            and body_hi(m15[i]) <= level + LEVEL_TOL          # body rejected at the line
            and upper_wick_ok(m15[i])]                         # clear rejection wick on top
    for a in range(len(taps)):
        for b in range(a + 1, len(taps)):
            (i1, r1), (i2, r2) = taps[a], taps[b]
            if r2 > r1 + HIGHER_TOL:
                continue                                       # R2 must be a LOWER high than R1
            top = max(r1, r2)
            if any(m15[k]["close"] > top for k in range(i1, last + 1)):
                continue                                       # closed above the box -> setup failed
            if i2 - i1 < 2:
                continue                                       # R1 and R2 need a pullback between them
            if APPROACH_BARS and (i1 - APPROACH_BARS < 0 or m15[i1 - APPROACH_BARS]["close"] >= level):
                continue                                       # price must come up into the line
            if not (i2 <= last <= i2 + M15_SWING):
                continue                                       # signal as soon as R2 has formed
            t = m15[last]
            if True:
                entry = t["close"]
                return dict(side="SELL 🔴", level=level, tap1=("R1", r1, m15[i1]["time"]),
                            tap2=("R2", r2, m15[i2]["time"]), zone=(level, top), entry=entry,
                            sl=top + STOP_BUFFER, tp1=entry - TP_RR * (top + STOP_BUFFER - entry),
                            tp2=entry - TP2_RR * (top + STOP_BUFFER - entry), bar=t["time"])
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
    arrived = arrival_time(m15, level, sell=False)         # white vertical line
    if arrived is None:
        return None
    taps = [(i, p) for i, p in lows
            if m15[i]["time"] >= m15[last]["time"] - timedelta(hours=TAP_HOURS)
            and m15[i]["time"] >= arrived                       # only after the vertical line
            and level - MAX_SPIKE <= p < level
            and body_lo(m15[i]) >= level - LEVEL_TOL
            and lower_wick_ok(m15[i])]                         # clear rejection wick at the bottom
    for a in range(len(taps)):
        for b in range(a + 1, len(taps)):
            (i1, s1), (i2, s2) = taps[a], taps[b]
            if s2 < s1 - HIGHER_TOL:
                continue                                       # S2 must be a HIGHER low than S1
            bottom = min(s1, s2)
            if any(m15[k]["close"] < bottom for k in range(i1, last + 1)):
                continue                                       # closed below the box -> setup failed
            if i2 - i1 < 2:
                continue                                       # S1 and S2 need a pullback between them
            if APPROACH_BARS and (i1 - APPROACH_BARS < 0 or m15[i1 - APPROACH_BARS]["close"] <= level):
                continue                                       # price must come down into the line
            if not (i2 <= last <= i2 + M15_SWING):
                continue                                       # signal as soon as S2 has formed
            t = m15[last]
            if True:
                entry = t["close"]
                return dict(side="BUY 🟢", level=level, tap1=("S1", s1, m15[i1]["time"]),
                            tap2=("S2", s2, m15[i2]["time"]), zone=(bottom, level), entry=entry,
                            sl=bottom - STOP_BUFFER, tp1=entry + TP_RR * (entry - bottom + STOP_BUFFER),
                            tp2=entry + TP2_RR * (entry - bottom + STOP_BUFFER), bar=t["time"])
    return None


def scan(bars):
    now = datetime.now(timezone.utc)
    m15 = [b for b in bars if (now - b["time"]).total_seconds() >= 15 * 60]  # closed candles only
    h1 = [b for b in to_1h(m15) if b["time"] + timedelta(hours=1) <= now]      # closed 1H only
    if not m15 or m15[-1]["time"].weekday() == 6:
        return None                                    # skip the Monday-open gap hour (Sunday UTC)
    res, sup = h1_levels(h1)
    # 1H trend: EMA50 of 1H closes
    ema = None
    for b in h1:
        ema = b["close"] if ema is None else ema + (b["close"] - ema) * 2 / (EMA_LEN + 1)
    up_trend = h1[-1]["close"] >= ema if ema is not None else True
    if not REVERSAL_ONLY or up_trend:          # SELL only after price rallied (above EMA50)
        for level in res:
            s = find_sell(m15, level)
            if s and abs(s["sl"] - s["entry"]) > MIN_RISK:
                return s
    if not REVERSAL_ONLY or not up_trend:      # BUY only after price dropped (below EMA50)
        for level in sup:
            s = find_buy(m15, level)
            if s and abs(s["sl"] - s["entry"]) > MIN_RISK:
                return s
    return None


# ---------------- Setup B: EMA 9/21 + RSI pullback (5m) ----------------
def ema_list(vals, n):
    out, e = [], None
    for v in vals:
        e = v if e is None else e + (v - e) * 2 / (n + 1)
        out.append(e)
    return out


def rsi_list(vals, n=14):
    out, g, l = [50.0] * len(vals), 0.0, 0.0
    for i in range(1, len(vals)):
        d = vals[i] - vals[i - 1]
        up, dn = max(d, 0), max(-d, 0)
        if i <= n:
            g += up / n
            l += dn / n
        else:
            g = (g * (n - 1) + up) / n
            l = (l * (n - 1) + dn) / n
        out[i] = 100 - 100 / (1 + g / l) if l > 0 else 100.0
    return out


def scan_b(bars5):
    """BUY: EMA9 > EMA21, close > EMA21, RSI > 50, candle dips to EMA21 and closes green with a lower wick.
    SELL: mirror. Entry = close of that 5m candle, SL 80 pips, TP1 100 pips, TP2 200 pips."""
    now = datetime.now(timezone.utc)
    m5 = [b for b in bars5 if (now - b["time"]).total_seconds() >= 5 * 60]   # closed 5m candles only
    if len(m5) < 100 or m5[-1]["time"].weekday() == 6:
        return None
    closes = [b["close"] for b in m5]
    e9, e21, r = ema_list(closes, B_EMA_FAST)[-1], ema_list(closes, B_EMA_SLOW)[-1], rsi_list(closes, B_RSI)[-1]
    b = m5[-1]
    up = e9 > e21 and b["close"] > e21 and r > 50
    dn = e9 < e21 and b["close"] < e21 and r < 50
    side = None
    if up and b["low"] <= e21 + B_TOUCH_TOL and b["close"] > b["open"] and (body_lo(b) - b["low"]) / rng(b) >= B_MIN_WICK:
        side = "BUY 🟢"
    elif dn and b["high"] >= e21 - B_TOUCH_TOL and b["close"] < b["open"] and (b["high"] - body_hi(b)) / rng(b) >= B_MIN_WICK:
        side = "SELL 🔴"
    if not side:
        return None
    e, sell = b["close"], side.startswith("SELL")
    k = -1 if sell else 1
    return dict(setup="B", side=side, entry=e, sl=e - k * B_SL, tp1=e + k * B_TP1, tp2=e + k * B_TP2,
                bar=b["time"], ema9=e9, ema21=e21, rsi=r)


# ---------------- Telegram + state ----------------
def myt(t):
    return (t + timedelta(hours=8)).strftime("%d %b %H:%M")


def plain(text):
    import re
    return re.sub(r"</?(b|i|code)>", "", text)


def send_telegram(text):
    r = requests.post(f"https://api.telegram.org/bot{os.environ['TELEGRAM_BOT_TOKEN']}/sendMessage",
                      data={"chat_id": os.environ["TELEGRAM_CHAT_ID"], "text": text,
                            "parse_mode": "HTML"}, timeout=30)
    if not r.json().get("ok") and "parse entities" in r.text:      # formatting problem -> send as plain text
        r = requests.post(f"https://api.telegram.org/bot{os.environ['TELEGRAM_BOT_TOKEN']}/sendMessage",
                          data={"chat_id": os.environ["TELEGRAM_CHAT_ID"], "text": plain(text)}, timeout=30)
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
    n1, p1, t1 = s["tap1"]
    n2, p2, t2 = s["tap2"]
    kind = "Resistance" if s["side"].startswith("SELL") else "Support"
    return (
        f"<b>Setup A · 1H line</b>\n"
        f"<b>XAUUSD {s['side']}</b>  (reversal · big box)\n"
        f"Fresh 1H {kind}: <b>{s['level']:.2f}</b>\n"
        f"15m {n1}: {p1:.2f} ({myt(t1)})\n"
        f"15m {n2}: {p2:.2f} ({myt(t2)})\n"
        f"Rejection zone: {s['zone'][0]:.2f} – {s['zone'][1]:.2f}\n\n"
        f"Entry: <b>{s['entry']:.2f}</b>  (candle close {myt(s['bar'])} MYT)\n"
        f"SL: <b>{s['sl']:.2f}</b>  (${risk:.1f} = {risk / PIP:.0f} pips)\n"
        f"TP1: <b>{s['tp1']:.2f}</b>  (1:{TP_RR:g}) → close half, move SL to entry\n"
        f"TP2: <b>{s['tp2']:.2f}</b>  (1:{TP2_RR:g}) → close the rest\n"
        f"<i>Price feed: Twelve Data (may differ ~$1–2 from your broker) · not financial advice</i>"
    )


def format_msg_b(s):
    return (
        f"<b>Setup B · EMA pullback (5m scalp)</b>\n"
        f"<b>XAUUSD {s['side']}</b>\n"
        f"EMA9 {s['ema9']:.2f} {'above' if s['side'].startswith('BUY') else 'below'} EMA21 {s['ema21']:.2f} · RSI {s['rsi']:.0f}\n"
        f"Pullback to EMA21 + rejection candle\n\n"
        f"Entry: <b>{s['entry']:.2f}</b>  (5m candle close {myt(s['bar'])} MYT)\n"
        f"SL: <b>{s['sl']:.2f}</b>  (80 pips)\n"
        f"TP1: <b>{s['tp1']:.2f}</b>  (100 pips) → close half, move SL to entry\n"
        f"TP2: <b>{s['tp2']:.2f}</b>  (200 pips) → close the rest\n"
        f"<i>Price feed: Twelve Data (may differ ~$1–2 from your broker) · not financial advice</i>"
    )


def draw_chart_b(m5, sig, path="signal.png"):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from matplotlib.patches import Rectangle
    closes = [b["close"] for b in m5]
    e9, e21 = ema_list(closes, B_EMA_FAST), ema_list(closes, B_EMA_SLOW)
    bars, e9, e21 = m5[-60:], e9[-60:], e21[-60:]
    fig, ax = plt.subplots(figsize=(8, 5), dpi=120)
    fig.patch.set_facecolor("#111")
    ax.set_facecolor("#111")
    for i, b in enumerate(bars):
        col = "#26a69a" if b["close"] >= b["open"] else "#ef5350"
        ax.vlines(i, b["low"], b["high"], color=col, linewidth=1)
        ax.add_patch(Rectangle((i - 0.35, min(b["open"], b["close"])), 0.7,
                               max(abs(b["close"] - b["open"]), 0.05), color=col))
    n = len(bars)
    ax.plot(range(n), e9, color="#ffd600", linewidth=1, label="EMA 9")
    ax.plot(range(n), e21, color="#2962ff", linewidth=1.3, label="EMA 21")
    for label, price, col, ls in (("Entry", sig["entry"], "white", "-"), ("SL", sig["sl"], "#ef5350", "--"),
                                  ("TP1", sig["tp1"], "#00e676", "--"), ("TP2", sig["tp2"], "#00e676", "--")):
        ax.hlines(price, n - 12, n - 0.5, color=col, linestyle=ls, linewidth=0.9)
        ax.text(n - 0.5, price, f" {label} {price:.2f}", color=col, va="center", fontsize=8)
    ax.set_xlim(-1, n + 7)
    ticks = list(range(0, n, 12))
    ax.set_xticks(ticks)
    ax.set_xticklabels([myt(bars[i]["time"])[-5:] for i in ticks], color="#aaa", fontsize=8)
    ax.tick_params(axis="y", colors="#aaa", labelsize=8)
    for sp in ax.spines.values():
        sp.set_color("#333")
    ax.legend(loc="upper left", fontsize=8, facecolor="#111", labelcolor="white", edgecolor="#333")
    ax.set_title(f"Setup B · XAUUSD 5m — {sig['side'].split()[0]} (MYT)", color="white", fontsize=10)
    fig.tight_layout()
    fig.savefig(path, facecolor=fig.get_facecolor())
    plt.close(fig)
    return path


def send_photo(png_path, caption):
    with open(png_path, "rb") as f:
        r = requests.post(f"https://api.telegram.org/bot{os.environ['TELEGRAM_BOT_TOKEN']}/sendPhoto",
                          data={"chat_id": os.environ["TELEGRAM_CHAT_ID"], "caption": caption,
                                "parse_mode": "HTML"}, files={"photo": f}, timeout=60)
    if not r.json().get("ok") and "parse entities" in r.text:      # formatting problem -> plain caption
        with open(png_path, "rb") as f:
            r = requests.post(f"https://api.telegram.org/bot{os.environ['TELEGRAM_BOT_TOKEN']}/sendPhoto",
                              data={"chat_id": os.environ["TELEGRAM_CHAT_ID"], "caption": plain(caption)},
                              files={"photo": f}, timeout=60)
    if not r.json().get("ok"):
        raise RuntimeError(f"Telegram photo error: {r.text}")


def draw_chart(m15, sig, path="signal.png"):
    """15m chart with the 1H line, R/S box, entry, SL and TPs."""
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from matplotlib.patches import Rectangle

    bars = m15[-48:]
    t_index = {b["time"]: i for i, b in enumerate(bars)}
    fig, ax = plt.subplots(figsize=(8, 5), dpi=120)
    fig.patch.set_facecolor("#111")
    ax.set_facecolor("#111")
    for i, b in enumerate(bars):
        up = b["close"] >= b["open"]
        col = "#26a69a" if up else "#ef5350"
        ax.vlines(i, b["low"], b["high"], color=col, linewidth=1)
        ax.add_patch(Rectangle((i - 0.35, min(b["open"], b["close"])), 0.7,
                               max(abs(b["close"] - b["open"]), 0.05), color=col))
    n = len(bars)
    lo, hi = sig["zone"]
    x0 = t_index.get(sig["tap1"][2], 0)
    ax.add_patch(Rectangle((x0 - 0.5, lo), n - x0, hi - lo, color="#2962ff", alpha=0.35))
    ax.axhline(sig["level"], color="#ff1744", linewidth=1.2)
    ax.text(0, sig["level"], f" 1H {sig['level']:.2f}", color="#ff1744", va="bottom", fontsize=8)
    for name, price, t in (sig["tap1"], sig["tap2"]):
        if t in t_index:
            ax.annotate(name, (t_index[t], price), color="#ffd600", fontsize=9, ha="center",
                        va="bottom" if sig["side"].startswith("SELL") else "top")
    for label, price, col, ls in (("Entry", sig["entry"], "white", "-"), ("SL", sig["sl"], "#ef5350", "--"),
                                  ("TP1", sig["tp1"], "#00e676", "--"), ("TP2", sig["tp2"], "#00e676", "--")):
        ax.hlines(price, n - 12, n - 0.5, color=col, linestyle=ls, linewidth=0.9)
        ax.text(n - 0.5, price, f" {label} {price:.2f}", color=col, va="center", fontsize=8)
    ax.set_xlim(-1, n + 7)
    ticks = list(range(0, n, 8))
    ax.set_xticks(ticks)
    ax.set_xticklabels([myt(bars[i]["time"])[-5:] for i in ticks], color="#aaa", fontsize=8)
    ax.tick_params(axis="y", colors="#aaa", labelsize=8)
    for sp in ax.spines.values():
        sp.set_color("#333")
    ax.set_title(f"Setup A · XAUUSD 15m — {sig['side'].split()[0]} (MYT)", color="white", fontsize=10)
    fig.tight_layout()
    fig.savefig(path, facecolor=fig.get_facecolor())
    plt.close(fig)
    return path


def follow_one(m15, state, t):
    """Follow one open signal (split trade):
    before TP1: SL touched -> loss.  TP1 touched -> half closed, SL of the rest moves to entry.
    after TP1:  back to entry -> rest closed at breakeven.  TP2 touched -> rest closed.
    Returns True when finished."""
    sell = t["side"] == "SELL"
    since = datetime.fromisoformat(t["bar"])
    entry = t.get("entry", t["sl"])
    tag = f"[Setup {t.get('setup', 'A')}] "
    result = None
    for b in [x for x in m15 if x["time"] > since]:
        msgs = []
        hit = lambda price, up: (b["high"] >= price) if up else (b["low"] <= price)
        if not t.get("tp1_hit"):
            if hit(t["sl"], sell):                                     # SL first (worst case)
                msgs.append(f"❌ {tag}<b>XAUUSD {t['side']} — SL hit</b> ({t['sl']:.2f})")
                result = "SL ❌"
            elif hit(t["tp1"], not sell):
                t["tp1_hit"] = True
                t["sl"] = entry
                msgs.append(f"✅ {tag}<b>XAUUSD {t['side']} — TP1 hit</b> ({t['tp1']:.2f})\n"
                            f"Half closed · move SL of the rest to entry {entry:.2f}")
                if hit(t["tp2"], not sell):
                    msgs.append(f"🎯 {tag}<b>XAUUSD {t['side']} — TP2 hit</b> ({t['tp2']:.2f})")
                    result = "TP2 🎯"
        else:
            if hit(t["sl"], sell):
                msgs.append(f"➖ {tag}<b>XAUUSD {t['side']} — rest closed at entry</b> ({entry:.2f})\nResult: TP1 + breakeven")
                result = "TP1 ✅ + BE"
            elif hit(t["tp2"], not sell):
                msgs.append(f"🎯 {tag}<b>XAUUSD {t['side']} — TP2 hit</b> ({t['tp2']:.2f})")
                result = "TP2 🎯"
        t["bar"] = b["time"].isoformat()
        for msg in msgs:
            send_telegram(msg + f"\n<i>{myt(b['time'])} MYT</i>")
            print(msg)
        if result:
            break
    if not result and datetime.now(timezone.utc) - datetime.fromisoformat(t["opened"]) > timedelta(hours=48):
        result = "TP1 ✅ (rest expired 48h)" if t.get("tp1_hit") else "expired 48h"
    if result:
        for e in state.get("log", []):
            if e["opened"] == t["opened"] and e["side"] == t["side"] and e.get("setup", "A") == t.get("setup", "A"):
                e["result"] = result
        return True
    return False


def follow_trade(m15, state):
    if "active" in state:                                       # old single-trade format
        state.setdefault("actives", []).append(state.pop("active"))
    state["actives"] = [t for t in state.get("actives", []) if not follow_one(m15, state, t)]


def daily_summary(state, now):
    """Every morning from 07:00 MYT: yesterday's signals + results (also shows the bot is alive)."""
    local = now + timedelta(hours=8)
    today = local.strftime("%Y-%m-%d")
    if local.hour < 7 or state.get("summary_date") == today:
        return
    since = state.get("summary_since")
    entries = [e for e in state.get("log", []) if not since or e["opened"] > since]
    if entries:
        parts = []
        for setup, name in (("A", "Setup A · 1H line"), ("B", "Setup B · EMA pullback")):
            es = [e for e in entries if e.get("setup", "A") == setup]
            if not es:
                parts.append(f"<b>{name}</b>: no signals")
                continue
            wins = sum(1 for e in es if "TP" in e.get("result", ""))
            losses = sum(1 for e in es if "SL" in e.get("result", ""))
            lines = [f"• {myt(datetime.fromisoformat(e['opened']))} {e['side']} @ {e['entry']:.2f} → "
                     f"{e.get('result', 'still open')}" for e in es]
            parts.append(f"<b>{name}</b>: {len(es)} signals · {wins} reached TP1 · {losses} SL\n" + "\n".join(lines))
        body = "\n\n".join(parts)
    else:
        body = "No setups since the last summary."
    today_news = [f"• {myt(t)[-5:]} {title}" for t, title in high_impact_news()
                  if (t + timedelta(hours=8)).strftime("%Y-%m-%d") == today]
    news_txt = ("\n\n📰 <b>Big USD news today</b> (no trades ±%d min):\n" % NEWS_MINUTES + "\n".join(today_news)
                if today_news else "\n\n📰 No big USD news today")
    send_telegram(f"📊 <b>Gold bot daily summary</b> ({local.strftime('%d %b')})\n{body}{news_txt}\n"
                  f"<i>Bot is running ✅</i>")
    state["summary_date"] = today
    state["summary_since"] = now.isoformat()


def fetch_fresh():
    """Fetch 5m candles; if the 5m candle that just closed isn't published yet, re-check every 20s (max 1 min)."""
    import time
    for attempt in range(3):                 # max ~1 min of re-checks (keeps Twelve Data credits safe)
        bars = fetch_5m()
        now = datetime.now(timezone.utc)
        expected = now.replace(second=0, microsecond=0) - timedelta(minutes=now.minute % 5 + 5)
        closed = [b for b in bars if (now - b["time"]).total_seconds() >= 5 * 60]
        if not closed or closed[-1]["time"] >= expected or not market_open(expected.replace(tzinfo=None)):
            print(f"latest closed 5m candle {closed[-1]['time'] if closed else None} (attempt {attempt + 1})")
            return bars
        time.sleep(20)
    print("latest candle still missing after retries; using what we have")
    return bars


_news = {"t": None, "events": []}


def high_impact_news():
    """High-impact USD events this week (refreshed every 3 hours). If the calendar can't be
    loaded, the last known list is used (and the bot keeps working)."""
    now = datetime.now(timezone.utc)
    if _news["t"] is None or now - _news["t"] > timedelta(hours=3):
        try:
            r = requests.get(NEWS_URL, timeout=20, headers={"User-Agent": "Mozilla/5.0 gold-scanner"})
            events = []
            for e in r.json():
                if e.get("impact") == "High" and e.get("country") in NEWS_CURRENCIES:
                    events.append((datetime.fromisoformat(e["date"]).astimezone(timezone.utc), e["title"]))
            _news.update(t=now, events=sorted(events))
        except Exception as ex:
            print("news calendar unavailable:", repr(ex))
            _news["t"] = now - timedelta(hours=2, minutes=45)   # retry in ~15 min
    return _news["events"]


def news_block(t):
    """(time, title) of a high-impact event within NEWS_MINUTES of time t, else None."""
    for et, title in high_impact_news():
        if abs((t - et).total_seconds()) <= NEWS_MINUTES * 60:
            return et, title
    return None


def handle_signal(sig, state, now, m15, m5):
    """Send a NEW signal once (news filter, chart, follow-up, auto-trade hook)."""
    setup = sig.get("setup", "A")
    sent = state.get("sent", [])
    if setup == "A":
        keys = [f"{sig['side']}|{sig['level']:.2f}", f"R2|{sig['tap2'][2].isoformat()}"]
    else:
        keys = [f"B|{sig['bar'].isoformat()}"]
        if sum(1 for t in state.get("actives", []) if t.get("setup") == "B") >= B_MAX_OPEN:
            print(f"Setup B: signal ignored, already {B_MAX_OPEN} Setup B trades open")
            return
    if any(k in sent for k in keys):
        print(f"Setup {setup}: already sent.")
        return
    blocked = news_block(now)
    if blocked:
        et, title = blocked
        send_telegram(f"⏸ <b>Setup {setup} · XAUUSD {sig['side']} skipped</b>\nHigh-impact news: {title} at "
                      f"{myt(et)} MYT\n<i>No trades {NEWS_MINUTES} min before/after big news</i>")
        state["sent"] = (sent + keys)[-80:]
        print("skipped for news:", title)
        return
    tf = 15 if setup == "A" else 5
    delay = int((now - (sig["bar"] + timedelta(minutes=tf))).total_seconds())
    msg = (format_msg(sig) if setup == "A" else format_msg_b(sig)) + f"\n<i>Sent {delay}s after the candle closed</i>"
    try:
        send_photo(draw_chart(m15, sig) if setup == "A" else draw_chart_b(m5, sig), msg)
    except Exception as e:                          # chart failed -> still send the text
        print("chart failed:", e)
        send_telegram(msg)
    state["sent"] = (sent + keys)[-80:]
    side = sig["side"].split()[0]
    state.setdefault("actives", []).append(dict(setup=setup, side=side, entry=sig["entry"], sl=sig["sl"],
                                                tp1=sig["tp1"], tp2=sig["tp2"], bar=sig["bar"].isoformat(),
                                                opened=sig["bar"].isoformat()))
    state["log"] = (state.get("log", []) + [dict(setup=setup, side=side, entry=sig["entry"],
                                                  opened=sig["bar"].isoformat())])[-80:]
    print("Signal sent:\n" + msg)
    if ON_SIGNAL:
        try:
            ON_SIGNAL(sig)
        except Exception as e:
            print("auto-trade error:", repr(e))
            send_telegram(f"⚠️ Auto-trade error: <code>{str(e)[:300]}</code>")


def run(state):
    global LAST_STATE
    LAST_STATE = state
    bars5 = fetch_fresh()
    now = datetime.now(timezone.utc)
    if os.environ.get("DUMP_DATA") == "true":
        print("CSV_START")
        for b in bars5:
            print(f"{b['time'].isoformat()},{b['open']},{b['high']},{b['low']},{b['close']}")
        print("CSV_END")
        return
    m5 = [b for b in bars5 if (now - b["time"]).total_seconds() >= 5 * 60]
    bars15 = to_15m(bars5)
    m15 = [b for b in bars15 if (now - b["time"]).total_seconds() >= 15 * 60]
    h1c = [b for b in to_1h(m15) if b["time"] + timedelta(hours=1) <= now]
    print("1H lines now: resistance=%s support=%s" % h1_levels(h1c))
    follow_trade(m5, state)                    # follow open trades on 5m candles (both setups)

    sig_a = scan(bars15) if SETUP_A else None
    if sig_a:
        sig_a["setup"] = "A"
        handle_signal(sig_a, state, now, m15, m5)
    sig_b = scan_b(bars5) if SETUP_B else None
    if sig_b:
        handle_signal(sig_b, state, now, m15, m5)
    if not sig_a and not sig_b:
        print("No signal.")
    daily_summary(state, now)


def main():
    if os.environ.get("TEST_MESSAGE") == "true":
        bars = fetch_5m()
        send_telegram(f"✅ <b>Gold bot connected</b>\nLatest XAUUSD 5m close: {bars[-1]['close']:.2f}\n"
                      f"Scanner is running. You'll get a message here when a setup appears.")
        print("Test message sent.")
        return
    state = load_state()
    try:
        run(state)
        state["errors"] = 0
    except Exception as e:
        state["errors"] = state.get("errors", 0) + 1
        print("ERROR:", repr(e))
        if state["errors"] == 3:                            # alert once after 3 failed checks in a row
            try:
                send_telegram(f"⚠️ <b>Gold bot problem</b>\nThe last 3 checks failed:\n<code>{str(e)[:300]}</code>")
            except Exception:
                pass
    with open(STATE_FILE, "w") as f:
        json.dump(state, f)
    if state.get("errors"):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
