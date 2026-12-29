from __future__ import annotations

import requests
import pandas as pd
import yfinance as yf

BINANCE_KLINES = "https://api.binance.com/api/v3/klines"

SUPPORTED_ASSETS = {
    "EUR/USD": {"kind": "forex", "symbol": "EURUSD=X"},
    "GBP/USD": {"kind": "forex", "symbol": "GBPUSD=X"},
    "USD/JPY": {"kind": "forex", "symbol": "JPY=X"},
    "BTC/USDT": {"kind": "crypto", "symbol": "BTCUSDT"},
    "ETH/USDT": {"kind": "crypto", "symbol": "ETHUSDT"},
    "SOL/USDT": {"kind": "crypto", "symbol": "SOLUSDT"},
}


def _fetch_binance(symbol: str) -> pd.DataFrame:
    response = requests.get(
        BINANCE_KLINES,
        params={"symbol": symbol, "interval": "1m", "limit": 1000},
        timeout=15,
        headers={"User-Agent": "PocketOptionAISignals/2.0"},
    )
    response.raise_for_status()
    payload = response.json()
    if not isinstance(payload, list) or len(payload) < 80:
        raise RuntimeError(f"Недостатньо 1m свічок Binance для {symbol}")
    names = ["open_time", "open", "high", "low", "close", "volume",
             "close_time", "quote_volume", "trades", "taker_buy_base",
             "taker_buy_quote", "ignore"]
    df = pd.DataFrame(payload, columns=names)
    df["time"] = pd.to_datetime(df["open_time"], unit="ms", utc=True)
    for col in ("open", "high", "low", "close", "volume"):
        df[col] = pd.to_numeric(df[col], errors="coerce")
    # Binance includes the currently forming candle as the final row.
    return df.set_index("time")[["open", "high", "low", "close", "volume"]].iloc[:-1].dropna()


def _fetch_forex(symbol: str) -> pd.DataFrame:
    raw = yf.download(
        symbol, period="5d", interval="1m", auto_adjust=False,
        progress=False, threads=False, timeout=20
    )
    if raw is None or raw.empty:
        raise RuntimeError(f"Yahoo Finance не повернув 1m дані для {symbol}")
    if isinstance(raw.columns, pd.MultiIndex):
        raw.columns = raw.columns.get_level_values(0)
    raw.columns = [str(c).lower() for c in raw.columns]
    required = ["open", "high", "low", "close"]
    if any(c not in raw.columns for c in required):
        raise RuntimeError("Yahoo Finance не повернув повний OHLC набір")
    df = raw[required].copy()
    df.index = pd.to_datetime(df.index, utc=True)
    # Drop latest possibly incomplete candle.
    return df.dropna().iloc[:-1]


def fetch_market_data(asset: str, metadata: dict):
    if metadata["kind"] == "crypto":
        return _fetch_binance(metadata["symbol"]), "Binance Spot"
    return _fetch_forex(metadata["symbol"]), "Yahoo Finance (можлива затримка)"
