"""
models.py — Pydantic models for all collected fields + SQLAlchemy session store.

Two responsibilities:
  1. Pydantic validation — every field has a type, constraint, and validator.
     The agent calls these BEFORE touching the API. If validation fails,
     the error message is returned directly to the user.

  2. SQLAlchemy persistence — SessionStore saves/loads the full agent state
     as JSON in a local SQLite file (payments.db). Every agent turn is saved
     atomically so a crash never loses more than one message.
"""

from __future__ import annotations

import json
import re
from datetime import date, datetime
from typing import Optional

from pydantic import BaseModel, field_validator, model_validator
from sqlalchemy import Column, DateTime, String, Text, create_engine
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from dotenv import load_dotenv
load_dotenv()



#  Pydantic validation models


class AccountIdModel(BaseModel):
    """Validates a raw account ID string."""
    account_id: str

    @field_validator("account_id")
    @classmethod
    def must_match_pattern(cls, v: str) -> str:
        v = re.sub(r"\s+", "", v.strip().upper())   
        if not re.match(r"^ACC\d+$", v):
            raise ValueError(f"'{v}' is not a valid account ID (expected format: ACC1001)")
        return v


class DobModel(BaseModel):
    """
    Validates a DOB string in YYYY-MM-DD format.
    Ensures the date is a real calendar date (handles leap years via Python's
    date() constructor — not guesswork).
    """
    dob: str

    @field_validator("dob")
    @classmethod
    def must_be_real_date(cls, v: str) -> str:
        v = v.strip()
        if not re.match(r"^\d{4}-\d{2}-\d{2}$", v):
            raise ValueError(f"'{v}' is not in YYYY-MM-DD format")
        try:
            y, m, d = map(int, v.split("-"))
            date(y, m, d)   
        except ValueError:
            raise ValueError(f"'{v}' is not a real calendar date")
        return v


class AadhaarLast4Model(BaseModel):
    """Validates that Aadhaar last-4 is exactly 4 digits."""
    aadhaar_last4: str

    @field_validator("aadhaar_last4")
    @classmethod
    def must_be_4_digits(cls, v: str) -> str:
        v = re.sub(r"\s+", "", v.strip())
        if not re.match(r"^\d{4}$", v):
            raise ValueError(f"'{v}' is not a valid Aadhaar last-4 (must be exactly 4 digits)")
        return v


class PincodeModel(BaseModel):
    """Validates that a pincode is exactly 6 digits."""
    pincode: str

    @field_validator("pincode")
    @classmethod
    def must_be_6_digits(cls, v: str) -> str:
        v = re.sub(r"\s+", "", v.strip())
        if not re.match(r"^\d{6}$", v):
            raise ValueError(f"'{v}' is not a valid pincode (must be exactly 6 digits)")
        return v


class AmountModel(BaseModel):
    """
    Validates a payment amount:
      - Must be > 0
      - Must have at most 2 decimal places
      - Must not exceed the account balance
    """
    amount: float
    balance: float

    @model_validator(mode="after")
    def check_amount(self) -> AmountModel:
        a = self.amount
        if a <= 0:
            raise ValueError("Amount must be greater than zero")
        if round(a, 2) != a:
            raise ValueError("Amount must have at most 2 decimal places (e.g., 500.50)")
        if a > self.balance:
            raise ValueError(
                f"₹{a:,.2f} exceeds your outstanding balance of ₹{self.balance:,.2f}"
            )
        return self


