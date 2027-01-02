# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Gerardo Bodegas Martinez
"""The household sign-in: two passphrases, two people, three devices on one home network.

With both passphrases set, every page and route asks who is there. Hers opens
her week; a parent's opens both pages. The sign-in is a signed cookie with a
secret kept beside the database, so a restart keeps everyone signed in and a
cookie made elsewhere is refused. Each person's cookies are signed with a key
drawn from the secret and their passphrase, so a changed passphrase signs that
person out; wrong passphrases are counted per device. With neither set,
nothing asks, which every other test relies on.
"""

import os
import pathlib
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from markupsafe import escape

from blossom.app import create_app
from blossom.household import (
    ATTEMPT_LIMIT,
    COOKIE,
    COOLDOWN_SECONDS,
    ELSEWHERE,
    SESSION_SECONDS,
    SKEW_SECONDS,
    SignInAttempts,
    UnreadableHouseholdSecret,
    home_of,
    issue,
    read_token,
)
from blossom.principals import Principal
from blossom.routes import household as sign_in_routes
from blossom.settings import PARENT_PASSPHRASE_VARIABLE, STUDENT_PASSPHRASE_VARIABLE, Settings
from blossom.stores.paths import SECRET_NAME
from tests.support import FIXTURES, SAME_ORIGIN, browser, fixture_settings

HERS = "quiet mornings and loud music"
THEIRS = "the kitchen table at seven"
SHORT = "short one"
PAGE = {"Accept": "text/html"}


class Ticking:
    """A clock for the count: it reads what the test sets, and the test only moves it on."""

    def __init__(self) -> None:
        self.reading = 1000.0

    def read(self) -> float:
        return self.reading


def household(tmp_path: pathlib.Path, **environ: str) -> Settings:
    """Settings with both passphrases set and state under ``tmp_path``; ``environ`` wins."""
    return fixture_settings(
        **{
            "BLOSSOM_TODAY": "2026-08-19",
            "BLOSSOM_DATABASE_PATH": str(tmp_path / "blossom.sqlite3"),
            "BLOSSOM_CHECKPOINT_PATH": str(tmp_path / "checkpoints.sqlite3"),
            "BLOSSOM_TRACE_PATH": str(tmp_path / "traces.sqlite3"),
            "BLOSSOM_STUDENT_PASSPHRASE": HERS,
            "BLOSSOM_PARENT_PASSPHRASE": THEIRS,
            **environ,
        }
    )


def test_a_passphrase_missing_alike_or_short_is_refused_by_name() -> None:
    with pytest.raises(ValueError, match=PARENT_PASSPHRASE_VARIABLE):
        fixture_settings(BLOSSOM_STUDENT_PASSPHRASE=HERS)
    with pytest.raises(ValueError, match=STUDENT_PASSPHRASE_VARIABLE):
        fixture_settings(BLOSSOM_PARENT_PASSPHRASE=THEIRS)
    with pytest.raises(ValueError, match="must differ"):
        fixture_settings(BLOSSOM_STUDENT_PASSPHRASE=HERS, BLOSSOM_PARENT_PASSPHRASE=HERS)
    with pytest.raises(ValueError, match=f"{PARENT_PASSPHRASE_VARIABLE} must be at least 12"):
        fixture_settings(BLOSSOM_STUDENT_PASSPHRASE=HERS, BLOSSOM_PARENT_PASSPHRASE=SHORT)
    assert fixture_settings().household_sign_in is False


def test_without_a_sign_in_a_browser_is_sent_to_sign_in_and_a_call_is_told_401(
    tmp_path: pathlib.Path,
) -> None:
    with TestClient(
        create_app(household(tmp_path)), follow_redirects=False, headers=SAME_ORIGIN
    ) as client:
        page = client.get("/student/due-this-week", headers=PAGE)
        call = client.get("/student/plans/today")
        form = client.post("/student/help-requests", data={"note": "hi"}, headers=PAGE)
        posted_call = client.post("/student/help-requests", data={"note": "hi"})
        theirs = client.get("/parent", headers=PAGE)
        stylesheet = client.get("/static/blossom.css")
        sign_in = client.get("/sign-in", headers=PAGE)

    assert page.status_code == 303
    assert page.headers["location"] == "/sign-in?next=%2Fstudent%2Fdue-this-week"
    assert call.status_code == 401
    assert form.status_code == 303
    assert form.headers["location"] == "/sign-in?unsaved=1"
    assert posted_call.status_code == 401
    assert theirs.status_code == 303
    assert stylesheet.status_code == 200
    assert "cache-control" not in stylesheet.headers
    assert sign_in.status_code == 200
    assert "<h1>Who is this?</h1>" in sign_in.text
    for answer in (page, call, form, posted_call, theirs, sign_in):
        assert answer.headers["cache-control"] == "no-store"


