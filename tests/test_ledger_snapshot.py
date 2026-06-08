from __future__ import annotations

import json
from copy import deepcopy
from datetime import UTC, datetime

from app.db import create_schema, session_scope
from app.ledger.service import (
    GENESIS_SUPPLY_MICRO,
    TREASURY_ACCOUNT,
    add_ledger_entry,
    create_bounty,
    ensure_genesis,
    pay_bounty,
)
from app.ledger.snapshot import (
    LEDGER_SNAPSHOT_SCHEMA,
    LEDGER_SNAPSHOT_SCHEMA_VERSION,
    account_merkle_proof,
    ledger_account_merkle_proof_json,
    ledger_snapshot,
    ledger_snapshot_json,
    ledger_snapshot_schema_json,
    snapshot_merkle_summary,
    verify_account_merkle_proof,
)
from app.models import LedgerEntry
from scripts.export_ledger_snapshot import main as export_ledger_snapshot_main
from scripts.export_ledger_snapshot import read_only_session_scope


def test_ledger_snapshot_exports_deterministic_integer_balances(sqlite_url: str) -> None:
    create_schema(sqlite_url)
    generated_at = datetime(2026, 6, 2, 12, 0, tzinfo=UTC)

    with session_scope(sqlite_url) as session:
        ensure_genesis(session)
        bounty = create_bounty(
            session,
            repo="ramimbo/mergework",
            issue_number=764,
            issue_url="https://github.com/ramimbo/mergework/issues/764",
            title="Snapshot exporter",
            reward_mrwk="12.5",
            max_awards=2,
            acceptance="Focused read-only ledger snapshot exporter.",
        )
        pay_bounty(
            session,
            bounty_id=bounty.id,
            to_account="github:alice",
            submission_url="https://github.com/ramimbo/mergework/pull/800",
            accepted_by="maintainer",
            verifier_result={"label": "mrwk:accepted"},
        )

        first = ledger_snapshot(
            session,
            generated_at=generated_at,
            source_mode="test",
            source_host="https://mrwk.example",
        )
        second = ledger_snapshot(
            session,
            generated_at=generated_at,
            source_mode="test",
            source_host="https://mrwk.example",
        )

    first_json = ledger_snapshot_json(first)
    second_json = ledger_snapshot_json(second)

    assert first == second
    assert first_json == second_json
    assert first_json.endswith("\n")
    assert json.loads(first_json) == first
    assert first["schema"] == LEDGER_SNAPSHOT_SCHEMA
    assert first["schema_version"] == LEDGER_SNAPSHOT_SCHEMA_VERSION
    assert first["generated_at"] == "2026-06-02T12:00:00.000000Z"
    assert first["source"] == {"mode": "test", "host": "https://mrwk.example"}
    assert first["proposal_validation"]["status"] == "partial"
    assert first["genesis_supply_microunits"] == GENESIS_SUPPLY_MICRO
    assert first["ledger_anchor"]["latest_sequence"] == 3
    assert isinstance(first["ledger_anchor"]["latest_entry_hash"], str)
    assert first["merkle"] == snapshot_merkle_summary(first["accounts"], first["ledger_anchor"])
    assert first["merkle"]["leaf_count"] == len(first["accounts"])
    assert len(first["merkle"]["root_hash"]) == 64
    assert first["merkle"]["ledger_anchor"] == first["ledger_anchor"]
    assert first["verification"] == {
        "hash_chain_ok": True,
        "supply_conservation_ok": True,
    }
    assert first["totals"] == {
        "credited_microunits": GENESIS_SUPPLY_MICRO + 25_000_000 + 12_500_000,
        "debited_microunits": 25_000_000 + 12_500_000,
        "net_supply_microunits": GENESIS_SUPPLY_MICRO,
    }
    assert first["accounts"] == [
        {"account": "github:alice", "balance_microunits": 12_500_000},
        {"account": "reserve:bounty:1", "balance_microunits": 12_500_000},
        {
            "account": TREASURY_ACCOUNT,
            "balance_microunits": GENESIS_SUPPLY_MICRO - 25_000_000,
        },
    ]
    assert all(isinstance(row["balance_microunits"], int) for row in first["accounts"])

    proof = account_merkle_proof(first, "github:alice")

    assert proof["account"] == "github:alice"
    assert proof["balance_microunits"] == 12_500_000
    assert proof["root_hash"] == first["merkle"]["root_hash"]
    assert proof["tree_hash"] == first["merkle"]["tree_hash"]
    assert verify_account_merkle_proof(proof) is True
    assert json.loads(ledger_account_merkle_proof_json(proof)) == proof


