# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Gerardo Bodegas Martinez
"""Reading a screenshot review's posts against what their page signed.

The review form carries its answers, its boxes of corrections and ticked groups, and signs its
hidden fields, among them every question and box it offered with the values it offered. A kept
instruction is offered by its row, which its words are read back from, and new words by the words
themselves against their digest in the signed list. A box is a correction exactly when it differs
from its value with no correction, so a page posted untouched corrects nothing and an earlier
correction left in its box is posted again. An offer, or a row found under another name, is a whole
change of its own: a form whose every field is signed. A post that doesn't match what its page
signed is refused whole, so nothing of it is kept.
"""

import dataclasses
import json
import re
from collections.abc import Collection, Iterable, Mapping, Sequence
from typing import Final, NamedTuple

from blossom.screenshot_page import (
    BASIS,
    CHOSEN_SHOWN,
    CORRECT_PRESS,
    EMPTY,
    INSTRUCTIONS_ASKED,
    OPEN_MARK,
    READY_SHOWN,
    SELECTION_SHOWN,
    SHOWN,
    TICKED_SHOWN,
    UNRESOLVED,
    PostRefused,
    answer_field,
    aside_of,
    asks_read,
    carried_digest,
    onward_of,
    page_check,
    same_signature,
    shown_digest,
    signed_option,
)
from blossom.screenshot_review import (
    CLEARED_SHOWN,
    OLD_DATES,
    PIECE_DATES,
    ROW_FIELDS,
    UNJOINED,
    Corrections,
    Piece,
    answer_names,
    date_target,
    dates_key,
    dest_kind,
    field_most,
    instruction_index,
    joined_of,
    offered_digest,
    typed_day,
    usable_correction,
    value_json,
    value_of,
    wordless_card,
    wordless_field,
)
from blossom.screenshot_save import (
    ReviewState,
    box_texts,
    canonical,
    confirm_fields,
    confirm_of,
    correctable,
    correction_digest,
    correction_text,
    fold_reads,
    own_wordless,
    piece_digest,
    read_digest,
    words_kept_as_read,
)
from blossom.stores.import_drafts import AnswerToKeep

LATER: Final = "later"
"""Save review for later's press value, which a screenshot's Replace or Enter it by hand is read
as (``ReviewPost.onward``)."""
PRESSES: Final = frozenset({"keep", "save", LATER, "review"})
"""The review form's presses by value, besides each card's Correct what was read
(``CORRECT_PRESS`` and the card's piece name) and each screenshot's Replace and Enter it by hand
(``ONWARD_PRESSES`` and the image id)."""
ANSWER_KINDS: Final = frozenset(
    {
        "destination",
        "split",
        "due",
        "assigned",
        "kind",
        "instructions",
        "name",
        "confirm",
        "due_read",
        "joined",
    }
)
SIGNED: Final = ("version", "progress_revision", "acceptance", "asked", "defaults", "identity")
"""The review form's signed fields, besides each group's ``digest:{unit}``, in its order."""


@dataclasses.dataclass(frozen=True)
class ReviewPost:
    """A review post as read: which press, the page's version, its acceptance id and saved
    progress revision, the answers to keep, the typed corrections, and the groups ticked with
    the digests and defaults the page showed."""

    press: str
    version: int
    acceptance: str
    progress_revision: int
    answers: tuple[AnswerToKeep, ...]
    corrections: dict[str, dict[str, str | None]]
    units: tuple[str, ...]
    digests: dict[str, tuple[str, ...]]
    defaults: dict[str, str]
    withdrawn: tuple[tuple[str, str], ...] = ()
    """Each confirmation, instruction choice or "These are her homework" the page asked for and
    the press left blank, by kind and subject: a box left unticked takes back the answer it
    held. A joined note's tick the press's own typed class takes back is among them
    (``typing_asks_again``)."""
    taken_back: frozenset[tuple[str, str]] = frozenset()
    """The due-date answers the review held or this press sent that don't stand under it, by kind
    and subject: its page shows none of them."""
    dates_moved: frozenset[tuple[str, str]] = frozenset()
    """Those of them this press sent: a page that asks one again says that the available dates
    changed, unless it is in ``dates_unasked``, and a Save holds its cards."""
    dates_unasked: frozenset[tuple[str, str]] = frozenset()
    """Those of ``dates_moved`` whose question isn't asked under this press, as where it sent one
    of its cards elsewhere: a page that still draws one chooses nothing and says nothing of the
    dates."""
    ticked: bool = True
    """Whether the press posted the page's ticks; an offer or a found row posts none."""
    too_long: tuple[tuple[str, str], ...] = ()
    """Each correction, by key and field, longer than its field takes: the press is refused
    whole, and the correction goes back in its box as typed."""
    needed: tuple[tuple[str, str], ...] = ()
    """Each class, title or settled due date, by key and field, whose box was cleared: the press
    is refused whole, and the box goes back empty."""
    both: tuple[str, ...] = ()
    """Each piece's dates key whose assigned date was typed beside "No assigned date was
    given": the press is refused whole, and both go back as posted."""
    conflicted: Mapping[str, tuple[str, ...]] = dataclasses.field(default_factory=dict)
    """Each instruction question ticked beside "None of these apply", by its field, with its
    values as posted: the press is refused whole, and they go back as posted."""
    choices: Mapping[str, tuple[str, ...]] = dataclasses.field(default_factory=dict)
    """Each signed question's posted values, a checkbox left unticked among them as no values, for
    the page to show them as they were sent. A radio left empty isn't a choice, and isn't here."""
    among: Mapping[str, frozenset[str]] = dataclasses.field(default_factory=dict)
    """Each due-date question this post answers, by its field, with the answers its page signed
    for it: the answer was chosen among those, and a page shows it chosen only while its
    question offers exactly those."""
    unresolved: tuple[str, ...] = ()
    """Each instruction question, by its field, whose posted choice names a kept row that isn't on
    the record: the press is refused whole, as a conflict is, and its typing and the choices that
    can show go back."""
    dropped: tuple[tuple[str, str, str], ...] = ()
    """What "No assigned date was given" set aside or was refused beside, with words carried by a
    date box: anything sent in that box and those words, by key, field and the text as sent."""
    held: Mapping[tuple[str, str], str] | None = None
    """The answers the review held, by kind and subject, at the press's latest read of it before
    its write; None where it made none."""
    sent_twice: tuple[str, ...] = ()
    """Each joined note's tick, by its field, posted more than once with different values: the
    press is refused whole, and the tick goes back as the actual choice, neither side chosen,
    whichever value came first."""
    unanswered: tuple[str, ...] = ()
    """Each joined note's tick, by its field, its page marked as sent twice (``UNRESOLVED``) and
    this press left unanswered: the press is refused whole, and it goes back as it was."""
    open_choices: Mapping[str, tuple[str, ...]] = dataclasses.field(default_factory=dict)
    """Each tick in ``sent_twice`` or ``unanswered``, with the values sent, for the page to
    offer and mark it until it is answered."""
    twice: Mapping[str, tuple[str, ...]] = dataclasses.field(default_factory=dict)
    """Each box, or answer of one value, posted more than once with different values, by its
    field, with each value once in the order sent: the press is refused whole, neither value is
    taken, and the page names both at that field."""
    left_open: Mapping[str, tuple[str, ...]] = dataclasses.field(default_factory=dict)
    """Each box, or answer of one value, by its field, its page marked as sent twice
    (``UNRESOLVED``) and this press left unanswered, with the values the mark holds: a box left
    empty with its explicit choice unchosen, or typed beside that choice, and an answer left
    unchosen. The press is refused whole, the box isn't taken, and the page names it again."""
    opened: tuple[str, ...] = ()
    """The cards, by piece name, whose boxes the page showed open (``OPEN_MARK``), and the card
    a Correct what was read press opens."""
    carried: Mapping[tuple[str, str], str] = dataclasses.field(default_factory=dict)
    """Each date Blossom couldn't read carried back beside its box, by key and field, as sent,
    where its page didn't sign those words as shown: a family answer the page carries hidden,
    checked by a Save against the saved progress before any store."""
    unshown: Mapping[tuple[str, str], str | None] = dataclasses.field(default_factory=dict)
    """Each correction, by key and field, as posted, where its page didn't sign it as shown on
    the card: checked by a Save before any store, on any group, words the saved progress keeps
    included, apart from words Blossom couldn't read as a date, which keep their own check."""
    shown_signed: Mapping[str, tuple[str, ...]] = dataclasses.field(default_factory=dict)
    """Each correction its page signed as shown on the card, by its box's subject, with the digests
    signed: a page that signs this post's digests in place of its own signs these as they stand,
    so words a review showed stay reviewed until a page signs its own, a class only while its box
    holds it."""
    basis_signed: Mapping[str, tuple[str, ...]] = dataclasses.field(default_factory=dict)
    """Each correction its page signed as the basis of the choices it carries and not as shown
    (``BASIS``: the words a plain load drew), by its box's subject, with the digests signed: a
    page carrying this post's signatures carries these too, by the same rule."""
    unbased: frozenset[tuple[str, str]] = frozenset()
    """Each correction, by key and field, whose words its page signed neither as shown nor as the
    basis of its choices: words changed since the page's choices were made."""
    unchosen: frozenset[str] = frozenset()
    """The cards, by piece name, whose destination its page asked with nothing chosen and no page
    default, left unchosen by this press: the page it returns chooses nothing for them."""
    retaken: frozenset[str] = frozenset()
    """The cards, by piece name, whose destination this press's own typing left offered only
    through the card as read, or recorded for the class a teacher's note was read under and not
    for the class typed: taken back from its answers, and asked again."""
    chosen_here: frozenset[str] = frozenset()
    """The cards, by piece name, whose posted destination differs from the one its page signed as
    shown chosen, a card its page showed with none chosen included: the family's choice on this
    press, never an answer restored or a default carried forward."""
    left_off: frozenset[str] = frozenset()
    """The cards, by piece name, of each group its page signed as shown ticked and this press did
    not tick: the family's untick, which a destination chosen on the same press never overrides."""
    ready_shown: Mapping[str, str] = dataclasses.field(default_factory=dict)
    """Each group its page signed as ready for Save, by name, with whether a question was open on
    it (``READY_WHOLE`` or ``READY_ASKING``)."""
    shown_chosen: Mapping[str, str] = dataclasses.field(default_factory=dict)
    """The destination its page signed as shown chosen, by piece name."""
    held_back: frozenset[str] = frozenset()
    """The cards, by piece name, of each group this Save selected and did not write, and each card
    a destination was chosen for on this Save: nothing is written or stored for them, and the page
    it returns shows them for Review changes."""
    held_asking: frozenset[str] = frozenset()
    """The cards in ``held_back`` of each group its page showed ready with a question open and
    this Save left unanswered: the question is all that stops it, so the page it returns keeps
    the group ready for the answer and one Save."""
    selection_shown: str | None = None
    """The signed selection a form that posts no ticks carried from its page (an offer or a found
    row, ``SELECTION_SHOWN``); None where its form carried none."""
    load_ticks: frozenset[str] | None = None
    """The rows a plain load of the review ticks before this press stores anything, worked out from
    the read its post was checked against; None for a post read without one."""
    selection: frozenset[str] | None = None
    """The rows an offer or a found row gives saved progress: the selection its page showed and
    the rows of the cards it chose; for a Save that left rows open, the rows it selected. None for
    any other press that posts its ticks, and for a form that carried no selection."""
    onward: tuple[str, str] | None = None
    """For a screenshot's Replace or Enter it by hand, its kind (``REPLACE_PRESS`` or
    ``BY_HAND_PRESS``) and the image id it names: the press is read as Save review for later,
    and where that keeps everything as sent, it goes on to the replace step or to hand entry.
    None for every other press."""

    @property
    def refused(self) -> bool:
        """Whether the press is refused whole for what it posted: a box it can't take as posted, a
        choice beside "None of these apply", a kept row that isn't on the record, a joined note's
        tick posted twice with different values or marked so and left unanswered, or a box or
        answer of one value posted twice with different values or marked so and left
        unanswered."""
        return bool(
            self.too_long
            or self.needed
            or self.both
            or self.conflicted
            or self.unresolved
            or self.sent_twice
            or self.unanswered
            or self.twice
            or self.left_open
        )

    @property
    def carries_its_page(self) -> bool:
        """Whether this press, whichever it is, Save included, is refused whole before any store
        (``refused``), so its page's signatures and digests travel on as signed, a class only
        while its box holds it: no word typed on it is signed as shown, no destination is taken
        back, and a Save from the page it returns with that typing is refused as not reviewed.
        What was chosen and reviewed stands, and the next accepted press decides on the words it
        finds."""
        return self.refused


