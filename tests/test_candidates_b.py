"""B2: candidate filtering, scoring and ordering."""

from __future__ import annotations

import math
from datetime import datetime, timedelta

import pytest

from app.planner.candidates import select_candidates
from app.risk.rules import load_rules
from app.risk.scoring import Hazard
from tests.b_support import make_place

RULES = load_rules()
AT = datetime(2026, 12, 21, 10, 0)


def _select(places, **overrides):
    values = {
        "drive_seconds": {place.id: 600.0 for place in places},
        "max_drive_seconds": 3600.0,
        "eval_times": {place.id: [AT] for place in places},
        "hazards": [],
        "rules": RULES,
    }
    values.update(overrides)
    return select_candidates(places, **values)


def test_select_candidates_missing_or_nonfinite_drive_excluded():
    """Spec B2: places without a finite driving time are dropped."""
    places = [make_place(1), make_place(2), make_place(3), make_place(4)]
    drive = {1: 300.0, 2: math.inf, 3: float("nan"), 4: None}
    picked = _select(places, drive_seconds=drive)

    assert [candidate.place.id for candidate in picked] == [1]


def test_select_candidates_negative_or_bool_drive_excluded():
    """Spec B2: negative and boolean driving values are invalid filters."""
    places = [make_place(1), make_place(2), make_place(3)]
    picked = _select(places, drive_seconds={1: -1.0, 2: True, 3: 0.0})

    assert [candidate.place.id for candidate in picked] == [3]


def test_select_candidates_drive_bound_is_inclusive_below_is_excluded_above_excluded():
    """Spec B2: driving time at the configured bound is allowed; above is dropped."""
    at_bound = make_place(1)
    below = make_place(2)
    above = make_place(3)
    picked = _select(
        [at_bound, below, above],
        drive_seconds={1: 3600.0, 2: 1000.0, 3: 3600.001},
        max_drive_seconds=3600.0,
    )

    assert {candidate.place.id for candidate in picked} == {1, 2}


def test_select_candidates_missing_or_empty_eval_times_excluded():
    """Spec B2: places with no evaluation time cannot be scored or scheduled."""
    places = [make_place(1), make_place(2), make_place(3)]
    picked = _select(places, eval_times={1: [AT], 2: [], 3: None})

    assert [candidate.place.id for candidate in picked] == [1]


def test_select_candidates_blocked_at_any_eval_time_excluded():
    """Spec B2: a level-3 hazard covering any evaluation time removes the place."""
    place = make_place(1, district_code="49")
    hazard = Hazard(
        hazard="landslide",
        level=3,
        source="sim",
        valid_from=AT + timedelta(minutes=20),
        valid_to=AT + timedelta(hours=1),
        district_code="49",
    )
    picked = _select(
        [place],
        eval_times={1: [AT, AT + timedelta(minutes=30)]},
        hazards=[hazard],
    )

    assert picked == []


def test_select_candidates_caution_status_halves_score_and_keeps_reason():
    """Spec B2: open factor 1.0, caution factor 0.5, score = base x interest x status."""
    open_place = make_place(1, score=10.0, district_code="55")
    caution_place = make_place(2, score=10.0, district_code="49")
    hazard = Hazard(
        hazard="landslide",
        level=2,
        source="sim",
        valid_from=AT,
        valid_to=AT + timedelta(hours=1),
        district_code="49",
    )
    picked = _select(
        [open_place, caution_place],
        hazards=[hazard],
        eval_times={1: [AT], 2: [AT]},
    )

    assert [candidate.score for candidate in picked] == [10.0, 5.0]
    assert [candidate.status for candidate in picked] == ["open", "caution"]
    assert any("landslide" in reason for reason in picked[1].reasons)


def test_select_candidates_interest_match_multiplies_score_by_one_point_five():
    """Spec B2: matching a requested interest multiplies score by 1.5."""
    museum = make_place(1, category="museum", score=8.0)
    temple = make_place(2, category="temple", score=12.0)
    picked = _select([museum, temple], interests=("MUSEUM",))

    assert [(candidate.place.id, candidate.score) for candidate in picked] == [
        (1, 12.0),
        (2, 12.0),
    ]


def test_select_candidates_deterministic_tie_break_and_top_fifty_limit():
    """Spec B2: equal scores sort by ascending place id and keep only top 50."""
    places = [make_place(i, score=5.0) for i in range(60, 0, -1)]
    picked = _select(places)

    assert len(picked) == 50
    assert [candidate.place.id for candidate in picked] == list(range(1, 51))
    assert [candidate.place.id for candidate in _select(places)] == list(range(1, 51))


def test_select_candidates_limit_zero_and_negative_validation():
    """Spec B2: limit zero returns none while negative limit is rejected."""
    places = [make_place(1), make_place(2)]

    assert _select(places, limit=0) == []
    with pytest.raises(ValueError):
        _select(places, limit=-1)


def test_select_candidates_rejects_missing_or_bad_planning_arguments():
    """Spec B2: planning mode requires mappings, hazards and rules, and explicit None."""
    places = [make_place(1)]

    with pytest.raises(ValueError):
        select_candidates(places, drive_seconds=None)
    with pytest.raises(ValueError):
        select_candidates(
            places,
            drive_seconds=[],
            max_drive_seconds=100.0,
            eval_times={1: [AT]},
            hazards=[],
            rules=RULES,
        )
    with pytest.raises(ValueError):
        _select(places, max_drive_seconds=math.inf)
    with pytest.raises(ValueError):
        _select(places, interests="museum")
    with pytest.raises(ValueError):
        select_candidates(None, limit=3)


def test_select_candidates_legacy_signature_still_ranks_by_base_score():
    """Frozen legacy call shape (places, limit) still returns score-sorted candidates."""
    places = [make_place(1, name="a", score=2.0), make_place(2, name="b", score=9.0)]

    picked = select_candidates(places, limit=1)

    assert [(candidate.place.id, candidate.score) for candidate in picked] == [(2, 9.0)]


def test_select_candidates_second_call_does_not_reuse_stale_scores():
    """Spec B2: repeated select calls recompute scores from supplied hazards."""
    place = make_place(1, score=10.0, district_code="49")
    hazard = Hazard(
        hazard="flood",
        level=2,
        source="sim",
        valid_from=AT,
        valid_to=AT + timedelta(hours=1),
        district_code="49",
    )
    first = _select([place], hazards=[hazard])
    second = _select([place], hazards=[])

    assert first[0].score == 5.0
    assert second[0].score == 10.0
