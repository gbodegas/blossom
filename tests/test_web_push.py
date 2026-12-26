# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Gerardo Bodegas Martinez
"""The check-in reminder as a Web Push message: its bytes, its encryption, its sender token,
the request that carries it, where it may go, and how the push service's answer is read.

Everything here runs offline. The encryption is pinned to the example RFC 8291
publishes, byte for byte; the token check is pinned to the example RFC 8292
publishes; the one transport that can reach a push service is only ever handed
a stand-in for the network.
"""

import base64
import json
from collections.abc import Callable
from typing import Any

import httpx
import pytest
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from blossom import web_push


def unpadded(text: str) -> bytes:
    """The octets a base64url text without padding stands for."""
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def padless(data: bytes) -> str:
    """Octets as base64url text without padding."""
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def private_key(text: str) -> ec.EllipticCurvePrivateKey:
    """A P-256 private key from the base64url form the RFC prints its scalars in."""
    return ec.derive_private_key(int.from_bytes(unpadded(text), "big"), ec.SECP256R1())


def point(key: ec.EllipticCurvePrivateKey) -> bytes:
    """A key's public half as the 65-octet uncompressed point."""
    numbers = key.public_key().public_numbers()
    return b"\x04" + numbers.x.to_bytes(32, "big") + numbers.y.to_bytes(32, "big")


def opened(body: bytes, *, ua_private: ec.EllipticCurvePrivateKey, auth_secret: bytes) -> bytes:
    """The receiver's side of RFC 8291, written apart from the module: a body back to its
    plaintext, with the header's sizes and the one delimiter checked on the way."""
    salt, record_size, key_length = body[:16], body[16:20], body[20]
    assert record_size == (4096).to_bytes(4, "big")
    assert key_length == 65
    as_public = body[21:86]
    shared = ua_private.exchange(
        ec.ECDH(), ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), as_public)
    )
    key_info = b"WebPush: info\x00" + point(ua_private) + as_public
    ikm = HKDF(hashes.SHA256(), 32, auth_secret, key_info).derive(shared)
    cek = HKDF(hashes.SHA256(), 16, salt, b"Content-Encoding: aes128gcm\x00").derive(ikm)
    nonce = HKDF(hashes.SHA256(), 12, salt, b"Content-Encoding: nonce\x00").derive(ikm)
    record = AESGCM(cek).decrypt(nonce, body[86:], None)
    assert record[-1:] == b"\x02"
    return record[:-1]


# RFC 8291, Appendix A: the inputs of the example in Section 5, whitespace removed.
RFC8291_PLAINTEXT = unpadded("V2hlbiBJIGdyb3cgdXAsIEkgd2FudCB0byBiZSBhIHdhdGVybWVsb24")
RFC8291_AS_PUBLIC = (
    "BP4z9KsN6nGRTbVYI_c7VJSPQTBtkgcy27mlmlMoZIIgDll6e3vCYLocInmYWAmS6TlzAC8wEqKK6PBru3jl7A8"
)
RFC8291_AS_PRIVATE = "yfWPiYE-n46HLnH0KqZOF1fJJU3MYrct3AELtAQ-oRw"
RFC8291_UA_PUBLIC = (
    "BCVxsr7N_eNgVRqvHtD0zTZsEc6-VV-JvLexhqUzORcxaOzi6-AYWXvTBHm4bjyPjs7Vd8pZGH6SRpkNtoIAiw4"
)
RFC8291_UA_PRIVATE = "q1dXpw3UpT5VOmu_cf_v6ih07Aems3njxI-JWgLcM94"
RFC8291_SALT = "DGv6ra1nlYgDCS1FRnbzlw"
RFC8291_AUTH = "BTBZMqHH6r4Tts7J_aSIgg"
# RFC 8291, Appendix A: the 86-octet header and the ciphertext the example ends in.
RFC8291_HEADER = (
    "DGv6ra1nlYgDCS1FRnbzlwAAEABBBP4z9KsN6nGRTbVYI_c7VJSPQTBtkgcy27ml"
    "mlMoZIIgDll6e3vCYLocInmYWAmS6TlzAC8wEqKK6PBru3jl7A8"
)
RFC8291_CIPHERTEXT = (
    "8pfeW0KbunFT06SuDKoJH9Ql87S1QUrdirN6GcG7sFz1y1sqLgVi1VhjVkHsUoEsbI_0LpXMuGvnzQ"
)
# RFC 8291, Section 5: the body of the example request.
RFC8291_BODY = (
    "DGv6ra1nlYgDCS1FRnbzlwAAEABBBP4z9KsN6nGRTbVYI_c7VJSPQTBtkgcy27ml"
    "mlMoZIIgDll6e3vCYLocInmYWAmS6TlzAC8wEqKK6PBru3jl7A_yl95bQpu6cVPT"
    "pK4Mqgkf1CXztLVBSt2Ks3oZwbuwXPXLWyouBWLVWGNWQexSgSxsj_Qulcy4a-fN"
)

# RFC 8292, Section 2.4: the example header's two parameters, whitespace removed.
RFC8292_JWT = (
    "eyJ0eXAiOiJKV1QiLCJhbGciOiJFUzI1NiJ9.eyJhdWQiOiJodHRwczovL3"
    "B1c2guZXhhbXBsZS5uZXQiLCJleHAiOjE0NTM1MjM3NjgsInN1YiI6Im1ha"
    "Wx0bzpwdXNoQGV4YW1wbGUuY29tIn0.i3CYb7t4xfxCDquptFOepC9GAu_H"
    "LGkMlMuCGSK2rpiUfnK9ojFwDXb1JrErtmysazNjjvW2L9OkSSHzvoD1oA"
)
RFC8292_KEY = (
    "BA1Hxzyi1RUM1b5wjxsn7nGxAszw2u61m164i3MrAIxHF6YK5h4SDYic-dRuU_RCPCfA5aq9ojSwk5Y2EmClBPs"
)

ADDRESS = "https://blossom.example.test/student/check-in"
ENDPOINT = "https://web.push.apple.com/QEndpointPathSentinel9"
ELSEWHERE = "https://push.example.net/p/ElsewherePathSentinel7"
SUBJECT = "mailto:push@example.com"


