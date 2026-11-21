"""
ATLAS V2 - Broker Interface Module
Defines an abstract BaseBroker interface and a concrete PaperBroker implementation.
Allows seamless swapping to live broker implementations in future phases without altering core engine logic.
All paper trades are executed via PaperBroker using Google Sheets as the single source of truth.
"""

from abc import ABC, abstractmethod
from typing import Dict, List, Optional, Any
from datetime import datetime
import logging

from config.settings import CONFIG, TradingConfig
from modules.google_sheets import GoogleSheetsStorage
from modules.paper_trader import PaperTradingEngine

logger = logging.getLogger("ATLAS.BROKER")


class BaseBroker(ABC):
    """
    Abstract Broker Interface.
    Defines the contract for order execution, position queries, and account management.
    """

    @abstractmethod
    def connect(self) -> bool:
        """Establish session/connection with broker."""
        pass

    @abstractmethod
    def get_account_balance(self) -> Dict[str, float]:
        """
        Retrieves current account balances.
        Returns dict with starting_capital, available_cash, total_equity, realized_pnl, etc.
        """
        pass

    @abstractmethod
    def get_positions(self) -> List[Dict[str, Any]]:
        """Returns list of all active open positions."""
        pass

    @abstractmethod
    def place_order(
        self,
        symbol: str,
        quantity: int,
        order_type: str,
        side: str,
        price: Optional[float] = None,
        stop_loss: Optional[float] = None,
        target: Optional[float] = None,
        trade_date: Optional[str] = None
    ) -> Dict[str, Any]:
        """
        Submits an order.
        side: 'BUY' or 'SELL'
        order_type: 'MARKET', 'LIMIT'
        """
        pass

    @abstractmethod
    def cancel_order(self, order_id: str) -> bool:
        """Cancels an existing pending order."""
        pass

    @abstractmethod
    def close_position(
        self,
        symbol: str,
        exit_price: float,
        exit_date: str,
        reason: str
    ) -> Optional[Dict[str, Any]]:
        """Closes an open position."""
        pass


class PaperBroker(BaseBroker):
    """
    Concrete Paper Trading Broker.
    Executes virtual trades using PaperTradingEngine and GoogleSheetsStorage.
    Never connects to real financial institutions or uses real capital.
    """

    def __init__(self, storage: Optional[GoogleSheetsStorage] = None, config: Optional[TradingConfig] = None):
        self.config = config or CONFIG
        self.storage = storage or GoogleSheetsStorage()
        self.engine = PaperTradingEngine(storage=self.storage, config=self.config)
        self.is_connected = False
        self.connect()

    def connect(self) -> bool:
        """Paper broker connection is always active via Google Sheets."""
        self.is_connected = True
        logger.info("PaperBroker connected. Single source of truth: Google Sheets ('%s')", self.config.google_sheet_name)
        return True

    def get_account_balance(self) -> Dict[str, float]:
        """Returns current simulated account balance metrics."""
        state = self.storage.get_portfolio_state()
        return {
            "starting_capital": state["starting_capital"],
            "available_cash": state["available_cash"],
            "total_equity": state["total_equity"],
            "realized_pnl": state["realized_pnl"],
            "unrealized_pnl": state["unrealized_pnl"]
        }

    def get_positions(self) -> List[Dict[str, Any]]:
        """Returns active open virtual positions."""
        return self.storage.get_open_positions()

    def place_order(
        self,
        symbol: str,
        quantity: int,
        order_type: str,
        side: str,
        price: Optional[float] = None,
        stop_loss: Optional[float] = None,
        target: Optional[float] = None,
        trade_date: Optional[str] = None
    ) -> Dict[str, Any]:
        """
        Executes a simulated paper order.
        For BUY orders, calculates stop loss and target if not provided.
        """
        if side.upper() != "BUY":
            raise ValueError(f"PaperBroker place_order currently only supports long BUY entries. Got {side}")

        if quantity <= 0:
            return {"status": "REJECTED", "reason": "Quantity must be greater than zero."}

        exec_date = trade_date or datetime.now().strftime("%Y-%m-%d")
        entry_price = price or 0.0

        if entry_price <= 0:
            # Look up latest close if price not provided
            df = self.storage.get_market_data(symbol)
            if not df.empty:
                entry_price = float(df.iloc[-1]["Close"])
            else:
                return {"status": "REJECTED", "reason": f"No market data available for {symbol}"}

        # Check maximum positions limit
        open_pos = self.storage.get_open_positions()
        if len(open_pos) >= self.config.max_open_positions:
            return {
                "status": "REJECTED",
                "reason": f"Max open positions ({self.config.max_open_positions}) reached."
            }

        # Check duplicate position
        if any(p["symbol"] == symbol for p in open_pos):
            return {
                "status": "REJECTED",
                "reason": f"Position already open for {symbol}."
            }

        cost = entry_price * quantity
        state = self.storage.get_portfolio_state()
        if cost > state["available_cash"]:
            return {
                "status": "REJECTED",
                "reason": f"Insufficient virtual cash (Required: ₹{cost:.2f}, Available: ₹{state['available_cash']:.2f})"
            }

        sl = stop_loss if stop_loss is not None else entry_price * 0.95
        tgt = target if target is not None else entry_price * 1.10

        trade_record = {
            "symbol": symbol,
            "entry_date": exec_date,
            "entry_price": round(entry_price, 2),
            "quantity": quantity,
            "stop_loss": round(sl, 2),
            "target": round(tgt, 2)
        }

        trade_id = self.storage.save_open_position(trade_record)
        trade_record["trade_id"] = trade_id
        trade_record["status"] = "FILLED"

        logger.info("PaperBroker order FILLED: %s Qty=%d @ ₹%.2f (ID: %s)", symbol, quantity, entry_price, trade_id)
        return trade_record

    def cancel_order(self, order_id: str) -> bool:
        """Paper broker does not maintain unexecuted limit queues."""
        logger.info("PaperBroker cancel_order invoked for %s (no-op in market open execution).", order_id)
        return True

    def close_position(
        self,
        symbol: str,
        exit_price: float,
        exit_date: str,
        reason: str
    ) -> Optional[Dict[str, Any]]:
        """Closes an active simulated position."""
        open_positions = self.storage.get_open_positions()
        target_pos = next((p for p in open_positions if p["symbol"] == symbol), None)
        if not target_pos:
            logger.warning("No open position found for symbol %s to close.", symbol)
            return None

        closed = self.engine.execute_exit(
            trade=target_pos,
            exit_price=exit_price,
            exit_date=exit_date,
            reason=reason
        )
        return closed
