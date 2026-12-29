from __future__ import annotations

from datetime import datetime, timezone, timedelta
import numpy as np
import pandas as pd


def add_indicators(df: pd.DataFrame) -> pd.DataFrame:
    required = {"open", "high", "low", "close"}
    missing = required.difference(df.columns)
    if missing:
        raise ValueError("Відсутні OHLC колонки: " + ", ".join(sorted(missing)))
    x = df.copy()
    for col in required:
        x[col] = pd.to_numeric(x[col], errors="coerce")
    close = x["close"]

    x["ema20"] = close.ewm(span=20, adjust=False).mean()
    x["ema50"] = close.ewm(span=50, adjust=False).mean()

    delta = close.diff()
    avg_gain = delta.clip(lower=0).ewm(alpha=1/14, adjust=False, min_periods=14).mean()
    avg_loss = (-delta.clip(upper=0)).ewm(alpha=1/14, adjust=False, min_periods=14).mean()
    rs = avg_gain / avg_loss.replace(0, np.nan)
    x["rsi"] = 100 - 100 / (1 + rs)
    x.loc[(avg_loss == 0) & (avg_gain > 0), "rsi"] = 100
    x.loc[(avg_loss == 0) & (avg_gain == 0), "rsi"] = 50

    fast = close.ewm(span=12, adjust=False).mean()
    slow = close.ewm(span=26, adjust=False).mean()
    macd = fast - slow
    x["macd_hist"] = macd - macd.ewm(span=9, adjust=False).mean()

    mid = close.rolling(20, min_periods=20).mean()
    sd = close.rolling(20, min_periods=20).std()
    upper, lower = mid + 2 * sd, mid - 2 * sd
    band_width = (upper - lower).replace(0, np.nan)
    x["bb_pos"] = ((close - lower) / band_width).fillna(0.5)

    candle_range = (x["high"] - x["low"]).clip(lower=0)
    safe_range = candle_range.replace(0, np.nan)
    body = (x["close"] - x["open"]).abs()
    upper_wick = (x["high"] - x[["open", "close"]].max(axis=1)).clip(lower=0)
    lower_wick = (x[["open", "close"]].min(axis=1) - x["low"]).clip(lower=0)
    x["body_ratio"] = (body / safe_range).fillna(0.0)
    x["upper_wick_ratio"] = (upper_wick / safe_range).fillna(0.0)
    x["lower_wick_ratio"] = (lower_wick / safe_range).fillna(0.0)
    x["range_avg"] = candle_range.replace(0, np.nan).rolling(20, min_periods=10).mean()
    x["range_ratio"] = (candle_range / x["range_avg"]).replace([np.inf, -np.inf], np.nan).fillna(0.0)
    return x.replace([np.inf, -np.inf], np.nan)


def _trend(df: pd.DataFrame) -> str:
    x = add_indicators(df).dropna(subset=["ema20", "ema50"])
    if len(x) < 2:
        return "UNKNOWN"
    row = x.iloc[-1]
    if row["ema20"] > row["ema50"] and row["close"] > row["ema20"]:
        return "UP"
    if row["ema20"] < row["ema50"] and row["close"] < row["ema20"]:
        return "DOWN"
    return "SIDE"


def _resample(df: pd.DataFrame, minutes: int) -> pd.DataFrame:
    # Source index is candle-open time; aggregate complete UTC buckets only.
    rule = f"{minutes}min"
    agg = df.resample(rule, label="left", closed="left").agg({
        "open": "first", "high": "max", "low": "min", "close": "last"
    }).dropna()
    if len(agg) > 0:
        now = pd.Timestamp.now(tz="UTC")
        last_bucket_start = agg.index[-1]
        if last_bucket_start + pd.Timedelta(minutes=minutes) > now:
            agg = agg.iloc[:-1]
    return agg


def _pattern(row, prev) -> tuple[str, str]:
    # Conservative visual-pattern labels; one candle is not a stand-alone trade setup.
    if row["range_ratio"] >= 1.35 and row["body_ratio"] >= 0.65:
        return "Momentum ↑" if row["close"] > row["open"] else "Momentum ↓", "STRONG"
    if row["body_ratio"] <= 0.30 and row["lower_wick_ratio"] >= 0.55:
        return "Pin Bar ↑", "REVERSAL_UP"
    if row["body_ratio"] <= 0.30 and row["upper_wick_ratio"] >= 0.55:
        return "Pin Bar ↓", "REVERSAL_DOWN"
    if row["close"] > row["open"] and prev["close"] < prev["open"] and row["close"] > prev["open"] and row["open"] < prev["close"]:
        return "Bullish Engulf", "REVERSAL_UP"
    if row["close"] < row["open"] and prev["close"] > prev["open"] and row["close"] < prev["open"] and row["open"] > prev["close"]:
        return "Bearish Engulf", "REVERSAL_DOWN"
    return "Немає", "NONE"