def test_the_published_example_is_reproduced_byte_for_byte() -> None:
    """RFC 8291's own sender key, salt, receiver key and secret give its own body."""
    body = web_push.encrypted(
        RFC8291_PLAINTEXT,
        ua_public=unpadded(RFC8291_UA_PUBLIC),
        auth_secret=unpadded(RFC8291_AUTH),
        sender_key=private_key(RFC8291_AS_PRIVATE),
        salt=unpadded(RFC8291_SALT),
    )

    assert RFC8291_PLAINTEXT == b"When I grow up, I want to be a watermelon"
    assert point(private_key(RFC8291_AS_PRIVATE)) == unpadded(RFC8291_AS_PUBLIC)
    assert len(unpadded(RFC8291_HEADER)) == 86
    assert body[:86] == unpadded(RFC8291_HEADER)
    assert body[86:] == unpadded(RFC8291_CIPHERTEXT)
    assert body == unpadded(RFC8291_HEADER) + unpadded(RFC8291_CIPHERTEXT)
    assert body == unpadded(RFC8291_BODY)


def test_the_receivers_side_written_here_opens_the_published_body() -> None:
    """Positive control for ``opened``: it reads the RFC's body, so it can judge the module's."""
    assert (
        opened(
            unpadded(RFC8291_BODY),
            ua_private=private_key(RFC8291_UA_PRIVATE),
            auth_secret=unpadded(RFC8291_AUTH),
        )
        == RFC8291_PLAINTEXT
    )


def test_a_message_encrypted_with_fresh_keys_opens_to_the_same_json() -> None:
    receiver = private_key(RFC8291_UA_PRIVATE)
    secret = unpadded(RFC8291_AUTH)
    message = web_push.reminder_message(ADDRESS, badge=True)

    first = web_push.encrypted(message, ua_public=point(receiver), auth_secret=secret)
    second = web_push.encrypted(message, ua_public=point(receiver), auth_secret=secret)

    assert opened(first, ua_private=receiver, auth_secret=secret) == message
    assert opened(second, ua_private=receiver, auth_secret=secret) == message
    assert len(first) == 86 + len(message) + 1 + 16
    assert first[:16] != second[:16], "each message draws its own salt"
    assert first[21:86] != second[21:86], "each message draws its own sender key"
    assert first[21:86] != unpadded(RFC8291_AS_PUBLIC)


def test_the_largest_plaintext_fits_and_one_octet_more_is_refused() -> None:
    receiver = private_key(RFC8291_UA_PRIVATE)
    secret = unpadded(RFC8291_AUTH)

    body = web_push.encrypted(b"a" * 3993, ua_public=point(receiver), auth_secret=secret)

    assert len(body) == 4096
    with pytest.raises(ValueError, match="too long"):
        web_push.encrypted(b"a" * 3994, ua_public=point(receiver), auth_secret=secret)


OFF_THE_CURVE = b"\x04" + (1).to_bytes(32, "big") + (1).to_bytes(32, "big")
"""Sixty-five octets shaped as an uncompressed point that P-256 does not hold."""


@pytest.mark.parametrize(
    "ua_public",
    [
        b"",
        unpadded(RFC8291_UA_PUBLIC)[:64],
        unpadded(RFC8291_UA_PUBLIC) + b"\x00",
        b"\x02" + unpadded(RFC8291_UA_PUBLIC)[1:33],
        b"\x03" + unpadded(RFC8291_UA_PUBLIC)[1:],
        OFF_THE_CURVE,
    ],
    ids=["empty", "short", "long", "compressed", "wrong-mark", "off-the-curve"],
)
def test_a_receiver_key_that_is_not_a_whole_point_on_the_curve_is_refused(
    ua_public: bytes,
) -> None:
    with pytest.raises(ValueError, match="device's key") as refusal:
        web_push.encrypted(b"hello", ua_public=ua_public, auth_secret=b"s" * 16)

    assert ua_public.hex() not in str(refusal.value) or not ua_public
    assert padless(ua_public) not in str(refusal.value) or not ua_public


@pytest.mark.parametrize("length", [0, 15, 17, 32])
def test_a_secret_that_is_not_sixteen_octets_is_refused(length: int) -> None:
    secret = b"Z" * length
    with pytest.raises(ValueError, match="device's secret") as refusal:
        web_push.encrypted(b"hello", ua_public=unpadded(RFC8291_UA_PUBLIC), auth_secret=secret)

    assert "ZZZ" not in str(refusal.value)


def test_a_subscriptions_key_and_secret_are_read_from_their_text_or_refused() -> None:
    key, secret = RFC8291_UA_PUBLIC, padless(b"s" * 16)
    assert web_push.device_keys(key, secret) == (unpadded(RFC8291_UA_PUBLIC), b"s" * 16)
    for bad_key, bad_secret, said in (
        (key + "=", secret, "base64url"),
        (key, secret + "=", "base64url"),
        (key, "not text!", "base64url"),
        (padless(OFF_THE_CURVE), secret, "device's key"),
        (padless(unpadded(key)[:64]), secret, "device's key"),
        (key, padless(b"s" * 15), "device's secret"),
    ):
        with pytest.raises(ValueError, match=said) as refusal:
            web_push.device_keys(bad_key, bad_secret)
        assert bad_key not in str(refusal.value)
        assert bad_secret not in str(refusal.value)


def test_a_salt_or_a_sender_key_of_the_wrong_kind_is_refused() -> None:
    ua_public = unpadded(RFC8291_UA_PUBLIC)
    with pytest.raises(ValueError, match="salt"):
        web_push.encrypted(b"hello", ua_public=ua_public, auth_secret=b"s" * 16, salt=b"x" * 15)
    with pytest.raises(ValueError, match="sender key"):
        web_push.encrypted(
            b"hello",
            ua_public=ua_public,
            auth_secret=b"s" * 16,
            sender_key=ec.generate_private_key(ec.SECP384R1()),
        )


def test_the_published_token_verifies_and_gives_its_three_claims() -> None:
    """RFC 8292 prints no private key, so its example is checked, not rebuilt."""
    claims = web_push.verified_token(f"vapid t={RFC8292_JWT}, k={RFC8292_KEY}")

    assert claims == {
        "aud": "https://push.example.net",
        "exp": 1453523768,
        "sub": "mailto:push@example.com",
    }


def parameters(header_value: str) -> tuple[str, str]:
    """The ``t`` and ``k`` of a header value this module made, by its exact form."""
    scheme, _, rest = header_value.partition(" ")
    token, separator, key = rest.partition(", ")
    assert scheme == "vapid"
    assert separator == ", "
    assert token.startswith("t=")
    assert key.startswith("k=")
    return token[2:], key[2:]


