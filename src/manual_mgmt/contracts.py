"""
Contracts, Enums, and Models for Manual Position Adoption and Trade Management.
Tags: [SAFETY], [VIDEO/KNOWLEDGE], [ASSUMPTION], [MT5-OO1 Addendum v3]
"""

from __future__ import annotations
from dataclasses import dataclass, field, asdict
from datetime import datetime, timezone
from enum import Enum
from typing import Dict, List, Optional, Any

from src.core.contracts import OrderType


class PositionClass(str, Enum):
    BOT_OWN = "BOT_OWN"
    BOT = "BOT"
    MANUAL = "MANUAL"
    OTHER_EA = "OTHER_EA"
    EXCLUDED = "EXCLUDED"
    UNKNOWN = "UNKNOWN"


class Ownership(str, Enum):
    BOT_GUARDIAN = "BOT_GUARDIAN"
    USER = "USER"


class GuardianMode(str, Enum):
    OFF = "OFF"
    ALERT_ONLY = "ALERT_ONLY"
    SL_ONLY = "SL_ONLY"
    FULL = "FULL"


class SkipReasonCode(str, Enum):
    ALERT_ONLY_MODE = "ALERT_ONLY_MODE"
    OVERSIZED_ALERT = "OVERSIZED_ALERT"
    GRACE_PERIOD = "GRACE_PERIOD"
    USER_OWNED = "USER_OWNED"
    IGNORED = "IGNORED"


class ManagementMode(str, Enum):
    OBSERVE = "OBSERVE"   # [SAFETY] Read-only: audit, monitor, recommend; zero orders (maps to ALERT_ONLY)
    PROTECT = "PROTECT"   # Adopt naked positions, set structure SL/TP, break-even at +1.0R (maps to SL_ONLY)
    ASSIST = "ASSIST"     # PROTECT + structure trailing stop + momentum alerts
    FULL = "FULL"         # ASSIST + strict winning scale-ins + take-profit / strategy exits