WITHDRAWABLE: Final = (
    "answer:confirm:",
    "answer:instructions:",
    "answer:name:missing",
    "answer:joined:",
)
"""The answer fields, by prefix, a press takes back when it posts none of their boxes: each is
a set of checkboxes, so a box left unticked sends nothing. A joined note's tick is one."""
DESTINATION_FIELD: Final = "answer:destination:"
"""What starts the name of a card's destination field."""
JOINED_PREFIX: Final = "answer:joined:"
"""A joined note's tick's field, by prefix."""
SEVERAL_PREFIXES: Final = ("answer:instructions:", JOINED_PREFIX)
"""The answer fields, by prefix, that aren't read as one value: an instruction question holds
several, and a joined note's tick is read on its own (``sent_twice``)."""


def _one_value(name: str) -> bool:
    """Whether a posted field is a box, or an answer that holds one value."""
    return name.startswith(BOX_PREFIXES) or (
        name.startswith("answer:") and not name.startswith(SEVERAL_PREFIXES)
    )


# ------------------------------------------------------------------ the review form's own fields

ANSWER: Final = "answer"
"""A family answer: a control the family sets, or such an answer the page carries hidden."""
PAGE: Final = "page"
"""A page field: a signed field, or a mark the page writes beside a box or an answer."""
PRESS: Final = "press"
"""A press: the name of a submit button."""
VISIBLE: Final = "visible"
HIDDEN: Final = "hidden"
ONE: Final = "one"
"""A field that carries one value: sent twice, it is one value or two."""
SEVERAL: Final = "several"
"""A field that carries several values, each once: the group ticks, and an instruction question's
choices."""

_TEXT: Final = r'"(?:[^"\\\x00-\x1f]|\\["\\/bfnrt]|\\u[0-9a-fA-F]{4})*"'
"""One JSON string as ``json.dumps`` writes it."""
_PLACE: Final = "(?:0|[1-9][0-9]{0,3})"
BOX_SUBJECT: Final = (
    rf'\[{_TEXT},"(?:course|title|due|assigned|instruction:{_PLACE}'
    rf'|instruction:[0-9a-f]{{64}}:{_PLACE})"\]'
)
"""A box's subject: its row key or its piece's dates key, and its field, as one JSON list."""
_ROW: Final = "[0-9a-f]{64}"
"""A row's key: the SHA-256 of the row in lowercase hex."""
_PIECE: Final = rf"{_ROW}(?:\|(?:[0-9]{{4}}-[0-9]{{2}}-[0-9]{{2}}|due|note-[0-9a-f]{{16}}))?"
"""A piece's name: its row's key, alone or with an assigned day, ``due`` for the undated cards
of a row split by day, or ``note-`` and a joined note's tag."""
_UNIT: Final = rf"{_PIECE}(?:\+{_PIECE})*"
"""A group's unit: its piece names joined by "+"."""
_DESTINATION: Final = (
    rf'\[\[(?:"id",{_TEXT}|"new","(?:0|[1-9][0-9]{{0,5}})")\],\["{_PIECE}"(?:,"{_PIECE}")*\]\]'
)
"""A destination's question subject as ``subject_for`` writes it: an assignment by its id or a
new slot by its number, then its piece names."""
_NAME: Final = "missing|[0-9a-f]{64}"
"""The student-name question's subject: ``missing``, or the keyed form of a student line."""
_PAIR: Final = rf"\[{_TEXT},{_TEXT}\]"
_TEXTS: Final = rf"\[(?:{_TEXT}(?:,{_TEXT})*)?\]"
ONE_ANSWER: Final = (
    rf"answer:(?:(?:destination|due_read):{_PIECE}|split:{_ROW}|kind:(?:{_ROW}|{_DESTINATION})"
    rf"|(?:due|assigned):{_DESTINATION}|name:(?:{_NAME})|(?:confirm|joined):{_PAIR})"
)
"""The grammar of an answer of one value: the kind, then its subject as the page writes it."""
INSTRUCTIONS_ANSWER: Final = rf"answer:instructions:\[{_TEXTS},{_TEXTS},(?:0|[1-9][0-9]{{0,11}})\]"
"""The grammar of an instruction question: its destination, its pieces and the revision shown."""


