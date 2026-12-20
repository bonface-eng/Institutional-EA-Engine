"""
S21: Kestrel Breakout Research Module (SHADOW ONLY by default).

[VIDEO: quant_launch-0001 ("Algo trading from scratch, Part 1")]
Source limitations (never hide):
- The clip shows `kestrel.rule`: 185-candle breakout both ways, trailing stop,
  target = 5.3 x "the normal move", 2% risk per trade.
- The timeframe and exact definition of "normal move" are NOT stated in the clip;
  `timeframe=M15` and `normal_move=ATR(14)` are clearly marked unverified defaults.
- SAFETY: This module NEVER adopts the clip's 2% risk; it enforces existing
  project risk caps and runs in SHADOW mode by default (signals logged, no orders).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, Optional, Sequence

from src.core.contracts import (
    Candle,
    OrderType,
    SetupType,
    SignalCandidate,
    Timeframe,
)
from src.smc.video_primitives import compute_atr


KESTREL_DEFAULT_CONFIG: Dict[str, Any] = {
    "enabled": True,
    "execution_mode": "SHADOW",  # SHADOW only by default; never place orders while SHADOW
    "lookback": 185,
    "timeframe": "M15",          # UNVERIFIED: not stated in source clip
    "target_multiple": 5.3,      # UNVERIFIED: 5.3x "normal move"
    "normal_move_atr_period": 14,  # UNVERIFIED: proxy for "normal move"
    "trail_atr_mult": 1.5,       # Engineering default for initial trailing stop
    "max_risk_pct_cap": 1.0,     # Enforces existing project cap; NEVER 2%
    "unverified_params": ["timeframe", "normal_move_atr_period", "target_multiple"],
}


@dataclass(frozen=True)
class KestrelSignalResult:
    signal: Optional[SignalCandidate]
    execution_mode: str
    can_place_order: bool
    reason: str


class KestrelBreakoutStrategy:
    """
    Switchable S21 Kestrel 185-candle breakout research strategy.
    Runs in SHADOW mode by default and never overrides project risk caps.
    """

    def __init__(self, config: Optional[Dict[str, Any]] = None) -> None:
        self.cfg = {**KESTREL_DEFAULT_CONFIG, **(config or {})}
        # Safety invariant: never allow risk cap above 1.0% via Kestrel config
        if float(self.cfg.get("max_risk_pct_cap", 1.0)) > 1.0:
            self.cfg["max_risk_pct_cap"] = 1.0

    @property
    def is_shadow(self) -> bool:
        return str(self.cfg.get("execution_mode", "SHADOW")).upper() == "SHADOW"

    def evaluate(
        self,
        symbol: str,
        candles: Sequence[Candle],
        timeframe: Timeframe = Timeframe.M15,
        spread: float = 0.0,
    ) -> KestrelSignalResult:
        if not self.cfg.get("enabled", True):
            return KestrelSignalResult(None, "SHADOW", False, "kestrel_breakout disabled")

        closed = [c for c in candles if c.complete]
        lookback = int(self.cfg.get("lookback", 185))
        if len(closed) < lookback + 1:
            return KestrelSignalResult(
                None,
                str(self.cfg.get("execution_mode", "SHADOW")).upper(),
                False,
                f"Insufficient bars ({len(closed)} < {lookback + 1})",
            )

        prior = closed[-(lookback + 1):-1]
        cur = closed[-1]
        atr = compute_atr(closed, period=int(self.cfg.get("normal_move_atr_period", 14)))
        if atr <= 0.0:
            return KestrelSignalResult(None, "SHADOW", False, "Zero ATR")

        high_185 = max(c.high for c in prior)
        low_185 = min(c.low for c in prior)
        target_mult = float(self.cfg.get("target_multiple", 5.3))
        trail_dist = max(float(self.cfg.get("trail_atr_mult", 1.5)) * atr, 2.0 * spread)
        tp_dist = target_mult * atr

        direction: Optional[OrderType] = None
        if cur.close > high_185:
            direction = OrderType.BUY
        elif cur.close < low_185:
            direction = OrderType.SELL

        if direction is None:
            return KestrelSignalResult(
                None,
                str(self.cfg.get("execution_mode", "SHADOW")).upper(),
                False,
                "No 185-candle breakout on closed bar",
            )

        entry = cur.close
        if direction == OrderType.BUY:
            sl = round(entry - trail_dist, 5)
            tp = round(entry + tp_dist, 5)
        else:
            sl = round(entry + trail_dist, 5)
            tp = round(entry - tp_dist, 5)

        rr = round(tp_dist / max(trail_dist, 1e-9), 2)
        exec_mode = str(self.cfg.get("execution_mode", "SHADOW")).upper()
        can_order = exec_mode != "SHADOW"

        sig = SignalCandidate(
            id=f"S21_{symbol}_{cur.time.strftime('%Y%m%d%H%M')}",
            symbol=symbol,
            timeframe=timeframe,
            direction=direction,
            setup_type=SetupType.BREAKOUT,
            entry_price=round(entry, 5),
            stop_loss=sl,
            take_profit=tp,
            risk_reward=rr,
            score=50.0,
            timestamp=cur.time,
            status="SHADOW_LOGGED" if not can_order else "PENDING",
            reasons=[
                f"S21 Kestrel {lookback}-bar breakout ({direction.value})",
                f"TP = {target_mult}x ATR(14) [UNVERIFIED]; trailing SL={trail_dist:.5f}",
            ],
            setup_id="S21_KESTREL_BREAKOUT",
            context="KESTREL",
            three_point_grade="B",
            entry_model="BREAKOUT",
            provenance=["[VIDEO: quant_launch-0001]"],
            time_quality="PRIME",
            metadata={
                "execution_mode": exec_mode,
                "can_place_order": can_order,
                "unverified_params": self.cfg.get("unverified_params", []),
                "max_risk_pct_cap": self.cfg.get("max_risk_pct_cap", 1.0),
            },
        )
        return KestrelSignalResult(sig, exec_mode, can_order, "Kestrel breakout detected")
