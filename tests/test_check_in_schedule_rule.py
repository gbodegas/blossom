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


# The evening as three instants, and the rule asked against an evening that is carried.

MONDAY_OPENS_EASTERN = datetime(2026, 12, 21, 22, 30, tzinfo=UTC)
"""17:30 on the Monday in New York, as an instant."""
MONDAY_OPENS_PACIFIC = datetime(2026, 12, 22, 1, 30, tzinfo=UTC)
"""17:30 on the Monday in Los Angeles, as an instant."""
MICROSECOND = timedelta(microseconds=1)


def evening(zone: ZoneInfo = EASTERN, day: date = MONDAY) -> "check_in_schedule.Window":
    """The evening of ``day`` in ``zone``."""
    return check_in_schedule.window_on(day, zone)


def kept_row(
    answer: str,
    *,
    window: "check_in_schedule.Window | None" = None,
    handed_at: datetime | None = None,
    at_: datetime = MONDAY_OPENS_EASTERN,
) -> "check_in_schedule.HandOver":
    """One kept reminder as the schedule is told of it."""
    return check_in_schedule.HandOver(at_, answer, window=window, handed_at=handed_at)


def scheduled(
    attempt: str,
    *,
    window: "check_in_schedule.Window | None" = None,
    settled: bool = False,
    retried: bool = False,
    refused_at: datetime | None = None,
) -> "check_in_schedule.Scheduled":
    """An attempt the tick hands on, for the Monday."""
    return check_in_schedule.Scheduled(
        MONDAY,
        evening() if window is None else window,
        check_in_schedule.Attempt(attempt),
        check_in_schedule.Before(settled=settled, retried=retried),
        refused_at,
    )


@pytest.mark.parametrize("zone", [EASTERN, PACIFIC])
@pytest.mark.parametrize(
    "day", [date(2026, 3, 8), date(2026, 11, 1), date(2026, 3, 9), date(2026, 12, 21)]
)
def test_the_evening_of_a_date_is_three_instants_at_household_time(
    zone: ZoneInfo, day: date
) -> None:
    """On the two days the clocks change, the day after one and a winter day: the evening
    opens at 17:30, closes at 18:30 and expires at 19:00 on the household's wall clock."""
    window = check_in_schedule.window_on(day, zone)

    local = [
        moment.astimezone(zone) for moment in (window.opens_at, window.closes_at, window.expires_at)
    ]
    assert [moment.time() for moment in local] == [time(17, 30), time(18, 30), time(19, 0)]
    assert {moment.date() for moment in local} == {day}
    assert window.closes_at - window.opens_at == timedelta(hours=1)
    assert window.expires_at - window.closes_at == timedelta(minutes=30)


def test_a_reading_is_one_instant_its_household_day_and_the_evening_of_its_real_date() -> None:
    """The day is the instant's date in the household's zone unless a day is handed in, as a
    pinned clock's is; the evening is always the one of the instant's real local date."""
    instant = MONDAY_OPENS_PACIFIC + timedelta(minutes=5)

    plain = check_in_schedule.reading_at(instant, PACIFIC)
    pinned = check_in_schedule.reading_at(instant, PACIFIC, day=date(2026, 12, 19))

    assert (plain.instant, plain.day, plain.window) == (instant, MONDAY, evening(PACIFIC))
    assert (pinned.instant, pinned.day, pinned.window) == (
        instant,
        date(2026, 12, 19),
        evening(PACIFIC),
    )
    assert check_in_schedule.reading_at(instant, EASTERN).window == evening(EASTERN)
    with pytest.raises(ValueError, match="zone"):
        check_in_schedule.reading_at(datetime(2026, 12, 21, 17, 45), EASTERN)  # noqa: DTZ001