@dataclasses.dataclass(frozen=True)
class ReviewField:
    """One family of the fields the screenshot review's own form posts (``read_review``): the
    exact grammar of its names, how the page renders it (``visible``, ``hidden``, or ``press`` for
    a submit button), its class (``answer``, ``page`` or ``press``) and its shape (``one`` or
    ``several`` values). The forms beside it, an offer and a row found under another name
    (``read_change``), Leave, Find under another name, Remove, Finish without the rest, Discard
    the review, Not hers and Set aside, are outside it."""

    grammar: str
    rendering: str
    role: str
    shape: str = ONE


REVIEW_FIELDS: Final = (
    ReviewField("version|progress_revision|acceptance|asked|defaults|identity", HIDDEN, PAGE),
    ReviewField(rf"digest:{_UNIT}", HIDDEN, PAGE),
    ReviewField("check", HIDDEN, PAGE),
    ReviewField(rf"read:{BOX_SUBJECT}", HIDDEN, PAGE),
    ReviewField(rf"unresolved:(?:correct:{BOX_SUBJECT}|{ONE_ANSWER})", HIDDEN, PAGE),
    ReviewField(rf"{OPEN_MARK}{_PIECE}", HIDDEN, PAGE),
    ReviewField(rf"correct:{BOX_SUBJECT}", VISIBLE, ANSWER),
    ReviewField(rf"(?:correct|none):{BOX_SUBJECT}", HIDDEN, ANSWER),
    ReviewField(rf"refused:{BOX_SUBJECT}", HIDDEN, ANSWER),
    ReviewField(rf"(?:none|empty):{BOX_SUBJECT}", VISIBLE, ANSWER),
    ReviewField(ONE_ANSWER, VISIBLE, ANSWER),
    ReviewField(INSTRUCTIONS_ANSWER, VISIBLE, ANSWER, SEVERAL),
    ReviewField("unit", VISIBLE, ANSWER, SEVERAL),
    ReviewField("press", PRESS, PRESS),
)
"""Every field of the screenshot review's own form, each family once per rendering: the signed
fields, each group's digest and the signature; the mark beside each box of the value it shows,
the mark of a box or an answer sent twice, and the mark of a card shown with its boxes open; the
boxes, a closed card's reviewed values and its "No assigned date was given" (answers the page
carries hidden), a date Blossom couldn't read carried beside its box (one more), "No assigned
date was given" and a box's explicit empty choice; each answer of one value, an instruction
question's several, the group ticks; and the press."""


def review_field(name: str, rendering: str) -> ReviewField | None:
    """The entry of ``REVIEW_FIELDS`` whose grammar matches the whole of ``name`` as rendered so,
    or ``None``: no prefix of a name matches."""
    return next(
        (
            entry
            for entry in REVIEW_FIELDS
            if entry.rendering == rendering and re.fullmatch(entry.grammar, name)
        ),
        None,
    )


def field_role(name: str, offered: Mapping[str, Collection[str]]) -> str | None:
    """A posted field's class, taken from what its page signed: the signed fields and the marks
    beside a box or an answer the signed list holds are page fields; a box, an answer or a box's
    explicit choice the signed list holds, a date carried beside a box it holds, and a group tick
    (checked against the signed digests) are family answers; the press is a press. A name its page
    didn't sign, or carries beside nothing it signed, has none (``None``): its name alone never
    gives it one."""
    if name in SIGNED or name == "check" or name.startswith("digest:"):
        return PAGE
    if name == "press":
        return PRESS
    if name == "unit":
        return ANSWER
    if name.startswith(OPEN_MARK):
        return PAGE if _shown_card(name.removeprefix(OPEN_MARK), offered) else None
    if name.startswith(("read:", "refused:")):
        if "correct:" + name.split(":", 1)[1] not in offered:
            return None
        return PAGE if name.startswith("read:") else ANSWER
    if name.startswith(UNRESOLVED):
        return PAGE if name.removeprefix(UNRESOLVED) in offered else None
    return ANSWER if name in offered else None


def _shown_card(piece: str, offered: Mapping[str, Collection[str]]) -> bool:
    """Whether the page showed this card: its destination question is among those it signed."""
    return answer_field("destination", piece) in offered


def _a_press(value: str, offered: Mapping[str, Collection[str]]) -> bool:
    """Whether a press's value is one of the review form's: a press of ``PRESSES``, a
    screenshot's Replace or Enter it by hand by an id of the store's shape (``onward_of``; the
    route checks the review holds it), a "Couldn't read" item's Set aside by a key of the
    store's shape (``aside_of``; the route checks the review shows that item), or Correct what
    was read on a card the page showed."""
    if value in PRESSES or onward_of(value) is not None or aside_of(value) is not None:
        return True
    return value.startswith(CORRECT_PRESS) and _shown_card(
        value.removeprefix(CORRECT_PRESS), offered
    )


def _row_of(state: ReviewState, kind: str, subject: str) -> str | None:
    """The row key an answer's corrections belong to."""
    if kind == "name":
        return None
    if kind in ("split", "kind") and not subject.startswith("["):
        return subject
    if kind == "confirm":
        return str(json.loads(subject)[0]).split("|")[0]
    names = answer_names(kind, subject)
    piece = state.by_name.get(names[0]) if names else None
    return None if piece is None else piece.key


def _names_of(state: ReviewState, kind: str, subject: str) -> tuple[str, ...]:
    """The piece names an answer is about, so one for pieces another save took is dropped."""
    if kind == "confirm":
        owner = str(json.loads(subject)[0])
        return tuple(p.name for p in state.pieces if owner in (p.key, p.name))
    if kind == "split" or (kind == "kind" and not subject.startswith("[")):
        return tuple(p.name for p in state.pieces if p.key == subject)
    return tuple(answer_names(kind, subject))


def _answer(
    state: ReviewState,
    kind: str,
    subject: str,
    value: str,
    corrections: Corrections,
    among: Collection[str] | None = None,
) -> AnswerToKeep:
    """An answer as it is kept. A due-date answer is kept with the digest of the answers its
    page offered, with the clearings it signed (``among``, ``offered_digest``): it stands only
    while those are the answers offered and the question isn't cleared again."""
    piece = state.by_name.get(subject) if kind == "destination" else None
    if piece is not None:
        digest = piece_digest(piece, corrections)
    elif kind == "due" and among is not None:
        digest = offered_digest(among)
    else:
        row = _row_of(state, kind, subject)
        digest = correction_digest(None if row is None else corrections.get(row))
    return AnswerToKeep(kind, subject, value, digest, _names_of(state, kind, subject))


def _single(items: Sequence[tuple[str, str]]) -> dict[str, str]:
    out: dict[str, str] = {}
    for name, value in items:
        if name in out:
            raise PostRefused
        out[name] = value
    return out


def _destination(value: str) -> str:
    try:
        chosen = value_of(value)
        kind = dest_kind(chosen)
    except (ValueError, TypeError, KeyError, AttributeError, StopIteration) as error:
        raise PostRefused from error
    if kind not in ("existing", "linked", "found", "new"):
        raise PostRefused
    return value_json(chosen)


