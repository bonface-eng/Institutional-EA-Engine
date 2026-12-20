"""
Manual Position Management Safe Order Executor.
Executes approved trade actions atomically in a single request, with retries, retcode handling,
idempotency, pre-dispatch state validation, and immediate registry updates.
Tags: [SAFETY], [DERIVED], [MT5-OO1 Addendum v3 Section 2B-v3.5, 2E-v3]
"""

from __future__ import annotations
import json
import logging
import os
import time
from datetime import datetime, timezone
from typing import Any, Dict, Optional, Tuple

from src.adapters.broker_interface import BrokerAdapter, OrderResult, TradeRequest
from src.core.contracts import Position, OrderType, SymbolInfo
from src.manual_mgmt.contracts import (
    AdoptionAssessment,
    GuardianMode,
    ManagementMode,
    ManualMgmtConfig,
    ManualPositionRecord,
)
from src.manual_mgmt.registry import ManualPositionRegistry

logger = logging.getLogger("ManualMgmtExecutor")

# Transient broker retcodes eligible for retry
RETRYABLE_RETCODES = {
    10004,  # TRADE_RETCODE_REQUOTE
    10006,  # TRADE_RETCODE_REJECT
    10018,  # TRADE_RETCODE_MARKET_CLOSED (brief off-quote)
    10020,  # TRADE_RETCODE_PRICE_CHANGED
    10021,  # TRADE_RETCODE_PRICE_OFF
}


