# Blossom architecture

This describes what the code does today. Where a design commitment is not yet
built, that is stated.

The reasoning behind these decisions lives in a set of design notes kept
outside this repository.

## Three principals, three view models

The student, parent, and verifier each see a different projection of the same
planning state. They are separate route trees under `blossom/routes/` with
separate Pydantic view models in `blossom/views.py`, rather than one view with
a role flag on it. Every view model sets `extra="forbid"`, so a field that does
not belong in a projection fails validation instead of leaking into it.

At the edge, `blossom/household.py` is a gate on the route trees: with two
passphrases set, hers and a parent's, a request answers only someone who has
signed in and may open that tree. Her passphrase opens the student tree; a
parent's opens all three. A sign-in is a cookie signed with a keyed hash from
the standard library under a key per person, drawn from a secret kept beside
the database and that person's passphrase, so nothing here needs a library
or a service, a cookie made elsewhere is refused, and a changed passphrase
signs that person out. A parent's sign-in ends a month after it was made.
Hers ends when a month goes by without use, and 400 days after it was made
at the latest: the sign-in cookie is set once,
at the sign-in, and a second cookie, signed under her key for that exact
sign-in, holds the time her device was last used. The gate writes it on an
answer to a page or a form of hers, at most once an hour, and a call a script
makes in the background writes nothing. That cookie names no one and counts
only beside the sign-in it was signed for, so an answer that arrives after
"Sign out", or after someone else has signed in on the device, signs nobody
in. Nothing about a sign-in is stored on the server. A browser's form that
meets no sign-in is sent to the sign-in page, which says that it wasn't
saved. Wrong passphrases are counted per device and answered
with a wait past ten. With neither passphrase set the gate stands open, which
the tests and the sample rely on. Open or not, the gate turns away any request
that would change something and does not name this server as where it came
from, read from the browser's Origin header or, failing that, its Referer,
against the address the request was sent to: a page elsewhere cannot make a
signed-in browser send a form here. That check comes before the sign-in and
the open routes, and the tests' client sends the header with every request.

Beside the gate, `blossom/intake.py` is the way in for assignments: a reader
for the school portal's own text, its homework page, its weekly summary, and
its "Missing" email, pasted by a parent, and for one assignment typed by hand.
It reads line shapes, not a model, in one pass over the lines: into
assignments, into each channel's claim about a due date with where the claim
was read, so the reconciliation treats a pasted page as it treats a fixture,
into the teacher's instruction under each card, one observation per card
with the card and its day, and into what the school reports about an
assignment's status, a fact of its own kept with who reported it and the
day. A line shaped like a card that does not read as one is text for review,
never a teacher's words. What a teacher writes for a subject apart from its
cards is a note, read as tasks by `blossom/teacher_notes.py`, closed lists of
deadline statements and opening words with no store and no clock: each task
has its words, a standing (homework, not an assignment, or unclear), and a
due date only where its words settle one. A task joins the one card of its
class and title read under a day of its school week when it settles no date,
settles the card's due date, or was first listed on the card's day, and adds
the deadline it settles and its words where they say more only when the
family selects the joined note; every other task is a reading of its own,
its words kept as one of the school's instructions under the first school
day it is listed under, with no card. The review offers each such reading
with a tick, none selected from the start unless saved already, and a title
and due date to correct before saving; a date the family gives is a parent's entry,
not the school's claim. A saved task is found again by its class, its words,
and that school day, never by its title alone, so a corrected title or date
stands at the next paste. A homework screenshot's card with a class and words
and no label, under a day heading, is read into the same tasks by the same
rules, and its review corrects them in its own boxes and recognizes them the
same way. The reader writes nothing. `blossom/routes/inbox.py`
compares what was read with the record as it is, row by row, matched by
course and title whatever the row's id, and shows the result week by week
with what saving would do; the saving compares again and writes under the
store's lock, in one transaction, so the same text saved twice, from two
tabs, adds nothing twice, an answer of new work included, since the row
that answer makes is found by its id. That is the import's doing, not a
constraint on the claims table: every observation a channel makes is kept,
a card repeated in one text is one observation, and a household file from
before this schema is brought up to it by adding columns, by dropping
the one index a version between made on the claims, and by folding status
reports held twice for one day to the first. A recorded due date is replaced by a
paste only when a parent says the assignment moved; each fact on a row carries
its origin, the portal, the email, or a parent, so the pages can say whose
it is, each field with the channel that gave it when a text mixes the email
and the portal. A note is a parent's or hers, and the record says which in
one place, `Assignment.note_by`: marked as a parent's entry it is a
parent's, marked as her report it is hers, and any other mark or none is the
school's, since every note kept before notes carried a mark came from the
school's card. New school notes never go in the note field. The school's
instructions live in `school_instructions`, `blossom/school_instructions.py`
holds their rule, and the store applies it in one place for the paste, a
seed, and every other caller: a text already kept is nothing new, the first
applies, and anything else needs a choice, made against the revision it was
shown, which rises with every change, so a form made before a change and a
change back is still refused. A write that needs a choice and has none
writes nothing, and names that outcome. The first start after the upgrade
moves every school note out of the field, verified before the field is
cleared, in one transaction. It leaves a note where it is when the row's
marks, or the instructions already kept for it, can't be read, so a start is
never refused over it. The pages say whose words each is to whoever reads,
and both models are told it, hers as `student_noted`, a parent's as
`parent_wrote`, and each of the school's instructions that apply as
`teacher_wrote`, `teacher_wrote_2`, and on, in the order of their words,
which means nothing. A plan carries a fingerprint of the week it was made
from, the reported status, whose words each note is, and the words of the
school's instructions that apply included, and a waiting plan whose week
reads differently is stale on both pages and refused at approval; a decided
plan is history. With no note there is no hand to name, so a mark alone
changes no fingerprint, and an instruction said before or waiting for review
changes none either. The fingerprint is drawn from a
fixed namespace, one for each shape it has had; a plan that was waiting when
the shape changed reads as changed once and is asked for again, and nothing
asks a model for it. Saving and deciding share the decision lock, so a decision is
checked against a week that holds still until it lands.

Her own word about her work is the third account, beside the school's and the
record's dates, and `blossom/assignment_status.py` reads them apart. A report
is Done, meaning she has finished her part, or Not yet, with a note if she
wants one; the store keeps each as an event in a chain per assignment, with
the status and note that stand after it, the day it was made, and the event
before it, so what stands now is the chain's head and an undo is one more
event that restores what stood before. The report whose words stand is found
by walking back from the head through every undo, however many, so a restored
report keeps its own day; and the store refuses an event that is not whole,
an undo that is first, takes back anything but the report at the head, or
restores something other than what stood before it, the sample's seed
included. A save carries the head the page showed, and the form is read whole
first: its own fields, each once, and an update it names must be one of that
assignment's events, or nothing is compared or written. Then the same update
as the one standing is already saved and writes nothing, a page whose head
has moved on is refused with the newer update shown, and anything else is
appended, one operation under the decision lock and the store's. A write the
file refuses is rolled back whole, and the page comes back with her words and
no word of a save. The pages read her events, the school's reports, and the
family's checks in three batched reads whatever the number of cards, each a
statement written whole with the names bound as one value: each card shows
what every school channel says now, not one latest report, and folds her
history under it, her updates and corrections with their days and the
school's reports apart. Her Done decides one thing, whether the assignment is
still work to plan: the planner, the critic, and the checks see only the work
that is left, a check of its own fails a plan that speaks about finished
work, and a window with nothing left ends a run before any model is asked. A
Done beside a school report of Missing is something for the family to check,
said on both pages and decided by neither. The form is a form alone, a parent
signed in reads her update and cannot make one, and nothing writes her
account but her own device. On her week a card she has not reported done
offers its reports as buttons inside its Update fold, through the same route:
Done and Not yet on a
card with no update, with an optional note folded beside them that the press
sends too, and Done beside Change and Undo on a card left Not yet, carrying her
note as it stands. Only a press saves. The server shows the whole form instead
for an address that asks to change the card, a refusal, or a save refused
because the card changed elsewhere. What Done means is said once above the
cards. A parent's save, hand-in update,
or Undo, from a page left open when the sign-in changed as from anywhere else,
is answered 403 on her current week from the sign-in and the route alone: no
form is read, the assignment it names is not looked up, and the decision lock
is not taken. Where her Done stands beside a Missing, a parent
can mark the pair checked on the family page, with a note her card shows. The
check is a chain of the family's own events in a table of its own, made
against a basis worked out from her events and the school's reports, the
report that began her Done and each current statement of Missing, and
compared again under the decision lock and the store's, the writer reserved
first, before it is written; a row whose facts or record moved is refused
with what stands now. A check another parent made with other words is refused
the same way, both notes shown. Check again reopens it, held to the basis its
page showed. A check changes neither account, no plan, and no digest.

Her events and the family's checks are read the way hand-ins are, through
`update_readings` and `check_readings`: one read for every assignment named,
each row's text kept as its stored bytes until that row is decoded, so a row
that can't be decoded, text that isn't UTF-8 included, makes only its own
assignment's chain unreadable. Nothing is read from what's left of such a
chain, since part of a chain could say what she never said. Updates that
can't be read count as not reported, so the work stays in the plan with none
of their words, and no page says she reported nothing or Not yet: her card
and the details say her updates can't be read and offer no form, and a save
refused over them shows what she chose and wrote, read-only. The family page
names every such row at the head of Recent activity, each name a link to its
row, with a row of its own under Needs you that links to that line, and lists a
row no readable fact puts in a group under Still open, as Records that can't be
read. Checks that can't be read leave her Done and its place in a plan as
they are, and a row worth checking stays worth checking, with neither Mark
checked nor Check again. A note's candidate says her updates can't be read,
and that is part of its fingerprint, so a choice made before they became
readable or unreadable is asked again. The writers read the whole chain
strictly and write nothing onto one with a bad row, whichever row it is.

What she says about turning work in is a fourth account. Its forms are on an
assignment's details and nowhere else, in a section after her update,
`student_hand_in.html`, through two routes of their own in
`blossom/routes/hand_in.py` that follow her work update's: who may save
decided first, from the sign-in, then the form read whole, one operation under
the decision lock, a redirect to a result the address lands on, and a refusal
that keeps what she chose and wrote, a moved head shown with what stands
above a form headed as not saved. An Undo already taken back is said to be
that, from the head the refusing save read, and her work update's Undo says
the same. `blossom/to_turn_in.py` draws her To turn in list from the page's
one reading, with no read of its own: every assignment she reports as still
to turn in, whatever her work update says and whatever week it is due in,
ordered by the event that began that state as the file ordered it, so an
edit does not move a row, coming back to the state puts it last, and an undo
puts it back where it was; a record that cannot be read is named under the
list and never dropped from it. The list is a page of its own,
`/student/to-turn-in`, there when empty, reached from a link under the main
controls that carries a count only when there is one, and its first rows
are on her week after the week's homework. A row's one press is the same save as the
details' form, turned in with the head the row showed and no words, and a
checked field says where its result is shown: on the list or on her week,
at a place that is there whether or not the row still is. A form that says
it is the list's is held to the list's own shape, every field, no other, no
way back, each value exactly as the page wrote it, and for the press that
one state with no words; anything else is refused whole. The store holds
the list's forms to what stands, in the transaction that would write: the
press is written only over still to turn in, and the Undo takes back only her
report that it was turned in, so a form in the list's shape that names
anything else writes nothing. Her routes that
carry an assignment's id take it as the rest of the path up to their own
ending, so an id that holds a slash is reached by the addresses made for it.
A place a redirect lands on is named by one helper, used by the page that
writes the id and by the address sent to it, and her week with a card in view
is one address builder that escapes the id in the query and in the fragment,
so the two agree whatever an id holds. A card or a row on her week writes its
id with one helper too, and its title an id of its own with another, the
assignment's id escaped in both. Every link to a card is made by the title's
helper and lands on the title, which takes the focus, so two ids that differ
only by an escape are two places and the outline marks a title, never a whole
card. A link to a card not on record now lands on a line above the week's
homework that says so. The redirect names the event the save accepted, and the page
that answers looks it up in that assignment's history in its one reading:
while that event is the latest the result is what stands, said with the
dated statement that stands, with an Undo for that event and no other, and a
press already saved may name an undo that put her report back, which offers
none; once something newer follows, it is said as
something done earlier beside what stands now, with no Undo; an id the
history does not hold says nothing, and an assignment that has left the
record is told to be gone only when her events for it, which stay in the file
and are read in the same batch, bear the address out. A refusal carries what was tried and on
which assignment, and the page shows that assignment as it stands now beside
the refusal, on the list or off it, with the press again only while it is
still to turn in. A write the file refuses, when the list cannot be read
back either, is answered by the plain page that reads no store, whose one
sentence takes the focus as the page arrives. The way back
from the details gains a fourth place, the list. Update hand-in status is
the one way into the form, a GET that writes nothing. The form asks "Has this
been turned in?" with the four answers, and shows the next step only while
Still to turn in is chosen; the stylesheet hides it otherwise and keeps what
she typed, and a save of another answer with a step typed says the step was
not saved. Her week's rows show one line and a link. The family page opens
with Needs you, a row for each open request, school instruction waiting for
review, homework note she added, row worth checking together, and plan
waiting for review, whatever its age, each a link to its card, and a row for
each of those sources, school instructions among them, that can't be read,
then Add or do, three links, then those sections with their forms. Recent
activity follows: Still open first, rows outside the bound whatever their
age, with what she reports still to turn in, every row the school reports on
that is not worth checking together, with her update and a family check on
it, and every other row whose records can't be read; then the entries of the
last seven household days, today minus six to today, by the day Blossom
recorded each (an entry recorded with a later date is listed apart after
them, under "Recorded with a later date:"): her latest event on an
assignment, a family check that stands, and her latest word on turning it
in, still to turn in included, newest first, at most ten unless
`?activity=all` asks for every one, with older entries under Earlier activity
at `?activity=earlier`. An entry whose row is worth checking together or
Still open is a plain row: its title links to that row, with no id and no
form. The days are said to hold nothing only while every record of them can
be read. A row the address names is always listed. History closes the page
with the earlier plans, the plans that couldn't be made, and the links to her
notes. There is no form for her hand-in words, and a row worth checking
together carries them as context that decides nothing. A page's one reading
holds every chain, read
once through `hand_in_readings`, which takes the rows one assignment at a
time: a row that cannot be decoded, its text not UTF-8 included, or a
chain that does not hold, makes
that assignment's record unreadable, named apart, said on the page as one
that cannot be read and never shown as nothing recorded, while every other
assignment reads as usual and no page fails for it. The writers do not come
that way: they read one chain strictly and write nothing on a bad one. A save
refused over such a record has no form to return to, so what she chose and
wrote is shown as sent, read-only. A refusal about no one field is said
first on the details and takes the focus there, with a link down to the
section; a save and an undo read the clock once and draw the day from that
moment.
`blossom/hand_in.py` has the
event and the reading of a chain, and the store keeps the chain in
`hand_in_events` the way it keeps her work reports: the writer reserved
before the head is read, the same words already saved whatever head the page
held, a moved head refused with the head as that transaction read it, and an
undo that restores what the chain says stood before, a repeat refused like
any other. A head that looks whole proves nothing about what is behind it,
so every save and undo first reads that assignment's whole chain, inside the
transaction that writes, and holds it to the chain's rules by the same pass
every reader uses: each event follows the one before it and is that
assignment's, no id comes twice, and an undo takes back the report just
before it and carries exactly what stood before that. A chain that does not
hold is unavailable, which is not the same as saying nothing: nothing is
called already saved, stale, or new on it, nothing is written or repaired,
and a reader is to say the record cannot be read, never that she has
reported nothing. The table and its index are made in one transaction, so a
file from before gains both or neither. Still to turn in, turned in, nothing to turn in, and not sure are
the states; not sure is a report, and nothing said is the absence of one. One
next action is kept only with still to turn in. Three things are read from a
chain and kept apart: the head a save is compared with, the event that began
the state standing now, whose day a page will say and which an edit inside
the state does not move, and the event the words came from, so a note changed
on a later day carries that day. Events are ordered by a number the file
gives and named by an id. The words in these fields go through
`blossom/authored_text.py`: a control character or half a character is
refused where it sits, a joiner inside an emoji and the replacement character
are kept, one line holds no break, length is counted in code points, and
nothing is ever taken out of what a person wrote. The notes her updates and
the family's checks already keep are read by their own rule. Her work
reports, the school's reports, the family's checks, and the plan fingerprint
never read this account, and it never changes them.