def test_a_token_made_here_verifies_and_has_the_published_shape() -> None:
    key = web_push.vapid_keypair()

    value = web_push.vapid_authorization(
        key, audience="https://web.push.apple.com", subject=SUBJECT, expires=1_797_000_000
    )

    token, public = parameters(value)
    header, claims, signature = token.split(".")
    assert header == "eyJ0eXAiOiJKV1QiLCJhbGciOiJFUzI1NiJ9"
    assert unpadded(header) == b'{"typ":"JWT","alg":"ES256"}'
    assert unpadded(claims) == (
        b'{"aud":"https://web.push.apple.com","exp":1797000000,"sub":"mailto:push@example.com"}'
    )
    assert len(unpadded(signature)) == 64
    assert "=" not in token
    assert "=" not in public
    assert public == web_push.public_key_text(key)
    assert unpadded(public) == point(key)
    assert web_push.verified_token(value) == {
        "aud": "https://web.push.apple.com",
        "exp": 1797000000,
        "sub": SUBJECT,
    }


def flipped(text: str, index: int) -> str:
    """``text`` with the character at ``index`` exchanged for another of the alphabet."""
    return text[:index] + ("A" if text[index] != "A" else "B") + text[index + 1 :]


def test_one_changed_character_in_the_signature_or_the_claims_fails() -> None:
    key = web_push.vapid_keypair()
    value = web_push.vapid_authorization(
        key, audience="https://web.push.apple.com", subject=SUBJECT, expires=1_797_000_000
    )
    token, public = parameters(value)
    header, claims, signature = token.split(".")

    for index in (0, 40, len(signature) - 1):
        changed = f"vapid t={header}.{claims}.{flipped(signature, index)}, k={public}"
        assert web_push.verified_token(changed) is None, index
    for index in (10, len(claims) - 2):
        changed = f"vapid t={header}.{flipped(claims, index)}.{signature}, k={public}"
        assert web_push.verified_token(changed) is None, index
    another = web_push.public_key_text(web_push.vapid_keypair())
    assert web_push.verified_token(f"vapid t={token}, k={another}") is None
    assert web_push.verified_token(value) is not None


def test_one_changed_character_of_the_published_token_fails() -> None:
    header, claims, signature = RFC8292_JWT.split(".")

    changed = f"vapid t={header}.{claims}.{flipped(signature, 5)}, k={RFC8292_KEY}"

    assert web_push.verified_token(changed) is None


@pytest.mark.parametrize(
    "value",
    [
        "",
        "vapid",
        f"Bearer t={RFC8292_JWT}, k={RFC8292_KEY}",
        f"vapid t={RFC8292_JWT}",
        f"vapid k={RFC8292_KEY}",
        f"vapid t={RFC8292_JWT}, k={RFC8292_KEY}=",
        f"vapid t={RFC8292_JWT}.extra, k={RFC8292_KEY}",
        f"vapid t={RFC8292_JWT}, k={RFC8292_KEY[:-4]}",
        f"vapid t={RFC8292_JWT}, t={RFC8292_JWT}, k={RFC8292_KEY}",
        f"vapid t=e30.{RFC8292_JWT.split('.', 1)[1]}, k={RFC8292_KEY}",
        "vapid t=a.b.c, k=d",
        "vapid " + "t=" + "A" * 9000,
    ],
)
def test_a_header_value_of_any_other_shape_gives_nothing(value: str) -> None:
    assert web_push.verified_token(value) is None


def test_a_key_kept_as_text_reads_back_as_the_same_key() -> None:
    key = web_push.vapid_keypair()

    text = web_push.key_text(key)
    back = web_push.key_from_text(text)

    assert text.startswith("-----BEGIN PRIVATE KEY-----\n")
    assert web_push.public_key_text(back) == web_push.public_key_text(key)
    assert len(unpadded(web_push.public_key_text(key))) == 65
    assert web_push.public_key_text(key) != web_push.public_key_text(web_push.vapid_keypair())
    value = web_push.vapid_authorization(
        back, audience="https://web.push.apple.com", subject=SUBJECT, expires=1_797_000_000
    )
    assert parameters(value)[1] == web_push.public_key_text(key)


def test_text_that_holds_no_signing_key_is_refused_without_being_repeated() -> None:
    other_curve = web_push.key_text(ec.generate_private_key(ec.SECP384R1()))
    for text in ("", "not a key SentinelKeyText", other_curve):
        with pytest.raises(ValueError, match="signing key") as refusal:
            web_push.key_from_text(text)
        assert "Sentinel" not in str(refusal.value)
        assert "BEGIN" not in str(refusal.value)


@pytest.mark.parametrize(
    ("audience", "subject", "expires"),
    [
        ("http://web.push.apple.com", SUBJECT, 1_797_000_000),
        ("https://web.push.apple.com/", SUBJECT, 1_797_000_000),
        ("https://web.push.apple.com/path", SUBJECT, 1_797_000_000),
        ("web.push.apple.com", SUBJECT, 1_797_000_000),
        ("https://web.push.apple.com", "push@example.com", 1_797_000_000),
        ("https://web.push.apple.com", "http://example.com/contact", 1_797_000_000),
        ("https://web.push.apple.com", "mailto:", 1_797_000_000),
        ("https://web.push.apple.com", 'mailto:a"b@example.com', 1_797_000_000),
        ("https://web.push.apple.com", SUBJECT, 0),
        ("https://web.push.apple.com", SUBJECT, -5),
    ],
)
def test_a_token_is_refused_for_an_audience_subject_or_expiry_it_cannot_carry(
    audience: str, subject: str, expires: int
) -> None:
    with pytest.raises(ValueError, match="audience|subject|expiry"):
        web_push.vapid_authorization(
            web_push.vapid_keypair(), audience=audience, subject=subject, expires=expires
        )


def test_the_reminder_is_these_exact_bytes_with_a_badge_and_without() -> None:
    with_badge = web_push.reminder_message(ADDRESS, badge=True)
    without = web_push.reminder_message(ADDRESS, badge=False)

    assert with_badge == (
        b'{"web_push":8030,"notification":{"title":"Time for your check-in",'
        b'"body":"Check your homework list.",'
        b'"navigate":"https://blossom.example.test/student/check-in"},'
        b'"app_badge":"1"}'
    )
    assert without == (
        b'{"web_push":8030,"notification":{"title":"Time for your check-in",'
        b'"body":"Check your homework list.",'
        b'"navigate":"https://blossom.example.test/student/check-in"}}'
    )
    read: dict[str, Any] = json.loads(with_badge)
    assert list(read) == ["web_push", "notification", "app_badge"]
    assert list(read["notification"]) == ["title", "body", "navigate"]
    assert read["app_badge"] == "1"
    plain: dict[str, Any] = json.loads(without)
    assert list(plain) == ["web_push", "notification"]
    assert plain["notification"] == read["notification"]
    assert web_push.TITLE == "Time for your check-in"
    assert web_push.BODY == "Check your homework list."