class ManualMgmtExecutor:
    def __init__(
        self,
        broker: BrokerAdapter,
        registry: ManualPositionRegistry,
        config: Optional[ManualMgmtConfig] = None,
        audit_log_path: str = "logs/manual_management_audit.log",
        max_retries: int = 3,
        backoff_sec: float = 0.5
    ):
        self.broker = broker
        self.registry = registry
        self.config = config or ManualMgmtConfig()
        self.audit_log_path = audit_log_path
        self.max_retries = max_retries
        self.backoff_sec = backoff_sec
        self._modify_timestamps: list[float] = []
        self._last_ticket_modify: Dict[int, float] = {}
        os.makedirs(os.path.dirname(os.path.abspath(self.audit_log_path)), exist_ok=True)

    def _check_rate_limit(self, ticket: int) -> Tuple[bool, str]:
        """Enforces global per-minute and per-ticket modification rate limits [2E-v3]."""
        now_ts = time.monotonic()
        cutoff = now_ts - 60.0
        self._modify_timestamps = [t for t in self._modify_timestamps if t >= cutoff]
        max_per_min = int(getattr(self.config, "max_modifies_per_minute", 20))
        if len(self._modify_timestamps) >= max_per_min:
            return False, f"Rate limit reached ({max_per_min}/min) [2E-v3]."
        min_interval = float(getattr(self.config, "min_modify_interval_seconds", 2.0))
        last_t = self._last_ticket_modify.get(ticket)
        if last_t is not None and (now_ts - last_t) < min_interval:
            return False, f"Per-ticket rate limit cooldown ({min_interval:.1f}s) active for #{ticket} [2E-v3]."
        return True, ""

    def _record_rate_limit_hit(self, ticket: int) -> None:
        now_ts = time.monotonic()
        self._modify_timestamps.append(now_ts)
        self._last_ticket_modify[ticket] = now_ts

    def _log_audit(self, event_type: str, data: Dict[str, Any]) -> None:
        """Appends a structured JSON audit line."""
        record = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "event": event_type,
            **data
        }
        try:
            with open(self.audit_log_path, "a", encoding="utf-8") as f:
                f.write(json.dumps(record) + "\n")
        except Exception as e:
            logger.error(f"[AUDIT_LOG_ERROR] Could not write audit log: {e}")

    def execute_action(
        self,
        assessment: AdoptionAssessment,
        record: ManualPositionRecord,
        pos: Position,
        symbol_info: Optional[SymbolInfo] = None
    ) -> Tuple[bool, str]:
        """
        Executes an approved action (SET_SL, SET_TP, SET_SLTP, BREAK_EVEN, TRAIL_SL, ADD_ON, CLOSE).
        Enforces atomic SL+TP update and pre-dispatch verification [2B-v3.5].
        """
        action = assessment.action
        ticket = int(assessment.ticket)

        if action in ("SET_SL", "SET_TP", "SET_SLTP", "BREAK_EVEN", "TRAIL_SL"):
            tol = 1e-7
            # 1. Pre-dispatch verification: re-read position/order immediately before sending [2B-v3.5]
            fresh_pos = pos
            try:
                if assessment.is_pending and hasattr(self.broker, "get_pending_orders"):
                    open_items = self.broker.get_pending_orders(symbol=pos.symbol)
                else:
                    open_items = self.broker.get_positions(symbol=pos.symbol)
                matching = [p for p in open_items if int(p.ticket) == ticket]
                if matching:
                    fresh_pos = matching[0]
                    user_sl_changed = abs(float(fresh_pos.stop_loss) - float(pos.stop_loss)) > tol
                    user_tp_changed = abs(float(fresh_pos.take_profit) - float(pos.take_profit)) > tol
                    if user_sl_changed or user_tp_changed:
                        self.registry.update_position_state(fresh_pos)
                        abort_msg = "Aborted: User modified position immediately before dispatch [2B-v3.5]."
                        logger.warning(f"[ABORT_DISPATCH] #{ticket}: {abort_msg}")
                        return False, abort_msg
            except Exception as e:
                logger.debug(f"Pre-dispatch check skipped for #{ticket}: {e}")

            # 2. Compute atomic target SL and TP
            target_sl = float(fresh_pos.stop_loss)
            if assessment.recommended_sl is not None and assessment.recommended_sl > 0:
                target_sl = float(assessment.recommended_sl)

            target_tp = float(fresh_pos.take_profit)
            if assessment.recommended_tp is not None and assessment.recommended_tp > 0:
                target_tp = float(assessment.recommended_tp)

            # If guardian_mode is SL_ONLY, suppress TP modification [2E-v3]
            g_mode = getattr(self.config, "guardian_mode", None)
            if g_mode == GuardianMode.SL_ONLY and action != "SET_TP":
                target_tp = float(fresh_pos.take_profit)

            # If preserve_user_sl_tp is True and user already had TP, do not overwrite user TP
            if self.config.preserve_user_sl_tp and float(fresh_pos.take_profit) > 0.0 and action != "SET_TP":
                target_tp = float(fresh_pos.take_profit)

            if target_sl <= 0 and target_tp <= 0:
                return False, f"Target SL and TP both invalid (SL={target_sl}, TP={target_tp})"

            # Idempotency check: skip duplicate modification if broker already matches target levels [2E-v3]
            if (
                abs(float(fresh_pos.stop_loss) - target_sl) <= tol
                and abs(float(fresh_pos.take_profit) - target_tp) <= tol
            ):
                logger.debug(f"[IDEMPOTENT_SKIP] #{ticket} already matches SL={target_sl:.5f}, TP={target_tp:.5f}.")
                return True, f"Idempotent skip: SL={target_sl:.5f}, TP={target_tp:.5f} already set"

            # Rate limit check [2E-v3]
            rl_ok, rl_msg = self._check_rate_limit(ticket)
            if not rl_ok:
                logger.warning(f"[RATE_LIMITED] #{ticket}: {rl_msg}")
                return False, rl_msg

            attempt = 0
            last_err = ""

            # 3. Atomic Single Modify Request [2B-v3.5, Test 9]
            while attempt < self.max_retries:
                attempt += 1
                self._record_rate_limit_hit(ticket)
                res: OrderResult = self.broker.modify_order(
                    ticket=ticket,
                    sl=float(target_sl),
                    tp=float(target_tp)
                )

                if res.success or res.retcode == 10009:  # TRADE_RETCODE_DONE
                    # Treat the broker position snapshot as authoritative; do not
                    # mark adoption complete until both requested levels are visible.
                    try:
                        verified = self.broker.get_positions(symbol=pos.symbol)
                        verified_pos = next((p for p in verified if int(p.ticket) == ticket), None)
                    except Exception as exc:
                        verified_pos = None
                        logger.warning("SLTP_VERIFY_RETRY ticket=%s error=%s", ticket, exc)
                    if verified_pos is None or abs(float(verified_pos.stop_loss) - target_sl) > tol or abs(float(verified_pos.take_profit) - target_tp) > tol:
                        last_err = "Broker accepted modification but fresh MT5 position did not confirm requested SL/TP."
                        if attempt < self.max_retries:
                            time.sleep(self.backoff_sec * attempt)
                            continue
                        break
                    self.registry.record_bot_modification(
                        ticket=ticket,
                        new_sl=target_sl if target_sl > 0 else None,
                        new_tp=target_tp if target_tp > 0 else None,
                        action_note=f"{action} executed at SL={target_sl:.5f}, TP={target_tp:.5f} ({assessment.reason})"
                    )
                    if action == "BREAK_EVEN":
                        record.break_even_applied = True
                    elif action == "TRAIL_SL":
                        record.trailing_applied = True
                    record.last_action = action
                    if assessment.plan:
                        self.registry.set_plan(ticket, assessment.plan)
                    self.registry.save_state()

                    self._log_audit("ORDER_MODIFIED", {
                        "ticket": ticket,
                        "action": action,
                        "new_sl": target_sl,
                        "new_tp": target_tp,
                        "old_sl": fresh_pos.stop_loss,
                        "old_tp": fresh_pos.take_profit,
                        "reason": assessment.reason,
                        "retcode": res.retcode
                    })
                    logger.info(f"[EXECUTED_ATOMIC] #{ticket} {action}: SL={target_sl:.5f}, TP={target_tp:.5f}")
                    return True, f"Atomic SLTP updated (SL={target_sl:.5f}, TP={target_tp:.5f})"

                last_err = res.error_message or f"Retcode {res.retcode}"
                if res.retcode in RETRYABLE_RETCODES and attempt < self.max_retries:
                    time.sleep(self.backoff_sec * attempt)
                    continue
                else:
                    break

            self._log_audit("MODIFY_FAILED", {
                "ticket": ticket,
                "action": action,
                "attempted_sl": target_sl,
                "attempted_tp": target_tp,
                "error": last_err
            })
            logger.error(f"[EXECUTION_FAILED] #{ticket} {action} failed: {last_err}")
            return False, last_err

        elif action == "REDUCE_VOLUME":
            close_vol = assessment.close_volume or 0.0
            if close_vol <= 0.0:
                return False, "REDUCE_VOLUME invalid <= 0.0"
            attempt = 0
            last_err = ""
            while attempt < self.max_retries:
                attempt += 1
                res: OrderResult = self.broker.close_position(ticket=ticket, volume=close_vol)
                if res.success or res.retcode == 10009:
                    record.volume = max(round(float(pos.volume) - close_vol, 2), 0.0)
                    record.last_action = action
                    self.registry.save_state()
                    self._log_audit("VOLUME_REDUCED", {
                        "ticket": ticket,
                        "closed_volume": close_vol,
                        "remaining_volume": record.volume,
                        "reason": assessment.reason,
                        "retcode": res.retcode,
                    })
                    logger.info(f"[EXECUTED] #{ticket} REDUCE_VOLUME -{close_vol:.2f} lots (remaining={record.volume:.2f})")
                    return True, f"Reduced volume by {close_vol:.2f} lots"

                last_err = res.error_message or f"Retcode {res.retcode}"
                if res.retcode in RETRYABLE_RETCODES and attempt < self.max_retries:
                    time.sleep(self.backoff_sec * attempt)
                    continue
                else:
                    break

            return False, f"REDUCE_VOLUME failed: {last_err}"

        elif action == "CLOSE":
            close_vol = assessment.close_volume or pos.volume
            attempt = 0
            last_err = ""
            while attempt < self.max_retries:
                attempt += 1
                res: OrderResult = self.broker.close_position(ticket=ticket, volume=close_vol)
                if res.success or res.retcode == 10009:
                    self.registry.close_and_archive(ticket, reason=f"Strategy close: {assessment.reason}")
                    self._log_audit("POSITION_CLOSED", {
                        "ticket": ticket,
                        "volume": close_vol,
                        "reason": assessment.reason,
                        "retcode": res.retcode
                    })
                    logger.info(f"[EXECUTED] #{ticket} CLOSE: volume={close_vol:.2f} ({assessment.reason})")
                    return True, f"Position closed ({close_vol:.2f} lots)"

                last_err = res.error_message or f"Retcode {res.retcode}"
                if res.retcode in RETRYABLE_RETCODES and attempt < self.max_retries:
                    time.sleep(self.backoff_sec * attempt)
                    continue
                else:
                    break

            return False, f"Close failed: {last_err}"

        elif action == "ADD_ON":
            addon_lots = assessment.add_on_volume or 0.0
            if addon_lots <= 0.0:
                return False, "Add-on volume invalid <= 0.0"

            open_px = float(pos.current_price)
            sl_px = float(pos.stop_loss)
            tp_px = float(pos.take_profit)

            req = TradeRequest(
                action="DEAL",
                symbol=pos.symbol,
                volume=addon_lots,
                order_type=pos.order_type,
                price=open_px,
                sl=sl_px,
                tp=tp_px,
                magic=pos.magic,
                comment=f"GuardianAddon#{ticket}"
            )
            res = self.broker.send_order(req)
            if res.success or res.retcode == 10009:
                self.registry.record_add_on(ticket, addon_lots, note=assessment.reason)
                self._log_audit("ADD_ON_EXECUTED", {
                    "parent_ticket": ticket,
                    "new_ticket": res.ticket,
                    "volume": addon_lots,
                    "reason": assessment.reason
                })
                logger.info(f"[EXECUTED] #{ticket} ADD_ON +{addon_lots:.2f} lots (new ticket #{res.ticket})")
                return True, f"Add-on executed +{addon_lots:.2f} lots"

            return False, f"Add-on failed: {res.error_message or res.retcode}"

        return False, f"Unknown action '{action}'"