def read_change(
    items: Sequence[tuple[str, str]],
    page_key: bytes,
    state: ReviewState,
    corrections: Corrections,
) -> ReviewPost:
    """An offer's or a found row's post: every field signed, destination answers alone, kept
    as a press of Keep these answers, with the corrections they were given with."""
    fields = _single(items)
    signature = fields.pop("offer", "")
    if not same_signature(signature, page_check(page_key, sorted(fields.items()))):
        raise PostRefused
    if fields.pop("press", "") != "keep":
        raise PostRefused
    version = _number(fields.pop("version", ""))
    selection_shown = fields.pop(SELECTION_SHOWN, None)
    answers = []
    for name, value in sorted(fields.items()):
        kind, subject = _field(name)
        if kind != "destination" or subject not in state.by_name:
            raise PostRefused
        answers.append(_answer(state, kind, subject, _destination(value), corrections))
    if not answers:
        raise PostRefused
    typed = {key: dict(fields) for key, fields in corrections.items()}
    return ReviewPost(
        "keep",
        version,
        "",
        0,
        tuple(answers),
        typed,
        (),
        {},
        {},
        ticked=False,
        chosen_here=frozenset(answer.subject for answer in answers),
        selection_shown=selection_shown,
    )


def _number(text: str) -> int:
    if not text.isdigit() or len(text) > 12:
        raise PostRefused
    return int(text)


def _field(name: str) -> tuple[str, str]:
    parts = name.split(":", 2)
    if len(parts) != 3 or parts[0] != "answer" or parts[1] not in ANSWER_KINDS or not parts[2]:
        raise PostRefused
    return parts[1], parts[2]


def _signed_fields(items: Sequence[tuple[str, str]], page_key: bytes) -> dict[str, str]:
    """A post's signed fields, each once and all of them there, as its page signed them."""
    signed = [(n, v) for n, v in items if n in SIGNED or n.startswith("digest:") or n == "check"]
    hidden = _single(signed)
    check = hidden.pop("check", "")
    if not same_signature(check, page_check(page_key, list(hidden.items()))):
        raise PostRefused
    if any(n not in hidden for n in SIGNED):
        raise PostRefused
    return hidden


def _signed_asks(hidden: Mapping[str, str]) -> tuple[dict[str, frozenset[str]], bool]:
    """The signed list these fields hold. A list that can't be read raises ``PostRefused``, and a
    list past its ceiling raises ``ListTooLarge``."""
    try:
        return asks_read(hidden["asked"])
    except (ValueError, TypeError, KeyError, IndexError, RecursionError) as error:
        raise PostRefused from error


def _assignment_of(subject: str) -> str | None:
    """The assignment an instruction question's subject names, or None for a new row's. A subject
    no page writes is refused."""
    try:
        dest = json.loads(subject)[0]
    except (ValueError, TypeError, IndexError, KeyError, RecursionError) as error:
        raise PostRefused from error
    if not isinstance(dest, list) or not dest:
        raise PostRefused
    return str(dest[1]) if dest[0] == "id" and len(dest) == 2 else None


def kept_assignments(items: Sequence[tuple[str, str]], page_key: bytes) -> frozenset[str]:
    """The assignments whose kept rows this post has to be read against: those of each instruction
    question it answers that its page signed. A post its page didn't sign is refused, and a name
    that isn't in its signed list is passed over for ``read_review`` to refuse, since a signature
    says nothing of the names beside it. So nothing is looked up that a page didn't ask."""
    offered, _ = _signed_asks(_signed_fields(items, page_key))
    answered = {
        name
        for name, value in items
        if value and name.startswith(INSTRUCTIONS_ASKED) and name in offered
    }
    found = (_assignment_of(name.removeprefix(INSTRUCTIONS_ASKED)) for name in answered)
    return frozenset(assignment for assignment in found if assignment is not None)


KEPT_ROW: Final = re.compile(r"k[1-9][0-9]*")
"""A kept instruction's option, as a page writes one."""


def _option_words(value: str, rows: Mapping[str, str]) -> str | None:
    """An instruction option's words: new words as the value holds them, a kept row's from the
    record, or None for a row that isn't there. A value no page writes is refused."""
    if KEPT_ROW.fullmatch(value) is not None:
        return rows.get(value)
    if not value.startswith('"'):
        raise PostRefused
    return _wire_words(value)


def _wire_words(value: str) -> str:
    """The words a value holds as one JSON string, or refused for anything else."""
    try:
        words = json.loads(value)
    except ValueError as error:
        raise PostRefused from error
    if not isinstance(words, str):
        raise PostRefused
    return words


