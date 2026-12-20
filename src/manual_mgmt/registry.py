"""
Manual Position Registry and State Persistence Engine.
Tracks adopted positions, manages grace periods, detects user overrides, enforces
permanent user hand-off, and persists state atomically to state/manual_positions.json.
Tags: [SAFETY], [ASSUMPTION], [MT5-OO1 Addendum v3 Section 2A-v3, 2B-v3]
"""

from __future__ import annotations
import json
import logging
import os
import tempfile
import threading
from datetime import datetime, timezone, timedelta
from typing import Dict, List, Optional, Any, Tuple

from src.core.contracts import Position, OrderType
from src.manual_mgmt.contracts import ManualPositionRecord, ManagementMode, Ownership
from src.manual_mgmt.classifier import clean_base_symbol

logger = logging.getLogger("ManualPositionRegistry")


def _normalize_direction(order_type: OrderType) -> OrderType:
    if order_type in (OrderType.BUY, OrderType.BUY_LIMIT, OrderType.BUY_STOP):
        return OrderType.BUY
    return OrderType.SELL


class ManualPositionRegistry:
    def __init__(
        self,
        state_file: str = "state/manual_positions.json",
        history_file: str = "state/manual_positions_history.json",
        lockout_minutes: int = 30,
        grace_seconds: float = 90.0
    ):
        self.state_file = state_file
        self.history_file = history_file
        self.controls_file = os.path.join(
            os.path.dirname(os.path.abspath(self.state_file)),
            "guardian_controls.json"
        )
        self.lockout_minutes = lockout_minutes
        self.grace_seconds = min(max(float(grace_seconds), 0.0), 300.0)
        self._lock = threading.RLock()
        self._records: Dict[int, ManualPositionRecord] = {}
        self._ignored_tickets: set[int] = set()
        self._ignored_symbols: set[str] = set()
        self._load_state()
        self._load_controls()

    def _load_state(self) -> None:
        """Loads active manual positions from persistent storage."""
        with self._lock:
            if not os.path.exists(self.state_file):
                self._records = {}
                return
            try:
                with open(self.state_file, "r", encoding="utf-8") as f:
                    data = json.load(f)
                    self._records = {
                        int(k): ManualPositionRecord.from_dict(v)
                        for k, v in data.items()
                    }
                for rec in self._records.values():
                    if rec.is_ignored:
                        self._ignored_tickets.add(rec.ticket)
                logger.info(f"[REGISTRY_LOADED] Restored {len(self._records)} manual positions from {self.state_file}")
            except Exception as e:
                logger.error(f"[REGISTRY_LOAD_ERROR] Failed reading {self.state_file}: {e}")
                self._records = {}

    def save_state(self) -> None:
        """Atomically saves active positions to state/manual_positions.json [SAFETY]."""
        with self._lock:
            os.makedirs(os.path.dirname(os.path.abspath(self.state_file)), exist_ok=True)
            data = {str(k): v.to_dict() for k, v in self._records.items()}

            dirname = os.path.dirname(os.path.abspath(self.state_file))
            try:
                with tempfile.NamedTemporaryFile("w", dir=dirname, delete=False, encoding="utf-8") as tf:
                    json.dump(data, tf, indent=2)
                    temp_name = tf.name
                os.replace(temp_name, self.state_file)
            except Exception as e:
                logger.error(f"[REGISTRY_SAVE_ERROR] Failed atomic save to {self.state_file}: {e}")

    def get_record(self, ticket: int) -> Optional[ManualPositionRecord]:
        with self._lock:
            return self._records.get(int(ticket))

    def get_all_records(self) -> List[ManualPositionRecord]:
        with self._lock:
            return list(self._records.values())

    def _load_controls(self) -> None:
        """Loads persisted opt-out tickets and symbols across restarts [2B-v3.2]."""
        with self._lock:
            if not os.path.exists(self.controls_file):
                return
            try:
                with open(self.controls_file, "r", encoding="utf-8") as f:
                    data = json.load(f)
                self._ignored_tickets.update(int(t) for t in data.get("ignored_tickets", []))
                self._ignored_symbols.update(str(s) for s in data.get("ignored_symbols", []))
            except Exception as e:
                logger.error(f"[REGISTRY_CONTROLS_LOAD_ERROR] Failed reading {self.controls_file}: {e}")

    def reload_controls(self) -> None:
        """Reloads persisted opt-out tickets/symbols from disk (cross-process control sync)."""
        self._load_controls()

    def _save_controls(self) -> None:
        with self._lock:
            os.makedirs(os.path.dirname(os.path.abspath(self.controls_file)), exist_ok=True)
            data = {
                "ignored_tickets": sorted(self._ignored_tickets),
                "ignored_symbols": sorted(self._ignored_symbols),
            }
            dirname = os.path.dirname(os.path.abspath(self.controls_file))
            try:
                with tempfile.NamedTemporaryFile("w", dir=dirname, delete=False, encoding="utf-8") as tf:
                    json.dump(data, tf, indent=2)
                    temp_name = tf.name
                os.replace(temp_name, self.controls_file)
            except Exception as e:
                logger.error(f"[REGISTRY_CONTROLS_SAVE_ERROR] Failed atomic save to {self.controls_file}: {e}")

    def ignore_ticket(self, ticket: int, note: str = "") -> bool:
        """Opts a ticket out of guardian management (/ignore <ticket>) [2B-v3]."""
        with self._lock:
            ticket = int(ticket)
            self._ignored_tickets.add(ticket)
            rec = self._records.get(ticket)
            if rec:
                rec.is_ignored = True
                rec.notes.append(f"Ignored by user command: {note}".strip())
        self.save_state()
        self._save_controls()
        logger.info(f"[GUARDIAN_IGNORE] Ticket #{ticket} is now excluded from management.")
        return True

    def release_ticket(self, ticket: int) -> bool:
        """Releases a ticket from opt-out (/release <ticket>) [2B-v3]."""
        with self._lock:
            ticket = int(ticket)
            if ticket in self._ignored_tickets:
                self._ignored_tickets.remove(ticket)
            rec = self._records.get(ticket)
            if rec:
                rec.is_ignored = False
                rec.notes.append("Released from ignore filter.")
        self.save_state()
        self._save_controls()
        logger.info(f"[GUARDIAN_RELEASE] Ticket #{ticket} released back to guardian monitoring.")
        return True

    def ignore_symbol(self, symbol: str) -> bool:
        """Opts a symbol out of guardian management (/ignore <symbol>) [2B-v3.2]."""
        with self._lock:
            sym_clean = symbol.strip().upper()
            self._ignored_symbols.add(sym_clean)
            base_sym = clean_base_symbol(sym_clean)
            for rec in self._records.values():
                if rec.symbol.upper() == sym_clean or clean_base_symbol(rec.symbol) == base_sym:
                    rec.is_ignored = True
                    rec.notes.append(f"Symbol {sym_clean} ignored by user command.")
        self.save_state()
        self._save_controls()
        logger.info(f"[GUARDIAN_IGNORE] Symbol {sym_clean} excluded from management.")
        return True

    def release_symbol(self, symbol: str) -> bool:
        """Releases a symbol from opt-out (/release <symbol>) [2B-v3.2]."""
        with self._lock:
            sym_clean = symbol.strip().upper()
            base_sym = clean_base_symbol(sym_clean)
            self._ignored_symbols = {
                s for s in self._ignored_symbols
                if s != sym_clean and clean_base_symbol(s) != base_sym
            }
            for rec in self._records.values():
                if rec.symbol.upper() == sym_clean or clean_base_symbol(rec.symbol) == base_sym:
                    if rec.ticket not in self._ignored_tickets:
                        rec.is_ignored = False
                        rec.notes.append(f"Symbol {sym_clean} released from ignore filter.")
        self.save_state()
        self._save_controls()
        logger.info(f"[GUARDIAN_RELEASE] Symbol {sym_clean} released back to guardian monitoring.")
        return True

    def get_ignored_tickets(self) -> List[int]:
        with self._lock:
            return sorted(self._ignored_tickets)

    def get_ignored_symbols(self) -> List[str]:
        with self._lock:
            return sorted(self._ignored_symbols)

    def is_ignored(self, ticket: int, symbol: Optional[str] = None) -> bool:
        with self._lock:
            ticket = int(ticket)
            if ticket in self._ignored_tickets:
                return True
            if symbol:
                sym_u = symbol.strip().upper()
                base_u = clean_base_symbol(sym_u)
                if any(s == sym_u or clean_base_symbol(s) == base_u for s in self._ignored_symbols):
                    return True
            rec = self._records.get(ticket)
            return bool(rec and rec.is_ignored)

    def restart_symbol_grace(
        self,
        symbol: str,
        now: Optional[datetime] = None,
        exclude_ticket: Optional[int] = None,
    ) -> None:
        """Kept for call compatibility; a new position never extends another's deadline."""
        return

    def adopt_position(
        self,
        pos: Any,
        mode: ManagementMode = ManagementMode.OBSERVE,
        source: str = "MANUAL",
        now: Optional[datetime] = None,
        is_pending: bool = False,
    ) -> ManualPositionRecord:
        """Adopts a manual position or pending order into the registry idempotently with grace [2B-v3]."""
        with self._lock:
            ticket = int(pos.ticket)
            if ticket in self._records:
                return self._records[ticket]

            current_time = now or datetime.now(timezone.utc)
            now_iso = current_time.isoformat()
            grace_dt = current_time + timedelta(seconds=self.grace_seconds)
            vol = float(pos.volume)
            sl = float(pos.stop_loss)
            tp = float(pos.take_profit)
            open_px = float(pos.open_price)
            norm_dir = _normalize_direction(pos.order_type)
            pending_type = pos.order_type.value if is_pending else None

            # Extract opened_at from position/order if available
            opened_at_val = (
                getattr(pos, "open_time", None)
                or getattr(pos, "time_setup", None)
                or getattr(pos, "time", None)
                or getattr(pos, "time_msc", None)
                or now_iso
            )
            if isinstance(opened_at_val, datetime):
                opened_at_str = opened_at_val.isoformat()
            elif isinstance(opened_at_val, (int, float)):
                try:
                    opened_at_str = datetime.fromtimestamp(opened_at_val / (1000 if opened_at_val > 1e11 else 1), tz=timezone.utc).isoformat()
                except Exception:
                    opened_at_str = now_iso
            else:
                opened_at_str = str(opened_at_val)

            record = ManualPositionRecord(
                ticket=ticket,
                symbol=pos.symbol,
                direction=norm_dir,
                volume=vol,
                open_price=open_px,
                initial_sl=sl,
                current_sl=sl,
                initial_tp=tp,
                current_tp=tp,
                adoption_time=now_iso,
                assigned_mode=mode.value if isinstance(mode, ManagementMode) else str(mode),
                source=source,
                opened_at=opened_at_str,
                adopted_at=now_iso,
                ownership=Ownership.BOT_GUARDIAN.value,
                last_known_sl=sl,
                last_known_tp=tp,
                last_known_open_price=open_px,
                is_pending=is_pending,
                pending_order_type=pending_type,
                plan={},
                grace_until=grace_dt.isoformat(),
                is_ignored=self.is_ignored(ticket, symbol=pos.symbol),
                last_user_activity=now_iso,
                initial_volume=vol,
                notes=[
                    f"Adopted {'pending order' if is_pending else 'position'} at {now_iso} "
                    f"in mode {mode.value if isinstance(mode, ManagementMode) else mode} with {self.grace_seconds}s grace"
                ]
            )
            self._records[ticket] = record
            logger.info(
                f"[ADOPTED] Manual {'pending ' if is_pending else ''}ticket #{ticket} "
                f"({pos.symbol} {pos.order_type.value} {pos.volume}L) in {record.assigned_mode} mode. "
                f"Grace until {record.grace_until}"
            )
            self.restart_symbol_grace(pos.symbol, now=current_time, exclude_ticket=ticket)

        self.save_state()
        return record

    def transition_pending_to_position(
        self,
        pending_ticket: int,
        pos: Position,
        now: Optional[datetime] = None,
    ) -> ManualPositionRecord:
        """
        Transitions an adopted pending order record into an active open position on fill [2C-v3.6].
        Preserves ownership, ignore status, and source while clearing plan so it is recomputed at fill price.
        """
        current_time = now or datetime.now(timezone.utc)
        now_iso = current_time.isoformat()
        with self._lock:
            old_rec = self._records.pop(int(pending_ticket), None)
            pos_ticket = int(pos.ticket)
            if old_rec is None:
                return self.adopt_position(pos, now=current_time, is_pending=False)

            broker_sl = float(pos.stop_loss)
            broker_tp = float(pos.take_profit)
            broker_open = float(pos.open_price)
            broker_vol = float(pos.volume)

            old_rec.ticket = pos_ticket
            old_rec.is_pending = False
            old_rec.pending_order_type = None
            old_rec.direction = _normalize_direction(pos.order_type)
            old_rec.open_price = broker_open
            old_rec.last_known_open_price = broker_open
            old_rec.volume = broker_vol
            old_rec.current_sl = broker_sl
            old_rec.current_tp = broker_tp
            old_rec.last_known_sl = broker_sl
            old_rec.last_known_tp = broker_tp
            old_rec.plan = {}  # Force plan recomputation at fill price
            old_rec.notes.append(
                f"Pending order #{pending_ticket} filled as position #{pos_ticket} at {broker_open:.5f} ({now_iso}); plan marked for recomputation."
            )
            self._records[pos_ticket] = old_rec
            logger.info(
                f"[PENDING_FILLED] Pending #{pending_ticket} -> Position #{pos_ticket} @ {broker_open:.5f}. Recomputing plan [2C-v3.6]."
            )

        self.save_state()
        return old_rec

    def update_position_state(
        self,
        pos: Any,
        now: Optional[datetime] = None
    ) -> Tuple[ManualPositionRecord, bool]:
        """
        Reconciles broker state against registry.
        Enforces:
        1. Grace restart if user edits SL/TP/volume/price before bot acts during grace [2B-v3.1]
        2. Permanent ownership hand-off to USER if user edits SL/TP after bot adoption/modification [2B-v3.3]
        3. Position change tracking (volume / average open_price on netting or adds/partials) [2C-v3.7]
        Returns (record, user_override_detected).
        """
        current_time = now or datetime.now(timezone.utc)
        now_iso = current_time.isoformat()
        ticket = int(pos.ticket)
        user_override = False
        tol = 1e-7

        with self._lock:
            record = self._records.get(ticket)
            if not record:
                is_pend = str(getattr(pos.order_type, "value", pos.order_type)).upper() in (
                    "BUY_LIMIT", "SELL_LIMIT", "BUY_STOP", "SELL_STOP"
                )
                return self.adopt_position(pos, now=current_time, is_pending=is_pend), False

            in_grace = record.is_in_grace(current_time)
            bot_has_acted = (
                record.last_bot_sl_update is not None
                or record.last_bot_tp_update is not None
            )
            broker_sl = float(pos.stop_loss)
            broker_tp = float(pos.take_profit)
            cur_vol = float(pos.volume)
            broker_open_px = float(pos.open_price)

            sl_changed = abs(broker_sl - record.current_sl) > tol
            tp_changed = abs(broker_tp - record.current_tp) > tol
            vol_changed = abs(cur_vol - record.volume) > tol
            open_px_changed = abs(broker_open_px - record.open_price) > tol

            # User changes are respected, but never extend the absolute adoption grace deadline.
            if not bot_has_acted and in_grace and (sl_changed or tp_changed or vol_changed or open_px_changed):
                record.last_user_activity = now_iso
                record.notes.append(
                    f"User modified trade during grace (SL={broker_sl:.5f}, TP={broker_tp:.5f}). "
                    f"Original grace deadline remains {record.grace_until}."
                )
                logger.info(
                    f"[GRACE_EDIT] Ticket #{ticket} changed during grace; original deadline {record.grace_until} retained."
                )

                # Preserve user values
                if sl_changed:
                    record.current_sl = broker_sl
                    record.last_known_sl = broker_sl
                    if record.initial_sl <= 0.0 and broker_sl > 0.0:
                        record.initial_sl = broker_sl
                if tp_changed:
                    record.current_tp = broker_tp
                    record.last_known_tp = broker_tp
                    if record.initial_tp <= 0.0 and broker_tp > 0.0:
                        record.initial_tp = broker_tp
                if vol_changed:
                    record.volume = cur_vol
                if open_px_changed:
                    record.open_price = broker_open_px
                    record.last_known_open_price = broker_open_px

                self.save_state()
                return record, False

            # 2. Check for User Override AFTER guardian has adopted or modified [2B-v3.3]
            if sl_changed:
                last_bot_sl = record.last_bot_sl_update
                if last_bot_sl is None or abs(broker_sl - last_bot_sl) > tol:
                    user_override = True
                    record.user_override_detected = True
                    record.ownership = Ownership.USER.value
                    lockout_dt = current_time + timedelta(days=3650)
                    record.lockout_until = lockout_dt.isoformat()
                    override_note = (
                        f"USER_OVERRIDE detected at {now_iso}: SL changed from "
                        f"{record.current_sl:.5f} to {broker_sl:.5f}. "
                        f"Ownership transitioned to USER permanently [2B-v3]."
                    )
                    record.notes.append(override_note)
                    logger.warning(f"[USER_OVERRIDE] Ticket #{ticket}: {override_note}")
                record.current_sl = broker_sl
                record.last_known_sl = broker_sl

            if tp_changed:
                last_bot_tp = record.last_bot_tp_update
                if last_bot_tp is None or abs(broker_tp - last_bot_tp) > tol:
                    user_override = True
                    record.user_override_detected = True
                    record.ownership = Ownership.USER.value
                    lockout_dt = current_time + timedelta(days=3650)
                    record.lockout_until = lockout_dt.isoformat()
                    override_note = (
                        f"USER_OVERRIDE detected at {now_iso}: TP changed from "
                        f"{record.current_tp:.5f} to {broker_tp:.5f}. "
                        f"Ownership transitioned to USER permanently [2B-v3]."
                    )
                    record.notes.append(override_note)
                    logger.warning(f"[USER_OVERRIDE] Ticket #{ticket}: {override_note}")
                record.current_tp = broker_tp
                record.last_known_tp = broker_tp

            # 3. Detect volume or average entry price changes (netting adds, partial closes) [2C-v3.7]
            if vol_changed or open_px_changed:
                if vol_changed and cur_vol < record.volume - tol:
                    partial_note = f"Partial close detected at {now_iso}: volume reduced from {record.volume:.2f} to {cur_vol:.2f}"
                    record.notes.append(partial_note)
                    logger.info(f"[PARTIAL_CLOSE] Ticket #{ticket}: {partial_note}")
                elif vol_changed and cur_vol > record.volume + tol:
                    add_note = f"Volume addition detected on ticket #{ticket}: volume increased from {record.volume:.2f} to {cur_vol:.2f}"
                    record.notes.append(add_note)
                    logger.info(f"[VOLUME_INCREASE] Ticket #{ticket}: {add_note}")
                if open_px_changed:
                    px_note = (
                        f"Average entry price changed on ticket #{ticket}: "
                        f"{record.open_price:.5f} -> {broker_open_px:.5f}"
                    )
                    record.notes.append(px_note)
                    logger.info(f"[ENTRY_PRICE_CHANGED] Ticket #{ticket}: {px_note}")
                record.volume = cur_vol
                record.open_price = broker_open_px
                record.last_known_open_price = broker_open_px
                record.underwater_alert_sent_at = None

        if user_override or sl_changed or tp_changed or vol_changed or open_px_changed:
            self.save_state()
        return record, user_override

    def record_bot_modification(
        self,
        ticket: int,
        new_sl: Optional[float] = None,
        new_tp: Optional[float] = None,
        action_note: str = ""
    ) -> None:
        """Records a successful atomic modification performed by the bot to prevent false override triggers."""
        with self._lock:
            record = self._records.get(int(ticket))
            if not record:
                return
            now_iso = datetime.now(timezone.utc).isoformat()
            if new_sl is not None:
                record.last_bot_sl_update = float(new_sl)
                record.current_sl = float(new_sl)
                record.last_known_sl = float(new_sl)
            if new_tp is not None:
                record.last_bot_tp_update = float(new_tp)
                record.current_tp = float(new_tp)
                record.last_known_tp = float(new_tp)
            record.last_bot_update_time = now_iso
            record.ownership = Ownership.BOT_GUARDIAN.value
            if action_note:
                record.notes.append(f"{now_iso}: {action_note}")

        self.save_state()

    def set_plan(self, ticket: int, plan: Dict[str, Any]) -> None:
        with self._lock:
            rec = self._records.get(int(ticket))
            if rec:
                rec.plan = dict(plan)
        self.save_state()

    def record_add_on(self, ticket: int, add_on_lots: float, note: str = "") -> None:
        with self._lock:
            record = self._records.get(int(ticket))
            if not record:
                return
            record.add_ons_count += 1
            now_iso = datetime.now(timezone.utc).isoformat()
            record.notes.append(f"{now_iso}: Add-on +{add_on_lots:.2f} lots. {note}")

        self.save_state()

    def close_and_archive(self, ticket: int, reason: str = "") -> None:
        archived_record = None
        with self._lock:
            ticket = int(ticket)
            if ticket in self._records:
                archived_record = self._records.pop(ticket)
                now_iso = datetime.now(timezone.utc).isoformat()
                archived_record.notes.append(f"Closed and archived at {now_iso}: {reason}")

        if archived_record:
            self.save_state()
            self._append_to_history(archived_record)
            logger.info(f"[ARCHIVED] Manual ticket #{ticket} removed from active registry: {reason}")

    def _append_to_history(self, record: ManualPositionRecord) -> None:
        os.makedirs(os.path.dirname(os.path.abspath(self.history_file)), exist_ok=True)
        try:
            history = []
            if os.path.exists(self.history_file):
                with open(self.history_file, "r", encoding="utf-8") as f:
                    history = json.load(f)
            history.append(record.to_dict())
            with open(self.history_file, "w", encoding="utf-8") as f:
                json.dump(history, f, indent=2)
        except Exception as e:
            logger.error(f"[HISTORY_ARCHIVE_ERROR] Could not archive #{record.ticket}: {e}")