@pytest.mark.parametrize(
    ("kept_in", "opens", "asked_in"),
    [(EASTERN, MONDAY_OPENS_EASTERN, PACIFIC), (PACIFIC, MONDAY_OPENS_PACIFIC, EASTERN)],
)
@pytest.mark.parametrize(
    ("after_the_refusal", "expected"),
    [
        (timedelta(seconds=299, microseconds=999999), Step.WAIT),
        (timedelta(seconds=300), Step.RETRY),
        (timedelta(hours=1) - MICROSECOND, Step.RETRY),
        (timedelta(hours=1), Step.DONE),
    ],
)
def test_a_retry_is_judged_against_the_evening_it_was_kept_with_in_either_zone(
    kept_in: ZoneInfo,
    opens: datetime,
    asked_in: ZoneInfo,
    after_the_refusal: timedelta,
    expected: Step,
) -> None:
    """A reminder refused at the opening, kept with its evening in one zone, and asked about
    by a process whose zone is the other: the wait and the close are the kept instants',
    whatever the asking process's wall clock says."""
    facts = replace(
        HOUSEHOLD,
        hand_overs_today=1,
        last_refusal=opens,
        day=MONDAY,
        window=evening(kept_in),
    )

    assert step((opens + after_the_refusal).astimezone(asked_in), facts) is expected


def test_the_close_decides_before_the_wait_after_a_refusal() -> None:
    """A refusal handed over at 18:27 is under five minutes old at 18:30:00 and the evening
    is closed: the answer is the closed one."""
    refused = at("18:27:00")
    facts = replace(
        HOUSEHOLD, hand_overs_today=1, last_refusal=refused, day=MONDAY, window=evening()
    )

    assert step(at("18:29:59.999999"), facts) is Step.WAIT
    assert step(at("18:30:00"), facts) is Step.DONE
    assert step(at("18:30:00"), replace(HOUSEHOLD, day=MONDAY, window=evening())) is (
        Step.WINDOW_MISSED
    )


@pytest.mark.parametrize(
    ("day", "evaluated", "expected"),
    [
        (MONDAY, False, Step.WINDOW_MISSED),
        (MONDAY, True, Step.DONE),
        (date(2026, 12, 19), False, Step.WEEKEND),
        (date(2026, 12, 24), False, Step.DAY_OFF),
    ],
)
def test_a_day_handed_in_is_the_day_asked_about_and_its_evening_is_not_moved(
    day: date, evaluated: bool, expected: Step
) -> None:
    """A pinned Monday met on the real Tuesday at 17:31: the weekend and the days off are
    asked of the day handed in, and Monday's evening is closed. Tuesday's is never used."""
    facts = replace(
        HOUSEHOLD,
        evaluated_today=evaluated,
        days_off=days_off("2026-12-24"),
        day=day,
        window=evening(),
    )

    assert step(at("17:31:00", day=date(2026, 12, 22)), facts) is expected
    assert step(at("17:29:59", day=MONDAY), replace(facts, day=MONDAY)) is Step.WAIT


def test_an_evening_without_a_zone_is_refused() -> None:
    naive = check_in_schedule.Window(
        datetime(2026, 12, 21, 17, 30),  # noqa: DTZ001
        datetime(2026, 12, 21, 18, 30),  # noqa: DTZ001
        datetime(2026, 12, 21, 19, 0),  # noqa: DTZ001
    )
    with pytest.raises(ValueError, match="zone"):
        step(at("17:45:00"), replace(HOUSEHOLD, day=MONDAY, window=naive))


def test_the_attempts_are_a_closed_list_and_the_carried_values_are_frozen() -> None:
    assert {member.name for member in check_in_schedule.Attempt} == {"FIRST", "RETRY"}
    carried = scheduled("retry", refused_at=MONDAY_OPENS_EASTERN)
    assert carried.not_before == MONDAY_OPENS_EASTERN + timedelta(seconds=300)
    assert scheduled("first").not_before is None
    assert check_in_schedule.Unhanded(Step.WAIT).step is Step.WAIT
    for value, name in (
        (carried, "day"),
        (carried.window, "closes_at"),
        (carried.before, "settled"),
        (check_in_schedule.Unhanded(Step.DONE), "step"),
    ):
        with pytest.raises(AttributeError):
            setattr(value, name, None)


