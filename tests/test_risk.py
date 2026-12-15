"""Risk rules: stop levels, protective exits, order sizing, simulated execution, the drawdown halt."""
import pytest

from krakenbot import portfolio, risk
from conftest import make_state, signal

PRICES = {"XBTEUR": 100.0, "ETHEUR": 100.0, "SOLEUR": 100.0}


# ---------------------------------------------------------------- stop_level
@pytest.mark.parametrize("model_stop, atr, expected", [
    (None, 2.0, 96.0),    # no level from the model: 2 ATR below the price
    (97.0, 2.0, 97.0),    # the model's level within limits
    (99.0, 2.0, 98.0),    # too close - moved to 1 ATR so noise does not shake us out
    (50.0, 2.0, 92.0),    # too far - at most stop_loss_pct (8%)
    (101.0, 2.0, 96.0),   # above the price makes no sense - same as no level
    (None, 10.0, 92.0),   # ATR larger than 8% - the limit wins
    (95.0, None, 95.0),   # without ATR: the model's level if within limits
    (50.0, None, 92.0),
    (None, None, 92.0),
])
def test_stop_level(cfg, model_stop, atr, expected):
    cfg["risk"]["stop_buffer_atr"] = 0  # the limits alone; the buffer has its own tests below
    assert risk.stop_level(cfg, 100.0, atr, model_stop) == pytest.approx(expected)


@pytest.mark.parametrize("model_stop, atr, expected", [
    (97.0, 4.0, 94.0),    # 0.75 ATR - moved out to min_stop_atr 1.5
    (90.0, 4.0, 90.0),    # 2.5 ATR - the model's level stays
    (None, 4.0, 92.0),    # no level: 2 ATR
    (95.0, 10.0, 85.0),   # 1.5 ATR = 15 % - within stop_loss_pct 20 %
    (95.0, 15.0, 80.0),   # 1.5 ATR = 22.5 % - stop_loss_pct wins
])
def test_stop_level_with_min_stop_atr(cfg, model_stop, atr, expected):
    cfg["risk"].update(min_stop_atr=1.5, stop_loss_pct=20, stop_buffer_atr=0)
    assert risk.stop_level(cfg, 100.0, atr, model_stop) == pytest.approx(expected)


# ---------------------------------------------------------------- buffer off visible levels
def test_btc_stop_of_2026_12_07_would_have_survived_the_wick(cfg):
    """The real case: buy at 44 263, the model's stop 40 750, ATR 3 439, the low on 12-15 was 40 690."""
    cfg["risk"].update(min_stop_atr=1.5, stop_loss_pct=20)
    stop = risk.stop_level(cfg, 44263.0, 3439.0, 40750.0)
    assert stop < 40690.0
    assert stop == pytest.approx(44263.0 - 1.5 * 3439.0)  # here the min_stop_atr distance is the wider one
    cfg["risk"]["min_stop_atr"] = 1.0
    assert risk.stop_level(cfg, 44263.0, 3439.0, 40750.0) == pytest.approx(40750.0 - 0.25 * 3439.0)  # 39 890


@pytest.mark.parametrize("level, price, atr, expected", [
    (40750.0, 44000.0, 3400.0, 39900.0),   # 0.25 ATR lower, far enough from 39 000
    (40500.0, 44000.0, 3400.0, 39650.0),   # 0.25 ATR lower lands 650 above 39 000: kept
    (40600.0, 44000.0, 2000.0, 39800.0),   # lands 100 above the round 40 000: under it, by 0.1 ATR
    (2010.0, 2150.0, 80.0, 1990.0),        # ETH: 1 990 is 90 above 1 900, step 100 - kept
    (2025.0, 2150.0, 80.0, 1992.0),        # ETH: 2 005 is 5 above 2 000 - under it
    (95.0, 100.0, None, 95.0),             # without ATR the level is kept
])
def test_buffer_moves_the_stop_off_the_level(cfg, level, price, atr, expected):
    assert risk.buffered(cfg, level, price, atr) == pytest.approx(expected)


