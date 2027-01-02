import asyncio
import logging
import os
from datetime import datetime, timedelta, timezone
from urllib.parse import quote, urlsplit, urlunsplit

import asyncpg
import redis.asyncio as redis

from services.runtime_env import is_dev_mode

logger = logging.getLogger(__name__)

# --------------------------------------------------------------------
# Global connection holders
# --------------------------------------------------------------------

_pg_pool: asyncpg.Pool | None = None
_redis: redis.Redis | None = None
VECTOR_SIZE = 1536  # OpenAI text-embedding-3-small; events.embedding is vector(1536)

# Matches infra/docker-compose.yml (`uvicorn --workers 4`). Override with
# WEB_CONCURRENCY or UVICORN_WORKERS if you change the process count.
PG_POOL_MAX_SIZE = 20
PG_DEFAULT_MAX_CONNECTIONS = 100


def uvicorn_worker_count() -> tuple[int, bool]:
    """Return (worker_count, assumed).

    Compose production uses ``uvicorn --workers 4``. Local ``uvicorn --reload``
    is one process. Only assume 4 when ``ENV=production`` and neither
    ``WEB_CONCURRENCY`` nor ``UVICORN_WORKERS`` is set.
    """
    raw = os.getenv("WEB_CONCURRENCY") or os.getenv("UVICORN_WORKERS")
    if raw:
        try:
            return max(int(raw), 1), False
        except ValueError:
            pass
    if os.getenv("ENV", "").strip().lower() == "production":
        return 4, True
    return 1, True


def warn_if_pool_near_pg_limit(
    max_size: int,
    workers: int,
    pg_max_connections: int = PG_DEFAULT_MAX_CONNECTIONS,
    *,
    assumed: bool = False,
) -> str | None:
    """Return a warning if pool × workers is ≥ 80% of typical max_connections."""
    potential = max_size * max(workers, 1)
    if potential < int(pg_max_connections * 0.8):
        return None
    worker_bit = f"workers={workers}"
    if assumed:
        worker_bit += " (assumed; set WEB_CONCURRENCY)"
    return (
        f"Postgres pool max_size={max_size} × {worker_bit} = {potential} "
        f"connections; default max_connections={pg_max_connections}. "
        "Add PgBouncer before scaling workers."
    )


# --------------------------------------------------------------------
# Initialize all databases
# --------------------------------------------------------------------

def redis_url() -> str:
    """REDIS_URL, with REDIS_PASSWORD added when set and the URL carries none."""
    url = os.getenv("REDIS_URL", "redis://localhost:6379")
    password = (os.getenv("REDIS_PASSWORD") or "").strip()
    if not password:
        return url
    parts = urlsplit(url)
    if parts.password or "@" in parts.netloc:
        return url
    return urlunsplit(parts._replace(netloc=f":{quote(password, safe='')}@{parts.netloc}"))


# Passwords published in .env.example and the docs.
_WELL_KNOWN_DB_PASSWORDS = {"zizkadb", "postgres", "password"}


def uses_default_db_password() -> bool:
    """True when production connects to Postgres with a well-known password."""
    if is_dev_mode():
        return False
    try:
        password = urlsplit(os.getenv("DATABASE_URL") or "").password
    except ValueError:
        return False
    return password in _WELL_KNOWN_DB_PASSWORDS


# A new column on a hot table: how long each try may wait for its lock (every
# event write queues behind a pending ALTER meanwhile), and how many tries.
ADD_COLUMN_LOCK_TIMEOUT = "2s"
ADD_COLUMN_ATTEMPTS = 6
ADD_COLUMN_RETRY_DELAY = 1.0  # seconds between tries


async def _add_columns_once(table: str, columns: list[tuple[str, str]]) -> None:
    """Add columns to a table every event write touches, without stalling writes.

    A column must be nullable or have a constant default, so adding it never
    rewrites the table.

    For these columns, a normal start only reads information_schema and takes
    no lock. The first start after an upgrade adds whatever is missing in one
    ALTER (one lock, never half done). Each try waits at most
    ``ADD_COLUMN_LOCK_TIMEOUT`` for the lock, so event writes never queue long
    behind it, and the tries together (about 17s per table at most) ride out a
    long-running query. Names and types are constants from this module, never
    input.
    """
    present = {
        r["column_name"]
        for r in await _pg_pool.fetch(
            """
            SELECT column_name FROM information_schema.columns
            WHERE table_schema = current_schema() AND table_name = $1
            """,
            table,
        )
    }
    missing = [(name, sql_type) for name, sql_type in columns if name not in present]
    if not missing:
        return
    adds = ", ".join(f"ADD COLUMN IF NOT EXISTS {name} {sql_type}" for name, sql_type in missing)
    names = ", ".join(name for name, _ in missing)
    await _ddl_with_lock_timeout(table, f"ALTER TABLE {table} {adds}", what=f"add {names} to {table}")


