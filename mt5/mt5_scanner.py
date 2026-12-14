"""
Gold scanner — MT5 version (runs on your Windows PC with MetaTrader 5 open).
Same strategy as the GitHub bot (scanner.py), but prices come live from YOUR broker via MT5.
Signals to Telegram. Optional auto-trading (AUTO_TRADE=yes in config.txt), demo accounts only by default.
"""
import os
import sys
import time
import json
from datetime import datetime, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
os.chdir(HERE)
sys.path.insert(0, os.path.dirname(HERE))   # scanner.py in the repo root (GitHub)
sys.path.insert(0, HERE)                    # or scanner.py next to this file (zip download)
try:
    sys.stdout.reconfigure(errors="replace")
except Exception:
    pass

# ---------- settings from config.txt ----------
cfg = {}
with open("config.txt", encoding="utf-8") as f:
    for line in f:
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            cfg[k.strip()] = v.strip()
for key in ("TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID"):
    if not cfg.get(key) or cfg[key].startswith("PASTE"):
        sys.exit(f"Please fill in {key} in config.txt")
os.environ["TELEGRAM_BOT_TOKEN"] = cfg["TELEGRAM_BOT_TOKEN"]
os.environ["TELEGRAM_CHAT_ID"] = cfg["TELEGRAM_CHAT_ID"]
SYMBOL = cfg.get("SYMBOL", "XAUUSD")
TAG = cfg.get("TAG", "🖥 MT5")
AUTO_TRADE = cfg.get("AUTO_TRADE", "no").lower() in ("yes", "y", "true", "1")
LOT = float(cfg.get("LOT", "0.01") or 0.01)
MAX_OPEN = int(cfg.get("MAX_OPEN", "3") or 3)
ALLOW_LIVE = cfg.get("ALLOW_LIVE", "no").lower() in ("yes", "y", "true", "1")
MAGIC = 151226                           # marks the bot's own trades

import MetaTrader5 as mt5   # noqa: E402
import scanner              # noqa: E402  (same strategy file as the GitHub bot)

# ---------- MT5 connection ----------
def connect():
    kwargs = {}
    if cfg.get("MT5_LOGIN"):
        kwargs = dict(login=int(cfg["MT5_LOGIN"]), password=cfg.get("MT5_PASSWORD", ""),
                      server=cfg.get("MT5_SERVER", ""))
    if not mt5.initialize(**kwargs):
        raise RuntimeError(f"Could not connect to MT5: {mt5.last_error()} (is MetaTrader 5 open and logged in?)")
    if not mt5.symbol_select(SYMBOL, True):
        names = [s.name for s in (mt5.symbols_get() or []) if "XAU" in s.name.upper()]
        raise RuntimeError(f"Symbol {SYMBOL} not found. Gold symbols on this broker: {names}")
    print(f"Connected to MT5: {mt5.account_info().server if mt5.account_info() else '?'} · {SYMBOL}")


_offset = {"sec": None}


def server_offset():
    """MT5 candle times are in broker server time; find its offset from UTC using a fresh tick."""
    tick = mt5.symbol_info_tick(SYMBOL)
    if tick is not None:
        diff = tick.time - time.time()
        rounded = round(diff / 1800) * 1800
        if abs(diff - rounded) < 180:          # fresh tick -> reliable offset
            _offset["sec"] = rounded
            try:
                json.dump({"offset": rounded}, open("mt5_offset.json", "w"))
            except Exception:
                pass
    if _offset["sec"] is None:
        try:
            _offset["sec"] = json.load(open("mt5_offset.json"))["offset"]
        except Exception:
            _offset["sec"] = 2 * 3600            # most brokers: GMT+2 in winter
    return _offset["sec"]


def fetch_15m_mt5():
    rates = mt5.copy_rates_from_pos(SYMBOL, mt5.TIMEFRAME_M15, 0, scanner.BARS_15M)
    if rates is None or len(rates) == 0:
        raise RuntimeError(f"MT5 gave no candles: {mt5.last_error()}")
    off = server_offset()
    bars = []
    for r in rates:
        t = datetime.fromtimestamp(int(r["time"]) - off, tz=timezone.utc)
        if scanner.market_open(t.replace(tzinfo=None)):
            bars.append(dict(time=t, open=float(r["open"]), high=float(r["high"]),
                             low=float(r["low"]), close=float(r["close"])))
    return bars


# ---------- plug MT5 into the scanner ----------
scanner.fetch_15m = fetch_15m_mt5
_send_text, _send_photo, _fmt = scanner.send_telegram, scanner.send_photo, scanner.format_msg
scanner.send_telegram = lambda text: _send_text(f"{TAG} · {text}")
scanner.send_photo = lambda path, caption: _send_photo(path, f"{TAG} · {caption}")
scanner.format_msg = lambda s: _fmt(s).replace("Twelve Data (may differ ~$1–2 from your broker)",
                                                 "MT5 live (your broker)")


