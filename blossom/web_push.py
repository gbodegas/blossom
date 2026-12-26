# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Gerardo Bodegas Martinez
"""A check-in reminder as a Web Push message, from its words to the push service's answer.

A reminder reaches her device through the push service her browser registered
with. Three published documents say how, and this module follows each one:

- RFC 8030 is the request: one POST to the address the device gave, with how
  long the service may hold the message (``TTL``) and how soon it matters
  (``Urgency``). Its optional ``Topic`` is left out: Apple's service refuses
  some that keep to the published rule.
- RFC 8291 is the body: encrypted for the device with the key and the secret
  it gave when it enrolled, so the push service carries words it cannot read.
- RFC 8292 is the sender: a short signed token that tells the push service
  which server is asking, by a signing key made once and kept.

The message itself is the declarative form: a small JSON document the browser
shows as a notification without running any script of the page, with the
address to open when it is pressed.

Everything here is a function of what it is given, but for the one thing
``SenderTokens`` keeps: the last token it made. Nothing reads a setting, a
database, or the clock, and nothing logs. The one place that can reach off this
machine is ``ApplePushTransport.send``, behind a seam of one method, so the
rest of the application and every test can hand over ``StandInTransport``
and send nothing. An answer is one of three things and never "delivered":
the service accepted the message, it refused it and said why, or no answer
came and what happened is not known.
"""

import base64
import json
import re
import secrets
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from typing import Final, Literal, Protocol

import httpx
from cryptography.exceptions import InvalidSignature, UnsupportedAlgorithm
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import (
    decode_dss_signature,
    encode_dss_signature,
)
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

TITLE: Final = "Time for your check-in"
"""The notification's title: the words of the check-in card on her week."""
BODY: Final = "Check your homework list."
"""The notification's one line. It names no homework, so nothing of hers is in a message."""
CHECK_IN_PATH: Final = "/student/check-in"
"""Where a pressed reminder opens: the check-in's own page, today's list."""
DECLARATIVE_MARK: Final = 8030
"""The value of ``web_push`` that marks a message as declarative, after the RFC's number."""

RECORD_SIZE: Final = 4096
"""The record size written in the body's header: the largest body a push service must take."""
HEADER_OCTETS: Final = 86
"""A body's header: 16 of salt, 4 of record size, 1 of key length, 65 of sender key."""
POINT_OCTETS: Final = 65
"""A P-256 public key as an uncompressed point: the mark 0x04, then x and y."""
SECRET_OCTETS: Final = 16
"""The length of the secret a device gives when it enrolls, and of a message's salt."""
TAG_OCTETS: Final = 16
"""What AES-128-GCM adds to a record."""
LARGEST_PLAINTEXT: Final = RECORD_SIZE - HEADER_OCTETS - TAG_OCTETS - 1
"""3993 octets: the record size less the header, the tag, and the one delimiter octet."""
DELIMITER: Final = b"\x02"
"""The octet that ends the plaintext of a last record. No padding follows it."""

TOKEN_SECONDS: Final = 12 * 60 * 60
"""How long a sender token is good for. A push service takes at most 24 hours."""
REUSE_SECONDS: Final = 11 * 60 * 60
"""How long one sender token is handed out again. Apple asks that a token not be refreshed
more than once an hour, and one handed out always has an hour left."""
TOKEN_HEADER: Final = b'{"typ":"JWT","alg":"ES256"}'
"""The first part of every sender token, as RFC 8292's example writes it."""
LONGEST_HEADER_VALUE: Final = 4096
"""An Authorization value longer than this is not read."""
LONGEST_ADDRESS: Final = 1024
"""An address longer than this is not read. A push endpoint is a few hundred characters."""
LONGEST_SUBJECT: Final = 200
"""The longest contact address a token carries."""
LONGEST_ANSWER: Final = 65536
"""A refusal's body longer than this is not searched for a reason."""
LONGEST_REASON: Final = 80
"""The most a refusal's reason holds."""
TOKEN_REFUSED: Final = 403
"""The status a push service answers with when it does not accept the sender token."""