@pytest.mark.parametrize(
    "navigate",
    [
        "",
        "/student/due-this-week?check_in=open#check-in",
        "http://blossom.example.test/student/due-this-week",
        "HTTPS://blossom.example.test/student/due-this-week",
        "https:///student/due-this-week",
        "https://user@blossom.example.test/student/due-this-week",
        "https://blossom.example.test/student/due this week",
        "https://blossom.example.test/student/\ndue-this-week",
        'https://blossom.example.test/student/"due',
        "https://blossom.example.test/student/" + chr(233),
        "javascript:alert(1)",
    ],
)
def test_the_reminder_refuses_an_address_that_is_not_absolute_https(navigate: str) -> None:
    with pytest.raises(ValueError, match="https"):
        web_push.reminder_message(navigate, badge=True)


def test_the_check_in_address_joins_an_https_origin_and_the_one_path() -> None:
    assert web_push.CHECK_IN_PATH == "/student/check-in"
    assert web_push.check_in_address("https://blossom.example.test") == ADDRESS
    assert web_push.check_in_address("https://127.0.0.1:8001") == (
        "https://127.0.0.1:8001/student/check-in"
    )
    assert web_push.reminder_message(
        web_push.check_in_address("https://blossom.example.test"), badge=False
    ) == web_push.reminder_message(ADDRESS, badge=False)


@pytest.mark.parametrize(
    "origin",
    [
        "",
        "http://blossom.example.test",
        "https://blossom.example.test/",
        "https://blossom.example.test/student",
        "https://blossom.example.test?x=1",
        "https://blossom.example.test#x",
        "https://user@blossom.example.test",
        "https://blossom.example.test:",
        "https://blossom.example.test:0",
        "https://blossom.example.test:99999",
        "https://blossom example.test",
        "blossom.example.test",
    ],
)
def test_the_check_in_address_refuses_anything_but_an_https_origin(origin: str) -> None:
    with pytest.raises(ValueError, match="https origin"):
        web_push.check_in_address(origin)


def a_request(
    *,
    endpoint: str = ENDPOINT,
    ua_public: bytes | None = None,
    auth_secret: bytes | None = None,
    subject: str = SUBJECT,
    ttl: int = 3600,
) -> web_push.PushRequest:
    """A request for the Apple endpoint above, with any of these arguments exchanged."""
    return web_push.push_request(
        endpoint=endpoint,
        ua_public=unpadded(RFC8291_UA_PUBLIC) if ua_public is None else ua_public,
        auth_secret=unpadded(RFC8291_AUTH) if auth_secret is None else auth_secret,
        message=web_push.reminder_message(ADDRESS, badge=True),
        key=SIGNING_KEY,
        subject=subject,
        ttl=ttl,
        tokens=web_push.SenderTokens(),
        now=NOW,
    )


SIGNING_KEY = web_push.vapid_keypair()
"""One signing key for the requests built below."""
NOW = 1_797_000_000
"""The second the requests below are made at."""


def test_a_request_carries_every_header_in_its_exact_form() -> None:
    request = a_request()

    headers = dict(request.headers)
    assert [name for name, _ in request.headers] == [
        "Content-Encoding",
        "Content-Type",
        "TTL",
        "Urgency",
        "Authorization",
    ]
    assert request.endpoint == ENDPOINT
    assert headers["Content-Encoding"] == "aes128gcm"
    assert headers["Content-Type"] == "application/octet-stream"
    assert headers["TTL"] == "3600"
    assert headers["Urgency"] == "normal"
    token, public = parameters(headers["Authorization"])
    assert public == web_push.public_key_text(SIGNING_KEY)
    assert web_push.verified_token(headers["Authorization"]) == {
        "aud": "https://web.push.apple.com",
        "exp": 1_797_000_000 + 43200,
        "sub": SUBJECT,
    }
    assert token.count(".") == 2
    assert opened(
        request.body,
        ua_private=private_key(RFC8291_UA_PRIVATE),
        auth_secret=unpadded(RFC8291_AUTH),
    ) == web_push.reminder_message(ADDRESS, badge=True)


AUDIENCE = "https://web.push.apple.com"
TWELVE_HOURS = 43200
JUST_UNDER_ELEVEN_HOURS = 39599


def test_a_sender_token_is_handed_out_again_for_just_under_eleven_hours() -> None:
    """Apple asks that a token not be refreshed more than once an hour. The same text comes
    back each time, and the last time it still has more than an hour left."""
    tokens = web_push.SenderTokens()

    handed = [
        tokens.authorization(SIGNING_KEY, audience=AUDIENCE, subject=SUBJECT, now=NOW + later)
        for later in (0, 0, 60, 3600, JUST_UNDER_ELEVEN_HOURS)
    ]

    assert len(set(handed)) == 1
    assert web_push.verified_token(handed[0]) == {
        "aud": AUDIENCE,
        "exp": NOW + TWELVE_HOURS,
        "sub": SUBJECT,
    }


@pytest.mark.parametrize(
    ("other_key", "audience", "subject", "later"),
    [
        (False, AUDIENCE, SUBJECT, JUST_UNDER_ELEVEN_HOURS + 1),
        (False, AUDIENCE, SUBJECT, 10 * TWELVE_HOURS),
        (False, AUDIENCE, SUBJECT, -1),
        (True, AUDIENCE, SUBJECT, 60),
        (False, "https://api.push.apple.com", SUBJECT, 60),
        (False, AUDIENCE, "mailto:someone-else@blossom.example.test", 60),
    ],
    ids=["eleven-hours", "days", "clock-set-back", "another-key", "another-origin", "contact"],
)
def test_a_new_sender_token_is_made_when_the_last_one_no_longer_serves(
    other_key: bool, audience: str, subject: str, later: int
) -> None:
    """The new one is right for what was asked, good for twelve hours from then, and is the
    one handed out next."""
    tokens = web_push.SenderTokens()
    first = tokens.authorization(SIGNING_KEY, audience=AUDIENCE, subject=SUBJECT, now=NOW)
    key = web_push.vapid_keypair() if other_key else SIGNING_KEY

    second = tokens.authorization(key, audience=audience, subject=subject, now=NOW + later)

    assert second != first
    assert parameters(second)[1] == web_push.public_key_text(key)
    assert web_push.verified_token(second) == {
        "aud": audience,
        "exp": NOW + later + TWELVE_HOURS,
        "sub": subject,
    }
    again = tokens.authorization(key, audience=audience, subject=subject, now=NOW + later + 1)
    assert again == second


