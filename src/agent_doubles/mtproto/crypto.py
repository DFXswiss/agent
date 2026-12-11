"""The cryptography of the MTProto double, in pure Python: AES-256 in IGE mode, RSA, the DH prime and the SRP check.

- `ige_encrypt` / `ige_decrypt`: AES-256-IGE as MTProto uses it (the 32-byte IV is ``iv1 + iv2``; data in whole
  blocks).
- `RsaKey`: a 2048-bit key generated at run time (`server_key` creates one per process), its PKCS#1 public PEM and
  its MTProto fingerprint; `RsaKey.decrypt` is the raw private operation.
- `DH_PRIME`, `DH_G`: Telegram's 2048-bit safe prime with ``g = 3``, used for the auth key and for the 2FA password.
- `SrpPassword`: the 2FA password of one account
  (``passwordKdfAlgoSHA256SHA256PBKDF2HMACSHA512iter100000SHA256ModPow``) with the server side of the SRP check.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
import struct
import threading
from dataclasses import dataclass, field

from agent_doubles.mtproto.tl import tl_bytes


def _xtime(value: int) -> int:
    value <<= 1
    return value ^ 0x11B if value & 0x100 else value


def _multiply(a: int, b: int) -> int:
    result = 0
    while b:
        if b & 1:
            result ^= a
        a, b = _xtime(a), b >> 1
    return result


def _inverse(value: int) -> int:
    # value ** 254 in GF(2^8) (0 for 0), by square and multiply.
    result, exponent = 1, 254
    while exponent:
        if exponent & 1:
            result = _multiply(result, value)
        value, exponent = _multiply(value, value), exponent >> 1
    return result


def _sbox() -> list[int]:
    table = []
    for value in map(_inverse, range(256)):
        result = 0x63
        for shift in range(5):
            result ^= ((value << shift) | (value >> (8 - shift))) & 0xFF
        table.append(result)
    return table


SBOX = _sbox()
INV_SBOX = [SBOX.index(value) for value in range(256)]


def _rotate(word: int) -> int:
    return ((word >> 8) | (word << 24)) & 0xFFFFFFFF


def _tables(box: list[int], factors: tuple[int, int, int, int]) -> list[list[int]]:
    first = []
    for value in box:
        a, b, c, d = (_multiply(value, factor) for factor in factors)
        first.append((a << 24) | (b << 16) | (c << 8) | d)
    tables = [first]
    for _ in range(3):
        tables.append([_rotate(word) for word in tables[-1]])
    return tables


TE = _tables(SBOX, (2, 1, 1, 3))
TD = _tables(INV_SBOX, (14, 9, 13, 11))
ROUNDS = 14


def _sub_word(word: int) -> int:
    return int.from_bytes(bytes(SBOX[byte] for byte in word.to_bytes(4, "big")), "big")


class Aes256:
    """One AES-256 key: `encrypt_block` and `decrypt_block` on 16-byte blocks."""

    def __init__(self, key: bytes) -> None:
        if len(key) != 32:
            raise ValueError("AES-256 needs a 32-byte key")
        words = list(struct.unpack(">8I", key))
        rcon = 1
        for index in range(8, 4 * (ROUNDS + 1)):
            word = words[index - 1]
            if index % 8 == 0:
                word = _sub_word(((word << 8) | (word >> 24)) & 0xFFFFFFFF) ^ (rcon << 24)
                rcon = _xtime(rcon)
            elif index % 8 == 4:
                word = _sub_word(word)
            words.append(words[index - 8] ^ word)
        self._encrypt_keys = words
        decrypt_keys: list[int] = []
        for round_index in range(ROUNDS, -1, -1):
            round_keys = words[4 * round_index : 4 * round_index + 4]
            if 0 < round_index < ROUNDS:
                round_keys = [
                    TD[0][SBOX[w >> 24]]
                    ^ TD[1][SBOX[(w >> 16) & 255]]
                    ^ TD[2][SBOX[(w >> 8) & 255]]
                    ^ TD[3][SBOX[w & 255]]
                    for w in round_keys
                ]
            decrypt_keys.extend(round_keys)
        self._decrypt_keys = decrypt_keys

    def encrypt_block(self, block: bytes) -> bytes:
        return self._run(block, self._encrypt_keys, TE, SBOX, 1)

    def decrypt_block(self, block: bytes) -> bytes:
        return self._run(block, self._decrypt_keys, TD, INV_SBOX, 3)

    @staticmethod
    def _run(block: bytes, keys: list[int], tables: list[list[int]], box: list[int], step: int) -> bytes:
        # `step` 1 walks the columns as ShiftRows does, 3 as InvShiftRows does.
        state = [word ^ keys[column] for column, word in enumerate(struct.unpack(">4I", block))]
        t0, t1, t2, t3 = tables
        for round_index in range(1, ROUNDS):
            base = 4 * round_index
            state = [
                t0[state[c] >> 24]
                ^ t1[(state[(c + step) % 4] >> 16) & 255]
                ^ t2[(state[(c + 2 * step) % 4] >> 8) & 255]
                ^ t3[state[(c + 3 * step) % 4] & 255]
                ^ keys[base + c]
                for c in range(4)
            ]
        base = 4 * ROUNDS
        out = [
            (
                (box[state[c] >> 24] << 24)
                | (box[(state[(c + step) % 4] >> 16) & 255] << 16)
                | (box[(state[(c + 2 * step) % 4] >> 8) & 255] << 8)
                | box[state[(c + 3 * step) % 4] & 255]
            )
            ^ keys[base + c]
            for c in range(4)
        ]
        return struct.pack(">4I", *out)


def _xor(a: bytes, b: bytes) -> bytes:
    return bytes(x ^ y for x, y in zip(a, b, strict=True))


def _check_ige(data: bytes, iv: bytes) -> None:
    if len(data) % 16 or len(iv) != 32:
        raise ValueError("IGE needs whole 16-byte blocks and a 32-byte IV")


def ige_encrypt(data: bytes, key: bytes, iv: bytes) -> bytes:
    """AES-256-IGE encryption of `data` (a multiple of 16 bytes)."""
    _check_ige(data, iv)
    aes = Aes256(key)
    previous_out, previous_in = iv[:16], iv[16:]
    out = []
    for start in range(0, len(data), 16):
        block = data[start : start + 16]
        previous_out = _xor(aes.encrypt_block(_xor(block, previous_out)), previous_in)
        previous_in = block
        out.append(previous_out)
    return b"".join(out)


def ige_decrypt(data: bytes, key: bytes, iv: bytes) -> bytes:
    """AES-256-IGE decryption of `data` (a multiple of 16 bytes)."""
    _check_ige(data, iv)
    aes = Aes256(key)
    previous_in, previous_out = iv[:16], iv[16:]
    out = []
    for start in range(0, len(data), 16):
        block = data[start : start + 16]
        previous_out = _xor(aes.decrypt_block(_xor(block, previous_out)), previous_in)
        previous_in = block
        out.append(previous_out)
    return b"".join(out)


def message_keys(auth_key: bytes, msg_key: bytes, x: int) -> tuple[bytes, bytes]:
    """AES key and IV of an MTProto 2.0 message (`x` 0 from the client, 8 from the server)."""
    a = hashlib.sha256(msg_key + auth_key[x : x + 36]).digest()
    b = hashlib.sha256(auth_key[40 + x : 76 + x] + msg_key).digest()
    return a[:8] + b[8:24] + a[24:32], b[:8] + a[8:24] + b[24:32]


def nonce_keys(server_nonce: bytes, new_nonce: bytes) -> tuple[bytes, bytes]:
    """AES key and IV of the DH answers during auth key creation."""
    hash1 = hashlib.sha1(new_nonce + server_nonce).digest()
    hash2 = hashlib.sha1(server_nonce + new_nonce).digest()
    hash3 = hashlib.sha1(new_nonce + new_nonce).digest()
    return hash1 + hash2[:12], hash2[12:20] + hash3 + new_nonce[:4]


# --- RSA ------------------------------------------------------------------------------------------------------

SMALL_PRIMES = [n for n in range(3, 2000, 2) if all(n % d for d in range(3, int(n**0.5) + 1, 2))]
# Fixed Miller-Rabin bases: candidates are random, not adversarial, so 20 rounds leave no realistic error.
WITNESSES = SMALL_PRIMES[:20]
RSA_E = 65537


def is_probable_prime(n: int) -> bool:
    """Trial division by the primes below 2000, then Miller-Rabin with `WITNESSES` (for odd `n` above 2000)."""
    for prime in SMALL_PRIMES:
        if n % prime == 0:
            return n == prime
    d, s = n - 1, 0
    while d % 2 == 0:
        d, s = d // 2, s + 1
    for witness in WITNESSES:
        x = pow(witness, d, n)
        if x in (1, n - 1):
            continue
        for _ in range(s - 1):
            x = pow(x, 2, n)
            if x == n - 1:
                break
        else:
            return False
    return True


def random_prime(bits: int) -> int:
    """A random prime of exactly `bits` bits whose ``p - 1`` is coprime to `RSA_E`."""
    while True:
        candidate = secrets.randbits(bits) | (3 << (bits - 2)) | 1
        if candidate % RSA_E != 1 and is_probable_prime(candidate):
            return candidate


def _der_length(length: int) -> bytes:
    if length < 128:
        return bytes([length])
    raw = length.to_bytes((length.bit_length() + 7) // 8, "big")
    return bytes([0x80 | len(raw)]) + raw


def _der_integer(value: int) -> bytes:
    raw = value.to_bytes(value.bit_length() // 8 + 1, "big")
    return b"\x02" + _der_length(len(raw)) + raw


def big_endian(value: int) -> bytes:
    """The shortest big-endian bytes of a non-negative integer (as MTProto writes pq, p, q, dh_prime and g_a)."""
    return value.to_bytes((value.bit_length() + 7) // 8, "big")


@dataclass(frozen=True)
class RsaKey:
    """An RSA key pair (``e = 65537``)."""

    n: int
    d: int = field(repr=False)

    @classmethod
    def generate(cls, bits: int = 2048) -> RsaKey:
        p = random_prime(bits // 2)
        q = random_prime(bits // 2)
        return cls(p * q, pow(RSA_E, -1, (p - 1) * (q - 1)))

    def public_pem(self) -> str:
        """The public key as PKCS#1 PEM (``-----BEGIN RSA PUBLIC KEY-----``)."""
        body = _der_integer(self.n) + _der_integer(RSA_E)
        der = b"\x30" + _der_length(len(body)) + body
        text = base64.b64encode(der).decode("ascii")
        lines = [text[i : i + 64] for i in range(0, len(text), 64)]
        return "\n".join(["-----BEGIN RSA PUBLIC KEY-----", *lines, "-----END RSA PUBLIC KEY-----"]) + "\n"

    @property
    def fingerprint(self) -> int:
        """The MTProto fingerprint: the low 64 bits of SHA-1 over the TL-serialised n and e, as a signed long."""
        digest = hashlib.sha1(tl_bytes(big_endian(self.n)) + tl_bytes(big_endian(RSA_E))).digest()
        return int(struct.unpack("<q", digest[-8:])[0])

    def decrypt(self, data: bytes) -> int:
        """The raw private operation on a big-endian cipher text."""
        return pow(int.from_bytes(data, "big"), self.d, self.n)


