"""U-HUB-push (crypto): the payload encryption of RFC 8291 against its appendix A, a round trip through a receiver, the
VAPID token of RFC 8292 and the check of a subscription a browser hands in."""

from __future__ import annotations

import json

import pytest
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from agent_hub.push import webpush
from agent_hub.push.webpush import _hkdf_expand, _hkdf_extract, b64u, b64u_decode

# RFC 8291 appendix A
PLAINTEXT = b"When I grow up, I want to be a watermelon"
AS_PRIVATE = "yfWPiYE-n46HLnH0KqZOF1fJJU3MYrct3AELtAQ-oRw"
UA_PRIVATE = "q1dXpw3UpT5VOmu_cf_v6ih07Aems3njxI-JWgLcM94"
UA_PUBLIC = "BCVxsr7N_eNgVRqvHtD0zTZsEc6-VV-JvLexhqUzORcxaOzi6-AYWXvTBHm4bjyPjs7Vd8pZGH6SRpkNtoIAiw4"
AUTH = "BTBZMqHH6r4Tts7J_aSIgg"
SALT = "DGv6ra1nlYgDCS1FRnbzlw"
MESSAGE = (
    "DGv6ra1nlYgDCS1FRnbzlwAAEABBBP4z9KsN6nGRTbVYI_c7VJSPQTBtkgcy27mlmlMoZIIgDll6e3vCYLocInmYWAmS6TlzAC8wEqKK6PBru3jl7A_y"
    "l95bQpu6cVPTpK4Mqgkf1CXztLVBSt2Ks3oZwbuwXPXLWyouBWLVWGNWQexSgSxsj_Qulcy4a-fN"
)
ENDPOINT = "https://fcm.googleapis.com/fcm/send/abc123"


def _decrypt(message: bytes, receiver: ec.EllipticCurvePrivateKey, auth: bytes) -> bytes:
    """The receiving browser's side of RFC 8291 (for the round trip)."""
    salt, record_size, id_length = message[:16], int.from_bytes(message[16:20], "big"), message[20]
    sender_public = message[21 : 21 + id_length]
    assert record_size == webpush.RECORD_SIZE
    receiver_public = webpush.public_point(receiver)
    sender = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), sender_public)
    shared = receiver.exchange(ec.ECDH(), sender)
    ikm = _hkdf_expand(_hkdf_extract(auth, shared), b"WebPush: info\x00" + receiver_public + sender_public, 32)
    prk = _hkdf_extract(salt, ikm)
    cek = _hkdf_expand(prk, b"Content-Encoding: aes128gcm\x00", 16)
    nonce = _hkdf_expand(prk, b"Content-Encoding: nonce\x00", 12)
    padded = AESGCM(cek).decrypt(nonce, message[21 + id_length :], None)
    assert padded.endswith(b"\x02")
    return padded[:-1]


def test_rfc8291_appendix_a() -> None:
    message = webpush.encrypt(
        PLAINTEXT,
        b64u_decode(UA_PUBLIC),
        b64u_decode(AUTH),
        sender=webpush.private_key(b64u_decode(AS_PRIVATE)),
        salt=b64u_decode(SALT),
    )
    assert b64u(message) == MESSAGE
    assert _decrypt(message, webpush.private_key(b64u_decode(UA_PRIVATE)), b64u_decode(AUTH)) == PLAINTEXT


def test_every_message_has_its_own_key_and_salt() -> None:
    receiver = ec.generate_private_key(ec.SECP256R1())
    auth = bytes(range(16))
    first = webpush.encrypt(b"{}", webpush.public_point(receiver), auth)
    second = webpush.encrypt(b"{}", webpush.public_point(receiver), auth)
    assert first[:16] != second[:16]
    assert first[21:86] != second[21:86]
    assert _decrypt(first, receiver, auth) == _decrypt(second, receiver, auth) == b"{}"


def test_a_payload_must_fit_one_record() -> None:
    receiver = webpush.public_point(ec.generate_private_key(ec.SECP256R1()))
    assert len(webpush.encrypt(b"x" * webpush.MAX_PAYLOAD, receiver, bytes(16))) > webpush.MAX_PAYLOAD
    with pytest.raises(ValueError, match="too large"):
        webpush.encrypt(b"x" * (webpush.MAX_PAYLOAD + 1), receiver, bytes(16))


