"""Risk rules in code: they have the final word over the model."""
import math
from datetime import datetime, timedelta, timezone

from . import exchange_stops, portfolio
from .i18n import t


def check_halt(cfg, state, prices):
    """Halts the whole portfolio after a large drop in equity. Returns the reason or None."""
    r = cfg["risk"]
    now = datetime.now(timezone.utc)
    if state.get("halted_until") and now.isoformat() < state["halted_until"]:
        return t("halted_until", date=state["halted_until"][:10])
    if portfolio.equity_of(state, prices) < state["start_eur"] * (1 - r["max_drawdown_pct"] / 100):
        state["halted_until"] = (now + timedelta(days=r["halt_days"])).isoformat()
        return t("halt_drawdown", dd=r["max_drawdown_pct"], days=r["halt_days"])
    return None


def round_step(price):
    """The size of the round numbers that stand out at this price: 1000 for BTC at 40 000, 100 for ETH at
    2 000, 1 for SOL at 80."""
    return 10 ** (math.floor(math.log10(price)) - 1) if price > 0 else 0


def buffered(cfg, level, price, atr):
    """A stop moved away from where the crowd's stops sit. The model sets its stop at a level it can see (a
    low, a support), so do many others, and a short wick through that level fills them all: on 2026-12-15
    the BTC stop at 40 750 sold 60 EUR above the day's low of 40 690, before a 5 % rebound. The level is
    moved stop_buffer_atr daily ATRs lower (default 0.25), and if it then sits just above a round number
    (within 0.1 ATR), 0.1 ATR below that round number. Without ATR the level is kept."""
    k = cfg["risk"].get("stop_buffer_atr", 0.25)
    if not atr or not k or not level:
        return level
    buf = k * atr
    level -= buf
    step = round_step(price)
    if step:
        below = math.floor(level / step) * step  # the round number at or just below the level
        if level - below < 0.1 * atr:
            level = below - 0.1 * atr
    return level


def stop_level(cfg, price, atr, model_stop):
    """Stop for a buy: the model's invalidation level moved off visible levels (see buffered; default 2 ATR
    below the price), but no closer than min_stop_atr daily ATRs (default 1, so ordinary noise does not
    shake us out) and no further than stop_loss_pct. stop_loss_pct wins when the two collide (a very volatile
    market)."""
    r = cfg["risk"]
    floor = price * (1 - r["stop_loss_pct"] / 100)
    if not atr:
        return round(model_stop, 8) if model_stop and floor <= model_stop < price else floor
    k = r.get("min_stop_atr") or 1.0
    stop = buffered(cfg, model_stop, price, atr) if model_stop and model_stop < price else price - max(2.0, k) * atr
    return round(max(floor, min(stop, price - k * atr)), 8)


def loss_at_stop(cfg, price, stop):
    """Share of a buy that is lost when the price falls to the stop, fees and slippage of the buy and of the
    sale included."""
    return (price - stop) / price + 2 * (cfg.get("fee_pct", 0) + cfg.get("slippage_pct", 0)) / 100


def tighten_stop(cfg, pos, signal, price, atr=None):
    """With an open position the model may raise the stop (never lower it). A position without a stop
    (coins bought outside the bot) gets its first stop within the same limits as a buy. A raised stop gets
    the same buffer off visible levels and keeps at least min_stop_atr daily ATRs below the price, like a
    new one: a stop the model pulls up right under the price sells on the first ordinary wick (to leave at
    once the model has "sell"). Returns the new level or None."""
    new = signal.get("stop_price")
    if pos["coin"] <= 0 or not new or new >= price:
        return None
    if not pos.get("stop_price"):
        pos["stop_price"] = pos["initial_stop"] = stop_level(cfg, price, atr, new)
        return pos["stop_price"]
    if atr:
        new = min(buffered(cfg, new, price, atr), price - (cfg["risk"].get("min_stop_atr") or 1.0) * atr)
    new = round(new, 8)
    if pos["stop_price"] < new:
        pos["stop_price"] = new
        return pos["stop_price"]
    return None


def trail_stop(cfg, pos, price, atr):
    """Trailing stop: remembers the highest price since the purchase and keeps the stop trailing_stop_atr
    daily ATRs below it. Only raises the stop, by at least 0.1 ATR at a time (so the order on Kraken is
    not replaced for every small tick). Returns the new level or None."""
    k = cfg["risk"].get("trailing_stop_atr", 2.0)
    if not k or not atr or pos["coin"] * price < cfg["risk"]["min_trade_eur"]:
        return None
    pos["peak_price"] = max(pos.get("peak_price") or price, price)
    level = round(pos["peak_price"] - k * atr, 8)
    current = pos.get("stop_price")
    if level >= price or (current and level < current + 0.1 * atr):
        return None
    pos["stop_price"] = level
    return level


