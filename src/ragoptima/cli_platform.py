"""Platform/ops sub-commands: ``db``, ``secrets``, ``keys``, ``jobs``, ``retention``, ``worker``,
``beat``. Registered from :mod:`ragoptima.cli`; kept separate to keep that module small."""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any


def default_database_url(data_dir: str | None = None) -> str:
    url = os.environ.get("RAGOPTIMA_DATABASE_URL")
    if url:
        return url
    d = data_dir or os.environ.get("RAGOPTIMA_DATA_DIR", "./data")
    return f"sqlite:///{(Path(d) / 'ragoptima.db').as_posix()}"


def _db(args: argparse.Namespace) -> Any:
    from ragoptima.persistence.db import Database

    return Database(args.database_url or default_database_url())


# ------------------------------------------------------------------ db
def cmd_db(args: argparse.Namespace) -> int:
    from ragoptima.persistence import migrate

    url = args.database_url or default_database_url()
    if args.db_cmd == "upgrade":
        migrate.upgrade(url, args.revision)
        print(f"database at revision {migrate.current_revision(url)}")
    elif args.db_cmd == "downgrade":
        migrate.downgrade(url, args.revision)
        print(f"database at revision {migrate.current_revision(url)}")
    elif args.db_cmd == "stamp":
        migrate.stamp(url, args.revision)
        print(f"stamped {args.revision}")
    elif args.db_cmd == "current":
        print(f"current={migrate.current_revision(url)} head={migrate.head_revision()}")
    elif args.db_cmd == "check":
        cur, head = migrate.current_revision(url), migrate.head_revision()
        drift = migrate.schema_drift(url) if cur == head else []
        print(f"current={cur} head={head} drift={len(drift)}")
        for d in drift:
            print("  drift:", d)
        return 0 if cur == head and not drift else 1
    return 0


# ------------------------------------------------------------------ secrets / keys
def cmd_secrets(args: argparse.Namespace) -> int:
    from ragoptima.security.secrets import ConnectionSettingsStore, SecretBox

    if args.secrets_cmd == "generate-key":
        print(SecretBox.generate_key())
        return 0
    from ragoptima.settings import PlatformSettings

    s = PlatformSettings.from_env()
    box = SecretBox.from_setting(s.encryption_keys.get_secret_value() if s.encryption_keys else None)
    n = ConnectionSettingsStore(_db(args), box).rotate_all()
    print(f"re-encrypted {n} secret blob(s) under the primary key")
    return 0


def cmd_keys(args: argparse.Namespace) -> int:
    from ragoptima.security.auth import ApiKeyStore, Role
    from ragoptima.settings import PlatformSettings

    s = PlatformSettings.from_env()
    store = ApiKeyStore(_db(args), s.key_hash_secret.get_secret_value())
    if args.keys_cmd == "create":
        rec, plaintext = store.create(args.tenant, args.name, Role(args.role),
                                      created_by="cli", ttl_days=args.ttl_days)
        print(json.dumps({**rec, "api_key": plaintext}, indent=2))
        print("store the api_key now; it cannot be shown again", file=sys.stderr)
    else:
        print(json.dumps(store.list_keys(args.tenant), indent=2))
    return 0


# ------------------------------------------------------------------ jobs / retention
def cmd_jobs(args: argparse.Namespace) -> int:
    from ragoptima.orchestration.runtime import runtime_from_env

    rt = runtime_from_env()
    if args.jobs_cmd == "list":
        total, items = rt.store.list_jobs(args.tenant, args.status, args.limit, 0)
        print(f"{total} job(s)")
        for j in items:
            print(f"  {j['id']}  {j['display_status']:<10} tenant={j['tenant_id']} "
                  f"attempt={j['attempt']}/{j['max_attempts']} study={j['study_id']}")
    else:
        rep = rt.manager.recover(redispatch_queued_older_than=300.0)
        print(json.dumps({"requeued": rep.requeued, "failed": rep.failed, "paused": rep.paused,
                          "cancelled": rep.cancelled, "redispatched": rep.redispatched}))
    return 0


def cmd_retention(args: argparse.Namespace) -> int:
    from ragoptima.security.pii import RetentionPolicy, apply_retention
    from ragoptima.settings import PlatformSettings

    s = PlatformSettings.from_env()
    rep = apply_retention(_db(args), RetentionPolicy(
        s.job_retention_days, s.case_retention_days, s.audit_retention_days),
        dry_run=args.dry_run)
    print(json.dumps(rep.__dict__, default=str))
    return 0


