import logging
from pathlib import Path
from typing import Optional

from fastapi import HTTPException
from fastapi.responses import HTMLResponse
from openg2p_example_bank_models.models import (
    Account,
    AccountingLog,
    FundBlock,
    InitiatePaymentRequest,
)
from openg2p_fastapi_common.context import dbengine
from openg2p_fastapi_common.controller import BaseController
from pydantic import BaseModel, Field
from sqlalchemy import func
from sqlalchemy.ext.asyncio import async_sessionmaker
from sqlalchemy.future import select

from ..config import Settings

_config = Settings.get_config()
_logger = logging.getLogger(_config.logging_default_logger_name)
_UI_HTML_PATH = Path(__file__).resolve().parent.parent / "ui" / "index.html"


class CreateAccountRequest(BaseModel):
    account_number: str = Field(..., min_length=1, max_length=64)
    account_holder_name: str = Field(..., min_length=1, max_length=128)
    account_currency: str = Field(default="UGX", min_length=1, max_length=16)
    available_balance: float = Field(default=0.0, ge=0.0)
    account_holder_phone: Optional[str] = Field(default=None, max_length=64)
    account_holder_email: Optional[str] = Field(default=None, max_length=128)


class AccountsUIController(BaseController):
    """Serves the local Example Bank web UI and account management endpoints."""

    def __init__(self, **kwargs):
        super().__init__(**kwargs)

        self.router.tags += ["Accounts"]

        self.router.add_api_route(
            "/",
            self.serve_ui,
            methods=["GET"],
            response_class=HTMLResponse,
            include_in_schema=False,
        )
        self.router.add_api_route(
            "/accounts",
            self.list_accounts,
            methods=["GET"],
        )
        self.router.add_api_route(
            "/accounts/{account_number}",
            self.get_account_details,
            methods=["GET"],
        )
        self.router.add_api_route(
            "/accounts",
            self.create_account,
            methods=["POST"],
            status_code=201,
        )
        self.router.add_api_route(
            "/accounts/{account_number}",
            self.delete_account,
            methods=["DELETE"],
        )

    async def serve_ui(self) -> HTMLResponse:
        return HTMLResponse(content=_UI_HTML_PATH.read_text(encoding="utf-8"))

    async def _build_treasury_summary(self, session, treasury_acc: Optional[Account]) -> dict:
        if not treasury_acc:
            return {
                "configured": False,
                "account_number": _config.treasury_account_number or "",
                "programs": [],
            }

        t_num = treasury_acc.account_number
        disbursed_total = (
            await session.execute(
                select(func.coalesce(func.sum(AccountingLog.transaction_amount), 0.0)).where(
                    AccountingLog.account_number == t_num,
                    AccountingLog.debit_credit == "DEBIT",
                )
            )
        ).scalar() or 0.0

        prog_rows = (
            await session.execute(
                select(
                    func.coalesce(InitiatePaymentRequest.narrative_2, "Unspecified").label("program"),
                    func.count(InitiatePaymentRequest.id).label("payment_count"),
                    func.coalesce(func.sum(InitiatePaymentRequest.payment_amount), 0.0).label("total_amount"),
                )
                .where(InitiatePaymentRequest.remitting_account == t_num)
                .group_by(InitiatePaymentRequest.narrative_2)
                .order_by(func.sum(InitiatePaymentRequest.payment_amount).desc())
            )
        ).all()

        programs = [
            {
                "program": row.program or "Unspecified",
                "payment_count": int(row.payment_count or 0),
                "total_amount": float(row.total_amount or 0.0),
            }
            for row in prog_rows
        ]

        blocked = float(treasury_acc.blocked_amount or 0.0)
        remaining = float(treasury_acc.available_balance or 0.0)
        book = float(treasury_acc.book_balance or 0.0)
        total_funded = book + float(disbursed_total)

        return {
            "configured": True,
            "account_number": t_num,
            "account_holder_name": treasury_acc.account_holder_name,
            "currency": treasury_acc.account_currency,
            "total_funded": total_funded,
            "total_disbursed": float(disbursed_total),
            "blocked_amount": blocked,
            "remaining_available": remaining,
            "book_balance": book,
            "programs": programs,
        }

    async def list_accounts(self) -> dict:
        treasury_num = _config.treasury_account_number or ""
        session_maker = async_sessionmaker(dbengine.get(), expire_on_commit=False)
        async with session_maker() as session:
            result = await session.execute(select(Account).order_by(Account.id.asc()))
            rows = result.scalars().all()

            treasury_acc = next((a for a in rows if a.account_number == treasury_num), None)
            treasury_summary = await self._build_treasury_summary(session, treasury_acc)

        accounts = [
            {
                "id": acc.id,
                "account_number": acc.account_number,
                "account_holder_name": acc.account_holder_name,
                "account_currency": acc.account_currency,
                "account_holder_phone": acc.account_holder_phone or "",
                "account_holder_email": acc.account_holder_email or "",
                "book_balance": acc.book_balance,
                "available_balance": acc.available_balance,
                "blocked_amount": acc.blocked_amount or 0.0,
                "active": bool(acc.active),
                "is_treasury": acc.account_number == treasury_num,
                "created_at": acc.created_at.isoformat() if acc.created_at else None,
            }
            for acc in rows
        ]
        accounts.sort(key=lambda a: (0 if a["is_treasury"] else 1, a["account_number"]))

        return {
            "treasury_account_number": treasury_num,
            "treasury_summary": treasury_summary,
            "total_accounts": len(accounts),
            "accounts": accounts,
        }

    async def get_account_details(self, account_number: str) -> dict:
        treasury_num = _config.treasury_account_number or ""
        session_maker = async_sessionmaker(dbengine.get(), expire_on_commit=False)
        async with session_maker() as session:
            acc = (
                (
                    await session.execute(
                        select(Account).where(Account.account_number == account_number)
                    )
                )
                .scalars()
                .first()
            )
            if not acc:
                raise HTTPException(
                    status_code=404,
                    detail=f"Account '{account_number}' not found.",
                )

            tx_rows = (
                (
                    await session.execute(
                        select(AccountingLog)
                        .where(AccountingLog.account_number == account_number)
                        .order_by(AccountingLog.id.desc())
                        .limit(20)
                    )
                )
                .scalars()
                .all()
            )

            block_rows = (
                (
                    await session.execute(
                        select(FundBlock)
                        .where(FundBlock.account_number == account_number)
                        .order_by(FundBlock.id.desc())
                        .limit(20)
                    )
                )
                .scalars()
                .all()
            )

            is_treasury = acc.account_number == treasury_num
            treasury_summary = (
                await self._build_treasury_summary(session, acc) if is_treasury else None
            )

        return {
            "account": {
                "id": acc.id,
                "account_number": acc.account_number,
                "account_holder_name": acc.account_holder_name,
                "account_currency": acc.account_currency,
                "account_holder_phone": acc.account_holder_phone or "",
                "account_holder_email": acc.account_holder_email or "",
                "book_balance": acc.book_balance,
                "available_balance": acc.available_balance,
                "blocked_amount": acc.blocked_amount or 0.0,
                "active": bool(acc.active),
                "is_treasury": is_treasury,
                "created_at": acc.created_at.isoformat() if acc.created_at else None,
                "updated_at": acc.updated_at.isoformat() if acc.updated_at else None,
            },
            "treasury_summary": treasury_summary,
            "transactions": [
                {
                    "reference_no": tx.reference_no,
                    "debit_credit": tx.debit_credit.value if hasattr(tx.debit_credit, "value") else str(tx.debit_credit),
                    "amount": tx.transaction_amount,
                    "currency": tx.transaction_currency,
                    "date": tx.transaction_date.isoformat() if tx.transaction_date else None,
                    "disbursement_id": tx.narrative_1 or "",
                    "cycle": tx.narrative_3 or "",
                }
                for tx in tx_rows
            ],
            "fund_blocks": [
                {
                    "block_reference_no": blk.block_reference_no,
                    "currency": blk.currency,
                    "amount": blk.amount,
                    "amount_released": blk.amount_released or 0.0,
                    "remaining_blocked": max(0.0, float(blk.amount or 0.0) - float(blk.amount_released or 0.0)),
                    "created_at": blk.created_at.isoformat() if blk.created_at else None,
                }
                for blk in block_rows
            ],
        }

    async def create_account(self, request: CreateAccountRequest) -> dict:
        account_number = request.account_number.strip()
        holder_name = request.account_holder_name.strip()
        currency = request.account_currency.strip().upper()
        if not account_number or not holder_name or not currency:
            raise HTTPException(
                status_code=422,
                detail="Account number, holder name, and currency are required.",
            )

        session_maker = async_sessionmaker(dbengine.get(), expire_on_commit=False)
        async with session_maker() as session:
            existing = (
                (
                    await session.execute(
                        select(Account).where(Account.account_number == account_number)
                    )
                )
                .scalars()
                .first()
            )
            if existing:
                raise HTTPException(
                    status_code=409,
                    detail=f"Account '{account_number}' already exists.",
                )

            acc = Account(
                active=True,
                account_number=account_number,
                account_holder_name=holder_name,
                account_currency=currency,
                account_holder_phone=(request.account_holder_phone or "").strip() or None,
                account_holder_email=(request.account_holder_email or "").strip() or None,
                book_balance=float(request.available_balance),
                available_balance=float(request.available_balance),
                blocked_amount=0.0,
            )
            session.add(acc)
            await session.commit()
            await session.refresh(acc)

        _logger.info("Created account %s (%s)", acc.account_number, acc.account_holder_name)
        return {
            "id": acc.id,
            "account_number": acc.account_number,
            "account_holder_name": acc.account_holder_name,
            "account_currency": acc.account_currency,
            "available_balance": acc.available_balance,
            "book_balance": acc.book_balance,
            "blocked_amount": acc.blocked_amount or 0.0,
        }

    async def delete_account(self, account_number: str) -> dict:
        treasury_num = _config.treasury_account_number or ""
        if account_number == treasury_num:
            raise HTTPException(
                status_code=400,
                detail="Cannot delete the configured Treasury account.",
            )

        session_maker = async_sessionmaker(dbengine.get(), expire_on_commit=False)
        async with session_maker() as session:
            acc = (
                (
                    await session.execute(
                        select(Account).where(Account.account_number == account_number)
                    )
                )
                .scalars()
                .first()
            )
            if not acc:
                raise HTTPException(
                    status_code=404,
                    detail=f"Account '{account_number}' not found.",
                )
            await session.delete(acc)
            await session.commit()

        _logger.info("Deleted account %s", account_number)
        return {"status": "deleted", "account_number": account_number}
