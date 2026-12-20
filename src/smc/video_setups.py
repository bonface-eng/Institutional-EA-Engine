"""
Named Video-Derived Forex Setups (S1-S10) + Monotonic Confluence Scoring + Config Validator.

Implements:
  S1: Raid -> Shift -> FVG -> CE ("free ICT model", 4 steps)      [keepssy_fx 0007, 0008]
  S2: Silver Bullet (3 NY windows, first FVG after sweep, P10)    [keepssy_fx 0001, 0009]
  S3: NY Macro (09:50-10:10 & 10:50-11:10 NY, window expiry)      [keepssy_fx 0010]
  S4: London Judas Swing / Fake Breakout of Asian Range           [keepssy_fx 0011]
  S5: Asian-Range SD Projection Reversal (-2/-2.5 & +2/+2.5 SD)   [keepssy_fx 0013]
  S6: IFVG Reversal After Stop Hunt (5M FVG inverted -> retest)   [keepssy_fx 0005]
  S7: Stacked Breaker + IFVG Overlap                              [keepssy_fx 0004]
  S8: OTE Entry After Stop Hunt + BOS (0.705 / FVG in 0.62-0.79)  [keepssy_fx 0002, 0003, algovistra 0001]
  S9: Hidden Demand/Supply (HTF wick-to-wick gap -> LTF OB limit) [nexusquant_ai 0001]
  S10: Session-Level Sweep Reversals (Asia->LDN, LDN->NY, PD->Mid)[scriptedge 0001]

Epistemic note:
- All numeric thresholds are engineering starting defaults for replay calibration, not
  validated profitability claims.
- Gates (P2, P10, P11) apply strictly to each named setup's own detection; existing
  unfiltered execution pathways are untouched.
"""

from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Sequence, Tuple

from src.core.contracts import (
    Candle,
    FairValueGap,
    LiquidityZone,
    OrderBlock,
    OrderType,
    SetupType,
    SignalCandidate,
    Timeframe,
)
from src.core.sessions import TradingSessionEngine
from src.smc.session_liquidity import SessionKeyLevels, SessionLiquidityEngine
from src.smc.video_primitives import (
    ClassifiedBlock,
    ConfirmedSweep,
    DailyBiasAndDraw,
    DrawOnLiquidity,
    MssDisplacementResult,
    QuarterlyShiftResult,
    StopClusterPool,
    ThreePointTurnResult,
    apply_time_quality_grade,
    classify_blocks_taxonomy,
    classify_time_of_day_quality,
    compute_atr,
    compute_bos_anchored_ote,
    compute_daily_bias_and_draw,
    compute_mean_threshold,
    detect_confirmed_sweep,
    detect_equal_clusters,
    detect_flipped_breakers,
    detect_fvgs_with_ce,
    detect_ifvg_candidates,
    detect_mss_with_displacement,
    detect_quarterly_shift,
    evaluate_smt_divergence_video,
    evaluate_three_point_turn,
    find_fib_extension_draw,
    find_swings,
    get_draw_on_liquidity,
    validate_draw_on_liquidity,
)
from src.strategy.inverse_coordination import InverseDirectionCoordinator

logger = logging.getLogger("VideoSetupEngine")

SETUP_IDS = (
    "S1_RAID_SHIFT_FVG_CE",
    "S2_SILVER_BULLET",
    "S3_NY_MACRO",
    "S4_LONDON_JUDAS_SWING",
    "S5_ASIAN_SD_REVERSAL",
    "S6_IFVG_STOP_HUNT",
    "S7_STACKED_BREAKER_IFVG",
    "S8_OTE_STOP_HUNT_BOS",
    "S9_HIDDEN_DEMAND_SUPPLY",
    "S10_SESSION_SWEEP_REVERSAL",
    # Part 2 Setups (S11-S21)
    "S11_CBDR_SD_REVERSAL",
    "S12_LONDON_JUDAS_TIMED",
    "S13_NDOG",
    "S14_NWOG",
    "S15_WEEKLY_PROFILE",
    "S16_QUARTERLY_SHIFT",
    "S17_BLOCK_RETEST",
    "S18_POST_NEWS_EQL_SWEEP",
    "S19_STACKED_BREAKER_FVG_CE",
    "S20_OTE_EQH_EQL",
    "S21_KESTREL_BREAKOUT",
)

SHADOW_DEFAULT_SETUPS = ("S16_QUARTERLY_SHIFT", "S21_KESTREL_BREAKOUT")

DEFAULT_VIDEO_SETUPS_CONFIG: Dict[str, Any] = {
    "enabled": True,
    "execution_mode_for_new_setups": "DEMO_EXECUTE",  # SHADOW | DEMO_EXECUTE
    "reference_symbols": ["USDJPY", "XAGUSD", "DXY", "ETHUSD", "EURUSD"],
    "smt_pairs": {
        "XAUUSD": {"symbol": "USDJPY", "inverse": True, "fallback_reference": "XAGUSD"},
        "BTCUSD": {"symbol": "ETHUSD", "inverse": False, "fallback_reference": None},
    },
    "default_min_rr_demo": 2.0,
    "default_min_rr_prop": 2.5,
    "fvg_min_atr": 0.15,
    "eqh_tolerance_atr": 0.10,
    "min_pierce_atr": 0.05,
    "max_bars_to_reclaim": 3,
    "stop_buffer_atr": 0.05,
    "cbdr_percentile_max": 30.0,  # Calibrate by replay: tight CBDR <= 30th pct
    "max_reentries_per_sweep": 1,
    "setups": {
        sid: {
            "enabled": True,
            "min_rr": 2.0,
            "allow_b_grade": False,
            "partial_pct": 0.50,
            "cancel_on_window_end": sid in ("S2_SILVER_BULLET", "S3_NY_MACRO"),
            "ote_entry_level": 0.705,
            "htf_align": sid in ("S15_WEEKLY_PROFILE", "S16_QUARTERLY_SHIFT"),
            "execution_mode": "SHADOW" if sid in SHADOW_DEFAULT_SETUPS else "DEMO_EXECUTE",
        }
        for sid in SETUP_IDS
    },
}


class VideoConfigValidationError(ValueError):
    """Raised when video_setups configuration contains invalid values (fail-closed)."""


def validate_video_setups_config(cfg: Dict[str, Any]) -> Dict[str, Any]:
    """Fail-closed validator for the `video_setups` block in config/strategy_config.json."""
    if not isinstance(cfg, dict):
        raise VideoConfigValidationError("video_setups config must be a dict")

    mode = str(cfg.get("execution_mode_for_new_setups", "DEMO_EXECUTE")).upper()
    if mode not in ("SHADOW", "DEMO_EXECUTE"):
        raise VideoConfigValidationError(
            f"execution_mode_for_new_setups must be SHADOW or DEMO_EXECUTE, got '{mode}'"
        )

    for key in ("default_min_rr_demo", "default_min_rr_prop", "fvg_min_atr", "eqh_tolerance_atr", "min_pierce_atr", "stop_buffer_atr"):
        if key in cfg:
            val = float(cfg[key])
            if val < 0.0 or val > 20.0:
                raise VideoConfigValidationError(f"{key} out of valid range [0, 20]: {val}")

    setups = cfg.get("setups") or {}
    if not isinstance(setups, dict):
        raise VideoConfigValidationError("video_setups.setups must be a dict")
    for sid, scfg in setups.items():
        if not isinstance(scfg, dict):
            raise VideoConfigValidationError(f"Setup config for {sid} must be a dict")
        min_rr = float(scfg.get("min_rr", 2.0))
        if min_rr < 0.5 or min_rr > 20.0:
            raise VideoConfigValidationError(f"{sid}.min_rr out of range [0.5, 20]: {min_rr}")
        partial_pct = float(scfg.get("partial_pct", 0.50))
        if partial_pct < 0.0 or partial_pct > 1.0:
            raise VideoConfigValidationError(f"{sid}.partial_pct out of range [0, 1]: {partial_pct}")
        ote_lvl = float(scfg.get("ote_entry_level", 0.705))
        if ote_lvl < 0.5 or ote_lvl > 0.95:
            raise VideoConfigValidationError(f"{sid}.ote_entry_level out of range [0.5, 0.95]: {ote_lvl}")

    return cfg


def compute_stop_with_buffer(
    direction: OrderType,
    extreme_price: float,
    spread_price: float,
    atr: float,
    stop_buffer_atr: float = 0.05,
) -> float:
    """Stop = beyond sweep/raid extreme + buffer max(2 * spread, 0.05 * ATR)."""
    buf = max(2.0 * max(0.0, spread_price), stop_buffer_atr * max(atr, 1e-9))
    if direction == OrderType.BUY:
        return round(extreme_price - buf, 5)
    return round(extreme_price + buf, 5)


def score_video_setup(
    context: str,
    three_point_grade: str,
    sweep_kind: str,
    approach_score: float,
    has_breaker_ifvg_overlap: bool,
    in_sd_zone: bool,
    pd_mid_target: bool,
    rr: float,
    time_quality: str = "PRIME",
    block_type: str = "NONE",
    htf_aligned: bool = False,
    quarterly_regime: str = "NONE",
    gap_ce_aligned: bool = False,
    expectancy_bonus: float = 0.0,
) -> Tuple[float, Dict[str, float]]:
    """
    Monotonic, explainable confluence scoring for video-derived setups.
    Returns (total_score_0_100, feature_contributions_dict).
    """
    breakdown: Dict[str, float] = {
        "time_window": 16.0 if context in ("SILVER_BULLET", "NY_MACRO", "NY_KILLZONE", "JUDAS", "LONDON_JUDAS", "CBDR_SD") else (10.0 if context != "NONE" else 4.0),
        "time_quality": 4.0 if str(time_quality).upper() == "PRIME" else 0.0,
        "three_point_grade": 28.0 if three_point_grade == "A+" else (14.0 if three_point_grade == "B" else 0.0),
        "sweep_kind": 14.0 if sweep_kind == "SWEEP" else 5.0,
        "approach_score": round(min(10.0, max(0.0, approach_score / 10.0)), 2),
        "breaker_ifvg_overlap": 10.0 if has_breaker_ifvg_overlap else 0.0,
        "block_type_bonus": 4.0 if block_type not in ("NONE", "") else 0.0,
        "htf_alignment": 5.0 if htf_aligned else 0.0,
        "quarterly_regime_bonus": 3.0 if quarterly_regime in ("FLIPPED_BEARISH", "FLIPPED_BULLISH") else 0.0,
        "sd_zone_flag": 4.0 if in_sd_zone else 0.0,
        "gap_ce_confluence": 3.0 if gap_ce_aligned else 0.0,
        "pd_mid_confluence": 3.0 if pd_mid_target else 0.0,
        "rr_quality": round(min(5.0, max(0.0, (rr - 1.5) * 2.5)), 2),
        "expectancy_score": round(max(-5.0, min(5.0, expectancy_bonus)), 2),
    }
    total = round(max(0.0, min(100.0, sum(breakdown.values()))), 2)
    return total, breakdown