def _entry_window_seconds(candle_open_time, window: int) -> int:
    # Data timestamps represent the candle OPEN. A 1m candle closes 60 sec later.
    close_time = candle_open_time + timedelta(minutes=1)
    age = (datetime.now(timezone.utc) - close_time).total_seconds()
    if age < 0:
        return 0
    return max(0, int(np.ceil(window - age))) if age < window else 0


def analyze_market(df: pd.DataFrame, asset: str, source: str, entry_window: int = 10) -> dict:
    if len(df) < 80:
        raise ValueError("Потрібно не менше 80 завершених 1m свічок.")
    x = add_indicators(df).dropna(subset=[
        "ema20", "ema50", "rsi", "macd_hist", "bb_pos",
        "body_ratio", "range_ratio"
    ])
    if len(x) < 3:
        raise ValueError("Недостатньо даних після індикаторів.")

    row, prev = x.iloc[-1], x.iloc[-2]
    candle_time = pd.Timestamp(x.index[-1])
    if candle_time.tzinfo is None:
        candle_time = candle_time.tz_localize("UTC")
    else:
        candle_time = candle_time.tz_convert("UTC")
    candle_time_py = candle_time.to_pydatetime()

    m5 = _resample(df, 5)
    m15 = _resample(df, 15)
    trend1 = _trend(df)
    trend5 = _trend(m5) if len(m5) >= 55 else "UNKNOWN"
    trend15 = _trend(m15) if len(m15) >= 55 else "UNKNOWN"

    pattern, pattern_kind = _pattern(row, prev)
    momentum = "Сильний" if row["range_ratio"] >= 1.35 and row["body_ratio"] >= 0.65 else (
        "Вгору" if row["macd_hist"] > 0 and row["macd_hist"] > prev["macd_hist"] else
        "Вниз" if row["macd_hist"] < 0 and row["macd_hist"] < prev["macd_hist"] else "Слабкий"
    )

    call_points, put_points = 0, 0
    reasons = []
    if trend1 == "UP":
        call_points += 2; reasons.append("1m тренд спрямований угору")
    elif trend1 == "DOWN":
        put_points += 2; reasons.append("1m тренд спрямований униз")

    for tf, trend in (("5m", trend5), ("15m", trend15)):
        if trend == "UP":
            call_points += 2 if tf == "15m" else 1
            reasons.append(f"{tf} підтверджує рух угору")
        elif trend == "DOWN":
            put_points += 2 if tf == "15m" else 1
            reasons.append(f"{tf} підтверджує рух униз")

    if row["macd_hist"] > 0 and row["macd_hist"] > prev["macd_hist"]:
        call_points += 1; reasons.append("MACD-імпульс позитивний і посилюється")
    elif row["macd_hist"] < 0 and row["macd_hist"] < prev["macd_hist"]:
        put_points += 1; reasons.append("MACD-імпульс негативний і посилюється")

    if 50 < row["rsi"] < 68:
        call_points += 1; reasons.append("RSI підтримує бичачий імпульс без явної перекупленості")
    elif 32 < row["rsi"] < 50:
        put_points += 1; reasons.append("RSI підтримує ведмежий імпульс без явної перепроданості")
    elif row["rsi"] >= 70:
        reasons.append("RSI високий: ризик входу після перегріву")
    elif row["rsi"] <= 30:
        reasons.append("RSI низький: ризик входу після перепроданості")

    if pattern_kind == "STRONG":
        if row["close"] > row["open"]:
            call_points += 1; reasons.append("Свічка Momentum має сильне бичаче тіло")
        else:
            put_points += 1; reasons.append("Свічка Momentum має сильне ведмеже тіло")
    elif pattern_kind == "REVERSAL_UP":
        call_points += 1; reasons.append("Виявлено модель з потенційною реакцією вгору")
    elif pattern_kind == "REVERSAL_DOWN":
        put_points += 1; reasons.append("Виявлено модель з потенційною реакцією вниз")

    # Avoid chasing extreme RSI or trading against the 15m regime.
    if row["rsi"] >= 75:
        call_points = max(0, call_points - 2)
    if row["rsi"] <= 25:
        put_points = max(0, put_points - 2)

    direction = "WAIT"
    best = max(call_points, put_points)
    gap = abs(call_points - put_points)
    if call_points >= 5 and call_points >= put_points + 2 and trend15 != "DOWN":
        direction = "CALL"
    elif put_points >= 5 and put_points >= call_points + 2 and trend15 != "UP":
        direction = "PUT"

    # Strength is a deterministic rule score, NOT a statistical probability.
    strength = min(100, int(round(100 * best / 8)))
    aligned = sum(t == ("UP" if direction == "CALL" else "DOWN") for t in (trend1, trend5, trend15)) if direction != "WAIT" else 0
    if direction == "WAIT":
        quality = "Немає сигналу"
    elif aligned == 3 and best >= 7 and pattern_kind in ("STRONG", "REVERSAL_UP", "REVERSAL_DOWN"):
        quality = "Висока за правилами"
    elif aligned >= 2 and best >= 6:
        quality = "Середня за правилами"
    else:
        quality = "Низька за правилами"

    # Contradictory higher-timeframe context blocks the signal.
    if direction != "WAIT" and trend15 not in ("UNKNOWN", "SIDE", "UP" if direction == "CALL" else "DOWN"):
        direction = "WAIT"
        quality = "Конфлікт 15m"
        reasons.append("Сигнал заблоковано: 15m суперечить напрямку")

    seconds_left = _entry_window_seconds(candle_time_py, entry_window)
    candle_close_time = candle_time_py + timedelta(minutes=1)
    data_age_seconds = max(0.0, (datetime.now(timezone.utc) - candle_close_time).total_seconds())

    # A stale feed must never produce an actionable-looking CALL/PUT.
    if data_age_seconds > 120:
        if direction != "WAIT":
            reasons.append(f"Сигнал заблоковано: остання свічка застаріла ({int(data_age_seconds)} с)")
        direction = "WAIT"
        quality = "Дані застарілі"
        seconds_left = 0
    elif direction != "WAIT" and seconds_left <= 0:
        reasons.append("Сигнал заблоковано: коротке вікно після закриття свічки минуло")
        direction = "WAIT"
        quality = "Сигнал прострочений"
        seconds_left = 0

    if not reasons:
        reasons.append("Недостатньо підтверджень для CALL/PUT")
    else:
        reasons.append(f"Підсумок правил: CALL {call_points}, PUT {put_points}; розрив {gap}")

    return {
        "asset": asset, "direction": direction, "score": best,
        "strength": strength, "quality": quality, "close": float(row["close"]),
        "candle_time": candle_time_py, "rsi": float(row["rsi"]),
        "trend_1m": trend1, "trend_5m": trend5, "trend_15m": trend15,
        "pattern": pattern, "momentum": momentum, "entry_seconds_left": seconds_left,
        "data_age_seconds": int(data_age_seconds),
        "reasons": reasons, "source": source,
    }


