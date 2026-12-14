"""Offline unit tests: schedule, commitment, pot terms, StrKey, XDR.

Run with:  python -m unittest discover tests
"""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from arisan import (  # noqa: E402
    PotTerms,
    rotation_order,
    schedule_commitment,
    winner_for_round,
)
from stellar_lite import (  # noqa: E402
    Keypair,
    build_envelope,
    op_create_claimable_balance,
    predicate_claimable_after,
    xlm_to_stroops,
)

MEMBERS = [Keypair.random().public_key for _ in range(5)]


class TestRotation(unittest.TestCase):
    def test_deterministic_and_complete(self):
        a = rotation_order(MEMBERS, "circle-2026-12")
        b = rotation_order(list(reversed(MEMBERS)), "circle-2026-12")
        self.assertEqual(a, b)                        # input order irrelevant
        self.assertEqual(sorted(a), sorted(MEMBERS))  # everyone, one turn each

    def test_seed_changes_order(self):
        self.assertNotEqual(
            rotation_order(MEMBERS, "seed-a"), rotation_order(MEMBERS, "seed-b")
        )

    def test_rejects_bad_circles(self):
        with self.assertRaises(ValueError):
            rotation_order(MEMBERS[:1], "s")
        with self.assertRaises(ValueError):
            rotation_order([MEMBERS[0], MEMBERS[0]], "s")

    def test_winner_bounds(self):
        order = rotation_order(MEMBERS, "seed")
        for i, member in enumerate(order):
            self.assertEqual(winner_for_round(MEMBERS, "seed", i), member)
        with self.assertRaises(ValueError):
            winner_for_round(MEMBERS, "seed", len(MEMBERS))


class TestCommitment(unittest.TestCase):
    def test_binds_terms(self):
        base = schedule_commitment(MEMBERS, "seed", "10")
        self.assertEqual(base, schedule_commitment(MEMBERS, "seed", "10"))
        self.assertNotEqual(base, schedule_commitment(MEMBERS, "seed", "11"))
        self.assertNotEqual(base, schedule_commitment(MEMBERS, "other", "10"))
        self.assertEqual(len(bytes.fromhex(base)), 32)  # fits manage-data


class TestPotTerms(unittest.TestCase):
    def test_validation(self):
        winner, organizer = MEMBERS[0], MEMBERS[1]
        PotTerms(winner, organizer, "40", 1_000, 2_000).validate()
        with self.assertRaises(ValueError):   # reclaim before claim opens
            PotTerms(winner, organizer, "40", 2_000, 1_000).validate()
        with self.assertRaises(ValueError):   # empty pot
            PotTerms(winner, organizer, "0", 1_000, 2_000).validate()
        with self.assertRaises(Exception):    # malformed key
            PotTerms("not-a-key", organizer, "40", 1_000, 2_000).validate()

    def test_claimants(self):
        terms = PotTerms(MEMBERS[0], MEMBERS[1], "40", 1_700_000_000, 1_700_604_800)
        self.assertEqual(
            terms.claimants(),
            [(MEMBERS[0], 1_700_000_000), (MEMBERS[1], 1_700_604_800)],
        )


class TestStellarLite(unittest.TestCase):
    def test_strkey_roundtrip(self):
        kp = Keypair.random()
        self.assertTrue(kp.public_key.startswith("G"))
        self.assertTrue(kp.secret.startswith("S"))
        self.assertEqual(Keypair.from_secret(kp.secret).public_key, kp.public_key)
        self.assertEqual(Keypair.raw_from_public(kp.public_key), kp.raw_public_key)

    def test_strkey_rejects_corruption(self):
        kp = Keypair.random()
        bad = kp.public_key[:-1] + ("A" if kp.public_key[-1] != "A" else "B")
        with self.assertRaises(ValueError):
            Keypair.raw_from_public(bad)

    def test_signature_deterministic_64_bytes(self):
        kp = Keypair.random()
        sig = kp.sign(b"arisan")
        self.assertEqual(len(sig), 64)
        self.assertEqual(sig, kp.sign(b"arisan"))

    def test_stroops(self):
        self.assertEqual(xlm_to_stroops("1"), 10_000_000)
        self.assertEqual(xlm_to_stroops("0.0000001"), 1)
        self.assertEqual(xlm_to_stroops("40.5"), 405_000_000)
        with self.assertRaises(ValueError):
            xlm_to_stroops("0")

    def test_predicate_shape(self):
        # NOT(1) + BEFORE_ABSOLUTE_TIME(4) + int64, big-endian XDR
        pred = predicate_claimable_after(1_700_000_000)
        self.assertEqual(len(pred), 4 + 4 + 4 + 8)
        self.assertEqual(int.from_bytes(pred[0:4], "big"), 3)   # NOT
        self.assertEqual(int.from_bytes(pred[8:12], "big"), 4)  # BEFORE_ABS_TIME
        self.assertEqual(
            int.from_bytes(pred[12:20], "big", signed=True), 1_700_000_000
        )

    def test_envelope_builds(self):
        kp = Keypair.random()
        op = op_create_claimable_balance(
            "40", [(MEMBERS[0], 1_700_000_000), (MEMBERS[1], 1_700_604_800)]
        )
        envelope = build_envelope(
            kp, 1, [op], "arisan-pot", "Test SDF Network ; September 2015"
        )
        self.assertTrue(len(envelope) > 100)


if __name__ == "__main__":
    unittest.main()