def test_a_refused_contact_leaves_the_last_sender_token_in_use() -> None:
    tokens = web_push.SenderTokens()
    first = tokens.authorization(SIGNING_KEY, audience=AUDIENCE, subject=SUBJECT, now=NOW)

    with pytest.raises(ValueError, match="subject"):
        tokens.authorization(SIGNING_KEY, audience=AUDIENCE, subject="nobody", now=NOW + 1)

    assert (
        tokens.authorization(SIGNING_KEY, audience=AUDIENCE, subject=SUBJECT, now=NOW + 2) == first
    )


def test_the_holder_does_not_show_its_token_when_printed() -> None:
    tokens = web_push.SenderTokens()
    value = tokens.authorization(SIGNING_KEY, audience=AUDIENCE, subject=SUBJECT, now=NOW)

    shown = repr(tokens) + str(tokens)

    assert "vapid" not in shown
    assert parameters(value)[0] not in shown


@pytest.mark.parametrize(
    ("endpoint", "audience"),
    [
        (ENDPOINT, "https://web.push.apple.com"),
        ("https://web.push.apple.com:443/abc", "https://web.push.apple.com"),
        ("https://Web.Push.Apple.com/abc", "https://web.push.apple.com"),
        (ELSEWHERE, "https://push.example.net"),
        ("https://push.example.net:8443/p/abc?x=1", "https://push.example.net:8443"),
    ],
)
def test_the_token_is_for_the_endpoints_origin(endpoint: str, audience: str) -> None:
    request = a_request(endpoint=endpoint)

    claims = web_push.verified_token(dict(request.headers)["Authorization"])

    assert claims is not None
    assert claims["aud"] == audience


def test_a_zero_ttl_is_carried() -> None:
    assert dict(a_request(ttl=0).headers)["TTL"] == "0"


@pytest.mark.parametrize("ttl", [-1, -3600])
def test_a_ttl_below_zero_is_refused(ttl: int) -> None:
    with pytest.raises(ValueError, match="TTL"):
        a_request(ttl=ttl)


@pytest.mark.parametrize("seconds", [0, 1, 1801, 5396])
def test_a_request_held_for_other_seconds_differs_in_its_one_ttl_alone(seconds: int) -> None:
    request = a_request(ttl=3600)

    held = web_push.held_for(request, seconds)

    assert [name for name, _ in held.headers] == [name for name, _ in request.headers]
    assert dict(held.headers) == dict(request.headers) | {"TTL": str(seconds)}
    assert (held.endpoint, held.body) == (request.endpoint, request.body)
    assert dict(request.headers)["TTL"] == "3600"


def test_a_request_is_held_only_with_exactly_one_ttl_and_zero_or_more_seconds() -> None:
    """A request with no TTL header, or with two, is refused, as seconds below zero are, in
    words that hold none of the request's values."""
    request = a_request()
    without = web_push.PushRequest(
        request.endpoint,
        tuple(pair for pair in request.headers if pair[0] != "TTL"),
        request.body,
    )
    twice = web_push.PushRequest(request.endpoint, (*request.headers, ("TTL", "60")), request.body)

    for refused, seconds in ((without, 60), (twice, 60), (request, -1)):
        with pytest.raises(ValueError, match="TTL") as error:
            web_push.held_for(refused, seconds)
        assert ENDPOINT not in str(error.value)
        assert dict(request.headers)["Authorization"] not in str(error.value)


@pytest.mark.parametrize(
    "endpoint",
    [
        "http://web.push.apple.com/QEndpointPathSentinel9",
        "https://web.push.apple.com",
        "https://user@web.push.apple.com/QEndpointPathSentinel9",
        "web.push.apple.com/QEndpointPathSentinel9",
        "https://web.push.apple.com/QEndpointPathSentinel9 x",
    ],
)
def test_a_request_is_refused_for_an_endpoint_that_is_no_https_address(endpoint: str) -> None:
    with pytest.raises(ValueError, match="endpoint") as refusal:
        a_request(endpoint=endpoint)

    assert "Sentinel" not in str(refusal.value)
    assert "apple" not in str(refusal.value)


def test_a_request_does_not_show_what_it_carries_when_printed() -> None:
    request = a_request()

    shown = repr(request)

    assert "Sentinel" not in shown
    assert "vapid" not in shown
    assert web_push.public_key_text(SIGNING_KEY) not in shown


@pytest.mark.parametrize(
    "endpoint",
    [
        "https://web.push.apple.com/QEndpointPathSentinel9",
        "https://web.push.apple.com:443/QEndpointPathSentinel9",
        "https://api.push.apple.com/3/device/abc",
        "https://api.sandbox.push.apple.com/3/device/abc",
        "https://WEB.PUSH.APPLE.COM/QEndpointPathSentinel9",
        "https://web.push.apple.com/a?b=c",
    ],
)
def test_an_apple_push_address_is_accepted(endpoint: str) -> None:
    assert web_push.apple_push_endpoint(endpoint) is True