HTTPS: Final = "https://"
"""How every address this module accepts starts, in lowercase."""
APPLE_PUSH_HOST: Final = "web.push.apple.com"
"""The host Safari's push endpoints are on."""
APPLE_PUSH_SUFFIX: Final = ".push.apple.com"
"""What the name of any other Apple push host ends in."""
SIMULATED: Final = "simulated"
"""What the stand-in transport calls itself: nothing it is handed leaves this machine."""
APPLE: Final = "apple"
"""What the transport that reaches Apple's push service calls itself."""
NOT_A_PUSH_ADDRESS: Final = "not a push service address"
"""The reason given when a message is not sent because of where it would go."""

_HOST_LABEL: Final = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?")
_PORT: Final = re.compile(r"[1-9][0-9]{0,4}")
_ADDRESS_CHARACTERS: Final = re.compile(r"[A-Za-z0-9._~:/?#\[\]@!$&'()*+,;=%-]*")
_URL_SAFE: Final = re.compile(r"[A-Za-z0-9_-]*")
_REASON_WORD: Final = re.compile(r"[A-Za-z][A-Za-z0-9]{0,39}")


def _https_address(text: str) -> tuple[str, str] | None:
    """An https address as its origin and what follows the origin, or ``None``.

    Read by hand and strictly: the scheme in lowercase, a host name of
    letters, digits, hyphens and dots, an optional port, then nothing, or a
    path, a query, or a fragment made of the characters an address is written
    in. A user name, a space, a backslash, a bracketed address, or a character
    outside ASCII makes the whole text unreadable. The origin comes back in
    lowercase, without the port when it is 443, as RFC 6454 writes one.
    """
    if len(text) > LONGEST_ADDRESS or not text.startswith(HTTPS):
        return None
    cut = len(text)
    for mark in "/?#":
        found = text.find(mark, len(HTTPS))
        if found != -1:
            cut = min(cut, found)
    authority, rest = text[len(HTTPS) : cut], text[cut:]
    if _ADDRESS_CHARACTERS.fullmatch(rest) is None:
        return None
    host, colon, port = authority.partition(":")
    if not all(_HOST_LABEL.fullmatch(label) for label in host.split(".")):
        return None
    if colon and (_PORT.fullmatch(port) is None or int(port) > 65535):
        return None
    origin = f"{HTTPS}{host.lower()}"
    return (origin if port in ("", "443") else f"{origin}:{port}"), rest


def check_in_address(origin: str) -> str:
    """The address a reminder opens, for the https origin Blossom is reached at.

    ``origin`` is a scheme, a host, and an optional port, with nothing after;
    anything else raises ``ValueError``.
    """
    read = _https_address(origin)
    if read is None or read[1]:
        msg = "The check-in address needs an https origin with nothing after it."
        raise ValueError(msg)
    return f"{origin}{CHECK_IN_PATH}"


def reminder_message(navigate: str, *, badge: bool) -> bytes:
    """The reminder as declarative Web Push JSON, compact, in UTF-8.

    ``navigate`` is the absolute https address the notification opens;
    anything else raises ``ValueError``. With ``badge`` the message also asks
    for a badge of 1 on the app's icon, beside the notification and not inside
    it, which is where WebKit reads it; a test message leaves it out.
    """
    if _https_address(navigate) is None:
        msg = "A reminder opens an absolute https address."
        raise ValueError(msg)
    message: dict[str, object] = {
        "web_push": DECLARATIVE_MARK,
        "notification": {"title": TITLE, "body": BODY, "navigate": navigate},
    }
    if badge:
        message["app_badge"] = "1"
    return json.dumps(message, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def _device_key(ua_public: bytes) -> ec.EllipticCurvePublicKey:
    """The device's public key from its 65-octet point, refused if it is anything else."""
    msg = "The device's key is not a 65-octet uncompressed P-256 point on the curve."
    if len(ua_public) != POINT_OCTETS or ua_public[0] != 0x04:
        raise ValueError(msg)
    try:
        return ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), ua_public)
    except ValueError:
        # Raised again with these words alone: the library's own message is
        # not carried along, so nothing of the key can ride on it.
        raise ValueError(msg) from None


