# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Gerardo Bodegas Martinez
"""Tests for what the household guide and the example settings file say about the homework
check-in: its settings, its schedule, the lines a server logs, and the procedures around the
restore mark. They check order and place, not mention: each procedure is read as numbered
steps under its own heading. No test here builds an application."""

import pathlib
import re
from typing import Final

import pytest

from blossom import check_in_schedule as schedule

ROOT: Final = pathlib.Path(__file__).resolve().parent.parent
GUIDE: Final = ROOT / "docs" / "development.md"
"""The household guide, in the repository."""
EXAMPLE: Final = ROOT / ".env.example"
"""The example settings file, in the repository."""

HELD: Final[str] = "check-in reminders are held because the launch mode is missing or unrecognized"
"""The one line a start writes when its launch mode is missing, blank or another word."""
ROLLBACK: Final = "Upgrading and rolling back"
IMPORT_RECORDS: Final = "Blossom couldn't start: saved import records"
TEST_COPY: Final = "Testing on a copy of the household"
CHECK_IN: Final = "The homework check-in"
MARK: Final = "The check-in's restore mark"
SHELL_SIGNAL: Final = "printf 'restored\\n' > "
"""What writes the short restore signal by hand in a shell."""
POWERSHELL_SIGNAL: Final = re.compile(
    r'WriteAllText\("\$PWD\\[\w.-]*check-in\.mark", "restored`n"\)'
)
"""What writes it in PowerShell, for a mark of any database name."""
REFUSAL_WORDS: Final = (
    "mark-unsafe",
    "mark-unreadable",
    "database-missing",
    "counter-unreadable",
    "counter-exhausted",
    "name-reserved",
    "restore-waiting-on-counter",
)
"""Every word a refused start can carry in its recovery line."""
RECOVERY_LINES: Final = (
    "check-in recovery YYYY-MM-DD: suspended <event>",
    "check-in recovery YYYY-MM-DD: on record <event>",
    "check-in recovery: none on record",
    "check-in recovery YYYY-MM-DD: not completed: <label>",
    "check-in recovery YYYY-MM-DD: outcome unknown: <label>",
    "check-in recovery YYYY-MM-DD: start refused: <word>",
    "check-in recovery: mark not repaired: <label>",
)
"""The forms of the recovery lines, as both documents write them."""
TOUCHES: Final = re.compile(
    r"\b(delete|deleting|move|moving|edit|editing|overwrite|overwriting|remove|removing"
    r"|write over|writes over|take away|takes away|relocate|relocates)\b",
    re.IGNORECASE,
)
"""Words that would tell a reader to change a file."""
TOUCHES_A_MARK: Final = re.compile(
    TOUCHES.pattern + r"[^.;:]{0,60}?\b(mark|marks|signal|signals|temporary files?)\b",
    re.IGNORECASE,
)
"""Such a word with a mark, a signal or a temporary file as what it changes."""
FORBIDS: Final = ("Do not ", "Never ", "No step here ")
"""How a sentence that names such a change may begin: by ruling it out."""


def flat(text: str) -> str:
    """``text`` with every run of white space as one space."""
    return " ".join(text.split())


def guide() -> str:
    """The household guide's text."""
    return GUIDE.read_text(encoding="utf-8")


def example() -> str:
    """The example settings file as its comments read: one line of text, the marks of a
    comment taken off."""
    lines = EXAMPLE.read_text(encoding="utf-8").splitlines()
    return flat(" ".join(line.removeprefix("#") for line in lines))


def part(heading: str) -> str:
    """The guide's part under ``heading``, up to the next heading as deep or less deep."""
    text = guide()
    found = re.search(rf"^(#+) {re.escape(heading)}\n", text, re.MULTILINE)
    assert found is not None, f"the guide has no part named {heading!r}"
    rest = text[found.end() :]
    end = re.search(rf"^#{{1,{len(found.group(1))}}} ", rest, re.MULTILINE)
    return rest if end is None else rest[: end.start()]