def test_buffer_can_be_switched_off(cfg):
    cfg["risk"]["stop_buffer_atr"] = 0
    assert risk.buffered(cfg, 40750.0, 44000.0, 3400.0) == 40750.0


@pytest.mark.parametrize("price, step", [(41237.0, 1000), (2049.0, 100), (83.3, 1), (0.52, 0.01)])
def test_round_step(price, step):
    assert risk.round_step(price) == pytest.approx(step)


# ---------------------------------------------------------------- tighten_stop
def test_position_without_stop_gets_first_stop(cfg):
    cfg["risk"]["stop_buffer_atr"] = 0
    pos = {"coin": 1.0, "stop_price": None}
    assert risk.tighten_stop(cfg, pos, signal(stop=95.0), 100.0, atr=2.0) == 95.0
    assert pos["stop_price"] == 95.0


def test_first_stop_respects_limits(cfg):
    pos = {"coin": 1.0, "stop_price": None}
    assert risk.tighten_stop(cfg, pos, signal(stop=50.0), 100.0, atr=2.0) == 92.0


def test_stop_can_only_go_up(cfg):
    pos = {"coin": 1.0, "stop_price": 95.0}
    assert risk.tighten_stop(cfg, pos, signal(stop=90.0), 100.0) is None
    assert pos["stop_price"] == 95.0
    assert risk.tighten_stop(cfg, pos, signal(stop=97.0), 100.0) == 97.0
    assert pos["stop_price"] == 97.0


def test_raised_stop_keeps_min_stop_atr_from_the_price(cfg):
    """On 2026-12-15 the model wrote that the stop was "just under the price": a raised stop may not do that."""
    cfg["risk"].update(min_stop_atr=1.5, stop_buffer_atr=0)
    pos = {"coin": 1.0, "stop_price": 90.0}
    assert risk.tighten_stop(cfg, pos, signal(stop=98.0), 100.0, atr=2.0) == 97.0  # capped at 1.5 ATR
    assert risk.tighten_stop(cfg, pos, signal(stop=99.0), 100.0, atr=2.0) is None  # capped again: no change
    assert pos["stop_price"] == 97.0


def test_raised_stop_gets_the_buffer(cfg):
    pos = {"coin": 1.0, "stop_price": 80.0}
    assert risk.tighten_stop(cfg, pos, signal(stop=95.0), 100.0, atr=2.0) == pytest.approx(94.5)


def test_raise_never_lowers_through_the_cap(cfg):
    cfg["risk"].update(min_stop_atr=1.5)
    pos = {"coin": 1.0, "stop_price": 97.5}  # e.g. a break-even stop, tighter than the cap
    assert risk.tighten_stop(cfg, pos, signal(stop=99.0), 100.0, atr=2.0) is None
    assert pos["stop_price"] == 97.5


@pytest.mark.parametrize("pos, stop", [
    ({"coin": 0.0, "stop_price": None}, 95.0),   # no position
    ({"coin": 1.0, "stop_price": 95.0}, 101.0),  # stop above the price
    ({"coin": 1.0, "stop_price": 95.0}, None),   # the model gave no level
])
def test_tighten_stop_ignores(cfg, pos, stop):
    assert risk.tighten_stop(cfg, pos, signal(stop=stop), 100.0) is None


# ---------------------------------------------------------------- protective_exit
@pytest.mark.parametrize("pos, price, why", [
    ({"coin": 1, "entry_price": 100, "stop_price": 95}, 94.9, "STOP (level 95)"),
    ({"coin": 1, "entry_price": 100, "stop_price": None}, 92.0, "STOP-LOSS"),   # fixed -8% from entry
    ({"coin": 1, "entry_price": 100, "stop_price": 80}, 91.9, "STOP-LOSS"),     # also below the model's stop
    ({"coin": 1, "entry_price": 100, "stop_price": 95}, 115.0, "TAKE-PROFIT"),
])
def test_protective_exit_sells_everything(cfg, pos, price, why):
    order = risk.protective_exit(cfg, pos, price)
    assert order == {"side": "sell", "coin": 1, "why": why}