def _point(key: ec.EllipticCurvePublicKey) -> bytes:
    """A public key as its 65-octet uncompressed point."""
    return key.public_bytes(
        serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint
    )


def encrypted(
    plaintext: bytes,
    *,
    ua_public: bytes,
    auth_secret: bytes,
    sender_key: ec.EllipticCurvePrivateKey | None = None,
    salt: bytes | None = None,
) -> bytes:
    """A message encrypted for one device as RFC 8291 says: the ``aes128gcm`` body.

    The body is an 86-octet header, the salt, the record size 4096, and the
    sender's public key, then one record: the plaintext, the delimiter 0x02,
    no padding, under AES-128-GCM. ``ua_public`` and ``auth_secret`` are the
    key and the secret the device gave when it enrolled.

    Every message gets a sender key and a salt of its own, drawn here. The two
    arguments that set them exist so a test can reproduce the RFC's example,
    and nothing else passes them: a sender key or a salt used twice would
    encrypt two messages under one key and nonce.

    Raises ``ValueError``, in words that hold none of the values, for a
    device key that is not a 65-octet uncompressed P-256 point on the curve, a
    secret that is not 16 octets, or a plaintext over 3993 octets.
    """
    receiver = _device_key(ua_public)
    if len(auth_secret) != SECRET_OCTETS:
        msg = "The device's secret is not 16 octets."
        raise ValueError(msg)
    if len(plaintext) > LARGEST_PLAINTEXT:
        msg = "The message is too long for one push record."
        raise ValueError(msg)
    if salt is None:
        salt = secrets.token_bytes(SECRET_OCTETS)
    elif len(salt) != SECRET_OCTETS:
        msg = "The salt is not 16 octets."
        raise ValueError(msg)
    if sender_key is None:
        sender_key = ec.generate_private_key(ec.SECP256R1())
    elif not isinstance(sender_key.curve, ec.SECP256R1):
        msg = "The sender key is not a P-256 key."
        raise ValueError(msg)
    as_public = _point(sender_key.public_key())
    shared = sender_key.exchange(ec.ECDH(), receiver)
    # RFC 8291, section 3.4: the shared secret and the device's secret make the
    # keying material; RFC 8188's two derivations make the key and the nonce.
    key_info = b"WebPush: info\x00" + ua_public + as_public
    keying = HKDF(hashes.SHA256(), 32, auth_secret, key_info).derive(shared)
    content_key = HKDF(hashes.SHA256(), 16, salt, b"Content-Encoding: aes128gcm\x00").derive(keying)
    nonce = HKDF(hashes.SHA256(), 12, salt, b"Content-Encoding: nonce\x00").derive(keying)
    header = salt + RECORD_SIZE.to_bytes(4, "big") + bytes([POINT_OCTETS]) + as_public
    return header + AESGCM(content_key).encrypt(nonce, plaintext + DELIMITER, None)


def _unpadded(data: bytes) -> str:
    """Octets as base64url text without padding."""
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _octets(text: str) -> bytes | None:
    """The octets a base64url text without padding stands for, or ``None``.

    Only the one way of writing them is read: a character outside the
    alphabet, padding, or spare bits set in the last character gives ``None``,
    so two texts never stand for the same octets.
    """
    if _URL_SAFE.fullmatch(text) is None or len(text) % 4 == 1:
        return None
    data = base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))
    return data if _unpadded(data) == text else None


