"""Unit tests for the silhouette answer matching in app.utils.daily_utils."""

import pytest

from app.utils.daily_utils import matches_answer


@pytest.mark.parametrize(
    ("guess", "expected"),
    [
        ("ichigo kurosaki", "Ichigo Kurosaki"),
        ("Levi Ackerman", "Levi Ackerman"),
        ("monkey d. luffy", "Monkey D. Luffy"),
        ("MONKEY  D.  LUFFY", "Monkey D. Luffy"),
    ],
)
def test_full_character_name_is_accepted(guess, expected):
    assert matches_answer(guess, expected)


@pytest.mark.parametrize("name", ["L", "Ai", "Ed"])
def test_short_full_name_is_solvable(name):
    assert matches_answer(name, name)


def test_single_name_parts_and_aliases_still_match():
    assert matches_answer("ichigo", "Ichigo Kurosaki")
    assert matches_answer("kurosaki", "Ichigo Kurosaki")
    assert matches_answer("tra-guy", "Trafalgar D. Water Law (Tra-Guy)")


def test_accents_are_ignored():
    assert matches_answer("edward elric", "Édward Elric")


def test_wrong_answers_are_rejected():
    assert not matches_answer("zoro", "Ichigo Kurosaki")
    assert not matches_answer("ichigo kurosaki zoro", "Ichigo Kurosaki")
    assert not matches_answer("", "Ichigo Kurosaki")