@dataclass
class ManualMgmtConfig:
    enabled: bool = True
    auto_manage_manual_trades: bool = True
    mode: ManagementMode = ManagementMode.OBSERVE
    guardian_mode: Optional[GuardianMode] = None # Addendum v3: OFF | ALERT_ONLY | SL_ONLY | FULL
    allow_real_account_management: bool = False  # [SAFETY] Hard lock against real accounts
    poll_interval_seconds: float = 2.0           # [ASSUMPTION] Polling cadence
    user_override_lockout_minutes: int = 30      # [SAFETY] 30m lockout on user edit
    allowed_symbols: List[str] = field(default_factory=list)

    # Addendum v3 Workstream 2 Parameters
    manual_grace_seconds: float = 0.0
    guardian_adopt_magics: List[int] = field(default_factory=list) # Magics allowed for adoption under OTHER_EA
    manual_structure_tf: str = "M15"             # Anchor timeframe for swing structure + ATR
    manual_min_sl_atr: float = 0.5               # Minimum SL distance in ATR units
    manual_min_sl_spread_mult: float = 4.0       # Minimum SL distance in spread multiples
    manual_sl_atr_mult: float = 1.5              # Fallback ATR stop multiplier
    manual_min_rr: float = 1.5                   # Minimum reward-to-risk ratio (after spread)
    max_risk_pct: float = 2.0                    # Hard cap per trade risk percent
    manual_oversize_policy: str = "PLACE_AT_NOISE_FLOOR" # ALERT | REDUCE_VOLUME | PLACE_AT_NOISE_FLOOR
    manual_underwater_timeout_minutes: float = 10.0 # Timeout before automated underwater policy execution
    manual_underwater_policy: str = "PROTECT_AT_NOISE_FLOOR" # PROTECT_AT_NOISE_FLOOR | CLOSE | LEAVE
    manual_pending_policy: str = "SET_AT_PLACEMENT" # SET_AT_PLACEMENT | SET_AT_FILL
    manual_close_if_unfavorable: bool = False    # Never auto-close unfavorable manual trade by default
    manual_conflict_policy: str = "ALERT"        # ALERT on directional conflict; never block manual entry
    ignored_tickets: List[int] = field(default_factory=list) # /ignore ticket registry
    ignored_symbols: List[str] = field(default_factory=list) # Excluded symbols

    # Protective Stop Loss & Take Profit
    auto_sl_enabled: bool = True
    auto_tp_enabled: bool = True
    tp_target_r: float = 2.0                     # Risk-to-reward ratio for calculated Take Profit
    preserve_user_sl_tp: bool = True             # Preserve user-defined SL/TP by default

    # Break-Even Protection
    break_even_enabled: bool = True
    break_even_activation_r: float = 1.0         # [VIDEO 12] Break-even after confirmed +1.0R
    break_even_buffer_points: float = 10.0       # Spread + commission buffer

    # Trailing Stop Loss
    trailing_stop_enabled: bool = True
    trailing_stop_activation_r: float = 1.5      # [ASSUMPTION] Trail after +1.5R
    trailing_method: str = "STRUCTURE"           # "STRUCTURE", "ATR", "FIXED"
    trailing_atr_multiplier: float = 1.5
    trailing_fixed_points: float = 200.0

    # Automatic Strategy-Based Exit
    auto_exit_enabled: bool = True               # Close position when strategy exit / invalidation occurs

    # Risk & Exposure Controls
    adopt_existing_on_startup: bool = True
    max_manual_positions: int = 5
    max_risk_per_trade_percent: float = 2.0
    max_addons_per_position: int = 1             # [SAFETY] Maximum 1 pyramid scale-in
    min_addon_rr_in_profit: float = 1.0          # [SAFETY] Position must be >= +1.0R and at BE
    pause_all: bool = False                      # Emergency kill switch flag
    notify_telegram: bool = True                 # Push alerts via Telegram
    max_modifies_per_minute: int = 20            # Rate limit for guardian broker modifications [2E-v3]
    min_modify_interval_seconds: float = 2.0     # Per-ticket cooldown between modifications [2E-v3]

    def __post_init__(self) -> None:
        self.manual_grace_seconds = min(max(float(self.manual_grace_seconds), 0.0), 300.0)
        if isinstance(self.mode, str):
            try:
                self.mode = ManagementMode(self.mode.upper())
            except ValueError:
                self.mode = ManagementMode.OBSERVE
        if isinstance(self.guardian_mode, str):
            try:
                self.guardian_mode = GuardianMode(self.guardian_mode.upper())
            except ValueError:
                self.guardian_mode = GuardianMode.ALERT_ONLY
        if self.guardian_mode is None:
            if self.mode == ManagementMode.OBSERVE:
                self.guardian_mode = GuardianMode.ALERT_ONLY
            else:
                self.guardian_mode = GuardianMode.FULL
        # Enforce hard 2% risk cap [2C-v3.3]
        if self.max_risk_pct > 2.0:
            self.max_risk_pct = 2.0
        if self.max_risk_per_trade_percent > 2.0:
            self.max_risk_per_trade_percent = 2.0

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> ManualMgmtConfig:
        raw_mode = data.get("mode")
        if raw_mode and isinstance(raw_mode, str):
            try:
                mode_val = ManagementMode(raw_mode.upper())
            except ValueError:
                mode_val = ManagementMode.OBSERVE
        else:
            mode_val = None

        g_mode_val = data.get("guardian_mode")
        if g_mode_val and isinstance(g_mode_val, str):
            try:
                g_mode: Optional[GuardianMode] = GuardianMode(g_mode_val.upper())
            except ValueError:
                g_mode = GuardianMode.ALERT_ONLY
        else:
            g_mode = None

        if mode_val is None:
            if g_mode in (GuardianMode.OFF, GuardianMode.ALERT_ONLY, None):
                mode_val = ManagementMode.OBSERVE
            elif g_mode == GuardianMode.SL_ONLY:
                mode_val = ManagementMode.ASSIST
            else:
                mode_val = ManagementMode.FULL

        if g_mode is None:
            if mode_val == ManagementMode.OBSERVE:
                g_mode = GuardianMode.ALERT_ONLY
            else:
                g_mode = GuardianMode.FULL

        max_risk = min(float(data.get("max_risk_pct", data.get("max_risk_per_trade_percent", 2.0))), 2.0)

        return cls(
            enabled=bool(data.get("enabled", True)),
            auto_manage_manual_trades=bool(data.get("auto_manage_manual_trades", True)),
            mode=mode_val,
            guardian_mode=g_mode,
            allow_real_account_management=bool(data.get("allow_real_account_management", False)),
            poll_interval_seconds=float(data.get("poll_interval_seconds", 2.0)),
            user_override_lockout_minutes=int(data.get("user_override_lockout_minutes", 30)),
            allowed_symbols=list(data.get("allowed_symbols", [])),
            manual_grace_seconds=float(data.get("manual_grace_seconds", 0.0)),
            guardian_adopt_magics=[int(m) for m in data.get("guardian_adopt_magics", [])],
            manual_structure_tf=str(data.get("manual_structure_tf", "M15")).upper(),
            manual_min_sl_atr=float(data.get("manual_min_sl_atr", 0.5)),
            manual_min_sl_spread_mult=float(data.get("manual_min_sl_spread_mult", 4.0)),
            manual_sl_atr_mult=float(data.get("manual_sl_atr_mult", 1.5)),
            manual_min_rr=float(data.get("manual_min_rr", 1.5)),
            max_risk_pct=max_risk,
            manual_oversize_policy=str(data.get("manual_oversize_policy", "PLACE_AT_NOISE_FLOOR")).upper(),
            manual_underwater_timeout_minutes=float(data.get("manual_underwater_timeout_minutes", 10.0)),
            manual_underwater_policy=str(data.get("manual_underwater_policy", "PROTECT_AT_NOISE_FLOOR")).upper(),
            manual_pending_policy=str(data.get("manual_pending_policy", "SET_AT_PLACEMENT")).upper(),
            manual_close_if_unfavorable=bool(data.get("manual_close_if_unfavorable", False)),
            manual_conflict_policy=str(data.get("manual_conflict_policy", "ALERT")).upper(),
            ignored_tickets=[int(t) for t in data.get("ignored_tickets", [])],
            ignored_symbols=list(data.get("ignored_symbols", [])),
            auto_sl_enabled=bool(data.get("auto_sl_enabled", True)),
            auto_tp_enabled=bool(data.get("auto_tp_enabled", True)),
            tp_target_r=float(data.get("tp_target_r", 2.0)),
            preserve_user_sl_tp=bool(data.get("preserve_user_sl_tp", True)),
            break_even_enabled=bool(data.get("break_even_enabled", True)),
            break_even_activation_r=float(data.get("break_even_activation_r", 1.0)),
            break_even_buffer_points=float(data.get("break_even_buffer_points", 10.0)),
            trailing_stop_enabled=bool(data.get("trailing_stop_enabled", True)),
            trailing_stop_activation_r=float(data.get("trailing_stop_activation_r", 1.5)),
            trailing_method=str(data.get("trailing_method", "STRUCTURE")).upper(),
            trailing_atr_multiplier=float(data.get("trailing_atr_multiplier", 1.5)),
            trailing_fixed_points=float(data.get("trailing_fixed_points", 200.0)),
            auto_exit_enabled=bool(data.get("auto_exit_enabled", True)),
            adopt_existing_on_startup=bool(data.get("adopt_existing_on_startup", True)),
            max_manual_positions=int(data.get("max_manual_positions", 5)),
            max_risk_per_trade_percent=max_risk,
            max_addons_per_position=int(data.get("max_addons_per_position", 1)),
            min_addon_rr_in_profit=float(data.get("min_addon_rr_in_profit", 1.0)),
            pause_all=bool(data.get("pause_all", False)),
            notify_telegram=bool(data.get("notify_telegram", True)),
            max_modifies_per_minute=int(data.get("max_modifies_per_minute", 20)),
            min_modify_interval_seconds=float(data.get("min_modify_interval_seconds", 2.0))
        )


