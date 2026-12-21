# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Gerardo Bodegas Martinez
"""Tests for the evening reminder's schedule rule: its constants, the days off a household
names, and the one function that says what a tick of the schedule does. Everything here is
a function of what it is given, so no test builds an application, a store or a clock."""

from dataclasses import replace
from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

import pytest

from blossom import check_in_schedule
from blossom.check_in_schedule import DayFacts, DaysOff, Step, days_off, step

EASTERN = ZoneInfo("America/New_York")
PACIFIC = ZoneInfo("America/Los_Angeles")
MONDAY = date(2026, 12, 21)
"""A school day in winter."""
HOUSEHOLD = DayFacts(
    feature_on=True,
    launch="household",
    days_off=DaysOff(),
    evaluated_today=False,
    hand_overs_today=0,
    last_refusal=None,
    retried_today=False,
)
"""A household's own start on a day with nothing evaluated and nothing handed over."""


def at(clock: str, *, day: date = MONDAY, zone: ZoneInfo = EASTERN) -> datetime:
    """``clock`` on ``day`` in ``zone``, as the household's aware local time."""
    return datetime.combine(day, time.fromisoformat(clock), tzinfo=zone)


def test_the_constants_are_the_evening_the_household_was_promised() -> None:
    evening = (check_in_schedule.OPENS, check_in_schedule.CLOSES, check_in_schedule.EXPIRES)
    assert evening == (time(17, 30), time(18, 30), time(19, 0))
    assert check_in_schedule.TICK_SECONDS == 30
    assert check_in_schedule.RETRY_WAIT_SECONDS == 300
    assert check_in_schedule.MOST_HAND_OVERS == 2
    assert check_in_schedule.MOST_DAYS_OFF_PARTS == 200
    assert (check_in_schedule.HOUSEHOLD, check_in_schedule.PRIVATE_CHECK) == (
        "household",
        "private-check",
    )


def test_the_steps_are_a_closed_list() -> None:
    assert {member.name for member in Step} == {
        "OFF",
        "HELD",
        "WEEKEND",
        "DAY_OFF",
        "WAIT",
        "EVALUATE",
        "RETRY",
        "WINDOW_MISSED",
        "HANDED_OVER",
        "DONE",
    }


@pytest.mark.parametrize("zone", [EASTERN, PACIFIC])
@pytest.mark.parametrize(
    ("clock", "expected"),
    [
        ("00:00:00", Step.WAIT),
        ("17:29:59", Step.WAIT),
        ("17:29:59.999999", Step.WAIT),
        ("17:30:00", Step.EVALUATE),
        ("18:27:00", Step.EVALUATE),
        ("18:29:59", Step.EVALUATE),
        ("18:29:59.999999", Step.EVALUATE),
        ("18:30:00", Step.WINDOW_MISSED),
        ("19:00:00", Step.WINDOW_MISSED),
        ("23:59:59", Step.WINDOW_MISSED),
    ],
)
def test_a_household_start_evaluates_at_once_inside_the_window_and_never_outside_it(
    zone: ZoneInfo, clock: str, expected: Step
) -> None:
    """The window opens at 17:30:00 and closes at 18:30:00 household time. A start at 18:27
    evaluates at 18:27; one at 18:30:00 or later has missed the window."""
    assert step(at(clock, zone=zone), HOUSEHOLD) is expected


@pytest.mark.parametrize(
    ("zone", "opens_utc"),
    [
        (EASTERN, datetime(2026, 3, 6, 22, 30, tzinfo=UTC)),
        (EASTERN, datetime(2026, 3, 9, 21, 30, tzinfo=UTC)),
        (EASTERN, datetime(2026, 10, 30, 21, 30, tzinfo=UTC)),
        (EASTERN, datetime(2026, 11, 2, 22, 30, tzinfo=UTC)),
        (PACIFIC, datetime(2026, 3, 7, 1, 30, tzinfo=UTC)),
        (PACIFIC, datetime(2026, 3, 10, 0, 30, tzinfo=UTC)),
        (PACIFIC, datetime(2026, 10, 31, 0, 30, tzinfo=UTC)),
        (PACIFIC, datetime(2026, 11, 3, 1, 30, tzinfo=UTC)),
    ],
)
def test_the_window_keeps_household_time_on_the_school_days_around_each_clock_change(
    zone: ZoneInfo, opens_utc: datetime
) -> None:
    """The Friday before and the Monday after the clocks change in March and in November:
    the window opens at 17:30 on the household's wall clock and closes an hour later,
    whatever that instant is elsewhere."""
    second = timedelta(seconds=1)
    closes_utc = opens_utc + timedelta(hours=1)

    assert step((opens_utc - second).astimezone(zone), HOUSEHOLD) is Step.WAIT
    assert step(opens_utc.astimezone(zone), HOUSEHOLD) is Step.EVALUATE
    assert step((closes_utc - second).astimezone(zone), HOUSEHOLD) is Step.EVALUATE
    assert step(closes_utc.astimezone(zone), HOUSEHOLD) is Step.WINDOW_MISSED
    assert opens_utc.astimezone(zone).time() == time(17, 30)


