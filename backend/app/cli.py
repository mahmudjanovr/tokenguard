"""Administrative CLI for secure admin bootstrap and idempotent pricing seeding.

Usage:
    TOKENGUARD_ADMIN_PASSWORD='...' python -m app.cli bootstrap-admin --email admin@example.com
    python -m app.cli seed-pricing --file seeds/pricing.example.json --actor-email admin@example.com
"""

import argparse
import asyncio
import getpass
import json
import os
import re
import sys
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import AsyncSessionLocal, engine
from app.core.security import hash_password
from app.db.models import User
from app.modules.audit.service import record_audit_event
from app.modules.gateway.recovery import (
    list_uncertain_requests,
    reconcile_interrupted_gateway_state,
    reconcile_uncertain_request,
)
from app.modules.pricing.schemas import ModelPricingCreateRequest
from app.modules.pricing.service import (
    DuplicatePricingError,
    InvalidPricingIntervalError,
    OverlappingPricingError,
    create_pricing,
)

_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_MIN_PASSWORD_LENGTH = 12


@dataclass(frozen=True)
class BootstrapAdminResult:
    """Outcome of running bootstrap_admin."""

    action: str  # "created" | "promoted" | "unchanged"
    email: str


@dataclass(frozen=True)
class SeedPricingResult:
    """Outcome summary of running seed_pricing_from_file."""

    created: int
    skipped: int


async def bootstrap_admin(
    db: AsyncSession,
    *,
    email: str,
    password: str | None = None,
    full_name: str | None = None,
) -> BootstrapAdminResult:
    """Create the initial admin account or promote an existing user idempotently."""
    normalized_email = email.strip().lower()
    if not _EMAIL_RE.match(normalized_email):
        raise ValueError("Invalid email address")

    existing = await db.scalar(select(User).where(User.email == normalized_email))
    if existing is not None:
        if existing.is_admin:
            return BootstrapAdminResult(action="unchanged", email=normalized_email)
        existing.is_admin = True
        existing.is_active = True
        await record_audit_event(
            db,
            event_type="admin.promoted",
            user_id=existing.id,
            resource_type="user",
            resource_id=str(existing.id),
            metadata={"email": normalized_email},
        )
        await db.commit()
        return BootstrapAdminResult(action="promoted", email=normalized_email)

    if not password or len(password) < _MIN_PASSWORD_LENGTH:
        raise ValueError(
            f"Admin password must be at least {_MIN_PASSWORD_LENGTH} characters "
            "(provide via TOKENGUARD_ADMIN_PASSWORD or interactive prompt)"
        )

    user = User(
        email=normalized_email,
        password_hash=hash_password(password),
        full_name=full_name.strip() if full_name else None,
        is_active=True,
        is_admin=True,
    )
    db.add(user)
    await db.flush()
    await record_audit_event(
        db,
        event_type="admin.bootstrapped",
        user_id=user.id,
        resource_type="user",
        resource_id=str(user.id),
        metadata={"email": normalized_email},
    )
    await db.commit()
    return BootstrapAdminResult(action="created", email=normalized_email)