@pytest.mark.parametrize("pos, price", [
    ({"coin": 1, "entry_price": 100, "stop_price": 95}, 96.0),
    ({"coin": 0, "entry_price": None, "stop_price": None}, 1.0),
    ({"coin": 1, "entry_price": None, "stop_price": None}, 1.0),  # no entry price = no fixed stop
])
def test_protective_exit_keeps_position(cfg, pos, price):
    assert risk.protective_exit(cfg, pos, price) is None


def test_take_profit_can_be_disabled(cfg):
    cfg["risk"]["take_profit_pct"] = 0
    assert risk.protective_exit(cfg, {"coin": 1, "entry_price": 100}, 500.0) is None


# ---------------------------------------------------------------- decide
def test_hold_and_weak_signals_do_nothing(cfg):
    state = make_state()
    assert risk.decide(cfg, state, "XBTEUR", PRICES, signal("hold"))["side"] == "none"
    weak = risk.decide(cfg, state, "XBTEUR", PRICES, signal("buy", confidence=0.6))
    assert weak["side"] == "none" and "threshold" in weak["why"]


def test_buy_is_capped_by_max_trade(cfg):
    order = risk.decide(cfg, make_state(), "XBTEUR", PRICES, signal("buy", size_pct=50), atr=2.0)
    assert order["side"] == "buy" and order["eur"] == 200  # 50% of 1000 = 500, limit 200
    assert order["stop_price"] == 96.0 and "stop 96" in order["why"]


def test_risk_based_size_shrinks_with_a_wider_stop(cfg):
    # 0.5 % of 1000 EUR equity at the stop; the loss counts the stop distance plus fees and slippage
    # of the buy and the sale (2 x (0.4 + 0.1) % = 1 %)
    cfg["risk"].update(risk_per_trade_pct=0.5, stop_loss_pct=20)
    calm = risk.decide(cfg, make_state(), "XBTEUR", PRICES, signal("buy", size_pct=50), atr=2.0)
    assert calm["stop_price"] == 96.0 and calm["eur"] == pytest.approx(100.0)  # 5 / (4 % + 1 %)
    wild = risk.decide(cfg, make_state(), "XBTEUR", PRICES, signal("buy", size_pct=50), atr=4.0)
    assert wild["stop_price"] == 92.0 and wild["eur"] == pytest.approx(55.56)  # 5 / (8 % + 1 %)
    assert "risk at the stop 5.00 EUR (0.5% of equity)" in wild["why"]


def test_risk_based_size_never_exceeds_the_other_limits(cfg):
    cfg["risk"]["risk_per_trade_pct"] = 5  # 50 EUR at a 5 % loss would allow 1000 EUR
    order = risk.decide(cfg, make_state(), "XBTEUR", PRICES, signal("buy", size_pct=50), atr=2.0)
    assert order["eur"] == 200  # max_trade_eur
    assert "risk at the stop 10.00 EUR (1.0% of equity)" in order["why"]


def test_risk_based_size_below_the_minimum_buys_nothing(cfg):
    cfg["risk"]["risk_per_trade_pct"] = 0.05  # 0.50 EUR at a 9 % loss = 5.56 EUR < min_trade_eur 10
    order = risk.decide(cfg, make_state(), "XBTEUR", PRICES, signal("buy", size_pct=50), atr=4.0)
    assert order["side"] == "none"


def test_without_risk_per_trade_the_size_is_unchanged(cfg):
    order = risk.decide(cfg, make_state(), "XBTEUR", PRICES, signal("buy", size_pct=10), atr=2.0)
    assert order["eur"] == 100 and "risk at the stop" not in order["why"]


def test_buy_is_capped_by_pair_exposure(cfg):
    state = make_state(eur=750, XBTEUR={"coin": 2.5, "entry_price": 100})  # 250 EUR in BTC, limit 30% = 300
    order = risk.decide(cfg, state, "XBTEUR", PRICES, signal("buy", size_pct=100))
    assert order["eur"] == pytest.approx(50)


