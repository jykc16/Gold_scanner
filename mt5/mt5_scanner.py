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
MAX_OPEN = int(cfg.get("MAX_OPEN", "3") or 3)          # Setup A: max signals open
MAX_OPEN_B = int(cfg.get("MAX_OPEN_B", "3") or 3)      # Setup B: max signals open
SETUP_B_ON = cfg.get("SETUP_B", "no").lower() in ("yes", "y", "true", "1")
ALLOW_LIVE = cfg.get("ALLOW_LIVE", "no").lower() in ("yes", "y", "true", "1")
MARTINGALE = cfg.get("MARTINGALE", "no").lower() in ("yes", "y", "true", "1")
MART_MULT = float(cfg.get("MART_MULT", "2") or 2)
MART_STEPS = int(cfg.get("MART_STEPS", "2") or 2)
MAGIC = 151226                           # Setup A trades
MAGIC_B = 151227                         # Setup B trades
MAGICS = (MAGIC, MAGIC_B)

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


def fetch_5m_mt5():
    rates = mt5.copy_rates_from_pos(SYMBOL, mt5.TIMEFRAME_M5, 0, 5000)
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
scanner.fetch_5m = fetch_5m_mt5
scanner.SETUP_B = SETUP_B_ON
scanner.B_MAX_OPEN = MAX_OPEN_B
_send_text, _send_photo, _fmt = scanner.send_telegram, scanner.send_photo, scanner.format_msg
scanner.send_telegram = lambda text: _send_text(f"{TAG} · {text}")
scanner.send_photo = lambda path, caption: _send_photo(path, f"{TAG} · {caption}")
_fmt_b = scanner.format_msg_b
_feed = lambda txt: txt.replace("Twelve Data (may differ ~$1–2 from your broker)", "MT5 live (your broker)")
scanner.format_msg = lambda s: _feed(_fmt(s))
scanner.format_msg_b = lambda s: _feed(_fmt_b(s))


# ---------- auto-trading (demo) ----------
def bot_positions(magic=None):
    keep = MAGICS if magic is None else (magic,)
    return [p for p in (mt5.positions_get(symbol=SYMBOL) or []) if p.magic in keep]


def open_signals(magic):
    """Number of signals of one setup with at least one trade still open (each signal = 2 trades)."""
    return len({p.comment.split()[0] for p in bot_positions(magic) if p.comment.startswith("G")})


def send_order(sell, volume, price, sl, tp, comment, filling, magic=MAGIC):
    request = dict(action=mt5.TRADE_ACTION_DEAL, symbol=SYMBOL, volume=volume,
                   type=mt5.ORDER_TYPE_SELL if sell else mt5.ORDER_TYPE_BUY, price=price,
                   sl=sl, tp=tp, deviation=50, magic=magic, comment=comment,
                   type_time=mt5.ORDER_TIME_GTC, type_filling=filling)
    return mt5.order_send(request)


def martingale_step():
    """Consecutive Setup A losses (SL before TP1) among the latest CLOSED signals, capped at MART_STEPS."""
    log = [e for e in scanner.LAST_STATE.get("log", []) if e.get("setup", "A") == "A" and "result" in e]
    streak = 0
    for e in reversed(log):
        r = e["result"]
        if "SL" in r and "TP" not in r:
            streak += 1
        elif "TP" in r:
            break
        # 'expired' without TP: neutral, keep looking back
    return min(streak, MART_STEPS)


def place_trade(sig):
    """Split trade for a new signal: trade A closes at TP1, trade B runs to TP2.
    When A hits TP1, manage_breakeven() moves B's SL to its entry."""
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
    setup = sig.get("setup", "A")
    magic, limit = (MAGIC, MAX_OPEN) if setup == "A" else (MAGIC_B, MAX_OPEN_B)
    say = lambda t: _send_text(f"{TAG} · 🤖 [Setup {setup}] {t}")
    n_open = open_signals(magic)
    if n_open >= limit:
        return say(f"Skipped: already {n_open} Setup {setup} signals open (max {limit}).")

    info = mt5.symbol_info(SYMBOL)
    tick = mt5.symbol_info_tick(SYMBOL)
    sell = sig["side"].startswith("SELL")
    price = tick.bid if sell else tick.ask
    sl = round(sig["sl"], info.digits)
    tp1, tp2 = round(sig["tp1"], info.digits), round(sig["tp2"], info.digits)
    min_dist = (info.trade_stops_level or 0) * info.point
    if (sell and not (sl - price > min_dist and price - tp1 > min_dist)) or \
       (not sell and not (price - sl > min_dist and tp1 - price > min_dist)):
        return say(f"Skipped: price {price:.2f} already too close to/past SL {sl:.2f} or TP1 {tp1:.2f}.")

    lot, mart_txt = LOT, ""
    if setup == "A" and MARTINGALE:
        if acc.trade_mode == mt5.ACCOUNT_TRADE_MODE_DEMO:
            k = martingale_step()
            lot = LOT * (MART_MULT ** k)
            mart_txt = (f"\nMartingale step {k}/{MART_STEPS}: " +
                        (f"{k} loss(es) in a row → lot ×{MART_MULT ** k:g}" if k else "last signal won → base lot"))
        else:
            mart_txt = "\nMartingale is demo-only → base lot on this real account"
    step = info.volume_step or 0.01
    volume = max(info.volume_min, round(round(lot / step) * step, 2))
    filling = mt5.ORDER_FILLING_FOK if info.filling_mode & 1 else (
        mt5.ORDER_FILLING_IOC if info.filling_mode & 2 else mt5.ORDER_FILLING_RETURN)
    sid = f"G{setup}{int(time.time()) % 100000}"
    done = []
    for label, tp in (("TP1", tp1), ("TP2", tp2)):
        r = send_order(sell, volume, price, sl, tp, f"{sid} {label}", filling, magic)
        if r is None or r.retcode != mt5.TRADE_RETCODE_DONE:
            err = mt5.last_error() if r is None else f"{r.retcode} {r.comment}"
            say(f"Order {label} failed: {err}")
        else:
            done.append((label, r))
    if done:
        mode = "DEMO" if acc.trade_mode == mt5.ACCOUNT_TRADE_MODE_DEMO else "REAL"
        lines = "\n".join(f"{lab}: ticket {r.order} @ {r.price:.2f} → TP {tp1 if lab == 'TP1' else tp2:.2f}" for lab, r in done)
        say(f"<b>Opened {'SELL' if sell else 'BUY'} 2 × {volume} lot</b> · SL {sl:.2f}\n{lines}\n"
            f"When TP1 hits, I move the TP2 trade's SL to entry.\nSetup {setup} signals open: {n_open + 1}/{limit} · {mode}{mart_txt}")