def read_review(
    items: Sequence[tuple[str, str]],
    page_key: bytes,
    state: ReviewState,
    kept: Mapping[str, Mapping[str, str]],
) -> ReviewPost:
    """The review form's post: its signed fields checked, each answer one the page asked with a
    value it offered, each box one the page offered, each ticked group one it showed. A
    confirmation or instruction question the page asked and the press left blank is
    withdrawn. A kept instruction's option is put back in its words from ``kept``, each assignment's
    rows by the value a page offers them with. One that isn't there is named in ``unresolved``. A
    page of the older form posts its kept instructions' words, and those are carried as the rows
    the page it comes back to offers. Each box is compared with its value with no correction and
    kept as a correction only where it differs (``box_corrections``). A date Blossom couldn't read,
    carried back beside its empty date box, stays the box's correction until a date is chosen
    there. A correction longer than its field takes is named in ``too_long`` and kept as typed,
    never cut, for the page to give back. A joined note's tick the page offered, posted more than
    once with different values, is named in ``sent_twice`` and taken as neither, so no value is
    chosen by the order it came in; posted twice with one value, it is that one answer. A box, or
    any other answer but an instruction question's, which holds several, is read the same way:
    posted with different values, each one its page could send, it is named in ``twice`` and
    taken as neither, and posted twice with one value, it is that one answer. A
    tick its page marks as sent twice (``UNRESOLVED``) is answered by adding the note or by
    leaving it out; left unanswered, it is named in ``unanswered`` and the press is refused. A
    box its page marks so is answered by a typed value, or by the explicit choice beside it
    (``EMPTY``, "No assigned date was given" for an assigned date) with the box left empty, which
    is what the box left empty means; an answer its page marks so, by one of its options. A
    marked box left empty with that choice unchosen, or typed beside it, and a marked answer left
    unchosen, are named in ``left_open`` and the press is refused. Each field's class is taken
    from what the page signed (``field_role``): a page field, a ``read:`` mark or an
    ``UNRESOLVED`` mark among them, sent twice with different values refuses the whole post,
    naming no field, and sent twice with one value it is that one value. The group ticks are a
    family answer of several values: each group sent twice is one tick. The ``UNRESOLVED`` marks
    a post carries are exactly the ones its page signed, each with the values signed; a mark
    dropped, added or holding other values refuses the whole post, naming no field."""
    hidden = _signed_fields(items, page_key)
    offered, older = _signed_asks(hidden)
    try:
        defaults = {str(k): str(v) for k, v in json.loads(hidden["defaults"]).items()}
    except (ValueError, TypeError, AttributeError) as error:
        raise PostRefused from error
    digests = {
        n.removeprefix("digest:"): tuple(v.split(",")) if v else ()
        for n, v in hidden.items()
        if n.startswith("digest:")
    }
    rest = [(n, v) for n, v in items if n not in hidden and n != "check"]
    presses = [v for n, v in rest if n == "press"]
    if len(presses) != 1 or not _a_press(presses[0], offered):
        raise PostRefused
    marked_cards = [n.removeprefix(OPEN_MARK) for n, _ in rest if n.startswith(OPEN_MARK)]
    if any(not _shown_card(piece, offered) for piece in marked_cards):
        raise PostRefused
    onward = onward_of(presses[0])
    press = LATER if onward is not None else presses[0]
    pressed = press.removeprefix(CORRECT_PRESS) if press.startswith(CORRECT_PRESS) else None
    opened = tuple(sorted({*marked_cards, *([pressed] if pressed else [])}))
    units = tuple(dict.fromkeys(v for n, v in rest if n == "unit"))
    if any(u not in digests for u in units):
        raise PostRefused
    sent_as: dict[str, set[str]] = {}
    for name, value in rest:
        sent_as.setdefault(name, set()).add(value)
    if any(
        len(values) > 1 and field_role(name, offered) not in (ANSWER, PRESS)
        for name, values in sent_as.items()
    ):
        # A page field sent twice with different values: the whole post, naming no field.
        raise PostRefused
    if {
        name: frozenset(values) for name, values in sent_as.items() if name.startswith(UNRESOLVED)
    } != {name: values for name, values in offered.items() if name.startswith(UNRESOLVED)}:
        # Marks other than the ones the page signed, one dropped, added or holding other
        # values: the whole post, naming no field.
        raise PostRefused
    boxes: dict[tuple[str, str], str] = {}
    carried: dict[tuple[str, str], str] = {}
    none_given: set[str] = set()
    chosen: dict[str, list[str]] = {}
    rows_by_words: dict[str, dict[str, str]] = {}
    joined_sent: dict[str, list[str]] = {}
    marked: dict[str, tuple[str, ...]] = {}
    marked_open: dict[str, tuple[str, ...]] = {}
    emptied: set[str] = set()
    declined: set[str] = set()
    for name, value in rest:
        if name.startswith(JOINED_PREFIX) and name in offered:
            sent = joined_sent.setdefault(name, [])
            if value not in sent:
                sent.append(value)
        elif (
            name.startswith(UNRESOLVED + JOINED_PREFIX) and name.removeprefix(UNRESOLVED) in offered
        ):
            marked[name.removeprefix(UNRESOLVED)] = _marked_values(value)
        elif _marks_one_value(name, offered):
            marked_open[name.removeprefix(UNRESOLVED)] = _marked_values(value)
        elif name.startswith(EMPTY):
            if name not in offered or value not in offered[name]:
                raise PostRefused
            emptied.add(f"correct:{name.removeprefix(EMPTY)}")
    sent_twice = tuple(sorted(name for name, sent in joined_sent.items() if len(sent) > 1))
    one_sent: dict[str, list[str]] = {}
    for name, value in rest:
        if _one_value(name):
            sent = one_sent.setdefault(name, [])
            if value not in sent:
                sent.append(value)
    twice = {name: tuple(sent) for name, sent in one_sent.items() if len(sent) > 1}
    read_once: set[tuple[str, str]] = set()
    for name, value in rest:
        if name in ("press", "unit") or name.startswith(
            (READ_PREFIX, UNRESOLVED, EMPTY, OPEN_MARK)
        ):
            continue
        if name in sent_twice:
            continue
        if name in one_sent:
            if (name, value) in read_once:
                continue
            read_once.add((name, value))
        if name.startswith(BOX_PREFIXES):
            prefix = next(p for p in BOX_PREFIXES if name.startswith(p))
            signs = f"correct:{name.removeprefix(prefix)}" if prefix == "refused:" else name
            if signs not in offered:
                raise PostRefused
            key, field = _box(name.removeprefix(prefix))
            if prefix == "none:":
                if field != "assigned" or value != "none" or key in none_given:
                    raise PostRefused
                none_given.add(key)
            elif prefix == "refused:":
                if field not in PIECE_DATES or (key, field) in carried:
                    raise PostRefused
                if name not in twice:
                    carried[(key, field)] = value
            elif name not in twice:
                if (key, field) in boxes:
                    raise PostRefused
                boxes[(key, field)] = value
            continue
        kind, subject = _field(name)
        as_signed = value if older else signed_option(name, value)
        if name not in offered or as_signed not in offered[name]:
            raise PostRefused
        if name in twice:
            continue
        if name in chosen and kind == "joined" and value in chosen[name]:
            continue
        if kind == "joined" and value == UNJOINED:
            # Offered only beside a tick marked as sent twice: the family leaving the note out.
            declined.add(name)
            continue
        if name in chosen and kind != "instructions":
            raise PostRefused
        if older and kind == "instructions" and value:
            if name not in rows_by_words:
                rows_by_words[name] = {w: row for row, w in _kept_of(subject, kept).items()}
            value = _row_of_its_words(value, rows_by_words[name])
        chosen.setdefault(name, []).append(value)
    for name in none_confirms(state, none_given):
        if name in offered and "as_read" in offered[name]:
            chosen.setdefault(name, ["as_read"])
    left_open: dict[str, tuple[str, ...]] = {}
    for name, as_marked in marked_open.items():
        if name in twice:
            continue
        if name.startswith("correct:"):
            key, field = _box(name.removeprefix("correct:"))
            typed = bool(boxes.get((key, field), "").strip())
            chose = name in emptied or (field == "assigned" and key in none_given)
            # A typed value or the explicit choice answers it; neither, or both, leaves it open.
            if typed == chose:
                left_open[name] = as_marked
                boxes.pop((key, field), None)
        elif name not in chosen:
            left_open[name] = as_marked
    folded = box_corrections(state, boxes, carried, none_given)
    corrections = folded.corrections
    answers = []
    conflicted: dict[str, tuple[str, ...]] = {}
    unresolved: list[str] = []
    for name, values in chosen.items():
        kind, subject = _field(name)
        if kind == "instructions":
            # Every value here matched an option the signed list holds. One no page writes is
            # refused first; the rest are "none apply", a kept row, or new words as written.
            rows = _kept_of(subject, kept)
            texts = {_option_words(v, rows) for v in values if v}
            if any(values) and "" in values:
                conflicted[name] = tuple(values)
                continue
            if None in texts:
                unresolved.append(name)
                continue
            value = json.dumps(sorted(text for text in texts if text is not None))
        elif kind == "destination":
            value = _destination(values[0])
        else:
            value = values[0]
        answers.append(_answer(state, kind, subject, value, corrections, _among(offered, name)))
    blank = [
        _field(name)
        for name in offered
        if name not in chosen
        and name not in sent_twice
        and name not in twice
        and name not in left_open
        and name.startswith(WITHDRAWABLE)
    ]
    for kind, subject in blank:
        if kind == "joined" and joined_of(subject) in state.proven:
            answers.append(_answer(state, kind, subject, UNJOINED, corrections))
    withdrawn = tuple(
        sorted(
            (kind, subject)
            for kind, subject in blank
            if not (kind == "joined" and joined_of(subject) in state.proven)
        )
    )
    unanswered = tuple(
        sorted(
            name
            for name in marked
            if name not in sent_twice and name not in chosen and name not in declined
        )
    )
    open_choices = {
        **{name: tuple(joined_sent[name]) for name in sent_twice},
        **{name: marked[name] for name in unanswered},
    }
    return ReviewPost(
        press,
        _number(hidden["version"]),
        hidden["acceptance"],
        _number(hidden["progress_revision"]),
        tuple(answers),
        corrections,
        units,
        digests,
        defaults,
        withdrawn,
        too_long=folded.too_long,
        needed=folded.needed,
        both=folded.both,
        conflicted=conflicted,
        choices={
            **_posted_choices(offered, chosen, rest),
            **{name: () for name in (*twice, *left_open) if name.startswith("answer:")},
        },
        among={name: _among(offered, name) for name in chosen if name.startswith(DUE_ANSWER)},
        unresolved=tuple(unresolved),
        dropped=folded.dropped,
        sent_twice=sent_twice,
        unanswered=unanswered,
        open_choices=open_choices,
        twice=twice,
        left_open=left_open,
        opened=opened,
        carried={
            (key, field): words
            for (key, field), words in carried.items()
            if carried_digest(words)
            not in offered.get("refused:" + json.dumps([key, field], separators=(",", ":")), ())
        },
        unshown={
            (key, field): value
            for key, fields in corrections.items()
            for field, value in fields.items()
            if shown_digest(value)
            not in offered.get(SHOWN + json.dumps([key, field], separators=(",", ":")), ())
        },
        shown_signed={
            name.removeprefix(SHOWN): tuple(sorted(values))
            for name, values in offered.items()
            if name.startswith(SHOWN)
        },
        basis_signed={
            name.removeprefix(BASIS): tuple(sorted(values))
            for name, values in offered.items()
            if name.startswith(BASIS)
        },
        unbased=frozenset(
            (key, field)
            for key, fields in corrections.items()
            for field, value in fields.items()
            if shown_digest(value)
            not in offered.get(SHOWN + _subject(key, field), frozenset())
            | offered.get(BASIS + _subject(key, field), frozenset())
        ),
        unchosen=frozenset(
            name.removeprefix(DESTINATION_FIELD)
            for name in offered
            if name.startswith(DESTINATION_FIELD)
            and name not in chosen
            and name.removeprefix(DESTINATION_FIELD) not in defaults
        ),
        chosen_here=frozenset(
            answer.subject
            for answer in answers
            if answer.kind == "destination"
            and answer.value not in offered.get(CHOSEN_SHOWN + answer.subject, ())
        ),
        left_off=frozenset(
            piece
            for name in offered
            if name.startswith(TICKED_SHOWN) and name.removeprefix(TICKED_SHOWN) not in units
            for piece in name.removeprefix(TICKED_SHOWN).split("+")
        ),
        ready_shown={
            name.removeprefix(READY_SHOWN): min(values)
            for name, values in offered.items()
            if name.startswith(READY_SHOWN) and values
        },
        shown_chosen={
            name.removeprefix(CHOSEN_SHOWN): min(values)
            for name, values in offered.items()
            if name.startswith(CHOSEN_SHOWN) and values
        },
        onward=onward,
    )