async def seed_pricing_from_file(
    db: AsyncSession,
    *,
    file_path: Path,
    actor_email: str,
) -> SeedPricingResult:
    """Load model pricing records from a JSON file and insert new entries idempotently."""
    if not file_path.is_file():
        raise FileNotFoundError(f"Pricing seed file not found: {file_path}")

    normalized_actor = actor_email.strip().lower()
    actor = await db.scalar(select(User).where(User.email == normalized_actor))
    if actor is None or not actor.is_admin or not actor.is_active:
        raise PermissionError("Actor must be an active administrator account")

    try:
        raw_data: Any = json.loads(file_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ValueError(f"Invalid JSON in pricing seed file: {exc.msg}") from exc

    if not isinstance(raw_data, list):
        raise ValueError("Pricing seed JSON must be a list of pricing objects")

    payloads: list[ModelPricingCreateRequest] = []
    for idx, item in enumerate(raw_data):
        try:
            payloads.append(ModelPricingCreateRequest.model_validate(item))
        except ValidationError as exc:
            raise ValueError(f"Invalid pricing entry at index {idx}: {exc}") from exc

    created = 0
    skipped = 0
    for payload in payloads:
        try:
            await create_pricing(db, payload=payload, actor_user_id=actor.id)
            created += 1
        except (DuplicatePricingError, OverlappingPricingError):
            skipped += 1
        except InvalidPricingIntervalError as exc:
            raise ValueError(str(exc)) from exc

    return SeedPricingResult(created=created, skipped=skipped)


def _resolve_admin_password() -> str | None:
    env_pw = os.getenv("TOKENGUARD_ADMIN_PASSWORD")
    if env_pw:
        return env_pw
    if sys.stdin.isatty():
        return getpass.getpass("Admin password (min 12 chars): ")
    return None


async def _run_cli(args: argparse.Namespace) -> int:
    try:
        async with AsyncSessionLocal() as db:
            if args.command == "bootstrap-admin":
                password = _resolve_admin_password()
                result = await bootstrap_admin(
                    db,
                    email=args.email,
                    password=password,
                    full_name=args.full_name,
                )
                print(f"Admin bootstrap complete ({result.action}): {result.email}")
                return 0

            if args.command == "seed-pricing":
                seed_result = await seed_pricing_from_file(
                    db,
                    file_path=Path(args.file),
                    actor_email=args.actor_email,
                )
                print(
                    f"Pricing seed complete: {seed_result.created} created, "
                    f"{seed_result.skipped} skipped."
                )
                return 0

            if args.command == "reconcile-gateway":
                report = await reconcile_interrupted_gateway_state(db)
                print(
                    "Gateway reconciliation complete: "
                    f"uncertain_idempotency={report.idempotency_marked_uncertain}, "
                    f"abandoned_pre_dispatch={report.idempotency_deleted_abandoned_pre_dispatch}, "
                    f"expired_idempotency={report.idempotency_deleted_expired}, "
                    f"expired_reservations={report.budget_reservations_expired}, "
                    f"uncertain_reservations={report.budget_reservations_marked_uncertain}."
                )
                return 0

            if args.command == "list-uncertain":
                items = await list_uncertain_requests(
                    db,
                    limit=args.limit,
                    offset=args.offset,
                )
                payload = [
                    {
                        "request_token": item.request_token,
                        "user_id": str(item.user_id),
                        "gateway_key_id": str(item.gateway_key_id)
                        if item.gateway_key_id is not None
                        else None,
                        "reservation_count": item.reservation_count,
                        "budget_ids": [str(bid) for bid in item.budget_ids],
                        "reserved_amount": str(item.reserved_amount),
                        "dispatched_at": item.dispatched_at.isoformat()
                        if item.dispatched_at is not None
                        else None,
                        "age_seconds": item.age_seconds,
                    }
                    for item in items
                ]
                print(json.dumps(payload, indent=2))
                return 0

            if args.command == "reconcile-uncertain":
                parsed_cost: Decimal | None = None
                if args.actual_cost is not None:
                    raw_cost = args.actual_cost.strip()
                    try:
                        parsed_cost = Decimal(raw_cost)
                    except InvalidOperation as exc:
                        raise ValueError("actual-cost must be a valid decimal number") from exc
                op_result = await reconcile_uncertain_request(
                    db,
                    request_token=args.request_token,
                    outcome=args.outcome,
                    operator=args.operator,
                    actual_cost=parsed_cost,
                    currency=args.currency,
                    provider=args.provider,
                    model_name=args.model,
                    reason=args.reason,
                    dry_run=args.dry_run,
                )
                if op_result.dry_run:
                    status_note = (
                        "dry_run:already_reconciled"
                        if op_result.already_reconciled
                        else "dry_run:would_update"
                    )
                else:
                    status_note = (
                        "already_reconciled" if op_result.already_reconciled else "updated"
                    )
                print(
                    f"Uncertain request reconciliation ({status_note}): "
                    f"token={op_result.request_token}, outcome={op_result.outcome}, "
                    f"operator={args.operator}, "
                    f"reservations_updated={op_result.updated_reservations}, "
                    f"usage_log_id={op_result.usage_log_id}, "
                    f"actual_cost={op_result.actual_cost}."
                )
                return 0
    finally:
        await engine.dispose()
    return 1


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m app.cli", description="TokenGuard Admin CLI")
    sub = parser.add_subparsers(dest="command", required=True)

    p_admin = sub.add_parser(
        "bootstrap-admin",
        help="Create initial admin (password via TOKENGUARD_ADMIN_PASSWORD or prompt) or promote",
    )
    p_admin.add_argument("--email", required=True, help="Administrator email address")
    p_admin.add_argument("--full-name", default=None, help="Optional display name")

    p_seed = sub.add_parser(
        "seed-pricing",
        help="Idempotently seed model pricing records from an external JSON file",
    )
    p_seed.add_argument("--file", required=True, help="Path to JSON array of pricing records")
    p_seed.add_argument(
        "--actor-email",
        required=True,
        help="Email of an existing active admin account for audit attribution",
    )

    sub.add_parser(
        "reconcile-gateway",
        help="Reconcile abandoned gateway idempotency leases and stale budget reservations",
    )

    p_list = sub.add_parser(
        "list-uncertain",
        help="Read-only listing of unresolved uncertain gateway requests for operator review",
    )
    p_list.add_argument(
        "--limit",
        type=int,
        default=50,
        help="Maximum uncertain requests to display (1-500, default 50)",
    )
    p_list.add_argument(
        "--offset",
        type=int,
        default=0,
        help="Pagination offset (default 0)",
    )

    p_rec = sub.add_parser(
        "reconcile-uncertain",
        help="Apply an explicit operator decision (finalized or released) to an uncertain request",
    )
    p_rec.add_argument(
        "--request-token",
        required=True,
        help="BudgetReservation request_token identifying the uncertain gateway request",
    )
    p_rec.add_argument(
        "--outcome",
        required=True,
        choices=("finalized", "released"),
        help="Confirmed provider outcome: 'finalized' (charged) or 'released' (no charge)",
    )
    p_rec.add_argument(
        "--operator",
        required=True,
        help="Operator identifier recorded for audit attribution (not cryptographic auth)",
    )
    p_rec.add_argument(
        "--actual-cost",
        default=None,
        help="Confirmed Decimal cost charged by provider (required for --outcome finalized)",
    )
    p_rec.add_argument("--currency", default="USD", help="3-letter ISO currency code (default USD)")
    p_rec.add_argument("--provider", default=None, help="Optional provider name for UsageLog")
    p_rec.add_argument("--model", default=None, help="Optional model name for UsageLog")
    p_rec.add_argument(
        "--reason",
        default="operator_reconciled",
        help="Short audit reason recorded on the reservation",
    )
    p_rec.add_argument(
        "--dry-run",
        action="store_true",
        default=False,
        help="Preview reconciliation impact without modifying database state",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return asyncio.run(_run_cli(args))
    except (ValueError, FileNotFoundError, PermissionError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