@pytest.mark.parametrize(
    "endpoint",
    [
        "",
        "http://web.push.apple.com/abc",
        "HTTPS://web.push.apple.com/abc",
        "ftp://web.push.apple.com/abc",
        "//web.push.apple.com/abc",
        "web.push.apple.com/abc",
        "https://push.example.net/abc",
        "https://push.apple.com/abc",
        "https://apple.com/abc",
        "https://web.push.apple.com.example.net/abc",
        "https://push.apple.com.example.net/abc",
        "https://notpush.apple.com/abc",
        "https://webpush.apple.com/abc",
        "https://xpush.apple.com/abc",
        "https://.push.apple.com/abc",
        "https://a..push.apple.com/abc",
        "https://web.push.apple.com./abc",
        "https://user@web.push.apple.com/abc",
        "https://user:word@web.push.apple.com/abc",
        "https://web.push.apple.com@example.net/abc",
        "https://example.net/@web.push.apple.com/abc",
        "https://example.net/web.push.apple.com/abc",
        "https://example.net#@web.push.apple.com/abc",
        "https://example.net?web.push.apple.com/abc",
        "https://example.net\\@web.push.apple.com/abc",
        "https://web.push.apple.com\\@example.net/abc",
        "https://web.push.apple.com:8443/abc",
        "https://web.push.apple.com:80/abc",
        "https://web.push.apple.com:/abc",
        "https://web.push.apple.com:0443/abc",
        "https://17.57.144.10/abc",
        "https://127.0.0.1/abc",
        "https://[::1]/abc",
        "https://[2620:149:a44::10]/abc",
        "https://web.push.apple.com",
        "https://web.push.apple.com/",
        "https://web.push.apple.com?abc",
        "https://web.push.apple.com#abc",
        " https://web.push.apple.com/abc",
        "https://web.push.apple.com/abc ",
        "https://web.push.apple.com/a bc",
        "https://web.push.apple.com/abc\n",
        "https://web.push.apple.com/abc\r\nHost: example.net",
        "https://web.push.apple.com/a\tbc",
        "https://web.push.apple.com/abc#fragment",
        "https://web.push.apple.com/" + chr(233),
        "https://web.push.apple.c" + chr(1086) + "m/abc",
        "https://web.push.apple.com/" + "a" * 1973,
    ],
)
def test_an_address_anywhere_else_or_written_any_other_way_is_refused(endpoint: str) -> None:
    assert web_push.apple_push_endpoint(endpoint) is False


def test_the_refused_long_address_is_two_thousand_characters() -> None:
    """Names the size of the last row above, so the table's claim stays measured."""
    assert len("https://web.push.apple.com/" + "a" * 1973) == 2000
    assert web_push.apple_push_endpoint("https://web.push.apple.com/" + "a" * 400) is True


def test_a_201_is_accepted_and_says_nothing_more() -> None:
    assert web_push.answer_from(201, b"") == web_push.PushAnswer("accepted", None, gone=False)
    assert web_push.answer_from(201, b'{"reason":"Ignored"}') == web_push.PushAnswer(
        "accepted", None, gone=False
    )


@pytest.mark.parametrize(
    ("status", "body", "reason", "gone"),
    [
        (400, b'{"reason":"BadJwtToken"}', "400 BadJwtToken", False),
        (403, b'{"reason": "VapidPkHashMismatch"}', "403 VapidPkHashMismatch", False),
        (404, b"", "404", True),
        (410, b'{"reason":"Unregistered"}', "410 Unregistered", True),
        (413, b'{"reason":"PayloadTooLarge"}', "413 PayloadTooLarge", False),
        (429, b'{"reason":"TooManyRequests"}', "429 TooManyRequests", False),
        (500, b"<html>Internal Server Error</html>", "500", False),
        (200, b"", "200", False),
        (202, b"", "202", False),
        (301, b"", "301", False),
        (400, b'{"reason": 7}', "400", False),
        (400, b'{"reason": ""}', "400", False),
        (400, b'["reason"]', "400", False),
        (400, b'{"other":"BadJwtToken"}', "400", False),
        (400, b"\xff\xfe", "400", False),
        (400, b"[" * 5000, "400", False),
    ],
)
def test_any_other_status_is_refused_with_its_code_and_the_services_word(
    status: int, body: bytes, reason: str, gone: bool
) -> None:
    assert web_push.answer_from(status, body) == web_push.PushAnswer("refused", reason, gone=gone)


@pytest.mark.parametrize(
    "word",
    [
        "Bad\x00\x1b[31m\r\nToken\x7f",
        "Bad Token",
        "Bad" + chr(233),
        chr(0x202E) + "BadToken",
        "R" * 41,
        "R" * 10_000,
        "R" * 200_000,
        "9lives",
        "a.b.c",
        "https://web.push.apple.com/abc",
    ],
)
def test_a_reason_that_is_not_one_short_word_is_left_out(word: str) -> None:
    """The service's word is kept whole or not at all, so the reason is the code alone when
    the body holds control characters, another alphabet, an address, or ten thousand letters."""
    answer = web_push.answer_from(400, json.dumps({"reason": word}).encode())

    assert answer == web_push.PushAnswer("refused", "400", gone=False)


def test_the_longest_word_kept_leaves_the_reason_bounded_and_printable() -> None:
    answer = web_push.answer_from(429, json.dumps({"reason": "R" * 40}).encode())
    odd = web_push.answer_from(1234567890123, b'{"reason":"Odd"}')

    assert answer.reason == "429 " + "R" * 40
    for reason in (answer.reason, odd.reason):
        assert reason is not None
        assert len(reason) <= 80
        assert all(" " <= character <= "~" for character in reason)


def test_the_stand_in_sends_nothing_keeps_what_it_was_asked_and_answers_as_scripted() -> None:
    refused = web_push.PushAnswer("refused", "410 Unregistered", gone=True)
    unknown = web_push.PushAnswer("unknown", None, gone=False)
    scripted = web_push.StandInTransport([refused, unknown])
    plain = web_push.StandInTransport()
    first, second, third = a_request(), a_request(endpoint=ELSEWHERE), a_request(ttl=60)

    answers = [scripted.send(request, begun) for request in (first, second, third)]

    assert answers == [refused, unknown, web_push.PushAnswer("accepted", None, gone=False)]
    assert scripted.sent == [first, second, third]
    assert plain.sent == []
    assert plain.send(first, begun) == web_push.PushAnswer("accepted", None, gone=False)
    assert plain.sent == [first]


def begun() -> None:
    """What a transport calls as its first act, for the tests in which nothing waits on it."""


def test_both_transports_fit_the_one_method_seam() -> None:
    def through(transport: web_push.PushTransport) -> web_push.PushAnswer:
        return transport.send(a_request(endpoint=ELSEWHERE), begun)

    assert through(web_push.StandInTransport()).outcome == "accepted"
    assert through(web_push.ApplePushTransport(transport=never())).outcome == "refused"


def test_each_transport_says_whether_it_reaches_apple_or_simulates() -> None:
    def named(transport: web_push.PushTransport) -> str:
        return transport.via

    assert named(web_push.StandInTransport()) == web_push.SIMULATED == "simulated"
    assert named(web_push.ApplePushTransport(transport=never())) == web_push.APPLE == "apple"


