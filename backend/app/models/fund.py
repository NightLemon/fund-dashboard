from datetime import datetime

from sqlalchemy import Boolean, Float, Integer, String, Text, DateTime, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base


class Fund(Base):
    __tablename__ = "funds"

    code: Mapped[str] = mapped_column(String(10), primary_key=True)
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    fund_type: Mapped[str | None] = mapped_column(String(50))
    tracking_index_secid: Mapped[str | None] = mapped_column(String(20))
    tracking_index_name: Mapped[str | None] = mapped_column(String(50))
    added_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)


class FundHolding(Base):
    __tablename__ = "fund_holdings"
    __table_args__ = (
        UniqueConstraint("fund_code", "quarter", "stock_code"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    fund_code: Mapped[str] = mapped_column(String(10), nullable=False, index=True)
    quarter: Mapped[str] = mapped_column(String(20), nullable=False)
    stock_code: Mapped[str] = mapped_column(String(10), nullable=False)
    stock_name: Mapped[str] = mapped_column(String(50), nullable=False)
    weight_pct: Mapped[float] = mapped_column(Float, nullable=False)
    shares_held: Mapped[float | None] = mapped_column(Float)
    market_value: Mapped[float | None] = mapped_column(Float)
    fetched_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)


class FundNAVHistory(Base):
    __tablename__ = "fund_nav_history"
    __table_args__ = (
        UniqueConstraint("fund_code", "nav_date"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    fund_code: Mapped[str] = mapped_column(String(10), nullable=False, index=True)
    nav_date: Mapped[str] = mapped_column(String(10), nullable=False)
    unit_nav: Mapped[float] = mapped_column(Float, nullable=False)
    cumulative_nav: Mapped[float | None] = mapped_column(Float)
    daily_change_pct: Mapped[float | None] = mapped_column(Float)
    fetched_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)


class EstimationSnapshot(Base):
    __tablename__ = "estimation_snapshots"
    __table_args__ = (
        UniqueConstraint("fund_code", "snapshot_time"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    fund_code: Mapped[str] = mapped_column(String(10), nullable=False, index=True)
    snapshot_time: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    estimated_nav: Mapped[float] = mapped_column(Float, nullable=False)
    estimated_change_pct: Mapped[float] = mapped_column(Float, nullable=False)
    base_nav: Mapped[float] = mapped_column(Float, nullable=False)


class UserPosition(Base):
    __tablename__ = "user_positions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    fund_code: Mapped[str] = mapped_column(String(10), nullable=False, unique=True)
    shares: Mapped[float] = mapped_column(Float, nullable=False)
    avg_cost: Mapped[float] = mapped_column(Float, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now, onupdate=datetime.now)