def test_her_passphrase_opens_her_week_and_not_the_family_review(tmp_path: pathlib.Path) -> None:
    with TestClient(
        create_app(household(tmp_path)), follow_redirects=False, headers=SAME_ORIGIN
    ) as client:
        came_in = client.post(
            "/sign-in", data={"passphrase": HERS, "next": "/student/due-this-week"}
        )
        hers = client.get("/student/due-this-week", headers=PAGE)
        theirs = client.get("/parent", headers=PAGE)
        call = client.get("/parent/approvals")
        claims = client.get("/verifier/claims")
        own_call = client.get("/student/help-requests")

    assert came_in.status_code == 303
    assert came_in.headers["location"] == "/student/due-this-week"
    assert came_in.headers["cache-control"] == "no-store"
    assert COOKIE in came_in.cookies
    assert hers.status_code == 200
    assert "<h1>My week</h1>" in hers.text
    assert ">Sign out<" in hers.text
    assert "Family review" not in hers.text.split("</nav>", 1)[0]
    assert theirs.status_code == 403
    assert "<h1>This page is for a parent</h1>" in theirs.text
    assert theirs.headers["cache-control"] == "no-store"
    assert call.status_code == 403
    assert claims.status_code == 403
    assert own_call.status_code == 200
    assert hers.headers["cache-control"] == "no-store"
    assert own_call.headers["cache-control"] == "no-store"


def test_a_parents_passphrase_opens_both_pages(tmp_path: pathlib.Path) -> None:
    with TestClient(
        create_app(household(tmp_path)), follow_redirects=False, headers=SAME_ORIGIN
    ) as client:
        came_in = client.post("/sign-in", data={"passphrase": THEIRS})
        theirs = client.get("/parent", headers=PAGE)
        hers = client.get("/student/due-this-week", headers=PAGE)
        call = client.get("/parent/approvals")
        claims = client.get("/verifier/claims")

    assert came_in.headers["location"] == "/parent"
    assert theirs.status_code == 200
    assert "<h1>Family review</h1>" in theirs.text
    assert theirs.headers["cache-control"] == "no-store"
    assert hers.status_code == 200
    assert call.status_code == 200
    assert claims.status_code == 200
    assert claims.headers["cache-control"] == "no-store"


def test_the_wrong_passphrase_is_said_and_nothing_is_remembered(tmp_path: pathlib.Path) -> None:
    with TestClient(
        create_app(household(tmp_path)), follow_redirects=False, headers=SAME_ORIGIN
    ) as client:
        wrong = client.post("/sign-in", data={"passphrase": "open sesame"})
        still_out = client.get("/student/due-this-week", headers=PAGE)

    assert wrong.status_code == 422
    assert "That passphrase is not one of ours." in wrong.text
    assert wrong.headers["cache-control"] == "no-store"
    assert COOKIE not in wrong.cookies
    assert still_out.status_code == 303


def test_signing_out_forgets_this_device(tmp_path: pathlib.Path) -> None:
    with TestClient(
        create_app(household(tmp_path)), follow_redirects=False, headers=SAME_ORIGIN
    ) as client:
        client.post("/sign-in", data={"passphrase": THEIRS})
        out = client.post("/sign-out")
        after = client.get("/parent", headers=PAGE)

    assert out.status_code == 303
    assert out.headers["location"] == "/sign-in"
    assert out.headers["cache-control"] == "no-store"
    assert after.status_code == 303


