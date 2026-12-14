# Arisan Stellar — rotating savings circles, enforced by the ledger

**Indonesia runs on arisan. Arisan runs on trust. This moves the trust onto Stellar.**

An *arisan* is a rotating savings circle: every round, each member contributes
a fixed amount and one member takes the whole pot, until everyone has had a
turn. It is how millions of Indonesians save for school fees, motorbikes, and
weddings — and it breaks exactly where trust breaks: the organizer reshuffles
the payout order, holds the pot a little too long, or disappears with it.

Arisan Stellar keeps the social ritual and removes the custodian:

1. **The payout order is committed before round 1.** The rotation is derived
   deterministically from the member list and a public seed
   (`SHA-256(seed ‖ member)` ordering), and the SHA-256 commitment to the full
   terms is anchored on-chain in the organizer's manage-data. Anyone can
   recompute the order; nobody can quietly reshuffle it.
2. **The pot is never in anyone's account.** Each round's pot is locked as a
   native Stellar **claimable balance** with two time predicates:
   - the round winner can claim **at/after the round date** — not one ledger
     earlier, the network itself rejects an early claim;
   - the organizer can reclaim only **after a grace period**, so a winner who
     never shows up cannot strand the money, and the organizer cannot grab it
     back early either.
3. **No smart contract, no backend, no custodian.** Claimable balances are a
   Stellar protocol primitive: settlement in ~5 seconds, fees of a fraction
   of a cent — the economics that make small weekly pots viable, which is
   precisely the arisan use case.

## Who it is for

Existing arisan circles (neighborhood, office, family, online communities in
Indonesia and the diaspora) that want the organizer to be a coordinator, not
a bank. The same primitive fits any rotating pot: susu (West Africa),
tandas (Latin America), chit funds (India), stokvels (South Africa).

## How to run

```bash
# zero dependencies — Python 3.10+ standard library only
python demo/run_demo.py     # full circle round on Stellar testnet
python -m unittest discover tests   # offline unit tests
```

`demo/run_demo.py` is the whole product in one run. It funds four fresh
testnet accounts via Friendbot, publishes the schedule commitment, collects
round-0 contributions (10 XLM each, memo-tagged by round), locks the 40 XLM
pot as a claimable balance, **proves an early claim is rejected by the
ledger**, waits for the round time, and lets the winner claim. Every
transaction hash is printed with a stellar.expert link and saved to
`demo/evidence.json`.

### Verified testnet run

<!-- EVIDENCE: filled from demo/evidence.json after the live run -->

## Design notes

- **Why claimable balances, not Soroban?** The arisan guarantee is exactly
  "pay X, but not before T; if unclaimed by T+grace, return it" — that is a
  claimable balance with time predicates, natively, with no contract to audit
  and no deployment risk. Soroban would add surface without adding guarantee.
- **Why a hash commitment for the order?** The classic arisan dispute is
  "the organizer moved their cousin to round 1." A published commitment plus
  a deterministic derivation makes the order public and tamper-evident before
  any money moves.
- **Contributions** are ordinary payments with round memos, so the full
  history of who paid which round is auditable on any explorer.

## Honest limitations

- This is a hackathon build on **testnet** with native XLM. A production
  version would use a stable asset (e.g. USDC on Stellar) so the pot's value
  doesn't swing between rounds — the code takes the asset as a parameter in
  spirit; wiring a trustline asset is the first post-hackathon step.
- The organizer still collects contributions before locking the pot. The
  window is one transaction, and the commitment + memo trail makes any
  shortfall publicly visible, but a fully trustless version would have each
  member fund the claimable balance directly (split pots per contributor).
- Member identity is a Stellar keypair; mapping keys to real people (and
  social enforcement for missed contributions) stays with the circle, as it
  does offline.

## Layout

```
arisan.py            core: rotation, commitment, pot terms, chain client
stellar_lite.py      zero-dependency Stellar client (StrKey, Ed25519, XDR, Horizon)
demo/run_demo.py     one-command end-to-end testnet demo
demo/evidence.json   tx hashes from the verified run (public data only)
tests/test_arisan.py offline unit tests
```

Built for **Stellar Hacks: Full Orbit** (Dec 2026).