def never() -> httpx.MockTransport:
    """A stand-in for the network that fails the test if anything is asked of it."""

    def handle(request: httpx.Request) -> httpx.Response:
        pytest.fail(f"a request was made to {request.url.host}")

    return httpx.MockTransport(handle)


def answering(
    sent: list[httpx.Request], answer: Callable[[httpx.Request], httpx.Response]
) -> httpx.MockTransport:
    """A stand-in for the network that keeps each request and answers with ``answer``."""

    def handle(request: httpx.Request) -> httpx.Response:
        sent.append(request)
        return answer(request)

    return httpx.MockTransport(handle)


def test_an_accepted_endpoint_gets_exactly_one_post_with_the_headers_and_body() -> None:
    sent: list[httpx.Request] = []
    request = a_request()

    answer = web_push.ApplePushTransport(
        transport=answering(sent, lambda _: httpx.Response(201))
    ).send(request, begun)

    assert answer == web_push.PushAnswer("accepted", None, gone=False)
    assert len(sent) == 1
    assert sent[0].method == "POST"
    assert str(sent[0].url) == ENDPOINT
    assert sent[0].content == request.body
    for name, value in request.headers:
        assert sent[0].headers[name] == value
    assert sent[0].headers["Content-Length"] == str(len(request.body))
    assert "cookie" not in sent[0].headers


def test_a_refusal_from_the_service_is_read_and_not_asked_again() -> None:
    sent: list[httpx.Request] = []
    gone = httpx.Response(410, json={"reason": "Unregistered"})

    answer = web_push.ApplePushTransport(transport=answering(sent, lambda _: gone)).send(
        a_request(), begun
    )

    assert answer == web_push.PushAnswer("refused", "410 Unregistered", gone=True)
    assert len(sent) == 1


def test_a_redirect_is_a_refusal_and_is_not_followed() -> None:
    sent: list[httpx.Request] = []
    moved = httpx.Response(307, headers={"Location": "https://push.example.net/elsewhere"})

    answer = web_push.ApplePushTransport(transport=answering(sent, lambda _: moved)).send(
        a_request(), begun
    )

    assert answer == web_push.PushAnswer("refused", "307", gone=False)
    assert len(sent) == 1


def timed_out(request: httpx.Request) -> httpx.Response:
    """A service that never answers in time."""
    message = "synthetic timeout"
    raise httpx.ReadTimeout(message, request=request)


def unreachable(request: httpx.Request) -> httpx.Response:
    """A service that cannot be connected to."""
    message = "synthetic refusal to connect"
    raise httpx.ConnectError(message, request=request)


def cut_off(request: httpx.Request) -> httpx.Response:
    """A service whose answer breaks off."""
    message = "synthetic broken answer"
    raise httpx.RemoteProtocolError(message, request=request)


@pytest.mark.parametrize("failure", [timed_out, unreachable, cut_off])
def test_no_answer_is_unknown_and_is_asked_once(
    failure: Callable[[httpx.Request], httpx.Response],
) -> None:
    sent: list[httpx.Request] = []

    answer = web_push.ApplePushTransport(transport=answering(sent, failure)).send(
        a_request(), begun
    )

    assert answer == web_push.PushAnswer("unknown", None, gone=False)
    assert len(sent) == 1


@pytest.mark.parametrize(
    "endpoint",
    [
        ELSEWHERE,
        "https://web.push.apple.com.example.net/ElsewherePathSentinel7",
        "https://web.push.apple.com:8443/ElsewherePathSentinel7",
    ],
)
def test_an_endpoint_outside_apples_push_hosts_is_refused_with_no_request(endpoint: str) -> None:
    answer = web_push.ApplePushTransport(transport=never()).send(
        a_request(endpoint=endpoint), begun
    )

    assert answer == web_push.PushAnswer("refused", "not a push service address", gone=False)


def test_the_client_is_built_without_proxies_redirects_or_http2_and_closed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    built: list[dict[str, object]] = []
    clients: list[httpx.Client] = []

    class Recording(httpx.Client):
        """A client that takes exactly these five arguments and keeps what it was given."""

        def __init__(
            self,
            *,
            trust_env: bool,
            follow_redirects: bool,
            timeout: float,
            http2: bool,
            transport: httpx.BaseTransport | None,
        ) -> None:
            built.append(
                {
                    "trust_env": trust_env,
                    "follow_redirects": follow_redirects,
                    "timeout": timeout,
                    "http2": http2,
                    "transport": transport,
                }
            )
            clients.append(self)
            super().__init__(
                trust_env=trust_env,
                follow_redirects=follow_redirects,
                timeout=timeout,
                http2=http2,
                transport=transport,
            )

    monkeypatch.setattr(httpx, "Client", Recording)
    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:9")
    sent: list[httpx.Request] = []
    stand_in = answering(sent, lambda _: httpx.Response(201))

    transport = web_push.ApplePushTransport(transport=stand_in)
    assert built == []
    transport.send(a_request(), begun)
    transport.send(a_request(), begun)

    expected = {
        "trust_env": False,
        "follow_redirects": False,
        "timeout": 10.0,
        "http2": False,
        "transport": stand_in,
    }
    assert built == [expected, expected]
    assert len(sent) == 2
    assert all(client.is_closed for client in clients)