@pytest.mark.parametrize("clock", ["09:00:00", "17:30:00", "18:00:00", "18:30:00", "21:00:00"])
@pytest.mark.parametrize(
    "day", [date(2026, 12, 19), date(2026, 12, 20), date(2026, 3, 8), date(2026, 11, 1)]
)
def test_a_saturday_or_a_sunday_is_the_weekend_at_any_hour(day: date, clock: str) -> None:
    """The two days the clocks change are Sundays, so they are the weekend too."""
    for zone in (EASTERN, PACIFIC):
        assert step(at(clock, day=day, zone=zone), HOUSEHOLD) is Step.WEEKEND


@pytest.mark.parametrize(
    ("day", "expected"),
    [
        (date(2026, 12, 18), Step.EVALUATE),
        (date(2026, 12, 21), Step.DAY_OFF),
        (date(2026, 12, 24), Step.DAY_OFF),
        (date(2027, 1, 1), Step.DAY_OFF),
        (date(2027, 1, 4), Step.EVALUATE),
        (date(2027, 1, 18), Step.DAY_OFF),
        (date(2027, 1, 19), Step.EVALUATE),
        (date(2026, 12, 26), Step.WEEKEND),
    ],
)
def test_a_day_off_stops_the_evaluation_on_a_single_day_and_at_both_ends_of_a_range(
    day: date, expected: Step
) -> None:
    """The first and the last day of a range are off, the school days either side are not,
    and a weekend inside a range is still the weekend."""
    facts = replace(HOUSEHOLD, days_off=days_off("2026-12-21:2027-01-01,2027-01-18"))

    assert step(at("17:45:00", day=day), facts) is expected
    assert step(at("17:45:00", day=day, zone=PACIFIC), facts) is expected


@pytest.mark.parametrize("clock", ["09:00:00", "17:30:00", "18:27:00", "18:30:00", "23:00:00"])
@pytest.mark.parametrize("launch", ["private-check", None, "", "Household", "house hold", "apple"])
def test_any_launch_but_the_households_own_is_held_and_never_evaluates(
    launch: str | None, clock: str
) -> None:
    """A private deployment check, a start that gave no launch mode, and one that gave any
    other word are held at every hour, on a school day, with nothing handed over yet."""
    for facts in (
        replace(HOUSEHOLD, launch=launch),
        replace(HOUSEHOLD, launch=launch, hand_overs_today=1, last_refusal=at("17:30:00")),
    ):
        assert step(at(clock), facts) is Step.HELD
        assert step(at(clock, day=date(2026, 12, 19)), facts) is Step.HELD


def test_with_the_check_in_off_nothing_is_asked_of_the_day() -> None:
    for launch in ("household", "private-check", None):
        facts = replace(HOUSEHOLD, feature_on=False, launch=launch)
        assert step(at("17:45:00"), facts) is Step.OFF


@pytest.mark.parametrize(
    ("clock", "expected"),
    [
        ("17:00:00", Step.WAIT),
        ("17:45:00", Step.DONE),
        ("18:29:59", Step.DONE),
        ("18:30:00", Step.DONE),
        ("22:00:00", Step.DONE),
    ],
)
def test_a_day_this_process_evaluated_is_done_and_never_missed(clock: str, expected: Step) -> None:
    assert step(at(clock), replace(HOUSEHOLD, evaluated_today=True)) is expected


