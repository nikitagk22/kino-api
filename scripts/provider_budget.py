"""Atomic daily request budget shared by reconciliation requests.

The budget is persisted per provider/day so a restarted process cannot spend
the allowance twice.  Investigation and update requests draw from the same
total; a run that spends 200 on diagnostics has 800 left for normal updates.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

import asyncpg

PHASES = ("update", "investigation")


@dataclass(frozen=True)
class BudgetReservation:
    allowed: bool
    remaining: int
    used: int
    total: int
    phase: str


async def reserve(
    pool: asyncpg.Pool,
    provider: str,
    phase: str,
    limit: int,
) -> BudgetReservation:
    if phase not in PHASES:
        raise ValueError(f"phase must be one of {PHASES}")
    limit = max(1, int(limit))
    async with pool.acquire() as conn:
        async with conn.transaction():
            await conn.execute(
                """
                INSERT INTO provider_request_budget (provider, total_limit)
                VALUES ($1, $2)
                ON CONFLICT (provider, day) DO NOTHING
                """,
                provider, limit,
            )
            row = await conn.fetchrow(
                """
                SELECT total_limit, update_used, investigation_used
                FROM provider_request_budget
                WHERE provider=$1 AND day=(NOW() AT TIME ZONE 'UTC')::date
                FOR UPDATE
                """,
                provider,
            )
            used = int(row["update_used"]) + int(row["investigation_used"])
            # The configured limit may be raised between runs; the stored
            # total for the day must follow the current configuration.
            total = limit
            if used >= total:
                await conn.execute(
                    """
                    UPDATE provider_request_budget
                    SET total_limit=$2, updated_at=NOW()
                    WHERE provider=$1 AND day=(NOW() AT TIME ZONE 'UTC')::date
                    """,
                    provider, limit,
                )
                return BudgetReservation(False, 0, used, total, phase)
            if phase == "investigation":
                await conn.execute(
                    """
                    UPDATE provider_request_budget
                    SET investigation_used=investigation_used+1,
                        total_limit=$2, updated_at=NOW()
                    WHERE provider=$1 AND day=(NOW() AT TIME ZONE 'UTC')::date
                    """,
                    provider, limit,
                )
            else:
                await conn.execute(
                    """
                    UPDATE provider_request_budget
                    SET update_used=update_used+1,
                        total_limit=$2, updated_at=NOW()
                    WHERE provider=$1 AND day=(NOW() AT TIME ZONE 'UTC')::date
                    """,
                    provider, limit,
                )
            used += 1
            return BudgetReservation(True, total - used, used, total, phase)


async def budget_status(pool: asyncpg.Pool, provider: str) -> Optional[dict]:
    row = await pool.fetchrow(
        """
        SELECT total_limit, update_used, investigation_used, updated_at
        FROM provider_request_budget
        WHERE provider=$1 AND day=(NOW() AT TIME ZONE 'UTC')::date
        """,
        provider,
    )
    if not row:
        return None
    used = int(row["update_used"]) + int(row["investigation_used"])
    return {
        "total_limit": int(row["total_limit"]),
        "update_used": int(row["update_used"]),
        "investigation_used": int(row["investigation_used"]),
        "used": used,
        "remaining": max(0, int(row["total_limit"]) - used),
        "updated_at": row["updated_at"],
    }
