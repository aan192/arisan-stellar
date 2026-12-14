"""Minimal zero-dependency Stellar client: StrKey, Ed25519, XDR, Horizon.

Only what Arisan Stellar needs — payments, manage-data, and claimable
balances with time predicates — implemented from the protocol specs
(RFC 8032 for Ed25519, stellar-core XDR definitions) so the project runs
anywhere Python 3.10+ runs, with nothing to install.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import shutil
import subprocess
import time
import struct
import urllib.parse
import urllib.request

TESTNET_PASSPHRASE = "Test SDF Network ; September 2015"
MAINNET_PASSPHRASE = "Public Global Stellar Network ; September 2015"

# ---------------------------------------------------------------------------
# StrKey (base32 + version byte + CRC16-XModem)
# ---------------------------------------------------------------------------

_B32 = "ABCDEFGHIJKLMNOPQRSTUVWXYZ234567"


def _crc16(data: bytes) -> int:
    crc = 0
    for byte in data:
        crc ^= byte << 8
        for _ in range(8):
            crc = ((crc << 1) ^ 0x1021) & 0xFFFF if crc & 0x8000 else (crc << 1) & 0xFFFF
    return crc


def strkey_encode(version: int, payload: bytes) -> str:
    raw = bytes([version]) + payload
    raw += struct.pack("<H", _crc16(raw))
    return base64.b32encode(raw).decode().rstrip("=")


def strkey_decode(text: str, version: int) -> bytes:
    padded = text + "=" * (-len(text) % 8)
    raw = base64.b32decode(padded)
    if raw[0] != version:
        raise ValueError(f"unexpected StrKey version {raw[0]}")
    if struct.unpack("<H", raw[-2:])[0] != _crc16(raw[:-2]):
        raise ValueError("StrKey checksum mismatch")
    return raw[1:-2]


# ---------------------------------------------------------------------------
# Ed25519 (RFC 8032 reference implementation)
# ---------------------------------------------------------------------------

_Q = 2**255 - 19
_L = 2**252 + 27742317777372353535851937790883648493
_D = (-121665 * pow(121666, _Q - 2, _Q)) % _Q
_I = pow(2, (_Q - 1) // 4, _Q)


def _sha512(data: bytes) -> bytes:
    return hashlib.sha512(data).digest()


def _xrecover(y: int) -> int:
    xx = (y * y - 1) * pow(_D * y * y + 1, _Q - 2, _Q) % _Q
    x = pow(xx, (_Q + 3) // 8, _Q)
    if (x * x - xx) % _Q != 0:
        x = (x * _I) % _Q
    if x % 2 != 0:
        x = _Q - x
    return x


_BY = (4 * pow(5, _Q - 2, _Q)) % _Q
_BX = _xrecover(_BY)
_B = (_BX % _Q, _BY % _Q)


def _edwards(p, q):
    x1, y1 = p
    x2, y2 = q
    denom = pow(1 + _D * x1 * x2 * y1 * y2, _Q - 2, _Q)
    x3 = (x1 * y2 + x2 * y1) * denom % _Q
    denom = pow(1 - _D * x1 * x2 * y1 * y2, _Q - 2, _Q)
    y3 = (y1 * y2 + x1 * x2) * denom % _Q
    return x3, y3


def _scalarmult(p, e: int):
    if e == 0:
        return 0, 1
    q = _scalarmult(p, e // 2)
    q = _edwards(q, q)
    if e & 1:
        q = _edwards(q, p)
    return q


def _encode_int(y: int) -> bytes:
    return y.to_bytes(32, "little")


def _encode_point(p) -> bytes:
    x, y = p
    bits = [(y >> i) & 1 for i in range(255)] + [x & 1]
    return bytes(
        sum(bits[i * 8 + j] << j for j in range(8)) for i in range(32)
    )


def _bit(data: bytes, i: int) -> int:
    return (data[i // 8] >> (i % 8)) & 1


def _public_key(seed: bytes) -> bytes:
    h = _sha512(seed)
    a = 2**254 + sum(2**i * _bit(h, i) for i in range(3, 254))
    return _encode_point(_scalarmult(_B, a))


def _sign(seed: bytes, message: bytes) -> bytes:
    h = _sha512(seed)
    a = 2**254 + sum(2**i * _bit(h, i) for i in range(3, 254))
    public = _encode_point(_scalarmult(_B, a))
    r = int.from_bytes(_sha512(h[32:] + message), "little") % _L
    r_point = _encode_point(_scalarmult(_B, r))
    k = int.from_bytes(_sha512(r_point + public + message), "little") % _L
    s = (r + k * a) % _L
    return r_point + _encode_int(s)


class Keypair:
    """Ed25519 keypair with Stellar StrKey encoding (G... / S...)."""

    def __init__(self, seed: bytes):
        if len(seed) != 32:
            raise ValueError("seed must be 32 bytes")
        self._seed = seed
        self.raw_public_key = _public_key(seed)

    @classmethod
    def random(cls) -> "Keypair":
        return cls(os.urandom(32))

    @classmethod
    def from_secret(cls, secret: str) -> "Keypair":
        return cls(strkey_decode(secret, 0x90))  # 'S' version byte

    @property
    def public_key(self) -> str:
        return strkey_encode(0x30, self.raw_public_key)  # 'G' version byte

    @property
    def secret(self) -> str:
        return strkey_encode(0x90, self._seed)

    def sign(self, message: bytes) -> bytes:
        return _sign(self._seed, message)

    @staticmethod
    def raw_from_public(public_key: str) -> bytes:
        return strkey_decode(public_key, 0x30)


# ---------------------------------------------------------------------------
# XDR encoding (the subset Arisan needs)
# ---------------------------------------------------------------------------

def _u32(n: int) -> bytes:
    return struct.pack(">I", n)


def _i64(n: int) -> bytes:
    return struct.pack(">q", n)


def _opaque(data: bytes) -> bytes:
    pad = (-len(data)) % 4
    return _u32(len(data)) + data + b"\x00" * pad


def _string(text: str) -> bytes:
    return _opaque(text.encode())


def _account_id(public_key: str) -> bytes:
    return _u32(0) + Keypair.raw_from_public(public_key)  # KEY_TYPE_ED25519


def _asset_native() -> bytes:
    return _u32(0)  # ASSET_TYPE_NATIVE


def xlm_to_stroops(amount: str) -> int:
    whole, dot, frac = amount.partition(".")
    frac = (frac + "0000000")[:7]
    stroops = int(whole) * 10_000_000 + (int(frac) if frac else 0)
    if stroops <= 0:
        raise ValueError("amount must be positive")
    return stroops


def predicate_claimable_after(unix_ts: int) -> bytes:
    """ClaimPredicate: NOT(BEFORE_ABSOLUTE_TIME(ts)) — true at/after ts."""
    return _u32(3) + _u32(1) + _u32(4) + _i64(unix_ts)


def op_payment(destination: str, amount_xlm: str) -> bytes:
    return (
        _u32(0)                      # no per-op source account
        + _u32(1)                    # PAYMENT
        + _account_id(destination)
        + _asset_native()
        + _i64(xlm_to_stroops(amount_xlm))
    )


def op_manage_data(name: str, value: bytes | None) -> bytes:
    out = _u32(0) + _u32(10) + _string(name)  # MANAGE_DATA
    out += _u32(1) + _opaque(value) if value is not None else _u32(0)
    return out


def op_create_claimable_balance(amount_xlm: str,
                                claimants: list[tuple[str, int]]) -> bytes:
    """claimants: [(public_key, claimable_after_unix_ts), ...]"""
    out = _u32(0) + _u32(14) + _asset_native()  # CREATE_CLAIMABLE_BALANCE
    out += _i64(xlm_to_stroops(amount_xlm))
    out += _u32(len(claimants))
    for public_key, claim_after in claimants:
        out += _u32(0)  # CLAIMANT_TYPE_V0
        out += _account_id(public_key)
        out += predicate_claimable_after(claim_after)
    return out


def op_claim_claimable_balance(balance_id_hex: str) -> bytes:
    raw = bytes.fromhex(balance_id_hex)
    if len(raw) == 36:        # Horizon ids carry a 4-byte type prefix
        raw = raw[4:]
    if len(raw) != 32:
        raise ValueError("claimable balance id must be 32 bytes")
    return _u32(0) + _u32(15) + _u32(0) + raw  # CLAIM_CLAIMABLE_BALANCE, V0


def build_envelope(source: Keypair, sequence: int, operations: list[bytes],
                   memo: str | None, passphrase: str, fee: int = 100) -> str:
    """Build, sign, and base64-encode a TransactionEnvelope."""
    tx = _account_id(source.public_key)
    tx += _u32(fee * len(operations))
    tx += _i64(sequence)
    tx += _u32(0)  # PRECOND_NONE
    tx += _u32(1) + _string(memo) if memo else _u32(0)  # MEMO_TEXT / MEMO_NONE
    tx += _u32(len(operations)) + b"".join(operations)
    tx += _u32(0)  # ext

    signing_payload = (
        hashlib.sha256(passphrase.encode()).digest() + _u32(2) + tx
    )  # ENVELOPE_TYPE_TX
    signature = source.sign(hashlib.sha256(signing_payload).digest())
    hint = source.raw_public_key[-4:]

    envelope = _u32(2) + tx + _u32(1) + hint + _opaque(signature)
    return base64.b64encode(envelope).decode()


# ---------------------------------------------------------------------------
# Horizon REST
# ---------------------------------------------------------------------------

class HorizonError(RuntimeError):
    def __init__(self, status: int, body: dict):
        self.status = status
        self.body = body
        codes = body.get("extras", {}).get("result_codes", {})
        super().__init__(f"Horizon {status}: {body.get('title')} {codes}")


class Horizon:
    def __init__(self, base_url: str = "https://horizon-testnet.stellar.org"):
        self.base = base_url.rstrip("/")

    def _request(self, path: str, data: bytes | None = None) -> dict:
        req = urllib.request.Request(
            self.base + path,
            data=data,
            headers={"Content-Type": "application/x-www-form-urlencoded",
                     "User-Agent": "arisan-stellar/1.0"},
        )
        last_exc: Exception | None = None
        for attempt in range(3):
            try:
                with urllib.request.urlopen(req, timeout=30) as resp:
                    return json.loads(resp.read())
            except urllib.error.HTTPError as exc:
                raise HorizonError(
                    exc.code, json.loads(exc.read() or b"{}")
                ) from exc
            except (TimeoutError, urllib.error.URLError, ConnectionError) as exc:
                last_exc = exc
                time.sleep(5 * (attempt + 1))
        # Last resort: some networks/proxies handle curl better than urllib.
        if shutil.which("curl"):
            return self._request_curl(path, data)
        raise last_exc  # type: ignore[misc]

    def _request_curl(self, path: str, data: bytes | None) -> dict:
        cmd = ["curl", "-sS", "-m", "120", "-A", "arisan-stellar/1.0",
               "-w", "\n%{http_code}"]
        if data is not None:
            cmd += ["-X", "POST", "--data-binary", "@-"]
        cmd.append(self.base + path)
        proc = subprocess.run(cmd, input=data, capture_output=True, timeout=150)
        body, _, status = proc.stdout.rpartition(b"\n")
        payload = json.loads(body or b"{}")
        if int(status or 0) >= 400:
            raise HorizonError(int(status), payload)
        return payload

    def account(self, public_key: str) -> dict:
        return self._request(f"/accounts/{public_key}")

    def sequence(self, public_key: str) -> int:
        return int(self.account(public_key)["sequence"])

    def balance_xlm(self, public_key: str) -> str:
        for bal in self.account(public_key)["balances"]:
            if bal["asset_type"] == "native":
                return bal["balance"]
        return "0"

    def submit(self, envelope_b64: str) -> dict:
        data = urllib.parse.urlencode({"tx": envelope_b64}).encode()
        return self._request("/transactions", data=data)

    def latest_tx(self, public_key: str) -> dict:
        page = self._request(
            f"/accounts/{public_key}/transactions?order=desc&limit=1"
        )
        return page["_embedded"]["records"][0]

    def effects_for_tx(self, tx_hash: str) -> list[dict]:
        page = self._request(f"/transactions/{tx_hash}/effects?limit=100")
        return page["_embedded"]["records"]


def fund_testnet(public_key: str) -> None:
    url = f"https://friendbot.stellar.org/?addr={public_key}"
    req = urllib.request.Request(url, headers={"User-Agent": "arisan-stellar/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            resp.read()
    except Exception:
        if not shutil.which("curl"):
            raise
        subprocess.run(
            ["curl", "-sS", "-m", "120", "-A", "arisan-stellar/1.0", url],
            check=True, capture_output=True, timeout=150,
        )
