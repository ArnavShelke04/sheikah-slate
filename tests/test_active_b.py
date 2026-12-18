"""B5: active evaluation times for the risk poller."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from app.planner.active import active_eval_times
from tests.b_support import add_places, insert_itinerary, make_places, memory_factory


def test_active_eval_times_returns_sorted_remaining_stop_arrivals():
    """Spec B5: remaining active stops contribute unique sorted arrival times."""
    sf = memory_factory()
    places = make_places(4)
    with sf() as session:
        add_places(session, places)
        insert_itinerary(
            session,
            places,
            stop_specs=[
                (1, datetime(2026, 12, 21, 9, 10), datetime(2026, 12, 21, 9, 40)),
                (2, datetime(2026, 12, 21, 10, 0), datetime(2026, 12, 21, 10, 30)),
            ],
        )
        insert_itinerary(
            session,
            places,
            stop_specs=[
                (1, datetime(2026, 12, 21, 9, 50), datetime(2026, 12, 21, 10, 20)),
                (2, datetime(2026, 12, 21, 10, 5), datetime(2026, 12, 21, 10, 35)),
            ],
        )
        completed = insert_itinerary(
            session,
            places,
            stop_specs=[
                (4, datetime(2026, 12, 21, 11, 0), datetime(2026, 12, 21, 11, 30)),
            ],
        )
        completed.status = "completed"
        session.commit()
        result = active_eval_times(session, now=datetime(2026, 12, 21, 9, 45))
        second = active_eval_times(session, now=datetime(2026, 12, 21, 9, 45))

    assert result == {
        1: [datetime(2026, 12, 21, 9, 50)],
        2: [datetime(2026, 12, 21, 10, 0), datetime(2026, 12, 21, 10, 5)],
    }
    assert second == result


def test_active_eval_times_empty_database_returns_empty_dict():
    """Spec B5: no active itineraries means no evaluation times."""
    sf = memory_factory()
    with sf() as session:
        assert active_eval_times(session, now=datetime(2026, 12, 21, 9, 0)) == {}


def test_active_eval_times_removes_stop_exactly_when_it_departs_now():
    """Spec B5: a stop departing at exactly now is completed, not remaining."""
    sf = memory_factory()
    places = make_places(1)
    with sf() as session:
        add_places(session, places)
        insert_itinerary(
            session,
            places,
            stop_specs=[
                (1, datetime(2026, 12, 21, 9, 10), datetime(2026, 12, 21, 9, 40)),
            ],
        )
        at_depart = active_eval_times(session, now=datetime(2026, 12, 21, 9, 40))
        before_depart = active_eval_times(session, now=datetime(2026, 12, 21, 9, 39, 59))

    assert at_depart == {}
    assert before_depart == {1: [datetime(2026, 12, 21, 9, 10)]}


def test_active_eval_times_rejects_missing_session_and_aware_now():
    """Spec B5: session and naive now are required."""
    with pytest.raises(ValueError):
        active_eval_times(None, now=datetime(2026, 12, 21, 9, 0))
    sf = memory_factory()
    with sf() as session:
        with pytest.raises(ValueError):
            active_eval_times(session, now=datetime(2026, 12, 21, 9, 0, tzinfo=UTC))