A plan is saved twice over from one composition: the text both readers see,
and a snapshot beside it, `blossom/plan_snapshot.py`, one versioned JSON
document with the plan as the planner returned it, the title, course, and due
date of each assignment it speaks about as the run read them, and the
sentences composed around it. `compose` words each sentence once and derives
both from that wording, inside the node that already saved the draft, so the
snapshot adds no key to the graph's state, no type to the checkpoint
allowlist, and no graph version: a run paused before this resumes as it
always did and keeps its text-only draft. The drafts table keeps the snapshot
in a nullable column, written in one transaction with the text, the ids, the
fingerprint, and the run; once a draft is on the pages its bundle is the
record, so the same composition saved again changes nothing and a different
one is refused. `blossom/plan_reading.py` reads a draft one record at a time:
a version-1 snapshot that is whole, every key it writes present and every
block time a wall time, and that agrees with its draft is shown by its rows,
no snapshot is an earlier plan shown as its text, and a snapshot that cannot
be used is shown as its text with a sentence saying so, the draft id logged
with which part of the envelope failed and nothing of what it says, no
assignment's id among it. The snapshot is decoded and checked in one step by
the model's own JSON reader, so text no page could send, half of a surrogate
pair written as an escape, makes that one snapshot unavailable and never an
error while a page is being sent. Nothing reads the text to find an
assignment, and nothing repairs a draft on a GET.

Which plan is current is decided apart from its review: the household day is
read once for a page and handed to everything on it, the heading, the week,
the notice, the marks, and the stale check, so a page rendered across
midnight is about one day. The family page reads its drafts once too, what
waits, what was decided, and which draft is the day's, in one statement under
the store's lock, so a plan published or decided while the page is being
built cannot leave it naming a draft it did not read. Today's working plan is
the last draft published for that day that no later one displaced, waiting,
approved, or refused. That one reading shows, beside each row, that she
reports its assignment as Done, from the page's one reading of the record.
`read_everything` in `blossom/noticing.py` reads every assignment, the claims
about each, and what she, the school, and the family have said, in one hold
of the store, with today's plan's assignments named to it; the week, the
planning window, the notice above the plan, the marks beside its rows,
whether a waiting plan still fits the week, and the family page's assignment
updates all come out of that reading, so they agree and her reports are read
once for a page, however many plans it shows. The hold is the store's lock
and, inside it, one read transaction, `ProjectStateStore.reading()`: the lock
keeps this process's other callers out, and the transaction keeps the file as
it was at the first read, since the drafts, her signals, and her requests
write the same file through connections of their own. The reading is at most
seven read statements however much the record holds, between the statement
that begins the transaction and the one that ends it: the claims, her
hand-in events, and the school's instructions are each asked for once and
not once per assignment, and a reader asked about no assignments runs none,
so an empty record costs two. Her
week and the family page read her homework notes beside the record, inside that
same transaction: one statement more however many notes there are, and one
again, only when a request for help is about a note, for every such note at
once. The notes are no part of the reading a plan, a digest, or a brief is
made from, so none of those can hold one; a note added to homework reaches
them only as the assignment it became. It ends before
anything is rendered; while it lasts, another connection's commit waits, a
few reads long. The file stays in rollback-journal mode with the default
wait. The rule is only that the
assignment's effective status is Done now; nothing is compared with when the
plan was made, a parent's check, or the school's word. An earlier plan for
today, a plan for another day, and the text as composed carry no marks.
Showing a plan writes nothing, and a mark is never a new approval: the stale
checks and their refusals are as they were.

A plan read by its rows shows each row's due date as the run read it, as
"Recorded due". When the plan asked for a date to be clarified, every row of
that assignment says "Check this date." and links to the details' list of what
the sources say. `blossom/plan_dates.py` holds the one rule for when a date is
in doubt: the composer words its clarifications from it, and the pages apply
it again to their own reading.

A plan still in force for its evening can also say, on a line of its own, what
is true now. That's the last published plan for today or a later evening that
no later one displaced, whatever was decided about it, and `review_snapshot`
finds it in the same statement it already runs. The line can say that the
recorded date changed, what the readable sources give, that a value isn't a
date, or that a claim can't be read. A changed date and an unreadable claim
always show. The sources show only when the plan's fingerprint doesn't match
its week recomputed from the same reading, and never as agreement beside
something that can't be read. A snapshot keeps the words of its questions but
not the claims behind them, so such a plan says once that it can't compare
every change in its sources. Replaced, superseded, and past plans keep their
labels and links and say nothing about now. The pages build all of this from
the reading they already make, with no extra statements.

When a GET of her week or the family page can't read the record, the page
answers 503 with one sentence that takes the focus and a Try again link to the
same address. A plan the page had already read stays on it as saved: its rows
as planned, their labels, and its decision, with one sentence that current
date information can't be read and nothing else about now. That's today's plan
on her week and each evening's plan in force on the family page. The page
reads nothing more, and never says that a save happened or that there's no
plan. A form's press that shows a page again isn't handled this way.

When a press is refused and the page it's shown on can't be read, the page is
tried once and then the answer is a page that reads no store: the refusal's own
status, a parent's 403 included, its words as they read without that page, a
line that says which page can't be shown, and what was chosen or typed. A
take-back, a workload signal, or a parent's reply to her request that the file
refuses is rolled back, so those answers say nothing was changed, and a reply
goes straight to the family page's stand-in, which keeps it to copy. Her notes,
an assignment's details, and her To turn in list answer 503 the same way her
week does, with a Try again link to the same address, and never say whether a
save or a delete the address names happened.

When a route marked for HTML recovery lets a store failure escape, the
application returns a page that reads no store. This fallback handles
`StoreBusy` and `WriterBusy`, `sqlite3.OperationalError` without a result code,
and `sqlite3.Error` whose primary result code is `SQLITE_BUSY`, `SQLITE_PERM`,
`SQLITE_READONLY`, `SQLITE_IOERR`, `SQLITE_CORRUPT`, `SQLITE_FULL`,
`SQLITE_CANTOPEN`, `SQLITE_PROTOCOL` or `SQLITE_NOTADB`. Existing
route-specific recovery takes precedence. GET responses use 503 and offer a Try
again link to the same address; HEAD uses the same status without a response
body. Other methods use 500, say Blossom couldn't tell whether the request went
through, and offer navigation without a form for repeating the request. These
pages make no claim about saved work or retained typing. Routes and exceptions
outside this fallback keep their existing handling.

A screenshot save that has committed always says so. Its answer keeps the
counts and what was typed through whatever follows. A review read as still
open shows its rows with the typing in their boxes; one read as finished or
closed has none to show; and when the review can't be read, the page keeps the
counts and a way back to it. Each typed field ends in a box holding that text,
in a box to copy, or left out because the save read that exact value back from
the assignment it wrote, inside its own transaction. A resent press has no such
evidence. A file error during that read fails the save and rolls it back, and
the save says it's saved only if its own transaction is still open just before
it commits. A review that a press of the form finds closed answers with an earlier
confirmed save's outcome first, then the typing to copy. One it finds expired or
removed gives the typing back too. A Save press puts that outcome first, except when
its own save is what finds the review expired or removed. Keep and Save for later
put a confirmed earlier save's outcome first wherever they find the review closed:
at their first read, at their write, at the read after it, at a second read after
finding no post or no rows, or at the read Save for later's commit page makes to
see whether the review has ended. Finding it expired or removed, they put that
outcome first only at their first read, at that second read, or at that read of
the commit page; at their write, or at Save for later's read after its commit, they
give the typing back with no outcome. Their first read and their read of the post, when refused, look for the
receipt too and put a confirmed save's outcome first; a refusal of the read each
press makes just before its write doesn't look. The outcome comes only from a
receipt the lookup confirms: a lookup that's refused shows none on a Keep or Save
for later page, and a Save press says it can't tell. On those pages, on any page
that says the review can't be shown, beside a confirmed save's counts when the post
can't be read against the review, and on Save for later's page after a commit that
set words aside, whether or not another tab has saved since, Keep and Save for later
give the typing back as sent, outer whitespace included, with a box of several lines
showing its line endings as line feeds; an unticked valid date in a date box
replaces the words carried beside it. That Save for later page draws no form: its
confirmation, or, when its read shows a newer revision, the out-of-date notice, with
every box back either way. Drawing no form, it leaves the next form to a load of
the review; it reads the review once more only to see whether it has ended, and
past a refused or ended answer there looks for the receipt. If a save's commit
and rollback are both refused its transaction stays open on the record's
connection, and whether a Save
press saved can't be told from that connection. So a Save press that finds one, or
whose acceptance read is refused, says it can't tell, with its typing and no rows,
and the review's rows aren't made from that connection until the transaction ends.
Nothing here repairs the connection. Another copy of a Save press can commit after
this one's first check, so before a page that ends the press or says its homework
wasn't saved, it asks for its receipt again: found, it answers with that save's
result; unreadable, that it can't tell; absent, with the page as it was. A commit
after that last look goes unseen. An instruction ticked beside "None of these apply"
comes back on Save, Keep and Save for later with every choice that can still be
shown, and writes nothing. It says when a choice can't be shown, except what a
confirmed save took: its own rows' questions and ticks, and a name question. A Save
press that finds its receipt writes nothing more and comes back the same way, with
no conflict. At another version its choices don't carry, and it says so if they
aren't what the record holds or aren't offered, or if an answer it cleared is still
held. One narrow exception there: a question gone from the page whose posted choice
the record still holds goes unsaid, since nothing tells it from one her own first
copy took off the page. A press refused because its page is out of date says that
choices unlike the kept ones weren't kept, form or no form. With no form, that covers
a card set aside since, and one saved since whose homework has another destination,
Type, date or instructions; a form says instead that a choice whose question isn't on
it can't be shown. Where every ticked group left is one another review saved since,
they are said to be saved already and left to finish, not to check; beside any other,
the ticked groups are said to need a check. A repeated Save says what was left as it
stood then, and names a group held back only while it is still open. The hourly
cleanup is promised only of a review read as finished, since it closes no other. Once
a press is known to have committed, an unexpected error while making its page doesn't
reach the server, since a plain error would hide a save that happened: it is logged
at error level by its type and place alone, and the page says only that the review
can't be shown.

An assignment's details, `/student/assignments/{id}`, read the assignment by
id, never through her week, and show the card's own facts and the one update
component, handed a context object that says who may update, where its forms
and links go, and which page it is on. They say what the work is before they
ask about it: under the date, a jump to her update, then the school's
instructions, the notes, and the way to help, then her update and Turning it
in, then the evidence. On the details a refusal is said once as an alert, by
the summary at the top, which takes the focus unless a field does; on her
week the card's problem line is the one alert and takes the focus unless a
field does, the top of the week repeating it as a plain line with a link to
the card, and a refusal with no card line on the week, a parent's press among
them, is said at the top, which takes the focus after a press. A press her
To turn in list refuses is said on the list's own line, which takes the
focus, on her week and on the list's own page. A save or an
undo from a card lands on the card's result, and the card stays where it was
for the rest of her visit, Done among the active cards included. Each update
form on her week, a card's own Done and Not yet buttons among them, carries the
cards the visit keeps in place, its own among them; a save or an undo leaves them in a short-lived cookie for the page its
redirect names, and Change and Keep it as it is carry them in the address,
answered with the same address without them and the cookie. Each card goes
by a short key of its id, so forty cards fit one cookie whatever the ids hold.
The page reads the cookie once and clears it, so a refresh, a return, or Back
to an address shows the week grouped by its updates. A page that can't read
her week leaves the cards again, and its way back carries them in the address,
so trying again shows them where they were, even after the cookie is gone. A
save that has just made a card Done, over no update or a Not yet, says so in
that cookie, and the one page that reads it meets the card with "Done. Nice
work." in the result line beside a small petal that opens once and holds still
when reduced motion is asked for. Whether the save is new is decided from the
status the store read in the same hold that checks the page's head and
appends, with the writer reserved, so two presses of one Done, together or one
after the other, find one new save and one already saved. A save on an
assignment's details is met the same way, through a landing of its own and a
`blossom-done-` cookie for the details path, which holds that mark and no card.
Either page is sent with `Cache-Control: no-store`, as is every answer made
through the household gate but a static file, with the sign-in on or off. A
browser may still keep it
in its back/forward cache, and Edge does, signed in or not; `blossom.js` then
retires the petal on `pageshow` with `persisted`, as it does on a page shown
again from a kept copy: the petal holds still, its words leave the
accessibility tree, and nothing moves and the focus stays. Without scripts a
page restored that way comes back as it was left, the petal already still. A
page fetched again by Back, Forward or a refresh has no cookie, so it shows the
result alone; `blossom.js` lands it on the place its address names, so the
card she saved is in view with its Update open, inside the open fold of
finished work once her week has regrouped: the page writes both folds open
for the card its address names. A new note on a card already Done, the same press sent twice, an
Undo, a refusal, a refresh, a return, and Back meet no petal. A result is
hers: a parent who
opens an address her save, undo, press, delete or request for help left reads
what stands, in the parent's words, and no result, on her week, the details,
her To turn in list, her homework notes, Help and a note's own page. Help then
says nothing of the request the address names, whether it is on the page, is
not, or can't be checked, and shows her requests as it would on any visit. A
note's page still says to a parent what a change either may make through the
family's tree did: saving the details, adding to homework, linking and
unlinking; once a newer change follows, it tells a parent the note was saved
earlier without naming who saved it. The small page for work
not on record focuses its explanation after a form's press and never on a
look by link. The details' evidence lists every claim a source has made
about the date, the ones that agree included, where a card lists claims only
when the date is in doubt. The two report routes serve cards and details
alike; a form says which it came from, and that decides only where its result
is shown. The way back is data, three checked fields, and every address is
made on the server from values escaped where they go, so no page sends a
reader to an address a request handed in. Her links to today's plan land on a
place with an id of its own, the same whichever plan it holds, since a link
is followed later than it is written: another plan may have taken that one's
place, and on a day with no plan the place is still there and says so. A
saved plan keeps the id made from its draft, which the family page and its
history link to.

