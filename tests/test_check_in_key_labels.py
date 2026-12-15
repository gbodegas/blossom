# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Gerardo Bodegas Martinez
"""Tests for the labels keys are drawn under from the household secret: none can be the
UTF-8 of a passphrase, no two are equal, and the list here is every such draw in the
package, so a key added without a label of that kind is noticed."""

import hmac
import pathlib
import re

import pytest

import blossom
from blossom.check_in import ALREADY_HAS_LABEL, already_has_digest, already_has_key
from blossom.grades.identity import NAME_FORM_LABEL, name_form_key
from blossom.household import keys_for
from blossom.principals import Principal
from blossom.settings import Settings
from tests.support import HERS, THEIRS, fixture_settings

SECRET = bytes(range(32))
"""A made-up household secret."""
LABELS = {
    "the grade reports' name forms (blossom.grades.identity.NAME_FORM_LABEL)": NAME_FORM_LABEL,
    'the check-in\'s "Blossom already has this" (blossom.check_in.ALREADY_HAS_LABEL)': (
        ALREADY_HAS_LABEL
    ),
}
"""Every fixed label a key is drawn under from the household secret, by what it is for."""
DRAWS = {
    ("household.py", 'passphrase.encode("utf-8")'),
    ("grades/identity.py", "NAME_FORM_LABEL"),
    ("check_in.py", "ALREADY_HAS_LABEL"),
}
"""Every keyed hash under the household secret in the package, by its file and what is
hashed: each person's passphrase for the sign-in keys, and the two labels above."""
DRAW = re.compile(r"hmac\.new\(\s*secret\s*,\s*([^,]+?)\s*,")
"""A keyed hash whose key is the household secret, and what it hashes."""
WITHOUT_THE_BYTE = b"blossom/check-in/already-has"
"""The label without its first byte, which a passphrase could spell."""


def sign_in(student: str) -> Settings:
    """Settings whose student passphrase is ``student``."""
    return fixture_settings(BLOSSOM_STUDENT_PASSPHRASE=student, BLOSSOM_PARENT_PASSPHRASE=THEIRS)


def test_the_list_of_labels_is_every_key_drawn_from_the_household_secret() -> None:
    package = pathlib.Path(blossom.__file__).parent
    found = {
        (source.relative_to(package).as_posix(), hashed)
        for source in sorted(package.rglob("*.py"))
        for hashed in DRAW.findall(source.read_text(encoding="utf-8"))
    }
    assert found == DRAWS
    assert name_form_key(SECRET) == hmac.new(SECRET, NAME_FORM_LABEL, "sha256").digest()
    assert already_has_key(SECRET) == hmac.new(SECRET, ALREADY_HAS_LABEL, "sha256").digest()
    assert len(LABELS) == len(DRAWS) - 1


@pytest.mark.parametrize("what", sorted(LABELS))
def test_no_label_can_be_the_utf_8_of_a_passphrase(what: str) -> None:
    with pytest.raises(UnicodeDecodeError):
        LABELS[what].decode("utf-8")


def test_no_two_labels_are_equal() -> None:
    assert len(set(LABELS.values())) == len(LABELS)


def test_the_already_has_label_starts_with_a_byte_no_text_holds() -> None:
    assert ALREADY_HAS_LABEL == b"\xff" + WITHOUT_THE_BYTE


def test_a_passphrase_that_spells_the_label_without_its_byte_draws_another_key() -> None:
    spelled = keys_for(SECRET, sign_in(WITHOUT_THE_BYTE.decode("ascii")))[Principal.STUDENT]
    assert spelled == hmac.new(SECRET, WITHOUT_THE_BYTE, "sha256").digest()
    assert already_has_key(SECRET) != spelled
    assert keys_for(SECRET, sign_in(HERS))[Principal.STUDENT] != already_has_key(SECRET)


def test_a_line_signed_under_the_label_without_its_byte_is_not_the_one_the_key_signs() -> None:
    before = hmac.new(SECRET, WITHOUT_THE_BYTE, "sha256").digest()
    said = ("assignment-made-up-fractions", "done", "turned_in", "a-made-up-save-key")
    assert already_has_digest(before, *said) != already_has_digest(already_has_key(SECRET), *said)
