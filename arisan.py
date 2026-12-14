"""Arisan Stellar — rotating savings circles enforced by the ledger.

An *arisan* is Indonesia's rotating savings circle: every round, each member
contributes a fixed amount and one member takes the whole pot, until everyone
has had a turn. Offline it runs on trust in the organizer. Here the two
trust-critical steps are moved onto Stellar itself:

1. The payout order is committed up front. The rotation is derived
   deterministically from the member list and a public seed, and its SHA-256
   commitment is anchored on-chain before round 1, so the organizer cannot
   quietly reshuffle who gets paid first.

2. The pot is a native *claimable balance*, not money sitting in the
   organizer's account. The round winner can claim it only at/after the
   round date (time predicate), and the organizer can reclaim it only after
   a grace period if the winner never shows up. Nobody can take the pot
   early, and it can never be stranded.

No smart contract, no custodian, no backend, no dependencies: just Stellar
claimable balances with time predicates, settling in ~5 seconds for a
fraction of a cent — the properties that make arisan viable for small
weekly pots.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass

from stellar_lite import (
    TESTNET_PASSPHRASE,
    Horizon,
    HorizonError,
    Keypair,
    build_envelope,
    fund_testnet,
    op_claim_claimable_balance,
    op_create_claimable_balance,
    op_manage_data,
    op_payment,
)

__all__ = [
    "ArisanClient",
    "Keypair",
    "PotTerms",
    "rotation_order",
    "schedule_commitment",
    "winner_for_round",
]


# --------------------------------------------------------------------------
# Rotation schedule (pure, deterministic, testable offline)
# --------------------------------------------------------------------------

def rotation_order(members: list[str], seed: str) -> list[str]:
    """Deterministic payout order for a circle.

    Members are sorted by SHA-256(seed || member), so anyone with the member
    list and the seed can recompute the exact order — and the organizer
    cannot change it after the commitment is published without detection.
    """
    if len(members) < 2:
        raise ValueError("an arisan circle needs at least 2 members")
    if len(set(members)) != len(members):
        raise ValueError("duplicate member in circle")
    return sorted(
        members,
        key=lambda m: hashlib.sha256(f"{seed}|{m}".encode()).hexdigest(),
    )


def schedule_commitment(members: list[str], seed: str, contribution: str) -> str:
    """SHA-256 commitment to the full circle terms, safe to publish on-chain."""
    payload = json.dumps(
        {
            "members": members,
            "seed": seed,
            "contribution_xlm": contribution,
            "order": rotation_order(members, seed),
        },
        sort_keys=True,
    )
    return hashlib.sha256(payload.encode()).hexdigest()


def winner_for_round(members: list[str], seed: str, round_index: int) -> str:
    order = rotation_order(members, seed)
    if not 0 <= round_index < len(order):
        raise ValueError(f"round {round_index} outside 0..{len(order) - 1}")
    return order[round_index]


@dataclass
class PotTerms:
    winner: str          # public key of this round's winner
    organizer: str       # public key that may reclaim after the grace period
    amount_xlm: str      # total pot, e.g. "40"
    claim_after: int     # unix time the winner may claim from
    reclaim_after: int   # unix time the organizer may reclaim from

    def validate(self) -> None:
        if float(self.amount_xlm) <= 0:
            raise ValueError("pot amount must be positive")
        if self.reclaim_after <= self.claim_after:
            raise ValueError("reclaim time must be after claim time")
        Keypair.raw_from_public(self.winner)
        Keypair.raw_from_public(self.organizer)

    def claimants(self) -> list[tuple[str, int]]:
        self.validate()
        return [
            (self.winner, self.claim_after),
            (self.organizer, self.reclaim_after),
        ]


# --------------------------------------------------------------------------
# On-chain operations (Stellar testnet by default)
# --------------------------------------------------------------------------

class ArisanClient:
    def __init__(self, horizon_url: str = "https://horizon-testnet.stellar.org",
                 passphrase: str = TESTNET_PASSPHRASE):
        self.horizon = Horizon(horizon_url)
        self.passphrase = passphrase

    def _submit(self, source: Keypair, operations: list[bytes],
                memo: str | None = None) -> dict:
        sequence = self.horizon.sequence(source.public_key) + 1
        envelope = build_envelope(
            source, sequence, operations, memo, self.passphrase
        )
        try:
            return self.horizon.submit(envelope)
        except HorizonError as exc:
            # A timed-out submit may still have landed; resubmitting the
            # same envelope then fails with tx_bad_seq. Recover its hash.
            codes = exc.body.get("extras", {}).get("result_codes", {})
            if codes.get("transaction") == "tx_bad_seq":
                latest = self.horizon.latest_tx(source.public_key)
                if int(latest["source_account_sequence"]) == sequence:
                    return latest
            raise

    def balance_xlm(self, public_key: str) -> str:
        return self.horizon.balance_xlm(public_key)

    @staticmethod
    def fund_testnet(public_key: str) -> None:
        fund_testnet(public_key)

    def anchor_commitment(self, organizer: Keypair, commitment_hex: str) -> dict:
        """Publish the schedule commitment in the organizer's manage-data."""
        return self._submit(
            organizer,
            [op_manage_data("arisan_commitment", bytes.fromhex(commitment_hex))],
        )

    def contribute(self, member: Keypair, pot_account: str,
                   amount_xlm: str, round_index: int) -> dict:
        """One member's contribution for one round, memo-tagged by round."""
        return self._submit(
            member,
            [op_payment(pot_account, amount_xlm)],
            memo=f"arisan-round-{round_index}",
        )

    def create_pot(self, organizer: Keypair, terms: PotTerms) -> dict:
        """Lock the collected pot into a claimable balance for the winner."""
        return self._submit(
            organizer,
            [op_create_claimable_balance(terms.amount_xlm, terms.claimants())],
            memo="arisan-pot",
        )

    def claim_pot(self, claimant: Keypair, balance_id: str) -> dict:
        return self._submit(
            claimant, [op_claim_claimable_balance(balance_id)]
        )

    def find_pot_balance_id(self, create_tx_hash: str) -> str:
        """Resolve the claimable balance id created by a transaction."""
        for effect in self.horizon.effects_for_tx(create_tx_hash):
            if effect["type"] == "claimable_balance_created":
                return effect["balance_id"]
        raise LookupError(f"no claimable balance created in {create_tx_hash}")