**Not built:** the design calls for a visibility policy sitting between the
shared state and both agents, such that neither can read a store directly and
each receives only what the policy permits. What exists is the gate at the
edge and a convention enforced at serialization time. Together they make an
accidental leak hard; they would not stop a future route that reads a store
and renders whatever it likes. Also not built: any account beyond the two
passphrases. Encryption on the wire is a choice made at the start: the usual
start commands serve plain HTTP on the home network, and a server started with
a certificate and its key ends TLS itself, which a phone needs before it can
enroll for the check-in's reminders.

**Not built:** if the system notifies a parent, she is meant to be able to see
that the notification happened. Nothing implements that.

## No agent has a sending path

An agent's outbound work terminates in a draft that a human transmits by hand.
This is enforced three ways rather than by instruction:

- `ToolCallable` in `blossom/tools.py` returns `Draft` and nothing else, so the
  registry structurally cannot hold a tool that returns the result of having
  transmitted something.
- `ALLOWED_CAPABILITIES` is an allowlist, validated at import rather than only
  under test, so a tool declaring an unanticipated capability fails at load.
- `tests/test_capability_boundaries.py` walks the package with `ast` and
  asserts every imported module is on a justified allowlist, and that each
  network-capable dependency is confined to one file. A third list closes
  paths inside admitted packages that no file may import: the hosted tracer,
  the context manager that enables it, and the remote graph client.

The claim is not that nothing reaches the network; calling a model
necessarily would. It is that the ability lives in one named seam per
dependency instead of anywhere a future route reaches for it.

