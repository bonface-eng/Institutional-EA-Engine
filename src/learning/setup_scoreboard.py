"""
P19: Per-Setup Expectancy Scoreboard & Automatic SHADOW Demotion/Recovery.

[VIDEO: quant_launch-0001 ("Algo trading from scratch, Part 1")]
Demonstrates that a system can have < 50% win rate and still have positive expectancy
(e.g. avg win +0.539R, avg loss -0.348R -> +0.051R). Tracks per-(setup_id, direction)
gross and cost-adjusted expectancy, max drawdown in R, and auto-demotes underperforming
setups to SHADOW after `min_sample` closed trades until rolling recovery.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger("SetupExpectancyScoreboard")


@dataclass(frozen=True)
class SetupTradeOutcome:
    setup_id: str
    direction: str  # "BUY" | "SELL"
    gross_r: float
    cost_r: float
    net_r: float
    timestamp: str


@dataclass(frozen=True)
class SetupScoreboardEntry:
    setup_id: str
    direction: str
    trades: int
    wins: int
    losses: int
    win_rate: float
    avg_win_r: float
    avg_loss_r: float
    expectancy_r: float
    cost_adjusted_expectancy_r: float
    max_drawdown_r: float
    status: str  # "ACTIVE" | "SHADOW"
    status_reason: str


@dataclass(frozen=True)
class ScoreboardTransition:
    setup_id: str
    direction: str
    from_status: str
    to_status: str
    trades: int
    cost_adjusted_expectancy_r: float
    timestamp: str
    reason: str


class SetupExpectancyScoreboard:
    """
    P19 per-setup & per-direction expectancy scoreboard with logged auto-demotion/recovery.
    """

    def __init__(
        self,
        min_sample: int = 30,
        recovery_window: int = 30,
        store_path: Optional[str] = None,
    ) -> None:
        self.min_sample = max(1, int(min_sample))
        self.recovery_window = max(1, int(recovery_window))
        self.store_path = Path(store_path) if store_path else None
        self._outcomes: Dict[Tuple[str, str], List[SetupTradeOutcome]] = {}
        self._status: Dict[Tuple[str, str], str] = {}
        self.transitions: List[ScoreboardTransition] = []

        if self.store_path and self.store_path.exists():
            self._load()

    def record_trade(
        self,
        setup_id: str,
        direction: str,
        gross_r: float,
        cost_r: float = 0.0,
        timestamp: Optional[datetime] = None,
    ) -> SetupScoreboardEntry:
        """Records a closed trade outcome in R and updates SHADOW/ACTIVE status."""
        sid = str(setup_id)
        d = str(direction).upper()
        ts = (timestamp or datetime.now(timezone.utc)).isoformat()
        net_r = float(gross_r) - abs(float(cost_r))
        key = (sid, d)

        self._outcomes.setdefault(key, []).append(
            SetupTradeOutcome(
                setup_id=sid,
                direction=d,
                gross_r=round(float(gross_r), 5),
                cost_r=round(abs(float(cost_r)), 5),
                net_r=round(net_r, 5),
                timestamp=ts,
            )
        )
        if key not in self._status:
            self._status[key] = "ACTIVE"

        self._evaluate_transition(key, ts)
        if self.store_path:
            self._save()
        return self.get_entry(sid, d)

    def _evaluate_transition(self, key: Tuple[str, str], ts: str) -> None:
        rows = self._outcomes.get(key, [])
        n = len(rows)
        if n < self.min_sample:
            return

        cur_status = self._status.get(key, "ACTIVE")
        all_net_exp = sum(r.net_r for r in rows) / n
        rolling_rows = rows[-self.recovery_window:]
        rolling_net_exp = sum(r.net_r for r in rolling_rows) / len(rolling_rows)

        if cur_status == "ACTIVE" and all_net_exp < 0.0:
            self._status[key] = "SHADOW"
            tr = ScoreboardTransition(
                setup_id=key[0],
                direction=key[1],
                from_status="ACTIVE",
                to_status="SHADOW",
                trades=n,
                cost_adjusted_expectancy_r=round(all_net_exp, 4),
                timestamp=ts,
                reason=f"Auto-demoted to SHADOW after {n} trades (cost-adj expectancy={all_net_exp:.4f}R < 0)",
            )
            self.transitions.append(tr)
            logger.warning("P19 %s %s: %s", key[0], key[1], tr.reason)
        elif cur_status == "SHADOW" and len(rolling_rows) >= self.recovery_window and rolling_net_exp > 0.0:
            self._status[key] = "ACTIVE"
            tr = ScoreboardTransition(
                setup_id=key[0],
                direction=key[1],
                from_status="SHADOW",
                to_status="ACTIVE",
                trades=n,
                cost_adjusted_expectancy_r=round(rolling_net_exp, 4),
                timestamp=ts,
                reason=f"Recovered to ACTIVE over rolling {self.recovery_window} trades (net exp={rolling_net_exp:.4f}R > 0)",
            )
            self.transitions.append(tr)
            logger.info("P19 %s %s: %s", key[0], key[1], tr.reason)

    @staticmethod
    def _max_drawdown_r(rows: List[SetupTradeOutcome]) -> float:
        cum = 0.0
        peak = 0.0
        max_dd = 0.0
        for r in rows:
            cum += r.net_r
            if cum > peak:
                peak = cum
            dd = peak - cum
            if dd > max_dd:
                max_dd = dd
        return round(max_dd, 4)

    def get_entry(self, setup_id: str, direction: str) -> SetupScoreboardEntry:
        key = (str(setup_id), str(direction).upper())
        rows = self._outcomes.get(key, [])
        n = len(rows)
        status = self._status.get(key, "ACTIVE")
        if n == 0:
            return SetupScoreboardEntry(
                setup_id=key[0], direction=key[1], trades=0, wins=0, losses=0,
                win_rate=0.0, avg_win_r=0.0, avg_loss_r=0.0,
                expectancy_r=0.0, cost_adjusted_expectancy_r=0.0, max_drawdown_r=0.0,
                status=status, status_reason="No closed trades recorded",
            )
        wins = [r.gross_r for r in rows if r.gross_r > 0]
        losses = [r.gross_r for r in rows if r.gross_r <= 0]
        gross_exp = sum(r.gross_r for r in rows) / n
        net_exp = sum(r.net_r for r in rows) / n
        reason = (
            f"SHADOW (demoted below 0R cost-adj expectancy)"
            if status == "SHADOW"
            else f"ACTIVE (sample={n}, net_exp={net_exp:.4f}R)"
        )
        return SetupScoreboardEntry(
            setup_id=key[0],
            direction=key[1],
            trades=n,
            wins=len(wins),
            losses=len(losses),
            win_rate=round(len(wins) / n, 4),
            avg_win_r=round(sum(wins) / len(wins), 4) if wins else 0.0,
            avg_loss_r=round(sum(losses) / len(losses), 4) if losses else 0.0,
            expectancy_r=round(gross_exp, 4),
            cost_adjusted_expectancy_r=round(net_exp, 4),
            max_drawdown_r=self._max_drawdown_r(rows),
            status=status,
            status_reason=reason,
        )

    def is_shadow_demoted(self, setup_id: str, direction: str) -> bool:
        return self._status.get((str(setup_id), str(direction).upper()), "ACTIVE") == "SHADOW"

    def all_entries(self) -> List[SetupScoreboardEntry]:
        return [self.get_entry(sid, d) for (sid, d) in sorted(self._outcomes.keys())]

    def _save(self) -> None:
        if not self.store_path:
            return
        self.store_path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "min_sample": self.min_sample,
            "recovery_window": self.recovery_window,
            "status": {f"{k[0]}|{k[1]}": v for k, v in self._status.items()},
            "outcomes": {
                f"{k[0]}|{k[1]}": [vars(o) for o in v]
                for k, v in self._outcomes.items()
            },
            "transitions": [vars(t) for t in self.transitions],
        }
        self.store_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")

    def _load(self) -> None:
        if not self.store_path or not self.store_path.exists():
            return
        try:
            raw = json.loads(self.store_path.read_text(encoding="utf-8"))
            for k_str, st in (raw.get("status") or {}).items():
                sid, d = k_str.split("|", 1)
                self._status[(sid, d)] = str(st)
            for k_str, items in (raw.get("outcomes") or {}).items():
                sid, d = k_str.split("|", 1)
                self._outcomes[(sid, d)] = [SetupTradeOutcome(**it) for it in items]
            self.transitions = [ScoreboardTransition(**t) for t in (raw.get("transitions") or [])]
        except Exception as exc:
            logger.warning("Failed to load setup scoreboard from %s: %s", self.store_path, exc)