def test_a_cookie_made_elsewhere_aged_out_or_dated_ahead_is_refused(
    tmp_path: pathlib.Path,
) -> None:
    now = datetime.now(UTC)
    app = create_app(household(tmp_path))
    with TestClient(app, follow_redirects=False, headers=SAME_ORIGIN) as client:
        keys: dict[Principal, bytes] = app.state.household_keys
        theirs = keys[Principal.PARENT]
        forged = issue(Principal.PARENT, b"someone else's secret", now)
        # The app reads its own clock after ``now`` was taken, so the tokens sent
        # through it sit a minute past each edge; the edges themselves are read
        # below with one clock on both sides.
        old = issue(Principal.PARENT, theirs, now - timedelta(seconds=SESSION_SECONDS + 60))
        ahead = issue(Principal.PARENT, theirs, now + timedelta(seconds=SKEW_SECONDS + 60))
        client.cookies.set(COOKIE, forged)
        with_forged = client.get("/parent", headers=PAGE)
        client.cookies.set(COOKIE, old)
        with_old = client.get("/parent", headers=PAGE)
        client.cookies.set(COOKIE, ahead)
        with_ahead = client.get("/parent", headers=PAGE)

    assert with_forged.status_code == 303
    assert with_old.status_code == 303
    assert with_ahead.status_code == 303
    hers = keys[Principal.STUDENT]
    assert read_token(issue(Principal.STUDENT, hers, now), keys, now) is Principal.STUDENT
    at_the_edge = issue(Principal.STUDENT, hers, now - timedelta(seconds=SESSION_SECONDS))
    assert read_token(at_the_edge, keys, now) is Principal.STUDENT
    a_little_ahead = issue(Principal.STUDENT, hers, now + timedelta(seconds=SKEW_SECONDS))
    assert read_token(a_little_ahead, keys, now) is Principal.STUDENT
    assert read_token(issue(Principal.STUDENT, theirs, now), keys, now) is None
    assert read_token("STUDENT:notanumber:abc", keys, now) is None
    assert read_token("VERIFIER:1:abc", keys, now) is None
    whole = issue(Principal.PARENT, theirs, now)
    assert read_token("PARENT:\u0661\u0662\u0663:abc", keys, now) is None
    assert read_token("P\u00c4RENT:1:abc", keys, now) is None
    assert read_token(whole[:-1] + "\u00e9", keys, now) is None


def test_changing_a_passphrase_signs_that_person_out_and_not_the_other(
    tmp_path: pathlib.Path,
) -> None:
    """A passphrase that may have been seen is changed in .env and the app restarted: that
    person's devices are signed out, the other person's stay signed in, the old
    passphrase is refused, and the new one works."""
    renewed = "the porch light at nine"
    with TestClient(
        create_app(household(tmp_path)), follow_redirects=False, headers=SAME_ORIGIN
    ) as client:
        hers = client.post("/sign-in", data={"passphrase": HERS}).cookies[COOKIE]
        theirs = client.post("/sign-in", data={"passphrase": THEIRS}).cookies[COOKIE]
    after = household(tmp_path, BLOSSOM_PARENT_PASSPHRASE=renewed)
    with TestClient(create_app(after), follow_redirects=False, headers=SAME_ORIGIN) as client:
        client.cookies.set(COOKIE, theirs)
        old_parent = client.get("/parent", headers=PAGE)
        with_old_phrase = client.post("/sign-in", data={"passphrase": THEIRS})
        client.cookies.set(COOKIE, hers)
        still_hers = client.get("/student/due-this-week", headers=PAGE)
        renewed_parent = client.post("/sign-in", data={"passphrase": renewed})

    assert old_parent.status_code == 303
    assert with_old_phrase.status_code == 422
    assert still_hers.status_code == 200
    assert renewed_parent.status_code == 303
    assert renewed_parent.headers["location"] == "/parent"


def test_ten_wrong_passphrases_from_a_device_are_answered_with_a_wait(
    tmp_path: pathlib.Path,
) -> None:
    """Past the limit the device is told to wait, in the page and in the answer's headers,
    and a right passphrase is not read until then. The sign-in page itself still shows."""
    with TestClient(
        create_app(household(tmp_path)), follow_redirects=False, headers=SAME_ORIGIN
    ) as client:
        answers = [
            client.post("/sign-in", data={"passphrase": "open sesame"}).status_code
            for _ in range(ATTEMPT_LIMIT)
        ]
        refused = client.post("/sign-in", data={"passphrase": THEIRS})
        page = client.get("/sign-in", headers=PAGE)

    assert answers == [422] * ATTEMPT_LIMIT
    assert refused.status_code == 429
    assert refused.headers["retry-after"] == str(COOLDOWN_SECONDS)
    assert "Too many tries from this device." in refused.text
    assert COOKIE not in refused.cookies
    assert page.status_code == 200