def procedures(text: str) -> list[list[str]]:
    """Each numbered list in ``text`` as its steps, in order, each step as one line."""
    lists: list[list[str]] = []
    steps: list[str] = []
    for line in text.splitlines():
        if re.match(r"\d+\. ", line):
            steps.append(line)
        elif steps and (not line.strip() or line.startswith("   ")):
            steps[-1] += "\n" + line
        elif steps:
            lists.append([flat(step) for step in steps])
            steps = []
    if steps:
        lists.append([flat(step) for step in steps])
    return lists


def procedure(heading: str, first: str) -> list[str]:
    """The one numbered list under ``heading`` whose first step begins with ``first``."""
    found = [steps for steps in procedures(part(heading)) if steps[0].startswith(f"1. {first}")]
    assert len(found) == 1, f"{heading!r} has {len(found)} procedures that begin {first!r}"
    return found[0]


def signals(step: str) -> bool:
    """Whether ``step`` is a signal step: it gives both commands that write the signal."""
    return SHELL_SIGNAL in step and POWERSHELL_SIGNAL.search(step) is not None


def in_order(text: str, *said: str) -> bool:
    """Whether every phrase of ``said`` is in ``text``, each after the one before it."""
    at = 0
    for phrase in said:
        found = text.find(phrase, at)
        if found < 0:
            return False
        at = found + len(phrase)
    return True


def sentences(text: str) -> list[str]:
    """``text`` as sentences, with tables read cell by cell and fenced commands left out."""
    prose = re.sub(r"```.*?```", " ", text, flags=re.DOTALL).replace("|", ". ")
    return [said.strip() for said in re.split(r"(?<=[.:;])\s+", flat(prose)) if said.strip()]


RESTORE_STEPS: Final = (
    "1. Stop Blossom",
    "2. Preserve the current",
    "3. Stage the complete backup",
    "4. Write the restore signal",
    "5. Put the staged backup in place",
    "6. Verify the replacement",
    "7. Start Blossom",
)
"""How each step of putting a database back from a backup begins, in order."""


def restore_is_in_order(steps: list[str]) -> bool:
    """Whether ``steps`` are the restore's seven, in order, the signal written in the fourth
    step and in no other."""
    return (
        len(steps) == len(RESTORE_STEPS)
        and all(step.startswith(lead) for step, lead in zip(steps, RESTORE_STEPS, strict=True))
        and [number for number, step in enumerate(steps, 1) if signals(step)] == [4]
    )


def test_a_restore_by_hand_writes_the_signal_before_the_backup_is_put_in_place() -> None:
    """Stop, preserve, stage and verify, signal, replace, verify, start: a guide that moved
    the signal step after the replacement would be refused here. So would one whose restore,
    resumed after Blossom ran in between, did not repeat the check before the new signal."""
    steps = procedure(ROLLBACK, "Stop Blossom, and keep")
    moved = [*steps[:3], steps[4].replace("5.", "4."), steps[3].replace("4.", "5."), *steps[5:]]

    assert restore_is_in_order(steps)
    assert not restore_is_in_order(moved)
    assert "`check-in.mark`" in steps[3]
    assert in_order(
        flat(part(ROLLBACK)),
        "7. Start Blossom.",
        "If Blossom ran during an interrupted restore, stop it, prevent automatic restarts and "
        "repeat the full check in step 1 before resuming.",
        "If the check passes and the backup still needs to be put in place, write the signal "
        "again at step 4 because that start may have used the first one.",
        "the enrolled device is removed, one evening has no reminder",
        "She turns reminders on again herself",
    )


def test_the_import_records_part_sends_the_reader_to_the_restore_in_its_order() -> None:
    step = procedure(IMPORT_RECORDS, "Leave Blossom stopped")[2]

    assert in_order(
        step,
        "[Upgrading and rolling back](#upgrading-and-rolling-back)",
        "with Blossom stopped",
        "preserve the refused file",
        "stage and verify that backup",
        "write the check-in's restore signal",
        "put the backup in place",
        "verify it",
        "start the version that ran before the upgrade",
    )
    assert not signals(step)


