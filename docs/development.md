# Development and troubleshooting

The README gets Blossom running once. This is everything else a person
working on it locally needs: what the server serves, how it is configured,
what it writes to disk, what the planner sends and costs, running it for the
household, other ways to start the sample, the fallback when uv cannot
download, and the problems seen so far with their fixes. The design and the
reasons behind it are in [architecture.md](architecture.md).

## Installing uv

The [uv installation page](https://docs.astral.sh/uv/getting-started/installation/)
has the current instructions. The one-line installers are:

**Windows** (PowerShell)

```powershell
powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"
```

**macOS and Linux**

```bash
curl -LsSf https://astral.sh/uv/install.sh | sh
```

Open a new terminal after installing so `uv` is on your path. If it still is
not, `pip install uv` works too. If no Python 3.12 or 3.13 is installed, uv
downloads one on its own when it builds the environment.

## What the server serves

With the app running as the README describes:

- <http://127.0.0.1:8000/student/due-this-week> is her page: today's plan,
  which she asks for there and which appears the moment it is made, with a
  parent's review under it once there is one; then the school week, Monday
  to Sunday, every assignment saying where its due date came from, and the
  work assigned that week and due after it. `?week=` with any date shows the
  week that holds it, and `?run=<run id>` says how that planning run stands.
  Each card is compact: its class, title and due line, what the school
  reports, and one line with her update and what she said about turning it
  in. Its Update fold takes her update, Done or Not yet with an optional
  note, through a form alone, and offers to change or undo it; Details and
  Read instructions lead to the assignment's details, where each source's
  claim about the date and the school's instructions are read. Each of the
  two sections counts its assignments and those marked Done, work she has
  reported done folds once in each section under the cards in the open, and
  a card she saves stays where it was until her next visit. A parent reads
  each section's cards grouped by deadline. There is no JSON route for her
  updates.
- <http://127.0.0.1:8000/student/assignments/ASSIGNMENT-ID> is one
  assignment's details: its current record, her update through the same form
  and the same two routes as her cards, and a link back to where the reader
  came from. Cards, the rows of a saved plan, and the family page's rows link
  to it by id. The way back is three query fields, `return_to` (`week`,
  `today`, or `family`), `week`, and `plan_id`, checked on the server; nothing
  else is read as an address, and a value these pages do not make falls back
  to her week, or to the family page for a parent who is signed in. A parent
  reads the details and cannot save from them: a parent's save, hand-in
  update, or Undo gets 403 on her week before the form is read. There is no
  JSON route for it.
- <http://127.0.0.1:8000/student/plans/today> is today's plan as JSON; a POST
  to `/student/plans` makes one. Its body is `run_id`, a new id of 32
  lowercase hexadecimal characters such as `uuid.uuid4().hex`; `evening`,
  the household's today as YYYY-MM-DD; `issued_at`, the time of the request
  in ISO 8601 with its offset; and `newest_plan`, the `draft_id`
  `GET /student/plans/today` answers, or an empty string when that answers
  404. Make a fresh `run_id` and `issued_at` for each request, and send both
  unchanged to retry it: a `run_id` already used answers 200 with its run as
  it stands, at any age, and starts nothing. A new request made a week or more
  ago, for an evening that isn't today, or behind the evening's newest plan
  starts nothing and answers 409 with a code (`expired`, `another_evening`,
  `newer_plan`); a `run_id` used for another evening answers 409
  `used_for_another_evening`; when the record can't be read in time to say
  whether the `run_id` is used, a request that ends before admission has read
  the `run_id` again and given its answer, refused by one of those codes or
  for an evening with nothing left to plan, or stopped on the way by a week
  that couldn't be read, no model key, a graph that couldn't be built, an
  admission that failed, ran late or couldn't commit, or any other failure,
  answers 503, since its run may exist; and a body that decodes but
  isn't a request answers 422 `not_valid`, the only 422 body, while one that
  can't be decoded at all gets the framework's 400. `not_valid` covers an
  evening not written exactly YYYY-MM-DD and a nonempty `newest_plan` that
  names no published plan for that evening. The POST answers 201 with her plan in the
  shape `GET /student/plans/today` gives, worded for whoever is signed in,
  or, when that reading doesn't finish in time after the plan is published,
  201 with `{"run_id", "plan_date", "status": "published"}`; 202 with
  `{"run_id", "plan_date", "status": "unconfirmed"}` when the plan's saving
  couldn't be confirmed in time; 409 with a sentence when there is nothing to
  plan or the run ended without a plan, a run interrupted on the way
  included, and 409 with
  `{"detail": {"message", "run_id", "plan_date", "seconds_left"}}` while the
  household's run is still running; and 503 when no model key is set, when
  the run couldn't start, or when the plan was made but couldn't be saved,
  the last two saying her homework updates are saved in the words of whoever
  is signed in.
  `GET /student/plans/runs/{run_id}` says where a run stands,
  `{"run_id", "plan_date", "status": "running" | "published" | "ended", "reason", "draft_id"}`,
  after ending any run past its deadline: 404 for an unknown run, and 503
  when the record can't be read in time or the read fails. The family's
  `POST /parent/plans` and `GET /parent/plans/runs/{run_id}` answer the same
  way, its 201 being the run's record (`PlanRunView`), which is also its
  answer to a run it admitted that ended without a plan, one interrupted on
  the way included, and its 409 and 503 messages saying "Her homework updates
  are saved.". Its body names `plan_date`, the evening to plan, in place of
  `evening`, and its `newest_plan` is the `draft_id` that `newest_plans` in
  `GET /parent/approvals` lists for that evening, or an empty string when it
  lists none. A new request for an evening that has passed or is past the
  calendar answers 409 with the code `passed` or `beyond_calendar`; a `run_id`
  already used for that evening answers its run.
- <http://127.0.0.1:8000/student/homework-notes> is her homework notes, with
  the ones she put away under `/archived`, the ones in homework under
  `/added`, the form for a new one under `/new`, and each note on a page of
  its own under its id, where asking for help about it is `/help`, the page
  that asks before deleting a note never used is `/delete`, giving
  it details or adding it to homework is `/add`, and finding homework already
  here to join it to is `/search`, with the search words and the page of
  results in the address. A parent's way to those last two pages is
  <http://127.0.0.1:8000/parent/homework-notes/{id}/add> and `/search` beside
  it, linked from the family page. Joining a note to homework found, moving
  it, and unlinking it are presses under `/student/actions/homework-notes/{id}`
  and `/parent/actions/homework-notes/{id}`, `/link` and `/unlink`. Deleting
  a note she never used is a press on
  `/student/actions/homework-notes/{id}/delete`, which a parent can't make.
  A parent signed in gets 403 on every press under
  `/student/actions/homework-notes`, before the form is read, and she gets the
  same on the presses under `/parent/actions/homework-notes/{id}`.
  Reading any of the pages writes nothing.
- <http://127.0.0.1:8000/student/help-requests> lists her requests for help
  as JSON, the open ones and those resolved within two weeks; a POST there
  asks, with an optional note, and a DELETE takes one back while nobody has
  taken it up. A POST may carry a `request_id`, 32 lowercase hex digits: the
  same id sent again answers 200 with the request it made, and other words
  or an id whose request was taken back or has gone answer 409, so nothing is
  asked twice. Without one, every POST asks again, so retrying it isn't safe.
  Her page's forms always send an id. Asking and taking back are hers: a
  parent signed in gets 403. Every successful list, hers and the parent's,
  carries a `Help-Requests-Unreadable` header: how many kept requests it
  left out because they can't be read, `0` when none. A refused or failed
  list carries no such header, and a move or take-back on such a request
  answers 500 and changes nothing.
  The parent's side is `/parent/help-requests`, with `/accept`, `/update`
  and `/resolve` under each request: take it up, add an update while it stays
  open, and close it. Each takes a `response`, the words, which an update
  needs and the other two may leave out, and may carry an `update_id`, 32
  lowercase hex digits: the same id sent again with the same words changes
  nothing, so a retry is safe, and without one every POST is a press of its
  own. The words are kept as the family page keeps them, with one kind of line
  ending and the edges trimmed, and the 500-character cap counts them that
  way. Words past the cap answer 422 before anything else; then a request
  that isn't kept answers 404, whatever the words, and an update with none
  answers 422. A second accept adds no words, and new words it carries answer
  409; a move a closed request can't take answers 409 too.
- <http://127.0.0.1:8000/parent> is the parent's page: read the plan she has,
  see how it was made step by step, and say it looks good or ask for a
  change. A parent can also start an evening's plan for her there. A run that
  ended without a plan is listed with its steps too, under "Plans that
  couldn't be made", which opens by itself when the latest run of an evening
  still ahead made no plan, and `?run=<run id>` says how one run stands.
  Planning needs an API
  key; reading and reviewing do not, so without one either page says a plan
  cannot start and everything else works. Where her Done stands beside a
  school report of Missing, the page offers Mark checked, with a note for
  her card, and Check again once marked; both are forms alone that write
  the family's own record and nothing of hers or the school's.
- <http://127.0.0.1:8000/parent/approvals> is the review queue as JSON.
- <http://127.0.0.1:8000/parent/checkpoint> is the parent's checkpoint, a
  summary of status and conflicts rather than a live feed. A placeholder,
  JSON for now.
- <http://127.0.0.1:8000/verifier/claims> is the verifier's view: each
  factual claim, the policy it was checked against, and the result. A
  placeholder: one fixed example of the shape, not a report on the latest
  run. JSON for now.
- `/student/check-in` is her daily homework check-in, `/parent/check-in` says
  whether reminders are on for a phone and lets a parent turn them off, and
  `/parent/check-in-trial` is the tester's page. The first two answer only with
  the check-in or its trial on, and the third only on the trial; see
  [The homework check-in](#the-homework-check-in).
- <http://127.0.0.1:8000/docs> is the interactive API page, where the
  parent's routes can be driven directly. The "too much" signal is sent by
  posting to `/student/workload-signals` with `signal_id`, a new id of 32
  lowercase hexadecimal characters such as `uuid.uuid4().hex`, `evening`, the
  household's today as YYYY-MM-DD, and `issued_at`, the time of the press in
  ISO 8601 with its offset; make a fresh id and time for each deliberate press,
  and send both unchanged to retry it. The same path lists the signals still
  kept, and a delete on one removes the signal. Giving and taking back a
  signal are hers: a parent signed in gets 403.

With neither passphrase set, nothing here has a login: the views are separate
pages, and anyone who can reach the server can open all of them. That is the
shape for a machine only the family touches. For the household's own use, see
"Running for the household" below.

Whether or not the passphrases are set, a request that changes something, any
POST or DELETE, must say it came from this server: browsers send an Origin
header with every form and script call, and one naming another site, or none,
is answered 403 in plain text. For curl requests that change state through
the JSON routes, send an Origin header matching the URL's scheme, host, and
port, for example `-H 'Origin: http://localhost:8000'` when calling
`http://localhost:8000`. The interactive API page sends it on its own.

The pages don't change on their own. Refresh one to see the latest updates;
her page's **Refresh replies** does that for her help requests. A saved plan
opens on her page with a link to each assignment. If she says Done on work in
it afterward, its block says she can skip it, and the saved times stay as
they were.

## Configuration

Every setting is an environment variable named in `.env.example`, and
`--env-file` on the `uv run` command reads whichever file is named. The
fixture folder and the three files the app writes are configurable through
the `BLOSSOM_*` variables; the packaged templates and static assets are not.
Each path has a working default under `.local/`.

One variable has no default and must be set: `BLOSSOM_TIMEZONE`, the
household's IANA zone, because "due this week" means the days you live in and
no value is right for everyone. `BLOSSOM_TODAY` pins the clock to a date,
and every page then says which day it is set to; unset or blank, the real
clock is used. `.env.example` sets the zone and
leaves the date blank, which is why the first run needs nothing else and
shows the real week. The sample week's launch file sets its own date. Either
can also be set as an ordinary environment variable in the shell.

Two variables are numbers: `BLOSSOM_EVENING_MINUTES`, how many minutes of
schoolwork an evening's plan may hold, and `BLOSSOM_TOO_MUCH_MINUTES`, what a
plan is held to on an evening she has said is too much. They are 150 and 75
unless set, and the second must be less than the first; the app refuses to
start otherwise, naming the variable.

The fixtures carry due dates in the school week of August 17, 2026, and two
in the week after. Her page frames the school week, Monday to Sunday, with
links to the weeks either side; a plan looks at the chosen day and the six
after it, and the page says so. Anything with no due date on record is in
every week. On the real clock most of the fixtures fall outside the week and
the page shows only the syllabus form; pinned to August 19, it shows five
items, with the algebra set and the reading log listed as assigned this week
and due the next.

## What survives a restart

Three files under `.local/` outlive a restart:

- `blossom.sqlite3` holds the assignments and every channel's claim about
  their dates, read from a fixture only when `BLOSSOM_FIXTURE_PATH` names one
  and the start creates the file, and otherwise only what the family puts
  there. It holds her own updates on each assignment too, Done or Not yet with
  any note, as a chain of events she can take back, kept apart from what the
  school reports, and the family's checks of her Done beside a school
  Missing, a chain of events per assignment in a table of its own. A third
  table, `hand_in_events`, holds what she says about turning work in, from
  an assignment's details: a chain of events per assignment, read by her
  pages and the family page and by nothing that plans. A fourth,
  `school_instructions`, holds the school's instructions for each
  assignment, apart from anyone's note: each one's words once, where it was
  first read, who pasted it, and whether it applies now, was said before,
  or waits for a parent's review. A fifth, `intake_decisions`, keeps each
  answer about which homework a school row is about: the answer, the row's
  class, title, and due date, where it landed, and the homework the card
  listed. A sixth, `catch_up_choices`, keeps the earlier homework she
  chose for a day's plan, one row of the day and the assignment each, and
  nothing else. Two more keep her student record for grade reports:
  `grade_student`, one row with a random ID made at the first start and the
  key check for her name forms, and `grade_name_forms`, the keyed forms of
  the student lines a parent confirmed as hers, never the names themselves.
  Fifteen more keep the grade reports a parent accepted, each row under her
  student ID: `grade_context`, the current school year and term;
  `grade_years`, `grade_terms`, `grade_classes` and `grade_class_aliases`;
  `grade_reports`, with `grade_term_observations`,
  `grade_category_observations` and `grade_result_observations`, the values
  as written; `grade_results` and `grade_match_decisions`, which result each
  row is; `grade_scope_revisions`, raised by every save that records
  something in a class and term, a value, a row it shows or a matching
  answer, and by every confirmed "Use saved values from this report as
  current", and left as it was by a save or confirmation that records
  nothing new, unless that save read its copy incomplete and the copy's
  report is already on record, which keeps the report from saying what
  it doesn't show; `grade_acceptances`, one record of each save with the
  class and term it covers, which a repeated press is answered from; and
  `grade_current_actions`, one record of each confirmed "Use saved values
  from this report as current": the report it copied, the report it made
  current, and what it copied; and `grade_corrections`, added only, a
  parent's assertion on a saved value or its withdrawal, each on the
  original reading with the cell as read, the report the parent acted on,
  who and when, never changing the value as written. An assertion takes a
  closed form only: a number, a letter grade A to F with + or -, or a status
  the class and term already hold. One more, `grade_homework_classes`,
  keeps a parent's answers on the Homework class names page: for a school
  year, a homework class name with its capitalization and spaces folded,
  the class it is, and who answered and when. A row with no class is a
  connection a parent removed: that name waits until a parent connects
  it again, whatever class it equals. A name with no row joins the one
  class of the year whose official name, report code or report name
  equals it, or waits for a parent. An answer
  rewrites no homework, so class names aren't yet consistent across the
  app: homework pages still show each class name as it was written. One
  more, `grade_homework_links`, is for a parent's decisions about which
  homework a school result belongs to: a result, a homework's ID,
  `confirmed` or `rejected`, and who answered and when. Her week and an
  assignment's details read it, and no route writes it. The index
  `grade_homework_links_one_homework` holds a result to one confirmed
  link, and a start makes it in a step of its
  own, after the gradebook's tables. On a file that already holds two
  confirmed links for one result, that start goes on without the index,
  leaves the rows as they are and logs one warning; the first start after
  the rows are corrected by hand makes the index. The store writes no
  link while that index is missing or is stored with another definition.
  An index of that name with another definition is left as it is, and no
  start replaces it. A delete of one class's grades for one term removes
  that class and term's reports, values, results, the homework links that
  name those results, assertions and their history, acceptances and
  actions, and keeps her record, years, terms, classes, aliases and the
  answers about homework class names.
  A file from before any of them gains the tables on the first start, and
  a file whose acceptances have no class and term gains them once: each is
  tied to its report's, or its capture's, or the start stops with every
  grade table as it was and says how many records it couldn't tie (see
  [Blossom couldn't start: saved import records](#blossom-couldnt-start-saved-import-records)).
  It also holds the drafts, the decisions about them, and the
  record of every run, one line per node saying what it expected and found.
  A draft is its text and, in a nullable `plan_snapshot` column, the plan as
  data: one JSON document with a version, the plan, and the title, course,
  and due date of each assignment as the run read them. A file from before
  the column gains it on the first start and its drafts keep none: they are
  read as text, never rebuilt from it, and no plan needs making again to be
  read.
  Kept for the school year. A draft nobody decides within two weeks of its
  evening is closed as expired, and one a later plan for the same evening is
  published over is closed as superseded, so one plan waits per evening. Her "too much" signals live here too, with
  any words she added, kept for a week and removable from her page. The id of
  each press is kept with one time, the later of when it was handled and when
  it was issued, and nothing else of it, so a press sent again records
  nothing; a cleanup removes it once more than seven days have passed since
  that time, which can be up to seven days and five minutes after the press was
  handled. Her requests for help live here too, with what a parent did with
  each, kept until resolved and for two weeks after. The id of every request is kept for good,
  and nothing else of it, so a form sent again or an old tab never asks twice;
  requests taken back before ids were kept left none. Her homework notes are
  here as well: each
  note as it stands, its first words, and every change to it, kept until she
  deletes one that was never used. Never used means never added to homework,
  never linked to it, and never named by a request for help, even one taken
  back or long resolved. Deleting removes the note and its history; only its
  id stays, so the form that saved it can't save it again. A used note can
  only be archived, putting one away keeps it, and nothing sweeps them, so a
  copy of this file made as a backup holds her notes and their history too,
  a deleted note included if the copy was made before she deleted it. A note
  saved before notes could be deleted can only be archived, since nothing
  shows it was never asked about.
  Once the homework check-in or its trial has been on, ten more tables hold
  what it keeps: `check_in_keys`, the server's signing key; `check_in_device`,
  the one enrolled device's push address and keys; `check_in_days`, when each
  day was reminded; `check_in_records`, when she checked in;
  `check_in_saves` and `check_in_saved_rows`, the saves made there, by the ids
  of the homework and of her updates; `check_in_sends`, each reminder or test
  with its time, whether it went to Apple or was simulated, and the answer;
  `check_in_switches`, when her sign-ins on a trial copy were ended;
  `check_in_enrollment`, a version raised as the enrollment changes; and
  `check_in_restore`, the restore counter and the latest suspension. None holds
  a title, a note or a message's words. Days, check-ins and saves are swept
  after a week, and the newest 20 reminders and 20 tests are kept.
- `checkpoints.sqlite3` holds a graph's saved state, including a pause at the
  approval gate. It is cleared as soon as a run ends or a decision is made,
  and an expired draft's state goes with it, so it holds only what is
  waiting for a person.
- `traces.sqlite3` holds the framework's trace of each run: every node and
  model call with what went in and came out, for looking into a run that
  went wrong. It holds prompts and answers verbatim, so rows older than two
  weeks are swept at startup, after each run, and every hour the process is
  up; the same hourly sweep expires drafts and removes old signals. A
  redaction hook in
  `blossom/agent/trace.py` is the place to keep names or dates out of it;
  the default keeps everything.

A household's check-in keeps one small file more, `check-in.mark`, beside
`blossom.sqlite3`; see
[The check-in's restore mark](#the-check-ins-restore-mark).

On a household's computer these files are the family's own record. Never
delete them there. The household's `.env` uses the same default paths under
`.local/` as a demo does, so a folder's name alone doesn't say which it is.

To start a demo of made-up data over, stop Blossom and point the three paths at
a new, empty folder, which deletes nothing. The sample week starts over in a
new checkout instead, as [The sample week](#the-sample-week) says. The files of
one demo are a set: the three above and, where the check-in has been on,
`check-in.mark`. A reset includes all of them, and with them every saved draft,
decision, run, and trace. A mark left without its database can stop the next
start with the check-in on, as `database-missing`.

The test suite never opens them. Each test keeps its state in a temporary
folder. A `BLOSSOM_DATABASE_PATH`, `BLOSSOM_CHECKPOINT_PATH`, or
`BLOSSOM_TRACE_PATH` the shell hands the run is set aside until it ends, and
a test that reaches for `.local/`, or for the folder one of those variables
named, is refused before a folder is made or a file opened there, however
the path is spelled. `tests/state_guard.py` holds the rule and
`tests/test_state_guard.py` holds it to account.

The helpers the tests share for preparing settings, opening a record, or
building the application, in `tests/support.py`, work only in such a run.
Anywhere else they refuse before they build or open anything: a script that
imported them would build the application on the defaults, which is the
checkout's own `.local/`, with no fixture there to move them. They ask
whether the guard is really in place behind the application. That pytest is
imported, or what the environment says, is not that.

To look at the application by hand, run the application itself with all three
variables naming files in one folder made to be thrown away. The claim's two
lock files and the sign-in secret are made beside the files those variables
name, so they land in that folder as well, and nothing else is written. A
second checkout is not that: its defaults are a `.local/` of its own, and a
variable left in the shell still names whatever it named.

## Running the planner for real

Copy `.env.example` to `.env` if there is no `.env` yet, put an Anthropic API
key in `ANTHROPIC_API_KEY`, start the app with `.env` loaded (with uv,
`--env-file .env` in place of `--env-file .env.example`, as "With uv" below
shows; the README's PowerShell block loads `.env` when there is one), and
use "Plan today" on her page
or "Plan it" on the parent's page. The model is `claude-opus-5-5`, at high
effort for the planner and medium for the critic, with each answer capped at
16,000 tokens.
The endpoint is fixed in code, so no shell variable can change where a prompt
is sent.

A run is one to six calls, and none when nothing is left to schedule. The
planner is one; only a plan that passes the checks goes to the critic, which
is another; and a plan that fails the checks or the critic's review goes back
to the planner, up to two more times. A run the model cuts short ends with
the call that failed. What it costs depends on the week and the revisions;
the API's usage page says after a run. All of this happens before the plan
reaches her page and the parent's for review, and a review sends nothing
anywhere.

## What the planner shares

Every call carries the evening being planned: its date and weekday, the
household's time zone, and the minutes the evening may hold. When she has
said the evening is too much, the call says so in a sentence Blossom writes,
with the shorter budget; any words she added to that signal stay here.

Each unfinished assignment in the planning window goes in with its class,
title, kind, due date and assigned date, how sure the family is of the due
date given its sources, and what the school reports about it. If the sources
disagree about a due date, the call marks it with a label. What each source
says goes in only when the dates they give contradict the record: none of
them is the recorded due date, or the record has no due date. The school's
instructions go in only when they apply, as the teacher's words; instructions said before,
waiting for a parent's review, or left in the old note field stay out. A
note on an assignment goes in under the name of whose words it is: a
parent's as the family's guidance, and her **Note about the work** as hers.
Her Not yet updates go in with any note she wrote on them. Work she has
reported done is left out.

The call also carries any household rules and system notes about past plans
read from the fixture folder. The critic receives the proposed plan and the
due dates it should treat as uncertain or missing, and a revision receives
the plan it revises and what was wrong with it. With the bundled fixtures,
all of that is synthetic.

Her homework notes are another matter. When she or a parent adds a note to
homework, the assignment it becomes goes in like any other: its class,
title, dates, kind, and the separate Note about the work typed on that form.
The note's original text and its history never go into a planning call as a
separate note record. For a short note, the form can suggest the whole note
as the assignment title. If the family keeps that title, those words go to
Anthropic when the assignment is included in planning. A note that is
waiting, put away, or linked to homework already here doesn't go either; a
date a linked note gives counts only as one more source for that due date. Her
requests for help and her reports about turning work in stay out of every
call.

Homework screenshots go to Anthropic's API only when a parent presses Upload
and read, which sends only the screenshots that upload added; Replace and
read, which sends only the one new screenshot that takes another's place; or
Read on a screenshot review, which sends only the unread screenshots that page
named. Upload without reading and Replace without reading send none. Each
screenshot's usable file name, without its folder, is kept with it so the
review can show it, and is removed with it; it is never sent to Anthropic or
written to Blossom's logs. A review's screenshots, what Blossom read from
them, and any progress saved for later are removed from Blossom's database
file when the review finishes, is discarded, or expires. The removal can wait
for Blossom's next hourly cleanup, or for its next start if it was stopped.
This removes them from the file; it doesn't guarantee they are erased from the
disk, and a backup or a disk snapshot taken while the review was open may
still hold earlier copies.

The full prompts and responses are also kept on this computer, in
`traces.sqlite3` for two weeks, and each run's plan and record in
`blossom.sqlite3`, as "What survives a restart" describes. The model still
processes every call at Anthropic. A parent's review does not call the
model.

## Running for the household

Before the first household start, make the household's settings file from the
example if there isn't one yet, and open it. This never replaces a `.env`
that's already there:

```powershell
if (-not (Test-Path .env)) {
    Copy-Item .env.example .env
}

notepad .env
```

On macOS or Linux, copy `.env.example` to `.env` the same way, only when
there's no `.env` yet. Then check these lines in `.env`:

- `BLOSSOM_TIMEZONE` names the household's own time zone.
- `BLOSSOM_FIXTURE_PATH` is blank, so nothing synthetic is read in.
- `BLOSSOM_TODAY` is blank, so the pages show the real date.
- `BLOSSOM_SAMPLE` is blank, so sample mode is off.
- `BLOSSOM_TEST_COPY` is blank or absent, so the pages don't say Test copy.
- `BLOSSOM_SCREENSHOT_IMPORT` is blank or absent, so homework screenshot import
  stays off: its addresses answer as missing ones and no page offers it. It
  stays off until its save and recovery checks pass.
- The three state paths name the household's own files, never
  `.local/sample/`. The defaults under `.local/` are fine in a folder that
  isn't synced.
- `BLOSSOM_STUDENT_PASSPHRASE` and `BLOSSOM_PARENT_PASSPHRASE` are set and
  differ, for access from the family's devices.

A `.env` written from an example that pinned `BLOSSOM_TODAY` keeps that date
until the line is cleared by hand; a new example changes nothing in a `.env`
already made. Edit the line rather than copying the example again, which
would replace the household's own settings.

Stop the sample and open a fresh terminal before starting the household's
Blossom, since the sample's settings stay in the window that loaded them.
The household's launch reads only `.env`, never `data/sample/sample.env`.
Leave the sample's files under `.local/sample/` where they are; they are not
a start for the household's record.

Her computer, her tablet, and a parent's computer all open Blossom over the
home network, so the pages ask who is there. Set two passphrases in `.env`,
one hers and one a parent's; they must differ and be at least twelve
characters each, a few plain words:

```
BLOSSOM_STUDENT_PASSPHRASE=a phrase only she knows
BLOSSOM_PARENT_PASSPHRASE=a phrase only the parents know
```

Setting one without the other refuses to start, by name. With both set, every
page and route asks for a sign-in first: her passphrase opens her week, a
parent's opens her week and the family review, and a signed-in student who
opens the family review is told it is a parent's page. A sign-in is a cookie
signed with a secret Blossom makes once and keeps beside the database, in
`household.secret` under the same guard as the database, so a restart keeps
everyone signed in. A parent's device stays signed in for a month. Hers stays
signed in until a month goes by without it being used, and for 400 days at
most, the longest a browser keeps a cookie: a second cookie beside her sign-in
says when the device was last used, at most once an hour, and counts only
with that sign-in. "Sign out" ends either.
If that file is ever short or altered, the start stops and names it: delete
it, start again, and everyone signs in once more.

Choose passphrases that are long and unalike, a few plain words each: they
are typed on a tablet, and they are the whole of who is who. Wrong
passphrases from one device are counted, and after ten that device is told
to wait a minute before trying again; a right passphrase in between does
not start the count over, other devices are not affected, and nothing typed
is kept.

If her sign-in expires before she saves an update, Blossom sends her to
sign in, and the sign-in page says "You were signed out, so that wasn't
saved. Sign in, then do it again." The update is not saved, and the note she
typed is not kept through the sign-in; after signing in, she enters the
update again. A parent's form that meets an expired sign-in is answered the
same way. A parent signed
in sees her updates on her page and cannot make one in her name. Her device
cannot mark a check: the gate answers it 403 on the family page's paths. An
update saved from an assignment's details meets an expired sign-in the same
way as one saved from a card. So does a homework note: one written or changed
after the sign-in expired is not saved, the sign-in page says so, and its
words are not kept through the sign-in, so she writes it again.

If a passphrase may have been seen, change it in `.env` and restart: every
device signed in with it is signed out, the other person's devices stay
signed in, and the new passphrase works at once. Each person's cookies are
signed with a key drawn from the secret and their own passphrase, which is
what makes the change take. Changing her passphrase is also how to end her
sign-in on a device that is lost or given away: left alone, that device stays
signed in while it is used at least once a month, for up to 400 days. "Sign
out" forgets the device it is pressed on
and nothing else; to sign every device out at once, stop the app, delete
`household.secret`, and start it again.

Grade reports are a parent's to add, on the Add grade report page. With
sign-in on, a signed-in parent can add one from any device. The review checks
the student line on a report against a keyed form of her confirmed name, made
under a key drawn from `household.secret`, so replacing that file also means
her next grade report asks again whether the name on it is hers; nothing
already saved changes. A paste Blossom can't read as a grade report comes back
with its text, and nothing is saved.

With sign-in off, as a sample or test copy runs, the first grade report or
the first homework screenshot review makes `household.secret` beside the
database, and the grade pages for parents open
only in a browser on the computer running Blossom: any loopback client and
Host, for example `localhost`, `127.0.0.1` or `[::1]`. That mode can't tell
a parent from her on that computer, so
phones and tablets need sign-in for these pages. Never set
`FORWARDED_ALLOW_IPS` and never put a proxy in front of Blossom: either makes
a request from another device look as if it came from this one. With sign-in
off, the browser may also keep a review page, student line included, in its
history.

A grade report keeps the school's own words for her results, notes included,
and school text may contain names. In grade records the student and teacher
lines are never kept as text; only the keyed form of her name is. While a
screenshot review is open, Blossom keeps the student name it read from the
screenshots, as text, with the screenshots, and removes it with them when the
review finishes, is discarded or expires. That removal can wait for the next
hourly cleanup, or the next start. A teacher's name is never kept. A class name given when a
class is first added is at most 60 characters. The term confirmed at the
first setup is at most 20, whether typed under "Another" or the report's own
term chosen with "This report's". These are length limits only.

A `.env` written from an example that named `data/synthetic` needs
`BLOSSOM_FIXTURE_PATH` cleared before the first start with the record in the
file. The family's file is safe either way, since a fixture is read only into
a file the start creates, but the planner would read that set's rules and
notes as the household's.

Start the app so the other devices can reach it, on the computer that stays
on. With uv:

```bash
uv run --env-file .env uvicorn blossom.app:app --host 0.0.0.0 --port 8000
```

With Python and pip in Windows PowerShell, from the Blossom folder, paste
this whole block. It loads `.env` the way the README's sample block does,
without the sample:

```powershell
Get-Content .env |
    Where-Object { $_ -match '^\s*[A-Za-z_][A-Za-z0-9_]*=' } |
    ForEach-Object {
        $setting, $value = $_ -split '=', 2
        Set-Item -Path "Env:$($setting.Trim())" -Value $value.Trim()
    }

.\.venv\Scripts\python.exe -m uvicorn blossom.app:app --host 0.0.0.0 --port 8000
```

Windows asks once whether to allow Python through the firewall for private
networks; say yes for private only. On her tablet or computer, open
`http://<the computer's name>:8000/student/due-this-week`, where the name is
what Windows shows under Settings, System, About, or the computer's address on
the home network. Bookmark it.

With the commands above the connection is plain HTTP, which is fine on the
home network and nowhere else. The homework check-in's phone needs HTTPS: add
`--ssl-certfile` and `--ssl-keyfile` to the same command, each with its file's
path, and open the `https://` address instead; see
[The homework check-in](#the-homework-check-in). Either way, never forward the
port through the router or put the server on the internet. The sign-in tells
the two people apart on the family's own network; it is not a defense against
the internet. Nothing goes in front of the server either: the origin check
compares the scheme and address the server itself was reached by, and a proxy
that ended TLS ahead of it would make every form read as from elsewhere.

### Upgrading and rolling back

Check for SQLite's own files before a database is copied, moved or renamed.
This comes first in the upgrade copy, the rollback and the restore below, and
in [renaming a database](#the-check-ins-restore-mark):

- Stop Blossom, and keep anything that restarts it on its own from doing so.
- Look beside every database name the steps use: the one in place, the name
  it is kept under, the staged or dated copy, and the new name. Look for a
  file with the same name and `-journal`, `-wal` or `-shm` added.
- For a rollback or a restore, be sure that the backup stands alone: one
  complete file, made with SQLite's own `.backup` command, or copied while
  Blossom was stopped and none of those files was beside the database. A copy
  made without its `-wal` file can lack changes that were saved.

Such a file can hold part of its database. SQLite can apply one that is left
beside a different database, which changes what that database holds and
reports no error, and its integrity check can still say `ok`.

If one is there, or you are not sure of any of this, stop there. Do not move,
rename, copy over or delete a database or a file beside it, and do not start
Blossom on them: each database stays together with its own files, under the
names they have. What comes next is a separate decision, made with every set
kept whole.

An upgrade can move data the older version does not read, as the one that
kept the school's instructions apart from the note field did: it moved every
school note whole, however long. Before upgrading:

1. Stop Blossom.
2. With it stopped, make the check above.
3. Copy `blossom.sqlite3` to a dated name in the same folder, such as
   `blossom-2026-09-23.sqlite3`, or make the copy with SQLite's own
   `.backup` command. Keep the copy until the new version has been trusted
   for a while.

To roll back, stop the new version, make the check above, set its
`blossom.sqlite3` aside under another name, copy the dated file back to
`blossom.sqlite3`, and start the older version. Anything saved after the
upgrade is not in that copy. A household that has ever had the homework
check-in on takes the seven numbered steps further down this part instead,
which add the restore signal.

Running the older version on the upgraded file is not a rollback. It cannot
see the moved instructions: assignments show no school instruction, and
nothing tells the planner about them. A school note it saves is found by the
next start of the newer version and, beside instructions already kept, waits
for a parent's review.

A household that has ever had the homework check-in on puts a database back
from a backup in the order below, for a rollback or for any other reason.
The order matters: the signal of step 4 is what tells the next start with
the check-in on that the database beside it came from a backup.

Before step 1, look at the database's file name. Use the database's actual
file name throughout. In steps 2 and 5, `blossom.sqlite3` stands for that
name. In steps 1 and 4, use the corresponding mark name from the table. On
macOS, Linux and Windows alike, the commands below are only for a name that
begins with a letter from A to Z or a digit and holds nothing but those
letters, large or small, digits, `.`, `_` and `-`, as `blossom.sqlite3` does.
With any other character in it, such as a space, a quotation mark or the
dollar sign in `family$SEMESTER.sqlite3`, a command could act on another file
and still say `saved`. If the name has one, or you are not sure, stop here:
run none of the commands, and leave every file as it is. Do not rename the
database or leave characters out of its name to go on. What comes next is a
separate decision.

1. Stop Blossom, and keep anything that restarts it on its own from doing so
   until the last step. Make the check at the start of this part, and go on
   only if it finds nothing. Then check the mark path of step 4: if a link is
   there, the signal would be written into another file. From the database's
   folder, with the mark's own name if the database is not called
   `blossom.sqlite3`, and the name only, with no folder in front of it, on
   macOS or Linux:

   ```bash
   find check-in.mark -prune -type f -links 1
   ```

   Go on only if it prints the name and nothing else, or says that there is
   no such file. In Windows PowerShell, again with the mark's name only and no
   folder in front of it, and with Blossom's own folder in place of
   `C:\blossom`:

   ```powershell
   & "C:\blossom\.venv\Scripts\python.exe" -c "import os, stat; n = 'check-in.mark'; s = os.lstat(n) if n.lower() in map(str.lower, os.listdir()) else None; print(os.getcwd()); print('absent' if s is None else 'plain' if stat.S_ISREG(s.st_mode) and s.st_nlink == 1 and not s.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT else 'STOP')"
   ```

   Go on only if it prints the database's folder and then `plain` or
   `absent`. With no answer, an error, `STOP` or anything else, or if you are
   not sure, stop there and leave every file as it is.
2. Preserve the current `blossom.sqlite3` under another name in the same
   folder.
3. Stage the complete backup beside it, under a name of its own, and verify
   it: every file of the backup is there and whole.
4. Write the restore signal at the mark path of the database about to be put
   in place. For `blossom.sqlite3` that path is `check-in.mark` in the
   database's folder; [The check-in's restore mark](#the-check-ins-restore-mark)
   gives the name for a database called anything else. From that folder, with
   the same name as in step 1 and Blossom's own folder in place of
   `C:\blossom` or `$HOME/blossom`, in Windows PowerShell:

   ```powershell
   & "C:\blossom\.venv\Scripts\python.exe" -c "import os; n = 'check-in.mark'; f = open(n, 'wb'); f.write(b'restored\n'); f.flush(); os.fsync(f); f.close(); print(os.getcwd()); print('saved')"
   ```

   On macOS or Linux:

   ```bash
   "$HOME/blossom/.venv/bin/python" -c "import fcntl, os, sys; n = 'check-in.mark'; full = fcntl.F_FULLFSYNC if sys.platform == 'darwin' else None; save = lambda x: os.fsync(x) if full is None else fcntl.fcntl(x, full); f = open(n, 'wb'); f.write(b'restored\n'); f.flush(); save(f); f.close(); d = os.open('.', os.O_RDONLY); save(d); os.close(d); print(os.getcwd()); print('saved')"
   ```

   Go on only if it prints the database's folder and then `saved`, which it
   says only once the system has confirmed that the signal is on the disk.
   Without that, a power cut could bring back the old mark beside the restored
   database. With no answer, an error or anything else, or if you are not
   sure, stop there: do not put the backup in place, do not start Blossom, and
   leave every file as it is.
5. Put the staged backup in place as `blossom.sqlite3`.
6. Verify the replacement: the file in place is the staged one, whole.
7. Start Blossom.

If Blossom ran during an interrupted restore, stop it, prevent automatic
restarts and repeat both checks in step 1 before resuming. If anyone may have
saved homework while it ran, stop before replacing the database: preserve
that newer work separately before deciding how to continue, and keep the copy
from step 2 as it is. If both checks pass and the backup still needs to be put
in place, write the signal again at step 4 because that start may have used
the first one.

The first start with the check-in on after that finds the signal and suspends
reminders once: the enrolled device is removed, one evening has no reminder,
and the server logs `check-in recovery YYYY-MM-DD: suspended <event>`. The
evening held is the household day of the first such start that completes the
suspension, which is the day of the restore only when that start happens on
it. She turns reminders on again herself, on her check-in page. Whether that
works on a phone that still holds what it was given before the restore has
not been shown on a phone: if reminders do not come back on for her, they
stay off, and her homework pages are not affected.

The first start with the check-in on of a version that keeps the restore
mark, on a database whose check-in tables an older version made, suspends
reminders once in the same way: one evening without a reminder, and she
turns them on again. A database that holds no check-in tables is set up
without a suspension and loses no evening.

Before a version that does not keep the restore mark is started, on a
rollback by hand as on any other, take the check-in's settings out of the
settings file as a group, `BLOSSOM_CHECK_IN` and `BLOSSOM_CHECK_IN_TRIAL`
with the settings that go with them, and leave them out while that version
runs. An older version that serves the check-in reads neither the mark nor
the signal, so nothing it does there is covered by them. The signal stays in
place, unread, until the first later start with the check-in on of a version
that reads it.

### Blossom couldn't start: saved import records

This part of the household guide is for the person who runs Blossom. It is
the file `docs/development.md` in the Blossom folder, so it can be read while
Blossom won't start.

A start can stop with a message that begins "Blossom couldn't start. Some
saved import records have missing or inconsistent report links." Blossom
checks that saved import records have valid report links and, for grade
imports, identify one class and term. The message counts the records it couldn't match, by kind, and never
shows what they hold. That startup attempt did not change or delete any
grade records. It doesn't say whether anything was missing before it ran.

What to do:

1. Leave Blossom stopped while you preserve the file and choose a recovery
   path.
2. With Blossom stopped, check for `blossom.sqlite3-journal` or
   `blossom.sqlite3-wal` beside the database. If neither exists, copy
   `blossom.sqlite3` to a dated name in the same folder. If either exists,
   leave the database and its companion files together and untouched, and
   get help making a consistent copy. Do not delete companion files or
   restart Blossom just to clear them.
3. If this followed an upgrade and you have a backup taken before it, follow
   [Upgrading and rolling back](#upgrading-and-rolling-back) in its order:
   with Blossom stopped, preserve the refused file, stage and verify that
   backup, write the check-in's restore signal as that part says, put the
   backup in place, verify it, and start the version that ran before the
   upgrade, with the check-in's settings taken out as that part says.
   Anything saved after the backup is absent from the restored copy. Do not
   run that version against the refused file.
4. If no suitable backup exists, leave the files untouched and get help
   investigating the startup message. Keep the preserved files until the
   issue is resolved. Blossom has no command that repairs these records.

### Testing on a copy of the household

A test pass on the family's own record runs on a copy, never on the
household's files:

1. Stop Blossom.
2. Copy `blossom.sqlite3` and `checkpoints.sqlite3` into a new folder on this
   computer's own disk, the way "Upgrading and rolling back" copies the
   database: with no `-journal` or `-wal` file beside either one, or with
   SQLite's `.backup` command. Copy the files, never link them: a hard link
   or a symbolic link is the household's own file under a second name. Then
   make an empty file named `TEST-COPY` in that folder. Never serve a test
   from the household's own folder. Never copy a mark file: no
   `check-in.mark`, and no file whose name ends in `.check-in.mark`, goes
   into the copy's folder.
3. If the copy will ever be started with the check-in on, write the restore
   signal at the copy's mark path, after the copy is made and before its
   first start. From the copy's folder, in Windows PowerShell:

   ```powershell
   [System.IO.File]::WriteAllText("$PWD\check-in.mark", "restored`n")
   ```

   On macOS or Linux:

   ```bash
   printf 'restored\n' > check-in.mark
   ```

4. In the new folder, write a launch file such as `test-copy.env` that points
   `BLOSSOM_DATABASE_PATH` and `BLOSSOM_CHECKPOINT_PATH` at the two copies,
   points `BLOSSOM_TRACE_PATH` at a new `traces.sqlite3` beside them, and sets
   `BLOSSOM_TEST_COPY=1`. Never put these lines in `.env`.
5. In a fresh terminal, load `.env` and then that file, the way "The sample
   week" loads its launch file after `.env`. `BLOSSOM_SAMPLE` stays blank:
   the app refuses to start with both flags on.
6. Start it on a port other than the household's, such as 8001.

A copy made this way is suspended at its first start with the check-in on:
no device is enrolled on it and its first evening has no reminder, whatever
the household's own server holds. The check-in on a test copy hands every
reminder to the stand-in, which sends nothing; a send setting of `apple` is
refused beside `BLOSSOM_TEST_COPY`.

Every page then says "Test copy", the sign-in page included. A browser that
uses both the household's Blossom and a test copy on the same computer has
to sign in again when it switches. The copy holds the family's real data, so
keep the folder private, out of any synced or shared place, and delete it
after the pass.

`TEST-COPY` is a declaration by whoever made the copy: this folder holds
files copied from the household's for a test. Blossom checks what it can
before it opens anything. With `BLOSSOM_TEST_COPY` on, it refuses to start
unless the folder each state file really lands in holds `TEST-COPY`, and it
refuses any state file already there that is a hard link, a symbolic link,
a junction, or anything else but a plain file. That covers each database,
SQLite's `-journal`, `-wal` and `-shm` files beside it, the two `.lock`
files and `household.secret`; a file not there yet is made by the start as
usual. With the flag off, it refuses to start when a state folder holds
`TEST-COPY`, whether the folder is named directly or reached through a
symbolic link or junction, so a marked folder never runs without its label.

These checks can't tell where the data came from. They hold for a copy made
as above, on local storage, that no other program changes while Blossom
checks or runs it. Four things are outside them:

- a `TEST-COPY` file put in the household's own folder, which makes that
  folder pass for a copy and shows only when the household's own Blossom
  next starts and refuses it.
- files swapped by another program during the check or the run.
- network mounts, where a link made on the server can't be seen.
- a state file in an unmarked folder that is a hard link to a file
  elsewhere. Both names refer to the same file. With the test-copy flag
  off, the checks do not reject that hard link, and writing through either
  name changes the shared file.

### The homework check-in

The homework check-in is off unless `BLOSSOM_CHECK_IN` is set. On, it serves
her daily check-in on her week and its own pages, and it needs both
passphrases and `BLOSSOM_CHECK_IN_ADDRESS`. `BLOSSOM_CHECK_IN_TRIAL` is a
separate switch for trying the check-in on a sample week, and the two are
refused together. With both off, nothing of the check-in is mounted, served
or started, no check-in table is made, no mark file is examined, read or
written, and check-in data a database already holds stays exactly as it is,
for any number of starts.

A message, which is a reminder or a diagnostic test that no page offers, has
one of three delivery modes:

| Mode | On the household's server | In the trial, on a sample week |
|---|---|---|
| Disabled, the default | `BLOSSOM_CHECK_IN` unset | `BLOSSOM_CHECK_IN_TRIAL` unset |
| Simulated | `BLOSSOM_CHECK_IN=1`, with `BLOSSOM_CHECK_IN_SEND` unset or `stand-in` | `BLOSSOM_CHECK_IN_TRIAL=1`, with `BLOSSOM_CHECK_IN_PUSH` unset or `stand-in` |
| Apple | `BLOSSOM_CHECK_IN=1`, `BLOSSOM_CHECK_IN_SEND=apple`, a contact, and the launch mode `household` | `BLOSSOM_CHECK_IN_TRIAL=1`, `BLOSSOM_CHECK_IN_PUSH=apple` and a contact |

- Disabled: nothing new of the check-in is stored, and nothing is sent or
  logged. Check-in data already in the database stays as it is.
- Simulated: the check-in's records are kept in the database, each send among
  them, marked simulated. No message leaves the computer. An evening's
  reminder is logged as `sent (simulated)`.
- Apple: the same records are kept, with each send marked as Apple's. Apple's
  push service receives the device's push address, the message encrypted for
  that device, and a signed token that holds the contact. The message has fixed
  words and the address to open, and names no homework. An evening's reminder
  is logged as `sent (apple)` once Apple accepts it, which doesn't say that the
  phone showed it.

On the household's server, any other launch mode is simulated whatever the send
setting says, and has no evening schedule. The household's settings and the
trial's are separate: `BLOSSOM_CHECK_IN_PUSH` is read only in the trial, and
`BLOSSOM_CHECK_IN_SEND` only with `BLOSSOM_CHECK_IN` on. The trial has no
evening schedule either: it sends only when someone asks for it, and logs no
`check-in reminder` line.

Three settings are read only while `BLOSSOM_CHECK_IN` is on, or in the one
case named for the contact:

- `BLOSSOM_CHECK_IN_SEND` says where the household's reminders go.
  `stand-in`, the default, records what would have been sent and sends
  nothing. `apple` sends to Apple's push service; it needs
  `BLOSSOM_CHECK_IN_CONTACT` and is refused at the start beside
  `BLOSSOM_SAMPLE`, `BLOSSOM_TEST_COPY` or `BLOSSOM_TODAY`. Any other word is
  refused by name.
- `BLOSSOM_CHECK_IN_CONTACT` is the `mailto:` or `https:` contact a push
  service is given with each reminder. It is read while the trial is on, and
  while the check-in is on with the send setting at `apple`. It is checked
  exactly when it is read, a refusal names the variable without repeating the
  value, and a value that is not read is not looked at and reaches no request
  and no log.
- `BLOSSOM_CHECK_IN_DAYS_OFF` names the days with no evening reminder besides
  weekends: dates and `first:last` ranges joined by commas. Days off stop the
  scheduled reminder only; her check-in pages stay as they are.

`BLOSSOM_CHECK_IN_LAUNCH` is never a line of the settings file. Whatever
starts the server for the household sets it in the server's environment to
`household`; a start made to check a deployment sets `private-check`. Only a
`household` start schedules the evening reminder or can reach Apple's push
service. A start with the launch mode missing, blank or any other word is
held the same way and logs, once,
`check-in reminders are held because the launch mode is missing or unrecognized`;
a `private-check` start says nothing about the launch mode. A held start and
a private check make no schedule and hand every message to the stand-in,
whatever the send setting says. They still check the restore mark when they
start, as a household start does, and that check can hold an evening, remove
the enrolled device and raise the counter. On a database with nothing to
recover they leave the check-in's day, send and counter records as they are
for as long as they run, and a household start afterward still catches up.

The schedule. On a weekday that is not a day off, at 5:30 PM in the
household's time zone, a household start works out whether the enrolled
device is due the day's reminder and hands it over if so. A household start
that begins later catches up until 6:30 PM. Nothing is handed over by the
schedule from 6:30 PM on, judged by the server's own clock at the moment of
the hand-over. A scheduled reminder asks the push service to drop it at
7 PM, as a lifetime in whole seconds counted at the hand-over; when a phone
shows a message is outside what the server decides. A day has at most two
hand-overs: a first one and, only after the push service refused it, one
more at least five minutes later and before the 6:30 PM close of that same
evening. An answer that is accepted, or that cannot be read, ends the day.
A device enrolled after such an answer gets no second reminder that day; a
device that replaces another after a refusal may receive the one remaining
try.

HTTPS. A phone enrolls and receives reminders only from a page served over
HTTPS, so with the check-in on the server is started with a certificate and
its key for the name in `BLOSSOM_CHECK_IN_ADDRESS`, and it ends TLS itself:
nothing goes in front of it, as with plain HTTP. A certificate warning in a
browser is a reason to stop and look, never something to click through.
Whether the certificate and the launch are set up correctly is shown on the
installed server, not by anything in this repository.

The server's log. With the check-in on, each start writes one line about
recovery before anything is served, when it can: a start that is stopped
abruptly, or whose log write fails, can leave none, and its absence says
nothing either way. The line is one of:

- `check-in recovery YYYY-MM-DD: suspended <event>`: this start suspended
  reminders, and the date is the evening held.
- `check-in recovery YYYY-MM-DD: on record <event>`: this start suspended
  nothing, and the database holds the record of an earlier suspension, with
  that suspension's own date.
- `check-in recovery: none on record`: this start suspended nothing and the
  database holds no such record.
- `check-in recovery YYYY-MM-DD: not completed: <label>`, or the same
  without the date: a suspension did not commit, and the start was refused.
- `check-in recovery YYYY-MM-DD: outcome unknown: <label>`, or the same
  without the date: Blossom could not establish whether a suspension
  committed, the start was refused, and the next start reads the database
  and the mark and continues from what it finds.
- `check-in recovery YYYY-MM-DD: start refused: <word>`, or the same without
  the date: the start was refused for the reason the word names, listed in
  [The check-in's restore mark](#the-check-ins-restore-mark).

One more line can stand beside `on record` or `none on record`:
`check-in recovery: mark not repaired: <label>`. The start goes on.
Beside `suspended` it can be
`check-in recovery: suspension not flushed: <label>`: the suspension stands
and the start goes on, but a power cut soon after could undo it, and the next
start would then hold one more evening.
`<event>` is 32 hexadecimal digits that name one suspension and mean nothing
else. `<label>` is the kind of error, one of a short fixed list, never its
message. No recovery line says anything about an evening's reminder.

A household start logs a line for each day, `check-in reminder YYYY-MM-DD:` and
the outcome, as `.env.example` lists them. A day can have more than one: a
refused reminder and its retry each log a line, a restart can log another as it
works the day out again, and so can an error. More lines don't mean more
reminders: the outcome on each says whether anything was handed over. No line
of either kind holds a contact, a key, a device, a counter, a file name someone
chose or an error's message.

The database keeps the date and the `<event>` of its latest suspension with
no day limit, and every backup made after that suspension carries them,
until a later suspension in that database replaces them. Marks, signals and
temporary files are never part of a backup.

Turning reminders on again. After a suspension no device is enrolled. She
turns reminders on again herself, on her check-in page, and one device is
enrolled at a time. The server accepting her request is tested here; that it
succeeds on her phone after a restore is not established by anything in
this repository.

### The check-in's restore mark

Beside the database, the check-in keeps a small mark file that holds a
counter. The database holds the same counter, and both move together each
time reminders are turned on or stopped, a device is removed, or a reminder
is reserved. At every start with the check-in on, in every launch mode,
Blossom compares the two before anything is served. A database behind its
mark, a mark that is missing or damaged beside a database that has been in
use, or a restore signal at the mark path, each lead to one suspension: the
enrolled device is removed, one evening has no reminder, and she turns
reminders on again. The evening held is the household day of the first such
start that completes the suspension.

The mark is named after the database file, in the database's own folder:

| Database file | Mark | Temporary file |
|---|---|---|
| `blossom.sqlite3` | `check-in.mark` | `check-in.mark.tmp` |
| any other name, such as `family.sqlite3` | `family.sqlite3.check-in.mark` | `family.sqlite3.check-in.mark.tmp` |

The temporary file exists only while a mark is being written. A mark, a
signal and a temporary file are never part of a backup. With both
`BLOSSOM_CHECK_IN` and `BLOSSOM_CHECK_IN_TRIAL` off, and under the trial, no
mark path is examined, read or written. A database copied into place by
hand with no signal, whose counter equals or exceeds the mark left beside
it, is not told apart from the one that was running: that is why a restore
by hand follows
[Upgrading and rolling back](#upgrading-and-rolling-back).

A restore tool writes the signal as `restored`, a space, 32 hexadecimal
digits and a line end, and the digits come back as `<event>` in the log. By
hand the short form, `restored` and a line end, is enough, and Blossom then
picks the digits itself. The signal step belongs to three procedures and no
other: putting a database back from a backup, making a test copy, and
renaming a database onto unused names.

Renaming a database changes the name of its mark. With Blossom stopped:

1. Stop Blossom, make the check at the start of
   [Upgrading and rolling back](#upgrading-and-rolling-back), and go on only
   if it finds nothing.
2. Look in the folder for the three names the database would have: its new
   file name, the mark name and the temporary name that go with it. If any
   of the three is taken, stop here and read the paragraph after these
   steps.
3. Give the database its new name.
4. Either give the old mark the new mark name, which keeps the same history
   and suspends nothing, or leave the old mark where it is and write the
   restore signal at the new, unused mark path, after which the next start
   with the check-in on suspends once. For a database renamed to
   `family.sqlite3`, from its folder, in Windows PowerShell:

   ```powershell
   [System.IO.File]::WriteAllText("$PWD\family.sqlite3.check-in.mark", "restored`n")
   ```

   On macOS or Linux:

   ```bash
   printf 'restored\n' > family.sqlite3.check-in.mark
   ```

5. Point `BLOSSOM_DATABASE_PATH` at the new name and start Blossom.

If any of the three names is taken, the procedure stops. Find out whose
files they are, and confirm that the set they belong to, its temporary file
included, is retired: no server is set up to use it and none will be. Only
then can a recovery go on, and that is a separate decision with its own
steps, not part of this guide. No step here writes over, takes away or
relocates a mark or a temporary file that is already at the destination: it
may be the only evidence of a database that is live or not yet identified.

A start with the check-in on that cannot make a safe transition is refused
before anything is served, and nothing is served until someone acts. The
refusal names `BLOSSOM_DATABASE_PATH` and the mark, says only what that
start established, and the log line carries one of these words:

| Word | What the start found | What to do |
|---|---|---|
| `mark-unsafe` | The mark path or its temporary path holds something that is not a plain file with a single name: a link, a folder, a file with a second name | Look at what is there and find out whose it is before anything else. The files stay as they are until a person who knows has decided |
| `name-reserved` | A database, saved-state or trace path bears a name kept for marks: `check-in.mark`, `check-in.mark.tmp`, a name ending in `.check-in.mark` or `.check-in.mark.tmp`, or `blossom.sqlite3` in other letter case | Point the variable the refusal names at another file name |
| `mark-unreadable` | The mark path could not be examined or read, for a reason other than the file not being there | Repair what keeps the file from being read, such as its folder's permissions or the disk, and start again. The file itself stays as it is |
| `database-missing` | A signal, a counter above zero or a damaged mark stands beside a database that is missing or empty: a restore that did not finish, or a mark left where its database is gone | A person finishes putting the complete database in place, or decides to abandon the restore. Until then the files stay as they are |
| `counter-unreadable` | The counter in the database is not a value Blossom writes | Nothing in Blossom repairs a counter. Use the procedure below for homework access |
| `counter-exhausted` | The counter is at its last value and the start needs a suspension it has no room for | The same |
| `restore-waiting-on-counter` | A restore signal stands beside a database whose counter is unreadable or too near its end to carry the suspension and a new enrollment after it | Use the procedure below for homework access. Do not edit, delete or move the mark or the signal. Do not restore an older database to repair a counter or a mark. Recovering the counter needs a separately reviewed procedure, and reminders wait for it |

Homework access while the check-in cannot start. When the household's files
are complete and whole, and only the mark or the counter is at fault:

1. Confirm that the set is complete and healthy. A set that is incomplete
   or in doubt stays stopped until a person has dealt with it.
2. Take `BLOSSOM_CHECK_IN` and `BLOSSOM_CHECK_IN_TRIAL` out of the settings
   file, with the settings that go with them, so that both are off.
3. Check the settings file and start Blossom.

She then reads and saves homework, and nothing of the check-in runs.
Returning to stand-in is not enough: a start on the stand-in still checks
the mark and is refused again. Do not touch the mark files while the
check-in is off: the mark, the signal, any temporary file and the server's
log stay exactly as they are. Never restore an older database to repair a
mark. The suspension that was pending still happens, once, at the next start
with the check-in on.

The counter has far more room than any use reaches. If it ever runs out,
turning reminders on is refused, with the answer the page already gives when
reminders cannot be turned on and one log line,
`a check-in enrollment was refused: CounterExhausted`, and the
scheduled reminder is not handed over, with
`check-in reminder YYYY-MM-DD: failed: CounterExhausted` once that day.
Stop, a parent's Turn off and the removal of a device the push service
reports gone keep working. A test message from the enrolled device is still
sent, and on a household start with the send setting at `apple` that is a
real message. To stop every kind of check-in activity, turn both switches
off.

## Homework notes

**Write down homework** saves a note in her words, with the class and due date
optional. She can edit it, archive it, or ask for help about it; her parents
can read it but not change it. A note stays out of every plan until it is
added to homework. A note never used can be deleted with its history, and
"What survives a restart" says what counts as used.

**Add it to homework** asks for the class and a title, with a due date, the
kind, and a Note about the work optional; a parent can do the same from
Family review, and what a parent fills in is marked as theirs. Nothing is
guessed from her words. **Save details** keeps them on the note, which stays
a note. **Add to homework** makes the assignment once and keeps the note on
it as evidence. When homework with that class and title is already here, the
form asks whether it is the same homework or a separate assignment, and
nothing is merged on its own.

**Link to homework already here** searches by class or title, Done and older
work included, and joins the note to one result without changing that
assignment; a date the note gives becomes one more source for its due date.
A joined note can be moved to other homework or unlinked, which puts it back
among her notes with its details kept and withdraws only its date.

## Adding assignments

The family page has a fold, "Add assignments", with the two ways in. The
first is a box for the school portal's own text: open the homework page, the
weekly summary, or the school's "Missing" email, select the text, copy it,
and paste it whole; "See an example" shows the shape. The reader knows the
portal's line shapes: the day headers, with or without a bullet before them,
the course lines, the ``Assigned: <Title>: (Due:MM/DD/YYYY)`` and
``Due: <Title>:`` cards, the summary's one-line cards, the download's
trailing backslashes, and the email's one line per assignment with the grade
"Missing". It reads them into assignments and into the portal's claims about
their dates, with where each claim was read: the assignment's own line or
the day's header. One item seen under an assigned day and again under a due
day, often in two weeks, is one assignment, matched by its course and title
as the portal writes them.

"Preview assignments" writes nothing. The review page groups what was read
by school week, Monday to Sunday, so work due on a Sunday sits in the week
before the one the portal's Sunday-first picker shows it under, and heads
each week with a count: new, updates, already saved. Each card says exactly
what saving would do. New work is saved as new. A date that differs from the
saved one is shown beside it, "Saved due date" and "Pasted due date", and is
saved as evidence beside the saved date, which stays, so her page can say
the sources disagree. A record with no due date takes the pasted one; an
assigned date the record lacks is filled in. Work that comes round
again under the same name, a weekly practice named again a week or more
from the saved date, or twice in one text a week or more apart, is not
merged in silence: the card asks whether it is the same assignment with its
due date changed or new work. Saying it is the same moves the saved date to
the pasted one, or folds the later card into the first; saying it is new
work makes a row of its own. Either answer is kept, so the next paste of
that text finds the right row and asks nothing, and the same answer sent
twice, from a retry or a page left open, changes nothing.

When the record can't tell which homework a row is about, the card asks. That
happens when the row has the class and title of homework made from her note
and no parent has said yet whether it's the same homework, or when two or more
saved assignments share the row's class and title and its due date doesn't
pick out exactly one. The card lists each of them and "Different homework with
the same title", and nothing is chosen in advance. Same homework puts the
school's dates, reports, and instructions on her assignment and leaves her
note and her dates alone; a school date that differs is kept beside hers.
Different homework makes the school's own assignment, whose id comes from a
token the review page makes once, so a retry finds that assignment instead of
making another. The answer is kept, so the next paste of that work lands
without a question. An undated report, such as a Missing email, that could
mean more than one assignment asks for each report, and placing one report
never places another. An entry with no dates that could mean more than one asks
which homework it is. The same entry typed again lands where it went without a
question, and a changed one asks again. Each Missing line is its own report, read apart from any
portal card with the same title, so two lines in one paste can go to different
homework, while lines that can mean only one homework share its card. The email's leading date is shown but never read as
a date. A paste that repeats text already saved lands where it was saved and
asks nothing. A parent's typed note never replaces the note she gave her own
homework: the review says her note will stay and that the other changes can
still be saved, and the family page says so again after the save. A note of
hers that waits with the row's class and title is offered to link, unticked,
with her words and day, even on a paste that adds nothing else. Ticked, the
save links it to the homework the row lands on and keeps her day as a claim
beside the school's.

A card that would save new homework, or that asks which homework it is, also
offers "Is this homework already here under another name?". Its search finds
homework by class or title, Done and older work included, twenty to a page,
and never picks for the parent. Find, Next, Previous, Choose, and Remove only
show the review again, with the draft and every answer kept; Save is the one
press that writes. A chosen assignment is shown under both names with both
dates, and the choice can be removed before saving. Saving puts the row's
dates, reports, and instructions on that assignment and keeps its own name,
her note, and its history. The choice is kept as a `renamed` answer for the
school's class and title, so the next paste of that work lands there without
a question, under the usual date rules. Once an assignment with the school's
own name exists, a card asks which, listing both. Two assignments are never
combined: where a question lists homework an earlier answer kept apart, it
says so, and says that combining them isn't available here.

The type, homework
or task, is suggested from the title, paperwork and materials being tasks,
and can be changed on any card, a saved one included; a parent's choice is
kept as theirs, and the type typed with an entry corrects a saved row the
same way. A choice is a select changed from what the page showed; a card
left as shown is no answer, so when several cards are about one assignment
a type chosen on any of them, a folded one included, is the assignment's,
and two cards choosing different types stop the save until one is picked.
A page that comes back because a question is still open keeps every choice
made on it, the folded cards' answers and the questions answered already
included, and says whether the question is one it put or one the record
raised since. The card shown for
an assignment decides its type: a change made on it, a change back to what
the reader suggested included, stands over any choice a folded card carried. Several cards about one saved assignment in one text compose: the
date one moves, the instruction another brings, and the assigned date a
third fills all reach the one row, every date observation with them, and the count on
return says how many assignments changed, not how many cards. The Save
button counts a question waiting for an answer as a save. "Save N assignments" writes all of it
in one step and returns to the family page with what was added, updated, and
unchanged; "Edit" goes back with the text or the fields as they were;
"Cancel import" writes nothing. Pasting the same page or week again is safe:
what is there already is said to be, and nothing is added twice, even from
two tabs at once.

Lines the reader did not take are listed first, as text that needs review,
with their line numbers, so nothing is dropped in silence. A line shaped
like a day or a card that does not read as one, ``(Due:TBD)`` for instance,
is listed there and never taken for a teacher's words, and it ends the card
before it.

What a teacher writes for a subject apart from its cards, under the subject
and a hyphen, is the teacher's note, and each note is read as tasks: the
words of each task, whether it is homework, may be homework, or is not an
assignment, and a due date only where a "due" or "by" statement in its words
settles one; the school day the note is listed under is never taken for a
due date, and a January date with no year in a note listed in December is
read in the following year. A task joins the one card of its class and
title read under a school day of the task's week when the task settles no
date, settles the card's due date, or was first listed on the card's day;
the card then shows the note with its words, both dates where they differ,
and a tick of its own, and adds the note's date and words only when that
tick is selected. Every other task is a card of its own, with the note's
words beside it and a tick; where a card of its name is in the same text,
it asks whether it is the same assignment or new work, with both dates.
Every note starts unselected, homework or not, unless it is saved already;
the review says how many notes it read apart from how many are selected.
Notes that are not read as homework sit under their own headings, "Notes
that may be homework" and "Notes with no homework". A note's card left
unselected saves nothing, and is not remembered: the next paste shows it as
it first was.
Each has a title to correct and one due date choice: the date as the note
says, each date the note leaves open or names, "No due date yet", or another
date. A date the family gives is saved as the family's entry, not the
school's. A title or date changed on a selected note's card is written only
from a review that shows it: Save comes back with the review updated and
writes nothing, and "Review changes" does the same at any time; "Edit" and
"Edit the text" keep the text and say that the selections, titles, and dates
are not kept. A saved task keeps the note's words as one of the school's
instructions under the school day it was first listed under, and the next
paste of the same text finds it by its class, those words, and that day,
whatever its title or due date, and says it is saved already. A note with a
line only shaped like a day, a Missing line, a card, or a mail program's date
line is read as no task and stays whole under text that needs review.
Homework screenshots read a card
with a class and words, no label and no due line, under a day heading, as a
teacher's note by the same rules, with that review's own ticks, title and
date corrections, and recognition by words and school day; its words are
shown there and not edited, and one with no day heading above it is listed
with the cards whose date couldn't be told.

The teacher's instruction under a card is the school's, kept apart from
anyone's note, line breaks and all, once for its assignment however many
cards or pastes bring it: the same words under an Assigned card and a Due
card are one instruction, and a card's day says where it was read, never
that it is newer. The first instruction an assignment gets applies. A paste
that brings a different one, or several at once, asks on the card which of
the school's instructions apply now, listing the saved ones and the new, each
with where it was read; nothing is ticked in advance, and "No school
instruction applies now" is its own answer. Nothing of the text is saved
until every such question is answered, and whatever is not chosen is kept as
history, so nothing the school said is lost. Saved with such a question left
unanswered, the page puts the focus on a summary that names it, and keeps
every answer given on the other cards. All the cards about one
assignment in one text are one question, asked once, on the first card of the
text that lands on it. A choice made on a page the instructions have changed
under since, from another tab or a retry, is refused whole, with the choice
that was not saved said in words beside the instructions as they stand now and
nothing ticked, so it is never carried onto facts it was not made against; a
choice that already stands saves nothing more. The answers on every card of
one assignment, one that ticks nothing among them, are each checked the same
way before any is taken with another, and answers that ask for different
things choose nothing and are said back as not saved. A form the page did not
write, a field sent twice among them, or an answer to a question the page did
not put, is refused whole, and what it chose that can be read is said back as
the parent's unsaved choice on its card, with nothing ticked, even when the
text puts no question there now; the card then offers "Review school
instructions". The page signs the answers to which homework each card is that
it was made with, and each question it asked about the school's instructions
with the revision and assignment it showed, so a save knows which questions it
really asked. A form without that signature, or one from before a restart, is
read as a page made before those answers that asked nothing. The instructions'
words travel in the form encoded, so a browser's line endings never change
them; an instruction longer than any paste, kept from before, travels by its
row, in a choice shown as not saved too, even while its card waits on which
homework it is.

The family page's rows show the
instructions that apply as "From the school", in the order of their words,
which means nothing else, with any said before, or waiting for review, in a
fold beneath. A card on her week leaves them to the assignment's details and
says only when they cannot be read. The assignment's details say them first, before her update, in
the same order, each named by the channel its own row came from, "From the
school portal" or "From the school email", or "From the school" when the row
keeps none; what waits for a parent's review, a school note left in the old
note field included, is listed in the open under its own heading, and only
what was said before is folded. A card on her week whose instructions apply or
wait links to them with "Read instructions". The family page says these are the
school's words, and that which of them apply is the family's choice, which
changes neither the school's record nor her own updates. The family's
reading of the details, and the family page's rows, offer "Review school
instructions", where a parent, or the household with the sign-in off, can
restore an earlier instruction, retire one, settle one waiting for review, or
say none applies;
opening it writes nothing, and it saves by the same rule as the paste. A save
returns to the page with what it did, said as standing only while nothing has
changed since, and signed by the running Blossom, so an address worked out by
hand, or one from before a restart, says nothing; a save that none applies
says so in its own words. A save the file refuses is tried once, never again, and the
answer that was not saved is shown, from the record read once more or, when
that fails too, from a page that reads nothing, which says a choice made by
reference to a row was selected by reference and that its text could not be
read. She reads the instructions
and never the control. A note typed by a parent shows as "A parent wrote",
and the planner is told whose words a note is, and the school's instructions
that apply as the teacher's; a school note left in the old note field, which
no one chose, is shown apart as not yet reviewed and never reaches a plan.
The record keeps where each fact came from, the row itself, its note, its due
and assigned dates, and its type, so her page can say "Entered by a parent";
a parent's typed note fills the note or replaces the saved one.

A "Missing" line in the school's email is kept as what the school reported,
with the day: the email's own date when the paste carries its date line, a
``Date:`` or ``Sent:`` header, a forwarded "On Tue, Sep 8, 2026 at 9:14 AM
... wrote:", or the line "Tue, Sep 8, 2026" itself, otherwise the day it
was pasted, and both pages say which; the day it was pasted is the day the
text was first previewed, carried through the review, so a review that
spans midnight saves the day the page said; the date line is read where it
stands, before the lines it dates, and a date inside a title or an
instruction never dates the email. When one text holds the email and the
portal's page, or the two are saved one after the other, each fact keeps the
channel that gave it: the report is the email's, the dates and the
instruction are the portal's, whichever named the assignment first. The date the
email writes beside an assignment is kept as the text it is, "The email
writes 09/09 beside it, which it does not explain", and is never a due date.
Her page shows the report as a banner on the card, "The school reports this
missing", with the source and the day; the family page lists the same under
"Still open" in Recent activity, whatever its age and outside the ten, beside
her own word about the work and a family check on it, and puts a "done" of
hers that stands beside a school "missing" first, as worth checking together.
Her update or a family check on such a row in the last seven days is an entry
of those days too, a plain row that links to the row.

The second way in is one assignment by hand: a course as the portal names
it and a title are required; a due date, an assigned date, the type, and a
note are optional, and a type left as it is keeps a saved assignment's type
and takes the title's suggestion for a new one, so an entry that only adds
a date or a note to a saved task leaves it a task. A date more than a year from today is refused, since it
is almost always a mistyped year. A form that fails comes back with every
field as it was, the failing field named and focused, and the fold open. An
entry is reviewed the same way before it is saved, and its date is the
family's own claim, which her page names as such.

What is never kept: the heading's first name, grades other than "Missing",
and anything the reader did not understand; a line in the email's shape with
another grade is left for review. A teacher's name inside an instruction is
kept with it, as the portal shows it, since the instruction is the
assignment's.

A plan is made from the week as it stands. When work is saved into a waiting
plan's window, or a date, a type, a note, a status the school reports, or
what a source says about a date, or which of the school's instructions
apply, changes there, both pages say so, "Assignments changed after this plan was
made", and the plan is not approved as it stands; plan again. Saving what is
on record already, or work due well past the plan's week, changes nothing
the plan was made from, and a plan a parent has decided is history, measured
against the week no more. A saving and a decision never cross: the saving
waits the moment a decision takes, and a decision after a saving is refused
as stale. A household file from before this schema is brought
up to it on the first start: columns it lacks are added, the index a
version between made on the claims, which held each claim once, is dropped
so that every observation is kept, and status reports the file holds twice
for one channel, status, day, and date beside the work are folded to the
first before the index that keeps them once is made. An index that leaves out
that date is made again with it, so two Missing lines of one day with
different dates beside them are two reports. No assignment and no claim is dropped or
rewritten. A school note in the old note field, from a file written before
the school's instructions were kept apart, is moved into them once, in the
same transaction: each is kept, checked to be kept exactly once, and only
then cleared from the field with its mark; her notes and a parent's stay
where they are. A school note found in the old field later, beside
instructions already kept, waits for a parent's review, and the family page
says so with a link to the review. The steps in "Upgrading and rolling back"
come first.

## The sample week

`data/sample/` is a second synthetic set for showing Blossom: four ordinary
assignments in the school week of September 7, 2026, each with one date from
the school portal and nothing disputing it, so the opening view is a plain
week rather than the awkward cases the main fixtures exist to exercise. Its
launch file, `data/sample/sample.env`, points the fixture path at it, pins
the clock to Monday the seventh, puts the three state files under
`.local/sample/`, and sets `BLOSSOM_SAMPLE=1`, which marks both pages
"Sample week". Load it after `.env`, so the household's time zone and the
model key come from there and the sample's own paths and clock apply.

Run the sample from a checkout in an ordinary local folder, outside OneDrive,
Dropbox, iCloud Drive, Google Drive, or any other synced storage. The sample
keeps its state in the checkout's `.local/sample/`. Blossom refuses to keep
state in a folder OneDrive, Dropbox, iCloud Drive, or Google Drive syncs, and
the sample refuses state paths outside `.local/sample/`, so pointing the three
paths elsewhere won't start the sample from such a checkout.

Before starting the sample, check that your terminal has no `BLOSSOM_`
settings already set. Some shell profiles set them even in a new terminal.
These settings take precedence over the sample files. A database,
checkpoint or trace path among them that points outside `.local/sample/`
stops the sample from starting, and the others can change how it runs.
This prints the names of any that are set, and nothing else:

```bash
uv run --no-env-file python -c "import os; [print(k) for k in sorted(os.environ) if k.startswith('BLOSSOM_')]"
```

If it prints any names, stop here and start the sample from a terminal
without them. Otherwise:

```bash
uv run --env-file .env --env-file data/sample/sample.env uvicorn blossom.app:app --reload
```

The README's [Start the sample](../README.md#try-it-locally) block does the
same loading in PowerShell without uv: the household's `.env`, or the
example when there is none, followed by the sample's paths and clock.
"Other ways to start the sample" below covers uv in full, and macOS and
Linux. Neither Python nor the app reads `.env` automatically.

The variables last for that PowerShell window. Use a fresh window when
switching from the sample to the household's own settings. Without a key in
`.env` the pages work and the plan button is not offered.

A short tour works without a key. From her page, My week:

1. Open the Geometry assignment's **Details**, choose **Done**, and press
   **Save update**.
2. Beside the saved update, open **Other turn-in options**, choose
   **Still to turn in**, type one next step, and press **Save hand-in update**. Go **Back to the week**
   and open **To turn in**, where the Geometry work waits with its next step
   and **I turned it in**. Done alone puts nothing on that list.
3. Open **Write down homework**, type a made-up note, leave the class and
   date empty, and press **Save homework note**.
4. Under **Ask a parent for help**, add a short note if you like and press
   **Ask a parent for help**.
   In **Family review**, under "Help she asked for", type a reply and press
   **I can help**. Back on My week, press **Refresh replies** to see it.

To start over with a fresh sample, stop Blossom and follow the sample setup
in a new local checkout. Your previous sample files stay where they are. The
sample's assignments are read from `data/sample/` when a launch first creates
the sample's folder, so a fresh sample shows the set in its own checkout's
`data/sample/`.

Her page shows two items due that week as active cards, each saying its
date is from the school portal, the signed syllabus folded under "Finished,
due this week (1)" as her own update, and the reading log, assigned that Monday and
due the next, under "Assigned this week, due later"; the following week shows
the same reading log as due. The syllabus update is the one report the set
carries, in `data/sample/student_reports.json`, seeded with the assignments
when the sample's file is created; the main fixtures carry none. Her homework
notes are in `data/sample/homework_notes.json`, planted the same way through
the store's own paths: one waits with no class yet, and one was added to
homework as "Quiz 1 review" in Geometry, due September 21, which the school's
portal later confirmed with the same date and an instruction, answered as the
same homework, so pasting the school's card for it asks nothing. A fresh
sample starts with that one update and nothing she has done since. A plan
made for that evening lists no dates to clarify,
because nothing is missing or contested. "Previous week" shows an empty week,
and the main fixtures under `data/synthetic/` keep the disagreement, the
contradiction, and the undated form for when those are the point.

`data/sample/prepared_plan.md` is a written plan for the same evening, for
the case where live planning is not available while the sample is shown. It
was not made by the planner and no review of it has run, and it says so at
the top. Show it as prepared, never as a plan the system made or one that
passed its checks; the app has no way to serve it as a plan, by design.

## Other ways to start the sample

The README's quick start uses uv; its PowerShell disclosure covers Python and
pip. Use `py -3.13` in that disclosure's first install line if Python 3.13 is
installed instead. If there's no
`py` launcher, check that `python --version` says 3.12 or 3.13 and use
`python -m venv .venv` in its place.

### With uv

"Installing uv" above covers getting uv. From the repository folder:

```bash
uv sync
```

Before starting the sample, check that your terminal has no `BLOSSOM_`
settings already set. Some shell profiles set them even in a new terminal.
These settings take precedence over the sample files. A database,
checkpoint or trace path among them that points outside `.local/sample/`
stops the sample from starting, and the others can change how it runs.
This prints the names of any that are set, and nothing else:

```bash
uv run --no-env-file python -c "import os; [print(k) for k in sorted(os.environ) if k.startswith('BLOSSOM_')]"
```

If it prints any names, stop here and start the sample from a terminal
without them. Otherwise:

```bash
uv run --env-file .env.example --env-file data/sample/sample.env uvicorn blossom.app:app --reload
```

To use your own settings, copy `.env.example` to `.env`, but only if there
is no `.env` yet, so an existing one is never overwritten:

```bash
[ -f .env ] || cp .env.example .env
```

In PowerShell, `if (-not (Test-Path .env)) { Copy-Item .env.example .env }`
does the same. Then set `ANTHROPIC_API_KEY` in `.env`, as a plain
`KEY=value` line without quotes. It enables the paid calls: planning and
screenshot reading.

If `ANTHROPIC_API_KEY` is set in the terminal, uv uses that value even when
it is empty. To use the key from `.env`, run `unset ANTHROPIC_API_KEY` in
bash or zsh, or
`Remove-Item Env:ANTHROPIC_API_KEY -ErrorAction SilentlyContinue` in
PowerShell, in the same terminal you'll use to start Blossom.

To try planning with the sample, start it with your `.env` first and the
sample file last, so the sample's date and paths apply:

```bash
uv run --env-file .env --env-file data/sample/sample.env uvicorn blossom.app:app --reload
```

To try screenshot import too, create `.env.sample-local` beside `.env` with
this single line:

```text
BLOSSOM_SCREENSHOT_IMPORT=1
```

Then start the sample with all three files:

```bash
uv run --env-file .env --env-file .env.sample-local --env-file data/sample/sample.env uvicorn blossom.app:app --reload
```

With the terminal variable unset, `.env` supplies the key,
`.env.sample-local` turns on screenshot import for this launch, and the
bundled sample file supplies the sample's date and database paths.

### macOS and Linux

Run these once from the repository folder, with Python 3.12 or 3.13
installed. Use `python3.13` in the first line if that is the
version you have:

```bash
python3.12 -m venv .venv
.venv/bin/python -m ensurepip --upgrade
.venv/bin/python -m pip install -e .
```

Paste the following block from the Blossom folder to start the sample. Use
it again whenever you want to start the app. It reads your `.env` if you've
made one, or `.env.example` if you haven't, then loads the sample settings
so your changes stay under `.local/sample/`. Like the PowerShell version,
it reads plain `KEY=value` lines and allows spaces in passphrases. Enter
values without surrounding quotes.

```bash
.venv/bin/python - <<'PYTHON'
import os
import sys
from pathlib import Path

settings = Path(".env") if Path(".env").exists() else Path(".env.example")
for path in (settings, Path("data/sample/sample.env")):
    for line in path.read_text(encoding="utf-8").splitlines():
        key, separator, value = line.partition("=")
        if separator and key.strip().isidentifier():
            os.environ[key.strip()] = value.strip()

os.execv(sys.executable, [sys.executable, "-m", "uvicorn", "blossom.app:app", "--reload"])
PYTHON
```

Open <http://127.0.0.1:8000/student/due-this-week> or
<http://127.0.0.1:8000/parent>. Press Ctrl+C to stop. For the optional planner,
copy `.env.example` to `.env` if you do not already have one, set
`ANTHROPIC_API_KEY` in your editor, and repeat the launch block. An existing
`.env` is never overwritten by the launcher.

Blossom doesn't read `.env` on its own; the launch block does that for you.
Uvicorn also has an `--env-file` option, but it needs an extra package,
`python-dotenv`, that Blossom doesn't install. The blocks above work without
it. If an earlier uv attempt left an environment without pip, the `ensurepip`
step puts it back. You don't need to activate the environment on either
platform.

## Running the checks with uv

If you're contributing code, run the local checks from the repository root:

```bash
uv sync --dev
uv run ruff check .
uv run ruff format --check .
uv run mypy blossom tests
uv run pytest
```

CI also runs pytest across four workers and verifies that every collected
case reports an outcome. If uv can't download packages, the
[pip instructions](#when-uv-cannot-download) run the same four checks with
the environment's own Python.

## When uv cannot download

Depending on your network and certificate settings, uv can have trouble
downloading packages even when pip works. If that happens, or you'd rather
use the tools you already have, Python and pip are enough to run Blossom. The
[README](../README.md#try-it-locally) gives the full Windows PowerShell path,
including creating the environment and loading the sample settings, and
"Other ways to start the sample" above has the same for macOS and Linux.

If you are contributing code, install the development tools as well. These
are not needed just to try the app.

Windows (PowerShell):

```powershell
.\.venv\Scripts\python -m ensurepip --upgrade
.\.venv\Scripts\python -m pip install mypy==1.17.1 ruff==0.12.9 pytest==8.4.1 httpx2==2.10.0
.\.venv\Scripts\python -m ruff check .
.\.venv\Scripts\python -m ruff format --check .
.\.venv\Scripts\python -m mypy blossom tests
.\.venv\Scripts\python -m pytest
```

macOS and Linux:

```bash
.venv/bin/python -m ensurepip --upgrade
.venv/bin/python -m pip install mypy==1.17.1 ruff==0.12.9 pytest==8.4.1 httpx2==2.10.0
.venv/bin/python -m ruff check .
.venv/bin/python -m ruff format --check .
.venv/bin/python -m mypy blossom tests
.venv/bin/python -m pytest
```

Keep the version pins matching `pyproject.toml`; a test checks that they do.
Pip resolves transitive dependencies itself, so those versions can differ
from `uv.lock`. Run the checks through the environment's own Python rather
than `uv run`, which would try the download that failed.

A new source file in `blossom/` or `tests/` starts with the two-line SPDX
license header the others carry, in its own comment syntax; a test checks it.

## Checking the entry form in a browser

One layout check needs a real browser, so `uv run pytest` skips it and it
does not run in CI. It holds that the assigned date and the due date of Add
assignments start level where they sit side by side, as the page arrives and
after a refused due date. To run it, name a Chromium-based browser's
executable in `BLOSSOM_BROWSER`. The browser runs headless, with a new
profile, on a page the test writes to its own temporary folder beside copies
of the stylesheet and fonts. Nothing is installed, and the page asks nothing
of a network. A browser makes requests of its own when it starts with a new
profile, so the check leaves every host name unresolved for it and gives it
no proxy: a request it makes by name connects to nothing. The profile is
removed afterward.

macOS, with Microsoft Edge:

```bash
BLOSSOM_BROWSER="/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge" uv run pytest tests/test_entry_form_in_a_browser.py
```

It has been run with Microsoft Edge on macOS. A case reported as skipped
opened no browser.

## Troubleshooting

**The app refuses to start and names `BLOSSOM_TIMEZONE`.** The household's
time zone has no default. Start with `--env-file .env.example`, or set
`BLOSSOM_TIMEZONE` to an IANA key such as `America/New_York` in `.env` or in
the shell.

**The weekly page is empty.** With no fixture named, the record starts empty
and stays so until a parent adds assignments from the family page, under
"Add assignments"; an empty page with no fixture and nothing pasted yet is
the expected shape.
To see the synthetic set, load the sample week's launch file, or name the set
and pin the clock to its week, `BLOSSOM_FIXTURE_PATH=data/synthetic` and
`BLOSSOM_TODAY=2026-08-19`, into a state folder of its own, since a fixture is
read only into a file the start creates. With the clock unpinned, "this week"
is the real week, and the only item of the set in every week is the one with
no due date.

**A waiting plan says assignments changed.** Something in the plan's window
changed after the plan was made: work saved from the family page, or a date,
a type, a note, or what a source says about a date. The plan stays as
history, but it does not cover the week as it stands, so approving it is
refused. Plan again and review the new plan.

**The app refuses to start and says the household's state may not live on a
network share, inside a synced folder, or under OneDrive.** The path the
message names is in a folder that OneDrive, Dropbox, iCloud Drive, or Google
Drive syncs, or on a network share, named as one or reached through a mapped
drive, or a link anywhere along that path leads to one of those, and the
files the app writes would go there with it. For the household's launch,
point `BLOSSOM_DATABASE_PATH`, `BLOSSOM_CHECKPOINT_PATH`, and
`BLOSSOM_TRACE_PATH` at an ordinary local folder instead, in `.env` or in the
shell, for example `C:\blossom-state\blossom.sqlite3` on Windows or
`~/blossom-state/blossom.sqlite3` elsewhere, and the same folder for the
other two.

That doesn't apply to the sample week, which keeps its state in the
checkout's `.local/sample/` and refuses paths elsewhere. Recover the sample
without deleting anything, and retry at most once:

1. If `BLOSSOM_DATABASE_PATH`, `BLOSSOM_CHECKPOINT_PATH`, or
   `BLOSSOM_TRACE_PATH` is set in the terminal, unset each one that is set
   and start the sample once more. The check in "The sample week" above lists
   any `BLOSSOM_` settings that are set.
2. If none of them was set, or the same refusal comes back after that one
   retry, stop retrying. Make a fresh checkout in an ordinary local folder
   and start the sample there with the standard sample settings, whether or
   not you can find a link. That starts a fresh sample week, and the old
   checkout and its files stay where they are. The README's PowerShell block
   sets the three paths again each time it runs, so after one retry with it,
   the same refusal means this step.

Don't delete the path the message names or any folder above it: it may lead
into synced storage or a network share, and deleting it can delete what it
leads to.

**The app refuses to start and says another Blossom process has this
household's files open.** One process serves a household; the file it names,
`blossom.lock` beside the drafts file or `checkpoints.lock` beside the
saved-state file, is held by the process already running, and released when
that process stops. Stop the other server, or point this one
at other files with the three path variables above. A process that was killed
releases the lock on its own, so nothing needs deleting.

**The parent's page says no API key is configured.** That is the state the
first run is meant to be in: the queue and the decisions work, and only
starting a new plan needs a key. To plan for real, see above.

**Windows: `BLOSSOM_TODAY=2026-08-19 uv run ...` says the command is not
recognized.** That is bash syntax. In PowerShell use
`$env:BLOSSOM_TODAY = "2026-08-19"` on its own line first.

**Port 8000 is already in use.** Add `--port 8765` (or any free port) to the
uvicorn command and open that port instead.

**The editor says `fastapi` or `pydantic` cannot be found.** The editor is
using a different interpreter than the one in `.venv`. In VS Code, run
**Python: Select Interpreter** from the command palette and pick the one
under `.venv`.

**mypy or ruff in the editor disagrees with CI.** The editor is running the
copy bundled with its extension rather than the pinned one. The repository's
`.vscode/settings.json` points both extensions at the versions in `.venv`, so
selecting that interpreter fixes it.
