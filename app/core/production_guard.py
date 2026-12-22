"""
Production Guard Utilities.
Protects production databases from accidental synthetic seeding or test data contamination.
"""

import os
import sys
from typing import Optional
from app.core.config import settings


def is_production_target(custom_db_url: Optional[str] = None) -> bool:
    """
    Check if the current runtime target is considered a production environment.
    """
    db_url = custom_db_url or settings.DATABASE_URL
    is_prod_env = (
        settings.APP_ENV.lower() in ("production", "prod")
        or os.environ.get("APP_ENV", "").lower() in ("production", "prod")
    )
    is_azure = (
        getattr(settings, "IS_AZURE_DEPLOYMENT", False)
        or os.environ.get("IS_AZURE_DEPLOYMENT", "").lower() in ("true", "1")
    )
    is_pg = db_url.startswith("postgresql") or settings.is_postgresql
    is_prod_db_file = "odin_production.db" in db_url

    return bool(is_prod_env or is_azure or is_pg or is_prod_db_file)


def enforce_production_guard(
    script_name: str,
    allow_flag: bool = False,
    cli_args: Optional[list] = None,
    custom_db_url: Optional[str] = None,
) -> None:
    """
    Refuse execution against production environments without explicit override.
    Raises SystemExit(1) if target is production and override flag is missing.
    """
    args = cli_args if cli_args is not None else sys.argv
    has_override = allow_flag or ("--allow-demo-in-production" in args)

    if is_production_target(custom_db_url) and not has_override:
        db_url = custom_db_url or settings.DATABASE_URL
        msg = (
            f"\n[SECURITY / INTEGRITY GUARD] Refusing to run '{script_name}' in production environment!\n"
            f"Target database: {db_url}\n"
            f"This script generates synthetic or demonstration data that would contaminate the operational database.\n"
            f"To deliberately run this script against a production database, pass '--allow-demo-in-production'.\n"
        )
        print(msg, file=sys.stderr)
        sys.exit(1)
