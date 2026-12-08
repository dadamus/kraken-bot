"""Alerts to the phone (alerts.py) and the trailing stop (risk.trail_stop)."""
import json
import sys
from datetime import datetime, timedelta

import pytest

from krakenbot import alerts, cli, exchange_stops, homeassistant, kraken, market, risk
from conftest import BASE_CFG, make_state

NOW = datetime(2026, 11, 7, 12, 0)


@pytest.fixture
def pushed(monkeypatch):
    """Captures notifications instead of calling Home Assistant."""
    sent = []
    monkeypatch.setattr(homeassistant, "ha_conf", lambda cfg: {"url": "http://ha", "token": "x",
                                                               "notify": "notify.mobile_app_phone"})
    monkeypatch.setattr(homeassistant, "ha_post", lambda ha, path, body: sent.append((path, body)))
    return sent


# ---------------------------------------------------------------- alerts
def test_send_goes_to_the_notify_service(cfg, pushed):
    assert alerts.send(cfg, "Title", "Body")
    assert pushed == [("services/notify/mobile_app_phone", {"title": "Title", "message": "Body"})]


def test_send_without_notify_only_prints(cfg, monkeypatch, capsys):
    monkeypatch.setattr(homeassistant, "ha_conf", lambda cfg: None)
    assert not alerts.send(cfg, "Title", "Body")
    assert "[alert] Title: Body" in capsys.readouterr().out


def test_send_never_raises(cfg, monkeypatch):
    monkeypatch.setattr(homeassistant, "ha_conf", lambda cfg: {"notify": "notify.x"})
    monkeypatch.setattr(homeassistant, "ha_post", lambda *a: (_ for _ in ()).throw(RuntimeError("HA down")))
    assert not alerts.send(cfg, "Title", "Body")


def test_problem_is_sent_once_repeated_later_and_resolved(cfg, pushed):
    state = {}
    alerts.problem(state, "exchange_stop", "stop order failed")
    assert alerts.flush(cfg, state, NOW) and len(pushed) == 1
    assert not alerts.flush(cfg, state, NOW + timedelta(hours=5)) and len(pushed) == 1  # no spam
    assert alerts.flush(cfg, state, NOW + timedelta(hours=6)) and len(pushed) == 2  # still broken: reminder
    alerts.problem(state, "exchange_stop")
    assert alerts.flush(cfg, state, NOW + timedelta(hours=7))
    assert pushed[-1][1] == {"title": "Kraken bot: resolved", "message": "Works again: stop order failed"}
    assert state["alerts_sent"] == {} and not alerts.flush(cfg, state, NOW + timedelta(hours=8))


def test_run_watch_alerts_on_failed_cycle_and_refreshes(cfg, pushed):
    watch = alerts.RunWatch(lambda: cfg)
    watch.cycle(0, "")
    watch.cycle(1, "RuntimeError: Claude did not return a full answer")
    assert "exit code 1" in pushed[-1][1]["message"] and "Claude" in pushed[-1][1]["message"]
    pushed.clear()
    for _ in range(2):
        watch.refresh(1, "ConnectionError")
    assert pushed == []  # one or two failures happen
    watch.refresh(1, "ConnectionError")
    assert "3 times in a row" in pushed[-1][1]["message"]
    watch.refresh(1, "ConnectionError")
    assert len(pushed) == 1  # not every time
    watch.refresh(0, "")
    assert pushed[-1][1]["message"] == "Refresh works again."
    watch.refresh(0, "")
    assert len(pushed) == 2


def test_run_watch_survives_a_broken_config(pushed):
    watch = alerts.RunWatch(lambda: json.loads("not json"))
    watch.cycle(2, "boom")
    assert len(pushed) == 1


def test_exchange_stop_failure_becomes_a_problem(cfg, monkeypatch):
    cfg["live_validate_only"] = False
    monkeypatch.setattr(kraken, "kraken_private", lambda *a: (_ for _ in ()).throw(RuntimeError("EAPI:Invalid key")))
    state = make_state()
    exchange_stops.sync(cfg, state, {"XBTEUR": {"key": "XXBTZEUR", "lot_decimals": 8, "ordermin": 0.0001}},
                        {"XBTEUR": 70000.0})
    assert "EAPI:Invalid key" in state["problems"]["exchange_stop"]
    monkeypatch.setattr(kraken, "kraken_private", lambda path, data: {"open": {}})
    exchange_stops.sync(cfg, state, {"XBTEUR": {"key": "XXBTZEUR", "lot_decimals": 8, "ordermin": 0.0001}},
                        {"XBTEUR": 70000.0})
    assert state["problems"] == {}


# ---------------------------------------------------------------- trailing stop
def held(**kw):
    return {"coin": 0.01, "entry_price": 60000.0, "stop_price": 57000.0, **kw}