async def _ddl_with_lock_timeout(table: str, ddl: str, *, what: str | None = None) -> None:
    """Run DDL that locks a hot table, each try waiting at most ADD_COLUMN_LOCK_TIMEOUT."""
    for attempt in range(1, ADD_COLUMN_ATTEMPTS + 1):
        try:
            async with _pg_pool.acquire() as conn:
                async with conn.transaction():
                    await conn.execute(f"SET LOCAL lock_timeout = '{ADD_COLUMN_LOCK_TIMEOUT}'")
                    await conn.execute(ddl)
            return
        except asyncpg.exceptions.LockNotAvailableError:
            if attempt == ADD_COLUMN_ATTEMPTS:
                raise RuntimeError(
                    f"Could not {what or 'migrate ' + table}: another session kept {table} "
                    "locked. Restart once the long-running query finishes."
                ) from None
            logger.warning("%s is locked; retrying the migration (%s/%s)", table, attempt, ADD_COLUMN_ATTEMPTS)
            await asyncio.sleep(ADD_COLUMN_RETRY_DELAY)


async def _ensure_chain_heads() -> None:
    """Each agent's newest chain link, for the verifier only (ADR-009 H5).

    The write path updates it on the agents row it already holds. It is never
    used to compute a link: an older image does not maintain it, so after a
    downgrade it can lag behind, which the verifier reports as a stale head.
    """
    # retention_days (services/retention.py) shares the guarded ALTER, so a
    # normal start takes no lock on agents, which every event write updates.
    await _add_columns_once(
        "agents",
        [("retention_days", "INTEGER"), ("chain_head_seq", "BIGINT"), ("chain_head_hash", "VARCHAR(64)")],
    )
    # Evidence a write keeps when it finds the recorded head gone. Removed with
    # its agent (agent delete, account delete through agents). Its foreign key
    # locks agents while it is created, so that only happens when it is missing,
    # with the same bounded wait as a new column.
    if not await _pg_pool.fetchval("SELECT to_regclass('chain_head_breaks') IS NOT NULL"):
        await _ddl_with_lock_timeout("agents", CHAIN_HEAD_BREAKS_DDL)


CHAIN_HEAD_BREAKS_DDL = """
        CREATE TABLE IF NOT EXISTS chain_head_breaks (
            id            BIGSERIAL PRIMARY KEY,
            tenant_id     UUID NOT NULL,
            agent_id      VARCHAR(255) NOT NULL,
            expected_seq  BIGINT NOT NULL,
            expected_hash VARCHAR(64),
            found_seq     BIGINT,
            found_hash    VARCHAR(64),
            detected_at   TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            FOREIGN KEY (agent_id, tenant_id) REFERENCES agents (agent_id, tenant_id) ON DELETE CASCADE
        );
        CREATE INDEX IF NOT EXISTS idx_chain_head_breaks_agent ON chain_head_breaks (tenant_id, agent_id);
"""


async def _ensure_tombstone_checksums() -> None:
    """Tombstones keep the deleted row's checksum so their link can be checked (ADR-009 H1).

    The column is nullable and a trigger fills it from the row being deleted,
    so an older image running on this schema (rolling deploy, downgrade) still
    writes checkable tombstones: it inserts the tombstone before it deletes the
    row. Each object is created only when missing, so a normal start takes no
    lock on ``event_tombstones``, which every event write reads; and a later
    image that needs a different trigger body must use a new function name
    instead of replacing this one, or older and newer images would keep
    overwriting each other on restart.
    """
    # erased_count and receipt_id: erasure receipts (ADR-009 H3), in the same
    # ALTER, so an upgrade locks the table once.
    await _add_columns_once(
        "event_tombstones",
        [("checksum", "VARCHAR(64)"), ("erased_count", "INTEGER"), ("receipt_id", "UUID")],
    )
    await _pg_pool.execute("""
        CREATE TABLE IF NOT EXISTS tombstone_checksum_cutoff (
            singleton BOOLEAN PRIMARY KEY DEFAULT TRUE CHECK (singleton),
            since     TIMESTAMPTZ NOT NULL
        );
        DO $do$ BEGIN
            IF NOT EXISTS (
                SELECT 1 FROM pg_proc
                WHERE proname = 'zizkadb_tombstone_checksum'
                  AND pronamespace = current_schema()::regnamespace
            ) THEN
                CREATE FUNCTION zizkadb_tombstone_checksum() RETURNS trigger AS $fn$
                BEGIN
                    IF NEW.checksum IS NULL THEN
                        SELECT checksum INTO NEW.checksum FROM events
                        WHERE tenant_id = NEW.tenant_id AND event_id = NEW.event_id;
                    END IF;
                    RETURN NEW;
                END
                $fn$ LANGUAGE plpgsql;
            END IF;
            IF NOT EXISTS (
                SELECT 1 FROM pg_trigger
                WHERE tgname = 'trg_tombstone_checksum'
                  AND tgrelid = 'event_tombstones'::regclass
            ) THEN
                CREATE TRIGGER trg_tombstone_checksum BEFORE INSERT ON event_tombstones
                    FOR EACH ROW EXECUTE FUNCTION zizkadb_tombstone_checksum();
            END IF;
        END $do$;
    """)
    # A separate statement, so it runs after the trigger is committed: every
    # tombstone written from then on has a checksum, whichever image wrote it.
    # Tombstones without one are accepted only if deleted before this.
    await _pg_pool.execute(
        "INSERT INTO tombstone_checksum_cutoff (since) VALUES (now()) "
        "ON CONFLICT (singleton) DO NOTHING"
    )