def device_keys(p256dh: str, auth: str) -> tuple[bytes, bytes]:
    """A device's key and secret, from the base64url text a browser's subscription gives.

    Raises ``ValueError``, in words that hold neither value, unless each is
    base64url text without padding, the key a 65-octet uncompressed P-256
    point on the curve, and the secret 16 octets.
    """
    point, secret = _octets(p256dh), _octets(auth)
    if point is None or secret is None:
        msg = "The device's key or secret is not base64url text without padding."
        raise ValueError(msg)
    _device_key(point)
    if len(secret) != SECRET_OCTETS:
        msg = "The device's secret is not 16 octets."
        raise ValueError(msg)
    return point, secret


def vapid_keypair() -> ec.EllipticCurvePrivateKey:
    """A fresh P-256 signing key: the identity this server shows a push service."""
    return ec.generate_private_key(ec.SECP256R1())


def key_text(key: ec.EllipticCurvePrivateKey) -> str:
    """A signing key as text for a database column: PKCS8 PEM, not encrypted.

    The text is the private key. It belongs in the household's own database
    and nowhere else: never in a log, a page, or an error.
    """
    return key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ).decode("ascii")


def key_from_text(text: str) -> ec.EllipticCurvePrivateKey:
    """The signing key ``key_text`` wrote. Text that holds no P-256 private key raises
    ``ValueError`` in words that repeat none of it."""
    msg = "The stored text is not a P-256 signing key."
    try:
        key = serialization.load_pem_private_key(text.encode("ascii"), password=None)
    except (ValueError, TypeError, UnsupportedAlgorithm):
        # Raised again with these words alone, so the text is not carried
        # along. A UnicodeEncodeError is a ValueError and is caught here too.
        raise ValueError(msg) from None
    if not isinstance(key, ec.EllipticCurvePrivateKey) or not isinstance(key.curve, ec.SECP256R1):
        raise ValueError(msg)
    return key


def public_key_text(key: ec.EllipticCurvePrivateKey) -> str:
    """A signing key's public half as base64url without padding: the uncompressed point.

    The same text is the ``k`` of the Authorization header and the
    ``applicationServerKey`` a page subscribes with.
    """
    return _unpadded(_point(key.public_key()))


def vapid_authorization(
    key: ec.EllipticCurvePrivateKey, *, audience: str, subject: str, expires: int
) -> str:
    """The Authorization header value RFC 8292 defines: ``vapid t=<token>, k=<public key>``.

    The token is a JWT signed with ES256: the claims ``aud``, the push
    service's https origin; ``exp``, the second it stops counting; and
    ``sub``, a ``mailto:`` or ``https:`` address the service can write to.
    Its signature is the two numbers r and s, 32 octets each. Any other
    audience or subject, or an expiry that is not a positive second, raises
    ``ValueError``.
    """
    read = _https_address(audience)
    if read is None or read[1] or read[0] != audience:
        msg = "A token's audience is an https origin with nothing after it."
        raise ValueError(msg)
    if not a_contact(subject):
        msg = "A token's subject is a mailto: or https: address."
        raise ValueError(msg)
    if expires <= 0:
        msg = "A token's expiry is a positive second."
        raise ValueError(msg)
    claims = json.dumps({"aud": audience, "exp": expires, "sub": subject}, separators=(",", ":"))
    signed = f"{_unpadded(TOKEN_HEADER)}.{_unpadded(claims.encode('ascii'))}"
    r, s = decode_dss_signature(key.sign(signed.encode("ascii"), ec.ECDSA(hashes.SHA256())))
    signature = r.to_bytes(32, "big") + s.to_bytes(32, "big")
    return f"vapid t={signed}.{_unpadded(signature)}, k={public_key_text(key)}"