_KEY_LOCK = threading.Lock()
_KEY: list[RsaKey] = []


def server_key() -> RsaKey:
    """The process-wide key of every MTProto double (generated on first use, about a second)."""
    with _KEY_LOCK:
        if not _KEY:
            _KEY.append(RsaKey.generate())
        return _KEY[0]


# --- Diffie-Hellman and SRP ------------------------------------------------------------------------------------

DH_PRIME = int(
    "C71CAEB9C6B1C9048E6C522F70F13F73980D40238E3E21C14934D037563D930F48198A0AA7C14058229493D22530F4DBFA336F6E0AC925139"
    "543AED44CCE7C3720FD51F69458705AC68CD4FE6B6B13ABDC9746512969328454F18FAF8C595F642477FE96BB2A941D5BCD1D4AC8CC4988"
    "0708FA9B378E3C4F3A9060BEE67CF9A4A4A695811051907E162753B56B0F6B410DBA74D8A84B2A14B3144E0EF1284754FD17ED950D5965B4B"
    "9DD46582DB1178D169C6BC465B0D6FF9CA3928FEF5B9AE4E418FC15E83EBEA0F87FA9FF5EED70050DED2849F47BF959D956850CE929851F0D"
    "8115F635B105EE2E4E15D04B2454BF6F4FADF034B10403119CD8E3B92FCC5B",
    16,
)
DH_G = 3
DH_PRIME_BYTES = DH_PRIME.to_bytes(256, "big")