class CardModel(BaseModel):
    """
    Validates all card fields before the payment API is called.
    Checks structure only — Luhn and expiry validity are left to the API.
    """
    card_number:    str
    cvv:            str
    expiry_month:   int
    expiry_year:    int
    cardholder_name: str

    @field_validator("card_number")
    @classmethod
    def card_number_digits_only(cls, v: str) -> str:
        v = re.sub(r"[\s\-]", "", v.strip())
        if not re.match(r"^\d{13,19}$", v):
            raise ValueError(
                f"Card number must be 13–19 digits (got {len(v)} after removing spaces/dashes)"
            )
        return v

    @field_validator("cvv")
    @classmethod
    def cvv_digits_only(cls, v: str) -> str:
        v = v.strip()
        if not re.match(r"^\d{3,4}$", v):
            raise ValueError("CVV must be 3 or 4 digits")
        return v

    @field_validator("expiry_month")
    @classmethod
    def valid_month(cls, v: int) -> int:
        if not (1 <= v <= 12):
            raise ValueError(f"Expiry month must be 1–12 (got {v})")
        return v

    @field_validator("expiry_year")
    @classmethod
    def valid_year(cls, v: int) -> int:
        current_year = datetime.now().year
        if v < current_year or v > current_year + 20:
            raise ValueError(
                f"Expiry year {v} looks invalid "
                f"(expected {current_year}–{current_year + 20})"
            )
        return v

    @field_validator("cardholder_name")
    @classmethod
    def name_not_empty(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("Cardholder name cannot be empty")
        return v

    @model_validator(mode="after")
    def card_not_expired(self) -> CardModel:
        now = datetime.now()
        if (self.expiry_year, self.expiry_month) < (now.year, now.month):
            raise ValueError(
                f"Card expired {self.expiry_month:02d}/{self.expiry_year}"
            )
        return self


def validate_account_id(value: str) -> tuple[Optional[str], Optional[str]]:
    """Returns (validated_value, error_message)."""
    try:
        return AccountIdModel(account_id=value).account_id, None
    except Exception as e:
        return None, str(e)


def validate_dob(value: str) -> tuple[Optional[str], Optional[str]]:
    try:
        return DobModel(dob=value).dob, None
    except Exception as e:
        return None, str(e)


def validate_aadhaar_last4(value: str) -> tuple[Optional[str], Optional[str]]:
    try:
        return AadhaarLast4Model(aadhaar_last4=value).aadhaar_last4, None
    except Exception as e:
        return None, str(e)


def validate_pincode(value: str) -> tuple[Optional[str], Optional[str]]:
    try:
        return PincodeModel(pincode=value).pincode, None
    except Exception as e:
        return None, str(e)


def validate_amount(value: float, balance: float) -> tuple[Optional[float], Optional[str]]:
    try:
        return AmountModel(amount=value, balance=balance).amount, None
    except Exception as e:
        return None, str(e)


def validate_card(card: dict) -> tuple[Optional[CardModel], Optional[str]]:
    try:
        return CardModel(**card), None
    except Exception as e:
        return None, str(e)



#  SQLAlchemy persistence


class Base(DeclarativeBase):
    pass


class AgentSessionRow(Base):
    """
    One row per agent session. The entire agent state is serialised to JSON
    in the `state_json` column. This means schema changes only require
    updating the serialisation/deserialisation logic, not adding columns.
    """
    __tablename__ = "agent_sessions"

    session_id  = Column(String(64),  primary_key=True)
    state_json  = Column(Text,        nullable=False)
    created_at  = Column(DateTime,    default=datetime.utcnow)
    updated_at  = Column(DateTime,    default=datetime.utcnow, onupdate=datetime.utcnow)



_engine = None
_SessionFactory = None


def _get_session_factory(db_url: str = "sqlite:///payments.db") -> sessionmaker:
    global _engine, _SessionFactory
    if _SessionFactory is None:
        _engine = create_engine(db_url, echo=False)
        Base.metadata.create_all(_engine)
        _SessionFactory = sessionmaker(bind=_engine)
    return _SessionFactory


class SessionStore:
    """
    Thin wrapper around SQLAlchemy for saving and loading agent state.

    Usage:
        store = SessionStore()

        # Save state after every turn
        store.save(session_id, state_dict)

        # Load state when resuming
        state_dict = store.load(session_id)   # None if not found

        # Clean up after session ends
        store.delete(session_id)
    """

    def __init__(self, db_url: str = "sqlite:///payments.db"):
        self._factory = _get_session_factory(db_url)

    def save(self, session_id: str, state: dict) -> None:
        """Upsert the full agent state for this session."""
        with Session(self._factory.kw["bind"]) as db:
            row = db.get(AgentSessionRow, session_id)
            now = datetime.utcnow()
            if row is None:
                row = AgentSessionRow(
                    session_id=session_id,
                    state_json=json.dumps(state, default=str),
                    created_at=now,
                    updated_at=now,
                )
                db.add(row)
            else:
                row.state_json = json.dumps(state, default=str)
                row.updated_at = now
            db.commit()

    def load(self, session_id: str) -> Optional[dict]:
        """Return the saved state dict, or None if session not found."""
        with Session(self._factory.kw["bind"]) as db:
            row = db.get(AgentSessionRow, session_id)
            if row is None:
                return None
            return json.loads(row.state_json)

    def delete(self, session_id: str) -> None:
        """Remove a completed/expired session."""
        with Session(self._factory.kw["bind"]) as db:
            row = db.get(AgentSessionRow, session_id)
            if row:
                db.delete(row)
                db.commit()

    def list_active(self) -> list[dict]:
        """Return all saved sessions (id + timestamps) for debugging."""
        with Session(self._factory.kw["bind"]) as db:
            rows = db.query(AgentSessionRow).all()
            return [
                {
                    "session_id": r.session_id,
                    "created_at": str(r.created_at),
                    "updated_at": str(r.updated_at),
                }
                for r in rows
            ]
