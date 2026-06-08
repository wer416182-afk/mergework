from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.ledger.service import (
    GENESIS_SUPPLY_MICRO,
    canonical_json,
    verify_hash_chain,
    verify_supply_conservation,
)
from app.models import LedgerEntry

LEDGER_SNAPSHOT_SCHEMA = "mergework.ledger_snapshot.v1"
LEDGER_SNAPSHOT_SCHEMA_VERSION = 1
LEDGER_SNAPSHOT_MERKLE_SCHEMA = "mergework.account_balance_merkle.v1"
LEDGER_SNAPSHOT_ACCOUNT_PROOF_SCHEMA = "mergework.account_balance_proof.v1"
LEDGER_SNAPSHOT_MERKLE_SCHEMA_VERSION = 1
SHA256_HEX_LENGTH = 64
PROPOSAL_VALIDATION_EXPLANATION = (
    "Snapshot verification covers committed ledger entries, the ledger hash chain, "
    "and fixed-supply conservation. It does not replay every historical treasury "
    "proposal, challenge, or governance rule, and it does not treat pending proposals "
    "as committed ledger state."
)

LEDGER_SNAPSHOT_JSON_SCHEMA: dict[str, Any] = {
    "$schema": "https://json-schema.org/draft/2020-12/schema",
    "$id": LEDGER_SNAPSHOT_SCHEMA,
    "type": "object",
    "required": [
        "schema",
        "schema_version",
        "generated_at",
        "source",
        "proposal_validation",
        "ledger_anchor",
        "genesis_supply_microunits",
        "accounts",
        "merkle",
        "totals",
        "verification",
    ],
    "properties": {
        "schema": {"const": LEDGER_SNAPSHOT_SCHEMA},
        "schema_version": {"const": LEDGER_SNAPSHOT_SCHEMA_VERSION},
        "generated_at": {"type": "string"},
        "source": {
            "type": "object",
            "required": ["mode", "host"],
            "properties": {
                "mode": {"type": "string"},
                "host": {"type": ["string", "null"]},
            },
            "additionalProperties": False,
        },
        "proposal_validation": {
            "type": "object",
            "required": ["status", "explanation"],
            "properties": {
                "status": {"const": "partial"},
                "explanation": {"type": "string"},
            },
            "additionalProperties": False,
        },
        "ledger_anchor": {
            "type": "object",
            "required": ["latest_sequence", "latest_entry_hash"],
            "properties": {
                "latest_sequence": {"type": "integer"},
                "latest_entry_hash": {"type": ["string", "null"]},
            },
            "additionalProperties": False,
        },
        "genesis_supply_microunits": {"type": "integer"},
        "accounts": {
            "type": "array",
            "items": {
                "type": "object",
                "required": ["account", "balance_microunits"],
                "properties": {
                    "account": {"type": "string"},
                    "balance_microunits": {"type": "integer"},
                },
                "additionalProperties": False,
            },
        },
        "merkle": {
            "type": "object",
            "required": [
                "schema",
                "schema_version",
                "hash_algorithm",
                "leaf_count",
                "tree_hash",
                "root_hash",
                "ledger_anchor",
                "leaf_format",
                "node_format",
                "root_format",
            ],
            "properties": {
                "schema": {"const": LEDGER_SNAPSHOT_MERKLE_SCHEMA},
                "schema_version": {"const": LEDGER_SNAPSHOT_MERKLE_SCHEMA_VERSION},
                "hash_algorithm": {"const": "sha256"},
                "leaf_count": {"type": "integer", "minimum": 0},
                "tree_hash": {"type": "string"},
                "root_hash": {"type": "string"},
                "ledger_anchor": {
                    "type": "object",
                    "required": ["latest_sequence", "latest_entry_hash"],
                    "properties": {
                        "latest_sequence": {"type": "integer"},
                        "latest_entry_hash": {"type": ["string", "null"]},
                    },
                    "additionalProperties": False,
                },
                "leaf_format": {"type": "string"},
                "node_format": {"type": "string"},
                "root_format": {"type": "string"},
            },
            "additionalProperties": False,
        },
        "totals": {
            "type": "object",
            "required": [
                "credited_microunits",
                "debited_microunits",
                "net_supply_microunits",
            ],
            "properties": {
                "credited_microunits": {"type": "integer"},
                "debited_microunits": {"type": "integer"},
                "net_supply_microunits": {"type": "integer"},
            },
            "additionalProperties": False,
        },
        "verification": {
            "type": "object",
            "required": ["hash_chain_ok", "supply_conservation_ok"],
            "properties": {
                "hash_chain_ok": {"type": "boolean"},
                "supply_conservation_ok": {"type": "boolean"},
            },
            "additionalProperties": False,
        },
    },
    "additionalProperties": False,
}


