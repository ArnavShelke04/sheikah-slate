from app.models import Place
from app.planner import select_candidates


def test_select_candidates_ranks_by_score_and_limits():
    places = [Place(name=f"p{i}", lat=0, lon=0, base_score=float(i)) for i in range(10)]

    picked = select_candidates(places, limit=3)

    assert [candidate.place.name for candidate in picked] == ["p9", "p8", "p7"]
    assert all(isinstance(candidate.score, float) for candidate in picked)