def test_the_kept_reminders_choose_the_evening_and_the_facts() -> None:
    """Listed newest first. The first scheduled reminder kept for the day gives the evening,
    whatever the zone is at the time of asking; with none, the evening handed in stands.
    Every kept reminder is a hand-over. Only the newest gives a refusal's time, and only
    when it was scheduled, refused and has the time it was handed over."""
    fallback, other = evening(PACIFIC), evening(EASTERN)
    handed = MONDAY_OPENS_EASTERN + timedelta(seconds=4)
    refused = kept_row("refused", window=other, handed_at=handed)
    cases = [
        ([], (fallback, 0, None)),
        ([refused], (other, 1, handed)),
        ([kept_row("accepted", window=other, handed_at=handed)], (other, 1, None)),
        ([kept_row("unknown", window=other)], (other, 1, None)),
        ([kept_row("refused", window=other)], (other, 1, None)),
        ([kept_row("refused", handed_at=handed)], (fallback, 1, None)),
        ([kept_row("refused")], (fallback, 1, None)),
        ([refused, kept_row("refused")], (other, 2, handed)),
        ([kept_row("refused", window=fallback, handed_at=handed), refused], (other, 2, handed)),
    ]

    for rows, expected in cases:
        chosen = check_in_schedule.selected(rows, fallback)
        assert (chosen.window, chosen.made, chosen.refused_at) == expected


@pytest.mark.parametrize(
    ("carried", "clock", "day", "rows", "expected"),
    [
        ("first", "17:30:00", MONDAY, "none", None),
        ("first", "18:29:59.999999", MONDAY, "none", None),
        ("first", "18:30:00", MONDAY, "none", Step.WINDOW_MISSED),
        ("first settled", "18:30:00", MONDAY, "none", Step.DONE),
        ("first", "17:29:59", MONDAY, "none", Step.WAIT),
        ("first", "17:40:00", MONDAY, "accepted", Step.HANDED_OVER),
        ("first", "17:40:00", MONDAY, "unknown", Step.HANDED_OVER),
        ("first", "17:40:00", MONDAY, "manual", Step.HANDED_OVER),
        ("first", "17:40:00", MONDAY, "refused", Step.RETRY),
        ("first", "17:31:00", MONDAY, "refused", Step.WAIT),
        ("first", "17:40:00", MONDAY, "two", Step.DONE),
        ("first", "17:31:00", date(2026, 12, 22), "none", Step.WINDOW_MISSED),
        ("first", "17:31:00", date(2026, 12, 22), "accepted", Step.DONE),
        ("first", "17:31:00", date(2026, 12, 18), "none", Step.WAIT),
        ("retry", "17:35:00", MONDAY, "refused", None),
        ("retry", "18:29:59.999999", MONDAY, "refused", None),
        ("retry", "17:34:59.999999", MONDAY, "refused", Step.WAIT),
        ("retry", "18:30:00", MONDAY, "refused", Step.DONE),
        ("retry", "17:40:00", MONDAY, "refused later", Step.WAIT),
        ("retry", "17:40:00", MONDAY, "refused elsewhere", Step.WAIT),
        ("retry", "18:30:00", MONDAY, "refused elsewhere", Step.WAIT),
        ("retry", "17:40:00", MONDAY, "two", Step.DONE),
        ("retry", "17:40:00", date(2026, 12, 22), "refused", Step.DONE),
        ("retry", "17:40:00", date(2026, 12, 18), "refused", Step.WAIT),
    ],
)
def test_under_the_lock_an_attempt_goes_on_only_over_the_facts_it_was_started_on(
    carried: str, clock: str, day: date, rows: str, expected: Step | None
) -> None:
    """The reading under the lock and the reminders read again there. ``None`` lets the
    attempt go on. A first attempt needs no kept reminder and its evening open; a retry
    needs exactly the one refused reminder it was started on, with the same hand-over time
    and the same evening, five minutes old and its evening open. Kept reminders that
    differ are compared before the carried evening is asked, so a close that belongs to
    replaced facts settles nothing; a day that moved on ends the attempt, and one that
    moved back waits."""
    window = evening()
    refused_at = window.opens_at
    refused = kept_row("refused", window=window, handed_at=refused_at)
    kept = {
        "none": [],
        "accepted": [kept_row("accepted", window=window, handed_at=refused_at)],
        "unknown": [kept_row("unknown", window=window)],
        "manual": [kept_row("refused")],
        "refused": [refused],
        "refused later": [replace(refused, handed_at=refused_at + timedelta(seconds=1))],
        "refused elsewhere": [replace(refused, window=evening(PACIFIC))],
        "two": [kept_row("refused", window=window, handed_at=at("17:36:00")), refused],
    }[rows]
    attempt = (
        scheduled("retry", refused_at=refused_at, settled=True)
        if carried == "retry"
        else scheduled("first", settled=carried == "first settled")
    )

    found = check_in_schedule.at_the_lock(attempt, at(clock, day=MONDAY), day, kept)

    assert found is expected