def _among(offered: Mapping[str, frozenset[str]], name: str) -> frozenset[str]:
    """What an answer was chosen among, as its page signed it: the answers offered and, for a
    due-date question cleared before that page, the clearings counted then."""
    return offered[name] | offered.get(CLEARED_SHOWN + name, frozenset())


def _subject(key: str, field: str) -> str:
    """A box's subject, as the signed list names it after ``SHOWN`` or ``BASIS``."""
    return json.dumps([key, field], separators=(",", ":"))


def _marks_one_value(name: str, offered: Mapping[str, frozenset[str]]) -> bool:
    """Whether a posted field is an ``UNRESOLVED`` mark its page could carry for a box or an
    answer of one value it offered."""
    if not name.startswith(UNRESOLVED):
        return False
    field = name.removeprefix(UNRESOLVED)
    return field.startswith(("correct:", "answer:")) and _one_value(field) and field in offered


def _marked_values(value: str) -> tuple[str, ...]:
    """The values a tick's ``UNRESOLVED`` mark holds, each once; none where it can't be read."""
    try:
        said = json.loads(value)
    except (ValueError, RecursionError):
        return ()
    if not isinstance(said, list):
        return ()
    return tuple(dict.fromkeys(text for text in said if isinstance(text, str)))


def _kept_of(subject: str, kept: Mapping[str, Mapping[str, str]]) -> Mapping[str, str]:
    """The words of the kept rows of an instruction question's assignment, by each row's option."""
    assignment = _assignment_of(subject)
    return {} if assignment is None else kept.get(assignment, {})


def _row_of_its_words(value: str, rows_by_words: Mapping[str, str]) -> str:
    """An option of the older form as the page it comes back to offers it: a kept row for its
    words, and new words as they are."""
    return rows_by_words.get(_wire_words(value), value)


def _posted_choices(
    offered: Mapping[str, frozenset[str]],
    chosen: Mapping[str, Sequence[str]],
    rest: Sequence[tuple[str, str]],
) -> dict[str, tuple[str, ...]]:
    """Each signed question's values as this post sent them, each already checked against what its
    page signed: what it chose, a checkbox answer it left unticked as none, and each "No assigned
    date was given" box, ticked or not."""
    ticked = {name for name, _ in rest if name.startswith("none:")}
    return {
        **{name: tuple(values) for name, values in chosen.items()},
        **{name: () for name in offered if name not in chosen and name.startswith(WITHDRAWABLE)},
        **{
            name: ("none",) if name in ticked else ()
            for name in offered
            if name.startswith("none:")
        },
    }


DUE_ANSWER: Final = "answer:due:"
"""How the field of a due-date answer begins (``answer_field``)."""

BOX_PREFIXES: Final = ("correct:", "refused:", "none:")
"""The fields of the fold, by prefix: a box, a date Blossom couldn't read carried back beside
its box, and "No assigned date was given"."""
READ_PREFIX: Final = "read:"
"""The unsigned field beside each box that tells a box posted unchanged, read only when a
review that has gone gives its typing back (``typed_back``)."""


def _read_marks(items: Sequence[tuple[str, str]]) -> dict[str, str]:
    """Each ``read:`` mark a post sent, by the box it names. A mark sent twice with different
    values is none, so neither is taken by the order it came in and the box counts as typed."""
    sent: dict[str, set[str]] = {}
    for name, value in items:
        if name.startswith(READ_PREFIX):
            sent.setdefault(name.removeprefix(READ_PREFIX), set()).add(value)
    return {named: next(iter(values)) for named, values in sent.items() if len(values) == 1}


def _box(subject: str) -> tuple[str, str]:
    """A box's key and field, from its subject: a row key with ``course``, ``title`` or an
    instruction text's field, or a piece's dates key with ``due`` or ``assigned``."""
    try:
        key, field = (str(part) for part in json.loads(subject))
    except (ValueError, TypeError) as error:
        raise PostRefused from error
    if not correctable(field) or field in OLD_DATES or field == "instruction":
        raise PostRefused
    return key, field


class Folded(NamedTuple):
    """A post's boxes as corrections, and the boxes that refuse the press whole."""

    corrections: dict[str, dict[str, str | None]]
    too_long: tuple[tuple[str, str], ...]
    needed: tuple[tuple[str, str], ...]
    both: tuple[str, ...]
    dropped: tuple[tuple[str, str, str], ...]


def box_corrections(
    state: ReviewState,
    boxes: Mapping[tuple[str, str], str],
    carried: Mapping[tuple[str, str], str],
    none_given: Iterable[str],
) -> Folded:
    """Each box kept as a correction exactly where it differs from its value with no
    correction, both stripped with line endings made line feeds and dates read as dates; the
    length check runs on corrections only. A cleared class, title or settled due date is
    refused, except a due date cleared on a piece read from a teacher's note, which is none
    (``None``); a cleared instruction text is its removal (``None``); a cleared assigned date is
    the date as read. "No assigned date was given" is none (``None``) where one was read, its
    box left empty or holding the date as read; beside any other date typed in the box it is
    refused. Ticked either way, text Blossom couldn't read carried beside that box is dropped, so
    it and what was sent in the box are named to give back (``dropped``); unticked, that text
    stays the box's correction until a date is chosen. A box the page signed for a card
    another press has since saved, or that a change of screenshots took away, is passed over, as
    the answers about it are."""
    reads = fold_reads(state)
    nones = set(none_given)
    out: dict[str, dict[str, str | None]] = {}
    too_long: set[tuple[str, str]] = set()
    needed: set[tuple[str, str]] = set()
    both: set[str] = set()

    def keep(key: str, field: str, value: str | None) -> None:
        out.setdefault(key, {})[field] = value

    nones = {key for key in nones if (key, "assigned") in reads}
    for (key, field), value in boxes.items():
        if (key, field) not in reads:
            continue
        read = reads[(key, field)]
        if field in PIECE_DATES:
            if field == "assigned" and key in nones:
                shown = value.strip()
                day = typed_day(shown) if shown else None
                if shown and (day is None or day.isoformat() != read):
                    both.add(key)
                    keep(key, field, shown)
                elif read is not None:
                    keep(key, field, None)
                continue
            typed = value.strip() or carried.get((key, field), "").strip()
            day = typed_day(typed) if typed else None
            if not typed:
                if field == "due" and read is not None and _of_a_note(state, key):
                    keep(key, field, None)
                elif field == "due" and read is not None:
                    needed.add((key, field))
                    keep(key, field, "")
            elif len(typed) > field_most(field):
                too_long.add((key, field))
                keep(key, field, typed)
            elif day is None:
                keep(key, field, typed)
            elif day.isoformat() != read:
                keep(key, field, day.isoformat())
            continue
        text = correction_text(field, value)
        if canonical(text) == read:
            continue
        if not canonical(text):
            if instruction_index(field) is not None:
                keep(key, field, None)
            else:
                needed.add((key, field))
                keep(key, field, "")
        elif len(text) > field_most(field):
            too_long.add((key, field))
            keep(key, field, text)
        else:
            keep(key, field, canonical(text))
    for key in nones:
        if (key, "assigned") not in boxes and reads[(key, "assigned")] is not None:
            keep(key, "assigned", None)
    dropped = tuple(
        (key, field, text)
        for (key, field), words in carried.items()
        if field == "assigned" and key in nones
        for text in (boxes.get((key, field), ""), words)
        if text
    )
    return Folded(out, tuple(sorted(too_long)), tuple(sorted(needed)), tuple(sorted(both)), dropped)