def test_ledger_snapshot_merkle_root_ignores_generation_metadata(sqlite_url: str) -> None:
    create_schema(sqlite_url)

    with session_scope(sqlite_url) as session:
        ensure_genesis(session)
        first = ledger_snapshot(
            session,
            generated_at=datetime(2026, 6, 2, 12, 0, tzinfo=UTC),
            source_mode="database",
            source_host="https://mrwk.example",
        )
        second = ledger_snapshot(
            session,
            generated_at=datetime(2026, 6, 3, 12, 0, tzinfo=UTC),
            source_mode="replica",
            source_host="https://replica.example",
        )

    assert first["generated_at"] != second["generated_at"]
    assert first["source"] != second["source"]
    assert first["merkle"] == second["merkle"]


def test_ledger_snapshot_single_account_merkle_proof(sqlite_url: str) -> None:
    create_schema(sqlite_url)

    with session_scope(sqlite_url) as session:
        ensure_genesis(session)
        snapshot = ledger_snapshot(session, generated_at=datetime(2026, 6, 2, tzinfo=UTC))

    proof = account_merkle_proof(snapshot, TREASURY_ACCOUNT)

    assert snapshot["merkle"]["leaf_count"] == 1
    assert proof["leaf_index"] == 0
    assert proof["siblings"] == []
    assert verify_account_merkle_proof(proof) is True

    tampered = deepcopy(proof)
    tampered["leaf_index"] = 1
    assert verify_account_merkle_proof(tampered) is False


def test_ledger_snapshot_merkle_proof_rejects_tampering(sqlite_url: str) -> None:
    create_schema(sqlite_url)

    with session_scope(sqlite_url) as session:
        ensure_genesis(session)
        bounty = create_bounty(
            session,
            repo="ramimbo/mergework",
            issue_number=765,
            issue_url="https://github.com/ramimbo/mergework/issues/765",
            title="Merkle proof exporter",
            reward_mrwk="2",
            max_awards=2,
            acceptance="Focused read-only account proof exporter.",
        )
        pay_bounty(
            session,
            bounty_id=bounty.id,
            to_account="github:alice",
            submission_url="https://github.com/ramimbo/mergework/pull/801",
            accepted_by="maintainer",
            verifier_result={"label": "mrwk:accepted"},
        )
        snapshot = ledger_snapshot(session, generated_at=datetime(2026, 6, 2, tzinfo=UTC))

    proof = account_merkle_proof(snapshot, "github:alice")

    assert len(proof["siblings"]) > 0
    assert verify_account_merkle_proof(proof) is True

    tampered_balance = deepcopy(proof)
    tampered_balance["balance_microunits"] += 1
    assert verify_account_merkle_proof(tampered_balance) is False

    tampered_sibling = deepcopy(proof)
    tampered_sibling["siblings"][0]["hash"] = "0" * 64
    assert verify_account_merkle_proof(tampered_sibling) is False

    tampered_root = deepcopy(proof)
    tampered_root["root_hash"] = "f" * 64
    assert verify_account_merkle_proof(tampered_root) is False

    tampered_anchor = deepcopy(proof)
    tampered_anchor["ledger_anchor"]["latest_sequence"] += 1
    assert verify_account_merkle_proof(tampered_anchor) is False

    tampered_position = deepcopy(proof)
    tampered_position["siblings"][0]["position"] = "left"
    assert verify_account_merkle_proof(tampered_position) is False


def test_ledger_snapshot_account_merkle_proof_requires_known_account(sqlite_url: str) -> None:
    create_schema(sqlite_url)

    with session_scope(sqlite_url) as session:
        ensure_genesis(session)
        snapshot = ledger_snapshot(session, generated_at=datetime(2026, 6, 2, tzinfo=UTC))

    try:
        account_merkle_proof(snapshot, "github:missing")
    except ValueError as exc:
        assert "account not found" in str(exc)
    else:
        raise AssertionError("expected missing account to fail")


def test_ledger_snapshot_reports_hash_chain_failure(sqlite_url: str) -> None:
    create_schema(sqlite_url)

    with session_scope(sqlite_url) as session:
        ensure_genesis(session)
        entry = session.get(LedgerEntry, 1)
        assert entry is not None
        entry.reference = "tampered-genesis"

        snapshot = ledger_snapshot(session, generated_at=datetime(2026, 6, 2, tzinfo=UTC))

    assert snapshot["verification"]["hash_chain_ok"] is False
    assert snapshot["verification"]["supply_conservation_ok"] is True


