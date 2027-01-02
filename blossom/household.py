# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Gerardo Bodegas Martinez
"""Who is at the keyboard: a sign-in for a household whose pages are reached from three devices.

Her computer, her tablet, and a parent's computer all open Blossom over the
home network, so the pages cannot stay open to whoever reaches the server.
Two passphrases, one hers and one a parent's, name the two people the system
serves. Typing hers opens her week; typing a parent's opens both pages. There
are no accounts and no names: the passphrase is the whole identity, which is
as much as a family of three needs and as little as can be kept.

A sign-in is remembered in a cookie the server signs with a secret kept beside
the household's database, so a restart keeps everyone signed in and a cookie
made up elsewhere is refused. The signature is a keyed hash from the standard
library; nothing here needs a library, a token service, or the internet. The
cookie is not marked secure, because the home network carries plain HTTP; the
guide says never to expose the server beyond it.

Each person's cookies are signed with a key drawn from that secret and their
own passphrase, so changing a passphrase in ``.env`` and restarting signs
that person's devices out and leaves the other's alone, and deleting the
secret file signs everyone out. "Sign out" forgets this device only; a copy
of its cookie taken before then works until the passphrase changes or the
sign-in ends. Wrong passphrases from one device are counted, and after ten
the sign-in answers with a wait rather than keep guessing open.

A parent's sign-in ends a month after it was made. Hers ends when a month
goes by without the device being used: beside her sign-in cookie, which is
set at the sign-in and never again, her device holds a second cookie that
says when it was last used, signed for that one sign-in and worth nothing
without it. An answer still on its way when she signs out, or when someone
else signs in on the device, can therefore put back the time of her last use
and never her sign-in. Nothing about a sign-in is stored on the server, so a
copy of her cookies that is used at least once a month works until her
passphrase changes, or until 400 days after the sign-in, when the sign-in
ends however it was used.

With neither passphrase set the gate stands open, which is the right shape
for the tests, the sample, and a machine only the family touches.
"""

import hmac
import ipaddress
import os
import re
import secrets
import threading
import time
from collections.abc import Awaitable, Callable, Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Final, NamedTuple
from urllib.parse import quote, urlsplit

from fastapi import Request, Response
from fastapi.responses import JSONResponse, PlainTextResponse, RedirectResponse
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.types import ASGIApp

from blossom.principals import Principal
from blossom.routes.navigation import asked_address
from blossom.settings import HOUSEHOLD_COOKIE, Settings
from blossom.settings import TRIAL_COOKIE as TRIAL_COOKIE
from blossom.stores.paths import SECRET_NAME, refuse_unsafe_path
from blossom.templating import page_templates

