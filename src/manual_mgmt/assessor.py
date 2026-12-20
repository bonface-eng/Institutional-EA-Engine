"""
Manual Position Strategy Assessor.
Leverages the 28 transferred strategy skills (protected swings, five check model,
momentum monitoring, stop management policy) to evaluate manual positions under Addendum v3.
Tags: [VIDEO 1], [VIDEO 3], [VIDEO 4], [VIDEO 12], [VIDEO 15], [ART-12], [SAFETY], [MT5-OO1 Addendum v3 Section 2C-v3]
"""

from __future__ import annotations
import logging
from typing import List, Optional, Tuple, Dict, Any

from src.core.contracts import AccountInfo, Candle, OrderType, Position, SymbolInfo, Timeframe
from src.engine.types import Context, SkillResult
from src.manual_mgmt.contracts import (
    AdoptionAssessment,
    GuardianMode,
    ManualPositionRecord,
    PositionClass,
    ManagementMode,
    ManualMgmtConfig,
    Ownership
)
from src.engine.skills import (
    trend_by_structure,
    protected_swing_marker,
    swing_hierarchy,
    five_check_model,
    entry_quality_guard,
    structure_momentum_monitor,
    stop_management_policy,
)

logger = logging.getLogger("ManualPositionAssessor")


class ManualPositionAssessor:
    def __init__(self, config: Optional[ManualMgmtConfig] = None):
        self.config = config or ManualMgmtConfig()

    @staticmethod
    def calculate_atr(candles: List[Candle], period: int = 14) -> float:
        if len(candles) < 2:
            return 0.0010
        tr_list = []
        for i in range(1, min(len(candles), period + 1)):
            c = candles[-i]
            prev = candles[-i - 1]
            tr = max(c.high - c.low, abs(c.high - prev.close), abs(c.low - prev.close))
            tr_list.append(tr)
        return sum(tr_list) / len(tr_list) if tr_list else 0.0010

    def _get_structure_timeframe(self) -> Timeframe:
        tf_str = str(getattr(self.config, "manual_structure_tf", "M15") or "M15").upper()
        try:
            return Timeframe(tf_str)
        except Exception:
            return Timeframe.M15

    @staticmethod
    def _is_buy_direction(order_type: OrderType) -> bool:
        return order_type in (OrderType.BUY, OrderType.BUY_LIMIT, OrderType.BUY_STOP)

    def _detect_nearby_sweep_stop(
        self,
        candles: List[Candle],
        direction: OrderType,
        open_px: float,
        atr: float,
    ) -> Optional[float]:
        """Returns structural stop beyond a nearby confirmed sweep extreme if detected."""
        if len(candles) < 6:
            return None
        try:
            from src.smc.video_primitives import detect_confirmed_sweep, detect_equal_clusters

            tf = self._get_structure_timeframe()
            is_buy = self._is_buy_direction(direction)
            pools = detect_equal_clusters("MANUAL", tf, candles[-25:])
            target_types = ("EQL", "SSL") if is_buy else ("EQH", "BSL")
            for p in reversed([x for x in pools if x.level_type in target_types]):
                sw = detect_confirmed_sweep(candles[-25:], p.price, p.level_type, start_index=p.formation_index + 1)
                if not sw:
                    continue
                buf = 0.05 * max(atr, 1e-9)
                if is_buy and sw.sweep_extreme < open_px and (open_px - sw.sweep_extreme) <= 4.0 * atr:
                    return sw.sweep_extreme - buf
                if not is_buy and sw.sweep_extreme > open_px and (sw.sweep_extreme - open_px) <= 4.0 * atr:
                    return sw.sweep_extreme + buf
        except Exception:
            return None
        return None

    def _suggest_draw_on_liquidity_tp(
        self,
        symbol: str,
        candles: List[Candle],
        direction: OrderType,
        open_px: float,
    ) -> Optional[float]:
        """Uses P9 get_draw_on_liquidity to suggest nearest untapped opposing pool as TP."""
        if len(candles) < 6:
            return None
        try:
            from src.smc.video_primitives import detect_equal_clusters, get_draw_on_liquidity

            tf = self._get_structure_timeframe()
            norm_dir = OrderType.BUY if self._is_buy_direction(direction) else OrderType.SELL
            pools = detect_equal_clusters(symbol, tf, candles[-40:])
            draw = get_draw_on_liquidity(norm_dir, open_px, pools)
            return draw.price if draw else None
        except Exception:
            return None

    def calculate_monetary_risk(
        self,
        symbol: str,
        volume: float,
        stop_distance: float,
        symbol_info: Optional[SymbolInfo] = None,
        account_balance: float = 10000.0
    ) -> Tuple[float, float]:
        """
        Calculates monetary risk ($) and risk percentage (%) for a given stop distance.
        """
        if stop_distance <= 0 or volume <= 0 or account_balance <= 0:
            return 0.0, 0.0

        if symbol_info:
            tick_size = symbol_info.tick_size if symbol_info.tick_size > 0 else symbol_info.point
            tick_val = symbol_info.tick_value if symbol_info.tick_value > 0 else 1.0
            ticks = stop_distance / tick_size
            loss = ticks * tick_val * volume
        else:
            # Fallback estimation for forex 100k contract
            loss = stop_distance * 100000.0 * volume

        pct = (loss / account_balance) * 100.0
        return loss, pct

    def _assess_missing_sl_tp(
        self,
        ticket: int,
        symbol: str,
        order_type: OrderType,
        volume: float,
        open_px: float,
        current_px: float,
        current_sl: float,
        current_tp: float,
        record: ManualPositionRecord,
        candles_m15: List[Candle],
        symbol_info: Optional[SymbolInfo],
        account_info: Optional[AccountInfo],
        atr: float,
        spread: float,
        noise_floor: float,
        min_broker_dist: float,
        balance: float,
        skills_used: List[str],
        is_pending: bool = False,
    ) -> Optional[AdoptionAssessment]:
        """Computes spread-aware SL/TP plan when SL or TP is missing [2C-v3]."""
        is_buy = self._is_buy_direction(order_type)
        norm_dir = OrderType.BUY if is_buy else OrderType.SELL
        hard_max_risk_pct = min(float(self.config.max_risk_pct), 2.0)
        sl_ref_px = (open_px - spread) if is_buy else (open_px + spread)
        g_mode = getattr(self.config, "guardian_mode", None)

        # 1. Missing Stop Loss
        if current_sl <= 0.0 and self.config.auto_sl_enabled:
            skills_used.append("protected_swing_marker")
            ctx = Context(trend="BULL" if is_buy else "BEAR", atr=atr)
            res_prot = protected_swing_marker.evaluate(candles_m15, ctx)

            # Step (a): Structure SL candidate (must sit on protective side of open_px)
            rec_sl_struct: Optional[float] = None
            if is_buy:
                prot_low = res_prot.metadata.get("protected_low") or res_prot.level_prices.get("protected_low")
                sweep_sl = self._detect_nearby_sweep_stop(candles_m15, norm_dir, open_px, atr)
                if sweep_sl is not None and sweep_sl < open_px:
                    rec_sl_struct = sweep_sl - spread
                    skills_used.append("video_sweep_extreme_stop")
                elif prot_low and prot_low < open_px:
                    rec_sl_struct = prot_low - (0.5 * atr + spread)
                else:
                    valid_lows = [c.low for c in candles_m15[-20:] if c.low < open_px]
                    if valid_lows:
                        rec_sl_struct = min(valid_lows) - (0.2 * atr + spread)
            else:
                prot_high = res_prot.metadata.get("protected_high") or res_prot.level_prices.get("protected_high")
                sweep_sl = self._detect_nearby_sweep_stop(candles_m15, norm_dir, open_px, atr)
                if sweep_sl is not None and sweep_sl > open_px:
                    rec_sl_struct = sweep_sl + spread
                    skills_used.append("video_sweep_extreme_stop")
                elif prot_high and prot_high > open_px:
                    rec_sl_struct = prot_high + (0.5 * atr + spread)
                else:
                    valid_highs = [c.high for c in candles_m15[-20:] if c.high > open_px]
                    if valid_highs:
                        rec_sl_struct = max(valid_highs) + (0.2 * atr + spread)

            if symbol_info and rec_sl_struct is not None:
                rec_sl_struct = symbol_info.round_price(rec_sl_struct)

            struct_side_ok = (
                rec_sl_struct is not None
                and ((rec_sl_struct < open_px) if is_buy else (rec_sl_struct > open_px))
            )
            struct_ask_bid_dist = (
                ((sl_ref_px - rec_sl_struct) if is_buy else (rec_sl_struct - sl_ref_px))
                if rec_sl_struct is not None else 0.0
            )
            struct_monetary_dist = abs(open_px - rec_sl_struct) if rec_sl_struct is not None else 0.0
            _, struct_risk_pct = self.calculate_monetary_risk(
                symbol, volume, struct_monetary_dist, symbol_info, balance
            )

            if struct_side_ok and struct_ask_bid_dist >= (noise_floor - 1e-9) and struct_risk_pct <= hard_max_risk_pct:
                chosen_sl = float(rec_sl_struct)
                chosen_dist = struct_monetary_dist
                chosen_risk_pct = struct_risk_pct
            else:
                # Step (b): ATR-based SL (computed against bid for BUY, ask for SELL)
                atr_dist = max(self.config.manual_sl_atr_mult * atr, noise_floor)
                cand_atr_sl = (sl_ref_px - atr_dist) if is_buy else (sl_ref_px + atr_dist)
                if symbol_info:
                    cand_atr_sl = symbol_info.round_price(cand_atr_sl)
                atr_ask_bid_dist = (sl_ref_px - cand_atr_sl) if is_buy else (cand_atr_sl - sl_ref_px)
                atr_monetary_dist = abs(open_px - cand_atr_sl)
                _, atr_risk_pct = self.calculate_monetary_risk(
                    symbol, volume, atr_monetary_dist, symbol_info, balance
                )

                if atr_ask_bid_dist >= (noise_floor - 1e-9) and atr_risk_pct <= hard_max_risk_pct:
                    chosen_sl = cand_atr_sl
                    chosen_dist = atr_monetary_dist
                    chosen_risk_pct = atr_risk_pct
                    skills_used.append("atr_based_stop")
                else:
                    # Step (c): Position is OVERSIZED! Do not place too-tight stop! [2C-v3.3]
                    oversized_sl = (current_px - noise_floor) if is_buy else (current_px + spread + noise_floor)
                    if symbol_info:
                        oversized_sl = symbol_info.round_price(oversized_sl)
                    oversized_dist = abs(open_px - oversized_sl)
                    _, oversized_risk_pct = self.calculate_monetary_risk(
                        symbol, volume, oversized_dist, symbol_info, balance
                    )

                    plan_meta = {
                        "structure_sl": rec_sl_struct,
                        "structure_risk_pct": struct_risk_pct,
                        "atr_sl": cand_atr_sl,
                        "atr_risk_pct": atr_risk_pct,
                        "oversized_sl": oversized_sl,
                        "oversized_risk_pct": oversized_risk_pct,
                        "noise_floor": noise_floor,
                        "max_risk_pct": hard_max_risk_pct,
                        "volume": volume,
                        "open_price": open_px,
                    }

                    if self.config.manual_oversize_policy == "PLACE_AT_NOISE_FLOOR":
                        chosen_sl = oversized_sl
                        chosen_dist = oversized_dist
                        chosen_risk_pct = oversized_risk_pct
                    elif self.config.manual_oversize_policy == "REDUCE_VOLUME" and not is_pending:
                        risk_per_lot, _ = self.calculate_monetary_risk(
                            symbol, 1.0, atr_monetary_dist, symbol_info, balance
                        )
                        max_risk_dollars = balance * (hard_max_risk_pct / 100.0)
                        allowed_vol = (max_risk_dollars / risk_per_lot) if risk_per_lot > 0 else 0.0
                        if symbol_info:
                            allowed_vol = symbol_info.normalize_volume_down(allowed_vol)
                            min_lot = symbol_info.min_lot
                        else:
                            allowed_vol = round(int(allowed_vol / 0.01) * 0.01, 2)
                            min_lot = 0.01
                        reduce_vol = round(volume - allowed_vol, 2)
                        if allowed_vol >= min_lot and reduce_vol >= min_lot:
                            return AdoptionAssessment(
                                ticket=ticket,
                                symbol=symbol,
                                direction=norm_dir,
                                classification=PositionClass.MANUAL,
                                action="REDUCE_VOLUME",
                                close_volume=reduce_vol,
                                recommended_sl=cand_atr_sl,
                                reason=(
                                    f"MANUAL_OVERSIZED: Reducing volume by {reduce_vol:.2f}L "
                                    f"(to {allowed_vol:.2f}L) to satisfy {hard_max_risk_pct:.2f}% risk cap."
                                ),
                                skills_used=skills_used + ["manual_oversized_reduce_volume"],
                                risk_pct=atr_risk_pct,
                                noise_floor=noise_floor,
                                is_oversized=True,
                                is_pending=is_pending,
                                plan=plan_meta,
                            )
                        return AdoptionAssessment(
                            ticket=ticket,
                            symbol=symbol,
                            direction=norm_dir,
                            classification=PositionClass.MANUAL,
                            action="ALERT" if is_pending else "SET_SL",
                            recommended_sl=oversized_sl,
                            reason=(
                                f"MANUAL_OVERSIZED: Position {volume:.2f}L risks {atr_risk_pct:.2f}% "
                                f"(hard cap {hard_max_risk_pct:.2f}%). Cannot reduce below min lot; "
                                f"protective stop placed at noise floor ({noise_floor:.5f})."
                            ),
                            skills_used=skills_used + ["manual_oversized_guard"],
                            risk_pct=atr_risk_pct,
                            noise_floor=noise_floor,
                            is_oversized=True,
                            is_pending=is_pending,
                            plan=plan_meta,
                        )
                    else:
                        return AdoptionAssessment(
                            ticket=ticket,
                            symbol=symbol,
                            direction=norm_dir,
                            classification=PositionClass.MANUAL,
                            action="ALERT" if is_pending else "SET_SL",
                            recommended_sl=oversized_sl,
                            reason=(
                                f"MANUAL_OVERSIZED: Position {volume:.2f}L risks {atr_risk_pct:.2f}% "
                                f"(hard cap {hard_max_risk_pct:.2f}%). Protective stop at noise floor ({noise_floor:.5f})."
                            ),
                            skills_used=skills_used + ["manual_oversized_guard"],
                            risk_pct=atr_risk_pct,
                            noise_floor=noise_floor,
                            is_oversized=True,
                            is_pending=is_pending,
                            plan=plan_meta,
                        )

            # Check for Underwater Condition (open positions only) [2C-v3.5]
            if not is_pending:
                cur_bid = float(symbol_info.bid) if symbol_info and float(symbol_info.bid) > 0 else current_px
                cur_ask = float(symbol_info.ask) if symbol_info and float(symbol_info.ask) > 0 else current_px + spread
                floating_loss_dist = max((open_px - cur_bid) if is_buy else (cur_ask - open_px), 0.0)
                _, floating_loss_pct = self.calculate_monetary_risk(
                    symbol, volume, floating_loss_dist, symbol_info, balance
                )
                market_breached_sl = (cur_bid <= chosen_sl) if is_buy else (cur_ask >= chosen_sl)

                if market_breached_sl:
                    chosen_sl = (cur_bid - max(noise_floor, min_broker_dist)) if is_buy else (cur_ask + max(noise_floor, min_broker_dist))
                    if symbol_info:
                        chosen_sl = symbol_info.round_price(chosen_sl)
                    chosen_dist = abs(open_px - chosen_sl)
                    logger.warning("MANUAL_SL_PASSED ticket=%s symbol=%s applying nearest valid protective level %.8f", ticket, symbol, chosen_sl)
                if floating_loss_pct > hard_max_risk_pct:
                    logger.warning("MANUAL_POSITION_RISK_OVERRIDE ticket=%s risk=%.2f%% cap=%.2f%% applying protection without closing", ticket, floating_loss_pct, hard_max_risk_pct)

            # Calculate Take Profit with post-spread minimum RR [2C-v3.4]
            rec_tp: Optional[float] = None
            planned_tp: Optional[float] = None
            reduced_rr_note = ""
            if self.config.auto_tp_enabled and current_tp <= 0.0:
                skills_used.append("take_profit_calculator")
                draw_tp = self._suggest_draw_on_liquidity_tp(symbol, candles_m15, norm_dir, open_px)
                min_rr = float(self.config.manual_min_rr)
                min_rr_dist = chosen_dist * min_rr + spread

                raw_tp: Optional[float] = None
                if draw_tp is not None:
                    adj_draw_tp = (draw_tp - (0.1 * atr)) if is_buy else (draw_tp + spread + (0.1 * atr))
                    profitable_side = (adj_draw_tp > max(open_px, current_px)) if is_buy else (adj_draw_tp < min(open_px, current_px))
                    broker_ok = abs(adj_draw_tp - current_px) >= min_broker_dist
                    if profitable_side and broker_ok:
                        draw_dist = abs(adj_draw_tp - open_px)
                        raw_tp = adj_draw_tp
                        if draw_dist >= min_rr_dist:
                            skills_used.append("draw_on_liquidity_target")
                        else:
                            skills_used.append("opposing_zone_reduced_rr")
                            red_rr = max((draw_dist - spread) / chosen_dist, 0.0) if chosen_dist > 0 else 0.0
                            reduced_rr_note = f" (opposing zone before min RR; reduced RR={red_rr:.2f})"
                            logger.info(
                                f"[TP_REDUCED_RR] #{ticket} {symbol}: opposing zone at {adj_draw_tp:.5f} "
                                f"gives post-spread RR={red_rr:.2f} < {min_rr:.2f}"
                            )

                if raw_tp is None:
                    raw_tp = (max(open_px + min_rr_dist, current_px + min_broker_dist)) if is_buy else (min(open_px - min_rr_dist, current_px - min_broker_dist))

                if symbol_info:
                    raw_tp = symbol_info.round_price(raw_tp)
                planned_tp = raw_tp
                if g_mode != GuardianMode.SL_ONLY:
                    rec_tp = raw_tp

            rr_basis_tp = rec_tp or planned_tp
            rr_actual = (
                max((abs(rr_basis_tp - open_px) - spread) / chosen_dist, 0.0)
                if rr_basis_tp and chosen_dist > 0 else 0.0
            )

            plan_dict = {
                "chosen_sl": chosen_sl,
                "chosen_tp": planned_tp,
                "stop_distance": chosen_dist,
                "noise_floor": noise_floor,
                "risk_pct": chosen_risk_pct,
                "rr": rr_actual,
                "spread": spread,
                "volume": volume,
                "open_price": open_px,
            }

            return AdoptionAssessment(
                ticket=ticket,
                symbol=symbol,
                direction=norm_dir,
                classification=PositionClass.MANUAL,
                action="SET_SLTP" if rec_tp else "SET_SL",
                recommended_sl=chosen_sl,
                recommended_tp=rec_tp,
                reason=(
                    f"{'Pending order' if is_pending else 'Position'} lacks stop loss. "
                    f"Calculated spread-aware SL at {chosen_sl:.5f} (risk={chosen_risk_pct:.2f}%){reduced_rr_note} [2C-v3]."
                ),
                skills_used=skills_used,
                risk_pct=chosen_risk_pct,
                rr=rr_actual,
                noise_floor=noise_floor,
                is_pending=is_pending,
                plan=plan_dict,
            )

        # 2. Missing Take Profit (when SL already exists)
        if current_sl > 0.0 and current_tp <= 0.0 and self.config.auto_tp_enabled and g_mode != GuardianMode.SL_ONLY:
            skills_used.append("take_profit_calculator")
            initial_sl = record.initial_sl if record.initial_sl > 0 else current_sl
            risk_dist = abs(open_px - initial_sl) if abs(open_px - initial_sl) > 0 else (1.5 * atr)
            min_rr = float(self.config.manual_min_rr)
            min_rr_dist = risk_dist * min_rr + spread
            draw_tp = self._suggest_draw_on_liquidity_tp(symbol, candles_m15, norm_dir, open_px)

            raw_tp = None
            if draw_tp is not None:
                adj_draw_tp = (draw_tp - (0.1 * atr)) if is_buy else (draw_tp + spread + (0.1 * atr))
                profitable_side = (adj_draw_tp > max(open_px, current_px)) if is_buy else (adj_draw_tp < min(open_px, current_px))
                broker_ok = abs(adj_draw_tp - current_px) >= min_broker_dist
                if profitable_side and broker_ok:
                    raw_tp = adj_draw_tp
                    if abs(adj_draw_tp - open_px) >= min_rr_dist:
                        skills_used.append("draw_on_liquidity_target")
                    else:
                        skills_used.append("opposing_zone_reduced_rr")

            if raw_tp is None:
                raw_tp = (max(open_px + min_rr_dist, current_px + min_broker_dist)) if is_buy else (min(open_px - min_rr_dist, current_px - min_broker_dist))

            if symbol_info:
                raw_tp = symbol_info.round_price(raw_tp)

            tp_valid = (raw_tp > current_px) if is_buy else (raw_tp < current_px)
            if tp_valid:
                rr_val = max((abs(raw_tp - open_px) - spread) / risk_dist, 0.0) if risk_dist > 0 else 0.0
                return AdoptionAssessment(
                    ticket=ticket,
                    symbol=symbol,
                    direction=norm_dir,
                    classification=PositionClass.MANUAL,
                    action="SET_TP",
                    recommended_sl=current_sl,
                    recommended_tp=raw_tp,
                    reason=f"{'Pending order' if is_pending else 'Position'} lacks Take Profit. Applied spread-adjusted {min_rr:.1f}R target [2C-v3].",
                    skills_used=skills_used,
                    rr=rr_val,
                    noise_floor=noise_floor,
                    is_pending=is_pending,
                    plan={
                        "chosen_sl": current_sl,
                        "chosen_tp": raw_tp,
                        "stop_distance": risk_dist,
                        "noise_floor": noise_floor,
                        "rr": rr_val,
                        "spread": spread,
                        "volume": volume,
                        "open_price": open_px,
                    },
                )

        return None

    def assess_pending_order(
        self,
        order: Any,
        record: ManualPositionRecord,
        candles_m15: List[Candle],
        symbol_info: Optional[SymbolInfo] = None,
        account_info: Optional[AccountInfo] = None,
    ) -> AdoptionAssessment:
        """Evaluates a pending manual order without SL/TP [2C-v3.6]."""
        ticket = int(order.ticket)
        symbol = order.symbol
        open_px = float(order.open_price)
        current_sl = float(order.stop_loss)
        current_tp = float(order.take_profit)
        pt = symbol_info.point if symbol_info and symbol_info.point > 0 else 0.00001
        atr = self.calculate_atr(candles_m15)
        balance = float(account_info.balance) if account_info and float(account_info.balance) > 0 else 10000.0

        if symbol_info and float(symbol_info.ask) > 0 and float(symbol_info.bid) > 0:
            spread = max(float(symbol_info.ask) - float(symbol_info.bid), 0.0)
        elif symbol_info:
            spread = max(float(symbol_info.spread) * pt, 2.0 * pt)
        else:
            spread = 2.0 * pt

        min_broker_dist = max(int(symbol_info.stops_level), int(symbol_info.freeze_level)) * pt if symbol_info else 0.0
        noise_floor = max(self.config.manual_min_sl_atr * atr, self.config.manual_min_sl_spread_mult * spread, min_broker_dist)
        skills_used: List[str] = []

        if record.is_user_owned():
            return AdoptionAssessment(
                ticket=ticket,
                symbol=symbol,
                direction=OrderType.BUY if self._is_buy_direction(order.order_type) else OrderType.SELL,
                classification=PositionClass.MANUAL,
                action="NONE",
                recommended_sl=current_sl,
                recommended_tp=current_tp,
                reason="Pending order ownership belongs to USER. Guardian will not modify [2B-v3].",
                skills_used=["user_ownership_gate"],
                ownership=Ownership.USER.value,
                is_pending=True,
            )

        res = self._assess_missing_sl_tp(
            ticket=ticket,
            symbol=symbol,
            order_type=order.order_type,
            volume=float(order.volume),
            open_px=open_px,
            current_px=open_px,
            current_sl=current_sl,
            current_tp=current_tp,
            record=record,
            candles_m15=candles_m15,
            symbol_info=symbol_info,
            account_info=account_info,
            atr=atr,
            spread=spread,
            noise_floor=noise_floor,
            min_broker_dist=min_broker_dist,
            balance=balance,
            skills_used=skills_used,
            is_pending=True,
        )
        if res is not None:
            return res

        return AdoptionAssessment(
            ticket=ticket,
            symbol=symbol,
            direction=OrderType.BUY if self._is_buy_direction(order.order_type) else OrderType.SELL,
            classification=PositionClass.MANUAL,
            action="NONE",
            recommended_sl=current_sl,
            recommended_tp=current_tp,
            reason="Pending order already has protective SL/TP.",
            skills_used=skills_used,
            noise_floor=noise_floor,
            is_pending=True,
        )

    def assess(
        self,
        pos: Position,
        record: ManualPositionRecord,
        candles_m15: List[Candle],
        candles_m5: Optional[List[Candle]] = None,
        symbol_info: Optional[SymbolInfo] = None,
        account_info: Optional[AccountInfo] = None,
    ) -> AdoptionAssessment:
        """
        Evaluates a manual position using closed candles only [VIDEO 6, 10, 15] and Addendum 2C-v3.
        Produces structured recommendations for SL placement, TP placement, Break-Even,
        Trailing, Add-ons, or Strategy-Based Closure.
        Noise floor is the maximum of an ATR fraction, spread multiple, and broker stop/freeze distance.
        """
        ticket = int(pos.ticket)
        symbol = pos.symbol
        is_buy = pos.order_type == OrderType.BUY
        current_px = float(pos.current_price)
        open_px = float(pos.open_price)
        current_sl = float(pos.stop_loss)
        current_tp = float(pos.take_profit)
        pt = symbol_info.point if symbol_info and symbol_info.point > 0 else 0.00001
        atr = self.calculate_atr(candles_m15)
        balance = float(account_info.balance) if account_info and float(account_info.balance) > 0 else 10000.0

        # Calculate spread
        if symbol_info and float(symbol_info.ask) > 0 and float(symbol_info.bid) > 0:
            spread = max(float(symbol_info.ask) - float(symbol_info.bid), 0.0)
        elif symbol_info:
            spread = max(float(symbol_info.spread) * pt, 2.0 * pt)
        else:
            spread = 2.0 * pt

        # 2C-v3.2: Noise floor calculation respecting stops_level and freeze_level
        min_broker_dist = max(int(symbol_info.stops_level), int(symbol_info.freeze_level)) * pt if symbol_info else 0.0
        noise_floor = max(
            self.config.manual_min_sl_atr * atr,
            self.config.manual_min_sl_spread_mult * spread,
            min_broker_dist,
        )

        buffer = max(self.config.break_even_buffer_points * pt, 1.5 * pt)
        skills_used: List[str] = []

        # ---------------------------------------------------------------------
        # 0. Check for Permanent User Ownership / Lockout [2B-v3]
        # ---------------------------------------------------------------------
        if record.is_user_owned():
            return AdoptionAssessment(
                ticket=ticket,
                symbol=symbol,
                direction=pos.order_type,
                classification=PositionClass.MANUAL,
                action="NONE",
                recommended_sl=current_sl,
                recommended_tp=current_tp,
                reason="Position ownership belongs to USER. Guardian will not modify [2B-v3].",
                skills_used=["user_ownership_gate"],
                ownership=Ownership.USER.value
            )

        # ---------------------------------------------------------------------
        # 1 & 2. Check Missing SL / Missing TP [SAFETY / 2C-v3]
        # ---------------------------------------------------------------------
        missing_res = self._assess_missing_sl_tp(
            ticket=ticket,
            symbol=symbol,
            order_type=pos.order_type,
            volume=float(pos.volume),
            open_px=open_px,
            current_px=current_px,
            current_sl=current_sl,
            current_tp=current_tp,
            record=record,
            candles_m15=candles_m15,
            symbol_info=symbol_info,
            account_info=account_info,
            atr=atr,
            spread=spread,
            noise_floor=noise_floor,
            min_broker_dist=min_broker_dist,
            balance=balance,
            skills_used=skills_used,
            is_pending=False,
        )
        if missing_res is not None:
            return missing_res

        # ---------------------------------------------------------------------
        # 3. Compute Current R for Ongoing Management
        # ---------------------------------------------------------------------
        initial_sl = record.initial_sl if record.initial_sl > 0 else current_sl
        risk_dist = abs(open_px - initial_sl) if abs(open_px - initial_sl) > 0 else (1.5 * atr)
        cur_profit_dist = (current_px - open_px) if is_buy else (open_px - current_px)
        cur_r = cur_profit_dist / risk_dist if risk_dist > 0 else 0.0

        # Check risk cap on existing SL when position volume/entry changed (e.g. netting add) [2C-v3.7]
        hard_max_risk_pct = min(float(self.config.max_risk_pct), 2.0)
        if current_sl > 0.0:
            cur_sl_dist = abs(open_px - current_sl)
            _, cur_risk_pct = self.calculate_monetary_risk(
                symbol, float(pos.volume), cur_sl_dist, symbol_info, balance
            )
            if cur_risk_pct > hard_max_risk_pct:
                return AdoptionAssessment(
                    ticket=ticket,
                    symbol=symbol,
                    direction=pos.order_type,
                    classification=PositionClass.MANUAL,
                    action="ALERT",
                    recommended_sl=current_sl,
                    recommended_tp=current_tp,
                    reason=(
                        f"MANUAL_OVERSIZED: Position {pos.volume:.2f}L at entry {open_px:.5f} risks "
                        f"{cur_risk_pct:.2f}% > {hard_max_risk_pct:.2f}% cap [2C-v3.7]."
                    ),
                    skills_used=skills_used + ["position_change_risk_check"],
                    risk_pct=cur_risk_pct,
                    risk_r_current=cur_r,
                    noise_floor=noise_floor,
                    is_oversized=True,
                    plan={
                        "chosen_sl": current_sl,
                        "chosen_tp": current_tp,
                        "stop_distance": cur_sl_dist,
                        "risk_pct": cur_risk_pct,
                        "volume": float(pos.volume),
                        "open_price": open_px,
                    },
                )

        # ---------------------------------------------------------------------
        # 4. Strategy Exit / Invalidation Check (Hold-to-TP/SL unless explicitly enabled) [2D-v3]
        # ---------------------------------------------------------------------
        if self.config.auto_exit_enabled and self.config.manual_close_if_unfavorable and len(candles_m15) >= 10:
            skills_used.append("trend_by_structure")
            ctx_trend = Context(atr=atr)
            trend_res = trend_by_structure.evaluate(candles_m15, ctx_trend)
            trend_val = str(trend_res.metadata.get("trend") or ("BULLISH" if trend_res.status == "PASS" else "BEARISH")).upper()

            reversal_detected = False
            reversal_detail = ""
            if is_buy and "BEAR" in trend_val:
                recent_lows = [c.low for c in candles_m15[-5:-1]]
                if recent_lows and candles_m15[-1].close < min(recent_lows):
                    reversal_detected = True
                    reversal_detail = "Confirmed BEARISH structure breakdown below recent pivot"
            elif not is_buy and "BULL" in trend_val:
                recent_highs = [c.high for c in candles_m15[-5:-1]]
                if recent_highs and candles_m15[-1].close > max(recent_highs):
                    reversal_detected = True
                    reversal_detail = "Confirmed BULLISH structure breakout above recent pivot"

            if reversal_detected:
                return AdoptionAssessment(
                    ticket=ticket,
                    symbol=symbol,
                    direction=pos.order_type,
                    classification=PositionClass.MANUAL,
                    action="CLOSE",
                    close_volume=pos.volume,
                    reason=f"Strategy exit triggered: {reversal_detail} [Requirement 8].",
                    skills_used=skills_used,
                    risk_r_current=cur_r,
                    noise_floor=noise_floor
                )

        # ---------------------------------------------------------------------
        # 5. Break-Even Evaluation [VIDEO 12]
        # ---------------------------------------------------------------------
        if self.config.break_even_enabled and cur_r >= self.config.break_even_activation_r and not record.break_even_applied:
            skills_used.append("stop_management_policy")
            be_sl = (open_px + buffer) if is_buy else (open_px - buffer)
            if symbol_info:
                be_sl = symbol_info.round_price(be_sl)

            is_tightening = (be_sl > current_sl) if is_buy else (be_sl < current_sl)
            if is_tightening:
                return AdoptionAssessment(
                    ticket=ticket,
                    symbol=symbol,
                    direction=pos.order_type,
                    classification=PositionClass.MANUAL,
                    action="BREAK_EVEN",
                    recommended_sl=be_sl,
                    reason=f"Position reached +{cur_r:.2f}R. Moving SL to cost-covering Break-Even [VIDEO 12].",
                    skills_used=skills_used,
                    risk_r_current=cur_r,
                    noise_floor=noise_floor
                )

        # ---------------------------------------------------------------------
        # 6. Trailing Stop Evaluation [VIDEO 12, VIDEO 15, 2D-v3]
        # ---------------------------------------------------------------------
        if self.config.trailing_stop_enabled and cur_r >= self.config.trailing_stop_activation_r:
            skills_used.extend(["swing_hierarchy", "structure_momentum_monitor"])
            recent_candles = candles_m5 if candles_m5 and len(candles_m5) >= 10 else candles_m15
            ctx_trail = Context(trend="BULL" if is_buy else "BEAR", atr=atr)
            res_mom = structure_momentum_monitor.evaluate(recent_candles, ctx_trail)

            trail_sl = current_sl

            if self.config.trailing_method == "ATR":
                atr_dist = max(self.config.trailing_atr_multiplier * atr, noise_floor)
                candidate_trail = (current_px - atr_dist) if is_buy else (current_px + atr_dist)
                if (is_buy and candidate_trail > current_sl and candidate_trail < current_px) or \
                   (not is_buy and candidate_trail < current_sl and candidate_trail > current_px):
                    trail_sl = candidate_trail
            elif self.config.trailing_method == "FIXED":
                fixed_dist = max(self.config.trailing_fixed_points * pt, noise_floor)
                candidate_trail = (current_px - fixed_dist) if is_buy else (current_px + fixed_dist)
                if (is_buy and candidate_trail > current_sl and candidate_trail < current_px) or \
                   (not is_buy and candidate_trail < current_sl and candidate_trail > current_px):
                    trail_sl = candidate_trail
            else:
                # Structure-based trailing behind confirmed pivots
                if is_buy:
                    lows = [c.low for c in recent_candles[-6:-1]]
                    candidate_pivot = min(lows) if lows else (current_px - 1.0 * atr)
                    candidate_trail = candidate_pivot - (0.2 * atr + spread)
                    if candidate_trail > current_sl and candidate_trail < current_px:
                        trail_sl = candidate_trail
                else:
                    highs = [c.high for c in recent_candles[-6:-1]]
                    candidate_pivot = max(highs) if highs else (current_px + 1.0 * atr)
                    candidate_trail = candidate_pivot + (0.2 * atr + spread)
                    if candidate_trail < current_sl and candidate_trail > current_px:
                        trail_sl = candidate_trail

            if symbol_info:
                trail_sl = symbol_info.round_price(trail_sl)

            is_valid_trail = (trail_sl > current_sl) if is_buy else (trail_sl < current_sl)
            if is_valid_trail and abs(trail_sl - current_sl) >= (5.0 * pt):
                warning_text = ""
                if res_mom.metadata.get("exhaustion_warning"):
                    warning_text = " (Momentum exhaustion detected [VIDEO 15])"

                return AdoptionAssessment(
                    ticket=ticket,
                    symbol=symbol,
                    direction=pos.order_type,
                    classification=PositionClass.MANUAL,
                    action="TRAIL_SL",
                    recommended_sl=trail_sl,
                    reason=f"Advancing trailing stop ({self.config.trailing_method}) to {trail_sl:.5f} at +{cur_r:.2f}R{warning_text}.",
                    skills_used=skills_used,
                    risk_r_current=cur_r,
                    noise_floor=noise_floor
                )

        # ---------------------------------------------------------------------
        # 7. Add-On (Pyramid) Opportunity Check [FULL Mode Only, Winners Only]
        # ---------------------------------------------------------------------
        if (
            record.assigned_mode == ManagementMode.FULL.value
            and record.add_ons_count < self.config.max_addons_per_position
            and cur_r >= self.config.min_addon_rr_in_profit
            and record.break_even_applied
        ):
            skills_used.append("trend_by_structure")
            ctx_trend = Context(atr=atr)
            trend_res = trend_by_structure.evaluate(candles_m15, ctx_trend)
            trend_val = trend_res.metadata.get("trend") or ("BULLISH" if trend_res.status == "PASS" else "BEARISH")
            bullish_ok = is_buy and "BULL" in str(trend_val).upper()
            bearish_ok = not is_buy and "BEAR" in str(trend_val).upper()

            if bullish_ok or bearish_ok:
                skills_used.append("five_check_model")
                addon_vol = round(float(pos.volume) * 0.5, 2)
                if symbol_info:
                    addon_vol = symbol_info.normalize_volume_down(addon_vol)

                if addon_vol >= (symbol_info.min_lot if symbol_info else 0.01):
                    return AdoptionAssessment(
                        ticket=ticket,
                        symbol=symbol,
                        direction=pos.order_type,
                        classification=PositionClass.MANUAL,
                        action="ADD_ON",
                        add_on_volume=addon_vol,
                        reason=f"Confirmed structural continuation trend while original trade at +{cur_r:.2f}R with BE secured [SAFETY].",
                        skills_used=skills_used,
                        risk_r_current=cur_r,
                        noise_floor=noise_floor
                    )

        # ---------------------------------------------------------------------
        # 8. Default: Monitor & Maintain
        # ---------------------------------------------------------------------
        return AdoptionAssessment(
            ticket=ticket,
            symbol=symbol,
            direction=pos.order_type,
            classification=PositionClass.MANUAL,
            action="NONE",
            reason=f"Position healthy at +{cur_r:.2f}R. No structural stop amendment required.",
            skills_used=skills_used,
            risk_r_current=cur_r,
            noise_floor=noise_floor
        )