def ledger_snapshot(
    session: Session,
    *,
    generated_at: datetime | None = None,
    source_mode: str = "database",
    source_host: str | None = None,
) -> dict[str, Any]:
    generated = generated_at or datetime.now(UTC)
    entries = list(session.scalars(select(LedgerEntry).order_by(LedgerEntry.sequence)).all())
    latest_entry = entries[-1] if entries else None
    accounts = _account_balances(entries)
    ledger_anchor = {
        "latest_sequence": latest_entry.sequence if latest_entry else 0,
        "latest_entry_hash": latest_entry.entry_hash if latest_entry else None,
    }
    totals = _ledger_totals(entries)
    return {
        "schema": LEDGER_SNAPSHOT_SCHEMA,
        "schema_version": LEDGER_SNAPSHOT_SCHEMA_VERSION,
        "generated_at": _utc_timestamp(generated),
        "source": {
            "mode": source_mode,
            "host": source_host,
        },
        "proposal_validation": {
            "status": "partial",
            "explanation": PROPOSAL_VALIDATION_EXPLANATION,
        },
        "ledger_anchor": ledger_anchor,
        "genesis_supply_microunits": GENESIS_SUPPLY_MICRO,
        "accounts": accounts,
        "merkle": snapshot_merkle_summary(accounts, ledger_anchor),
        "totals": totals,
        "verification": {
            "hash_chain_ok": verify_hash_chain(session),
            "supply_conservation_ok": verify_supply_conservation(session),
        },
    }


def ledger_snapshot_json(snapshot: dict[str, Any]) -> str:
    return canonical_json(snapshot) + "\n"


def ledger_account_merkle_proof_json(proof: dict[str, Any]) -> str:
    return canonical_json(proof) + "\n"


def ledger_snapshot_schema_json() -> str:
    return (
        json.dumps(
            LEDGER_SNAPSHOT_JSON_SCHEMA,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=True,
        )
        + "\n"
    )


def snapshot_merkle_summary(
    accounts: list[dict[str, Any]], ledger_anchor: dict[str, Any]
) -> dict[str, Any]:
    sorted_accounts = _normalized_snapshot_accounts(accounts)
    normalized_anchor = _normalized_ledger_anchor(ledger_anchor)
    leaf_hashes = _account_leaf_hashes(sorted_accounts)
    tree_hash = _merkle_tree_hash(leaf_hashes)
    return {
        "schema": LEDGER_SNAPSHOT_MERKLE_SCHEMA,
        "schema_version": LEDGER_SNAPSHOT_MERKLE_SCHEMA_VERSION,
        "hash_algorithm": "sha256",
        "leaf_count": len(sorted_accounts),
        "tree_hash": tree_hash,
        "root_hash": _snapshot_root_hash(tree_hash, len(sorted_accounts), normalized_anchor),
        "ledger_anchor": normalized_anchor,
        "leaf_format": "sha256(canonical-json mergework.snapshot_merkle.leaf.v1)",
        "node_format": "sha256(canonical-json mergework.snapshot_merkle.node.v1)",
        "root_format": "sha256(canonical-json mergework.snapshot_merkle.root.v1)",
    }


def account_merkle_proof(snapshot: dict[str, Any], account: str) -> dict[str, Any]:
    accounts = _normalized_snapshot_accounts(_snapshot_accounts(snapshot))
    ledger_anchor = _normalized_ledger_anchor(_snapshot_ledger_anchor(snapshot))
    leaf_hashes = _account_leaf_hashes(accounts)
    for index, row in enumerate(accounts):
        if row["account"] != account:
            continue
        leaf_hash = leaf_hashes[index]
        merkle = snapshot_merkle_summary(accounts, ledger_anchor)
        return {
            "schema": LEDGER_SNAPSHOT_ACCOUNT_PROOF_SCHEMA,
            "schema_version": LEDGER_SNAPSHOT_MERKLE_SCHEMA_VERSION,
            "hash_algorithm": "sha256",
            "account": row["account"],
            "balance_microunits": row["balance_microunits"],
            "leaf_index": index,
            "leaf_count": len(accounts),
            "leaf_hash": leaf_hash,
            "siblings": _merkle_path(leaf_hashes, index),
            "tree_hash": merkle["tree_hash"],
            "root_hash": merkle["root_hash"],
            "ledger_anchor": ledger_anchor,
        }
    raise ValueError(f"account not found in snapshot: {account}")