The homework check-in is the one part of Blossom that sends a message itself:
an evening reminder, or a test she asks for, to the one device she enrolled. It
is off by default, and on, it uses a stand-in that sends nothing unless Apple
delivery is chosen too. The words are fixed in `blossom/web_push.py`, no model
writes them and no tool in the registry reaches them. `ApplePushTransport` in
that file is the only transport that reaches Apple, and `reminders_reach_apple`
in `blossom/dependencies.py` names the only two cases in which a start makes
one. The modes are in
[The homework check-in](development.md#the-homework-check-in).

The model framework brings its own tool abstraction, whose tools return
anything, so the guarantee is carried across it in two layers rather than
trusted to convention:

- Construction. `as_langchain_tool` in `blossom/tools.py` is the only tool
  constructor this package provides, and it builds only for an entry of the
  registry, checked by identity, so a spec assembled anywhere else is refused
  whatever capability it claims. It remembers every object it builds, and at
  runtime it accepts nothing but a `Draft` back from the callable. What a
  registered callable does before it returns is bounded by review of the
  registry and by the import allowlist, not by this function. A test confines
  the framework's direct tool constructors, and its tool node, to named files.
- Runtime. `blossom/agent/boundary.py` is middleware with two hooks. Before a
  model call, it refuses to bind any tool the constructor did not build, by
  identity rather than name, which also catches a provider-executed tool passed
  as a dictionary. Before a tool call, it refuses any tool object it does not
  recognize, without invoking it, and a foreign tool that copies a registered
  name is refused the same way. It exists for tools that reach an agent by a
  path construction never saw: a loader for an external server's tools, a
  prebuilt agent's own tools. A test confines the middleware constructor to
  that file. Nothing attaches this middleware to an agent yet.

A draft that would leave the family takes two human steps, review and
dispatch. `blossom/agent/gates.py` is the node for the first: it pauses with a
draft and resumes with a decision, recording it in the graph's saved state.
For a draft meant to leave, a note to a teacher say, approval marks it for
manual send and nothing more, and the second step is a person copying it out;
no such draft exists yet. The node does nothing before it pauses, because a
resumed graph re-runs the interrupted node from its start.

The evening plan uses the same node for something else: a pause for a review
she does not wait for. The plan never leaves the household, and it is on her
page and hers to use from the moment her run pauses; what the parent records
through the gate is a review, shown under the plan, not permission for it.
The plan graph runs from `POST /student/plans` and `POST /parent/plans`, her
page's door and the parent's, both through `blossom/routes/runs.py`, and the
pause is resumed from `POST /parent/approvals/{draft_id}`, which carries the
review back into the thread. Between the two, the draft sits in the drafts
table, `blossom/stores/drafts.py`, which is the record across threads: what
waits, what a parent said and why. The graph writes it twice, once when the
draft is composed and once after the gate, each as an upsert keyed by a draft
id derived from the thread, so a node that runs twice leaves one row. The table lives in its own file, under the
same guard as saved state, with deleted rows overwritten. `GET
/parent/approvals` reads the table and needs no model, so a parent can always
see what is waiting, and lists the newest plan of each evening from today on,
which a JSON request for that evening names as its `newest_plan`. Starting a run needs the model seam and says so with a
503 when there is no key. Deciding does not: nothing past the gate asks a
model, so a graph built without a key can resume a paused thread and record
the decision, and the table is consulted before the graph is built, so a
draft that does not exist or is already decided is answered as such with or
without a key. Two decisions about one draft cannot
both land: the route holds one lock from the table check through the resume,
and the table refuses a second, different decision, keeping the first and its
time. One process serves a household: at startup the process takes an
exclusive lock on a file beside the drafts file and another beside the
saved-state file, after each path has passed the guard the stores apply, each named for the file as it really is so two spellings of
one file claim one lock, and holds them while it runs, so a second process
over either file is refused with a sentence naming the lock, and the decision
lock, the sweep, and the `running` rows of the `runs` table, which admission
and the sweep's list of threads to keep both read, cover everything that
happens to those files.

The page at `/parent` is the same three things as forms: a date to plan for
her, the drafts waiting for review with their text and two buttons, and the
earlier plans, each reviewed, expired, or superseded by a later one. Its two
form actions call the functions the JSON routes call and redirect back to the
page, so there is one way to start a run and one way to review whichever door
it comes through, and a failure renders the page with the same status and
reason the API would have answered. A run interrupted on the way differs: the
page says it with 409, and the API answers 201 with the run's record, as for
any run that ended without a plan. Store failures on the family-page decision
are another exception: its recovery page uses 503 for a failed read before the
write or a confirmed recording, and 500 for an uncertain outcome; the JSON
route keeps its existing responses. Once the graph invocation has begun, these
store-failure recovery pages offer a GET link, "Return to Family review", and
no decision form. The decision field admits exactly the two
button values, and the reason is capped at `REASON_MAX_LENGTH`, five hundred
characters, on the form and on the JSON request alike, so a longer one is
refused at the boundary rather than stored. A decision the page refuses before
its write begins saves nothing and keeps the reason as typed, ready to send
again: in its plan's box while that plan waits on the page with its form,
marked and focused when the reason is what was refused, and under the problem
otherwise. The problem leads to the box when the reason is what was refused,
or when Looks good was refused
because the plan went stale. The two buttons read "Looks good"
and "Ask for a change", and each carries an accessible name with the draft's
evening, and its position when several wait, so the controls can be told apart
without reading around them. Without a key the page still reads and says why
a plan cannot start. A waiting plan whose saved review step can't be resumed,
because its thread is missing or was written by another graph version, says
in place of Looks good and Ask for a change: "This plan can't be approved or
refused here, because Blossom can't finish its saved review step." For today's
evening it adds "It stays on her page until a new plan replaces it, and closes
as expired two weeks after its evening."; for any other evening, only "It
closes as expired two weeks after its evening." The page's check fails open:
it hides the buttons only when its read positively finds no thread, or a
thread from another graph version, and on any other result, an error, or a
timeout the buttons stay, because the decision route's 409, which uses the
same words, is the authority. A decision on a draft already superseded is refused with 409 too,
and its saved thread is cleared in the background, since nothing can resume
it; a thread that can't be cleared then is left to the sweep.

Under each draft the page shows how the plan was made: the run's step records,
one per node, each saying what the node expected and what it found. A run that
ended before the gate, because its plan never passed the checks or the model
did not answer, has no draft to show, so the page lists it under its own
heading with the same record, and the JSON answer to `POST /parent/plans`
carries the steps too. The graph saves the record, not the route, so a process
that stops between the run and the page cannot leave a draft without its
account: `compose` writes the draft and the record in one transaction, and a
run that ends before the gate writes the record from its last node. The record
sits in two tables beside the drafts, one row per run and one per step. A
replacement that fails part way rolls back whole, a repeat keeps the first
time stamp, and every read of a draft or a run joins its steps in one query so
no record pairs one save's outcome with another's steps.

**Not built:** her page shows only today's plan. A plan made for another
evening reaches her page on that day, and nothing shows her a plan ahead of
time.

## Sources disagree, and that is the interesting case

Assignment state is assembled from several imperfect channels rather than
retrieved from an authoritative record. `blossom/reconciliation.py` returns one
of three outcomes and never picks a winner:

| Outcome | Meaning |
|---|---|
| `Agreement` | Every channel that spoke asserted the same value. Contributing records are kept, so one agreeing channel stays distinguishable from four. |
| `Disagreement` | Channels conflict. Every claim is preserved with the channel that made it. |
| `NoSourceRecords` | Nothing corroborates this fact at all. |

For a due date, only claims that read as dates take part, compared by the
date each names and kept as the source spelled them, so a stray space is not a
disagreement and a reader still sees what was said. A
value the reader cannot make a date of, a weekday name for one, takes no part
in the outcome; her page lists it apart, and it neither confirms nor
contradicts anything. That is `reconcile_dates` in `blossom/noticing.py`, and
both her page and the graph's `retrieve` node go through it.

`SourceConfidence` maps those onto what the student sees: `CORROBORATED`,
`SINGLE_SOURCE`, `SOURCES_DISAGREE`, `UNVERIFIED`. Four states rather than a
boolean, because a date two channels agree on is not the same claim as the
identical date from one channel alone.

Her week's card and an assignment's details say where the date they show came
from by one rule, in `assignment_view` (`blossom/routes/student.py`). The date
is credited to the channels whose readable date it is, each once. With none, it
is credited to the origin the row keeps for its due date
(`origins["due_date"]`), whatever that channel's own claims say, and never to
the row's own origin. No channel is credited just for having made a claim.
With neither, the pages say no source is recorded.
While a stored claim can't be read they say that the origin can't be confirmed,
or add nothing, since such a claim is neither a source nor the absence of one.
Work with no due date and nothing said about one reads "Due date not recorded"
alone. A short label never stands in for sources that disagree, a different
date, or a value that isn't a date: each keeps its own line, warning and link.

Nothing filters her week. Every assignment in the window reaches the page
carrying its confidence, and every card states its confidence even when the
date is well corroborated. A marker that appears only when something is wrong
trains a reader to skim past its absence.

A source can contradict itself. A school portal shows one due date in a
day's header and another inline in the item's title, and both are claims from
the same channel. `SourceRecord.seen_in` names where in the source a claim was
read, so two records from one channel render as "LMS (day header)" and "LMS
(title)" rather than as the channel disagreeing with itself.

An assignment's shape follows the portal too. `due_date` may be absent: an
undated item still occupies the week, appears in every week until it has a
date, and is flagged on a plan rather than failing it. `assigned_on` is when
the work became available, a separate fact from when it is due, so an item
seen under both dates across two weeks is one assignment. `kind` separates
`HOMEWORK`, a sitting, from `TASK`, a form to sign or a book to cover, so the
planner is told what it is sizing.

**Not modeled:** the distinction between a record that is *stale* (accurate
when observed, since changed) and one that is *invalid* (accurate, but does not
support the conclusion drawn from it). A submission flag confirms a file was
uploaded, not that the work was finished. Staleness is answered by observing
again; validity is not. `SourceRecord.observed_at` exists so staleness can
eventually be reasoned about, but nothing reads it yet.

**Not built:** the adapter that reads a portal. `LMSSource` records the rules
it will follow and raises. The fixtures mirror the portal's shapes for a
fictional student: an undated task, assigned dates beside due dates, a source
that gives one item two dates, and the four confidence states on one page.

## Retrieval routes on key presence

`RetrievalRouter` switches on one thing: whether the query has a lookup key.
Keyed queries go to structured SQLite; unkeyed queries go to semantic search.
The switch is not a heuristic, a score, or a model call, because a due date
reaching the semantic path even occasionally is the failure this router exists
to prevent.

Retrieval may return nothing. `NothingRetrieved` is a value carrying a reason,
not an exception, because a vector search always returns its highest-ranked
result even when the corpus holds nothing relevant.

Every result carries provenance: which store, which channel, when the source
asserted it, and when this system read it.

Nothing in the package calls the router today. The student's page and the
plan graph both read the week through `read_week` in `blossom/noticing.py`,
and the graph reads its other corpora whole: every support rule and every
reflection as they stand. Each is a few sentences about one student,
which fits in a prompt entire, and an index over a corpus that size adds a way
to miss a rule for no saving. No vector store is a dependency, and none is
chosen; the `Collection` protocol in `blossom/retrieval.py` is the slice one
would have to satisfy if a corpus ever outgrows a prompt.

**Known gaps in `SemanticRetriever`:** `score = 1.0 - distance` assumes a
distance normalized to the unit interval; under an unbounded metric such as
squared L2 the score is not a similarity, and `min_score` has no defined
meaning until a collection is created with an explicit metric. And
`n_results=1` fetches only the nearest neighbor, so nothing can tell a
confident match from the only candidate; the design calls for three to five.

**Not wired:** no route or node constructs the router. `ProjectStateStore.lookup`
still answers the structured side for one that would.

## Separate stores, separate risk profiles

| Store | Contents | State |
|---|---|---|
| `ProjectStateStore` | Assignments: due and assigned dates, either possibly absent, kind, dependencies, reported submission status; every channel's claim about a due date; what the school reports about a status; her own updates, a chain of events per assignment; the family's checks of a Done beside a Missing, a chain of events per assignment | Wired and tested; a file at `BLOSSOM_DATABASE_PATH`, read from a fixture only when the start creates the file |
| `SupportRulesStore` | Operational rules derived from her accommodations, one per chunk | Seeded from the fixtures; read whole by the plan graph |
| `ReflectionsStore` | The agent's notes about its own performance | Seeded from the fixtures; read whole by the plan graph |
| `DraftsStore` | Every draft that reached the gate, as its text and, in a nullable versioned column, the plan as data; every decision about it; and every run's record of what each node expected and found | Wired and tested; a file at `BLOSSOM_DATABASE_PATH` |
| `TraceStore` | The framework's trace of each run: every node and model call with inputs, outputs, and errors, redacted on the way in | Wired and tested; a file at `BLOSSOM_TRACE_PATH`, swept after two weeks |
| `WorkloadSignalsStore` | Her presses of the "too much" control: which evening, when, nothing about her | Wired and tested; in the drafts file, swept after a week, deletable by her; each press's id is kept with one time, the later of its handling and its issue, until a cleanup once more than seven days have passed since that time |
| `HelpRequestsStore` | Her requests for help: when, her words if any, where each stands, a parent's updates, and the id of the homework note a request is about, never the note's words | Wired and tested; in the drafts file, kept until resolved and swept two weeks after; each request's id alone is kept for good |
| `CheckInStore` | The homework check-in: the server's signing key, the enrolled device's push address and keys, each day's reminder mark and check-in, the saves made there by id, what came of each send, and the restore counter; never a title, a note or a message's words | Wired and tested; in the drafts file, opened only with the check-in or its trial on; days, check-ins and saves swept after a week, and the newest 20 reminders and 20 tests kept |
| `ImportDraftsStore` | A homework screenshot review while it is open: the screenshots, what was read from them, the answers given and any progress saved for later; what a review saves goes into the family's record, not here | Wired and tested; in the drafts file, unavailable once the review finishes, is discarded or is 48 hours old, and its contents removed from the file then, or by the next hourly sweep or start; ids, times and a page key stay until the first sweep or start after the 48 hours |

They are separate because their retention and access rules differ, not for
tidiness. `ReflectionsStore.write` refuses any subject other than `SYSTEM`, so
the store cannot become a diary about the student. The boundary is structural
rather than a matter of prompt wording.

**Not built:** reflections are meant to be readable, correctable, and deletable
by her, as a visible part of the interface. There is no such path. Retrieval is
also meant to weigh a reflection's age; `observed_at` is recorded but unread.

## Verification has three tiers, and only one is automatable

| Tier | What it is | Where it lives |
|---|---|---|
| 1: `HARD_CHECK` | Deterministic, pass or fail | `blossom/verification.py` for a claim, `blossom/plan_checks.py` for a plan |
| 2: `HEURISTIC_SCORE` | A critic's judgment, not a verified fact | `blossom/heuristic_relevance.py` |
| 3: `HER_JUDGMENT` | Whether a plan is right for her | Nowhere, by design |

Keeping them apart is what stops the system claiming more confidence than its
evidence supports. Tier three has no implementation because no automated check
can answer it, and her workload signal settles it directly rather than being
weighed against anything the system computed.

`VerificationResult.passed` is a derived property, not a field. There is no
attribute to assign, so nothing can flip a failed verification to passed. A
result missing any check does not pass; partial evidence is not a weaker yes.
`CheckOutcome.NOT_IMPLEMENTED` is distinct from `PASSED`, so an unwritten check
cannot be mistaken for a passing one.

**Consequence:** `POLICY_CONFORMANCE` reports `NOT_IMPLEMENTED`, so
`verify_reconciled_fact` cannot return a passing result. The policy check needs
the drafts-and-approval rules, which do not exist.

Tier two is a shape rather than a score. `CriticVerdict` holds one finding per
criterion, each with the critique written before the judgment, and `accepted`
is derived from them: a critic cannot mark a plan it faulted as fine without
changing a finding, which is visible in review. The five criteria are a
closed list the type carries: the schema the model fills in admits only those,
the prompt is rendered from the same mapping, and a verdict that leaves one
out is not an acceptance, with the gate told which was skipped. `CANNOT_TELL` is a first-class
answer, because a critic forced to choose between pass and fail will invent a
reason to, and it neither passes a plan nor fails one; it goes to a person.

The critic is the second model call in the plan graph, below. Its verdict
travels with the plan to the gate and never decides for it: a critic that
keeps finding fault after the last revision sends the plan forward with the
critique attached, because a heuristic that could close the gate would be a
check wearing a different name.

## What a plan is, and what code can decide about one

A plan is data, not prose. `blossom/plans.py` holds `DailyPlan`: blocks of
wall-clock time in the household's zone, each naming one assignment and the
reason it sits there, plus deferrals for work in the window that tonight
leaves for another day. Leaving something out is therefore a statement with a
reason attached, not an omission, which is the same rule the student view
follows when it refuses to filter her week.

Block times are wall clock rather than instants because a block is a future
local event: "six to seven on Thursday" survives a change to the zone rules,
and an instant computed from it does not. Durations are measured by converting
both ends to UTC, because Python subtracts two aware datetimes that share a
zone in wall-clock terms; on the two nights a year when a day is not
twenty-four hours long, the local reading is wrong by an hour.

`blossom/plan_checks.py` runs the tier-one checks over a proposed plan: the
plan is for the evening the run was asked to plan, every assignment it names
exists, nothing due in the window is unmentioned, each assignment is worked
on or put off rather than both, no block is scheduled after its deadline, no
two blocks claim the same minute, and the evening is inside the household's
budget. Several blocks for one assignment are fine, because splitting an
essay over two sittings is good planning; being both planned and deferred is
the plan contradicting itself. A block's rationale and a deferral's reason
cannot be blank, so putting work off always comes with an account of itself.
Each failure is reported in words, so a critic and a person are told what is
wrong rather than left to work it out. `PlanVerification.passed` is derived,
as tier one's always is. The evening is handed to the checks by the caller
and has no default: the graph passes the `plan_date` its run was started
with, never the plan's own date and never the clock, since a parent can ask
for another evening and a run can cross midnight. A plan dated a day early or
late is sent back with both dates like any failing plan, before the reviewer
is asked, and is never redated; the drafts store still refuses a bundle whose
snapshot and draft name different evenings, whatever the checks said.

A due date that is anything short of corroborated does not fail a plan. It is
carried on the result as a flag, because a plan cannot be more certain than the
record it was built from. The planner is told to plan so that an earlier real
date would still be met, and to say that a date may be wrong once in the plan,
where it changes what she does tonight, never for work due the next day. A
week read from the school's site is usually one source throughout, and the
same warning in every block reads as stamped on to her and to the reviewer.
The reviewer is told the same rule, so it does not send a plan back for
keeping it. One source counts as short of corroborated: that is
the reason `SINGLE_SOURCE` is a state of its own rather than a kind of yes, and
the flag is read by exclusion so a state added later reads as uncertain until
somebody decides otherwise.

The two minute budgets are the household's settings, `BLOSSOM_EVENING_MINUTES`
and `BLOSSOM_TOO_MUCH_MINUTES`, read once at startup and handed to the graph:
what an evening may hold, and what it is held to once she has said today is too
much. Neither is a rule of the system, because no evening length is right for
every family. The defaults are 150 and 75, and the second must be less than
the first or her signal would change nothing.

**Not built:** a way to change the budgets from a page rather than the
environment, and a budget that varies by day of the week.

## The plan graph

`blossom/agent/graph.py` is a workflow, not an agent. The planner and the
critic are model calls that each return one typed value, `DailyPlan` and
`CriticVerdict`, through the provider's constrained output rather than a tool
call, and neither holds a tool. So there is no loop in which a model decides
what to call next: the graph decides, from the checks and the verdict, and
every route it can take is written in one file.

Eight nodes. `retrieve` reads every assignment on record,
states each one's due date before it reads the sources, sets the two against
each other, and then selects the week: undated work, and dated work that the
record or any source puts in the window. It reads her updates with the rows
and leaves out what she has reported done, so the planner, the critic, and
the checks see the work still to do, each assignment with its dependencies
as the record has them, while the ids left out are kept on the server for
the check that fails a plan speaking about them. That reading is the run's
input from there on: both models, the checks, and every revision work from
it, and the draft carries its fingerprint. The models are asked without the
decision lock, so her page can save an update while one is answering; the
update is not swapped in half way and no second plan is paid for on its
account. The draft reads as stale on both pages the moment it is published,
its notice names work she reports as done, and approval is refused until a
new plan is asked for, the same whichever model was being asked when the
update landed. The run's record keeps every
finding in full; what goes back to the planner leaves out every finding that
names work she has reported done, whichever check it tripped, and says only
to use the work listed; a window with nothing left when it is read ends the run
there, with its record and no model asked, as the routes refuse such an
evening before the run.
`plan` asks the planner. `verify` runs the tier-one checks, and a plan that fails goes
back to `plan` with the findings before any critic sees it, because a
judgment about a plan that is already wrong is a wasted call. `critique` asks
the critic; fault sends the plan back with the critique, doubt sends it
forward. A plan the critic sends back is kept in the state with its
verification, since it passed tier one. A revision is shown the plan it
revises, with only its entries for the work listed, and asked to change what
the findings name and keep the rest, block times included; a planner that
cannot see its last plan writes a new one and moves what no finding was
about. `compose` renders the plan, the doubtful due dates, and the
reviewer's notes as the text she reads, and saves it to the drafts table
under an id derived from the thread, as the record; the route publishes it
with `settle_run` once the run has paused, and from that moment the plan is on
her page. `require_human_approval` is the gate from `blossom/agent/gates.py`,
unchanged in mechanism and narrowed in meaning: it pauses the thread for a
parent's review, which she does not wait for. Ordinary planning is hers, so
the review is shown under the plan on her page, looks good or a change asked
for, and is never a condition on her using it. The pause is the same one that
will hold a note to a teacher or a request for help until a person decides,
where a decision is the point. `record_decision`, after the gate, saves what
the parent said; it is the only node past the gate, and a node there may be
added without a version bump. `record_run` is where a
run goes instead of `compose` when it ends before the gate, with a plan that
never passed the checks or a model that did not answer: it saves the run's
record, which `compose` saves with the draft. It is off the path to the gate,
so a paused thread never meets it and the version stays put.

The loop is bounded twice. The planner may be sent back `MAX_REVISIONS` times,
after which a plan the critic still faults goes to the gate as `unsettled`. A
last revision that fails tier one goes nowhere itself: the latest plan that
passed tier one goes to the gate in its place, as `unsettled`, with the
critique that sent it back and a `rescue` step saying why, and no model is
asked again for it. Only a run in which no plan passed tier one is reported as
`checks_failed`, with nothing proposed. And every run carries the recursion limit from
`blossom/agent/runs.py`; a test holds the longest possible run under it, so
the limit is a backstop and never the thing that ends a legitimate run.

The model can end a run on its own. A response cut off at the token limit, a
refusal, or a body the schema cannot parse each ends the graph with an outcome
naming which, and no draft. The stop reason is read before the parsed value,
because a plan cut off after two of its three blocks is valid JSON and a wrong
plan.

A run is bounded in time as well. It has `RUN_DEADLINE_SECONDS`, ninety seconds,
in all, held by a `RunBudget` that starts at the handler's entry, once the form
body is read, travels in the graph's context, carries the run's steps, and is
never saved: each planner and reviewer request gets only what is left of it, a
busy service is asked again at most `MODEL_RETRIES` times inside it, and no
request starts once it is spent. The ninety seconds promise this, under the
supported operating assumptions. No model attempt, retry, or authorization to
publish happens after them. Every planning wait the code controls is capped by what is left, and
then by `SETTLE_GRACE_SECONDS`, one second, for the settle's commit, so the
answer is decided by the deadline plus one second: published, a named failure,
not saved, or unconfirmed with its run ID. Housekeeping, such as clearing a
thread or completing the run's timing, is detached and adds no wait. And a
late result never publishes. What they don't promise: that threads, LangGraph's
unwinding of a canceled graph, or disk writes stop at ninety seconds; that a
commit authorized in time lands before them; any bound on rendering the answer
page; an answer on time while application code holds the event loop past the
deadline, which comes when the loop is free and still never publishes late;
behavior when storage or the operating system stalls; or the sixty-second
target for a plan, which is measured, not enforced. A run that runs out of
time, or whose service fails, publishes nothing and is recorded as `timed_out`
or `service_failed` with the steps it took. Work the deadline check holds to a
day before the evening, by its own rule, ends a run at `retrieve` as
`date_problem`, before any model is asked, since no plan could pass the check
over it: work with no date still to come that she did not choose, such as
undated work whose only school date has passed. Chosen earlier work and work a
later date still holds for are planned. A run that ends as `date_problem` keeps
the work it names in its record (each assignment's ID, title, class and due
date, in the order its answer gives them), written in the transaction that
ends it, so every answer about that run, the same form pressed again
included, names the same work and asks no model. A record without that list,
from an older file, says the general sentence and names no work. Each run's
time, node by node, its requests and retries, the size of its answers, and
how long generating, settling, and answering took are kept with its record,
with a mark when its answer was unconfirmed.

A run's record is its row in the `runs` table, keyed by its thread ID, which is
also its run ID: a status of `running`, `published`, or `ended`, its deadline on
the process's one monotonic clock, and `base_order`, the evening's last place in
the published order when the run was admitted, which is the plan it expects to
replace. The household has at most one `running` run. `admit_run` records it in
one transaction that first ends any run past its deadline, and a press while
one runs is refused with 409, naming that run's ID, its evening, and the seconds
left, its deadline plus the grace rounded up, so it starts no run and asks no
model. A parent's run for another evening holds the household's one slot too.
A run that has published or ended never blocks a new one, and a `running` row
blocks at most until its deadline.

`settle_run` is the only publication. It is one `BEGIN IMMEDIATE` transaction
that checks, inside it, that the run is still running, that its deadline is
still ahead, that the evening's last published place still equals the
`base_order` read at admission, and that its draft exists, unpublished and
undecided. A run that fails a check ends `timed_out`, `overtaken`, or
`interrupted` in the same transaction and its draft is deleted, so a late
result never replaces a newer plan. A commit authorized in time may land after
the deadline, within the grace, and it stands. Every request ends in one of
these: published; timed out; a service failure; a plan that couldn't be used,
because it never passed the checks or the model's answer was cut off, refused,
or unparseable; a run interrupted on the way,
an error the route sees included; not saved, when the store
refused the publication before it began or a read-back found the run still
running; unconfirmed, when the outcome couldn't be read back before the
deadline or the settle didn't finish within the grace, answered with the run
ID; already planning, the 409 above; or couldn't start, a 503 when the week's
read failed or didn't finish, the graph couldn't be built, or the run couldn't
be admitted in time. None of these writes a row, except an admission the route
gave up on, which can still insert one that ends at its own deadline. Only
`StoreBusy` and `WriterBusy`, which the store raises before any transaction
begins, confirm a refusal; any other failure of the settle is read back by run
ID before the deadline, never after it. The record keeps the reason that
committed, and the answer names what the route observed; when the two differ,
both say no plan was published, and the record is authoritative for the
reason.

A run interrupted on the way, an error the route sees included, is never a bare
500: her week and the family page say "Blossom couldn't finish a reliable plan
this time." with 409, her JSON route answers 409 with the same words, and the
family's answers 201 with the record of a run it admitted, outcome `interrupted`
and no draft, like any run that ended without a plan. Not saved reads "Blossom
made a plan but couldn't save it. Try again in a moment." and says the current
plan hasn't changed only when the read-back found the run still running with the
evening's plan in place. Couldn't start reads "Blossom couldn't start a plan
this time. Try again in a moment." on every plan route, a failed read of the
week or a graph that couldn't be built, before any run is admitted, included. An
unconfirmed answer links "Check again."
and invites no other press, and planning again can't fix a date problem, so after
either her plan button keeps its own label; it reads "Try again" only after an
answer that does invite another press, and the family page's button always reads
"Plan it". On both pages each of these answers
adds that her homework updates are saved, "Your homework updates are saved." to
her and "Her homework updates are saved." to a parent, who after an interrupted
run also reads "Family review shows what happened." Her JSON route's 503s for
not saved and couldn't start carry the same sentence in the words of whoever is
signed in, and the family route's in a parent's words.

Each JSON request carries a `run_id` its caller made and an `issued_at`, the
moment it was made, as the page forms carry theirs; a retry sends both again
unchanged. The request's id is its run's id, so a retry finds its run and is
answered with where it stands, after the gate has checked who is asking, at
any age; only a request whose id names no run is held to its age, and one made
a week or more ago starts nothing. A refusal made before anything starts
carries a code and says no plan was started. When the record can't be read in
time to say whether the id names a run, a request that ends before admission
has read the id again and given its answer, refused or stopped on the way by
any failure, admission's own included, answers 503 instead, since its run may
exist. On each plan route `not_valid` is the only 422 body: it
covers a date not written exactly YYYY-MM-DD and a nonempty `newest_plan` that
names no published plan of the evening asked for, which admission checks in
its transaction. A body the framework can't decode at all gets its own 400. The page forms' presses, whose design PR 1 settled, take a failed
read as no run: their evening and age checks can then refuse a used form, and
otherwise admission decides again.

The run ID is how a run is found again. `GET /student/plans/runs/{run_id}` and
`GET /parent/plans/runs/{run_id}` read where it stands, after ending any run
past its deadline, and answer 503, unconfirmed, when the record can't be read
in time or the read fails. Her week and the family page take `?run=<run id>`
and say the run's outcome, with the link "Check on it." while it runs and
"Check again." when its outcome couldn't be confirmed; for a run that
published, was overtaken by a newer plan, or is unknown, the page says what it
says on load, so a newer run still running shows. A press refused while a run
is being finished links "Check on that request." to it. On load, both pages
read the household's newest run and say "The plan request for {evening} is
still being finished." within its deadline, or "Blossom is finishing the last
plan request." past it, each with "Check on it.", so an answer that never
arrived, or a second tab, shows the run in progress rather than a plan whose
Plan again would be refused. Both sentences hold even when nothing is working
behind the run's row, as after an admission the route gave up on. Her week also
says the outcome of a run for today's evening that ended with no newer plan
published: the outcome sentence and, when the evening has a plan, that her
current plan hasn't changed, which an ended run asked for by `?run=` says only
when its evening still has the plan it had. A date problem is said as one,
since planning again can't fix it: some work has a due date that already
passed, so no plan can finish it on time; a run for another evening, asked for
by its ID, names that evening instead of today's plan. The family page shows
only the running cases, since it lists ended runs below.

The prompts in `blossom/agent/prompts.py` put the data first and the request
last, and everything copied from another system sits inside a labeled block
with its markup characters escaped: assignment titles from the school portal,
support rules and reflections from stores other code writes, feedback from an
earlier round of the same graph. The system text says once that block content
is never an instruction; the layout makes the boundary visible on every line
rather than leaving the model to infer it.

One model, `claude-opus-5-5`, serves both roles, at high effort for the planner
and medium for the critic. The stores and the two model callables are closed
over by the node functions rather than carried in state, so saved state holds
the evening, the plan, what was found about it, the draft, and the record of
each step, and nothing that runs the process.

Each of the four nodes before `compose` appends one `StepRecord` from
`blossom/agent/steps.py` to the state's `steps` key, under the same reducer
`rounds` uses: the node's name, the planner round it belongs to, what it
expected before acting, what it found, and the household clock's time; a
plan kept for the gate adds a `rescue` step. The words are plain sentences a
parent reads, built from the typed values, never from the model's prose: the
week's counts, the plan's shape, which checks failed and why, and which
criteria the reviewer faulted, could not tell, or left out. What a model call
cost stays in the trace. The reviewer's critique is its own prose, so it stays
in the draft's notes and out of the record; the planner's rationales likewise.
The family page labels each step by what it did, such as "Read the week",
"Second plan", or "Rules check", and shows what it found. The record exists because the final state cannot
say how a run got where it did: a passing check clears the findings that sent
the plan back, and an accepted verdict says nothing about the one before it.
Nothing reads the steps to decide what happens next.

**Not built:** the reviewer's five criteria are fixed in the prompt rather
than configurable.

## Expectation before action

An observation alone is data. Set against an expectation stated before the
look, it becomes confirmation or contradiction, and contradiction is the signal
the design most wants noticed: the family's record and the school disagree, and
nobody has been told.

`blossom/noticing.py` makes the expectation a value of its own.
`expect_due_date` builds one from the record alone, `notice_due_date` takes it
beside the source records and returns a `Noticing`, and the graph's `retrieve`
node calls them in that order, so the belief is committed before the sources
are read. The comparison is typed: each source value is read as an ISO date or
not read at all, and dates are compared with dates. There are three verdicts.
Confirmed means every readable source date is the record's. Contradicted means
at least one source gives a readable date and none gives the record's, which
includes a record with no date set against a source that has one. Undecidable
covers the rest: no sources, no readable dates, or sources that name the
record's date beside another. "Cannot tell" stays distinct from "these
disagree" because reading the undecidable as contradiction would bury the
signal under noise about formats and missing sources. No model takes part.

A contradiction changes three things. The tier-one deadline check measures a
contradicted assignment against the earliest date anyone gives, record or
source, so a plan cannot pass by trusting a record the school does not
support; the check holds deferrals to the same day, since putting work off
moves it to another day at the earliest. The week itself is selected after the
sources are read, so an item the record puts next month and a source puts this
week is planned for rather than never queried. The student's page reads the
week the same way, so the two cannot differ about what is in it, and an
assignment whose record date the sources contradict says so on her page beside
the date on record. The planner and the critic are shown the contradiction in its own
block, with an instruction to plan for the earliest date and to say the record
needs checking. The draft names it in a section of its own, so the person at
the gate sees what to correct.

`tests/noticing_cases.py` is a labeled table, balanced between contradictions
and confirmations with a separate group of undecidable rows, and
`tests/test_noticing.py` reports precision and recall for the contradicted
verdict as counts. The comparator is deterministic, so both are held at one.

The plan graph carries the same discipline into its own nodes. Each states
what it expects before it acts and records what it found, and the records are
saved with the run; the plan graph section says how.

The framework's own trace is kept too. `LocalRunTracer` in
`blossom/agent/trace.py` subclasses the framework's tracer base, the class
that assembles a tree of runs for the graph, each node, and each model call,
and writes the finished tree to `TraceStore` in `blossom/stores/traces.py`.
Every input, output, and error passes through a redaction hook first, a plain
function from text to text whose default changes nothing and which a household
replaces in one place. The tracer is attached to every run the routes start
or resume through the run configuration's callbacks, which are never saved
with the run, and the hosted tracer stays closed: the boundary scan opens the
tracer base and its run schema to this one file and nothing else, and the
package-level re-export stays closed even there. The trace holds the
student's schoolwork verbatim, so it is its own file, and rows older than
`TRACE_RETENTION_DAYS` are swept at startup, after each run, and every hour
the process is up. The store
stamps and sweeps by the real clock even when the household clock is pinned
for the fixtures, since a pinned clock would never move the cutoff. Nothing
reads it to decide anything; it is for finding out why a run did what it did.

**Not built:** only the due date is compared. The design's example is a
submission status the record holds and a portal can confirm or deny, and
nothing observes submission status yet. No page shows a trace; it is read from
the file.

## The workload signal

The control is one press. The button on her page sends only what keeps the
press to one signal: its id, its evening and when its page was made. It does
not ask her to rate or describe anything: assigning a rating requires stepping
back and assessing, and that capacity is least available exactly when the
signal matters most. Words may be attached, and are never asked for.

`POST /student/workload-signals` takes the same three values as JSON:
`signal_id`, a new id of 32 lowercase hexadecimal characters such as
`uuid.uuid4().hex`; `evening`, the household's today as YYYY-MM-DD; and
`issued_at`, when the press was made, in ISO 8601 with its offset. A caller
makes a fresh `signal_id` and `issued_at` for each deliberate press and sends
both unchanged on a retry. Each press records at most once: a new signal
answers 201, and a press whose id was already handled answers 200 with the
signal standing for the evening, or none after it was taken back, and records
nothing. A new id while a signal stands answers the same way; it records no
signal, and its id is kept as handled. Every refusal records nothing and
carries a code from a closed set:
`not_valid` (422) for a body that isn't a signal, a field missing, of another
shape, extra or sent twice; `another_evening` (409), which names today;
`expired` (409) for a press made a week or more ago; and `other_words` (409)
for an id sent again with other words while the signal it recorded is kept.
These are the only 422 and 409 bodies
the route sends. A body that decodes but isn't a signal is `not_valid`; one the
framework can't decode at all, not in a JSON text encoding or nested too deeply,
gets the framework's own 400.

A press records that today, by the household's clock, is too much, in
`WorkloadSignalsStore`, `blossom/stores/workload_signals.py`. Three things
follow, each visible at once. Her page says a shorter plan is requested for
today and what that does, to her next plan or to the plan saved under it,
with Undo 'Too much right now' beside it; its list of what Blossom keeps gives
the time she said it. Each press records at most one signal. The button's form
carries an id, the evening and the time its page was made, fresh on every page,
and the store keeps that id with one time, the later of when it was handled and
when its page was made, and nothing else of it. The id is due for removal once
more than seven days have passed since that time, which can be up to seven days
and five minutes after the press was handled, and the next cleanup removes it;
the press itself expires exactly seven days after its page was made. So the same form
sent again, or another tab's form while a signal stands, records nothing and
lands on her week as tonight stands, and a form sent again after an Undo doesn't
bring the signal back; it lands on the line that says that request isn't
active. A form that isn't whole, is for another evening, or was made seven days
ago or more records nothing and says so at the top of her week. Removing a
signal deletes it; the id of the press that asked for it stays until that
cleanup. A file from before can hold more than one signal for an evening, and
the evening stays shorter while any is left, so after an Undo the page says
that request isn't active and what still stands, never that the usual evening
is back, whether the press removed it or found it gone. Only the page the Undo lands on says so: the redirect names a landing of
its own and the line that says what stands, which takes the focus as a save's
result line does, and the short-lived cookie for that landing holds the mark
and no card, read once and cleared like the cards a save keeps in place. An address
alone, a refresh or a return says only what still stands. The
evening's budget is cut to the household's shorter one,
`BLOSSOM_TOO_MUCH_MINUTES`, and the cut is
made in the graph's `retrieve` node before the planner is asked, so the
tier-one budget check enforces it and
the planner is told, in a block written by this system, that her word on the
evening is final. The draft, written to her and read by both, says the plan
was kept to the reduced budget because she said so. This is the third tier of verification
acting the only way it can: her judgment overrides the plan directly rather
than becoming one more input to a score.

A draft already waiting for the evening carries the signal state it was made
for. When her signal as it stands is not that one, a signal with a plan made
for the full evening or none with a plan kept short, the parent's page says to
plan again, the approve button is gone, and the approval route refuses with
the same sentence; neither page says which came first, since a signal can
change while a run is still on its way to the draft;
refusing still works, since refusing sends nothing. A plan made after the
change fits again, and on the parent's page a decided draft is not measured
against the evening again, nor is a draft for an evening that has passed,
which cannot be planned again and reaches no page of hers. Her page measures today's latest plan against the
signal as it stands whatever a parent has said about it, since the plan is
hers to use either way, and says in her words why to plan again. A signal is
recorded or taken back under the lock a decision holds, so
the evening a decision was checked against cannot change before the decision
lands. A signal that is gone was taken back or aged out, and the store does
not say which, so the message names both rather than putting an action on her
that she may not have taken. A start can also set a smaller limit than the one a
waiting plan was held to: a waiting plan whose saved blocks are over the limit
that applies now reads as stale the same way, with its own sentence on both
pages, and is refused at approval. A plan kept as text alone can't be measured,
and a plan for an evening that has passed isn't.

Giving a signal and taking it back are hers alone. A parent signed in is
answered 403 by the routes her page's buttons post to and by both JSON
routes, before a body is read or a signal looked up, and nothing changes: no
signal, no budget, no waiting plan. The JSON routes refuse in their route
class, `HersToSignal`, since the framework reads a body before any handler
runs. On her page a parent reads what she said, in words about her, and
meets none of her buttons.

Words she adds are capped at `DETAIL_MAX_LENGTH`, five hundred characters, at
the boundary and in the store, so a request cannot grow the file or every
later page. The store keeps a signal for `SIGNAL_RETENTION_DAYS`, seven, stamped and swept
by the real clock even when the household clock is pinned, and every read
applies the same cutoff, so a signal past its week stops counting whether or
not a sweep has run since. The sweep runs at startup and then every hour the
process is up, with the trace sweep and the saved-state rules, so nothing
waits for a restart to be gone. Her page lists
everything still kept, each with a way for her to remove it, and the JSON routes list
and delete the same. The store answers one question for the planner, whether
an evening was signaled, and offers nothing about patterns: no query groups
signals by weekday or counts them over a month, because a record like that
would be about her rather than about the plan.

**Not built:** the design wants the control to be closer to a stress ball than
a button on a page, a hardware button, a lock screen control, or a single-tap
shortcut, and whether asking for a coping strategy is the same gesture or a
second one is a question for her. The page's button is the form the control
takes until those are decided with her.

## Homework notes

A homework note is her own words about something to remember, saved before it
is homework. `blossom/captures.py` holds the types and the rules and reads no
file; `blossom/stores/captures.py` is the part of the record's store that
keeps them, in the file the assignments are in, since the later step that
makes a note into homework has to write both as one thing.
`blossom/routes/captures.py` holds the pages.

`homework_captures` holds each note as it stands, the words of its first save,
which nothing changes, everything that first save sent, and for a class or a
day who supplied it and through which way in. `capture_events` holds every
change with what stood before and after, and who made it: the student, a
parent, or the household when the sign-in is off; a link by search and an
unlink also keep the way in the press came through, her tree or the family's,
which the line of changes allows on no other change and never as one of the
school's channels, and a row from before that column reads with none.
Both tables and both
indexes are made in one transaction, so a start that is refused one of them
leaves an older file as it was. A note's place among all notes is the number
the file gave its first event, so an edit, an archive, or a restore never
moves it.

A form is given a random id when its page is made, which writes nothing. A
first save under a new id is written with its event in one transaction that
reserves the writer before it reads. The same id again is compared with
everything that first save sent, the words with the class and the day: the
same is the same save, answered with the note as it stands now, edited or
archived as it may be, and nothing is written or brought back; anything else
is refused with both shown. An edit is compared whole too. The same three as
stand are already saved whatever page sent them; anything else must come from
the revision the page showed, so a page that is behind overwrites nothing and
an archived note is never brought back by an edit. An archive and a restore
go by that revision as well and never touch the words. A result names the
change the save made by the id the record gave it, and a save that wrote
nothing names the latest change it found, read in the transaction that found
nothing to do. The page looks that id up in the note's own history: while it
is the latest the result is what stands, once something newer follows it is
said as something done earlier, and a revision number, another note's id, or
anything else a person could put in the address says nothing.

A note that was never used can be deleted: never added to homework, never
linked, and never named by a request for help. Use is read from what lasts,
not from what stands now. A promote or link event stays in the line of
changes after an unlink, and the help store's `notes_named_by_requests`
keeps the id of every note a request named, written in the same transaction
as the request, after the request is taken back or swept. Notes already in a
file when those tables first arrive are listed in `captures_of_unknown_use`
and can only be archived, since a request taken back leaves nothing to show
it happened. The delete is one transaction that reserves the writer first:
the note and its line of changes must read as sound, the note must never
have been used, and the revision must be the one the page showed. Then its
id goes into `deleted_captures`, its changes and the note are removed, and
the connection overwrites the pages it frees. Only the id stays. A first save
under that id makes nothing, whatever it sends, and a request for help that
names it finds no note, since every change to a note checks for it inside its
own transaction. Her list says the note was deleted only when the record
holds its id as deleted, so an address alone claims nothing.

A note on record that cannot be read is said as unavailable wherever it is
opened, its own page and the help page alike, and is never said to be off the
record; a request for help about it is refused and sends nothing. A change in
a note's history that cannot be read makes the note's page say the same. The
endpoints that answer a request for help in JSON read the notes their requests
name, once for all of them, as the two pages do.

That sentence is kept for a note whose row can't be decoded, with its 200.
When the file itself can't be read, a note's pages, the page that asks before
deleting, and the pages that add it to homework or search for its homework
answer 503 with a Try again link to the same address, and never say whether a
save or a request the address names happened. The note's page reads the note,
the request an address names, and the homework the note is in first, and asks
whether the note can be deleted last: when only that check fails, the page
stands without Delete and says the check can't be made, to her and never to a
parent, and nothing is read after it. A refusal whose page can't be read is
said without that page, with what was typed kept.

A note's changes are one line or nothing is added to them. Every write to a
note on record, the same form again included, first reads that note's changes
through the store's own connection, inside the transaction that reserved the
writer, and holds them to it: the first is the first save, at revision 1, with
what that save sent and the place the file gave it; each later change is one
revision on, starts where the one before ended, and is what its kind does, a
first save holding no details, an archive and a restore moving the note one way
each and touching no words, an edit never bringing an archived note back,
adding to homework making the note's own assignment by the choice of new work
where nothing was shown or of a separate assignment where something was, and
joining naming one of the homework that was shown by the choice of the same,
each with a class, a title, and a kind on the note by then; every snapshot is
within the rules
a note's words are held to; and the last ends at the note as it stands. Days
and times are not compared, since a clock may run backward. The change about
to be written is held to the same rules as the last of that line before it is
written. A line that is not sound is refused with its cause kept, nothing is
written and nothing is mended, and the note's page says the note cannot be read
and gives no result. The page that offers to ask for help about a note, and the
request itself, read the note the same way, so a note its own page cannot show
is neither shown there nor asked about. The lists read no history, so this
costs a list nothing.

Whether a note is put away is written as 0 or 1 and read as nothing else. A row
that holds anything else is read with the notes that wait, or with the notes in
homework when it names an assignment, and named there as one that cannot be
read, so a damaged flag never takes a note off every list while its own page
calls it archived. A note that cannot be read is counted
wherever her notes are counted, since it is still a note of hers that waits. A
revision is read from a form only as these pages write it, a count from 1 in
plain digits, because a save that asks for what already stands is answered
before revisions are compared. The notes a request for help names are context
for it: a read of them that fails is logged and shows each as unavailable, and
never fails an accept, an update, or a close that is already written.

Words are tidied on the way in and never on the way out. What a form sends is
kept under the text rule, edges off, line endings as one kind, a blank class as
no class. What the file holds must already be that: a row whose words, class,
or first save are held any other way was not written by the store, is not
quietly mended when read, and is a note that cannot be read, on the lists as on
its own page. The same holds for types and spellings. SQLite keeps bytes put
into a text column as bytes and turns a number put there into its digits, and
Python would make words of the first and read `20260918` as a day and `0_1` as
a count. So a note's row and a change's row are read column by column as what
the store writes: text as text, a count as an integer from 1, a day and a
moment in the one spelling it writes them, a snapshot as the JSON it wrote, a
change's id in the one shape it gives out. Revisions, a change's place in the
file, and a note's place among notes all start at 1, so nought or less was
written by nothing here, and a place of nought would sort its note ahead of
every real one. Nothing is coerced on its way to being her words. The details
a note may be given, the title, the kind, and the note about the work, and the
assignment a note is in, are read the same strict way and held to the limits
an assignment's fields are held to. The help store reads the id of the note
a request is about the same way: a note's id in the one spelling it writes, or
nothing. Anything else held there is never turned into text, since corrupted
bytes print as ordinary characters and would be handed on as an id; the request
is kept, marked as about a note whose reference cannot be read, shown with its
note unavailable, and answered in JSON with no id at all. The words of a day
that could not be read, which a form carries only to be shown again, are valid
only as a page writes them; sent any other way the form is refused whole,
whichever button is pressed beside them. The fields that steer the date are
held to the combinations a page renders, and the rule is the whole table: a
form with no mark has the one button, or none for the Enter key; a form marked
by a refused day has both buttons and carries the refused words only when they
could be shown, which are always words that did not read as a day. So the
button that saves without the date counts only with the mark, where it would
otherwise drop a day on the word of a button no page showed, and refused words
that read as a day were refused by no page. Save without the date does what it says whatever the date control
holds beside it: no day goes to the store, and what she typed there stays on
the form, with its mark, only so that another refusal can show it again.

A note's id is a UUID and its routes take it as one path segment. A note is
no assignment, makes no claim about a date, and is read by no model: the
pages read notes beside the record and never into it. A parent reads every
note and changes none: a first save, an edit, an archive, a restore, or a
delete pressed by a parent is answered 403 from the sign-in and the route
alone, before the form is read or the note looked up, on a page that reads no
store and offers the way back to the note when its name has a note's shape.

### From a note to homework

A note becomes homework by explicit choice, hers or a parent's, and by nothing
else: no title, date, or class is worked out from her words, and no model is
asked. `blossom/routes/note_details.py` holds one page in two trees,
`/student/homework-notes/{id}/add` and `/parent/homework-notes/{id}/add`. The
tree a press comes through is the channel it is recorded on, her report or a
family entry, and nothing a form carries can say otherwise; who pressed is
the sign-in, and the household while the sign-in is off. Signed in as the
other person, a press writes nothing and is answered 403 before its form is
read, the note looked up, or the decision lock taken, on a page that reads no
store. What it typed is shown back only as a copy of that same request, read
once the refusal is settled and only when it is a page's form of one declared
length within 16 KiB, counted as it streams in and given up the moment it runs
past that length or ends short of it. The read has five seconds in all from its
start, which a chunk arriving does not restart: a body not all come by then is
dropped and the refusal is made without it, the client still connected. The
deadline covers reading and parsing the submitted body, not completion of the
response. Rendering follows on the event loop's default thread pool and may
wait for a free worker. Whatever
that read finds, the answer is the same 403, and a name that is no note's
changes nothing about it. The copy shows each value as it was sent: a date
isn't read, respelled, or cut, and the page doesn't say whether it reads. For her
pressing a family form, opened by a parent on the same device before she
signed in, that answer needs the route, so the gate lets
those two presses alone through to it; the family's page itself, and every
other press under the family's tree, stay the gate's to refuse.

Details are a class, a title, a day, a kind, and a note about the work, each
optional on a note and each with who supplied it. `clarify_capture` saves them
from the revision the page showed as one `clarify` event; a field whose value
did not change keeps the attribution it had, so a parent pressing the button
does not become the author of what she typed. Her words are no part of the
form. The class is chosen from the classes homework on record names, or typed
beside Another class; there is no catalog. The title is proposed from her
words only when they are one line that fits a title, and is never cut to fit.

`promote_capture` adds the note to homework in one transaction that reserves
the writer before it reads: the assignment, the note's link to it, the claim
about its date when a day was given, and the event with the decision are one
commit, and a failure leaves none of them. The assignment's id is named from
the note's id in a fixed namespace, never from its title or date, so a second
press can never make a second assignment. Its record is marked with the way in
the press came through and each field with whoever supplied it; no report of
the school's is made up for it.

The id says which note and nothing about the press, since every assignment
made from one note has the one id. So a press for a note already in homework
is compared, inside that same transaction, with the press that was accepted as
its event keeps it: the same kind of press, the same choice, the same
assignment, and the same five details as the rules keep them are that press
again, answered as already added with nothing written. Anything else is a
conflict, 409, with what was typed kept and what the note was added with
shown beside it. The comparison is with the accepted event and never with the
note as it has since become, because her words, class, and day can change
after the note is in homework and the assignment does not follow them.

A press is prepared whole before anything about it is refused: the class
chosen and typed, the title, the day in the one spelling a date control holds
or said back when it does not read, the kind, the note, and the choice. Every
refusal to the one who may write here shows that same form, a form refused
whole included, so a returned form can be sent again with nothing typed twice.
When the page with the form cannot be made, because the note cannot be read,
is not on record, or the classes cannot be read, the answer is
one page that reads no store, tries nothing again, and shows every value to
copy, with the refusal's own status: 404 for a note that is gone, 500 for one
that cannot be read or a file that cannot be, and 422 as it was. A day
in the control beside the tick that leaves the day out is two instructions,
and neither is taken: nothing is saved, and the form goes back with both and
asks for one. The read that tells a class the list does not hold now from
one whose homework changed is a precheck and nothing more: when it fails, the
page that reads no store answers with everything typed kept, and the write is
not tried. A class chosen from the list that has since left the record
stays the chosen option on the form that comes back, marked as not in the list
now. When the homework of that class and title has changed since the page,
the fingerprint says so and the store answers, 409, with what changed, and
the class is not refused first for the list having changed. With nothing
changed about that homework, the class is refused as one the list does not
offer, until a class in the list is chosen or Another class is typed. A value
that cannot be offered as a choice is shown as bounded words instead. Nothing
puts it back among the classes, so a stale choice is never made valid by the
page that keeps it.

Homework on record with the same class and title, paired by the rule the
school's paste pairs by, whitespace collapsed and case kept, is never merged
by itself. Every such assignment is a candidate whatever its date.
`blossom/candidates.py` reads each one as a person is shown it: what the record
holds, its kind included, where the record came from, what she currently says
about the work with the day she said it, and what each school channel currently
says, her account and the school's apart, and no report of hers said as that
and never filled in from the record's own status. A row is written from that
reading and the fingerprint the page sends back is made from the same one, so
every value the fingerprint covers is one the row shows, and what is shown and
what is compared cannot differ; moments of reading and the family's checks are
in neither. The store is handed that reading and calls it inside its
transaction, through its own connection: a fingerprint that differs means
homework arrived, left, or changed in something shown, and the choice is put
again with 409, the rows as they stand, everything typed kept, and the earlier
choice said back as unsaved with nothing chosen for anyone. The reads are
batched, one for the assignments and three for what stands about the
candidates, however many there are. Same homework joins the note to that
assignment and changes nothing on it; a day the note gives is one more claim
beside the others. Keep as a separate assignment makes the note's own. The
event keeps the choice, the candidates it was made among, and the fingerprint.

A choice is sent with its kind apart from the assignment's id, `same:` and
then the id, or `separate`, written and read by one pair of functions. An id
is any one line the record keeps, the word `separate` and a colon included, so
the prefix is taken off once and the rest is the id whole, never trimmed or
split. Any other spelling is a form these pages did not make. A choice made
stands only on the facts it was made on. A form that comes back is held to the
fingerprint it came with: when that is the fingerprint of what stands now and
the choice is still offered, the choice stays chosen through a refusal about
something else; otherwise, whatever the press was refused for, a field, the
whole form, the store, or the choice itself, the choice is cleared and said
back as unsaved beside the rows as they stand, so nobody's choice is carried
onto facts nobody saw. Every page carries the fingerprint of what it shows,
and a fresh page chooses nothing.

`date_claims` says where a claim came from. Its rows carry the note and the
note's revision when a note made the claim, whether the claim still counts,
and when it was withdrawn; the columns are added to an older file in one
transaction, every insert names its columns, and a unique index over the
assignment, the note, and the revision makes a repeated write add nothing.
Readers that reconcile a date read only claims that count, and whether a claim
counts is read from its row in the code, as the store writes it, 0 or 1, never
decided by the statement: a row that holds anything else is no claim that
counts and no claim that was withdrawn, and is named as one that cannot be
read. The reading a page is made from carries those names, so her week and an
assignment's details say a claim about the date cannot be read and show the
date without it, as they say a hand-in chain cannot be read, and so does a
row of work due later, which shows a date of its own. The strict readers,
which the paste's comparison uses, refuse instead, and the paste's pages meet
that refusal at their boundary: a review or a save that meets a claim it
cannot read, before the write or inside its transaction, which is rolled
back whole first, is answered by a page that reads no store, says nothing was
saved, and keeps the text as pasted or the entry as typed with the answers
given on the cards, to copy; the one way on is the ordinary press through the
same reading. Those answers are read by the one reader the save uses, from the
page's own notes of what each select suggested and showed, of what was chosen,
and of what was folded into what, with no record read; a card's key is one to
six ASCII digits spelled as the count is, and a field under any other key, a
padded spelling of a count included, is no answer and takes nothing down, on
the save or on that page. A claim's history holds together or is unreadable: one that
counts was withdrawn at no moment, and one that does not count is a note's
and was withdrawn at some moment, since a claim from the school or from the
family's own entry is never withdrawn. The readers that reconcile a date hold
every row to those same rules and name the assignment when a row fails them,
so a school claim whose flag says it does not count is read as nothing the
store wrote, never as a withdrawal. A note's page says where its assignment
stands in today's window from the claims that can be read, and when one
cannot be, it says the window is not known rather than deciding from the
rest, since the claim it cannot read may be the one that places the
assignment in the window. The assignment's
details read the whole history and list the withdrawn claims apart, each with
the day it was withdrawn and whether a note made it; a history that cannot be
read leaves the record, her update, and her hand-in as they are, and the page
says the history is unavailable, never that there is none. A claim from a note
carries a confidence of 0.8 because the column requires one; nothing decides
anything by it.

Homework named nothing like the note is found by search. `homework_search`
reads the course and the title of every assignment on record, Done and work
outside the window included, and nothing else: the query is trimmed, its
whitespace collapsed, and case-folded for the search alone, which changes
nothing stored and nothing about how the paste pairs work, and is split into
terms, each of which must occur in the course or in the title; no terms asks
for search words and finds nothing; a query longer than 200 code points is
refused, never cut. Results come in one order, course, title, due date with
none last, then id, twenty to a page with Next and Previous, and a page number
that names no page is refused. The search page shows each result as the
candidate rows show homework, from the same reading, and the search joins
nothing: each row carries its own press, with the note's revision and the
fingerprint of that one row, and `link_capture` holds the press to both inside
its transaction, reading the row again through the same reading, so homework
that changed in anything shown is put to the person again and homework that
left the record is said so; the refusal names the homework chosen as the
page's own reading finds it, gone or standing, so the sentence and the rows
agree, and homework chosen that left the record is said gone with the id the
press named kept beside the sentence. A link press is whole only with its
search words, its page, and a fingerprint of sixty-four hexadecimal digits as
the page writes it; anything else is refused as not whole, and words or a page
the search itself would refuse are refused before the store is asked, with
what was typed kept and the homework chosen standing beside a fresh press
whose context is valid. Each result's press names its homework in its
accessible name, by title, class, day, and id, since the same words repeat
down the list and two rows can share a title and a class. On the search page
and the details page the words follow who is reading, never the tree the
address is in: a parent may open her pages, and is told about her there,
while the presses stay the tree's. The link is a
`link` change with the choice of
homework found, naming the one row, and with what the press asked: the
revision its page showed and, for a move, the homework it left. A press sent
again is known as that press again by what it asked and by the row as shown,
never by the events around it, since an unlink followed by a fresh link leaves
the same events as a move; a link from before this was kept proves no press,
so a press sent again for it is a conflict, and a kept press the events do not
bear out makes the history unavailable, as does a move whose unlink and link
differ in who pressed, the tree, the moment, or the day, since a move is one
press. The note needs no details of its own
for the link, and the homework keeps every field, with a day the note gives as
one more claim. The search page reads the note and its line inside the same
reading as the results, so nothing on the page comes from another moment.
It reads in the order it is used: the way back to the note, any refusal, the
note's words and the homework it is linked to now with its due date, the
search, the results heading, what a press does beside the presses, and a
"How linking works" fold with the longer explanation. At most one thing on it
takes focus: a refusal, or the heading of a search that was asked for, which
says the words, the count, and the page. An address with search words, even
empty ones, or a page is such a search, and the page links land on that
heading; a first visit leaves focus where the browser puts it.
Creating a separate assignment and adding a new one stay on the
promotion form with the complete automatic-candidate basis, so no page of
results ever stands in for it.

A note joined to homework that was on record before it can be moved or
unlinked, from its page and from the details page, in both trees; a note that
made its own assignment, whose id is the one drawn from the note, offers
neither and the store refuses a press that asks. An unlink is an `unlink`
change: the note waits again with its details kept, its claims on that
homework are withdrawn, which keeps them as history with the moment, and
nothing else about the homework changes; the school's claims, another note's,
its reports, checks, and every field are as they were. The line of changes
holds an unlink to a note that was joined by a link, and the accepted press
stops at an unlink, so a note unlinked can be added or joined again as a new
press. A move is an unlink and a link in one commit, checked against the
homework the page showed as the note's own link, so a move that fails leaves
the note joined as it was and makes no duplicate. A refused unlink lands on the
details page, where the press lives, saying the homework it asked to leave
apart from the link that stands, named whole beside the unlink press it
offers instead, or apart from the note's being linked to nothing now; a
refused move says on the search page the homework it asked to leave and the
one it chose, apart from the link that stands and from any fresh press, whose
fields are the record's; a note that is gone or cannot be read takes the
refusal to the page that reads no store, with the homework the form named
kept. Who pressed
is settled first, before the form is read, as on the details page: the other
person's link or unlink is refused on the page that reads no store, with the
same bounded copy of the words, and the gate lets her sign-in reach the
family's link and unlink presses to be refused there.

A school paste that names homework made from a note asks before it saves.
Until a parent says whether the school's row is the same homework or different
homework with the same title, the text saves nothing, not that row and not the
rows beside it. Homework made from a note is known by its id, since a parent's
press marks the record a family entry and her ordinary reports on school
homework mark nothing. The answer is kept in `intake_decisions` with the
homework the card listed and a fingerprint of what it showed. The save compares
that fingerprint inside its own transaction, so homework added through another
connection between the review and the save, or the same question answered
there, leaves the text unsaved and asks again. An answer to another question of
the same name, such as another Missing line's, doesn't. Under one class and
title there can be
more than one assignment made from a note, and the question lists every one of
them. A paste that repeats text already saved lands where it was saved and asks
nothing.

A card can also point its row at homework already here under another name.
The page signs what it showed: the cards that offered the search, the results
each could choose from, and each choice with a fingerprint of that homework as
shown. The search and the choice change only the page. The save takes a choice
only as the page signed it, checks it against the card and that homework inside
its transaction, and keeps it in `intake_decisions` as a `renamed` answer for
the row's class and title, which later pastes of that name follow. A start on a
file from before `renamed` answers makes that table again once, every row and
its sequence kept, since SQLite can't change a table's check in place.

The five details are shown by one template macro wherever they are shown: on
the note's page, where a kind is shown whenever one is held, beside a form
from a page that is behind, as what a note was added with, and in each entry of
the history. A history entry shows every detail as it stood after the change
and marks only what that change set or removed, so the one who made a change
is never said to have supplied what it left alone.

A note in homework leaves the notes that wait and is listed with the others
that are in homework. Its page says so, leads to the assignment, and says when
the assignment is outside today's planning window. A change to such a note,
an edit or bringing it back, is answered with a sentence read from the change
itself: the note's changes are saved or it is back among the notes added to
homework, and the assignment is unchanged. Whether the assignment is in a plan
is nothing a note's page reads, so nothing is said of it. Whether the
assignment is outside today's planning window is said by the paragraph about
the assignment, and by the result of adding the note, which is the one result
about the assignment; a result about the note's words or its place among the
lists says nothing of the window. The assignment's details
show the notes it was added from or joined by, her words as they stand with
the day each was saved, as evidence beside the record: nothing of them is
copied into the assignment, and changing a note afterward changes nothing
there. Rows on her week and the family page say what a waiting note still
needs, a class and a title, a choice, or nothing more, from the one read of
the assignments those pages already make. Searching the record for homework
to join a note to, changing a link, and unlinking are not built.

## Asking for help

The design has her ask for help through the system as she asks for a lighter
evening: one press, and words only if she wants them. Unlike the signal, a
request is addressed to a person, so it has a state that a person moves.
`HelpRequestsStore`, `blossom/stores/help_requests.py`, keeps each request as
requested until a parent takes it up, accepted while the parent is on it, and
resolved once a parent closes it. Her page shows the request and each step in
plain words, and says a parent has not seen it until a parent has taken it up,
so nobody is said to be looking into something before they have said so. She
can take a request back while it is only requested; once a parent has taken
it up, it is theirs to close. The parent's page lists what is open, each with
its moves, and what was closed in the last two weeks. Both pages read the
same view: what a parent does with a request is shown to her in full, and
nothing is kept about a request that either of them cannot see.

A parent's words are updates on the request, in `parent_updates`, a JSON list
of `{id, body, written_at}` in the order they came, in the request's own row,
since her week reads help in one statement. There are three moves: I can help
takes a waiting request up, with any words as its first update; Add an update
appends words to a request taken up, which stays open; and Close request, from
either open state, appends any final words and then closes it. Each append is
one statement that holds only while the request is in the right state and the
form's id is not on it yet, so updates sent at once both stay, and a closed
request takes none. A move reads the clock only once it holds the writer, so
the updates' times follow the order they are kept in. The words are kept as
the family page's box keeps them, with one kind of line ending and the edges
trimmed, and the cap counts them that way, from the page or as JSON. Every
form carries a one-time id: the same form sent again with the same words
changes nothing, a close sent again succeeds, and a second I can help adds no
words, so a message is never added twice. New words it carries stay in that
request's Add an update box, with the reason at the top of the page; every
refusal keeps the words typed, and nothing reopens a closed request. The
latest update's words are kept in the `response` column too, so a build that
reads only that column shows the latest; nothing in this build shows that
column, and the JSON's reply is the latest update's words. At each start, a
reply that no update holds becomes the request's latest update, with no time,
and reads as Earlier reply: a reply kept from before updates, or words that
such a build saved after the last start. Each row is read as the pages read
it, so a request they can't read, or a reply no update could hold, is left as
it is, and one such row never stops the start. A reply that is the latest
update's words, with other line endings or spacing at the edges, adds nothing,
and the words taken in are kept as every update's are. Both pages show the latest
update with the day and time it was added, and fold the earlier ones under
Earlier updates. Her account cannot make any of these moves, and no update's
words reach a log.

A request is stamped by the real clock, like a signal, so retention runs even
when the household clock is pinned. A resolved request is kept for
`HELP_RETENTION_DAYS`, fourteen, long enough for a parent's updates to be
read, and goes with its updates; the cutoff is applied on every read as well
as in the hourly sweep; an open request is kept until someone resolves it,
since a question nobody has answered is not old news. The store keeps no
count of requests and looks for no pattern in them.

On her week, help is one section below the homework, `#help`: her form, then
the help updates, her open requests oldest first and those resolved less than
`HELP_RECENT_DAYS`, seven, ago, most recently resolved first, and then a fold
of those resolved earlier and still kept. Today links there and counts the
updates, with no words of any request and no claim that anyone has read them.
The page reads the requests in one statement, `retained`, which returns the
instant its cutoff used, and `help_groups` sorts them by that instant alone;
reading writes nothing. A form that asks lands on its own row with `?asked=`,
one sent again with `?asked_again=`; either is checked against that one read
and said beside the row it names, or at the top of Help when none is that
one, and it is a note and never a permission. The line is said to her alone:
a parent signed in who opens such an address reads Help as it stands. A
refused take-back is said in Help, worded by where the request stands, and
takes the focus. `take_back`
reads with the retention cutoff, so a request resolved past retention before
the sweep is missing. When the requests can't be read, the rest of the week
still shows, Help says so and keeps her form, and nothing more about them is
read. A single request whose row can't be read, text that isn't UTF-8
included, is set apart instead: every list shows the rest and says how many
can't be read, with nothing the row holds, and a move or take-back on it is
refused and leaves the row as it is.

Each form that asks carries an id the page made for it. The request is kept
under that id in one transaction with the id's own record, the look for the
note, and the note's use. The same form sent again, with the same words about
the same note, answers with the request it made as it stands; other words, or
an id whose request was taken back or has gone, ask nothing again.
`help_request_ids` keeps each id for good and nothing else of the request, and
a file from before gains the ids of the requests still in it. Asking and taking
back are hers: a parent signed in is refused on her page and in JSON, and reads
her requests there with a link to Family review.

**Not built:** a request reaches the parent's page and nowhere else. The
design's notification to a parent, and her seeing that it went, are not
built.

## Configuration, time, and lifecycle

Every filesystem path is resolved through `blossom/settings.py`, with relative
values resolved against the repository root so they mean one fixed location
regardless of the working directory. Packaged assets are not configurable.

## Instants are UTC, dates are hers

Time is read through the `Clock` protocol in `blossom/clock.py`. `SystemClock`
is the only implementation that touches the operating system; `BLOSSOM_TODAY`
pins it, which is what makes the fixture-dated demo reproducible and the
weekly-window tests honest.

Two kinds of time are kept apart. An instant is an aware UTC datetime, which
is the only form that means the same thing everywhere, and every stored one is
typed `AwareDatetime` so a naive value fails validation rather than being
guessed at later. A date is the household's local date, because "due this
week" is a question about the days she lives in. Taking the date off a UTC
instant is wrong for most of an American evening: at 20:30 on a Wednesday in
`America/New_York` the UTC date is already Thursday, so a week window computed
that way runs a day ahead of her.

`BLOSSOM_TIMEZONE` is therefore required, an IANA key with no default. No
value is right for every family, and a wrong one moves the school week without
saying so, so the application refuses to start instead of guessing. The key is
resolved once at startup, where an unknown one is reported by name. `tzdata`
is a dependency because Windows ships no time zone database, and without it
every key fails.

`ProjectStateStore` takes its clock as a required argument for the same
reason: a store cannot invent a household's zone.

Her page frames the school week, Monday to Sunday, the way the school's own
page does, and moves to the weeks either side. The planner reads a different
window, the evening it plans and the six days after, because a plan made on a
Sunday has to see the week ahead; her page says through which day a plan
looks. Both go through `read_week`, so they never differ about whether an
item is in a window, only about where the window starts. Every week her page
shows names today's planning window by its days, from `planning_window` in
`blossom/noticing.py`: under Today's controls on this week, and under the link
back to this week on another, which has no Today panel. Beside the plan
button the same line first says what a plan is made from: unfinished homework
due in the next 7 days, homework without a due date, and earlier work she chose
for today. The last day carries its year, and the first its own when the
window reaches into a new year. A Not
yet and a note added to homework say whether the work can be in today's plan
by the planner's own rule, so undated work is in and a source's date inside
the window counts. A Not yet outside it says where every date given puts it,
from `PlanningWindow.outside`: due before today; due after the window's last
day; or dates on both sides, which names the disagreement and chooses no date.
Work due before today that is under Earlier homework to check gets an "Include
in today's plan" button on its card, and its Details link to that list. Once
she chooses it, the line says so. Choosing it lets a plan consider it, but
doesn't promise it a block. When a claim cannot be read as a date, it could put
the work anywhere, so the line names the window's days instead. Work with a
date claim that can't be read isn't listed as earlier work, for the same reason.

Work she has not reported done that every date puts before today is listed
under Earlier homework to check on every week shown, each with "Include in
today's plan" and her update, "Not yet" or "No update yet": no Done report is no
word that the work is unfinished. Up to ten due in the fourteen days before
today show, newest first, with anything chosen for today or yesterday; the
rest wait in a fold, "More earlier homework (N)", which only shows them. A choice is hers, for the household's day, kept in
`catch_up_choices` and nothing else; the next day starts with none and marks
yesterday's. `planning_week` adds the work she chose to the window as catch-up
work, so the run, the plan's fingerprint, and the pages read the same input.
Taking work out of today's choices leaves a saved plan as it is, so the list
says where today's plan still has it until she plans again.
The planner is told it was due before today, and the checks let it be planned
tonight or put off with its date kept. Work the record or a source dates before
the evening while another date is still to come is held to that next date and
flagged, and the planner is told both dates.

**Not built:** a calendar policy. Nothing yet knows about no-school days,
bedtimes, or a term calendar. Durations that cross a daylight-saving night
need to be computed in UTC when that arrives; both transitions fall inside the
school year and are covered by tests today only at the level of the date.

Stores are opened once by the application lifespan in
`blossom/dependencies.py` and injected into routes with `Depends`. The SQLite
connection is shared across FastAPI's worker threads, so it is opened with
`check_same_thread=False` and every statement is serialized behind a lock.

`BLOSSOM_DATABASE_PATH` holds the assignments, every channel's claim about
their dates, and the drafts table, so the record and the parent's queue
survive a restart. A fixture, when one is named, is read whole and written
only into a blank file, in one transaction with the file's own tables, so a
start cut short leaves nothing the next start would take for the record; a
file with anything in it is the household's record, whatever it holds, and
is left alone.

## Saved graph state

A graph's state, including a pause at the approval gate and the draft it holds,
is saved by the asynchronous SQLite saver, opened by the lifespan from
`blossom/stores/checkpoints.py` on the file named by `BLOSSOM_CHECKPOINT_PATH`.
That file is separate from project state so the two writers never contend and
clearing a thread touches nothing else. Startup refuses a path on a network
share or inside a synced folder, through the one guard in
`blossom/stores/paths.py` that every state file passes; deleted rows are
overwritten.

The framework calls each saved snapshot a checkpoint, and its classes and the
setting above carry that word. This document says saved graph state, because
the parent's view at `/parent/checkpoint` is a different thing.

Deserialization is strict. Saved state records every value with the module and
class that produced it and reconstructs the class by import, so the serializer
is constructed with an allowlist of the types a graph may carry
(`STATE_TYPES`), which adds to the framework's own safe set. A class outside
both comes back as plain data, never as an object.

Saved state outlives the code that wrote it, and the framework versions only
its own storage format. `blossom/agent/runs.py` therefore stamps
`GRAPH_VERSION` into every run's metadata and refuses to resume a thread
written under another version. Four rules keep the version steady across
changes: graph state grows only by optional keys or keys with a reducer; a
value carried in state gains fields only with defaults and is never renamed
or moved between modules; the names and order of nodes ahead of a gate are
part of the contract; and every node performs at most one side effect,
written so that running it twice has the same result as once. Any change that
breaks a rule bumps the version, and paused threads are then drained, with
whatever they held re-queued, rather than resumed. A check added to tier one
breaks none of them: the state gains no key and `PlanVerification` no field,
a run paused at the gate is past `verify` and nothing after the gate reads
its verification again, and a run's record keeps the words it was written
with, so a plan that passed seven checks still says so. The version stayed
put when the evening check arrived.

Every run also carries an explicit recursion limit, because the framework's
default is ten thousand and seven supersteps, itself read from the
environment. Durability is `sync`, so the state is on
disk before the next step starts rather than while it runs; the framework takes
that as an argument beside the configuration and defaults to `async` when it is
omitted, so a scan refuses a run that builds a configuration from
`blossom/agent/runs.py` and then leaves it out. Only scalar values in the run's
configuration are saved as metadata, in plaintext; nothing about the student
goes there.

Saved state is the loop's short-term memory, and the design keeps it only
while the loop runs. `blossom/agent/retention.py` holds the rule. A run that
stops before the gate has its thread cleared by the route as soon as it
returns, since its record is already in the drafts file; a run paused at the
gate keeps its thread until a decision is recorded, and the route clears it
then. A draft nobody decides within `PAUSED_RETENTION_DAYS` of its evening is
closed as expired, and a draft a later plan for the same evening is published
over is closed as superseded, so at most one draft waits per evening and the
plan on her page is the one a review can land on; those are the two decision
values the system records itself, and a thread is cleared with each.

A draft is saved when it is composed and published when its run settles, and
the two are different acts. The save is the record: it is written only while
the run is running and within its deadline, a run past its deadline is
recorded `timed_out` with its steps instead, and a node replayed after a crash
saves its text again and changes nothing else. Publication is `settle_run` alone, called once
by the route that admitted the run, under the decision lock, after any review
a waiting draft's thread holds that the table never got is recorded, so a
review that reached the thread is never superseded away with it. In one
transaction it puts the draft on the pages, takes the next place in the
published order, closes any published draft still waiting for the evening as
superseded by it, and records the run `published`; the route then clears the
closed drafts' threads, since no review can reach them. So nothing either page
shows is a draft whose run might still fail, a review in progress lands or is
refused before its thread goes, and which plan is current follows the order
runs settled in. A run that ends without a plan is ended by `end_run`, which
deletes its unpublished, undecided draft in the same transaction that records
the ending, and the run is kept with its steps and the step it ended on. It
displaced nothing, so the pages are what they were before the run, and the run
itself is listed among those that ended without a plan.

Every call on the drafts store holds it through one session that waits at most
`STORE_WAIT_SECONDS`, five seconds, unless its caller gives it less: the
store's lock is taken with that timeout, and the file's busy timeout is set to
what is left before `BEGIN` and again before `COMMIT`, so the lock, the writer,
and the commit share one cap and no call inherits another's. Two errors say
that nothing was begun, both raised before any transaction starts: `StoreBusy`,
when another caller held the store for the whole wait, and `WriterBusy`, when
another connection held the file's writer. A busy wait overruns its cap on
Windows, because SQLite's busy handler counts its nominal sleeps and Windows
rounds each sleep up to its 15.6 ms tick: a 300 ms cap gave up after about
0.83 s, and a 2,000 ms cap after about 3.25 s. The route's own wait, `bounded`,
which runs the call on a worker thread, still ends on time, so every answer
comes by the deadline plus one second, and nothing publishes late, because the
deadline is checked inside the transaction once the writer is held. Two weaker
results follow. Under writer contention near the deadline, a settle's outcome
can be unconfirmed rather than timed out. And an admission the route gave up
on, answered as couldn't start, can still insert its row, which then ends at
its own deadline; until then a press gets the 409, which says truthfully that
a plan for that row's evening is being made and how many seconds to wait.

Opening a drafts file restores two invariants whatever version wrote it: every
published draft has its place in the published order, and one draft waits per
evening, the rest closed as superseded by the evening's latest, so a file from
before these rules, or one a dying process left half opened, is brought into
line and the startup sweep clears the threads of what was closed. The same
open settles the run record, at every open and to the same result the second
time: a run without a status becomes `published` when its draft is published
and `ended` otherwise, `interrupted` when it stopped with a draft it never
published; an unpublished draft nobody decided about is deleted unless its run
is running or published, since a missing mark never makes a draft publishable;
and a `withheld_drafts` table left in the file is dropped. Published drafts,
decisions, and steps are untouched, and a run whose status disagrees with
whether its draft is published is logged by its thread at every open and kept
as it is, its draft included.

At startup, before anything is served, every run the record still holds as
`running` belongs to a process that stopped, and its deadline was read on that
process's clock, so `end_interrupted_runs` ends each one `interrupted` and
deletes its draft. A failure there stops the start, as a failed sweep does,
since such a row would refuse every press until long after its evening. Then a
sweep applies the rules to whatever the last process left behind, and the same
sweep runs every hour the process is up, under the decision lock, so a draft
expires once its two weeks are up rather than at the next restart. The sweep
never publishes a draft and never deletes a published or decided one. It
records any review a waiting draft's thread holds that the table never got,
ends runs past their deadline as `timed_out`, deleting each one's unpublished,
undecided draft as any ending does, closes the drafts that waited past
`PAUSED_RETENTION_DAYS` as expired, and clears every thread that neither a
waiting draft nor a running run refers to, which covers finished runs whose
thread was never removed and runs a stopped process left behind. The threads
are listed before the running runs are read, so a run admitted in between is
either missed by the listing or kept by the read. The running runs are read
before the waiting drafts, so a plan that settles between the two reads is kept
by one of them. A published plan stays published, and on her page for its
evening, even when its thread is gone. A published waiting draft
whose thread is missing, or was written by another graph version, is kept
until a newer plan supersedes it or it expires, and a decision on it answers
409 with the sentence the family page shows in place of its buttons. A review
that reaches a thread and then fails to land in the table leaves the thread
past the gate with the decision it holds; the next
review of that draft, the next run for its evening, or the next sweep finishes
the record with that decision rather than taking a new one, whatever the
request or the evening's signal says by then, and a request that disagrees is
told what stood. The same holds when the save of the checkpoint after the gate
fails: the gate's task has saved the decision, its reason and the draft as
pending writes of the checkpoint it paused on, and they are read as the review
the thread holds only when that one task's writes are just what a finished gate
leaves: one approved or rejected decision, one reason, text or none, the draft
the checkpoint carries, changed only in the status that decision gives it, and
its one step onward to `record_decision`. A press finishes such a review only from the
checkpoint its own read of the thread describes, and sends the decision and
reason it read to the table itself, as the sweep does, without resuming the
thread, so what is recorded is what was read. A draft whose
thread holds a review is never expired away. Pending writes that are anything
less, anything more or anything else are no review. Where such evidence
reaches the press's check of the thread, the press is refused there, with the
same 409 as for a plan whose thread is missing. A decision, a reason or a
draft saved twice does not reach it: the framework refuses to assemble the
thread's state at the press's first read of it, before that check, and the
press fails with the framework's error, not with a refusal. Either way
nothing is recorded, and the row and the thread stay as they were.
Tidying a thread after a
run or a review has its outcome is never what a caller hears about: a thread
that cannot be cleared is left to the sweep. The saver's only pruning
primitive deletes a thread whole, and that is the only granularity the rule
needs.

**Not built:** the student's ability to see and delete what a thread holds.

## Stack

The design notes specify LangChain for generation and judging, LangGraph for
control flow and saved state, and MCP for external tools. LangChain and
LangGraph are present, and so far they build the framework's tool objects,
run the tool backstop, pause a graph at the approval gate, construct the model
client in one seam, `blossom/anthropic_client.py`, with the endpoint fixed in
code so that no environment variable decides where a prompt is sent, keep a
graph's saved state in a SQLite file of its own, run the plan graph, whose two
model calls each return one typed value, and give the local tracer its base
class. The routes in
`blossom/routes/runs.py` drive the graph from her page and the parent's, and
`blossom/routes/parent.py` resumes it with the review; her week page and the
placeholder checkpoint and verifier routes are plain handlers with no graph
behind them. MCP is absent. When it arrives, tools it
loads will be foreign to the backstop until each has a registry entry of its
own in `blossom/tools.py`, which is the intended path; how a tool that reads
rather than drafts fits a registry whose callables return only drafts is an
open design question.

Adding any other dependency fails a test until someone edits `ALLOWED_IMPORTS`
with a justification, so the stack cannot grow by accident.