def _of_a_note(state: ReviewState, key: str) -> bool:
    """Whether a piece's dates key names a piece read from a teacher's note."""
    piece = state.by_name.get(key.removeprefix("date:"))
    reading = None if piece is None else piece.reading
    return reading is not None and reading.teacher_note is not None


def none_confirms(state: ReviewState, none_given: Iterable[str]) -> list[str]:
    """The confirmations that "No assigned date was given" gives: on a piece that read no
    assigned date under a day heading the reader wasn't sure of, ticking it says the date as
    read, none, is right, so it answers that piece's question as "Confirm as read" does, and,
    being the date as read, writes no correction."""
    reads = fold_reads(state)
    out = []
    for key in none_given:
        piece = state.by_name.get(key.removeprefix("date:"))
        if piece is None or (key, "assigned") not in reads or reads[(key, "assigned")] is not None:
            continue
        if "heading" in confirm_fields(piece):
            out.append(f"answer:confirm:{confirm_of(piece, 'heading')}")
    return out


def typed_back(items: Sequence[tuple[str, str]]) -> tuple[tuple[str, str], ...]:
    """Each correction a post typed, by field and text, as ``typed_for`` finds them."""
    return tuple((field, text) for _, field, text in typed_for(items))


def words_box(field: str) -> bool:
    """Whether a field is a class, title or instructions box's."""
    return field in ROW_FIELDS or field.startswith("instruction:")


def typed_for(
    items: Sequence[tuple[str, str]],
    *,
    exact: bool = False,
) -> tuple[tuple[str, str, str], ...]:
    """Each box a post sent that is given back, by the row or piece it names, its field and its
    text, in the order it was posted. A class, title or instructions box comes back whenever it
    holds text, whatever the ``read:`` field beside it says, and each distinct text posted under
    one box name comes back once. Words carried under the name of such a box that holds text come
    back after every box, once, unless the first text posted for it that isn't its value as the
    ``read:`` field names it holds more than spaces. A date box comes back when its text differs
    from its value with no correction as the ``read:`` field beside it names it, or posted empty,
    as the date Blossom couldn't read that was carried beside it. Read from the post alone, never
    from the review, to give back as typed when the review can't take it; a name that doesn't
    name a correction is passed over. With ``exact``, whitespace counts: a date box is passed
    over only when it is exactly its value with no correction, and whitespace-only text comes
    back, as ``typed_as_sent`` reads them."""
    typed: list[tuple[str, str, str]] = []
    first: dict[tuple[str, str], int] = {}
    filled: set[tuple[str, str]] = set()
    seen: set[tuple[str, str, str]] = set()
    typed_over: dict[tuple[str, str], str] = {}
    carried: dict[tuple[str, str], str] = {}
    unchanged = _read_marks(items)
    for name, value in items:
        prefix = next((p for p in ("correct:", "refused:") if name.startswith(p)), None)
        if prefix is None:
            continue
        named = name.removeprefix(prefix)
        try:
            key, field = (str(part) for part in json.loads(named))
        except (ValueError, TypeError, RecursionError):
            continue
        if not correctable(field):
            continue
        text = correction_text(field, value)
        if prefix == "refused:":
            carried.setdefault((key, field), text)
            continue
        if words_box(field):
            if unchanged.get(named) != read_digest(text) or (exact and text != canonical(text)):
                typed_over.setdefault((key, field), text)
            if (key, field, text) in seen:
                continue
            seen.add((key, field, text))
        elif (key, field) in first or (
            unchanged.get(named) == read_digest(text) and (not exact or text == canonical(text))
        ):
            continue
        first.setdefault((key, field), len(typed))
        if text.strip():
            filled.add((key, field))
        typed.append((key, field, text))
    for subject, text in carried.items():
        if subject in filled:
            if (
                words_box(subject[1])
                and not typed_over.get(subject, "").strip()
                and (*subject, text) not in seen
            ):
                typed.append((*subject, text))
            continue
        if subject in first:
            typed[first[subject]] = (*subject, text)
        else:
            typed.append((*subject, text))
    return tuple(given for given in typed if (given[2] if exact else given[2].strip()))


def typed_as_sent(items: Sequence[tuple[str, str]]) -> tuple[tuple[str, str, str], ...]:
    """Each box's text as it was sent, whitespace kept and a box of several lines with its line
    endings made line feeds, unless it's empty. A class, title or instructions box comes back
    whenever it holds text, whatever the ``read:`` field beside it says, and each distinct text
    posted under one box name comes back once; a date box comes back unless it's exactly its value
    with no correction. A box beside carried words is drawn empty, so anything in it was typed;
    the words come back unless a date is in that box with "No assigned date was given"
    unticked."""
    typed: list[tuple[str, str, str]] = []
    found: set[tuple[str, str]] = set()
    seen: set[tuple[str, str, str]] = set()
    boxes: dict[tuple[str, str], str] = {}
    carried: dict[tuple[str, str], str] = {}
    ticked: set[tuple[str, str]] = set()
    unchanged = _read_marks(items)
    for name, value in items:
        prefix = next((p for p in ("correct:", "refused:", "none:") if name.startswith(p)), None)
        if prefix is None:
            continue
        named = name.removeprefix(prefix)
        try:
            key, field = (str(part) for part in json.loads(named))
        except (ValueError, TypeError, RecursionError):
            continue
        if prefix == "none:":
            ticked.add((key, field))
            continue
        if not correctable(field):
            continue
        text = correction_text(field, value)
        if prefix == "refused:":
            carried.setdefault((key, field), text)
            continue
        boxes.setdefault((key, field), text)
        if not text:
            continue
        if words_box(field):
            if (key, field, text) in seen:
                continue
            seen.add((key, field, text))
        elif (key, field) in found or (
            text == canonical(text) and unchanged.get(named) == read_digest(text)
        ):
            continue
        found.add((key, field))
        typed.append((key, field, text))
    typed += [
        (key, field, text)
        for (key, field), text in boxes.items()
        if text and (key, field) in carried and (key, field) not in found
    ]
    typed += [
        (key, field, text)
        for (key, field), text in carried.items()
        if text and ((key, field) in ticked or typed_day(boxes.get((key, field), "")) is None)
    ]
    return tuple(typed)


def typed_beside_words(
    items: Sequence[tuple[str, str]],
    *,
    exact: bool = False,
    drawn: Collection[tuple[str, str]] = (),
) -> tuple[tuple[str, str, str], ...]:
    """As ``typed_for`` (``exact`` as it takes it), with a date box beside carried words that
    isn't ``drawn`` given back as ``typed_as_sent`` gives it: what was sent in it, even the date
    as read, and the words unless a date is in it with "No assigned date was given" unticked."""
    carried: set[tuple[str, str]] = set()
    for name, _ in items:
        if not name.startswith("refused:"):
            continue
        try:
            key, field = (str(part) for part in json.loads(name.removeprefix("refused:")))
        except (ValueError, TypeError, RecursionError):
            continue
        if (key, field) not in drawn:
            carried.add((key, field))
    beside: dict[tuple[str, str], list[str]] = {}
    for key, field, text in typed_as_sent(items):
        if (key, field) in carried and text.strip():
            beside.setdefault((key, field), []).append(text)
    typed: list[tuple[str, str, str]] = []
    for key, field, text in typed_for(items, exact=exact):
        if (key, field) not in carried:
            typed.append((key, field, text))
        elif (key, field) in beside:
            typed += [(key, field, sent) for sent in beside.pop((key, field))]
    typed += [(key, field, sent) for (key, field), texts in beside.items() for sent in texts]
    return tuple(typed)