def backtest_signals(raw: pd.DataFrame) -> dict:
    x = add_indicators(raw).reset_index(drop=True)
    # Backtest current 1m rules only; MTF resampling needs a timestamped full dataset.
    wins = losses = signals = 0
    for i in range(60, len(x) - 1):
        row, prev = x.iloc[i], x.iloc[i - 1]
        up = int(row["ema20"] > row["ema50"]) + int(row["close"] > row["ema20"])
        down = int(row["ema20"] < row["ema50"]) + int(row["close"] < row["ema20"])
        up += int(row["macd_hist"] > 0 and row["macd_hist"] > prev["macd_hist"])
        down += int(row["macd_hist"] < 0 and row["macd_hist"] < prev["macd_hist"])
        up += int(50 < row["rsi"] < 68)
        down += int(32 < row["rsi"] < 50)
        direction = "CALL" if up >= 4 and up >= down + 2 else (
            "PUT" if down >= 4 and down >= up + 2 else "WAIT"
        )
        if direction == "WAIT":
            continue
        signals += 1
        nxt = float(x.iloc[i + 1]["close"])
        cur = float(row["close"])
        if (direction == "CALL" and nxt > cur) or (direction == "PUT" and nxt < cur):
            wins += 1
        elif nxt != cur:
            losses += 1
    decided = wins + losses
    return {"candles": len(x), "signals": signals, "wins": wins, "losses": losses,
            "accuracy": 100 * wins / decided if decided else 0.0}