COOKIE: Final = HOUSEHOLD_COOKIE
"""The household's sign-in cookie. A check-in trial copy reads ``TRIAL_COOKIE`` in its
place; ``Settings.sign_in_cookie`` names the one in use."""
SIGN_INS_END_ATTRIBUTE: Final = "check_in_sign_ins_end_before"
"""Where the application keeps, wherever the check-in's store is open, the reader of the
time before which her sign-ins have ended. The gate reads it only while the check-in trial
is on."""
SESSION_SECONDS: Final = 30 * 24 * 60 * 60
"""A month: how long a parent's sign-in lasts from the day it was made, and how long hers
lasts from the last time her device was used. Then the sign-in asks again."""
STUDENT_COOKIE_SECONDS: Final = 400 * 24 * 60 * 60
"""How long her browser is asked to keep her sign-in cookie: 400 days, the longest a browser
keeps one. Her sign-in ends by the server's count, a month without use, and the cookie is
set once, at the sign-in, so a browser that dropped it after a month would sign her out in
the middle of daily use. The server reads her sign-in for the same 400 days and not a
second more, so a copy of her cookies ends when her own browser's does. A parent's cookie
is kept for ``SESSION_SECONDS``."""
USED_EVERY_SECONDS: Final = 60 * 60
"""How old the newest sign of use must be, her sign-in's own time or the last-used time her
device carries, before an answer writes a fresh last-used time: at most one an hour."""
USED_LABEL: Final = "used"
"""What a last-used value's signature begins with. A sign-in token's begins with a role, so
neither can be read as the other."""
SECRET_LENGTH: Final = 64
"""The secret on disk is 32 random bytes written as lowercase hex, and nothing else counts."""
HEX_BYTES: Final = frozenset(b"0123456789abcdef")
OWNER_ONLY: Final = 0o600
"""The secret file's permission: its owner reads and writes it, no other account can."""
STATIC_PREFIX: Final = "/static/"
"""The stylesheet and the mark: the one thing a browser may keep a copy of."""
OPEN_PREFIXES: Final = ("/sign-in", "/sign-out", STATIC_PREFIX)
"""What anyone may reach: the way in, the way out, and the stylesheet the way in needs."""
UNSAVED_VALUE: Final = "1"
"""The one value of the sign-in page's ``unsaved`` field that counts: a form met no sign-in
and was not saved."""
UNSAVED_SIGN_IN: Final = f"/sign-in?unsaved={UNSAVED_VALUE}"
"""Where the gate sends a browser's form that met no sign-in: the sign-in page that says
the form wasn't saved."""
SKEW_SECONDS: Final = 5 * 60
"""How far ahead a token may be dated and still count: a clock a little fast when the
token was issued, not a clock a year ahead and corrected since."""
ATTEMPT_LIMIT: Final = 10
"""Wrong passphrases from one device before the sign-in asks it to wait."""
COOLDOWN_SECONDS: Final = 60
"""How long that device waits; its count starts over afterward."""
ATTEMPT_ADDRESSES: Final = 64
"""How many devices are counted at once; past that the oldest count is forgotten."""
SAFE_METHODS: Final = frozenset({"GET", "HEAD", "OPTIONS"})
"""The methods that change nothing, which the origin check leaves alone."""
DEFAULT_PORTS: Final = {"http": 80, "https": 443}
"""The port an address means when it names none, by scheme; no other scheme is an origin."""
HOST_LABEL: Final = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?")
"""One label of a host name: letters, digits, and hyphens inside, up to 63 long. A
computer's name on the home network, ``localhost``, a dotted address, and a name with a
domain are all labels joined by dots; anything else in a host is not a host."""
ELSEWHERE: Final = "This request must come from the same origin."
"""The refusal for a request that would change something and does not name this server as
where it came from."""

templates = page_templates()


class UnreadableHouseholdSecret(ValueError):
    """The secret file is there but does not hold the whole secret written to it."""


def secret_beside(state_path: Path) -> bytes:
    """The signing secret kept beside the household's database, made once and reused.

    The file goes under the same guard as the database: not on a share, not
    in a synced folder. A new secret would sign everyone out, so it is made
    only when none exists, and it is put in place in one move, so a start cut
    short leaves no file rather than a short one. What is read back must be
    the whole secret and nothing more, read byte for byte as written; a short
    or empty key is one a stranger could guess, and a changed file is a
    changed file, whatever it holds, so anything else stops the start and
    names the file.
    """
    path = refuse_unsafe_path(state_path).with_name(SECRET_NAME)
    if not path.exists():
        make_secret(path)
    written = path.read_bytes()
    if len(written) != SECRET_LENGTH or not HEX_BYTES.issuperset(written):
        msg = (
            f"{path} does not hold a whole household secret; delete the file and start "
            "again, and everyone signs in once more"
        )
        raise UnreadableHouseholdSecret(msg)
    return written