def test_the_count_is_per_device_bounded_and_over_once_the_wait_is() -> None:
    """The count is kept against a clock handed in, so the wait, its end, a slow trickle
    of wrong tries, a right one that leaves the count standing, and the bound on devices
    are all checked without a real second passing."""
    clock = Ticking()
    attempts = SignInAttempts(limit=3, cooldown=60, capacity=2, clock=clock.read)

    def at(seconds: float) -> None:
        clock.reading = 1000.0 + seconds

    def wrong() -> Principal | None:
        return None

    def right() -> Principal | None:
        return Principal.PARENT

    at(0)
    for _ in range(3):
        assert attempts.try_once("tablet", wrong) == (0, None)
    assert attempts.try_once("tablet", right) == (60, None)
    at(1)
    assert attempts.try_once("laptop", wrong) == (0, None)
    at(59.5)
    assert attempts.wait_for("tablet") == 1
    at(60)
    assert attempts.wait_for("tablet") == 0
    assert len(attempts) == 1
    at(61)
    assert attempts.try_once("tablet", wrong) == (0, None)
    assert attempts.try_once("tablet", right) == (0, Principal.PARENT)
    assert len(attempts) == 2
    for _ in range(2):
        assert attempts.try_once("tablet", wrong) == (0, None)
    assert attempts.try_once("tablet", right) == (60, None)
    for seconds in (100, 101, 200):
        at(seconds)
        assert attempts.try_once("phone", wrong) == (0, None)
    assert attempts.wait_for("phone") == 0
    at(300)
    for device in ("a", "b", "c"):
        attempts.try_once(device, wrong)
    assert len(attempts) == 2
    assert attempts.wait_for("phone") == 0


def test_room_is_made_from_run_out_counts_first_and_from_waits_last() -> None:
    """Past the capacity, counts that have run out go first, then the oldest count below
    the limit, and an active wait only when nothing else is left."""
    clock = Ticking()
    attempts = SignInAttempts(limit=3, cooldown=60, capacity=2, clock=clock.read)

    def wrong() -> Principal | None:
        return None

    for _ in range(3):
        attempts.try_once("waiting", wrong)
    attempts.try_once("counting", wrong)
    assert len(attempts) == 2
    clock.reading += 1
    attempts.try_once("newcomer", wrong)
    assert len(attempts) == 2
    assert attempts.wait_for("waiting") == 59
    for _ in range(2):
        attempts.try_once("newcomer", wrong)
    assert attempts.wait_for("newcomer") == 60
    clock.reading += 1
    attempts.try_once("another", wrong)
    assert len(attempts) == 2
    assert attempts.wait_for("waiting") == 0
    assert attempts.wait_for("newcomer") == 59
    clock.reading += 60
    attempts.try_once("late", wrong)
    assert len(attempts) == 1


def test_the_oldest_count_is_the_one_that_began_first_not_the_one_touched_last() -> None:
    """A device that began counting first but tried again last is still the oldest count,
    so it is the one to go when room is needed; the one that began second stays."""
    clock = Ticking()
    attempts = SignInAttempts(limit=3, cooldown=60, capacity=2, clock=clock.read)

    def wrong() -> Principal | None:
        return None

    attempts.try_once("first", wrong)
    clock.reading += 1
    attempts.try_once("second", wrong)
    clock.reading += 1
    attempts.try_once("first", wrong)
    clock.reading += 1
    attempts.try_once("newcomer", wrong)
    assert len(attempts) == 2
    for _ in range(2):
        attempts.try_once("second", wrong)
    assert attempts.wait_for("second") == 60
    attempts.try_once("first", wrong)
    assert attempts.wait_for("first") == 0


@pytest.mark.parametrize(("known", "home"), [(HERS, "/student/due-this-week"), (THEIRS, "/parent")])
def test_a_right_passphrase_between_wrong_ones_leaves_the_count_standing(
    tmp_path: pathlib.Path, known: str, home: str
) -> None:
    """Nine wrong, a right sign-in, a tenth wrong: the count reaches the limit all the same,
    the next try is told to wait with no cookie, and the device signed in still opens
    its page."""
    with TestClient(
        create_app(household(tmp_path)), follow_redirects=False, headers=SAME_ORIGIN
    ) as client:
        nine = [
            client.post("/sign-in", data={"passphrase": "open sesame"}).status_code
            for _ in range(ATTEMPT_LIMIT - 1)
        ]
        came_in = client.post("/sign-in", data={"passphrase": known})
        tenth = client.post("/sign-in", data={"passphrase": "open sesame"})
        refused = client.post("/sign-in", data={"passphrase": known})
        still_in = client.get(home, headers=PAGE)

    assert nine == [422] * (ATTEMPT_LIMIT - 1)
    assert came_in.status_code == 303
    assert COOKIE in came_in.cookies
    assert tenth.status_code == 422
    assert refused.status_code == 429
    assert refused.headers["retry-after"] == str(COOLDOWN_SECONDS)
    assert COOKIE not in refused.cookies
    assert still_in.status_code == 200


