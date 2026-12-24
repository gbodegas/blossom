# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Gerardo Bodegas Martinez
"""The evening schedule's outcome line reaches a real server's standard error with no
logging set up.

One test starts the server in a process of its own, as ``python -m uvicorn
blossom.app:app`` does, on the loopback address and a port the system chooses, with a
made-up household's settings in its environment and nothing else. The process puts the
repository this file sits in first on its import path, and says on its standard output
which ``blossom`` it imported, so the code that serves is this tree's and no other
installed copy. Every day is one of its days off, so whatever the real clock reads the
schedule's first tick says ``day off``, or ``weekend`` on a Saturday or a Sunday, and
evaluates nothing. The test reads the process's standard error until that line, stops
the process it started, and reads the rest.
"""

import pathlib
import re
import subprocess
import sys
import threading

from blossom import check_in_schedule as schedule
from tests.support import FIXTURE_TIMEZONE, HERS, THEIRS

ADDRESS = "https://blossom.example.test:8001"
"""A made-up address for a reminder to open. Nothing is ever sent to it or from it."""
LINE = re.compile(r"check-in reminder [0-9]{4}-[0-9]{2}-[0-9]{2}: (?:weekend|day off)")
LONGEST_SECONDS = 60.0
"""How long the server is given before the test stops it, line or no line."""
ROOT = pathlib.Path(__file__).resolve().parents[1]
"""The repository this file sits in: the tree whose code the server has to run."""
SERVE = (
    "import sys; sys.path.insert(0, sys.argv.pop(1)); import blossom, uvicorn; "
    "print(blossom.__file__, flush=True); uvicorn.main()"
)
"""What the process runs: this tree first on the import path, the file ``blossom`` was
imported from on standard output, then the server as ``python -m uvicorn`` starts it."""


def test_a_real_server_writes_the_days_outcome_line_to_standard_error(
    tmp_path: pathlib.Path,
) -> None:
    environment = {
        "BLOSSOM_TIMEZONE": FIXTURE_TIMEZONE,
        "BLOSSOM_DATABASE_PATH": str(tmp_path / "blossom.sqlite3"),
        "BLOSSOM_CHECKPOINT_PATH": str(tmp_path / "checkpoints.sqlite3"),
        "BLOSSOM_TRACE_PATH": str(tmp_path / "traces.sqlite3"),
        "BLOSSOM_STUDENT_PASSPHRASE": HERS,
        "BLOSSOM_PARENT_PASSPHRASE": THEIRS,
        "BLOSSOM_CHECK_IN": "yes",
        "BLOSSOM_CHECK_IN_ADDRESS": ADDRESS,
        "BLOSSOM_CHECK_IN_DAYS_OFF": "2000-01-01:2999-12-31",
        "BLOSSOM_CHECK_IN_LAUNCH": schedule.HOUSEHOLD,
    }
    command = [
        sys.executable,
        "-I",
        "-B",
        "-c",
        SERVE,
        str(ROOT),
        "blossom.app:app",
        "--host",
        "127.0.0.1",
        "--port",
        "0",
        "--no-access-log",
    ]
    server = subprocess.Popen(  # noqa: S603
        command,
        cwd=tmp_path,
        env=environment,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    # The process is stopped when the line is read, and after a minute at the latest.
    limit = threading.Timer(LONGEST_SECONDS, server.kill)
    limit.start()
    read: list[str] = []
    served: list[str] = []
    try:
        assert server.stderr is not None
        assert server.stdout is not None
        for line in server.stderr:
            read.append(line.rstrip("\n"))
            if LINE.fullmatch(read[-1]):
                break
        server.terminate()
        read.extend(line.rstrip("\n") for line in server.stderr)
        served = server.stdout.read().splitlines()
        server.wait()
    finally:
        limit.cancel()
        server.kill()
        server.wait()
    written = "\n".join(read)
    # The code that served is the tree this file sits in.
    assert [pathlib.Path(line).resolve() for line in served] == [
        ROOT / "blossom" / "__init__.py"
    ], (served, written)
    # The line is the whole of what its handler wrote, once, and nothing else of the
    # schedule or the settings is beside it. The one line the start says about its
    # recovery, on a first start that none is on record, stands before it.
    assert [line for line in read if "check-in" in line] == [
        "check-in recovery: none on record",
        *(line for line in read if LINE.fullmatch(line)),
    ], written
    assert len([line for line in read if LINE.fullmatch(line)]) == 1, written
    assert "Traceback" not in written, written
    for kept_out in (HERS, THEIRS, ADDRESS, str(tmp_path)):
        assert kept_out not in written, written