class SenderTokens:
    """The last sender token made, handed out again while it serves.

    A push service asks that a token not be refreshed for every message. The
    same one is given while the signing key, the audience and the subject are
    the ones it was made for and less than ``REUSE_SECONDS`` have passed since;
    otherwise, or when the clock reads earlier than it did then, a new one is
    made and kept in its place. It is kept in memory alone, so a restart makes
    a new one. Callers take turns: nothing here guards two at once.
    """

    def __init__(self) -> None:
        """Start with no token made."""
        self._made_for: tuple[str, str, str] | None = None
        self._made_at = 0
        self._value = ""

    def authorization(
        self, key: ec.EllipticCurvePrivateKey, *, audience: str, subject: str, now: int
    ) -> str:
        """The Authorization header value for a message sent at ``now``, in seconds. Raises
        what ``vapid_authorization`` raises, and then the last token stays as it was."""
        wanted = (public_key_text(key), audience, subject)
        if self._made_for == wanted and 0 <= now - self._made_at < REUSE_SECONDS:
            return self._value
        value = vapid_authorization(
            key, audience=audience, subject=subject, expires=now + TOKEN_SECONDS
        )
        self._made_for, self._made_at, self._value = wanted, now, value
        return value

    def forget(self) -> None:
        """Drop the token kept, if there is one, so the next message is signed afresh. For a
        push service that answered that it does not accept the token. The value itself stays,
        so a message already taking it is never handed an empty one."""
        self._made_for = None


def a_contact(subject: str) -> bool:
    """Whether ``subject`` is a contact a sender token can carry: a ``mailto:`` or ``https:``
    address of at most ``LONGEST_SUBJECT`` characters, with something after the scheme,
    written in the characters an address is written in. The one rule for a contact: the
    settings refuse at the start what a token would be refused for when it is signed."""
    return (
        len(subject) <= LONGEST_SUBJECT
        and any(
            subject.startswith(scheme) and len(subject) > len(scheme)
            for scheme in ("mailto:", "https:")
        )
        and _ADDRESS_CHARACTERS.fullmatch(subject) is not None
    )


def verified_token(header_value: str) -> dict[str, object] | None:
    """The claims of a ``vapid`` Authorization value whose signature holds, or ``None``.

    The value is read as RFC 8292 writes it: the scheme, then ``t`` and ``k``
    once each, separated by a comma. The token's signature is checked against
    the key the value itself carries, which is what a push service does first;
    whether that key is the one a subscription was made with is the
    service's to compare. ``None`` is the answer for any other shape, another
    algorithm, a key that is not a P-256 point, a signature that does not
    hold, or claims that are not a JSON object.
    """
    if len(header_value) > LONGEST_HEADER_VALUE:
        return None
    scheme, _, rest = header_value.partition(" ")
    if scheme != "vapid":
        return None
    found: dict[str, str] = {}
    for part in rest.split(","):
        name, equals, value = part.strip().partition("=")
        if not equals or name in found:
            return None
        found[name] = value
    if "t" not in found or "k" not in found:
        return None
    parts = found["t"].split(".")
    point = _octets(found["k"])
    if len(parts) != 3 or point is None:
        return None
    header, claims, signature = (_octets(part) for part in parts)
    if header is None or claims is None or signature is None or len(signature) != 64:
        return None
    try:
        key = _device_key(point)
        named = json.loads(header)
        if not isinstance(named, dict) or named.get("alg") != "ES256":
            return None
        key.verify(
            encode_dss_signature(
                int.from_bytes(signature[:32], "big"), int.from_bytes(signature[32:], "big")
            ),
            f"{parts[0]}.{parts[1]}".encode("ascii"),
            ec.ECDSA(hashes.SHA256()),
        )
        read = json.loads(claims)
    except (ValueError, RecursionError, InvalidSignature):
        return None
    return read if isinstance(read, dict) else None


@dataclass(frozen=True)
class PushRequest:
    """One message ready to hand to a push service: where, with which headers, and the body.

    The endpoint is the device's own secret address, and the headers hold the
    sender token, so none of the three is shown when a request is printed.
    """

    endpoint: str = field(repr=False)
    headers: tuple[tuple[str, str], ...] = field(repr=False)
    body: bytes = field(repr=False)