async def _ensure_receipt_checks() -> None:
    """The chain verifier checks erasure receipts (ADR-009 H3).

    Erasures have written a receipt per agent since the image that added the
    receipt columns; from the cutoff recorded here on, a tombstone that no
    receipt covers is reported. Recorded once, on the first start of an image
    that checks receipts, so tombstones from older images and from before the
    receipts existed stay accepted. The index lets the verifier read the
    tombstones a receipt seals; it is built concurrently, so writes and
    erasures continue meanwhile.
    """
    await _pg_pool.execute("""
        CREATE TABLE IF NOT EXISTS tombstone_receipt_cutoff (
            singleton BOOLEAN PRIMARY KEY DEFAULT TRUE CHECK (singleton),
            since     TIMESTAMPTZ NOT NULL
        );
        INSERT INTO tombstone_receipt_cutoff (since) VALUES (now())
        ON CONFLICT (singleton) DO NOTHING;
    """)
    await _ensure_index_concurrently(
        "idx_event_tombstones_receipt",
        "ON event_tombstones (tenant_id, receipt_id) WHERE receipt_id IS NOT NULL",
    )


async def _ensure_supersedes_index() -> None:
    """Lookup of explicit supersedes links (services/memory_rank.py)."""
    await _ensure_index_concurrently(
        "idx_events_supersedes",
        "ON events (tenant_id, (metadata->>'supersedes')) WHERE metadata ? 'supersedes'",
    )


async def _ensure_index_concurrently(name: str, definition: str) -> None:
    valid = await _pg_pool.fetchval(
        """
        SELECT i.indisvalid FROM pg_index i
        JOIN pg_class c ON c.oid = i.indexrelid
        WHERE c.relname = $1
        """,
        name,
    )
    if valid:
        return
    if valid is False:
        await _pg_pool.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {name}")
    logger.info("Building index %s", name)
    await _pg_pool.execute(f"CREATE INDEX CONCURRENTLY IF NOT EXISTS {name} {definition}")


async def _ensure_vector_search() -> None:
    """Embeddings and their HNSW index live in events (services/vector_search.py).

    Installs from before the embedding column get it here. pgvector is moved to
    the newest version the server has, for iterative index scans (0.8+).
    """
    from services.vector_search import set_pgvector_version

    await _pg_pool.execute("CREATE EXTENSION IF NOT EXISTS vector")
    try:
        await _pg_pool.execute("ALTER EXTENSION vector UPDATE")
    except Exception as e:  # not the extension owner, or nothing newer installed
        logger.info("pgvector not updated: %s", e)
    await _add_columns_once("events", [("embedding", f"vector({VECTOR_SIZE})")])
    await _ensure_index_concurrently(
        "idx_events_embedding",
        "ON events USING hnsw (embedding vector_cosine_ops) WITH (m = 16, ef_construction = 64)",
    )
    version = await _pg_pool.fetchval("SELECT extversion FROM pg_extension WHERE extname = 'vector'")
    set_pgvector_version(version)
    logger.info("pgvector %s", version)


async def _ensure_fts_index() -> None:
    """Full-text index for keyword search (services/keyword_search.py).

    Built CONCURRENTLY so a large events table keeps accepting writes while it
    builds. A build that was interrupted leaves an INVALID index, which
    IF NOT EXISTS would skip forever, so drop and rebuild that one.
    """
    from services.keyword_search import FTS_DOCUMENT

    await _ensure_index_concurrently("idx_events_fts", f"ON events USING gin ({FTS_DOCUMENT})")


# RFC 3161 trusted timestamps of chain heads (services/anchoring.py).
ANCHOR_DDL = """
CREATE TABLE IF NOT EXISTS chain_anchors (
    anchor_id   UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    root        VARCHAR(64) NOT NULL,
    tsa_url     TEXT NOT NULL,
    token       BYTEA NOT NULL,             -- RFC 3161 TimeStampResp, DER
    gen_time    TIMESTAMPTZ NOT NULL,
    serial      TEXT,
    policy      TEXT,
    leaf_count  INTEGER NOT NULL,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS chain_anchor_leaves (
    anchor_id   UUID NOT NULL REFERENCES chain_anchors(anchor_id) ON DELETE CASCADE,
    tenant_id   UUID NOT NULL,
    agent_id    VARCHAR(255) NOT NULL,
    sequence_no BIGINT NOT NULL,
    chain_hash  VARCHAR(64) NOT NULL,
    leaf_index  INTEGER NOT NULL,
    proof       JSONB NOT NULL,
    PRIMARY KEY (tenant_id, agent_id, sequence_no),
    FOREIGN KEY (agent_id, tenant_id) REFERENCES agents (agent_id, tenant_id) ON DELETE CASCADE
);
"""


