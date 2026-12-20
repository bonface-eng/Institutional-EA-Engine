"""
Historical Replay Runner for Video-Derived Setups Part 2 (S11-S21 + P19 Scoreboard).
Replays available history in data/historical/ for XAUUSD (with USDJPY inverse SMT)
and BTCUSD.m, writing reports/video_skills_part2_replay_2026-11-28.md.

ALL metrics are explicitly labelled IN-SAMPLE, UNVALIDATED, COST-ADJUSTED.
"""

from __future__ import annotations

import json
import sys
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Tuple

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.core.contracts import Candle, OrderType, Timeframe
from src.learning.setup_scoreboard import SetupExpectancyScoreboard
from src.smc.session_liquidity import SessionLiquidityEngine
from src.smc.video_primitives import detect_equal_clusters
from src.smc.video_setups import VideoSetupEngine


def load_candles(path: Path, max_bars: int = 1200) -> List[Candle]:
    if not path.exists():
        return []
    raw = json.loads(path.read_text(encoding="utf-8"))
    rows = raw if isinstance(raw, list) else raw.get("candles", raw.get("data", []))
    rows = rows[-max_bars:]
    out: List[Candle] = []
    for r in rows:
        t_raw = r.get("time") or r.get("timestamp")
        if isinstance(t_raw, (int, float)):
            dt = datetime.fromtimestamp(float(t_raw), tz=timezone.utc)
        else:
            dt = datetime.fromisoformat(str(t_raw).replace("Z", "+00:00"))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
        out.append(
            Candle(
                time=dt,
                open=float(r["open"]),
                high=float(r["high"]),
                low=float(r["low"]),
                close=float(r["close"]),
                tick_volume=int(r.get("tick_volume", r.get("volume", 0)) or 0),
                complete=True,
            )
        )
    return out


def simulate_outcome_r(sig: Any, future_bars: List[Candle], cost_r: float = 0.05) -> Tuple[str, float, float]:
    """Forward bar check returning (status, gross_r, net_r) — in-sample only."""
    risk = max(abs(sig.entry_price - sig.stop_loss), 1e-9)
    for c in future_bars[:48]:
        if sig.direction == OrderType.BUY:
            if c.low <= sig.stop_loss:
                return "LOSS", -1.0, -1.0 - cost_r
            if c.high >= sig.take_profit:
                gross = abs(sig.take_profit - sig.entry_price) / risk
                return "WIN", gross, gross - cost_r
        else:
            if c.high >= sig.stop_loss:
                return "LOSS", -1.0, -1.0 - cost_r
            if c.low <= sig.take_profit:
                gross = abs(sig.entry_price - sig.take_profit) / risk
                return "WIN", gross, gross - cost_r
    return "OPEN", 0.0, 0.0