def make_secret(path: Path) -> None:
    """Write a fresh secret beside ``path``, for its owner alone, and move it into place.

    The file is opened owner-only from its first byte, so no other account on
    the computer can read the key that signs a sign-in. A part left by a
    start cut short is removed first, so the permission is set afresh rather
    than kept from whatever left it; the move into place keeps it.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    partial = path.with_name(f"{SECRET_NAME}.part")
    partial.unlink(missing_ok=True)
    descriptor = os.open(partial, os.O_WRONLY | os.O_CREAT | os.O_EXCL, OWNER_ONLY)
    with os.fdopen(descriptor, "wb") as handle:
        handle.write(secrets.token_hex(SECRET_LENGTH // 2).encode("ascii"))
        handle.flush()
        os.fsync(handle.fileno())
    partial.replace(path)


def role_for(passphrase: str, settings: Settings) -> Principal | None:
    """Which person a passphrase names, or ``None``. Both comparisons run every time."""
    given = passphrase.encode("utf-8")
    student = settings.student_passphrase or ""
    parent = settings.parent_passphrase or ""
    is_student = secrets.compare_digest(given, student.encode("utf-8"))
    is_parent = secrets.compare_digest(given, parent.encode("utf-8"))
    if not settings.household_sign_in:
        return None
    if is_student:
        return Principal.STUDENT
    if is_parent:
        return Principal.PARENT
    return None


def keys_for(secret: bytes, settings: Settings) -> dict[Principal, bytes]:
    """One signing key per person, drawn from the secret and that person's passphrase.

    The key is a keyed hash of the passphrase under the secret, so it says
    nothing about the passphrase and changes whenever the passphrase does: a
    changed passphrase signs that person's devices out at the next start and
    leaves the other person's alone, while unchanged settings give the same
    keys after a restart. With the sign-in off there are no keys.
    """
    keys: dict[Principal, bytes] = {}
    for role, passphrase in (
        (Principal.STUDENT, settings.student_passphrase),
        (Principal.PARENT, settings.parent_passphrase),
    ):
        if passphrase is not None:
            keys[role] = hmac.new(secret, passphrase.encode("utf-8"), "sha256").digest()
    return keys


def issue(role: Principal, key: bytes, now: datetime) -> str:
    """A token naming who signed in and when, signed with that person's key."""
    payload = f"{role.value}:{int(now.timestamp())}"
    signature = hmac.new(key, payload.encode("ascii"), "sha256").hexdigest()
    return f"{payload}:{signature}"


def used_value(token: str, key: bytes, now: datetime) -> str:
    """What her device's last-used cookie holds: the time, and a signature under her key
    over that time and the exact sign-in token it is for. The value names no one: it counts
    only beside that token, and says only when the device holding it was last used."""
    at = int(now.timestamp())
    signature = hmac.new(key, f"{USED_LABEL}:{token}:{at}".encode("ascii"), "sha256").hexdigest()
    return f"{at}:{signature}"


def read_used(value: str | None, token: str, key: bytes, now: datetime) -> int | None:
    """When a last-used value says the device holding ``token`` was last used, in whole
    seconds since the epoch, or ``None`` for one missing, altered, made for another token,
    over a month old, dated ahead, or odd. ``token`` is a sign-in token already read as
    genuine, and ``key`` the key that signed it."""
    if not value or not value.isascii():
        return None
    parts = value.split(":")
    if len(parts) != 2:
        return None
    at, signature = parts
    expected = hmac.new(key, f"{USED_LABEL}:{token}:{at}".encode("ascii"), "sha256").hexdigest()
    if not hmac.compare_digest(signature, expected):
        return None
    if not at.isdigit():
        return None
    age = int(now.timestamp()) - int(at)
    if age > SESSION_SECONDS or age < -SKEW_SECONDS:
        return None
    return int(at)


class SignIn(NamedTuple):
    """A sign-in that counts: who it names, when it was made, and the last-used time that
    came with it, when one did and is good for it. All times are whole seconds since the
    epoch."""

    role: Principal
    issued: int
    used: int | None