def push_request(
    *,
    endpoint: str,
    ua_public: bytes,
    auth_secret: bytes,
    message: bytes,
    key: ec.EllipticCurvePrivateKey,
    subject: str,
    ttl: int,
    tokens: SenderTokens,
    now: int,
) -> PushRequest:
    """The request that carries ``message`` to one device.

    The body is ``message`` encrypted for the device. The headers say the body
    is ``aes128gcm``, how many seconds the service may hold it (``ttl``, zero
    or more), that its urgency is normal, and who is sending: the token
    ``tokens`` gives for the endpoint's origin, signed by ``key``, at ``now``,
    a time in seconds handed in.

    Raises ``ValueError``, in words that hold none of the values, for an
    endpoint that is not an https address with a path, a TTL below zero, or
    anything ``encrypted`` and ``vapid_authorization`` refuse.
    """
    read = _https_address(endpoint)
    if read is None or not _a_path(read[1]):
        msg = "The endpoint is not an https address with a path."
        raise ValueError(msg)
    if ttl < 0:
        msg = "A TTL is zero or more seconds."
        raise ValueError(msg)
    body = encrypted(message, ua_public=ua_public, auth_secret=auth_secret)
    authorization = tokens.authorization(key, audience=read[0], subject=subject, now=now)
    return PushRequest(
        endpoint=endpoint,
        headers=(
            ("Content-Encoding", "aes128gcm"),
            ("Content-Type", "application/octet-stream"),
            ("TTL", str(ttl)),
            ("Urgency", "normal"),
            ("Authorization", authorization),
        ),
        body=body,
    )


def held_for(request: PushRequest, seconds: int) -> PushRequest:
    """``request`` with its one ``TTL`` header saying ``seconds``, and nothing else changed.

    Raises ``ValueError``, in words that hold none of the request's values, for seconds
    below zero and for a request that does not carry exactly one ``TTL`` header.
    """
    if seconds < 0:
        msg = "A TTL is zero or more seconds."
        raise ValueError(msg)
    if [name for name, _ in request.headers].count("TTL") != 1:
        msg = "A request is held with exactly one TTL header."
        raise ValueError(msg)
    headers = tuple(
        (name, str(seconds) if name == "TTL" else value) for name, value in request.headers
    )
    return PushRequest(endpoint=request.endpoint, headers=headers, body=request.body)


def _a_path(rest: str) -> bool:
    """Whether what follows an origin is a path of more than the one slash, with no
    fragment. A push endpoint names its subscription there."""
    return rest.startswith("/") and len(rest) > 1 and "#" not in rest


def apple_push_endpoint(endpoint: str) -> bool:
    """Whether ``endpoint`` is an address on Apple's push service, the only place a real
    message may go.

    True only for an https address with no user name, on the default port
    (none written, or 443), whose host is ``web.push.apple.com`` or a name
    ending ``.push.apple.com``, with a path. The host is compared whole and in
    lowercase, so a name that merely contains Apple's, an address by number,
    or a name with a dot after it is refused.
    """
    read = _https_address(endpoint)
    if read is None or not _a_path(read[1]):
        return False
    host = read[0][len(HTTPS) :]
    return host == APPLE_PUSH_HOST or host.endswith(APPLE_PUSH_SUFFIX)


@dataclass(frozen=True)
class PushAnswer:
    """What came of handing one message to a push service.

    ``accepted`` means the service took the message, never that the device
    showed it. ``refused`` carries the service's status code and, when its
    body names one, its one-word reason. ``unknown`` means no answer came, so
    the message may or may not arrive. ``gone`` marks a refusal that says the
    subscription itself has ended.
    """

    outcome: Literal["accepted", "refused", "unknown"]
    reason: str | None
    gone: bool


def answer_from(status: int, body: bytes) -> PushAnswer:
    """A push service's response as an answer: 201 is accepted, any other status refused.

    A refusal's reason is the status code, followed by the service's own word
    when the body is JSON of the form ``{"reason": "..."}`` and the word is
    one run of up to 40 letters and digits starting with a letter, such as
    ``Unregistered``. Anything else in the body is left out whole, not cleaned
    up, so a reason is at most 80 printable ASCII characters and can never
    repeat an address, a key, or a token. A 404 or a 410 means the subscription
    is gone.
    """
    if status == 201:
        return PushAnswer("accepted", None, gone=False)
    word = _reason_word(body)
    reason = f"{status}" if word is None else f"{status} {word}"
    return PushAnswer("refused", reason[:LONGEST_REASON], gone=status in (404, 410))