def manage_breakeven():
    """If a signal's TP1 trade is gone (TP1 hit) but its TP2 trade is open, move the TP2 trade's SL to entry."""
    pos = bot_positions()
    open_ids = {p.comment.split()[0] for p in pos if p.comment.endswith("TP1")}
    for p in pos:
        if not p.comment.endswith("TP2"):
            continue
        sid = p.comment.split()[0]
        sell = p.type == mt5.POSITION_TYPE_SELL
        at_entry = abs(p.sl - p.price_open) < 1e-6 or (sell and p.sl <= p.price_open) or (not sell and p.sl >= p.price_open)
        if sid in open_ids or at_entry:
            continue
        tick = mt5.symbol_info_tick(SYMBOL)
        now_price = tick.ask if sell else tick.bid
        if (sell and now_price >= p.price_open) or (not sell and now_price <= p.price_open):
            # price already back at/through entry -> close the rest at market (breakeven-ish)
            r = mt5.order_send(dict(action=mt5.TRADE_ACTION_DEAL, symbol=SYMBOL, volume=p.volume,
                                    type=mt5.ORDER_TYPE_BUY if sell else mt5.ORDER_TYPE_SELL, position=p.ticket,
                                    price=now_price, deviation=50, magic=p.magic, comment=f"{sid} BE",
                                    type_time=mt5.ORDER_TIME_GTC))
            _send_text(f"{TAG} · 🤖 TP1 hit, price already back at entry → closed the TP2 trade ({p.ticket}) @ {now_price:.2f}")
            continue
        r = mt5.order_send(dict(action=mt5.TRADE_ACTION_SLTP, symbol=SYMBOL, position=p.ticket,
                                sl=p.price_open, tp=p.tp))
        if r is not None and r.retcode == mt5.TRADE_RETCODE_DONE:
            _send_text(f"{TAG} · 🤖 TP1 hit → SL of the TP2 trade ({p.ticket}) moved to entry {p.price_open:.2f}")
        else:
            print("breakeven move failed:", None if r is None else (r.retcode, r.comment))


scanner.ON_SIGNAL = place_trade


def main():
    connect()
    print("Gold scanner (MT5) running. Checks 5s after every 5m candle closes. Close this window to stop.")
    acc = mt5.account_info()
    mode = "DEMO" if acc and acc.trade_mode == mt5.ACCOUNT_TRADE_MODE_DEMO else "REAL"
    auto = (f"Auto-trading ON: 2 × {LOT} lot per signal (TP1 + TP2) · Setup A max {MAX_OPEN} open"
            f"{f' · martingale ×{MART_MULT:g} max {MART_STEPS} steps (demo only)' if MARTINGALE else ''}"
            f" · Setup B {'max ' + str(MAX_OPEN_B) + ' open' if SETUP_B_ON else 'OFF'}"
            if AUTO_TRADE else "Auto-trading OFF (signals only)")
    if AUTO_TRADE and mode == "REAL" and not ALLOW_LIVE:
        auto = "Auto-trading BLOCKED: real account (demo only)"
    _send_text(f"{TAG} · ✅ <b>Gold bot (MT5) started</b> on this PC · {SYMBOL} · {mode}\n{auto}")
    print(auto)
    first = True
    while True:
        if not first:
            nxt = (int(time.time()) // 300 + 1) * 300 + 5
            while time.time() < nxt:                  # every 10s: move SL to entry after TP1
                if AUTO_TRADE:
                    try:
                        manage_breakeven()
                    except Exception as e:
                        print("breakeven check error:", repr(e))
                time.sleep(max(1, min(10, nxt - time.time())))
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