@pytest.mark.parametrize(
    ("carried", "refused", "clock", "day", "expected"),
    [
        ("first", None, "17:30:00", MONDAY, None),
        ("first", None, "18:29:59.999999", MONDAY, None),
        ("first", None, "18:30:00", MONDAY, Step.WINDOW_MISSED),
        ("first", None, "18:30:01", MONDAY, Step.WINDOW_MISSED),
        ("first", None, "17:29:59", MONDAY, Step.WAIT),
        ("first", None, "17:45:00", date(2026, 12, 22), Step.WINDOW_MISSED),
        ("first", None, "17:45:00", date(2026, 12, 18), Step.WAIT),
        ("retry", "17:30:04", "17:35:04", MONDAY, None),
        ("retry", "17:30:04", "17:35:03.999999", MONDAY, Step.WAIT),
        ("retry", "18:24:59", "18:29:59", MONDAY, None),
        ("retry", "18:24:59", "18:30:01", MONDAY, Step.DONE),
        ("retry", "18:27:00", "18:30:00", MONDAY, Step.DONE),
        ("retry", "17:30:04", "17:20:00", MONDAY, Step.WAIT),
        ("retry", "17:30:04", "17:45:00", date(2026, 12, 22), Step.DONE),
        ("retry", "17:30:04", "17:45:00", date(2026, 12, 18), Step.WAIT),
    ],
)
def test_the_last_reading_before_the_call_is_asked_against_the_carried_evening(
    carried: str, refused: str | None, clock: str, day: date, expected: Step | None
) -> None:
    """``None`` lets the call be made. At the close and after it nothing is called, and the
    close decides before a wait does; before the opening, and for a retry before five
    minutes have passed since the refusal, nothing is called and a later tick may try. A
    day that is not the attempt's ends it when it moved on, even inside the evening."""
    attempt = scheduled(carried, refused_at=None if refused is None else at(refused))

    assert check_in_schedule.at_the_call(attempt, at(clock), day) is expected


@pytest.mark.parametrize(
    ("clock", "seconds"),
    [
        ("17:30:00", 5400),
        ("17:30:04", 5396),
        ("17:30:04.600000", 5395),
        ("18:29:59", 1801),
        ("18:29:59.999999", 1800),
    ],
)
def test_a_scheduled_reminder_is_held_for_the_whole_seconds_left_to_its_expiry(
    clock: str, seconds: int
) -> None:
    assert check_in_schedule.held_seconds(evening(), at(clock)) == seconds
    assert check_in_schedule.held_seconds(evening(), at(clock).astimezone(PACIFIC)) == seconds


EVENT = "0123456789abcdef0123456789abcdef"
"""An event identifier in form: 32 lowercase hexadecimal digits."""


