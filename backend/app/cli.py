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
from pathlib import Path
from typing import Any

from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import AsyncSessionLocal, engine
from app.core.security import hash_password
from app.db.models import User
from app.modules.audit.service import record_audit_event
from app.modules.gateway.recovery import reconcile_interrupted_gateway_state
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
        help="Reconcile abandoned gateway idempotency leases and expired budget reservations",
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