def test_a_test_copy_never_takes_a_mark_and_is_signaled_after_the_copy_is_made() -> None:
    steps = procedure(TEST_COPY, "Stop Blossom")

    assert [number for number, step in enumerate(steps, 1) if signals(step)] == [3]
    assert "Copy `blossom.sqlite3` and `checkpoints.sqlite3` into a new folder" in steps[1]
    assert "Never copy a mark file" in steps[1]
    assert "after the copy is made and before its first start" in steps[2]
    assert steps[-1].startswith("6. Start it on a port other than the household's")
    assert "is suspended at its first start with the check-in on" in flat(part(TEST_COPY))


def test_renaming_a_database_stops_on_any_name_that_is_taken() -> None:
    """The rename keeps to unused names. On a name that is taken it stops until a person has
    verified whose files they are and that their set is retired, and no step of it changes a
    mark or a temporary file found at the destination."""
    steps = procedure(MARK, "Stop Blossom")
    after = flat(part(MARK)).split(steps[-1], 1)[1]

    assert [step[:2] for step in steps] == ["1.", "2.", "3.", "4.", "5."]
    assert in_order(
        steps[1],
        "the three names",
        "its new file name, the mark name and the temporary name",
        "If any of the three is taken, stop here",
    )
    assert [number for number, step in enumerate(steps, 1) if signals(step)] == [4]
    assert in_order(steps[3], "Either give the old mark the new mark name", "new, unused mark path")
    assert in_order(
        after,
        "If any of the three names is taken, the procedure stops.",
        "Find out whose files they are",
        "its temporary file included, is retired",
        "Only then can a recovery go on",
        "No step here writes over, takes away or relocates a mark or a temporary file",
        "live or not yet identified",
    )
    assert not [step for step in steps if "taken" in step and TOUCHES.search(step)]


def test_the_signal_step_is_in_three_procedures_and_nowhere_else() -> None:
    """Putting a database back, making a test copy, and renaming onto unused names. Outside
    those three numbered steps neither document gives a command that writes the signal, and
    no sentence about the check-in tells the reader to change a mark, a signal or a
    temporary file."""
    text = guide()
    three = (
        procedure(ROLLBACK, "Stop Blossom, and keep")[3],
        procedure(TEST_COPY, "Stop Blossom")[2],
        procedure(MARK, "Stop Blossom")[3],
    )

    assert all(signals(step) for step in three)
    assert text.count(SHELL_SIGNAL) == len(three)
    assert len(POWERSHELL_SIGNAL.findall(text)) == len(three)
    assert text.count("restored`n") == len(three)
    assert "restored`n" not in EXAMPLE.read_text(encoding="utf-8")
    assert "printf" not in EXAMPLE.read_text(encoding="utf-8")
    assert "The signal step belongs to three procedures and no other" in flat(part(MARK))

    telling = [
        said
        for heading in (ROLLBACK, IMPORT_RECORDS, TEST_COPY, CHECK_IN, MARK)
        for said in sentences(part(heading))
        if TOUCHES_A_MARK.search(said) and not said.startswith(FORBIDS)
    ]
    assert telling == []


def test_no_refusal_sends_the_reader_to_a_signal_step() -> None:
    """Each word a refused start can log has its row, and what the row says to do never
    names writing the signal."""
    rows = {
        cells[0].strip("` "): cells[2]
        for cells in (
            [cell.strip() for cell in line.strip("|").split("|")]
            for line in part(MARK).splitlines()
            if line.startswith("| `")
        )
        if re.fullmatch(r"`[a-z-]+`", cells[0]) and len(cells) == len(("word", "found", "to do"))
    }

    assert sorted(rows) == sorted(REFUSAL_WORDS)
    for word, to_do in rows.items():
        assert "restored" not in to_do, word
        assert "write the" not in to_do.lower(), word
        assert "restore signal" not in to_do.lower(), word
    assert in_order(
        rows["restore-waiting-on-counter"],
        "Use the procedure below for homework access.",
        "Do not edit, delete or move the mark or the signal.",
        "Do not restore an older database to repair a counter or a mark.",
        "Recovering the counter needs a separately reviewed procedure",
    )


