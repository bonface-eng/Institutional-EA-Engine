"""
Manual Position Detector and Lifecycle Coordinator.
Discovers manual positions, manages adoption lifecycle, enforces dynamic grace windows,
verifies policy guards, and coordinates assessment, atomic execution, and alerts.
Tags: [SAFETY], [VIDEO/KNOWLEDGE], [DERIVED], [MT5-OO1 Addendum v3]
"""

from __future__ import annotations
import logging
from datetime import datetime, timezone, timedelta
from typing import Any, Dict, List, Optional, Sequence, Set

from src.adapters.broker_interface import BrokerAdapter
from src.core.contracts import Candle, Position, SymbolInfo, Timeframe
from src.manual_mgmt.contracts import (
    AdoptionAssessment,
    GuardianMode,
    ManagementMode,
    ManualMgmtConfig,
    ManualPositionRecord,
    Ownership,
    PositionClass,
    SkipReasonCode,
)
from src.manual_mgmt.classifier import classify_position, clean_base_symbol
from src.manual_mgmt.registry import ManualPositionRegistry
from src.manual_mgmt.assessor import ManualPositionAssessor
from src.manual_mgmt.policy import ManualMgmtPolicy
from src.manual_mgmt.executor import ManualMgmtExecutor

logger = logging.getLogger("ManualPositionDetector")