def test_the_transport_for_real_use_is_built_with_nothing_handed_in(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """With no stand-in the client gets no transport of anyone's choosing; the endpoint here
    is one the transport refuses, so nothing is built and nothing is sent."""
    built: list[dict[str, Any]] = []
    monkeypatch.setattr(httpx, "Client", lambda **arguments: built.append(arguments))

    answer = web_push.ApplePushTransport().send(a_request(endpoint=ELSEWHERE), begun)

    assert answer.outcome == "refused"
    assert built == []


def test_no_answer_or_refusal_repeats_the_endpoint_a_key_or_the_token() -> None:
    request = a_request()
    authorization = dict(request.headers)["Authorization"]
    token, public = parameters(authorization)
    echo = json.dumps({"reason": f"{ENDPOINT} {authorization}"}).encode()
    answers = [
        web_push.ApplePushTransport(transport=never()).send(a_request(endpoint=ELSEWHERE), begun),
        web_push.ApplePushTransport(
            transport=answering([], lambda _: httpx.Response(403, content=echo))
        ).send(request, begun),
        web_push.ApplePushTransport(transport=answering([], timed_out)).send(request, begun),
        web_push.answer_from(410, b""),
    ]
    refusals: list[str] = []
    for attempt in (
        lambda: a_request(ttl=-1),
        lambda: a_request(endpoint="http://web.push.apple.com/QEndpointPathSentinel9"),
        lambda: a_request(ua_public=unpadded(RFC8291_UA_PUBLIC)[:64]),
        lambda: a_request(auth_secret=b"SecretSentinel"),
        lambda: a_request(subject="SubjectSentinel"),
        lambda: web_push.reminder_message("http://example.net/NavigateSentinel", badge=True),
        lambda: web_push.check_in_address("http://example.net/OriginSentinel"),
    ):
        with pytest.raises(ValueError, match=r".") as refusal:
            attempt()
        refusals.append(str(refusal.value))

    texts = [repr(answer) for answer in answers] + refusals
    assert len(refusals) == 7
    for text in texts:
        assert "Sentinel" not in text
        assert token not in text
        assert token.split(".")[2] not in text
        assert public not in text
        assert RFC8291_UA_PUBLIC not in text
        assert RFC8291_UA_PUBLIC[:60] not in text
        assert unpadded(RFC8291_UA_PUBLIC).hex()[:40] not in text
        assert "PRIVATE" not in text


def test_a_forgotten_sender_token_is_made_again_at_the_next_message() -> None:
    """Forgetting drops the kept token, so the next message is signed afresh even though the
    key, the audience and the subject are the same and no time has passed."""
    tokens = web_push.SenderTokens()
    first = tokens.authorization(SIGNING_KEY, audience=AUDIENCE, subject=SUBJECT, now=NOW)
    assert tokens.authorization(SIGNING_KEY, audience=AUDIENCE, subject=SUBJECT, now=NOW) == first

    tokens.forget()
    second = tokens.authorization(SIGNING_KEY, audience=AUDIENCE, subject=SUBJECT, now=NOW)

    assert second != first
    assert web_push.verified_token(second) == web_push.verified_token(first)
    assert tokens.authorization(SIGNING_KEY, audience=AUDIENCE, subject=SUBJECT, now=NOW) == second
    web_push.SenderTokens().forget()


def test_a_message_taking_the_token_while_it_is_forgotten_gets_a_whole_one() -> None:
    """Apple refuses one message while another is taking the kept token. The second goes out
    with the token it was taking, never an empty one, and the next is signed afresh."""
    tokens = web_push.SenderTokens()
    first = tokens.authorization(SIGNING_KEY, audience=AUDIENCE, subject=SUBJECT, now=NOW)

    class ForgottenMeanwhile(int):
        """A time whose reading is when the other message's refusal arrives."""

        def __sub__(self, other: int) -> int:
            tokens.forget()
            return int(self) - other

    during = tokens.authorization(
        SIGNING_KEY, audience=AUDIENCE, subject=SUBJECT, now=ForgottenMeanwhile(NOW + 1)
    )
    after = tokens.authorization(SIGNING_KEY, audience=AUDIENCE, subject=SUBJECT, now=NOW + 1)

    assert during == first
    assert after != first
    assert web_push.verified_token(after) is not None


@pytest.mark.parametrize(
    ("status", "kept"),
    [(201, True), (400, True), (401, True), (403, False), (404, True), (410, True), (429, True)],
)
def test_apple_refusing_with_403_drops_the_sender_token_and_no_other_answer_does(
    status: int, kept: bool
) -> None:
    """A 403 says the token was not accepted, so the transport that was given the tokens
    forgets the kept one. The answer itself is read as any other refusal."""
    tokens = web_push.SenderTokens()
    first = tokens.authorization(SIGNING_KEY, audience=AUDIENCE, subject=SUBJECT, now=NOW)
    sent: list[httpx.Request] = []
    transport = web_push.ApplePushTransport(
        transport=answering(sent, lambda _: httpx.Response(status, json={"reason": "BadJwtToken"})),
        tokens=tokens,
    )

    answer = transport.send(a_request(), begun)

    assert answer == web_push.answer_from(status, b'{"reason":"BadJwtToken"}')
    assert len(sent) == 1
    again = tokens.authorization(SIGNING_KEY, audience=AUDIENCE, subject=SUBJECT, now=NOW)
    assert (again == first) is kept


def test_a_403_with_no_tokens_given_and_a_message_never_sent_drop_nothing() -> None:
    """A transport made without the tokens answers a 403 as it answers any refusal, and a
    message refused for its address, or one whose answer never came, leaves the token kept."""
    tokens = web_push.SenderTokens()
    first = tokens.authorization(SIGNING_KEY, audience=AUDIENCE, subject=SUBJECT, now=NOW)

    plain = web_push.ApplePushTransport(transport=answering([], lambda _: httpx.Response(403)))
    assert plain.send(a_request(), begun) == web_push.PushAnswer("refused", "403", gone=False)
    elsewhere = web_push.ApplePushTransport(transport=never(), tokens=tokens)
    assert elsewhere.send(a_request(endpoint=ELSEWHERE), begun).outcome == "refused"
    unknown = web_push.ApplePushTransport(transport=answering([], unreachable), tokens=tokens)
    assert unknown.send(a_request(), begun).outcome == "unknown"
    assert tokens.authorization(SIGNING_KEY, audience=AUDIENCE, subject=SUBJECT, now=NOW) == first


@pytest.mark.parametrize("which", ["stand-in", "apple", "apple, refused address"])
def test_a_transport_says_it_has_begun_before_anything_else(which: str) -> None:
    """Once, and before the request is kept, looked at or taken to the network: what waits
    on it is let go before any exchange starts."""
    order: list[str] = []
    stand_in = web_push.StandInTransport()
    transport: web_push.PushTransport = stand_in
    request = a_request(endpoint=ELSEWHERE if which == "apple, refused address" else ENDPOINT)
    if which != "stand-in":

        def accepts(_: httpx.Request) -> httpx.Response:
            order.append("network")
            return httpx.Response(201)

        transport = web_push.ApplePushTransport(transport=answering([], accepts))

    def says() -> None:
        assert stand_in.sent == []
        order.append("begun")

    transport.send(request, says)

    assert order == (["begun", "network"] if which == "apple" else ["begun"])


def test_an_error_from_what_the_transport_calls_first_reaches_no_network() -> None:
    def fails() -> None:
        raise RuntimeError

    with pytest.raises(RuntimeError):
        web_push.ApplePushTransport(transport=never()).send(a_request(), fails)