def read_sign_in(
    token: str | None,
    keys: Mapping[Principal, bytes],
    now: datetime,
    *,
    used: str | None = None,
    ended_before: Mapping[Principal, int] | None = None,
) -> SignIn | None:
    """The sign-in a token stands for, or ``None`` for a token missing, altered, aged out,
    dated ahead, or odd.

    The role named in the token picks the key that must have signed it, so a
    token signed with one person's key never names the other. A token dated
    further ahead than a slightly fast clock explains is refused too, so a
    clock set far ahead and put right cannot stretch the month.

    A parent's token is aged out a month after it was issued. Hers is aged out then too,
    unless ``used``, the value of the last-used cookie sent with it, is good for this very
    token and dated within the month (``read_used``): her sign-in lasts until a month goes
    by without use. It is aged out ``STUDENT_COOKIE_SECONDS`` after it was issued whatever
    came with it. A parent's token is read without ``used``, whatever it holds.

    ``ended_before`` gives, for a person, the earliest issue time still accepted, in whole
    seconds since the epoch: a token of that person issued before it names no one, whenever
    it was last used. A person it leaves out, and every token when it is not given, is read
    by the rules above alone.
    """
    # A cookie can carry any characters; the hash and the comparison take
    # ASCII only, so anything else is refused here rather than raised there.
    if not token or not token.isascii():
        return None
    parts = token.split(":")
    if len(parts) != 3:
        return None
    role, issued, signature = parts
    if role not in (Principal.STUDENT.value, Principal.PARENT.value):
        return None
    key = keys.get(Principal(role))
    if key is None:
        return None
    payload = f"{role}:{issued}"
    expected = hmac.new(key, payload.encode("ascii"), "sha256").hexdigest()
    if not hmac.compare_digest(signature, expected):
        return None
    if not issued.isdigit():
        return None
    age = int(now.timestamp()) - int(issued)
    if age < -SKEW_SECONDS:
        return None
    if ended_before is not None:
        earliest = ended_before.get(Principal(role))
        if earliest is not None and int(issued) < earliest:
            return None
    renews = role == Principal.STUDENT.value and age <= STUDENT_COOKIE_SECONDS
    last = read_used(used, token, key, now) if renews else None
    if age > SESSION_SECONDS and last is None:
        return None
    return SignIn(Principal(role), int(issued), last)


def read_token(
    token: str | None,
    keys: Mapping[Principal, bytes],
    now: datetime,
    *,
    used: str | None = None,
    ended_before: Mapping[Principal, int] | None = None,
) -> Principal | None:
    """Who a token names, or ``None`` for one missing, altered, aged out, dated ahead, or
    odd: the person of ``read_sign_in``, by the same rules."""
    found = read_sign_in(token, keys, now, used=used, ended_before=ended_before)
    return None if found is None else found.role