def test_tries_arriving_together_are_bounded_as_tries_one_at_a_time() -> None:
    """Thirty wrong tries from one device released at once: exactly the limit are checked,
    the rest are told to wait, and no try slips through between a look and a count."""
    attempts = SignInAttempts(limit=10, cooldown=60)
    checked: list[None] = []
    released = threading.Barrier(30)

    def wrong() -> Principal | None:
        checked.append(None)
        return None

    def one_try(_: int) -> int:
        released.wait()
        return attempts.try_once("tablet", wrong)[0]

    with ThreadPoolExecutor(max_workers=30) as pool:
        waits = list(pool.map(one_try, range(30)))

    assert len(checked) == 10
    assert waits.count(0) == 10
    assert waits.count(60) == 20


def test_wrong_passphrases_sent_together_are_bounded_through_the_sign_in(
    tmp_path: pathlib.Path,
) -> None:
    with TestClient(
        create_app(household(tmp_path)), follow_redirects=False, headers=SAME_ORIGIN
    ) as client:

        def guess(_: int) -> int:
            return client.post("/sign-in", data={"passphrase": "open sesame"}).status_code

        with ThreadPoolExecutor(max_workers=8) as pool:
            answers = list(pool.map(guess, range(ATTEMPT_LIMIT * 2)))

    assert answers.count(422) == ATTEMPT_LIMIT
    assert answers.count(429) == ATTEMPT_LIMIT


def test_a_restart_keeps_everyone_signed_in(tmp_path: pathlib.Path) -> None:
    settings = household(tmp_path)
    with TestClient(create_app(settings), follow_redirects=False, headers=SAME_ORIGIN) as client:
        came_in = client.post("/sign-in", data={"passphrase": THEIRS})
        token = came_in.cookies[COOKIE]
    with TestClient(create_app(settings), follow_redirects=False, headers=SAME_ORIGIN) as client:
        client.cookies.set(COOKIE, token)
        after = client.get("/parent", headers=PAGE)

    assert after.status_code == 200
    assert (tmp_path / SECRET_NAME).is_file()


def test_the_secret_file_is_whole_or_the_start_stops_by_name(tmp_path: pathlib.Path) -> None:
    """A secret short of the one written is one a stranger could guess, and one with anything
    added is a changed file, so both are refused; the file is read as written. It is the
    owner's alone, and a part left by a start cut short is replaced, not reused."""
    settings = household(tmp_path)
    leftover = tmp_path / f"{SECRET_NAME}.part"
    leftover.write_text("left by a start cut short", encoding="utf-8")
    with TestClient(create_app(settings), headers=SAME_ORIGIN):
        pass
    written = (tmp_path / SECRET_NAME).read_text(encoding="utf-8")

    assert len(written) == 64
    assert set(written) <= set("0123456789abcdef")
    assert not list(tmp_path.glob("*.part"))
    if os.name == "posix":
        assert (tmp_path / SECRET_NAME).stat().st_mode & 0o777 == 0o600
    spoiled_files: list[str | bytes] = [
        "",
        written[:40],
        written.upper(),
        written + "\n",
        " " + written,
        b"\xff" * 64,
    ]
    for spoiled in spoiled_files:
        if isinstance(spoiled, bytes):
            (tmp_path / SECRET_NAME).write_bytes(spoiled)
        else:
            (tmp_path / SECRET_NAME).write_text(spoiled, encoding="utf-8")
        with (
            pytest.raises(UnreadableHouseholdSecret, match=SECRET_NAME),
            TestClient(create_app(settings), headers=SAME_ORIGIN),
        ):
            pass


@pytest.mark.parametrize(
    "elsewhere",
    [
        "https://example.org/",
        "//example.org/",
        "///example.org/",
        "////example.org/path",
        "//[",
        "//\uff0fexample.org/",
        "/\\example.org/",
        "/student/due-this-week\r\nSet-Cookie: x=y",
        "javascript:alert(1)",
        "student/due-this-week",
    ],
)
def test_the_next_path_must_be_on_this_site(tmp_path: pathlib.Path, elsewhere: str) -> None:
    """A return address is read the way a browser reads it: anything that could leave
    the site, break the response, or trip the parser is dropped for her own page."""
    with TestClient(
        create_app(household(tmp_path)), follow_redirects=False, headers=SAME_ORIGIN
    ) as client:
        came_in = client.post("/sign-in", data={"passphrase": HERS, "next": elsewhere})

    assert came_in.headers["location"] == "/student/due-this-week"


