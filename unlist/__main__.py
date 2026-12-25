"""Command line entry point: `python -m unlist ...` (or the `unlist` console script)."""
from __future__ import annotations

import argparse
import sys

from . import __version__, brokers, cases, config, db, letters, mailer


def _open():
    conn = db.connect()
    db.init_db(conn)
    letters.ensure_templates(conn)
    mailer.ensure_defaults(conn)
    brokers.ensure_seeded(conn)
    conn.commit()
    return conn


def cmd_serve(args) -> int:
    from waitress import serve

    from .web import create_app

    app = create_app()
    print(f"unlist {__version__} listening on http://{args.host}:{args.port}")
    print(f"data: {config.db_path()}")
    serve(app, host=args.host, port=args.port, threads=8)
    return 0


def cmd_refresh(_args) -> int:
    conn = _open()
    try:
        counts = brokers.refresh_ca_registry(conn)
        conn.commit()
        print(f"CPPA registry refreshed: {counts['added']} added, {counts['updated']} updated")
        print(f"brokers in registry: {brokers.broker_count(conn)}")
    except Exception as exc:
        print(f"refresh failed: {exc}", file=sys.stderr)
        return 1
    finally:
        conn.close()
    return 0


def cmd_import_seed(_args) -> int:
    conn = _open()
    try:
        out = brokers.load_seed(conn)
        conn.commit()
        print(f"seed imported: {out}")
        print(f"brokers in registry: {brokers.broker_count(conn)}")
    finally:
        conn.close()
    return 0


def cmd_stats(_args) -> int:
    conn = _open()
    try:
        d = cases.dashboard(conn)
        print(f"brokers: {d['brokers']['total']} total, {d['brokers']['relevant']} relevant to your regime")
        print(f"cases: {d['counts']}")
        print(f"outbox: {d['outbox']} | overdue: {d['overdue']} | attention: {len(d['attention'])}")
    finally:
        conn.close()
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="unlist", description="Self-hosted data-broker removal desk")
    p.add_argument("--version", action="version", version=f"unlist {__version__}")
    sub = p.add_subparsers(dest="cmd")
    serve = sub.add_parser("serve", help="run the web UI + background sender (default)")
    serve.add_argument("--host", default=config.host(), help="bind address (default 127.0.0.1)")
    serve.add_argument("--port", type=int, default=config.port(), help="port (default 8787)")
    sub.add_parser("refresh", help="download the latest California data broker registry and merge it")
    sub.add_parser("import-seed", help="re-import the bundled seed files (idempotent)")
    sub.add_parser("stats", help="print case counts")
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.cmd in (None, "serve"):
        if args.cmd is None:
            args.host, args.port = config.host(), config.port()
        return cmd_serve(args)
    if args.cmd == "refresh":
        return cmd_refresh(args)
    if args.cmd == "import-seed":
        return cmd_import_seed(args)
    if args.cmd == "stats":
        return cmd_stats(args)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
