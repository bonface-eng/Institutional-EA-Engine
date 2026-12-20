"""
Manual Position Management Safety Policy Engine.
Enforces non-negotiable safety rules:
- Emergency PAUSE gate (state/PAUSE)
- Real account protection (allow_real_account_management)
- Netting account isolation and user-owned flag respect
- User override permanent hand-off [2B-v3]
- Dynamic grace window enforcement [2B-v3]
- Staged rollout modes (OFF, ALERT_ONLY, SL_ONLY, FULL) [2E-v3]
- Tighten-only stop loss validation (R9.3)
- Strictly no averaging down / no pyramids on losing positions
Tags: [SAFETY], [ART-12], [DERIVED], [MT5-OO1 Addendum v3]
"""

from __future__ import annotations
import logging
import os
from datetime import datetime, timezone
from typing import Optional, Tuple

from src.core.contracts import AccountInfo, OrderType, Position, SymbolInfo
from src.manual_mgmt.contracts import (
    AdoptionAssessment,
    GuardianMode,
    ManualMgmtConfig,
    ManualPositionRecord,
    ManagementMode,
    Ownership,
    PositionClass
)

logger = logging.getLogger("ManualMgmtPolicy")


class ManualMgmtPolicy:
    def __init__(self, config: ManualMgmtConfig, pause_file: str = "state/PAUSE"):
        self.config = config
        self.pause_file = pause_file
        self.guardian_pause_file = os.path.join(
            os.path.dirname(os.path.abspath(self.pause_file)),
            "GUARDIAN_PAUSE"
        )

    def is_paused(self) -> bool:
        """Checks if emergency pause flag or file is active [SAFETY]."""
        return (
            self.config.pause_all
            or os.path.exists(self.pause_file)
            or os.path.exists(self.guardian_pause_file)
        )

    def is_real_account(self, account_info: AccountInfo) -> bool:
        """Determines if the connected MT5 account is a REAL trading account."""
        mode_str = str(getattr(account_info, "trade_mode", "DEMO")).upper()
        prof_str = str(getattr(account_info, "profile", "DEMO")).upper()
        return mode_str in ("REAL", "LIVE", "2") or prof_str in ("REAL", "LIVE")

    def is_netting_account(self, account_info: AccountInfo) -> bool:
        """Determines if the account operates in Netting mode."""
        margin_mode = getattr(account_info, "margin_mode", 0)
        mode_str = str(getattr(account_info, "margin_mode_str", "HEDGING")).upper()
        return margin_mode == 1 or mode_str == "NETTING"

    def validate_action(
        self,
        assessment: AdoptionAssessment,
        record: ManualPositionRecord,
        pos: Position,
        account_info: AccountInfo,
        symbol_info: Optional[SymbolInfo] = None,
        now: Optional[datetime] = None
    ) -> Tuple[bool, str]:
        """
        Validates whether an action proposed by the assessor is permitted to execute.
        Returns (is_allowed, reason).
        """
        action = assessment.action
        current_time = now or datetime.now(timezone.utc)

        # 0. NONE or ALERT action requires no broker execution
        if action in ("NONE", "ALERT"):
            return False, f"Action '{action}' is monitoring-only; zero broker orders."

        # 1. Emergency Pause Guard [SAFETY]
        if self.is_paused():
            return False, f"Blocked by emergency pause (pause_file={self.pause_file} or config.pause_all=True) [SAFETY]."

        # 2. Real Account Barrier [SAFETY]
        if self.is_real_account(account_info) and not self.config.allow_real_account_management:
            return False, "Blocked: REAL account detected and allow_real_account_management is False. Forced OBSERVE [SAFETY]."

        # 3. User Ownership / Permanent Hand-off Guard [2B-v3]
        if record.is_user_owned():
            return False, f"Blocked: User manual override active. Position ownership is USER; bot will not modify [2B-v3]."

        # 3b. Dynamic Grace Window Guard [2B-v3.1]
        if record.is_in_grace(current_time):
            return False, f"Blocked: Position #{record.ticket} is in quiet grace period until {record.grace_until} [2B-v3]."

        # 3c. Opt-out Ignore Guard (/ignore <ticket>) [2B-v3.2]
        if record.is_ignored:
            return False, f"Blocked: Position #{record.ticket} is opted out via /ignore [2B-v3]."

        # 4. Netting Account Handling [SAFETY]
        # On netting accounts, all broker writes are prohibited to prevent position blending.
        # Guardian operates in OBSERVE (alert-only) mode on netting accounts.
        if self.is_netting_account(account_info):
            return False, "Blocked: Netting account detected (margin_mode=1). Forced OBSERVE to prevent position blending [SAFETY]."

        # 5. Operational Guardian Mode Check [2E-v3]
        g_mode = getattr(self.config, "guardian_mode", None)
        active_mode = self.config.mode

        if g_mode == GuardianMode.OFF:
            return False, "Blocked: guardian_mode is OFF. No actions permitted."
        if g_mode == GuardianMode.ALERT_ONLY or (g_mode is None and active_mode == ManagementMode.OBSERVE):
            return False, "Blocked: Active mode is ALERT_ONLY/OBSERVE. Broker writes prohibited [SAFETY]."

        if g_mode == GuardianMode.SL_ONLY and action == "SET_TP":
            return False, "Blocked: guardian_mode is SL_ONLY. TP modification left to owner [2E-v3]."

        allowed_protect_actions = ("SET_SL", "SET_TP", "SET_SLTP", "BREAK_EVEN", "REDUCE_VOLUME", "CLOSE")
        if active_mode == ManagementMode.PROTECT and action not in allowed_protect_actions:
            return False, f"Blocked: Mode PROTECT only permits initial SL/TP, Break-Even, and Strategy Exit; '{action}' rejected."

        allowed_assist_actions = ("SET_SL", "SET_TP", "SET_SLTP", "BREAK_EVEN", "TRAIL_SL", "REDUCE_VOLUME", "CLOSE")
        if active_mode == ManagementMode.ASSIST and action not in allowed_assist_actions:
            return False, f"Blocked: Mode ASSIST does not permit '{action}'."

        # 5b. Close / Reduce Volume Action Guard
        if action == "CLOSE":
            if not self.config.auto_exit_enabled and not assessment.is_underwater:
                return False, "Blocked: auto_exit_enabled is False. Strategy-based closure prohibited."
            return True, "Close action approved by policy."

        if action == "REDUCE_VOLUME":
            c_vol = assessment.close_volume or 0.0
            if c_vol <= 0.0 or c_vol >= float(pos.volume):
                return False, f"Blocked: Invalid REDUCE_VOLUME amount {c_vol} for volume {pos.volume}."
            return True, "Partial volume reduction approved by policy [2C-v3.3]."

        ref_px = float(pos.open_price) if assessment.is_pending else float(pos.current_price)
        if ref_px <= 0.0:
            ref_px = float(pos.open_price)
        is_buy = pos.order_type in (OrderType.BUY, OrderType.BUY_LIMIT, OrderType.BUY_STOP)

        min_broker_dist = 0.0
        if symbol_info:
            min_broker_dist = max(int(symbol_info.stops_level), int(symbol_info.freeze_level)) * symbol_info.point

        # 5c. Take Profit Modification Guard
        if action in ("SET_TP", "SET_SLTP"):
            if not self.config.auto_tp_enabled:
                if action == "SET_TP":
                    return False, "Blocked: auto_tp_enabled is False. Take Profit modification prohibited."
            else:
                current_tp = float(pos.take_profit)
                if self.config.preserve_user_sl_tp and current_tp > 0.0:
                    if action == "SET_TP":
                        return False, "Blocked: preserve_user_sl_tp is True and user-defined TP already exists."

                new_tp = assessment.recommended_tp
                if new_tp is not None and new_tp > 0.0:
                    if is_buy and new_tp <= ref_px:
                        return False, f"Invalid BUY TP: new_tp ({new_tp:.5f}) <= reference_price ({ref_px:.5f})."
                    if not is_buy and new_tp >= ref_px:
                        return False, f"Invalid SELL TP: new_tp ({new_tp:.5f}) >= reference_price ({ref_px:.5f})."

                    if min_broker_dist > 0:
                        dist_to_px = abs(ref_px - new_tp)
                        if dist_to_px < min_broker_dist:
                            return False, f"TP too close to market: {dist_to_px:.5f} < broker stops/freeze level ({min_broker_dist:.5f})."

            if action == "SET_TP":
                return True, "Take Profit modification approved by policy."

        # 6. Stop Loss Modification Tighten-Only Rule (R9.3) [SAFETY]
        if action in ("SET_SL", "SET_SLTP", "BREAK_EVEN", "TRAIL_SL"):
            new_sl = assessment.recommended_sl
            if new_sl is None or new_sl <= 0.0:
                return False, "R9.2/R9.3 violation: Cannot set or move SL to <= 0.0 [SAFETY]."

            current_sl = float(pos.stop_loss)

            # Validate price bounds
            if is_buy and new_sl >= ref_px:
                return False, f"Invalid BUY SL: new_sl ({new_sl:.5f}) >= reference_price ({ref_px:.5f})."
            if not is_buy and new_sl <= ref_px:
                return False, f"Invalid SELL SL: new_sl ({new_sl:.5f}) <= reference_price ({ref_px:.5f})."

            # Check stops/freeze level proximity if symbol info available
            if min_broker_dist > 0:
                dist_to_px = abs(ref_px - new_sl)
                if dist_to_px < min_broker_dist:
                    return False, f"SL too close to market: {dist_to_px:.5f} < broker stops/freeze level ({min_broker_dist:.5f})."

            # If an existing SL is present, it MUST strictly tighten (reduce risk)
            if current_sl > 0.0:
                if is_buy and new_sl <= current_sl:
                    return False, f"R9.3 violation: New BUY SL ({new_sl:.5f}) is <= current SL ({current_sl:.5f}) (widens risk) [SAFETY]."
                if not is_buy and new_sl >= current_sl:
                    return False, f"R9.3 violation: New SELL SL ({new_sl:.5f}) is >= current SL ({current_sl:.5f}) (widens risk) [SAFETY]."

        # 7. Add-On (Pyramid) Safety Invariants [SAFETY]
        if action == "ADD_ON":
            if active_mode != ManagementMode.FULL and g_mode != GuardianMode.FULL:
                return False, "Add-ons permitted in FULL mode only."

            if record.add_ons_count >= self.config.max_addons_per_position:
                return False, f"Maximum add-ons ({self.config.max_addons_per_position}) already reached."

            open_px = float(pos.open_price)
            current_px = float(pos.current_price)
            is_profitable = (current_px > open_px) if is_buy else (current_px < open_px)
            if not is_profitable:
                return False, "Prohibited: Cannot add to a position that is not in profit (no averaging down) [SAFETY]."

            current_sl = float(pos.stop_loss)
            if is_buy and current_sl < open_px:
                return False, "Prohibited: Cannot add on until original position SL is at Break-Even or better [SAFETY]."
            if not is_buy and (current_sl <= 0 or current_sl > open_px):
                return False, "Prohibited: Cannot add on until original position SL is at Break-Even or better [SAFETY]."

            addon_vol = assessment.add_on_volume or 0.0
            if addon_vol <= 0.0:
                return False, "Invalid add-on volume <= 0.0."

        return True, "Action approved by policy."