@pytest.mark.parametrize(
    ("refused_at", "clock", "expected"),
    [
        ("17:30:00", "17:30:01", Step.WAIT),
        ("17:30:00", "17:34:59", Step.WAIT),
        ("17:30:00", "17:35:00", Step.RETRY),
        ("17:30:00", "18:29:59", Step.RETRY),
        ("17:30:00", "18:30:00", Step.DONE),
        ("18:24:59", "18:29:59", Step.RETRY),
        ("18:25:00", "18:29:59", Step.WAIT),
        ("18:27:00", "18:28:00", Step.WAIT),
        ("18:27:00", "18:29:59", Step.WAIT),
        ("18:27:00", "18:32:00", Step.DONE),
        ("18:27:00", "18:45:00", Step.DONE),
    ],
)
@pytest.mark.parametrize("evaluated", [True, False])
def test_a_refused_reminder_is_tried_again_after_five_minutes_and_only_inside_the_window(
    evaluated: bool, refused_at: str, clock: str, expected: Step
) -> None:
    """The facts are the kept sends', so the answer is the same in the process that was
    refused and in one started since: a refusal at 18:27 is never tried again, because
    300 seconds later the window has closed."""
    facts = replace(
        HOUSEHOLD,
        evaluated_today=evaluated,
        hand_overs_today=1,
        last_refusal=at(refused_at),
    )

    assert step(at(clock), facts) is expected


def test_the_wait_after_a_refusal_is_real_seconds_whatever_zone_the_refusal_is_written_in() -> None:
    refused = at("17:40:00", zone=PACIFIC)
    facts = replace(HOUSEHOLD, hand_overs_today=1, last_refusal=refused.astimezone(UTC))

    assert step(at("17:44:59", zone=PACIFIC), facts) is Step.WAIT
    assert step(at("17:45:00", zone=PACIFIC), facts) is Step.RETRY


def test_a_refusal_stamped_after_the_tick_waits() -> None:
    """A clock set back between the refusal and the tick reads as less than five minutes."""
    facts = replace(HOUSEHOLD, hand_overs_today=1, last_refusal=at("18:10:00"))

    assert step(at("17:50:00"), facts) is Step.WAIT


@pytest.mark.parametrize("evaluated", [True, False])
@pytest.mark.parametrize(
    "clock", ["17:35:00", "17:40:00", "18:00:00", "18:29:59", "18:30:00", "20:00:00"]
)
def test_one_evaluation_of_the_retry_is_the_last_of_the_process(
    evaluated: bool, clock: str
) -> None:
    """A retry that handed nothing over, because the rule said no by then, is not asked for
    again at the next tick."""
    facts = replace(
        HOUSEHOLD,
        evaluated_today=evaluated,
        hand_overs_today=1,
        last_refusal=at("17:30:00"),
        retried_today=True,
    )

    assert step(at(clock), facts) is Step.DONE


@pytest.mark.parametrize("hand_overs", [2, 3, 50])
@pytest.mark.parametrize("refused", [True, False])
@pytest.mark.parametrize("evaluated", [True, False])
@pytest.mark.parametrize("retried", [True, False])
@pytest.mark.parametrize("clock", ["17:30:00", "17:40:00", "18:29:59", "18:30:00"])
def test_there_is_never_a_third_hand_over(
    hand_overs: int, refused: bool, evaluated: bool, retried: bool, clock: str
) -> None:
    """Two hand-overs end the day, whether the second was refused as well, and whether this
    process made them or one before it did."""
    facts = replace(
        HOUSEHOLD,
        evaluated_today=evaluated,
        hand_overs_today=hand_overs,
        last_refusal=at("17:30:00") if refused else None,
        retried_today=retried,
    )

    assert step(at(clock), facts) is Step.DONE


@pytest.mark.parametrize(
    ("evaluated", "clock", "expected"),
    [
        (False, "17:31:00", Step.HANDED_OVER),
        (False, "18:29:59", Step.HANDED_OVER),
        (True, "17:31:00", Step.DONE),
        (True, "18:29:59", Step.DONE),
        (False, "18:30:00", Step.DONE),
        (True, "18:30:00", Step.DONE),
        (False, "17:00:00", Step.WAIT),
    ],
)
def test_a_hand_over_that_was_not_refused_is_never_followed_by_another(
    evaluated: bool, clock: str, expected: Step
) -> None:
    """A reminder that was accepted, or whose answer never came, counts as sent. A process
    started since is told so once, and no step asks for an evaluation or a retry."""
    facts = replace(HOUSEHOLD, evaluated_today=evaluated, hand_overs_today=1, last_refusal=None)

    assert step(at(clock), facts) is expected