def verify_account_merkle_proof(proof: dict[str, Any]) -> bool:
    try:
        if proof["schema"] != LEDGER_SNAPSHOT_ACCOUNT_PROOF_SCHEMA:
            return False
        if proof["schema_version"] != LEDGER_SNAPSHOT_MERKLE_SCHEMA_VERSION:
            return False
        if proof["hash_algorithm"] != "sha256":
            return False
        account = proof["account"]
        balance_microunits = proof["balance_microunits"]
        leaf_index = proof["leaf_index"]
        leaf_count = proof["leaf_count"]
        if not isinstance(account, str) or not account:
            return False
        if isinstance(balance_microunits, bool) or not isinstance(balance_microunits, int):
            return False
        if isinstance(leaf_index, bool) or not isinstance(leaf_index, int):
            return False
        if isinstance(leaf_count, bool) or not isinstance(leaf_count, int):
            return False
        if leaf_count <= 0 or leaf_index < 0 or leaf_index >= leaf_count:
            return False
        expected_leaf_hash = _account_leaf_hash(
            leaf_index,
            account=account,
            balance_microunits=balance_microunits,
        )
        if proof["leaf_hash"] != expected_leaf_hash:
            return False
        current_hash = expected_leaf_hash
        current_index = leaf_index
        level_count = leaf_count
        siblings = proof["siblings"]
        if not isinstance(siblings, list):
            return False
        for sibling in siblings:
            if level_count <= 1:
                return False
            if not isinstance(sibling, dict):
                return False
            position = sibling.get("position")
            sibling_hash = sibling.get("hash")
            if position not in {"left", "right"}:
                return False
            if not isinstance(sibling_hash, str) or not _is_sha256_hex(sibling_hash):
                return False
            expected_position = "right" if current_index % 2 == 0 else "left"
            if position != expected_position:
                return False
            if position == "right":
                current_hash = _node_hash(current_hash, sibling_hash)
            else:
                current_hash = _node_hash(sibling_hash, current_hash)
            current_index //= 2
            level_count = (level_count + 1) // 2
        if level_count != 1:
            return False
        if proof["tree_hash"] != current_hash:
            return False
        ledger_anchor = _normalized_ledger_anchor(proof["ledger_anchor"])
        root_hash = _snapshot_root_hash(current_hash, leaf_count, ledger_anchor)
        proof_root_hash = proof["root_hash"]
        if not isinstance(proof_root_hash, str) or not _is_sha256_hex(proof_root_hash):
            return False
        return proof_root_hash == root_hash
    except (KeyError, TypeError, ValueError):
        return False


def _ledger_totals(entries: list[LedgerEntry]) -> dict[str, int]:
    credited_microunits = sum(entry.amount_microunits for entry in entries)
    debited_microunits = sum(
        entry.amount_microunits for entry in entries if entry.from_account is not None
    )
    return {
        "credited_microunits": credited_microunits,
        "debited_microunits": debited_microunits,
        "net_supply_microunits": credited_microunits - debited_microunits,
    }


def _account_balances(entries: list[LedgerEntry]) -> list[dict[str, Any]]:
    balances: dict[str, int] = {}
    for entry in entries:
        if entry.to_account is not None:
            balances[entry.to_account] = balances.get(entry.to_account, 0) + entry.amount_microunits
        if entry.from_account is not None:
            balances[entry.from_account] = (
                balances.get(entry.from_account, 0) - entry.amount_microunits
            )
    return [
        {"account": account, "balance_microunits": balances[account]}
        for account in sorted(balances)
    ]


def _utc_timestamp(value: datetime) -> str:
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)
    return value.astimezone(UTC).isoformat(timespec="microseconds").replace("+00:00", "Z")


def _snapshot_accounts(snapshot: dict[str, Any]) -> list[dict[str, Any]]:
    accounts = snapshot.get("accounts")
    if not isinstance(accounts, list):
        raise ValueError("snapshot accounts must be a list")
    return accounts


def _snapshot_ledger_anchor(snapshot: dict[str, Any]) -> dict[str, Any]:
    ledger_anchor = snapshot.get("ledger_anchor")
    if not isinstance(ledger_anchor, dict):
        raise ValueError("snapshot ledger_anchor must be an object")
    return ledger_anchor