@pytest.mark.parametrize("unreadable", ["//[", "//\uff0fexample.org/"])
def test_a_return_address_the_parser_cannot_read_leaves_the_sign_in_whole(
    tmp_path: pathlib.Path, unreadable: str
) -> None:
    """The sign-in page, the wrong-passphrase answer, and the way in all stand: a return
    address that trips the parser is dropped, not raised, and never echoed into the form."""
    with TestClient(
        create_app(household(tmp_path)), follow_redirects=False, headers=SAME_ORIGIN
    ) as client:
        asked = client.get("/sign-in", params={"next": unreadable}, headers=PAGE)
        wrong = client.post("/sign-in", data={"passphrase": "open sesame", "next": unreadable})
        came_in = client.post("/sign-in", data={"passphrase": THEIRS, "next": unreadable})

    assert asked.status_code == 200
    assert 'name="next"' not in asked.text
    assert wrong.status_code == 422
    assert "That passphrase is not one of ours." in wrong.text
    assert 'name="next"' not in wrong.text
    assert came_in.status_code == 303
    assert came_in.headers["location"] == "/parent"


def test_the_sign_in_brings_the_browser_back_to_the_whole_address(
    tmp_path: pathlib.Path,
) -> None:
    wanted = "/student/due-this-week?week=2026-08-24&show_plan=1"
    with TestClient(
        create_app(household(tmp_path)), follow_redirects=False, headers=SAME_ORIGIN
    ) as client:
        sent = client.get(wanted, headers=PAGE)
        asked = client.get(sent.headers["location"], headers=PAGE)
        came_in = client.post("/sign-in", data={"passphrase": HERS, "next": wanted})

    assert sent.status_code == 303
    assert sent.headers["location"] == (
        "/sign-in?next=%2Fstudent%2Fdue-this-week%3Fweek%3D2026-08-24%26show_plan%3D1"
    )
    assert asked.status_code == 200
    assert f'name="next" value="{escape(wanted)}"' in asked.text
    assert came_in.headers["location"] == wanted


# ------------------------------------------------------------------ the bare address


def test_without_a_sign_in_the_bare_address_shows_the_sign_in_and_a_call_is_told_401(
    tmp_path: pathlib.Path,
) -> None:
    """The bare address is a page like any other: a browser is sent to the sign-in, which
    asks for no place to return to, and a JSON call is told 401."""
    with TestClient(
        create_app(household(tmp_path)), follow_redirects=False, headers=SAME_ORIGIN
    ) as client:
        page = client.get("/", headers=PAGE)
        asked = client.get(page.headers["location"], headers=PAGE)
        call = client.get("/")

    assert page.status_code == 303
    assert page.headers["location"] == "/sign-in?next=%2F"
    assert asked.status_code == 200
    assert "<h1>Who is this?</h1>" in asked.text
    assert 'name="next"' not in asked.text
    assert call.status_code == 401
    assert call.json() == {"detail": "Sign in first."}
    for answer in (page, asked, call):
        assert answer.headers["cache-control"] == "no-store"


@pytest.mark.parametrize(
    ("passphrase", "home", "heading"),
    [(HERS, "/student/due-this-week", "My week"), (THEIRS, "/parent", "Family review")],
)
def test_signing_in_from_the_bare_address_lands_at_home(
    tmp_path: pathlib.Path, passphrase: str, home: str, heading: str
) -> None:
    """A return address of the bare address names no page, so the sign-in sends her to
    her week and a parent to the family review, with no stop at the bare address."""
    with TestClient(
        create_app(household(tmp_path)), follow_redirects=False, headers=SAME_ORIGIN
    ) as client:
        came_in = client.post("/sign-in", data={"passphrase": passphrase, "next": "/"})
        landed = client.get(came_in.headers["location"], headers=PAGE)

    assert came_in.status_code == 303
    assert came_in.headers["location"] == home
    assert COOKIE in came_in.cookies
    assert landed.status_code == 200
    assert f"<h1>{heading}</h1>" in landed.text


@pytest.mark.parametrize(
    ("passphrase", "home", "heading"),
    [(HERS, "/student/due-this-week", "My week"), (THEIRS, "/parent", "Family review")],
)
def test_signed_in_the_bare_address_sends_each_person_home(
    tmp_path: pathlib.Path, passphrase: str, home: str, heading: str
) -> None:
    with TestClient(
        create_app(household(tmp_path)), follow_redirects=False, headers=SAME_ORIGIN
    ) as client:
        came_in = client.post("/sign-in", data={"passphrase": passphrase})
        sent = client.get("/", headers=PAGE)
        landed = client.get(sent.headers.get("location", "/"), headers=PAGE)

    assert came_in.status_code == 303
    assert came_in.headers["location"] == home
    assert COOKIE in came_in.cookies
    assert sent.status_code == 303
    assert sent.headers["location"] == home
    assert sent.headers["cache-control"] == "no-store"
    assert landed.status_code == 200
    assert f"<h1>{heading}</h1>" in landed.text