class SignInAttempts:
    """Wrong passphrases counted per device, so guessing is slowed without locking the house.

    A device is its network address. After ``limit`` wrong passphrases inside
    one ``cooldown`` it is asked to wait that long, then its count starts
    over. A right passphrase neither adds to the count nor clears it: both
    passphrases are checked on every try, so a run of wrong ones followed by
    a right one may be someone who knows one passphrase guessing at the
    other, and the count stands until it runs out. The count is per device,
    so one device cannot lock the others out, and it is bounded: past
    ``capacity`` devices, room is made in a stated order, counts that have
    run out first, then the oldest count below the limit, and an active wait
    only when nothing else is left, so a new device is never turned away for
    want of room. Nothing typed is kept, only counts and times.

    Time is read from a clock handed in that only moves forward, the
    process's own by default, so a correction to the computer's clock
    neither shortens nor stretches a wait. The count lives in this process
    and is empty at every start.

    One try is one operation under the lock: the wait is read, the passphrase
    checked, and the outcome counted before any other try is looked at, so
    tries arriving together from one device are bounded exactly as tries
    arriving one at a time.
    """

    def __init__(
        self,
        limit: int = ATTEMPT_LIMIT,
        cooldown: int = COOLDOWN_SECONDS,
        capacity: int = ATTEMPT_ADDRESSES,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.limit = limit
        self.cooldown = float(cooldown)
        self.capacity = capacity
        self._clock = clock
        self._counts: dict[str, tuple[int, float]] = {}
        """Per device: wrong tries so far, and the clock's reading when the count began
        or the wait began."""
        self._lock = threading.Lock()

    def __len__(self) -> int:
        return len(self._counts)

    def try_once(
        self, device: str, check: Callable[[], Principal | None]
    ) -> tuple[int, Principal | None]:
        """One try from a device, whole: the seconds it must still wait, with nothing checked,
        or zero and who the passphrase names, a wrong one counted before any other try
        is looked at."""
        with self._lock:
            now = self._clock()
            wait = self._wait(device, now)
            if wait:
                return wait, None
            role = check()
            if role is None:
                self._failed(device, now)
            return 0, role

    def wait_for(self, device: str) -> int:
        """Seconds this device must still wait, or zero when it may try: a look, not a try."""
        with self._lock:
            return self._wait(device, self._clock())

    def _wait(self, device: str, now: float) -> int:
        entry = self._counts.get(device)
        if entry is None:
            return 0
        count, since = entry
        left = since + self.cooldown - now
        if left <= 0:
            del self._counts[device]
            return 0
        if count < self.limit:
            return 0
        whole = int(left)
        return max(1, whole + 1 if left > whole else whole)

    def _failed(self, device: str, now: float) -> None:
        entry = self._counts.pop(device, None)
        if entry is not None and entry[0] < self.limit and now - entry[1] < self.cooldown:
            count = entry[0] + 1
            # Reaching the limit starts the wait from now.
            since = now if count >= self.limit else entry[1]
        else:
            count, since = 1, now
            if len(self._counts) >= self.capacity:
                self._make_room(now)
        self._counts[device] = (count, since)

    def _make_room(self, now: float) -> None:
        """Counts that have run out go first, then the oldest below the limit, then a wait.

        Oldest is by the stored start, since a wrong try moves its device to
        the end of the table's order: a count that began first but tried
        again last is still the oldest count.
        """
        for device in [d for d, (_, since) in self._counts.items() if since + self.cooldown <= now]:
            del self._counts[device]
        if len(self._counts) < self.capacity:
            return
        below = [device for device, (count, _) in self._counts.items() if count < self.limit]
        oldest = min(below or self._counts, key=lambda device: self._counts[device][1])
        del self._counts[oldest]


def device_of(request: Request) -> str:
    """The device asking, by its network address, the one thing that tells devices apart."""
    return request.client.host if request.client else "unknown"


def home_of(role: Principal) -> str:
    """Where each person lands after signing in."""
    return "/parent" if role is Principal.PARENT else "/student/due-this-week"


def may_open(role: Principal, path: str) -> bool:
    """Her page is hers and a parent's; the parent's page and the verifier's are a parent's.
    The bare address is everyone's, since all it does is send each person home."""
    if path == "/" or path.startswith("/student"):
        return True
    return role is Principal.PARENT


FAMILY_PRESSES_SHE_MAY_REACH: Final = re.compile(
    r"/parent/actions/homework-notes/[^/]+/(?:add|details|link|unlink)"
)
"""The four presses under the family's tree that her sign-in may reach: a form about a note
opened by a parent and pressed after she signed in on the same device, for its details,
for adding it, for linking it to homework found, or for unlinking it. Their route refuses
her before it reads the form, writes nothing, and answers with a bounded copy of what she
typed shown back to her, which the gate's refusal could not. The page itself, and every
other press under the family's tree, stay the gate's to refuse."""


def may_press_to_be_refused(role: Principal | None, method: str, path: str) -> bool:
    """Whether a press is one of the four above, from her sign-in."""
    return (
        role is Principal.STUDENT
        and method == "POST"
        and FAMILY_PRESSES_SHE_MAY_REACH.fullmatch(path) is not None
    )


def read_authority(text: str, scheme: str) -> tuple[str, int] | None:
    """A Host header or a URL's authority as hostname and port, or ``None`` when unreadable.

    The hostname is folded to lowercase, a port left out is the scheme's own,
    and an IPv6 address keeps its brackets, so the same server named two ways
    reads the same. A host is a host name, labels of letters, digits, and
    hyphens joined by dots, or an IPv6 address in brackets; anything else in
    the text, a path, a user, a space, a mark that no name holds, a second
    colon outside brackets, a port that is not a number in range, makes it
    unreadable, and unreadable is refused rather than guessed at, since two
    unreadable values that happen to match prove nothing.
    """
    if not text or not text.isprintable():
        return None
    if text.startswith("["):
        close = text.find("]")
        if close < 2 or not an_ipv6_address(text[1:close]):
            return None
        host, rest = text[: close + 1], text[close + 1 :]
    elif text.count(":") > 1:
        return None
    else:
        host, separator, digits = text.partition(":")
        rest = f"{separator}{digits}"
        if not a_host_name(host):
            return None
        host = without_final_dot(host)
    if rest == "":
        port = DEFAULT_PORTS.get(scheme)
        return None if port is None else (host.lower(), port)
    if not rest.startswith(":"):
        return None
    digits = rest[1:]
    if not digits or not digits.isascii() or not digits.isdigit():
        return None
    # Judged as text before it is a number: leading zeros aside, a port has at
    # most five digits, and one a thousand digits long is refused here
    # rather than handed to a conversion that raises on it.
    significant = digits.lstrip("0") or "0"
    if len(significant) > 5 or not 1 <= int(significant) <= 65535:
        return None
    return host.lower(), int(significant)


def a_host_name(host: str) -> bool:
    """Whether ``host`` is a name a server can be reached by: labels joined by dots, each of
    letters, digits, and hyphens inside, with at most one dot at the end."""
    return bool(host) and all(
        HOST_LABEL.fullmatch(label) for label in without_final_dot(host).split(".")
    )


def without_final_dot(host: str) -> str:
    """A host name without the dot a fully written name ends in: the same name either way."""
    return host[:-1] if host.endswith(".") else host


def an_ipv6_address(inside: str) -> bool:
    """Whether the text between brackets is an IPv6 address, as the standard library reads
    one; a name, a mark, or an empty pair of brackets is not."""
    # A zone name after the address, "%eth0" or its encoded "%25eth0", names
    # an interface of one computer, and no browser writes one in an address
    # bar; refused by its mark, before the address is read, rather than
    # compared.
    if "%" in inside:
        return False
    try:
        ipaddress.IPv6Address(inside)
    except ValueError:
        return False
    return True


def read_origin(value: str, *, whole_address: bool) -> tuple[str, str, int] | None:
    """An Origin header, or a Referer's origin, as scheme, hostname, and port.

    An Origin is a scheme and an authority and nothing more: a path, a query,
    or a fragment after it makes it unreadable, as does "null", an empty
    value, or a scheme other than http and https. A Referer is a whole
    address, so its path is expected and only its origin is read.
    """
    if not value or not value.isprintable() or " " in value:
        return None
    try:
        parts = urlsplit(value)
    except ValueError:
        return None
    if parts.scheme not in DEFAULT_PORTS or not parts.netloc:
        return None
    if not whole_address and value[len(parts.scheme) :] != f"://{parts.netloc}":
        return None
    authority = read_authority(parts.netloc, parts.scheme)
    if authority is None:
        return None
    return parts.scheme, *authority


def from_this_origin(request: Request) -> bool:
    """Whether a request that would change something names this server as where it came from.

    The reference is the address the request was sent to: its scheme, with
    the one Host header, read as an authority; no Host header, two, or one
    that cannot be read is refused. The Origin header is the browser's own
    word for where a form or a script call came from and is judged first,
    alone: one value, an http or https origin with nothing after the
    authority, naming the reference. "null", an empty value, several values,
    an unreadable one, or another origin is refused outright, with no second
    look at the Referer. Only a request with no Origin header at all is
    judged by its one Referer, whose origin must name the reference. A
    request carrying neither is refused: a browser sends one or the other
    with every form and every script call, so the only requests without both
    are made by hand, and the guide says what to send with those.

    The scheme is the one this server was reached by. Nothing in front of
    it is trusted to say otherwise: the household runs it over plain HTTP on
    the home network with nothing in front, as the guide says, and a proxy
    that ended TLS ahead of it would make every form read as from elsewhere
    rather than open a way to claim a scheme from a header.
    """
    hosts = request.headers.getlist("host")
    if len(hosts) != 1:
        return False
    scheme = request.url.scheme
    reference = read_authority(hosts[0], scheme)
    if reference is None:
        return False
    expected = (scheme, *reference)
    origins = request.headers.getlist("origin")
    if origins:
        return len(origins) == 1 and read_origin(origins[0], whole_address=False) == expected
    referers = request.headers.getlist("referer")
    return len(referers) == 1 and read_origin(referers[0], whole_address=True) == expected


def way_back(path: str, query: bytes) -> str:
    """The address a sign-in returns to, made from a path as the server decoded it and a
    query as the request sent it, so that a client sending the address as it is written asks
    for that same path and query.

    In a decoded path, three characters would change what the address asks for: a percent
    sign would begin an escape, a question mark would begin the query, and a number sign
    would end the address. Each is escaped again, the percent sign first, so an id that
    holds one is still that id. Nothing else in the path is touched: with none of the three
    the path is used as it is, a path the sign-in refuses as a destination is still refused,
    and dot segments stay where they are, for a browser to read its own way. The query is
    the request's (``asked_address``): what a browser sends is kept as it is, in its order
    and with its repeated fields, and a byte a browser would have escaped is escaped.
    """
    again = path.replace("%", "%25").replace("?", "%3F").replace("#", "%23")
    return asked_address(again, query)


def cookie_secure(request: Request, settings: Settings) -> bool:
    """Whether a sign-in cookie this request sets or clears is marked secure: when the
    request arrived over HTTPS, or on a check-in trial copy, whose cookie's name requires
    the mark however a request arrived. Over a home network's plain HTTP it is left out,
    since a browser would not send a secure cookie back."""
    return settings.sign_in_cookie_secure or request.url.scheme == "https"


def wants_a_page(request: Request) -> bool:
    """Whether the request comes from a browser, which is answered with a page, not JSON.

    A form sent from a page is a browser's request too, whatever its method.
    """
    return "text/html" in request.headers.get("accept", "")


class HouseholdGate(BaseHTTPMiddleware):
    """Ask who is there before any page or route answers, when the sign-in is on.

    A browser without a sign-in is sent to the sign-in page and back again
    afterward; a form sent after a sign-in ended goes to the sign-in page too,
    which says that it wasn't saved, and from there to the person's home,
    since a sign-in cannot send the form again; a JSON call is answered 401. A
    signed-in student asking for a parent's page is told the page is not hers,
    403, and offered her own.

    Her sign-in lasts until a month goes by without use, so an answer to a
    page or a form of hers writes the time into her device's last-used cookie
    when the newest time it holds is over an hour old (``in_use``). The sign-in
    cookie itself is set by the sign-in and cleared by "Sign out", and by
    nothing else.

    Every answer the application makes but a static file is marked not to be
    stored, whether the sign-in is on or off: pages, calls, redirects, the
    sign-in and its redirects, and every refusal, the gate's own included. The
    mark is the ``Cache-Control: no-store`` header and no more than that: it
    asks a browser, and anything on the way, to keep no copy. It does not make
    a browser ask again on Back or Forward, and it removes no copy already
    kept. The server's bare 500 for an error no page catches is made outside
    the gate and carries no mark.

    Before any of that, and whether or not the sign-in is on, a request that
    would change something must come from this server's own pages: a page on
    another site that a signed-in browser opens can make that browser send a
    form here, cookie and all, and the browser's Origin or Referer header is
    what gives such a form away. One that names another origin, or none, is
    answered 403 in plain text, for every method but GET, HEAD, and OPTIONS,
    the sign-in and sign-out forms and the static files included.
    """

    def __init__(self, app: ASGIApp, settings: Settings) -> None:
        super().__init__(app)
        self.settings = settings

    async def dispatch(
        self, request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        if request.method not in SAFE_METHODS and not from_this_origin(request):
            return PlainTextResponse(
                ELSEWHERE, status_code=403, headers={"Cache-Control": "no-store"}
            )
        if not self.settings.household_sign_in:
            response = await call_next(request)
            # The path as the server decoded it. The request's rebuilt address is not read
            # with the sign-in off: it can't be made from a query that isn't UTF-8, and such
            # a request is its route's to answer.
            if not request.scope["path"].startswith(STATIC_PREFIX):
                response.headers["Cache-Control"] = "no-store"
            return response
        if request.url.path.startswith(STATIC_PREFIX):
            return await call_next(request)
        response = await self.answer(request, call_next)
        response.headers["Cache-Control"] = "no-store"
        return response

    def ended_before(self, request: Request) -> Mapping[Principal, int] | None:
        """The time before which her sign-ins have ended, on a check-in trial copy that has
        ended some; ``None`` otherwise. With the trial off nothing is looked up, and only
        her sign-ins can be ended."""
        if not self.settings.check_in_trial:
            return None
        read: Callable[[], int | None] | None = getattr(
            request.app.state, SIGN_INS_END_ATTRIBUTE, None
        )
        earliest = None if read is None else read()
        return None if earliest is None else {Principal.STUDENT: earliest}

    async def check_in_press_kept(self, request: Request) -> Response | None:
        """Where the check-in is served, the sign-in page that keeps what a press of the
        check-in's own form carried, for a browser's press that met no sign-in; ``None``
        for every other press, and always with the check-in and its trial off, when nothing
        is read and the check-in's routes are not looked at. The press is not carried out:
        the answer is made here, before any route, so nothing was written."""
        if not self.settings.check_in_served:
            return None
        # Read here and not at the top: the check-in's routes read this module.
        from blossom.routes.check_in import sign_in_keeping

        return await sign_in_keeping(request)

    async def answer(
        self, request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        """The answer before it is marked: the page or call asked for, or the gate's own."""
        path = request.url.path
        keys: Mapping[Principal, bytes] = request.app.state.household_keys
        now = datetime.now(UTC)
        token = request.cookies.get(self.settings.sign_in_cookie)
        found = read_sign_in(
            token,
            keys,
            now,
            used=request.cookies.get(self.settings.last_used_cookie),
            ended_before=self.ended_before(request),
        )
        role = None if found is None else found.role
        request.state.household = role
        if path.startswith(OPEN_PREFIXES):
            return await call_next(request)
        if role is None:
            if wants_a_page(request):
                # A page asked for is brought back afterward, the whole address,
                # query included. A form cannot be sent again by a sign-in, so
                # it leads to the sign-in page alone. Where the check-in is served a
                # press of the check-in's own form is answered with the sign-in
                # page that keeps its fields; any other form is answered with the
                # sign-in page that says it wasn't saved.
                if request.method != "GET":
                    kept = await self.check_in_press_kept(request)
                    if kept is not None:
                        return kept
                    return RedirectResponse(UNSAVED_SIGN_IN, status_code=303)
                wanted = way_back(request.scope["path"], request.scope["query_string"])
                return RedirectResponse(f"/sign-in?next={quote(wanted, safe='')}", status_code=303)
            return JSONResponse({"detail": "Sign in first."}, status_code=401)
        response: Response
        if may_open(role, path) or may_press_to_be_refused(role, request.method, path):
            response = await call_next(request)
        elif wants_a_page(request):
            response = templates.TemplateResponse(
                request,
                "not_for_you.html",
                {"home": home_of(role), "marks": self.settings.page_marks},
                status_code=403,
            )
        else:
            response = JSONResponse({"detail": "This page is for a parent."}, status_code=403)
        if found is not None and token is not None:
            self.in_use(request, found, token, now, response)
        return response

    def in_use(
        self, request: Request, found: SignIn, token: str, now: datetime, response: Response
    ) -> None:
        """Write the time into her device's last-used cookie, on an answer to a page or a
        form her sign-in asked for, when the newest time the device holds, her sign-in's own
        or its last use, is over an hour old.

        A call a script makes in the background is no use of the device and writes nothing,
        and neither does any request of a parent's: a parent's sign-in lasts a month from
        the day it was made. The cookie is signed for the sign-in token this request
        carried, so an answer that arrives after that sign-in is gone, signed out or replaced
        by another, leaves a value that counts for nothing. It carries the marks the sign-in
        cookie does.
        """
        if found.role is not Principal.STUDENT or not wants_a_page(request):
            return
        newest = found.issued if found.used is None else max(found.issued, found.used)
        if int(now.timestamp()) - newest <= USED_EVERY_SECONDS:
            return
        keys: Mapping[Principal, bytes] = request.app.state.household_keys
        response.set_cookie(
            self.settings.last_used_cookie,
            used_value(token, keys[Principal.STUDENT], now),
            max_age=SESSION_SECONDS,
            httponly=True,
            samesite="lax",
            path="/",
            secure=cookie_secure(request, self.settings),
        )
