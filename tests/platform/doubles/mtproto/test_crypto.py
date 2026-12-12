"""The pure-Python cryptography of the MTProto double, checked against FIPS-197 and Telethon's own implementation."""

from __future__ import annotations

import os
from types import SimpleNamespace

import pytest
from telethon import helpers
from telethon.crypto import AES
from telethon.crypto import rsa as telethon_rsa
from telethon.network.mtprotostate import MTProtoState
from telethon.password import compute_check
from telethon.tl import types

from agent_doubles.mtproto.crypto import (
    DH_G,
    DH_PRIME,
    DH_PRIME_BYTES,
    RSA_E,
    Aes256,
    RsaKey,
    SrpPassword,
    ige_decrypt,
    ige_encrypt,
    is_probable_prime,
    message_keys,
    nonce_keys,
    random_prime,
    server_key,
)


def test_aes_256_matches_fips_197() -> None:
    aes = Aes256(bytes(range(32)))
    plain = bytes.fromhex("00112233445566778899aabbccddeeff")
    cipher = bytes.fromhex("8ea2b7ca516745bfeafc49904b496089")
    assert aes.encrypt_block(plain) == cipher
    assert aes.decrypt_block(cipher) == plain


def test_ige_matches_telethon() -> None:
    key, iv, data = os.urandom(32), os.urandom(32), os.urandom(160)
    encrypted = ige_encrypt(data, key, iv)
    assert encrypted == AES.encrypt_ige(data, key, iv)
    assert ige_decrypt(encrypted, key, iv) == data


def test_bad_aes_input_is_refused() -> None:
    with pytest.raises(ValueError, match="32-byte key"):
        Aes256(bytes(16))
    with pytest.raises(ValueError, match="whole 16-byte blocks"):
        ige_encrypt(bytes(15), bytes(32), bytes(32))
    with pytest.raises(ValueError, match="32-byte IV"):
        ige_decrypt(bytes(16), bytes(32), bytes(28))


def test_primality() -> None:
    assert is_probable_prime(1999)
    assert not is_probable_prime(9)
    assert not is_probable_prime(2003 * 2011)  # passes trial division, fails Miller-Rabin
    assert is_probable_prime(65537)  # p - 1 = 2^16: Miller-Rabin squares until -1
    assert is_probable_prime(2**127 - 1)
    prime = random_prime(64)
    assert prime.bit_length() == 64
    assert is_probable_prime(prime)
    assert prime % RSA_E != 1


def test_server_key_is_a_pkcs1_key_telethon_accepts() -> None:
    key = server_key()
    assert server_key() is key
    public = telethon_rsa.rsa.PublicKey.load_pkcs1(key.public_pem().encode())  # the rsa package Telethon uses
    assert (public.n, public.e) == (key.n, RSA_E)
    assert key.n.bit_length() == 2048
    assert telethon_rsa._compute_fingerprint(public) == key.fingerprint
    message = int.from_bytes(os.urandom(200), "big")
    assert key.decrypt(pow(message, RSA_E, key.n).to_bytes(256, "big")) == message


def test_small_keys_work_too() -> None:
    key = RsaKey.generate(512)
    assert key.n.bit_length() == 512
    assert "BEGIN RSA PUBLIC KEY" in key.public_pem()
    assert key.decrypt(pow(42, RSA_E, key.n).to_bytes(64, "big")) == 42


def test_message_and_nonce_keys_match_telethon() -> None:
    auth_key, msg_key = os.urandom(256), os.urandom(16)
    assert message_keys(auth_key, msg_key, 0) == MTProtoState._calc_key(auth_key, msg_key, True)
    assert message_keys(auth_key, msg_key, 8) == MTProtoState._calc_key(auth_key, msg_key, False)
    server_nonce, new_nonce = os.urandom(16), os.urandom(32)
    expected = helpers.generate_key_data_from_nonce(
        int.from_bytes(server_nonce, "little", signed=True), int.from_bytes(new_nonce, "little", signed=True)
    )
    assert nonce_keys(server_nonce, new_nonce) == expected


def test_srp_accepts_the_password_and_nothing_else() -> None:
    password = SrpPassword("open sesame")
    password.challenge()
    algo = types.PasswordKdfAlgoSHA256SHA256PBKDF2HMACSHA512iter100000SHA256ModPow(
        password.salt1, password.salt2, DH_G, DH_PRIME_BYTES
    )
    request = SimpleNamespace(current_algo=algo, srp_B=password.srp_b, srp_id=password.srp_id)
    good = compute_check(request, "open sesame")
    assert password.check(good.srp_id, good.A, good.M1)
    wrong = compute_check(request, "open sesame!")
    assert not password.check(wrong.srp_id, wrong.A, wrong.M1)
    assert not password.check(good.srp_id + 1, good.A, good.M1)
    assert not password.check(good.srp_id, DH_PRIME.to_bytes(256, "big"), good.M1)