def _sha256(*parts: bytes) -> bytes:
    return hashlib.sha256(b"".join(parts)).digest()


def _pad256(value: int) -> bytes:
    return value.to_bytes(256, "big")


class SrpPassword:
    """The 2FA password of one account: its salts and verifier, and the server side of one SRP check at a time."""

    def __init__(self, password: str) -> None:
        self.salt1 = secrets.token_bytes(40)
        self.salt2 = secrets.token_bytes(16)
        hash1 = _sha256(self.salt1, password.encode("utf-8"), self.salt1)
        hash2 = _sha256(self.salt2, hash1, self.salt2)
        hash3 = hashlib.pbkdf2_hmac("sha512", hash2, self.salt1, 100000)
        x = int.from_bytes(_sha256(self.salt2, hash3, self.salt2), "big")
        self._verifier = pow(DH_G, x, DH_PRIME)
        self._k = int.from_bytes(_sha256(DH_PRIME_BYTES, _pad256(DH_G)), "big")
        self.srp_id = 0
        self.srp_b = b""
        self._b = 0

    def challenge(self) -> None:
        """A new SRP challenge (`srp_id`, `srp_b`); the previous one is no longer valid."""
        self._b = secrets.randbits(2048)
        public = (self._k * self._verifier + pow(DH_G, self._b, DH_PRIME)) % DH_PRIME
        self.srp_b = _pad256(public)
        self.srp_id = secrets.randbits(63)

    def check(self, srp_id: int, a: bytes, m1: bytes) -> bool:
        """Whether the client's ``A`` and ``M1`` prove the password for the current challenge."""
        a_value = int.from_bytes(a, "big")
        if srp_id != self.srp_id or not 0 < a_value < DH_PRIME:
            return False
        a_for_hash = _pad256(a_value)
        u = int.from_bytes(_sha256(a_for_hash, self.srp_b), "big")
        secret = pow(a_value * pow(self._verifier, u, DH_PRIME) % DH_PRIME, self._b, DH_PRIME)
        expected = _sha256(
            _xor(_sha256(DH_PRIME_BYTES), _sha256(_pad256(DH_G))),
            _sha256(self.salt1),
            _sha256(self.salt2),
            a_for_hash,
            self.srp_b,
            _sha256(_pad256(secret)),
        )
        return hmac.compare_digest(expected, m1)