def run_replay() -> Path:
    data_dir = ROOT / "data" / "historical"
    xau_m15 = load_candles(data_dir / "XAUUSD_M15.json") or load_candles(data_dir / "XAUUSD.m_M15.json")
    usdjpy_m15 = load_candles(data_dir / "USDJPY_M15.json") or load_candles(data_dir / "USDJPY.m_M15.json")
    btc_m15 = load_candles(data_dir / "BTCUSD.m_M15.json") or load_candles(data_dir / "BTCUSD_M15.json")
    xau_d1 = load_candles(data_dir / "XAUUSD_D1.json") or load_candles(data_dir / "XAUUSD.m_D1.json")

    sb = SetupExpectancyScoreboard(min_sample=30, recovery_window=30)
    eng = VideoSetupEngine(
        config={"setups": {sid: {"allow_b_grade": True} for sid in (
            "S11_CBDR_SD_REVERSAL", "S12_LONDON_JUDAS_TIMED", "S13_NDOG", "S14_NWOG",
            "S15_WEEKLY_PROFILE", "S16_QUARTERLY_SHIFT", "S17_BLOCK_RETEST",
            "S18_POST_NEWS_EQL_SWEEP", "S19_STACKED_BREAKER_FVG_CE", "S20_OTE_EQH_EQL",
            "S21_KESTREL_BREAKOUT",
        )}},
        scoreboard=sb,
    )
    liq = SessionLiquidityEngine()

    datasets = [
        ("XAUUSD", xau_m15, "USDJPY", usdjpy_m15, True, 0.01, xau_d1),
        ("BTCUSD.m", btc_m15, None, [], False, 0.1, []),
    ]

    summary: Dict[str, Dict[str, Any]] = defaultdict(
        lambda: {"count": 0, "grades": defaultdict(int), "wins": 0, "losses": 0, "open": 0, "rr_sum": 0.0, "net_r_sum": 0.0}
    )

    for sym, bars, corr_sym, corr_bars, inv_pair, pip_sz, d1_bars in datasets:
        if len(bars) < 200:
            continue
        step = 12
        for end_idx in range(200, len(bars) - 48, step):
            win = bars[end_idx - 200:end_idx]
            corr_win = corr_bars[max(0, end_idx - 200):end_idx] if corr_bars else None
            kl = liq.compute_session_key_levels(sym, win, daily_candles=d1_bars or None, target_date=win[-1].time)
            pools = detect_equal_clusters(sym, Timeframe.M15, win)

            found: List[Any] = []
            if kl and kl.cbdr_high and kl.cbdr_low:
                s11 = eng.detect_s11_cbdr_sd(sym, Timeframe.M15, win[-40:], kl.cbdr_high, kl.cbdr_low, correlated_symbol=corr_sym, correlated_candles=corr_win, inverse_pair=inv_pair, pip_size=pip_sz)
                if s11:
                    found.append(s11)
            if kl and kl.asian_high and kl.asian_low:
                s12 = eng.detect_s12_london_judas_timed(sym, Timeframe.M15, win[-40:], kl.asian_high, kl.asian_low, correlated_symbol=corr_sym, correlated_candles=corr_win, inverse_pair=inv_pair, pip_size=pip_sz)
                if s12:
                    found.append(s12)
            if kl and kl.prior_day_close and kl.new_day_open:
                s13 = eng.detect_s13_ndog(sym, Timeframe.M15, win[-40:], kl.prior_day_close, kl.new_day_open, kl.asian_high, kl.asian_low, correlated_symbol=corr_sym, correlated_candles=corr_win, inverse_pair=inv_pair, pip_size=pip_sz)
                if s13:
                    found.append(s13)
            if kl and kl.friday_close and kl.sunday_open:
                s14 = eng.detect_s14_nwog(sym, Timeframe.M15, win[-40:], kl.friday_close, kl.sunday_open, kl.asian_low, kl.asian_high, correlated_symbol=corr_sym, correlated_candles=corr_win, inverse_pair=inv_pair, pip_size=pip_sz)
                if s14:
                    found.append(s14)
            s17 = eng.detect_s17_block_retest(sym, Timeframe.M15, win[-50:], pools, correlated_symbol=corr_sym, correlated_candles=corr_win, inverse_pair=inv_pair)
            if s17:
                found.append(s17)
            s18 = eng.detect_s18_post_news_eql_sweep(sym, Timeframe.M15, win[-40:], pools, correlated_symbol=corr_sym, correlated_candles=corr_win, inverse_pair=inv_pair, pip_size=pip_sz)
            if s18:
                found.append(s18)
            s19 = eng.detect_s19_stacked_breaker_fvg_ce(sym, Timeframe.M15, win[-50:], pools, correlated_symbol=corr_sym, correlated_candles=corr_win, inverse_pair=inv_pair)
            if s19:
                found.append(s19)
            s21 = eng.detect_s21_kestrel_breakout(sym, Timeframe.M15, win)
            if s21:
                found.append(s21)

            fut = bars[end_idx:end_idx + 48]
            for sig in found:
                st = summary[sig.setup_id]
                st["count"] += 1
                st["grades"][sig.three_point_grade] += 1
                st["rr_sum"] += float(sig.risk_reward)
                outcome, gross_r, net_r = simulate_outcome_r(sig, fut)
                if outcome == "WIN":
                    st["wins"] += 1
                    sb.record_trade(sig.setup_id, sig.direction.value, gross_r, cost_r=0.05)
                elif outcome == "LOSS":
                    st["losses"] += 1
                    sb.record_trade(sig.setup_id, sig.direction.value, gross_r, cost_r=0.05)
                else:
                    st["open"] += 1
                st["net_r_sum"] += net_r

    out_path = ROOT / "reports" / "video_skills_part2_replay_2026-11-28.md"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    lines = [
        "# Video-Derived Setups Part 2 (S11–S21) — Historical Replay Report",
        "",
        "> **STATUS: IN-SAMPLE, UNVALIDATED, COST-ADJUSTED**",
        "> Simulated against local `data/historical/` bars with `0.05R` flat cost deduction for calibration only.",
        "> `S16_QUARTERLY_SHIFT` and `S21_KESTREL_BREAKOUT` remain `SHADOW` only by default.",
        "",
        "## Replay Summary",
        "",
        "| Setup ID | Signals | Grades | Wins / Losses / Open | Avg R:R | Cost-Adj Net Exp (R) |",
        "| --- | ---: | --- | --- | ---: | ---: |",
    ]
    if not summary:
        lines.append("| *(no signals triggered on available local bars)* | 0 | — | 0 / 0 / 0 | 0.00 | 0.000 |")
    else:
        for sid in sorted(summary.keys()):
            st = summary[sid]
            closed_n = st["wins"] + st["losses"]
            avg_rr = st["rr_sum"] / max(st["count"], 1)
            net_exp = st["net_r_sum"] / max(closed_n, 1)
            grades_str = ", ".join(f"{k}:{v}" for k, v in sorted(st["grades"].items()))
            lines.append(
                f"| `{sid}` | {st['count']} | {grades_str} | {st['wins']} / {st['losses']} / {st['open']} | {avg_rr:.2f} | {net_exp:+.3f}R |"
            )

    out_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return out_path


if __name__ == "__main__":
    p = run_replay()
    print(f"Wrote replay report: {p}")