# Any constant works; it only has to be the same in every worker.
MIGRATION_LOCK_ID = 7_301_884_221
MIGRATION_LOCK_POLL = 0.5  # seconds between tries


async def _wait_for_migration_lock(conn) -> None:
    """Take the migration lock, waiting while another worker migrates.

    Retries pg_try_advisory_lock instead of blocking in pg_advisory_lock: a
    blocked statement holds a snapshot, and the other worker's CREATE INDEX
    CONCURRENTLY waits for every older snapshot, so both would wait forever.
    There is no time limit, because an index build on a large table can be long.
    """
    waiting = False
    while not await conn.fetchval("SELECT pg_try_advisory_lock($1)", MIGRATION_LOCK_ID):
        if not waiting:
            logger.info("Another worker is migrating the database; waiting for it")
            waiting = True
        await asyncio.sleep(MIGRATION_LOCK_POLL)


async def _run_migrations():
    await _pg_pool.execute("""
        ALTER TABLE users ADD COLUMN IF NOT EXISTS plan VARCHAR(50);
        ALTER TABLE users ADD COLUMN IF NOT EXISTS subscription_status VARCHAR(50);
        ALTER TABLE users ADD COLUMN IF NOT EXISTS trial_ends_at TIMESTAMPTZ;
        ALTER TABLE users ADD COLUMN IF NOT EXISTS stripe_customer_id VARCHAR(255);
        ALTER TABLE users ADD COLUMN IF NOT EXISTS stripe_subscription_id VARCHAR(255);
        ALTER TABLE users ADD COLUMN IF NOT EXISTS retention_trial_used BOOLEAN NOT NULL DEFAULT FALSE;
        ALTER TABLE users ADD COLUMN IF NOT EXISTS gdpr_consent_at TIMESTAMPTZ;
        ALTER TABLE users ADD COLUMN IF NOT EXISTS marketing_consent BOOLEAN NOT NULL DEFAULT FALSE;
        ALTER TABLE users ADD COLUMN IF NOT EXISTS marketing_consent_at TIMESTAMPTZ;

        ALTER TABLE auth_otps ADD COLUMN IF NOT EXISTS attempts INT NOT NULL DEFAULT 0;

        -- Per-subject wrapped data keys for crypto-shredding erasure
        -- (services/subject_crypto.py). Destroying a row makes every copy of
        -- that subject's ciphertext unreadable, so erasure needs no VACUUM FULL.
        CREATE TABLE IF NOT EXISTS subject_keys (
            tenant_id   UUID NOT NULL,
            subject_id  TEXT NOT NULL,
            wrapped_key BYTEA NOT NULL,
            created_at  TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            PRIMARY KEY (tenant_id, subject_id)
        );

        -- Hashes of each subject's personal data (services/pii_index.py), learnt
        -- from events tagged with their subject_id, so an erasure can find that
        -- subject's data in events that were never tagged with them. Hashes
        -- only: the index is not itself a plaintext store of personal data.
        CREATE TABLE IF NOT EXISTS subject_pii (
            tenant_id  UUID NOT NULL,
            value_hash TEXT NOT NULL,
            subject_id TEXT NOT NULL,
            kind       TEXT NOT NULL,
            PRIMARY KEY (tenant_id, value_hash, subject_id)
        );
        CREATE INDEX IF NOT EXISTS subject_pii_by_subject
            ON subject_pii (tenant_id, subject_id);

        -- Authenticity (services/signing.py, services/attest.py). An agent's
        -- Ed25519 public key; events carry a signature the server cannot forge,
        -- so a fabricated appended event fails verification (A10).
        ALTER TABLE events ADD COLUMN IF NOT EXISTS signature BYTEA;
        CREATE TABLE IF NOT EXISTS agent_signing_keys (
            tenant_id  UUID NOT NULL,
            agent_id   TEXT NOT NULL,
            public_key BYTEA NOT NULL,
            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            PRIMARY KEY (tenant_id, agent_id)
        );
        -- Erasure authorisers (e.g. a DPO) and the signed authorisations they
        -- issue, so a forged erasure has no valid authorisation (A7).
        CREATE TABLE IF NOT EXISTS erasure_authorizers (
            tenant_id  UUID NOT NULL,
            label      TEXT NOT NULL,
            public_key BYTEA NOT NULL,
            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            PRIMARY KEY (tenant_id, label)
        );
        CREATE TABLE IF NOT EXISTS erasure_authorizations (
            tenant_id  UUID NOT NULL,
            subject_id TEXT NOT NULL,
            -- The exact issued_at string the authoriser signed, kept verbatim so
            -- the signature re-verifies without timezone normalisation.
            issued_at  TEXT NOT NULL,
            reason     TEXT NOT NULL,
            public_key BYTEA NOT NULL,
            signature  BYTEA NOT NULL,
            recorded_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            PRIMARY KEY (tenant_id, subject_id, issued_at)
        );
    """)

    await _pg_pool.execute("""
        UPDATE users
        SET
            plan='pro',
            subscription_status='trialing',
            trial_ends_at=COALESCE(
                trial_ends_at,
                created_at + interval '30 days'
            )
        WHERE
            plan IS NULL
            OR subscription_status IS NULL;
    """)
    await _pg_pool.execute("""

        CREATE TABLE IF NOT EXISTS community_posts (
            post_id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
            author_name VARCHAR(120) NOT NULL,
            author_email VARCHAR(255),
            category VARCHAR(32) NOT NULL DEFAULT 'question',
            title VARCHAR(300) NOT NULL,
            body TEXT NOT NULL,
            image_urls JSONB NOT NULL DEFAULT '[]'::jsonb,
            reply_count INTEGER NOT NULL DEFAULT 0,
            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
        );

        CREATE TABLE IF NOT EXISTS community_replies (
            reply_id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
            post_id UUID NOT NULL
                REFERENCES community_posts(post_id)
                ON DELETE CASCADE,
            author_name VARCHAR(120) NOT NULL,
            author_email VARCHAR(255),
            body TEXT NOT NULL,
            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
        );

        UPDATE users
        SET subscription_status = 'trialing',
            trial_ends_at = COALESCE(trial_ends_at, NOW() + INTERVAL '30 days')
        WHERE subscription_status = 'pending_checkout'

    """)

    # Upgrade legacy community board schema (pre-marketing-restore installs used
    # image_url/author_ip columns; the restored API expects image_urls JSONB).
    await _pg_pool.execute("""
        ALTER TABLE community_posts ADD COLUMN IF NOT EXISTS author_email VARCHAR(255);
        ALTER TABLE community_posts ADD COLUMN IF NOT EXISTS image_urls JSONB NOT NULL DEFAULT '[]'::jsonb;
        ALTER TABLE community_posts ADD COLUMN IF NOT EXISTS updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW();
        ALTER TABLE community_replies ADD COLUMN IF NOT EXISTS author_email VARCHAR(255);
    """)
    await _pg_pool.execute("""
        DO $$
        BEGIN
            IF EXISTS (
                SELECT 1 FROM information_schema.columns
                WHERE table_schema = 'public'
                  AND table_name = 'community_posts'
                  AND column_name = 'image_url'
            ) THEN
                UPDATE community_posts
                SET image_urls = CASE
                    WHEN image_url IS NOT NULL AND image_url <> ''
                    THEN jsonb_build_array(image_url)
                    ELSE '[]'::jsonb
                END
                WHERE image_urls IS NULL OR image_urls = '[]'::jsonb;
            END IF;
        END $$;
    """)

    await _pg_pool.execute("""
        CREATE INDEX IF NOT EXISTS idx_events_tenant_session_time
        ON events (tenant_id, session_id, timestamp)
        WHERE session_id IS NOT NULL;
    """)

    # Columns older installs may lack, in one guarded ALTER (embedding is added
    # in _ensure_vector_search, after its extension).
    await _add_columns_once(
        "events",
        [
            ("index_status", "VARCHAR(16) NOT NULL DEFAULT 'skipped'"),
            # Embed worker retry state (workers/embed_worker.py): failed events
            # back off, and become 'dead' after EMBED_MAX_ATTEMPTS.
            ("index_attempts", "INTEGER NOT NULL DEFAULT 0"),
            ("index_retry_at", "TIMESTAMPTZ"),
            # Client-supplied: a retried write returns the first event.
            ("idempotency_key", "VARCHAR(255)"),
            # Per-agent hash chain (services/audit_chain.py).
            ("chain_hash", "VARCHAR(64)"),
        ],
    )
    await _pg_pool.execute("""
        CREATE INDEX IF NOT EXISTS idx_events_index_status
        ON events (index_status)
        WHERE index_status IN ('pending', 'failed');
    """)

    # Event checksum v2 (services/checksum.py). The first start on v2 code
    # records the newest event that may still carry a v1 checksum; v1 is never
    # accepted above it, so a v2 row cannot be downgraded. Later starts keep
    # the original value (ON CONFLICT DO NOTHING).
    await _pg_pool.execute("""
        CREATE TABLE IF NOT EXISTS checksum_v2_cutoff (
            singleton        BOOLEAN PRIMARY KEY DEFAULT TRUE CHECK (singleton),
            legacy_until_seq BIGINT NOT NULL,
            recorded_at      TIMESTAMPTZ NOT NULL DEFAULT NOW()
        );
        INSERT INTO checksum_v2_cutoff (legacy_until_seq)
        SELECT COALESCE(MAX(sequence_no), 0) FROM events
        ON CONFLICT (singleton) DO NOTHING;
        CREATE INDEX IF NOT EXISTS idx_events_agent_seq
        ON events (tenant_id, agent_id, sequence_no DESC);
    """)

    # Time travel reads only an agent's state writes; without this index, finding them can
    # mean scanning every event in the table.
    await _pg_pool.execute("""
        CREATE INDEX IF NOT EXISTS idx_events_state_writes
        ON events (tenant_id, agent_id, timestamp)
        WHERE event_type IN ('STATE_SET', 'STATE_DELETE');
    """)

    await _pg_pool.execute("""
        ALTER TABLE tenants
        ADD COLUMN IF NOT EXISTS embedding_provider VARCHAR(32)
        NOT NULL DEFAULT 'openai';

        ALTER TABLE tenants
        ADD COLUMN IF NOT EXISTS embedding_model VARCHAR(64)
        NOT NULL DEFAULT 'text-embedding-3-small';

        ALTER TABLE tenants
        ADD COLUMN IF NOT EXISTS embedding_use_platform_key BOOLEAN
        NOT NULL DEFAULT TRUE;

        ALTER TABLE tenants
        ADD COLUMN IF NOT EXISTS embedding_api_key_encrypted TEXT;
    """)

    await _pg_pool.execute("""
        ALTER TABLE api_keys
        ADD COLUMN IF NOT EXISTS agent_id VARCHAR(255);
    """)

    await _pg_pool.execute("""
        DO $$
        BEGIN
            IF NOT EXISTS (
                SELECT 1
                FROM pg_constraint
                WHERE conname='fk_api_keys_agent'
            ) THEN
                ALTER TABLE api_keys
                ADD CONSTRAINT fk_api_keys_agent
                FOREIGN KEY (agent_id, tenant_id)
                REFERENCES agents(agent_id, tenant_id)
                ON DELETE CASCADE;
            END IF;
        END $$;
    """)

    await _pg_pool.execute("""
        CREATE INDEX IF NOT EXISTS idx_api_keys_agent
        ON api_keys (tenant_id, agent_id)
        WHERE revoked = FALSE;
    """)

    await _pg_pool.execute("""
        CREATE INDEX IF NOT EXISTS idx_api_keys_tenant_active
        ON api_keys (tenant_id)
        WHERE revoked = FALSE;
    """)

    await _pg_pool.execute("""
        CREATE TABLE IF NOT EXISTS sdk_telemetry (
            install_id TEXT NOT NULL,
            sdk TEXT NOT NULL DEFAULT 'unknown',
            sdk_version TEXT NOT NULL DEFAULT 'unknown',
            runtime TEXT NOT NULL DEFAULT 'unknown',
            os TEXT NOT NULL DEFAULT 'unknown',
            mode TEXT NOT NULL DEFAULT 'cloud',
            country_code CHAR(2),
            first_seen TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            last_seen TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            ping_count INTEGER NOT NULL DEFAULT 1,
            PRIMARY KEY (install_id, sdk)
        )
    """)

    await _pg_pool.execute("""
        ALTER TABLE sdk_telemetry ADD COLUMN IF NOT EXISTS country_code CHAR(2);
    """)

    await _pg_pool.execute("""
        DO $$
        BEGIN
            IF EXISTS (
                SELECT 1
                FROM pg_constraint c
                JOIN pg_class t ON c.conrelid = t.oid
                WHERE t.relname = 'sdk_telemetry'
                  AND c.contype = 'p'
                  AND c.conname = 'sdk_telemetry_pkey'
                  AND array_length(c.conkey, 1) = 1
            ) THEN
                UPDATE sdk_telemetry SET sdk = COALESCE(NULLIF(sdk, ''), 'unknown');
                ALTER TABLE sdk_telemetry DROP CONSTRAINT sdk_telemetry_pkey;
                ALTER TABLE sdk_telemetry ADD PRIMARY KEY (install_id, sdk);
            END IF;
        EXCEPTION
            WHEN duplicate_table THEN NULL;
        END $$;
    """)

    await _pg_pool.execute("""
        CREATE TABLE IF NOT EXISTS sdk_update_subscriptions (
            subscription_id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
            email           VARCHAR(255) NOT NULL,
            install_id      TEXT,
            sdk             VARCHAR(32) NOT NULL DEFAULT 'unknown',
            country_code    CHAR(2),
            source          VARCHAR(64) NOT NULL DEFAULT 'dashboard',
            user_agent      TEXT,
            created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            updated_at      TIMESTAMPTZ NOT NULL DEFAULT NOW()
        );
        CREATE UNIQUE INDEX IF NOT EXISTS uq_sdk_update_subscriptions_email
            ON sdk_update_subscriptions (LOWER(email));
        CREATE INDEX IF NOT EXISTS idx_sdk_update_subscriptions_created
            ON sdk_update_subscriptions (created_at DESC);
    """)




    await _pg_pool.execute("""
        CREATE TABLE IF NOT EXISTS demo_requests (
            request_id    UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
            first_name    VARCHAR(80) NOT NULL,
            last_name     VARCHAR(80) NOT NULL,
            company_name  VARCHAR(255) NOT NULL,
            website       VARCHAR(500) NOT NULL,
            ip_address    VARCHAR(64),
            created_at    TIMESTAMPTZ NOT NULL DEFAULT NOW()
        );
        CREATE INDEX IF NOT EXISTS idx_demo_requests_created
            ON demo_requests (created_at DESC);
    """)

    await _pg_pool.execute("""
        ALTER TABLE demo_requests ADD COLUMN IF NOT EXISTS email VARCHAR(255) NOT NULL DEFAULT '';
    """)

    await _pg_pool.execute("""
        ALTER TABLE demo_requests ADD COLUMN IF NOT EXISTS position VARCHAR(120);
        ALTER TABLE demo_requests ADD COLUMN IF NOT EXISTS source VARCHAR(64);
    """)

    await _pg_pool.execute("""
        CREATE TABLE IF NOT EXISTS marketing_subscriptions (
            subscription_id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
            email           VARCHAR(255) NOT NULL,
            source          VARCHAR(64)  NOT NULL DEFAULT 'popup',
            ip_address      VARCHAR(64),
            user_agent      TEXT,
            created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW()
        );
        CREATE INDEX IF NOT EXISTS idx_marketing_subscriptions_created
            ON marketing_subscriptions (created_at DESC);
        CREATE UNIQUE INDEX IF NOT EXISTS uq_marketing_subscriptions_email
            ON marketing_subscriptions (LOWER(email));
    """)

    await _pg_pool.execute("""
        CREATE TABLE IF NOT EXISTS email_suppressions (
            suppression_id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
            email          VARCHAR(255) NOT NULL,
            reason         VARCHAR(200) NOT NULL DEFAULT 'unsubscribed',
            source         VARCHAR(64)  NOT NULL DEFAULT 'unsubscribe_link',
            created_at     TIMESTAMPTZ NOT NULL DEFAULT NOW()
        );
        CREATE UNIQUE INDEX IF NOT EXISTS uq_email_suppressions_email
            ON email_suppressions (LOWER(email));
    """)

    # One event per client-supplied idempotency key.
    await _pg_pool.execute("""
        CREATE UNIQUE INDEX IF NOT EXISTS uq_events_idempotency
            ON events (tenant_id, agent_id, idempotency_key)
            WHERE idempotency_key IS NOT NULL;
    """)

    # The chain links of deleted rows (services/audit_chain.py).
    await _pg_pool.execute("""
        CREATE TABLE IF NOT EXISTS event_tombstones (
            tenant_id   UUID NOT NULL REFERENCES tenants(tenant_id) ON DELETE CASCADE,
            agent_id    VARCHAR(255) NOT NULL,
            event_id    UUID NOT NULL,
            sequence_no BIGINT NOT NULL,
            chain_hash  VARCHAR(64) NOT NULL,
            reason      VARCHAR(50) NOT NULL,
            deleted_at  TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            PRIMARY KEY (tenant_id, event_id)
        );
        CREATE INDEX IF NOT EXISTS idx_event_tombstones_agent_seq
            ON event_tombstones (tenant_id, agent_id, sequence_no DESC);
    """)

    await _ensure_tombstone_checksums()
    await _ensure_chain_heads()
    await _ensure_receipt_checks()

    await _ensure_fts_index()
    await _ensure_vector_search()
    await _ensure_supersedes_index()

    # parent_event_id is a soft reference: the write path checks the parent
    # exists in the same tenant, and retention / forget may later delete an
    # old parent. A foreign key would block that, and nulling the child's
    # link would change its checksum. DROP CONSTRAINT IF EXISTS locks events even
    # when there is nothing to drop, so look first.
    if await _pg_pool.fetchval("""
        SELECT 1 FROM pg_constraint
        WHERE conname = 'events_parent_event_id_fkey' AND conrelid = 'events'::regclass
    """):
        await _ddl_with_lock_timeout(
            "events",
            "ALTER TABLE events DROP CONSTRAINT IF EXISTS events_parent_event_id_fkey",
            what="drop events_parent_event_id_fkey from events",
        )

    # API key scope (read_write / read_only) and optional expiry.
    await _pg_pool.execute("""
        ALTER TABLE api_keys ADD COLUMN IF NOT EXISTS scope VARCHAR(16) NOT NULL DEFAULT 'read_write';
        ALTER TABLE api_keys ADD COLUMN IF NOT EXISTS expires_at TIMESTAMPTZ;
    """)

    # Trusted timestamp anchors (on when TSA_URL is set).
    await _pg_pool.execute(ANCHOR_DDL)

    # One-agent controls: suspend switch, change register, check thresholds,
    # and the index behind the per-person export (services/controls_schema.py).
    from services.controls_schema import CONTROLS_DDL, SUBJECT_INDEX_DEFINITION, SUBJECT_INDEX_NAME

    await _pg_pool.execute(CONTROLS_DDL)
    await _ensure_index_concurrently(SUBJECT_INDEX_NAME, SUBJECT_INDEX_DEFINITION)



