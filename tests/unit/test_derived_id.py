"""core.derived_id: the ids Postgres and the app work out, pinned by the vectors they pin."""
from __future__ import annotations

import unicodedata

import pytest

from recipeparser.core.derived_id import derived_id

OWNER = "11111111-1111-4111-8111-111111111111"
CREME_FRAICHE = "cr\u00e8me fra\u00eeche"


@pytest.mark.parametrize("part, expected", [
    ("spring onion", "58c6def8-ffc3-89a9-b9b4-28a05aafd6a2"),
    ("22222222-2222-4222-8222-222222222222", "a22ad13a-7d74-8402-a16b-943ba95a7348"),
    (CREME_FRAICHE, "473b03d9-bb1c-8e11-b0a6-7acdabb33087"),
])
def test_the_vectors_postgres_and_the_app_pin(part, expected):
    assert derived_id(OWNER, part) == expected


def test_a_decomposed_part_gives_the_same_id():
    decomposed = unicodedata.normalize("NFD", CREME_FRAICHE)
    assert decomposed != CREME_FRAICHE
    assert derived_id(OWNER, decomposed) == "473b03d9-bb1c-8e11-b0a6-7acdabb33087"


def test_an_upper_case_owner_gives_the_same_id():
    owner = "abcdefab-cdef-4abc-8def-abcdefabcdef"
    assert derived_id(owner.upper(), "spring onion") == derived_id(owner, "spring onion")
    assert derived_id(owner, "spring onion") != derived_id(OWNER, "spring onion")