def breakeven_stop(cfg, pos, price):
    """Break-even: once the highest price since the purchase is breakeven_r times the initial risk (entry
    price to the stop set at the buy) above the entry price, the stop moves to the price at which a sale gets
    the entry price back after the sale's fee and slippage. Once per position, and only when that is tighter
    than the current stop; never at or above the current price (that would sell at once). A position from
    before this rule takes its current stop as the initial one. Returns the new level or None."""
    k = cfg["risk"].get("breakeven_r", 1.0)
    entry = pos.get("entry_price")
    if not k or pos.get("breakeven") or not entry or pos["coin"] * price < cfg["risk"]["min_trade_eur"]:
        return None
    if not pos.get("initial_stop"):
        if not pos.get("stop_price"):
            return None
        pos["initial_stop"] = pos["stop_price"]
    risk_dist = entry - pos["initial_stop"]
    peak = max(pos.get("peak_price") or price, price)
    if risk_dist <= 0 or peak - entry < k * risk_dist:
        return None
    level = round(entry * (1 + (cfg.get("fee_pct", 0) + cfg.get("slippage_pct", 0)) / 100), 8)
    if level >= price:  # the price is back below it: wait, the peak condition stays met
        return None
    pos["breakeven"] = True
    if pos.get("stop_price") and pos["stop_price"] >= level:  # the stop is already at least as tight
        return None
    pos["stop_price"] = level
    return level


def protective_exit(cfg, pos, price):
    """Stop-loss / take-profit: always active, regardless of the model and of a halt. With a stop order
    resting on Kraken the bot's own stop is only the backup: it acts when the price is well below that
    order's level, i.e. the exchange did not sell."""
    r = cfg["risk"]
    resting = pos.get("exchange_stop")
    if resting and pos["coin"] > 0 and price > resting["level"] * (1 - exchange_stops.GRACE_PCT / 100):
        if r.get("take_profit_pct") and pos["entry_price"] and \
                price >= pos["entry_price"] * (1 + r["take_profit_pct"] / 100):
            return {"side": "sell", "coin": pos["coin"], "why": "TAKE-PROFIT"}
        return None
    if pos["coin"] > 0 and pos.get("stop_price") and price <= pos["stop_price"]:
        return {"side": "sell", "coin": pos["coin"], "why": t("why_stop_model", level=pos["stop_price"])}
    if pos["coin"] > 0 and pos["entry_price"]:
        if price <= pos["entry_price"] * (1 - r["stop_loss_pct"] / 100):
            return {"side": "sell", "coin": pos["coin"], "why": "STOP-LOSS"}
        if r.get("take_profit_pct") and price >= pos["entry_price"] * (1 + r["take_profit_pct"] / 100):
            return {"side": "sell", "coin": pos["coin"], "why": "TAKE-PROFIT"}
    return None


def decide(cfg, state, pair, prices, signal, atr=None):
    """Turns the model's signal for one pair into an order. The rules in code have the final word."""
    r = cfg["risk"]
    price = prices[pair]
    pos = state["positions"][pair]

    if signal["action"] == "hold":
        return {"side": "none", "why": t("why_hold")}
    # only buys need the threshold: a sale lowers the risk, and blocking it keeps a position the model
    # no longer wants (three BTC sales at 0.58-0.60 were blocked two days before a stop sold lower)
    if signal["action"] == "buy" and signal["confidence"] < r["min_confidence"]:
        return {"side": "none", "why": t("why_low_conf", conf=signal["confidence"], min=r["min_confidence"])}

    if signal["action"] == "buy":
        equity = portfolio.equity_of(state, prices)
        total_exposure = equity - state["eur"]
        room_total = equity * r["max_exposure_pct"] / 100 - total_exposure
        per_pair_pct = r.get("max_exposure_per_pair_pct", r["max_exposure_pct"])
        room_pair = equity * per_pair_pct / 100 - pos["coin"] * price
        eur = min(state["eur"] * signal["size_pct"] / 100, r["max_trade_eur"],
                  room_total, room_pair, state["eur"])
        stop = stop_level(cfg, price, atr, signal.get("stop_price"))
        loss = loss_at_stop(cfg, price, stop)
        # risk-based size: a fall to the stop costs at most risk_per_trade_pct of the equity, so a wider stop
        # (a volatile market) means a smaller buy and every stop costs about the same
        risk_pct = r.get("risk_per_trade_pct")
        if risk_pct:
            eur = min(eur, equity * risk_pct / 100 / loss)
        if eur < r["min_trade_eur"]:
            return {"side": "none", "why": t("why_buy_too_small")}
        why = t("why_buy", stop=stop, pct=(stop / price - 1) * 100)
        if risk_pct:
            why += t("why_buy_risk", risk=eur * loss, pct=eur * loss / equity * 100)
        return {"side": "buy", "eur": round(eur, 2), "stop_price": stop, "why": why}

    coin = pos["coin"] * signal["size_pct"] / 100
    if coin * price < r["min_trade_eur"]:
        return {"side": "none", "why": t("why_nothing_to_sell")}
    return {"side": "sell", "coin": coin, "why": t("why_sell")}