def test_the_restore_mark_part_says_how_homework_is_reached_while_the_check_in_cannot_start() -> (
    None
):
    """Both switches off on a verified whole household, with the three sentences that keep a
    reader from the three wrong repairs, the evening held, what a full counter blocks, and
    no step that recovers a counter."""
    text = flat(part(MARK))
    steps = procedure(MARK, "Confirm that the set is complete and healthy")

    assert in_order(
        steps[1], "Take `BLOSSOM_CHECK_IN` and `BLOSSOM_CHECK_IN_TRIAL` out", "both are off"
    )
    assert steps[2].startswith("3. Check the settings file and start Blossom.")
    assert in_order(
        text,
        steps[2],
        "Returning to stand-in is not enough",
        "Do not touch the mark files while the check-in is off",
        "Never restore an older database to repair a mark.",
        "still happens, once, at the next start with the check-in on",
    )
    assert (
        "The evening held is the household day of the first such start that completes the "
        "suspension." in text
    )
    assert in_order(
        text,
        "If it ever runs out, turning reminders on is refused",
        "`a check-in enrollment was refused: CounterExhausted`",
        "the scheduled reminder is not handed over",
        "Stop, a parent's Turn off and the removal of a device",
        "A test message from the enrolled device is still sent",
        "that is a real message",
        "turn both switches off",
    )
    assert "| `blossom.sqlite3` | `check-in.mark` | `check-in.mark.tmp` |" in part(MARK)
    assert "`family.sqlite3.check-in.mark` | `family.sqlite3.check-in.mark.tmp` |" in part(MARK)
    assert "never part of a backup" in text
    assert not [
        step for steps in procedures(part(MARK)) for step in steps if "counter" in step.lower()
    ]


def test_the_guide_describes_the_settings_the_schedule_and_what_a_held_start_does() -> None:
    """The three settings, the launch mode that is never a line of the settings file, the
    schedule, the HTTPS note, both switches off, turning reminders on again, and the
    upgrade note."""
    text = flat(part(CHECK_IN))

    for variable in (
        "BLOSSOM_CHECK_IN_SEND",
        "BLOSSOM_CHECK_IN_CONTACT",
        "BLOSSOM_CHECK_IN_DAYS_OFF",
        "BLOSSOM_CHECK_IN_LAUNCH",
        "BLOSSOM_CHECK_IN_ADDRESS",
    ):
        assert f"`{variable}`" in text, variable
    assert "check-in data a database already holds stays exactly as it is" in text
    assert "It is checked exactly when it is read" in text
    assert in_order(
        text,
        "`BLOSSOM_CHECK_IN_LAUNCH` is never a line of the settings file",
        f"logs, once, `{HELD}`",
        "a `private-check` start says nothing about the launch mode",
        "make no schedule and hand every message to the stand-in",
        "They still check the restore mark when they start",
        "can hold an evening, remove the enrolled device and raise the counter",
    )
    assert in_order(
        text,
        "at 5:30 PM in the household's time zone",
        "catches up until 6:30 PM",
        "drop it at 7 PM",
        "when a phone shows a message is outside what the server decides",
        "A day has at most two hand-overs",
        "at least five minutes later and before the 6:30 PM close of that same evening",
    )
    assert in_order(text, "served over HTTPS", "it ends TLS itself", "A certificate warning")
    assert "She turns reminders on again herself" in text
    assert in_order(
        flat(part(ROLLBACK)),
        "on a database whose check-in tables an older version made, suspends reminders once",
        "A database that holds no check-in tables is set up without a suspension",
        "take the check-in's settings out of the settings file as a group",
        "The signal stays in place, unread",
    )


@pytest.mark.parametrize("line", RECOVERY_LINES)
def test_both_documents_give_each_recovery_line_in_its_form(line: str) -> None:
    assert line in example()
    assert line in flat(guide()).replace("`", "")