def test_no_buy_when_total_exposure_full(cfg):
    state = make_state(eur=400, ETHEUR={"coin": 3, "entry_price": 100}, SOLEUR={"coin": 3, "entry_price": 100})
    order = risk.decide(cfg, state, "XBTEUR", PRICES, signal("buy", size_pct=100))
    assert order["side"] == "none" and "limit" in order["why"]


def test_no_buy_below_minimum(cfg):
    order = risk.decide(cfg, make_state(), "XBTEUR", PRICES, signal("buy", size_pct=0.5))
    assert order["side"] == "none"


def test_sell_part_of_position(cfg):
    state = make_state(eur=0, XBTEUR={"coin": 2.0, "entry_price": 90})
    order = risk.decide(cfg, state, "XBTEUR", PRICES, signal("sell", size_pct=25))
    assert order == {"side": "sell", "coin": 0.5, "why": "model signal"}


def test_sell_needs_no_confidence_threshold(cfg):
    # a sale lowers the risk: min_confidence (0.65) only gates buys
    state = make_state(eur=0, XBTEUR={"coin": 2.0, "entry_price": 90})
    order = risk.decide(cfg, state, "XBTEUR", PRICES, signal("sell", confidence=0.58, size_pct=100))
    assert order == {"side": "sell", "coin": 2.0, "why": "model signal"}


def test_sell_without_position_does_nothing(cfg):
    order = risk.decide(cfg, make_state(), "XBTEUR", PRICES, signal("sell", size_pct=100))
    assert order["side"] == "none"


# ---------------------------------------------------------------- paper_execute
def test_paper_buy_and_sell_with_fees(cfg):
    state = make_state()
    fill, coin = portfolio.paper_execute(cfg, state, "XBTEUR", {"side": "buy", "eur": 200, "stop_price": 96}, 100.0)
    pos = state["positions"]["XBTEUR"]
    assert fill == pytest.approx(100.1)  # 0.1% slippage
    assert coin == pytest.approx(200 * 0.996 / 100.1)  # 0.4% fee
    assert state["eur"] == 800
    assert pos["entry_price"] == pytest.approx(200 / coin)  # the entry cost includes fees
    assert pos["stop_price"] == 96

    portfolio.paper_execute(cfg, state, "XBTEUR", {"side": "sell", "coin": pos["coin"]}, 110.0)
    assert state["eur"] == pytest.approx(800 + coin * 110 * 0.999 * 0.996)
    assert pos == {"coin": 0.0, "entry_price": None, "stop_price": None, "peak_price": None}


def test_second_buy_averages_entry_and_replaces_stop(cfg):
    state = make_state()
    portfolio.paper_execute(cfg, state, "XBTEUR", {"side": "buy", "eur": 100, "stop_price": 90}, 100.0)
    portfolio.paper_execute(cfg, state, "XBTEUR", {"side": "buy", "eur": 100, "stop_price": 110}, 120.0)
    pos = state["positions"]["XBTEUR"]
    assert pos["entry_price"] == pytest.approx(200 / pos["coin"])
    assert 100 < pos["entry_price"] < 120
    assert pos["stop_price"] == 110


def test_partial_sell_keeps_stop(cfg):
    state = make_state(eur=0, XBTEUR={"coin": 2.0, "entry_price": 100, "stop_price": 95})
    portfolio.paper_execute(cfg, state, "XBTEUR", {"side": "sell", "coin": 1.0}, 100.0)
    assert state["positions"]["XBTEUR"]["coin"] == 1.0
    assert state["positions"]["XBTEUR"]["stop_price"] == 95


# ---------------------------------------------------------------- check_halt
def test_drawdown_halts_buying(cfg):
    state = make_state(eur=790)  # -21% from the start
    reason = risk.check_halt(cfg, state, PRICES)
    assert "drawdown" in reason and state["halted_until"]
    state["eur"] = 1000  # the pause continues even after a rebound
    assert "halted" in risk.check_halt(cfg, state, PRICES)


def test_no_halt_on_small_loss(cfg):
    state = make_state(eur=900)
    assert risk.check_halt(cfg, state, PRICES) is None and state["halted_until"] is None