def test_the_vapid_token_is_es256_for_the_push_service_origin() -> None:
    private, public = webpush.new_key()
    assert len(private) == 32
    assert len(public) == 65
    assert public[0] == 4
    key = webpush.private_key(private)
    header = webpush.vapid_header(ENDPOINT, key, "https://hub.example", now=1_000)
    token, k = header.removeprefix("vapid t=").split(", k=")
    assert b64u_decode(k) == public
    head, claims, signature = token.split(".")
    assert json.loads(b64u_decode(head)) == {"alg": "ES256", "typ": "JWT"}
    assert json.loads(b64u_decode(claims)) == {
        "aud": "https://fcm.googleapis.com",
        "exp": 1_000 + webpush.JWT_SECONDS,
        "sub": "https://hub.example",
    }
    raw = b64u_decode(signature)
    der = encode_dss_signature(int.from_bytes(raw[:32], "big"), int.from_bytes(raw[32:], "big"))
    verifier = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), public)
    verifier.verify(der, f"{head}.{claims}".encode(), ec.ECDSA(hashes.SHA256()))
    with pytest.raises(InvalidSignature):
        verifier.verify(der, f"{head}.{claims}x".encode(), ec.ECDSA(hashes.SHA256()))
    assert webpush.vapid_header(ENDPOINT, key, "https://hub.example").startswith("vapid t=")


@pytest.mark.parametrize(
    ("endpoint", "service"),
    [
        (ENDPOINT, "google"),
        ("https://updates.push.services.mozilla.com/wpush/v2/gAAA", "mozilla"),
        ("https://web.push.apple.com/QGuQ", "apple"),
        ("https://wns2-db5p.notify.windows.com/w/?token=x", "microsoft"),
        ("https://FCM.googleapis.com/fcm/send/x", None),
        ("https://fcm.googleapis.com:443/fcm/send/x", None),
        ("https://fcm.googleapis.com:/fcm/send/x", None),
        ("https://a..fcm.googleapis.com/x", None),
        ("https://-a.fcm.googleapis.com/x", None),
        ("https://" + "a" * 64 + ".fcm.googleapis.com/x", None),
        ("https://" + "a" * 63 + ".fcm.googleapis.com/x", "google"),
        ("https://xn--zz.fcm.googleapis.com/x", None),
        ("https://a\x7fb.fcm.googleapis.com/x", None),
        ("\x01https://fcm.googleapis.com/x", None),
        ("https://fcm.googleapis.com/a\x00b", None),
        ("https://fcm.googleapis.com/a\tb", None),
        ("https://fcm.googleapis.com/a\x7f", None),
        ("https://" + "a." * 120 + "fcm.googleapis.com/x", None),
        ("http://fcm.googleapis.com/fcm/send/x", None),
        ("https://fcm.googleapis.com:8443/x", None),
        ("https://user@fcm.googleapis.com/x", None),
        ("https://fcm.googleapis.com.example.com/x", None),
        ("https://evilfcm.googleapis.com.evil/x", None),
        ("https://localhost/x", None),
        ("https://intranet.example/x", None),
        ("https://" + ".".join(["10", "0", "0", "1"]) + "/x", None),  # an address, built so no address is in the text
        ("https://fcm.googleapis.com/x#frag", None),
        ("https://fcm.googleapis.com", None),
        ("https://fcm.googleapis.com/a b", None),
        ("https://fcm.googleapis.com/ä", None),
        ("https://fcm.googleapis.com:99999/x", None),
        ("https://[::1/x", None),
        ("https://fcm.googleapis.com/" + "x" * webpush.MAX_ENDPOINT, None),
    ],
)
def test_only_known_push_services(endpoint: str, service: str | None) -> None:
    assert webpush.service_of(endpoint) == service


def test_check_subscription() -> None:
    checked = webpush.check_subscription(ENDPOINT, UA_PUBLIC, AUTH)
    assert (checked.service, checked.p256dh, checked.auth) == ("google", b64u_decode(UA_PUBLIC), b64u_decode(AUTH))
    assert webpush.check_subscription(ENDPOINT, UA_PUBLIC + "=", AUTH + "==").auth == b64u_decode(AUTH)
    not_on_curve = b64u(b"\x04" + bytes(64))
    cases = [
        ("https://example.com/x", UA_PUBLIC, AUTH, "endpoint"),
        (ENDPOINT, "!!", AUTH, "keys"),
        (ENDPOINT, UA_PUBLIC, "", "keys"),
        (ENDPOINT, UA_PUBLIC, b64u(bytes(15)), "keys"),
        (ENDPOINT, b64u(bytes(64)), AUTH, "keys"),
        (ENDPOINT, not_on_curve, AUTH, "keys"),
        (ENDPOINT, "A", AUTH, "keys"),
    ]
    for endpoint, p256dh, auth, rule in cases:
        with pytest.raises(webpush.SubscriptionInvalid, match=rule):
            webpush.check_subscription(endpoint, p256dh, auth)


def test_endpoint_digest() -> None:
    assert webpush.endpoint_digest("x") == "2d711642b726b04401627ca9fbac32f5c8530fb1903cc4db02258717921a4881"
