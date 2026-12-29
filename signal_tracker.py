from __future__ import annotations

import csv
import json
from pathlib import Path

PENDING_FILE = "pending_signals_v23.json"
OUTCOMES_FILE = "signal_outcomes_v23.csv"


def _read_pending(app_dir: Path) -> list[dict]:
    path = app_dir / PENDING_FILE
    if not path.exists():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, list) else []
    except (OSError, json.JSONDecodeError):
        return []


def _write_pending(app_dir: Path, items: list[dict]) -> None:
    path = app_dir / PENDING_FILE
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(items, ensure_ascii=False, indent=2), encoding="utf-8")
    temp.replace(path)


def record_signal(app_dir: Path, signal: dict) -> None:
    items = _read_pending(app_dir)
    key = (signal["asset"], signal["candle_time_utc"], signal["direction"])
    if any((x.get("asset"), x.get("candle_time_utc"), x.get("direction")) == key for x in items):
        return
    items.append(signal)
    _write_pending(app_dir, items)


def resolve_signals(app_dir: Path, asset: str, candles) -> int:
    """Evaluate each signal against the first subsequent completed 1m candle close."""
    pending = _read_pending(app_dir)
    keep, resolved = [], []
    if candles is None or candles.empty:
        return 0

    idx = candles.index
    for item in pending:
        if item.get("asset") != asset:
            keep.append(item)
            continue
        try:
            signal_time = __import__("pandas").Timestamp(item["candle_time_utc"])
            if signal_time.tzinfo is None:
                signal_time = signal_time.tz_localize("UTC")
            else:
                signal_time = signal_time.tz_convert("UTC")
            candidates = [i for i, stamp in enumerate(idx) if stamp > signal_time]
            if not candidates:
                keep.append(item)
                continue
            i = candidates[0]
            next_time = idx[i]
            delta_seconds = (next_time - signal_time).total_seconds()
            # Skip ambiguous results when the feed missed the immediate next candle.
            if delta_seconds > 120:
                keep.append(item)
                continue
            close = float(candles.iloc[i]["close"])
            reference = float(item["reference_price"])
            direction = item["direction"]
            outcome = "WIN" if ((direction == "CALL" and close > reference) or
                                (direction == "PUT" and close < reference)) else (
                                "LOSS" if close != reference else "DRAW")
            resolved.append({
                "signal_time_utc": item.get("signal_time_utc", ""),
                "asset": asset,
                "direction": direction,
                "reference_price": reference,
                "next_candle_time_utc": next_time.isoformat(),
                "next_candle_close": close,
                "outcome": outcome,
                "evaluation": "next_1m_close_direction_only",
            })
        except (KeyError, TypeError, ValueError, IndexError):
            keep.append(item)

    if resolved:
        path = app_dir / OUTCOMES_FILE
        fields = list(resolved[0].keys())
        new_file = not path.exists()
        with path.open("a", newline="", encoding="utf-8") as f:
            writer = csv.DictWriter(f, fieldnames=fields)
            if new_file:
                writer.writeheader()
            writer.writerows(resolved)
    _write_pending(app_dir, keep)
    return len(resolved)


def get_stats(app_dir: Path) -> dict:
    path = app_dir / OUTCOMES_FILE
    wins = losses = draws = 0
    by_asset: dict[str, dict] = {}
    if path.exists():
        try:
            with path.open("r", newline="", encoding="utf-8") as f:
                for row in csv.DictReader(f):
                    outcome = row.get("outcome")
                    if outcome not in ("WIN", "LOSS", "DRAW"):
                        continue
                    wins += outcome == "WIN"
                    losses += outcome == "LOSS"
                    draws += outcome == "DRAW"
                    asset = row.get("asset", "—")
                    stats = by_asset.setdefault(asset, {"wins": 0, "losses": 0, "draws": 0})
                    stats[{"WIN": "wins", "LOSS": "losses", "DRAW": "draws"}[outcome]] += 1
        except OSError:
            pass
    decided = wins + losses
    return {
        "wins": wins, "losses": losses, "draws": draws,
        "accuracy": 100 * wins / decided if decided else 0.0,
        "by_asset": by_asset,
    }