@dataclass
class ManualPositionRecord:
    ticket: int
    symbol: str
    direction: OrderType
    volume: float
    open_price: float
    initial_sl: float
    current_sl: float
    initial_tp: float
    current_tp: float
    adoption_time: str
    assigned_mode: str
    source: str = "MANUAL"                              # "MANUAL", "OTHER_EA", "BOT", "UNKNOWN"
    opened_at: str = ""                                 # Creation timestamp
    adopted_at: Optional[str] = None                    # Time guardian adopted position
    ownership: str = Ownership.BOT_GUARDIAN.value       # "BOT_GUARDIAN" | "USER"
    last_known_sl: float = 0.0                          # Last known SL before modification
    last_known_tp: float = 0.0                          # Last known TP before modification
    last_known_open_price: float = 0.0                  # Last known entry / average price (netting tracking)
    is_pending: bool = False                            # True if tracking an unfilled pending manual order
    pending_order_type: Optional[str] = None            # e.g. BUY_LIMIT, SELL_LIMIT, BUY_STOP, SELL_STOP
    plan: Dict[str, Any] = field(default_factory=dict)  # Calculated guardian plan
    grace_until: Optional[str] = None                   # ISO timestamp when grace expires
    is_ignored: bool = False                            # Opt-out flag (/ignore)
    last_user_activity: Optional[str] = None            # ISO timestamp of last user SL/TP/volume edit
    underwater_alert_sent_at: Optional[str] = None      # ISO timestamp when underwater alert fired
    initial_volume: float = 0.0
    last_bot_sl_update: Optional[float] = None
    last_bot_tp_update: Optional[float] = None
    last_bot_update_time: Optional[str] = None
    user_override_detected: bool = False
    lockout_until: Optional[str] = None
    break_even_applied: bool = False
    trailing_applied: bool = False
    last_action: Optional[str] = None
    add_ons_count: int = 0
    notes: List[str] = field(default_factory=list)
    guardian_status: str = "UNMANAGED"
    skip_reason_code: Optional[str] = None

    def is_in_grace(self, now: Optional[datetime] = None) -> bool:
        """Returns True if the position is currently within its grace period [2B-v3]."""
        if not self.grace_until:
            return False
        current_dt = now or datetime.now(timezone.utc)
        try:
            grace_dt = datetime.fromisoformat(self.grace_until)
            return current_dt < grace_dt
        except Exception:
            return False

    def is_user_owned(self) -> bool:
        """Returns True if the position ownership belongs to the user [2B-v3]."""
        return self.ownership == Ownership.USER.value or self.user_override_detected

    def is_locked_out(self, now: Optional[datetime] = None) -> bool:
        """Returns True if the ticket is currently locked out due to a user override [SAFETY]."""
        if self.is_user_owned():
            return True
        if not self.lockout_until:
            return False
        current_dt = now or datetime.now(timezone.utc)
        try:
            lockout_dt = datetime.fromisoformat(self.lockout_until)
            return current_dt < lockout_dt
        except Exception:
            return False

    def to_dict(self) -> Dict[str, Any]:
        d = asdict(self)
        d["direction"] = self.direction.value if isinstance(self.direction, OrderType) else str(self.direction)
        return d

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> ManualPositionRecord:
        dir_val = data.get("direction", "BUY")
        ot = OrderType.BUY if str(dir_val).upper() == "BUY" else OrderType.SELL
        vol = float(data.get("volume", 0.0))
        init_vol = float(data.get("initial_volume", 0.0)) or vol
        c_sl = float(data.get("current_sl", 0.0))
        c_tp = float(data.get("current_tp", 0.0))
        last_sl = float(data.get("last_known_sl", c_sl))
        last_tp = float(data.get("last_known_tp", c_tp))
        open_px = float(data.get("open_price", 0.0))
        last_open_px = float(data.get("last_known_open_price", open_px))
        adopt_time = str(data.get("adoption_time", ""))
        opened_at = str(data.get("opened_at", adopt_time))
        adopted_at = data.get("adopted_at") or (adopt_time if adopt_time else None)

        return cls(
            ticket=int(data.get("ticket", 0)),
            symbol=str(data.get("symbol", "")),
            direction=ot,
            volume=vol,
            open_price=float(data.get("open_price", 0.0)),
            initial_sl=float(data.get("initial_sl", 0.0)),
            current_sl=c_sl,
            initial_tp=float(data.get("initial_tp", 0.0)),
            current_tp=c_tp,
            adoption_time=adopt_time,
            assigned_mode=str(data.get("assigned_mode", "OBSERVE")),
            source=str(data.get("source", "MANUAL")),
            opened_at=opened_at,
            adopted_at=adopted_at,
            ownership=str(data.get("ownership", Ownership.BOT_GUARDIAN.value)),
            last_known_sl=last_sl,
            last_known_tp=last_tp,
            last_known_open_price=last_open_px,
            is_pending=bool(data.get("is_pending", False)),
            pending_order_type=data.get("pending_order_type"),
            plan=dict(data.get("plan", {})),
            grace_until=data.get("grace_until"),
            is_ignored=bool(data.get("is_ignored", False)),
            last_user_activity=data.get("last_user_activity"),
            underwater_alert_sent_at=data.get("underwater_alert_sent_at"),
            initial_volume=init_vol,
            last_bot_sl_update=data.get("last_bot_sl_update"),
            last_bot_tp_update=data.get("last_bot_tp_update"),
            last_bot_update_time=data.get("last_bot_update_time"),
            user_override_detected=bool(data.get("user_override_detected", False)),
            lockout_until=data.get("lockout_until"),
            break_even_applied=bool(data.get("break_even_applied", False)),
            trailing_applied=bool(data.get("trailing_applied", False)),
            last_action=data.get("last_action"),
            add_ons_count=int(data.get("add_ons_count", 0)),
            notes=list(data.get("notes", [])),
            guardian_status=str(data.get("guardian_status", "UNMANAGED")),
            skip_reason_code=data.get("skip_reason_code")
        )


@dataclass
class AdoptionAssessment:
    ticket: int
    symbol: str
    direction: OrderType
    classification: PositionClass
    action: str  # "NONE", "SET_SL", "SET_TP", "SET_SLTP", "BREAK_EVEN", "TRAIL_SL", "CLOSE", "ADD_ON", "ALERT"
    recommended_sl: Optional[float] = None
    recommended_tp: Optional[float] = None
    add_on_volume: Optional[float] = None
    close_volume: Optional[float] = None
    reason: str = ""
    skills_used: List[str] = field(default_factory=list)
    risk_r_current: float = 0.0
    invalidation_level: Optional[float] = None
    source: str = "MANUAL"
    ownership: str = Ownership.BOT_GUARDIAN.value
    risk_pct: float = 0.0
    rr: float = 0.0
    noise_floor: float = 0.0
    is_oversized: bool = False
    is_underwater: bool = False
    is_pending: bool = False
    plan: Dict[str, Any] = field(default_factory=dict)
