"""The daily cycle's marker (.last_run): done only at the end, repeated after a restart, never once orders went out."""
import importlib.util
from pathlib import Path

import pytest

from krakenbot import alerts, cli, cycle_marker
from conftest import make_state

DAY = "2026-12-24"
ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def marker(tmp_path, monkeypatch):
    path = tmp_path / ".last_run"
    monkeypatch.setenv(cycle_marker.ENV, str(path))
    return path


def container_stop():
    raise SystemExit(0)  # what addon.py's SIGTERM handler does while the bot runs


def test_done_only_after_the_cycle_ended(marker):
    def run():
        assert not cycle_marker.done(marker, DAY)
        return 0, ""
    assert cycle_marker.run_daily(marker, DAY, run) == ("ran", 0, "")
    assert marker.read_text() == DAY
    assert cycle_marker.done(marker, DAY) and not cycle_marker.done(marker, "2026-12-25")


def test_a_cycle_cut_off_by_a_restart_runs_again(marker):
    with pytest.raises(SystemExit):
        cycle_marker.run_daily(marker, DAY, container_stop)
    assert not cycle_marker.done(marker, DAY)
    assert cycle_marker.run_daily(marker, DAY, lambda: (0, ""))[0] == "ran"
    assert cycle_marker.done(marker, DAY)


def test_a_failed_cycle_is_not_retried(marker):
    assert cycle_marker.run_daily(marker, DAY, lambda: (1, "no credit")) == ("ran", 1, "no credit")
    assert cycle_marker.done(marker, DAY)


def test_interruptions_are_capped(marker):
    runs = []

    def killed():
        runs.append(1)
        return -9, ""
    outcomes = [cycle_marker.run_daily(marker, DAY, killed)[0] for _ in range(4)]
    assert outcomes == ["interrupted"] * 3 + ["attempts"]
    assert len(runs) == 3 and cycle_marker.done(marker, DAY)


def test_cut_off_while_trading_is_not_repeated_until_the_file_is_deleted(marker):
    def run():
        cycle_marker.orders_started()
        container_stop()
    with pytest.raises(SystemExit):
        cycle_marker.run_daily(marker, DAY, run)
    assert marker.read_text() == f"{DAY} orders"
    never = lambda: pytest.fail("the cycle was repeated")
    assert cycle_marker.run_daily(marker, DAY, never)[0] == "orders"
    assert cycle_marker.done(marker, DAY)
    marker.unlink()
    assert cycle_marker.run_daily(marker, DAY, lambda: (0, ""))[0] == "ran"


def test_an_unfinished_yesterday_does_not_count_today(marker):
    marker.write_text("2026-12-23 orders")
    assert cycle_marker.run_daily(marker, DAY, lambda: (0, ""))[0] == "ran"


def test_nothing_is_marked_without_the_addon(tmp_path, monkeypatch):
    monkeypatch.delenv(cycle_marker.ENV, raising=False)
    cycle_marker.orders_started()
    assert not list(tmp_path.iterdir())


def test_spot_alerts(monkeypatch):
    sent = []
    monkeypatch.setattr(alerts, "send", lambda cfg, title, message: sent.append(message))
    watch = alerts.RunWatch(dict)
    watch.daily("ran", 0, "")
    watch.daily("interrupted", -9, "")
    assert sent == []
    watch.daily("ran", 1, "boom")
    watch.daily("orders", None, "")
    watch.daily("attempts", None, "")
    assert len(sent) == 3 and "boom" in sent[0] and "Kraken" in sent[1] and "3" in sent[2]


# the real container loops, with the bot process and the clock replaced
@pytest.mark.parametrize("folder", ["kraken_bot", "kraken_cfd"])
def test_addon_repeats_the_cycle_after_a_restart(folder, tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT / "kraken_cfd"))
    monkeypatch.syspath_prepend(str(ROOT / "kraken_bot"))
    monkeypatch.setenv("CFD_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("BOT_DATA_DIR", str(tmp_path))
    for name in ("BOT_LANGUAGE", "BOT_ENTRY_PRICES", "CFD_EXECUTION", cycle_marker.ENV):
        monkeypatch.setenv(name, "")  # main() sets them: restored after the test
    spec = importlib.util.spec_from_file_location(f"{folder}_addon", ROOT / folder / "addon.py")
    addon = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(addon)
    marker = tmp_path / ".last_run"
    monkeypatch.setattr(addon, "LAST_RUN", marker)
    monkeypatch.setattr(addon, "DATA", tmp_path)
    monkeypatch.setattr(addon, "load_options", lambda: {"run_time": "00:00"})
    monkeypatch.setattr(addon, "ensure_config", lambda *a: None)
    monkeypatch.setattr(addon.panel, "serve", lambda *a: None)
    monkeypatch.setattr(addon.signal, "signal", lambda *a: None)
    cycles = []

    def run(*args):
        if not args:
            cycles.append(marker.read_text())
            if len(cycles) == 1:
                container_stop()
        return 0, ""
    monkeypatch.setattr(addon, "run", run)
    monkeypatch.setattr(addon.time, "sleep", lambda s: container_stop())
    for _ in range(3):  # cut off, repeated, already done
        with pytest.raises(SystemExit):
            addon.main()
    assert [c.split(" ", 1)[1] for c in cycles] == ["start 1", "start 2"]
    assert len(marker.read_text().split()) == 1


@pytest.mark.parametrize("live, trigger, expected", [
    (True, None, f"{DAY} orders"),
    (True, {"kind": "big_move"}, f"{DAY} start 1"),  # an extra cycle is not the daily one
    (False, None, f"{DAY} start 1"),  # paper sends no orders: repeating it is harmless
])
def test_spot_cycle_marks_before_the_orders(marker, monkeypatch, cfg, live, trigger, expected):
    marker.write_text(f"{DAY} start 1")
    pairs = cfg["pairs"]
    monkeypatch.setattr(cli, "load_markets", lambda *a: ({p: {} for p in pairs}, {p: 100.0 for p in pairs}, {},
                                                         {p: [] for p in pairs}))
    monkeypatch.setattr(cli.market, "fetch_news", lambda feeds: [])
    monkeypatch.setattr(cli.kraken, "sync_live", lambda *a: {})
    monkeypatch.setattr(cli, "load_context", lambda *a: {})
    monkeypatch.setattr(cli.triggers, "cycle_info", lambda trigger: {})
    monkeypatch.setattr(cli.claude, "ask_claude", lambda *a: ({p: {} for p in pairs}, "s"))
    monkeypatch.setattr(cli.forecast, "chart", lambda *a: {})

    def orders(*args):
        assert marker.read_text() == expected
        container_stop()
    monkeypatch.setattr(cli, "execute_signals", orders)
    with pytest.raises(SystemExit):
        cli.daily_cycle(cfg, make_state(), live, False, "live", trigger=trigger)