# ------------------------------------------------------------------ celery
def cmd_worker(args: argparse.Namespace) -> int:
    from ragoptima.orchestration.celery_app import get_celery_app
    from ragoptima.settings import PlatformSettings

    s = PlatformSettings.from_env()
    if not s.broker_url:
        print("error: set RAGOPTIMA_REDIS_URL (or RAGOPTIMA_CELERY_BROKER_URL)", file=sys.stderr)
        return 1
    app = get_celery_app(s)
    app.worker_main(["worker", "-Q", s.celery_queue, "-c", str(args.concurrency or s.max_concurrent_jobs),
                     "--loglevel", args.loglevel, "-n", "ragoptima@%h"])
    return 0


def cmd_beat(args: argparse.Namespace) -> int:
    from ragoptima.orchestration.celery_app import get_celery_app
    from ragoptima.settings import PlatformSettings

    s = PlatformSettings.from_env()
    if not s.broker_url:
        print("error: set RAGOPTIMA_REDIS_URL (or RAGOPTIMA_CELERY_BROKER_URL)", file=sys.stderr)
        return 1
    import tempfile

    schedule = os.environ.get("RAGOPTIMA_BEAT_SCHEDULE_FILE") or str(
        Path(tempfile.gettempdir()) / "ragoptima-beat-schedule")
    get_celery_app(s).Beat(loglevel=args.loglevel, schedule=schedule).run()
    return 0


def register_platform_commands(sub: Any) -> None:
    def common(p: argparse.ArgumentParser) -> None:
        p.add_argument("--database-url", default=None,
                       help="default: $RAGOPTIMA_DATABASE_URL or sqlite under $RAGOPTIMA_DATA_DIR")

    db = sub.add_parser("db", help="database migrations (Alembic)")
    dsub = db.add_subparsers(dest="db_cmd", required=True)
    for name in ("upgrade", "downgrade", "stamp"):
        p = dsub.add_parser(name)
        p.add_argument("revision", nargs="?", default="head" if name != "downgrade" else None)
        common(p)
    for name in ("current", "check"):
        common(dsub.add_parser(name))
    db.set_defaults(func=cmd_db)

    sec = sub.add_parser("secrets", help="encryption keys for connection settings")
    ssub = sec.add_subparsers(dest="secrets_cmd", required=True)
    ssub.add_parser("generate-key")
    common(ssub.add_parser("rotate", help="re-encrypt all secrets under the primary key"))
    sec.set_defaults(func=cmd_secrets)

    keys = sub.add_parser("keys", help="API keys (bootstrap the first admin key here)")
    ksub = keys.add_subparsers(dest="keys_cmd", required=True)
    kc = ksub.add_parser("create")
    kc.add_argument("--tenant", default="default")
    kc.add_argument("--name", required=True)
    kc.add_argument("--role", default="admin", choices=["viewer", "operator", "approver", "admin"])
    kc.add_argument("--ttl-days", type=int, default=None)
    common(kc)
    kl = ksub.add_parser("list")
    kl.add_argument("--tenant", default=None)
    common(kl)
    keys.set_defaults(func=cmd_keys)

    jobs = sub.add_parser("jobs", help="inspect/recover background jobs (uses RAGOPTIMA_* env)")
    jsub = jobs.add_subparsers(dest="jobs_cmd", required=True)
    jl = jsub.add_parser("list")
    jl.add_argument("--tenant", default=None)
    jl.add_argument("--status", default=None)
    jl.add_argument("--limit", type=int, default=50)
    jsub.add_parser("recover", help="reclaim jobs whose worker died; re-deliver lost messages")
    jobs.set_defaults(func=cmd_jobs)

    ret = sub.add_parser("retention", help="apply retention policy from RAGOPTIMA_*_RETENTION_DAYS")
    ret.add_argument("--dry-run", action="store_true")
    common(ret)
    ret.set_defaults(func=cmd_retention)

    w = sub.add_parser("worker", help="run a Celery worker (needs Redis)")
    w.add_argument("--concurrency", type=int, default=None)
    w.add_argument("--loglevel", default="INFO")
    w.set_defaults(func=cmd_worker)
    b = sub.add_parser("beat", help="run the Celery beat scheduler (recovery + retention)")
    b.add_argument("--loglevel", default="INFO")
    b.set_defaults(func=cmd_beat)