def test_no_combination_of_facts_hands_over_outside_the_window_or_past_the_limit() -> None:
    """Every combination of the facts at every boundary: an evaluation or a retry is asked
    for only by a household start, with the check-in on, on a school day that is not off,
    from 17:30:00 to 18:29:59, and with fewer than two hand-overs."""
    off = days_off("2026-12-22")
    sending = {Step.EVALUATE, Step.RETRY}
    asked = 0
    for day in (MONDAY, date(2026, 12, 22), date(2026, 12, 19)):
        for clock in ("17:29:59", "17:30:00", "17:35:00", "18:29:59", "18:30:00"):
            for feature_on in (True, False):
                for launch in ("household", "private-check", None, "other"):
                    for evaluated in (True, False):
                        for hand_overs in (0, 1, 2, 3):
                            for refusal in (None, at("17:30:00", day=day)):
                                for retried in (True, False):
                                    now = at(clock, day=day)
                                    facts = DayFacts(
                                        feature_on=feature_on,
                                        launch=launch,
                                        days_off=off,
                                        evaluated_today=evaluated,
                                        hand_overs_today=hand_overs,
                                        last_refusal=refusal,
                                        retried_today=retried,
                                    )
                                    if step(now, facts) not in sending:
                                        continue
                                    asked += 1
                                    assert feature_on
                                    assert launch == "household"
                                    assert day == MONDAY
                                    assert time(17, 30) <= now.time() < time(18, 30)
                                    assert hand_overs < 2
                                    if step(now, facts) is Step.RETRY:
                                        assert hand_overs == 1
                                        assert refusal is not None
                                        assert not retried
                                        assert now - refusal >= timedelta(seconds=300)
                                    else:
                                        assert hand_overs == 0
                                        assert not evaluated
    assert asked == 3 * 2 * 2 + 2 * 2


def test_a_time_without_a_zone_is_refused() -> None:
    with pytest.raises(ValueError, match="zone"):
        step(datetime(2026, 12, 21, 17, 45), HOUSEHOLD)  # noqa: DTZ001
    naive = replace(
        HOUSEHOLD,
        hand_overs_today=1,
        last_refusal=datetime(2026, 12, 21, 17, 30),  # noqa: DTZ001
    )
    with pytest.raises(ValueError, match="zone"):
        step(at("17:45:00"), naive)


def test_days_off_are_dates_and_ranges_joined_by_commas() -> None:
    off = days_off("2026-12-21:2027-01-01,2027-01-18,2027-02-15:2027-02-15")

    assert off == DaysOff(
        (
            (date(2026, 12, 21), date(2027, 1, 1)),
            (date(2027, 1, 18), date(2027, 1, 18)),
            (date(2027, 2, 15), date(2027, 2, 15)),
        )
    )
    assert [off.holds(day) for day in (date(2026, 12, 20), date(2026, 12, 21))] == [False, True]
    assert [off.holds(day) for day in (date(2027, 1, 1), date(2027, 1, 2))] == [True, False]
    assert [off.holds(date(2027, 1, day)) for day in (17, 18, 19)] == [False, True, False]
    assert off.holds(date(2027, 2, 15))


def test_no_days_off_is_the_blank_value_and_holds_no_day() -> None:
    assert days_off("") == DaysOff() == DaysOff(())
    assert not DaysOff().holds(MONDAY)


def test_days_off_are_a_frozen_value() -> None:
    off = days_off("2026-12-21")
    with pytest.raises(AttributeError):
        off.spans = ()  # type: ignore[misc]
    assert hash(off) == hash(days_off("2026-12-21"))


@pytest.mark.parametrize(
    ("text", "rule"),
    [
        (" ", "part 1"),
        ("2026-12-21,", "part 2"),
        (",2026-12-21", "part 1"),
        ("2026-12-21,,2027-01-18", "part 2"),
        ("2026-12-21, 2027-01-18", "part 2"),
        ("20261221", "part 1"),
        ("2026-W52-1", "part 1"),
        ("2026-12-32", "part 1"),
        ("2026-02-30", "part 1"),
        ("21-12-2026", "part 1"),
        ("2026-12-21T00:00", "part 1"),
        ("monday", "part 1"),
        ("2026-12-21:", "part 1"),
        (":2026-12-21", "part 1"),
        ("2026-12-21:2027-01-01:2027-01-02", "part 1"),
        ("2026-12-21-2027-01-01", "part 1"),
        ("2027-01-18,2027-01-01:2026-12-21", "part 2"),
        ("2026-12-21;2027-01-18", "part 1"),
    ],
)
def test_a_part_that_is_not_a_date_or_a_range_in_order_is_refused_by_its_place(
    text: str, rule: str
) -> None:
    with pytest.raises(ValueError, match=rule) as refused:
        days_off(text)
    assert "ISO date" in str(refused.value)


def test_two_hundred_parts_are_taken_and_one_more_is_refused() -> None:
    assert len(days_off(",".join(["2026-12-21"] * 200)).spans) == 200
    with pytest.raises(ValueError, match="200"):
        days_off(",".join(["2026-12-21"] * 201))