# ------------------------------------------------------------------ saved progress

PROGRESS_KEYS: Final = frozenset({"v", "corrected", "selected"})
PROGRESS_SHAPE: Final = 4
"""The shape saved progress is written in: a row's corrections under its key, and each
piece's own dates under ``date:{piece name}``, a removal as null."""
OLD_SHAPE: Final = 3
"""Saved progress of shape 3: a row's corrections alone, its dates as its due line and day
heading. It reads with ``date_target``'s meaning until a press writes shape 4."""
OLD_FIELDS: Final = frozenset({"course", "title", "instruction", *OLD_DATES})
"""The fields saved progress of shape 3 holds."""


class SavedProgress(NamedTuple):
    """What Save review for later keeps: the typed corrections by key and field, and the row
    keys of the groups ticked, in the shape they were written in. Nothing else, and never an
    answer."""

    corrected: dict[str, dict[str, str | None]]
    selected: frozenset[str]
    shape: int = PROGRESS_SHAPE


def progress_text(corrected: Corrections, selected: Iterable[str]) -> str:
    """Saved progress in its one shape."""
    return json.dumps(
        {
            "v": PROGRESS_SHAPE,
            "corrected": {
                key: dict(sorted(fields.items())) for key, fields in sorted(corrected.items())
            },
            "selected": sorted(set(selected)),
        },
        separators=(",", ":"),
    )


def answer_pieces(kind: str, subject: str, pieces: Iterable[str]) -> frozenset[str]:
    """The pieces among ``pieces`` an answer is about, read from its kind and subject."""
    if kind == "confirm":
        owner = str(json.loads(subject)[0])
        return frozenset(p for p in pieces if owner in (p, p.split("|")[0]))
    if kind == "split" or (kind == "kind" and not subject.startswith("[")):
        return frozenset(p for p in pieces if p.split("|")[0] == subject)
    return frozenset(answer_names(kind, subject))


def rows_of_units(units: Iterable[str]) -> frozenset[str]:
    """The row keys of the groups named, read from their piece names, as saved progress keeps a
    selection."""
    return frozenset(name.split("|")[0] for unit in units for name in unit.split("+"))


def selection_text(progress: str | None, selected: Iterable[str]) -> str | None:
    """Saved progress with this selection, its corrections and shape left as they stand: new
    progress where none is stored, and None where nothing is to be written, because it already
    holds this selection or can't be read."""
    chosen = sorted(set(selected))
    if progress is None:
        return progress_text({}, chosen)
    read = progress_read(progress)
    if read is None or read.selected == frozenset(chosen):
        return None
    return json.dumps({**json.loads(progress), "selected": chosen}, separators=(",", ":"))


def _kept(shape: int, key: str, field: str, value: object) -> bool:
    """Whether one entry of saved progress is one its shape holds: text within its field's
    limit that isn't blank; in the new shape, under a piece's dates key its due or assigned
    date, under a row key its class, title, an instruction text or the words of a card read
    with none, a removal (null) only for an instruction text or a piece's due or assigned date
    (a due date given as none is taken only on a piece read from a teacher's note)."""
    if shape == OLD_SHAPE:
        if field not in OLD_FIELDS:
            return False
    elif key.startswith("date:"):
        if field not in PIECE_DATES:
            return False
    elif (
        field not in ROW_FIELDS
        and instruction_index(field) is None
        and wordless_card(field) is None
    ):
        return False
    if value is None:
        return shape != OLD_SHAPE and (field in PIECE_DATES or instruction_index(field) is not None)
    return isinstance(value, str) and bool(value.strip()) and len(value) <= field_most(field)


def progress_read(text: str | None) -> SavedProgress | None:
    """Saved progress, read closed-world: exactly its three keys, shape 4 or shape 3,
    each entry one its shape holds (``_kept``), and row keys as text. Any other shape reads as
    no progress."""
    if text is None:
        return None
    try:
        found = json.loads(text)
    except ValueError:
        return None
    if not isinstance(found, dict) or set(found) != PROGRESS_KEYS:
        return None
    corrected, selected, shape = found["corrected"], found["selected"], found["v"]
    if shape not in (OLD_SHAPE, PROGRESS_SHAPE) or isinstance(shape, bool):
        return None
    if not isinstance(corrected, dict):
        return None
    if not isinstance(selected, list) or not all(isinstance(key, str) for key in selected):
        return None
    out: dict[str, dict[str, str | None]] = {}
    for key, fields in corrected.items():
        if not isinstance(fields, dict):
            return None
        if not all(_kept(shape, str(key), str(field), value) for field, value in fields.items()):
            return None
        out[str(key)] = {str(field): value for field, value in fields.items()}
    return SavedProgress(out, frozenset(selected), shape)


def shape_four(state: ReviewState, corrections: Corrections) -> dict[str, dict[str, str | None]]:
    """Corrections of saved progress of shape 3 as shape 4 holds them: each box as the page
    shows it, from the pieces those corrections give (``state``), kept where it differs from
    its value with no correction, as a first press posting the page untouched keeps it. An
    instruction correction, which replaced every text or was added to a piece read with none,
    is every text's box and every box of a card read with none that the reader wasn't sure of;
    on a piece with neither, it is kept on the field of the piece's first card read with no
    words, the reader sure of it, which then offers that card's box holding it
    (``own_carried``). A due line or day heading Blossom can't read as a date is kept as typed
    in the box of the date it sets (``unreadable_old_dates``)."""
    boxes: dict[tuple[str, str], str] = {}
    added: dict[str, dict[str, str]] = {}
    for piece in state.open:
        read = piece.as_read
        if read is None:
            continue
        fields = corrections.get(piece.key, {})
        old = fields.get("instruction")
        words = str(old).strip() if usable_correction("instruction", old) else None
        if (piece.key, "course") not in boxes:
            boxes[(piece.key, "course")] = piece.course
            boxes[(piece.key, "title")] = piece.title
            for index, text in enumerate(box_texts(piece)):
                boxes[(piece.key, f"instruction:{index}")] = text if words is None else words
        own = own_wordless(piece)
        for card in own:
            boxes[(piece.key, wordless_field(card))] = "" if words is None else words
        bare = [c for c in read.bare if c in piece.cards and not words_kept_as_read(piece)]
        worded = any(c not in read.wordless and c not in read.bare for c in piece.cards)
        if words is not None and not worded and not own and bare:
            added.setdefault(piece.key, {})[wordless_field(bare[0])] = canonical(words)
        key = dates_key(piece.name)
        due = piece.due if piece.due_resolved else None
        boxes[(key, "due")] = "" if due is None else due.isoformat()
        boxes[(key, "assigned")] = "" if piece.assigned is None else piece.assigned.isoformat()
        for target, text in unreadable_old_dates(piece, fields).items():
            boxes[(key, target)] = text
    out = box_corrections(state, boxes, {}, ()).corrections
    for key, carried in added.items():
        out.setdefault(key, {}).update(carried)
    return out


def unreadable_old_dates(piece: Piece, fields: Mapping[str, str | None]) -> dict[str, str]:
    """The due line and day heading of saved progress of shape 3 that Blossom can't read as
    dates, as typed, by the date each sets (``date_target``), where no correction it can read
    sets that date; the day heading after the due line where both set one, as they apply."""
    readable = {
        date_target(piece.reading, field)
        for field in OLD_DATES
        if usable_correction(field, fields.get(field))
    }
    out: dict[str, str] = {}
    for field in OLD_DATES:
        value = fields.get(field)
        target = date_target(piece.reading, field)
        if value is None or not value.strip() or target is None or target in readable:
            continue
        out[target] = value
    return out