# ---------- auto-trading (demo) ----------
def bot_positions():
    return [p for p in (mt5.positions_get(symbol=SYMBOL) or []) if p.magic == MAGIC]


def place_trade(sig):
    """Open a market trade for a new signal, with the signal's SL and TP on the order."""
    if not AUTO_TRADE:
        return
    say = lambda t: _send_text(f"{TAG} · 🤖 {t}")
    acc = mt5.account_info()
    if acc is None:
        return say("Not trading: no MT5 account connected.")
    if acc.trade_mode != mt5.ACCOUNT_TRADE_MODE_DEMO and not ALLOW_LIVE:
        return say("Not trading: this is a REAL account. Auto-trading is set to demo only.")
    term = mt5.terminal_info()
    if term is not None and not term.trade_allowed:
        return say("Not trading: turn ON the <b>Algo Trading</b> button in MT5.")
    open_now = bot_positions()
    if len(open_now) >= MAX_OPEN:
        return say(f"Skipped: already {len(open_now)} bot trades open (max {MAX_OPEN}).")

    info = mt5.symbol_info(SYMBOL)
    tick = mt5.symbol_info_tick(SYMBOL)
    sell = sig["side"].startswith("SELL")
    price = tick.bid if sell else tick.ask
    sl, tp = round(sig["sl"], info.digits), round(sig["tp1"], info.digits)
    # the market may have moved since the candle closed: SL/TP must still be on the right side
    min_dist = (info.trade_stops_level or 0) * info.point
    if (sell and not (sl - price > min_dist and price - tp > min_dist)) or \
       (not sell and not (price - sl > min_dist and tp - price > min_dist)):
        return say(f"Skipped: price {price:.2f} already too close to/past SL {sl:.2f} or TP {tp:.2f}.")

    step = info.volume_step or 0.01
    volume = max(info.volume_min, round(round(LOT / step) * step, 2))
    filling = mt5.ORDER_FILLING_FOK if info.filling_mode & 1 else (
        mt5.ORDER_FILLING_IOC if info.filling_mode & 2 else mt5.ORDER_FILLING_RETURN)
    request = dict(action=mt5.TRADE_ACTION_DEAL, symbol=SYMBOL, volume=volume,
                   type=mt5.ORDER_TYPE_SELL if sell else mt5.ORDER_TYPE_BUY, price=price,
                   sl=sl, tp=tp, deviation=50, magic=MAGIC, comment="GoldScanner",
                   type_time=mt5.ORDER_TIME_GTC, type_filling=filling)
    r = mt5.order_send(request)
    if r is None:
        return say(f"Order failed: {mt5.last_error()}")
    if r.retcode != mt5.TRADE_RETCODE_DONE:
        return say(f"Order failed: {r.retcode} {r.comment}")
    say(f"<b>Opened {'SELL' if sell else 'BUY'} {volume} lot</b> @ {r.price:.2f}\n"
        f"SL {sl:.2f} · TP {tp:.2f} · ticket {r.order}\n"
        f"Bot trades open: {len(open_now) + 1}/{MAX_OPEN} · {'DEMO' if acc.trade_mode == mt5.ACCOUNT_TRADE_MODE_DEMO else 'REAL'}")


scanner.ON_SIGNAL = place_trade


def main():
    connect()
    print("Gold scanner (MT5) running. Checks 5s after every 15m candle closes. Close this window to stop.")
    acc = mt5.account_info()
    mode = "DEMO" if acc and acc.trade_mode == mt5.ACCOUNT_TRADE_MODE_DEMO else "REAL"
    auto = (f"Auto-trading ON: {LOT} lot, max {MAX_OPEN} open" if AUTO_TRADE else "Auto-trading OFF (signals only)")
    if AUTO_TRADE and mode == "REAL" and not ALLOW_LIVE:
        auto = "Auto-trading BLOCKED: real account (demo only)"
    _send_text(f"{TAG} · ✅ <b>Gold bot (MT5) started</b> on this PC · {SYMBOL} · {mode}\n{auto}")
    print(auto)
    first = True
    while True:
        if not first:
            now = time.time()
            nxt = (int(now) // 900 + 1) * 900 + 5
            time.sleep(max(1, nxt - now))
        first = False
        try:
            if mt5.terminal_info() is None:
                mt5.shutdown()
                connect()
            print(datetime.now().strftime("%d %b %H:%M:%S"), end=" · ")
            scanner.main()
        except SystemExit:
            pass                                  # error already counted / alerted by scanner
        except Exception as e:
            print("ERROR:", repr(e))


if __name__ == "__main__":
    main()