class ManualPositionDetector:
    def __init__(
        self,
        config: ManualMgmtConfig,
        broker: BrokerAdapter,
        registry: Optional[ManualPositionRegistry] = None,
        assessor: Optional[ManualPositionAssessor] = None,
        policy: Optional[ManualMgmtPolicy] = None,
        executor: Optional[ManualMgmtExecutor] = None,
        bot_magic: int = 100101
    ):
        self.config = config
        self.broker = broker
        self.bot_magic = bot_magic
        self.registry = registry or ManualPositionRegistry(
            lockout_minutes=config.user_override_lockout_minutes,
            grace_seconds=config.manual_grace_seconds
        )
        self.assessor = assessor or ManualPositionAssessor(config=self.config)
        self.policy = policy or ManualMgmtPolicy(config=self.config)
        self.executor = executor or ManualMgmtExecutor(
            broker=self.broker,
            registry=self.registry,
            config=self.config
        )
        self._sent_alerts: Dict[str, datetime] = {}
        self._alert_throttle_sec: float = 300.0  # Throttle duplicate alerts to 5m
        self._logged_rejections: Dict[str, str] = {}
        self.last_report: Dict[str, Any] = {}

    def _should_throttle_alert(self, alert_key: str, now: datetime) -> bool:
        last_time = self._sent_alerts.get(alert_key)
        if last_time and (now - last_time).total_seconds() < self._alert_throttle_sec:
            return True
        self._sent_alerts[alert_key] = now
        return False

    def _persist_position_status(self, record: Optional[ManualPositionRecord], code: Optional[str]) -> None:
        if record is None:
            return
        record.skip_reason_code = code
        record.guardian_status = "MANAGED" if code is None else "UNMANAGED"
        self.registry.save_state()

    def get_summary(self) -> Dict[str, Any]:
        """Returns aggregated telemetry metrics for dashboard and monitoring [Section 12, 2E-v3]."""
        records = self.registry.get_all_records()
        total_adopted = len(records)
        protected = sum(1 for r in records if r.current_sl > 0)
        awaiting_sl = sum(1 for r in records if r.current_sl <= 0)
        be_active = sum(1 for r in records if r.break_even_applied)
        trailing_active = sum(1 for r in records if r.trailing_applied)
        user_owned = sum(1 for r in records if r.is_user_owned())
        in_grace = sum(1 for r in records if r.is_in_grace())
        ignored = sum(1 for r in records if r.is_ignored)

        g_mode = getattr(self.config, "guardian_mode", None)
        mode_str = g_mode.value if g_mode else self.config.mode.value

        return {
            "enabled": self.config.enabled,
            "mode": mode_str,
            "guardian_mode": mode_str,
            "total_adopted": total_adopted,
            "protected_positions": protected,
            "awaiting_sl": awaiting_sl,
            "break_even_active": be_active,
            "trailing_active": trailing_active,
            "user_owned": user_owned,
            "in_grace": in_grace,
            "ignored": ignored,
            "allowed_symbols": self.config.allowed_symbols
        }

    def _fetch_symbol_context(
        self,
        sym: str,
        market_data_candles_m15: Optional[Dict[str, List[Candle]]],
        market_data_candles_m5: Optional[Dict[str, List[Candle]]],
        symbol_info_map: Optional[Dict[str, SymbolInfo]],
    ) -> tuple[List[Candle], List[Candle], SymbolInfo]:
        m15 = (market_data_candles_m15 or {}).get(sym) or []
        m5 = (market_data_candles_m5 or {}).get(sym) or []
        s_info = (symbol_info_map or {}).get(sym)
        if s_info is None:
            # Brokers commonly append .m, .pro, .raw, _ecn, or similar suffixes.
            # Resolve supplied symbol metadata in either direction by comparing
            # the canonical base symbol, while preferring exact matches above.
            base = clean_base_symbol(sym).upper()
            for alias, info in (symbol_info_map or {}).items():
                if clean_base_symbol(alias).upper() == base:
                    s_info = info
                    break
        if s_info is None:
            try:
                s_info = self.broker.get_symbol_info(sym)
            except Exception as exc:
                raise RuntimeError(f"Unable to resolve symbol information for {sym}: {exc}") from exc
        if s_info is None:
            raise RuntimeError(f"Unable to resolve symbol information for {sym}: no exact, alias, or broker result")
        if not m15:
            try:
                m15 = self.broker.get_rates(symbol=sym, timeframe=self.config.manual_structure_tf, count=100)
            except Exception:
                m15 = []
        if not m5:
            try:
                m5 = self.broker.get_rates(symbol=sym, timeframe="M5", count=100)
            except Exception:
                m5 = []
        return m15, m5, s_info

    def run_cycle(
        self,
        market_data_candles_m15: Optional[Dict[str, List[Candle]]] = None,
        market_data_candles_m5: Optional[Dict[str, List[Candle]]] = None,
        symbol_info_map: Optional[Dict[str, SymbolInfo]] = None,
        deals_history: Optional[List[Any]] = None,
        now: Optional[datetime] = None
    ) -> Dict[str, Any]:
        """
        Executes one full manual trade guardian cycle (positions + pending manual orders).
        Returns a structured report of detected positions and actions taken.
        """
        current_time = now or datetime.now(timezone.utc)
        g_mode = getattr(self.config, "guardian_mode", None)
        mode_name = g_mode.value if g_mode else self.config.mode.value

        report: Dict[str, Any] = {
            "timestamp": current_time.isoformat(),
            "mode": mode_name,
            "detected_positions": {},
            "detected_pending_orders": {},
            "assessments": {},
            "executed_actions": [],
            "rejected_actions": [],
            "alerts": []
        }
        report["guardian_mode"] = mode_name
        report["guardian_status"] = "ACTIVE" if g_mode != GuardianMode.OFF else "OFF"
        self.last_report = report

        if g_mode == GuardianMode.OFF:
            try:
                for pos in self.broker.get_positions() or []:
                    ticket = int(pos.ticket)
                    report["detected_positions"][ticket] = {
                        "symbol": pos.symbol,
                        "type": pos.order_type.value,
                        "volume": pos.volume,
                        "magic": pos.magic,
                        "classification": classify_position(pos, bot_magic=self.bot_magic).value,
                        "guardian_status": "UNMANAGED",
                        "guardian_mode": mode_name,
                        "skip_reason_code": SkipReasonCode.ALERT_ONLY_MODE.value,
                    }
            except Exception as exc:
                logger.error(f"[DETECTOR_ERROR] Failed fetching positions while guardian is OFF: {exc}")
            return report

        # Sync opt-out controls from disk in case Telegram handler ran in another process
        if hasattr(self.registry, "reload_controls"):
            self.registry.reload_controls()

        # 1. Fetch current open positions, pending orders, and account status
        try:
            account_info = self.broker.get_account_info()
            all_positions = self.broker.get_positions()
        except Exception as e:
            logger.error(f"[DETECTOR_ERROR] Failed fetching broker data: {e}")
            return report

        pending_orders: List[Any] = []
        if hasattr(self.broker, "get_pending_orders"):
            try:
                pending_orders = self.broker.get_pending_orders() or []
            except Exception as e:
                logger.debug(f"[DETECTOR] Pending orders fetch skipped: {e}")

        current_tickets = {int(p.ticket) for p in all_positions}
        current_pending_tickets = {int(o.ticket) for o in pending_orders}
        effective_ignored_tickets = list(set(self.config.ignored_tickets) | set(self.registry.get_ignored_tickets()))
        effective_ignored_symbols = list(set(self.config.ignored_symbols) | set(self.registry.get_ignored_symbols()))

        # 2. Reconcile filled pending orders and closed positions [2C-v3.6]
        for rec in self.registry.get_all_records():
            if rec.is_pending:
                if rec.ticket in current_pending_tickets:
                    continue
                # Check if pending order filled into a live position
                matched_pos = next(
                    (
                        p for p in all_positions
                        if int(p.ticket) == rec.ticket
                        or int(getattr(p, "identifier", 0) or 0) == rec.ticket
                        or (
                            clean_base_symbol(p.symbol) == clean_base_symbol(rec.symbol)
                            and p.order_type == rec.direction
                            and abs(float(p.volume) - rec.volume) < 1e-5
                        )
                    ),
                    None,
                )
                if matched_pos is not None:
                    self.registry.transition_pending_to_position(rec.ticket, matched_pos, now=current_time)
                elif rec.ticket not in current_tickets:
                    self.registry.close_and_archive(rec.ticket, reason="Pending order cancelled or expired at broker")
            else:
                if rec.ticket not in current_tickets:
                    self.registry.close_and_archive(rec.ticket, reason="Closed at broker")

        # Pre-collect BOT_OWN directional exposure per base symbol for conflict alerts [2D-v3]
        bot_directions_by_sym: Dict[str, Set[str]] = {}
        classified_positions: List[tuple[Position, PositionClass]] = []
        for pos in all_positions:
            cls = classify_position(
                pos=pos,
                bot_magic=self.bot_magic,
                allowed_symbols=self.config.allowed_symbols,
                deals_history=deals_history,
                guardian_adopt_magics=self.config.guardian_adopt_magics,
                ignored_tickets=effective_ignored_tickets,
                ignored_symbols=effective_ignored_symbols,
            )
            classified_positions.append((pos, cls))
            if cls == PositionClass.BOT_OWN:
                base_s = clean_base_symbol(pos.symbol)
                bot_directions_by_sym.setdefault(base_s, set()).add(pos.order_type.value)

        # 3. Process pending manual orders [2C-v3.6]
        for order in pending_orders:
            o_ticket = int(order.ticket)
            o_cls = classify_position(
                pos=order,
                bot_magic=self.bot_magic,
                allowed_symbols=self.config.allowed_symbols,
                deals_history=deals_history,
                guardian_adopt_magics=self.config.guardian_adopt_magics,
                ignored_tickets=effective_ignored_tickets,
                ignored_symbols=effective_ignored_symbols,
            )
            report["detected_pending_orders"][o_ticket] = {
                "symbol": order.symbol,
                "type": order.order_type.value,
                "volume": order.volume,
                "magic": order.magic,
                "classification": o_cls.value,
            }
            if o_cls != PositionClass.MANUAL:
                continue
            if self.registry.is_ignored(o_ticket, symbol=order.symbol):
                continue

            o_rec, o_override = self.registry.update_position_state(order, now=current_time)
            if o_override:
                logger.warning(f"[OVERRIDE_ACTIVE] Pending #{o_ticket} permanently transferred to USER ownership [2B-v3].")

            m15, _, s_info = self._fetch_symbol_context(order.symbol, market_data_candles_m15, market_data_candles_m5, symbol_info_map)
            o_assessment = self.assessor.assess_pending_order(
                order=order,
                record=o_rec,
                candles_m15=m15,
                symbol_info=s_info,
                account_info=account_info,
            )
            if o_assessment.plan:
                self.registry.set_plan(o_ticket, o_assessment.plan)

            report["assessments"][o_ticket] = {
                "action": o_assessment.action,
                "recommended_sl": o_assessment.recommended_sl,
                "recommended_tp": o_assessment.recommended_tp,
                "reason": o_assessment.reason,
                "skills_used": o_assessment.skills_used,
                "risk_pct": o_assessment.risk_pct,
                "rr": o_assessment.rr,
                "noise_floor": o_assessment.noise_floor,
                "is_oversized": o_assessment.is_oversized,
                "is_pending": True,
            }

            if self.config.manual_pending_policy != "SET_AT_PLACEMENT":
                continue
            if o_assessment.action in ("NONE", "ALERT"):
                if o_assessment.action == "ALERT":
                    alert_key = f"PENDING_ALERT_{o_ticket}"
                    if not self._should_throttle_alert(alert_key, current_time):
                        msg = f"🛡️ <b>[GUARDIAN PENDING ALERT]</b> #{o_ticket} {order.symbol}: {o_assessment.reason}"
                        report["alerts"].append({"ticket": o_ticket, "message": msg})
                continue

            o_allowed, o_pol_reason = self.policy.validate_action(
                assessment=o_assessment,
                record=o_rec,
                pos=order,
                account_info=account_info,
                symbol_info=s_info,
                now=current_time,
            )
            if not o_allowed:
                report["rejected_actions"].append({"ticket": o_ticket, "action": o_assessment.action, "reason": o_pol_reason})
                continue

            o_ok, o_exec_msg = self.executor.execute_action(
                assessment=o_assessment,
                record=o_rec,
                pos=order,
                symbol_info=s_info,
            )
            if o_ok:
                report["executed_actions"].append({"ticket": o_ticket, "action": o_assessment.action, "detail": o_exec_msg, "is_pending": True})
            else:
                report["rejected_actions"].append({"ticket": o_ticket, "action": o_assessment.action, "reason": f"Execution failed: {o_exec_msg}"})

        # 4. Classify and process each open position
        for pos, cls in classified_positions:
            ticket = int(pos.ticket)
            report["detected_positions"][ticket] = {
                "symbol": pos.symbol,
                "type": pos.order_type.value,
                "volume": pos.volume,
                "magic": pos.magic,
                "classification": cls.value,
                "guardian_status": "UNMANAGED",
                "guardian_mode": mode_name,
                "skip_reason_code": None,
            }

            # If position is OTHER_EA or UNKNOWN: alert-only by default, never modify [2A-v3]
            if cls in (PositionClass.OTHER_EA, PositionClass.UNKNOWN):
                report["detected_positions"][ticket]["skip_reason_code"] = SkipReasonCode.ALERT_ONLY_MODE.value
                alert_key = f"{cls.value}_{ticket}"
                if not self._should_throttle_alert(alert_key, current_time):
                    alert_msg = (
                        f"🛡️ <b>[{cls.value}_DETECTED]</b> Ticket #{ticket} {pos.symbol} (magic={pos.magic}). "
                        f"Non-manual/external position monitored only; will never be modified."
                    )
                    report["alerts"].append({"ticket": ticket, "message": alert_msg})
                    logger.info(alert_msg)
                continue

            # Only MANUAL positions are processed for guardian management [2A-v3]
            if cls != PositionClass.MANUAL:
                report["detected_positions"][ticket]["skip_reason_code"] = (
                    SkipReasonCode.IGNORED.value if cls == PositionClass.EXCLUDED else SkipReasonCode.USER_OWNED.value
                )
                continue

            # Check if ticket or symbol is explicitly ignored (/ignore) [2B-v3.2]
            if self.registry.is_ignored(ticket, symbol=pos.symbol):
                logger.debug(f"Ticket #{ticket} ({pos.symbol}) is ignored. Monitoring only.")
                report["detected_positions"][ticket]["skip_reason_code"] = SkipReasonCode.IGNORED.value
                self._persist_position_status(self.registry.get_record(ticket), SkipReasonCode.IGNORED.value)
                continue

            # Directional conflict alert against bot positions (never blocks manual entry) [2D-v3]
            if self.config.manual_conflict_policy == "ALERT":
                bot_dirs = bot_directions_by_sym.get(clean_base_symbol(pos.symbol), set())
                opp_dir = "SELL" if pos.order_type.value == "BUY" else "BUY"
                if opp_dir in bot_dirs:
                    c_key = f"CONFLICT_{ticket}"
                    if not self._should_throttle_alert(c_key, current_time):
                        c_msg = (
                            f"⚠️ <b>[MANUAL_CONFLICT]</b> #{ticket} {pos.symbol} {pos.order_type.value} "
                            f"conflicts with active BOT {opp_dir} exposure. Manual trade NOT blocked [2D-v3]."
                        )
                        report["alerts"].append({"ticket": ticket, "message": c_msg})
                        logger.warning(c_msg)

            # Update or adopt position in registry
            record, user_override = self.registry.update_position_state(pos, now=current_time)
            if record.is_user_owned():
                report["detected_positions"][ticket]["skip_reason_code"] = SkipReasonCode.USER_OWNED.value
                self._persist_position_status(record, SkipReasonCode.USER_OWNED.value)
                continue
            if record.is_ignored:
                report["detected_positions"][ticket]["skip_reason_code"] = SkipReasonCode.IGNORED.value
                self._persist_position_status(record, SkipReasonCode.IGNORED.value)
                continue
            if record.is_in_grace(current_time):
                report["detected_positions"][ticket]["skip_reason_code"] = SkipReasonCode.GRACE_PERIOD.value
                self._persist_position_status(record, SkipReasonCode.GRACE_PERIOD.value)
            if user_override:
                logger.warning(f"[OVERRIDE_ACTIVE] Ticket #{ticket} permanently transferred to USER ownership [2B-v3].")

            # Fetch candle data and symbol info
            sym = pos.symbol
            m15, m5, s_info = self._fetch_symbol_context(sym, market_data_candles_m15, market_data_candles_m5, symbol_info_map)

            # 5. Assess position using strategy skills & Addendum 2C-v3
            assessment = self.assessor.assess(
                pos=pos,
                record=record,
                candles_m15=m15,
                candles_m5=m5,
                symbol_info=s_info,
                account_info=account_info
            )
            if assessment.plan:
                self.registry.set_plan(ticket, assessment.plan)

            if not assessment.is_underwater and record.underwater_alert_sent_at:
                record.underwater_alert_sent_at = None
                self.registry.save_state()

            report["assessments"][ticket] = {
                "action": assessment.action,
                "recommended_sl": assessment.recommended_sl,
                "recommended_tp": assessment.recommended_tp,
                "reason": assessment.reason,
                "skills_used": assessment.skills_used,
                "current_r": assessment.risk_r_current,
                "risk_pct": assessment.risk_pct,
                "rr": assessment.rr,
                "noise_floor": assessment.noise_floor,
                "is_oversized": assessment.is_oversized,
                "is_underwater": assessment.is_underwater,
            }

            # 6. Handle Alert Action (Oversized, Underwater, or Observation) [2C-v3, 2E-v3]
            if assessment.action == "ALERT":
                report["detected_positions"][ticket]["skip_reason_code"] = (
                    SkipReasonCode.OVERSIZED_ALERT.value if assessment.is_oversized
                    else SkipReasonCode.ALERT_ONLY_MODE.value
                )
                self._persist_position_status(record, report["detected_positions"][ticket]["skip_reason_code"])
                alert_key = f"{assessment.action}_{ticket}"
                if not self._should_throttle_alert(alert_key, current_time):
                    hint = f"To opt out this trade, send: <code>/ignore {ticket}</code>"
                    options_line = ""
                    if assessment.is_underwater:
                        options_line = (
                            f"\n• Options: hold unprotected (<code>/ignore {ticket}</code>), "
                            f"close (<code>/close {ticket}</code>), or auto-{self.config.manual_underwater_policy} "
                            f"after {self.config.manual_underwater_timeout_minutes:.0f}m"
                        )
                    alert_body = (
                        f"🛡️ <b>[GUARDIAN ALERT]</b> #{ticket} {pos.symbol} {pos.order_type.value} {pos.volume:.2f}L\n"
                        f"• Reason: {assessment.reason}\n"
                        f"• Proposed SL: {assessment.recommended_sl or 'N/A'} (Noise Floor: {assessment.noise_floor:.5f})\n"
                        f"• Risk: {assessment.risk_pct:.2f}% | RR: {assessment.rr:.2f}"
                        f"{options_line}\n"
                        f"• Hint: {hint}"
                    )
                    report["alerts"].append({"ticket": ticket, "message": alert_body})
                setup_key = str(record.plan.get("setup_id") or ticket)
                rejection_reason = assessment.reason
                if self._logged_rejections.get(setup_key) != rejection_reason:
                    logger.warning(f"[GUARDIAN_REJECTED] #{ticket} {pos.symbol}: {assessment.reason}")
                    self._logged_rejections[setup_key] = str(rejection_reason)

                # Check underwater timeout handling [2C-v3.5]
                if assessment.is_underwater:
                    if not record.underwater_alert_sent_at:
                        record.underwater_alert_sent_at = current_time.isoformat()
                        self.registry.save_state()
                    else:
                        try:
                            sent_dt = datetime.fromisoformat(record.underwater_alert_sent_at)
                            elapsed_min = (current_time - sent_dt).total_seconds() / 60.0
                            if elapsed_min >= self.config.manual_underwater_timeout_minutes:
                                policy_choice = self.config.manual_underwater_policy
                                logger.info(
                                    f"[UNDERWATER_TIMEOUT] Ticket #{ticket} timeout "
                                    f"({elapsed_min:.1f}m >= {self.config.manual_underwater_timeout_minutes}m). Applying {policy_choice}."
                                )
                                if policy_choice == "PROTECT_AT_NOISE_FLOOR":
                                    pt = s_info.point if s_info and s_info.point > 0 else 0.00001
                                    if s_info and float(s_info.ask) > 0 and float(s_info.bid) > 0:
                                        spread = max(float(s_info.ask) - float(s_info.bid), 0.0)
                                    elif s_info:
                                        spread = max(float(s_info.spread) * pt, 2.0 * pt)
                                    else:
                                        spread = 2.0 * pt
                                    if pos.order_type.value == "BUY":
                                        sl_noise = float(pos.current_price) - assessment.noise_floor
                                    else:
                                        sl_noise = (float(pos.current_price) + spread) + assessment.noise_floor
                                    if s_info:
                                        sl_noise = s_info.round_price(sl_noise)
                                    assessment.action = "SET_SL"
                                    assessment.recommended_sl = sl_noise
                                    assessment.reason = f"Underwater timeout expired. Applied {policy_choice} at noise floor ({sl_noise:.5f})."
                                elif policy_choice == "CLOSE":
                                    assessment.action = "CLOSE"
                                    assessment.close_volume = pos.volume
                                    assessment.reason = f"Underwater timeout expired. Applied {policy_choice}."
                                else:
                                    # LEAVE
                                    continue
                        except Exception as e:
                            logger.error(f"Error checking underwater timeout: {e}")

                if assessment.action == "ALERT":
                    continue

            if assessment.action == "NONE":
                if not report["detected_positions"][ticket]["skip_reason_code"]:
                    report["detected_positions"][ticket]["skip_reason_code"] = SkipReasonCode.ALERT_ONLY_MODE.value
                self._persist_position_status(record, report["detected_positions"][ticket]["skip_reason_code"])
                continue

            # 7. Validate proposed action against policy guards [SAFETY]
            allowed, policy_reason = self.policy.validate_action(
                assessment=assessment,
                record=record,
                pos=pos,
                account_info=account_info,
                symbol_info=s_info,
                now=current_time
            )

            if not allowed:
                if "grace period" in policy_reason.lower():
                    report["detected_positions"][ticket]["skip_reason_code"] = SkipReasonCode.GRACE_PERIOD.value
                elif "ownership is user" in policy_reason.lower():
                    report["detected_positions"][ticket]["skip_reason_code"] = SkipReasonCode.USER_OWNED.value
                elif "alert_only" in policy_reason.lower() or "observe" in policy_reason.lower():
                    report["detected_positions"][ticket]["skip_reason_code"] = SkipReasonCode.ALERT_ONLY_MODE.value
                if not report["detected_positions"][ticket]["skip_reason_code"]:
                    report["detected_positions"][ticket]["skip_reason_code"] = SkipReasonCode.ALERT_ONLY_MODE.value
                self._persist_position_status(record, report["detected_positions"][ticket]["skip_reason_code"])
                report["rejected_actions"].append({
                    "ticket": ticket,
                    "action": assessment.action,
                    "reason": policy_reason
                })
                log_key = str(record.plan.get("setup_id") or ticket)
                if self._logged_rejections.get(log_key) != policy_reason:
                    logger.info(f"[ACTION_DECLINED] #{ticket} {assessment.action}: {policy_reason}")
                    self._logged_rejections[log_key] = policy_reason
                continue

            # 8. Execute validated action atomically [2B-v3.5, 2E-v3]
            success, exec_msg = self.executor.execute_action(
                assessment=assessment,
                record=record,
                pos=pos,
                symbol_info=s_info
            )
            if success:
                report["detected_positions"][ticket]["guardian_status"] = "MANAGED"
                report["detected_positions"][ticket]["skip_reason_code"] = None
                self._persist_position_status(record, None)
                report["executed_actions"].append({
                    "ticket": ticket,
                    "action": assessment.action,
                    "detail": exec_msg
                })
                # Send confirmation alert with /ignore hint [2E-v3]
                hint = f"To release this trade, send: <code>/ignore {ticket}</code>"
                exec_notification = (
                    f"🛡️ <b>[GUARDIAN ACTION]</b> #{ticket} {pos.symbol} {assessment.action}\n"
                    f"• Detail: {exec_msg}\n"
                    f"• Reason: {assessment.reason}\n"
                    f"• Risk: {assessment.risk_pct:.2f}% | RR: {assessment.rr:.2f}\n"
                    f"• Hint: {hint}"
                )
                report["alerts"].append({"ticket": ticket, "message": exec_notification})
            else:
                if not report["detected_positions"][ticket]["skip_reason_code"]:
                    report["detected_positions"][ticket]["skip_reason_code"] = SkipReasonCode.ALERT_ONLY_MODE.value
                report["rejected_actions"].append({
                    "ticket": ticket,
                    "action": assessment.action,
                    "reason": f"Execution failed: {exec_msg}"
                })

        return report
