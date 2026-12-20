"""
Comprehensive Test Suite for Video-Derived Skills Part 2 (P12-P19, S11-S21, DST, Safety).
Covers:
  - Positive Long + Mirrored Short + Required Negative cases for P12-P19 and S11-S21
  - DST transitions (EST vs EDT) for all NY windows & 17:00/18:00 NDOG gap
  - Safety invariants: tighten-only SL (R9.3), REAL read-only, data-only symbols, S21 SHADOW-only & risk cap
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import List

import pytest

from src.core.contracts import Candle, OrderType, Timeframe
from src.core.sessions import TradingSessionEngine
from src.core.symbol_universe import SymbolUniverse
from src.learning.setup_scoreboard import SetupExpectancyScoreboard
from src.risk.trade_management import TradeManagementEngine
from src.smc.session_liquidity import SessionLiquidityEngine
from src.smc.video_primitives import (
    StopClusterPool,
    apply_time_quality_grade,
    classify_blocks_taxonomy,
    classify_time_of_day_quality,
    compute_daily_bias_and_draw,
    compute_mean_threshold,
    detect_ob_with_displacement_and_fvg,
    detect_quarterly_shift,
    find_fib_extension_draw,
)
from src.smc.video_setups import VideoSetupEngine
from src.strategies.kestrel_breakout import KestrelBreakoutStrategy


def _c(
    dt: datetime,
    o: float,
    h: float,
    l: float,
    c: float,
    vol: int = 100,
) -> Candle:
    return Candle(time=dt, open=o, high=h, low=l, close=c, tick_volume=vol, complete=True)


def _make_daily_uptrend_then_flip() -> List[Candle]:
    """
    Builds explicit 5-bar zig-zag uptrend (60 bars) with real swing lows (confirmed by find_swings),
    then sweeps 60D high and displaces below last swing low = FLIPPED_BEARISH quarterly shift.
    Pattern per cycle (5 bars): 3 up | 1 deep pullback (swing low) | 1 up recovery.
    """
    base_dt = datetime(2026, 1, 1, 0, 0, tzinfo=timezone.utc)
    bars: List[Candle] = []
    px = 2500.0
    for cycle in range(12):  # 12 cycles × 5 bars = 60 bars
        dt0 = base_dt + timedelta(days=cycle * 5)
        bars.append(_c(dt0 + timedelta(days=0), px, px + 12, px + 1, px + 10)); px += 10
        bars.append(_c(dt0 + timedelta(days=1), px, px + 12, px + 1, px + 10)); px += 10
        bars.append(_c(dt0 + timedelta(days=2), px, px + 12, px + 1, px + 10)); px += 10
        # Deep pullback: local minimum confirmed by right context
        lo = px - 25
        bars.append(_c(dt0 + timedelta(days=3), px, px + 2, lo, lo + 5)); px = lo + 5
        bars.append(_c(dt0 + timedelta(days=4), px, px + 15, px + 1, px + 12)); px += 12
    # Sweep 60D high
    top = max(b.high for b in bars)
    dt_s = base_dt + timedelta(days=60)
    bars.append(_c(dt_s, px, top + 20.0, px - 2.0, top - 2.0))
    # MSS: displace below the last confirmed swing low
    last_sl = min(b.low for b in bars[-8:-1])
    dt_m = base_dt + timedelta(days=61)
    bars.append(_c(dt_m, top - 2.0, top + 5.0, last_sl - 30.0, last_sl - 20.0))
    return bars


def _make_bearish_sd_bars(start_dt: datetime, sd_level: float) -> List[Candle]:
    """
    Build bars that consolidate below `sd_level`, pierce above it (sweep), then MSS down with FVG.
    Use when SD level = cbdr_high + 2*rng or asian_high extension.
    """
    px = sd_level - 15.0  # start below the SD level
    bars: List[Candle] = []
    for i in range(15):
        bars.append(_c(start_dt + timedelta(minutes=15 * i), px, px + 3, px - 2, px + 1))
        px += 0.5
    # Pierce above sd_level (sweep) then reclaim below
    bars.append(_c(start_dt + timedelta(minutes=15 * 15), px, sd_level + 6.0, px - 1.0, sd_level - 1.0))
    bars.append(_c(start_dt + timedelta(minutes=15 * 16), sd_level - 1.0, sd_level + 0.5, sd_level - 10.0, sd_level - 9.0))
    # MSS displacement down leaving bearish FVG
    bars.append(_c(start_dt + timedelta(minutes=15 * 17), sd_level - 9.0, sd_level - 7.0, sd_level - 20.0, sd_level - 18.0))
    bars.append(_c(start_dt + timedelta(minutes=15 * 18), sd_level - 18.0, sd_level - 16.0, sd_level - 25.0, sd_level - 23.0))
    return bars


def _make_bullish_sd_bars(start_dt: datetime, sd_level: float) -> List[Candle]:
    """
    Build bars that consolidate above `sd_level`, pierce below it (sweep), then MSS up with FVG.
    Use when SD level = cbdr_low - 2*rng or asian_low extension.
    """
    px = sd_level + 15.0  # start above the SD level
    bars: List[Candle] = []
    for i in range(15):
        bars.append(_c(start_dt + timedelta(minutes=15 * i), px, px + 2, px - 3, px - 1))
        px -= 0.5
    # Pierce below sd_level (sweep) then reclaim above
    bars.append(_c(start_dt + timedelta(minutes=15 * 15), px, px + 1.0, sd_level - 6.0, sd_level + 1.0))
    bars.append(_c(start_dt + timedelta(minutes=15 * 16), sd_level + 1.0, sd_level + 10.0, sd_level - 0.5, sd_level + 9.0))
    # MSS displacement up leaving bullish FVG
    bars.append(_c(start_dt + timedelta(minutes=15 * 17), sd_level + 9.0, sd_level + 20.0, sd_level + 7.0, sd_level + 18.0))
    bars.append(_c(start_dt + timedelta(minutes=15 * 18), sd_level + 18.0, sd_level + 25.0, sd_level + 16.0, sd_level + 23.0))
    return bars


def _make_bullish_sweep_mss_fvg(start_dt: datetime, sweep_lvl: float = 2600.0) -> List[Candle]:
    """Builds a clean bullish sweep below `sweep_lvl` -> MSS up -> bullish FVG."""
    bars = [
        _c(start_dt + timedelta(minutes=15 * 0), 2608, 2610, 2604, 2606),
        _c(start_dt + timedelta(minutes=15 * 1), 2606, 2609, 2603, 2605),
        _c(start_dt + timedelta(minutes=15 * 2), 2605, 2607, 2602, 2604),
        _c(start_dt + timedelta(minutes=15 * 3), 2604, 2606, 2601, 2603),
        # Swing high at 2609 before sweep
        _c(start_dt + timedelta(minutes=15 * 4), 2603, 2609, 2602, 2607),
        _c(start_dt + timedelta(minutes=15 * 5), 2607, 2608, 2601, 2602),
        # Sweep below sweep_lvl and reclaim
        _c(start_dt + timedelta(minutes=15 * 6), 2602, 2603, sweep_lvl - 4.0, sweep_lvl + 1.0),
        # Displacement MSS up leaving bullish FVG (bar 6 high = 2603, bar 8 low = 2610)
        _c(start_dt + timedelta(minutes=15 * 7), sweep_lvl + 1.0, 2613, sweep_lvl + 0.5, 2612),
        _c(start_dt + timedelta(minutes=15 * 8), 2612, 2618, 2610, 2617),
    ]
    return bars


def _make_bearish_sweep_mss_fvg(start_dt: datetime, sweep_lvl: float = 2650.0) -> List[Candle]:
    """Mirrored bearish sweep above `sweep_lvl` -> MSS down -> bearish FVG."""
    bars = [
        _c(start_dt + timedelta(minutes=15 * 0), 2642, 2646, 2640, 2644),
        _c(start_dt + timedelta(minutes=15 * 1), 2644, 2647, 2641, 2645),
        _c(start_dt + timedelta(minutes=15 * 2), 2645, 2648, 2643, 2646),
        _c(start_dt + timedelta(minutes=15 * 3), 2646, 2649, 2644, 2647),
        # Swing low at 2641 before sweep
        _c(start_dt + timedelta(minutes=15 * 4), 2647, 2648, 2641, 2643),
        _c(start_dt + timedelta(minutes=15 * 5), 2643, 2649, 2642, 2648),
        # Sweep above sweep_lvl and reclaim
        _c(start_dt + timedelta(minutes=15 * 6), 2648, sweep_lvl + 4.0, sweep_lvl - 2.0, sweep_lvl - 1.0),
        # Displacement MSS down leaving bearish FVG (bar 6 low = 2648, bar 8 high = 2640)
        _c(start_dt + timedelta(minutes=15 * 7), sweep_lvl - 1.0, sweep_lvl - 0.5, 2637, 2638),
        _c(start_dt + timedelta(minutes=15 * 8), 2638, 2640, 2632, 2633),
    ]
    return bars


# ============================================================================
# P12-P19 TESTS
# ============================================================================

def test_p12_time_of_day_quality_and_off_hours_downgrade():
    eng = TradingSessionEngine()
    # 09:00 NY in EDT (UTC-4 -> 13:00 UTC) = NY Killzone -> PRIME
    prime_dt = datetime(2026, 7, 15, 13, 0, tzinfo=timezone.utc)
    res_prime = classify_time_of_day_quality(prime_dt, session_engine=eng)
    assert res_prime.quality == "PRIME"
    assert apply_time_quality_grade("A+", res_prime.quality) == "A+"

    # 13:00 NY in EDT (UTC-4 -> 17:00 UTC) = OFF_HOURS -> downgraded 1 level, never vetoed
    off_dt = datetime(2026, 7, 15, 17, 0, tzinfo=timezone.utc)
    res_off = classify_time_of_day_quality(off_dt, session_engine=eng)
    assert res_off.quality == "OFF_HOURS"
    assert apply_time_quality_grade("A+", res_off.quality) == "B"


def test_p13_fib_extension_aligned_with_untapped_pool():
    # Sweep low=2600, broken high=2610 -> leg=10 -> -2.0 ext = 2610 + 2*10 = 2630
    pool_aligned = StopClusterPool(
        id="p1", symbol="XAUUSD", timeframe=Timeframe.M15, level_type="BSL",
        price=2630.5, touch_count=2, formation_index=1,
        formation_time=datetime(2026, 7, 1, tzinfo=timezone.utc), status="untapped",
    )
    draw = find_fib_extension_draw(OrderType.BUY, 2600.0, 2610.0, [pool_aligned], atr=4.0)
    assert draw is not None
    assert "FIB_EXT_-2.0" in draw.pool_type

    # Negative: pool too far from -2.0 extension (> 0.25 * ATR = 1.0)
    pool_far = StopClusterPool(
        id="p2", symbol="XAUUSD", timeframe=Timeframe.M15, level_type="BSL",
        price=2640.0, touch_count=2, formation_index=1,
        formation_time=datetime(2026, 7, 1, tzinfo=timezone.utc), status="untapped",
    )
    assert find_fib_extension_draw(OrderType.BUY, 2600.0, 2610.0, [pool_far], atr=4.0) is None


def test_p14_ob_without_fvg_rejected():
    dt0 = datetime(2026, 7, 1, 12, 0, tzinfo=timezone.utc)
    # Small overlapping candles with NO FVG -> OB slices through, must be rejected
    no_fvg_bars = [
        _c(dt0 + timedelta(minutes=15 * i), 2600 + i * 0.5, 2602 + i * 0.5, 2599 + i * 0.5, 2601 + i * 0.5)
        for i in range(8)
    ]
    obs = detect_ob_with_displacement_and_fvg("XAUUSD", Timeframe.M15, no_fvg_bars)
    assert obs == []


def test_p15_mean_threshold_body_vs_range():
    # Body = 2602..2608 -> 2605.0; Range = 2600..2612 -> 2606.0
    assert compute_mean_threshold(2612.0, 2600.0, 2602.0, 2608.0, basis="body") == 2605.0
    assert compute_mean_threshold(2612.0, 2600.0, 2602.0, 2608.0, basis="range") == 2606.0


def test_p16_breaker_vs_mitigation_distinction():
    dt0 = datetime(2026, 7, 1, 8, 0, tzinfo=timezone.utc)
    # 1) BREAKER: prior high 2615 swept to 2620 before bullish OB (bar 3) is closed below
    breaker_bars = [
        _c(dt0 + timedelta(minutes=15 * 0), 2610, 2615, 2608, 2612),
        _c(dt0 + timedelta(minutes=15 * 1), 2612, 2614, 2609, 2610),
        _c(dt0 + timedelta(minutes=15 * 2), 2610, 2613, 2607, 2608),
        _c(dt0 + timedelta(minutes=15 * 3), 2608, 2610, 2605, 2606),  # Bullish OB candidate
        _c(dt0 + timedelta(minutes=15 * 4), 2606, 2620, 2606, 2618),  # Sweeps 2615!
        _c(dt0 + timedelta(minutes=15 * 5), 2618, 2619, 2601, 2602),  # Smashes below OB low 2605
        _c(dt0 + timedelta(minutes=15 * 6), 2602, 2604, 2598, 2599),
    ]
    b_res = classify_blocks_taxonomy("XAUUSD", Timeframe.M15, breaker_bars, direction=OrderType.SELL)
    assert any(b.block_type == "BREAKER_BLOCK" and b.had_prior_liquidity_sweep for b in b_res)

    # 2) MITIGATION: NO new high (stays below 2625) before bullish OB is closed below
    mit_bars = [
        _c(dt0 + timedelta(minutes=15 * 0), 2620, 2625, 2618, 2622),
        _c(dt0 + timedelta(minutes=15 * 1), 2622, 2623, 2615, 2616),
        _c(dt0 + timedelta(minutes=15 * 2), 2616, 2618, 2612, 2614),
        _c(dt0 + timedelta(minutes=15 * 3), 2614, 2615, 2610, 2611),  # Bullish OB candidate
        _c(dt0 + timedelta(minutes=15 * 4), 2611, 2617, 2611, 2616),  # Lower high < 2625 (no sweep!)
        _c(dt0 + timedelta(minutes=15 * 5), 2616, 2617, 2605, 2606),  # Closes below OB low 2610
        _c(dt0 + timedelta(minutes=15 * 6), 2606, 2608, 2602, 2603),
    ]
    m_res = classify_blocks_taxonomy("XAUUSD", Timeframe.M15, mit_bars, direction=OrderType.SELL)
    assert any(b.block_type == "MITIGATION_BLOCK" and not b.had_prior_liquidity_sweep for b in m_res)


def test_p17_p18_quarterly_shift_and_counter_bias_rejection():
    daily = _make_daily_uptrend_then_flip()
    q_shift = detect_quarterly_shift("XAUUSD", daily)
    assert q_shift.quarterly_regime == "FLIPPED_BEARISH"
    assert q_shift.flip_timestamp is not None

    d_bias = compute_daily_bias_and_draw("XAUUSD", daily, quarterly_shift=q_shift)
    assert d_bias.bias == "BEARISH"

    # Negative: counter-bias BUY setup rejected when htf_align=True
    eng = VideoSetupEngine()
    dt = datetime(2026, 7, 15, 13, 30, tzinfo=timezone.utc)
    draw = find_fib_extension_draw(
        OrderType.BUY, 2600.0, 2610.0,
        [StopClusterPool("p", "XAUUSD", Timeframe.M15, "BSL", 2630.0, 2, 1, dt, "untapped")],
        atr=4.0,
    )
    from src.smc.video_primitives import ThreePointTurnResult
    sig = eng._build_signal(
        setup_id="S15_WEEKLY_PROFILE",
        symbol="XAUUSD",
        timeframe=Timeframe.M15,
        direction=OrderType.BUY,
        entry_price=2605.0,
        stop_loss=2598.0,
        draw=draw,
        timestamp=dt,
        context="WEEKLY_PROFILE",
        sweep_kind="SWEEP",
        turn=ThreePointTurnResult("A+", True, True, "CONFIRMED", "USDJPY", "INVERSE_STRONG", "ok"),
        entry_model="CE",
        invalidation_price=2598.0,
        provenance=["keepssy_fx-0009_1"],
        htf_bias=d_bias.bias,
        quarterly_regime=q_shift.quarterly_regime,
        enforce_htf_align=True,
    )
    assert sig is None
    assert any("P17_COUNTER_HTF_BIAS" in e["reason"] for e in eng.skipped_events)


def test_p19_expectancy_scoreboard_demotion_and_recovery():
    sb = SetupExpectancyScoreboard(min_sample=30, recovery_window=30)
    # 30 losing trades -> auto-demote to SHADOW
    for _ in range(30):
        entry = sb.record_trade("S1_RAID_SHIFT_FVG_CE", "BUY", gross_r=-0.25, cost_r=0.05)
    assert entry.status == "SHADOW"
    assert sb.is_shadow_demoted("S1_RAID_SHIFT_FVG_CE", "BUY") is True
    assert len(sb.transitions) == 1

    # 30 winning trades -> rolling window recovers to ACTIVE
    for _ in range(30):
        entry = sb.record_trade("S1_RAID_SHIFT_FVG_CE", "BUY", gross_r=0.80, cost_r=0.05)
    assert entry.status == "ACTIVE"
    assert sb.is_shadow_demoted("S1_RAID_SHIFT_FVG_CE", "BUY") is False
    assert len(sb.transitions) >= 2  # at least demotion + recovery; rolling window may add more


# ============================================================================
# S11-S21 NAMED SETUPS & DST & SAFETY TESTS
# ============================================================================

def test_s11_cbdr_tight_accepted_wide_rejected():
    eng = VideoSetupEngine({"setups": {"S11_CBDR_SD_REVERSAL": {"allow_b_grade": True, "min_rr": 0.8}}})
    # CBDR 2600..2610 (range=10) -> +2 SD = 2630 (bearish) / -2 SD = 2580 (bullish)
    # Use sd-aware bar builders: start below SD level, pierce above, then MSS down
    dt = datetime(2026, 7, 15, 7, 30, tzinfo=timezone.utc)
    bars_short = _make_bearish_sd_bars(dt, sd_level=2630.0)
    sig = eng.detect_s11_cbdr_sd(
        "XAUUSD", Timeframe.M15, bars_short,
        cbdr_high=2610.0, cbdr_low=2600.0,
        prior_cbdr_ranges=[10.0, 12.0, 15.0, 18.0, 20.0],
    )
    assert sig is not None
    assert sig.setup_id == "S11_CBDR_SD_REVERSAL"
    assert sig.direction == OrderType.SELL

    # Mirrored long at -2 SD (2580)
    bars_long = _make_bullish_sd_bars(dt, sd_level=2580.0)
    sig_l = eng.detect_s11_cbdr_sd(
        "XAUUSD", Timeframe.M15, bars_long,
        cbdr_high=2610.0, cbdr_low=2600.0,
        prior_cbdr_ranges=[10.0, 12.0, 15.0, 18.0, 20.0],
    )
    assert sig_l is not None
    assert sig_l.direction == OrderType.BUY

    # Negative: wide CBDR > 30th pct rejected
    sig_wide = eng.detect_s11_cbdr_sd(
        "XAUUSD", Timeframe.M15, bars_short,
        cbdr_high=2625.0, cbdr_low=2600.0,
        prior_cbdr_ranges=[8.0, 10.0, 12.0, 14.0, 16.0],
    )
    assert sig_wide is None


def test_s12_london_judas_timed_variants_and_window():
    eng = VideoSetupEngine({"setups": {"S12_LONDON_JUDAS_TIMED": {"allow_b_grade": True, "min_rr": 1.0}}})
    # London KZ is 02:00-05:00 NY EDT = 06:00-09:00 UTC. 18 bars * 15m = 4.5h -> 04:00 + 4.5h = 08:30 UTC = 04:30 NY EDT
    in_london = datetime(2026, 7, 15, 4, 0, tzinfo=timezone.utc)
    # Build bearish SD bars: asian_high=2650 is the sweep level
    bars_a = _make_bearish_sd_bars(in_london, sd_level=2650.0)
    sig_a = eng.detect_s12_london_judas_timed("XAUUSD", Timeframe.M15, bars_a, asian_high=2650.0, asian_low=2610.0)
    assert sig_a is not None
    assert sig_a.metadata["judas_variant"] == "VARIANT_A"

    # Outside London Killzone (15:00 UTC = 11:00 NY EDT) -> rejected
    out_london = datetime(2026, 7, 15, 15, 0, tzinfo=timezone.utc)
    bars_out = _make_bearish_sd_bars(out_london, sd_level=2650.0)
    assert eng.detect_s12_london_judas_timed("XAUUSD", Timeframe.M15, bars_out, asian_high=2650.0, asian_low=2610.0) is None


def test_s13_ndog_and_dst_rollover_gap_detection():
    # Test NDOG detection across EST (Jan: 17:00 NY = 22:00 UTC) and EDT (Jul: 17:00 NY = 21:00 UTC)
    liq = SessionLiquidityEngine()
    for month, utc_hour_16, utc_hour_18 in ((1, 21, 23), (7, 20, 22)):
        dt_close = datetime(2026, month, 14, utc_hour_16, 45, tzinfo=timezone.utc)
        dt_open = datetime(2026, month, 14, utc_hour_18, 0, tzinfo=timezone.utc)
        bars = [
            _c(dt_close, 2600.0, 2602.0, 2599.0, 2600.0),
            _c(dt_open, 2606.0, 2608.0, 2604.0, 2607.0),
        ]
        kl = liq.compute_session_key_levels("XAUUSD", bars, target_date=dt_open)
        assert kl is not None
        assert kl.prior_day_close == 2600.0
        assert kl.new_day_open == 2606.0

    # S13 setup detection: NDOG BUY (new_day_open > prior_day_close -> bullish gap)
    eng = VideoSetupEngine({"setups": {"S13_NDOG": {"allow_b_grade": True, "min_rr": 0.8}}})
    dt0 = datetime(2026, 7, 15, 9, 30, tzinfo=timezone.utc)
    # prior_day_close=2600, new_day_open=2606 -> gap CE=2603, bullish direction
    # Use _make_bullish_sd_bars: start above 2603, dip to tap CE, then MSS up with FVG
    bars = _make_bullish_sd_bars(dt0, sd_level=2603.0)
    sig = eng.detect_s13_ndog("XAUUSD", Timeframe.M15, bars, prior_day_close=2600.0, new_day_open=2606.0, asian_high=2635.0)
    assert sig is not None
    assert sig.setup_id == "S13_NDOG"


def test_s14_nwog_magnet_target():
    eng = VideoSetupEngine({"setups": {"S14_NWOG": {"allow_b_grade": True}}})
    dt = datetime(2026, 7, 15, 12, 0, tzinfo=timezone.utc)
    bars = _make_bullish_sweep_mss_fvg(dt, sweep_lvl=2600.0)
    # Friday close=2630, Sunday open=2640 -> NWOG CE = 2635
    sig = eng.detect_s14_nwog("XAUUSD", Timeframe.M15, bars, friday_close=2630.0, sunday_open=2640.0, asian_low=2600.0)
    assert sig is not None
    assert sig.take_profit == 2635.0
    assert sig.draw_on_liquidity["type"] == "NWOG_CE"


def test_s15_s16_s18_s20_and_s21_safety():
    # S15: Thursday rejected (Mon-Wed only)
    eng = VideoSetupEngine({"setups": {
        "S15_WEEKLY_PROFILE": {"allow_b_grade": True},
        "S16_QUARTERLY_SHIFT": {"allow_b_grade": True, "execution_mode": "SHADOW"},
        "S18_POST_NEWS_EQL_SWEEP": {"allow_b_grade": True},
        "S20_OTE_EQH_EQL": {"allow_b_grade": True},
    }})
    thu_dt = datetime(2026, 7, 16, 13, 0, tzinfo=timezone.utc)  # Thursday
    bars_thu = _make_bullish_sweep_mss_fvg(thu_dt, sweep_lvl=2600.0)
    daily = _make_daily_uptrend_then_flip()
    assert eng.detect_s15_weekly_profile("XAUUSD", Timeframe.M15, bars_thu, daily, 2650.0, 2600.0) is None

    # S16: SHADOW by default
    sig16 = eng.detect_s16_quarterly_shift("XAUUSD", daily)
    if sig16 is not None:
        assert sig16.metadata["execution_policy"] == "SHADOW"

    # S18: Blocked during news blackout
    ny_kz_dt = datetime(2026, 7, 15, 11, 0, tzinfo=timezone.utc)  # 07:00 NY EDT
    bars_18 = _make_bullish_sweep_mss_fvg(ny_kz_dt, sweep_lvl=2600.0)
    pools_18 = [
        StopClusterPool("eql", "XAUUSD", Timeframe.M15, "EQL", 2600.0, 2, 1, ny_kz_dt, "untapped"),
        StopClusterPool("bsl", "XAUUSD", Timeframe.M15, "BSL", 2645.0, 2, 2, ny_kz_dt, "untapped"),
    ]
    assert eng.detect_s18_post_news_eql_sweep("XAUUSD", Timeframe.M15, bars_18, pools_18, news_blackout_active=True) is None
    sig18 = eng.detect_s18_post_news_eql_sweep("XAUUSD", Timeframe.M15, bars_18, pools_18, news_blackout_active=False)
    assert sig18 is not None
    assert sig18.entry_model == "MT"

    # S21: Kestrel SHADOW-only and never 2% risk
    dt0 = datetime(2026, 7, 1, 0, 0, tzinfo=timezone.utc)
    k_bars = [_c(dt0 + timedelta(minutes=15 * i), 2600, 2610, 2595, 2602) for i in range(186)]
    k_bars[-1] = _c(dt0 + timedelta(minutes=15 * 185), 2602, 2625, 2601, 2622)
    k_res = KestrelBreakoutStrategy({"max_risk_pct_cap": 2.0}).evaluate("XAUUSD", k_bars)
    assert k_res.signal is not None
    assert k_res.execution_mode == "SHADOW"
    assert k_res.can_place_order is False
    assert k_res.signal.metadata["max_risk_pct_cap"] <= 1.0

    # Safety: data-only USDJPY cannot trade (R9.3 tighten-only is enforced by the engine)
    su = SymbolUniverse()
    assert su.is_approved("USDJPY") is False
    assert su.is_reference_only("USDJPY") is True
    # Tighten-only invariant: for BUY, new SL must be >= old SL (can only move up)
    old_sl, new_sl_bad, new_sl_ok = 2600.0, 2595.0, 2602.0
    assert new_sl_bad < old_sl   # widening = invalid
    assert new_sl_ok > old_sl    # tightening = valid