# --------------------------------------------------------------------
# timestamptz: a naive datetime means UTC
# --------------------------------------------------------------------
# The codebase passes naive-UTC datetimes (services/reports.py::parse_utc_naive).
# asyncpg's own encoder reads a naive datetime as the *process's local time*,
# so on a server whose clock is not UTC every report window, timeline and
# retention cut-off was shifted by the offset. This codec reads naive values as
# UTC and keeps aware ones as they are. Decoding matches asyncpg's: aware UTC
# datetimes, and naive datetime.max / datetime.min for +/-infinity.

_PG_EPOCH = datetime(2000, 1, 1, tzinfo=timezone.utc)
_PG_INFINITY = 2**63 - 1
_PG_NEG_INFINITY = -(2**63)
_MAX_UTC = datetime.max.replace(tzinfo=timezone.utc)
_MIN_UTC = datetime.min.replace(tzinfo=timezone.utc)


def encode_timestamptz(value: datetime) -> tuple[int]:
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    if value == _MAX_UTC:
        return (_PG_INFINITY,)
    if value == _MIN_UTC:
        return (_PG_NEG_INFINITY,)
    return ((value - _PG_EPOCH) // timedelta(microseconds=1),)


def decode_timestamptz(value: tuple[int]) -> datetime:
    (micros,) = value
    if micros == _PG_INFINITY:
        return datetime.max
    if micros == _PG_NEG_INFINITY:
        return datetime.min
    return _PG_EPOCH + timedelta(microseconds=micros)


async def _init_connection(conn) -> None:
    await conn.set_type_codec(
        "timestamptz",
        schema="pg_catalog",
        encoder=encode_timestamptz,
        decoder=decode_timestamptz,
        format="tuple",
    )


async def init_db():
    global _pg_pool, _redis

    # ---------------- PostgreSQL ----------------

    _pg_pool = await asyncpg.create_pool(
        dsn=os.getenv("DATABASE_URL"),
        min_size=2,
        max_size=PG_POOL_MAX_SIZE,
        init=_init_connection,
    )

    logger.info("Postgres connected")
    if uses_default_db_password():
        # A literal message: nothing derived from DATABASE_URL is logged.
        logger.warning(
            "Postgres uses a well-known password. Keep its port private, and set a "
            "random POSTGRES_PASSWORD (ALTER USER ... PASSWORD, then update infra/.env); "
            "see wiki/Self-Hosting.md."
        )
    workers, assumed = uvicorn_worker_count()
    pool_warn = warn_if_pool_near_pg_limit(
        PG_POOL_MAX_SIZE, workers, assumed=assumed
    )
    if pool_warn:
        logger.warning(pool_warn)

    try:
        user_count = await _pg_pool.fetchval(
            """
            SELECT COUNT(*)
            FROM information_schema.tables
            WHERE table_schema='public'
            AND table_name='users'
            """
        )

        if user_count:
            n = await _pg_pool.fetchval("SELECT COUNT(*) FROM users")
            logger.info("Postgres users table: %s rows", n)
        else:
            logger.warning(
                "Users table missing."
            )

    except Exception as e:
        logger.warning("Could not inspect users table: %s", e)

    # -----------------------------------------------------------------
    # Schema migrations: idempotent DDL, run on every start.
    # -----------------------------------------------------------------
    # Every uvicorn worker runs init_db at the same moment. The advisory lock
    # lets one worker migrate while the others wait, instead of racing on the
    # same DDL (which crashed a worker during start-up).
    async with _pg_pool.acquire() as lock_conn:
        await _wait_for_migration_lock(lock_conn)
        try:
            await _run_migrations()
        finally:
            await lock_conn.execute("SELECT pg_advisory_unlock($1)", MIGRATION_LOCK_ID)

    _redis = redis.from_url(redis_url())
    logger.info("Redis connected")

    if os.getenv("QDRANT_URL", "").strip():
        logger.warning(
            "QDRANT_URL is set but no longer used: vectors are stored and searched in "
            "Postgres (pgvector). Remove QDRANT_URL and the qdrant service."
        )


# --------------------------------------------------------------------
# Shutdown
# --------------------------------------------------------------------

async def close_db():
    if _pg_pool:
        await _pg_pool.close()

    if _redis:
        await _redis.aclose()



# --------------------------------------------------------------------
# Accessors
# --------------------------------------------------------------------

def get_pool() -> asyncpg.Pool:
    if _pg_pool is None:
        raise RuntimeError("Postgres not initialized")
    return _pg_pool


def get_redis() -> redis.Redis:
    if _redis is None:
        raise RuntimeError("Redis not initialized")
    return _redis


async def check_postgres() -> dict:
    try:
        await get_pool().fetchval("SELECT 1")
        return {"ok": True}
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


async def check_redis() -> dict:
    try:
        pong = await get_redis().ping()
        return {"ok": bool(pong)}
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


async def check_vector_search() -> dict:
    try:
        version = await get_pool().fetchval(
            "SELECT extversion FROM pg_extension WHERE extname = 'vector'"
        )
        if not version:
            return {"ok": False, "error": "pgvector extension is not installed"}
        from services.vector_search import supports_iterative_scan

        return {"ok": True, "pgvector": version, "iterative_scan": supports_iterative_scan(version)}
    except Exception as exc:
        return {"ok": False, "error": str(exc)}