def _reason_word(body: bytes) -> str | None:
    """The one-word reason a refusal's JSON body gives, or ``None``."""
    if len(body) > LONGEST_ANSWER:
        return None
    try:
        read = json.loads(body)
    except (ValueError, RecursionError):
        return None
    word = read.get("reason") if isinstance(read, dict) else None
    if isinstance(word, str) and _REASON_WORD.fullmatch(word) is not None:
        return word
    return None


class PushTransport(Protocol):
    """The seam between deciding to send a message and anything that can send one."""

    @property
    def via(self) -> str:
        """``apple`` for a transport that reaches Apple, ``simulated`` for one that sends
        nothing: kept with each send, so an answer is never read as the other's."""

    def send(self, request: PushRequest, begun: Callable[[], None]) -> PushAnswer:
        """Hand one request over, once, and say what came of it. Calling ``begun`` is the
        first thing it does, before any network work: from then on the send counts as
        under way, and what held it back until then is let go."""


class StandInTransport:
    """A transport that sends nothing.

    It keeps each request it was asked to send in ``sent``, in order, and
    answers from the script it was made with, one answer per request; when the
    script runs out, or with none, every answer is accepted.
    """

    via: str = SIMULATED

    def __init__(self, script: Iterable[PushAnswer] = ()) -> None:
        """Start with nothing sent and the answers to give, in order."""
        self.sent: list[PushRequest] = []
        self._script = list(script)

    def send(self, request: PushRequest, begun: Callable[[], None]) -> PushAnswer:
        """Keep the request and give the next scripted answer."""
        begun()
        self.sent.append(request)
        if self._script:
            return self._script.pop(0)
        return PushAnswer("accepted", None, gone=False)


class ApplePushTransport:
    """The transport that hands a message to Apple's push service: one POST, never repeated.

    An endpoint ``apple_push_endpoint`` does not accept is refused before any
    connection is made. The client is made for the one request and closed
    after it; it reads no proxy from the environment, follows no redirect,
    and gives each step of the exchange ten seconds. A timeout, a broken
    connection, or any other failure to get a response is the unknown answer:
    the message may have arrived, so it is not sent again. A response with
    status 403 says the sender token was not accepted: when the transport was
    given the tokens its messages are signed from, it has them forget the one
    kept, so the next message carries a fresh one.
    """

    via: str = APPLE

    def __init__(
        self,
        *,
        transport: httpx.BaseTransport | None = None,
        tokens: SenderTokens | None = None,
    ) -> None:
        """``transport`` replaces the network under the client; the tests hand one in, and
        the application hands in nothing. ``tokens`` are the sender tokens to have forget
        theirs on a 403; with none given, a 403 is answered like any other refusal."""
        self._transport = transport
        self._tokens = tokens

    def send(self, request: PushRequest, begun: Callable[[], None]) -> PushAnswer:
        """Send one request to Apple's push service and read its answer."""
        begun()
        if not apple_push_endpoint(request.endpoint):
            return PushAnswer("refused", NOT_A_PUSH_ADDRESS, gone=False)
        try:
            with httpx.Client(
                trust_env=False,
                follow_redirects=False,
                timeout=10.0,
                http2=False,
                transport=self._transport,
            ) as client:
                response = client.post(
                    request.endpoint, headers=list(request.headers), content=request.body
                )
        except (httpx.HTTPError, httpx.InvalidURL, httpx.StreamError):
            return PushAnswer("unknown", None, gone=False)
        if response.status_code == TOKEN_REFUSED and self._tokens is not None:
            self._tokens.forget()
        return answer_from(response.status_code, response.content)
