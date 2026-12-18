"""What the JSON endpoints and the pages both depend on: a database connection from the pool."""

import asyncio
import ipaddress
import math
from collections.abc import AsyncGenerator, Callable, Iterator
from contextlib import AbstractContextManager, asynccontextmanager
from typing import Annotated

import psycopg
from fastapi import Depends, FastAPI, Request
from psycopg_pool import ConnectionPool

from app.logs import configure_logging
from app.ratelimit import lookup_limiter
from ingest.db import conninfo

# The pool keeps between these many connections open and lends them out. Every
# route is a plain def, so FastAPI runs requests on up to 40 threads at once;
# keeping the pool well under that means a busy moment makes a request wait
# briefly for a free connection instead of opening more than Postgres allows.
POOL_MIN_SIZE = 2
POOL_MAX_SIZE = 10

# Postgres cancels any one query from the web app that runs longer than this,
# so a slow query can't hold a connection, and a visitor, without end. The
# slowest query measured in production, a Bill Search for "the" under a
# reusable plan, took about 7.8 s (2026-12-17), so this leaves room above
# it; with statements unprepared (below) the slowest search is under 1 s.
STATEMENT_TIMEOUT_SECONDS = 10

# How often the rate limiter forgets visitors with no lookup in the last
# minute, so an IP address is held for about a minute after its last lookup,
# as the privacy policy says, even when nobody else visits.
SWEEP_SECONDS = 10.0


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncGenerator[None]:
    """Open the pool when the app starts and close it when the app stops."""
    configure_logging()
    pool = ConnectionPool(
        conninfo(),
        min_size=POOL_MIN_SIZE,
        max_size=POOL_MAX_SIZE,
        open=False,
        # Before lending a connection, check that it still works, so one the
        # database dropped while it sat idle is replaced instead of failing.
        check=ConnectionPool.check_connection,
        # Sent to Postgres with every new connection: libpq's options
        # setting runs this SET for the whole session.
        kwargs={
            "options": f"-c statement_timeout={STATEMENT_TIMEOUT_SECONDS}s",
            # Never prepare statements. psycopg prepares a query once it has
            # run five times on a connection, and after five more runs
            # Postgres can switch a prepared query to one plan for every
            # value. Measured in production (2026-12-17), with that plan Bill
            # Search took 1.3 s for "veterans" instead of 0.5 s, and 7.8 s
            # for "the" instead of 0.02 s. Unprepared, each query is planned
            # for its own values.
            "prepare_threshold": None,
        },
    )
    pool.open(wait=True)
    app.state.pool = pool
    sweeper = asyncio.create_task(forget_quiet_visitors())
    yield
    sweeper.cancel()
    pool.close()


async def forget_quiet_visitors() -> None:
    """Every SWEEP_SECONDS, forget visitors with no lookup in the last window."""
    while True:
        await asyncio.sleep(SWEEP_SECONDS)
        lookup_limiter.forget_quiet()


def client_ip(request: Request) -> str:
    """Return the visitor's IP address, the key the rate limiter counts by.

    On Render every request passes through Cloudflare, which sets
    CF-Connecting-IP to the address that connected to it, overwriting any
    value the visitor sent (and refusing a request that tries). X-Forwarded-For
    can't be used: Render keeps whatever the visitor wrote at its start and
    appends the real address after it, so its first entry can be faked to
    dodge the limit. Without a valid CF-Connecting-IP (on a laptop, in the
    tests), the connection's own address is used.
    """
    sent = request.headers.get("cf-connecting-ip", "").strip()
    try:
        return str(ipaddress.ip_address(sent))
    except ValueError:
        return request.client.host if request.client else "unknown"


def lookup_wait(request: Request) -> int | None:
    """Count this lookup, and return None, or the whole seconds to wait if over the limit."""
    wait = lookup_limiter.check(client_ip(request))
    return None if wait is None else max(1, math.ceil(wait))


def get_conn(request: Request) -> Iterator[psycopg.Connection]:
    """Borrow a connection from the pool for one request and give it back afterwards."""
    with request.app.state.pool.connection() as conn:
        yield conn


# An endpoint asks for a database connection by giving a parameter this type.
Conn = Annotated[psycopg.Connection, Depends(get_conn)]

# Borrowing a connection for part of a request: call it in a with block, as
# `with borrow() as conn:`, which commits on the way out, or rolls back if
# the block raises, and gives the connection back.
BorrowConn = Callable[[], AbstractContextManager[psycopg.Connection]]


def get_borrow(request: Request) -> BorrowConn:
    """Let a route borrow a connection only when it needs one.

    Conn holds a connection for the whole request. An address lookup spends
    most of its time waiting on the Census, and with Conn every waiting
    lookup would hold a connection it isn't using: ten slow lookups would
    take the whole pool, and every other page and /health would wait too. A
    lookup takes this instead, asks the Census first, and borrows only once
    it has an answer.
    """
    return request.app.state.pool.connection


Borrow = Annotated[BorrowConn, Depends(get_borrow)]