def test_trailing_stop_follows_the_peak_up_only(cfg):
    pos = held()
    assert risk.trail_stop(cfg, pos, 60000.0, 1000.0) == 58000.0  # 2 ATR below the first peak
    assert risk.trail_stop(cfg, pos, 61000.0, 1000.0) == 59000.0
    assert risk.trail_stop(cfg, pos, 60500.0, 1000.0) is None  # price falls: the stop stays
    assert pos["stop_price"] == 59000.0 and pos["peak_price"] == 61000.0
    assert risk.trail_stop(cfg, pos, 61050.0, 1000.0) is None  # less than 0.1 ATR higher: no churn
    assert risk.trail_stop(cfg, pos, 61100.0, 1000.0) == 59100.0


def test_trailing_never_lowers_a_higher_model_stop(cfg):
    pos = held(stop_price=59500.0)
    assert risk.trail_stop(cfg, pos, 61000.0, 1000.0) is None and pos["stop_price"] == 59500.0


def test_trailing_off_without_atr_position_or_when_disabled(cfg):
    assert risk.trail_stop(cfg, held(), 61000.0, None) is None
    assert risk.trail_stop(cfg, held(coin=0.0001), 61000.0, 1000.0) is None  # 6 EUR: dust
    cfg["risk"]["trailing_stop_atr"] = 0
    assert risk.trail_stop(cfg, held(), 61000.0, 1000.0) is None
    cfg["risk"]["trailing_stop_atr"] = 1.5
    assert risk.trail_stop(cfg, held(), 61000.0, 1000.0) == 59500.0


def test_peak_is_set_on_buy_and_cleared_on_sale(cfg):
    from krakenbot import portfolio
    state = make_state()
    portfolio.paper_execute(cfg, state, "XBTEUR", {"side": "buy", "eur": 100.0}, 100.0)
    pos = state["positions"]["XBTEUR"]
    assert pos["peak_price"] == pytest.approx(100.1)  # the fill with slippage
    portfolio.paper_execute(cfg, state, "XBTEUR", {"side": "sell", "coin": pos["coin"]}, 120.0)
    assert pos["peak_price"] is None


# ---------------------------------------------------------------- break-even
def bought(**kw):  # entry 60 000, stop at the buy 57 000: the initial risk (1R) is 3 000
    return {"coin": 0.01, "entry_price": 60000.0, "stop_price": 57000.0, "initial_stop": 57000.0, **kw}


def test_breakeven_moves_the_stop_after_1r(cfg):
    pos = bought()
    assert risk.breakeven_stop(cfg, pos, 62900.0) is None  # 0.97R
    # the entry price plus the sale's fee and slippage (0.4 + 0.1 %): a sale there gets the entry back
    assert risk.breakeven_stop(cfg, pos, 63000.0) == pytest.approx(60300.0)
    assert pos["stop_price"] == pytest.approx(60300.0) and pos["breakeven"] is True
    pos["stop_price"] = 59000.0  # once per position, even if the stop were lower again
    assert risk.breakeven_stop(cfg, pos, 64000.0) is None


def test_breakeven_counts_the_peak_since_the_purchase(cfg):
    pos = bought(peak_price=63100.0)  # 1R was reached between two refreshes
    assert risk.breakeven_stop(cfg, pos, 61000.0) == pytest.approx(60300.0)


def test_breakeven_waits_while_the_price_is_below_the_level(cfg):
    pos = bought(peak_price=63100.0)
    assert risk.breakeven_stop(cfg, pos, 60200.0) is None and not pos.get("breakeven")  # would sell at once
    assert risk.breakeven_stop(cfg, pos, 60500.0) == pytest.approx(60300.0)


def test_breakeven_never_lowers_a_tighter_stop(cfg):
    pos = bought(stop_price=61000.0)  # the trailing stop or the model is already above break-even
    assert risk.breakeven_stop(cfg, pos, 63000.0) is None
    assert pos["stop_price"] == 61000.0 and pos["breakeven"] is True


def test_breakeven_takes_the_current_stop_of_an_older_position(cfg):
    pos = {"coin": 0.01, "entry_price": 60000.0, "stop_price": 57000.0}  # from before 2.14.0
    assert risk.breakeven_stop(cfg, pos, 62000.0) is None and pos["initial_stop"] == 57000.0
    assert risk.breakeven_stop(cfg, pos, 63000.0) == pytest.approx(60300.0)


def test_breakeven_off_without_stop_entry_position_or_when_disabled(cfg):
    assert risk.breakeven_stop(cfg, bought(stop_price=None, initial_stop=None), 70000.0) is None
    assert risk.breakeven_stop(cfg, bought(entry_price=None), 70000.0) is None
    assert risk.breakeven_stop(cfg, bought(coin=0.0001), 70000.0) is None  # 7 EUR: dust
    cfg["risk"]["breakeven_r"] = 0
    assert risk.breakeven_stop(cfg, bought(), 70000.0) is None
    cfg["risk"]["breakeven_r"] = 2
    assert risk.breakeven_stop(cfg, bought(), 65900.0) is None
    assert risk.breakeven_stop(cfg, bought(), 66000.0) == pytest.approx(60300.0)