def _normalized_snapshot_accounts(accounts: list[dict[str, Any]]) -> list[dict[str, Any]]:
    normalized: list[dict[str, Any]] = []
    seen: set[str] = set()
    for row in accounts:
        if not isinstance(row, dict):
            raise ValueError("snapshot account rows must be objects")
        account = row.get("account")
        balance_microunits = row.get("balance_microunits")
        if not isinstance(account, str) or not account:
            raise ValueError("snapshot account must be a non-empty string")
        if account in seen:
            raise ValueError("snapshot accounts must be unique")
        if isinstance(balance_microunits, bool) or not isinstance(balance_microunits, int):
            raise ValueError("snapshot balance_microunits must be an integer")
        seen.add(account)
        normalized.append({"account": account, "balance_microunits": balance_microunits})
    return sorted(normalized, key=lambda row: row["account"])


def _normalized_ledger_anchor(ledger_anchor: dict[str, Any]) -> dict[str, Any]:
    latest_sequence = ledger_anchor.get("latest_sequence")
    latest_entry_hash = ledger_anchor.get("latest_entry_hash")
    if isinstance(latest_sequence, bool) or not isinstance(latest_sequence, int):
        raise ValueError("latest_sequence must be an integer")
    if latest_sequence < 0:
        raise ValueError("latest_sequence must be non-negative")
    if latest_sequence == 0:
        if latest_entry_hash is not None:
            raise ValueError("empty ledger anchor must not include an entry hash")
    elif not _is_sha256_hex(latest_entry_hash):
        raise ValueError("latest_entry_hash must be a sha256 hex string")
    return {"latest_sequence": latest_sequence, "latest_entry_hash": latest_entry_hash}


def _is_sha256_hex(value: Any) -> bool:
    if not isinstance(value, str) or len(value) != SHA256_HEX_LENGTH:
        return False
    return all(char in "0123456789abcdef" for char in value)


def _account_leaf_hashes(accounts: list[dict[str, Any]]) -> list[str]:
    return [
        _account_leaf_hash(
            index,
            account=row["account"],
            balance_microunits=row["balance_microunits"],
        )
        for index, row in enumerate(accounts)
    ]


def _account_leaf_hash(index: int, *, account: str, balance_microunits: int) -> str:
    return _hash_payload(
        {
            "domain": "mergework.snapshot_merkle.leaf.v1",
            "schema_version": LEDGER_SNAPSHOT_MERKLE_SCHEMA_VERSION,
            "leaf_index": index,
            "account": account,
            "balance_microunits": balance_microunits,
        }
    )


def _node_hash(left_hash: str, right_hash: str) -> str:
    return _hash_payload(
        {
            "domain": "mergework.snapshot_merkle.node.v1",
            "schema_version": LEDGER_SNAPSHOT_MERKLE_SCHEMA_VERSION,
            "left": left_hash,
            "right": right_hash,
        }
    )


def _merkle_tree_hash(leaf_hashes: list[str]) -> str:
    if not leaf_hashes:
        return _hash_payload(
            {
                "domain": "mergework.snapshot_merkle.empty.v1",
                "schema_version": LEDGER_SNAPSHOT_MERKLE_SCHEMA_VERSION,
            }
        )
    level = list(leaf_hashes)
    while len(level) > 1:
        if len(level) % 2:
            level.append(level[-1])
        level = [_node_hash(level[index], level[index + 1]) for index in range(0, len(level), 2)]
    return level[0]


def _snapshot_root_hash(tree_hash: str, leaf_count: int, ledger_anchor: dict[str, Any]) -> str:
    return _hash_payload(
        {
            "domain": "mergework.snapshot_merkle.root.v1",
            "schema_version": LEDGER_SNAPSHOT_MERKLE_SCHEMA_VERSION,
            "leaf_count": leaf_count,
            "tree_hash": tree_hash,
            "ledger_anchor": ledger_anchor,
        }
    )


def _merkle_path(leaf_hashes: list[str], leaf_index: int) -> list[dict[str, str]]:
    path: list[dict[str, str]] = []
    level = list(leaf_hashes)
    current_index = leaf_index
    while len(level) > 1:
        if len(level) % 2:
            level.append(level[-1])
        if current_index % 2 == 0:
            sibling_index = current_index + 1
            position = "right"
        else:
            sibling_index = current_index - 1
            position = "left"
        path.append({"position": position, "hash": level[sibling_index]})
        current_index //= 2
        level = [_node_hash(level[index], level[index + 1]) for index in range(0, len(level), 2)]
    return path


def _hash_payload(payload: dict[str, Any]) -> str:
    return hashlib.sha256(canonical_json(payload).encode()).hexdigest()