@pytest.mark.parametrize(
    ("kind", "day", "detail", "line"),
    [
        ("suspended", MONDAY, EVENT, f"check-in recovery 2026-12-21: suspended {EVENT}"),
        ("on record", MONDAY, EVENT, f"check-in recovery 2026-12-21: on record {EVENT}"),
        ("none on record", None, None, "check-in recovery: none on record"),
        (
            "not completed",
            MONDAY,
            "OperationalError",
            "check-in recovery 2026-12-21: not completed: OperationalError",
        ),
        ("not completed", None, "OSError", "check-in recovery: not completed: OSError"),
        (
            "outcome unknown",
            MONDAY,
            "DatabaseError",
            "check-in recovery 2026-12-21: outcome unknown: DatabaseError",
        ),
        ("outcome unknown", None, "Error", "check-in recovery: outcome unknown: Error"),
        (
            "start refused",
            MONDAY,
            "restore-waiting-on-counter",
            "check-in recovery 2026-12-21: start refused: restore-waiting-on-counter",
        ),
        (
            "start refused",
            None,
            "database-missing",
            "check-in recovery: start refused: database-missing",
        ),
        (
            "mark not repaired",
            None,
            "PermissionError",
            "check-in recovery: mark not repaired: PermissionError",
        ),
        (
            "suspension not flushed",
            None,
            "OSError",
            "check-in recovery: suspension not flushed: OSError",
        ),
    ],
)
def test_a_recovery_line_is_one_whole_line_of_its_own_family(
    kind: str, day: date | None, detail: str | None, line: str
) -> None:
    """What a start says about its recovery is never an evening's outcome line."""
    assert check_in_schedule.recovery_line(kind, day, detail) == line
    assert not line.startswith("check-in reminder")


def test_the_words_of_a_recovery_line_are_closed_lists() -> None:
    assert set(check_in_schedule.RECOVERY_KINDS) == {
        "suspended",
        "on record",
        "none on record",
        "not completed",
        "outcome unknown",
        "start refused",
        "mark not repaired",
        "suspension not flushed",
    }
    assert set(check_in_schedule.REFUSAL_WORDS) == {
        "mark-unsafe",
        "mark-unreadable",
        "database-missing",
        "counter-unreadable",
        "counter-exhausted",
        "name-reserved",
        "restore-waiting-on-counter",
    }
    assert set(check_in_schedule.RECOVERY_LABELS) == {
        "PermissionError",
        "FileNotFoundError",
        "FileExistsError",
        "IsADirectoryError",
        "NotADirectoryError",
        "OSError",
        "OperationalError",
        "DatabaseError",
        "CounterExhausted",
        "Error",
    }


@pytest.mark.parametrize(
    ("kind", "day", "detail"),
    [
        ("restored", MONDAY, EVENT),
        ("suspended", None, EVENT),
        ("suspended", MONDAY, None),
        ("suspended", MONDAY, EVENT.upper()),
        ("on record", MONDAY, EVENT[:31]),
        ("on record", MONDAY, "OSError"),
        ("none on record", MONDAY, None),
        ("none on record", None, EVENT),
        ("not completed", MONDAY, None),
        ("not completed", MONDAY, "disk I/O error at /home/wren"),
        ("outcome unknown", None, "database-missing"),
        ("start refused", MONDAY, "OSError"),
        ("start refused", None, None),
        ("mark not repaired", MONDAY, "PermissionError"),
        ("mark not repaired", None, "wren.sqlite3"),
        ("suspension not flushed", MONDAY, "OSError"),
    ],
)
def test_a_recovery_line_is_refused_for_words_outside_its_lists_without_repeating_them(
    kind: str, day: date | None, detail: str | None
) -> None:
    """An event that is not 32 lowercase hexadecimal digits, a label or a refusal word
    outside its list, a date where the line has none and a missing one where it has: each
    is refused, so an error's own words or a file's name cannot reach a line."""
    with pytest.raises(ValueError, match="recovery line") as refused:
        check_in_schedule.recovery_line(kind, day, detail)
    assert detail is None or detail not in str(refused.value)