def test_the_evening_lines_are_listed_apart_from_recovery_and_hold_no_restored() -> None:
    """The evening's closed list has no outcome for a restore: a suspension is a recovery
    line. Every refusal word is in both documents, and neither says that a fresh install or a
    single press brings reminders back on a phone."""
    said = example()
    evening = said.split('"check-in reminder YYYY-MM-DD:" and one of:', 1)[1].split(
        "Each start with the check-in on also logs", 1
    )[0]

    assert evening.rstrip().endswith("window missed, failed: <error class name>.")
    assert "restored" not in evening
    for word in REFUSAL_WORDS:
        assert word in said, word
        assert f"`{word}`" in part(MARK), word
    parts = " ".join(part(heading) for heading in (ROLLBACK, TEST_COPY, CHECK_IN, MARK))
    for text in (said.lower(), flat(parts).lower()):
        assert "reinstall" not in text
        assert "one press" not in text
        assert "home screen app" not in text


def test_the_example_quotes_the_held_line_and_has_no_launch_line() -> None:
    lines = EXAMPLE.read_text(encoding="utf-8").splitlines()

    assert f'# "{HELD}".' in lines
    assert "the launch mode was not given" not in example()
    assert not [line for line in lines if line.lstrip("# ").startswith("BLOSSOM_CHECK_IN_LAUNCH=")]
    assert "BLOSSOM_CHECK_IN_LAUNCH is not a line of this file." in example()


def test_the_documents_quote_the_held_line_as_the_schedule_has_it() -> None:
    """The constant a start logs and the text both documents quote are one sentence."""
    assert schedule.HELD_LINE == HELD


COMPANIONS: Final = "Check for SQLite's own files before a database is copied, moved or renamed."
"""How the check that comes before every move of a database file begins."""
CHECKED: Final = {
    ROLLBACK: "Make the check at the start of this part, and go on only if it finds nothing.",
    MARK: "make the check at the start of [Upgrading and rolling back]"
    "(#upgrading-and-rolling-back), and go on only if it finds nothing.",
}
"""How the first step of the restore and of the rename asks for that check."""


def warns_first(text: str) -> bool:
    """Whether the check stands before the first numbered step and the first move of
    ``text``, covers every name and the backup's own completeness, and ends in a stop that
    keeps each set of files whole."""
    before, step, _ = text.partition("\n1. ")
    return bool(step) and in_order(
        flat(before),
        COMPANIONS,
        "Stop Blossom, and keep anything that restarts it on its own from doing so.",
        "the one in place, the name it is kept under, the staged or dated copy, and the new name",
        "`-journal`, `-wal` or `-shm`",
        "For a rollback or a restore, be sure that the backup stands alone",
        "or you are not sure of any of this, stop there. Do not move, rename, copy over or "
        "delete a database or a file beside it, and do not start Blossom on them",
        "each database stays together with its own files",
    )


def test_every_hand_move_of_a_database_checks_for_sqlites_own_files_first() -> None:
    """The check comes before the first move, and a guide without it, or with it after the
    first list, would be refused here. The upgrade copy, the rollback, the restore and the
    rename each ask for it before they move anything, and the restore's signal stays its
    fourth step."""
    text = part(ROLLBACK)
    start = text.index(COMPANIONS)
    end = text.index("An upgrade can move data")
    check = text[start:end]
    after = text.index("To roll back, stop the new version")

    assert warns_first(text)
    assert not warns_first(text[:start] + text[end:])
    assert not warns_first(text[:start] + text[end:after] + check + text[after:])
    assert in_order(flat(text), "2. With it stopped, make the check above.", "3. Copy")
    assert in_order(flat(text), "To roll back, stop the new version, make the check above, set its")
    restore = procedure(ROLLBACK, "Stop Blossom, and keep")
    assert CHECKED[ROLLBACK] in restore[0]
    assert restore_is_in_order(restore)
    assert CHECKED[MARK] in procedure(MARK, "Stop Blossom")[0]
    assert "start and stop the current version once" not in flat(text)
