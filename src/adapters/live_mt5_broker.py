"""
Live MT5 Broker Adapter.
Wraps the low-level BridgeClient to communicate with PythonBridgeEA.mq5 via TCP socket,
and provides native fallback directly to MetaTrader5 Python API when running locally.
"""

from __future__ import annotations
from datetime import datetime, timezone
import os
import sys
from typing import Dict, List, Optional, Any

from src.adapters.broker_interface import BrokerAdapter, TradeRequest, OrderResult
from src.core.contracts import AccountInfo, Position, PendingOrder, Candle, OrderType
from src.execution.bridge_client import BridgeClient


class LiveMT5Broker(BrokerAdapter):
    """
    MT5 Broker implementation of BrokerAdapter.
    Supports both:
    1. Communication via BridgeClient (TCP socket to PythonBridgeEA).
    2. Direct communication via native MetaTrader5 Python package.
    """

    def __init__(self, bridge_client: Optional[BridgeClient] = None):
        self.bridge = bridge_client
        self._mt5_initialized = False

    def _ensure_direct_mt5(self) -> bool:
        # The Ubuntu/Wine account runtime must execute exclusively through its
        # account-bound MQL5 TCP bridge. Never attempt native MT5 Python fallback.
        if os.getenv("IEA_BRIDGE_ONLY", "false").lower() in ("1", "true", "yes") or sys.platform != "win32":
            return False
        try:
            import MetaTrader5 as mt5
            if not self._mt5_initialized:
                if mt5.initialize():
                    self._mt5_initialized = True
                else:
                    return False
            return True
        except Exception:
            return False

    def ping(self) -> bool:
        if self.bridge is not None:
            return self.bridge.ping()
        if self._ensure_direct_mt5():
            import MetaTrader5 as mt5
            ti = mt5.terminal_info()
            return bool(ti and ti.connected)
        return False

    def is_connected(self) -> bool:
        if self.bridge is not None:
            return self.bridge.is_connected()
        if self._ensure_direct_mt5():
            import MetaTrader5 as mt5
            ti = mt5.terminal_info()
            return bool(ti and ti.connected)
        return False

    def get_symbol_info(self, symbol: str) -> Optional[SymbolInfo]:
        if self.bridge is not None:
            return None
        if not self._ensure_direct_mt5():
            return None
        import MetaTrader5 as mt5
        from src.manual_mgmt.classifier import clean_base_symbol
        raw = mt5.symbol_info(symbol)
        if raw is None:
            matches = [s for s in (mt5.symbols_get() or []) if clean_base_symbol(str(getattr(s, "name", ""))) == clean_base_symbol(symbol)]
            raw = matches[0] if matches else None
            symbol = str(getattr(raw, "name", symbol)) if raw else symbol
        if raw is None:
            return None
        tick = mt5.symbol_info_tick(symbol)
        point = float(getattr(raw, "point", 0.00001) or 0.00001)
        return SymbolInfo(
            symbol=symbol, digits=int(getattr(raw, "digits", 5)), point=point,
            tick_size=float(getattr(raw, "trade_tick_size", point) or point),
            tick_value=float(getattr(raw, "trade_tick_value", 1.0) or 1.0),
            contract_size=float(getattr(raw, "trade_contract_size", 100000.0) or 100000.0),
            min_lot=float(getattr(raw, "volume_min", 0.01)), max_lot=float(getattr(raw, "volume_max", 100.0)),
            lot_step=float(getattr(raw, "volume_step", 0.01)), spread=float(getattr(raw, "spread", 0.0)),
            ask=float(getattr(tick, "ask", 0.0)) if tick else 0.0,
            bid=float(getattr(tick, "bid", 0.0)) if tick else 0.0,
            stops_level=int(getattr(raw, "trade_stops_level", 0)),
            freeze_level=int(getattr(raw, "trade_freeze_level", 0)),
        )

    def get_account_info(self) -> AccountInfo:
        if self.bridge is not None:
            return self.bridge.get_account_info()
        if self._ensure_direct_mt5():
            import MetaTrader5 as mt5
            acc = mt5.account_info()
            term = mt5.terminal_info() if hasattr(mt5, "terminal_info") else None
            if acc:
                curr = str(acc.currency)
                bal = float(acc.balance)
                eq = float(acc.equity)
                trade_mode_val = "REAL" if int(getattr(acc, "trade_mode", 0)) == 2 else ("CONTEST" if int(getattr(acc, "trade_mode", 0)) == 1 else "DEMO")
                return AccountInfo(
                    account_number=int(acc.login),
                    currency=curr,
                    raw_currency=curr,
                    balance=bal,
                    raw_balance=bal,
                    equity=eq,
                    raw_equity=eq,
                    margin=float(acc.margin),
                    free_margin=float(acc.margin_free),
                    margin_level=float(acc.margin_level) if acc.margin > 0 else 10000.0,
                    leverage=int(acc.leverage),
                    broker_server=str(getattr(acc, "server", "") or ""),
                    company=str(getattr(acc, "company", "") or getattr(term, "company", "") or ""),
                    trade_mode=trade_mode_val,
                    trading_enabled=bool(getattr(acc, "trade_allowed", False)),
                )
        return AccountInfo()

    def get_positions(self, symbol: Optional[str] = None) -> List[Position]:
        if self.bridge is not None:
            positions = self.bridge.get_positions()
            if symbol:
                return [p for p in positions if p.symbol == symbol]
            return positions
        if self._ensure_direct_mt5():
            import MetaTrader5 as mt5
            from src.core.symbol_universe import get_symbol_universe
            universe = get_symbol_universe()
            acc_info = self.get_account_info()
            raw_pos = mt5.positions_get(symbol=symbol) if symbol else mt5.positions_get()
            if not raw_pos:
                return []
            positions: List[Position] = []
            for p in raw_pos:
                ot = OrderType.BUY if p.type == 0 else OrderType.SELL
                canon = universe.get_canonical_symbol(str(p.symbol)) or str(p.symbol)
                positions.append(
                    Position(
                        ticket=int(p.ticket),
                        symbol=str(p.symbol),
                        canonical_symbol=canon,
                        order_type=ot,
                        volume=float(p.volume),
                        open_price=float(p.price_open),
                        current_price=float(p.price_current),
                        stop_loss=float(p.sl),
                        take_profit=float(p.tp),
                        profit=float(p.profit),
                        swap=float(getattr(p, "swap", 0.0) or 0.0),
                        commission=float(getattr(p, "commission", 0.0) or 0.0),
                        account_type=acc_info.account_type,
                        denomination_factor=acc_info.denomination_factor,
                        broker_identity=f"{acc_info.broker_server}:{acc_info.account_number}",
                        magic=int(p.magic),
                        comment=str(p.comment),
                        open_time=datetime.fromtimestamp(p.time - int(getattr(self.bridge, "broker_utc_offset", 0)), timezone.utc) if p.time else datetime.now(timezone.utc),
                    )
                )
            return positions
        return []

    def get_pending_orders(self, symbol: Optional[str] = None) -> List[PendingOrder]:
        if self.bridge is not None:
            try:
                res = self.bridge.send_request({"action": "ORDERS"})
                if not isinstance(res, dict) or res.get("status") != "SUCCESS":
                    return []
                orders: List[PendingOrder] = []
                for item in res.get("data", []):
                    try:
                        ot_str = str(item.get("type", "BUY_LIMIT")).upper()
                        ot = OrderType(ot_str) if ot_str in OrderType._value2member_map_ else OrderType.BUY_LIMIT
                        sym = str(item.get("symbol", ""))
                        if symbol and sym != symbol:
                            continue
                        orders.append(
                            PendingOrder(
                                ticket=int(item.get("ticket", 0)),
                                symbol=sym,
                                order_type=ot,
                                volume=float(item.get("volume", 0.0)),
                                open_price=float(item.get("price", 0.0)),
                                stop_loss=float(item.get("sl", 0.0)),
                                take_profit=float(item.get("tp", 0.0)),
                                current_price=float(item.get("price", 0.0)),
                                magic=int(item.get("magic", 0)),
                                comment=str(item.get("comment", "")),
                            )
                        )
                    except Exception:
                        continue
                return orders
            except Exception:
                return []
        if self._ensure_direct_mt5():
            import MetaTrader5 as mt5
            raw_orders = mt5.orders_get(symbol=symbol) if symbol else mt5.orders_get()
            if not raw_orders:
                return []
            type_map = {
                getattr(mt5, "ORDER_TYPE_BUY_LIMIT", 2): OrderType.BUY_LIMIT,
                getattr(mt5, "ORDER_TYPE_SELL_LIMIT", 3): OrderType.SELL_LIMIT,
                getattr(mt5, "ORDER_TYPE_BUY_STOP", 4): OrderType.BUY_STOP,
                getattr(mt5, "ORDER_TYPE_SELL_STOP", 5): OrderType.SELL_STOP,
            }
            orders = []
            for o in raw_orders:
                ot = type_map.get(int(o.type), OrderType.BUY_LIMIT)
                orders.append(
                    PendingOrder(
                        ticket=int(o.ticket),
                        symbol=str(o.symbol),
                        order_type=ot,
                        volume=float(o.volume_current),
                        open_price=float(o.price_open),
                        stop_loss=float(o.sl),
                        take_profit=float(o.tp),
                        current_price=float(getattr(o, "price_current", o.price_open)),
                        magic=int(o.magic),
                        comment=str(o.comment),
                        position_id=int(getattr(o, "position_id", 0) or 0),
                        reason=getattr(o, "reason", None),
                    )
                )
            return orders
        return []

    def get_rates(self, symbol: str, timeframe: str, count: int) -> List[Candle]:
        if self.bridge is not None:
            res = self.bridge.get_rates(symbol=symbol, timeframe=timeframe, count=count)
            if not isinstance(res, dict) or res.get("status") != "SUCCESS":
                return []
            data = res.get("data", [])
            candles: List[Candle] = []
            for item in data:
                try:
                    t_val = item.get("time")
                    if isinstance(t_val, str):
                        t = datetime.fromisoformat(t_val)
                    elif isinstance(t_val, (int, float)):
                        t = datetime.fromtimestamp(t_val - int(getattr(self.bridge, "broker_utc_offset", 0)), timezone.utc)
                    else:
                        t = datetime.now(timezone.utc)
                    candles.append(
                        Candle(
                            time=t,
                            open=float(item.get("open", 0.0)),
                            high=float(item.get("high", 0.0)),
                            low=float(item.get("low", 0.0)),
                            close=float(item.get("close", 0.0)),
                            tick_volume=int(item.get("tick_volume", 0)),
                            spread=int(item.get("spread", 0)),
                            complete=bool(item.get("complete", True)),
                        )
                    )
                except Exception:
                    continue
            return candles

        if self._ensure_direct_mt5():
            import MetaTrader5 as mt5
            tf_map = {
                "M1": mt5.TIMEFRAME_M1,
                "M5": mt5.TIMEFRAME_M5,
                "M15": mt5.TIMEFRAME_M15,
                "H1": mt5.TIMEFRAME_H1,
                "D1": mt5.TIMEFRAME_D1,
            }
            tf = tf_map.get(timeframe.upper(), mt5.TIMEFRAME_M1)
            rates = mt5.copy_rates_from_pos(symbol, tf, 0, count)
            if rates is None:
                return []
            candles = []
            for r in rates:
                candles.append(
                    Candle(
                        time=datetime.fromtimestamp(r.get("time_utc", r["time"]), timezone.utc),
                        open=float(r["open"]),
                        high=float(r["high"]),
                        low=float(r["low"]),
                        close=float(r["close"]),
                        tick_volume=int(r["tick_volume"]),
                        spread=int(r["spread"]),
                        complete=True,
                    )
                )
            return candles
        return []

    def send_order(self, request: TradeRequest) -> OrderResult:
        from src.core.symbol_universe import get_symbol_universe
        sym_ok, sym_reason = get_symbol_universe().validate_or_reject(request.symbol)
        if not sym_ok:
            msg = sym_reason or f"INSTRUMENT_NOT_ALLOWED: {request.symbol} is excluded from the trading universe. Only XAUUSD and BTCUSD are permitted."
            return OrderResult(
                success=False,
                ticket=0,
                deal=0,
                price=request.price,
                volume=request.volume,
                retcode=10016,
                comment=request.comment,
                error_message=msg,
                raw_response={"status": "ERROR", "retcode": 10016, "message": msg},
            )

        if self.bridge is not None:
            ot = OrderType.BUY if request.action.upper() == "BUY" else OrderType.SELL
            res = self.bridge.execute_trade(
                symbol=request.symbol,
                order_type=ot,
                volume=request.volume,
                stop_loss=request.sl,
                take_profit=request.tp,
                price=request.price,
                magic=request.magic,
                comment=request.comment
            )
            success = res.get("status") == "SUCCESS"
            return OrderResult(
                success=success,
                ticket=int(res.get("ticket", 0)),
                deal=int(res.get("deal", 0)),
                price=float(res.get("price", request.price)),
                volume=request.volume,
                retcode=int(res.get("retcode", 10009 if success else 10004)),
                comment=request.comment,
                error_message="" if success else str(res.get("message", "Unknown MT5 execution error")),
                raw_response=res
            )

        if self._ensure_direct_mt5():
            import MetaTrader5 as mt5
            action_type = mt5.ORDER_TYPE_BUY if request.action.upper() == "BUY" else mt5.ORDER_TYPE_SELL
            price = request.price
            if price <= 0:
                tick = mt5.symbol_info_tick(request.symbol)
                if tick:
                    price = tick.ask if request.action.upper() == "BUY" else tick.bid

            req_dict = {
                "action": mt5.TRADE_ACTION_DEAL,
                "symbol": request.symbol,
                "volume": float(request.volume),
                "type": action_type,
                "price": float(price),
                "sl": float(request.sl),
                "tp": float(request.tp),
                "deviation": int(request.deviation),
                "magic": int(request.magic),
                "comment": str(request.comment),
                "type_time": mt5.ORDER_TIME_GTC,
            }

            sym_info = mt5.symbol_info(request.symbol)
            if sym_info:
                filling_mode = sym_info.filling_mode
                if filling_mode & 2:
                    req_dict["type_filling"] = mt5.ORDER_FILLING_IOC
                elif filling_mode & 1:
                    req_dict["type_filling"] = mt5.ORDER_FILLING_FOK
                else:
                    req_dict["type_filling"] = mt5.ORDER_FILLING_RETURN
            else:
                req_dict["type_filling"] = mt5.ORDER_FILLING_IOC

            result = mt5.order_send(req_dict)
            if result is None:
                err = mt5.last_error()
                return OrderResult(
                    success=False,
                    ticket=0,
                    error_message=f"mt5.order_send returned None: {err}",
                    raw_response={"error": err},
                )
            success = result.retcode in (mt5.TRADE_RETCODE_DONE, getattr(mt5, "TRADE_RETCODE_PLACED", 10008))
            return OrderResult(
                success=success,
                ticket=int(result.order),
                deal=int(result.deal),
                price=float(result.price),
                volume=float(result.volume),
                retcode=int(result.retcode),
                comment=str(result.comment),
                error_message="" if success else f"MT5 Retcode: {result.retcode} ({result.comment})",
                raw_response={"retcode": result.retcode, "comment": result.comment},
            )

        return OrderResult(success=False, error_message="No bridge client and MT5 initialization failed.")

    def modify_order(self, ticket: int, sl: float, tp: float) -> OrderResult:
        if self.bridge is not None:
            res = self.bridge.modify_order(ticket=ticket, sl=sl, tp=tp)
            success = res.get("status") == "SUCCESS"
            return OrderResult(
                success=success,
                ticket=ticket,
                error_message="" if success else str(res.get("message", "Modify failed")),
                raw_response=res
            )
        if self._ensure_direct_mt5():
            import MetaTrader5 as mt5
            positions = mt5.positions_get(ticket=ticket)
            if positions:
                pos = positions[0]
                req_dict = {
                    "action": mt5.TRADE_ACTION_SLTP,
                    "position": int(ticket),
                    "symbol": pos.symbol,
                    "sl": float(sl),
                    "tp": float(tp),
                }
            else:
                orders = mt5.orders_get(ticket=ticket)
                if not orders:
                    return OrderResult(success=False, ticket=ticket, error_message=f"Position or order {ticket} not found.")
                ord_obj = orders[0]
                req_dict = {
                    "action": mt5.TRADE_ACTION_MODIFY,
                    "order": int(ticket),
                    "symbol": ord_obj.symbol,
                    "price": float(ord_obj.price_open),
                    "sl": float(sl),
                    "tp": float(tp),
                }
            result = mt5.order_send(req_dict)
            if result is None:
                err = mt5.last_error()
                return OrderResult(success=False, ticket=ticket, error_message=f"Modify returned None: {err}")
            success = result.retcode == mt5.TRADE_RETCODE_DONE
            return OrderResult(
                success=success,
                ticket=int(result.order),
                deal=int(result.deal),
                retcode=int(result.retcode),
                comment=str(result.comment),
                error_message="" if success else f"Modify Retcode: {result.retcode} ({result.comment})",
                raw_response={"retcode": result.retcode, "comment": result.comment},
            )
        return OrderResult(success=False, ticket=ticket, error_message="No bridge and MT5 direct failed.")

    def cancel_order(self, ticket: int) -> OrderResult:
        if self.bridge is not None:
            res = self.bridge.cancel_order(ticket=ticket)
            success = res.get("status") == "SUCCESS"
            return OrderResult(
                success=success,
                ticket=ticket,
                error_message="" if success else str(res.get("message", "Cancel failed")),
                raw_response=res
            )
        return OrderResult(success=False, ticket=ticket, error_message="Cancel pending orders not supported directly.")

    def close_position(self, ticket: int, volume: Optional[float] = None) -> OrderResult:
        if self.bridge is not None:
            res = self.bridge.close_position(ticket=ticket, volume=volume)
            success = res.get("status") == "SUCCESS"
            return OrderResult(
                success=success,
                ticket=ticket,
                error_message="" if success else str(res.get("message", "Close failed")),
                raw_response=res
            )

        if self._ensure_direct_mt5():
            import MetaTrader5 as mt5
            positions = mt5.positions_get(ticket=ticket)
            if not positions:
                return OrderResult(success=False, ticket=ticket, error_message=f"Position {ticket} not found.")
            pos = positions[0]
            close_type = mt5.ORDER_TYPE_SELL if pos.type == mt5.ORDER_TYPE_BUY else mt5.ORDER_TYPE_BUY
            tick = mt5.symbol_info_tick(pos.symbol)
            if not tick:
                return OrderResult(success=False, ticket=ticket, error_message=f"Could not get tick for {pos.symbol}")
            close_price = tick.bid if close_type == mt5.ORDER_TYPE_SELL else tick.ask
            close_vol = volume if volume and volume > 0 else pos.volume

            req_dict = {
                "action": mt5.TRADE_ACTION_DEAL,
                "position": int(ticket),
                "symbol": pos.symbol,
                "volume": float(close_vol),
                "type": close_type,
                "price": float(close_price),
                "deviation": 20,
                "magic": int(pos.magic),
                "comment": "CLOSE_POSITION",
                "type_time": mt5.ORDER_TIME_GTC,
            }
            sym_info = mt5.symbol_info(pos.symbol)
            if sym_info:
                filling_mode = sym_info.filling_mode
                if filling_mode & 2:
                    req_dict["type_filling"] = mt5.ORDER_FILLING_IOC
                elif filling_mode & 1:
                    req_dict["type_filling"] = mt5.ORDER_FILLING_FOK
                else:
                    req_dict["type_filling"] = mt5.ORDER_FILLING_RETURN
            else:
                req_dict["type_filling"] = mt5.ORDER_FILLING_IOC

            result = mt5.order_send(req_dict)
            if result is None:
                err = mt5.last_error()
                return OrderResult(success=False, ticket=ticket, error_message=f"Close order_send returned None: {err}")
            success = result.retcode == mt5.TRADE_RETCODE_DONE
            return OrderResult(
                success=success,
                ticket=int(result.order),
                deal=int(result.deal),
                price=float(result.price),
                volume=float(result.volume),
                retcode=int(result.retcode),
                comment=str(result.comment),
                error_message="" if success else f"Close Retcode: {result.retcode} ({result.comment})",
                raw_response={"retcode": result.retcode, "comment": result.comment},
            )
        return OrderResult(success=False, ticket=ticket, error_message="No bridge and MT5 direct failed.")