def test_ledger_snapshot_reports_supply_conservation_failure(sqlite_url: str) -> None:
    create_schema(sqlite_url)

    with session_scope(sqlite_url) as session:
        ensure_genesis(session)
        add_ledger_entry(
            session,
            entry_type="test_airdrop",
            from_account=None,
            to_account="github:alice",
            amount_microunits=1,
            reference="test-airdrop",
        )

        snapshot = ledger_snapshot(session, generated_at=datetime(2026, 6, 2, tzinfo=UTC))

    assert snapshot["verification"]["hash_chain_ok"] is True
    assert snapshot["verification"]["supply_conservation_ok"] is False
    assert snapshot["totals"]["net_supply_microunits"] == GENESIS_SUPPLY_MICRO + 1


def test_ledger_snapshot_handles_empty_ledger(sqlite_url: str) -> None:
    create_schema(sqlite_url)

    with session_scope(sqlite_url) as session:
        snapshot = ledger_snapshot(session, generated_at=datetime(2026, 6, 2, tzinfo=UTC))

    assert snapshot["ledger_anchor"] == {"latest_sequence": 0, "latest_entry_hash": None}
    assert snapshot["accounts"] == []
    assert snapshot["merkle"] == snapshot_merkle_summary([], snapshot["ledger_anchor"])
    assert snapshot["merkle"]["leaf_count"] == 0
    assert len(snapshot["merkle"]["root_hash"]) == 64
    assert snapshot["totals"] == {
        "credited_microunits": 0,
        "debited_microunits": 0,
        "net_supply_microunits": 0,
    }
    assert snapshot["verification"] == {
        "hash_chain_ok": True,
        "supply_conservation_ok": False,
    }


def test_exporter_read_only_session_rolls_back_writes(sqlite_url: str) -> None:
    create_schema(sqlite_url)

    with read_only_session_scope(sqlite_url) as session:
        ensure_genesis(session)

    with session_scope(sqlite_url) as session:
        assert session.get(LedgerEntry, 1) is None


def test_exporter_main_accepts_schema_argv(capsys) -> None:
    assert export_ledger_snapshot_main(["--schema"]) == 0

    schema = json.loads(capsys.readouterr().out)

    assert schema["$id"] == LEDGER_SNAPSHOT_SCHEMA


def test_exporter_main_accepts_snapshot_argv(sqlite_url: str, capsys) -> None:
    create_schema(sqlite_url)

    with session_scope(sqlite_url) as session:
        ensure_genesis(session)

    assert (
        export_ledger_snapshot_main(
            [
                "--database-url",
                sqlite_url,
                "--source-host",
                "https://mrwk.example",
                "--source-mode",
                "test",
            ]
        )
        == 0
    )

    snapshot = json.loads(capsys.readouterr().out)

    assert snapshot["source"] == {"mode": "test", "host": "https://mrwk.example"}
    assert snapshot["ledger_anchor"]["latest_sequence"] == 1
    assert snapshot["merkle"]["leaf_count"] == 1
    assert snapshot["verification"]["hash_chain_ok"] is True


def test_exporter_main_accepts_account_proof_and_verifies(
    sqlite_url: str, capsys, tmp_path
) -> None:
    create_schema(sqlite_url)

    with session_scope(sqlite_url) as session:
        ensure_genesis(session)

    assert (
        export_ledger_snapshot_main(
            [
                "--database-url",
                sqlite_url,
                "--account-proof",
                TREASURY_ACCOUNT,
            ]
        )
        == 0
    )

    proof = json.loads(capsys.readouterr().out)

    assert proof["account"] == TREASURY_ACCOUNT
    assert verify_account_merkle_proof(proof) is True

    proof_path = tmp_path / "account-proof.json"
    proof_path.write_text(ledger_account_merkle_proof_json(proof), encoding="utf-8")

    assert export_ledger_snapshot_main(["--verify-account-proof", str(proof_path)]) == 0
    assert capsys.readouterr().out == "account proof ok\n"

    proof["root_hash"] = "0" * 64
    proof_path.write_text(json.dumps(proof), encoding="utf-8")

    assert export_ledger_snapshot_main(["--verify-account-proof", str(proof_path)]) == 1
    assert capsys.readouterr().out == "account proof invalid\n"


def test_ledger_snapshot_schema_is_deterministic_json() -> None:
    schema = json.loads(ledger_snapshot_schema_json())

    assert schema["$id"] == LEDGER_SNAPSHOT_SCHEMA
    assert schema["properties"]["accounts"]["items"]["properties"]["balance_microunits"] == {
        "type": "integer"
    }
    assert schema["properties"]["merkle"]["properties"]["schema"]["const"] == (
        "mergework.account_balance_merkle.v1"
    )
    assert ledger_snapshot_schema_json() == ledger_snapshot_schema_json()
