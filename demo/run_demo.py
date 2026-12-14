"""End-to-end Arisan Stellar demo on Stellar testnet.

One command:  python demo/run_demo.py

Creates a 4-member circle, anchors the schedule commitment on-chain,
collects round-0 contributions, locks the pot into a claimable balance
the winner can only claim after the round time, proves an early claim is
rejected by the ledger, waits, and lets the winner claim. Prints every
transaction hash and writes demo/evidence.json (public data only).
"""

import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from stellar_lite import HorizonError, Keypair  # noqa: E402

from arisan import (  # noqa: E402
    ArisanClient,
    PotTerms,
    rotation_order,
    schedule_commitment,
)

NAMES = ["Sari (organizer)", "Budi", "Rina", "Agus"]
CONTRIBUTION = "10"          # XLM per member per round (testnet)
SEED = "arisan-demo-2026-12"
CLAIM_DELAY_S = 180          # round "date" is 3 min out, so the demo is watchable
GRACE_S = 7 * 24 * 3600      # organizer reclaim opens a week after claim opens

EXPLORER = "https://stellar.expert/explorer/testnet/tx/"


def log(step: str, tx_hash: str | None = None) -> None:
    print(f"  {step}")
    if tx_hash:
        print(f"    tx {tx_hash}\n    {EXPLORER}{tx_hash}")


def main() -> None:
    client = ArisanClient()
    people = {name: Keypair.random() for name in NAMES}
    organizer = people[NAMES[0]]
    members = [kp.public_key for kp in people.values()]
    name_of = {kp.public_key: name for name, kp in people.items()}
    evidence: dict = {"network": "stellar-testnet", "transactions": {}}

    print("1) Funding 4 fresh testnet accounts via Friendbot")
    for name, kp in people.items():
        client.fund_testnet(kp.public_key)
        print(f"  {name}: {kp.public_key}  balance {client.balance_xlm(kp.public_key)} XLM")

    order = rotation_order(members, SEED)
    commitment = schedule_commitment(members, SEED, CONTRIBUTION)
    print("\n2) Payout order (deterministic from member list + seed):")
    for i, member in enumerate(order):
        print(f"  round {i}: {name_of[member]}")
    print(f"  schedule commitment sha256: {commitment}")

    resp = client.anchor_commitment(organizer, commitment)
    evidence["transactions"]["anchor_commitment"] = resp["hash"]
    log("commitment anchored in organizer manage-data", resp["hash"])

    winner_key = order[0]
    winner = people[name_of[winner_key]]
    print(f"\n3) Round 0 — everyone contributes {CONTRIBUTION} XLM, "
          f"winner is {name_of[winner_key]}")
    for name, kp in people.items():
        if kp is organizer:
            continue
        resp = client.contribute(kp, organizer.public_key, CONTRIBUTION, 0)
        evidence["transactions"][f"contribution_{name}"] = resp["hash"]
        log(f"{name} contributed", resp["hash"])

    pot = str(int(CONTRIBUTION) * len(members))
    now = int(time.time())
    terms = PotTerms(
        winner=winner_key,
        organizer=organizer.public_key,
        amount_xlm=pot,
        claim_after=now + CLAIM_DELAY_S,
        reclaim_after=now + CLAIM_DELAY_S + GRACE_S,
    )
    resp = client.create_pot(organizer, terms)
    balance_id = client.find_pot_balance_id(resp["hash"])
    evidence["transactions"]["create_pot"] = resp["hash"]
    evidence["claimable_balance_id"] = balance_id
    print(f"\n4) Pot of {pot} XLM locked as claimable balance {balance_id}")
    log(f"winner may claim at/after unix {terms.claim_after}; "
        f"organizer reclaim at/after {terms.reclaim_after}", resp["hash"])

    print("\n5) Winner tries to claim EARLY — the ledger must refuse")
    try:
        client.claim_pot(winner, balance_id)
        print("  !! early claim succeeded — predicate broken")
        evidence["early_claim_rejected"] = False
    except HorizonError as exc:
        print(f"  rejected by network as designed ({exc.body.get("extras", {}).get("result_codes")})")
        evidence["early_claim_rejected"] = True

    wait = terms.claim_after - int(time.time()) + 2
    if wait > 0:
        print(f"\n6) Waiting {wait}s for the round time…")
        time.sleep(wait)

    before = client.balance_xlm(winner_key)
    resp = client.claim_pot(winner, balance_id)
    after = client.balance_xlm(winner_key)
    evidence["transactions"]["winner_claim"] = resp["hash"]
    evidence["winner"] = name_of[winner_key]
    evidence["winner_balance_before_claim"] = before
    evidence["winner_balance_after_claim"] = after
    print(f"\n7) {name_of[winner_key]} claims the pot: {before} -> {after} XLM")
    log("pot claimed", resp["hash"])

    evidence["members"] = {name: kp.public_key for name, kp in people.items()}
    evidence["payout_order"] = [name_of[m] for m in order]
    evidence["commitment_sha256"] = commitment
    out = Path(__file__).with_name("evidence.json")
    out.write_text(json.dumps(evidence, indent=2))
    print(f"\nEvidence written to {out} (public keys + tx hashes only)")


if __name__ == "__main__":
    main()
