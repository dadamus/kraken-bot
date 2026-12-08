#!/usr/bin/env python3
"""Copies the shared package into the add-on that uses it.

Home Assistant builds every add-on from its own folder only, so kraken_cfd carries a copy of the Kraken bot's
package (kraken_bot/krakenbot: market data, indicators, cost tracking, the Home Assistant client).
Run this after changing kraken_bot/krakenbot; the shared-copy test fails while the copy differs.

  python scripts/sync_krakenbot.py
"""
import shutil
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
COPIES = [("kraken_bot/krakenbot", "kraken_cfd/krakenbot")]


def main():
    for source, target in COPIES:
        src, dst = ROOT / source, ROOT / target
        if dst.exists():
            shutil.rmtree(dst)
        shutil.copytree(src, dst, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
        print(f"copied {source} -> {target}")


if __name__ == "__main__":
    main()
