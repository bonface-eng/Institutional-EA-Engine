'''SMT (Same Market Trend) divergence detection utilities.

The SMT model looks for correlated symbol pairs where, at a sweep time, one
symbol (A) makes a new extreme (high for bullish, low for bearish) while the
paired symbol (B) fails to do so within a tolerance.  The correlation between
the pair must exceed a configurable threshold, otherwise the signal is ignored.

The implementation is pure‑function and can be unit‑tested with synthetic
candles.
'''

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import List, Tuple, Dict, Optional

from src.core.contracts import Candle, OrderType


@dataclass(frozen=True)
class SmtSignal:
    """Result of an SMT divergence check.

    Attributes
    ----------
    symbol_a: str
        Primary symbol where the extreme occurred.
    symbol_b: str
        Paired symbol that failed to follow.
    direction: OrderType
        BUY for bullish extreme, SELL for bearish extreme.
    sweep_time: datetime
        Timestamp of the sweep candle on symbol A.
    extreme_price: float
        The new high/low price on symbol A.
    reference_price: float
        The extreme price on symbol B at the same time (used for tolerance).
    correlation: float
        Rolling correlation coefficient at the time of the sweep.
    """

    symbol_a: str
    symbol_b: str
    direction: OrderType
    sweep_time: datetime
    extreme_price: float
    reference_price: float
    correlation: float


def _rolling_correlation(
    series_a: List[float], series_b: List[float], window: int
) -> List[float]:
    """Compute simple rolling Pearson correlation.

    The function returns a list of correlation values aligned to the *end* of
    each window.  Values for the first ``window-1`` entries are ``0.0``.
    """
    import math
    if len(series_a) != len(series_b) or window <= 1:
        raise ValueError("Series must be equal length and window > 1")
    corr: List[float] = []
    for i in range(len(series_a)):
        if i + 1 < window:
            corr.append(0.0)
            continue
        window_a = series_a[i + 1 - window : i + 1]
        window_b = series_b[i + 1 - window : i + 1]
        mean_a = sum(window_a) / window
        mean_b = sum(window_b) / window
        num = sum((a - mean_a) * (b - mean_b) for a, b in zip(window_a, window_b))
        den_a = sum((a - mean_a) ** 2 for a in window_a)
        den_b = sum((b - mean_b) ** 2 for b in window_b)
        den = math.sqrt(den_a * den_b)
        corr.append(num / den if den != 0 else 0.0)
    return corr


def detect_smt_divergence(
    symbol_a: str,
    candles_a: List[Candle],
    symbol_b: str,
    candles_b: List[Candle],
    sweep_index: int,
    tolerance_pips: float,
    min_corr: float = 0.6,
    corr_window: int = 30,
) -> Optional[SmtSignal]:
    """Detect SMT divergence at a specific sweep candle.

    Parameters
    ----------
    symbol_a, symbol_b
        Symbols for the primary and paired instrument.
    candles_a, candles_b
        Chronological candle lists (must be aligned by time).
    sweep_index
        Index in ``candles_a`` representing the sweep candle (the candle
        that broke the liquidity pool).
    tolerance_pips
        Maximum price distance (in pips) that ``symbol_b`` may lag behind
        ``symbol_a`` and still be considered a divergence.
    min_corr
        Minimum rolling correlation required to accept the signal.
    corr_window
        Number of candles to use for the rolling correlation.

    Returns
    -------
    Optional[SmtSignal]
        ``SmtSignal`` if divergence criteria are met, otherwise ``None``.
    """
    # Basic validation
    if sweep_index <= 0 or sweep_index >= len(candles_a):
        return None
    # Align timestamps – we assume both lists are the same length and share the same time axis.
    # In practice, the bridge returns aligned data; a mismatch will be ignored.
    time_a = candles_a[sweep_index].time
    # Find matching index in B (nearest time not after the sweep)
    idx_b = next((i for i, c in enumerate(candles_b) if c.time <= time_a), None)
    if idx_b is None:
        return None
    # Determine direction of sweep based on price movement relative to previous candle
    prev = candles_a[sweep_index - 1]
    cur = candles_a[sweep_index]
    direction = OrderType.BUY if cur.close > prev.close else OrderType.SELL
    # Extreme price on A (high for bullish, low for bearish)
    extreme_price = cur.high if direction == OrderType.BUY else cur.low
    # Reference price on B at same moment (use close)
    ref_price = candles_b[idx_b].close
    # Tolerance check – convert pips to price using instrument's point size.
    # Assume both symbols share the same pip size for simplicity; otherwise retrieve from config.
    point = 0.0001  # fallback; could be fetched from InstrumentRegistry.
    tolerance = tolerance_pips * point
    if direction == OrderType.BUY:
        lag = extreme_price - ref_price
    else:
        lag = ref_price - extreme_price
    if lag > tolerance:
        return None
    # Compute rolling correlation up to sweep_index using close prices.
    closes_a = [c.close for c in candles_a[: sweep_index + 1]]
    closes_b = [c.close for c in candles_b[: sweep_index + 1]]
    corr_series = _rolling_correlation(closes_a, closes_b, corr_window)
    corr_value = corr_series[-1] if corr_series else 0.0
    if corr_value < min_corr:
        return None
    return SmtSignal(
        symbol_a=symbol_a,
        symbol_b=symbol_b,
        direction=direction,
        sweep_time=time_a,
        extreme_price=extreme_price,
        reference_price=ref_price,
        correlation=corr_value,
    )