def test_a_buy_sets_the_initial_stop_and_a_sale_clears_it(cfg):
    from krakenbot import portfolio
    state = make_state()
    portfolio.paper_execute(cfg, state, "XBTEUR", {"side": "buy", "eur": 100.0, "stop_price": 92.0}, 100.0)
    pos = state["positions"]["XBTEUR"]
    assert pos["initial_stop"] == 92.0 and "breakeven" not in pos
    pos["breakeven"] = True
    portfolio.paper_execute(cfg, state, "XBTEUR", {"side": "buy", "eur": 50.0, "stop_price": 95.0}, 104.0)
    assert pos["initial_stop"] == 95.0 and "breakeven" not in pos  # adding: a new thesis, a new risk
    portfolio.paper_execute(cfg, state, "XBTEUR", {"side": "sell", "coin": pos["coin"]}, 120.0)
    assert "initial_stop" not in pos and "breakeven" not in pos


def test_refresh_moves_the_stop_to_breakeven_and_saves_it(isolated, monkeypatch):
    (isolated / "config.json").write_text(json.dumps(BASE_CFG), encoding="utf-8")
    state = make_state(eur=0, XBTEUR={"coin": 0.01, "entry_price": 60000.0, "stop_price": 58000.0,
                                       "initial_stop": 58000.0})
    state["last_cycle"] = {"date": datetime.now().strftime("%Y-%m-%d %H:%M"), "prices": {}, "atr": {"XBTEUR": 1500.0}}
    (isolated / "state.json").write_text(json.dumps(state), encoding="utf-8")
    monkeypatch.setattr(market, "fetch_price", lambda pair: {"XBTEUR": 62500.0, "ETHEUR": 2000.0, "SOLEUR": 80.0}[pair])
    monkeypatch.setattr(sys, "argv", ["bot.py", "--ha"])
    cli.main()
    saved = json.loads((isolated / "state.json").read_text(encoding="utf-8"))["positions"]["XBTEUR"]
    # trailing alone: 62 500 - 2 x 1 500 = 59 500; break-even (1R = 2 000 reached) lifts it to 60 300
    assert saved["stop_price"] == pytest.approx(60300.0) and saved["breakeven"] is True


def test_refresh_raises_the_stop_and_saves_it(isolated, monkeypatch):
    (isolated / "config.json").write_text(json.dumps(BASE_CFG), encoding="utf-8")
    state = make_state(eur=0, XBTEUR={"coin": 0.01, "entry_price": 60000.0, "stop_price": 57000.0})
    state["last_cycle"] = {"date": datetime.now().strftime("%Y-%m-%d %H:%M"), "prices": {}, "atr": {"XBTEUR": 1000.0}}
    (isolated / "state.json").write_text(json.dumps(state), encoding="utf-8")
    monkeypatch.setattr(market, "fetch_price", lambda pair: {"XBTEUR": 62000.0, "ETHEUR": 2000.0, "SOLEUR": 80.0}[pair])
    monkeypatch.setattr(sys, "argv", ["bot.py", "--ha"])
    cli.main()
    saved = json.loads((isolated / "state.json").read_text(encoding="utf-8"))["positions"]["XBTEUR"]
    assert saved["stop_price"] == 60000.0 and saved["peak_price"] == 62000.0 and saved["coin"] == 0.01


def test_failed_extra_cycle_alerts_and_does_not_crash_the_refresh(isolated, monkeypatch, pushed):
    (isolated / "config.json").write_text(json.dumps(BASE_CFG), encoding="utf-8")
    state = make_state()
    state["last_cycle"] = {"date": "2000-01-01 08:05", "prices": {"XBTEUR": 100.0}, "atr": {"XBTEUR": 1.0}}
    (isolated / "state.json").write_text(json.dumps(state), encoding="utf-8")
    monkeypatch.setattr(market, "fetch_price", lambda pair: 200.0)  # a big move: an extra cycle
    monkeypatch.setattr(cli, "daily_cycle", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("Claude overloaded")))
    monkeypatch.setattr(homeassistant, "ha_publish", lambda *a, **k: None)
    monkeypatch.setattr(sys, "argv", ["bot.py", "--ha"])
    cli.main()  # does not raise
    assert "Claude overloaded" in pushed[-1][1]["message"]
    saved = json.loads((isolated / "state.json").read_text(encoding="utf-8"))
    assert saved["extra_cycles"]["n"] == 1  # counted: the next refresh does not retry at once