def test_her_press_on_the_bare_address_runs_nothing_and_leaves_her_signed_in(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The gate lets her reach the bare address, which answers a read only. A press from
    this site is told 405 by the router, with no handler run and her sign-in as it was; a
    press from elsewhere is still the gate's 403."""
    sent_home: list[Principal] = []

    def counted(role: Principal) -> str:
        sent_home.append(role)
        return home_of(role)

    with TestClient(
        create_app(household(tmp_path)), follow_redirects=False, headers=SAME_ORIGIN
    ) as client:
        came_in = client.post("/sign-in", data={"passphrase": HERS})
        signed_in = client.cookies.get(COOKIE)
        monkeypatch.setattr(sign_in_routes, "home_of", counted)
        pressed = client.post("/", data={"note": "hi"}, headers=PAGE)
        sent_home_by_the_press = list(sent_home)
        elsewhere = client.post(
            "/", data={"note": "hi"}, headers={**PAGE, "Origin": "http://example.org"}
        )
        kept = client.cookies.get(COOKIE)
        still_hers = client.get("/", headers=PAGE)

    assert came_in.status_code == 303
    assert signed_in is not None
    assert pressed.status_code == 405
    assert pressed.headers["allow"] == "GET"
    assert pressed.headers["cache-control"] == "no-store"
    assert "set-cookie" not in pressed.headers
    assert sent_home_by_the_press == []
    assert elsewhere.status_code == 403
    assert elsewhere.text == ELSEWHERE
    assert elsewhere.headers["cache-control"] == "no-store"
    assert "set-cookie" not in elsewhere.headers
    assert kept == signed_in
    assert still_hers.status_code == 303
    assert still_hers.headers["location"] == "/student/due-this-week"
    assert sent_home == [Principal.STUDENT]


@pytest.mark.parametrize(
    ("passphrase", "wanted"),
    [(HERS, "/student/grades"), (THEIRS, "/student/grades"), (THEIRS, "/parent/grades")],
)
def test_a_return_address_naming_a_page_is_followed(
    tmp_path: pathlib.Path, passphrase: str, wanted: str
) -> None:
    with TestClient(
        create_app(household(tmp_path)), follow_redirects=False, headers=SAME_ORIGIN
    ) as client:
        came_in = client.post("/sign-in", data={"passphrase": passphrase, "next": wanted})

    assert came_in.status_code == 303
    assert came_in.headers["location"] == wanted


def test_with_the_sign_in_off_the_bare_address_goes_to_her_week() -> None:
    """With the sign-in off nobody is known, and the bare address goes where the masthead's
    brand does: her week."""
    with browser() as client:
        sent = client.get("/", headers=PAGE)
        landed = client.get(sent.headers.get("location", "/"), headers=PAGE)

    assert sent.status_code == 303
    assert sent.headers["location"] == "/student/due-this-week"
    assert landed.status_code == 200
    assert "<h1>My week</h1>" in landed.text


def test_with_no_passphrases_nothing_asks(tmp_path: pathlib.Path) -> None:
    open_settings = fixture_settings(
        BLOSSOM_TODAY="2026-08-19",
        BLOSSOM_DATABASE_PATH=str(tmp_path / "blossom.sqlite3"),
        BLOSSOM_CHECKPOINT_PATH=str(tmp_path / "checkpoints.sqlite3"),
        BLOSSOM_TRACE_PATH=str(tmp_path / "traces.sqlite3"),
    )
    with TestClient(
        create_app(open_settings), follow_redirects=False, headers=SAME_ORIGIN
    ) as client:
        hers = client.get("/student/due-this-week", headers=PAGE)
        theirs = client.get("/parent", headers=PAGE)
        sign_in = client.get("/sign-in", headers=PAGE)
        elsewhere = client.post(
            "/parent/grades/add/review", data={"report_text": "a report"}, headers=PAGE
        )
    with TestClient(
        create_app(open_settings),
        base_url="http://127.0.0.1:8781",
        follow_redirects=False,
        headers={"Origin": "http://127.0.0.1:8781"},
        client=("127.0.0.1", 50000),
    ) as here:
        paste_page = here.get("/parent/grades/add", headers=PAGE)

    assert hers.status_code == 200
    assert theirs.status_code == 200
    assert ">Sign out<" not in hers.text
    assert sign_in.status_code == 303
    assert elsewhere.status_code == 403
    assert paste_page.status_code == 200
    assert not (tmp_path / SECRET_NAME).exists()


def test_with_no_passphrases_the_first_grade_review_makes_the_secret(
    tmp_path: pathlib.Path,
) -> None:
    open_settings = fixture_settings(
        BLOSSOM_TODAY="2026-08-19",
        BLOSSOM_DATABASE_PATH=str(tmp_path / "blossom.sqlite3"),
        BLOSSOM_CHECKPOINT_PATH=str(tmp_path / "checkpoints.sqlite3"),
        BLOSSOM_TRACE_PATH=str(tmp_path / "traces.sqlite3"),
    )
    report = (FIXTURES / "grade_report.md").read_text(encoding="utf-8")
    with TestClient(
        create_app(open_settings),
        base_url="http://localhost:8781",
        follow_redirects=False,
        headers={"Origin": "http://localhost:8781"},
        client=("127.0.0.1", 50000),
    ) as here:
        reviewed = here.post(
            "/parent/grades/add/review", data={"report_text": report}, headers=PAGE
        )
        signing = here.get("/sign-in", headers=PAGE)

    assert reviewed.status_code == 200
    assert (tmp_path / SECRET_NAME).exists()
    assert signing.status_code == 303


# ------------------------------------------------------------------ the week, for whoever reads


def nav_of(page: str) -> str:
    return page.split('<nav class="places"', 1)[1].split("</nav>", 1)[0]


def test_the_week_in_the_navigation_is_named_for_whoever_reads(tmp_path: pathlib.Path) -> None:
    """The week is hers. She reads it as her own; a parent reads it as hers on every page,
    her pages as well as the family's. Which section the page is in decides only which link
    is marked current."""
    with TestClient(
        create_app(household(tmp_path)), follow_redirects=False, headers=SAME_ORIGIN
    ) as client:
        client.post("/sign-in", data={"passphrase": HERS})
        hers = client.get("/student/due-this-week", headers=PAGE)
        her_notes = client.get("/student/homework-notes", headers=PAGE)
        client.post("/sign-out")
        client.post("/sign-in", data={"passphrase": THEIRS})
        theirs_on_her_week = client.get("/student/due-this-week", headers=PAGE)
        theirs_on_her_notes = client.get("/student/homework-notes", headers=PAGE)
        theirs = client.get("/parent", headers=PAGE)

    for page in (hers, her_notes):
        assert page.status_code == 200
        assert ">My week</a>" in nav_of(page.text)
        assert "Student week" not in nav_of(page.text)
    for page in (theirs_on_her_week, theirs_on_her_notes, theirs):
        assert page.status_code == 200
        assert ">Student week</a>" in nav_of(page.text)
        assert "My week" not in nav_of(page.text)
    assert '<a href="/student/due-this-week" aria-current="page">Student week</a>' in nav_of(
        theirs_on_her_week.text
    )
    assert '<a href="/parent" aria-current="page">Family review</a>' in nav_of(theirs.text)


def test_with_the_sign_in_off_the_week_is_named_by_the_section() -> None:
    """With the sign-in off nobody is known, so her pages name the week as hers to her and
    the family's pages name it as a parent reads it, as before."""
    with browser() as client:
        week = client.get("/student/due-this-week", headers=PAGE)
        review = client.get("/parent", headers=PAGE)

    assert week.status_code == 200
    assert ">My week</a>" in nav_of(week.text)
    assert review.status_code == 200
    assert ">Student week</a>" in nav_of(review.text)


def test_her_week_is_headed_for_whoever_reads(tmp_path: pathlib.Path) -> None:
    """Her week's heading and its title name the week as the navigation does: her own to her,
    hers to a parent, and her own with the sign-in off, since the page is in her section."""
    with TestClient(
        create_app(household(tmp_path)), follow_redirects=False, headers=SAME_ORIGIN
    ) as client:
        client.post("/sign-in", data={"passphrase": HERS})
        hers = client.get("/student/due-this-week", headers=PAGE)
        client.post("/sign-out")
        client.post("/sign-in", data={"passphrase": THEIRS})
        theirs = client.get("/student/due-this-week", headers=PAGE)
    with browser() as client:
        nobody_known = client.get("/student/due-this-week", headers=PAGE)

    for page in (hers, nobody_known):
        assert page.status_code == 200
        assert "<title>Blossom - My week</title>" in page.text
        assert "<h1>My week</h1>" in page.text
        assert "Student week" not in page.text
    assert theirs.status_code == 200
    assert "<title>Blossom - Student week</title>" in theirs.text
    assert "<h1>Student week</h1>" in theirs.text
    assert "My week" not in theirs.text
