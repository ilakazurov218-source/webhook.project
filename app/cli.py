from __future__ import annotations

import argparse
import asyncio
import sys
from uuid import UUID

from sqlalchemy import func, select

from app.config import get_settings
from app.core.security import api_key_prefix, generate_api_key, hash_api_key
from app.db.models import ApiKey, Endpoint, Tenant
from app.db.session import SessionLocal, engine


async def create_tenant(name: str, key_name: str) -> int:
    settings = get_settings()
    async with SessionLocal() as session:
        tenant = Tenant(name=name)
        session.add(tenant)
        await session.flush()
        raw_key = generate_api_key(settings.api_key_prefix)
        api_key = ApiKey(
            tenant_id=tenant.id,
            name=key_name,
            key_prefix=api_key_prefix(raw_key),
            key_hash=hash_api_key(raw_key),
        )
        session.add(api_key)
        await session.commit()
        print(f"Tenant created: {tenant.name} ({tenant.id})")
        print("API key (store it now, it will not be shown again):")
        print(raw_key)
    return 0


async def create_key(tenant_id: str, name: str) -> int:
    settings = get_settings()
    try:
        parsed_id = UUID(tenant_id)
    except ValueError:
        print(f"Invalid tenant id: {tenant_id}", file=sys.stderr)
        return 1
    async with SessionLocal() as session:
        tenant = await session.get(Tenant, parsed_id)
        if tenant is None:
            print(f"Tenant not found: {tenant_id}", file=sys.stderr)
            return 1
        raw_key = generate_api_key(settings.api_key_prefix)
        api_key = ApiKey(
            tenant_id=tenant.id,
            name=name,
            key_prefix=api_key_prefix(raw_key),
            key_hash=hash_api_key(raw_key),
        )
        session.add(api_key)
        await session.commit()
        print(f"API key created for tenant '{tenant.name}' (key name: {name}):")
        print(raw_key)
    return 0


async def list_tenants() -> int:
    async with SessionLocal() as session:
        keys_count = (
            select(func.count(ApiKey.id))
            .where(ApiKey.tenant_id == Tenant.id, ApiKey.revoked_at.is_(None))
            .correlate(Tenant)
            .scalar_subquery()
        )
        endpoints_count = (
            select(func.count(Endpoint.id))
            .where(Endpoint.tenant_id == Tenant.id)
            .correlate(Tenant)
            .scalar_subquery()
        )
        rows = (
            await session.execute(
                select(Tenant.id, Tenant.name, Tenant.created_at, keys_count, endpoints_count).order_by(
                    Tenant.created_at.asc()
                )
            )
        ).all()
        if not rows:
            print("No tenants yet. Create one with: python -m app.cli create-tenant \"Acme Inc\"")
            return 0
        print(f"{'TENANT ID':<38} {'NAME':<30} {'KEYS':>4} {'ENDPOINTS':>9}  CREATED")
        for tenant_id, name, created_at, keys, endpoints in rows:
            print(f"{tenant_id!s:<38} {name[:30]:<30} {keys:>4} {endpoints:>9}  {created_at}")
    return 0


async def _dispatch(args: argparse.Namespace) -> int:
    try:
        if args.command == "create-tenant":
            return await create_tenant(args.name, args.key_name)
        if args.command == "create-key":
            return await create_key(args.tenant_id, args.name)
        if args.command == "list-tenants":
            return await list_tenants()
        print("Unknown command", file=sys.stderr)
        return 1
    finally:
        await engine.dispose()


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m app.cli", description="Hookstream admin CLI")
    sub = parser.add_subparsers(dest="command", required=True)

    create_tenant_parser = sub.add_parser("create-tenant", help="Create a tenant and its first API key")
    create_tenant_parser.add_argument("name", help="Tenant display name")
    create_tenant_parser.add_argument("--key-name", default="default", help="Name of the first API key")

    create_key_parser = sub.add_parser("create-key", help="Create an additional API key for a tenant")
    create_key_parser.add_argument("tenant_id", help="Tenant UUID")
    create_key_parser.add_argument("--name", default="default", help="API key name")

    sub.add_parser("list-tenants", help="List tenants")
    return parser


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()
    return asyncio.run(_dispatch(args))


if __name__ == "__main__":
    raise SystemExit(main())
