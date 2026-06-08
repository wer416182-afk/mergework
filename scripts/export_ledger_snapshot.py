from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from pathlib import Path

if __package__ in {None, ""}:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sqlalchemy.orm import Session, sessionmaker

from app.config import get_settings
from app.db import make_engine
from app.ledger.snapshot import (
    account_merkle_proof,
    ledger_account_merkle_proof_json,
    ledger_snapshot,
    ledger_snapshot_json,
    ledger_snapshot_schema_json,
    verify_account_merkle_proof,
)


@contextmanager
def read_only_session_scope(database_url: str) -> Iterator[Session]:
    engine = make_engine(database_url)
    factory = sessionmaker(bind=engine, future=True, expire_on_commit=False)
    session = factory()
    try:
        yield session
    finally:
        session.rollback()
        session.close()
        engine.dispose()


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Export a read-only MRWK ledger snapshot.")
    parser.add_argument("--database-url", help="Database URL. Defaults to MERGEWORK_DATABASE_URL.")
    parser.add_argument("--source-host", help="Public source host/origin for snapshot metadata.")
    parser.add_argument(
        "--source-mode",
        default="database",
        help="Source mode label for snapshot metadata. Defaults to database.",
    )
    parser.add_argument(
        "--schema",
        action="store_true",
        help="Print the ledger snapshot JSON Schema instead of a live snapshot.",
    )
    parser.add_argument(
        "--account-proof",
        metavar="ACCOUNT",
        help="Print a Merkle account-balance proof for ACCOUNT instead of the full snapshot.",
    )
    parser.add_argument(
        "--verify-account-proof",
        metavar="PATH",
        type=Path,
        help="Verify a Merkle account-balance proof JSON file and exit 0 on success.",
    )
    args = parser.parse_args(argv)
    if args.schema and args.account_proof:
        parser.error("--schema cannot be combined with --account-proof")
    if args.schema and args.verify_account_proof:
        parser.error("--schema cannot be combined with --verify-account-proof")
    if args.account_proof and args.verify_account_proof:
        parser.error("--account-proof cannot be combined with --verify-account-proof")
    if args.schema:
        sys.stdout.write(ledger_snapshot_schema_json())
        return 0
    if args.verify_account_proof:
        proof = json.loads(args.verify_account_proof.read_text(encoding="utf-8"))
        if not isinstance(proof, dict):
            sys.stdout.write("account proof invalid\n")
            return 1
        if verify_account_merkle_proof(proof):
            sys.stdout.write("account proof ok\n")
            return 0
        sys.stdout.write("account proof invalid\n")
        return 1

    settings = get_settings()
    database_url = args.database_url or settings.database_url
    source_host = args.source_host if args.source_host is not None else settings.public_base_url
    with read_only_session_scope(database_url) as session:
        snapshot = ledger_snapshot(
            session,
            source_mode=args.source_mode,
            source_host=source_host,
        )
        if args.account_proof:
            sys.stdout.write(
                ledger_account_merkle_proof_json(account_merkle_proof(snapshot, args.account_proof))
            )
        else:
            sys.stdout.write(ledger_snapshot_json(snapshot))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