class VideoSetupEngine:
    """
    Unified detector for S1-S10 video-derived setups.
    Does not alter or filter any existing strategy engine entries.
    """

    def __init__(
        self,
        config: Optional[Dict[str, Any]] = None,
        session_engine: Optional[TradingSessionEngine] = None,
        session_liq_engine: Optional[SessionLiquidityEngine] = None,
        coordinator: Optional[InverseDirectionCoordinator] = None,
        scoreboard: Optional[Any] = None,
    ):
        merged = dict(DEFAULT_VIDEO_SETUPS_CONFIG)
        if config:
            merged.update(config)
            if "setups" in config and isinstance(config["setups"], dict):
                merged_setups = dict(DEFAULT_VIDEO_SETUPS_CONFIG["setups"])
                for k, v in config["setups"].items():
                    merged_setups[k] = {**merged_setups.get(k, {}), **v}
                merged["setups"] = merged_setups
        self.cfg = validate_video_setups_config(merged)
        self.session_engine = session_engine or TradingSessionEngine()
        self.session_liq_engine = session_liq_engine or SessionLiquidityEngine()
        self.coordinator = coordinator or InverseDirectionCoordinator()
        self.scoreboard = scoreboard
        self.skipped_events: List[Dict[str, Any]] = []
        self._sweep_reentry_counts: Dict[str, int] = {}

    def _setup_cfg(self, setup_id: str) -> Dict[str, Any]:
        return self.cfg["setups"].get(setup_id, {})

    def _record_skip(self, setup_id: str, symbol: str, reason: str) -> None:
        self.skipped_events.append({
            "tier": 3,
            "setup_id": setup_id,
            "symbol": symbol,
            "reason": reason,
            "timestamp": datetime.now(timezone.utc).isoformat(),
        })
        if len(self.skipped_events) > 200:
            self.skipped_events = self.skipped_events[-200:]

    def _build_signal(
        self,
        *,
        setup_id: str,
        symbol: str,
        timeframe: Timeframe,
        direction: OrderType,
        entry_price: float,
        stop_loss: float,
        draw: Optional[DrawOnLiquidity],
        timestamp: datetime,
        context: str,
        sweep_kind: str,
        turn: ThreePointTurnResult,
        entry_model: str,
        invalidation_price: float,
        provenance: List[str],
        fvg: Optional[FairValueGap] = None,
        ob: Optional[OrderBlock] = None,
        has_overlap: bool = False,
        in_sd_zone: bool = False,
        pd_mid_target: bool = False,
        approach_score: float = 50.0,
        account_profile: str = "DEMO",
        extra_meta: Optional[Dict[str, Any]] = None,
        block_type: str = "NONE",
        time_quality: Optional[str] = None,
        htf_bias: str = "NEUTRAL",
        quarterly_regime: str = "NONE",
        gap_ce_aligned: bool = False,
        enforce_htf_align: Optional[bool] = None,
    ) -> Optional[SignalCandidate]:
        scfg = self._setup_cfg(setup_id)
        if not scfg.get("enabled", True):
            return None

        # P17: HTF alignment check when enabled for this setup
        htf_align_req = bool(scfg.get("htf_align", False) if enforce_htf_align is None else enforce_htf_align)
        if htf_align_req and htf_bias in ("BULLISH", "BEARISH"):
            expected_dir = OrderType.BUY if htf_bias == "BULLISH" else OrderType.SELL
            if direction != expected_dir:
                self._record_skip(setup_id, symbol, f"P17_COUNTER_HTF_BIAS: {direction.value} vs {htf_bias}")
                return None

        # P12: Time-of-day quality (PRIME vs OFF_HOURS; OFF_HOURS downgrades grade by 1, never a veto)
        tq_str = time_quality or classify_time_of_day_quality(timestamp, session_engine=self.session_engine).quality
        effective_grade = apply_time_quality_grade(turn.grade, tq_str)
        if tq_str == "OFF_HOURS" and effective_grade != turn.grade:
            logger.info("P12 %s %s OFF_HOURS downgrade: %s -> %s", setup_id, symbol, turn.grade, effective_grade)

        min_rr = float(
            self.cfg.get("default_min_rr_prop", 2.5)
            if account_profile.upper() == "PROP"
            else scfg.get("min_rr", self.cfg.get("default_min_rr_demo", 2.0))
        )

        # P10: "No draw, no trade"
        ok_draw, rr, draw_reason = validate_draw_on_liquidity(
            direction=direction,
            entry_price=entry_price,
            stop_loss=stop_loss,
            draw=draw,
            min_rr=min_rr,
        )
        if not ok_draw or draw is None:
            self._record_skip(setup_id, symbol, draw_reason)
            return None

        # P11 grade gate (A+ required by default; B allowed only if allow_b_grade=True)
        allow_b = bool(scfg.get("allow_b_grade", False))
        if effective_grade == "INVALID" or (effective_grade == "B" and not allow_b):
            self._record_skip(setup_id, symbol, f"GRADE_{effective_grade}: {turn.reason}")
            return None

        htf_aligned_flag = (
            (htf_bias == "BULLISH" and direction == OrderType.BUY)
            or (htf_bias == "BEARISH" and direction == OrderType.SELL)
        )
        exp_bonus = 0.0
        shadow_demoted = False
        if self.scoreboard is not None:
            sb_entry = self.scoreboard.get_entry(setup_id, direction.value)
            shadow_demoted = self.scoreboard.is_shadow_demoted(setup_id, direction.value)
            if sb_entry.trades >= 10:
                exp_bonus = max(-5.0, min(5.0, sb_entry.cost_adjusted_expectancy_r * 10.0))

        score, breakdown = score_video_setup(
            context=context,
            three_point_grade=effective_grade,
            sweep_kind=sweep_kind,
            approach_score=approach_score,
            has_breaker_ifvg_overlap=has_overlap,
            in_sd_zone=in_sd_zone,
            pd_mid_target=pd_mid_target,
            rr=rr,
            time_quality=tq_str,
            block_type=block_type,
            htf_aligned=htf_aligned_flag,
            quarterly_regime=quarterly_regime,
            gap_ce_aligned=gap_ce_aligned,
            expectancy_bonus=exp_bonus,
        )

        # Execution routing: SHADOW for S16/S21/P19-demoted or non-A+; DEMO_EXECUTE only for A+ when configured
        cfg_mode = str(self.cfg.get("execution_mode_for_new_setups", "DEMO_EXECUTE")).upper()
        setup_mode = str(scfg.get("execution_mode", "DEMO_EXECUTE")).upper()
        if shadow_demoted or setup_mode == "SHADOW" or cfg_mode == "SHADOW":
            exec_policy = "SHADOW"
        elif effective_grade == "A+":
            exec_policy = "DEMO_EXECUTE"
        else:
            exec_policy = "SHADOW"

        meta = {
            "execution_policy": exec_policy,
            "partial_pct": float(scfg.get("partial_pct", 0.50)),
            "cancel_on_window_end": bool(scfg.get("cancel_on_window_end", False)),
            "smt_source": turn.smt_source,
            "correlation_regime": turn.correlation_regime,
            "shadow_demoted": shadow_demoted,
            **(extra_meta or {}),
        }

        return SignalCandidate(
            id=f"{setup_id}_{symbol}_{uuid.uuid4().hex[:8]}",
            symbol=symbol,
            timeframe=timeframe,
            direction=direction,
            setup_type=SetupType.SMC_MODEL_1_SWEEP,
            entry_price=round(entry_price, 5),
            stop_loss=round(stop_loss, 5),
            take_profit=round(draw.price, 5),
            risk_reward=rr,
            score=score,
            timestamp=timestamp,
            status="APPROVED" if exec_policy == "DEMO_EXECUTE" else "SHADOW",
            reasons=[
                f"{setup_id} ({context}) grade={effective_grade} tq={tq_str} entry={entry_model} RR={rr:.2f}",
                f"Draw={draw.pool_type}@{draw.price:.5f}",
            ],
            fvg=fvg,
            ob=ob,
            related_level=draw.pool_type,
            metadata=meta,
            session_name=context,
            setup_id=setup_id,
            context=context,
            sweep_kind=sweep_kind,
            smt_status=turn.smt_status,
            three_point_grade=effective_grade,
            draw_on_liquidity={"price": draw.price, "type": draw.pool_type, "pool_id": draw.pool_id},
            entry_model=entry_model,
            invalidation_price=round(invalidation_price, 5),
            provenance=list(provenance),
            confluence_breakdown=breakdown,
            block_type=block_type,
            time_quality=tq_str,
            htf_bias=htf_bias,
            quarterly_regime=quarterly_regime,
        )

    def _eval_smt(
        self,
        symbol: str,
        candles: Sequence[Candle],
        direction: OrderType,
        sweep_index: int,
        correlated_symbol: Optional[str],
        correlated_candles: Optional[Sequence[Candle]],
        inverse_pair: bool = True,
    ) -> Tuple[str, str, str]:
        return evaluate_smt_divergence_video(
            primary_symbol=symbol,
            primary_candles=candles,
            direction=direction,
            sweep_index=sweep_index,
            correlated_symbol=correlated_symbol,
            correlated_candles=correlated_candles,
            inverse_pair=inverse_pair,
            coordinator=self.coordinator,
        )

    # ------------------------------------------------------------------------
    # S1: Raid -> Shift -> FVG -> CE (core 4-step engine)
    # ------------------------------------------------------------------------
    def detect_s1_raid_shift_fvg_ce(
        self,
        symbol: str,
        timeframe: Timeframe,
        candles: Sequence[Candle],
        direction: Optional[OrderType] = None,
        *,
        context: str = "NONE",
        setup_id: str = "S1_RAID_SHIFT_FVG_CE",
        provenance: Optional[List[str]] = None,
        correlated_symbol: Optional[str] = None,
        correlated_candles: Optional[Sequence[Candle]] = None,
        inverse_pair: bool = True,
        key_levels: Optional[SessionKeyLevels] = None,
        spread_price: float = 0.0,
        pip_size: float = 0.01,
        account_profile: str = "DEMO",
        extra_meta: Optional[Dict[str, Any]] = None,
    ) -> Optional[SignalCandidate]:
        if len(candles) < 10:
            return None
        pools = detect_equal_clusters(
            symbol, timeframe, candles,
            atr_tolerance_mult=float(self.cfg.get("eqh_tolerance_atr", 0.10)),
        )
        key_zones = key_levels.to_liquidity_zones(pip_size=pip_size) if key_levels else []
        atr = compute_atr(candles, 14)

        dirs = [direction] if direction is not None else [OrderType.BUY, OrderType.SELL]
        for d in dirs:
            target_types = ("EQL", "SSL") if d == OrderType.BUY else ("EQH", "BSL")
            candidate_pools = [p for p in pools if p.level_type in target_types]
            for pool in candidate_pools:
                sweep = detect_confirmed_sweep(
                    candles,
                    level_price=pool.price,
                    level_type=pool.level_type,
                    start_index=pool.formation_index + 1,
                    min_pierce_atr=float(self.cfg.get("min_pierce_atr", 0.05)),
                    max_bars_to_reclaim=int(self.cfg.get("max_bars_to_reclaim", 3)),
                )
                if not sweep:
                    continue
                mss = detect_mss_with_displacement(
                    symbol, timeframe, candles,
                    after_index=sweep.reclaim_index,
                    direction=d,
                    fvg_min_atr=float(self.cfg.get("fvg_min_atr", 0.15)),
                    pip_size=pip_size,
                )
                if not mss:
                    continue

                smt_status, smt_src, regime = self._eval_smt(
                    symbol, candles, d, sweep.pierce_index,
                    correlated_symbol, correlated_candles, inverse_pair=inverse_pair,
                )
                turn = evaluate_three_point_turn(True, True, smt_status, smt_src, regime)
                sl = compute_stop_with_buffer(
                    d, sweep.sweep_extreme, spread_price, atr,
                    stop_buffer_atr=float(self.cfg.get("stop_buffer_atr", 0.05)),
                )
                draw = get_draw_on_liquidity(d, mss.ce_price, pools, key_zones)
                sig = self._build_signal(
                    setup_id=setup_id,
                    symbol=symbol,
                    timeframe=timeframe,
                    direction=d,
                    entry_price=mss.ce_price,
                    stop_loss=sl,
                    draw=draw,
                    timestamp=candles[-1].time,
                    context=context,
                    sweep_kind=sweep.classification.kind,
                    turn=turn,
                    entry_model="CE",
                    invalidation_price=sweep.sweep_extreme,
                    provenance=provenance or ["keepssy_fx-20261126-0007", "keepssy_fx-20261126-0008"],
                    fvg=mss.fvg,
                    approach_score=sweep.classification.score,
                    account_profile=account_profile,
                    extra_meta=extra_meta,
                )
                if sig:
                    return sig
        return None

    # ------------------------------------------------------------------------
    # S2: Silver Bullet (3 NY windows)
    # ------------------------------------------------------------------------
    def detect_s2_silver_bullet(
        self,
        symbol: str,
        timeframe: Timeframe,
        candles: Sequence[Candle],
        *,
        broker_utc_offset_sec: int = 0,
        correlated_symbol: Optional[str] = None,
        correlated_candles: Optional[Sequence[Candle]] = None,
        inverse_pair: bool = True,
        key_levels: Optional[SessionKeyLevels] = None,
        spread_price: float = 0.0,
        pip_size: float = 0.01,
        account_profile: str = "DEMO",
    ) -> Optional[SignalCandidate]:
        if not candles:
            return None
        win = self.session_engine.get_active_ict_windows(
            candles[-1].time, broker_utc_offset_sec=broker_utc_offset_sec
        )
        if not win["is_silver_bullet"]:
            return None
        sb_name = next((w for w in win["active_windows"] if w.startswith("silver_bullet_")), "silver_bullet_ny_am")
        end_utc = win["window_ends_utc"].get(sb_name)
        return self.detect_s1_raid_shift_fvg_ce(
            symbol, timeframe, candles,
            context="SILVER_BULLET",
            setup_id="S2_SILVER_BULLET",
            provenance=["keepssy_fx-20261126-0001", "keepssy_fx-20261126-0009"],
            correlated_symbol=correlated_symbol,
            correlated_candles=correlated_candles,
            inverse_pair=inverse_pair,
            key_levels=key_levels,
            spread_price=spread_price,
            pip_size=pip_size,
            account_profile=account_profile,
            extra_meta={
                "window_name": sb_name,
                "window_end_utc": end_utc.isoformat() if end_utc else None,
            },
        )

    # ------------------------------------------------------------------------
    # S3: NY Macro (09:50-10:10 & 10:50-11:10 NY)
    # ------------------------------------------------------------------------
    def detect_s3_ny_macro(
        self,
        symbol: str,
        timeframe: Timeframe,
        candles: Sequence[Candle],
        *,
        broker_utc_offset_sec: int = 0,
        correlated_symbol: Optional[str] = None,
        correlated_candles: Optional[Sequence[Candle]] = None,
        inverse_pair: bool = True,
        key_levels: Optional[SessionKeyLevels] = None,
        spread_price: float = 0.0,
        pip_size: float = 0.01,
        account_profile: str = "DEMO",
    ) -> Optional[SignalCandidate]:
        if not candles:
            return None
        win = self.session_engine.get_active_ict_windows(
            candles[-1].time, broker_utc_offset_sec=broker_utc_offset_sec
        )
        if not win["is_ny_macro"]:
            return None
        m_name = next((w for w in win["active_windows"] if w.startswith("ny_macro_")), "ny_macro_1")
        end_utc = win["window_ends_utc"].get(m_name)
        return self.detect_s1_raid_shift_fvg_ce(
            symbol, timeframe, candles,
            context="NY_MACRO",
            setup_id="S3_NY_MACRO",
            provenance=["keepssy_fx-20261126-0010"],
            correlated_symbol=correlated_symbol,
            correlated_candles=correlated_candles,
            inverse_pair=inverse_pair,
            key_levels=key_levels,
            spread_price=spread_price,
            pip_size=pip_size,
            account_profile=account_profile,
            extra_meta={
                "window_name": m_name,
                "window_end_utc": end_utc.isoformat() if end_utc else None,
            },
        )

    # ------------------------------------------------------------------------
    # S4: London Judas Swing / Fake Breakout of Asian Range
    # ------------------------------------------------------------------------
    def detect_s4_london_judas(
        self,
        symbol: str,
        timeframe: Timeframe,
        candles: Sequence[Candle],
        asian_high: float,
        asian_low: float,
        *,
        correlated_symbol: Optional[str] = None,
        correlated_candles: Optional[Sequence[Candle]] = None,
        inverse_pair: bool = True,
        spread_price: float = 0.0,
        pip_size: float = 0.01,
        account_profile: str = "DEMO",
    ) -> Optional[SignalCandidate]:
        if len(candles) < 8 or asian_high <= asian_low:
            return None
        atr = compute_atr(candles, 14)

        for lvl_type, lvl_px, opp_px, opp_type, d in [
            ("ASIA_HIGH", asian_high, asian_low, "ASIA_LOW_SSL", OrderType.SELL),
            ("ASIA_LOW", asian_low, asian_high, "ASIA_HIGH_BSL", OrderType.BUY),
        ]:
            sweep = detect_confirmed_sweep(
                candles, level_price=lvl_px, level_type=lvl_type,
                min_pierce_atr=float(self.cfg.get("min_pierce_atr", 0.05)),
                max_bars_to_reclaim=int(self.cfg.get("max_bars_to_reclaim", 3)),
            )
            if not sweep:
                continue
            mss = detect_mss_with_displacement(
                symbol, timeframe, candles, after_index=sweep.reclaim_index, direction=d,
                fvg_min_atr=float(self.cfg.get("fvg_min_atr", 0.15)), pip_size=pip_size,
            )
            if not mss:
                continue
            smt_status, smt_src, regime = self._eval_smt(
                symbol, candles, d, sweep.pierce_index,
                correlated_symbol, correlated_candles, inverse_pair=inverse_pair,
            )
            turn = evaluate_three_point_turn(True, True, smt_status, smt_src, regime)
            sl = compute_stop_with_buffer(d, sweep.sweep_extreme, spread_price, atr)
            draw = DrawOnLiquidity(
                price=opp_px, pool_type=opp_type, pool_id=f"{symbol}_{opp_type}",
                distance=abs(opp_px - mss.ce_price),
            )
            sig = self._build_signal(
                setup_id="S4_LONDON_JUDAS_SWING",
                symbol=symbol,
                timeframe=timeframe,
                direction=d,
                entry_price=mss.ce_price,
                stop_loss=sl,
                draw=draw,
                timestamp=candles[-1].time,
                context="JUDAS",
                sweep_kind=sweep.classification.kind,
                turn=turn,
                entry_model="CE",
                invalidation_price=sweep.sweep_extreme,
                provenance=["keepssy_fx-20261126-0011"],
                fvg=mss.fvg,
                approach_score=sweep.classification.score,
                account_profile=account_profile,
            )
            if sig:
                return sig
        return None

    # ------------------------------------------------------------------------
    # S5: Asian-Range SD Projection Reversal (-2/-2.5 SD & +2/+2.5 SD)
    # ------------------------------------------------------------------------
    def detect_s5_asian_sd_reversal(
        self,
        symbol: str,
        timeframe: Timeframe,
        candles: Sequence[Candle],
        asian_high: float,
        asian_low: float,
        *,
        correlated_symbol: Optional[str] = None,
        correlated_candles: Optional[Sequence[Candle]] = None,
        inverse_pair: bool = True,
        spread_price: float = 0.0,
        pip_size: float = 0.01,
        account_profile: str = "DEMO",
    ) -> Optional[SignalCandidate]:
        rng = asian_high - asian_low
        if len(candles) < 8 or rng <= 0:
            return None
        atr = compute_atr(candles, 14)

        # Downside projections (-1, -2, -2.5 SD) -> Bullish reversal back to Asian Low
        neg_2 = asian_low - 2.0 * rng
        neg_25 = asian_low - 2.5 * rng
        # Upside projections (+1, +2, +2.5 SD) -> Bearish reversal back to Asian High
        pos_2 = asian_high + 2.0 * rng
        pos_25 = asian_high + 2.5 * rng

        for d, zone_edge, zone_far, tp1, tp_label in [
            (OrderType.BUY, neg_2, neg_25, asian_low, "ASIA_LOW_TP1"),
            (OrderType.SELL, pos_2, pos_25, asian_high, "ASIA_HIGH_TP1"),
        ]:
            # Find candle that entered the +-2.0 to +-2.5 SD run-out zone
            touch_idx: Optional[int] = None
            extreme_px: float = 0.0
            for i, c in enumerate(candles):
                if d == OrderType.BUY and neg_25 <= c.low <= neg_2:
                    if touch_idx is None or c.low < extreme_px:
                        touch_idx = i
                        extreme_px = c.low
                elif d == OrderType.SELL and pos_2 <= c.high <= pos_25:
                    if touch_idx is None or c.high > extreme_px:
                        touch_idx = i
                        extreme_px = c.high
            if touch_idx is None or touch_idx >= len(candles) - 2:
                continue

            mss = detect_mss_with_displacement(
                symbol, timeframe, candles, after_index=touch_idx, direction=d,
                fvg_min_atr=float(self.cfg.get("fvg_min_atr", 0.15)), pip_size=pip_size,
            )
            if not mss:
                continue
            # Require FVG above -2 SD projection (for longs) or below +2 SD (for shorts)
            if d == OrderType.BUY and mss.fvg.bottom < neg_25:
                continue
            if d == OrderType.SELL and mss.fvg.top > pos_25:
                continue

            smt_status, smt_src, regime = self._eval_smt(
                symbol, candles, d, touch_idx,
                correlated_symbol, correlated_candles, inverse_pair=inverse_pair,
            )
            turn = evaluate_three_point_turn(True, True, smt_status, smt_src, regime)
            sl = compute_stop_with_buffer(d, extreme_px, spread_price, atr)
            draw = DrawOnLiquidity(
                price=tp1, pool_type=tp_label, pool_id=f"{symbol}_{tp_label}",
                distance=abs(tp1 - mss.ce_price),
            )
            sig = self._build_signal(
                setup_id="S5_ASIAN_SD_REVERSAL",
                symbol=symbol,
                timeframe=timeframe,
                direction=d,
                entry_price=mss.ce_price,
                stop_loss=sl,
                draw=draw,
                timestamp=candles[-1].time,
                context="ASIAN_SD",
                sweep_kind="SWEEP",
                turn=turn,
                entry_model="CE",
                invalidation_price=extreme_px,
                provenance=["keepssy_fx-20261126-0013"],
                fvg=mss.fvg,
                in_sd_zone=True,
                account_profile=account_profile,
                extra_meta={
                    "runner_enabled": True,
                    "sd_projections": {
                        "-1": round(asian_low - rng, 5),
                        "-2": round(neg_2, 5),
                        "-2.5": round(neg_25, 5),
                        "+1": round(asian_high + rng, 5),
                        "+2": round(pos_2, 5),
                        "+2.5": round(pos_25, 5),
                    },
                },
            )
            if sig:
                return sig
        return None

    # ------------------------------------------------------------------------
    # S6: IFVG Reversal After Stop Hunt
    # ------------------------------------------------------------------------
    def detect_s6_ifvg_stop_hunt(
        self,
        symbol: str,
        timeframe: Timeframe,
        candles: Sequence[Candle],
        *,
        correlated_symbol: Optional[str] = None,
        correlated_candles: Optional[Sequence[Candle]] = None,
        inverse_pair: bool = True,
        key_levels: Optional[SessionKeyLevels] = None,
        spread_price: float = 0.0,
        pip_size: float = 0.01,
        account_profile: str = "DEMO",
    ) -> Optional[SignalCandidate]:
        if len(candles) < 8:
            return None
        pools = detect_equal_clusters(symbol, timeframe, candles)
        key_zones = key_levels.to_liquidity_zones(pip_size=pip_size) if key_levels else []
        atr = compute_atr(candles, 14)

        for d in (OrderType.BUY, OrderType.SELL):
            target_types = ("EQL", "SSL") if d == OrderType.BUY else ("EQH", "BSL")
            for pool in [p for p in pools if p.level_type in target_types]:
                sweep = detect_confirmed_sweep(
                    candles, pool.price, pool.level_type, start_index=pool.formation_index + 1,
                )
                if not sweep:
                    continue
                ifvgs = detect_ifvg_candidates(
                    symbol, timeframe, candles, direction=d, stop_hunt_index=sweep.pierce_index,
                    fvg_min_atr=float(self.cfg.get("fvg_min_atr", 0.15)), pip_size=pip_size,
                )
                if not ifvgs:
                    continue
                best_ifvg = ifvgs[0]
                smt_status, smt_src, regime = self._eval_smt(
                    symbol, candles, d, sweep.pierce_index,
                    correlated_symbol, correlated_candles, inverse_pair=inverse_pair,
                )
                turn = evaluate_three_point_turn(True, True, smt_status, smt_src, regime)
                sl = compute_stop_with_buffer(d, sweep.sweep_extreme, spread_price, atr)
                draw = get_draw_on_liquidity(d, best_ifvg.ifvg.midpoint, pools, key_zones)
                inv_px = best_ifvg.ifvg.bottom if d == OrderType.BUY else best_ifvg.ifvg.top
                sig = self._build_signal(
                    setup_id="S6_IFVG_STOP_HUNT",
                    symbol=symbol,
                    timeframe=timeframe,
                    direction=d,
                    entry_price=best_ifvg.ifvg.midpoint,
                    stop_loss=sl,
                    draw=draw,
                    timestamp=candles[-1].time,
                    context="NONE",
                    sweep_kind=sweep.classification.kind,
                    turn=turn,
                    entry_model="IFVG_RETEST",
                    invalidation_price=inv_px,
                    provenance=["keepssy_fx-20261126-0005"],
                    fvg=best_ifvg.ifvg,
                    approach_score=sweep.classification.score,
                    account_profile=account_profile,
                    extra_meta={
                        "is_first_before_stop_hunt": best_ifvg.is_first_before_stop_hunt,
                        "retested": best_ifvg.retested,
                    },
                )
                if sig:
                    return sig
        return None

    # ------------------------------------------------------------------------
    # S7: Stacked Breaker + IFVG Overlap
    # ------------------------------------------------------------------------
    def detect_s7_stacked_breaker_ifvg(
        self,
        symbol: str,
        timeframe: Timeframe,
        candles: Sequence[Candle],
        *,
        correlated_symbol: Optional[str] = None,
        correlated_candles: Optional[Sequence[Candle]] = None,
        inverse_pair: bool = True,
        key_levels: Optional[SessionKeyLevels] = None,
        spread_price: float = 0.0,
        pip_size: float = 0.01,
        account_profile: str = "DEMO",
    ) -> Optional[SignalCandidate]:
        if len(candles) < 8:
            return None
        pools = detect_equal_clusters(symbol, timeframe, candles)
        key_zones = key_levels.to_liquidity_zones(pip_size=pip_size) if key_levels else []
        atr = compute_atr(candles, 14)

        for d in (OrderType.SELL, OrderType.BUY):
            breakers = detect_flipped_breakers(symbol, timeframe, candles, direction=d, pip_size=pip_size)
            ifvgs = detect_ifvg_candidates(symbol, timeframe, candles, direction=d, pip_size=pip_size)
            if not breakers or not ifvgs:
                continue

            # Find overlapping breaker + IFVG pair
            overlap_pair: Optional[Tuple[OrderBlock, FairValueGap, float, float]] = None
            for br in breakers:
                for iv in ifvgs:
                    ov_low = max(br.low, iv.ifvg.bottom)
                    ov_high = min(br.high, iv.ifvg.top)
                    if ov_low <= ov_high:
                        overlap_pair = (br, iv.ifvg, ov_low, ov_high)
                        break
                if overlap_pair:
                    break
            if not overlap_pair:
                continue

            br, iv_fvg, ov_low, ov_high = overlap_pair
            entry_px = (ov_low + ov_high) / 2.0
            raid_extreme = max(c.high for c in candles) if d == OrderType.SELL else min(c.low for c in candles)
            raid_idx = (
                max(range(len(candles)), key=lambda i: candles[i].high)
                if d == OrderType.SELL
                else min(range(len(candles)), key=lambda i: candles[i].low)
            )
            smt_status, smt_src, regime = self._eval_smt(
                symbol, candles, d, raid_idx,
                correlated_symbol, correlated_candles, inverse_pair=inverse_pair,
            )
            turn = evaluate_three_point_turn(True, True, smt_status, smt_src, regime)
            sl = compute_stop_with_buffer(d, raid_extreme, spread_price, atr)
            draw = get_draw_on_liquidity(d, entry_px, pools, key_zones)
            inv_px = br.high if d == OrderType.SELL else br.low
            sig = self._build_signal(
                setup_id="S7_STACKED_BREAKER_IFVG",
                symbol=symbol,
                timeframe=timeframe,
                direction=d,
                entry_price=entry_px,
                stop_loss=sl,
                draw=draw,
                timestamp=candles[-1].time,
                context="NONE",
                sweep_kind="SWEEP",
                turn=turn,
                entry_model="BREAKER_OVERLAP",
                invalidation_price=inv_px,
                provenance=["keepssy_fx-20261126-0004"],
                fvg=iv_fvg,
                ob=br,
                has_overlap=True,
                account_profile=account_profile,
                extra_meta={"overlap_zone": [round(ov_low, 5), round(ov_high, 5)]},
            )
            if sig:
                return sig
        return None

    # ------------------------------------------------------------------------
    # S8: OTE Entry After Stop Hunt + BOS (0.705 or FVG inside 0.62-0.79)
    # ------------------------------------------------------------------------
    def detect_s8_ote_stop_hunt_bos(
        self,
        symbol: str,
        timeframe: Timeframe,
        candles: Sequence[Candle],
        *,
        correlated_symbol: Optional[str] = None,
        correlated_candles: Optional[Sequence[Candle]] = None,
        inverse_pair: bool = True,
        key_levels: Optional[SessionKeyLevels] = None,
        spread_price: float = 0.0,
        pip_size: float = 0.01,
        account_profile: str = "DEMO",
    ) -> Optional[SignalCandidate]:
        if len(candles) < 10:
            return None
        pools = detect_equal_clusters(symbol, timeframe, candles)
        key_zones = key_levels.to_liquidity_zones(pip_size=pip_size) if key_levels else []
        atr = compute_atr(candles, 14)
        scfg = self._setup_cfg("S8_OTE_STOP_HUNT_BOS")
        entry_lvl = float(scfg.get("ote_entry_level", 0.705))

        for d in (OrderType.BUY, OrderType.SELL):
            ote = compute_bos_anchored_ote(
                symbol, timeframe, candles, direction=d, entry_level=entry_lvl, pip_size=pip_size
            )
            if not ote:
                continue
            entry_px = ote.overlapping_fvg.midpoint if ote.overlapping_fvg else ote.ote_sweet_spot
            sl = compute_stop_with_buffer(d, ote.anchor_origin, spread_price, atr)
            draw = get_draw_on_liquidity(d, entry_px, pools, key_zones)
            if draw is None:
                # Target opposing extreme of the BOS leg if untapped
                draw = DrawOnLiquidity(
                    price=ote.anchor_extreme,
                    pool_type="BSL" if d == OrderType.BUY else "SSL",
                    pool_id=f"{symbol}_OTE_TARGET",
                    distance=abs(ote.anchor_extreme - entry_px),
                )
            smt_status, smt_src, regime = self._eval_smt(
                symbol, candles, d, ote.origin_index,
                correlated_symbol, correlated_candles, inverse_pair=inverse_pair,
            )
            turn = evaluate_three_point_turn(True, True, smt_status, smt_src, regime)
            sig = self._build_signal(
                setup_id="S8_OTE_STOP_HUNT_BOS",
                symbol=symbol,
                timeframe=timeframe,
                direction=d,
                entry_price=entry_px,
                stop_loss=sl,
                draw=draw,
                timestamp=candles[-1].time,
                context="NONE",
                sweep_kind="SWEEP",
                turn=turn,
                entry_model="OTE",
                invalidation_price=ote.anchor_origin,
                provenance=[
                    "keepssy_fx-20261126-0002",
                    "keepssy_fx-20261126-0003",
                    "algovistra-20261125-0001",
                ],
                fvg=ote.overlapping_fvg,
                account_profile=account_profile,
                extra_meta={
                    "fib_levels": ote.levels,
                    "ote_zone": [ote.ote_low, ote.ote_high],
                    "tap_and_close_triggered": ote.tap_and_close_triggered,
                },
            )
            if sig:
                return sig
        return None

    # ------------------------------------------------------------------------
    # S9: Hidden Demand/Supply (HTF wick-to-wick gap behind BOS -> LTF OB)
    # ------------------------------------------------------------------------
    def detect_s9_hidden_demand_supply(
        self,
        symbol: str,
        htf_candles: Sequence[Candle],
        ltf_candles: Sequence[Candle],
        *,
        htf_timeframe: Timeframe = Timeframe.H1,
        ltf_timeframe: Timeframe = Timeframe.M5,
        correlated_symbol: Optional[str] = None,
        correlated_candles: Optional[Sequence[Candle]] = None,
        inverse_pair: bool = True,
        spread_price: float = 0.0,
        pip_size: float = 0.01,
        account_profile: str = "DEMO",
    ) -> Optional[SignalCandidate]:
        """
        S9 [VIDEO: nexusquant_ai-20261125-0001]:
        Finds an HTF BOS impulse containing two same-direction candles whose wicks do NOT
        overlap (hidden wick-to-wick gap), then refines on LTF to the last opposing candle
        inside that zone for a limit entry.
        """
        if len(htf_candles) < 6 or len(ltf_candles) < 5:
            return None
        atr_ltf = compute_atr(ltf_candles, 14)

        for d in (OrderType.BUY, OrderType.SELL):
            # Look for HTF BOS + wick-to-wick gap between candle i-1 and i+1
            zone_bounds: Optional[Tuple[float, float, datetime, float]] = None
            for i in range(2, len(htf_candles) - 1):
                c_prev = htf_candles[i - 1]
                c_imp = htf_candles[i]
                c_next = htf_candles[i + 1]
                prior_high = max(c.high for c in htf_candles[:i])
                prior_low = min(c.low for c in htf_candles[:i])

                if d == OrderType.BUY and c_imp.is_bullish and c_next.is_bullish:
                    if max(c_imp.close, c_next.close) > prior_high and c_next.low > c_prev.high:
                        target_px = max(c.high for c in htf_candles[i:])
                        zone_bounds = (c_prev.high, c_next.low, c_imp.time, target_px)
                elif d == OrderType.SELL and c_imp.is_bearish and c_next.is_bearish:
                    if min(c_imp.close, c_next.close) < prior_low and c_next.high < c_prev.low:
                        target_px = min(c.low for c in htf_candles[i:])
                        zone_bounds = (c_next.high, c_prev.low, c_imp.time, target_px)

            if not zone_bounds:
                continue

            z_low, z_high, _z_time, target_px = zone_bounds
            # Refine on LTF: find last opposing candle inside [z_low, z_high]
            ltf_ob: Optional[Candle] = None
            for lc in reversed(ltf_candles):
                in_zone = lc.low <= z_high and lc.high >= z_low
                if not in_zone:
                    continue
                if d == OrderType.BUY and lc.is_bearish:
                    ltf_ob = lc
                    break
                if d == OrderType.SELL and lc.is_bullish:
                    ltf_ob = lc
                    break

            entry_px = (
                (ltf_ob.high if d == OrderType.BUY else ltf_ob.low)
                if ltf_ob is not None
                else (z_low + z_high) / 2.0
            )
            sl_base = z_low if d == OrderType.BUY else z_high
            sl = compute_stop_with_buffer(d, sl_base, spread_price, atr_ltf)
            draw = DrawOnLiquidity(
                price=target_px,
                pool_type="BSL" if d == OrderType.BUY else "SSL",
                pool_id=f"{symbol}_S9_BSL_SSL",
                distance=abs(target_px - entry_px),
            )
            smt_status, smt_src, regime = self._eval_smt(
                symbol, ltf_candles, d, len(ltf_candles) - 1,
                correlated_symbol, correlated_candles, inverse_pair=inverse_pair,
            )
            turn = evaluate_three_point_turn(True, True, smt_status, smt_src, regime)
            sig = self._build_signal(
                setup_id="S9_HIDDEN_DEMAND_SUPPLY",
                symbol=symbol,
                timeframe=ltf_timeframe,
                direction=d,
                entry_price=entry_px,
                stop_loss=sl,
                draw=draw,
                timestamp=ltf_candles[-1].time,
                context="NONE",
                sweep_kind="SWEEP",
                turn=turn,
                entry_model="LTF_OB_LIMIT",
                invalidation_price=sl_base,
                provenance=["nexusquant_ai-20261125-0001"],
                account_profile=account_profile,
                extra_meta={
                    "htf_timeframe": htf_timeframe.value,
                    "hidden_zone": [round(z_low, 5), round(z_high, 5)],
                    "ltf_ob_refined": ltf_ob is not None,
                },
            )
            if sig:
                return sig
        return None

    # ------------------------------------------------------------------------
    # S10: Session-Level Sweep Reversals (Asia->LDN, LDN->NY, PDL/PDH->PD Mid)
    # ------------------------------------------------------------------------
    def detect_s10_session_sweep_reversal(
        self,
        symbol: str,
        timeframe: Timeframe,
        candles: Sequence[Candle],
        key_levels: SessionKeyLevels,
        *,
        correlated_symbol: Optional[str] = None,
        correlated_candles: Optional[Sequence[Candle]] = None,
        inverse_pair: bool = True,
        spread_price: float = 0.0,
        pip_size: float = 0.01,
        account_profile: str = "DEMO",
    ) -> Optional[SignalCandidate]:
        """
        S10 [VIDEO: scriptedge_-20261114-0001]:
        1. London sweeps Asia Low/High -> reversal
        2. NY sweeps London High/Low -> reversal
        3. PDL/PDH swept -> return to Previous-Day Midpoint (PD Mid as TP1)
        Always enters via S1 mechanics (MSS + FVG + CE), NEVER on the sweep alone.
        """
        if len(candles) < 8 or key_levels is None:
            return None
        atr = compute_atr(candles, 14)

        level_cases: List[Tuple[str, Optional[float], Optional[float], str, OrderType, bool]] = [
            ("PDL", key_levels.pdl, key_levels.pd_mid, "PD_MID", OrderType.BUY, True),
            ("PDH", key_levels.pdh, key_levels.pd_mid, "PD_MID", OrderType.SELL, True),
            ("ASIA_LOW", key_levels.asian_low, key_levels.asian_high, "ASIA_HIGH_BSL", OrderType.BUY, False),
            ("ASIA_HIGH", key_levels.asian_high, key_levels.asian_low, "ASIA_LOW_SSL", OrderType.SELL, False),
            ("LONDON_HIGH", key_levels.london_high, key_levels.london_low, "LONDON_LOW_SSL", OrderType.SELL, False),
            ("LONDON_LOW", key_levels.london_low, key_levels.london_high, "LONDON_HIGH_BSL", OrderType.BUY, False),
        ]

        for lvl_name, lvl_px, target_px, target_type, d, is_pd_mid in level_cases:
            if lvl_px is None or target_px is None:
                continue
            sweep = detect_confirmed_sweep(
                candles, level_price=lvl_px, level_type=lvl_name,
                min_pierce_atr=float(self.cfg.get("min_pierce_atr", 0.05)),
                max_bars_to_reclaim=int(self.cfg.get("max_bars_to_reclaim", 3)),
            )
            if not sweep:
                continue
            mss = detect_mss_with_displacement(
                symbol, timeframe, candles, after_index=sweep.reclaim_index, direction=d,
                fvg_min_atr=float(self.cfg.get("fvg_min_atr", 0.15)), pip_size=pip_size,
            )
            if not mss:
                continue
            smt_status, smt_src, regime = self._eval_smt(
                symbol, candles, d, sweep.pierce_index,
                correlated_symbol, correlated_candles, inverse_pair=inverse_pair,
            )
            turn = evaluate_three_point_turn(True, True, smt_status, smt_src, regime)
            sl = compute_stop_with_buffer(d, sweep.sweep_extreme, spread_price, atr)
            draw = DrawOnLiquidity(
                price=target_px,
                pool_type=target_type,
                pool_id=f"{symbol}_{target_type}",
                distance=abs(target_px - mss.ce_price),
            )
            sig = self._build_signal(
                setup_id="S10_SESSION_SWEEP_REVERSAL",
                symbol=symbol,
                timeframe=timeframe,
                direction=d,
                entry_price=mss.ce_price,
                stop_loss=sl,
                draw=draw,
                timestamp=candles[-1].time,
                context="SESSION_SWEEP",
                sweep_kind=sweep.classification.kind,
                turn=turn,
                entry_model="CE",
                invalidation_price=sweep.sweep_extreme,
                provenance=["scriptedge_-20261114-0001"],
                fvg=mss.fvg,
                pd_mid_target=is_pd_mid,
                approach_score=sweep.classification.score,
                account_profile=account_profile,
                extra_meta={"swept_session_level": lvl_name},
            )
            if sig:
                return sig
        return None

    # ========================================================================
    # PART 2 NAMED SETUPS (S11-S21)
    # ========================================================================

    def range_projection_model(
        self,
        *,
        range_source: str,  # "CBDR" | "ASIAN"
        setup_id: str,
        context_name: str,
        provenance: List[str],
        symbol: str,
        timeframe: Timeframe,
        candles: Sequence[Candle],
        range_high: float,
        range_low: float,
        sd_levels: Tuple[float, ...] = (1.0, 2.0, 3.0),
        correlated_symbol: Optional[str] = None,
        correlated_candles: Optional[Sequence[Candle]] = None,
        inverse_pair: bool = True,
        spread_price: float = 0.0,
        pip_size: float = 0.01,
        account_profile: str = "DEMO",
    ) -> Optional[SignalCandidate]:
        """
        Shared RangeProjectionModel(range_source='CBDR'|'ASIAN') for S5 and S11.
        Projects +1/+2/+3 SD above high and -1/-2/-3 SD below low; looks for
        sweep + MSS + FVG under/above projection targeting opposing SSL/BSL.
        """
        if len(candles) < 8 or range_high <= range_low:
            return None
        rng = range_high - range_low
        atr = compute_atr(candles, 14)

        for d in (OrderType.SELL, OrderType.BUY):
            is_sell = d == OrderType.SELL
            zones = [
                (range_high + k * rng) if is_sell else (range_low - k * rng)
                for k in sd_levels
            ]
            # Primary SD target zone (+2 SD / -2 SD)
            primary_sd = zones[1] if len(zones) > 1 else zones[0]
            sweep = detect_confirmed_sweep(
                candles,
                level_price=primary_sd,
                level_type="BSL" if is_sell else "SSL",
                min_pierce_atr=float(self.cfg.get("min_pierce_atr", 0.05)),
                max_bars_to_reclaim=int(self.cfg.get("max_bars_to_reclaim", 3)),
            )
            if not sweep:
                continue
            mss = detect_mss_with_displacement(
                symbol, timeframe, candles, after_index=sweep.reclaim_index, direction=d,
                fvg_min_atr=float(self.cfg.get("fvg_min_atr", 0.15)), pip_size=pip_size,
            )
            if not mss:
                continue
            smt_status, smt_src, regime = self._eval_smt(
                symbol, candles, d, sweep.pierce_index,
                correlated_symbol, correlated_candles, inverse_pair=inverse_pair,
            )
            turn = evaluate_three_point_turn(True, True, smt_status, smt_src, regime)
            sl = compute_stop_with_buffer(d, sweep.sweep_extreme, spread_price, atr)
            target_px = (range_low - 0.1 * rng) if is_sell else (range_high + 0.1 * rng)
            target_type = f"{range_source}_SSL" if is_sell else f"{range_source}_BSL"
            draw = DrawOnLiquidity(
                price=target_px,
                pool_type=target_type,
                pool_id=f"{symbol}_{target_type}",
                distance=abs(target_px - mss.ce_price),
            )
            sig = self._build_signal(
                setup_id=setup_id,
                symbol=symbol,
                timeframe=timeframe,
                direction=d,
                entry_price=mss.ce_price,
                stop_loss=sl,
                draw=draw,
                timestamp=candles[-1].time,
                context=context_name,
                sweep_kind=sweep.classification.kind,
                turn=turn,
                entry_model="CE",
                invalidation_price=sweep.sweep_extreme,
                provenance=provenance,
                fvg=mss.fvg,
                in_sd_zone=True,
                approach_score=sweep.classification.score,
                account_profile=account_profile,
                extra_meta={"range_source": range_source, "sd_zone": primary_sd},
            )
            if sig:
                return sig
        return None

    def detect_s11_cbdr_sd(
        self,
        symbol: str,
        timeframe: Timeframe,
        candles: Sequence[Candle],
        cbdr_high: float,
        cbdr_low: float,
        prior_cbdr_ranges: Optional[Sequence[float]] = None,
        percentile_max: Optional[float] = None,
        correlated_symbol: Optional[str] = None,
        correlated_candles: Optional[Sequence[Candle]] = None,
        inverse_pair: bool = True,
        spread_price: float = 0.0,
        pip_size: float = 0.01,
        account_profile: str = "DEMO",
    ) -> Optional[SignalCandidate]:
        """
        S11 [VIDEO: keepssy_fx-0001_1]:
        CBDR (14:00-20:00 NY) tight-range SD projection (+1/+2/+3 SD).
        Rejects wide CBDR ranges above `cbdr_percentile_max` (default 30th pct, flagged to calibrate).
        """
        if cbdr_high <= cbdr_low:
            return None
        cur_range = cbdr_high - cbdr_low
        pct_max = float(percentile_max if percentile_max is not None else self.cfg.get("cbdr_percentile_max", 30.0))
        if prior_cbdr_ranges:
            sorted_r = sorted(float(r) for r in prior_cbdr_ranges if r > 0)
            if sorted_r:
                idx = min(len(sorted_r) - 1, max(0, int((pct_max / 100.0) * (len(sorted_r) - 1))))
                threshold = sorted_r[idx]
                if cur_range > threshold:
                    self._record_skip(
                        "S11_CBDR_SD_REVERSAL", symbol,
                        f"CBDR range {cur_range:.5f} > {pct_max:.0f}th pct threshold {threshold:.5f}",
                    )
                    return None

        return self.range_projection_model(
            range_source="CBDR",
            setup_id="S11_CBDR_SD_REVERSAL",
            context_name="CBDR_SD",
            provenance=["keepssy_fx-0001_1"],
            symbol=symbol,
            timeframe=timeframe,
            candles=candles,
            range_high=cbdr_high,
            range_low=cbdr_low,
            sd_levels=(1.0, 2.0, 3.0),
            correlated_symbol=correlated_symbol,
            correlated_candles=correlated_candles,
            inverse_pair=inverse_pair,
            spread_price=spread_price,
            pip_size=pip_size,
            account_profile=account_profile,
        )

    def detect_s12_london_judas_timed(
        self,
        symbol: str,
        timeframe: Timeframe,
        candles: Sequence[Candle],
        asian_high: float,
        asian_low: float,
        correlated_symbol: Optional[str] = None,
        correlated_candles: Optional[Sequence[Candle]] = None,
        inverse_pair: bool = True,
        spread_price: float = 0.0,
        pip_size: float = 0.01,
        account_profile: str = "DEMO",
        broker_utc_offset_sec: int = 0,
    ) -> Optional[SignalCandidate]:
        """
        S12 [VIDEO: keepssy_fx-0003_1, keepssy_fx-0006_1]:
        Timed London Judas Swing (Asian 20:00-00:00 NY, London Killzone 02:00-05:00 NY).
        Variant A: sweeps Asian High -> MSS down -> FVG CE -> SSL under Asian Low.
        Variant B: sweeps Asian Low -> MSS up -> FVG CE -> BSL above Asian High.
        """
        if len(candles) < 8:
            return None
        win_info = self.session_engine.get_active_ict_windows(
            candles[-1].time, broker_utc_offset_sec=broker_utc_offset_sec
        )
        if not win_info.get("is_london_killzone", False):
            return None
        atr = compute_atr(candles, 14)

        for variant, lvl, target, t_type, d in (
            ("VARIANT_A", asian_high, asian_low, "ASIAN_LOW_SSL", OrderType.SELL),
            ("VARIANT_B", asian_low, asian_high, "ASIAN_HIGH_BSL", OrderType.BUY),
        ):
            sweep = detect_confirmed_sweep(
                candles, level_price=lvl, level_type="BSL" if d == OrderType.SELL else "SSL",
                min_pierce_atr=float(self.cfg.get("min_pierce_atr", 0.05)),
                max_bars_to_reclaim=int(self.cfg.get("max_bars_to_reclaim", 3)),
            )
            if not sweep:
                continue
            mss = detect_mss_with_displacement(
                symbol, timeframe, candles, after_index=sweep.reclaim_index, direction=d,
                fvg_min_atr=float(self.cfg.get("fvg_min_atr", 0.15)), pip_size=pip_size,
            )
            if not mss:
                continue
            smt_status, smt_src, regime = self._eval_smt(
                symbol, candles, d, sweep.pierce_index,
                correlated_symbol, correlated_candles, inverse_pair=inverse_pair,
            )
            turn = evaluate_three_point_turn(True, True, smt_status, smt_src, regime)
            sl = compute_stop_with_buffer(d, sweep.sweep_extreme, spread_price, atr)
            draw = DrawOnLiquidity(price=target, pool_type=t_type, pool_id=f"{symbol}_{t_type}", distance=abs(target - mss.ce_price))
            sig = self._build_signal(
                setup_id="S12_LONDON_JUDAS_TIMED",
                symbol=symbol, timeframe=timeframe, direction=d,
                entry_price=mss.ce_price, stop_loss=sl, draw=draw,
                timestamp=candles[-1].time, context="LONDON_JUDAS",
                sweep_kind=sweep.classification.kind, turn=turn,
                entry_model="CE", invalidation_price=sweep.sweep_extreme,
                provenance=["keepssy_fx-0003_1", "keepssy_fx-0006_1"],
                fvg=mss.fvg, approach_score=sweep.classification.score,
                account_profile=account_profile,
                extra_meta={"judas_variant": variant},
            )
            if sig:
                return sig
        return None

    def detect_s13_ndog(
        self,
        symbol: str,
        timeframe: Timeframe,
        candles: Sequence[Candle],
        prior_day_close: float,
        new_day_open: float,
        asian_high: Optional[float] = None,
        asian_low: Optional[float] = None,
        correlated_symbol: Optional[str] = None,
        correlated_candles: Optional[Sequence[Candle]] = None,
        inverse_pair: bool = True,
        spread_price: float = 0.0,
        pip_size: float = 0.01,
        account_profile: str = "DEMO",
    ) -> Optional[SignalCandidate]:
        """
        S13 [VIDEO: keepssy_fx-0007_1]:
        New Day Opening Gap (17:00 NY close -> 18:00 NY reopen).
        Price taps gap CE in NY, breaks structure in gap direction, leaves FVG -> target Asian H/L.
        """
        if len(candles) < 8 or abs(new_day_open - prior_day_close) <= 1e-9:
            return None
        gap_ce = (prior_day_close + new_day_open) / 2.0
        gap_high = max(prior_day_close, new_day_open)
        gap_low = min(prior_day_close, new_day_open)
        d = OrderType.BUY if new_day_open > prior_day_close else OrderType.SELL
        atr = compute_atr(candles, 14)

        # Find tap of gap CE
        tap_idx: Optional[int] = None
        for i in range(1, len(candles) - 3):
            if candles[i].low <= gap_ce <= candles[i].high or (candles[i].low <= gap_high and candles[i].high >= gap_low):
                tap_idx = i
                break
        if tap_idx is None:
            return None

        mss = detect_mss_with_displacement(
            symbol, timeframe, candles, after_index=tap_idx, direction=d,
            fvg_min_atr=float(self.cfg.get("fvg_min_atr", 0.15)), pip_size=pip_size,
        )
        if not mss:
            return None

        gap_extreme = min(c.low for c in candles[tap_idx:mss.break_index + 1]) if d == OrderType.BUY else max(c.high for c in candles[tap_idx:mss.break_index + 1])
        target_px = asian_high if (d == OrderType.BUY and asian_high is not None) else (asian_low if (d == OrderType.SELL and asian_low is not None) else None)
        if target_px is None:
            return None
        target_type = "ASIAN_HIGH" if d == OrderType.BUY else "ASIAN_LOW"

        smt_status, smt_src, regime = self._eval_smt(
            symbol, candles, d, tap_idx,
            correlated_symbol, correlated_candles, inverse_pair=inverse_pair,
        )
        turn = evaluate_three_point_turn(True, True, smt_status, smt_src, regime)
        sl = compute_stop_with_buffer(d, gap_extreme, spread_price, atr)
        draw = DrawOnLiquidity(price=target_px, pool_type=target_type, pool_id=f"{symbol}_NDOG_{target_type}", distance=abs(target_px - mss.ce_price))
        return self._build_signal(
            setup_id="S13_NDOG",
            symbol=symbol, timeframe=timeframe, direction=d,
            entry_price=mss.ce_price, stop_loss=sl, draw=draw,
            timestamp=candles[-1].time, context="NDOG",
            sweep_kind="SWEEP", turn=turn, entry_model="CE",
            invalidation_price=gap_extreme, provenance=["keepssy_fx-0007_1"],
            fvg=mss.fvg, gap_ce_aligned=True, account_profile=account_profile,
            extra_meta={"ndog_ce": gap_ce},
        )

    def detect_s14_nwog(
        self,
        symbol: str,
        timeframe: Timeframe,
        candles: Sequence[Candle],
        friday_close: float,
        sunday_open: float,
        asian_low: Optional[float] = None,
        asian_high: Optional[float] = None,
        correlated_symbol: Optional[str] = None,
        correlated_candles: Optional[Sequence[Candle]] = None,
        inverse_pair: bool = True,
        spread_price: float = 0.0,
        pip_size: float = 0.01,
        account_profile: str = "DEMO",
    ) -> Optional[SignalCandidate]:
        """
        S14 [VIDEO: keepssy_fx-0008_1]:
        New Week Opening Gap (Friday close -> Sunday open). NWOG CE acts as magnet target.
        """
        if len(candles) < 8 or abs(sunday_open - friday_close) <= 1e-9:
            return None
        nwog_ce = (friday_close + sunday_open) / 2.0
        atr = compute_atr(candles, 14)

        # Up-gap or down-gap magnet: sweep Asian low (for BUY toward NWOG CE above) or Asian high (for SELL toward NWOG CE below)
        candidates: List[Tuple[OrderType, Optional[float], str]] = [
            (OrderType.BUY, asian_low, "ASIAN_LOW"),
            (OrderType.SELL, asian_high, "ASIAN_HIGH"),
        ]
        for d, lvl, lvl_name in candidates:
            if lvl is None:
                continue
            sweep = detect_confirmed_sweep(
                candles, level_price=lvl, level_type=lvl_name,
                min_pierce_atr=float(self.cfg.get("min_pierce_atr", 0.05)),
                max_bars_to_reclaim=int(self.cfg.get("max_bars_to_reclaim", 3)),
            )
            if not sweep:
                continue
            mss = detect_mss_with_displacement(
                symbol, timeframe, candles, after_index=sweep.reclaim_index, direction=d,
                fvg_min_atr=float(self.cfg.get("fvg_min_atr", 0.15)), pip_size=pip_size,
            )
            if not mss:
                continue
            smt_status, smt_src, regime = self._eval_smt(
                symbol, candles, d, sweep.pierce_index,
                correlated_symbol, correlated_candles, inverse_pair=inverse_pair,
            )
            turn = evaluate_three_point_turn(True, True, smt_status, smt_src, regime)
            sl = compute_stop_with_buffer(d, sweep.sweep_extreme, spread_price, atr)
            draw = DrawOnLiquidity(price=nwog_ce, pool_type="NWOG_CE", pool_id=f"{symbol}_NWOG_CE", distance=abs(nwog_ce - mss.ce_price))
            sig = self._build_signal(
                setup_id="S14_NWOG",
                symbol=symbol, timeframe=timeframe, direction=d,
                entry_price=mss.ce_price, stop_loss=sl, draw=draw,
                timestamp=candles[-1].time, context="NWOG",
                sweep_kind=sweep.classification.kind, turn=turn,
                entry_model="CE", invalidation_price=sweep.sweep_extreme,
                provenance=["keepssy_fx-0008_1"], fvg=mss.fvg,
                gap_ce_aligned=True, approach_score=sweep.classification.score,
                account_profile=account_profile, extra_meta={"nwog_ce": nwog_ce},
            )
            if sig:
                return sig
        return None

    def detect_s15_weekly_profile(
        self,
        symbol: str,
        timeframe: Timeframe,
        candles: Sequence[Candle],
        daily_candles: Sequence[Candle],
        monday_high: Optional[float],
        monday_low: Optional[float],
        pools: Sequence[StopClusterPool] = (),
        correlated_symbol: Optional[str] = None,
        correlated_candles: Optional[Sequence[Candle]] = None,
        inverse_pair: bool = True,
        spread_price: float = 0.0,
        pip_size: float = 0.01,
        account_profile: str = "DEMO",
        broker_utc_offset_sec: int = 0,
    ) -> Optional[SignalCandidate]:
        """
        S15 [VIDEO: keepssy_fx-0009_1]:
        Weekly profile (15M): weekly extreme forms Mon-Wed in P17/P18 bias direction.
        Bullish week -> Tue/Wed sweeps Monday low -> MSS up -> FVG CE -> BSL.
        """
        if len(candles) < 8:
            return None
        win_info = self.session_engine.get_active_ict_windows(
            candles[-1].time, broker_utc_offset_sec=broker_utc_offset_sec
        )
        if not win_info.get("is_weekly_profile_window", False):
            return None

        daily_ctx = compute_daily_bias_and_draw(symbol, daily_candles, current_price=candles[-1].close)
        if daily_ctx.bias not in ("BULLISH", "BEARISH"):
            return None

        d = OrderType.BUY if daily_ctx.bias == "BULLISH" else OrderType.SELL
        lvl = monday_low if d == OrderType.BUY else monday_high
        if lvl is None:
            return None

        atr = compute_atr(candles, 14)
        sweep = detect_confirmed_sweep(
            candles, level_price=lvl, level_type="SSL" if d == OrderType.BUY else "BSL",
            min_pierce_atr=float(self.cfg.get("min_pierce_atr", 0.05)),
            max_bars_to_reclaim=int(self.cfg.get("max_bars_to_reclaim", 3)),
        )
        if not sweep:
            return None
        mss = detect_mss_with_displacement(
            symbol, timeframe, candles, after_index=sweep.reclaim_index, direction=d,
            fvg_min_atr=float(self.cfg.get("fvg_min_atr", 0.15)), pip_size=pip_size,
        )
        if not mss:
            return None

        draw = get_draw_on_liquidity(d, mss.ce_price, pools)
        if draw is None and daily_ctx.draw_price is not None:
            draw = DrawOnLiquidity(
                price=daily_ctx.draw_price,
                pool_type=daily_ctx.draw_type or "DAILY_DRAW",
                pool_id=f"{symbol}_WEEKLY_DRAW",
                distance=abs(daily_ctx.draw_price - mss.ce_price),
            )
        smt_status, smt_src, regime = self._eval_smt(
            symbol, candles, d, sweep.pierce_index,
            correlated_symbol, correlated_candles, inverse_pair=inverse_pair,
        )
        turn = evaluate_three_point_turn(True, True, smt_status, smt_src, regime)
        sl = compute_stop_with_buffer(d, sweep.sweep_extreme, spread_price, atr)
        return self._build_signal(
            setup_id="S15_WEEKLY_PROFILE",
            symbol=symbol, timeframe=timeframe, direction=d,
            entry_price=mss.ce_price, stop_loss=sl, draw=draw,
            timestamp=candles[-1].time, context="WEEKLY_PROFILE",
            sweep_kind=sweep.classification.kind, turn=turn,
            entry_model="CE", invalidation_price=sweep.sweep_extreme,
            provenance=["keepssy_fx-0009_1"], fvg=mss.fvg,
            htf_bias=daily_ctx.bias, quarterly_regime=daily_ctx.quarterly_regime,
            approach_score=sweep.classification.score, account_profile=account_profile,
        )

    def detect_s16_quarterly_shift(
        self,
        symbol: str,
        daily_candles: Sequence[Candle],
        pools: Sequence[StopClusterPool] = (),
        spread_price: float = 0.0,
        pip_size: float = 0.01,
        account_profile: str = "DEMO",
    ) -> Optional[SignalCandidate]:
        """
        S16 [VIDEO: keepssy_fx-0010_1]:
        Quarterly shift trade on daily chart (SHADOW by default).
        Detects P18 flip -> enters in flipped direction on OB/FVG retest, blocking counter-trend dip buys.
        """
        q_shift = detect_quarterly_shift(symbol, daily_candles)
        if q_shift.quarterly_regime == "NONE":
            return None
        d = OrderType.SELL if q_shift.quarterly_regime == "FLIPPED_BEARISH" else OrderType.BUY
        htf_bias = "BEARISH" if d == OrderType.SELL else "BULLISH"
        closed = [c for c in daily_candles if c.complete]
        if len(closed) < 6:
            return None
        atr = compute_atr(closed, 14)
        blocks = classify_blocks_taxonomy(symbol, Timeframe.D1, closed, direction=d)
        if not blocks:
            return None
        blk = blocks[-1]
        draw = get_draw_on_liquidity(d, blk.mean_threshold, pools)
        if draw is None:
            fallback_tp = q_shift.d60_low if d == OrderType.SELL else q_shift.d60_high
            if fallback_tp is not None:
                draw = DrawOnLiquidity(
                    price=fallback_tp, pool_type="D60_POOL",
                    pool_id=f"{symbol}_D60_POOL", distance=abs(fallback_tp - blk.mean_threshold),
                )
        turn = evaluate_three_point_turn(True, True, "UNKNOWN", "DAILY_QUARTERLY", "UNAVAILABLE")
        extreme = blk.high if d == OrderType.SELL else blk.low
        sl = compute_stop_with_buffer(d, extreme, spread_price, atr)
        return self._build_signal(
            setup_id="S16_QUARTERLY_SHIFT",
            symbol=symbol, timeframe=Timeframe.D1, direction=d,
            entry_price=blk.mean_threshold, stop_loss=sl, draw=draw,
            timestamp=closed[-1].time, context="QUARTERLY_SHIFT",
            sweep_kind="SWEEP", turn=turn, entry_model="MT",
            invalidation_price=extreme, provenance=["keepssy_fx-0010_1"],
            block_type=blk.block_type, htf_bias=htf_bias,
            quarterly_regime=q_shift.quarterly_regime,
            account_profile=account_profile,
        )

    def detect_s17_block_retest(
        self,
        symbol: str,
        timeframe: Timeframe,
        candles: Sequence[Candle],
        pools: Sequence[StopClusterPool] = (),
        direction: Optional[OrderType] = None,
        correlated_symbol: Optional[str] = None,
        correlated_candles: Optional[Sequence[Candle]] = None,
        inverse_pair: bool = True,
        spread_price: float = 0.0,
        account_profile: str = "DEMO",
    ) -> Optional[SignalCandidate]:
        """
        S17 [VIDEO: keepssy_fx-0015..0019]:
        Unified block retest entries for OB+FVG, Breaker, Mitigation, Propulsion, and Rejection blocks.
        Enforces P15 Mean Threshold entry and P10 "no draw, no trade".
        """
        closed = [c for c in candles if c.complete]
        if len(closed) < 6:
            return None
        atr = compute_atr(closed, 14)
        blocks = classify_blocks_taxonomy(symbol, timeframe, closed, direction=direction)
        cur = closed[-1]

        for blk in reversed(blocks):
            if blk.invalidated:
                continue
            # Require price tapping the block zone on current/recent bar
            tapped = cur.low <= blk.high and cur.high >= blk.low
            if not tapped:
                continue
            d = blk.direction
            draw = get_draw_on_liquidity(d, blk.mean_threshold, pools)
            if draw is None:
                self._record_skip("S17_BLOCK_RETEST", symbol, f"P10_NO_DRAW for {blk.block_type}")
                continue
            smt_status, smt_src, regime = self._eval_smt(
                symbol, closed, d, blk.formation_index,
                correlated_symbol, correlated_candles, inverse_pair=inverse_pair,
            )
            turn = evaluate_three_point_turn(True, True, smt_status, smt_src, regime)
            extreme = blk.high if d == OrderType.SELL else blk.low
            sl = compute_stop_with_buffer(d, extreme, spread_price, atr)
            sig = self._build_signal(
                setup_id="S17_BLOCK_RETEST",
                symbol=symbol, timeframe=timeframe, direction=d,
                entry_price=blk.mean_threshold, stop_loss=sl, draw=draw,
                timestamp=cur.time, context="BLOCK_RETEST",
                sweep_kind="SWEEP" if blk.had_prior_liquidity_sweep else "UNDECIDED",
                turn=turn, entry_model="MT", invalidation_price=extreme,
                provenance=["keepssy_fx-0015", "keepssy_fx-0016", "keepssy_fx-0017", "keepssy_fx-0018", "keepssy_fx-0019"],
                block_type=blk.block_type, account_profile=account_profile,
                extra_meta={"mt_basis": blk.mt_basis, "block_id": blk.id},
            )
            if sig:
                return sig
        return None

    def detect_s18_post_news_eql_sweep(
        self,
        symbol: str,
        timeframe: Timeframe,
        candles: Sequence[Candle],
        pools: Sequence[StopClusterPool],
        news_blackout_active: bool = False,
        correlated_symbol: Optional[str] = None,
        correlated_candles: Optional[Sequence[Candle]] = None,
        inverse_pair: bool = True,
        spread_price: float = 0.0,
        pip_size: float = 0.01,
        account_profile: str = "DEMO",
        broker_utc_offset_sec: int = 0,
    ) -> Optional[SignalCandidate]:
        """
        S18 [VIDEO: keepssy_fx-0002_1]:
        Post-news EQL/EQH sweep inside NY Killzone (07:00-10:00 NY).
        Enters at OB Mean Threshold (50% of body) after spike candle closes and MSS confirms.
        News blackout guard: NEVER triggers while `news_blackout_active=True`.
        """
        if news_blackout_active:
            self._record_skip("S18_POST_NEWS_EQL_SWEEP", symbol, "NEWS_BLACKOUT_ACTIVE")
            return None
        if len(candles) < 8:
            return None
        win_info = self.session_engine.get_active_ict_windows(
            candles[-1].time, broker_utc_offset_sec=broker_utc_offset_sec
        )
        if not win_info.get("is_ny_killzone", False):
            return None
        atr = compute_atr(candles, 14)

        for p in pools:
            if p.level_type not in ("EQL", "EQH"):
                continue
            d = OrderType.BUY if p.level_type == "EQL" else OrderType.SELL
            sweep = detect_confirmed_sweep(
                candles, level_price=p.price, level_type=p.level_type,
                min_pierce_atr=float(self.cfg.get("min_pierce_atr", 0.05)),
                max_bars_to_reclaim=int(self.cfg.get("max_bars_to_reclaim", 3)),
            )
            if not sweep:
                continue
            mss = detect_mss_with_displacement(
                symbol, timeframe, candles, after_index=sweep.reclaim_index, direction=d,
                fvg_min_atr=float(self.cfg.get("fvg_min_atr", 0.15)), pip_size=pip_size,
            )
            if not mss:
                continue
            # Entry = OB Mean Threshold (50% of body) of the last opposing candle before displacement
            ob_c = candles[max(0, mss.break_index - 1)]
            entry_mt = compute_mean_threshold(ob_c.high, ob_c.low, ob_c.open, ob_c.close, basis="body")
            draw = get_draw_on_liquidity(d, entry_mt, pools)
            smt_status, smt_src, regime = self._eval_smt(
                symbol, candles, d, sweep.pierce_index,
                correlated_symbol, correlated_candles, inverse_pair=inverse_pair,
            )
            turn = evaluate_three_point_turn(True, True, smt_status, smt_src, regime)
            sl = compute_stop_with_buffer(d, sweep.sweep_extreme, spread_price, atr)
            sig = self._build_signal(
                setup_id="S18_POST_NEWS_EQL_SWEEP",
                symbol=symbol, timeframe=timeframe, direction=d,
                entry_price=entry_mt, stop_loss=sl, draw=draw,
                timestamp=candles[-1].time, context="NY_KILLZONE",
                sweep_kind=sweep.classification.kind, turn=turn,
                entry_model="MT", invalidation_price=sweep.sweep_extreme,
                provenance=["keepssy_fx-0002_1"], block_type="OB",
                fvg=mss.fvg, approach_score=sweep.classification.score,
                account_profile=account_profile,
            )
            if sig:
                return sig
        return None

    def detect_s19_stacked_breaker_fvg_ce(
        self,
        symbol: str,
        timeframe: Timeframe,
        candles: Sequence[Candle],
        pools: Sequence[StopClusterPool],
        correlated_symbol: Optional[str] = None,
        correlated_candles: Optional[Sequence[Candle]] = None,
        inverse_pair: bool = True,
        spread_price: float = 0.0,
        account_profile: str = "DEMO",
    ) -> Optional[SignalCandidate]:
        """
        S19 [VIDEO: keepssy_fx-0011_1]:
        Stacked Breaker + FVG CE overlap entry (extends S7).
        """
        closed = [c for c in candles if c.complete]
        if len(closed) < 8:
            return None
        atr = compute_atr(closed, 14)
        blocks = [b for b in classify_blocks_taxonomy(symbol, timeframe, closed) if b.block_type == "BREAKER_BLOCK"]
        fvgs = detect_fvgs_with_ce(symbol, timeframe, closed, min_atr_mult=float(self.cfg.get("fvg_min_atr", 0.15)))

        for brk in reversed(blocks):
            for fvg in reversed(fvgs):
                if fvg.direction != brk.direction:
                    continue
                if brk.low <= fvg.midpoint <= brk.high:
                    d = brk.direction
                    draw = get_draw_on_liquidity(d, fvg.midpoint, pools)
                    smt_status, smt_src, regime = self._eval_smt(
                        symbol, closed, d, brk.formation_index,
                        correlated_symbol, correlated_candles, inverse_pair=inverse_pair,
                    )
                    turn = evaluate_three_point_turn(True, True, smt_status, smt_src, regime)
                    extreme = brk.high if d == OrderType.SELL else brk.low
                    sl = compute_stop_with_buffer(d, extreme, spread_price, atr)
                    sig = self._build_signal(
                        setup_id="S19_STACKED_BREAKER_FVG_CE",
                        symbol=symbol, timeframe=timeframe, direction=d,
                        entry_price=fvg.midpoint, stop_loss=sl, draw=draw,
                        timestamp=closed[-1].time, context="BLOCK_RETEST",
                        sweep_kind="SWEEP", turn=turn, entry_model="BREAKER_OVERLAP",
                        invalidation_price=extreme, provenance=["keepssy_fx-0011_1"],
                        fvg=fvg, has_overlap=True, block_type="BREAKER_BLOCK",
                        account_profile=account_profile,
                    )
                    if sig:
                        return sig
        return None

    def detect_s20_ote_eqh_eql(
        self,
        symbol: str,
        timeframe: Timeframe,
        candles: Sequence[Candle],
        pools: Sequence[StopClusterPool],
        sweep_event_id: Optional[str] = None,
        is_reentry_after_sweep_stop: bool = False,
        correlated_symbol: Optional[str] = None,
        correlated_candles: Optional[Sequence[Candle]] = None,
        inverse_pair: bool = True,
        spread_price: float = 0.0,
        pip_size: float = 0.01,
        account_profile: str = "DEMO",
    ) -> Optional[SignalCandidate]:
        """
        S20 [VIDEO: keepssy_fx-0005_1, keepssy_fx-0014]:
        OTE 70.5% inside FVG targeting EQH/EQL (BSL/SSL), with max 1 re-entry per sweep event.
        """
        if is_reentry_after_sweep_stop and sweep_event_id:
            max_re = int(self.cfg.get("max_reentries_per_sweep", 1))
            used = self._sweep_reentry_counts.get(sweep_event_id, 0)
            if used >= max_re:
                self._record_skip("S20_OTE_EQH_EQL", symbol, f"REENTRY_CAP_REACHED ({used}/{max_re})")
                return None

        sig = self.detect_s8_ote(
            symbol=symbol, timeframe=timeframe, candles=candles, pools=pools,
            correlated_symbol=correlated_symbol, correlated_candles=correlated_candles,
            inverse_pair=inverse_pair, spread_price=spread_price, pip_size=pip_size,
            account_profile=account_profile,
        )
        if sig is None:
            return None

        if is_reentry_after_sweep_stop and sweep_event_id:
            self._sweep_reentry_counts[sweep_event_id] = self._sweep_reentry_counts.get(sweep_event_id, 0) + 1

        sig.setup_id = "S20_OTE_EQH_EQL"
        sig.provenance = ["keepssy_fx-0005_1", "keepssy_fx-0014"]
        sig.metadata["is_reentry_after_sweep_stop"] = is_reentry_after_sweep_stop
        return sig

    def detect_s21_kestrel_breakout(
        self,
        symbol: str,
        timeframe: Timeframe,
        candles: Sequence[Candle],
        spread_price: float = 0.0,
        kestrel_config: Optional[Dict[str, Any]] = None,
    ) -> Optional[SignalCandidate]:
        """
        S21 [VIDEO: quant_launch-0001]:
        Delegates to KestrelBreakoutStrategy (SHADOW only by default; never 2% risk).
        """
        from src.strategies.kestrel_breakout import KestrelBreakoutStrategy

        scfg = self._setup_cfg("S21_KESTREL_BREAKOUT")
        if not scfg.get("enabled", True):
            return None
        merged_k = {"execution_mode": scfg.get("execution_mode", "SHADOW"), **(kestrel_config or {})}
        res = KestrelBreakoutStrategy(merged_k).evaluate(symbol, candles, timeframe=timeframe, spread=spread_price)
        return res.signal
